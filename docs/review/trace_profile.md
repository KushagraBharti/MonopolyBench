# Reviewing eight flagged episodes

Use the [operator guide](../../analysis/financing/trial/README.md#grade-a-closed-phase) for the private review commands. Use the [software profiler](../../analysis/financing/profile_traces.py) for these measurements. It creates only the existing handwritten unit fixture in a temporary directory. It substitutes one excluded board, fixed action strings, no reference policy and an in-memory HTTP transport. The parent and workers reject socket connects and datagram sends.

```sh
MB_TEST_MODE=1 python/.venv/bin/python -B -m analysis.financing.profile_traces --repeat 7
```

Revision `e79b5bac6144547f7b2b42e04f6947c00ffd9693`, Python 3.14.7 on Apple M5 Pro, macOS 27.3. One software fixture per invocation. The timer covers CLI argument handling, design verification, ledger checks, trace reconstruction and writing results, including the ZIP digest for the batch. Fixture creation, imports, process startup and comparison of the two products are outside it. Alternate order in fresh processes. One uncounted warm-up per mode, then seven measurements. [Samples](trace_profile.jsonl) give the full range.

| Per review of the same eight traces | Individual exports | Queue archive |
|---|---:|---:|
| Wall time, ms | 367.5 [299.0, 466.3] | 58.4 [54.3, 79.6] |
| Traces/s | 21.8 [17.2, 26.8] | 136.9 [100.5, 147.2] |
| Peak process MiB | 58.84 [57.97, 59.33] | 58.16 [57.83, 58.80] |
| Full ledger passes | 8 | 1 |
| Bytes read to hash SQLite | 622,592 | 77,824 |
| Attempt rows read | 224 | 28 |
| Compressed request and reply bytes returned by joins | 277,952 | 34,744 |
| Logical product bytes | 423,930 | 90,602 |
| Files on disk | 96 | 1 |

The queue selects eight failures, including four with missing token totals. All 96 uncompressed members match the individual files byte for byte, including the request bodies, replies, manifests and snapshots. The extra index records both reasons. ZIP sizes can vary slightly with the timestamped ledger digest. Each run uses the same sealed bytes for both modes. Unstarted slots require no private trace.

This saves 84.1% of median wall time and 78.6% of stored product bytes on the fixture. It does not avoid verifying the ledger. A single verification still has to read all attempts, including unselected ones. The archive digest requires a separate 90,602-byte read. SQL payloads, file reads and products are distinct logical measures. Never add them to estimate physical disk traffic. These counts exclude source verification, journal pages, file metadata and temporary storage. There is no external traffic, billing or inference in this measurement.

## Read each distinct request once

The [repeat measurements](trace_recheck.jsonl) at `8b4b7a02347da08458421ae922b8073ce590865c` use the same command and host in a separate session. The 28 attempt records include 14 distinct requests. The old SQL query returned 28,954 compressed request bytes per pass on this ledger. The new reader verifies 14,477 bytes once per pass and checks the reconstructed digest against **every** attempt. The 5,790 compressed response bytes are unchanged. This reduces model payload reads in a pass by 41.7%. A changed stored body and a valid request attached to the wrong step both fail.

| Eight selected traces | Individual | Queue |
|---|---:|---:|
| Wall time, ms | 138.4 [135.8, 193.9] | 25.2 [23.4, 33.1] |
| Traces/s | 57.8 [41.3, 58.9] | 317.8 [241.8, 341.8] |
| Peak process MiB | 58.12 [57.80, 58.47] | 57.88 [57.75, 58.38] |
| SQLite digest bytes | 622,592 | 77,824 |
| Other repository input bytes | 14,320,793 | 1,795,668 |
| ZIP digest bytes | 0 | 90,620 |
| Product bytes | 423,929 | 90,620 |

The profiler charges full length per read open of other repository files, including the source tree commitments. This overhead now dominates logical input volume here. Skipping source verification would weaken the run lock. The two timing sessions differ substantially even for identical paths. Compare individual to queue within a session. No time saving is attributed to the SQL change alone. All 96 files agreed again.
