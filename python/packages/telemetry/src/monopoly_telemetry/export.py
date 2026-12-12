import os
import shutil
import zipfile
from pathlib import Path
from typing import Any

from .inventory import verify_inventory, safe_path
from .writer_jsonl import fsync_directory


def package_zip(staging: Path, destination: Path) -> None:
    verify_inventory(staging)
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = destination.with_suffix(".partial")
    with zipfile.ZipFile(temporary, "w", compression=zipfile.ZIP_DEFLATED, allowZip64=True) as archive:
        for path in sorted(staging.rglob("*")):
            if path.is_file():
                archive.write(path, path.relative_to(staging).as_posix())
    with temporary.open("rb") as handle:
        os.fsync(handle.fileno())
    os.replace(temporary, destination)
    fsync_directory(destination.parent)


def unpack_verified(archive: Path, staging: Path) -> dict[str, Any]:
    """Preflight all member names before writing and return the verified inventory."""
    if staging.is_symlink() or (staging.exists() and any(staging.iterdir())):
        raise ValueError("Restore requires an empty staging directory")
    with zipfile.ZipFile(archive) as handle:
        members: dict[str, zipfile.ZipInfo] = {}
        for member in handle.infolist():
            name = safe_path(member.filename.removesuffix("/"))
            if name in members or (member.external_attr >> 16) & 0o170000 == 0o120000:
                raise ValueError("Duplicate path or symlink in archive")
            members[name] = member
        for name, member in members.items():
            target = staging / name
            if member.is_dir():
                target.mkdir(parents=True, exist_ok=True)
            else:
                target.parent.mkdir(parents=True, exist_ok=True)
                with handle.open(member) as source, target.open("xb") as dest:
                    shutil.copyfileobj(source, dest)
    return verify_inventory(staging)
