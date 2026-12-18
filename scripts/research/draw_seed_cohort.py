"""Offline cohort receipt. A local digest cannot attest to the first draw or to blinding."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
from hashlib import sha256
import json
from pathlib import Path
import secrets
import subprocess
from typing import Any, Iterable

ROOT = Path(__file__).resolve().parents[2]
REGISTRY = "contracts/research/monopoly_long_v1_seed_registry.json"
SERVER_HISTORY = "contracts/research/seed_exclusions.json"
SOURCES = (
    REGISTRY,
    SERVER_HISTORY,
    "analysis/research_protocol/pilot/seed_draw.json",
    "campaigns/records/*/seed_draw.json",
    ":(glob)campaigns/*.json",
    ":(glob)**/run_config.json",
)
DOMAIN = b"MonopolyBench/outcome-blind-seed-draw/v1\0"
MAX_SEED = 2**32 - 1


def checked(values: Iterable[int]) -> set[int]:
    seen: set[int] = set()
    for seed in values:
        if type(seed) is not int or not 1 <= seed <= MAX_SEED or seed in seen:
            raise ValueError(f"Invalid or duplicate seed {seed!r} within one list")
        seen.add(seed)
    return seen


def prefix(name: str, entropy: str) -> bytes:
    raw = bytes.fromhex(entropy)
    if not name or name.strip() != name or "\0" in name or len(raw) < 16:
        raise ValueError("Use a nonempty cohort name and at least 128 bits of entropy")
    return DOMAIN + name.encode() + b"\0" + raw


def record_seeds(record: dict[str, Any]) -> list[int]:
    """Check the published counters and digest fields, including the three legacy receipts."""
    rows = record["seeds"]
    issued = [row["seed"] for row in rows]
    previous = checked(record.get("excluded_seeds", []))
    if not rows or type(record["count"]) is not int or len(rows) != record["count"] or previous & checked(issued):
        raise ValueError("Missing or previously exposed seed in receipt")
    material = prefix(record["cohort_id"], record["entropy_hex"])
    if "entropy_sha256" in record and sha256(bytes.fromhex(record["entropy_hex"])).hexdigest() != record["entropy_sha256"]:
        raise ValueError("Receipt entropy changed")
    last = -1
    previous.add(0)
    for row in rows:
        counter = row["draw_counter"]
        if type(counter) is not int or not last < counter < 2**64:
            raise ValueError("Invalid counter order")
        for skipped in range(last + 1, counter):
            rejected = sha256(material + skipped.to_bytes(8, "big")).digest()
            if int.from_bytes(rejected[:4], "big") not in previous:
                raise ValueError("Receipt skipped an eligible counter")
        digest = sha256(material + counter.to_bytes(8, "big")).digest()
        if digest.hex() != row["draw_digest_sha256"] or int.from_bytes(digest[:4], "big") != row["seed"]:
            raise ValueError("Receipt counter, digest and seed disagree")
        previous.add(row["seed"])
        last = counter
    return issued


def history(priors: list[Path]) -> tuple[set[str], dict[str, Any]]:
    """Use the tracked input inventory and bind the exact bytes consulted, even on a dirty checkout."""
    git = ["git", "-C", str(ROOT)]
    files = subprocess.check_output([*git, "ls-files", "-z", "--", *SOURCES]).decode().rstrip("\0").split("\0")
    hashes: dict[str, str] = {}

    def read(name: str) -> dict[str, Any]:
        data = (ROOT / name).read_bytes()
        hashes[name] = sha256(data).hexdigest()
        obj = json.loads(data)
        if not isinstance(obj, dict):
            raise ValueError(f"Expected an object in {name}")
        return obj

    registry = read(REGISTRY)
    cohorts = registry["cohorts"]
    if registry["registry_version"] != "long_horizon_seed_registry_v1" or not cohorts:
        raise ValueError("Missing or unknown seed registry")
    excluded: set[int] = set()
    registered = {}
    for key, cohort in cohorts.items():
        seeds = [row["seed"] for row in cohort["seeds"]]
        if not key or key != cohort["cohort_id"] or not seeds:
            raise ValueError(f"Incomplete registry cohort {key!r}")
        registered[key] = seeds
        excluded.update(checked(seeds))  # Publication deliberately reuses other cohorts.
    names = set(registered)
    n_registered = len(excluded)
    receipts = 0
    for name in files:
        if name == REGISTRY:
            continue
        obj = read(name)
        if name == SERVER_HISTORY:
            if obj["schema_version"] != "v1" or not obj["groups"]:
                raise ValueError("Invalid server exclusion list")
            for group in obj["groups"].values():
                excluded.update(checked(group))
        elif name.endswith("/run_config.json"):
            excluded.update(checked([obj["seed"]]))
        elif name.endswith("/seed_draw.json"):
            if record_seeds(obj) != registered[obj["cohort_id"]]:
                raise ValueError(f"Published draw disagrees with registry in {name}")
            excluded.update(obj.get("excluded_seeds", []))
            receipts += 1
        else:
            names.add(obj["seed_cohort"])
            excluded.update(checked(obj.get("seeds", [])))
    if REGISTRY not in files or receipts < 3 or not any(f.endswith("/run_config.json") for f in files):
        raise ValueError("Incomplete tracked seed history")
    prior_hashes = []
    for path in priors:
        data = (ROOT / path).read_bytes()
        prior = json.loads(data)
        excluded.update(record_seeds(prior))
        excluded.update(prior.get("excluded_seeds", []))
        names.add(prior["cohort_id"])
        prior_hashes.append(sha256(data).hexdigest())
    return names, {
        "source_commit": subprocess.check_output([*git, "rev-parse", "HEAD"], text=True).strip(),
        "script_sha256": sha256(Path(__file__).read_bytes()).hexdigest(),
        "source_sha256": hashes,
        "prior_receipt_sha256": prior_hashes,
        "excluded_registered_seed_count": n_registered,
        "excluded_seeds": sorted(excluded),
        "published_draws_checked": receipts,
    }


def draw(name: str, count: int, entropy: str, exclusions: Iterable[int]) -> list[dict[str, Any]]:
    material = prefix(name, entropy)
    seen = set(exclusions)
    seen.add(0)
    rows: list[dict[str, Any]] = []
    counter = 0
    while len(rows) < count:
        digest = sha256(material + counter.to_bytes(8, "big")).digest()
        seed = int.from_bytes(digest[:4], "big")
        if seed not in seen:
            seen.add(seed)
            rows.append({
                "seed": seed,
                "label": f"{name}-{len(rows) + 1}",
                "rationale": "First eligible counter in this receipt's SHA-256 sequence.",
                "draw_counter": counter,
                "draw_digest_sha256": digest.hex(),
            })
        counter += 1
    return rows


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--audit", action="store_true", help="Inspect existing records only, without drawing")
    parser.add_argument("--prior", type=Path, action="append", default=[], help="Also exclude a previous receipt")
    parser.add_argument("--cohort-id")
    parser.add_argument("--count", type=int)
    parser.add_argument("--entropy-hex")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    names, evidence = history(args.prior)
    excluded = evidence["excluded_seeds"]
    if args.audit:
        if any(v is not None for v in (args.cohort_id, args.count, args.entropy_hex, args.output)):
            parser.error("--audit takes only --prior")
        print(json.dumps({"files": len(evidence["source_sha256"]), "receipts": evidence["published_draws_checked"],
                          "registered": evidence["excluded_registered_seed_count"], "excluded": len(excluded)}))
        return
    if not args.cohort_id or args.cohort_id in names or not args.output:
        parser.error("Supply a fresh --cohort-id and --output")
    if args.count is None or not 1 <= args.count <= MAX_SEED - len(excluded):
        parser.error("Choose a positive --count within the remaining uint32 population")
    entropy = args.entropy_hex if args.entropy_hex is not None else secrets.token_hex(32)
    prefix(args.cohort_id, entropy)
    output = ROOT / args.output
    output.parent.mkdir(parents=True, exist_ok=True)
    with output.open("x", encoding="utf-8", newline="\n") as f:
        receipt = {
            **evidence,
            "schema_version": "v2",
            "seed_draw_version": "outcome_blind_seed_draw_v1",
            "algorithm": "First four SHA-256 bytes as uint32 big-endian. Input is the v1 domain with NUL, "
                         "UTF-8 cohort ID, NUL, entropy bytes and zero-based uint64 big-endian counter. "
                         "Reject zero, duplicates and excluded_seeds.",
            "cohort_id": args.cohort_id,
            "count": args.count,
            "entropy_hex": entropy,
            "entropy_sha256": sha256(bytes.fromhex(entropy)).hexdigest(),
            "entropy_source": "supplied" if args.entropy_hex is not None else "os",
            "drawn_at_utc": datetime.now(timezone.utc).isoformat(),
            "registration": "Offline receipt only. First draw, blinding and external registration unverified.",
            "seeds": draw(args.cohort_id, args.count, entropy, excluded),
        }
        seeds = record_seeds(receipt)
        json.dump(receipt, f, indent=2, sort_keys=True)
        f.write("\n")
    print(json.dumps({"output": str(output), "cohort_id": args.cohort_id, "seeds": seeds}))


if __name__ == "__main__":
    main()
