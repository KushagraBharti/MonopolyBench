"""Per-job indexes over published bytes. Read the journal only to discover file names."""
from __future__ import annotations

from collections import OrderedDict
import hashlib
import json
from threading import Lock
from typing import Any

from monopoly_arena.job_store import JobStore
from monopoly_telemetry.inventory import safe_path
from monopoly_telemetry.run_files import build_run_files
from .decision_index import DecisionIndex, Stamp, file_stamp


class JobReadIndex:
    def __init__(self, store: JobStore, job: dict[str, Any]):
        self.store = store
        self.job_id = job["job_id"]
        self.directory = store.root / "jobs" / self.job_id
        self.run_files = build_run_files(store.root / "runs", job["run_id"])
        self.prefix = f"runs/{job['run_id']}/"
        self.lock = Lock()
        self._reset()

    def _reset(self) -> None:
        self.files: dict[str, dict[str, Any]] = {}
        self.journal_offset = self.file_revision = self.decision_offset = self.revision = 0
        self.inventory_key: Stamp = None
        self.decision_key: Stamp = None
        self.decision_digest = hashlib.sha256()
        self.decisions = DecisionIndex(self.run_files, entries=())

    def refresh(self, *, decisions: bool = False, files: bool = False) -> None:
        rows = self.store.rows(
            """SELECT commit_seq,offsets_json,status FROM commits JOIN jobs USING(job_id)
               WHERE job_id=? ORDER BY commit_seq DESC LIMIT 1""",
            (self.job_id,),
        )
        revision = rows[0]["commit_seq"] if rows else 0
        offsets = json.loads(rows[0]["offsets_json"]) if rows else {}
        limit = offsets.get(self.prefix + "decisions.jsonl", {})
        end = limit.get("bytes", 0)
        if revision < self.revision or end < self.decision_offset:
            self._reset()
        if decisions and end:
            self._read_decisions(end, limit["sha256"])
        if files:
            # A diagnostic package includes forensic evidence of incomplete writes.
            # Only a completed game can substitute its inventory for the journal.
            self._read_files(revision, completed=bool(rows and rows[0]["status"] == "completed"))
            # Append ledgers can already have a later physical tail. Only the
            # offset from this same database read authorizes a download.
            for name, limit in offsets.items():
                if name.startswith(self.prefix):
                    relative = name[len(self.prefix):]
                    if relative in self.files:
                        self.files[relative].update(limit, append=True)
        self.revision = revision

    def _read_decisions(self, end: int, digest: str) -> None:
        path = self.run_files.decisions_path
        key = file_stamp(path)
        if not key or key[1] < end or path.is_symlink():
            raise ValueError("Committed decisions missing or truncated")
        if end == self.decision_offset and key == self.decision_key and digest == self.decision_digest.hexdigest():
            return
        if self.decision_key and (key[0] != self.decision_key[0] or end == self.decision_offset):
            self._reset()
        try:
            with path.open("rb") as handle:
                handle.seek(self.decision_offset)
                while self.decision_offset < end:
                    line = handle.readline(end - self.decision_offset)
                    if not line.endswith(b"\n"):
                        raise ValueError("Incomplete committed decision record")
                    entry = json.loads(line)
                    if not isinstance(entry, dict):
                        raise ValueError("Invalid committed decision")
                    self.decisions.record_entry(entry)
                    self.decision_digest.update(line)
                    self.decision_offset += len(line)
            if self.decision_digest.hexdigest() != digest:
                raise ValueError("Committed decisions changed")
            self.decision_key = key
        except (OSError, ValueError):
            self._reset()
            raise

    def _read_files(self, revision: int, *, completed: bool) -> None:
        frozen = self.directory / "artifact_inventory.json"
        key = file_stamp(frozen) if completed else None
        if key is not None:
            if key != self.inventory_key:
                self.files = {safe_path(row["path"]): row for row in json.loads(frozen.read_bytes())["files"]
                              if row["path"] != ".writer.lock"}
                self.inventory_key = key
            return
        if self.inventory_key is not None:
            self.files.clear()
            self.inventory_key = None
            self.journal_offset = self.file_revision = 0
        if revision == self.file_revision:
            return
        journal = self.directory / "journal.jsonl"
        if not journal.is_file():
            raise ValueError("Committed journal unavailable. Refresh after finalization.")
        with journal.open("rb") as handle:
            handle.seek(self.journal_offset)
            while self.file_revision < revision:
                line = handle.readline()
                if not line.endswith(b"\n"):
                    raise ValueError("Incomplete committed journal")
                record = json.loads(line)
                if record["journal_seq"] != self.file_revision + 1:
                    raise ValueError("Journal sequence gap")
                for target in record["targets"]:
                    if target["path"].startswith(self.prefix):
                        name = safe_path(target["path"][len(self.prefix):])
                        self.files[name] = {"path": name, "bytes": target["offset"] + target["length"],
                                            "sha256": target["sha256"]}
                self.journal_offset = handle.tell()
                self.file_revision += 1


class CloudReaders:
    def __init__(self, store: JobStore, capacity: int = 32):
        self.store, self.capacity = store, capacity
        self.indexes: OrderedDict[str, JobReadIndex] = OrderedDict()
        self.lock = Lock()

    def _index(self, job: dict[str, Any]) -> JobReadIndex:
        with self.lock:
            job_id = job["job_id"]
            index = self.indexes.get(job_id)
            if index is None or index.run_files.run_id != job["run_id"]:
                index = self.indexes[job_id] = JobReadIndex(self.store, job)
            self.indexes.move_to_end(job_id)
            if len(self.indexes) > self.capacity:
                self.indexes.popitem(last=False)
            return index

    def artifacts(self, job: dict[str, Any]) -> list[dict[str, Any]]:
        index = self._index(job)
        with index.lock:
            index.refresh(files=True)
            return [{"path": name, "bytes": row["bytes"]} for name, row in index.files.items()]

    def artifact(self, job: dict[str, Any], path: str) -> dict[str, Any]:
        index = self._index(job)
        with index.lock:
            index.refresh(files=True)
            return dict(index.files[safe_path(path)])

    def decisions(self, job: dict[str, Any], cursor: int) -> list[dict[str, Any]]:
        index = self._index(job)
        with index.lock:
            index.refresh(decisions=True)
            return index.decisions.ordered(limit=50, offset=cursor)

    def bundle(self, job: dict[str, Any], decision_id: str) -> dict[str, Any] | None:
        index = self._index(job)
        with index.lock:
            index.refresh(decisions=True, files=True)
            return index.decisions.get_bundle(decision_id, published=index.files)
