"""Independent, standard-library-only check. Run python -B review.py review.zip."""
from hashlib import sha256
from itertools import combinations, product
import json
from math import comb, gcd
from pathlib import Path
import re
import sys
import zipfile

PORTFOLIOS = {"pilot": 4, "confirm": 128}
BOARD_HASH = "fc30829e23b8dc9df27235d967afc7f4861f4e116fb3cde576e29e8a178ab774"
RULES = {"first", "greedy", "forward", "two", "three", "either", "fallback", "exact", "ascending",
         "dual_three", "dual_greedy", "pivot", "grouped_three", "pair_index", "blind_odd", "blind_four"}
HISTORY_HASH = "7d12713393137ae9051b2dcc9129756d959c2776bf37c7727b2bb95666ce9149"
BILLS = {200, 225, 250, 300, 330, 400, 450, 500, 550, 600, 625, 700, 750, 800, 900, 925, 950, 1000}
STOP = {"transport", "missing_receipt", "unverified", "route_mismatch", "byok_credit_charge",
        "duplicate_generation", "over_reserve"}
MISSING = STOP | {"unstarted", "paused", "budget"}
INVALID = {"refusal", "invalid_action", "invalid_response", "incomplete_response"}
FOCAL = ("four", "alternate")
ARMS = (*FOCAL, "either", "blocked")
ORDERS = ("original", "reversed")


def check(ok, issue):
    if not ok:
        raise ValueError(issue)


def solutions(c):
    """Find every payment directly from the assets before protection."""
    pool = {d["key"]: d["principal"] for d in c["deeds"]}
    balance = c["entry_cash"] + pool.pop(c["common_pledge"])
    balance += sum(d["houses"] * d["house_sale_value"] for d in c["deeds"])
    return [set(names) for n in range(10) for names in combinations(pool, n)
            if c["bill"] - balance <= sum(pool[k] for k in names) <= c["cap"]]


def check_case(c, board, index):
    deeds = c["deeds"]
    keys = {d["key"] for d in deeds}
    check(len(keys) == len(deeds) == 10 and c["common_pledge"] in keys, "Invalid collateral")
    for d in deeds:
        group, price, sale = board[d["key"]]
        check(all(type(d[f]) is int for f in ("principal", "house_sale_value", "houses"))
              and d["houses"] in (0, 1)
              and (d["group"], d["principal"], d["house_sale_value"]) == (group, price, sale),
              "Incorrect price or group")
    targets = c["targets"]
    prior = c["common_pledge"]
    check(set(targets) == {"alternate", "four", "either", "blocked"}
          and len(set(targets.values())) == 4 and set(targets.values()) <= keys - {prior},
          "Incorrect protection targets")
    check(all(type(c[f]) is int for f in ("bill", "entry_cash", "cap")) and 0 <= c["entry_cash"] <= 160,
          "Incorrect amounts")
    check(c["bill"] in BILLS and type(c["proposals"]) is int and 1 <= c["proposals"] <= 100_000,
          "Invalid historical bill or proposal count")
    gap = c["bill"] - c["entry_cash"] - board[prior][1]
    developed = [d for d in deeds if d["houses"]]
    check(len(developed) == index % 2, "House stratum")
    locked = set()
    if developed:
        d, = developed
        locked = {k for k, (group, _, _) in board.items() if group == d["group"]}
        check(locked <= keys - {prior, targets["four"], targets["alternate"]} and gap > c["cap"],
              "Incorrect development or initial lock")
        gap -= d["house_sale_value"]
    total = c["cap"] // 5 * 5
    check(1 <= total - gap <= 4, "Incorrect target interval")
    for target in targets.values():
        pool = keys - {prior, target}
        for k in pool:
            rest = [board[x][1] for x in pool - {k}]
            divisor = gcd(*rest)
            check(board[k][1] <= total <= sum(rest) and total % divisor == board[k][1] % divisor == 0,
                  "Single-deed shortcut")
    wins = solutions(c)
    alt = [len(b) for b in wins if targets["alternate"] not in b]
    check(len(wins) == 2 and alt == [3 if index % 4 < 2 else 5] and len(wins[0] ^ wins[1]) == 5
          and len(locked & wins[0]) == len(locked & wins[1])
          and [len(b) for b in wins if targets["four"] not in b] == [4]
          and all(targets["blocked"] in b and targets["either"] not in b for b in wins),
          "Contrast not identified")
    return wins


