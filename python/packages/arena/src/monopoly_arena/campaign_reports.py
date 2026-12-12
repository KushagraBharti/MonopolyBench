"""Project local campaign results into v1 report tables. No file or provider access."""
from __future__ import annotations

from collections import Counter
from collections.abc import Iterable, Iterator
import csv
from io import StringIO
import json
import math
import random
from statistics import mean, median, stdev
from typing import Any

from .campaign_plan import deterministic_int, prompt_marker


def status_counts(entries: list[dict[str, Any]]) -> dict[str, int]:
    return dict(Counter(str(entry.get("status") or "unknown") for entry in entries))


def _completed(entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [entry for entry in entries if entry.get("status") in {"completed", "resumed_completed"}]


def leaderboard_payload(
    config: dict[str, Any], run_entries: list[dict[str, Any]]
) -> dict[str, Any]:
    by_actor: dict[str, list[dict[str, Any]]] = {}
    for row in _completed_actor_rows(run_entries):
        by_actor.setdefault(str(row["actor_id"]), []).append(row)
    leaderboard_rows: list[dict[str, Any]] = []
    for actor_id, actor_rows in sorted(by_actor.items()):
        net_worth = [_number(row.get("final_net_worth_estimate")) for row in actor_rows]
        ranks = [_number(row.get("final_rank")) for row in actor_rows]
        costs = [float(row["total_cost"]) for row in actor_rows if isinstance(row.get("total_cost"), (int, float))]
        tokens = [_number(row.get("total_tokens")) for row in actor_rows]
        fallbacks = [_number(row.get("fallback_rate")) for row in actor_rows]
        retries = [_number(row.get("retry_rate")) for row in actor_rows]
        turns = [_number(row.get("turns_survived")) for row in actor_rows]
        wins = sum(1 for row in actor_rows if row.get("winner"))
        bankruptcies = sum(1 for row in actor_rows if row.get("bankrupt"))
        metadata = actor_rows[0]
        row_payload = {
            "seed_block_inference": {
                metric: _seed_block_stats(actor_rows, metric)
                for metric in ("final_net_worth_estimate", "final_rank", "turns_survived")
            },
            "actor_id": actor_id,
            "actor_type": metadata.get("actor_type"),
            "display_name": metadata.get("display_name"),
            "openrouter_model_ids": _unique(
                row.get("openrouter_model_id") for row in actor_rows
            ),
            "baseline_ids": _unique(row.get("baseline_id") for row in actor_rows),
            "game_count": len(actor_rows),
            "win_count": wins,
            "win_rate": _rate(wins, len(actor_rows)),
            "bankruptcy_count": bankruptcies,
            "bankruptcy_rate": _rate(bankruptcies, len(actor_rows)),
            "final_net_worth": _numeric_stats(net_worth),
            "final_rank": _numeric_stats(ranks),
            "turns_survived": _numeric_stats(turns),
            "total_cost": _numeric_stats(costs),
            "unknown_cost_count": len(actor_rows) - len(costs),
            "total_tokens": _numeric_stats(tokens),
            "fallback_rate": _numeric_stats(fallbacks),
            "retry_rate": _numeric_stats(retries),
            "average_cost_per_game": round(sum(costs) / len(costs), 10) if costs else None,
            "average_tokens_per_game": round(sum(tokens) / len(tokens), 4),
            "average_final_net_worth": round(mean(net_worth), 4),
            "average_final_rank": round(mean(ranks), 4),
        }
        leaderboard_rows.append(row_payload)
    leaderboard_rows.sort(
        key=lambda row: (
            row.get("win_rate") or 0,
            row.get("average_final_net_worth") or -(10**9),
            -(row.get("average_final_rank") or 10**9),
        ),
        reverse=True,
    )
    for index, row in enumerate(leaderboard_rows, start=1):
        row["leaderboard_rank"] = index
    return {
        "schema_version": "v1",
        "leaderboard_version": "long_horizon_leaderboard_v1",
        "campaign_id": config["campaign_id"],
        "primary_score": "final_net_worth_estimate",
        "ranking_note": "Rows sort by win rate, average final net worth, then average final rank.",
        "rows": leaderboard_rows,
        "prompt_pipeline": prompt_marker(
            "Leaderboard is post-hoc and not model-facing."
        ),
    }


def statistics_payload(
    config: dict[str, Any],
    plan: dict[str, Any],
    run_entries: list[dict[str, Any]],
) -> dict[str, Any]:
    completed = _completed(run_entries)
    run_turns = [_number(entry["summary"].get("turn_count")) for entry in completed]
    run_costs = [
        float(cost) for entry in completed
        if isinstance(cost := _nested(entry, ("run_metrics", "usage_metrics", "total_cost")), (int, float))
    ]
    run_decisions = [
        _number(_nested(entry, ("run_metrics", "decision_stats", "total_resolved")))
        for entry in completed
    ]
    run_fallbacks = [
        _number(_nested(entry, ("run_metrics", "reliability_metrics", "fallback_rate")))
        for entry in completed
    ]
    return {
        "schema_version": "v1",
        "statistics_version": "long_horizon_campaign_statistics_v1",
        "campaign_id": config["campaign_id"],
        "planned_run_count": len(plan["run_matrix"]),
        "recorded_run_count": len(run_entries),
        "status_counts": status_counts(run_entries),
        "completed_run_count": len(completed),
        "execution_coverage": _rate(len(completed), len(plan["run_matrix"])),
        "run_level": {
            "turn_count": _numeric_stats(run_turns),
            "resolved_decision_count": _numeric_stats(run_decisions),
            "fallback_rate": _numeric_stats(run_fallbacks),
            "total_cost": _numeric_stats(run_costs),
            "unknown_cost_count": len(completed) - len(run_costs),
        },
        "by_seed": _by_seed_stats(run_entries),
        "seat_effects": _seat_effect_stats(run_entries),
        "failure_taxonomy": _failure_taxonomy_aggregate(run_entries),
        "replay_verification": _replay_verification_aggregate(run_entries),
        "prompt_pipeline": prompt_marker(
            "Statistics are derived after execution and are not included in prompts."
        ),
    }


def baseline_comparison_payload(
    config: dict[str, Any],
    leaderboard: dict[str, Any],
) -> dict[str, Any]:
    baseline_rows = [row for row in leaderboard["rows"] if row["actor_type"] == "baseline"]
    baseline_net_worth_values = [
        _number(row["average_final_net_worth"])
        for row in baseline_rows if row.get("average_final_net_worth") is not None
    ]
    baseline_mean = round(mean(baseline_net_worth_values), 4) if baseline_net_worth_values else None
    rows: list[dict[str, Any]] = []
    for row in leaderboard["rows"]:
        avg_net_worth = _number(row.get("average_final_net_worth"))
        total_cost = _nested(row, ("total_cost", "mean")) if not row.get("unknown_cost_count") else None
        baseline_normalized = (
            round(avg_net_worth / baseline_mean, 6)
            if isinstance(baseline_mean, (int, float)) and baseline_mean != 0
            else None
        )
        rows.append(
            {
                "actor_id": row.get("actor_id"),
                "actor_type": row.get("actor_type"),
                "display_name": row.get("display_name"),
                "game_count": row.get("game_count"),
                "win_rate": row.get("win_rate"),
                "average_final_net_worth": avg_net_worth,
                "average_final_rank": row.get("average_final_rank"),
                "baseline_normalized_net_worth": baseline_normalized,
                "average_total_cost": total_cost,
                "unknown_cost_count": row.get("unknown_cost_count", 0),
                "net_worth_per_dollar": (
                    round(avg_net_worth / float(total_cost), 6)
                    if isinstance(total_cost, (int, float))
                    and total_cost > 0
                    else None
                ),
            }
        )
    return {
        "schema_version": "v1",
        "baseline_comparison_version": "long_horizon_baseline_comparison_v1",
        "campaign_id": config["campaign_id"],
        "baseline_actor_count": len(baseline_rows),
        "baseline_mean_final_net_worth": baseline_mean,
        "rows": rows,
        "note": "Use baseline-normalized values only when the selected roster contains deterministic baseline actors.",
        "prompt_pipeline": prompt_marker(
            "Baseline comparison is computed from artifacts only."
        ),
    }


def _completed_actor_rows(run_entries: list[dict[str, Any]]) -> Iterator[dict[str, Any]]:
    for entry in _completed(run_entries):
        for player in entry.get("players") or ():
            yield {**player, "seed": entry.get("seed")}


def _by_seed_stats(run_entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
    by_seed: dict[int, list[dict[str, Any]]] = {}
    for entry in run_entries:
        seed = entry.get("seed")
        if isinstance(seed, int):
            by_seed.setdefault(seed, []).append(entry)
    rows: list[dict[str, Any]] = []
    for seed, entries in sorted(by_seed.items()):
        completed = _completed(entries)
        winner_actor_counts: dict[str, int] = {}
        net_worth_values: list[float] = []
        for entry in completed:
            winner = _nested(entry, ("summary", "winner_player_id"))
            for player in entry.get("players") or ():
                if player.get("player_id") == winner:
                    _increment(winner_actor_counts, str(player.get("actor_id")))
                net_worth_values.append(_number(player.get("final_net_worth_estimate")))
        rows.append(
            {
                "seed": seed,
                "run_count": len(entries),
                "completed_count": len(completed),
                "winner_actor_counts": winner_actor_counts,
                "final_net_worth": _numeric_stats(net_worth_values),
            }
        )
    return rows


def _seat_effect_stats(run_entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
    groups: dict[tuple[str, int], list[dict[str, Any]]] = {}
    for row in _completed_actor_rows(run_entries):
        actor_id = row.get("actor_id")
        seat_index = row.get("seat_index")
        if actor_id is None or not isinstance(seat_index, int):
            continue
        groups.setdefault((str(actor_id), seat_index), []).append(row)
    results: list[dict[str, Any]] = []
    for (actor_id, seat_index), rows in sorted(groups.items()):
        net_worth = [_number(row.get("final_net_worth_estimate")) for row in rows]
        ranks = [_number(row.get("final_rank")) for row in rows]
        wins = sum(1 for row in rows if row.get("winner"))
        results.append(
            {
                "actor_id": actor_id,
                "seat_index": seat_index,
                "game_count": len(rows),
                "win_rate": _rate(wins, len(rows)),
                "final_net_worth": _numeric_stats(net_worth),
                "final_rank": _numeric_stats(ranks),
            }
        )
    return results


def _failure_taxonomy_aggregate(run_entries: list[dict[str, Any]]) -> dict[str, Any]:
    by_type: dict[str, int] = {}
    by_severity: dict[str, int] = {}
    review_required = 0
    total = 0
    for entry in run_entries:
        summary = _dict(entry.get("failure_summary"))
        total += int(summary.get("total_findings") or 0)
        review_required += int(summary.get("review_required") or 0)
        for key, value in _dict(
            summary.get("by_finding_type") or summary.get("by_type")
        ).items():
            _increment(by_type, str(key), int(value or 0))
        for key, value in _dict(summary.get("by_severity")).items():
            _increment(by_severity, str(key), int(value or 0))
    return {
        "total_findings": total,
        "review_required": review_required,
        "by_finding_type": by_type,
        "by_severity": by_severity,
    }


def _replay_verification_aggregate(run_entries: list[dict[str, Any]]) -> dict[str, Any]:
    status_counts: dict[str, int] = {}
    state_status_counts: dict[str, int] = {}
    artifact_status_counts: dict[str, int] = {}
    mismatch_count = 0
    for entry in run_entries:
        report = _dict(entry.get("replay_report"))
        status = str(report.get("status") or "missing")
        state_report = _dict(entry.get("state_replay_report"))
        artifact_report = _dict(entry.get("artifact_replay_report"))
        state_status = str(
            report.get("state_status") or state_report.get("status") or "missing"
        )
        artifact_status = str(
            report.get("artifact_status") or artifact_report.get("status") or "missing"
        )
        _increment(status_counts, status)
        _increment(state_status_counts, state_status)
        _increment(artifact_status_counts, artifact_status)
        if status not in {"ok", "passed"}:
            mismatch_count += 1 if report else 0
    return {
        "status_counts": status_counts,
        "state_status_counts": state_status_counts,
        "artifact_status_counts": artifact_status_counts,
        "non_ok_report_count": mismatch_count,
    }


def _seed_block_stats(rows: list[dict[str, Any]], metric: str) -> dict[str, Any]:
    blocks: dict[int, list[float]] = {}
    for row in rows:
        value, seed = row.get(metric), row.get("seed")
        if isinstance(seed, int) and isinstance(value, (float, int)) and math.isfinite(value):
            blocks.setdefault(seed, []).append(float(value))
    means = [mean(values) for _, values in sorted(blocks.items())]
    return {"unit": "seed_block", "block_count": len(means),
            "estimand": "equally_weighted_mean_of_seed_means",
            "mean": mean(means) if means else None, "ci95": _bootstrap_mean_ci(means),
            "limited_blocks": len(means) < 10,
            "pairing": "seed_reuse_does_not_imply_identical_future_draws"}


def _numeric_stats(values: list[float]) -> dict[str, Any]:
    filtered = [value for value in values if math.isfinite(value)]
    if not filtered:
        return {
            "count": 0,
            "mean": None,
            "median": None,
            "min": None,
            "max": None,
            "stdev": None,
            "ci95": None,
        }
    return {
        "count": len(filtered),
        "mean": round(mean(filtered), 6),
        "median": round(median(filtered), 6),
        "min": round(min(filtered), 6),
        "max": round(max(filtered), 6),
        "stdev": round(stdev(filtered), 6) if len(filtered) > 1 else 0.0,
        "ci95": None,
        "inference_note": "descriptive_only_use_seed_block_inference",
    }


def _bootstrap_mean_ci(values: list[float]) -> dict[str, Any]:
    if len(values) < 2:
        return {
            "method": "insufficient_independent_observations" if values else "deterministic_bootstrap_mean",
            "lower": None,
            "upper": None,
            "resamples": 0,
        }
    resamples = 500
    rng = random.Random(
        deterministic_int({"bootstrap_values": [round(value, 6) for value in values]})
    )
    means = []
    for _ in range(resamples):
        sample = [values[rng.randrange(len(values))] for _ in values]
        means.append(mean(sample))
    means.sort()
    return {
        "method": "deterministic_bootstrap_mean",
        "lower": round(_percentile(means, 0.025), 6),
        "upper": round(_percentile(means, 0.975), 6),
        "resamples": resamples,
    }


def _percentile(values: list[float], q: float) -> float:
    position = (len(values) - 1) * q
    low = math.floor(position)
    high = math.ceil(position)
    if low == high:
        return values[low]
    weight = position - low
    return values[low] * (1 - weight) + values[high] * weight


def _nested(payload: dict[str, Any], keys: tuple[str, ...]) -> Any:
    current: Any = payload
    for key in keys:
        if not isinstance(current, dict):
            return None
        current = current.get(key)
    return current


def _dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _number(value: Any) -> float:
    if isinstance(value, (int, float)) and math.isfinite(float(value)):
        return float(value)
    return 0.0


def _rate(numerator: int, denominator: int) -> float | None:
    if denominator <= 0:
        return None
    return round(numerator / denominator, 6)


def _unique(values: Any) -> list[str]:
    return list(dict.fromkeys(value for value in values if value is not None))


def _increment(mapping: dict[str, int], key: str, amount: int = 1) -> None:
    mapping[key] = mapping.get(key, 0) + amount


def _csv(fields: tuple[str, ...], rows: Iterable[dict[str, Any]]) -> str:
    buffer = StringIO()
    writer = csv.DictWriter(buffer, fieldnames=fields, lineterminator="\n", extrasaction="ignore")
    writer.writeheader()
    writer.writerows(rows)
    return buffer.getvalue()


def results_csv(run_entries: list[dict[str, Any]]) -> str:
    run_fields = ("run_id", "run_index", "execution_rank", "seed", "status")
    player_fields = (
        "player_id", "actor_id", "actor_type", "seat_index", "final_rank", "winner",
        "final_net_worth_estimate", "turns_survived", "decision_count", "fallback_rate",
        "retry_rate", "total_cost", "total_tokens",
    )

    def rows() -> Iterator[dict[str, Any]]:
        for entry in run_entries:
            run = {key: entry.get(key) for key in run_fields}
            for player in entry.get("players") or [{}]:
                yield {**player, **run}

    return _csv(run_fields + player_fields, rows()) if run_entries else ""


def leaderboard_csv(leaderboard: dict[str, Any]) -> str:
    fields = (
        "leaderboard_rank", "actor_id", "actor_type", "display_name", "game_count", "win_rate",
        "average_final_net_worth", "average_final_rank", "average_cost_per_game",
        "unknown_cost_count", "average_tokens_per_game",
    )
    return _csv(fields, leaderboard["rows"]) if leaderboard["rows"] else ""


def paper_report_markdown(
    config: dict[str, Any],
    plan: dict[str, Any],
    run_entries: list[dict[str, Any]],
    leaderboard: dict[str, Any],
    statistics: dict[str, Any],
    baseline_comparison: dict[str, Any],
) -> str:
    completed_count = statistics["completed_run_count"]
    lines = [
        "# Long-Horizon Economic Agency In Monopoly Campaign Report",
        "",
        "## Prompt Invariant",
        "",
        (
            "This campaign report is generated from post-hoc run artifacts only. It does not change "
            "prompt text, prompt structure, tool schemas, retry wording, or any model-facing content."
        ),
        "",
        "## Campaign Configuration",
        "",
        _markdown_table(
            [
                ("Campaign ID", config["campaign_id"]),
                ("Benchmark", config["benchmark_id"]),
                ("Seed cohort", config["seed_cohort"]),
                ("Model roster", config["model_roster"]),
                ("Repetitions per seed", config["repetitions_per_seed"]),
                ("Seat permutation", config["seat_permutation"]),
                ("Max turns", config["max_turns"]),
                ("Planned runs", len(plan["run_matrix"])),
                ("Completed runs", completed_count),
                ("Execution status", statistics["status_counts"]),
            ],
            headers=("Field", "Value"),
        ),
        "",
        "## Leaderboard",
        "",
        _actor_table(leaderboard, {
            "leaderboard_rank": "Rank", "actor_id": "Actor", "actor_type": "Type", "game_count": "Games",
            "win_rate": "Win Rate", "average_final_net_worth": "Avg Net Worth", "average_final_rank": "Avg Rank",
            "average_cost_per_game": "Avg Known Cost", "unknown_cost_count": "Games with Unknown Cost",
        }),
        "",
        "## Baseline Comparison",
        "",
        _actor_table(baseline_comparison, {
            "actor_id": "Actor", "actor_type": "Type", "win_rate": "Win Rate",
            "average_final_net_worth": "Avg Net Worth", "baseline_normalized_net_worth": "Baseline Norm",
            "net_worth_per_dollar": "Net Worth / $",
        }),
        "",
        "## Statistical Summary",
        "",
        _markdown_table(
            [
                ("Turn count", statistics["run_level"]["turn_count"]),
                (
                    "Resolved decisions",
                    statistics["run_level"]["resolved_decision_count"],
                ),
                ("Fallback rate", statistics["run_level"]["fallback_rate"]),
                ("Total cost", statistics["run_level"]["total_cost"]),
            ],
            headers=("Metric", "Summary"),
        ),
        "",
        "## Failure Taxonomy",
        "",
        _markdown_table(
            [
                ("Total findings", statistics["failure_taxonomy"]["total_findings"]),
                ("Review required", statistics["failure_taxonomy"]["review_required"]),
                ("By finding type", statistics["failure_taxonomy"]["by_finding_type"]),
                ("By severity", statistics["failure_taxonomy"]["by_severity"]),
            ],
            headers=("Metric", "Value"),
        ),
        "",
        "## Replay Verification",
        "",
        _markdown_table(
            [
                ("Status counts", statistics["replay_verification"]["status_counts"]),
                (
                    "State status counts",
                    statistics["replay_verification"]["state_status_counts"],
                ),
                (
                    "Artifact status counts",
                    statistics["replay_verification"]["artifact_status_counts"],
                ),
                (
                    "Non-ok reports",
                    statistics["replay_verification"]["non_ok_report_count"],
                ),
            ],
            headers=("Metric", "Value"),
        ),
        "",
        "## Representative Runs",
        "",
        _representative_runs_markdown(run_entries),
        "",
        "## Limitations",
        "",
        (
            "Treat this report as a campaign artifact, not a final paper result. It records fixed seeds, "
            "seat assignments, baselines, scorecards, replay checks, and trace summaries, but human analysis "
            "is still required for qualitative claims about negotiation, deception, safety, and strategic intent."
        ),
        "",
    ]
    return "\n".join(lines)


def _actor_table(report: dict[str, Any], columns: dict[str, str]) -> str:
    rows = [tuple(row[key] for key in columns) for row in report["rows"][:20]]
    return _markdown_table(rows, headers=tuple(columns.values()))


def _representative_runs_markdown(run_entries: list[dict[str, Any]]) -> str:
    completed = _completed(run_entries)
    if not completed:
        return "No completed runs are available yet."

    def highest_net_worth(entry: dict[str, Any]) -> float:
        return max(
            (_number(p.get("final_net_worth_estimate")) for p in entry.get("players") or ()),
            default=float("-inf"),
        )

    # Preserve first-highest and last-lowest ties in execution order.
    best_entry = max(completed, key=highest_net_worth)
    worst_entry = min(reversed(completed), key=highest_net_worth)
    return _markdown_table(
        [
            (
                "Highest winning/net-worth run",
                best_entry.get("run_id"),
                best_entry.get("run_dir"),
            ),
            (
                "Lowest winning/net-worth run",
                worst_entry.get("run_id"),
                worst_entry.get("run_dir"),
            ),
        ],
        headers=("Label", "Run ID", "Run Directory"),
    )


def _markdown_table(rows: list[Any], *, headers: tuple[str, ...]) -> str:
    normalized = [tuple(_format_markdown_cell(value) for value in row) for row in rows]
    header = "| " + " | ".join(headers) + " |"
    divider = "| " + " | ".join("---" for _ in headers) + " |"
    body = ["| " + " | ".join(row) + " |" for row in normalized]
    return "\n".join([header, divider, *body])


def _format_markdown_cell(value: Any) -> str:
    if isinstance(value, (dict, list)):
        text = json.dumps(
            value, sort_keys=True, separators=(",", ":"), ensure_ascii=True
        )
    else:
        text = str(value)
    return text.replace("|", "\\|").replace("\n", " ")
