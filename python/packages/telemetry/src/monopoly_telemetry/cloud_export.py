"""Download immutable packages without changing any existing local game."""
import argparse
import json
import os
from pathlib import Path
import shutil
import tempfile
from urllib.request import Request, urlopen
from urllib.parse import urlparse
import zipfile
import zlib

from .export import unpack_verified
from .inventory import verify_inventory, safe_path


def _download(url: str, headers: dict[str, str], partial: Path, size: int, offset: int) -> bool:
    """Return whether any local bytes were reused. Keep a short read for the next invocation."""
    if offset == size:
        return True
    if offset:
        headers = {**headers, "Range": f"bytes={offset}-"}
    with urlopen(Request(url, headers=headers), timeout=60) as response:
        if response.status == 200:
            offset = 0  # A server may ignore Range and return a fresh full body.
        elif response.status != 206 or response.headers.get("Content-Range") != f"bytes {offset}-{size - 1}/{size}":
            raise ValueError("Export byte range differs from the requested remainder")
        with partial.open("ab" if offset else "wb") as handle:
            shutil.copyfileobj(response, handle)
    received = partial.stat().st_size
    if received != size:
        raise ValueError(f"Incomplete export ({received} of {size} bytes). Run again to resume.")
    return bool(offset)


def _restore(url: str, headers: dict[str, str], partial: Path, target: Path, size: int, digest: str) -> None:
    if partial.is_symlink():
        raise ValueError("Cannot resume an export through a symlink")
    if type(size) is not int or size <= 0:
        raise ValueError("Invalid export size")
    offset = partial.stat().st_size if partial.exists() else 0
    if offset > size:
        offset = 0
    while True:
        resumed = _download(url, headers, partial, size, offset)
        with tempfile.TemporaryDirectory(dir=partial.parent) as temporary:
            staging = Path(temporary) / "game"
            staging.mkdir()
            try:
                manifest = unpack_verified(partial, staging)
                if manifest["tree_sha256"] != digest:
                    raise ValueError("Downloaded manifest differs from server inventory")
            except (zipfile.BadZipFile, zlib.error, EOFError, FileNotFoundError, ValueError):
                partial.unlink(missing_ok=True)
                if not resumed:
                    raise
                offset = 0  # Retry once without the suspect prefix.
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            os.rename(staging, target)
        partial.unlink()
        return


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--url", required=True)
    parser.add_argument("--token", default=os.getenv("MB_EXPORT_TOKEN"))
    parser.add_argument("--dest", type=Path, required=True)
    parser.add_argument("--campaign")
    parser.add_argument("--include-smoke", action="store_true")
    args = parser.parse_args()
    if urlparse(args.url).scheme != "https" and urlparse(args.url).hostname not in {"localhost", "127.0.0.1"}:
        parser.error("Use HTTPS for export credentials")
    if not args.token:
        parser.error("Provide MB_EXPORT_TOKEN or --token")
    headers = {"Authorization": f"Bearer {args.token}"}
    with urlopen(Request(args.url.rstrip("/")+"/api/exports", headers=headers), timeout=60) as response:
        exports = json.load(response)
    args.dest.mkdir(parents=True, exist_ok=True)
    for entry in exports:
        if args.campaign and entry.get("campaign_id") != args.campaign:
            continue
        if entry.get("job_kind") == "smoke" and not args.include_smoke:
            continue
        safe_path(entry["scope_id"])
        export_id = safe_path(entry["export_id"])
        if "/" in export_id:
            raise ValueError("Expected a single export ID")
        name = entry["scope_id"] + (f"-r{entry['revision']}" if entry["scope"] == "campaign" else "")
        if entry["scope"] == "job" and entry.get("run_id"):
            run_id = safe_path(entry["run_id"])
            if entry.get("campaign_id"):
                name = safe_path(entry["campaign_id"]) + f"/{entry['cell_index']}-{run_id}"
            else:
                name = ("single/" if entry.get("job_kind") == "single" else "smoke/") + run_id
        target = args.dest / safe_path(name)
        if not target.resolve().is_relative_to(args.dest.resolve()):
            raise ValueError(f"Export destination escapes local directory: {target}")
        if target.exists():
            if verify_inventory(target)["tree_sha256"] != entry["manifest_sha256"]:
                raise ValueError(f"Existing local package differs: {target}")
            continue
        partial = args.dest / f".{export_id}.zip.partial"
        url = args.url.rstrip("/") + f"/api/exports/{export_id}/download"
        _restore(url, headers, partial, target, entry["bytes"], entry["manifest_sha256"])
        print(target)


if __name__ == "__main__":
    main()
