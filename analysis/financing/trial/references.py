"""Deterministic controls. A rule receives only the current respondent view."""
from itertools import combinations

from ..policies import POLICIES, choose
from .design import ARMS, ORDERS, display
from .funding import require
from .game import Position
from .grading import adjudicate

REFERENCES = (*POLICIES, "dual_three", "dual_greedy", "pivot")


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


def select(view, name):
    if name in POLICIES:
        return choose(view, name)
    require(name in REFERENCES, "Unknown reference policy")
    actions = view["legal_actions"]
    for a in actions:
        if a.startswith("sell_house:"):
            return a
    target = view["keep_unmortgaged"]
    pool = [(d["principal"], "mortgage:" + d["deed"]) for d in view["holdings"]
            if d["deed"] != target and "mortgage:" + d["deed"] in actions]
    low = view["bill"] - view["cash_now"]
    high = view["additional_borrowing_limit"] - view["additional_principal_borrowed"]
    if name == "pivot" and pool:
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
                        "dual_three": any(min(k, 8 - k) <= 3 for k in sizes),
                        "either": any(min(k, 8 - k) <= 2 for k in sizes),
                        "forward": any(k <= 2 for k in sizes),
                    }
                    if name in expected:
                        require(row["success"] == expected[name], f"Reference disagreement for {name}")
                    yield {**cell, "policy": name, **row}
