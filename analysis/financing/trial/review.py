"""Independent, standard-library-only check. Run python -B review.py review.zip."""
from hashlib import sha256
from itertools import combinations, product
import json
from math import gcd
from pathlib import Path
import re
import sys
import zipfile

PORTFOLIOS = {"pilot": 4, "confirm": 128}
BOARD_HASH = "fc30829e23b8dc9df27235d967afc7f4861f4e116fb3cde576e29e8a178ab774"
RULES = {"first", "greedy", "forward", "two", "three", "either", "fallback", "exact",
         "dual_three", "dual_greedy", "pivot"}
NONTERMINAL = {"unstarted", "paused", "budget", "transport", "missing_receipt", "unverified",
               "route_mismatch", "duplicate_generation", "over_reserve", "refusal", "invalid_action",
               "invalid_response", "incomplete_response"}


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
    return success, paid, declared, lost


def verify(path):
    with zipfile.ZipFile(path) as archive:
        check(len(archive.namelist()) == 4 and set(archive.namelist()) ==
              {"review.py", "trial.json", "traces.jsonl", "board.json"}, "Unexpected files")
        meta = json.loads(archive.read("trial.json"))
        raw = archive.read("board.json")
        check(sha256(raw).hexdigest() == BOARD_HASH, "Board differs from source")
        board = json.loads(raw)
        prices = {re.sub(r"[^A-Za-z0-9]+", "_", s["name"]).strip("_").upper():
                  (s["group"], s["price"] // 2, board["house_cost_by_group"].get(s["group"], 0) // 2)
                  for s in board["spaces"] if s["price"] is not None}
        cases = meta["cases"]
        check(len(cases) == PORTFOLIOS[meta["phase"]] and len(meta["schedule"]) == len(cases) * 16,
              "Incorrect number of portfolios or cells")
        actors = {f"route-{i + 1}" for i in range(len(meta["models"]))}
        check(meta["primary"] in meta["models"] and meta["models"].keys() == actors
              and meta["counts"].keys() == actors | RULES, "Missing route or rule")
        ownership = {tuple(sorted(d["key"] for d in c["deeds"])) for c in cases}
        pools = {tuple(sorted(d["principal"] for d in c["deeds"] if d["key"] != c["common_pledge"])) for c in cases}
        check(len(cases) == len(ownership) == len(pools), "Duplicated ownership or principal multiset")
        keys = [check_case(c, prices, i) for i, c in enumerate(cases)]
        grades = {k: {} for k in meta["counts"]}
        with archive.open("traces.jsonl") as source:
            for line in source:
                row = json.loads(line)
                i, arm, order, repeat = (row[k] for k in ("case", "arm", "order", "repeat"))
                cell = i, arm, order, repeat
                panel = grades[row["actor"]]
                check(type(i) is int and type(repeat) is int and cell not in panel, "Duplicate or invalid cell")
                if repeat:
                    check(type(row["slot"]) is int and 0 <= row["slot"] < len(meta["schedule"]),
                          "Invalid schedule index")
                    plan = meta["schedule"][row["slot"]]
                    check(cell == (plan["case"], plan["arm"], plan["order"], plan["repeat"]),
                          "Wrong assignment")
                check(isinstance(row["actions"], list) and len(row["actions"]) <= 9, "Invalid trajectory")
                ok, paid, declared, lost = replay(cases[i], arm, row["actions"], keys[i])
                check(ok is row["success"] and lost == row["first_lost_step"], "Incorrect grade")
                check((row["status"] == "paid") == paid and (row["status"] == "declared") == declared,
                      "Incorrect disposition")
                if not (paid or declared):
                    check(repeat and row["status"] in NONTERMINAL
                          and (row["status"] != "unstarted" or not row["actions"]), "Unexplained stop")
                panel[cell] = ok
    counts = {}
    orders = ("original", "reversed")
    for name, panel in grades.items():
        repeats = (1, 2) if name in meta["models"] else (0,)
        expected = set(product(range(len(cases)), ("alternate", "four", "either", "blocked"), orders, repeats))
        check(panel.keys() == expected, "Incomplete denominator")
        totals = dict.fromkeys(("both", "alternate_only", "four_only", "neither"), 0)
        for i in range(len(cases)):
            a, b = (all(panel[i, arm, o, r] for o in orders for r in repeats) for arm in ("alternate", "four"))
            totals["both" if a and b else "alternate_only" if a else "four_only" if b else "neither"] += 1
        totals["difference_pp"] = 100 * (totals["alternate_only"] - totals["four_only"]) / len(cases)
        check(totals == meta["counts"][name], "Incorrect paired contrast")
        counts[name] = totals
    return counts


if __name__ == "__main__":
    print(json.dumps(verify(Path(sys.argv[1])), indent=2))
