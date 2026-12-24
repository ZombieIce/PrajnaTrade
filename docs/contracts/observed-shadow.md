# Observed Shadow accounts (#213)

`prajna-shadow step --release ID --mode replay|forward --build ID` is a
trusted operator command. Its input is an immutable, checked observed market
Build, not a strategy directory or a Validation record. Use
`prajna-shadow report --release ID --mode replay|forward` to inspect the
accounts. Both commands accept `--workspace`. They do not synchronise
markets, place broker orders or reserve Validation uses.

- The release ID resolves through human admission, a complete Validation
  receipt and its bound frozen candidate. A step restores the approved
  sources, parameters and environment lock, not current defaults or code.
  Changed code needs new Validation and admission to be tracked as such.
- The Build must include the frozen final observed date, the full intervening
  interval and the same ordered universe and provenance. First-observation
  timestamps assume initial settlement, not verified exchange publication.
  Openings are proxies; recovery rows never invent an observation. A market-wide
  reporting gap is undetectable. Only then-visible raw bars reach decisions.
  Adjusted endpoints remain separate retrospective estimates, not cash.
- Replay may specify `--through YYYY-MM-DD` as a historical clock. It assumes
  admission at the frozen final signal cutoff; original human approval is
  still required. Forward accepts only a real release and real market Build,
  uses the actual trusted approval timestamp and signal clock, and does not
  accept that option. The first scored opening must follow approval and the
  frozen history. Prior history is for warmup, with no inherited trading
  state. Neither account submits an intent at an unauthorized prior close.
- Both sides start flat with the frozen initial cash and use the same observed
  daily engine as Discovery and Validation. A new restricted Worker serves
  one release at a time, serially. The step accepts `--worker-limits` as in
  Validation. Restore unavailable dependencies or isolation; do not fall
  back to unrestricted code.
- Each date commits the observed input, attempted opening and fills, closing
  valuation, next intent and explicit state on both sides as one transaction
  in `PrajnaData/shadow_ledgers/<strategy>/<release>/<mode>/shadow.sqlite`.
  Reconstruct from committed inputs and compare before appending. Market
  revisions cannot rewrite old days. `advanced: []` means no new date, not
  that a new session exists without trades.
- Operator-only `ShadowResult` projections use the release scope; synthetic
  remains synthetic and historical real-market replay has data kind
  `replay`, never `real`. Pending intent is shown separately without a
  fabricated execution date. Missing marks remain null; no complete return
  or ranking is inferred. `report` adds the full paired day records. Neither
  these records nor account projections belong in Discovery or Recall.

## Scheduled update and recovery (#214)

The trusted operator can run one non-interactive job per admitted release,
once a day after market settlement **and** its frozen Shanghai signal cutoff:

```sh
prajna-shadow update --workspace "$WORKSPACE" --release "$RELEASE" --mode forward --sync
```

Use the verified environment's absolute executable and an external scheduler.
This command exits; it does not register a schedule, start a daemon, trade
with a broker or approve anything. Schedule each release separately. A failed
release does not require re-running another. Forward sync uses the trusted
clock only. It requests the frozen pool from the last fully marked frozen
observation through the most recent closed date. This includes the frozen
endpoint even when that date is sparse. Verified Tencent windows and Sina
evidence are shared under the market writer lock. No new research cycle,
70/30 split, candidate or Validation use is created. The operator can query
`prajna-data progress --task ID` using `market.task_id`.

For historical simulation in an independent workspace use
`update --release ID --mode replay --build BUILD --through YYYY-MM-DD`.
This offline operation does not contact a provider. Without `--through` it
uses the Build's query end. It clips the pool's common interval to the
simulated date before selecting eligible observations. The original archive
may include later data; only contemporary raw inputs enter strategy signals.
Backward-adjusted values are retrospective. Historical acquisition with
`--mode replay --sync --through YYYY-MM-DD` is limited to an explicitly
isolated synthetic loopback provider and a synthetic release. It cannot
be used as a simulated clock against production sources.

