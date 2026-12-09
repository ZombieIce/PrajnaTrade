# a-stock-data v3.10.5: Source Capability & Gap Audit

Audit date: 2026-12-09
Upstream: [`simonlin1212/a-stock-data` v3.10.5](https://github.com/simonlin1212/a-stock-data/releases/tag/v3.10.5)
Resolved commit: `0121f1ed0fa44025c13f96cb8b03062b31fc3938`

## Verification method

Live checks were read-only public HTTP requests from the maintainer workstation on 2026-12-09. No credentials, cookies, or writes were used. Raw response bodies and request URLs are retained in `tests/fixtures/a_stock_data_v3.10.5/`; `manifest.json` records response status, content type, size, and SHA-256. These fixtures are available for offline parser verification; no CI replay harness is added by this audit. They do not imply the endpoints remain live or that the sample represents every security.

Successful checks:

- Tencent daily K-line for ETF `510300`: five recent bars through 2026-12-09; a separate historical-range request returned 20 daily bars for January 2015.
- Sina `510300` qfq factors: 15 rows; ETF rows include `s` and `u` in addition to `f`.
- SZSE December 2026 calendar: all 31 calendar dates returned, 23 trading dates, including 2026-12-09.
- Eastmoney dividend records for `600519`: 10 rows with record date, ex-date, and cash-distribution fields.
- CNINFO issuer announcement listing for `600519`: dividend-related notices were present, including an annual implementation notice.

The TDX daily archive for 2026-12-09 initially timed out at 30 and 90 seconds; the upstream documents that the same-day package is published several hours after the close. A later retry on 2026-12-09 at about 21:30 CST returned HTTP 200 in about 11 seconds: a valid 2,771,168-byte ZIP (SHA-256 `8063980964d71b5ec25baf68e34c244b5f662187e2d66869dcd1f8aee8d87b6b`) containing `sh/sz/bj` `.md1` and `.cod` files for the whole market. TDX is **reachable**; the earlier failures are consistent with requesting before publication. The ZIP is not committed as a fixture because of its size. Consumers must wait for publication and treat a missing package as an error, not an empty snapshot.

## Capability matrix

| Need | Existing PrajnaTrade capability | v3.10.5 capability / live evidence | Gap and adapter requirement |
|---|---|---|---|
| Daily OHLCV | `market_provider.py` exposes `TENCENT` and `TDX_DAILY`; `local_data.py` archives market evidence into immutable builds. | §1.2 Tencent daily bars; §1.3 whole-market TDX daily package. Tencent returned `510300` through 2015 in the sampled history query. | Normalize Tencent array ordering and TDX rows to one schema. Tencent volume for ETFs is in lots (100 shares/units per lot) and its K-line response has no turnover amount; TDX package volume is shares and amount is yuan. Do not combine without explicit unit and source fields. Validate history for the complete 5-ETF universe, not only `510300`. |
| Price basis / ETF adjustments | The V1 data/replay path already distinguishes market evidence and replay/build identity; `etf_acquisition.py` is the current ETF acquisition anchor. | §1.2 Tencent supports raw/qfq/hfq daily bars. §1.6 Sina factor response for `510300` contains `s` (split) and `u` (dividend); ETF qfq is `raw / s - u`, hfq is `(raw + u) * s`. | Canonicalize `price_basis`; preserve unadjusted bars and factor evidence separately so adjustments are deterministic and auditable. Factor rows alone are not issuer action evidence. Check date alignment, rebasing, and adjusted/raw continuity before a factor set is trusted. |
| Per-security status / halt and resumption | `market_provider.py` has `SSE_STATUS` and `SZSE_HALT_1798` sources, separate from price bars. | §6.5 Baostock provides daily `tradestatus`; §12.4 provides a market trading calendar. Tencent stale/zero-volume hints are not a confirmed suspension status. | A market calendar is not a security status feed. Daily `tradestatus` does not provide halt/resumption notices or reasons, does not distinguish an explicit suspension from a missing response by itself, and the documented Baostock code converter supports SH/SZ stocks, not the ETF universe. Keep the existing exchange-status sources for halt/resumption and fail closed on uncovered dates; never infer suspension from absent bars. |
| Corporate actions and cash dividends | `stock_dividends.py` and `snapshot.py` provide the existing dividend-fact and provenance path; CNINFO issuer announcements are already available through the V1 provider. | §1.6 Sina supplies adjustment factors; §4.4 Eastmoney supplies dividend/bonus rows; §7.1 CNINFO supplies announcement listing metadata. Live Eastmoney rows include `EQUITY_RECORD_DATE`, `EX_DIVIDEND_DATE`, `NOTICE_DATE`, and `PRETAX_BONUS_RMB`; the CNINFO fixture contains issuer notice titles. | Eastmoney rows do not include a payment/pay date in the sampled schema and are vendor data, not issuer evidence. The CNINFO helper returns title/date/link, not structured record/ex/pay dates, tax treatment, or the notice body. Parse and retain issuer notice evidence before treating dates/amounts as trusted facts. |
| Source rate limits and fallback | PrajnaTrade providers distinguish source identifiers and immutable raw evidence; the current pipeline can retain fallback-source evidence rather than silently replacing it. | Tencent rotates three K-line hosts after empty/error responses; the upstream documents per-host throttling. TDX is a whole-market daily package. Eastmoney requires serialized throttling (`em_get`, at least one second plus jitter); upstream documents IP-ban risk. | Implement provider-specific throttling, bounded retries, and explicit source-selection records. A fallback must not turn a missing or malformed response into a successful empty snapshot. Record which provider actually supplied each fact and preserve both raw responses when reconciling sources. |

## Live dividend field warning

The `600519` fixture exposes a unit hazard in the upstream §4.4 wrapper. Its first row has `PRETAX_BONUS_RMB = 280.2423` and `IMPL_PLAN_PROFILE = "10派280.2423元(含税)"`, while the wrapper labels `bonus_rmb` as a per-share amount and forwards `PRETAX_BONUS_RMB` unchanged. The source text describes an amount per 10 shares; interpreting that raw value as per share would overstate the dividend tenfold. The unit is **confirmed as RMB per 10 shares**: every one of the 10 fixture rows has `PRETAX_BONUS_RMB` equal to the `10派X元` value in `IMPL_PLAN_PROFILE`; Tencent's unadjusted daily bars independently annotate the 2024-06-19 ex-date as `10派308.76元`; and `600519` closed at 1521.50 on 2024-06-18, so 308.76 per share would imply an implausible ~20% single-payment yield, while 30.876 per share (~2%) is consistent. Normalize by dividing by 10 before ingestion, and still retain issuer notice evidence for trusted dates and amounts. This is a source-contract warning, not a change to the existing V1 dividend parser.

## Batch-1 contract mapping

The pinned V2 contract document (`docs/contracts/README.md` at architecture-freeze commit `4d6ae72847411a8e7945649289df3c3304a24c1f`) requires `DataRequirement` to declare:

- `universe`, `market`, `data_kinds`, `frequency`, `price_basis`, `history_range`.
- Supported data kinds include `bars`, `status`, `corporate_actions`, and `dividends`.

The adapter must validate these requirements before requesting data, normalize market-specific ticker and unit conventions, reject incompatible price bases, and prove that the requested history is covered. The a-stock-data functions are standalone calls, not `DataRequirement` implementations.

`DataSnapshot` must bind an immutable `build_id`, `snapshot_id`, trading calendar, `as_of`, and one single-cut 70/30 `split_descriptor` with development/trailing hashes and dates. The existing `local_data.py` content-addressed evidence/build path is the reuse anchor: vendor request/response evidence must enter that path before a snapshot is created. Do not derive a new snapshot from adjusted bars without retaining the raw bars and factor/event lineage; do not silently substitute a different provider or shorten `history_range` while keeping the same requirement.

Relevant current modules are `src/prajnatrade/market_provider.py`, `local_data.py`, `market_replay.py`, `data_replay.py`, `etf_acquisition.py`, `stock_dividends.py`, and `snapshot.py`. The V2 scaffold/adapter work remains gated by #151; this audit defines the evidence and mapping gaps, not a new V2 implementation.

## Explicit scope boundaries

- The existing `local_data.py` `export-shadow-feed` accepts `cn_etf` only. Dividend-stock Shadow feed support remains deferred to Phase 3; this audit does not claim it as Phase 1 coverage.
- Live evidence is representative, not a five-ETF completeness certification or an endorsement of Eastmoney as a trusted issuer source.
- No live endpoint is required for routine CI. Use the checked-in fixtures for offline parsing; schedule any future live re-verification explicitly and at low request volume.

## Fixture index

See `tests/fixtures/a_stock_data_v3.10.5/manifest.json` for hashes and exact request URLs:

- Tencent raw daily bars: `tencent_sh510300_day.json`
- Sina ETF adjustment factors: `sina_sh510300_qfq.js`
- SZSE monthly calendar: `szse_calendar_2026-12.json`
- Eastmoney dividend vendor rows: `eastmoney_600519_dividend.json`
- CNINFO issuer announcement listing: `cninfo_600519_announcements.json`
