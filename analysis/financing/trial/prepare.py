"""Prepare private materials offline. Only 'draw' issues a new seed."""
import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import platform
import secrets
import subprocess
import tempfile

import monopoly_engine

from ..portfolios import BOARD
from .design import CELLS, MAX_STEPS, PHASES, STRATA, display, draw, prior_holdings, schedule
from .exclusions import identities
from .game import Position
from .oracle import certify

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
PROTOCOL = "financing-target-contrast/v1"


def encode(obj):
    return json.dumps(obj, separators=(",", ":"), allow_nan=False).encode()


def digest(raw):
    return sha256(raw).hexdigest()


def checksum(path):
    h = sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def reviewed_pilot(folder, accepted, design_sha):
    """Bind the held-out draw to the reviewed pilot and its sealed analysis."""
    if not accepted:
        raise ValueError("Accept the reviewed pilot ledger digest first")
    stage = folder / "analysis"
    manifest = json.loads((stage / "manifest.json").read_bytes())
    summary = json.loads((stage / "summary.json").read_bytes())
    if (manifest["ledger_sha256"] != accepted or manifest["design_sha256"] != design_sha
            or summary["closure"] != "complete" or summary["phase"] != "pilot"
            or not summary["account"]["billing_complete"]
            or manifest["plan_sha256"] != checksum(folder / "collection/plan.json")
            or checksum(folder / "collection/ledger.sqlite") != accepted):
        raise ValueError("Incomplete or changed pilot evidence")
    names = {"summary.json", "attempts.jsonl.gz", "episodes.jsonl.gz", "references.jsonl.gz",
             "review.zip", "review_queue.json", "report.md"}
    if manifest["files"].keys() != names:
        raise ValueError("Incomplete pilot manifest")
    for name in names:
        if checksum(stage / name) != manifest["files"][name]:
            raise ValueError(f"Changed pilot evidence in {name}")


def publish(path, obj):
    """Never replace existing evidence, including on concurrent starts."""
    raw = encode(obj) + b"\n"
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
        try:
            tmp.write(raw)
            tmp.flush()
            os.fsync(tmp.fileno())
            tmp.close()
            os.link(tmp.name, path)
        finally:
            Path(tmp.name).unlink(missing_ok=True)
    if os.name == "posix":
        fd = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    return digest(raw)


def sources():
    engine = ROOT / "python/packages/engine/src/monopoly_engine"
    if Path(monopoly_engine.__file__).resolve().parent != engine:
        raise ValueError("Use the engine in this checkout")
    files = [BOARD, HERE / "prior.sha256", HERE / "protocol.md", ROOT / "python/uv.lock"]
    files.extend(HERE.glob("*.py"))
    files.extend(HERE.parent / name for name in ("check_engine.py", "study.py", "portfolios.py", "policies.py"))
    files.extend(engine.rglob("*.py"))
    files.extend((ROOT / "python/packages/arena/src/monopoly_arena").glob("financing*.py"))
    return {p.relative_to(ROOT).as_posix(): digest(p.read_bytes()) for p in sorted(files)}


def revision():
    try:
        return subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT,
                                       stderr=subprocess.DEVNULL, text=True).strip()
    except (FileNotFoundError, subprocess.CalledProcessError):
        return None


def checked_keys(cases, excluded):
    seen = set(excluded) | prior_holdings()
    for case in cases:
        keys = identities(case["deeds"], case["common_pledge"])
        if len(keys) != 2 or keys & seen:
            raise ValueError("Contaminated or repeated ownership or principal set")
        seen.update(keys)
    return seen


def design(record):
    seed, phase = record["seed"], record["phase"]
    cases = draw(seed, phase, record["excluded"])
    if len(cases) != PHASES[phase]:
        raise ValueError("Wrong number of portfolios")
    checked_keys(cases, record["excluded"])
    for index, case in enumerate(cases):
        certify(case, STRATA[index % len(STRATA)])
        # Changing targets cannot change legal moves. The respondent projection
        # still gets checked on every request in its actual display order.
        item = display(case, {"arm": "four", "order": "original"})
        Position(item, f"preflight-{index}").view()
    return {"schema": PROTOCOL, "record": record, "cases": cases, "schedule": schedule(cases, seed)}


