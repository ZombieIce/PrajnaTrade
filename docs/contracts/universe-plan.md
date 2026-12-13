# Scheduled Discovery targets (#244)

Use the trusted operator host and an authorized **selection**. No strategy,
account, Validation or network is needed. Reuse the synthetic daily Build
from [dated selection](universe.md#dated-selection-241) with unadjusted
close, ST, suspension and liquidation-period flags. Substitute the returned
definition version and the new planning cycle ID:

```bash
prajna-universe create --workspace "$ws" --universe planned \
  --selection '{"market":"cn_main_board_filtered","exclude":["st","suspended"],"min_listing_days":0}' \
  --pipeline '{"stages":[{"id":"low","from":"base","field":"close","order":"asc","take":1}]}'
prajna-universe bind --workspace "$ws" --universe planned --version "$version" \
  --name targets --build "$build" --plan-policy '{"amount":10000,"rebalance":"quarter_last"}'
prajna-universe plan --workspace "$ws" --name targets --cycle "$cycle" \
  --date 2024-04-29 --held 000004 600083
prajna-universe plan --workspace "$ws" --name targets --cycle "$cycle" \
  --date 2024-05-06 --held 000004 600083
```

April 29: 000004 wins; 600083 waits for rebalance. No intent. May 6:
the ranking is blocked, but independent daily risk queues zero targets
for ST 600083 and suspended 000004 now in its liquidation period.
000004 must wait for resumption. Neither result establishes a sale.
May 7 or a non-planning grant: exit 2 without rows.

## Clocks and scope

Binding pins this policy and the Build's available status fields for
internal risk/event evaluation, not a raw field export. Planning schedules
do not change the Shanghai signal cutoff for ranking or cap bands. If bound with
`--for-strategy ID`, supply that exact ID on `plan` too. As with membership,
only pass the checked result, never access to the operator roots. Changing
policy requires a separately authorized name. This is an L3 diagnostic
of one after-close decision, not evidence for Validation. Supply the
then-held names for each date explicitly, or omit for an empty account.
Names must be unique, already known within this cycle's dated scope.
Do not feed previous planned targets back as if they had filled.

* Required `amount`: positive integer CNY per selected name (through
  2^53). This is a requested target, not a statement about cash or lots.
* Five clocks default to `"daily"`. `update` refreshes the base selection;
  `calculate` applies the optional stages with then-current observations
  and signals to the last updated base. `screen` publishes the latest
  calculation. `rebalance` consumes the last publication. `risk` checks
  current flags independently. Equal dates follow that order, with risk
  taking precedence. See `due` and `screen_inputs`; a recent update
  cannot rewrite an earlier publication. No complete chain means no
  routine target. A blocked calculation is not an empty selection.
* Choose `week_first`, `week_last`, `month_first`, `month_last`,
  `quarter_first`, `quarter_last`, `{"every":3}` (sessions 1, 4, 7, ...),
  `{"dates":["2024-04-29","2024-05-06"]}` (exact, no roll) or
  `{"event":"st"}` on any clock. Events are level conditions: at least
  one already visible positive `st`, `suspended` or `delisting_period`
  in the active, open Build scope of the selection. An unavailable event
  field cannot be bound. Without a positive, missing evidence yields
  unknown. Date lists in the response only include elapsed Discovery sessions.
* The frozen exchange calendar, not reported trades, defines sessions.
  For period edges only the calendar may look ahead within Discovery.
  An unprovable edge at a truncated boundary is null, not a trigger.
  Data reads never use the next session's status, price or fills.

## Dispositions

* Ordinary `removal` by rank, condition or membership defaults to
  `"rebalance"`. For an ST-excluding selection, `st` defaults to
  `"next_open"`; otherwise `"selection"` leaves ST treatment to the
  definition. `delisting_period` defaults to `"next_open"`. Override
  any of the three with `"rebalance"` or `"next_open"`. Explicit ST
  exclusions include a negative flag condition or a filtered template.
  For complex sets check the expanded policy; one vetoing branch of
  a union need not exclude ST. No implicit override of membership.
* When a held name was excluded by a confirmed suspension, a later
  resumption alone does not request an exit. Expect `wait_fresh_screen`
  until a fresh screen resolves the name. This applies to template flags,
  equivalent conditions in expressions or stages, and subtracting halted
  names. Preserve every branch in the audit, but use only effective vetoes:
  an unrestricted union followed by an independent membership removal
  still produces a normal exit. An unknown suspension stays `missing_wait`.
* Independent risk can request exit even if selection is not ready.
  A veto blocks stale buys. A confirmed halt keeps a queued risk exit
  waiting, not sold. Unknown or missing inputs do not liquidate a name.
  A publicly confirmed effective delisting leaves a held name in
  `unresolved_delisted`; no proceeds. Inspect `selection_unknown`,
  `rank_scope` and `selection_status` before interpreting candidates.
* `intent` follows the existing sparse `TargetAllocationIntent` contract:
  null means hold, omitted legs are untouched, zero means request exit.
  Earliest attempt is a subsequent eligible opening. Even a zero target
  is not a fill, available cash or evidence of tradability. Execution,
  costs and retries belong to the platform's daily execution model.

No new dependencies. Existing month/week cursors cannot distinguish all
five clock chains or freeze a publication independently of risk. Reuse
the standard calendar, pinned membership/field clocks, staged rankings
and V2 amount intents, not a second account engine. Reproduce offline:
`scripts/test.sh tests/test_v2_universe_plan.py tests/test_v2_universe.py
tests/test_v2_daily_cycles.py tests/test_v2_decision_contracts.py -q`.
