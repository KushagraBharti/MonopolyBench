"""Read saved runs and public reports without touching live game state."""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Literal

from monopoly_arena.batch_artifacts import batch_paths
from monopoly_telemetry import RunFiles, build_run_files, build_review_summary, read_review_labels
from monopoly_telemetry.review import read_review_queue, review_lock, save_review_label
from monopoly_telemetry.run_files import read_json_object
from monopoly_telemetry.writer_jsonl import append_jsonl, read_jsonl_strict

# Explicit allowlists. New producer artifacts remain private until reviewed here.
_RUN_FIELDS = """
    summary run_config players seat_assignment artifact_manifest pricing_snapshot scorecard
    scorecard_players scorecard_decisions scorecard_events usage usage_decisions usage_attempts
    cost_report replay_report state_replay_report artifact_replay_report replay_diff event_hashes
    replay_steps replay_flags replay_navigation timeline decision_index turn_index player_timelines
    negotiation_threads auction_threads asset_flow cash_flow behavioral_flags trace_findings
    trace_summary failure_findings failure_summary review_queue review_labels review_summary
""".split()
_BATCH_FIELDS = """
    batch_config batch_manifest model_config model_pricing_snapshot seed_manifest seat_manifest
    run_index run_index_jsonl results leaderboard scorecard_summary category_breakdown
    statistical_summary replay_report trace_summary failure_summary cost_report token_report
    usage_summary budget_report model_failure_breakdown failure_leaderboard top_findings
    model_trace_breakdown failure_trace_breakdown review_queue artifact_manifest
""".split()

Owner = Literal["run", "batch", "campaign", "report"]
_FOLDERS = {"batch": "batches", "campaign": "campaigns", "report": "micro_batches"}
_RESERVED = {*_FOLDERS.values(), "micro"}
_SNAPSHOT = re.compile(r"turn_([0-9]{4,})(?:_([A-Za-z0-9_-]+)_([0-9]{4,}))?\.json")


def _safe_id(name: str) -> bool:
    return name not in {".", ".."} and bool(re.fullmatch(r"[A-Za-z0-9_.-]+", name))


def _file(path: Path) -> bool:
    return not path.is_symlink() and not path.parent.is_symlink() and path.is_file()


def _object(path: Path) -> dict[str, Any]:
    return {} if path.is_symlink() else read_json_object(path)


def _json_value(path: Path) -> Any:
    # Several published artifacts (notably scorecard_players) are arrays.
    try:
        return json.loads(path.read_bytes())
    except (FileNotFoundError, ValueError):
        return {}


def _directories(root: Path) -> list[Path]:
    if not root.is_dir() or root.is_symlink():
        return []
    return [p for p in sorted(root.iterdir()) if _safe_id(p.name) and not p.is_symlink() and p.is_dir()]


def _scorecard_players(path: Path) -> list[dict[str, Any]]:
    full = path / "scorecard.json"
    compact = path / "scorecard_players.json"
    if _file(compact) and (not _file(full) or compact.stat().st_mtime_ns >= full.stat().st_mtime_ns):
        rows = _json_value(compact)
        if isinstance(rows, list) and all(isinstance(row, dict) for row in rows):
            return rows
    rows = _object(full).get("players")
    return [row for row in rows if isinstance(row, dict)] if isinstance(rows, list) else []


def snapshot_names(files: RunFiles) -> list[str]:
    directory = files.snapshots_dir
    if directory.is_symlink() or not directory.is_dir():
        return []
    rows = []
    for path in directory.iterdir():
        match = _SNAPSHOT.fullmatch(path.name)
        if match and not path.is_symlink() and path.is_file():
            rows.append((int(match[1]), match[2] or "", int(match[3] or 0), path.name))
    return [row[-1] for row in sorted(rows)]