def replay(c, arm, actions, wins):
    """Derive the outcome from the answer sequence, including automatic settlement."""
    holdings = {d["key"]: d for d in c["deeds"]}
    cash = c["entry_cash"] + holdings.pop(c["common_pledge"])["principal"]
    loan = 0
    target = c["targets"][arm]
    houses = {k for k, d in holdings.items() if d["houses"]}
    pledged = set()
    paid = declared = False
    possible = [b for b in wins if target not in b]
    lost = None
    for i, action in enumerate(actions, 1):
        check(not paid and not declared, "Action after terminal")
        if action == "declare":
            declared = True
        else:
            verb, k = action.split(":")
            d = holdings[k]
            if verb == "sell_house":
                check(k in houses, "Invalid sale")
                cash += d["house_sale_value"]
                houses.remove(k)
            else:
                check(verb == "mortgage" and k not in pledged
                      and all(holdings[h]["group"] != d["group"] for h in houses), "Invalid pledge")
                pledged.add(k)
                cash += d["principal"]
                loan += d["principal"]
            paid = cash >= c["bill"]
        if possible and lost is None and (declared or all(pledged - b for b in possible)):
            lost = i
    success = paid and target not in pledged and loan <= c["cap"]
    check(success == (paid and pledged in possible), "Mask / cash disagreement")
    return success, paid, declared, lost, pledged, paid and loan <= c["cap"]


