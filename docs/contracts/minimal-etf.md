# Minimal ETF initialization (#225)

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

No new dependency. The operator join adds per-ETF coverage absent from
version counts; it uses the existing calendar cutoff and verified version
reader, not another provider or store. Run
`scripts/test.sh tests/test_v2_minimal_etf.py -q` for offline synthetic
checks. Real local, online and human acceptance are separate.
