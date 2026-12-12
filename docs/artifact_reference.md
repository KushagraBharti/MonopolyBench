# MonopolyBench artifact reference

Use the version on each file when comparing runs. Keep original reports with their raw inputs and write regenerated reports to a fresh directory. Labels, scores, research metadata and analysis stay downstream of the model decision. They must never affect prompts, tools, retry wording or order.

## Full games

Local launches and recovery reserve names through finalization. A mixed batch reserves both component names before spending. The hidden `.<digest>.lock` beside a game, batch or campaign can remain after exit. Only an active lock indicates a writer. Leave it in place, use one launcher version per runs directory and recover cloud jobs on the dashboard. A paused game still owns its files.

Each game lives in `runs/<run_id>/`. Investigate an unexpected move in this order.

1. `events.jsonl` records the authoritative sequence, including arena observations.
2. `actions.jsonl` records each applied action and the metadata needed to replay it.
3. `decisions.jsonl` records the decision lifecycle, model attempts, validation errors, retries, fallbacks and event ranges.
4. `prompts/` holds request and response evidence by decision and attempt. Treat private thoughts as sensitive.
5. `state/turn_*.json` holds engine checkpoints. Preserve the original checkpoint when several decisions occur in the same turn.

Every committed JSONL record must be a complete object ending in LF. Even valid JSON without that terminator can corrupt the next append. A live reader can defer an unfinished tail. Final accounting and recovery require complete records.

For each applied move, the engine request, decision start, resolution and action must agree on decision ID, actor, turn and type in recorded order. Recovery checks the proposed append against the whole sequence before writing. A missing final checkpoint can be restored from replay. If a saved ending conflicts with replay, preserve it and investigate. Rebuilding the inventory alone cannot make that run complete.

| Files | What to check |
| --- | --- |
| `run_config.json`, `players.json`, `seat_assignment.json` | Seed, settings, treatment, participants and seat order |
| `summary.json`, `experiment_manifest.json` | Result and experiment identity |
| `operator_stop.json` | Local operator stop, v1. Run ID, reason, applied action count and emitted event count before the stop |
| `artifact_manifest.json` | Paths, file presence, byte counts and SHA-256 digests |
| `state_replay_report.json` | State-relevant events with global sequencing normalized and LLM observations excluded |
| `artifact_replay_report.json` | Full stream including requests, responses, messages, thoughts and fallback metadata |
| `replay_report.json` | Both outcomes and canonical hashes. `state_passed_artifact_failed` means the game replayed but its recorded observations diverged |
| `replay_diff.json`, `event_hashes.json` | First mismatch and stream or event digests |
| `replay_steps.jsonl`, `replay_flags.jsonl`, `replay_navigation.json` | Playback, flagged events and jump targets. Readers accept legacy and current event fields |

A deliberate stop can pass replay verification while `completion.json` has `complete: false`. The CLI accepts a nonnegative `--stop-after-decisions` limit. At zero both counts are zero. The engine then emits the start and end markers. At a pending menu a stop may leave a final unanswered request. A valid in-flight reply can still be committed. An invalid reply cannot trigger a fresh call after stop. Recovery and experiment reuse exclude stopped runs. Keep the marker with the logs and use a reader that understands it.

`GET /runs/{run_id}/replay-view` projects the saved run into one read-only playback response. It includes steps, checkpoints, flags, findings, review queue, labeled item IDs, summary and replay status. Linked checkpoints follow decision order within each turn. Other events use a turn checkpoint, which can precede or follow the event. Inspect individual snapshots and raw artifacts for details.

### Scores

`scorecard.json` contains the run, player, decision and event metrics. The row files are `scorecard_players.json`, `scorecard_decisions.jsonl` and `scorecard_events.jsonl`.

- Since `scorecard_v3`, `invalid_attempt_rate` divides invalid calls by all calls. `invalid_decision_rate` divides decisions with any invalid call by all decisions. Earlier versions divided invalid calls by decisions.
- In `scorecard_v4`, `valid_first_response` is null for a decision without an attempt. Its rate includes only decisions with an attempt. Rank uses terminal net worth with ties. Two tied leaders both rank first and the next player ranks third.
- Paid acquisitions include direct purchases and auction wins. A zero-price creditor transfer can also emit `PROPERTY_PURCHASED`. Count it as a transfer. Terminal reconciliation compares deed identities and owners. Development event counts measure records, while building totals measure units.
- On the model detail endpoint, `game_count` counts distinct games and `seat_count` counts occupied seats. `win_rate` divides wins by occupied seats.

### Costs and tokens

