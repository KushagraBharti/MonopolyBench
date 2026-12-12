"""Branch at each historical debt, leaving original action and event streams intact."""
from copy import deepcopy
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
AUDIT = ROOT / "docs/research_raw/paper_adversarial_2026-10-29/executable_audit"
sys.path.insert(0, str(AUDIT))
import run_audit as audit  # noqa: E402


def finance(source, opening, priority):
    engine, decision = deepcopy((source, opening))
    player = opening["player_id"]
    debt = opening["liquidation"]["owed_amount"]
    history = []
    while decision and decision["decision_type"] == "LIQUIDATION_DECISION":
        if decision["player_id"] != player or decision["liquidation"]["owed_amount"] != debt:
            raise ValueError("Unexpected change of obligation")
        moves = audit.liquidation_actions(engine, decision)
        if not moves:
            break
        # Stable ties preserve board order within each action type.
        move = min(moves, key=lambda m: m[0] != priority)
        before = audit.actor(engine, player).cash
        decision, step = audit.apply_checked(engine, decision, *move)
        history.append(step)
        if audit.payment_in(step["events"], player, debt):
            return {"paid": True, "steps": history}
        if audit.actor(engine, player).bankrupt:
            break
        if audit.actor(engine, player).cash <= before:
            raise ValueError("Non-increasing financing step")
    return {"paid": False, "steps": history}


def replay(game, entries, report):
    engine = audit.Engine(**audit.read(game / "config.json"))
    hashes = iter(audit.read(game / "event_hashes.json"))

    def compare(events):
        for event in events:
            if audit.sha(event) != next(hashes):
                raise ValueError("Historical event mismatch")

    for line in (game / "actions.jsonl").read_bytes().splitlines():
        row = json.loads(line)
        _, events, decision, _ = engine.advance_until_decision(max_steps=100000)
        compare(events)
        if row["decision_id"] != decision["decision_id"]:
            raise ValueError("Decision mismatch")
        entry = entries.get(row["decision_id"])
        if entry:
            due = decision["liquidation"]["owed_amount"]
            if due != entry["debt"] or audit.actor(engine, decision["player_id"]).cash != entry["cash"]:
                raise ValueError("Incorrect opening balance")
            if (entry["game"], entry["decision"]) == (7, 338):
                graph = audit.exhaustive_financing(engine, decision, decision["player_id"], due)
                if due != 750 or not graph["exhausted"] or graph["paid"]:
                    raise ValueError("Hotel lock failed")
                report["g7"] = graph
            for priority, results in report["branches"].items():
                results[row["decision_id"]] = finance(engine, decision, priority)
        _, events, _, _ = engine.apply_action(row["action"], decision_meta=row.get("decision_meta"))
        compare(events)
    if next(hashes, None) is not None or not engine.is_game_over():
        raise ValueError("Incomplete historical replay")


def check():
    audit.check_inputs()
    data = ROOT / "docs/research_raw/paper_finalization_2026-11-14/integrated/data"
    entries = {r["decision_id"]: r for r in audit.read(data / "episodes_188.json")}
    relevant = {k for k, r in entries.items() if r["S"] and r["cash"] + r["M0"] >= r["debt"]}
    report = {"branches": {"mortgage_property": {}, "sell_houses_or_hotel": {}}, "summary": {}}
    for game in sorted((AUDIT / "inputs").glob("g??")):
        replay(game, entries, report)
    if len(entries) != 188 or len(relevant) != 30 or "g7" not in report:
        raise ValueError("Population mismatch")
    for priority, results in report["branches"].items():
        if results.keys() != entries.keys():
            raise ValueError("Missing historical debt")
        report["summary"][priority] = {
            "paid": sum(row["paid"] for row in results.values()),
            "retained_on_30": sum(results[k]["paid"] and all(
                s["action"] == "mortgage_property" for s in results[k]["steps"]) for k in relevant),
            "actions": sum(len(row["steps"]) for row in results.values()),
        }
    print(json.dumps(report, indent=2))
    print(json.dumps(report["summary"]), file=sys.stderr)


if __name__ == "__main__":
    check()
