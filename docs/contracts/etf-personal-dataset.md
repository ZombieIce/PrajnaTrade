# Fresh local ETF dataset intake and Development freeze

The [member-file layout](etf-history.md) changes no cut or permission.
A live PersonalDatasetView can call `for_scoring(start, end)` then
`member_observations(**selection)` for sorted admitted cells including
the selected warmup. The operator retains the view, checks current rights
and validates receipt clocks and values. Missing indexes fail closed.
A converted legacy source resolves its exact handoff binding inside this view.
No new dataset registration or cut is needed for an existing frozen source.
The [offline organization operation](etf-history.md#offline-organization-of-one-existing-named-freeze)
creates a separate binding to the exact original snapshot. An inherited
subset can use that parent layout after checking its own scope and cut.
A narrowed scoring window does not replace the original binding.
The standard `observations` route still serves existing studies.

Use an independent, fresh workspace initialized by `prajna-setup` with its
own default private `PrajnaData`. This workflow does not open, upgrade,
migrate, or reuse other workspaces' studies, grants, freezes or results. It does
not change the existing grant-bound commands in their original workspaces.

For a target revision declaring the `source` extra, fresh managed setup or
an explicit upgrade with a supporting setup runner installs and records it
alongside `ml4t` from the same lockfile. Repeating init at the same recorded pin
preserves its original extras. The pinned BaoStock
client is a dependency, not permission to access or retain market data.
Do not add it manually to a previously recorded environment: package
verification still requires an exact match.

1. Preview coverage with the ordinary `prajna-data etf-history --preview`
   first. With source permission for private local research, execute the
   exact requested symbols and dates using `etf-history --execute
   --personal-research --dataset NAME`. This action binds the named source
   to the active managed workspace and its exact native version, retaining
   the source receipt, contents, scope and rights. It does not create a
   study Grant, place prices in a Discovery worker or silently select a cut.
   Existing archive state cannot be used to bootstrap the dedicated
   workspace. A retained authorized source can be reused without a new
   transfer; the intake and initial freeze are distinct.
2. Use `prajna-data etf-dataset --name NAME --warmup N` with exactly one
   `--discovery-end YYYY-MM-DD`, `--holdout-years N`, or
   `--discovery-percent P` (including 70). A new family may instead explicitly
   select `--explore` for in-sample use of already available history. This
   selection reserves no new Validation dates. It cannot remove an existing
   boundary or authorize Validation evidence. The confirmed choice, warmup
   and Development dates are bound to the cycle. Factor and Discovery results
   carry `in_sample: true` and the actual interval used. Check the actual visible
   warmup/Development window and its available name and source version.
   Repeat the exact choice with `--confirm PREVIEW_ID` after the operator
   confirms it. A short/no-anchor window that cannot form a usable cut
   remains partial; the command never reads price payloads or runs a
   strategy. An exact repeat returns the same frozen Build, without
   changing the cut or protected dates.
3. Source withdrawal is explicit:
   `prajna-data etf-dataset --name NAME --withdraw-source` (resolve an
   ambiguous source before taking that action). It blocks all versions using
   affected source shards without deleting evidence or reopening dates.
   A protected Build/cycle, missing pin, changed source, or invalid
   workspace prevents data issuance. Dates outside Development and warmup
   never go to the scoped view. Use the approved Discovery execution
   workflow; having a dataset is not proof that a strategy can run or an
   entitlement to Formal Validation or Shadow Live.

The managed origin keeps the confirmed freeze's identity independently
of the market cycle and its pin. Missing or conflicting commitments stop
both reuse and another freeze, even if the last market record and its
pin are both lost. A source withdrawal is committed locally before its
receipt and checked before any named archive reuse or refresh; affected
symbols and dates remain blocked under another name. Do not repair either
record by recreating it from a preview. An interrupted freeze stays closed
unless the exact confirmed pair of cycle and pin is already intact. A
missing origin with an existing dataset directory or remaining freeze pin
does not return the lake to the legacy grant or Build workflow. If an
interruption leaves a record absent or inconsistent, stop and retain the
workspace for diagnosis; a retry must not clear a pending withdrawal or
freeze. These checks detect incomplete local restores; there is no
independent external witness that proves a
coordinated rollback of all local state has not occurred. An archive-only
custody operation is not permission to register or use a withdrawn source
for Discovery.

An explicitly installed, hash-bound setup generation in the same physical
workspace can resume the original named dataset using its original owner
identity and data lake. The complete strict generation chain must prove
that owner; a missing or altered predecessor, a different workspace or
lake, or missing or expired source rights does not qualify. The upgrade
does not rewrite the origin, source receipts, withdrawals or existing
freeze. A new preview still computes missing windows from verified custody.

The first confirmed personal dataset fixes one protective boundary for the
physical lake. Another independently registered, authorized basket can inherit
that boundary: repeat the normal `etf-dataset --name OTHER --warmup N
--discovery-end DATE` preview/confirmation flow. For an in-sample family,
inherit `--explore` with the same effective end. Otherwise use the founding cutoff (or
its actual last Discovery session if the first split used a percentage or
holdout years). Do not calculate a second 70/30 split. Every basket must use
the same warmup count, original archive interval and exact archived versions
of the securities shared with the founding basket. A disjoint basket cannot
prove that lineage here and is refused rather than granted access. Its own first eligible
session, coverage, Build, data version and results remain independent. The
last Discovery session and the entire Validation calendar must match.
A mismatch, a changed source under an existing frozen name, or a missing
commitment is an error; it must not advance the index. Repeating an exact
recorded selection reopens it without changing any pin.

The managed origin binds the latest member of the content-linked cycle index;
each member retains its own pin, and each successor names the founding cycle.
One missing link stops the family; a new basket cannot recover a damaged
index or confer source rights. The first basket remains independently
reopenable. This mechanism does not reclassify previously observed data as
blind or enable Formal Validation.

### Independent history availability and registration (#457)

For an exact original named frozen archive (not a parent-window `date_view`),
use `etf-history --preview --personal-research --dataset PROPOSED_NAME
--version PARENT_SOURCE_VERSION --symbols CODE... --start ORIGINAL_START
--end ORIGINAL_END --independent-history`. This only checks metadata for a
potential equal or narrower basket under the same current owner and source,
exact shared shards, original fixed cut, 120-session warmup, and untouched
protected calendar. It reports effective first session, first scoring session,
calendar counts relative to the parent, per-field gaps including normal-status
zero-volume placeholders, and preceding limiting members. A planned window
with unresolved facts is explicitly partial in metadata coverage. It does not
check market payload bytes or prove runtime layouts, execution, or a real result.
The preview itself registers no source, Build, freeze or dataset, and grants no
read authority. Complete coverage produces an exact confirmation identifier;
partial coverage does not. The independent path accepts a separate explicit
`--offline --confirm-independent-history PREVIEW_ID`, as described in
[ETF history](etf-history.md#independent-history-within-one-original-frozen-archive),
not ordinary execute or offline-subset intake. Confirmation registers only the
new source, after which the usual `etf-dataset` preview and confirmation freeze
its independent window. Existing ordinary offline subsets still inherit the
parent's first session. A parent's organized frozen columns are not evidence
for earlier sessions; the independent view checks the original admitted
member-file ranges or dated partitions. Actual registration and earlier-window
use require a managed installed candidate and current source permission.


### Personal Validation operator transaction boundary

A current personal candidate may reuse the exact original data reference
after a verified same-workspace installation change. An old data owner
reference is not an old grant. Every personal authorization, reservation,
and report requires the actual current Data custody for that exact
reference, including same-owner sources. The current installed runtime
and a new explicit grant remain independently bound.

`ObservedStore.stage_reserve` and `stage_publish` are trusted internal
staging primitives, not public authority or standalone commit operations.
For a personal candidate the supported operator caller must hold the exact
current Data lease, stage inside its own SQLite transaction, complete the
final Data and authorization checks and commit **inside that same live
lease**, then release resources. An error before publication rolls back;
an ended scope, an expired/revoked source or a caller-provided indication
of consent cannot substitute for live custody. Do not expose these
primitives to external callers or defer a transaction commit beyond the
checked scope. Arbitrary trusted manual SQL transactions are outside the
contract: a caller that stages while valid, exits that scope and then
manually commits may retain a usage record; the primitives do not claim
to prevent such unsupported commits. Use the managed operator path.

For personal named Validation, `report --receipt` verifies the stored
receipt, candidate and current Data registrations under the original
source locks. The exact child and original parent, Builds, cut, owner,
withdrawals and deadlines must still match. Viewing issues no read
authority and makes no claim about replayability of archived market
payloads. A run retry and publication still use full source custody.

One named run may cross multiple source locks and authorization transactions.
Each admission still reads the committed handoff, current source manifests,
content-addressed receipts and Build. A matching receipt, field evidence id,
version, purpose and source envelope allow reuse of the authenticated readback
time and earliest deadline. Check both against the current clock. A new
command verifies the evidence again. The original field summary is derived
from those same authenticated cells. Publication still compares independently
reconstructed cells against their contract.

A previously verified Development assessment is identified by the lake,
source and complete frozen record. Independent historical coverage uses
the exact selected members, fields, cutoff and original calendar. Recheck
the registration, shared protection and Build at every admission. Never
use either result to authorize or assess the Validation window.

The common Data reader identifies complete partitions and their digests
together. For an authorized Validation price projection, prepare the selected
members and columns in memory under one live check. Check again immediately
before every manifest read, before every price or status read, and after
verifying its decoded cells. The supplemental volume path keeps its own
source and column checks. Any failure aborts the projection.

During one replay, a fresh database read may reuse identity verification
only for the exact same candidate key, fingerprint and serialized bundle.
Grant, use, revocation, owner and completion checks remain live. The
restricted reader indexes each admitted daily version once per projection
and rechecks manifest bytes for every dated object. For member sources the
reader binds the original supply receipt and member indexes. It checks the
physical handle before each positional read, verifies the footer and every
admitted chunk digest, and compares values and capture times to field facts.
Mixed archives must satisfy each declared format independently. Development columns cannot
supply the protected interval.

A direct child and its original parent under the same locks may share
one current origin observation per checkpoint only if both have the same
workspace, owner, lake and source kind. Each still checks its own deadline,
withdrawal scope and source bytes. The directory, origin and two file
bindings are compared with admission at every check. Changed bindings
reject the read. For independent histories the supplying registration may differ
from the founding freeze. The original schedule, supplier and exact parent
freeze must first pass full admission. Each checkpoint also reopens that
supplier and compares the registered bytes and physical binding. Missing
proof of eligibility retains the individual checks. Layout-specific views
also retain individual checks. Full source checks still apply at admission
and before transaction commit.

The real simulation admission and Shadow Data and account permissions
continue to require separate approval. Prior usage remains unknown where
unrecorded; passing invented fixtures is not real data or deployment
acceptance.

### Whole-window price Discovery on committed frozen columns

For ordinary price Discovery on one uniquely resolved, already frozen dataset,
use `prajna-discovery etf run --dataset NAME --strategy ID --run NEW_RUN`.
The execution view opens once and supplies the plan, projection and three
independently calculated ledgers. The receipt retains the plan ID. An explicit
`--preview-id` must match even when its value is empty. Never discard a stale
ID and retry. Grant runs, dividend modes and Validation evidence still require
a preview ID. Intake and first-cut confirmations are unchanged.

An optional preview and a subsequent run acquire separate leases. Each verifies the current owner,
installation lineage, source and parent headers, registration, withdrawals,
deadline and protected boundary. No lease or permission crosses confirmation.
For a real-source named freeze with matching layout link and commitment, the
plan binds the layout digest and publication state. An intact recorded Build,
exact selection, calendar, complete coverage (including confirmed halts) and
frozen evidence identity permit a metadata-only preview. Execution rederives
the full facts, checks the frozen binding and reuses those facts only for the
identical selection within that lease. Actual reads still check the authorized
ranges, times and integrity. Each scoring window has its own assessment.

An independent history binds the sorted evidence digest at intake. A price
view verifies that digest on admission. Later lookups of the original member
layout in that same lease reuse only this verified digest for the exact
source, full selection and calendar. They recheck the parent, Build, current
rights and protected dates. The projection retains its own evidence order.
No result or permission is reused by a later command.

For an existing strategy without extra requirements, only the in-memory
calculation inside each of the three accounts can use narrower checks.
The parent checks the live scope and deadline, private directory and control
identities, original control contents and withdrawal entries around decisions.
A previously recorded withdrawal retains full checks. A withdrawal waiting
for the lock takes effect when committed. Storage access, ledger boundaries
and publication retain full checks. The strategy worker receives only the
permitted decision input. Temporary installation changes that never affect
in-memory work and disappear between full checks are not continuously
monitored. A detected control failure blocks publication, including a saved
strategy failure. The publisher rechecks the installation and package.
This does not grant Validation, change dividend handling or rewrite prior runs.

### Run a new strategy on part of a frozen dataset

For a direct `run` or a matching `preview` and `run` pair, use
`--dataset NAME --score-start YYYY-MM-DD --score-end YYYY-MM-DD`. Both dates
must be distinct, ordered, inclusive sessions on **that dataset’s** frozen
Development calendar. No snapping to a neighboring trading day and no
crossing into Validation. The preceding compute-only prefix has exactly the
frozen warmup length; it can include previously scored Development sessions
but cannot borrow history from another basket. Insufficient usable coverage
blocks the exact request rather than silently shortening it. A confirmed halt
with a previous mark is not a new price or execution opportunity.

The candidate and both controls start with the configured cash and zero
positions, not the holdings at the same date of a prior run. Lots, fees,
execution and dividend policies stay unchanged. The receipt identifies the
parent frozen version, the selected sessions and the starting rule. Use a fresh
run name and, if confirming a preview, an ID for the exact bounds. Omitting both dates
keeps the original full-dataset operation and its existing receipts. This
method neither re-cuts data nor restores an old research grant. A requested
strict dividend result still needs strict evidence for the actual dates.
The manual installed [synthetic rehearsal](../../tests/acceptance_etf_scoring_window.py)
checks a 120-session prefix and exact day-by-day NAV, cash, holdings, fills and
costs for each ledger. It is not acceptance of a real strategy or data window.

### Recover and compare saved Discovery results

In a new session in the same managed workspace, use
`prajna-discovery etf resume --dataset NAME [--run RUN]`. This is a
read-only lookup. The command checks workspace ownership, current source
registrations including the independent parent, withdrawals, expiry, frozen
scope, Build and receipt integrity. It can display an intact saved result
without opening market inputs or running a strategy. An earlier workspace
registration is flagged on stderr. This does not certify the original runtime
or the current condition of the underlying prices.

Add `--verify-inputs` to repeat the original source metadata and field
evidence checks. This neither scans every price nor runs a trial. Ordinary
lookup and detailed verification both reject unavailable viewing permission
and damaged results. To recalculate, use `run` and a fresh run name. Preview
is optional for ordinary named price studies.
Compare two parameter variants within a basket using
`etf compare --dataset NAME --run RUN_A RUN_B`. Compare **different**
named baskets using repeated `--dataset-run NAME/RUN` and, optionally,
`--format html`. Both receipts must pass their own current source checks
and demonstrate the same frozen origin, effective candidate frequency,
costs, return basis and compatible scored calendars. A common interval
is rebased on prior saved NAV (or initial cash at the original start);
holdings and cash are not reset. It is not a per-asset attribution or a
new backtest. A price-only receipt does not establish total return.

### Scoped source calls in a single intake

During one named history command, a previously recorded native calendar table
can substitute for a second request with the exact same date bounds, provider,
adapter and calendar semantics. The complete directory record for an exact
symbol can likewise be reused within that command. Each retained capture
identifies the exact original private version and capture checksum for reused
components. Reuse does not turn a directory observation into historical
publication evidence and does not fill missing rows or infer closed days.

The operator still uses confirmed listing dates and verified archive coverage
to plan remaining windows. History rows are requested per missing native
window, serially, with the original pacing and worker/login boundaries. The
first source failure still stops the command, leaving completed windows
available for a later authorized continuation. Reported source counts exclude
borrowed components. No new session reuse, retries, retention permission,
market-data publication, or access for Discovery workers is introduced.

### Ordinary dashboard price sample

In the dashboard integration candidate, select the existing fixed-basket
personal history by name with the ordinary paired sample. Use the original
private example directory outside the research workspace.

```sh
prajna-shadow dashboard --tracking --serve --follow-published --workspace "$WORKSPACE" --dataset "$NAME" --price-sample "$EXAMPLE"
```

The name must resolve to one directly registered personal member publication
with an explicit in-sample cut and no protected sessions. The legacy ordinary
archive retains its own version, receipt and archive reference. Do not combine
these selectors. The current scope is the fixed example's first month.
The example uses initial sample lots and cash, never assumed opening fills.
Only previously closed sessions can advance the example. Extensions must
preserve all prior source references and calendar dates under the same name,
start date and members. A closed weekend adds no marks. Only the original
month's sessions may enter either ledger from a batch that crosses a month.
Corrected or withdrawn sources require review. A quote never releases data
rights or authorizes a trade. Recheck rights after public quote refresh and
before each journal append. This is independent of any formal account,
forward decision or Validation permission.
