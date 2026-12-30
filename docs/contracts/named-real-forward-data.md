# #418 · Real account-bound Data, internal phase owner and isolated synthetic phase contract

For the first named ETF tracking workflow start with [delayed daily mode B](#delayed-daily-simulation-mode-b).
The separate opening and closing controls below describe mode A. Its intraday
observations are outside the prerequisites for B. Neither mode automatically
switches to the other. See the [capability guide](../CAPABILITIES.md) for
installed evidence and outstanding real-world requirements.

The existing pending-account and read-only Data interfaces do not activate an
account. Internal, fixed Python activation/opening/closing functions now exist
behind the separate checked real phase owner, but no actual provider
entitlement or enabled real economic execution is available. The isolated synthetic
implementation is not a real provider or account and must never satisfy real
prerequisites. Reuse
[#417 personal Validation transaction custody](etf-personal-dataset.md#personal-validation-operator-transaction-boundary)
and the [forward timing contract](named-shadow-forward-timing.md); neither
provides new Data rights.

The separately admitted real account may request a read-only Data scope, not
approve execution. Data resolves the actual current B1 pending-account
authority, then binds immutable R/C/V/account, account identity and approval
digests, current owner/UID, original Validation report and source reference,
three-role market-member union (CASH is not a market input), original 15:31
Shanghai clock and warmup count. Role membership is not caller-selectable.
The scope is a request/reference identity, not authority. The pending-account
scope may not be promoted by a typed-looking dictionary, forged hash or
synthetic replay/drill evidence.

The detached grant correspondence check specifies the Data-authority
interface: a current, independently verified provider reference (permission
identity/expiry, exact account-scope digest, source version and calendar
digest), and a separately recorded explicit grant of that source/account
reference with unique approved ID, actor, actual approved-at and expiry.
The grant must not outlive the account or provider permission. Structural
validation alone cannot verify actual provider permission or account
custody. The account ledger, not Data caller parameters, is the single place for
the explicit grant and withdrawal. The source leaf has no account-module
dependency and the real provider entitlement/raw provenance hooks default to
hard refusal. A checked local reader exists; it cannot establish provider
rights or accept self-authored permissions. No production fake source or
new authorization database is installed.

The read gate opens A's R/original Data lease, then the independently held
forward (or historical) source lease, then checks the exact live account/grant
from the same A authority. Read-only metadata/phase snapshots acquire the
independent source scopes in sequence, without recursive R or original Data
lock. The separate economic writer keeps both the historical then forward
source scopes live through its same-account commit. It checks current source, scope,
grant/expiry and the account checkpoint before and after metadata disclosure.
Successful metadata disclosure is still not a market-value payload, activation
or signal permission. A grant writer may register a finalizer on the live
provider lease; A's last successful checkpoint invokes the source's explicit
same-thread, one-use finalizer while all source/A/account locks remain held.
Provider exit is cleanup only, never a later check that can fail after commit.
The unchanged synthetic Data path cannot produce these references.

## First forward day and historical warmup authority

The authoritative exchange calendar pins the **first** session D strictly
after the Shanghai dates of (i) original Validation end, (ii) admission,
(iii) account opening, and (iv) independently approved actual activation.
A pending account has no activation or D until the separate internal activation
operation validates and records all approvals. The first decision cutoff must fall within every
effective release/account/source/Data approval. A supplied day cannot replace
D. Select exactly the N sessions immediately **preceding** D from that
calendar; if coverage is short, wait for inputs rather than pick another
window, shorten N or count D. This history may overlap settled Validation
and pre-open-account dates; record actual intersection with the original
Validation calendar, never replace past use history. The authoritative
calendar/source producer must establish completeness; ordering and digest
alone cannot establish exchange sessions.

Warmup is a distinct independent Data purpose and approved source reference
(version/account/symbols/fields/exact dates/provider entitlement/expiry).
A single user decision may approve warmup and real forward, but record them
as separate authorities. Real forward or Validation grants do not authorize
this input. Read only that independent lawful version, never the protected
Validation store, original result prices, holdings or strategy history.
The implemented checked reader has no lawful historical provider configured;
source and phase tests use invented reference/fact evidence only. The provider must prove actual physical independence,
source rights, receipt and same-fact query—not merely a content-shaped hash.
Revoked, expired, absent, wrong source, any missing/excess date or unknown
timing remains HOLD. Historical inputs initialize indicators only, with zero
scored historical sessions, signals, orders or fills and unchanged prior
Validation use count.

For initialization, effective time belongs no later than its own session
decision cutoff; actual local receipt and successful same-fact query must
be chronological, complete and no later than first use and D's decision
cutoff (15:31 Shanghai). Receipt/query may be later than the historic
session: **do not forge a historical acquisition timestamp**, and do not
run a decision retroactively for that day. A current post-close read after
D's cutoff is not timely proof of D; next day recovery never backfills D.
The internal account/ledger integration derives these inputs from live recorded
permissions and packet verification, not detached caller metadata.

## Independent daily readiness check

No caller-supplied clock, market field or source body. With no independently
recorded/current forward grant (including no account, wrong identity, expired
or revoked rights), do not open a source. With a verified grant, a provider
lease may expose actual already-held observation metadata under the approved
scope; actual provider entitlement and provenance are currently unavailable,
so real use remains HOLD.
A source's live receipt and successful same-fact query proof must be timely:
opening observations effective at exactly 09:30 with receipt/readback no
later than 09:30, final close and decision observations by 15:31. A positive
latency on the actual opening fact fails that opening cutoff. Final close/
status cannot be an intraday latest quote mislabeled as terminal. Missing/late field names and distinct cutoff reason are visible in
Chinese. A checked previous input day is not an economic day; no current
account activation or economic ledger commitment occurs. Repeated calls are
pure, recovery is read-only and must never create a retrospective decision.
The actual lawful provider must independently prove source packet/fact/readback
equality, effective time and coverage, not merely digest shapes.


## One-day read-only availability (pending account)

`read_pending_real_forward_day` accepts exact account/grant identifiers and
one authorized observation date, never caller values or observation times.
It first checks both independent stored authorities, then reads each source
under its own A/original Data/independent source/account-check custody. The
history reference must bind the same calendar and exact immediately preceding
strategy warmup count. Both authorities are checked again before returning;
these sequential snapshots are **not** atomic authority for later account
persistence, and no activation or first economic day is claimed. Only the
currently observed date can return inputs; previous-day recovery or future
requests cannot generate an input decision.

The immutable `ForwardDayAvailability` identifies the account scope, calendar,
source versions, grant IDs, and separate opening, closing and warmup facts.
Each `ForwardObservedFact` has a field identity, exact decoded value and unit,
packet/fact/receipt/query digests and effective/actual receipt/actual query
instants. The checked local reader verifies stored packet and same-value
receipt/query relationships; an independently lawful provider and raw
provenance verifier are not configured. The narrow projection
checks fact identity, positive canonical unadjusted `CNY/unit` prices and
Boolean `flag` status, rejects contradictions, and represents absent quotes
only with independently confirmed halt. Explicit empty share-event coverage
is distinct from absent coverage; supported nonempty terms reuse the original
split validation. Opening facts include that coverage by 09:30; final close
facts must be effective no earlier than 15:00 and proved by 15:31. The
historical inputs keep actual acquisition times (not imagined historical
receipts) and are required by the use-day cutoff. A closing failure cannot
be reported as a new valid decision, and missing sources/grants disclose no
payload. The typed object is not a grant, economic day, or ledger commit.
Real entitlement and original-provenance checks remain unavailable. Invented
provider substitutes are limited to tests. No new raw admission or waiver
applies.


## Independent phase availability

`read_pending_real_forward_phase` is a narrower read-only interface, retaining
the original `read_pending_real_forward_day` unchanged in purpose and behavior.
After the current independent forward grant/source custody is checked, both
phases require a private B1-owned current account state reader before any
body. The actual B1 state reader is implemented and checks the same current
account and both independent grants. Without a checked activation, pending
accounts still return `activation_or_phase_state_unavailable` and read zero
market bodies, even if a provider is available. The state reader receives no
caller date, clock, activation or opening record; only the current checked account/source/
grant and requested phase. The asserted `day` must equal the first session
strictly after the stored approval/activation/Validation dates, or the
immediately consecutive authorized session after the last complete head.
Opening already committed, missing same-day immutable opening for closing,
paused/revoked/expired state, mismatched versions or state change all stop.
Before acquiring new bodies and on return, the current state is rechecked
under each existing source custody. This read-only interface still confers
no economic write or state-issuance authority.

The read-only opening request holds only the independently stored forward
source lease; its checked B1 account state still verifies both current grants.
The opening market read is fixed to the derived day and `etf_open`,
`opening_suspended`, `share_event_coverage`, with actual receipt/readback by
09:30. It cannot request another phase, a caller field list, history, or any
later market body. The account market scope is the available bound; only a
later verified existing-order ledger determines the narrower order subset.
A closing request separately checks the original historical grant and source
fixed at activation, never a replacement grant for the rolling window.
First day warmup is the authorized immediate preceding N sessions; subsequent
windows use only the necessary suffix of that original history plus immutable
already-committed forward fact archives, each tied to the same account/source/
grant, day and complete head. Missing or changed archives stop; current
market values or historical sources cannot recreate those forward observations.
The archive lookup uses the B1-owned sealed prior-day ledger after verifying
current A/source/account/grant custody and the archived digest, not a provider
re-read. Closing reads only
`etf_close`, `closing_suspended`, `previous_close`, `share_event_coverage`
for the derived day, with actual decision evidence by 15:31. A later-confirmed
event may make closing evidence available but cannot restore missed opening
evidence. The current committed opening digest is a checked reference only;
its market body is not reread as today's opening.
Before either cutoff no phase payload is read; later dates can only report
recovery/not due. The private phase reader never falls back to the full-day reader; the actual
provider entitlement remains independently unavailable. The four combinations
of independently observed opening/closing status are distinct input states;
both endpoints halted do not independently establish a full-day halt. They
are not interchangeable; the projected phase-specific state cannot determine
actual fills, cash, or NAV. If opening and closing independently verified
coverage conflicts, an economic consumer must stop rather than rewrite the
opening. No phase output is an activation, trading, or ledger commit grant.

## Internal real-shaped phase owner

The internal Python entry points in `shadow.ledger` are
`activate_real_forward_account`, `advance_real_forward_opening`, and
`advance_real_forward_closing`. These fixed operations take exact R/C/V/account
identifiers and explicit activation or date/head assertions; the account,
calendar, actual stored grants, prior opening and complete head determine the
permitted day. There is no caller-supplied clock, price/body, raw connection
or arbitrary record/commit callback in these operations. The explicit
`prajna-shadow` CLI entry points delegate only to these fixed operations;
all specify `--release R --candidate C --receipt V --account-id ACCOUNT`
and may specify `--workspace`:

- `activate-forward-account` requires `--history-authorization-id`,
  `--forward-authorization-id`, `--activation-id`, `--approved-by`,
  `--expires-at` and `--confirm` for separate activation.
- `advance-forward-opening` requires `--expected-day` and exactly one of
  `--expect-empty-head` (first day) or `--expected-prior-head`.
- `advance-forward-closing` requires `--expected-day` and
  `--opening-record-digest` from the immutable same-day opening.

The existing read-only `forward-account-report` exposes `next_phase`,
`next_day`, `last_complete_digest` and `opening_digest`, derived from the
same checked account state, fixed grants and authoritative calendar. Those
fields are assertions, not readiness or authority: missing activation,
paused, unavailable/expired phase authority, incomplete references, or a missed
phase do not produce a next-phase assertion; missing digests are null.
Existing sealed digests can remain for audit. Revoked authority still
refuses the report. The commands independently recheck the exact date,
head/opening and current authority; stale hints cannot move an account to
another day, and an exact committed operation can be recovered without
another economic write. CLI receipts identify an immutable record or
verified replay without exporting market bodies or claiming a new write.
The report does not fetch market bodies or write the ledger. No monitoring
or scheduling is enabled, and actual real accounts remain unavailable
while source entitlement and raw provenance hooks default to HOLD.

The real B1 owner checks the actual current release, account approval and
both independently approved current history/forward Data grants. It uses
A's dedicated `open_named_forward_economic_lease` for activation/opening/
closing only, not the account opening or Data grant-writer purpose. The
governance lease itself is never an economic write grant. Lock ordering is
R → original Validation Data → independent history → independent forward
source → the same account's staged SQLite transaction. History metadata is
checked but opening reads no history or closing body. After A's last valid
check, both live source checks and the B1 account/storage/expiry check
precede the sole commit; failure rolls back, successful exit only cleans up.
No recursive lease, delayed commit, alternate database or generic staging
authority. Public raw connection opening for this real pending/activated
account is rejected and activated generic `days` is rejected in favor of the
checked report. Old pending SQLite schema is refused, not extended or
migrated automatically; initialize a new account only with its explicit
approval on the supported current version.

Opening persists the immutable checked opening and original three separate
cash/holdings ledgers' existing-order executions (first day empty means no
fills), never a complete NAV. Closing requires the exact same opening and
current timely evidence; it persists all three ledger results, complete day,
pending orders and continuation together. Recovery verifies the original
account's sealed day/head/archives and does not reopen old prices or rerun
old decisions. Duplicate committed operations read the same immutable
record; different identity/head or missing/invalid authority is refused.
Missing source/technical evidence does not establish a terminal market miss.

B3 uses the existing price-only native accounting rules and strategy worker
boundary for the candidate and two original benchmarks. On subsequent days
only the new day's valuation delta is returned and merged with the immutable
prior archive. A missing quote carries a reference only with independently
confirmed halt and exact prior sealed mark/reference, including original
source date, age and split/price basis; dual opening/closing status alone
does not prove full-day halt or a usable mark. Missing, stale-inconsistent
or conflicting reference evidence fails closed; no invented fills, prices
or economic zeros. An actual provider/clock, complete history, independent
data rights, native worker isolation and same-version installation remain
separate prerequisites.

### Segmented internal real-shaped engineering evidence

- Source custody `75078b4`: 69 targeted source/current-grant/import cases,
  including 7 local-store cases. The local invented tests substitute only
  the deepest provider entitlement/raw provenance hooks and actually read
  private packet/receipt/query objects; see the [store contract](real-forward-provider-store.md).
  A dedicated lease `3de42e2`: 7 targeted lease tests. Neither is a real source.
- Joint `c29e9d9` (tree `ab2cc9a2`): 12 targeted passes (6 actual B1 owner
  fixture cases plus 6 selected source/lease/economy/import interactions).
  The owner fixture substitutes private provider open/market-facts/
  phase-facts operations, the owner's datetime and RestrictedRunner;
  A governance custody, B1 SQLite and B3 economic rules are exercised.
  Two adjacent invented days, same-account durable re-open/repeat, last-source
  failure rollback, late/missing/revoked/expired refusal were checked.
- Successor `653dbb6` (tree `c9a895cf`): 3 targeted passes, specifically old
  pending schema refusal, original pending CLI and two-day recovery.
- Successor `9639187` (tree `8a25a212`): 11 targeted passes after the raw
  connection/days guard and confirmed-halt reference corrections, including
  new refusal, both old waiting-lock expiry regressions, old pending CLI,
  four economic cases, two B1 cases and repository import-boundary check.
  The halt cases check an independently proven carried reference and reject
  missing or inconsistent input. These are distinct tested trees, not a
  cumulative final-tree full suite.
- Independent `67c312e`: actual owner functions with 11 distinct new
  interpreters, two adjacent invented sessions and a separate original
  synthetic-engine three-account comparison; lost-response readback,
  no old-body or strategy rerun, and revocation without economic writes.
- Joint `211419cf` (tree `37d8a80`): one targeted CLI/process test passed
  (exit 0, 21 distinct new interpreters). The report assertions drive the
  actual CLI, activation and two days of all three accounts (first opening
  empty, second opening two fills per account). Opening and closing each
  lose the response after the CLI returns success; next-process replay reads
  the same receipt without market-body/strategy rerun or DB mutation.
  Old head/opening assertions cannot be reused for another day and
  revoked Data rights refuse opening, closing readback and the report.
  Final read-only custody checks found one activation, two openings,
  two closings, two complete sessions and no additional Validation use.
  The lower source view, provider I/O, current installation witness,
  clock and worker are invented substitutes; the actual parser, core
  authority, source scope, owner finalizer, original economics and SQLite
  participate. This is not a new native or installed acceptance.

All of these are source-level invented evidence, not actual real Validation,
real account operation, provider availability, real trading, actual
installation or real forward timing acceptance. Native OS isolation preflight
did not pass; an invented RestrictedRunner invocation cannot be substituted
for that proof. The earlier same-pytest-process durable reopen and later
new-interpreter function/CLI recovery are distinct evidence. Neither is
native-worker recovery proof. The later real-shaped joint tree has not undergone
an installed non-editable or native-isolation acceptance; real provider,
actual V/account/activation, scheduling and actual data remain on HOLD.

## Actual required independently received facts

| Exact input (admitted roles' market union) | Required effective and real local proof | Current gap |
| --- | --- | --- |
| Trading calendar including ETF/exchange schedule | Independently licensed calendar version, explicit sessions, verified before first use; no natural-day inference | Exchange calendar product/current terms and live version not established |
| Original unadjusted opening and opening suspension/tradability | Actual session opening evidence, not daily end-of-day status; fixed 09:30 Shanghai cutoff from existing rehearsal, receipt and same-value query proof by that cutoff; no claimed actual fill | L1 provider fields, earliest valid quote, local receipt and query proof absent; source time alone insufficient |
| Original close, closing suspension/tradability, previous close | Required per-member/field fact and correct unit, actual receipt and local same immutable fact query complete by frozen 15:31 cut; previous close may have earlier effective time but must be independently proven current | No proof BaoStock ETF daily row is locally queryable by 15:31, no entitled instantaneous adapter |
| Share conversion/split and coverage | Exact affected security, effective date/terms, publication and receipt/query evidence, or independently proven coverage; missing not “zero activity”; price-only excludes cash distributions, not share changes | Lawful authoritative event source, exact coverage and correction provenance absent |
| Historical warmup (exact admitted count) | Independently authorized source, actual receipt and same-fact readback, scope and acquisition history before first real forward decision; no old Validation payload or invented retroactive receipt | No separate permission/source confirmed. The Chief permits date overlap with settled Validation under a separately entitled independent historical source. The original protected store and Validation permission are never reused. First scoring day must follow actual independent activation plus all authority dates; no execution yet. |

On eventual ingestion, capture original lawful packet identity and canonical
fact identity, effective clock, actual local receive receipt, and successful
readback of that same packet/fact/value including actual query time. Preserve
immutable observation/receipt/query identities and actual clock, verify receipt
and readback match, reject missing, wrong source, wrong field, corrected/late
or unproven evidence. No stock/ETF historical timestamp, provider publication
estimate or current query can manufacture prior local queryability. The
synthetic timing classifier does not verify real evidence. At 18:00/21:00,
independently proven missing, late or conflicting cutoff evidence cannot
authorize a retrospective decision; technical or
authority failure is not proof of a missed market observation. The existing timing design reserves next-session 08:30 for read-only
recovery. The real daily readiness CLI remains read-only; no real automatic
activation/step or scheduling is enabled. The separate internal owner
functions above are not a daily scheduler.

## Public source evidence and licensing

Reuse the official public documentation already recorded in
[named-shadow-forward-timing.md](named-shadow-forward-timing.md):
[BaoStock Python API](https://baostock.com/mainContent?file=pythonAPI.md)
describes historical ETF daily fields and post-close updates (current session
can return empty) but no 15:31 local receipt/readback guarantee or verified
permission for real-time machine use. [Shanghai Level-1](https://www.sseinfo.com/services/assortment/level1/)
and [Shenzhen basic quotation](https://www.szsi.cn/cpfw/fwsq/hq/jb.htm)
describe instantaneous fund products, not an already authorized product
with verified receiving, storing and use conditions for this account.
Their [Shanghai](https://www.sseinfo.com/services/assortment/market/) and
[Shenzhen](https://www.szsi.cn/cpfw/fwsq/hq/index.htm) license-product routes
require package/coverage/usage/retention/expiry/withdrawal confirmation.
An 18:00 historical increment and [Tushare general historical API](https://tushare.pro/document/2?doc_id=109)
cannot establish 15:31 real local ETF availability. The raw provider admission remains separate from the narrow strategy
projection: open/high/low/close, previous close, volume, amount and
status are required by the existing daily admission route, including source
quality rules and consistent units/full-session scope. The current B2
six-field reference and engine's open/close/suspended projection cannot
waive those requirements. If a lawful narrow timely source is combined
with a later complete historical source, each field's security, authority,
calendar, value semantics and units/session coverage must be checked;
conflict or unknown coverage blocks. No new raw admission interface or
quality whitelist is implemented by this internal phase candidate.

No new source requests,
purchases, real market access or retention were made in this preflight.
QMT/XtData is only a candidate for further licensing and compatibility review.
Its [official package requirements](https://pypi.org/project/xtquant/#description)
list Windows x64, not proven native macOS M1 support. The [official XtData data
dictionary](https://dict.thinktrader.net/nativeApi/xtdata.html) distinguishes
intraday `stockStatus` from daily `suspendFlag`, which cannot prove opening or
resumption time. Any future authorized adapter must select unadjusted data,
explicitly disable missing-value filling, treat 0/10 unknown and 21 abnormal
status as unproven tradability, and require actual first local receipt and
same-fact query evidence rather than source timestamps or later cached data.
No lawful provider integration, actual account access, permission, live
receipt/readback or permitted retention has been established. Unknown provider terms or missing timing proof
= HOLD; no auto-fallback to old Discovery/Validation grants, no real source
activation.

Personal research: reuse the exact existing approved version and its economic
rules. Once lawfully enabled, changes to actual data are acquired/checked
by the Data layer (not by a user-manufactured grant or manually assembled
daily packet). Day-specific reads will consume only the separately approved
account's required prefix and warmup; no actual day or retained market
observation has been verified by these tests. No daily reapproval is proposed.

## Isolated synthetic opening, closing and daily recovery (not real activation)

This is a separate same-version personal synthetic phase scope, not the real
pending account or previous whole-day drill. Three fixed invented source
manifests use existing owner-only observation lock and immutable content
storage. One explicit confirmation records three independent grants in one
transaction, all for the exact account, version and calendar:
`synthetic_forward_historical_warmup_only`, `synthetic_forward_opening_only`
and `synthetic_forward_closing_only`. Unknown/missing/extra purposes or a
prior whole-day or partial-purpose grant cannot authorize the new scope. A
separate activation checks all three current grants; expiry and revocation are
rechecked before bodies and before commit. No new daily confirmation is required.
The historical grant covers the fixed initial N sessions. An authorized synthetic
recovery fixture may also include its separately verified complete original
prefix, fixed within that same historical grant (N plus the verified prefix,
never D or later). That exception does not borrow another source or apply to
real accounts. The grant cannot be renewed with later current history to
recreate forward facts. The real historical and forward grant purposes above
are distinct from these synthetic rights.

The B1 account reader derives the target from the bound activation, last
complete head and authoritative calendar, not an asserted date or prior head.
Opening facts bind decoded fact, receipt and same-fact query identity and
09:30 synthetic cutoff, account/approval, activation, prior head, independent
source/grant and calendar. Opening consumes only actual stored prior pending
orders and uses the original engine's opening settlement, not a new order rule.
First-day cash/empty position without a prior pending order is distinct from a
sealed original-engine synthetic prefix. Closing uses current final close/status,
previous close and event coverage with 15:31 cutoff and the immutable opening
record; no opening body is reread or opening settlement repeated. Conflicting
phase evidence or insufficient valuation must not manufacture a complete NAV,
return, new signal or order. The source owner registers decoded proof only in
its checked reader, retaining the private custody registry in the same Data
module; the metadata checkpoint discloses no body or proof-registration API.
The separate read-only B1 state leaf shares immutable identity/path checks
with the ledger writer but exposes neither write handles nor a finalizer.

Only B1 writes the phase ledger through A's dedicated same-thread staged
transaction: last A and actual source checks precede the single SQLite commit
under custody; exit is cleanup, no fallible post-commit final checkpoint.
Opening alone preserves its immutable digest, recorded fills/fees and last
complete date, leaving current complete NAV/return and new closing orders
unknown. Closing consumes a copy of the exact stored state, then atomically
seals the three accounts, complete session/attempt, closing report and actual
next-session pending orders; closing creates no fills. No prior day reopens or
recomputes. First-day history and valuation archive are sealed once; subsequent
trading days restore native continuation state and roll only the necessary
suffix plus committed forward facts. Missing or changed archives fail closed;
no re-fetch or alternate grant. Current canonical ledger schema is required;
an existing database with prior, empty or damaged schema fails without
creating tables or migration. A genuinely new account may initialize the
complete current schema.

### One-shot synthetic daily check

`synthetic-phase-daily-check` is default off. Explicit `--enabled` invokes one
check and exits, using the internal aware Shanghai clock and stored calendar,
not caller dates/times/values/state. No system scheduler is installed. Before
08:30 no economic work is due; 08:30–18:00 is read-only; 18:00–21:00 checks the
current authorized target; from 21:00 an unattempted or technically interrupted
current day may continue only if not terminal and its original pre-cutoff
evidence can be verified. Missing/late facts or independently proven
fact conflicts may record a terminal missed attempt on the existing ledger;
ordinary exceptions, expiry/revocation, clock rollback or crossing midnight
cannot establish that proof. A terminal miss never retroactively fills or skips
a day. Its original missed orders are audit-only, with executable pending
orders cleared even on clock rollback. A committed day is reread only;
next-session morning recovery reads only sealed state/pending orders/errors,
including prior unfinished opening and recorded fills/fees. No closing orders
or NAV are inferred from an opening-only record. Chinese status distinguishes
previous/last complete day, missing/late/conflicting fields and technical hold.

### Evidence boundaries

The older a4882403 same-version synthetic installation verified personal
Validation (one new use, reread adds none), historical replay first day and
independent whole-day drill for two synthetic economic days; setup exit 0,
completed business records verified, outer exit unknown. This is not release
acceptance of the later integrated version. The later c9bd34de source lineage
has separately reviewed synthetic opening/closing, two consecutive economic
sessions in one account across processes, and one-shot daily/recovery evidence
(including repeat, terminal miss and read-only morning). These are segmented
source-test results, not a fresh installed wheel acceptance or a live timing
proof. The 119+1 rolling-window check establishes shape only, not actual
120-session verification or comprehensive special-event source coverage.
Real provider, rights, actual account/activation/step, market timing, actual
long-window execution, system scheduling and installed acceptance of the later
real-shaped joint candidate remain HOLD. The separate real-shaped internal and CLI
source-test evidence above does not change these real prerequisites. No real trading, broker access, network request or release is implied.


## Delayed daily simulation (mode B)

This is a separate, price-only, delayed simulation route. It does not replace
the strict 09:30/15:31 phase-A contract above, change the original personal
Validation split or costs, or turn a daily bar into verified contemporary
opening evidence. It does not provide real orders, brokerage, provider
entitlement, acquisition, scheduling or delivery.

For the [shared reader design](../architecture/v2-overview.md#named-etf-data-reuse),
history release binds the complete ordered references for the N preceding
sessions and the last settled reference day. A stored range alone does not
establish opening eligibility, share events or current forward permission.
Data supplies these facts. Shadow keeps the exact versions it used, the
locked plan and the committed account state. Do not infer a real provider,
an active scheduler or a successful live day from the synthetic drill.

### Account, Data and clocks

A new account explicitly selects B at opening. Existing A accounts and their
physical ledger schemas are not migrated; a mode-bound account ID cannot
switch between A and B. The original admitted strategy, parameters, runtime,
R/C/V, account approval, owner, three ledger roles and costs are bound to the
new independent ledger. There is one independent account approval, not a
new manual approval for each day. In the genuine synthetic route, the
original personal synthetic Validation and a separate human synthetic
admission must succeed; opening does not reclassify a synthetic release as
real. Its independent drill account uses the existing synthetic approval
purpose.

Only Prajna Data prepares and reads sources. B uses separately approved,
immutable historical-window and delayed-forward source versions, calendar,
member coverage, receipt/read evidence and purpose-specific grants. No
Validation permission, protected scoring body, A phase grant or old drill
grant can satisfy B. In the synthetic route the two independent purposes are
`synthetic_delayed_daily_history_only` and
`synthetic_delayed_daily_forward_only`; their grant IDs and source versions
are distinct. Each is current, owner/account-bound and cannot outlast its
approval. The first seed uses the history version and later settlement uses
the daily version. Source publication itself grants neither purpose.

The operator-facing synthetic account commands are:

- `prajna-shadow open-forward-drill --mode daily-delayed` with the exact
  release/candidate/account and the ordinary explicit drill approval ID,
  approver, expiry and confirmation.
- `prajna-shadow advance-forward-daily --mode synthetic-daily-delayed` with
  the exact release/candidate/receipt/account. It advances or re-reads one
  eligible B record, not a caller-selected date. It accepts no caller prices,
  source version, dates, clock, orders or economic result.
- `prajna-shadow forward-drill-report --mode daily-delayed` with the same
  release/candidate/account. An empty, unbound account can report awaiting
  Data approval; a bound report must recheck both current source grants and
  the exact stored binding before reading sealed account economics.

Between opening and daily advance, the Data-owned named operator functions in
`prajna_core.data.etf_delayed_daily_source` resolve the actual account and
approval, prepare the fixed invented recipe
(`prepare_named_delayed_daily_drill_source`), explicitly grant each purpose
(`authorize_named_delayed_daily_drill_source`) and withdraw the corresponding
purpose (`revoke_named_delayed_daily_drill_source`). This is a Data API, not
a Shadow market-acquisition command. Its
`advance_named_delayed_daily_drill_clock` accepts an explicit advance ID and
confirmation, not a caller-selected market date or price. It advances one
fixed invented session; reusing any prior ID returns its original receipt
and the separately labelled current fixture cursor without moving again.
The operator's actual approval/expiry and read/processing audit timestamps
remain physical time. The fixed market fixture uses its own aware Shanghai
clock (08:32 in the current invented recipe, after its invented 08:30
receipt and 08:31 availability), labelled `invented_fixture`. This exercises
the intended morning check before the 09:10 cutoff, not an installed real
08:30 schedule. Market settlement time is not the approval clock or a claim
of actual receipt at market open. Synthetic output
remains `data_kind=synthetic`, `actual_forward=false` and
`schedule_enabled=false`.

Real B account selection is separate (`open-forward-account --mode
daily-delayed`, the same-mode report/revocation and the default real
`advance-forward-daily`). Actual provider access and B Data permission are
HOLD: no lawful real adopter is installed. These commands do not turn
synthetic Data into a real source or grant. No provider credentials, network
client, download, discovery or gap-filling is supplied by Shadow.
The public B Data lease currently accepts only genuine synthetic B. Real use
still needs lawful upstream programmatic/local-retention rights and separate
history/forward grants, a real Data publication/read adopter and original
receipt/first-successful-read provenance. Verify all three-book market members,
unadjusted settled prior-day OHLC/previous-close, independent opening status
and share-event coverage, the original 120+1 seed and availability before 09:10.
A stable authorized incremental source/calendar lineage with immutable daily
versions and verifiable successors is also missing: never replace sealed
inputs/orders, silently cross a missing day, or backfill decisions.

### Minimal ETF references for B

An independently verified Data adapter may return a
`real_delayed_acquired_day_v1` locator in place of a new price body.
It must authenticate the exact original version, receipt, partition hashes,
archive licence, source rule, purpose, calendar day, members, original
readback and facts digest. Inside the existing account and provider leases
`verify_entry` must verify that binding, the external original evidence,
current source permissions and the independent receipt, readback and
provenance digests. Only then may it return a reader of those exact facts.
The ordinary acquisition receipt alone cannot implement that contract.
The installed real adapter remains unavailable.

Data validates the projection before writing a reference. The entry binds
the original files, timestamps, predecessor and projected packet digest.
It stores no additional prices. The same date cannot be silently rebound.
Opening or checking a committed reference verifies metadata and physical
identity. Resolving the eligible date verifies the opened objects and their
hashes, reprojects the day and checks the original packet digest. Existing
pinned packet entries keep their original read path. No fallback follows
a broken reference. The seed still needs the complete ordered release.

The first referenced seed date needs its predecessor in calendar metadata.
No extra price session is opened. Compare adjacent actual closes already
in the seed before handing it to B. Refuse any contradiction.

Use a separate actual prior close with original session, version, receipt
and availability between that close and the exclusive 09:10 decision
cutoff. A differing vendor reference requires an authenticated vendor
reference rule. Require an explicit 09:30 status and complete share-event
coverage through the session, including affirmative evidence for no events.
Positive volume after a halt does not establish opening eligibility.
Ordinary private research, synthetic drills and B remain distinct.

### Daily proxy economics and report

Let D be the current eligible decision session selected from the bound
calendar and account state. The first D begins with the original independent
cash balances and no inherited positions. The Data history permission must
cover N+1 immediately preceding sessions: the N sessions strictly before
the D-1 reference and D-1 itself, where N is the admitted warmup count.
The seed may use the D-1 completed bar for the first decision but records
no historical trades, economic day or return. For example, N=6 requires
seven independent historical packets; N=120 requires 121. The former
does not verify the latter.

On a subsequent eligible D+1, the account uses the checked D bar:
the unadjusted D open is a proxy for executing orders already locked for D,
then D close is used for D valuation. D close cannot change the previously
locked D order or its opening execution price. Only a lawful current
decision completed before the exclusive 09:10 Shanghai cutoff can lock new
D+1 orders; an actual later check can settle an already lawful preceding
order but cannot backfill a missed new plan. Opening and late-only
settlement need no strategy worker; an on-time decision uses the original
admitted isolated strategy. Candidate strategy, monthly equal-weight and
buy-and-hold are maintained as separate books with the existing native
lot, fee and slippage economics. Missing/contradictory prices, unclear
independent opening eligibility, unsupported share changes or missing
adjacent records fail closed rather than fabricate a trade or NAV. A missed
entire session is not silently skipped or replayed with substituted dates.

The account holds the original release custody, the Data lease covering
both current independent grants and source versions, and the physical B
owner transaction through the single final commit. Actual owner/current-source checks, expiry, chronological
checks and write-locked cutoff/clock rechecks precede publication.
Clock regression or a new-plan cutoff crossing rejects the stage;
unfinalized stages roll back. Same-day repetition re-reads the sealed
record rather than running economics again. Bound reports check source
metadata but do not re-read market bodies. No raw B ledger connection is
part of the public API.

The Chinese local report separates the indicator seed (no settled day),
settled economic session and today's pending plan, the proxy opening
fills, cash/holdings/NAV, day fees and slippage, cumulative fees/returns,
both benchmarks and relative return differences, valuation gaps and
exception reasons. “无新信号” means the decision was evaluated on time and
no new orders resulted; missed cutoff is “未评估（已错过截止）”, not a
strategy hold signal. No report is a message-delivery receipt. No scheduled
task or automatic external send is installed.

### Installed synthetic B evidence (two segments)

The exercised product revision is
`a4cdf7321a7bb3da3e46dea3742e038c8360337b` (tree
`72934b36c0c7ed92aca90ccac2e88ff48d7ac2dc`), directly based on
`fa73de198a6d811c97dfffc576d0343d1c7b66ef` (tree
`d197593422f14e6df7eb86aa12bb5927144572ed`). The approved two-generation
exercise used a disposable, non-editable managed installation, all invented
data and the native isolation preflight. Installed component identities were
checked against the 335-component old main and the 345-component exercised
candidate. Nothing upgraded a real or Basic research workspace.

**Original segment (preserved outer exit 1).** The official installed
personal synthetic Validation process exited 0 and recorded the candidate
and both benchmarks on five scoring sessions (2024-03-11 to 2024-03-15,
fixture dates) under the original frozen six-session warmup. The official
`prajna-validation run` result was `completed`, `data_kind=synthetic`,
with one known immutable Validation receipt retained in the sealed synthetic
evidence (no local receipt identifier is published here).
The enclosing test driver nevertheless exited 1: it incorrectly required
member-file `pread` instrumentation although the actual native Validation
path used daily partitions. No member-file read log was produced; this is
**not** proof of zero market-body reads or per-partition read completeness. The
approved access list was derived from the stored metadata; the actual V
per-partition read count was not captured and was not reconstructed or
replayed to fill that evidence gap. The original result is preserved:
`RESULT.xml` SHA-256
`69a3b6ac2af763752d229d3be19f251db912d0853996be12292cc3b7d117e6c6`.
This is not a clean outer end-to-end pass.

**Continuation segment (outer exit 0, no V rerun).** The same installed
revision and separately rechecked 345-component identity consumed the
original existing V receipt after the original 88 evidence artifacts were
sealed and verified unchanged; the continuation's own 86-artifact seal was
also verified without differences. A new official `prajna-validation admit`
command (explicit personal synthetic human-approval fixture), the separately
approved `prajna-shadow open-forward-drill --mode daily-delayed`, fixed
invented Data source publication and both purpose grants completed. On
fixture Monday 2024-03-18, the installed B advance read exactly seven
independent historical day packets (N=6 plus the prior-day reference),
recorded the indicator seed and locked plans from initial cash with zero
settled economic sessions. On fixture Tuesday 2024-03-19, it read one
independent daily packet, settled the previously locked Monday plans and
produced one synthetic economic session and the three independently checked
account balances, positions, costs and benchmark comparisons. It did not
fabricate a second complete economic session. Separate installed processes
recovered/reported both sealed states; repeats and read-only reports
performed zero new day-body reads, with no repeated economics or account
record additions. Duplicate Data clock ID was idempotent. Missing
authorization (including only one purpose), an absent required first
packet, wrong real kind, same-ID strict mode, and source withdrawal caused
the expected explicit rejects (including
post-withdrawal report and step), with zero day-body reads and unchanged
account economics. The official history read before and after the suffix
retained one known V record; overall historical use remains unknown
(`use_count=null`), not a proven single use over all time.

The approved continuation was an independent native business-driver result,
not pytest or a replacement of the original failed result. Its
`COMPLETE.json` SHA-256 is
`c4253c8ac9417d6ce765761d7a7b43c83ce5029be00b895f1ab7db8ff32ab66a`;
its separately sealed `RESULT.xml` SHA-256 is
`7c3851fc0a6e5efb6958b93fe3b0dcaabfec50617914d8578ee0fb76c499f3a2`.
The synthetic receipt and source identity are not real market data or a
real account entitlement. This demonstrates the specifically exercised
installed synthetic B route in two acknowledged segments, not a full CI
pass, formal or real Validation, comprehensive per-shard read audit,
actual 120-session economics, true forward tracking, real source rights,
real account activation, scheduling or deployment. The independent
real-shaped strict phase A evidence above retains its own separate limits;
actual real source and account operation remain HOLD.
