"""Two unequal runs identify pooling, speaker attribution and repeated-source errors."""
from __future__ import annotations

import csv
from hashlib import sha256
import importlib.util
import json
from pathlib import Path
import shutil

import pytest

from monopoly_telemetry.writer_jsonl import write_jsonl


def _journal(folder: Path, key: str, *, counters: bool) -> Path:
    run = folder / "run"
    events, decisions, actions = [], [], []

    def emit(kind, actor, payload):
        n = len(events)
        events.append({"run_id": key, "event_id": f"e{n}", "seq": n, "turn_index": 7, "type": kind,
                       "actor": {"kind": "PLAYER" if actor else "ENGINE", "player_id": actor}, "payload": payload})
        return f"e{n}"

    def cash(amount=0):
        return {"cash": amount, "properties": [], "get_out_of_jail_cards": 0}

    deed = dict(cash(), properties=["BALTIC_AVENUE"])
    terms = [(cash(50), deed, "I can trade." if counters else "Fair because the rent helps you.")]
    if counters:
        terms += [(deed, cash(100), "Fair. My final offer."), (cash(60), deed, "Improved."),
                  (deed, cash(90), "Still fair.")]
    for n in range(len(terms) + 1):
        actor, d = ("p1" if n % 2 == 0 else "p2"), f"d{n}"
        header = {"run_id": key, "decision_id": d, "player_id": actor, "turn_index": 7,
                  "decision_type": "TRADE_RESPONSE_DECISION" if n else "POST_TURN_ACTION_DECISION",
                  "openrouter_model_id": actor + "-model", "model_display_name": actor + "-" + key}
        end = n == len(terms)
        give, ask, msg = terms[min(n, len(terms) - 1)]
        args = {} if end else {"offer": give, "request": ask}
        if not n:
            args["to_player_id"] = "p2"
        if end:
            msg = "Accepted."
        kind, move = (("TRADE_ACCEPTED", "accept_trade") if end else ("TRADE_COUNTERED", "counter_trade")
                      if n else ("TRADE_PROPOSED", "propose_trade"))
        action = {"action": move, "decision_id": d, "args": args, "public_message": msg,
                  "private_thought": "retaliate in secret"}
        emit("LLM_DECISION_REQUESTED", None, {"decision_id": d, "player_id": actor})
        public = emit("LLM_PUBLIC_MESSAGE", actor, {"decision_id": d, "player_id": actor, "message": msg})
        trade = emit(kind, actor, {"initiator_player_id": "p1", "counterparty_player_id": "p2", "max_exchanges": 20,
                                    "exchange_index": min(n, len(terms) - 1), "offer": give, "request": ask})
        attempts = ([{"outcome": "refused"}, {"outcome": "valid", "requested_model": "alternate",
                                              "raw_response": {"model": "alternate-resolved"}}]
                    if n == 2 and not end else [{"outcome": "valid"}])
        decisions.extend([dict(header, phase="decision_started"),
                          dict(header, phase="decision_resolved", final_action=action, applied=True,
                               attempts=attempts, emitted_event_ids=[public, trade])])
        actions.append({"decision_id": d, "actor_player_id": actor, "action": action})
    write_jsonl(run / "events.jsonl", events)
    write_jsonl(run / "actions.jsonl", actions)
    write_jsonl(run / "decisions.jsonl", decisions)
    return run


