# Issue #112 synthetic release report

Both screenshots use the same approved simulated-tracking release and Shadow Live ledger. Chrome rendered the local HTML files offline at 1280 × 800, 100% zoom, with every disclosure in its default state.

| Ledger field | Verified value |
| --- | --- |
| Latest committed session | 2026-12-03 |
| Observation progress | 2 / 20 sessions |
| Closing NAV | ¥99,950.02 (recorded as 99950.02498750626) |
| Latest anomaly | 518880, corporate action terms unavailable |
| Pending next-session orders | 2, for 159612 and 511260 on 2026-12-04 |
| Actual closing holding | 159612, 9995.002498750626 shares |

**Before · `771dd97`**

![Synthetic baseline first viewport with research summaries and Discovery metrics](issue-112/synthetic-before.png)

**After · Issue #112**

![Synthetic updated first viewport with the latest Shadow Live close and items needing attention](issue-112/synthetic-after.png)

## Reproduce

From the repository root, use a Python environment with PrajnaTrade's test dependencies and set `CHROME` to your Chrome executable.

```bash
work=$(mktemp -d)
fixture="$work/fixture"
git archive 771dd97 src | tar -x -C "$work"
PYTHONPATH=src:tests python docs/acceptance/issue-112/build_fixture.py "$fixture"

render_report() {
  PYTHONPATH="$1" python -m prajnatrade release report \
    --project "$fixture/project" --store "$fixture/project-trusted" \
    --ledger "$fixture/ledger" --release-id "$(cat "$fixture/release-id")" \
    --output "$work/$2.json" --html "$work/$2.html"
}
render_report "$work/src" synthetic-before
render_report src synthetic-after
cmp "$work/synthetic-before.json" "$work/synthetic-after.json"

for revision in synthetic-before synthetic-after; do
  "$CHROME" --headless --no-first-run --disable-background-networking \
    --force-device-scale-factor=1 --window-size=1280,800 \
    --user-data-dir="$work/chrome-$revision" \
    --screenshot="$work/$revision.png" "file://$work/$revision.html"
done
```
