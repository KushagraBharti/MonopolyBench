# Reading the research exports

Run journals are the evidence. The trace and summary tables are projections. Keep a game's original archive and its version labels when comparing old and new tables. These corrections do not alter an action, game event, model input or historical release.

## Trace analyzer v3 and failure taxonomy v4

The JSON envelopes and review label format remain v1. The [trace analyzer](../python/packages/telemetry/src/monopoly_telemetry/analysis.py) records its versions and source digests in the summaries. Finding IDs are unique **within one run and version**. Include both in joins. Do not transfer historical reviewer labels by row number.

- Generated review links resolve relative to the file containing the queue. A live JSONL queue links the run journals that exist, including the replay steps if present. An exported CSV queue links the current CSV tables, even when the original run with older findings is omitted. Preserve inherited links separately in `prior_review_queue.csv`.
- A game can end without requesting a decision. Either journal may be empty or absent then. A recorded request still requires its resolution and, for a saved export, an action. A verified operator stop is the diagnostic exception described below.
- Count resolutions once. A restart can log another start for the same decision. A repeated resolution, mismatched action, conflicting participant or ambiguous event claim invalidates the affected join. In the twenty railway games and eight earlier games there are 10,687 starts and 10,685 unique resolutions with matching actions. The extra consecutive start in each of frontier 166 and 172 differs only in timestamps.
- A decision can emit a request for its successor. The request carries its own decision ID. Other events link through the resolution's explicit event IDs. A thread begins with its proposal or auction start event, even when the same property or exchange index recurs. An interrupted thread is censored. Event records name the actual counter author or respondent. Initiator and counterparty stay on the thread. A missing decision link is listed explicitly.
- A fallback has one failure row and one generated review item. Validation issues keep the attempt index and the response model when present. An unsuccessful retry is a separate outcome. A high rent or a bid above list is an observation. Neither establishes a mistake. The every-25th calibration sample skips decisions already queued and is a review aid, with no claim of representative sampling.
- Keyword matches are whole phrases within one channel and attempt. One candidate can cite several sources. The legacy 0.35 review weight has no statistical calibration. Even a matched private statement does not establish deception or a public promise.
- In asset flows, `amount` is the recorded purchase price, mortgage principal or release cost in game dollars. A zero-price creditor transfer stays zero. `count` is a building count. In cash flows sum only `CASH_CHANGED.delta`. Rent records explain movements already present in that ledger.
- A valid operator stop can leave a final unanswered menu with or without a decision start. Diagnostic traces retain its ID in `unanswered_request`, include the marker hash and count no resolution or failure for it. The separate replay report checks the engine boundary. Exclude these runs from completed-game analyses.

For a concrete discrepancy, inspect the first railway game's `run/events.jsonl` at sequence 124. Player p4 countered an offer initiated by p1. Its historical negotiation table attributes the counter to p1. At sequence 1455 the mortgage principal is 200 while the old asset-flow value is null. Across the twenty archived railway games, the 66 fallback decisions produced 132 historical failure rows and 198 queue entries labelled fallback. These are downstream duplication errors. They do not imply extra provider requests or change the study's liquidation denominator.

### What went wrong on an attempt?

Distinguish the resolver's observation from what reached it. [OpenRouter documents](https://openrouter.ai/docs/api_reference/errors-and-debugging) failures within an otherwise successful HTTP response. In 28 saved games, 47 attempts have `reason=missing_tool_call`. Check `raw_response.error`, each choice's error and finish fields, then the client error and status. Of the 47, 16 contain explicit provider errors on HTTP 200, three have `error_type=invalid_json` and two reached a length limit. The other 26 have none of these markers. A valid response with a length marker alone is still valid. All 21 affected first attempts were retried successfully. In the twenty railway games the fourteen provider errors also account for the entire difference between the cost conventions below.

For example, in railway game 20 at turn 84, decision 274, inspect both attempts on line 550 of `run/decisions.jsonl`. The first response has a 502 error inside HTTP 200. The second yielded a valid move. Counting a rules failure here would misdescribe a later step in a liquidation. Counting two decisions would inflate exposure.

The [taxonomy](../contracts/taxonomy/failure_taxonomy.json) assigns one diagnostic per failed attempt. Inspect `details` for the recorded outcome, reason, validation errors and delivery evidence. Six attempts in the older eight games have two field errors apiece. A failed attempt does not support the eventual applied action or events. A deterministic fallback and an unsuccessful retry are **decision-level** outcomes. Filter by type and join on run, decision and zero-based attempt index before computing a rate. A count of findings has no single denominator.

