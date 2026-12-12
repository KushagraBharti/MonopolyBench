"""Branch at each historical debt, leaving original action and event streams intact."""
from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
import sys

if __package__:
    from .evidence_sources import release
else:
    from evidence_sources import release

ROOT = Path(__file__).resolve().parents[2]
AUDIT = ROOT / "docs/research_raw/paper_adversarial_2026-10-29/executable_audit"
sys.path.insert(0, str(AUDIT))
import run_audit as audit  # noqa: E402


def finance(source, opening, priority):
    engine, decision = deepcopy((source, opening))
    player = opening["player_id"]
    obligation = ("owed_amount", "owed_to_player_id", "reason")
    bill = tuple(opening["liquidation"].get(k) for k in obligation)
    debt, creditor, reason = bill
    history = []
    while decision and decision["decision_type"] == "LIQUIDATION_DECISION":
        if decision["player_id"] != player or tuple(decision["liquidation"].get(k) for k in obligation) != bill:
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
            cash = [e["payload"] for e in step["events"]
                    if e["type"] == "CASH_CHANGED" and e["payload"]["reason"] == reason]
            transfers = [(c["player_id"], c["delta"]) for c in cash]
            expected = [(player, -debt)] + ([(creditor, debt)] if creditor is not None else [])
            if transfers[:len(expected)] != expected:
                raise ValueError("Payment did not settle this creditor's bill")
            return {"paid": True, "steps": history}
        if audit.actor(engine, player).bankrupt:
            break
        if audit.actor(engine, player).cash <= before:
            raise ValueError("Non-increasing financing step")
    return {"paid": False, "steps": history}


def action_rows(game):
    with (game / "actions.jsonl").open("rb") as f:
        yield from map(json.loads, f)


def replay(game, entries, report):
    engine = audit.Engine(**audit.read(game / "config.json"))
    hashes = iter(audit.read(game / "event_hashes.json"))

    def compare(events):
        for event in events:
            if audit.sha(event) != next(hashes):
                raise ValueError("Historical event mismatch")

    for row in action_rows(game):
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
    data = release()
    pins = data["historical_audit_results"]
    for file, pin in (("inputs_manifest.json", "input_manifest_sha256"), ("run_audit.py", "runner_sha256")):
        if sha256((AUDIT / file).read_bytes()).hexdigest() != pins[pin]:
            raise ValueError(f"Changed archival dependency {file}")
    audit.check_inputs()
    rows = data["episodes_188"]
    entries = {r["decision_id"]: r for r in rows}
    if len(rows) != 188 or len(entries) != len(rows):
        raise ValueError("Incomplete or repeated historical debt")
    payable = {(r["game"], r["decision"]) for r in data["continuation_premises"]}
    expected = {r["decision_id"] for r in rows if (r["game"], r["decision"]) in payable}
    relevant = {k for k, r in entries.items() if r["S"] and r["cash"] + r["M0"] >= r["debt"]}
    report = {"branches": {"mortgage_property": {}, "sell_houses_or_hotel": {}}, "summary": {}}
    for game in sorted((AUDIT / "inputs").glob("g??")):
        replay(game, entries, report)
    if len(expected) != 131 or len(relevant) != 30 or "g7" not in report:
        raise ValueError("Population mismatch")
    for priority, results in report["branches"].items():
        if results.keys() != entries.keys():
            raise ValueError("Missing historical debt")
        if {k for k, result in results.items() if result["paid"]} != expected:
            raise ValueError(f"Changed payment set for {priority}")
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
