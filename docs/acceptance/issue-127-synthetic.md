# #127 synthetic data-to-Validation replay

The fixture replays 20 sessions of two synthetic stocks from a calendar response, two raw price archives and one implementation announcement. Each response starts outside the checkout. Synchronization writes the untouched bytes to a private, content-addressed archive and publishes a Parquet build. The authorized Snapshot is exported from that build. The 70/30 Campaign uses 14 sessions for Discovery, including one warmup session, and six for trailing Validation. Each trailing account opens with CNY 3,000 in cash. The operator registers both local plugins and explicitly selects the baseline plugin at Campaign creation.

## Reproduce

```bash
work=$(mktemp -d)
scripts/test.sh tests/test_issue127_data_golden_cli.py -q -s --basetemp "$work/replay"
```

The test executes these public commands with its fixture inputs. `$build_id`, `$snapshot_id`, `$campaign_id`, `$round_id` and `$version_id` are the corresponding fields from each preceding command. The test writes the JSON inputs and plugins in its temporary work directory.

```bash
prajnatrade data sync --data-root "$work/data" --input "$work/incoming/input.json"
prajnatrade data verify --data-root "$work/data" --build-id "$build_id"
prajnatrade data export-snapshot --data-root "$work/data" --build-id "$build_id" --output "$work/snapshot.json"
prajnatrade snapshot seal --store "$work/snapshots" --input "$work/snapshot.json" \
  --full-history --authorization-id synthetic-golden-127 \
  --authorized-start 2024-06-03 --authorized-end 2024-06-28
prajnatrade project init --project "$work/project"
prajnatrade plugin register --project "$work/project" --plugin-config "$work/plugins.json"
prajnatrade campaign create --project "$work/project" --store "$work/snapshots" \
  --snapshot-id "$snapshot_id" --attempts 1 --max-seconds 30 --initial-cash 3000 \
  --transaction-cost-bps 0 --discovery-split 70/30 --decision-policy after-close-common-v1 \
  --discovery-warmup-sessions 1 --dividend-baseline-strategy "$work/baseline.json" \
  --plugin-config "$work/plugins.json"
prajnatrade-agent experiment submit --project "$work/project" --input "$work/experiment.json"
prajnatrade round open --project "$work/project" --store "$work/trusted" \
  --authorization-id synthetic-golden-127 --campaign-id "$campaign_id" \
  --direction-key synthetic-127 --name "Synthetic data replay #127" --input "$work/round.json"
prajnatrade-agent round submit --project "$work/project" --round-id "$round_id" \
  --submission-id golden-127 --input "$work/version.json"
prajnatrade round validate --project "$work/project" --store "$work/trusted" \
  --round-id "$round_id" --version-id "$version_id" --snapshot-store "$work/snapshots" \
  --plugin-config "$work/plugins.json"
```

The test prints the sealed `snapshot_id`, formal `validation_id` and `receipt_hash`. A verified run produced Validation ID
`80a16bdc151d63767bb0b8913462369f397a907ae1c7a97b13d057d44fb0527c`
and receipt hash `2a297c6b7529d41c39a888b4578404947cf84f133ee07ec5f89879d67b84ef2f`.
A fresh Campaign may produce different receipt identifiers.
The operator's full receipt is at `$work/trusted/research-loop-validations/$validation_id.json` relative to the fixture directory. The test verifies the receipt hash and confirms that the three data commands leave the round at zero used Validation allowances. The explicit `round validate` consumes one allowance, and a replay reuses that receipt and debit. The agent CLI can lock the candidate and inspect the published Validation summary.

## Hand reconciliation

The announcement discloses a gross CNY 10 per ten shares on June 21, with June 24 as record date, June 25 as ex-date and June 27 as pay date. The frozen stock pool carries no dividend tax policy. The record-date holding earns CNY 1 per share, credited as a receivable on June 25 and transferred into spendable cash at the June 27 close.

| Session | Candidate cash | Candidate receivable | Candidate NAV | Baseline cash | Baseline receivable | Baseline NAV |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Jun 21, place next-open buys | 3,000 | 0 | 3,000 | 3,000 | 0 | 3,000 |
| Jun 24, fills and record date | 500 | 0 | 3,000 | 2,000 | 0 | 3,000 |
| Jun 25, price drops to CNY 9 | 500 | 200 | 3,000 | 2,000 | 100 | 3,000 |
| Jun 26, hold | 500 | 200 | 3,000 | 2,000 | 100 | 3,000 |
| Jun 27, dividend pays and close rises to CNY 9.50 | 700 | 0 | 3,100 | 2,100 | 0 | 3,050 |
| Jun 28, hold | 700 | 0 | 3,100 | 2,100 | 0 | 3,050 |

The candidate buys 200 shares of `600001` at CNY 10 and 100 shares of `000001` at CNY 5. The baseline buys 100 shares of `600001` at CNY 10. Both retain their positions through June 28. The pay-date balances reconcile as `700 + 200 × 9.50 + 100 × 5 = 3,100` and `2,100 + 100 × 9.50 = 3,050`. The relative total return is `50 / 3,000`. The derived series for `600001` preserves level 10 on the ex-date because `(9 + 1) / 10 = 1` and rises to `95 / 9` on June 27.

This is offline engineering acceptance. Coverage for the actual ten-stock pool requires its separate operator-local verification.