### Reading a batch of reports

The [batch reader](../python/packages/arena/src/monopoly_arena/batch_findings.py) groups by the participant assigned to the seat. A dated reply ID or fallback route can differ. Top findings keep their original `model_id` alongside `batch_participant_model_id` and `batch_source`. Use run ID, source filename and finding ID within an archived version. In the 28 archives, analyzer v1 reused 72 IDs across ledgers. There are 72 trace-tagged fallbacks in failure files and 1,255 failure-tagged review candidates in trace files. The source file determines the historical count. Preserve the row tag too.

Version 2 of the batch breakdown checks file identities, duplicates within files, version consistency and totals against available saved summaries. Its 200 highest priority records are selected in stable order. A present empty file contributes zero. A missing file goes into `missing_run_ids`. Review `incomplete_run_ids` before using the reports. Model cards retain the v1 envelope. `behavior.failure_sources` separates the counts and number of runs for each taxonomy and analyzer. A batch with mixed, unrecorded or incomplete evidence has no comparative failure ranking. Even a complete ranking orders **volume of findings**. More turns or more seats create more opportunities.

As a check, group the saved `failure_summary.json` and `trace_summary.json` files by taxonomy. The eight v1 games have 246 failure rows and 4,065 trace rows. The twenty v2 games have 2,233 and 6,715. Of these 2,479 failure rows, 364 were large rents and 37 were auction prices above list. Neither observation establishes a mistake. Comparing those historical counts with a v4 diagnostic rate would confound changes in play with changes in measurement.

## Games, seats and repeated seeds

New full-game cards keep the v1 envelope and mark `metrics_version = seed_blocks_v2`. The corresponding leaderboard and statistical summary are v2. On earlier cards `full_game_count` and leaderboard `game_count` could count seats. Recompute from the run index before comparing versions.

