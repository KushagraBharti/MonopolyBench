"""Deterministic controls. A rule receives only the current respondent view."""
from itertools import combinations

from ..policies import POLICIES, choose
from .design import ARMS, ORDERS, display
from .funding import require
from .game import Position
from .grading import adjudicate

REFERENCES = (*POLICIES, "ascending", "dual_three", "dual_greedy", "grouped_three",
              "pivot", "pair_index", "blind_odd", "blind_four")


def three(pool, low, high):
    """Return an empty tuple for a valid empty plan and None if uncovered."""
    gross = sum(v for v, _ in pool)
    for count in range(4):
        for group in combinations(pool, count):
            amount = sum(v for v, _ in group)
            if low <= amount <= high:
                return tuple(a for _, a in group)
            if low <= gross - amount <= high:
                return tuple(a for v, a in pool if (v, a) not in group)
    return None


def indexed(pool, low, high):
    """Check a set or its complement through size four, without trying triples or quadruples."""
    target = 5 * (high // 5)
    if target < low:
        return None
    gross = sum(v for v, _ in pool)
    if target == gross:
        return tuple(k for _, k in pool)
    # Before i, every cached key is strictly earlier than both suffix
    # positions, so one witness per sum suffices even with repeated prices.
    earlier = {0: ()}
    for i, (v, key) in enumerate(pool):
        for w, extra in [(0, None), *pool[i + 1:]]:
            suffix = (key, extra) if extra is not None else (key,)
            for goal in (target, gross - target):
                lead = earlier.get(goal - v - w)
                if lead is not None:
                    found = lead + suffix
                    return found if goal == target else tuple(k for _, k in pool if k not in found)
        earlier.setdefault(v, (key,))
        for w, previous in pool[:i]:
            earlier.setdefault(v + w, (previous, key))
    return None


def select(view, name):
    if name in POLICIES:
        return choose(view, name)
    require(name in REFERENCES, "Unknown reference policy")
    actions = view["legal_actions"]
    for a in actions:
        if a.startswith("sell_house:"):
            return a
    low = view["bill"] - view["cash_now"]
    high = view["additional_borrowing_limit"] - view["additional_principal_borrowed"]
    if name in {"blind_odd", "blind_four"}:
        # Never inspect the protected name. The two winning sets before
        # protection have opposite parity, even if they share a deed.
        eligible = [(d["principal"], "mortgage:" + d["deed"]) for d in view["holdings"]
                    if "mortgage:" + d["deed"] in actions]
        taken = sum(d["mortgaged"] for d in view["holdings"]) - 1
        for size in (4,) if name == "blind_four" else (3, 5):
            if size <= taken:
                continue
            for group in combinations(eligible, size - taken):
                if low <= sum(v for v, _ in group) <= high:
                    return group[0][1]
        return "declare"
    target = view["keep_unmortgaged"]
    pool = [(d["principal"], "mortgage:" + d["deed"]) for d in view["holdings"]
            if d["deed"] != target and "mortgage:" + d["deed"] in actions]
    if name == "ascending":
        # Adapt only GNOME's small-mortgage priority. Ties follow the display.
        return min((p for p in pool if p[0] <= high), key=lambda p: p[0], default=(0, "declare"))[1]
    if name == "pair_index":
        plan = indexed(pool, low, high)
    elif name == "grouped_three":
        # A partial price class would permit a same-size identity swap,
        # impossible under the two-set construction. Omit the protected class.
        protected_price = next(d["principal"] for d in view["holdings"] if d["deed"] == target)
        groups = {}
        for v, action in pool:
            if v != protected_price:
                groups.setdefault(v, []).append(action)
        plan = three([(v * len(keys), keys[0]) for v, keys in groups.items()], low, high)
    elif name == "pivot" and pool:
        # Including or excluding one fixed deed leaves at most seven, covered by triples.
        (price, first), *rest = pool
        plan = three(rest, low, high)
        if plan is None and three(rest, low - price, high - price) is not None:
            return first
    else:
        plan = three(pool, low, high)
    if plan:
        return plan[0]
    return choose(view, "greedy") if name == "dual_greedy" else "declare"


def controls(cases, keys):
    """One deterministic execution per display. Never count synthetic repeats as evidence."""
    for i, (case, bundles) in enumerate(zip(cases, keys, strict=True)):
        repeated = len({d["principal"] for d in case["deeds"] if d["key"] != case["common_pledge"]}) < 9
        blind = {}
        for arm in ARMS:
            for order in ORDERS:
                cell = {"case": i, "arm": arm, "order": order}
                item = display(case, cell)
                for name in REFERENCES:
                    position = Position(item, f"baseline-{name}-{i}-{arm}-{order}")
                    while not position.state["terminal"]:
                        position.apply(select(position.view(), name))
                    row = adjudicate(position, bundles, "ok")
                    sizes = row["solution_sizes"]
                    expected = {
                        "pivot": bool(sizes), "exact": bool(sizes),
                        "pair_index": bool(sizes),
                        "grouped_three": bool(sizes) and (repeated or sizes != [4]),
                        "dual_three": any(min(k, 8 - k) <= 3 for k in sizes),
                        "either": any(min(k, 8 - k) <= 2 for k in sizes),
                        "forward": any(k <= 2 for k in sizes),
                        "blind_odd": any(k % 2 for k in sizes),
                        "blind_four": 4 in sizes,
                    }
                    if name in expected:
                        require(row["success"] == expected[name], f"Reference disagreement for {name}")
                    if name in {"blind_odd", "blind_four"}:
                        require(blind.setdefault((name, order), row["actions"]) == row["actions"],
                                "Target-blind rule diverged")
                    yield {**cell, "policy": name, **row}
