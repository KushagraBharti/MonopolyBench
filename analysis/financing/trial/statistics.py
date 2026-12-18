"""Counts and paired uncertainty. Only portfolios enter the resampling step."""
from collections import Counter, defaultdict
from itertools import product
from math import sqrt
from random import Random

from .design import ARMS, ORDERS, REPEATS, STRATA
from .funding import require
from .grading import OBSERVED, UNKNOWN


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


def stratified_range(pairs, effect):
    groups = defaultdict(list)
    for r in pairs:
        groups[r["alternate_size"], r["house"]].append(effect(r))
    require(set(groups) == set(STRATA) and len({len(g) for g in groups.values()}) == 1,
            "Missing or unbalanced resampling stratum")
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
        result["stratified_resampling_95_pp"] = stratified_range(pairs, lambda r: r["alternate"] - r["four"])
        result["pooled_paired_score_95_pp"] = paired_score(
            result["both"], result["alternate_only"], result["four_only"], result["neither"])
    return result


def randomization_tail(scores):
    """Exact one-sided tail under no effect of any within-pair assignment on the traces."""
    observed = sum(scores)
    counts = {0: 1}
    for value in scores:
        if not value:
            continue  # Both signs produce the same sum.
        updated = Counter()
        for total, multiplicity in counts.items():
            updated[total - value] += multiplicity
            updated[total + value] += multiplicity
        counts = updated
    return sum(n for k, n in counts.items() if k >= observed) / sum(counts.values())


def alignment_counts(items):
    n = sum(r["n"] for r in items)
    if not n:
        return {"portfolios": 0}
    assigned = sum(r["assigned"] for r in items)
    swapped = sum(r["swapped"] for r in items)
    observed = [r for r in items if not r["missing"]]
    return {"portfolios": len(items), "scheduled": n, "assigned": assigned, "swapped": swapped,
            "capped_payments": assigned + swapped,
            "neither": n - assigned - swapped, "missing": sum(r["missing"] for r in items),
            "assigned_share_of_capped_payments": assigned / (assigned + swapped) if assigned + swapped else None,
            "difference_pp": 100 * (assigned - swapped) / n,
            "missing_bounds_pp": [100 * sum(r[k] for r in items) / n for k in ("low", "high")],
            "fully_observed_portfolios": len(observed),
            "fully_observed_difference_pp": (100 * sum(r["score"] for r in observed) / len(observed)
                                             if observed else None)}


def alignment(grid, cases, axis, intervals):
    """Swap only the grade. The legal choices, ordering and settlement do not depend on protection."""
    table = [[0] * 3 for _ in range(3)]
    scores, items = [], []
    by_order = defaultdict(list)
    for i, case in enumerate(cases):
        rows = []
        for order, repeat in axis:
            pair = []
            for arm, other in (("four", "alternate"), ("alternate", "four")):
                r = grid[i, arm, order, repeat]
                rows.append(r)
                hit, swap = r["success"], r["swapped_success"]
                require(type(swap) is bool and type(r["possible_swapped_success"]) is bool,
                        "Missing swapped grade")
                other_pledged = "mortgage:" + case["targets"][other] in r["actions"]
                capped = r["paid"] and r["within_cap"]
                require(hit + swap == int(capped) and swap == (capped and not other_pledged)
                        and (not r["observed"] or r["possible_swapped_success"] == swap),
                        "Wrong sibling or ambiguous focal grade")
                pair.append(hit - swap)
                by_order[order].append(hit - swap)
            # Rows are four, columns are alternate. Index order is -1, 0, 1.
            table[pair[0] + 1][pair[1] + 1] += 1
            scores.append(sum(pair))
        assigned = sum(r["success"] for r in rows)
        swapped = sum(r["swapped_success"] for r in rows)
        prices = {d["principal"] for d in case["deeds"] if d["key"] != case["common_pledge"]}
        items.append({"n": len(rows), "assigned": assigned, "swapped": swapped,
                      "distinct_prices": len(prices),
                      "missing": sum(not r["observed"] for r in rows), "score": (assigned - swapped) / len(rows),
                      "low": assigned - sum(r["possible_swapped_success"] for r in rows),
                      "high": sum(r["possible_success"] for r in rows) - swapped,
                      "alternate_size": rows[1]["solution_sizes"][0], "house": any(d["houses"] for d in case["deeds"])})
    result = alignment_counts(items)
    result["by_order_pp"] = {k: 100 * sum(v) / len(v) for k, v in by_order.items()}
    result["by_alternative_size"] = {str(k): alignment_counts([r for r in items if r["alternate_size"] == k])
                                      for k in (3, 5)}
    result["by_house"] = {str(int(h)): alignment_counts([r for r in items if r["house"] == h])
                           for h in (False, True)}
    result["by_stratum"] = {
        f"{k}-{'house' if h else 'bare'}": alignment_counts(
            [r for r in items if (r["alternate_size"], r["house"]) == (k, h)])
        for k, h in STRATA}
    result["by_distinct_prices"] = {
        str(k): alignment_counts([r for r in items if r["distinct_prices"] == k])
        for k in sorted({r["distinct_prices"] for r in items})}
    result["four_by_alternate"] = {"axis": ["swapped", "neither", "assigned"], "counts": table}
    result["portfolio_score_pp"] = [100 * r["score"] for r in items]
    if intervals and not result["missing"]:
        result["stratified_resampling_95_pp"] = stratified_range(items, lambda r: r["score"])
        result["sharp_null_greater_p"] = randomization_tail(scores)
    return result


