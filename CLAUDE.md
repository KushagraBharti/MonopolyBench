# MonopolyBench

MonopolyBench puts agents in complete Monopoly games to study economic decisions and interactions over time. Its value comes from being able to inspect what happened and reproduce the game. A change to the rules, prompts, legal actions, replay or artifacts can change what the benchmark measures. Understand that effect, preserve historical evidence, and make changes testable and explicit.

The project combines a deterministic rules engine, an agent orchestration harness, a render-only UI and a research artifact pipeline. Keep demos useful and serious runs inspectable, replayable and analyzable.

## What must hold

The engine alone mutates game state, validates rules, emits events and supplies legal actions. Agents choose from those actions. The UI renders server snapshots and events without implementing rules or inferring legality.

Given the same seed, settings, player identities and applied actions, replay must reconstruct the same canonical event stream. Wall-clock and provider latency are observational metadata, never inputs to game progression. Every state change emits an event. Actions explain why the change occurred, and decisions record the legal choices available. Keep snapshots authoritative and preserve the prompt and response artifacts needed to audit each choice.

OpenRouter is the only model gateway unless the project explicitly changes that policy. Keep secrets out of Git. Preserve provider metadata, pricing snapshots and raw usage fields as research artifacts.

## Where things live

- `contracts/` contains schemas, TypeScript contracts, examples and board data.
- `python/packages/engine/` owns rules, state, decisions and events.
- `python/packages/arena/` owns model-facing prompts, tools, orchestration, validation, retries and fallbacks.
- `python/packages/telemetry/` owns artifacts, summaries, costs, replay and review outputs.
- `python/apps/api/` owns run management, artifact endpoints and streaming. Keep it thin.
- `frontend/` renders server-provided state and artifacts.
- `docs/` contains durable documentation, raw research and historical plans.

If a protocol changes, update schemas, TypeScript contracts, examples, every producer and consumer, and tests together. Never silently change the meaning of snapshots, events, decisions or actions.

## Protect the experiment

Prompts are part of the treatment. Do not change system prompts, user payloads, tool schemas or choice, memory, retry wording, fallback behavior, public/private message requirements or model-facing metadata unless the user explicitly asks for a prompt-facing change. Research labels, scoring, failure taxonomies and analysis stay downstream and out of model inputs. Run prompt-preservation checks when touching adjacent files.

Validate model outputs against legal actions, perform the configured corrective retry, then use the deterministic fallback if needed. Record validation errors, retries, fallback reasons, attempt metadata and emitted event ranges.

Preserve the artifacts needed to debug and replay: `events.jsonl`, `actions.jsonl`, `decisions.jsonl`, `state/`, `prompts/`, `summary.json`, usage and cost files, replay reports, manifests, review queues, scorecards and analysis. Never overwrite canonical turn snapshots. Include decision IDs and attempt indexes with prompt/response artifacts. Use provider/OpenRouter usage and cost data where available and preserve raw semantics. Keep saved games self-contained, with generated reports and plots alongside their run or in an explicitly named archive. Distinguish historical raw outputs from canonical results.

## Work and verification

Read the relevant code, contracts and artifacts before changing behavior. Preserve unrelated work. Keep rules in the engine, model orchestration in arena and analysis downstream. Avoid nondeterministic iteration, hidden time dependencies, UI rule logic, undocumented house rules and unversioned schemas. Add meaningful coverage for changed engine, replay, protocol, prompt or artifact behavior. Keep canonical docs concise and place historical plans and raw research under `docs/archive/` or `docs/research_raw/`.

For the full check, run `bash scripts/verify.sh` on macOS or Linux, or `pwsh -File scripts/verify.ps1` on Windows. Use focused checks while iterating, then run the strongest practical verification for the affected surface, including contract, engine, arena, telemetry, API, frontend, replay, saved-artifact and prompt-preservation checks where applicable.

When debugging, read `events.jsonl`, `actions.jsonl`, `decisions.jsonl`, prompt/response files and then snapshots. This shows what happened, what was applied, what was permitted and what the model saw. Resolve ambiguity in favor of determinism, legality, replay, stable contracts and complete artifacts.
