"""Extend the frozen elimination audit to the opening decision of Game 7's debt."""
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
AUDIT = ROOT / "docs/research_raw/paper_adversarial_2026-10-29/executable_audit"
sys.path.insert(0, str(AUDIT))
import run_audit as audit  # noqa: E402


def check():
    audit.check_inputs()
    game = AUDIT / "inputs/g07"
    engine = audit.Engine(**audit.read(game / "config.json"))
    hashes = iter(audit.read(game / "event_hashes.json"))

    def compare(events):
        for event in events:
            if audit.sha(event) != next(hashes):
                raise ValueError("Game 7 prefix mismatch")

    for line in (game / "actions.jsonl").read_bytes().splitlines():
        row = json.loads(line)
        _, events, decision, _ = engine.advance_until_decision(max_steps=100000)
        compare(events)
        if row["decision_id"] != decision["decision_id"]:
            raise ValueError("Decision mismatch")
        if decision["decision_id"].endswith("-000338"):
            due = decision["liquidation"]["owed_amount"]
            graph = audit.exhaustive_financing(engine, decision, decision["player_id"], due)
            if due != 750 or not graph["exhausted"] or graph["paid"]:
                raise ValueError("Hotel lock failed")
            print(json.dumps(graph, indent=2))
            return
        _, events, _, _ = engine.apply_action(row["action"], decision_meta=row.get("decision_meta"))
        compare(events)
    raise ValueError("Opening debt missing")


if __name__ == "__main__":
    check()
