# Offline daily field diagnostics (#223)

Run from the checkout with `prajna-data` installed. No strategy, network,
credentials or writes. The catalog and synthetic sample need no workspace. This operator query is **not** a Discovery
command, provider probe, import, published version, Build, F9 assessment or
permission to use Validation data.

```bash
prajna-data diagnose
prajna-data diagnose --package universe --fields total_shares circulating_a_shares free_float_shares
prajna-data diagnose --sample examples/field-diagnostics-synthetic.json --symbols 600083 \
  --purpose decision --fields close volume total_shares net_profit free_float_shares
prajna-data diagnose --sample examples/field-diagnostics-synthetic.json --symbols 513300 \
  --start 2026-11-27 --end 2026-11-27 --package etf --fields etf_close
```

Without `--sample` or `--version`, inspect the catalog only. Package IDs are `daily` (日频基础),
`universe` (市值与股票池), `financial` (财务与估值) and `etf` (ETF). They are
not initialization profiles. Inspect each field's unit, raw/derived kind,
allowed uses and reservation reason. A definition is not a coverage claim.
No calculation of derived fields here. Unqualified OHLC are unadjusted stock
prices; the ETF equivalents use `etf_` and fund units. Do not substitute
circulating A shares for free float.

With the [synthetic input](../../examples/field-diagnostics-synthetic.json),
the first stock query gives:

| Field | Availability | Quality | Latest usable | Diagnosis |
| --- | --- | --- | --- | --- |
| close | READY | PASS | Nov 27 | all three settled sessions |
| volume | PARTIAL | WARNING | Nov 27 | zero on Nov 25 is an observation; Nov 26 is missing |
| total_shares | STALE | WARNING | Nov 26 | prefix only; no automatic carry to Nov 27 |
| net_profit | UNAVAILABLE | BLOCKED | none | simulated source timeout |
| free_float_shares | RESERVED | BLOCKED | none | definition not verified; do not fetch |

The ETF query still passes for its one synthetic close. Exit 0 means the
diagnostic ran, **not** that every field is usable. Exit 2 rejects unknown
selectors, dates outside the sample, bad calendar/identity or invalid scope.
Keep results separate by symbol, field, requested interval and purpose.

- `assessed_sessions` includes only listed, settled, open sessions within the
  inclusive range (default: sample calendar). A pre-listing, closed or
  unsettled day is not a gap. No applicable sessions means no usable evidence.
  `latest_settled_by_exchange` is for the entire sample at `as_of`.
- Availability counts physical dates: full, incomplete with an internal or
  leading gap, prefix only, none, or reserved. Quality separately checks
  structure, scalar plausibility, completeness, timestamps and optional
  cross-source agreement. Null check = not evaluated. `READY` can be
  `BLOCKED` for a late input, conflict or unsupported use. `WARNING` describes
  the observed subset only; it does **not** authorize a complete series.
  `available_through` is the latest usable observation, not continuity.
  Read `missing_dates`, `rejected_dates`, `affected_dates`, `reason`,
  `impact` and `recovery` before proceeding.
- `decision` (default) checks the synthetic Shanghai 15:31 signal on **each**
  session. `review`, `valuation` and `label` compare to the sample's explicit
  `as_of`; retrospective use never grants actual valuation or label access.
  Also enforce the synthetic session's earliest observation: 09:30 for
  opens, 15:00 for final daily high/low/close, volume, amount, turnover,
  adjusted close, close-based market cap and ETF NAV. These bounds do not
  apply to previous closes, identities, flags, shares or announcements.
  A timing check does not establish revision history, receipt or source health.

## Published evidence: cn-field-diagnostics-v1

Pass the exact `version_id` returned by [import-daily](daily-import.md) or
one recorded shard of [init-packs](init-packs.md). Example using the same
**invented** daily fixture, in a fresh workspace outside Git:

```bash
ws="$(mktemp -d)"
ws="$(cd "$ws" && pwd -P)"
prajna-data import-daily --workspace "$ws" --file examples/daily-synthetic.json \
  --sha256 fee06138695e48bffa9fbd18170973ecbc4e73991a669d406e9f3f2b575e5e36 > "$ws/receipt.json"
pin="$(python -c 'import json,sys; print(json.load(open(sys.argv[1]))["version_id"])' "$ws/receipt.json")"
prajna-data diagnose --workspace "$ws" --version "$pin" --symbols 000066 \
  --fields close volume previous_close net_profit free_float_shares --purpose decision
prajna-data diagnose --workspace "$ws" --version "$pin" --symbols 000066 \
  --fields close --start 2026-11-25 --end 2026-11-26
```

