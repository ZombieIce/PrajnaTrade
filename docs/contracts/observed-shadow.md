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