def validate_design(meta, board):
    cases = meta["cases"]
    check(meta["schema"] == "financing-review/v4" and len(cases) == PORTFOLIOS[meta["phase"]], "Wrong design")
    history = meta["historical"]
    check(sha256("".join(k + "\n" for k in history).encode()).hexdigest() == HISTORY_HASH, "Wrong prior list")
    ancestors = meta["excluded"]
    check(ancestors == sorted(set(ancestors))
          and all(re.fullmatch("[a-f0-9]{64}", k) for k in ancestors), "Malformed prior exclusion")
    check(meta["phase"] != "confirm" or len(ancestors) >= 2 * PORTFOLIOS["pilot"], "Missing pilot exclusions")
    seen = set(history) | set(ancestors)
    bundles = []
    for i, c in enumerate(cases):
        bundles.append(check_case(c, board, i))
        keys = sorted(d["key"] for d in c["deeds"])
        pool = sorted(board[k][1] for k in keys if k != c["common_pledge"])
        for identity in (",".join(keys), "pool:" + ",".join(map(str, pool))):
            hashed = sha256(identity.encode()).hexdigest()
            check(hashed not in seen, "Repeated or exposed holdings or principal multiset")
            seen.add(hashed)

    remaining = set(product(range(len(cases)), ARMS, ORDERS, (1, 2)))
    check(re.fullmatch("[0-9a-f]{%d}" % (2 * ((4 * len(cases) + 7) // 8)), meta["allocation"]),
          "Wrong allocation size")
    allocation = int(meta["allocation"], 16)
    first = set()
    for row in meta["schedule"]:
        i, arm, order, repeat = (row[k] for k in ("case", "arm", "order", "repeat"))
        cell = i, arm, order, repeat
        check(type(i) is type(repeat) is int and cell in remaining, "Repeated or invalid schedule cell")
        remaining.remove(cell)
        if arm not in FOCAL:
            continue
        bit = 4 * i + 2 * ORDERS.index(order) + repeat - 1
        if bit not in first:
            check((arm == "alternate") == bool(allocation >> bit & 1), "Wrong allocation")
            first.add(bit)
    check(not remaining, "Incomplete schedule")
    return bundles


def check_stopping(log, closure):
    """The exported sequence can show consistency with a closure, not authenticate its cause."""
    reason = None
    for i, (attempts, actions, status) in enumerate(log):
        check(type(attempts) is int and 0 <= attempts <= 9, "Invalid attempt count")
        if status == "unstarted":
            check(not actions and not attempts, "Unexpected attempt")
            if reason is None:
                check(closure == "operator_stop" or (i > 0 and closure == "budget"), "Unexplained empty slot")
                reason = closure
            continue
        check(reason is None and attempts, "Attempt after collection stopped")
        if status in STOP | INVALID:
            check(attempts == actions + 1, "Missing failed attempt")
            if status in STOP:
                reason = status
        else:
            check(status in {"paid", "declared", "paused", "budget"} and attempts == actions,
                  "Invalid completed attempt")
            if status in {"paused", "budget"}:
                reason = "operator_stop" if status == "paused" else "budget"
    check((reason or "complete") == closure, "Phase closure mismatch")


def signed(row, c, wins, ok, pledged, capped):
    arm = row["arm"]
    sibling = c["targets"]["four" if arm == "alternate" else "alternate"]
    swap = capped and sibling not in pledged
    check(int(ok) + int(swap) == int(capped), "Ambiguous capped payment")
    value = int(ok) - int(swap)
    if row["status"] not in MISSING:
        return value, value, value, 0
    low = -int(any(pledged <= b and sibling not in b for b in wins))
    high = int(any(pledged <= b and c["targets"][arm] not in b for b in wins))
    return value, low, high, 1


def tail(scores):
    """Count assignments with binomial coefficients for magnitudes one and two."""
    one, two = (sum(abs(s) == j for s in scores) for j in (1, 2))
    observed = sum(scores)
    first = [comb(one, a) for a in range(one + 1)]
    second = [comb(two, b) for b in range(two + 1)]
    ways = sum(x * y for a, x in enumerate(first) for b, y in enumerate(second)
               if 2 * a - one + 2 * (2 * b - two) >= observed)
    return ways / (1 << (one + two))


def summarize(panel, n, repeats, inference):
    check(panel.keys() == set(product(range(n), ARMS, ORDERS, repeats)), "Incomplete denominator")
    totals = dict.fromkeys(("both", "alternate_only", "four_only", "neither"), 0)
    pairs, outcomes, portfolio = [], [], []
    table = [[0] * 3 for _ in range(3)]
    for i in range(n):
        a, b = (all(panel[i, arm, o, r][0] for o in ORDERS for r in repeats) for arm in ("alternate", "four"))
        totals["both" if a and b else "alternate_only" if a else "four_only" if b else "neither"] += 1
        score = 0
        for o, r in product(ORDERS, repeats):
            focal = [panel[i, arm, o, r][1] for arm in FOCAL]
            table[focal[0][0] + 1][focal[1][0] + 1] += 1
            value = sum(s[0] for s in focal)
            score += value
            pairs.append(value)
            outcomes.extend(focal)
        portfolio.append(100 * score / (4 * len(repeats)))
    totals["difference_pp"] = 100 * (totals["alternate_only"] - totals["four_only"]) / n
    u, low, high, unknown = zip(*outcomes, strict=True)
    count = len(u)
    target = {"scheduled": count, "assigned": u.count(1), "swapped": u.count(-1), "missing": sum(unknown),
              "four_by_alternate": {"axis": ["swapped", "neither", "assigned"], "counts": table},
              "difference_pp": 100 * sum(u) / count, "portfolio_score_pp": portfolio,
              "missing_bounds_pp": [100 * sum(bound) / count for bound in (low, high)]}
    if inference:
        check(not any(unknown), "Incomplete outcome before inference")
        target["sharp_null_greater_p"] = tail(pairs)
    return {**totals, "assigned_minus_swapped": target}


def verify(path):
    with zipfile.ZipFile(path) as archive:
        check(sorted(archive.namelist()) == ["board.json", "review.py", "traces.jsonl", "trial.json"], "Unexpected files")
        check(archive.read("review.py") == Path(__file__).read_bytes(), "Different checker version")
        meta = json.loads(archive.read("trial.json"))
        raw = archive.read("board.json")
        check(sha256(raw).hexdigest() == BOARD_HASH, "Board differs from source")
        board = json.loads(raw)
        prices = {re.sub(r"[^A-Za-z0-9]+", "_", s["name"]).strip("_").upper():
                  (s["group"], s["price"] // 2, board["house_cost_by_group"].get(s["group"], 0) // 2)
                  for s in board["spaces"] if s["price"] is not None}
        cases = meta["cases"]
        keys = validate_design(meta, prices)
        models = meta["models"]
        actors = [f"route-{i + 1}" for i in range(len(models))]
        check(meta["primary"] in actors and models.keys() == set(actors)
              and meta["counts"].keys() == set(actors) | RULES
              and len({r["model"] for r in models.values()}) == len(actors)
              and all(isinstance(r[k], str) and r[k].strip() for r in models.values() for k in ("model", "endpoint")),
              "Missing route or rule")
        grades = {k: {} for k in meta["counts"]}
        log = []
        with archive.open("traces.jsonl") as source:
            for line in source:
                row = json.loads(line)
                i, arm, order, repeat = (row[k] for k in ("case", "arm", "order", "repeat"))
                cell = i, arm, order, repeat
                actor = row["actor"]
                panel = grades[actor]
                check(type(i) is type(repeat) is int and 0 <= i < len(cases) and cell not in panel,
                      "Duplicate or invalid cell")
                actions = row["actions"]
                check(isinstance(actions, list) and len(actions) <= 9, "Invalid trajectory")
                if actor in models:
                    slot, j = divmod(len(log), len(actors))
                    check(type(row["slot"]) is int and row["slot"] == slot
                          and actor == actors[(slot + j) % len(actors)], "Wrong execution order")
                    plan = meta["schedule"][slot]
                    check(cell == (plan["case"], plan["arm"], plan["order"], plan["repeat"]), "Wrong assignment")
                    log.append((row["attempts"], len(actions), row["status"]))
                else:
                    check(row["slot"] is None and row["attempts"] is None and repeat == 0
                          and row["status"] in {"paid", "declared"}, "Invalid deterministic trace")
                ok, paid, declared, lost, pledged, capped = replay(cases[i], arm, actions, keys[i])
                check(ok is row["success"] and type(lost) is type(row["first_lost_step"])
                      and lost == row["first_lost_step"], "Incorrect grade")
                check((row["status"] == "paid") == paid and (row["status"] == "declared") == declared,
                      "Incorrect disposition")
                score = signed(row, cases[i], keys[i], ok, pledged, capped) if arm in FOCAL else None
                panel[cell] = ok, score
    check_stopping(log, meta["closure"])
    inference = meta["phase"] == "confirm" and meta["closure"] == "complete"
    counts = {actor: summarize(panel, len(cases), (1, 2) if actor in models else (0,), inference and actor == meta["primary"])
              for actor, panel in grades.items()}
    check(counts == meta["counts"], "Incorrect paired or swapped contrast")
    for name in {"first", "ascending"} & RULES:
        score = counts[name]["assigned_minus_swapped"]
        check(not score["four_by_alternate"]["counts"][2][2] and not score["swapped"],
              "Fixed priority cannot make both assigned payments or mortgage the protected deed")
    return counts


if __name__ == "__main__":
    print(json.dumps(verify(Path(sys.argv[1])), indent=2))
