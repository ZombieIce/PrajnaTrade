# Minimal ETF initialization (#225)

## Start with ETF codes and dates

Use the installed operator CLI from a trusted platform environment. No
strategy, supplier file, checksum, catalog or main-board download is needed.
Install the [optional source extra and read its limits](acquire-daily.md)
before an authorized network request. A dry run from an empty workspace:

```bash
ws=$(mktemp -d)
ws=$(cd "$ws" && pwd -P)
funds() {
    prajna-data minimal-etf --workspace "$ws" \
        --symbol 511260 --symbol 513300 --symbol 518880 \
        --start 2024-04-29 --end 2024-04-30 "$@"
}
funds --preview
```

This pins the same plan as `acquire-daily --asset etf --profile minimal`
for those symbols and dates. Both dates are required and inclusive,
through yesterday in Shanghai. Select 1–16 distinct supported ETFs and
at most 366 calendar days. These three ETFs cost an estimated seven
data queries per attempt (calendar plus identity and history per ETF),
not a market directory. Preview makes zero requests. `--check-isolation`
only probes local worker isolation on native macOS.

**When only one source attempt is authorized**, run
`funds --preview --no-retry`. Confirm `estimate.attempt_limit: 1`, then
only if authorized run `funds --execute --no-retry`. Include the flag on
both commands; preview does not persist execution settings. This permits
one serial session (35 s worker timeout) and **no second worker or
backoff** after a disconnect or timeout. An exact cache hit needs no
worker. This is not a one-query limit. It neither changes the data
plan ID or archive binding nor provides permission. Without the flag the
default remains up to two attempts. This option is only for source
previews and executions, not offline reuse, file/version reads,
isolation checks, synthetic inputs or the generic `acquire-daily` command.

- **Access:** Check the plan, source terms, limits and authorization
  including [the ETF transport retry policy](acquire-daily.md). Only
  then replace `--preview` with `--execute`. No archive by default.
  A validated transfer without retention rights exits 3 with
  `partial / archive_permission_required`. Only the operator sees
  per-code first/last dates, missing, zero-volume and suspended dates
  plus units and the acquisition summary. No raw rows, source response
  hashes, receipts or version. No verified transfer means no per-code
  coverage. Report a source pause or partial result; do not loop.
- **Publication:** Only with independently verified rights to archive
  the SDK results, normalized data and receipts, also pass
  `--archive-reference <nonsecret-license-id> --confirm-private-archive <plan_id>`.
  The ID is from that exact preview, not a license. No daily rows
  leaves a partial report, not a publication. On success, the operator
  reads the newly pinned version (or a verified exact reuse) to produce
  `securities` below. `receipt_id` identifies the unmodified acquisition
  receipt, not this additional display. `recorded` can include gaps.
- **Offline:** Repeat the same request and valid archive pins with
  `--offline` instead of `--execute`. An exact hit verifies the original
  acquisition with zero requests; a miss stays partial, damage is
  rejected. For a subset, use the separate `--version` read below.
  Do not mix acquisition and local file/version options. Source rejections
  use [bounded error codes](acquire-daily.md) with stage `minimal-etf`.

### Offline synthetic acquisition and handoff

From the checkout, use the function above and the existing
[invented SDK response](../../examples/sdk-daily-synthetic.json). The
test digest and grant below are **synthetic only**. Do not substitute
them for real permissions. No provider is contacted.

```bash
fixture=08b77a51cf1f23cab5a49cb39b33160a00664087b523837e7c1c7b9fe0954e16
sample() { funds --synthetic-sha256 "$fixture" "$@"; }
plan=$(sample --preview | python -c 'import json,sys; print(json.load(sys.stdin)["plan_id"])')
approved_sample() {
    sample --archive-reference fixture-v1 --confirm-private-archive "$plan" "$@"
}
approved_sample --execute --synthetic-sdk examples/sdk-daily-synthetic.json
version=$(approved_sample --offline | python -c 'import json,sys; print(json.load(sys.stdin)["version_id"])')
prajna-data diagnose --workspace "$ws" --version "$version" \
    --symbols 511260 --fields etf_close --purpose decision
```

Expect six synthetic bars and a single version for all three funds,
not historical decision-time evidence. The tests also remove quotes,
inject a suspension and a reported zero, and reject incompatible units,
foreign identities and damaged evidence. The implementation reuses
#319 acquisition and #224 publication and reads, adding the missing
per-fund coverage handoff, not a new adapter, cache or dependency.

