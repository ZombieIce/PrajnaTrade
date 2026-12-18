# Synthetic ETF Discovery batch pilot

The native `prajna-discovery etf batch` entry is for **synthetic** engineering trials on an existing authorized, frozen ETF study. It creates no data, permission, Build, cycle or split. It cannot open a real-source receipt or run Formal Validation or Shadow. This pilot is not real-data acceptance of [#430](https://github.com/ZombieIce/PrajnaTrade/issues/430).

Use the installed, noneditable PrajnaTrade runtime and an existing Strategy Package. Omit `--preview-id` for a payload-free preview. For example, in a synthetic workspace with a frozen study named `fixture` and a compatible package `alpha`:

```sh
prajna-discovery etf batch --name fixture --batch cadence \
  --matrix '[{"run":"cadence-monthly","strategy":"alpha","parameters":{"frequency":"monthly"}},{"run":"cadence-quarterly","strategy":"alpha","parameters":{"frequency":"quarterly"}}]'
```

If needed, select the original `--cycle` and `--research-grant` rather than creating another cut. For a package with compute dependencies, include its existing verified `environment_lock` in the corresponding matrix row. The preview binds the ordered 1–100 variants, normalized parameters, installed engine and strategy runtime, exact authorized source evidence, cut, costs and controls. Raw price-only is the default. `--dividends reviewed` binds the reviewed evidence for that cut; only complete coverage enables gross cash-distribution total return. Incomplete coverage remains price-only and carries the exact missing-coverage evidence; it cannot be mixed in a comparison with the unreviewed price-only path.

Repeat the exact request with `--preview-id` set to the returned `batch_id` to run. `--max-new` stages a bounded number of launches if you do not want to hold the existing writer and grant locks across the whole ordered batch. Active runs do not create parallel workers: each candidate executes independently through the existing macOS worker isolation. Each invocation with work reads one allowed projection, and compatible settled controls are copied within that one active view; no data or control cache survives the view.

Use the same request and token plus `--resume` to restore exact completed native receipts and run only missing or retryable variants. `new`, `reused`, `queued` and `retry_exhausted` describe the outcome of this invocation; per-trial status still distinguishes `completed`, `partial` and `failed`. Retries write a distinct native receipt and retain the original; a conflicting, incomplete or damaged receipt history blocks rather than overwrites. All-hit continuation verifies existing receipts and current authority without opening market payloads. `prajna-discovery etf resume` opens a single native trial, and `etf compare` still imposes the existing exact comparison requirements.

This does **not** adopt legacy single runs or results from another batch, installation, source, grant or cut. It does not prove the 14-new/5-existing acceptance example, the real five-ETF path, safe bounded parallelism, or the full-matrix time target. The identity binds recorded installed bytes and module origins in the operator-owned environment, not arbitrary host executable memory, Python-generated `__pycache__` content or a modified Python process or OS. A controlled, verified startup or executable-cache proof is required before extending this identity to sensitive cross-session reuse or real data. Data authority, the compute lock and restricted worker remain independent checks.
