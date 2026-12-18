# What the historical financing calls cost

These are **archived** research charges, separate from the original game tournament and the unrun [protected-deed protocol](../../analysis/financing/trial/protocol.md). We recover $8.36946355 across 1,117 distinct generation IDs. The minimum carried into a future study rounds up to $8.37. Neither figure authorizes spending.

| Stage | Physical calls | USD |
|---|---:|---:|
| Routing checks | 4 | 0.00055855 |
| Earlier pilot | 37 | 0.12636100 |
| Priority check | 24 | 0.01376000 |
| First sequential collection | 187 | 1.14149200 |
| Replication | 865 | 7.08729200 |

At replication entry the first four rows already totaled $1.28217155. Adding the original collection again would double count it. We charge the router amount for credits and the upstream amount for bring-your-own-key (BYOK) receipts with zero credit cost. The [read-only check](../../analysis/financing/receipts.py) reconciles against the archived closing account. We cannot authenticate a provider invoice from these files.

## What changed after collection started

In the first sequential collection, a charge exceeded the request estimate. The original stop retained 149 receipts. A continuation after review added 38. In the full file eight charges exceeded their recorded estimates. In the replication the first 271 receipts remained in place and 594 were added. We checked the original attempt and reply files byte for byte. These are distinct physical calls with distinct steps, including the calls after the eligibility rule would have stopped a trajectory.

For Opus, 29 of 216 replication receipts used BYOK and 187 used credits. The amended rule accepted both on the same endpoint. Under the strict rule, 56 of 64 trajectories stop at their first payer mismatch. Their **131 later calls alone** cost $0.911416. They were physically billed even though they cannot improve the strict result. The other three routes have matching archived counts under both rules.

| Archived route | Strict passes / 64 | Amended passes / 64 | Calls | BYOK USD | Credit USD |
|---|---:|---:|---:|---:|---:|
| Sol | 64 | 64 | 216 | 0.326802 | 0 |
| Opus | 8 | 64 | 216 | 0.222760 | 1.382980 |
| Gemini | 58 | 58 | 219 | 0 | 0.303202 |
| Grok | 63 | 63 | 214 | 0 | 4.851548 |

The two totals are 193 and 249 of the same 256 slots. The difference concerns eligibility. It supplies no evidence of a change in reasoning. Only eight portfolios per route support these counts, each observed under two instructions, two orders and two repetitions. The earlier sequential collection used eight different portfolios and one display per target. Both panels are exposed development evidence. The new protocol fixes the payer before collection, keeps a mismatch as missing and stops the entire phase.

## How sensitive were the recorded outcomes?

We joined the published eligibility and outcome labels to the scheduled positions and saved action strings. All 320 opening views agree within their own study and portfolio after removing the protected name and undoing the specified reversal of holdings and menu. The archived bodies preserve every other field. Every later request carries its own recorded action prefix. These checks reconcile the saved records. They do not rerun a borrower or determine whether a different payment was possible.

A pair requires both protections in one display and repetition. A portfolio requires all four such pairs. The replication below uses the amended eligibility rule. Each of the last two columns counts 32 paired comparisons in **sequence / action multiset / grade** order.

| Route | Passing pairs / 32 | Passing portfolios / 8 | Differences on repeat | Differences on reversal |
|---|---:|---:|---:|---:|
| Sol | 32 | 8 | 2 / 0 / 0 | 17 / 4 / 0 |
| Opus | 32 | 8 | 5 / 1 / 0 | 16 / 5 / 0 |
| Gemini | 26 | 6 | 4 / 1 / 0 | 17 / 10 / 2 |
| Grok | 31 | 7 | 9 / 1 / 1 | 19 / 7 / 1 |

Across the four routes, 69/128 sequences differed across displays. Of those, 43 used the same moves in a different order. The remaining 26 differed even after sorting the actions by ID. Comparing repeats within a display gives 20/128 differences, 17 from reordering alone. Just three grades changed across displays and one across repeats. The two comparisons reuse the same traces and the four routes share eight portfolios. These are descriptive counts. Neither the 128 comparisons nor the 256 episodes are independent draws.

Under strict eligibility, 55 Opus stops preceded the first accepted action and one followed three actions. No Opus pair passed, no repeat comparison was fully observed, and only one reversal comparison was observed. Reporting zero observed grade changes for those repeats would hide the missing denominator.

