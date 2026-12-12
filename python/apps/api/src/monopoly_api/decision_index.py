"""Small per-decision summaries. Prompt and response bodies stay on disk."""
from __future__ import annotations

import hashlib
import json
import os
import re
from collections.abc import Iterable, Iterator
from functools import lru_cache
from itertools import islice
from pathlib import Path
from threading import Lock
from typing import Any

from monopoly_telemetry import RunFiles, build_run_files
from monopoly_telemetry.run_files import prompt_file_prefix
from monopoly_telemetry.writer_jsonl import iter_jsonl_strict


_TIMING = ("request_start_ms", "response_end_ms", "latency_ms")
_SUMMARY = ("decision_id", "turn_index", "player_id", "decision_type", "timestamp", *_TIMING, "phase")
_RESULT = ("final_action", "retry_used", "fallback_used", "fallback_reason")
_PARSED = ("parsed_tool_call", "parsed_tool_calls", "validation_errors", "error_reason",
           "tool_action", "sequence_meta", "requested_model", "response_condition")
_PROMPT = re.compile(r"(decision_.+?)(?:_retry([0-9]+))?_(system\.txt|(?:user|tools|response|parsed)\.json)")
Stamp = tuple[int, int, int, int] | None


def file_stamp(path: Path) -> Stamp:
    try:
        info = path.stat()
    except FileNotFoundError:
        return None
    return info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


@lru_cache(maxsize=6)
def _saved_index(directory: Path, stamp: Stamp) -> DecisionIndex:
    return DecisionIndex(build_run_files(directory.parent, directory.name))


@lru_cache(maxsize=6)
def _local_prompts(directory: Path, stamp: Stamp) -> dict[str, list[str]]:
    grouped: dict[str, list[str]] = {}
    if stamp:
        for name in os.listdir(directory):
            if match := _PROMPT.fullmatch(name):
                grouped.setdefault(match[1], []).append(name)
    return grouped


class DecisionIndex:
    def __init__(self, run_files: RunFiles, *, entries: Iterable[dict[str, Any]] | None = None) -> None:
        self._directory = run_files.prompts_dir
        self._lock = Lock()
        self._rows: dict[str, dict[str, Any]] = {}
        if entries is None:
            entries = iter_jsonl_strict(run_files.decisions_path, allow_partial_tail=True)
        for entry in entries:
            self.record_entry(entry)

    @staticmethod
    def saved(files: RunFiles) -> DecisionIndex:
        return _saved_index(files.run_dir, file_stamp(files.decisions_path))

    def record_entry(self, entry: dict[str, Any]) -> None:
        decision_id = entry.get("decision_id")
        if not isinstance(decision_id, str) or not decision_id:
            return
        with self._lock:
            # Replacing the value retains the decision's position and lets a reader
            # hold a consistent row after releasing the lock.
            previous = self._rows.get(decision_id, {})
            row = {key: entry.get(key, previous.get(key)) for key in _SUMMARY}
            for key in _RESULT:
                row[key] = entry.get(key, previous.get(key)) if entry.get("phase") == "decision_resolved" else previous.get(key)
            self._rows[decision_id] = row

    @staticmethod
    def _summary(row: dict[str, Any]) -> dict[str, Any]:
        return {key: row[key] for key in (*_SUMMARY, "retry_used", "fallback_used")}

    def recent(self, limit: int = 50) -> list[dict[str, Any]]:
        with self._lock:
            return [self._summary(row) for row in islice(reversed(self._rows.values()), max(0, limit))]

    def ordered(self, limit: int | None = None, *, offset: int = 0) -> list[dict[str, Any]]:
        end = None if limit is None else offset + max(0, limit)
        with self._lock:
            if offset >= len(self._rows):
                return []
            return [self._summary(row) for row in islice(self._rows.values(), offset, end)]

    def get_bundle(
        self, decision_id: str, *, published: dict[str, dict[str, Any]] | None = None,
    ) -> dict[str, Any] | None:
        with self._lock:
            row = self._rows.get(decision_id, {})
        attempts = []
        for attempt in self._load_attempts(decision_id, published):
            parsed = attempt.pop("parsed", None) or {}
            if not isinstance(parsed, dict):
                parsed = {}
            attempt.update({key: parsed.get(key) for key in _PARSED})
            if parsed:
                attempt["validation_errors"] = parsed.get("validation_errors") or []
            attempts.append(attempt)
        if not row and not attempts:
            return None
        return {
            "decision_id": decision_id,
            "summary": self._summary(row) if row else None,
            "attempts": attempts,
            # Parsed proposals can be present before an action has been applied.
            # Only the resolved decision may supply the committed outcome.
            **{key: row.get(key) for key in _RESULT},
            "timing": {key: row.get(key) for key in _TIMING},
        }

    def _load_attempts(
        self, decision_id: str, published: dict[str, dict[str, Any]] | None,
    ) -> Iterator[dict[str, Any]]:
        if self._directory.is_symlink():
            if published is not None:
                raise ValueError("Committed prompt directory changed")
            return
        prefixes = (prompt_file_prefix(decision_id), prompt_file_prefix(decision_id, compact=True))
        if published is None:
            groups = _local_prompts(self._directory, file_stamp(self._directory))
            names = [name for prefix in prefixes for name in groups.get(prefix, ())]
        else:
            # Cloud readers must never fall back to the directory, which can
            # contain bytes from an interrupted, uncommitted transition.
            names = [name[8:] for name in published if name.startswith("prompts/")]
        attempts: dict[int, dict[str, Any]] = {}
        for name in names:
            if not name.startswith(prefixes):
                continue
            match = _PROMPT.fullmatch(name)
            if not match or match[1] not in prefixes:
                continue
            path = self._directory / name
            if path.is_symlink() or not path.is_file():
                if published is not None:
                    raise ValueError("Committed prompt artifact missing")
                continue
            index, kind = int(match[2] or 0), match[3].split(".")[0]
            attempt = attempts.setdefault(index, {
                "attempt_index": index, "system_prompt": None, "user_payload": None,
                "tools": None, "response": None,
            })
            if published is None:
                data = path.read_bytes()
            else:
                size = published[f"prompts/{name}"]["bytes"]
                with path.open("rb") as stream:
                    data = stream.read(size + 1)
                if len(data) != size or hashlib.sha256(data).hexdigest() != published[f"prompts/{name}"]["sha256"]:
                    raise ValueError("Committed prompt artifact changed")
            if kind == "system":
                attempt["system_prompt"] = data.decode("utf-8")
            else:
                try:
                    attempt["user_payload" if kind == "user" else kind] = json.loads(data)
                except ValueError:
                    # Unfinished local runs may have only part of an attempt.
                    if published is not None:
                        raise
        for index in sorted(attempts):
            yield attempts[index]
