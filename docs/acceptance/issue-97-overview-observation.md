# Synthetic overview performance observation

This is a manually recorded measurement, not a generated artifact or a
production capacity claim. It records the overview renderer with the close
account reconciliation columns. Reproduce the experiment as described in the
README; results vary by host and run. The deterministic input and output sizes
are generated separately in `issue-97-overview-measurement.json`.

Observed with Python 3.15.2 on macOS 26.7.3 arm64. Each input was a
261,691-byte synthetic receipt with 250 committed sessions, five positions per
session and 250-point candidate and baseline Discovery curves. Inputs were
prepared before timing. `time.perf_counter` measured assembly, HTML rendering
and JSON encoding; `tracemalloc` recorded peak traced memory for that interval,
not total process RSS. One run per input count:

| Receipts | Total input bytes | JSON bytes | HTML bytes | Seconds | Peak traced bytes |
| ---: | ---: | ---: | ---: | ---: | ---: |
| 1 | 261691 | 262106 | 384473 | 0.052498 | 2236927 |
| 5 | 1308455 | 1337438 | 1946434 | 0.249380 | 11141856 |
| 10 | 2616910 | 2745258 | 3963919 | 0.509420 | 22819441 |

This single run suggests roughly proportional growth over these input sizes;
it does not establish a caching threshold.
