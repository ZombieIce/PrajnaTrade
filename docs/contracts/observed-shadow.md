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