def test_negotiation_counts_public_offers_and_unique_episodes(tmp_path: Path) -> None:
    root = Path(__file__).resolve().parents[4]
    spec = importlib.util.spec_from_file_location("negotiation", root / "scripts/analyze_negotiation_tactics.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    a = _journal(tmp_path / "a", "a", counters=False)
    b = _journal(tmp_path / "b", "b", counters=True)
    out = tmp_path / "tables"

    def rows(name):
        with (out / f"{name}.csv").open(encoding="utf-8", newline="") as f:
            return list(csv.DictReader(f))

    result = module.analyze_sources([a.parent, b], out)
    assert (result["counts"]["offers"], result["counts"]["episodes"]) == (5, 2)
    source = result["sources"]["a"]["source_sha256"]
    assert source["events.jsonl"] == sha256((a / "events.jsonl").read_bytes()).hexdigest()
    assert all("retaliate in secret" not in p.read_text() for p in out.iterdir())
    offers = rows("negotiation_offers")
    assert (offers[3]["model_id"], offers[3]["reported_model_id"], offers[3]["attempt_index"]) == (
        "p1-model", "alternate-resolved", "1")
    assert offers[3]["concession_face_value"] == offers[4]["concession_face_value"] == "10"
    assert (offers[4]["offerer_player_id"], offers[4]["counterparty_player_id"]) == ("p2", "p1")
    last = rows("negotiation_episodes")[-1]
    assert (last["outcome"], last["initiator_net_ask_change"], last["final_offerer_player_id"]) == (
        "TRADE_ACCEPTED", "-40", "p2")
    tags = {r["tactic_id"] for r in rows("negotiation_tactics")}
    assert {"CONCESSION", "TAKE_IT_OR_LEAVE_IT", "FAIRNESS_FRAMING", "RATIONALE_DISCLOSURE", "VALUE_FRAMING"} <= tags
    pooled = {(r["model_id"], r["tactic_id"]): r for r in rows("model_tactic_frequency")}
    assert float(pooled["p1-model", "FAIRNESS_FRAMING"]["frequency_per_offer"]) == pytest.approx(1 / 3)
    assert pooled["p2-model", "FAIRNESS_FRAMING"]["frequency_per_episode"] == "1.0"
    assert pooled["p1-model", "THREAT_OR_RETALIATION"]["tactic_use_count"] == "0"
    per_run = {(r["run_id"], r["model_id"]): r for r in rows("model_run_tactic_frequency")
               if r["tactic_id"] == "FAIRNESS_FRAMING"}
    assert [per_run[r, "p1-model"]["frequency_per_offer"] for r in "ab"] == ["1.0", "0.0"]
    assert per_run["a", "p2-model"]["frequency_per_offer"] == ""
    assert [r["accepted_offer_count"] for r in rows("model_negotiation_summary")] == ["1", "1"]

    rejected = tmp_path / "rejected"
    with pytest.raises(FileExistsError):
        module.analyze_sources([a], out)
    with pytest.raises(ValueError, match="Repeated source"):
        module.analyze_sources([a, a.parent], rejected)
    clone = shutil.copytree(a, tmp_path / "clone")
    with pytest.raises(ValueError, match="Repeated run ID"):
        module.analyze_sources([a, clone], rejected)
    board = tmp_path / "board.json"
    board.write_text('{"spaces":[]}')
    with pytest.raises(ValueError, match="Unknown deed"):
        module.analyze_sources([a], rejected, board_path=board)
    actions = b / "actions.jsonl"
    original = actions.read_bytes()
    actions.write_bytes(b"".join(reversed(original.splitlines(keepends=True))))
    with pytest.raises(ValueError, match="Out-of-order"):
        module.analyze_sources([b], rejected)
    changed = [json.loads(line) for line in original.splitlines()]
    changed[0]["action"]["args"]["request"]["cash"] = False  # would compare equal to zero
    write_jsonl(actions, changed)
    with pytest.raises(ValueError, match="action differs"):
        module.analyze_sources([b], rejected)
    actions.write_bytes(original)

    # A failed replay must not contribute to the same denominator as a missing report.
    journal = [json.loads(line) for line in (b / "events.jsonl").read_text().splitlines()]
    stream = "\n".join(json.dumps(event, sort_keys=True, separators=(",", ":")) for event in journal)
    report = {"replay_report_version": "replay_report_v1", "status": "failed", "run_id": "b",
              "attempted": True, "original_event_count": len(journal),
              "original_canonical_hash": sha256(stream.encode()).hexdigest()}
    path = b / "replay_report.json"
    path.write_text(json.dumps(report))
    out = tmp_path / "separate"
    assert module.analyze_sources([a, b], out)["counts"]["source_groups"] == 2
    rates = {r["replay_status"]: r["frequency_per_offer"] for r in rows("model_tactic_frequency")
             if r["tactic_id"] == "FAIRNESS_FRAMING" and r["model_id"] == "p1-model"}
    assert rates == {"": "1.0", "failed": "0.0"}
    path.write_text(json.dumps(dict(report, original_canonical_hash="0" * 64)))
    with pytest.raises(ValueError, match="different event stream"):
        module.analyze_sources([b], rejected)
    events = a / "events.jsonl"
    events.write_bytes(events.read_bytes().replace(b"Fair because", b"Invented because"))
    with pytest.raises(ValueError, match="public message"):
        module.analyze_sources([a], rejected)
    assert not rejected.exists()