The first result has a STALE close through Nov 26, a PARTIAL previous close
(null on Nov 25), UNAVAILABLE net profit and RESERVED free float. The missing
Nov 27 bars do not remove a session. The narrower close is READY/PASS.
Inspect `symbols.<symbol>.<field>.by_date.<YYYY-MM-DD>` for a session's five
checks, physical availability, verdict, reason, impact, recovery and Shanghai
cutoff. A single date has data, has none or is reserved. PARTIAL, STALE and
the corresponding WARNING apply to a range, not a substitute observation.
`available_at` is the declared field clock when known. A revised or backfilled
cell must also meet `correction_received_at`; unchanged neighbors keep their
own clocks. Calendar and identity dimensions have no separate release clock:
only the collection instant is evidenced. Listed sessions exclude the formal
delisting date and later dates; this scope is **not** a PIT membership claim.

**Producer handoff (#224, #228).** Use only the operator's immutable Market
Data Version after license, source, independent digest, units and publication
checks. Never hand-edit a diagnostic sample or join partial shards here.
One pin, distinct explicit symbols, one purpose; optional start and end
together. The reader verifies manifest, archived sources and selected
partitions (including correction clocks), never falls back to another
version. Missing or corrupt referenced inputs fail, not UNAVAILABLE.
Use `prajna-data version` for a whole-version audit. A version cannot be
combined with `--sample`, a Build, an arbitrary file path or a latest alias.

* The operator result binds `schema=cn-field-diagnostics-v1`, `version_id`,
  the producer's `data_kind` and `publication` (schema, source, license,
  package digest, units, price basis, collection time and applicable lineage
  or pack convention). `source_assurance: declaration_only` means these are
  **declarations**, not independent supplier or rights
  certification. `quality_scope: field_evidence_only` means that even PASS
  only evaluates the selected fields, dates and declared clocks for the
  requested use. It does not authenticate the underlying source or grant
  eligibility. Preserve synthetic/replay labels. Keep the report private.
* `cn-daily-v1` retains original units, source, availability and optional
  per-field correction clocks. The producer retains exact numeric evidence;
  diagnostics return no price or other market values. Null cells are missing,
  not zero. `as_of` is the publication's collection timestamp. Default
  historical decision cutoff is 15:31 per settled Shanghai session; review,
  valuation and label diagnostics use `as_of`. No forward receipt is inferred.
* `cn-fields-v1` is sparse **reported** evidence. Missing dates mean no
  observation there, not absence of an event. Even a catalog field such as
  total market cap cannot use a reported snapshot for decisions. A review
  PASS is not reconstructed market cap, filing history or PIT qualification.
* Five checks are separate. `cross_source: null` means no comparable
  independent reference was supplied, not successful reconciliation. No
  external provider is queried for a conflict, optional gap or reservation.
  Catalog uses are upper bounds; the scoped verdict controls this diagnostic.
  No report grants research access, F9, Validation or simulation admission.
  The installed CLI cases below check the contract only, not a real source,
  online acquisition, full coverage or human acceptance.

Reuse the checked daily/field readers, daily column selection and catalog
checks. Existing version receipts alone lack date-by-use quality and recovery;
the projection adds neither storage nor a second publication pipeline.

## Original share-event diagnostic

For a [licensed share-event pin](init-packs.md#local-share-evidence) use
`diagnose --event-version <id> --symbols <codes> --fields total_shares
--purpose review`. This is **not** a daily time series. Only a version-1
record on its literal effective open session is inspected. Later revisions,
off-calendar dates and retrospective estimates are not mapped to sessions.
No forward-fill, no public-clock or as-of selection. Missing session means
no such original on that date, not no shares. Diagnostics conservatively
use evidence collection time, not inferred historical availability. The
scope `original_event_evidence_only` never grants eligibility; non-review
purposes cannot pass. Free-float reservations remain. Inspect the original
packet and revision lineage separately for historical reconstruction.

## Local synthetic evidence format

Use the small synthetic JSON above. Follow the [calendar
contract](../adr/0006-v2-calendar-migration.md#offline-preview-p0) for
exchange sessions and listings. These define expected dates; they do not
certify a provider's `calendar` or `security` fields. Instead of halts/volume
maps provide per-symbol `fields`. Each entry has `source`, catalog `unit`
and sparse `observations` by session with `value` and timezone-aware
`available_at`. This is a daily diagnostic projection, not a raw event
ledger. Optional `reference: {"source":"other","value":12}` is an exact
same-unit comparator, not replacement data. Omit a field for no observations,
or supply only `failure` (`source_timeout`, `rate_limit`, `not_authorized`).
A reserved field ignores even supplied observations. This command never
fetches them. Missing timestamps cannot prove timeliness.

Reuse the platform date, number, calendar, security and settlement checks.
The existing history planner grades a strategy/Build, not isolated field
evidence; the small catalog and per-use checks fill that gap without a new
dependency. Reproduce with
`scripts/test.sh tests/test_v2_field_diagnostics.py tests/test_v2_calendar_cli.py tests/test_v2_market_versions.py tests/test_v2_init_packs.py tests/test_v2_update_packs.py -q`.
