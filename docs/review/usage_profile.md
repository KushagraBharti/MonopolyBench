# How much does request accounting retain?

A closed study already stores each full attempt on disk. The [previous report](https://github.com/KushagraBharti/MonopolyBench/blob/f45eac70f2034251a5e11329e712013fb4dbc9d6/analysis/financing/trial/report.py#L28-L80) also kept every decoded step record in memory for its summary and review flags. The [revised collector](../../analysis/financing/trial/usage.py) keeps counts, money, flagged slot numbers and just the observed integer measurements for exact quantiles. It derives missing counts from the number of reservations.

The [fixture](../../analysis/financing/profile_usage.py) creates synthetic metadata for four interleaved routes. It includes missing counts, zeroes and output overruns. There are no prompts, model requests, decisions, study positions, or external services. The larger size matches the maximum number of reservations for four routes. The body lengths are synthetic fields. They do not measure traffic.

| Rows | Storage | Wall ms | Thousand rows/s | Peak process MiB |
|---:|---|---:|---:|---:|
| 9,216 | Full rows | 34.81 [26.73, 42.77] | 265 [215, 345] | 67.30 [66.61, 67.80] |
| | Numeric lists | 21.26 [21.12, 26.01] | 433 [354, 436] | 59.23 [59.02, 59.97] |
| | Integer arrays | 25.21 [23.12, 28.71] | 366 [321, 399] | 57.88 [57.50, 58.80] |
| 73,728 | Full rows | 399.04 [374.95, 481.66] | 185 [153, 197] | 161.88 [161.55, 162.36] |
| | Numeric lists | 178.42 [169.00, 205.46] | 413 [359, 436] | 84.52 [81.91, 86.02] |
| | Integer arrays | 184.56 [169.88, 220.22] | 399 [335, 434] | 66.48 [64.86, 70.38] |

One Apple M5 Pro, macOS 27.3 and CPython 3.14.7. Values are median [min, max] of seven fresh processes per mode and size, rotating order after one discarded warm-up per mode. The [samples](usage_profile.jsonl) include warm-ups. Time includes constructing each metadata dictionary, accumulating, resolving flags and serializing the resulting counts. It excludes startup, digest calculation and other report stages. Memory includes the interpreter and imports. This is a component measurement. It says nothing about provider latency or savings in ledger reads.

On the larger stream, arrays cut median time by 53.7% and process peak by 58.9% against full rows. Lists were slightly faster but used 18 MiB more. Exact quantiles still require storage proportional to the number of observed values. The 6,514 and 14,631 output bytes matched by SHA-256 across all three modes at each size. On the separate handwritten fixture we checked the old and new summaries and flags under full completion, two operator stops, a missing receipt, a BYOK credit charge, missing cost and an invalid reply.

## Reusing the response parse

We also checked a full report on the existing scripted fixture, adding 131,072 ASCII characters to an unused reasoning field in each of 28 mock replies. This is a stress check of parsing. It does not represent observed text or a token count. Before the change, billing and the attempt report each parsed a complete reply. They now share the verified usage fields and discard the decoded text after checking the answer against the received message. The ledger retains the original bytes.

Across seven alternating fresh-process measurements after warm-up, parsing fell from 56 bodies (7,356,606 bytes) to 28 (3,678,303 bytes). This halves local parser input. It does not affect transport, billing or stored payloads. Median full-report wall time was 34.98 ms [29.56, 41.81] before and 27.05 ms [25.90, 41.71] after. Process peaks were 62.53 MiB [62.06, 63.625] and 62.31 MiB [62.06, 62.77]. The timing ranges overlap. An earlier version that held all decoded text to the end of each episode used slightly more memory and gave no clear timing benefit. The [final samples](reply_profile.jsonl) show one digest for the seven report products, 31,078 bytes combined. Their outer manifest necessarily differs because it binds the source and ledger.

The timer covers `report.report` through publication, with a local counter around the JSON decoder. The control is `1972acd6f`. To repeat, run the [scripted fixture](../../analysis/financing/test_collection.py) with socket access blocked as in [the trace profile](../../analysis/financing/profile_traces.py). Patch the fixture's `answer` to append `"reasoning": "x" * 131072` inside its single message, keeping the rest unchanged. Set only the ledger's elapsed-time clock to a constant before writing the mock receipts. Count UTF-8 response bytes at `funding.decode` and its import in `usage`. Compare the concatenation of summary, compressed episodes, compressed attempts, compressed references, queue, review ZIP and Markdown in that order.

## Repeat the metadata profile locally

From the project root with the locked Python environment, run in Bash on macOS or Linux. Each group of three lines reports the same result hash. Drop the first observation per mode at each size.

```bash
set -eo pipefail
export MB_TEST_MODE=1
mkdir -p output
before=$(mktemp -d output/usage.XXXXXX)
git archive f45eac70f analysis/financing/trial | tar -x -C "$before"
for n in 73728 9216; do
  for trial in 0 1 2 3 4 5 6 7; do
    case $((trial % 3)) in
      0) modes="previous lists columns";;
      1) modes="lists columns previous";;
      2) modes="columns previous lists";;
    esac
    for mode in $modes; do
      root=$PWD
      if [ "$mode" = previous ]; then root=$before; fi
      PYTHONPATH="$root" python/.venv/bin/python -B analysis/financing/profile_usage.py "$n" "$mode"
    done
  done
done
```
