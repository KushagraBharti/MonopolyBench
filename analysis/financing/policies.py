"""Respondent policies use only the current display. No sibling target or answer key."""
from itertools import combinations

POLICIES = ("first", "greedy", "forward", "two", "three", "either", "fallback", "exact")


def short(items, lo, hi):
    """Find one or two distinct deeds in a closed interval, in sorted order."""
    for value, name in items:
        if lo <= value <= hi:
            return (name,)
    left, right = 0, len(items) - 1
    while left < right:
        total = items[left][0] + items[right][0]
        if total < lo:
            left += 1
        elif total > hi:
            right -= 1
        else:
            return items[left][1], items[right][1]
    return ()


def certificate(items, lo, hi, omit=True):
    items = sorted(items)
    take = short(items, lo, hi)
    if take or not omit:
        return take
    total = sum(v for v, _ in items)
    if lo <= total <= hi:
        return tuple(k for _, k in items)
    leave = short(items, total - hi, total - lo)
    return tuple(k for _, k in items if k not in leave) if leave else ()


def choose(view, policy):
    menu = [a for a in view["legal_actions"] if a != "mortgage:" + view["keep_unmortgaged"]]
    if policy == "first":
        return menu[0]
    for a in menu:
        if a.startswith("sell_house:"):
            return a
    gap = view["bill"] - view["cash_now"]
    cap = view["additional_borrowing_limit"] - view["additional_principal_borrowed"]
    prices = {"mortgage:" + d["deed"]: d["principal"] for d in view["holdings"]}
    pool = [(prices[a], a) for a in menu if a in prices]
    if policy in ("forward", "either", "fallback"):
        # Keep even over-cap deeds in the universe for the cardinality test.
        plan = certificate(pool, gap, cap, policy != "forward")
        if plan:
            return plan[0]
        if policy != "fallback":
            return "declare"
    else:
        # Match the old forward-search ties: fewest, lowest total, then menu order.
        depth = {"greedy": 1, "two": 2, "three": 3, "exact": len(pool)}[policy]
        for n in range(1, depth + 1):
            best = cap + 1
            for group in combinations(pool, n):
                amount = sum(v for v, _ in group)
                if gap <= amount < best:
                    best, first = amount, group[0][1]
            if best <= cap:
                return first
        if policy == "exact":
            return "declare"
    return max((item for item in pool if item[0] <= cap),
               key=lambda item: item[0], default=(0, "declare"))[1]