## Offline local import

Use the operator CLI without a strategy or network. Start with an **invented
sample** from the checkout. The dates, prices and statuses below are not
historical claims about the named ETFs.

```bash
ws="$(mktemp -d)"
ws="$(cd "$ws" && pwd -P)"
prajna-data minimal-etf --workspace "$ws" --symbol 511260 --symbol 513300 --symbol 518880 \
  --file examples/minimal-etf-synthetic.json --sha256 751e9e68e1733e88c8e82dff83e125b1565ca04f7ea6c04fde8d34bccc4ec5ea
```

Save the returned `version_id`. To inspect just one ETF offline without
the original file, replace `<version_id>` with that digest:

```bash
prajna-data minimal-etf --workspace "$ws" --symbol 513300 --version <version_id>
```

For the full report repeat all three `--symbol` arguments. Same selection
and pinned version yield the same report. A missing symbol or damaged
version fails; no fallback to a different version or source.

## Read the report

| Synthetic ETF | First through last quote, Nov 2026 | Missing daily rows | Reported zero volume |
|---|---|---|---|
| 511260 | 24–27 | 26 | 25 |
| 513300 | 25–25 | 24, 26, 27 | none |
| 518880 | 27–27 | 25, 26 | none |

- First/last quote and zero-volume dates count actual rows, including
  unsettled reports. First/last **settled** quote is separate. Null endpoints
  mean no corresponding rows. Endpoints do not imply contiguous coverage.
- Missing dates are absent rows on **settled open sessions** of that ETF's
  exchange in the package calendar, from listing inclusive to delisting
  exclusive. A calendar starting after listing leaves earlier history
  unassessed (see `calendar_starts_after_listing`). No extension beyond the
  supplied interval. Nov 30 at collection (15:30 Shanghai) is not settled;
  [ADR 0006](../adr/0006-v2-calendar-migration.md) uses the 15:31 convention.
- Nov 26 is missing across the pool. Explicit whole-day suspensions are
  shown separately and may coincide with absent rows (513300 on Nov 26)
  or zero volume. No evidence of suspension is not evidence of trading.
  This is a coverage report, not a price projection or permission to trade.

## Supply a local package

Follow the [daily import contract](daily-import.md) including archival
rights, independent checksum, contiguous calendar, statuses and collection
time. On manual real/replay `--file` imports also supply `--source <expected-id>
--license-reference <archive-id> --expect-data-kind <real|replay>` from the
independent operator record. Omit
these and the checksum with `--version`; `source_assurance: declaration_only`
is not an acquisition or rights certificate. Request the calendar from
listing where available. For initial import
supply **exactly** the selected ETFs, one declared source per package. An
extra security rejects the package before archival. A pinned read may select
a subset of any previously published daily version. Do not combine providers
before import: the parser checks the declaration and internal consistency,
not the supplier's truthfulness. No cross-source reconciliation is implied.

Reuse #224 to reject adjusted prices, inconsistent OHLC and invalid units
before publication. Volume is fund units, never lots. For the first sample
bar 100 units × CNY 100.000–100.002 bounds CNY 10000.10. Replacing volume
with one lot without conversion fails. No tolerance, rescaling or gap fill.
On error check the reason, correct the package and verify its new digest.
`recorded` does not certify market data, PIT availability or Validation.

With the current checkout installed, run
`scripts/test.sh tests/test_v2_minimal_etf.py tests/test_v2_acquire_daily.py -k minimal -q`
for focused offline synthetic checks. Real local, online and human acceptance are separate.

## ETF-only consumer handoff (#355)

Use the installed operator commands above to produce **Minimal acquisition**
version IDs, not manually imported packages, a catalog, a Selected Standard,
a transient response or a receipt ID. No stock market request, key or new
collector is needed. Check current caller/workspace, purpose, source terms,
private retention and reuse rights independently **before every operation**.
If unavailable or revoked, stop. A matching ID is not proof of current rights.
The operator supplies the current non-secret archive reference and expected
evidence kind. Never copy these examples' fixture grant to a real request.

Continue the offline synthetic acquisition above with its `ws` and `version`:

```bash
handoff() {
    prajna-data init-packs --workspace "$ws" --etf-symbols 511260 513300 518880 \
        --start 2024-04-29 --end 2024-04-30 --expect-data-kind synthetic \
        --archive-reference fixture-v1 "$@"
}
handoff --publish-etf "$version" --preview
# After checking scope, gaps, units, clock basis and versions, use the returned plan_id:
handoff --publish-etf "$version" --execute --confirm-private-archive "$plan_id"
# Save the returned etf_handoff_version (not plan_id):
handoff --etf-handoff-version "$etf_handoff_version" --offline
```

