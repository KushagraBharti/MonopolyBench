"""A matched change to the protected deed, with amounts and menu held constant."""
from collections import defaultdict
from hashlib import sha256
from itertools import combinations, product
import json
from math import gcd
from pathlib import Path
from random import Random

from ..portfolios import BILLS, BOARD, make_deeds
from .exclusions import identities

PHASES = {"pilot": 4, "confirm": 128}
ARMS = ("four", "alternate", "either", "blocked")
ORDERS = ("original", "reversed")
REPEATS = (1, 2)
STRATA = tuple(product((3, 5), (False, True)))
CELLS = len(ARMS) * len(ORDERS) * len(REPEATS)
MAX_STEPS = 9  # After a sale any eight mortgages suffice. See protocol.md.


def prior_holdings():
    raw = Path(__file__).with_name("prior.sha256").read_bytes()
    if sha256(raw).hexdigest() != "7d12713393137ae9051b2dcc9129756d959c2776bf37c7727b2bb95666ce9149":
        raise ValueError("Changed historical exclusion list")
    return set(raw.decode().splitlines())


def exchanges(prices):
    """Equal principal for a pair and a triple. Cross-side ties permit extra solutions."""
    pairs = defaultdict(list)
    for a, b in combinations(prices, 2):
        pairs[prices[a] + prices[b]].append((a, b))
    for triple in combinations(prices, 3):
        values = [prices[k] for k in triple]
        for pair in pairs[sum(values)]:
            if all(prices[k] not in values for k in pair):
                yield pair, triple


def extend(rng, prices, pair, triple, n_shared, group):
    """Keep exactly two witnesses as shared and unused deeds enter the portfolio."""
    keys = list(pair + triple)
    missing = [k for k in group if k not in keys]
    reserved = dict(zip(rng.sample(range(4), len(missing)), missing))
    goal = sum(prices[k] for k in pair)
    reachable = {0}
    for key in keys:
        reachable |= {s + prices[key] for s in reachable}
    for i in range(4):
        # A required deed is safe if omitting it cannot reach the new total.
        # An unused one is safe if taking it cannot reach the existing total.
        shared = i < n_shared
        candidates = [reserved[i]] if i in reserved else (k for k in prices if k not in group and k not in keys)
        options = [k for k in candidates
                   if (goal + prices[k] if shared else goal - prices[k]) not in reachable]
        if not options:
            return None
        key = rng.choice(options)
        keys.append(key)
        reachable |= {s + prices[key] for s in reachable}
        if shared:
            goal += prices[key]
    return keys, goal


def unpruned(values, total):
    # If a single value is unaffordable or forced by the sum of the rest,
    # eliminating it makes a take-or-omit-three search complete again.
    if not max(values) <= total <= sum(values) - max(values):
        return False
    for i, v in enumerate(values):
        divisor = gcd(*values[:i], *values[i+1:])
        if total % divisor or (total - v) % divisor:
            return False
    return True


def propose(rng, deeds, prices, pairs, groups, alternate, house):
    pair, triple = rng.choice(pairs)
    a, b = rng.choice(pair), rng.choice(triple)
    group = ()
    if house:
        eligible = [g for g in groups if a not in g and b not in g
                    and len(set(g).intersection(pair)) == len(set(g).intersection(triple))]
        if not eligible:
            return None
        group = rng.choice(eligible)
    n_shared = 1 if alternate == 3 else 2
    result = extend(rng, prices, pair, triple, n_shared, group)
    if result is None:
        return None
    pool, total = result
    # Protecting a member of the pair forces the triple, and vice versa.
    targets = {"four": a if alternate == 3 else b, "alternate": b if alternate == 3 else a,
               "either": rng.choice(pool[5 + n_shared:]), "blocked": rng.choice(pool[5:5 + n_shared])}
    if not all(unpruned([prices[k] for k in pool if k != t], total) for t in targets.values()):
        return None
    developed = rng.choice(group) if house else None
    prior = rng.choice([k for k in prices if k not in pool])
    owned = [*pool, prior]
    rng.shuffle(owned)
    sale = deeds[developed]["house_sale_value"] if house else 0
    required = prices[prior] + sale + total - rng.randint(1, 4)
    bills = [bill for bill in BILLS if 0 <= bill - required <= 160]
    if not bills:
        return None
    bill = rng.choice(bills)
    return {"bill": bill, "entry_cash": bill - required, "common_pledge": prior,
            "cap": total + rng.randrange(5), "targets": targets,
            "deeds": [dict(deeds[k], houses=int(k == developed)) for k in owned]}


def draw(seed, phase, excluded):
    board = json.loads(BOARD.read_bytes())
    deeds = {d["key"]: d for d in make_deeds(board)}
    prices = {k: d["principal"] for k, d in deeds.items()}
    groups = [[k for k, d in deeds.items() if d["group"] == g] for g in board["house_cost_by_group"]]
    pairs = list(exchanges(prices))
    seen = prior_holdings() | set(excluded)
    rng = Random(seed)
    for index in range(PHASES[phase]):
        stratum = STRATA[index % len(STRATA)]
        for attempt in range(1, 100_001):
            case = propose(rng, deeds, prices, pairs, groups, *stratum)
            if case is None:
                continue
            keys = identities(case["deeds"], case["common_pledge"])
            if seen & keys:
                continue
            seen.update(keys)
            yield dict(case, proposals=attempt)
            break
        else:
            raise ValueError(f"No admissible portfolio at slot {index}. Retain the seed and stop.")


def schedule(cases, seed, allocation):
    """Randomize focal labels independently of both the portfolio generator and slot order."""
    rows = [{"case": i, "arm": arm, "order": order, "repeat": repeat}
            for i, arm, order, repeat in product(range(len(cases)), ARMS, ORDERS, REPEATS)]
    Random("schedule/" + seed).shuffle(rows)
    bits = int(allocation, 16)
    first = set()
    for row in rows:
        if row["arm"] not in ("four", "alternate"):
            continue
        i = (row["case"] * len(ORDERS) + ORDERS.index(row["order"])) * len(REPEATS) + row["repeat"] - 1
        alternative_first = bool(bits & (1 << i))
        row["arm"] = "alternate" if alternative_first == (i not in first) else "four"
        first.add(i)
    return rows


def display(case, cell):
    """The projection has no phase, arm, answer key or sibling targets."""
    target = case["targets"][cell["arm"]]
    deeds = case["deeds"]
    return {"bill": case["bill"], "entry_cash": case["entry_cash"],
            "common_pledge": case["common_pledge"], "targets": [target], "cap": case["cap"],
            "deeds": deeds[::-1] if cell["order"] == "reversed" else deeds}