class SavedRuns:
    def __init__(self, root: Path):
        self.root = root

    def directory(self, owner: Owner, name: str) -> Path | None:
        if not _safe_id(name) or (owner == "run" and name in _RESERVED):
            return None
        root = self.root if owner == "run" else self.root / _FOLDERS[owner]
        path = root / name
        if root.is_symlink() or path.is_symlink() or not path.is_dir():
            return None
        if owner == "report" and not _file(path / "micro_report.json"):
            return None
        return path

    def files(self, run_id: str) -> RunFiles | None:
        if self.directory("run", run_id) is None:
            return None
        files = build_run_files(self.root, run_id)
        if run_id == "run" and _file(self.root / "saved_game_manifest.json"):
            # Export packages keep the original ID in the evidence but use
            # a literal run/ folder. The URL still addresses that folder.
            recorded = _object(files.run_config_path).get("run_id")
            if isinstance(recorded, str) and _safe_id(recorded):
                files.run_id = recorded
        return files

    def _runs(self) -> list[Path]:
        reserved = _RESERVED
        if _file(self.root / "saved_game_manifest.json"):
            reserved = reserved | {"analysis", "archive", "cloud", "quality_check"}
        return [p for p in _directories(self.root) if p.name not in reserved]

    def list_runs(self) -> dict[str, Any]:
        runs = []
        for path in self._runs():
            summary = _object(path / "summary.json")
            config = _object(path / "run_config.json")
            runs.append({
                "run_id": path.name, "run_dir": str(path),
                "mode": config.get("mode"), "seed": config.get("seed"),
                "winner_player_id": summary.get("winner_player_id"),
                "turn_count": summary.get("turn_count"), "reason": summary.get("reason"),
                "summary_exists": bool(summary),
                "scorecard_exists": _file(path / "scorecard.json"),
                "replay_status": _object(path / "replay_report.json").get("status"),
                **{f"{name}_exists": _file(path / f"{name}.json")
                   for name in ("replay_report", "state_replay_report", "artifact_replay_report")},
            })
        return {"runs": runs}

    def get_model(self, model_id: str, *, compact: bool = False) -> dict[str, Any] | None:
        target = model_id if "/" in model_id else model_id.replace("__", "/")
        runs = []
        seats = wins = tokens = 0
        net: list[float] = []
        known = 0.0
        complete = True
        for path in self._runs():
            players = [p for p in _scorecard_players(path) if p.get("openrouter_model_id") == target]
            if not players:
                continue
            seats += len(players)
            wins += sum(bool(p.get("winner")) for p in players)
            net.extend(p["final_net_worth_estimate"] for p in players
                       if type(p.get("final_net_worth_estimate")) in (float, int))
            by_model = _object(path / "usage.json").get("by_model")
            row = by_model.get(target) if isinstance(by_model, dict) else None
            if not isinstance(row, dict):
                row = {}
            cost = row.get("cost")
            if type(cost) not in (float, int) or row.get("cost_coverage", "complete") != "complete":
                complete = False
            subtotal = row.get("known_cost_subtotal", cost)
            if isinstance(subtotal, (float, int)) and not isinstance(subtotal, bool):
                known += subtotal
            if type(row.get("total_tokens")) is int:
                tokens += row["total_tokens"]
            if compact:
                fields = ("player_id", "winner", "final_net_worth_estimate", "final_rank", "fallbacks_used")
                players = [{key: p[key] for key in fields if key in p} for p in players]
            runs.append({"run_id": path.name, "players": players})
        if not runs:
            return None
        return {
            **({"schema_version": "v1"} if compact else {}),
            "model_id": target, "game_count": len(runs), "seat_count": seats,
            "win_count": wins, "win_rate": wins / seats,
            "average_final_net_worth": sum(net) / len(net) if net else None,
            "total_cost": round(known, 10) if complete else None,
            "known_cost_subtotal": round(known, 10), "total_tokens": tokens, "runs": runs,
        }

    def list_batches(self) -> dict[str, Any]:
        batches = []
        for path in _directories(self.root / "batches"):
            manifest = _object(path / "batch_manifest.json")
            batches.append({"batch_id": path.name, "batch_dir": str(path),
                            "run_count": manifest.get("run_count"), "manifest_exists": bool(manifest)})
        return {"batches": batches}

    def list_campaigns(self) -> dict[str, Any]:
        campaigns = []
        for path in _directories(self.root / "campaigns"):
            manifest = _object(path / "campaign_manifest.json")
            campaigns.append({
                "campaign_id": path.name, "campaign_dir": str(path), "manifest_exists": bool(manifest),
                **{key: manifest.get(key) for key in ("run_count", "completed_run_count", "execution_status")},
            })
        return {"campaigns": campaigns}

    def list_micro_research_reports(self) -> dict[str, Any]:
        reports = []
        for path in _directories(self.root / "micro_batches"):
            if not _file(path / "micro_report.json"):
                continue
            report = _object(path / "micro_report.json")
            reports.append({
                "report_id": path.name, "report_dir": str(path),
                **{key: report.get(key) for key in (
                    "suite_id", "suite_family", "scenario_count", "joined_result_count", "human_label_count",
                )},
            })
        return {"reports": reports}

    def detail(self, owner: Owner, name: str, *, compact: bool = False) -> dict[str, Any] | None:
        path = self.directory(owner, name)
        if path is None:
            return None
        fields: tuple[str, ...]
        if owner == "run":
            fields = ("summary", "run_config", "players", "seat_assignment", "scorecard", "usage", "replay_report",
                      "state_replay_report", "artifact_replay_report", "trace_summary", "failure_summary")
        elif owner == "report":
            fields = ("micro_report", "category_breakdown", "counterfactual_report", "safety_report",
                      "campaign_report", "result_join", "label_summary")
        elif owner == "campaign":
            fields = ("manifest", "config", "leaderboard", "statistics", "baseline_comparison")
        else:
            fields = ("manifest", "config", "leaderboard")
        result: dict[str, Any] = {f"{owner}_id": name, f"{owner}_dir": str(path)}
        for field in fields:
            stem = f"{owner}_{field}" if field in {"manifest", "config"} else field
            result[field] = _object(path / f"{stem}.json")
        if compact:
            result["schema_version"] = "v1"
        if compact and owner == "run":
            result["scorecard"].pop("decision_rows", None)
            result["scorecard"].pop("event_rows", None)
        if compact and owner == "batch":
            result.update(self.artifacts(owner, name) or {})
            for field in ("cost_report", "token_report", "replay_report", "trace_summary", "failure_summary"):
                report = _object(path / f"{field}.json")
                if field in {"cost_report", "token_report"}:
                    report.pop("by_run", None)
                    report.pop("by_model", None)
                result[field] = report or None
        return result

    def artifacts(self, owner: Owner, name: str, artifact: str | None = None) -> dict[str, Any] | None:
        path = self.directory(owner, name)
        if path is None:
            return None
        if owner == "run":
            files = build_run_files(self.root, name)
            paths = {field: getattr(files, f"{field}_path") for field in _RUN_FIELDS}
        elif owner == "batch":
            batch = batch_paths(self.root, name)
            paths = {field: batch[field] for field in _BATCH_FIELDS}
        elif owner == "campaign":
            paths = _campaign_artifact_paths(path)
        else:
            paths = _micro_research_artifact_paths(path)
        result: dict[str, Any] = {f"{owner}_id": name}
        if artifact is None:
            result["artifacts"] = [
                {"name": key, "path": str(item), "exists": _file(item), "kind": _kind(item)}
                for key, item in paths.items()
            ]
            if owner == "batch":
                result["model_cards"] = [
                    {"card_id": card.stem, "json_path": str(card), "markdown_path": str(card.with_suffix(".md"))}
                    for card in sorted((path / "model_cards").glob("*.json")) if _file(card) and _safe_id(card.stem)
                ]
            return result
        source = paths.get(artifact)
        if source is None or not _file(source):
            return None
        result.update(artifact=artifact, kind=_kind(source))
        if source.suffix == ".jsonl":
            result["rows"] = read_jsonl_strict(source, allow_partial_tail=True)
        elif source.suffix == ".json":
            result["content"] = _json_value(source)
        else:
            result["text"] = source.read_text(encoding="utf-8")
        return result

    def get_batch_model_card(self, batch_id: str, card_id: str) -> dict[str, Any] | None:
        directory = self.directory("batch", batch_id)
        if directory is None or not _safe_id(card_id):
            return None
        path = directory / "model_cards" / f"{card_id}.json"
        if not _file(path):
            return None
        markdown = path.with_suffix(".md")
        return {
            "batch_id": batch_id, "card_id": card_id, "json": _object(path),
            "markdown": markdown.read_text(encoding="utf-8") if _file(markdown) else None,
        }

    def snapshots(self, run_id: str, name: str | None = None) -> dict[str, Any] | None:
        files = self.files(run_id)
        if files is None:
            return None
        if name is None:
            return {"run_id": run_id, "snapshots": [
                {"name": item, "path": str(files.snapshots_dir / item)} for item in snapshot_names(files)
            ]}
        path = files.snapshots_dir / name
        if not _SNAPSHOT.fullmatch(name) or not _file(path):
            return None
        content = _object(path)
        if content.get("run_id") not in (None, files.run_id):
            raise ValueError("Checkpoint belongs to a different game.")
        return {"run_id": run_id, "snapshot": name, "content": content}

    def reviews(
        self, run_id: str, kind: Literal["queue", "labels", "summary"], payload: dict[str, Any] | None = None,
    ) -> dict[str, Any] | None:
        files = self.files(run_id)
        if files is None or any(p.is_symlink() for p in (
            files.review_queue_path, files.reviews_dir, files.review_labels_path, files.review_summary_path,
        )):
            return None
        if payload is None:
            if kind == "summary":
                return build_review_summary(files)
            if kind == "labels":
                return {"run_id": run_id, "labels": read_review_labels(files)}
            if not files.review_queue_path.is_file():
                return None
            return {"run_id": run_id, "queue": read_review_queue(files)}
        if kind == "labels":
            label, summary = save_review_label(files, payload)
            return {"run_id": run_id, "label": label, "summary": summary}
        with review_lock(files):
            queue = read_review_queue(files)
            ids = {item["queue_item_id"] for item in queue}
            # A previous finalizer may have replaced the queue after a vote.
            # Its ID still belongs to that vote, even when its row is missing.
            ids.update(label.get("queue_item_id") for label in read_review_labels(files))
            queue_id = payload.get("queue_item_id")
            if queue_id and not queue_id.strip():
                raise ValueError("A review item ID cannot be blank.")
            if queue_id and queue_id not in ids and re.fullmatch(r"review-(?:trace|failure|calibration)-v3-[0-9]+", queue_id):
                raise ValueError("This review item ID is reserved for analysis.")
            if not queue_id:
                index = len(queue)
                while f"review-{index:06d}" in ids:
                    index += 1
                queue_id = f"review-{index:06d}"
            item = _queue_item(files, queue_id, payload)
            if queue_id not in ids:
                append_jsonl(files.review_queue_path, item)
            elif item not in queue:
                raise ValueError("Review item ID already exists.")
            return {"run_id": run_id, "queue_item": item}


