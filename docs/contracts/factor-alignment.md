# Timed synthetic observations and shapes (#252)

Use the installed `prajna-factor` from the checkout. No workspace or
strategy is required. The [fixture](../../examples/factor-alignment-synthetic.json)
is synthetic. This is a shape and timing preview, not a study, trading
calendar, registered factor calculation, data grant or approved signal.

```sh
sample=$(cat examples/factor-alignment-synthetic.json)
align() { prajna-factor align --sample "$sample" "$@"; }
align --mode independent
align --mode union --shape Asset
align --mode intersection --shape Pair
align --mode intersection --shape Market
align --mode asof --max-age-seconds 88260 --shape Matrix
align --mode union --basis pit_adjusted    # missing_basis_evidence, no substitution
align --mode asof                         # blocked: no age bound
align --mode union --basis retrospective  # blocked: decisions by default
```

The example has two ETF series, Z then A. Their exact-date union is
[8, null], [12, 5], [null, 7]. Independent returns four single-observation
rows, not a cross join. Intersection has only January 6. On that date
Pair (left minus right) is 7, Market (mean requiring every asset) is
8.5, and Matrix (row minus column) is [[0, 7], [-7, 0]]. Matrix preserves
both IDs and per-entry units and reasons; a missing operand nulls that
entry. These are worked projections, not estimates of performance.

For a synthetic negative control, submit a publication in the **second**
01:10 of Shanghai's repeated hour. It is 40 minutes later than the first
01:30. This checks clock handling, not whether a market was open.

```sh
sample='{"scope":"synthetic","decisions":["1991-09-15T01:30:00+09:00"],
"series":[{"asset":"Z","field":"etf_close","observations":[
{"economic_at":"1991-09-14T15:00:00+09:00","available_at":"1991-09-15T01:10:00+08:00","raw":8}]}]}'
prajna-factor align --sample "$sample" --mode asof --max-age-seconds 40200
```

Expect `no_visible_observation`, no source timestamps and no value.
Change the decision to `1991-09-15T01:10:00+08:00`: the observation now
returns 8 at the inclusive 40,200-second limit.

## Caller contract

`prajna_core.factor.alignment.align_sample(sample, *, mode, max_age_seconds=None,
basis="auto", purpose="decision")` returns immutable `Alignment`. Read
`rows` of `Frame(session, decision_at, cells)`. Each `Cell` keeps asset,
field, actual unit, source clocks, elapsed seconds from economic time to
decision, basis, value or reason and any applied adjustment clocks.
`prajna_core.factor.shapes.shape_preview(alignment, shape)` retains these
cells (including `usable_at`, the latest required clock on a successful value)
in its wire report and adds joint outputs when requested.

- Use precisely the fixture keys and `scope: synthetic`. Decisions are
  1–4096 timestamps on strictly increasing Asia/Shanghai dates. Keep
  the complete caller-supplied daily clock, even on all-missing dates.
  All timestamps require ISO seconds and an explicit offset or Z. Output
  preserves original offsets; date comparisons use Shanghai sessions.
  Quote and adjustment visibility and elapsed age use actual instants,
  including across offset changes. The age limit uses exact microseconds,
  not the rounded `lag_seconds` display.
- Give 1–64 distinct ordered asset IDs, each with one catalog field
  (open, close, etf_open or etf_close), up to 4096 raw observations and
  no duplicate Shanghai observation dates. Omit gaps; never supply
  valuations as observations. Use separate aligned inputs for different
  fields of the same asset. Maximum 100,000 aligned cells and 100,000
  matrix entries. Raw measurements must be finite. Earliest synthetic
  times are 09:30 for opens and 15:00 for closes. Actual availability
  cannot predate observation. Use only authorized, already scoped input;
  the preview cannot verify the provenance of supplied numbers.
- Independent, union and intersection use only exact observation dates
  visible at the corresponding cutoff. A date with no visible observation
  remains on the original `decisions` clock, **not** a new quote. Explicit
  basis gaps do not silently remove dates. Independent cannot produce a
  joint shape. Pair needs exactly two assets. Mixed units or actual bases
  never enter a joint arithmetic operation.
- As-of retains every decision. Select the economically latest observation
  already available, even if older data arrived later. Age runs from the
  original observation (not publication); the nonnegative integer
  `--max-age-seconds` bound is inclusive and mandatory only in this mode.
  At 88,260 seconds, January 8 has stale Z and valid January 7 A; no
  invented January 8 observation. Never use carried values as fresh
  quotes or execution evidence. Invisible future events contribute no
  source times or values. An unavailable adjustment does not cause a
  search for an earlier, better-covered observation.
- Each raw observation may additionally carry a `pit_adjusted`,
  `total_return` or `retrospective` packet. Example:

  ```json
  {"economic_at":"2026-01-05T07:00:00Z","available_at":"2026-01-05T07:30:00Z","raw":8,
   "pit_adjusted":{"value":9,"effective_at":"2026-01-05T07:00:00Z","available_at":"2026-01-05T07:31:01Z"}}
  ```

  Require both adjustment times at or before the cutoff. Auto prefers a
  timely PIT packet per cell, otherwise raw (8 here at 07:31 UTC).
  Explicit `--basis` never substitutes. Total return is a ratio, not an
  additional cash leg. Retrospective needs explicit selection and
  `--purpose review` or `--purpose label`; neither relaxes the time gate.
  Neither retrospective prices nor labels are decision inputs. Even the
  default decision timing preview grants no decision eligibility.

No new dependencies. Reuse the daily timestamp parser, field units,
basis vocabulary, JSON contracts and standard library. A single ordinary
as-of key cannot enforce both economic order and delayed publication,
then validate separate adjustment clocks. A bounded visibility sweep
holds the latest economic stamp and keeps the source identity. Run
`pytest -q tests/test_v2_factor_alignment.py tests/test_v2_factor_expression.py`.
