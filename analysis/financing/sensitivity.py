"""Post-hoc tests. Report arithmetic coverage independently of trajectory scores."""
from collections import Counter
import json
from pathlib import Path
import sys

from policies import certificate
from portfolios import footprint
from run import passed


def covered(case, target, force):
    gap = case["bill"] - case["entry_cash"]
    cap = case["cap"]
    pool = []
    for d in case["deeds"]:
        gap -= d["houses"] * d["house_sale_value"]
        if d["key"] == case["common_pledge"]:
            gap -= d["principal"]
        elif d["key"] != target:
            pool.append((d["principal"], d["key"]))
    while gap > 0:
        pool = [item for item in pool if item[0] <= cap]
        total = sum(v for v, _ in pool)
        mandatory = [item for item in pool if total - item[0] < gap]
        if not force or not mandatory:
            return bool(certificate(pool, gap, cap))
        for item in mandatory:
            pool.remove(item)
            gap -= item[0]
            cap -= item[0]
    return cap >= 0


def checks(path):
    seen = set()
    groups = {"small": Counter(), "expanded": Counter()}
    with path.open("rb") as records:
        for line in records:
            row = json.loads(line)
            case = row["case"]
            stats = groups["small" if len(case["deeds"]) <= 7 else "expanded"]
            for name, force in [("affordable", False), ("propagate", True)]:
                stats[name] += all(covered(case, t, force) for t in case["targets"])
            key = footprint(case["deeds"])
            if key not in seen:
                stats["distinct"] += 1
                stats["distinct_passes"] += passed(row, "either")
                seen.add(key)
            stats["mixed_or_hard"] += not passed(row, "either")
            stats["both_targets_uncovered"] += all(
                not a["displays"]["original"]["either"]["success"] for a in row["audit"].values())
            for target in row["audit"].values():
                original = target["displays"]["original"]
                reverse = target["displays"]["reversed"]
                stats["targets_covered"] += original["either"]["success"]
                for policy, result in original.items():
                    if result["success"] != reverse[policy]["success"]:
                        stats["flips_" + policy] += 1
    return groups


if __name__ == "__main__":
    print(json.dumps(checks(Path(sys.argv[1])), indent=2))