For two adjacent daily shards replace `--publish-etf "$version"` in **both**
commands with `--publish-etf "$day1_version" "$day2_version"`, acquired separately
for each day. A version may cover one or more selected funds. Select 1–16 funds
and 1–64 distinct immutable Minimal versions (each ≤366 calendar days) with one
source convention and grant. The plan binds the inclusive requested interval,
funds, kind, reference and exact unordered set of IDs. Execute archives only the
verified reference receipt. No price copies, silent acquisition, repair or new
authority. Report the producer's initial transfer separately from exact reuse
(`requests: 0`, `reused: true`); the handoff itself is always offline.

- Overlapping windows for one fund, incompatible identities or calendars,
  incorrect grants, source/kind changes and failed hashes are errors (exit 2).
  Restore the exact authorized evidence or explicitly preview a replacement.
  An old receipt never switches to a later version.
- Uncovered calendar intervals by symbol, missing daily fields, or insufficient
  settled observations yield `partial` (exit 3), gaps and no handoff ID. Only
  authorized missing inputs should be acquired. A reported zero is not an
  absent row; a status-only suspension is not a price. Inspect each shard's
  `securities` and `etf_coverage`. The calendar is not a union of quote dates.
- A successful publication pins the shards and their actual receipt clocks;
  it does not establish historical availability, complete listing history,
  decision readiness, formal eligibility or the joint Standard gate. Keep all
  private reports local. For a separately authorized subset inspection use
  `minimal-etf --version <daily-version-id> --symbol 513300`, not a narrowed
  replay of the handoff.

