from __future__ import annotations

import argparse
import asyncio
from typing import Any

from monopoly_telemetry import RunFiles, build_run_files

from .llm_runner import LlmRunner
from .openrouter_client import OpenRouterClient
from .ownership import claim_output
from .paths import artifact_id, default_players_config_path, resolve_repo_root, resolve_repo_path
from .player_config import PlayerConfig, build_player_configs
from .treatment import local_run_id


async def _run(args: argparse.Namespace) -> int:
    runs_dir = resolve_repo_path(args.runs_dir) if args.runs_dir else resolve_repo_root() / "runs"
    players_path = resolve_repo_path(args.players) if args.players else default_players_config_path()
    players = build_player_configs(requested_players=None, config_path=players_path)
    run_id = artifact_id(args.run_id) if args.run_id is not None else local_run_id(
        "headless", args.seed,
        players,
        max_trade_exchanges=args.max_trade_exchanges,
        max_auction_actions=args.max_auction_actions,
        max_turns=args.max_turns,
    )
    files = build_run_files(runs_dir, run_id)
    with claim_output(files.run_dir, new_run=True):
        await _play(args, players, files)
    print(str(files.run_dir))
    return 0


async def _play(args: argparse.Namespace, players: list[PlayerConfig], run_files: RunFiles) -> None:
    client = OpenRouterClient()
    try:
        runner = LlmRunner(
            seed=args.seed,
            players=players,
            run_id=run_files.run_id,
            openrouter=client,
            run_files=run_files,
            max_turns=args.max_turns,
            event_delay_s=args.event_delay_s,
            start_ts_ms=0,
            ts_step_ms=args.ts_step_ms,
            max_trade_exchanges=args.max_trade_exchanges,
            max_auction_actions=args.max_auction_actions,
        )
        run_files.write_snapshot(runner.get_snapshot())
    except Exception:
        await client.aclose()
        raise

    stop_after_decisions = args.stop_after_decisions
    if stop_after_decisions == 0:
        runner.request_stop("STOP_AFTER_DECISIONS")
    resolved_count = 0

    async def on_decision(entry: dict[str, Any]) -> None:
        nonlocal resolved_count
        run_files.write_decision(entry)
        if entry.get("phase") == "decision_resolved":
            resolved_count += 1
            if stop_after_decisions is not None and resolved_count >= stop_after_decisions:
                runner.request_stop("STOP_AFTER_DECISIONS")

    await runner.run(on_decision=on_decision)


def _positive_int(value: str) -> int:
    count = int(value)
    if count < 1:
        raise argparse.ArgumentTypeError("must be a positive integer")
    return count


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m monopoly_arena.run")
    parser.add_argument("--seed", type=int, required=True)
    parser.add_argument("--players", type=str, default=None, help="Path to players.json (defaults to API config).")
    parser.add_argument("--runs-dir", type=str, default=None, help="Runs output dir (defaults to repo_root/runs).")
    parser.add_argument("--run-id", type=str, default=None, help="Override run id (default is deterministic).")
    parser.add_argument("--max-turns", type=_positive_int, default=20)
    parser.add_argument("--event-delay-s", type=float, default=0.0)
    parser.add_argument("--ts-step-ms", type=int, default=250)
    parser.add_argument("--max-trade-exchanges", type=_positive_int, default=20)
    parser.add_argument("--max-auction-actions", type=_positive_int, default=200)
    parser.add_argument("--stop-after-decisions", type=int, default=None)
    args = parser.parse_args(argv)
    if args.stop_after_decisions is not None and args.stop_after_decisions < 0:
        parser.error("--stop-after-decisions must be nonnegative")
    return asyncio.run(_run(args))


if __name__ == "__main__":
    raise SystemExit(main())
