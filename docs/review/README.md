# Can repayment establish planning?

**No.** A borrower needing four of five deeds can select just one to leave out. Counting moves cannot distinguish that calculation from a longer plan. The [paper addendum](../../paper/financing.pdf) gives the proof and the [interactive figure](../../paper/financing.html) compares eight policies. Download and open the HTML locally.

**Review without running the study.** The [source census](original_records.md) follows a bill from the actual menu to the published denominator. The [receipt audit](receipt_totals.md) explains how the same responses gave 193 or 249 passes under two billing rules. The [paper index](../../paper/README.md) includes build and verification instructions.

| Evidence available to a reviewer | What it establishes |
|---|---|
| Committed [game journals and certificates](original_records.md) | Recorded payments, the three separate payment witnesses, offers, menus and creditors. The two priority rules’ payment sets and Game 7 opening search require the [historical branching command](#original-evidence). |
| Committed [comparison summary](summary.json) | The sixteen arm-by-rule counts, stored resampling intervals, size breakdowns and the small-minus-expanded estimate. To verify the resampling itself, the one-target and neither-target split, reversal counts, pruning gains or engine traversal counts, [regenerate the rows](#reproduce-the-completed-deterministic-comparison). The row digest alone cannot establish them. |
| Committed [receipt totals](receipt_totals.json) | Arithmetic under both billing rules. Checking the underlying responses, route identities, timings or charges requires the authors’ private archive. |

## Prospective test of changing only the protected deed

The [new protocol](../../analysis/financing/trial/protocol.md) holds opening finances and the legal menu fixed. Only the deed to keep changes within a display. One instruction requires four mortgages. The alternative requires three or five. Two controls allow either solution or neither. **No new cases have been drawn.** The portfolios below are development evidence.

Always choosing the odd-sized bundle yields the maximum alternative advantage while ignoring the instruction. Before any draw we changed the primary measure to the difference between payments satisfying the assigned instruction and payments satisfying its sibling, grading the **same** actions both ways. The blind rule scores zero. The [structural predictions](../../analysis/financing/trial/support.md#what-simple-rules-can-do) show why even perfect performance would not establish planning depth. The [operator guide](../../analysis/financing/trial/README.md) covers authorizations, exact commands, accounting, replay and independent review.

For an offline software check from the repository root, use the locked Python workspace. After dependency installation, the commands work offline. They draw no study cases and contact no models. The census needs the full saved-game tree. The receipt command checks only the public arithmetic.

```sh
(cd python && uv sync --frozen --all-packages --python 3.14.7)
P=python/.venv/bin/python
"$P" -B -m analysis.financing.evidence
MB_TEST_MODE=1 "$P" -B -m analysis.financing.receipts
"$P" -B -m analysis.financing.trial.prepare plan
MB_TEST_MODE=1 "$P" -B -m unittest discover -s analysis/financing -v
```

For a future closed collection, [verify and export the review queue once](trace_profile.md). The software fixture compares every expanded file before and after compression. The [request accounting profile](usage_profile.md) separately measures time and peak memory for the largest planned metadata stream.

## What changed

We tested the measurement itself. A protected-deed task asks for payment, keeping a named deed clear and respecting a borrowing cap. After any required sale, test one or two deeds to pledge, then zero, one or two to omit. When neither works, declare. A complete portfolio requires both targets in both display orders. See the [local freeze](protocol.md) at `06d9d97ed`, [comparison with published work and implementations](prior_work.md), [counts and intervals](summary.json) and [profiling runs](timings.jsonl).

| Complete portfolios, 1,024 per arm | 6–7 deeds | 8–9 deeds |
|---|---:|---:|
| First non-target action | 4 | 0 |
| Same actions, disregard the borrowing cap in grading | 1,024 | 1,024 |
| Cap-aware greedy | 389 | 109 |
| Take up to two or declare | 202 | 206 |
| Take or omit up to two or declare | 1,024 | 263 |
| Take or omit up to two with greedy fallback | 1,024 | 531 |
| Try up to two, then greedy | 697 | 447 |
| Try up to three, then greedy | 1,000 | 935 |
| Exact enumeration | 1,024 | 1,024 |

The primary contrast is 74.3 percentage points [71.8, 76.9], a 95% percentile range from 10,000 whole-batch resamples. On the larger portfolios, the take-or-omit rule passed both targets 263 times, one target 460 times and neither 301 times. Scoring targets separately gives (2 × 263 + 460) / 2,048 = 986 / 2,048. Reversing the display changed no take-or-omit grade. Only the first-action policy flipped any target grades, 703 in the small arm and 327 in the expanded arm. Post hoc, dropping unaffordable deeds and then taking obviously forced ones raises coverage first to 271 and then 275. Counting each ownership set once leaves 1,019/1,019 and 263/1,024. No trajectories were discarded or retried. The 16 pilot portfolios scored 8/8 and 2/8 and are excluded.

The [counts by size](summary.json) give a second check on what changed. Comparing the two-deed rule with and without omissions gives the following paired gains. Each row has 512 portfolios. Subtract two from total holdings for the number of candidates after removing the prior pledge and the deed to protect.

| Total deeds | Take only | Take or omit | Additional passes |
|---|---:|---:|---:|
| 6 | 103 | 512 | 409 |
| 7 | 99 | 512 | 413 |
| 8 | 93 | 143 | 50 |
| 9 | 113 | 120 | 7 |

The gains sum to 822 [795, 848] on smaller cases and 57 [43, 71] on larger ones using paired batch resamples. Within each size, accepting an omission certificate adds routes while leaving the same direct search intact. Across sizes, eligibility also changes. These numbers cannot isolate a causal size effect.

### Strongest objections

1. **No fresh language-model evidence.** Neither the theorem nor the simulation identifies how any player reasoned. Passing up to seven candidates also has a complete arithmetic solution by checking triples on both sides. No inference about model rankings, training contamination or transfer to real lending follows.
2. **Conditional sampling.** We constructed narrow, feasible bands near sums of two or three principals. The generator rejects easy substitutions. It changes which holdings qualify as size increases. The effect compares two distributions, with no claim about a causal size penalty or typical gameplay. The two display orders change both holdings and menu and do not span all permutations.
3. **Prior exposure.** Development used earlier printed and unprinted cases. A list of exclusion hashes prevents reusing the same deed sets, irrespective of order or mortgages. The origin of the unpublished subset requires the authors' archive to audit. All new draws and grades can be regenerated from the public checkout. The local protocol commit has no independent timestamp.

## Reproduce the completed deterministic comparison

These optional commands **run the offline comparison again**. They are separate from the read-only checks above and from the new model study. Use CPython 3.14.7, a checkout with history and the workspace environment above. Extract only the recorded comparison code, inputs and engine into a fresh directory so a newer engine cannot silently change the verification target.

```sh
set -e
mkdir -p output
D=$(mktemp -d "$PWD/output/financing-reproduction.XXXXXX")
rev=a4c76b8768070c71eb997794d92de1858c18a7a3
git archive "$rev" analysis/financing contracts/data/board.json python/packages/engine/src | tar -x -C "$D"
P="$PWD/python/.venv/bin/python"
F="$D/analysis/financing"
"$P" -B "$F/run.py" --pilot "$D/pilot"
"$P" -B "$F/run.py" "$D/full"
cmp "$D/full/summary.json" docs/review/summary.json
"$P" -B "$F/sensitivity.py" "$D/full/rows.jsonl"
"$P" -B "$F/benchmark.py" "$D/full/rows.jsonl" "$D/timing" > "$D/timings.jsonl"
"$P" -B "$F/check_engine.py" --cases "$D/full/rows.jsonl"
```

The final command takes several minutes. The comparison replays all reachable local moves for each portfolio, merging identical pledged sets and sale status. We checked 85,251 nonterminal states and 477,612 outgoing transitions against engine SHA-256 `122edf5f16db0c4b8e0bd475ded73bf70a2b08065304d0517b8f8e2c98d63e0d`. Legal action sets, debt debits, cash, houses, bankruptcy and mortgages are checked. Display order and the two instructions belong to the diagnostic. The simulator is a downstream evaluator and never drives a live game.

One row in `rows.jsonl` contains the case, both targets, every feasible subset size with multiplicity, both displays, all policy action sequences and capped and uncapped grades. Greedy and the depth-limited searches with greedy fallback try fewer mortgages first, then lower totals and display order. Exact search uses the same tie rule. The take-only and take-or-omit checks use a sorted two-pointer scan with deed identifiers breaking price ties. A policy sees only the current prompt. The sibling target is excluded because construction guarantees that it must be pledged. The visible list still contains that deed by name. Never give the result rows to a respondent.

`portfolios.py`, `study.py` and `check_engine.py` adapt the project's earlier offline financing design. Prices come from [the board](../../contracts/data/board.json). Bills are the distinct debts from $200 to $1,000 inclusive in the [historical census](../research_raw/paper_finalization_2026-11-14/integrated/data/episodes_188.json). The draw rejects 237 prior ownership sets of relevant sizes out of 313 total. To verify these from the original trusted author archive (ZIP SHA-256 `5b7f93f81d204ab828a9d1e4686b2293740a950acf8c85ec24bbc6c9a7db8164`), run `python3 -B analysis/financing/exclusions.py /path/to/extracted/archive | cmp - analysis/financing/excluded.sha256`. The archive contains model records and is excluded from this PR.

## Original evidence

Use `python3 -B -m analysis.financing.evidence` for a read-only source check. The [walkthrough](original_records.md) traces a payment failure, validates the episode and bargaining denominators and shows how to break a join deliberately. It requires no provider or replay.

The original paper's [six checks](../research_raw/paper_finalization_2026-11-14/integrated/README.md) left all 79 data and section hashes unchanged at `8591a7eb7`. The commands write 34 of those paths, including inherited files. The other 45 remain in place. The release ZIP SHA-256 is `0ac5a332817bc5f9350282277c3c441571d8af3bed0c38a84831baec5ec77c37`. Independent joins from saved actions, decisions and events reproduced 188 debt episodes, 128 payments and 920 offers, 918 with acceptance legal. There were 101 retries among 338 liquidation decisions and zero liquidation fallbacks. These observations share twenty games across five seed blocks. We treat them as a census. The previously reported bargaining contrast was composition-sensitive. Its 30.5-point estimate fell to 16.7 [−3.8, 31.9] after excluding offers authored by Grok. The brackets give the central 95% range over all 3,125 ordered draws of the five intact seed blocks. The contrast is the rejection rate on opening swaps completing only the proposer’s color group minus the rate on swaps completing neither side.

The next block reruns historical replay and branching. Recheck all 50,918 historical events, the 60 elimination certificates and the additional Game 7 opening search using the pinned historical engine. The original certificate starts one decision later. Of the 60 eliminations, 56 ended with an explicit declaration and four followed a final mortgage (G7 d338, G9 d194, G18 d344 and G19 d224 identify the episode starts). This split differs from the 56 upper-bound impossibilities, three positive witnesses and one hotel lock.

```sh
A=docs/research_raw/paper_adversarial_2026-10-29/executable_audit
mkdir -p output
D=$(mktemp -d "$PWD/output/financing-history.XXXXXX")
python/.venv/bin/python -B "$A/run_audit.py" --output "$D/reproduced.json"
cmp "$A/results.json" "$D/reproduced.json"
python/.venv/bin/python -B "$A/test_certificates.py"
python/.venv/bin/python -B analysis/financing/check_history.py > "$D/branches.json"
echo "e9dd27a2df9f4c8ed48dae9adbc85e9b7d92945c2c26ed20f1a8ab311dc2114b  $D/branches.json" | shasum -a 256 -c -
```

### Opposite priorities, identical payment sets

As an exploratory check after confirmation, we copied the frozen engine at each of 188 episode openings. Finance one move at a time using the first listed mortgage before any sale, or the first available single-level sale before any mortgage. On each branch, stop on payment, elimination or exhaustion of atomic financing choices. Eight entries have no such choice. Do not interpret a failed atomic path as proof of impossibility. The elimination certificates independently classify those cases.

| Outcome on the same entries | Recorded actions | Mortgage first | Sale first |
|---|---:|---:|---:|
| Paid out of 131 payable | 128 | 131 | 131 |
| Paid out of 57 unpayable | 0 | 0 | 0 |
| Kept all buildings when initial mortgages sufficed, out of 30 | 28 | 30 | 1 |
| Same, among 29 with a sale option | 27 | 29 | 0 |

The two rules paid exactly the observed payments plus G12 d190, G12 d249 and G17 d234. They executed 758 and 834 atomic moves respectively across all states, including pursuing unpayable debts. Their action counts are incomparable to agents allowed bundled sales and early declaration. Selection explains the 30 versus 1. Immediately available mortgages had to suffice, so mortgage priority always kept all buildings. Sale priority sold whenever possible. One opening offered no sale. The empirical comparisons are the identity of the 131 paid bills and the players’ recorded 27/29 preservation rate with both moves available. Neither establishes which choice improves later survival.

For example, G12 d190 starts with $53 against $500. The $130 of immediate principal and $225 of building salvage leave the borrower $92 short. The mortgage-first branch pledges Baltic, Oriental and Vermont, sells one house each on Kentucky, Indiana and Illinois, then borrows $110 against Kentucky. The resulting $518 triggers automatic payment and leaves $18. The [separate six-move payment witness](original_records.md#a-debt-from-input-to-count) leaves $38. The recorded player declared at entry. Find the decision ID in the historical census and use it as the key under `branches.mortgage_property` in the new report. The output includes actions and emitted events. The separate `g7` field preserves the full opening graph. No hypothetical suffix replaces a historical one.

## Cost and performance

The [historical receipt audit](receipt_totals.md) distinguishes actual charges from score eligibility. Under the original payer rule, 193 of 256 replication slots passed. The amended count was 249. Both use the same physical calls and just eight portfolios. No new model result follows.

On one Apple M5 Pro running macOS 27.3, CPython 3.14.7, six rotated fresh-process runs per mode regraded identical pre-generated cases. Values are median [min, max]. Timers cover reading, scoring, serialization and writing through close. They exclude interpreter startup, digest checks, tracing, sampling and resampling. An earlier overlapping run also favored streaming (3.52 to 1.93 seconds). Background load varied. Do not extrapolate these savings to inference.

| Regrade mode | Wall seconds | Portfolios/s | Peak RSS MiB |
|---|---:|---:|---:|
| Rebuild history for each check and prompt | 3.19 [2.33, 4.21] | 662 [486, 877] | 24.6 [24.4, 24.8] |
| Advance once, replay at terminal | 1.62 [1.46, 2.89] | 1,267 [709, 1,403] | 24.5 [24.4, 24.6] |
| Advance once, independent subset checks | 1.36 [1.21, 2.10] | 1,509 [974, 1,688] | 24.5 [24.4, 24.5] |

All modes run the independent checks. Profiling showed menu construction fell from 1,067,524 calls to 398,056. Policy selection and menu construction each still consume about 0.50 s of self time under profiling. The second menu calculation validates the action independently. Removing it would weaken the check. The old replay loop remains only for comparisons.

Each measured pass reads 2,048 JSON lines (1,734,721 bytes) and writes 2,048 lines (10,763,997 bytes). Separate tracing serializes 199,028 prompt/action pairs to compact UTF-8 JSON including line endings (388,428,588 and 5,144,503 bytes respectively). Byte counts and both digests are identical. Those are logical sizes. In normal execution views and actions stay in memory. No worker RPC, model, MCP, database or network calls occur during scoring. No new tokens or provider cost. Disk counts exclude interpreter and code loads, the benchmark's extra output digest read and unrelated OS traffic.
