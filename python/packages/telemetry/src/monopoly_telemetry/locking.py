"""Cross-process file ownership shared by publishers and local writers."""
from pathlib import Path
import sys
from typing import BinaryIO


def writer_lock(path: Path, *, blocking: bool = False) -> BinaryIO:
    """Hold the lock until close, including process exit. Never unlink a lock in use."""
    path.parent.mkdir(parents=True, exist_ok=True)
    handle = path.open("a+b")
    try:
        if sys.platform == "win32":
            import msvcrt

            handle.seek(0)
            try:
                msvcrt.locking(handle.fileno(), msvcrt.LK_LOCK if blocking else msvcrt.LK_NBLCK, 1)
            except PermissionError as exc:
                raise BlockingIOError("Writer lock is busy") from exc
        else:
            import fcntl

            fcntl.flock(handle, fcntl.LOCK_EX if blocking else fcntl.LOCK_EX | fcntl.LOCK_NB)
        return handle
    except BaseException:
        handle.close()
        raise