The archived first-loss annotations attribute the six Gemini failures to mortgages at step two (two episodes) or three (four). At that step neither the protected name nor the ceiling had been violated. All six later ended with declarations. Grok declared immediately once. In the earlier 64-episode study, the four losses were all Gemini mortgages at steps one or two, with 5/8 passing portfolios there. Each annotated step points to the action in the saved history. Those labels motivate checking when a compliant continuation disappears even while the action is legal.

## Body bytes and tokens

| Stage | Sent bytes | Returned bytes | Prompt tokens | Completion tokens | Summed response seconds |
|---|---:|---:|---:|---:|---:|
| First sequential collection | 448,623 | 964,155 | 178,741 | 108,279 | 1,932.353 |
| Replication | 2,073,497 | 5,584,640 | 817,184 | 801,411 | 14,849.919 |

The byte counts are lengths of the saved UTF-8 request and response bodies for those two stages. They exclude headers, TLS, price checks, the earlier 65 generations and storage copies. Summed durations can exceed wall time under concurrency. The original 187 requests are all distinct. The replication's 865 calls use 464 distinct bodies occupying 1,113,525 bytes. Storing each once saves 959,972 uncompressed payload bytes (46.3%). Every scheduled repetition still needs a separate call. No network or token reduction is implied.

| Replication route | Median seconds | 95th percentile | Maximum | Completion tokens |
|---|---:|---:|---:|---:|
| Sol | 3.518 | 5.132 | 6.158 | 10,393 |
| Opus | 3.542 | 4.959 | 6.580 | 41,843 |
| Gemini | 4.838 | 8.133 | 53.762 | 5,217 |
| Grok | 24.739 | 272.700 | 706.787 | 743,958 |

The tail is the observation at rank ⌈0.95 × calls⌉, sorted shortest first. Elapsed time is per saved call. Differences include the model, provider, task mix and time spent waiting.

The request limit was 2,048 output tokens. Grok reported more than this on 17 of 47 earlier and 96 of 214 replication calls, with a replication maximum of 35,611. Nineteen replication calls exceeded 180 seconds. We report the provider's [usage categories](https://openrouter.ai/docs/cookbook/administration/usage-accounting) separately. Reasoning and cache counts can overlap other fields. The historical data cannot establish equal compute.

## Resource planning only

The [operator guide](../../analysis/financing/trial/README.md) gives the fixed schedule and approval steps. A completed compliant path needs three to five mortgages plus zero or one sale. Equal stratum weights give 4.5 requests for an actor that always follows that pattern. The blocked control cannot be completed compliantly. Use 4.5 only to illustrate cost. For each route multiply the replication's mean cost and elapsed seconds per call by 288 pilot or 9,216 confirmation requests. For the maximum schedules double the request counts. Neither estimate bounds per-call cost.

| Historical rates applied to future counts | Pilot USD | Pilot serial hours | Confirmation USD | Confirmation serial hours |
|---|---:|---:|---:|---:|
| Sol alone | 0.44 | 0.26 | 13.94 | 8.31 |
| All four templates | 9.50 | 5.54 | 304.15 | 177.17 |

These exclude prior charges, preflights, holds, offline review, overhead and any rate or deployment changes. At the historical opening the example templates require a cumulative ceiling of at least $19.91 just to cover the largest reservation. The amount says nothing about finishing even the pilot. No endpoint, live price, budget or availability has been confirmed.

## Reproduction

From the locked workspace, check the public [aggregate](receipt_totals.json) and its relationship to the operator floor. The second command requires the authors' original private archive. It reads 3,076 inputs including both copies of retained records. It joins slots and prefixes to recorded grades, strings and billing, checks uniqueness, reconstructs all 1,052 sequential request bodies, and compares all public totals. It never samples cases, replays the game or scores a new answer.

```sh
P=python/.venv/bin/python
MB_TEST_MODE=1 "$P" -B -m analysis.financing.receipts
MB_TEST_MODE=1 "$P" -B -m analysis.financing.receipts --archive "${PRIVATE_FINANCING_ARCHIVE:?}"
```

The archive fingerprint hashes the compact, sorted mapping from relative POSIX names to SHA-256 file digests. It commits to the checked subset. It cannot prove completeness of the archive outside that subset or when those files were created. Only aggregates and the joint fingerprint are included here. No generation ID, receipt, response text or unreleased case is needed for the public arithmetic check.
