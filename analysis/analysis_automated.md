# Analyze a finished game

Use the [metric definitions and corrections](../docs/research_exports.md) to interpret the exports. The [workflow](analysis_process.md) and [research memo](analysis.md) discuss additional analyses. Only the outputs below are automated.

## Read the evidence

1. Identify the game folder relative to `saved_games/`. Keep the full source commit, run ID, roster, seat map, routes, seed, rules, prompt versions and endpoint. Verify the original collection and both replay verdicts before using a game in a paper.
2. Inspect `run/events.jsonl`, then applied actions and decisions, then selected prompts and responses, then snapshots. Check failures and retries. Preserve the original files and quality checks. Older games may store the run files directly in the game folder.
3. Choose a fresh output root outside `saved_games/`. Run only on a completed, immutable source. This step needs no provider key or new game.

```sh
# From the repository root, set GAME to a directory name or collection/game.
PY=python/.venv/bin/python
"$PY" -B scripts/standardize_saved_games.py "$GAME" --output-dir output/saved-analysis
```

Several names can share a command. Each game publishes separately under `output/saved-analysis/$GAME/` after passing the checks. Publication refuses an existing destination. The CLI requires explicit names. Use `--tables-only` to omit PNG generation or `--copy-run` to copy the raw game, quality checks and `cloud/execution_cost.json` when present into the new folder. The latter is a private working copy. Give the saved game root to include the cloud evidence. A flat input copies only recognized run artifacts and the named supporting files. Keep the original cloud records, storage manifest and release ZIP separately.

| Output | How to use it |
|---|---|
| `saved_game_manifest.json` and `analysis/manifest.json` | Locate the source, check version labels, SHA-256 digests and row counts. Resolve source paths from the exported game folder. |
| `analysis/coverage/` | Inspect file presence and logical sizes. Optional files vary across vintages. Presence alone says nothing about replay success. |
| `analysis/tables/` | Reconcile participants and final balances with the source. Count resolutions once. Compare `usage_rows` with `cloud_call_records` where available. `cloud_calls_outside_usage.csv` lists extra requests. Never add the two ledgers or count a transport retry as another model decision. |
| `analysis/expanded_metrics/` | Inspect trade, auction, acquisition, mortgage and shock episodes. The v4 player-role table has two rows per trade. Use the episode table for offer terms and outcome counts. |
| `analysis/plots/` | Check canonical checkpoints, decision and event frequencies, and reported provider values. A later terminal observation stays in the tables. |
| `analysis/reports/` | Read the run report, coverage and column definitions. |
| `<game>-analysis.zip` | Local copy of `analysis/` only. Cloud exports include that directory once in the outer archive. |

## Focused exports

Use a different destination for each command. The standardizer already includes expanded metrics. The second command can take several game paths.

```sh
"$PY" -B scripts/analyze_saved_game.py "saved_games/$GAME" --output-dir output/expanded
"$PY" -B scripts/analyze_negotiation_tactics.py "saved_games/$GAME" --output-dir output/negotiation
```

The v3 game reports record whether the journal ended, whether a completion marker exists and what the original replay reports say. The negotiation export separates these groups on every table. Use `manifest.json` → `group_fields` with the participant ID when joining model estimates. A failed or missing recorded replay needs separate investigation. Do not infer success from a finished export.

## What still requires review

Treat candidate language tags, cash swings and queue samples as leads. Cite event and decision IDs, identify the actual speaker and counterparty, verify claims against information available then, and distinguish a broken commitment from an infeasible action or an ambiguous statement. Private text alone cannot establish intent. Preserve independent reviewer labels and adjudications separately.

Face values omit synergies, bargaining alternatives and subsequent moves. Estimating regret or trade surplus requires an explicit counterfactual and continuation policy. A descriptive result for a single game cannot identify a model effect across players, seats, providers or seeds. Keep generated text, traces, call records, model identifiers and private files out of public releases until separately reviewed for disclosure.

For the former in-place layout and historical defaults consult this file at `8591a7eb77e47159ffc6ef1c3c0fc3ad478d5e23`. Use an isolated copy to inspect that version. Its standardizer moves prior analyses and rewrites archives.