def _queue_item(files: RunFiles, queue_id: str, payload: dict[str, Any]) -> dict[str, Any]:
    return {
        "schema_version": "v1",
        "review_label_version": "review_label_v1",
        "queue_item_id": queue_id,
        "origin": "manual",
        "run_id": files.run_id,
        "decision_id": payload.get("decision_id"),
        **({"event_seq": payload["event_seq"]} if payload.get("event_seq") is not None else {}),
        "turn_index": payload.get("turn_index"),
        "player_id": payload.get("player_id"),
        "model_id": payload.get("model_id"),
        "finding_ids": payload.get("finding_ids") or [],
        "failure_ids": payload.get("failure_ids") or [],
        "severity": str(payload.get("severity") or "medium"),
        "reason_for_review": str(payload.get("reason_for_review") or "user_selected_decision"),
        "suggested_labels": payload.get("suggested_labels", ["user_selected_decision"]),
        "status": "unreviewed",
        "reviewer_id": str(payload.get("reviewer_id") or "local_reviewer"),
        "review_mode": "human_only",
        "artifact_paths": {
            "events": "events.jsonl",
            "decisions": "decisions.jsonl",
            "replay": files.replay_steps_path.name,
            "trace_findings": "trace_findings.jsonl",
            "failure_findings": "failure_findings.jsonl",
        },
    }


