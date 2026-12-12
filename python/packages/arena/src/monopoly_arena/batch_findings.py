"""Summarize saved diagnostics by participant while retaining their original evidence."""
from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Iterator
from dataclasses import dataclass, field
import heapq
from pathlib import Path
from typing import Any

from monopoly_telemetry.writer_jsonl import iter_jsonl_strict

Row = dict[str, Any]
Version = tuple[str, str]
_SEVERITY = {"high": 3, "medium": 2, "low": 1}
_VERSIONS = ("failure_taxonomy_version", "trace_analyzer_version")


@dataclass
class _Counts:
    by_type: Counter[str] = field(default_factory=Counter)
    severity: Counter[str] = field(default_factory=Counter)
    sources: dict[Version, Row] = field(default_factory=dict)
    missing: list[str] = field(default_factory=list)

    def add(self, version: Version, counts: Counter[str], severity: Counter[str]) -> None:
        self.by_type.update(counts)
        self.severity.update(severity)
        group = self.sources.setdefault(version, {
            **dict(zip(_VERSIONS, version)), "run_count": 0, "by_finding_type": Counter(),
        })
        group["run_count"] += 1
        group["by_finding_type"].update(counts)

    def report(self) -> Row:
        versions: Row = {}
        for i, key in enumerate(_VERSIONS):
            values = {v[i] for v in self.sources}
            versions[key] = next(iter(values)) if len(values) == 1 else "mixed" if values else "unavailable"
        return {**versions, "by_finding_type": self.by_type, "by_severity": self.severity,
                "sources": list(self.sources.values()), "missing_run_ids": self.missing}


def _participants(entry: Row) -> dict[str, str]:
    seats = {}
    for player in (entry.get("scorecard") or {}).get("players", []):
        pid, model = player.get("player_id"), player.get("openrouter_model_id")
        if pid and model:
            if pid in seats:
                raise ValueError(f"{entry['run_id']}: repeated player in scorecard")
            seats[pid] = model
    return seats


def _read(entry: Row, seats: dict[str, str], kind: str, total: _Counts, models: dict[str, _Counts]) -> Iterator[Row]:
    run_id = entry["run_id"]
    summary = entry.get(kind + "_summary") or {}
    path = Path(entry["run_dir"]) / f"{kind}_findings.jsonl" if entry.get("run_dir") else None
    if summary.get("run_id", run_id) != run_id or summary.get("kind", kind) != kind:
        raise ValueError(f"{run_id}: wrong {kind} summary")
    if path is None or not path.is_file() or summary.get("status") == "unavailable":
        total.missing.append(run_id)
        for model in set(seats.values()):
            models[model].missing.append(run_id)
        return

    # A confirmed empty file is zero for every participant, including seats
    # with no findings. A missing file above cannot establish that.
    counts = {model: Counter[str]() for model in seats.values()}
    severity: dict[str, Counter[str]] = defaultdict(Counter)
    versions = {key: summary.get(key) for key in _VERSIONS}
    seen: set[str] = set()
    for row in iter_jsonl_strict(path, allow_partial_tail=entry.get("status") == "failed"):
        fid = row.get("finding_id")
        if row.get("run_id", run_id) != run_id or (fid and fid in seen):
            raise ValueError(f"{run_id}: conflicting or repeated {kind} finding")
        if fid:
            seen.add(fid)
        for key in _VERSIONS:
            if row.get(key):
                if versions[key] and versions[key] != row[key]:
                    raise ValueError(f"{run_id}: conflicting {key}")
                versions[key] = row[key]
        # v1 put some trace rows in the failure ledger and vice versa.
        # Keep the raw kind and the source file together for a lossless join.
        if row.get("kind", kind) != kind and versions["trace_analyzer_version"] != "trace_analyzer_v1":
            raise ValueError(f"{run_id}: wrong finding kind in {kind} ledger")
        owner = seats.get(row.get("player_id") or "")
        participant = (row.get("details") or {}).get("participant_model_id")
        if owner and participant and owner != participant:
            raise ValueError(f"{run_id}: finding and seat disagree")
        model = owner or participant or row.get("model_id") or "unknown"
        label, level = row["finding_type"], row["severity"]
        if model not in counts:
            counts[model] = Counter()
        counts[model][label] += 1
        severity[model][level] += 1
        row.update(batch_run_id=run_id, batch_run_index=entry.get("run_index"), batch_participant_model_id=model,
                   batch_source=path.name)
        yield row

    labels = Counter[str]()
    levels = Counter[str]()
    version = (versions["failure_taxonomy_version"] or "unrecorded", versions["trace_analyzer_version"] or "unrecorded")
    for model, rows in counts.items():
        labels.update(rows)
        levels.update(severity[model])
        models[model].add(version, rows, severity[model])
    if (summary.get("total_findings", labels.total()) != labels.total()
            or any(summary.get(key, labels) != labels for key in ("by_finding_type", "by_type"))
            or summary.get("by_severity", levels) != levels):
        raise ValueError(f"{run_id}: {kind} findings disagree with the saved summary")
    total.add(version, labels, levels)


class BatchFindings:
    def __init__(self) -> None:
        self.totals = {kind: _Counts() for kind in ("failure", "trace")}
        self.models: dict[str, dict[str, _Counts]] = {kind: defaultdict(_Counts) for kind in self.totals}
        self.incomplete: list[str] = []
        self.top: list[Row] = []

    def extend(self, entries: list[Row]) -> None:
        def findings() -> Iterator[Row]:
            # For a stable top 200, a discarded row can never overtake an old winner.
            yield from self.top
            for entry in entries:
                if entry.get("status") != "completed":
                    self.incomplete.append(entry["run_id"])
                seats = _participants(entry)
                for kind, total in self.totals.items():
                    yield from _read(entry, seats, kind, total, self.models[kind])

        if entries:
            self.top = heapq.nlargest(200, findings(), key=lambda r: (
                _SEVERITY.get(r["severity"], 0), bool(r.get("human_review_required")), r["finding_type"]))

    def report(self, kind: str) -> Row:
        field = "total_failures" if kind == "failure" else "total_findings"
        rows = [{"model_id": model, field: group.by_type.total(), **group.report()}
                for model, group in self.models[kind].items()]
        return {"schema_version": "v1", "breakdown_version": f"batch_model_{kind}_breakdown_v2",
                **self.totals[kind].report(), "incomplete_run_ids": self.incomplete,
                "models": sorted(rows, key=lambda row: (-row[field], row["model_id"]))}


def failure_leaderboard(report: Row) -> Row:
    comparable = (len(report["sources"]) == 1 and not report["missing_run_ids"] and not report["incomplete_run_ids"]
                  and "unrecorded" not in (report["failure_taxonomy_version"], report["trace_analyzer_version"]))
    rows = [r for r in report["models"] if r["model_id"] != "unknown"] if comparable else []
    return {
        "schema_version": "v1", "leaderboard_version": "failure_leaderboard_v2",
        "failure_taxonomy_version": report["failure_taxonomy_version"],
        "ranking_mode": "recorded_finding_volume" if comparable else "unranked_mixed_or_incomplete",
        "rankings": sorted(rows, key=lambda r: (r["total_failures"], r["by_severity"].get("high", 0), r["model_id"])),
    }