def verify(folder):
    raw_record = (folder / "draw.json").read_bytes()
    record = json.loads(raw_record)
    if (encode(record) + b"\n" != raw_record or record["phase"] != folder.name
            or record["sources"] != sources() or record["python"] != platform.python_version()):
        raise ValueError("Frozen input, source or Python version differs")
    if record["phase"] == "confirm":
        pilot, parent = verify(folder.parent / "pilot")
        required = checked_keys(pilot["cases"], pilot["record"]["excluded"])
        if parent not in record["parents"] or not required <= set(record["excluded"]):
            raise ValueError("Missing pilot exclusion")
        reviewed_pilot(folder.parent / "pilot", record["accepted_pilot"], parent)
    expected = design(record)
    raw = (folder / "design.json").read_bytes()
    if raw != encode(expected) + b"\n":
        raise ValueError("Portfolio, schedule or provenance mismatch")
    return expected, digest(raw)


def private_root(root):
    root = root.resolve()
    if root.is_relative_to(ROOT) and not root.is_relative_to(ROOT / "output"):
        raise ValueError("Keep private data in the ignored output/ directory")
    return root


def carried_keys(path, expected):
    """Import only exclusions from a previously sealed design, without executing its code."""
    raw = path.read_bytes()
    if digest(raw) != expected:
        raise ValueError("Prior design differs from its independently recorded SHA-256")
    old = json.loads(raw)
    if old["schema"] != PROTOCOL or not old["cases"]:
        raise ValueError("Incompatible exclusion source")
    result = set(old["record"]["excluded"])
    for case in old["cases"]:
        if len(case["deeds"]) != 10:
            raise ValueError("Unexpected prior holdings")
        result.update(identities(case["deeds"], case["common_pledge"]))
    return result


def prepare(root, phase, exclude=(), carry=(), accepted=None):
    root = private_root(root)
    folder = root / phase
    excluded, parents = set(), []
    if phase == "confirm":
        exclude = [*exclude, root / "pilot"]
    elif accepted is not None:
        raise ValueError("Pilot draws do not accept a preceding confirmation")
    for path in exclude:
        previous, parent = verify(path)
        if phase == "confirm" and path == root / "pilot":
            reviewed_pilot(path, accepted, parent)
        excluded.update(checked_keys(previous["cases"], previous["record"]["excluded"]))
        parents.append(parent)
    for filename, expected in carry:
        excluded.update(carried_keys(Path(filename), expected))
        parents.append(expected)
    record = {"seed": secrets.token_hex(32), "phase": phase, "accepted_pilot": accepted, "excluded": sorted(excluded),
              "parents": sorted(set(parents)), "revision": revision(),
              "python": platform.python_version(), "sources": sources()}
    folder.mkdir(parents=True, exist_ok=False, mode=0o700)
    publish(folder / "draw.json", record)
    return publish(folder / "design.json", design(record))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    subs = parser.add_subparsers(dest="action", required=True)
    subs.add_parser("plan", help="Counts only, no draw, credentials, files or requests")
    create = subs.add_parser("draw", help="Create one private random draw and commit the seed")
    create.add_argument("root", type=Path)
    create.add_argument("--phase", required=True, choices=PHASES)
    create.add_argument("--accept-pilot", help="Confirmation requires a reviewed pilot ledger digest")
    create.add_argument("--exclude", type=Path, action="append", default=[], help="Earlier phase directory")
    create.add_argument("--carry", nargs=2, action="append", default=[], metavar=("DESIGN_JSON", "SHA256"),
                        help="Exclude a sealed design made with older code in the same format")
    check = subs.add_parser("verify")
    check.add_argument("folder", type=Path)
    args = parser.parse_args()
    if args.action == "plan":
        for phase, count in PHASES.items():
            print(f"{phase}  {count} portfolios, {count * CELLS} trajectories, "
                  f"at most {count * CELLS * MAX_STEPS} requests per route")
    elif args.action == "draw":
        print("Design SHA-256", prepare(args.root, args.phase, args.exclude, args.carry, args.accept_pilot))
    else:
        print("Verified design SHA-256", verify(args.folder)[1])


if __name__ == "__main__":
    main()
