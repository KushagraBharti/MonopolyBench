import json
import os

from fastapi.testclient import TestClient

from monopoly_api.decision_index import DecisionIndex, file_stamp
from monopoly_api.main import app, run_manager
from monopoly_telemetry import init_run_files


def test_live_and_saved_decisions_preserve_order_attempts_and_resolution(tmp_path, monkeypatch) -> None:
    files = init_run_files(tmp_path, "run")
    monkeypatch.setattr(run_manager.saved, "root", tmp_path)
    files.write_decision({"decision_id": "a", "phase": "decision_started", "player_id": "p1"})
    files.write_decision({"decision_id": "b", "phase": "decision_started", "player_id": "p2"})
    files.write_decision({
        "decision_id": "a", "phase": "decision_resolved", "latency_ms": 150,
        "final_action": {"action": "buy_property"}, "retry_used": True, "fallback_used": False,
    })
    for attempt in (1, 0):
        files.write_prompt_artifacts(
            decision_id="a", attempt_index=attempt, system_prompt=f"prompt {attempt}",
            user_payload={"decision": {"decision_id": "a"}}, tools=[{"name": "buy_property"}],
            response={"ok": True},
            parsed={"parsed_tool_call": {"name": "buy_property"}, "validation_errors": [] if attempt else ["invalid"]},
        )
    (files.prompts_dir / "decision_a_unknown.json").write_text("{}")
    (files.prompts_dir / "decision_ab_system.txt").write_text("other")
    # Parsing the model reply does not prove the engine applied the action.
    (files.prompts_dir / "decision_b_parsed.json").write_text(json.dumps({
        "final_action": {"action": "end_turn"}, "tool_action": {"action": "end_turn"},
    }))
    client = TestClient(app)
    base = "/runs/run/decisions"
    saved = client.get(base + "/a").json()
    assert saved["final_action"]["action"] == "buy_property" and saved["timing"]["latency_ms"] == 150
    first, retry = saved["attempts"]
    assert first["attempt_index"] == 0 and first["system_prompt"] == "prompt 0"
    assert first["user_payload"]["decision"]["decision_id"] == "a"
    assert first["validation_errors"] == ["invalid"] and "unknown" not in first
    assert retry["attempt_index"] == 1 and retry["system_prompt"] == "prompt 1"
    assert retry["response"]["ok"] and retry["tools"] == [{"name": "buy_property"}]
    assert retry["parsed_tool_call"]["name"] == "buy_property"
    legacy = client.get(base).json()
    assert "next_cursor" not in legacy
    assert [row["decision_id"] for row in legacy["decisions"]] == ["a", "b"]
    page = client.get(base + "?limit=1&cursor=0").json()
    assert page["next_cursor"] == 1 and page["decisions"] == legacy["decisions"][:1]
    last = client.get(base + "?limit=1&cursor=1").json()
    assert last["next_cursor"] is None and last["decisions"] == legacy["decisions"][1:]
    monkeypatch.setattr(run_manager, "_decision_index", DecisionIndex(files))
    monkeypatch.setattr(run_manager, "_run_id", files.run_id)
    monkeypatch.setattr(run_manager, "_finished_stamp", file_stamp(files.decisions_path))
    recent = client.get("/run/decisions/recent?limit=2").json()["decisions"]
    assert recent == legacy["decisions"][::-1]
    assert recent[1]["retry_used"] is True and recent[1]["fallback_used"] is False
    assert client.get("/run/decision/a").json() == saved
    pending = client.get(base + "/b").json()
    assert pending["attempts"][0]["tool_action"] == {"action": "end_turn"}
    assert pending["final_action"] is None
    # Restoring the last game on disk must not pair its prompts with the previous action.
    restored = files.decisions_path.read_bytes().replace(b'"p1"', b'"p3"')
    files.decisions_path.write_bytes(restored)
    (files.prompts_dir / "decision_a_user.json").write_text('{"player_id":"p3"}')
    bundle = client.get(base + "/a").json()
    assert bundle["summary"]["player_id"] == bundle["attempts"][0]["user_payload"]["player_id"] == "p3"
    assert client.get("/run/decision/a").json() == bundle
    assert client.get("/run/decisions/recent").json()["decisions"][1]["player_id"] == "p3"


def test_saved_history_follows_replacement_partial_tails_and_compact_prompt_files(tmp_path, monkeypatch):
    files = init_run_files(tmp_path, "replaced")
    monkeypatch.setattr(run_manager.saved, "root", tmp_path)
    client = TestClient(app)
    base = "/runs/replaced/decisions"
    row = {"decision_id": "a", "phase": "decision_started", "timestamp": "one\u2028two"}
    files.decisions_path.write_text(json.dumps(row, ensure_ascii=False) + '\n{"decision_id":"b"')
    assert client.get(base).json()["decisions"][0]["timestamp"] == "one\u2028two"
    with files.decisions_path.open("a") as ledger:
        ledger.write('}\n')
    assert [row["decision_id"] for row in client.get(base).json()["decisions"]] == ["a", "b"]
    # Replace the entire log with the same size and modification time.
    replacement = tmp_path / "restored"
    replacement.write_bytes(files.decisions_path.read_bytes().replace(b'"b"', b'"c"'))
    previous = files.decisions_path.stat()
    os.utime(replacement, ns=(previous.st_atime_ns, previous.st_mtime_ns))
    replacement.replace(files.decisions_path)
    assert client.get(base + "/b").status_code == 404
    assert client.get(base + "/c").json()["attempts"] == []
    long_id = "d" * 260
    files.write_prompt_artifacts(decision_id=long_id, attempt_index=2, system_prompt="compact",
                                 user_payload=None, tools=None, response=None, parsed=None)
    compact = client.get(base + "/" + long_id).json()
    assert compact["summary"] is None
    assert compact["attempts"][0]["system_prompt"] == "compact"
    assert compact["attempts"][0]["attempt_index"] == 2