def _kind(path: Path) -> str:
    return {".json": "json", ".jsonl": "jsonl", ".md": "markdown", ".csv": "csv"}.get(path.suffix, "text")


def _campaign_artifact_paths(campaign_dir: Path) -> dict[str, Path]:
    return {
        "campaign_config": campaign_dir / "campaign_config.json",
        "campaign_manifest": campaign_dir / "campaign_manifest.json",
        "seed_manifest": campaign_dir / "seed_manifest.json",
        "model_roster": campaign_dir / "model_roster.json",
        "baseline_roster": campaign_dir / "baseline_roster.json",
        "run_matrix": campaign_dir / "run_matrix.json",
        "run_matrix_jsonl": campaign_dir / "run_matrix.jsonl",
        "results": campaign_dir / "results.jsonl",
        "results_csv": campaign_dir / "results.csv",
        "run_results": campaign_dir / "run_results.json",
        "leaderboard": campaign_dir / "leaderboard.json",
        "leaderboard_csv": campaign_dir / "leaderboard.csv",
        "statistics": campaign_dir / "statistics.json",
        "baseline_comparison": campaign_dir / "baseline_comparison.json",
        "paper_report": campaign_dir / "paper_report.md",
        "execution_result": campaign_dir / "execution_result.json",
        "batch_runner_compatibility": campaign_dir / "batch_runner_compatibility.json",
        "artifact_manifest": campaign_dir / "artifact_manifest.json",
    }


def _micro_research_artifact_paths(report_dir: Path) -> dict[str, Path]:
    return {
        "micro_report": report_dir / "micro_report.json",
        "micro_report_csv": report_dir / "micro_report.csv",
        "category_breakdown": report_dir / "category_breakdown.json",
        "category_breakdown_csv": report_dir / "category_breakdown.csv",
        "counterfactual_report": report_dir / "counterfactual_report.json",
        "safety_report": report_dir / "safety_report.json",
        "campaign_report": report_dir / "campaign_report.json",
        "result_join": report_dir / "result_join.json",
        "result_join_csv": report_dir / "result_join.csv",
        "human_review_queue": report_dir / "human_review_queue.jsonl",
        "expert_labels": report_dir / "expert_labels.jsonl",
        "label_summary": report_dir / "label_summary.json",
        "paper_summary": report_dir / "paper_summary.md",
        "artifact_manifest": report_dir / "artifact_manifest.json",
    }
