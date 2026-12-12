"""Prepare private materials offline. Only 'draw' issues a new seed."""
import argparse
from contextlib import contextmanager
from hashlib import sha256
import json
import os
from pathlib import Path
import platform
import re
import secrets
import subprocess
import tempfile

import monopoly_engine

from ..portfolios import BOARD, make_deeds
from .design import CELLS, MAX_STEPS, ORDERS, PHASES, REPEATS, STRATA, display, draw, prior_holdings, schedule
from .exclusions import identities
from .game import Position
from .oracle import certify

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
PROTOCOL = "financing-target-contrast/v3"
OLDER = {"financing-target-contrast/v1", "financing-target-contrast/v2"}
HASH = re.compile("[0-9a-f]{64}")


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
    """The independently recorded report digest commits to every reviewed file and the sealed ledger."""
    from . import ledger

    if not accepted:
        raise ValueError("Accept the reviewed pilot report digest first")
    stage = folder / "analysis"
    raw = (stage / "manifest.json").read_bytes()
    if digest(raw) != accepted:
        raise ValueError("Pilot report differs from the reviewed manifest")
    manifest = json.loads(raw)
    summary = json.loads((stage / "summary.json").read_bytes())
    if (manifest["design_sha256"] != design_sha
            or summary["closure"] != "complete" or summary["phase"] != "pilot"
            or not summary["account"]["billing_complete"]
            or manifest["plan_sha256"] != checksum(folder / "collection/plan.json")):
        raise ValueError("Incomplete or changed pilot evidence")
    path = folder / "collection/ledger.sqlite"
    with ledger.locked(path, manifest["plan_sha256"]) as db:
        if ledger.is_closed(db) != "complete" or checksum(path) != manifest["ledger_sha256"]:
            raise ValueError("Pilot ledger incomplete or changed")
    names = {"summary.json", "attempts.jsonl.gz", "episodes.jsonl.gz", "references.jsonl.gz",
             "review.zip", "review_queue.json", "report.md"}
    if manifest["files"].keys() != names:
        raise ValueError("Incomplete pilot manifest")
    for name in names:
        if checksum(stage / name) != manifest["files"][name]:
            raise ValueError(f"Changed pilot evidence in {name}")
    return manifest["ledger_sha256"]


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
    sync_directory(path.parent)
    return digest(raw)


def sync_directory(path):
    if os.name == "posix":
        fd = os.open(path, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


@contextmanager
def staged_directory(destination):
    """Publish a complete, nonempty directory. Concurrent publishers cannot replace it."""
    if os.path.lexists(destination):
        raise FileExistsError(destination)
    destination.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=f".{destination.name}-", dir=destination.parent) as tmp:
        stage = Path(tmp)
        yield stage
        if not any(stage.iterdir()):
            raise ValueError("Empty publication")
        sync_directory(stage)
        if os.path.lexists(destination):
            raise FileExistsError(destination)
        stage.rename(destination)
        sync_directory(destination.parent)


def sources():
    engine = ROOT / "python/packages/engine/src/monopoly_engine"
    if Path(monopoly_engine.__file__).resolve().parent != engine:
        raise ValueError("Use the engine in this checkout")
    files = [BOARD, HERE / "prior.sha256", HERE / "protocol.md", HERE / "support.md", ROOT / "python/uv.lock"]
    files.extend(HERE.glob("*.py"))
    files.extend(HERE.parent / name for name in ("check_engine.py", "study.py", "portfolios.py", "policies.py"))
    files.extend(engine.rglob("*.py"))
    files.extend((ROOT / "python/packages/arena/src/monopoly_arena").rglob("*.py"))
    files.extend((ROOT / "python/packages/telemetry/src/monopoly_telemetry").rglob("*.py"))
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


def allocation_bytes(phase):
    return (PHASES[phase] * len(ORDERS) * len(REPEATS) + 7) // 8


