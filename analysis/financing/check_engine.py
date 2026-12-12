"""Cross-check every reachable financing state against the project's unmodified engine."""
import argparse
from collections import Counter
from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
import sys

if __package__:
    from .portfolios import HERE, build, exclusions
    from .study import available, start, step
else:
    from portfolios import HERE, build, exclusions
    from study import available, start, step


def check(condition, detail):
    if not condition:
        raise ValueError(detail)


def command(engine, action):
    if action.startswith("mortgage:"):
        name, args = "mortgage_property", {"space_key": action.split(":")[1]}
    elif action.startswith("sell_house:"):
        name = "sell_houses_or_hotel"
        args = {"sell_plan": [{"space_key": action.split(":")[1], "kind": "HOUSE", "count": 1}]}
    elif action == "declare":
        name, args = "declare_bankruptcy", {}
    else:
        raise ValueError(f"Unexpected financing action {action!r}")
    return {"schema_version": "v1", "decision_id": engine._pending_decision["decision_id"],
            "action": name, "args": args}


def engine_command(engine, action):
    _, events, _, _ = engine.apply_action(command(engine, action))
    return events


def engine_menu(decision):
    from monopoly_engine.board import SPACE_KEY_BY_INDEX

    opts = decision["liquidation"]["options"]
    types = {"declare_bankruptcy"}
    menu = {"declare"}
    for verb, name, field in (
        ("mortgage", "mortgage_property", "mortgageable_space_indices"),
        ("sell_house", "sell_houses_or_hotel", "sellable_building_space_indices"),
    ):
        if opts[field]:
            types.add(name)
        menu.update(f"{verb}:{SPACE_KEY_BY_INDEX[i]}" for i in opts[field])
    legal = [a["action"] for a in decision["legal_actions"]]
    check(set(legal) == types and len(legal) == len(types), "Engine action types differ from options")
    return menu


def check_payment(events, bill, paid):
    transfers = [(e["payload"]["player_id"], e["payload"]["delta"]) for e in events
                 if e["type"] == "CASH_CHANGED" and e["payload"].get("reason") == "AUDIT_BILL"]
    expected = [("p1", -bill), ("p2", bill)] if paid else []
    check(transfers == expected, "Incorrect or repeated bill transfer")


def open_debt(case, run_id="financing-fixture"):
    """Install only the opening fixture. All subsequent moves go through the engine."""
    from monopoly_engine import Engine
    from monopoly_engine.board import SPACE_INDEX_BY_KEY

    engine = Engine(seed=0, run_id=run_id, players=[
        {"player_id": "p1", "name": "Payer"}, {"player_id": "p2", "name": "Creditor"}])
    payer = engine.state.players[0]
    payer.cash = case["entry_cash"]
    for d in case["deeds"]:
        space = engine.state.board[SPACE_INDEX_BY_KEY[d["key"]]]
        space.owner_id = payer.player_id
        space.houses = d["houses"]
        engine.state.bank.houses_remaining -= space.houses
    payment = {"amount": case["bill"], "reason": "AUDIT_BILL", "to_player_id": "p2"}
    events = []
    decision = engine._request_payment(payer, payment, events, turn_index=0, rolled_double=False)
    check(decision is not None, "Fixture already covers the bill")
    # The recorded engine had a debt-specific hook. Current engines share
    # the same activation path across decision types. Let each emit its event.
    activate = getattr(engine, "_request_decision", None) or engine._activate_debt_decision
    activate(decision, events)
    check(events[-1]["type"] == "LLM_DECISION_REQUESTED"
          and events[-1]["payload"]["decision_id"] == decision["decision_id"], "Missing opening request")
    return engine, events


def evaluate(checkout, cases):
    src = checkout / "python/packages/engine/src"
    sys.path.insert(0, str(src))
    from monopoly_engine.board import SPACE_KEY_BY_INDEX

    totals = Counter()
    for index, c in enumerate(cases):
        engine, _ = open_debt(c)
        engine_command(engine, "mortgage:" + c["common_pledge"])
        initial = start(c)
        check(engine.state.players[0].cash == initial["cash"], "Prior mortgage diverged")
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
            expected_menu = set(available(c, reference))
            actual_menu = engine_menu(decision)
            check(actual_menu == expected_menu, f"Menu differs in {c.get('id', index)}")
            totals["distinct_nonterminal_states"] += 1
            for action in sorted(actual_menu):
                actual = deepcopy(e)
                events = engine_command(actual, action)
                predicted = step(c, reference, action)
                p = actual.state.players[0]
                check(p.cash == predicted["cash"] and p.bankrupt == predicted["declared"], "End cash differs")
                check_payment(events, c["bill"], predicted["paid"])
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
