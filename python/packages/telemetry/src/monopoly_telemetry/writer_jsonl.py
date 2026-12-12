from __future__ import annotations

import json
import math
import os
import tempfile
from collections.abc import Callable, Iterable, Iterator
from pathlib import Path
from typing import Any


def _finite_float(raw: str) -> float:
    value = float(raw)
    if not math.isfinite(value):
        raise ValueError("Non-finite artifact value")
    return value


_decoder = json.JSONDecoder(parse_float=_finite_float, parse_constant=_finite_float)


def decode_json(data: bytes | str) -> Any:
    """Read UTF-8 evidence, rejecting nonstandard constants and numeric overflow."""
    return _decoder.decode(data.decode("utf-8") if isinstance(data, bytes) else data)


def encode_json(value: Any, *, sort_keys: bool = False) -> str:
    return json.dumps(value, separators=(",", ":"), sort_keys=sort_keys, allow_nan=False)


def append_jsonl(path: Path, record: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(encode_json(record))
        handle.write("\n")
        handle.flush()
        os.fsync(handle.fileno())
    fsync_directory(path.parent)


def fsync_directory(path: Path) -> None:
    if os.name != "nt":
        fd = os.open(path, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def atomic_write(path: Path, data: bytes) -> None:
    _atomic_write_chunks(path, (data,))


def write_jsonl(path: Path, rows: Iterable[dict[str, Any]], *, sort_keys: bool = False) -> None:
    """Replace a derived report as a unit. Use append_jsonl for live journals."""
    _atomic_write_chunks(path, (
        (encode_json(row, sort_keys=sort_keys) + "\n").encode()
        for row in rows
    ))


def _atomic_write_chunks(path: Path, chunks: Iterable[bytes]) -> None:
    missing = []
    parent = path.parent
    while not parent.exists():
        missing.append(parent)
        parent = parent.parent
    path.parent.mkdir(parents=True, exist_ok=True)
    for directory in reversed(missing):
        fsync_directory(directory.parent)
    fd, name = tempfile.mkstemp(prefix=".write-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.writelines(chunks)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(name, path)
        fsync_directory(path.parent)
    finally:
        if os.path.exists(name):
            os.unlink(name)


def read_jsonl_strict(path: Path, *, allow_partial_tail: bool = False) -> list[dict[str, Any]]:
    return list(iter_jsonl_strict(path, allow_partial_tail=allow_partial_tail))


def iter_jsonl_strict(
    path: Path, *, allow_partial_tail: bool = False, observe_bytes: Callable[[bytes], None] | None = None
) -> Iterator[dict[str, Any]]:
    """Parse every complete row strictly. Readers that can race an in-progress append
    may ignore an unterminated final fragment; recovery must not."""
    if not path.exists():
        return
    with path.open("rb") as handle:
        for index, line in enumerate(handle, 1):
            if not line.endswith(b"\n"):
                if allow_partial_tail:
                    break
                raise ValueError(f"{path}: incomplete trailing record ({len(line)} bytes)")
            try:
                row = decode_json(line)
            except (ValueError, RecursionError) as exc:
                raise ValueError(f"{path}:{index}: malformed JSON") from exc
            if not isinstance(row, dict):
                raise ValueError(f"{path}:{index}: expected object")
            if observe_bytes is not None:
                observe_bytes(line)
            yield row


def read_jsonl_lenient(path: Path) -> list[dict[str, Any]]:
    """Keep parseable records from historical or unfinished analysis inputs."""
    if not path.exists():
        return []
    rows = []
    # Decode each line independently so a torn character at EOF cannot
    # discard the entire buffered prefix of a failed run.
    with path.open("rb") as handle:
        for line in handle:
            try:
                row = decode_json(line)
            except (ValueError, RecursionError):
                continue
            if isinstance(row, dict):
                rows.append(row)
    return rows


def atomic_write_text(path: Path, text: str, *, encoding: str = "utf-8") -> None:
    """Replace a complete file only after its new bytes are durable."""
    atomic_write(path, text.encode(encoding))
