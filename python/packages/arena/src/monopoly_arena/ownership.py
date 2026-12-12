"""Nonblocking, process-scoped ownership of local and cloud artifacts."""
from contextlib import contextmanager
from hashlib import sha256
from pathlib import Path
import sys
from typing import BinaryIO, Iterator


def writer_lock(path: Path) -> BinaryIO:
    """Hold the lock until close, including process exit. Never unlink a lock in use."""
    path.parent.mkdir(parents=True, exist_ok=True)
    handle = path.open("a+b")
    try:
        if sys.platform == "win32":
            import msvcrt

            handle.seek(0)
            try:
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            except PermissionError as exc:
                raise BlockingIOError("Writer lock is busy") from exc
        else:
            import fcntl

            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return handle
    except BaseException:
        handle.close()
        raise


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