- Read `update_status` alongside the ledger's `status`, `advanced` dates
  and actual `as_of_session`. A complete query without another observation
  returns `no_new_observation`; it does **not** certify an exchange holiday.
  `no_timely_signal_input` distinguishes dates without timely opening-axis
  evidence. Missing data across the entire pool can be undetectable.
- Failed or cancelled acquisition, an insufficient query horizon or observed
  dates outside common coverage give `market_incomplete` (exit 3). Inspect
  `market.failures`, `coverage.queried_through` and
  `coverage.awaiting_common_interval` as applicable. An eligible prefix can
  already have committed. Retry with extended evidence; do not manufacture
  a session. Once coverage resumes, interior missing openings still expire
  normally, and late revisions cannot insert or alter prior committed days.
- A worker or runtime error (exit 2) never undoes prior committed days. Check
  `report` and retry the same release and mode after restoring the worker.
  Each update deterministically reconstructs both accounts from the saved
  observations, verifies prior transitions and commits outstanding dates in
  order. A concurrent writer changing the head requires retry. Only a new
  opening can consume an A5 retry, not a repeated invocation or process restart.
- After release verification, errors carry the account's `scope`,
  `data_kind`, `mode` and `release_id`. Worker interruptions also give
  `last_committed_session`. Unresolved requests never imply provenance.
- The threshold example signals a rebalancing pause through the committed
  candidate state (`phase: paused`, `warning.code: retry_limit_exhausted`).
  When its date, purpose and expired legs match the last incomplete opening,
  `candidate.alerts` retains one such alert with that opening's date and
  engine reasons, including on later catch-up, duplicate and report calls.
  Accounting continues with `committed_with_anomalies`; this is not a release
  lifecycle change. The platform neither imposes a retry limit on other
  strategies nor applies this warning to the benchmark.


## Named ETF release inspection (#418)

The old two-account commands accept only observed-validation releases. The named
ETF operator preflight, when the #417 verification entry point is installed,
is read-only:

```sh
prajna-shadow inspect-release --workspace "$WORKSPACE" --release "$RELEASE" \
  --candidate "$CANDIDATE" --mode replay
```

Supply the exact user-approved release and candidate identities; verify the
same immutable candidate, completed Validation receipt, and authoritative
admission status through governance. Rejections and unavailable verification
are blockers, not invitations to infer approval from Discovery or to substitute
a legacy two-book release. Synthetic releases cannot pass forward-mode
inspection. A passing preflight only reports verification, never opens or
authorizes a simulated account or fetches a Build. A new account, actual market
access and scheduling each need their own authorization. Named ETF replay and
actual forward execution remain separately gated until the supported
three-account runtime is delivered. Internal synthetic rehearsal journals are
not releases, not stored under the existing Shadow account namespace, and
cannot be resumed as live simulated accounts.


### Separate synthetic account approval

An operator can confirm a named **synthetic historical replay account** only
after release verification. A separate approval binds the precise account,
candidate, original three roles, source reference digest, prior Validation scoring sessions (reference only),
costs, approved-by, approval time and expiry. Example for an invented fixture:

```sh
prajna-shadow open-account --workspace "$SYNTHETIC_WORKSPACE" --release "$RELEASE" \
  --candidate "$CANDIDATE" --mode replay --account-id example \
  --approval-id separate-fixture-approval --approved-by "Synthetic fixture operator" \
  --expires-at "$AWARE_EXPIRY" --confirm
```

The approval records only independently funded empty accounts. `account-report`,
`pause-account`, and `resume-account` use the same workspace, release, candidate,
mode and account arguments and recheck governance and approval expiry. They do
not retrieve a market Build. Re-opening cannot alter the original account
approval or inherit positions. The account journal is separate from both
observed accounts and independent engineering drill journals. Approval does
**not** confer data use. The operator may independently confirm a published
synthetic source with `authorize-replay-data` and a distinct data authorization
ID, approved-by and expiry no later than the account approval. Its purpose,
source digest, exact calendar, owner, R/C/V and account approval remain immutable;
`revoke-replay-data` records revocation in the account ledger. `step-account`
requires this active grant and a unique advance ID. It accepts no caller date,
arbitrary market records or consumed Validation authority; a repeated advance ID
does not rebook. The reader selects the next authorized observed day and stays
open through native-prefix verification and atomic three-book commit.
Any missing grant, reader, late/missing inputs or changed committed prefix blocks
advancement. The only supported data mode is synthetic historical replay.
Actual forward execution remains unavailable. Joint installation requires separate
governed synthetic acceptance. Admission
cannot create an account; an account cannot create access rights.


