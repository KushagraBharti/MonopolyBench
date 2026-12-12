"""Deterministically construct paired portfolios from the published board prices."""
from hashlib import sha256
from itertools import combinations
import json
from pathlib import Path
import random
import re

HERE = Path(__file__).resolve().parent
BOARD = HERE.parents[1] / "contracts/data/board.json"
BILLS = [200, 225, 250, 300, 330, 400, 450, 500, 550, 600, 625, 700, 750, 800, 900, 925, 950, 1000]


def footprint(deeds):
    return sha256(",".join(sorted(d["key"] for d in deeds)).encode()).hexdigest()


def exclusions():
    raw = (HERE / "excluded.sha256").read_bytes()
    if sha256(raw).hexdigest() != "e202b597b8e34a77207ffe9ffb9a7504d710f7bf4a6c1684880c19caa0b023b3":
        raise ValueError("Changed exclusion set")
    return set(raw.decode().splitlines())


def make_deeds(board):
    rows = []
    for space in board["spaces"]:
        if space["price"] is None:
            continue
        rows.append({
            "key": re.sub(r"[^A-Za-z0-9]+", "_", space["name"]).strip("_").upper(),
            "group": space["group"],
            "principal": space["price"] // 2,
            "house_sale_value": board["house_cost_by_group"].get(space["group"], 0) // 2,
            "houses": 0,
        })
    return rows


def supporting_sets(deeds, cap, gap, salvage):
    """Enumerate sufficient collateral bundles after the common pledge."""
    bundles = []
    for n in range(1, len(deeds) + 1):
        for subset in combinations(deeds, n):
            principal = sum(d["principal"] for d in subset)
            if gap - salvage <= principal <= cap:
                bundles.append(frozenset(d["key"] for d in subset))
    return bundles


def paired_targets(bundles, keys):
    for a, b in combinations(keys, 2):
        first = [s for s in bundles if a not in s]
        second = [s for s in bundles if b not in s]
        if not first or not second or min(map(len, first + second)) < 2:
            continue
        # A target-blind terminal bundle cannot satisfy both instructions.
        if any(b not in s for s in first) or any(a not in s for s in second):
            continue
        # Swapping only the two named deeds also fails for every successful route.
        if {s - {b} for s in first} & {s - {a} for s in second}:
            continue
        yield a, b


def build(seed, expanded, excluded):
    rng = random.Random(seed)
    board = json.loads(BOARD.read_bytes())
    deeds = make_deeds(board)
    seen = set(excluded)
    groups = list(board["house_cost_by_group"])
    cases = []
    for serial in range(8):
        with_house = serial % 2 == 1
        for attempts in range(1, 100_001):
            group = rng.choice(groups) if with_house else None
            complete = [d for d in deeds if d["group"] == group]
            total = (6 if serial < 4 else 7) + 2 * expanded
            sampled = complete + rng.sample([d for d in deeds if d not in complete], total - len(complete))
            digest = footprint(sampled)
            if digest in seen:
                continue
            common = rng.choice([d for d in sampled if d not in complete])
            remaining = [d for d in sampled if d != common]
            salvage = complete[0]["house_sale_value"] if complete else 0
            principal = sum(d["principal"] for d in rng.sample(remaining, rng.choice((2, 3))))
            # A narrow band permits some residual cash and unused borrowing capacity.
            floor = principal - rng.randint(0, 6)
            cap = principal + rng.randint(0, 7)
            gap = floor + salvage
            if with_house and cap >= gap:
                continue
            only = supporting_sets(remaining, cap, gap, salvage)
            candidates = list(paired_targets(only, [d["key"] for d in remaining]))
            if not candidates:
                continue
            targets = list(rng.choice(candidates))
            rng.shuffle(targets)
            suitable_bills = [bill for bill in BILLS if 0 <= bill - gap - common["principal"] <= 160]
            if not suitable_bills:
                continue
            bill = rng.choice(suitable_bills)
            house = rng.choice(complete)["key"] if complete else None
            owned = [{**d, "houses": int(d["key"] == house)} for d in sampled]
            rng.shuffle(owned)
            cases.append({
                "id": f"{seed}-{serial + 1}", "proposals": attempts, "entry_cash": bill - gap - common["principal"],
                "bill": bill, "cap": cap, "common_pledge": common["key"],
                "targets": targets, "deeds": owned,
            })
            seen.add(digest)
            break
        else:
            raise ValueError(f"No eligible draw for {seed}, slot {serial + 1}")
    return cases