def design(record, cases):
    if len(cases) != PHASES[record["phase"]]:
        raise ValueError("Wrong number of portfolios")
    checked_keys(cases, record["excluded"])
    for index, case in enumerate(cases):
        certify(case, STRATA[index % len(STRATA)])
        # Changing targets cannot change legal moves. The respondent projection
        # still gets checked on every request in its actual display order.
        item = display(case, {"arm": "four", "order": "original"})
        Position(item, f"preflight-{index}").view()
    return {"schema": PROTOCOL, "record": record, "cases": cases,
            "schedule": schedule(cases, record["seed"], record["allocation"])}


def private_root(root):
    root = root.resolve()
    if root.is_relative_to(ROOT) and not root.is_relative_to(ROOT / "output"):
        raise ValueError("Keep private data in the ignored output/ directory")
    return root


def parent_record(path, expected):
    """Use data only. Never execute a previous revision to decide what to withhold."""
    raw = path.read_bytes()
    if digest(raw) != expected:
        raise ValueError("Prior design differs from its independently recorded SHA-256")
    old = json.loads(raw)
    failed = "failure" in old
    phase = old["record"]["phase"]
    if (old["schema"] not in OLDER | {PROTOCOL} or phase not in PHASES or encode(old) + b"\n" != raw
            or not isinstance(old["cases"], list) or (not failed and not old["cases"])
            or (failed and not old["failure"])):
        raise ValueError("Incompatible exclusion source")
    return old


def withheld(old):
    """An older draw need not satisfy today's design, but its board values must be real."""
    board = {d["key"]: d["principal"] for d in make_deeds(json.loads(BOARD.read_bytes()))}
    previous = old["record"]["excluded"]
    if not isinstance(previous, list) or not all(HASH.fullmatch(x) for x in previous):
        raise ValueError("Invalid prior exclusions")
    result = set(previous)
    for case in old["cases"]:
        deeds = case["deeds"]
        keys = {d["key"] for d in deeds}
        if (len(keys) != 10 or len(deeds) != 10 or case["common_pledge"] not in keys
                or any(d["key"] not in board or d["principal"] != board[d["key"]] for d in deeds)):
            raise ValueError("Unexpected prior holdings")
        result.update(identities(deeds, case["common_pledge"]))
    return result


def pilot_parent(root, accepted):
    path = root / "pilot"
    pilot, identity = verify(path)
    reviewed_pilot(path, accepted, identity)
    return pilot, identity


def frozen_record(folder, expected=None):
    raw = (folder / "draw.json").read_bytes()
    if expected is not None and digest(raw) != expected:
        raise ValueError("Draw differs from original commitment")
    record = json.loads(raw)
    if (encode(record) + b"\n" != raw or record["phase"] != folder.name or record["schema"] != PROTOCOL
            or not HASH.fullmatch(record["seed"]) or record["phase"] not in PHASES
            or not re.fullmatch("[0-9a-f]{%d}" % (2 * allocation_bytes(folder.name)), record["allocation"])
            or record["sources"] != sources() or record["python"] != platform.python_version()):
        raise ValueError("Frozen input, source or Python version differs")
    parents = record["parents"]
    if parents != sorted(set(parents)) or not all(HASH.fullmatch(x) for x in parents):
        raise ValueError("Invalid exclusion parents")
    excluded = set()
    previous = set(parents)
    if folder.name == "confirm":
        pilot, identity = pilot_parent(folder.parent, record["accepted_pilot"])
        if identity not in previous:
            raise ValueError("Missing pilot exclusion")
        previous.remove(identity)
        excluded.update(withheld(pilot))
    elif record["accepted_pilot"] is not None:
        raise ValueError("Invalid pilot ancestry")
    for identity in sorted(previous):
        excluded.update(withheld(parent_record(folder / "parents" / f"{identity}.json", identity)))
    if record["excluded"] != sorted(excluded):
        raise ValueError("Exclusions do not match the original designs")
    return record


def verify(folder):
    if (folder / "failed.json").exists():
        raise ValueError("A failed draw cannot authorize collection")
    raw = (folder / "design.json").read_bytes()
    record = frozen_record(folder)
    cases = list(draw(record["seed"], record["phase"], record["excluded"]))
    expected = design(record, cases)
    if raw != encode(expected) + b"\n":
        raise ValueError("Portfolio, schedule or provenance mismatch")
    return expected, digest(raw)


