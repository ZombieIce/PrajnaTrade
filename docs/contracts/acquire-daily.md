# Bounded source acquisition (#319)

> [Current source policy](../architecture/v2-overview.md#scope-and-transition)
> limits BaoStock to authorized offline archives. Any live BaoStock examples
> below describe legacy syntax only. Do not request data, calendars, retries
> or fallback from that source.

This is an **operator** entry point, not a strategy, Discovery or Validation
command. It produces one daily shard for [#224](daily-import.md) and
[#223](field-diagnostics.md). The profile is the requesting data tier, not a
statement that a Standard/Full collection is complete. Composition, per-ETF
reporting and enriched packages belong to #225/#228. No live trading.

## Plan from an empty workspace

Use a trusted platform install, not a strategy environment. For the optional
source worker install the pinned [BaoStock 0.9.4 wheel](https://pypi.org/project/baostock/0.9.4/)
(BSD **software**, not market-data rights). From the checkout:

```bash
uv sync --locked --python 3.12 --extra source --extra test
source .venv/bin/activate
ws=$(mktemp -d)
ws=$(cd "$ws" && pwd -P)
funds() {
    prajna-data acquire-daily --workspace "$ws" --asset etf --profile minimal \
        --symbols 511260 513300 518880 --start 2024-04-29 --end 2024-04-30 "$@"
}
funds --preview
prajna-data acquire-daily --workspace "$ws" --asset stock --market cn_main_board \
    --profile standard --start 2024-04-29 --end 2024-04-30 --preview
```

Dates are inclusive, through yesterday in Shanghai. Preview has no source
calls or market writes. Review the plan ID, requested fields and **upstream**
scope. ETF: 1–16 distinct supported funds, up to 366 dates. One calendar and
two queries per code (basic identity and daily unadjusted history), no stock
or whole-fund cross section. Main board: standard/full, at most five dates.
One calendar, an **all-security** basic directory including non-target
instruments, and **all A** daily snapshots for open dates only. This much
broader transmission needs separate permission. The example estimates four
logical queries before pagination. No preset securities count. The estimate
shows `seconds_per_attempt` for ETF or `command_budget_seconds` for main
board; these are source runtime bounds, not part of the data scope or plan ID.

On native macOS, `funds --check-isolation` is a **synthetic local loopback**
check of the actual child, profile, denied new connections/listening/private
reads and permitted preconnected stream. `sdk_probe=pinned_stream` includes
the pinned SDK hook (no login), `not_installed` only the OS boundary.
`progress_channel=verified` means its bounded progress frame survived
while injected ordinary native stdout and stderr did not. This does not
test DNS, provider availability, fields, rights or actual markets.

Only when permitted to access those APIs, use `funds --execute` or replace
the main-board preview flag with `--execute`. **Default: no retention**.
Without a separate archival grant, even a successful transfer only reports
aggregate observed coverage, collection clock and
`partial / archive_permission_required` (exit 3). No raw rows, hashes of the
response, persistent cache, import or version. A plan ID hashes only the
request. An actual source request marked real is not evidence of success.

### Separate retention decision

Before publishing, independently check usage terms for the provider, every
upstream query and all returned fields including excluded instruments,
period, **private research and retention of both full SDK results and
normalized data**, and receipts. Keep the underlying evidence private.
If unknown, too narrow, expired or incompatible with this immutable store,
**do not confirm**. The operator can explicitly attest a verified grant using
`--archive-reference <nonsecret-license-id> --confirm-private-archive <plan-id>`
on execution. Neither value comes from an SDK response. This bounds a trusted
operator's assertion to one plan; it cannot authenticate the grant or legal
rights. No bundled real-data grant. No redistribution.
An archive reference marked `quarantined` (case-insensitive) is not a
grant. Both execution and offline replay reject it with
`permission_rejected` before cache lookup or collection.

On subsequent identical runs repeat the currently valid grant and exact
scope. `--offline` instead of `--execute` refuses a miss without a network
request. Reuse means **the same historical observation**, not a refresh or
a claim that the source has not revised history. The operator checks the
exact request's immutable witness and lookup link, verifies the referenced
manifest and all source and partition bytes, re-normalizes using the original
receipt clock, and checks the binding. No scan of unrelated version manifests
or fallback to latest. A lost lookup link still has its independent witness.
For old acquisitions, if both direct bindings are absent the operator checks
bounded, content-addressed pack receipts for an exact positive acquisition
record. That compatibility check can scan receipts but not other versions.
Conflicting bindings fail; a receipt for another scope is not a match.
Old local versions remain declaration-only; even identical manual packages
cannot create the acquisition binding. Keep the platform install and store
trusted.

Under the writer lock, write the immutable witness for the exact version
**before** writing any licensed acquisition payload and the lookup link
after the version is durable. If the version and all its bytes already
exist, rerun with the same active grant to verify and recover its exact ID
without networking, even with no lookup link or run receipt. A crash after
the witness but before a full version reports `publication_incomplete`
before any source request. Obtain the pinned ID from the private witness
and use `version --version <ID>` to check a complete candidate. If an independently
verified exact backup exists, restore it in a new private workspace with
[storage](daily-storage.md) and repeat `--offline`. Otherwise leave the
request blocked; do not delete the witness or bypass it. These are durable
publication checks, separate from transport retries before any binding.
Two truly cold concurrent requests may both start transport, but the
locked publication rechecks the binding: only the first accepted version
binds, and another version cannot replace it. Sharing the first download
is tracked separately under #231. Backup/restore verifies the positive binding and corresponding
version in both directions, accepts an intact witness or verified historical
receipt in place of a missing lookup, and rejects a broken or entirely
unbound acquisition. Older versions remain readable by exact pin.

## Reproduce the offline contract only

The [invented SDK-shaped capture](../../examples/sdk-daily-synthetic.json)
is generated by the test fixture. It is not a real local package. Its
separate input digest is mandatory, and the local branch cannot mint a
real source claim or invoke the SDK. Use the shell function above:

```bash
fixture=08b77a51cf1f23cab5a49cb39b33160a00664087b523837e7c1c7b9fe0954e16
sample() { funds --synthetic-sha256 "$fixture" "$@"; }
plan=$(sample --preview | python -c 'import json,sys; print(json.load(sys.stdin)["plan_id"])')
licensed_sample() {
    sample --archive-reference fixture-v1 --confirm-private-archive "$plan" "$@"
}
licensed_sample --execute --synthetic-sdk examples/sdk-daily-synthetic.json
version=$(licensed_sample --offline | python -c 'import json,sys; print(json.load(sys.stdin)["version_id"])')
prajna-data version --workspace "$ws" --version "$version"
prajna-data diagnose --workspace "$ws" --version "$version" \
    --symbols 511260 513300 518880 --fields etf_close --purpose decision
```

Expect synthetic, six bars, six status records, no missing sessions,
a verified unchanged version and zero provider requests. A fresh import in
a different workspace can have a different collection clock and version.
An old day is not decision-ready just because it was acquired today.
Replace the plan ID with another digest to exercise pre-transfer refusal.
Run `scripts/test.sh tests/test_v2_acquire_daily.py -q` on native macOS.

## Boundary, evidence and recovery

* Live SDK imports run **only in a separate process** with isolated Python,
  sanitized environment, no workspace scripts and no inherited application
  descriptors. In the trusted stdlib bootstrap only, resolve the fixed
  public host `public-api.baostock.com` afresh and open one public IPv4
  TCP connection to port 10030. Before sending any bytes or importing the
  SDK, install a default-deny macOS sandbox: no new network connections,
  process execution, writes or workspace reads. Use a protected-read probe.
  Installation failure drops the stream. The locked SDK's anonymous login
  uses only that preconnected stream via its connection hook. System DNS
  and unsigned TCP do **not** prove supplier identity or accuracy.
* `capture_sha256` covers the exact worker serialization of successful SDK
  result sets (field order, final error codes and SDK row values, keyed by
  query role/code or day), **not** TCP frames, SDK internals, or a vendor
  signature. For a synthetic fixture it covers its exact bytes. The operator
  checks the private pipe length, plan and digest, then schema, identities,
  dates, flags, units and amounts. `package_sha256` separately covers
  canonical cn-daily-v1 bytes. Both hashes, plan, permission, observed
  coverage and clocks are bound by the immutable version. The runtime receipt
  additionally records reuse and query counts. The SDK wheel is locked by
  uv; the worker checks the SHA-256 of the ordered Python source tree
  (relative filename, NUL, raw SHA-256 per file) against that release.
* [Calendar](https://www.baostock.com/mainContent?file=StockBasicInfoAPI.md)
  must contain every civil date; use the common vendor trading-day flag for
  SSE and SZSE, not a quote union. [Basic identity](https://www.baostock.com/mainContent?file=stockBasic.md)
  uses actual returned type and listing/delisting bounds, not first quote
  or today's active status. Main-board filtering uses existing platform
  code rules plus directory rows. No announcement, full historical
  membership or coverage certification. Conflicting identities fail.
* [Selected daily bars](https://www.baostock.com/mainContent?file=stockKData.md)
  and [daily market fields](https://www.baostock.com/mainContent?file=DailyUpdates.md)
  use unadjusted flag 3, shares/fund units (not lots), CNY, provider reference
  preclose, stock turnover percent divided by 100, stock ST and suspension
  separate. A halt normally has explicit zero volume and amount. Only a
  main-board stock with `tradestatus=0` and valid ST may instead report
  an empty volume and an empty or exactly zero amount. Keep this volume
  **unknown**, not zero. Report `missing_volume_halt_rows` only when
  present. All halts require blank turnover and either entirely empty OHLC
  or four equal positive prices. Validate any preclose on an empty-volume
  halt but do not use it as a trade. When uninterrupted in-scope evidence establishes the
  most recent actual trade, the placeholder must match that close, not the
  separate exchange reference preclose. A fully reported zero-volume normal
  session does not erase the last actual trade; a missing session does. Keep the status and report any
  unverified placeholder reference; never use a halt's placeholder as a
  daily bar. `missing_sessions` counts absent bars, including suspensions;
  `suspended_rows` counts the corresponding reported halts, not absent
  status rows. A reported zero-volume normal session remains a bar.
  A shard without any publishable bars is reported, not published.
  Use the **actual receipt** for availability. The [planned daily release](https://www.baostock.com/mainContent?file=home.md)
  at 17:30 does not prove earlier 15:31 visibility, or any historical
  publication timestamp. [Local export examples](https://www.baostock.com/mainContent?file=localdatafactorInfo.md)
  do not confer blanket archival rights.
* ETF uses up to two serial attempts, 35 s each with 1 s between attempts for
  disconnection or a parent timeout. Main board has **one shared 180 s
  monotonic source collection budget** from before worker setup through
  startup, login, all serial pages, cleanup and transfer. A healthy
  directory session can continue beyond 35 s. A second attempt is allowed
  only with a socket-observed EOF or broken connection during the failed
  SDK exchange, and only while there is time for the 1 s backoff and
  another attempt; it gets only the time remaining. The SDK's generic
  `disconnected` result alone cannot authorize a retry. On a full directory
  page, SDK 0.9.4 can return `False` and leave the previous page unchanged
  after a socket error. Only the continuation's own exchange can then
  establish `disconnected` (EOF or broken stream) or `socket_timeout`
  (socket I/O timeout, partial without retry). A repeated page or decoding
  failure alone cannot trigger a retry. Failure during cleanup does not
  establish that an earlier exchange broke. A total deadline, invalid
  page or provider stop does not restart the directory.
  No overlapping sessions. Connect at most 5 s; each send and receive at
  most 30 s on main board, 5 s on ETFs. The remaining main-board deadline
  always caps connection and I/O. Keep 0.2 s spacing per data query/page, at most 16 directory pages,
  and 32 MiB socket input and serialized capture bounds per attempt.
  Local normalization/publication is separate from the source budget.
  Verify the pinned SDK's
  available method/code/name-filter/frequency/basis/date-range echoes and page number,
  capacity and final state. The official anonymous daily history response can
  leave its adjustment header empty. Only an explicit daily unadjusted query
  with a complete, nonempty result and a single `adjustflag` column whose
  every row is exactly `3` may use those flags as the basis evidence. No
  missing or conflicting row flag, nonblank header conflict, SDK null, or
  empty response with a blank header passes. Dates and identities are still
  checked independently. Full paginated pages need a verified next page
  (including an explicitly empty terminal page); a full nonpaged response
  fails closed. The daily all-A SDK result has no date echo: all rows must
  match the one planned day. Before reporting coverage or publishing, verify
  the successful attempt's data-call count from the validated capture. With
  a verified open session, ETF counts one calendar and two calls per selected
  fund, even for an empty history. Main board counts one calendar, one
  directory page for each full 2,000-row group plus one terminal page
  (empty on an exact multiple), then one all-A call for each verified open
  day. There is no successful transfer on an all-closed calendar. This
  check does not use progress or the aggregate across attempts. Counts
  exclude session login/logout; a timeout with no final count leaves the
  aggregate count null. The existing
  rate limits and explicit SDK account-policy stop (`source_policy_stop`)
  pause the source; wait for clearance. If known during login or a data
  query, close the stream without sending a logout or any further request.
  If the first provider stop is reported by the ordinary logout itself,
  end paused even after a successful capture. Do not transfer, normalize
  or publish that capture, and do not start another session.
  No approved alternate, no mixing.
  `non_public_resolution`: system DNS did not yield a public address; stop
  and use a permitted environment with normal public resolution, never
  override the IP. `isolation_unavailable`: use native sandbox-capable
  macOS. `sdk_pin_required`: check the locked install. Partial/paused
  exit 3; invalid input, rejected evidence and damaged archives exit 2.
  Retry the same narrow task after resolving the cause. On corruption
  restore exact evidence. An incomplete attempt does not replace a version.

### Shared transport limits (internal, not a real Standard entry point)

The Mainboard range and Minimal ETF producers accept one operator-side,
process-local budget for a serial run. Each native attempt reserves its
worst-case **data query** count upfront from the same 1–256-query envelope.
Reservations are never refunded, including on uncertain delivery, and retries
use the remaining time and allowances. Overlapping in-process use of the same
budget is refused before reservation or worker start, not queued. Before each
SDK data call or directory continuation the worker checks the query limit and
its absolute monotonic deadline, including after pacing. The earlier of the 1–180-second shared
deadline and native time bounds caps the attempt. Each authorized SDK call
permits only one wire exchange; login and orderly logout are separate control
exchanges, not data queries. Local verification may finish after a source
deadline; it cannot give a later source attempt more time.

Only an exact package grant is eligible for shared transport. Preview, approved
cache reuse and offline verification need no reservation. A timeout with no
verified worker envelope remains an unknown observation count, not zero. An
invalid or over-budget envelope is discarded and stops the shared source;
its permitted fields and reported count must match private worker progress.
Before data starts, a refused connection can report zero after the resolve
marker, but a zero-count broken-stream claim must also have a verified login
marker. Malformed or incomplete startup frames do not grant another attempt.
The package's original capture must also verify that count before the shared
transport slot is released. Neither an SDK wrapper swallowing a transport
timeout nor a successful capture followed by an uncertain logout timeout
can allow another source attempt. An observed physical connect timeout
stops the shared source before any data query, while an ordinary connection
refusal keeps its native failure classification. A reported rate/policy stop still pauses
the source. An exact local archive conflict does not stop an independently
eligible sibling. These limits add no source permission, decision readiness
or new retry mode. Standalone CLI behavior is unchanged, and
coordinated real transport remains disabled by default. It requires a new
[Standard plan](init-packs.md#prepare-a-governed-standard-source-plan)
that explicitly selects `--standard-transport isolated-baostock` and
an exact execution confirmation.


### Exit 2 diagnostics

After argument parsing, an `acquire-daily` rejection exits with code 2
and writes only `{"status":"error","stage":"acquire-daily","error":"<code>"}`
to stdout. Check for this error before reading plan or retention fields.
An `argparse` usage error also exits with code 2 but prints usage and a
diagnostic to stderr instead.

The code identifies the rejecting check. It says nothing about coverage,
retention, whether a network request reached the provider or the cause
of any provider failure. Exception text, worker output and private
identifiers are omitted.

| Code | Check |
|---|---|
| `plan_rejected`, `permission_rejected`, `fixture_rejected` | Request scope, archive confirmation or synthetic input, respectively |
| `isolation_unavailable` | Private roots overlap interpreter libraries or the isolation probe failed (including timeout or I/O failure) |
| `worker_incomplete` | Worker exit, missing frame separator or frame size limit |
| `worker_envelope_invalid` | Header cannot be decoded as a JSON object |
| `worker_count_invalid` | Missing, non-integer or out-of-range request count; ambiguous successful count or one inconsistent with the validated capture and plan |
| `worker_transfer_rejected` | Missing payload or failed envelope, length, digest or plan check; success requires unique fields and integer byte length |
| `normalization_rejected` | ETF normalization failure or a main-board capture validation error without a more specific code |
| `archive_rejected` | Existing archive failed verification. Restore exact evidence |
| `publication_incomplete` | Pinned version missing. Follow the recovery procedure above |
| `unknown` | Unclassified error, including unexpected I/O failures and non-validation exceptions during main-board normalization |

For main-board captures the following codes identify the first failed
normalization check. They expose no row, date, symbol, count or value.
Filtering, validation thresholds and the archive gate are unchanged.

| Code | Check |
|---|---|
| `directory_schema_invalid`, `daily_schema_invalid` | Result status, fields or row shape for the directory or all-A slices, including missing or extra slices |
| `directory_code_invalid`, `daily_code_invalid` | Exchange and security code in the corresponding result |
| `directory_status_invalid` | Listing flag or its agreement with the presence of a delisting date |
| `listing_date_invalid`, `delisting_date_invalid`, `listing_interval_invalid` | Date syntax or delisting no later than listing |
| `identity_ambiguous`, `identity_missing` | Multiple matching directory records or no match for a main-board row |
| `weekend_listing`, `evidence_outside_listing` | Weekend listing or daily evidence outside the security lifetime |
| `daily_date_mismatch`, `daily_duplicate`, `daily_empty` | Wrong slice date, repeated code within a slice or empty slice |
| `daily_basis_invalid`, `daily_volume_invalid` | Unadjusted basis or integer share volume |
| `daily_flags_invalid`, `suspension_conflict` | Invalid trading/ST flag or evidence contradicting a halt |
| `price_invalid`, `ohlc_inconsistent` | Invalid positive decimal price or open/close outside the low–high range |
| `amount_invalid`, `amount_volume_inconsistent` | Invalid decimal amount or amount outside the exact low/high times volume bounds |
| `turnover_invalid` | Invalid decimal turnover or nonzero turnover with zero volume |

### Volatile transport progress

The final `--execute` JSON can include `source_progress` for each source
attempt. The attempt number and parent-observed outcome are separate from
`last_observation` (the latest verified non-terminal marker, or null).
It holds only a stage, a stage-local expected page and the number of
data-query calls **started** in that attempt. An observed cleanup marker
appears separately as `terminal_observation` and never replaces the
last working stage:

| Role | Page |
|---|---|
| `resolve_connect` or `login` | 0 |
| `calendar` | 1 |
| `security_directory` | 1 for a selected ETF; at most 16 for the full directory |
| `selected_etf_daily` or `all_a_date_slice` | 1 |
| `terminal` | 0, SDK cleanup/finalization has begun; not completion |

The child emits a marker before each operation on the already existing
stderr pipe. Normal Python and native stdout/stderr are discarded; the
original stdout pipe still carries only its length/identity/digest-checked
payload. The telemetry pipe is capped at 4 KiB at the source and checked
against that limit again at the parent. It accepts only complete bounded
ASCII frames without arbitrary text, date labels, symbol names, addresses,
credentials, hashes, prices or exception strings. A torn marker on
timeout is ignored; prior safe observations remain visible. No progress
marker is written to the market store or persisted in acquisition receipts.

For an `invalid_page` result, a known cause is reported only as a fixed
`page_issue` enum: unverifiable or mismatched SDK method/session identity,
unverifiable or mismatched SDK page index/capacity, a non-advancing page
or inconsistent advancement result, missing row container, row-count
overflow, unavailable continuation, or the page limit. The optional
`failure_site` is the role and attempted page from the last validated
query-start marker. Attribution requires the complete startup and
data-call sequence, a cleanup marker consistent with the final SDK call
count, and a compatible page issue for that role. In particular, an
advance-only issue cannot implicate a nonpaginated date slice or ETF
query. The read-only telemetry check allows an independent calendar
followed by full-directory pages then bounded all-A slices, or the
calendar followed by selected ETF identity/daily pairs, without assigning
or showing which ETF a call represents. Weekdays set only an upper bound
on possible open sessions (not a claim about holidays or actual opens):
a weekends-only range can produce only calendar activity. Data markers
and any observed cleanup and final counts must fit one possible schedule,
which can end early. Impossible or conflicting frames discard the
attempt's telemetry. For a successful attempt, the validated capture
also fixes the directory pages and open slices actually required. Any
observed sequence inconsistent with that exact schedule loses that
attempt's telemetry, not the verified transfer, counts or coverage.
Earlier failed attempts are unchanged. A plausible fragment may show
an observation but cannot attribute a failure; missing progress does not
invalidate a transfer. Neither field displays the
actual echo or unknown exception strings. These checks refer
to SDK result state; in particular, the all-A route itself sets a local
page and capacity in the SDK, not a page/date echo from the upstream
service. That route's query date is checked against returned row dates
instead.

Use the last observation to locate the next diagnostic step, **not** to
infer which network requests reached the endpoint or how many pages
arrived. Even a terminal marker followed by timeout has no completed
transfer.
`transferred` means the child returned a full verified transfer envelope,
not that normalization, coverage or permission passed. When no final
count is available, `requests` remains null; neither progress nor partial
stdout can publish anything. The same asset-specific collection budget,
anonymous endpoint, source scope, SDK and permission boundaries apply.