The synthetic named [independent Data contract](named-shadow-replay-data.md)
uses the lock order independent Shadow Data directory lease, governance R lease,
original source/workspace custody, and then the account transaction. The short
governance lease is taken only after in-memory native computation. Inside it the
Data verifier reuses the matching active R lease rather than acquire the original
source lock recursively. Normal revoke/withdraw operations serialize with these
leases. Actual input reads and the final staged transaction use full packet
verification; calculation-only callbacks check current authority without rereading
market bodies. The account opener retains the short R/source lease through recording the
immutable approval. The separate grant issuer inspects the independent source,
releases its directory lock, then records the dormant approval under the short
R/source lease without acquiring that directory lock again. Only the reader
can establish that the previously identified source remains currently usable.
Historical grant retirement validates the stored owner/account/grant identity
and does not demand a current release, active account, or fresh data permission:
pause, expiry and release withdrawal never prevent a narrowing-only revocation.
This does not restore the historical release or permit another read.

The final checkpoint precedes immediate commit; no new calculation
runs in this short window. This is a synthetic operator path, not a general
cross-store distributed transaction or a real forward guarantee.


### Separately admitted personal synthetic candidate

The personal historical Validation tier is not strict certification and its
report keeps `formal_validation_eligible=false`, `shadow_eligible=false` and
`independence_verified=false`. Only an explicit, separate synthetic human
admission may create its release. Shadow obtains the immutable validation mode
from governance and calls exactly that tier's verifier, short lease and package
restore. It never retries another tier on denial, accepts a caller mode as
admission, or treats a personal report alone as a release.

The existing synthetic account scope is unchanged; a personal synthetic
account additionally stores `validation_mode=personal_validation` and
`assessment_kind=personal_historical_validation` as immutable identity fields.
Ordinary accounts retain their original identity keys and bytes. Source
authorization binds the entire account identity; the independent fixed
synthetic observations, three-book native engine, time gate, data authorization,
pause/recovery and daily transaction semantics are unchanged. A short installed
synthetic liaison requires a genuinely admitted personal version, separate
account and data approvals, a first observed replay day and report, and refusal
after revocation. Real personal release, real account and actual forward
execution remain unavailable.


### Personal named ETF historical Validation (explicit mode)

`prajna-validation inspect|freeze --dataset NAME --run RUN --personal-validation`
selects an existing completed price-only named Discovery receipt. A named child
requires both original parent identifiers. It checks full original Development
calendar, package source/parameter identity, all three accounts, benchmark
roles, original valuation, fees and share-event rules. The initial supported
strategy has no additional declared compute environment. A genuinely missing
original dependency identity or incompatible rule is blocked, not guessed.
The current ordinary managed installation is pinned and checked again before
and after strategy replay. This is not an attestation of the old interpreter
or a replacement for strict contemporaneous execution evidence.

The distinct `personal_validation` candidate requires `authorize --personal-validation
--confirm --acknowledge-unknown`. Only the exact active operator reservation
permits the separate Data source to read the frozen Validation sessions and
adjacent original Development prefix; ordinary Discovery cannot request these
quotes. Uses and attempts are retained, and same-ID resume returns its sealed
report while the original named source remains valid. The account engine is
the existing ETF portfolio engine with an explicit Validation projection,
not a renamed Discovery result or another trading model. Reports carry
`personal_historical_validation`, unknown historical usage/runtime, and false
independence/Formal/Shadow eligibility. This is not a first independent blind
validation. Real formal admission or real Shadow is unavailable. An explicitly
confirmed separate synthetic personal admission uses `admit --personal-validation
--confirm` for engineering replay only and its own checked release/restore
entry; default strict admission refuses it. The old strict mode retains its
original requirements and does not silently upgrade or downgrade candidates.


### Real-forward preflight and independent synthetic forward drill

