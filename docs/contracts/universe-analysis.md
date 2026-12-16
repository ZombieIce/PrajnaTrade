# Pool history and cross-strategy references (#243)

Use the trusted operator CLI. Start with the **synthetic** directory,
membership snapshot and Build in [#238](membership.md) and
[#241](universe.md#dated-selection-241). Keep their exact workspace,
snapshot ID `h` and Build ID `build`. No strategy package, provider or
Validation access. Keep bind receipts private.

## Compare two grants

The example compares the visible main board with an explicit status
filter. Use the printed versions as `whole` and `filtered`. Use the two
returned cycle IDs as `a` and `b`. Nothing chooses a default benchmark.

```bash
prajna-universe create --workspace "$ws" --universe whole --market cn_main_board
prajna-universe create --workspace "$ws" --universe filtered \
  --selection '{"market":"cn_main_board_filtered","exclude":["st","suspended"],"min_listing_days":0}'

prajna-universe bind --workspace "$ws" --name whole_a --for-strategy alpha \
  --universe whole --version "$whole" --build "$build" --signal-cutoff 16:01 \
  --industry-snapshot "$h" --cap-bands 50000 100000 \
  --capital examples/capital-synthetic.json \
  --capital-sha256 b1acc959afabcd0375c2cdeaaf0d95dea3857750988ae869d4fd50785069f633
prajna-universe bind --workspace "$ws" --name filtered_b --for-strategy beta \
  --universe filtered --version "$filtered" --build "$build" --signal-cutoff 16:01

prajna-universe analyze --workspace "$ws" --name whole_a --cycle "$a" --for-strategy alpha \
  --dates 2024-04-29 2024-04-30 2024-05-06 --symbol 002001 \
  --compare-name filtered_b --compare-cycle "$b" --compare-strategy beta
prajna-universe analyze --workspace "$ws" --name filtered_b --cycle "$b" --for-strategy beta \
  --dates 2024-04-29 2024-04-30 2024-05-06 --symbol 600083
```

* First report: primary counts 2, 2, 3. Overlap 1 then 0, followed by a
  blocked comparison. April 29 has no eligible industry snapshot but the
  cap histogram is [0,1,1]. April 30 has two old-industry matches. May 6
  adds 002001, with only one of three members classified. None has an
  eligible cap. No future membership, sector backfill or price carry.
* Second report: 600083 qualifies, leaves on April 30 (suspended, ST
  unknown), and has a confirmed ST veto May 6, but the **pool** is
  unresolved that day. No inference about orders, liquidation or returns.
* Try adding May 7, dropping a required strategy tag, swapping the cycle
  IDs or changing one clock at bind. Invalid requests return exit 2
  without rows, not a truncated history. Check the primary and peer
  separately, not just the process exit code.

## Read and reuse

`--dates` accepts 1–128 unique, increasing Discovery dates. Repeat the
boundary date when paging to retain its next change. No implicit read
before the first date or between dates. `change` compares consecutive
requested sets, `comparison` the primary to the explicitly requested
peer on the same date. The peer must grant every date and pin the same
Build and cutoff. `added` means right-only, `removed` left-only.
`common_count` counts confirmed matches. Overlap is intersection / union;
two-sided membership turnover is symmetric difference / sum of the two
sizes. Empty versus empty has null ratios. These are not weight turnover
or transaction costs.

`--symbol` adds dated interval or step evidence for the primary.
`outside_visible_pool` says no visible membership, not necessarily
delisting or a known upcoming entry. Only a transition between supplied
observations generates an event. A missing decision is not an exit.
A partial day shows confirmed members and unknowns. Ratios are withheld
across a partial day; unassignable directory gaps also withhold changes.
Check directory gaps independently on both sides for each requested date,
including unstaged selections. A fixed pool checks only its own identities.
Blocked computations (including unresolved empty samples) have null
members, counts and comparisons. Known empty sets have count zero.
Overall status summarizes both membership histories, not the optional
distributions. Read each distribution's own status. All are L3
exploration within the authorized scope, never proof of complete coverage.

To reference `whole` from a second strategy, bind the same exact
`--universe whole --version "$whole"` under another name and
`--for-strategy beta`. Choose that strategy's own authorized Build,
clock and optional grants. No strategy copy or mutation. An existing
binding does not follow a new version. A strategy tag is a private
operator consistency check, not authentication. Supply the identical
tag for `export` or `analyze` and `--compare-strategy` for a tagged peer.
Omit tags on untagged cycles. The operator may stage only the checked
Discovery JSON from stdout under existing process isolation, never the
CLI, library, workspace, private IDs or full history. No Validation data,
debit, orders or account.

## Optional distribution rights

* Bind `--industry-snapshot` to the exact licensed snapshot archive.
  Classify final members only, from a single same-day snapshot effective
  and known at the cutoff. Check coverage, missing counts, issues and
  taxonomy version. Missing or corrupted optional evidence blocks only
  this metric. Restore exact bytes; never use another snapshot instead.
  Industry used by the **selection rule itself** remains a dependency.
* Bind `--cap-bands` with 1–32 increasing positive exact CNY boundaries
  and both capital arguments. Requires an authorized raw close, historical
  directory and settled clock as in [#242](universe.md#staged-selection-242).
  Each boundary belongs to the higher band. Count only valid raw close
  × then-known total shares, not estimated, reported or adjusted caps.
  A ranking grant alone does not authorize this distribution. Neither
  option grants raw values. Missing evidence is not a zero observation.
* New grants require separate authorization. No free-form data selectors
  at query time. Neither the checked output nor an ID authorizes rebinding.

No new dependencies. Reuse the checked dated export, snapshot selector,
capital event chain, Decimal and Python set operations. A bare set
difference cannot distinguish exclusions from unresolved observations.
Offline regression: `scripts/test.sh tests/test_v2_universe.py
tests/test_v2_membership.py tests/test_v2_capital.py tests/test_v2_daily_cycles.py -q`.
No real, network, full-panel or human acceptance claimed.