def complete(folder, record):
    cases = []
    try:
        cases.extend(draw(record["seed"], record["phase"], record["excluded"]))
        result = design(record, cases)
    except ValueError as exc:
        # Keep every accepted case even if a later slot exhausts the rejection budget.
        identity = publish(folder / "failed.json", {"schema": PROTOCOL, "record": record, "cases": cases,
                                                     "failure": str(exc)})
        raise ValueError(f"Draw failed. Retain failed.json SHA-256 {identity}: {exc}") from exc
    return publish(folder / "design.json", result)


def recover(folder, expected):
    """Only an interrupted preparation may continue. A witnessed failure stays terminal."""
    folder = private_root(folder)
    if not expected or not HASH.fullmatch(expected):
        raise ValueError("Supply the original draw commitment")
    if any((folder / p).exists() for p in ("failed.json", "design.json", "collection", "analysis")):
        raise ValueError("Refusing to replace a completed, failed or administered design")
    return complete(folder, frozen_record(folder, expected))


def prepare(root, phase, exclude=(), carry=(), accepted=None, *, on_commit=None):
    root = private_root(root)
    folder = root / phase
    if phase not in PHASES or (phase == "pilot" and accepted is not None):
        raise ValueError("Invalid phase or pilot ancestry")
    copies = {}
    for path in exclude:
        previous, identity = verify(path)
        copies[identity] = previous
    for filename, identity in carry:
        copies[identity] = parent_record(Path(filename), identity)
    parents = set(copies)
    excluded = set()
    if phase == "confirm":
        pilot, identity = pilot_parent(root, accepted)
        copies.pop(identity, None)
        parents.add(identity)
        excluded.update(withheld(pilot))
    for previous in copies.values():
        excluded.update(withheld(previous))
    with staged_directory(folder) as stage:
        if copies:
            (stage / "parents").mkdir(mode=0o700)
            for identity, old in copies.items():
                if publish(stage / "parents" / f"{identity}.json", old) != identity:
                    raise ValueError("Retained parent changed")
        record = {"schema": PROTOCOL, "seed": secrets.token_hex(32), "phase": phase, "accepted_pilot": accepted,
                  "allocation": secrets.token_hex(allocation_bytes(phase)),
                  "excluded": sorted(excluded), "parents": sorted(parents), "revision": revision(),
                  "python": platform.python_version(), "sources": sources()}
        identity = publish(stage / "draw.json", record)
    if on_commit:
        on_commit(identity)
    return complete(folder, record)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    subs = parser.add_subparsers(dest="action", required=True)
    subs.add_parser("plan", help="Counts only, no draw, credentials, files or requests")
    create = subs.add_parser("draw", help="Create one private random draw and commit the seed")
    create.add_argument("root", type=Path)
    create.add_argument("--phase", required=True, choices=PHASES)
    create.add_argument("--accept-pilot", help="Confirmation requires the reviewed pilot report manifest SHA-256")
    create.add_argument("--exclude", type=Path, action="append", default=[], help="Earlier phase directory")
    create.add_argument("--carry", nargs=2, action="append", default=[], metavar=("DESIGN_OR_FAILURE_JSON", "SHA256"),
                        help="Exclude a sealed design made with older code in the same format")
    resume = subs.add_parser("recover", help="Finish an interrupted preparation with its original seed only")
    resume.add_argument("folder", type=Path)
    resume.add_argument("--draw-sha256", required=True)
    check = subs.add_parser("verify")
    check.add_argument("folder", type=Path)
    args = parser.parse_args()
    if args.action == "plan":
        for phase, count in PHASES.items():
            print(f"{phase}  {count} portfolios, {count * CELLS} trajectories, "
                  f"at most {count * CELLS * MAX_STEPS} requests per route")
    elif args.action == "draw":
        identity = prepare(args.root, args.phase, args.exclude, args.carry, args.accept_pilot,
                           on_commit=lambda sha: print("Draw SHA-256", sha, flush=True))
        print("Design SHA-256", identity)
    elif args.action == "recover":
        print("Design SHA-256", recover(args.folder, args.draw_sha256))
    else:
        print("Verified design SHA-256", verify(args.folder)[1])


if __name__ == "__main__":
    main()