**Shared trusted consumer contract** for Build (#226) and incremental planning
(#229), using the caller's independently approved roots and inputs:

```python
from prajna_core.data.etf_handoff import read_etf_handoff

receipt = read_etf_handoff(
    roots, etf_handoff_version, symbols=["511260", "513300", "518880"],
    start="2024-04-29", end="2024-04-30",
    expected_data_kind="synthetic", archive_reference="fixture-v1",
)
pins = [(s["version_id"], s["interval"], sorted(s["securities"])) for s in receipt["shards"]]
```

Revalidate the exact scope before using the chronological pins. The contract
returns references and checked coverage, not a read grant or raw rows. Consumers
must enforce their own field, time, purpose and projection limits; changes require
a new immutable publication. The handoff neither builds a strategy nor scans
for revisions. Run `scripts/test.sh tests/test_v2_etf_handoff.py -q` for
synthetic cross-shard, authorization and corruption/recovery controls.

### Three-ETF field-time rehearsal (#225, synthetic only)

A native Minimal synthetic SDK capture scoped to a nonempty subset of
511260/513300/518880 can carry a synthetic `field_evidence` member next to
its calendar, directory and bars. The entire three-ETF basket also works
as one capture. It remains part of the same preview/confirmed capture digest.
There is no extra input flag, trusted real-source claim, or research grant.
Real SDK responses, other source scopes and ordinary imports do not support
this member. Existing captures without it keep the old format and behavior.
See [the acceptance fixture builder](../../tests/test_v2_etf_field_evidence.py)
for complete examples.

- `schema` is `synthetic-etf-field-records-v1`. Each record refers to exactly
  one normalized symbol, session, field and exact value/unit digest (canonical
  JSON of `{"value": ..., "unit": ...}`). It carries a Shanghai-session economic
  time and a synthetic release record with kind, basis and inclusive bounds.
  A source revision has a new revision label and a predecessor record digest.
  Source claims against an absent cell, duplicate claim or mismatched value
  are rejected. Operational archive permissions and plan confirmation remain
  independent; no archive grant means no evidence receipt.
- `exact`, `contemporaneous_bound`, `exploratory_assumption` and `unknown`
  are different assertions. The upper bound of a contemporaneous capture need
  not assert any lower bound. An interval crossing Shanghai 15:31 cannot prove
  timely availability. A verified economic time or proven publication lower
  bound after cutoff, or a withdrawn value, is diagnostic only (L4). A late
  exploratory assumption is unqualified, not proof of lateness. An on-time
  correction does not qualify without verified
  predecessor lineage. A current capture alone is not historical evidence.
  L1 and L2 describe only synthetic scenarios; L3 labels an explicit invented
  publishing assumption and is exploration-only. Missing rows, missing fields,
  zero volume/amount and present-but-unqualified fields are separate.
- The immutable `field_evidence` object is inside the existing acquisition
  `receipt_id`. Its `field_evidence_id` is the digest of that object; pin it
  together with the receipt and exact `version_id`, capture/package digests,
  plan, scope, license and rule. It contains no raw prices. Reopening the
  original capture verifies the same evidence body, never a newer version.
  The source-specific bounds and revision claims are retained, not merged
  into the existing bar or status timestamp.
- The separate `field_evidence_observation` in each receipt records when the
  local SDK capture was read and received (one local operation) and when the
  authorized publication readback actually completed. The latter is an upper
  bound: the first instant the version could be queried is unknown. Offline
  recheck emits a new observation without replacing the original. Receipt,
  queryability observation, file timestamps and row dates never establish
  historical market availability. No same-session system replay is proven.
  Synthetic evidence expiry/revocation limits the observation's assessment;
  neither a historical classification nor an archived cache overrides it.

A future #355 consumer can verify a pinned operator receipt, compare its
field evidence digest, recompute the evidence against the exact authorized
native capture, and bind those references without copying market rows.
It must independently recheck permission, revisions, coverage and purpose,
never rely on an observation receipt as a grant. This rehearsal does not
change #355 publication, Build, cycle, label, Discovery or downstream
eligibility. It does not verify real market publication or licensing.

### Publish the field evidence references separately (#355, synthetic only)

For the three-ETF synthetic field rehearsal, use the existing
`prajna-data init-packs --publish-etf` preview and confirmation with two
additional options:

```bash
handoff --publish-etf "$version" --etf-evidence-purpose field_evidence_review \
    --etf-field-references "$version:$receipt_id:$field_evidence_id" --preview
# Repeat with --execute --confirm-private-archive "$plan_id".
handoff --etf-handoff-version "$etf_handoff_version" \
    --etf-evidence-purpose field_evidence_review --offline
```

The three IDs come from the same native synthetic Minimal acquisition (not
from the ordinary import, Review Build, or an external JSON injection).
Pass one triple per exact native version; order does not affect the plan.
The basket can be represented by independently acquired native synthetic
captures split by day and/or symbol. Each capture carries only its own
calendar, directory, bars and field evidence; it has its own bound archive
receipt and version. A complete handoff still requires the same outer three
ETF codes and full date coverage per ticker. Missing ticker or date coverage
returns a partial result. Same-symbol overlapping captures, discordant
calendars and identities are rejected, not resolved by the latest capture.
The same fixture archive reference, interval, and three ETF codes are
required for offline readback. Do not resupply or substitute references on
offline reads. The explicit purpose selects the new
`etf_field_evidence_handoff_v1` scope. It cannot serve as the old Review
handoff, an increment or an ordinary Build source. Only the separately
authorized, owner-local synthetic [Research Build](daily-build.md) may read
its approved physical partitions. A bare version reference or legacy Review
does not grant research access. The normal Research Build does not issue a
#227 cycle. The separate cycle-only reference and authorized
[fixed cycle path](daily-cycle.md) do not dispatch work or expand real-data
permissions. A legacy handoff cannot be opened with the new evidence purpose.

This publication writes only a reference receipt. Its `field_evidence`
entries bind the exact native version, acquisition receipt and evidence
object digest, rule, source, permissions, Shanghai decision clock and
actual system clock observation. The original raw observation clocks are
unchanged. Per-shard summaries separate physical missing rows/fields,
zero and reasons for observations present but historically unqualified.
Physical coverage gaps still yield a partial result; a time-unqualified
observation does not silently change physical coverage. The objects and
history are not copied, merged or replaced by newer receipts.

Each offline read rechecks the trusted acquisition receipt, source, scope
and current synthetic evidence-use permission before opening native
payloads, then rederives the pinned evidence from the exact capture. A
missing or corrupt referenced receipt, expired or revoked fixture evidence,
or mismatched native capture fails without falling back to an older view.
The queryability timestamp remains the upstream observed upper bound,
not proof of earliest availability; the archive is an operator-controlled
integrity boundary, not a signature or an external entitlement service.
The release conveys no decision, research, formal Validation or Shadow
authority. The original permission to inspect an independently authorized
raw Review version remains separate from this synthetic evidence-use scope.
