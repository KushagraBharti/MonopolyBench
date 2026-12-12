"""Offline diagnostic. Write one auditable record per sampled portfolio."""
import argparse
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path
import random

if __package__:
    from .policies import POLICIES, choose
    from .portfolios import build, exclusions, footprint
    from . import study
else:
    from policies import POLICIES, choose
    from portfolios import build, exclusions, footprint
    import study


def bundles(case, target):
    """Independent bit-mask oracle, in dollars after liquidation of the single house."""
    cash = case["entry_cash"]
    pool = []
    for d in case["deeds"]:
        cash += d["houses"] * d["house_sale_value"]
        if d["key"] == case["common_pledge"]:
            cash += d["principal"]
        elif d["key"] != target:
            pool.append(d["principal"])
    totals = [0]
    for value in pool:
        totals += [s + value for s in totals]
    return [i.bit_count() for i, value in enumerate(totals) if case["bill"] - cash <= value <= case["cap"]]


def trajectory(case, target, policy, mode="stream", trace=None):
    state, actions = study.start(case), []
    if mode == "replay":
        # Original offline lookahead evaluator, rebuilding both grade and prompt.
        while not study.outcome(case, target, actions)["terminal"]:
            view = study.prompt(case, target, actions)
            action = choose(view, policy)
            if trace is not None:
                trace(view, action)
            actions.append(action)
        return actions, study.outcome(case, target, actions)
    while not state["terminal"]:
        view = study.prompt(case, target, actions, state)
        action = choose(view, policy)
        if trace is not None:
            trace(view, action)
        state = study.step(case, state, action)
        actions.append(action)
    if mode == "verify" and study.outcome(case, target, actions) != study.grade(case, target, state):
        raise ValueError("Incremental and replay grades disagree")
    return actions, study.grade(case, target, state)


def score(case, mode="stream", trace=None):
    audit = {}
    for target in case["targets"]:
        sizes = bundles(case, target)
        if not sizes or min(sizes) < 2:
            raise ValueError(f"Invalid pair {case['id']}")
        count = len(case["deeds"]) - 2
        possible = any(min(k, count - k) <= 2 for k in sizes)
        displays = {}
        for order in ("original", "reversed"):
            display = case if order == "original" else dict(case, deeds=case["deeds"][::-1])
            runs = {}
            for policy in POLICIES:
                actions, result = trajectory(display, target, policy, mode, trace)
                runs[policy] = {"actions": actions, "success": result["success"],
                                "uncapped": result["paid"] and result["protected"]}
            expected = {"either": possible, "exact": True, "forward": min(sizes) <= 2}
            if any(runs[k]["success"] != v for k, v in expected.items()):
                raise ValueError(f"Oracle disagreement {case['id']} {target} {order}")
            displays[order] = runs
        audit[target] = {"sizes": sizes, "displays": displays}
    return {"case": case, "audit": audit}


def passed(row, policy, metric="success"):
    targets = row["case"]["targets"]
    if len(targets) != 2 or len(set(targets)) != 2 or set(row["audit"]) != set(targets):
        raise ValueError("Missing or repeated instruction")
    cells = []
    for t in targets:
        displays = row["audit"][t]["displays"]
        if displays.keys() != {"original", "reversed"}:
            raise ValueError("Incorrect display coverage")
        for runs in displays.values():
            value = runs.get(policy, {}).get(metric)
            if type(value) is not bool:
                raise ValueError("Missing or non-boolean grade")
            cells.append(value)
    return all(cells)


def validate(batch, excluded):
    keys = {footprint(c["deeds"]) for c in batch}
    if len(batch) != 8 or len(keys) != 8 or keys & excluded:
        raise ValueError("Contaminated or incomplete batch")
    return keys


def sample(pilot):
    old = exclusions()
    held = set(old)
    for arm in range(2):
        batch = build(81100 + arm, arm, held)
        held.update(validate(batch, held))
        if pilot:
            yield batch
    if not pilot:
        for start in (81200, 81400):
            for seed in range(start, start + 128):
                batch = build(seed, start == 81400, held)
                validate(batch, held)
                yield batch


def counts(rows):
    return {p: sum(passed(r, p) for r in rows) for p in POLICIES}


def describe(rows):
    keys = [footprint(r["case"]["deeds"]) for r in rows]
    return {"n": len(rows), "repeat_holdings": len(rows) - len(set(keys)),
            "proposals": sum(r["case"]["proposals"] for r in rows),
            "passes": counts(rows),
            "uncapped": {p: sum(passed(r, p, "uncapped") for r in rows) for p in POLICIES},
            "minimum_pledges_per_target": dict(sorted(Counter(
                min(a["sizes"]) for r in rows for a in r["audit"].values()).items())),
            "by_deed_count": {n: counts([r for r in rows if len(r["case"]["deeds"]) == n])
                              for n in sorted({len(r["case"]["deeds"]) for r in rows})}}


def intervals(arms):
    rng = random.Random(81600)
    draws = {}
    for name, rows in arms.items():
        batches = [counts(rows[i:i+8]) for i in range(0, len(rows), 8)]
        values = {p: [] for p in POLICIES}
        for _ in range(10000):
            selected = rng.choices(batches, k=len(batches))
            for p in POLICIES:
                values[p].append(sum(b[p] for b in selected))
        values["either_minus_forward"] = [a-b for a, b in zip(values["either"], values["forward"])]
        draws[name] = values
    draws["contrast"] = {"small_minus_expanded": [a-b for a, b in zip(
        draws["small"]["either"], draws["expanded"]["either"])]}
    def bounds(values):
        ordered = sorted(values)
        return [ordered[249], ordered[9749]]

    return {arm: {p: bounds(v) for p, v in values.items()} for arm, values in draws.items()}


def run(out, pilot):
    out.mkdir(parents=True, exist_ok=False)
    arms = {"small": [], "expanded": []}
    digest = sha256()
    with (out / "rows.jsonl").open("xb") as f:
        for batch in sample(pilot):
            for c in batch:
                row = score(c)
                arms["small" if len(c["deeds"]) <= 7 else "expanded"].append(row)
                line = (json.dumps(row, separators=(",", ":")) + "\n").encode()
                digest.update(line)
                f.write(line)
    report = {k: describe(rows) for k, rows in arms.items()}
    if not pilot:
        report["bootstrap_counts"] = intervals(arms)
    report["rows_sha256"] = digest.hexdigest()
    data = json.dumps(report, indent=2, sort_keys=True) + "\n"
    (out / "summary.json").write_text(data)
    print(data, end="")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path)
    parser.add_argument("--pilot", action="store_true")
    args = parser.parse_args()
    run(args.out, args.pilot)
