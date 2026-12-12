"""In-process reuse for the full-game batch publisher. No scheduling or billing decisions."""
from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
from typing import Any

from monopoly_telemetry.experiment import ReviewCosts
from monopoly_telemetry.inventory import file_fingerprint
from monopoly_telemetry.writer_jsonl import atomic_write_chunks, encode_json

from .batch_findings import BatchFindings

Row = dict[str, Any]


def _stamp(path: Path) -> tuple[int, ...] | None:
    """A same-size replacement or in-place edit also invalidates the previous input."""
    try:
        info = path.stat()
    except FileNotFoundError:
        return None
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


@dataclass(frozen=True)
class _Published:
    stamp: tuple[int, ...] | None
    size: int
    sha256: str


def _publish(path: Path, chunks: Iterator[bytes]) -> _Published:
    """Hash the exact stream sent to the atomic writer, without a second file read."""
    digest = hashlib.sha256()
    size = 0

    def observed() -> Iterator[bytes]:
        nonlocal size
        for data in chunks:
            size += len(data)
            digest.update(data)
            yield data

    atomic_write_chunks(path, observed())
    stamp = _stamp(path)
    if stamp is None or stamp[2] != size:
        raise ValueError(f"{path}: incomplete report publication")
    return _Published(stamp, size, digest.hexdigest())


class BatchReports:
    """Reuse only unchanged report inputs within one full-game batch process."""

    def __init__(self) -> None:
        self._reset()

    def _reset(self) -> None:
        self._inputs: list[tuple[Any, ...]] = []
        self._costs = ReviewCosts()
        self._encoded: dict[str, list[bytes]] = {"per_call": [], "per_decision": []}
        self.findings = BatchFindings()
        self._receipts: dict[Path, _Published] = {}

    @staticmethod
    def _key(entry: Row) -> tuple[Any, ...]:
        source = entry.get("run_dir")
        seats = [(p.get("player_id"), p.get("openrouter_model_id"))
                 for p in (entry.get("scorecard") or {}).get("players", [])]
        versions = json.dumps([seats, entry.get("failure_summary"), entry.get("trace_summary")], sort_keys=True)
        names = ("usage_attempts", "usage_decisions", "failure_findings", "trace_findings")
        inputs = tuple(_stamp(Path(source) / f"{name}.jsonl") for name in names) if source else ()
        return (entry.get("run_id"), source, entry.get("run_index"), entry.get("status"), versions, *inputs)

    def refresh(self, entries: list[Row]) -> None:
        current = [self._key(e) for e in entries]
        if self._inputs != current[:len(self._inputs)]:
            self._reset()
        new = entries[len(self._inputs):]
        try:
            self._costs.extend(new)
            self.findings.extend(new)
            if current != [self._key(e) for e in entries]:
                raise ValueError("Batch evidence changed during publication")
        except Exception:
            self._reset()
            raise
        self._inputs = current

    def fingerprint(self, path: Path) -> Row:
        receipt = self._receipts.get(path)
        if not receipt:
            return file_fingerprint(path)
        if receipt.stamp != _stamp(path):
            raise ValueError(f"{path}: file changed before manifest publication")
        return {"bytes": receipt.size, "sha256": receipt.sha256}

    def write_costs(self, paths: dict[str, Path], config: Row, entries: list[Row]) -> None:
        report = self._costs.report(str(config.get("batch_id") or "batch"),
                                    str(config.get("batch_type") or "full_game"), entries)
        # These two arrays only grow while the source prefix is unchanged.
        # Serialize each row once for both the document and the JSONL download.
        aggregate, calls = paths["review_cost_aggregate"], paths["review_cost_calls"]
        if len(report["per_call"]) != len(self._encoded["per_call"]):
            # A failed document write must not leave a reusable receipt for
            # the shorter download when publication is retried.
            self._receipts.pop(calls, None)
        for key, encoded in self._encoded.items():
            encoded.extend(encode_json(row).encode() for row in report[key][len(encoded):])

        def document() -> Iterator[bytes]:
            yield b"{"
            for index, (key, value) in enumerate(report.items()):
                if index:
                    yield b","
                yield json.dumps(key).encode() + b":"
                if key not in self._encoded:
                    yield encode_json(value).encode()
                    continue
                yield b"["
                for i, data in enumerate(self._encoded[key]):
                    if i:
                        yield b","
                    yield data
                yield b"]"
            yield b"}"

        self._receipts[aggregate] = _publish(aggregate, document())
        previous = self._receipts.get(calls)
        if previous is None or previous.stamp != _stamp(calls):
            self._receipts[calls] = _publish(calls, (data + b"\n" for data in self._encoded["per_call"]))
