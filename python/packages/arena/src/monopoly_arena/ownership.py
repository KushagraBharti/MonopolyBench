"""Nonblocking, process-scoped ownership of local and cloud artifacts."""
from contextlib import contextmanager
from hashlib import sha256
from pathlib import Path
from typing import Iterator

from monopoly_telemetry.locking import writer_lock as writer_lock


@contextmanager
def claim_output(directory: Path, *, new_run: bool = False) -> Iterator[None]:
    """Reserve a name before creating or inspecting its evidence, even on case-insensitive volumes."""
    if directory.is_symlink():
        raise ValueError(f"Cannot write through an artifact link: {directory.name}")
    key = sha256(directory.name.casefold().encode()).hexdigest()
    try:
        handle = writer_lock(directory.parent / f".{key}.lock")
    except BlockingIOError as exc:
        raise ValueError(f"{directory.name} already has an active writer.") from exc
    with handle:
        if new_run and directory.exists() and any(directory.iterdir()):
            raise ValueError("Run already exists. Use recovery or a distinct run id.")
        yield