The dedicated real personal simulation release is inspected only through
governance's explicitly typed real release router and specialized verifier.
The separate preflight `inspect-forward-release` cannot open or schedule an
account, acquire market data or execute a simulated day, even when its
release passes. A synthetic personal release is never accepted as a real
release, and a real release never falls back to the ordinary/synthetic verifier.
The actual real-forward path remains disabled.

For synthetic engineering only, `open-forward-drill` requires a genuine
separately human-admitted synthetic personal release and a new explicit
account approval (ID, operator, future expiry, confirm). Its immutable account
identity and namespace are distinct from existing replay accounts, even for
the same account name. The three native roles and independent starting cash
are inherited from the approved candidate; `forward-drill-report`,
`pause-forward-drill` and `resume-forward-drill` never report actual forward
performance. Opening alone grants no source read, daily booking or schedule.
`step-forward-drill` refuses without a separate synthetic Data approval and
an exact advance ID.

For an independent **synthetic economic drill**, prepare a fixed invented
observation source with the Data owner fixture operator, then explicitly
`authorize-forward-drill-data --release R --candidate C --account-id A
--data-authorization-id G --source-digest S --approved-by OPERATOR
--expires-at TIME --confirm`. This approval is distinct from the release
and account approvals and binds the exact source, current account,
original candidate/receipt, operator and workspace, scope, immutable calendar
and future expiry. It authorizes only the new source through its independent
reader, never historical replay, Validation or a real provider. Preparation
is not authorization. A source withdrawal or grant retirement denies further
reads; `revoke-forward-drill-data` narrows an existing exact grant even if
the account is paused or expired.

`step-forward-drill --release R --candidate C --account-id A
--data-authorization-id G --advance-id N` obtains only the next independent
synthetic observed prefix after the original Validation window, using the
fixed warmup and live ledger head rather than a caller-supplied trading day.
It checks the independently recorded opening receipt/query proof at 09:30
and closing evidence by the decision cutoff. Its distinct synthetic native
scope uses the existing three-account matcher, price-only costs, pending
orders and strategy identity. Only a complete admitted prefix can commit
one simulated session. A late or absent target input records a durable
`missed` attempt with no economic session and no new order; this minimum
drill stops the account rather than skipping or later inserting the date.
A new drill requires a separate explicit account approval. Exact historical
advance IDs return the existing result without a new read or a second
booking; new attempts still require current rights. The report includes
Chinese account/status labels and independent synthetic observation evidence;
it always labels `actual_forward=false`, `schedule_enabled=false`.
The installed full synthetic authority-to-economic-day workflow requires
separate acceptance; this implementation alone is not evidence of a
completed real or synthetic run.

Synthetic daily engineering requires separate Data authority, actual
invented receipt/query clocks and exact next-day state. The user's 15:31
decision cutoff is not the 18:00 job time. A 21:00 retry must not convert late
inputs or already missed dates into a timely decision; next-session 08:30
recovery checks do not create an earlier missed order. Real release admission,
account approval, independent source/data authority, actual timing and
activation are separate gates, none implied by this engineering work.

The [independent synthetic timing classifier](named-shadow-forward-timing.md)
may be called by a fixture-only timing journal on an existing approved
synthetic forward-drill account. These are immutable metadata assessments in
a separate table, not economic sessions, market evidence or Data rights.
Advance IDs bind one exact invented request; a repeat returns the prior
assessment, a conflicting retry fails, and the durable missed state is
derived from the journal rather than supplied by the caller. A same-day
recheck or next-session recovery cannot reverse it. The journal exposes
timing status in the drill report while all three economic accounts remain
unadvanced. Even a `ready` assessment has
`authority_granted=false`, `opening_eligibility_verified=false` and
`actual_forward=false`; it cannot authorize orders or an economic day.
The pure metadata journal is limited to one invented session per account,
rejects newly backdated IDs after a later job, and cannot be promoted into
an economic account. New economic Data approvals require their own empty
drill, which cannot later accept caller-supplied pure timing metadata.
Both paths keep historical retries and durable missed states distinct from
actual forward trading days. No schedule, real market data, or real account
is authorized by this contract.
