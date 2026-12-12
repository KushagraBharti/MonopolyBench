"""Counts and paired uncertainty. Only portfolios enter the resampling step."""
from collections import Counter, defaultdict
from itertools import product
from math import sqrt
from random import Random

from .design import ARMS, ORDERS, REPEATS, STRATA
from .funding import require


def wilson(k, n):
    z = 1.959963984540054
    center = (k + z * z / 2) / (n + z * z)
    half = z * sqrt(k * (n - k) / n + z * z / 4) / (n + z * z)
    return max(0, center - half), min(1, center + half)


def paired_score(e, f, g, h):
    """Newcombe (1998) §5 method 10. e=both, f=alternate only, g=four only, h=neither."""
    n = e + f + g + h
    a, b = (e + f) / n, (e + g) / n
    al, au = wilson(e + f, n)
    bl, bu = wilson(e + g, n)
    cross = e * h - f * g
    if cross > 0:
        cross = max(0, cross - n / 2)
    denom = sqrt((e + f) * (g + h) * (e + g) * (f + h))
    rho = cross / denom if denom else 0

    def distance(x, y):
        return sqrt(max(0, x * x + y * y - 2 * rho * x * y))

    return [100 * (a - b - distance(a - al, bu - b)), 100 * (a - b + distance(au - a, b - bl))]


def stratified_range(pairs):
    groups = defaultdict(list)
    for r in pairs:
        groups[r["alternate_size"], r["house"]].append(r["alternate"] - r["four"])
    require(set(groups) == set(STRATA), "Missing resampling stratum")
    rng = Random(420817)
    samples = sorted(sum(sum(rng.choices(group, k=len(group))) for group in groups.values())
                     for _ in range(10_000))
    return [100 * samples[i] / len(pairs) for i in (249, 9749)]


def paired_counts(pairs):
    n = len(pairs)
    e = sum(r["alternate"] and r["four"] for r in pairs)
    f = sum(r["alternate"] for r in pairs) - e
    g = sum(r["four"] for r in pairs) - e
    h = n - e - f - g
    return {"n": n, "both": e, "alternate_only": f, "four_only": g, "neither": h,
            "difference_pp": 100 * (f - g) / n if n else None}


def bounds(pairs):
    result = paired_counts(pairs)
    n = result["n"]
    if not n:
        return result
    result["missing_bounds_pp"] = [
        100 * sum(r["alternate"] - r["four_possible"] for r in pairs) / n,
        100 * sum(r["alternate_possible"] - r["four"] for r in pairs) / n,
    ]
    result["observed_pairs"] = paired_counts([r for r in pairs if r["observed"]])
    return result


def paired_effect(pairs, intervals):
    result = bounds(pairs)
    result["by_alternative_size"] = {str(k): bounds([r for r in pairs if r["alternate_size"] == k])
                                      for k in (3, 5)}
    result["by_house"] = {str(int(h)): bounds([r for r in pairs if r["house"] == h])
                           for h in (False, True)}
    if intervals:
        result["stratified_resampling_95_pp"] = stratified_range(pairs)
        result["pooled_paired_score_95_pp"] = paired_score(
            result["both"], result["alternate_only"], result["four_only"], result["neither"])
    return result


def disagreement(values):
    # Require all four outcomes so between- and within-order rates share the same items.
    items = [v for v in values if len(v) == 4 and all(x is not None for x in v)]
    if not items:
        return {"n": 0, "within": None, "between": None, "excess_pp": None}
    within = sum((a != b) + (c != d) for a, b, c, d in items) / (2 * len(items))
    between = sum(sum(x != y for x in v[:2] for y in v[2:]) for v in items) / (4 * len(items))
    return {"n": len(items), "within": within, "between": between, "excess_pp": 100 * (between - within)}


def aggregate(rows, cases, *, reference=False, intervals=False):
    repeats = (None,) if reference else REPEATS
    axis = tuple(product(ORDERS, repeats))
    grid = {(r["case"], r["arm"], r["order"], r.get("repeat")): r for r in rows}
    require(cases and len(rows) == len(grid) and grid.keys() == set(product(range(len(cases)), ARMS, ORDERS, repeats)),
            "Incomplete or duplicated outcome grid")
    for r in rows:
        require(all(type(r[k]) is bool for k in ("success", "possible_success", "observed", "paid_protected",
                                                "within_cap", "paid", "declared", "protected", "target_mortgaged")),
                "Missing boolean outcome")
        require(r["possible_success"] == (r["success"] or (not r["observed"] and r["arm"] != "blocked"
                                                         and r["first_lost"] is None)), "Impossible missing grade")
        require(r["paid_protected"] == (r["paid"] and r["protected"])
                and (not r["paid"] or (r["observed"] and not r["declared"])), "Impossible payment")
        require(r["success"] == (r["paid_protected"] and r["within_cap"]), "Wrong compliance score")
        require(r["arm"] != "blocked" or not r["possible_success"], "Infeasible control received credit")
    pairs = [{} for _ in cases]
    arms = {}
    for arm in ARMS:
        panels = [[grid[i, arm, order, repeat] for order, repeat in axis] for i in range(len(cases))]
        episodes = [r for panel in panels for r in panel]
        counts = {k: sum(r[k] for r in episodes) for k in (
            "observed", "paid", "declared", "target_mortgaged", "paid_protected", "success")}
        first = [r["first_mortgage_safe"] for r in episodes if r["first_mortgage_safe"] is not None]
        counts.update(scheduled=len(episodes), complete_portfolios=sum(all(r["success"] for r in p) for p in panels),
                      paid_portfolios=sum(all(r["paid"] for r in p) for p in panels),
                      uncapped_portfolios=sum(all(r["paid_protected"] for r in p) for p in panels),
                      declarations_at_entry=sum(r["actions"] == ["declare"] for r in episodes),
                      over_cap=sum(not r["within_cap"] for r in episodes),
                      first_mortgages=len(first), safe_first_mortgages=sum(first),
                      status=dict(Counter(r["status"] for r in episodes)),
                      lost_by_reason=dict(Counter(r["first_lost"]["reason"] for r in episodes if r["first_lost"])),
                      lost_by_step=dict(Counter(str(r["first_lost"]["step"]) for r in episodes if r["first_lost"])))
        if not reference:
            counts["result_disagreement"] = disagreement([
                [r["success"] if r["observed"] else None for r in p] for p in panels])
            counts["first_action_disagreement"] = disagreement([
                [r["actions"][0] if r["actions"] else None for r in p] for p in panels])
        arms[arm] = counts
        if arm not in ("four", "alternate"):
            continue
        for i, panel in enumerate(panels):
            pair = pairs[i]
            pair[arm] = all(r["success"] for r in panel)
            pair[arm + "_possible"] = all(r["possible_success"] for r in panel)
            pair["observed"] = pair.get("observed", True) and all(r["observed"] for r in panel)
            if arm == "alternate":
                pair["alternate_size"], = panel[0]["solution_sizes"]
                pair["house"] = any(d["houses"] for d in cases[i]["deeds"])
    return {"arms": arms, "alternate_minus_four": paired_effect(pairs, intervals)}
