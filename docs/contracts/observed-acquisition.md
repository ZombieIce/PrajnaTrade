# Observed acquisition receipts

The trusted operator uses `prajna-data progress [--task ID]`, `cancel --task ID`
and `sync --strategy PACKAGE --resume ID`. A task is an acquisition attempt,
not a research run. Its random ID and wall clock never enter a Build. A
resumption records `resumed_from`, pins the original query interval even
for auto history, and requires the same package, effective request, provider
origin and data kind. Normal sync may share compatible per-security evidence
across packages. Production, loopback and injected transports do not share
archives.

Progress lives under private market storage, not the Discovery projection.
The detailed receipt records source, symbol, inclusive window, zero-based
retry count (prior interrupted/failed window attempts, not HTTP redirects),
response rows, collection instant, content hash and reuse. Empty completed
queries are saved too. Sina returns a factor series: the displayed window
is the requested price coverage, not the date span of its terms. The saved
count includes reused verified windows and factor responses. Read-only
progress never takes the provider writer lock. Cancellation is cooperative:
the in-flight request can finish and commit. A lost worker lease denotes
interruption. Resume plans from verified provider receipts rather than a
counter, so an interruption between commits cannot force duplicate downloads.

Ordinary sync requests missing Tencent windows and extends Sina coverage.
Use `sync --refresh --start DAY --end DAY` with observed history to check
existing evidence explicitly. This shared-only operation cannot publish a
strategy snapshot. A bounded correction retains both unaffected sides of a
larger raw receipt, records changed dates and prior/new hashes and collection
times, and preserves the original availability of unchanged rows. New or
changed historical bars in the rechecked window are late, not original signal
inputs. Live response timestamps are taken at capture; isolated tests can
supply a simulated clock. Factor revisions remain retrospective valuation
inputs only. Compare a later Build with the original via separate offline
`rebuild` operations; neither refresh nor replay edits an old Build, split,
ledger or strategy package.
