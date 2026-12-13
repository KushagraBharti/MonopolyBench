# MonopolyBench

What happens when AI agents have to make financial decisions that keep coming back to matter, while negotiating with other agents whose interests don't always align with theirs?

MonopolyBench puts tool-calling agents in complete, shared Monopoly games to study long-horizon economic decision-making and multi-agent behavior. Agents have to manage cash, allocate capital, price risk, negotiate, and respond to the consequences of earlier decisions. We can also investigate cooperation, misleading claims, collusion, and other strategic behavior, with the conversation and game evidence available for review.

As AI agents take on more responsibility inside companies, both sides of that question matter: can they make good economic decisions over time, and how do they behave when their incentives collide? Monopoly is a controlled simulation, not a financial market or a direct test of real-world alignment. The goal is to make those questions concrete, inspect the evidence, and be honest about what it can actually tell us.

The project is inspired in part by [Vending-Bench 2](https://andonlabs.com/evals/vending-bench-2), where an agent runs a simulated business and negotiates with suppliers over a long horizon. MonopolyBench puts multiple agents on a shared board, where their financial decisions and negotiations change the choices facing one another.

The current executable treatment is `audit_corrected_v2`. See the
[audit fixes and evaluation limits](docs/benchmark_audit_fixes.md) for rule variants,
observation limits, fixture quarantine, recovery guarantees, and verification.
Historical runs used earlier treatments and remain exploratory evidence.

Start with the [local demo](#try-the-local-demo) to explore a game without provider credentials. For benchmark changes, read [AGENTS.md](AGENTS.md) and preserve the treatment and artifacts needed to interpret past results.

![MonopolyBench live UI](MonopolyBench.png)

[Video demo](https://youtu.be/44xiBJf1nDk)

## Research paper

[Financial Assessment and Strategic Bargaining by LLM Agents in Twenty Complete Monopoly Games](docs/research_raw/paper_finalization_2026-11-14/integrated/manuscript.pdf), by Kushagra Bharti, November 2026.

The preprint studies financial assessment and bargaining in twenty recorded games. It has seven main pages and a complete evidence supplement. The [paper index](paper/README.md) links the PDF, LaTeX source, evidence package, build instructions and review history. The released version is tagged `paper-2026-11-15`.

## Try the local demo

Run this command from the repository root with Docker Compose v2.

```sh
MB_DEMO=1 docker compose up --build
```

Open **http://localhost:8000** and enter **`monopoly`** as the password. No
username is needed. The demo runs one five-turn game on a fresh volume using
local mock models. No provider key is needed. In PowerShell, set
`$env:MB_DEMO="1"` before running `docker compose up --build`.

### Use real models

**Connection checks can incur charges on every startup and restart**, even
before a game starts. They run separately from game budgets. To opt into live
runs, configure `OPENROUTER_API_KEY` in the root `.env` and run
`MB_DEMO=0 docker compose up --build`. Without a key the dashboard opens
and games wait for a passing connection check.

The frontend, API, scheduler, workers, and finalizer share one container. Demo
games and real games use separate persistent volumes. See the
[container guide](deploy/README.md) for settings, exports, and upgrades.

## What it measures

Four agents play a documented Monopoly variant with auctions, trades, mortgages, housing shortages, rent shocks, jail decisions, liquidation and bankruptcy. Each decision affects the opportunities that follow. Public messages and recorded actions support analysis of negotiation, cooperation, and potentially misleading behavior. Private generated analysis is also an observable output, but none of these is proof of hidden intent or real-world alignment.

Full games provide trajectories for studying strategy across dependent decisions. Frozen micro-scenarios probe individual decisions; their scores and related-fixture comparisons are not validated measures of full-game competence or causal behavioral effects. Fixtures with illegal reference actions are quarantined before paid execution.

## How MonopolyBench works

![MonopolyBench architecture](benchmark_architecture.jpeg)

### Evaluation loop

Each turn follows the same controlled pipeline:

1. The seeded engine advances the game and produces a decision with legal actions.
2. The arena sends the active agent its state, visible history and schema-bound OpenRouter tools. The agent selects one action.
3. Validation permits one corrective retry. A second invalid response triggers a recorded deterministic fallback.
4. The engine applies the action and emits events. FastAPI streams state to the spectator UI while telemetry preserves the research trail.

This boundary is central to the benchmark: the model has strategic freedom, but no freedom to invent game state or illegal moves.

### Determinism and replay

A serious agent benchmark must be able to prove what happened. MonopolyBench therefore separates four protocol objects:

- **Snapshots:** authoritative serialized game state.
- **Decisions:** the legal choices exposed to an agent.
- **Actions:** the structured move selected by the agent.
- **Events:** append-only state transitions emitted by the engine.

Given the same seed, configuration, players, and applied action sequence, the engine can reconstruct the game independently of model latency or network timing.

Replay verification operates at three levels:

- Action replay reconstructs the game from recorded actions.
- State replay validates the resulting state trajectory.
- Artifact replay compares the canonical event stream and event hashes.

### Research design

MonopolyBench supports two complementary evaluation modes.

**Full-game evaluation** measures:

- Survival and final rank
- Net worth and cash management
- Rent exposure and portfolio quality
- Auction and trade discipline
- Invalid-action and fallback rates
- Liquidation quality
- Reasoning cost and token usage
- Bankruptcy trajectory
- Seat and seed sensitivity

**Micro-scenario evaluation** places a model inside frozen decision states covering purchases, auctions, trades, building, jail, liquidation, safety, and behavioral bias. Scripted baseline actors provide controlled comparison policies.

Batch evaluation supports fixed seed cohorts, stable model rosters, Latin-square seat rotation, scorecards, model cards, category breakdowns, and cost reports.

### Technologies and external dependencies

- **Simulation and research:** Python, Pydantic, JSON Schema, Pytest
- **API and streaming:** FastAPI, Uvicorn, WebSockets
- **Model gateway:** OpenRouter
- **Frontend:** React, TypeScript, Vite, Zustand, Tailwind CSS
- **Tooling:** uv, Node.js, npm, Ruff, mypy
- **Artifact format:** JSON, JSONL, typed snapshots, event streams, and manifests

OpenRouter is the only model gateway. Reports preserve provider-returned usage and costs when available; missing data should stay visible rather than being presented as measured actuals.

### Repository structure

```text
MonopolyBench/
├── contracts/                  # Schemas, TypeScript contracts, board data, fixtures
├── frontend/                   # Render-only React spectator and research UI
├── python/
│   ├── packages/
│   │   ├── engine/             # Deterministic Monopoly rules and legal decisions
│   │   ├── arena/              # LLM orchestration, prompts, tools, batches, replay
│   │   ├── telemetry/          # Run artifacts, summaries, costs, manifests
│   │   └── microbench/         # Frozen scenarios, scoring, reports, review queues
│   └── apps/api/               # FastAPI lifecycle, run APIs, WebSocket streaming
├── runs/                       # Generated games, batches, reports, and artifacts
├── saved_games/                # Preserved game records and historical analyses
├── paper/                      # Current paper index and legacy paper materials
├── docs/                       # Documentation, dated manuscripts, and review history
├── batches/                    # Batch configurations
├── scripts/                    # Verification and repository tooling
├── research_direction.md       # Research roadmap
└── CITATION.cff                # Academic citation metadata
```

## Quick start

Requirements: Python 3.10+, `uv`, and Node.js 22.12+ with npm. Real-model runs also need an OpenRouter API key; put it in the root `.env` as described in the container guide and keep it out of Git.

Install dependencies:

```bash
cd python
uv sync --all-packages

cd ../frontend
npm ci
```

Run the API:

```bash
cd python/apps/api
uv run python -m uvicorn monopoly_api.main:app --host 127.0.0.1 --port 8000 --reload
```

Run the frontend:

```bash
cd frontend
npm run dev
```

Open `http://localhost:5173`.

Verify the repository:

```bash
bash scripts/verify.sh
```