HTTP requests and model generations have separate IDs. When a body omits the generation ID, the client checks the `X-Generation-Id` header. The transport keeps received metadata after an interrupted HTTP 200 response and never retries that POST itself. A partial tool call cannot be applied. The [OpenRouter stream](https://openrouter.ai/docs/api_reference/streaming) uses [SSE framing](https://html.spec.whatwg.org/multipage/server-sent-events.html#parsing-an-event-stream). Only CR and LF delimit lines. Unicode separators inside JSON remain part of the text.

`usage_accounting_v3` uses reported OpenRouter values. A reported zero is evidence. For BYOK, upstream inference charges are added when BYOK is explicit or the gateway charge is zero. A BYOK fee without an upstream amount still needs a lookup even when native token counts are present.

Generation metadata can fill missing values only for the matching completion. An explicit ID mismatch stays visible in `openrouter_generation` as `generation_id_mismatch` and supplies neither prices nor tokens. Older responses that omit the ID remain readable. Each worker caches the observation by decision, resolver stage and generation ID. A pre-upgrade cache entry is reusable only if one matching call owns it.

When the completion omits the BYOK flag, the resolver checks generation metadata if the upstream bill could change the total. Missing charges stay missing and block further paid requests under a budget. Check raw usage before comparing reasoning and completion counts across providers.

| Files | Unit |
| --- | --- |
| `usage_attempts.jsonl` | One observed attempt. `openrouter_model_id` records the serving model. `participant_model_id`, `requested_model_id`, `response_condition` and `fallback_model_used` preserve attribution |
| `usage_decisions.jsonl` | Decision totals, fallback attempt count and fallback models used |
| `usage.json` | Run totals. `by_model` and `by_player` attribute every call to its participant and split `own_model` from `fallback_models` |
| `cost_report.json`, `pricing_snapshot.json` | Actual charges and available pricing metadata |
| `review_cost_calls.jsonl`, `review_cost_aggregate.json` | Calls and totals for review, grouped by run, player, turn, decision type and model |

An unknown charge makes the actual cost null. Read `known_cost_subtotal`, `cost_coverage` and `missing_cost_attempt_count` together. In `review_cost_aggregate_v2` this applies to each affected group. Missing attempt ledgers increase `missing_usage_ledger_count` and leave overall cost null. A present empty ledger records zero spend.

For newly written `usage.json`, check `token_coverage` and `missing_token_attempt_count` before using `totals.total_tokens`. That field can contain the known subtotal for compatibility. Older files may omit coverage fields. Batch reports distinguish a nullable actual count from `known_token_subtotal`.

### Review and trace

See [research export versions and join rules](research_exports.md) before comparing derived tables across runs.

| Files | Purpose |
| --- | --- |
| `trace_findings.jsonl`, `trace_summary.json`, `failure_findings.jsonl`, `failure_summary.json` | Evidence, severity, candidate status and findings by type |
| `timeline.json`, `decision_index.json`, `turn_index.json`, `player_timelines.json` | Navigate by event, decision, turn or player |
| `negotiation_threads.jsonl`, `auction_threads.jsonl` | Linked exchanges and auctions |
| `asset_flow.jsonl`, `cash_flow.jsonl` | Deed, mortgage, building, cash and rent movements |
| `behavioral_flags.jsonl`, `review_queue.jsonl` | Candidates for human review |
| `reviews/review_labels.jsonl`, `reviews/review_summary.json` | Human labels and their rollup. Join by run as well as decision |

For local review writes, retry with the original `queue_item_id` or `label_id` and identical data. A retry reuses the receipt and can rebuild a missing summary. Reusing an ID with different contents returns HTTP 409. Clients that omit IDs keep server-assigned IDs. New API queue entries carry `origin: manual`. Leave the origin unknown for historical entries without one. Cloud archive review stays read-only.

Finalization shares a per-run lock with review saves. Regeneration keeps manual, unmarked and previously labeled items. It stops before replacing findings if a retained review would lose its evidence or point to different evidence. Review endpoints and playback return HTTP 409 for incomplete records, duplicate IDs or records from another run. Inspect the original journals before retrying.

The review form reuses the pending ID for the same submission until the server confirms it. After a reload, check saved reviews before submitting again. A label with a missing queue item keeps its original ID. Find it under **Reviews with missing queue items**. The app reserves that ID and never assigns the label to a new decision.

## Batches and micro decisions

Arena writes `runs/batches/<batch_id>/`. Inspect `batch_config.json` first.

- A `full_game` batch records seeds, seat assignments and the turn, trade and auction limits. On retry, `--runs-dir` overrides the saved `run_artifact_root`. The launcher checks the assignment prefix and existing game fingerprints before spending. Older v1 configs can recover omitted trade and auction limits from `seat_manifest.json`. A failed game halts retries until it is recovered or continuation is explicitly enabled.
- A `micro_suite` batch has an empty seed list, selected scenarios, models and a prompt condition.
- A `mixed` batch lists components in its config and `run_index.jsonl`. Follow each path for its reports. The micro component checks earlier full-game spending against shared limits.
- With `stop_immediately`, an exhausted cap or incomplete coverage for an active limit stops further scheduling. Full-game preflight can also stop when historical usage exceeds the remaining allowance. `report_only` records usage without enforcing these stops. A token cap is a nonnegative integer or null. Zero is an active limit.

For a local long campaign interrupted during reporting, run the same execution command with `--max-runs 0` under the original executable treatment. The runner verifies existing games, repairs stale totals and republishes the inventory without starting another cell. A dry run only checks the plan. Missing launch observations stay unavailable. Restore any missing game directories before resuming.

| Files when applicable | Contents |
| --- | --- |
| `run_index.json`, `run_index.jsonl`, `batch_manifest.json`, `artifact_manifest.json` | Run locations, links and file inventory. Historical micro inventories can omit hashes and relative paths |
| `model_config.json`, `model_pricing_snapshot.json`, `seed_manifest.json`, `seat_manifest.json` | Models, prices, seeds and seating |
| `results.jsonl`, `leaderboard.json`, `scorecard_summary.json`, `category_breakdown.json`, `statistical_summary.json` | Results and descriptive statistics |
| `replay_report.json`, `trace_summary.json`, `failure_summary.json`, `review_queue.jsonl` | Replay pass rates and status counts, findings and review work |
| `model_failure_breakdown.json`, `failure_leaderboard.json`, `top_findings.jsonl`, `model_trace_breakdown.json`, `failure_trace_breakdown.json` | Model and finding comparisons |
| `model_cards/<safe_model_id>.json` and `.md` | Model metrics and linked examples. Markdown excludes private-thought excerpts |
| `cost_report.json`, `token_report.json`, `usage_summary.json`, `budget_report.json` | Coverage, known subtotals and stopping reason. Full-game budgets use `total_actual_cost` and `total_actual_tokens`. Micro budgets use `actual_cost` and `actual_tokens` |

The standalone micro runner writes `runs/micro/<run_id>/result.json` and `runs/micro_batches/<batch_id>/`. An `action_only_v2` score measures a single fixture on a 0–1 scale. Communication checks are reported separately. An illegal or fallback action receives an invalid zero. An execution failure has no score and appears in `failed_by_model` on the standalone leaderboard.

## Cloud execution and export

`MB_DATA_DIR` contains `ledger.sqlite`, `runs/`, `quality_check/`, `jobs/`, `campaigns/` and `exports/`. A job identifies an operation. The engine run ID survives recovery.

- Each `jobs/<job_id>/` contains frozen `job.json`, the execution manifest, pricing and physical-call evidence in `calls/`. Preserve intents, responses and their digests. A missing recorded response requires investigation before repeating a request.
- `journal.jsonl` records target bytes, offsets and SHA-256 hashes. SQLite publishes a transition with its snapshot. Recovery completes matching prefixes, quarantines incomplete tails and records repairs under `recovery/`. Successful finalization replaces duplicate journal bytes with `journal_index.jsonl`. Failed and cancelled jobs retain diagnostic evidence.
- `execution_cost.json` separates known charges, missing and unknown values, and estimates. `usage_byok.json` labels the cloud usage report. Campaign `cost_budget` is shared across games and reruns. Calls already underway can exceed a recorded-spend pause threshold.
- Opt into `view=cards` on dashboard, job and campaign lists or campaign details. Campaign cards and preparation summaries omit frozen record bodies. The full preparation and saved config preserve those bodies. A job preview has `snapshot_kind=initial_preview`. Only an engine commit publishes a checkpoint.
- WebSocket v2 `HELLO` identifies a subscription. `SNAPSHOT` and `EVENT` carry the commit sequence, recovery generation, reset flag, events and snapshot. A generation reset keeps earlier committed history. Use `tail=500` on first open. Reconnect with `after` and `generation` from the last complete batch. Each later batch must be the next commit. An empty batch cannot advance the event sequence.
- The web app requests `snapshots=changes`. The first board on each connection and every recovery reset are sent in full. A subsequent unchanged board uses `snapshot: null`, so keep the previous board and still apply the events and commit cursor. Omit the option for a full snapshot on every available commit. Older servers ignore the option.
- A missing event range or invalid checkpoint closes the stream with 1013. Retry from the same cursor after restoring the recorded bytes. The polling API reports a missing or damaged committed board as `snapshot: null` with `snapshot_kind: committed`. Polling never advances the event cursor.

ZIP64 packages contain `run/`, `quality_check/`, `analysis/`, `cloud/`, `saved_game_manifest.json` and `storage_manifest.json`. The storage manifest lists every regular file except itself. The tree hash sorts relative POSIX paths by Unicode code point and hashes `path + NUL + lowercase_sha256 + newline`. Verification rejects symlinks, traversal and duplicate paths. Campaign revisions preserve failed jobs, reruns, unstarted cells, amendments and launch order.

Keep verified packages immutable and analyze a copy. See [deployment guidance](../deploy/README.md) for setup, recovery and rollout verification.