- One completed run with a scorecard mentioning the model contributes one game, including when it holds multiple seats. Duplicate run IDs stop publication. Model cost uses one participant receipt per such game. A missing or conflicting amount leaves total and cost per game null. A confirmed zero-call game with zero spend contributes zero. The separate batch budget still includes unsuccessful runs. The statistics file describes completed runs and reports exclusions and missing observations.
- Each occupied seat contributes to win rate, rank and net worth. Two games at $2 each with two seats for the same model in each game and two winning seats give **2 games, 4 seats, $2 per game and 50% wins per seat**. One shared seed gives one block. A winning and a losing seat can belong to the same game. Diagnostics retain their own source coverage.
- [Intervals](../python/packages/arena/src/monopoly_arena/batch_statistics.py) assume independent seed blocks, fixed assignments and complete observations. Let `w_s` be the share of observations in block s and `K = 1 / sum(w_s²)`. The win interval clips the pooled rate plus or minus `sqrt(log(40) / (2 K))` to [0, 1]. This applies [Hoeffding's inequality, theorem 2](https://doi.org/10.1080/01621459.1963.10500830) to bounded block contributions. Even unanimous outcomes have uncertainty.
- For net worth and per-game means, sum residuals around the pooled mean within each seed to obtain `R_s`. The approximate 95% margin is `1.96 sqrt(G / (G - 1) × sum(R_s²)) / N` for G observed seeds and N observations. This is the intercept-only cluster correction discussed by [Cameron and Miller](https://facultysites.dss.ucdavis.edu/research/Cameron_Miller_JHR_2015_February.pdf). We suppress it for zero estimated variance or K below 50. That cutoff is a reporting choice. It cannot guarantee coverage for highly unequal or dependent blocks.

Both intervals are null with fewer than two seeds, missing seed IDs or missing outcomes for that measure. The leaderboard still sorts by per-seat win rate, then average net worth, then lower total cost. Missing fields sort last within a tie. Treat convenience seeds, adaptive stopping, shared provider shocks and selective completion as descriptive only. These marginal intervals cannot establish a paired model difference or a financing effect. Use the separate prespecified financing analysis for that contrast.

Review queue publication and API edits take the same per-run file lock outside the artifact directory. Finalization refreshes analyzer rows and rereads manual and unmarked legacy items under that lock. Retry with the original item or label ID and payload after a lost receipt. Changed content under an existing ID conflicts.

### Batch publication measurements

The [offline profiler](../scripts/profile_batch_reports.py) writes disposable ledgers for 20 four-seat games, 7,000 decisions and 8,700 attempts, including 1,700 retries without usage. These are software fixtures. The script never starts the engine or contacts a provider. Each sequence publishes after adding each game and once more with all 20. It accounts for the accumulated cost of all 21 refreshes, including writes, usage exports and checksums.

Baseline `81d97fe9d` (#76) rebuilds from the ledgers. The combined publisher at `b9886851f` uses one `BatchReports` per batch, with the app billing and reconnect changes through #80 (be1371ffa) and financing through #62 (c1039af3c) present. One warmup per version preceded seven alternating pairs on the same arm64 Mac with Python 3.14.7. Each sample used a fresh Python process. Wall times include publication only. Peak RSS includes imports and fixture creation up to the last refresh, before reading back the finished reports.

| Metric | Baseline | Combined |
| --- | ---: | ---: |
| Sequence seconds, median (range) | 4.559 (4.518–4.928) | 1.129 (1.114–1.162) |
| Refresh p95, ms | 407.697 | 80.295 |
| Refreshes/s at median | 4.61 | 18.60 |
| Peak MiB, median (range) | 423.66 (422.98–425.19) | 173.69 (173.28–174.56) |
| Source opens | 1,150 | 310 |
| Source bytes read | 311,737,170 | 51,714,540 |
| Report bytes reread for verification | 460,670,292 | 34,149,838 |
| New or replaced report bytes | 460,889,743 | 447,587,074 |
| Total logical bytes | 1,233,297,205 | 533,451,452 |

Median sequence time fell 75.2%. Total logical file traffic fell 56.7%. Most savings came from fewer reads. Reports still include the full per-call history. File sizes on full reads and replacements measure logical bytes, excluding operating-system metadata, caching and physical block overhead. The p95 is the nearest rank across 147 refreshes per version.

Measured seconds in pair order were 4.559, 4.550, 4.563, 4.518, 4.542, 4.928, 4.657 for baseline and 1.145, 1.114, 1.123, 1.126, 1.141, 1.129, 1.162 for combined. Two earlier sets of seven matched pairs gave baseline and revised medians of 4.906 s and 1.200 s before the last card changes, then 8.477 s and 1.894 s before the last review changes. Treat the timings as load dependent. All 14 sequences matched on the call ledger, queue, top findings, failure summary and review cost aggregate after normalizing the temporary root and creation timestamp. Each final manifest was checked against the bytes on disk. Model cards and uncertainty fields intentionally changed as described above.

To isolate reuse from the method changes, a separate check compared the combined code with and without a retained `BatchReports`. With a fixed report clock and the same destination, all 32 files including manifests matched byte for byte at prefixes of 1, 2, 10, 20 and again 20 games. Interruption checks also withdrew a cost, replaced same-size evidence, changed a queue and removed a generated download before republication.

Run from the repository root on macOS or Linux. The baseline loads its own packages with the current fixture generator. Repeat the pair in reversed order on alternate passes.

```bash
mkdir -p output/peer-audit
baseline=$(mktemp -d output/peer-audit/compare.XXXXXXXX)
git archive 81d97fe9d python/packages/{arena,engine,telemetry}/src contracts | tar -x -C "$baseline"
src="$baseline/python/packages"
MB_TEST_MODE=1 PYTHONPATH="$src/arena/src:$src/engine/src:$src/telemetry/src" python/.venv/bin/python -B scripts/profile_batch_reports.py --mode fresh
MB_TEST_MODE=1 python/.venv/bin/python -B scripts/profile_batch_reports.py --mode reuse
```

## Eligibility of saved evidence

Since version 3 the game and negotiation exports have separated five fields in `source_status` and the negotiation CSV files. The final event, completion marker, replay format, recorded verdict and match to the original event digest answer different questions. Missing evidence stays missing. The loader checks the run ID and event count, hashes the canonical journal before annotation, checks both component reports in replay v2 and rejects contradictions. The engine [defines canonicalization](../python/packages/engine/src/monopoly_engine/replay.py). The [replay writer](../python/packages/arena/src/monopoly_arena/replay_verification.py) stores the outcome. No engine replay happens during export.

| Saved journal | Games | Recorded replay | Completion marker |
|---|---:|---|---|
| Railway | 20 | v2 passed | Complete |
| Earlier | 5 | v2 passed | Absent |
| Earlier | 2 | v1 passed | Absent |
| Earlier frontier 191 | 1 | v1 failed | Absent |

The 28 original event hashes and counts agree with their reports. The [failed report](../saved_games/frontier-191-mock-83265-81ed4937-openai-gpt-5-5/run/replay_report.json) first diverges at zero-based index 669 on the validity and error fields of a model response. Its format supplies no separate state verdict. Retain this failure in the audit and exclude it from claims needing verified replay. A hash match binds the saved original stream to a report. It cannot authenticate the replay implementation or the provenance of every request.

## Expanded game metrics v4

The [per-game analysis](../python/packages/telemetry/src/monopoly_telemetry/expanded_metrics.py) reads a complete journal, a summary and the board contract. It refuses to replace a report. For later use choose a fresh directory with `python/.venv/bin/python -B scripts/analyze_saved_game.py "$GAME" --output-dir "$FRESH_DIRECTORY"`.

| Question | Evidence and denominator |
|---|---|
| Did a player buy a deed directly? | Match the purchase to the same player's debit and amount. Distinguish direct, auction, trade and zero-price creditor receipts in `property_acquisitions.csv`. Reconcile auction purchases to final awards. |
| Did a counter revise the offer? | Compare both bundles from the original initiator's side. Changing speaker or reordering the same deeds is insufficient. Preserve the author of the final submitted offer. |
| Who dealt with whom? | Use the two rows in `trade_player_episodes.csv` for role-specific exposure. In v4 `other_player_id` is relative to the row player. Join on `trade_id` **within run and version** for terms and outcomes in `trade_episodes.csv`. The original counterparty stays fixed on the episode. |
| Was the proposal accepted? | Count completed trades, including expirations. Show censored proposals separately. Use closed observed auctions for win and participation rates. |
| Who repaid a loan? | Follow the lien through each transfer. Record the originating and paying players. Only uninterrupted ownership counts toward same-owner cycle cost. A return to the bank closes a lien without a payoff. |
| What did servicing cost? | Sum recorded release charges above principal for the paying holder and interest charged separately on received trade bundles. A fee reported only at bundle level stays at player level. |
| Did cash recover? | Begin at the engine opening balance. Count each player's cash events through the first recovery of each pre-shock balance. Report censored shocks separately. Require the final ledger to agree with the run summary. |

The v3 player projection assigned two meanings to `counterparty_player_id`. For an A proposal countered by B, the row for B could name A as both original parties. The [two-role fixture](../python/packages/telemetry/tests/test_expanded_metrics.py) now stores just the keys and roles in that table, 96 bytes versus 1,122 in v3. The trade and player summary tables match v3 byte for byte on this fixture. When migrating older player rows, use the original episode for party IDs.

The archived twenty-game cohort has 944 `PROPERTY_PURCHASED` events. The event name alone cannot distinguish 475 direct purchases, 72 auction wins and 397 creditor receipts. The first stored balance happened to equal the opening balance in all 28 archived games. The fixture below covers a later first snapshot. These generic projection issues need separate evidence before attributing an error to a paper's independent calculation.

## Standard analysis v6

The [runbook](../analysis/analysis_automated.md) replaces the in-place refresh workflow. The CLI builds a fresh archive outside the input tree. The cloud finalizer already wraps its staging directory in a ZIP. It includes the analysis once. The standalone CLI still produces a separate analysis ZIP. Generated files and original evidence have different roles.

The twenty railway `decision_type_counts.csv` files sum to 13,978. There are 6,989 resolutions, one for each applied move. All 6,989 historical resolution rows have blank action types and all 50,918 event rows have blank player IDs, including events with explicit actors. Since v2 the applied choice comes from `final_action.action`, checked against `actions.jsonl`. Actor IDs come from `actor.player_id`. Engine events can have no actor. No private thought text is needed in these columns. Prior queue rows stay separate from regenerated findings.

The first file for each turn is a checkpoint. In game 1, `state/turn_0216.json` records START_TURN and `turn_0216_snapshot_0001.json` records GAME_OVER. They differ on ownership. Tables record both with separate flags. Plots show canonical checkpoints only. In eight earlier games the terminal file itself is canonical. Final balances come from the summary and must agree with the cash ledger and terminal snapshot.

Across those 28 sources, 4,645 canonical checkpoints and 20 later terminal observations are distinct from 10,667 decision snapshots. All 15,332 saved boards account for 32 houses and 12 hotels including the bank. Terminal cash, bankruptcy and all four reported asset estimates agree for 112 player records. These are direct field reconciliations. The v3 standardizer additionally checks stock conservation across included checkpoints, the board contract and each closing deed against the projected event ledger. Equal prices can hide a changed deed in a balance-only check.

Across all 28 saved games the 12,469 usage rows match recorded attempt identities. Of those, 1,604 lack both cost and total tokens. There are 144 rows flagged for deterministic fallback on 72 distinct decisions. These are field counts, independent of the new tables. Use `fallback_rows` for distinct fallback decisions in a seat and `fallback_model_calls` for calls to an alternate configured model. Every reported total requires complete coverage. Known subtotals and missing counts survive at both seat and turn level. The original summary can report a partial token subtotal. Do not add reasoning tokens to a provider's total.

Version 6 adds `resolver_outcome`, `resolver_reason`, `response_model_id` and `delivery_issue` to `per_call_usage`. An interrupted physical call cannot inherit its replacement's outcome. `invalid_attempts` counts recorded validation errors at the attempt level, including delivery problems. For seat comparisons use `participant_model_id`. Inspect `requested_model_id` and `response_condition` for the original request and `response_model_id` for the literal response identifier when available. In 1,908 of 3,790 older rows the returned ID differs from the usage ledger's ID, often by a version or date. That alone does not establish a fallback.

### Which cost did a saved game record?

Since v4, standard game tables retain `cost` from the attempt ledger. The [historical accounting code](../python/packages/telemetry/src/monopoly_telemetry/execution_cost.py) adds upstream cost to an explicit BYOK call **or** to a zero gateway charge. A second measure, `credit_plus_byok`, counts gateway credits and adds upstream costs only for an explicit customer key in `raw_usage.is_byok`. A missing flag, amount required by that rule or unsettled bill leaves the second measure blank. The [OpenRouter field definitions](https://openrouter.ai/docs/cookbook/administration/usage-accounting) distinguish credits and provider cost. Neither measure establishes who ultimately paid an invoice. The prospective financing study has a separate approval ledger.

| Archived calls | Recorded cost coverage | Recorded subtotal | Credit plus BYOK coverage | Credit plus BYOK subtotal |
|---|---:|---:|---:|---:|
| Twenty railway games | 7,076 / 8,679 | $141.7078384 | 7,076 / 8,679 | $141.3942324 |
| Eight earlier games | 3,789 / 3,790 | $113.84159595 | 0 / 3,790 | Unavailable |

In the twenty games the two measures cover exactly the same calls. Router credits sum to $76.044988 and explicit BYOK upstream amounts to $65.3492444. All $0.313606 of the difference comes from 14 non-BYOK calls with zero gateway cost and positive upstream cost. All 14 are HTTP 200 replies with a 502 error inside the choice and a valid second attempt. For instance, see [game 20, decision 274](../saved_games/railway-research-8-games-2026-10-26/game-20-115turns-0d6c065e/run/decisions.jsonl#L550). Retrying did not erase the first usage record. The earlier ledgers have no raw payer flag. Do not treat those missing values as zero or add the two columns together.

To check this directly, filter the original `run/usage_attempts.jsonl` files by `usage_accounting_version`. The twenty games use `usage_accounting_v3` and the eight earlier games use `usage_accounting_v1`. Read decimal amounts, count every row and keep the non-null `cost` values. On the same v3 rows sum `raw_usage.cost` and add `raw_usage.cost_details.upstream_inference_cost` when `raw_usage.is_byok` is true. The [CSV projection](../python/packages/telemetry/src/monopoly_telemetry/saved_usage.py) checks decision, call, seat and attempt identities, including extra interrupted requests with their own IDs. It uses the ledger's normalized gateway and upstream amounts. These agree with the raw fields on every covered v3 call.

### How many requests left the decision loop?

A decision may have a corrective retry or a changed response format. A request within either stage may fail and be sent again. Compare the two ledgers separately. The [cloud client](../python/packages/arena/src/monopoly_arena/cloud_client.py) records a request intent before transmission. That alone cannot prove a provider received it.

- The twenty games contain 6,989 decisions, 8,679 resolved attempts and 8,687 cloud request records. All 8,679 usage IDs have the same decision and stage in the cloud data. The eight additional records are five timeouts and three network errors, each followed by transport attempt 1 in the same initial stage. None has an HTTP status, generation ID or known cost. In the full cloud ledger, 7,076 prices are known, 1,603 are missing and eight are unresolved. The full cost remains unknown.
- Version 5 reads `cloud/execution_cost.json` once per game if present. It is available in staging before the final ledger is packaged. The 20 files total 5,798,352 bytes. Their call details agree with all 8,687 records in `cloud/ledger.json`. Only the extra rows need a separate table. Missing call IDs, duplicate IDs, an unmatched usage row, a wrong stage or a contradictory generation invalidate the join. Neither estimates nor unverified amounts enter the known subtotal.
- Supply the game root for this check. The manifest fingerprints the cost file separately under `cloud_source_sha256`. The `--copy-run` option includes this one file alongside the raw run and quality checks. The CLI does not copy the cloud request store. When the file is absent the cloud counts are unavailable. A present, verified empty ledger reports zero.

### Reviewing retry and token coverage

The [cost review](../python/packages/telemetry/src/monopoly_telemetry/experiment.py) retains the `review_cost_aggregate_v2` envelope and labels the new counters `review_metrics_v2`. Older aggregates counted calls with the decision's retry or fallback flag. The flags apply to the entire decision. Use `calls_on_retried_decisions` and `calls_on_fallback_decisions` to reproduce those historical counts.

| Twenty railway games | Unit | Count |
|---|---|---:|
| `calls_on_retried_decisions` | Every flagged linked request, including originals | 3,380 |
| `retry_call_count` | Linked resolver requests after stage zero | 1,690 |
| `retry_decision_count` | Stage one, once per decision even with further attempts | 1,690 |
| `calls_on_fallback_decisions` | Linked requests on decisions ending in a default move | 132 |
| `fallback_decision_count` | Decisions ending in a deterministic default | 66 |
| `fallback_call_count` | Calls explicitly routed to an alternate model | 0 |

An older format without alternate-model flags leaves that count null. The reported model string stays in `by_model`. Compare seats using `by_participant`, which uses the ledger model when the participant field is absent. `decision_count` counts records in the decision usage ledger. `linked_decision_count` counts stage-zero attempts linked to a resolution. An unlinked physical charge remains in spend. Transport retries outside both usage journals need the separate cloud records above.

Totals for incompletely reported fields are null. Inspect `known_subtotals` and `missing_by_field` for partial reporting, and check missing ledgers separately. The 20 games report 39,432,549 tokens on 7,076 of 8,679 attempt rows. Two older summaries (`mock-39153` decision 75 and `frontier-191` decision 389) give the price of one attempt as the decision total while another attempt lacks a price. The projection preserves `recorded_cost` and marks the total unknown.

The queue gives failed runs priority, takes up to 25 calls with the largest positive charges and 25 with the largest reported reasoning counts, and spreads remaining slots over eligible reliability records in ledger order. One call can have multiple reasons. This is a diagnostic sample with a 500-item limit. It cannot estimate prevalence. In a read-only check of the 20 games in path order, the previous queue showed 476 distinct calls across 14 games. The new one includes 500 distinct calls across 20 games and reports 2,905 omitted items. A costly auction or trade no longer gets a suggested economic error label purely from its decision type.

### Software measurements

Seven repetitions after one warm-up per mode on an Apple M5 Pro, macOS 27.3, CPython 3.14.7. Alternating order, one fresh process per measurement. Values show the median and full range. Peak resident memory includes the worker interpreter. [Recorded samples](research_export_timings.jsonl) and [measurement code](../scripts/profile_saved_exports.py) are included. Use revision `25cb1fe153cf6dd9ad8c7c4de539f33ee605c4af` with history and the Python workspace dependencies for the exact software fixture. The current profiler pins the three optimization revisions separately and checks that repeated current exports agree. Its padded input now includes both requests and responses. Compare modes from the same invocation. Later table schemas and bytes differ from the recorded samples.

```sh
mkdir -p output/mpl
MPLCONFIGDIR="$PWD/output/mpl" python/.venv/bin/python -B scripts/profile_saved_exports.py --repeat 7 > output/export_timings.json
```

| Workload | Wall ms | Units/s | Peak MiB | Journal opens / bytes | Product bytes |
|---|---:|---:|---:|---:|---:|
| Padded data, two reads | 66.9 [60.1, 73.5] | 7,648 [6,967, 8,522] | 148.6 [148.3, 151.5] | 6 / 50,963,304 | 0 |
| One read, retain full rows | 27.0 [23.3, 33.3] | 18,944 [15,364, 21,962] | 65.8 [65.7, 66.0] | 3 / 25,481,652 | 0 |
| One read, compact, check and hash | 36.1 [30.3, 43.3] | 14,197 [11,837, 16,880] | 31.2 [31.0, 31.5] | 3 / 25,481,652 | 0 |
| Staging hook at b96ba5e04 | 2,130 [2,052, 2,565] | 0.47 [0.39, 0.49] | 196.3 [196.2, 197.7] | 6 / 22,294 | 1,945,613 |
| Staging hook v2 | 962 [765, 1,181] | 1.04 [0.85, 1.31] | 104.3 [103.5, 104.6] | 3 / 11,147 | 257,347 |
| Local v2 tables with ZIP, no PNGs | 60 [54, 79] | 16.59 [12.69, 18.51] | 30.2 [29.9, 30.7] | 3 / 11,147 | 98,584 |

The first three rows time loading 512 padded records after imports. The original loader column implements the two old read loops. The checksum compares every event and action plus the common resolution identity, actor, turn, emitted IDs and applied action. All 21 projections agree. The intermediate pass is fastest. Retaining the joins and SHA-256 checks costs about 9 ms at the medians and cuts peak memory by another 34.5 MiB. Halving reads of the three journals would avoid 397,070,011 logical input bytes for the twenty railway games and 200,801,989 for the eight earlier games, based on file lengths.

The last three rows time one export of the same hand-written unit fixture including module imports. The full product intentionally changes the metrics, replaces 23 separate figures with three panels of related plots and omits the redundant nested ZIP. Together these changes reduced median time by 54.8% and staged output by 86.8%. The tables-only path still writes a local ZIP. Its much shorter time implicates plotting and imports as the main remaining cost for this small input. Larger games can have different bottlenecks.

Input counts cover complete reads of the event, action and decision journals, excluding snapshots and other inputs. Product sizes are final logical file lengths before outer packaging. No inference, API, MCP, worker RPC or network traffic is required for these offline jobs. The worker rejects Python socket connections and datagram sends. No claims about physical disk traffic, provider latency or live download sizes follow from these measurements.

### Recheck with v3 validation and figures

The [second set of measurements](research_export_timings_v3.jsonl) uses the same command, machine, process isolation, warm-up and seven repeats as above at `40c19a7fbb799a8796a86f0799133b61d746f063`. It includes the updated handwritten fixture. Compare within this table. The previous set used shorter trade records and a different set of checks. Wall time starts before importing the exporter, after fixture creation and interpreter startup. The loader-only timer starts after imports. Ranges are observed extrema, not estimates of service latency percentiles.

| Workload | Wall ms | Units/s | Peak MiB | Input opens / bytes | Staged bytes |
|---|---:|---:|---:|---:|---:|
| Padded, former loaders | 61.9 [56.8, 74.1] | 8,269 [6,909, 9,019] | 148.8 [148.5, 151.6] | 6 / 50,963,304 | 0 |
| Padded, one full read | 21.0 [20.0, 25.3] | 24,396 [20,253, 25,606] | 66.0 [65.9, 66.2] | 3 / 25,481,652 | 0 |
| Padded, checks and projection | 31.2 [27.4, 36.3] | 16,434 [14,107, 18,677] | 31.1 [30.8, 31.3] | 3 / 25,481,652 | 0 |
| Original staging | 1,835 [1,487, 2,054] | 0.54 [0.49, 0.67] | 196.0 [195.4, 197.4] | 16 / 55,845 | 1,946,349 |
| v3 with earlier figures | 765 [585, 1,248] | 1.31 [0.80, 1.71] | 104.7 [103.7, 105.6] | 12 / 47,954 | 262,692 |
| v3 with new figures | 629 [574, 888] | 1.59 [1.13, 1.74] | 93.1 [91.8, 99.2] | 12 / 47,954 | 259,832 |
| v3 with one board read | 642 [524, 747] | 1.56 [1.34, 1.91] | 92.5 [91.5, 98.0] | 10 / 37,518 | 259,832 |
| v3 tables and ZIP only | 53.2 [48.5, 62.7] | 18.78 [15.94, 20.60] | 30.3 [30.1, 30.7] | 10 / 37,518 | 104,663 |

The export rows count logical reads of **all fixture files and the board** before packaging. Each open of an input is charged its full length. Imports, fonts, output verification and the outer archive are outside the byte counts. Input SHA-256 over the path-to-digest map is `d62bbfbc5beea0cf0ec3b2177878416a8a8931593ddad03567a3879785be24f2`. Padded data uses 512 records. All 21 common projections agree. Journal reads on the export drop from 22,834 bytes to 11,417. The remaining reads include the contract and snapshots.

- Original staging to final v3 reduced median time by 65.0%, peak memory by 52.8%, input bytes by 32.8% and staged bytes by 86.7%. This comparison includes different analysis semantics and a different output set.
- Within v3, the new plots reduced median time by 17.7%. Across the three v3 staging modes, all 21 non-image exports have identical digests. One board read saved two opens and 10,436 bytes more, with all 14 complete exports identical including PNGs. That last change was 2.0% slower at the medians. Keep it for one consistent board and lower read volume. The tables-only time includes a ZIP and still reflects a large remaining cost from figure generation and imports in a cold process.
- For the first checkpoint of each observed turn, one row per seat preserves ties. Seats follow the roster in `players.csv`. The turn axis spaces observations equally and labels the recorded indices. Color scales differ by panel. For long games use the tables for exact numbers. The count panels share a zero origin and scale. Call plots separate reported zeros from missing values. All three products describe one game without population uncertainty estimates.

## Negotiation tactics v3

Use [the offline command](../analysis/analysis_automated.md#focused-exports) with a new destination. The [analyzer](../scripts/analyze_negotiation_tactics.py) answers how often a **recorded participant's submitted offers** contain specified features. Participant IDs define the groups even when display names change. Requested and reported models, attempt numbers, event IDs and public message IDs remain on the offers. Multiple seats sharing a participant model contribute to its pooled count. An observed difference could reflect the positions reached, speaker opportunities, seats, opponents or routes.

1. Use each completed source once. The two railway collections contain 526 initial proposals and 394 counters. The eight earlier games contain 571 and 139. The archived pre-resume prefix of frontier 172 would add 49 proposals and six counters to its own completed run. Never glob all nested journals into a cohort. The analyzer rejects repeated directories, repeated run IDs, dangling starts and incomplete joins. It flags a missing game end. These checks cannot discover every renamed or edited copy.
2. Join each submission to the exact emitting resolution, applied action, speaker and bundle. Check published text against the explicit message event. A refusal resolved by an alternate model still belongs to that participant's seat. A deterministic fallback cannot support an authored offer. Unknown properties stop valuation. Join episode and offer IDs with `run_id`, since IDs may recur across sources.
3. Use the initiator's perspective for changes in the exchange and compare a speaker to their own previous offer for concessions. Net ask is list value requested minus supplied, including cash and a configurable 50 per jail card. A 10-unit fall is a 10-unit face-value concession. It has no implication for surplus or continuation value. A change in deeds can leave the net ask unchanged. Exact repetition requires identical bundles after sorting. Expiry credits nobody with acceptance. A pending final offer is censored.
4. Count each tag once per offer and once per episode containing it. Within each of the five-field groups above, the pooled frequency is the sum of qualifying offers divided by the sum of all offers. Include the manifest’s `group_fields` in joins to model rows. Matching status alone cannot justify combining different protocols. Its episode counterpart uses distinct episodes in which the model submitted terms. The separate eligible columns restrict language tags to observed nonempty messages and changes to prior same-speaker comparisons. Zero means no hits with observations. Blank means no denominator. Each known participant gets every tag row, including participants with zero submissions. A tie for the most frequent language tag lists every leader.
5. The codebook records literal case-insensitive expressions after collapsing whitespace. These English phrases miss paraphrases, other languages and context such as negation. Treat every match as a lead. The structural names `INITIAL_OFFER` and `CASH_AND_ASSETS` replace claims about anchoring or sweetening. `REPEATED_TERMS` and `EQUAL_NET_ASK` separate unchanged terms from equal amounts. Raw model responses and private reasoning stay out of the text export.

Based on file sizes for the 28 sources, two reads of events and decisions used 1,180,644,882 logical bytes. One pass including actions uses 597,872,000 bytes. Adding rosters (29,884) and recorded verdicts and markers (117,162) brings the input to 598,019,046 bytes, 49.3% less, excluding the common board. These are file-length calculations. The historical headline analyses have their own code and definitions.

## Offline regression checks

```sh
T=python/packages/telemetry/tests
MB_TEST_MODE=1 python/.venv/bin/python -B -m pytest -q "$T/test_snapshot_persistence.py::test_write_trace_failure_artifacts_from_logs" "$T/test_expanded_metrics.py" "$T/test_negotiation_tactics_script.py"
```

One hand-built log includes reused auction and exchange keys, a counter, a failed retry and a malformed tail. It checks that they stay distinct and that the bad source cannot overwrite the queue. A hand-balanced ledger covers nested shocks, both forms of bankruptcy, transfer fees, unchanged counter terms and paired purchase debits. It also checks the archive against the tables, including an unlinked physical charge. A changed action, dollar, equal-value deed, missing house, unsupported completion claim or repeated charge fails publication. The negotiation fixture combines two formerly separate checks. It distinguishes 1/3 pooled from 1/2 averaged, one tagged episode from two occurrences, and no observations from no hits. It separates a failed replay from an absent one and rejects repeated identities, stale hashes, reordered actions, Booleans substituted for cash, altered public text and unpriced deeds. No saved run, engine, LLM or service is required.
