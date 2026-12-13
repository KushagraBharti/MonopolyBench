# MonopolyBench

MonopolyBench is a financial simulation for studying what AI agents can actually do when economic decisions compound over time, and what happens when those agents have to deal with each other. It's inspired in part by [Vending-Bench 2](https://andonlabs.com/evals/vending-bench-2): give an agent a persistent economic environment and see how it handles the messy chain of decisions, rather than grading one isolated answer.

The central question: **How well can agents make long-horizon financial decisions in a shared economy, and what do their interactions reveal about their behavior when their interests compete?**

As AI becomes part of companies and gains more responsibility over money and decisions, it matters whether an agent can allocate capital, manage risk and liquidity, negotiate, and plan beyond the next move. It also matters whether agents tell the truth, collude, mislead each other, or use tactics that look a little too much like a mafia meeting. Monopoly gives us a controlled place to investigate those questions. A game is not a real market, and a message or a win alone doesn't prove intent, alignment, or financial competence. Make the story interesting and the evidence honest.

## Find your way around

- `contracts/`: schemas, TypeScript contracts, examples, and board data.
- `python/packages/engine/`: rules, game state, legal decisions, and events.
- `python/packages/arena/`: agent prompts, tools, context, orchestration, validation, retries, and fallbacks.
- `python/packages/telemetry/`: artifacts, summaries, costs, replay, and research outputs.
- `python/packages/microbench/`: frozen decision scenarios and their reports.
- `python/apps/api/`: run management, artifact endpoints, and streaming. Keep it thin.
- `frontend/`: the spectator and research UI. It renders the server's state; it doesn't make up rules.
- `saved_games/`, `runs/`, `paper/`, and `docs/`: evidence, research, and documentation. See the [README](README.md) for setup and the current treatment.

## Research first

This is a research project, not just a game with models plugged into it. Understand the question, the design, what was actually observed, and what a result can and cannot tell us. Keep exploratory findings, prospective studies, completed experiments, and future ideas distinct. Read the relevant paper, artifacts, and open research work before building on a claim; an open PR isn't automatically part of the current benchmark.

Design experiments that can stand up to serious scrutiny. Compare against meaningful simple baselines, account for seeds, seats, model and prompt settings, and report the denominator, missing data, uncertainty, failures, and costs. Check whether an easier shortcut could explain a result before calling it long-horizon planning. For behavior like deception or collusion, preserve the evidence and context and distinguish an observed action or claim from a judgment about hidden intent. Don't turn a benchmark outcome into a claim about real-world deployment without evidence.

Be proactive about research ideas and engineering improvements. If you find a better design, a confusing metric, a shortcut, or a bug outside the task, explain what you found and propose a concrete next step in chat. Small, directly related fixes are welcome; don't quietly turn a focused task into a different experiment or a repo-wide refactor.

## Build for the agents

The agents are the heart of the benchmark. Their loop, tools, context, system prompts, and instructions should give them a clear and usable way to understand the game, make decisions, negotiate, and act. Keep the interface intuitive and efficient, with useful context and no unnecessary data, round trips, or token waste. Preserve the information needed for a fair decision and for auditing what the agent actually saw and did.

Prompts and the rest of the agent interface are part of the experimental treatment. Don't change system prompts, user payloads, tool schemas or choice, memory, retry wording, fallback behavior, public/private message requirements, or model-facing metadata unless I explicitly ask for a prompt-facing change. If you see a better approach, bring it to me. Keep research labels, scoring, and analysis downstream and out of model inputs. Run the prompt-preservation checks when changing adjacent code.

## Engineering that earns its keep

Keep the code clean, well organized, and straightforward to work with. I like clever solutions when they actually make the system better; keep complexity proportional to the problem. Improve speed, smoothness, and data transfer without changing benchmark behavior. Measure meaningful performance changes under comparable conditions and preserve the evidence needed to interpret them.

The engine alone owns game state, rules, legal actions, and events. Agents choose from those actions; the UI renders server snapshots and events without deciding legality. Validate model outputs against legal actions, perform the configured corrective retry, and use the deterministic fallback when needed. Record the validation errors, retries, fallback reasons, attempt metadata, and event ranges.

Given the same seed, settings, player identities, and applied actions, replay must reconstruct the same canonical event stream. Wall-clock and provider latency are observations, not inputs to game progression. Every state change emits an event; decisions record the legal choices available. Keep snapshots authoritative. When changing a protocol, update schemas, TypeScript contracts, examples, producers, consumers, and relevant checks together. Don't silently change what an action, event, decision, or snapshot means.

Keep experiments and data complete, organized, and reproducible. Preserve `events.jsonl`, `actions.jsonl`, `decisions.jsonl`, `state/`, `prompts/`, `summary.json`, usage and cost files, replay reports, manifests, review queues, scorecards, and analysis. Never overwrite canonical turn snapshots. Include decision IDs and attempt indexes with prompt and response artifacts. Keep saved games self-contained and distinguish historical raw outputs from canonical results. OpenRouter is the only model gateway unless I explicitly change that policy. Keep secrets out of Git, and preserve provider metadata, pricing snapshots, raw usage, and unknown costs without presenting estimates as actuals.

## Work and verification

Read the relevant code, contracts, and artifacts before changing behavior. Keep rules in the engine, agent orchestration in arena, and analysis downstream. Avoid hidden time dependencies, nondeterministic iteration, UI rule logic, undocumented house rules, and unversioned schemas. Make tests earn their place: keep a high bar, avoid redundant or poorly designed tests, and cover important changes without testing implementation trivia. Keep canonical docs useful and concise.

For the full check, run `bash scripts/verify.sh` on macOS or Linux, or `pwsh -File scripts/verify.ps1` on Windows. Use focused checks while iterating and the strongest practical verification for the affected surface. When debugging a run, start with its events, actions, decisions, prompt and response files, and snapshots. Keep me informed about meaningful findings, uncertainty, or blockers, and explain what was actually tested.

Write PRs like a human. Start with a bulleted list of what changed, then explain the research or engineering reason, verification, and any meaningful limits or follow-up. Don't merge unless I ask.