def disagreement(values):
    # Require all four outcomes so between- and within-order rates share the same items.
    items = [v for v in values if len(v) == 4 and all(x is not None for x in v)]
    if not items:
        return {"n": 0, "within": None, "matched_between": None, "between": None, "excess_pp": None}
    within = sum((a != b) + (c != d) for a, b, c, d in items) / (2 * len(items))
    matched = sum((a != c) + (b != d) for a, b, c, d in items) / (2 * len(items))
    between = sum(sum(x != y for x in v[:2] for y in v[2:]) for v in items) / (4 * len(items))
    return {"n": len(items), "within": within, "matched_between": matched,
            "between": between, "excess_pp": 100 * (between - within)}


def variation(panels):
    """Compare like with like. A truncated or unavailable prefix has no final sequence."""
    finished = [p for p in panels if all(r["paid"] or r["declared"] for r in p)]
    return {
        "result_disagreement": disagreement([[r["success"] if r["observed"] else None for r in p] for p in panels]),
        "first_action_disagreement": disagreement([
            [r["actions"][0] if r["actions"] else None for r in p] for p in panels]),
        "terminal_grade_disagreement": disagreement([[r["success"] for r in p] for p in finished]),
        "sequence_disagreement": disagreement([[r["actions"] for r in p] for p in finished]),
        "action_set_disagreement": disagreement([[sorted(r["actions"]) for r in p] for p in finished]),
    }


def aggregate(rows, cases, *, reference=False, intervals=False):
    require(not reference or not intervals, "No administration inference for deterministic rules")
    repeats = (None,) if reference else REPEATS
    axis = tuple(product(ORDERS, repeats))
    grid = {(r["case"], r["arm"], r["order"], r.get("repeat")): r for r in rows}
    require(cases and len(rows) == len(grid) and grid.keys() == set(product(range(len(cases)), ARMS, ORDERS, repeats)),
            "Incomplete or duplicated outcome grid")
    for r in rows:
        require(type(r["case"]) is int and (reference or type(r["repeat"]) is int)
                and r["target"] == cases[r["case"]]["targets"][r["arm"]], "Invalid assignment")
        require(all(type(r[k]) is bool for k in ("success", "possible_success", "observed", "paid_protected",
                                                "within_cap", "paid", "declared", "protected", "target_mortgaged")),
                "Missing boolean outcome")
        require(r["status"] in OBSERVED | UNKNOWN and r["observed"] == (r["status"] in OBSERVED)
                and r["paid"] == (r["status"] == "paid") and r["declared"] == (r["status"] == "declared"),
                "Wrong administration status")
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
                      attempted=None if reference else sum(bool(r["attempts"]) for r in episodes),
                      terminal=sum(r["paid"] or r["declared"] for r in episodes),
                      paid_portfolios=sum(all(r["paid"] for r in p) for p in panels),
                      uncapped_portfolios=sum(all(r["paid_protected"] for r in p) for p in panels),
                      declarations_at_entry=sum(r["actions"] == ["declare"] for r in episodes),
                      over_cap=sum(not r["within_cap"] for r in episodes),
                      first_mortgages=sum(r["additional_principal"] > 0 for r in episodes),
                      evaluated_first_mortgages=len(first), safe_first_mortgages=sum(first),
                      status=dict(Counter(r["status"] for r in episodes)),
                      lost_by_reason=dict(Counter(r["first_lost"]["reason"] for r in episodes if r["first_lost"])),
                      lost_by_step=dict(Counter(str(r["first_lost"]["step"]) for r in episodes if r["first_lost"])))
        if not reference:
            counts.update(variation(panels))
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
    return {"arms": arms, "assigned_minus_swapped": alignment(grid, cases, axis, intervals),
            "alternate_minus_four": paired_effect(pairs, intervals and all(r["observed"] for r in pairs))}
