"""Cross-check every reachable financing state against the project's unmodified engine."""
import argparse
from collections import Counter
from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
import sys

from portfolios import HERE, build, exclusions
from study import available, start, step


def check(condition, detail):
    if not condition:
        raise ValueError(detail)


def engine_command(engine, action):
    if action.startswith("mortgage:"):
        name, args = "mortgage_property", {"space_key": action.split(":")[1]}
    elif action.startswith("sell_house:"):
        name = "sell_houses_or_hotel"
        args = {"sell_plan": [{"space_key": action.split(":")[1], "kind": "HOUSE", "count": 1}]}
    else:
        name, args = "declare_bankruptcy", {}
    command = {"schema_version": "v1", "decision_id": engine._pending_decision["decision_id"],
               "action": name, "args": args}
    _, events, _, _ = engine.apply_action(command)
    return events


def evaluate(checkout, cases):
    src = checkout / "python/packages/engine/src"
    sys.path.insert(0, str(src))
    from monopoly_engine import Engine
    from monopoly_engine.board import SPACE_INDEX_BY_KEY, SPACE_KEY_BY_INDEX

    totals = Counter()
    for c in cases:
        engine = Engine(seed=0, run_id="financing-fixture", players=[
            {"player_id": "p1", "name": "Payer"}, {"player_id": "p2", "name": "Creditor"}])
        payer = engine.state.players[0]
        payer.cash = c["entry_cash"]
        for d in c["deeds"]:
            space = engine.state.board[SPACE_INDEX_BY_KEY[d["key"]]]
            space.owner_id = payer.player_id
            space.houses = d["houses"]
            engine.state.bank.houses_remaining -= space.houses
        payment = {"amount": c["bill"], "reason": "AUDIT_BILL", "to_player_id": "p2"}
        decision = engine._request_payment(payer, payment, [], turn_index=0, rolled_double=False)
        engine._activate_debt_decision(decision, [])
        engine_command(engine, "mortgage:" + c["common_pledge"])
        initial = start(c)
        check(payer.cash == initial["cash"], "Prior mortgage diverged")
        queue = [(engine, initial)]
        visited = set()
        while queue:
            e, reference = queue.pop()
            signature = (frozenset(reference["pledged"]), reference["sold_house"])
            if signature in visited:
                continue
            visited.add(signature)
            decision = e._pending_decision
            check(decision["decision_type"] == "LIQUIDATION_DECISION", "Missing active decision")
            opts = decision["liquidation"]["options"]
            expected_menu = set(available(c, reference))
            actual_menu = {"declare"}
            actual_menu.update("mortgage:" + SPACE_KEY_BY_INDEX[i] for i in opts["mortgageable_space_indices"])
            actual_menu.update("sell_house:" + SPACE_KEY_BY_INDEX[i] for i in opts["sellable_building_space_indices"])
            check(actual_menu == expected_menu, f"Menu differs in {c['id']}")
            totals["distinct_nonterminal_states"] += 1
            for action in sorted(actual_menu):
                actual = deepcopy(e)
                events = engine_command(actual, action)
                predicted = step(c, reference, action)
                p = actual.state.players[0]
                check(p.cash == predicted["cash"] and p.bankrupt == predicted["declared"], "End cash differs")
                debit = any(event["type"] == "CASH_CHANGED" and
                            event["payload"] == {"player_id": "p1", "reason": "AUDIT_BILL", "delta": -c["bill"]}
                            for event in events)
                check(debit == predicted["paid"], "Payment debit differs")
                if not p.bankrupt:
                    keys = {SPACE_KEY_BY_INDEX[s.index] for s in actual.state.board if s.owner_id == "p1" and s.mortgaged}
                    check(keys == set(predicted["pledged"]), "Mortgages differ")
                    check(sum(s.houses for s in actual.state.board) ==
                          sum(d["houses"] for d in c["deeds"]) - int(predicted["sold_house"]), "Houses differ")
                if not predicted["terminal"]:
                    queue.append((actual, predicted))
                totals["legal_transitions"] += 1
        totals["portfolios"] += 1
    return {"comparisons": totals, "engine_sha256": sha256((src / "monopoly_engine/engine.py").read_bytes()).hexdigest(),
            "board_sha256": sha256((checkout / "contracts/data/board.json").read_bytes()).hexdigest()}


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--cases", type=Path, help="JSONL from run.py, default both pilot batches")
    args = cli.parse_args()
    cases = ([json.loads(line)["case"] for line in args.cases.read_bytes().splitlines()]
             if args.cases else build(81100, False, exclusions()) + build(81101, True, exclusions()))
    print(json.dumps(evaluate(HERE.parents[1], cases), indent=2))
