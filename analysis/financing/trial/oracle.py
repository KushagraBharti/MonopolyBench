"""Check the finished display by exhaustive masks, without the proposal algorithm."""
import json

from ..portfolios import BILLS, BOARD, make_deeds
from .design import ARMS, unpruned


def witnesses(case):
    pool = []
    cash = case["entry_cash"]
    for d in case["deeds"]:
        cash += d["houses"] * d["house_sale_value"]
        if d["key"] == case["common_pledge"]:
            cash += d["principal"]
        else:
            pool.append(d)
    totals = [0]
    for d in pool:
        totals += [v + d["principal"] for v in totals]
    return [frozenset(d["key"] for i, d in enumerate(pool) if (mask >> i) & 1)
            for mask, total in enumerate(totals) if case["bill"] - cash <= total <= case["cap"]]


def certify(case, stratum):
    """Fail closed if a relaxed criterion, wrong board or swapped label gets through."""
    alternate, house = stratum
    board = {d["key"]: d for d in make_deeds(json.loads(BOARD.read_bytes()))}
    if any(type(case[field]) is not int for field in ("bill", "entry_cash", "cap")):
        raise ValueError("Monetary fields require whole dollars")
    pool = {d["key"]: d for d in case["deeds"]}
    prior, targets = case["common_pledge"], case["targets"]
    if len(case["deeds"]) != 10 or len(pool) != 10 or prior not in pool:
        raise ValueError("Invalid holdings")
    for k, d in pool.items():
        if (k not in board or type(d["houses"]) is not int or d["houses"] not in (0, 1)
                or type(d["principal"]) is not int or type(d["house_sale_value"]) is not int
                or dict(d, houses=0) != board[k]):
            raise ValueError("Deed differs from board")
    if case["bill"] not in BILLS or not 0 <= case["entry_cash"] <= 160:
        raise ValueError("Invalid obligation")
    gap = case["bill"] - case["entry_cash"] - pool.pop(prior)["principal"]
    if set(targets) != set(ARMS) or len(set(targets.values())) != 4 or not set(targets.values()) <= pool.keys():
        raise ValueError("Missing or repeated target")
    developed = [d for d in case["deeds"] if d["houses"]]
    if len(developed) != int(house):
        raise ValueError("House stratum mismatch")
    if developed:
        d = developed[0]
        group = {k for k in board if board[k]["group"] == d["group"]}
        if (not d["house_sale_value"] or not group <= pool.keys() or gap <= case["cap"]
                or {targets["four"], targets["alternate"]} & group):
            raise ValueError("Invalid sale or asymmetric initial lock")
        gap -= d["house_sale_value"]
    total = case["cap"] // 5 * 5
    if not 1 <= total - gap <= 4 or not all(
        unpruned([d["principal"] for k, d in pool.items() if k != t], total)
        for t in targets.values()
    ):
        raise ValueError("Trivial pruning or invalid interval")
    bundles = witnesses(case)
    expected = {"four": [4], "alternate": [alternate], "either": sorted([4, alternate]), "blocked": []}
    actual = {arm: sorted(len(b) for b in bundles if target not in b) for arm, target in targets.items()}
    if len(bundles) != 2 or actual != expected or len(bundles[0] ^ bundles[1]) != 5:
        raise ValueError("Incorrect contrast or winning sets")
    if developed and len(group & bundles[0]) != len(group & bundles[1]):
        raise ValueError("Sale unlocks different numbers of required deeds")
    return bundles
