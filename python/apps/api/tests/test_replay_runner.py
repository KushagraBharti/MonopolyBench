import asyncio
import json

from runner_scripts import Script, engine, runner, tool, validator

from monopoly_arena.action_validation import validate_action_payload
from monopoly_arena.replay_verification import write_replay_verification_artifacts
from monopoly_engine import load_jsonl
from monopoly_telemetry import init_run_files


def _play_turn(tmp_path, router):
    """Compare live artifacts to a fresh engine, including the legal menu before each action."""
    files = init_run_files(tmp_path / "runs", "game")
    live = runner(files, router)
    initial = live.get_snapshot()
    state_schema = validator("state")
    state_schema.validate(initial)
    assert initial["active_player_id"] == "p1" and initial["turn_index"] == 0
    assert initial["run_id"] == files.run_id and initial["phase"] == "START_TURN"
    assert [s["index"] for s in initial["board"]] == list(range(40))
    assert all(s["kind"] and s["name"] for s in initial["board"])
    asyncio.run(live.run())

    events = load_jsonl(files.events_path)
    assert len({e["event_id"] for e in events}) == len(events)
    event_schema, decision_schema = validator("event"), validator("decision")
    for index, event in enumerate(events):
        event_schema.validate(event)
        assert event["seq"] == index and event["run_id"] == files.run_id
    assert events[2]["payload"] == {"d1": 3, "d2": 6, "is_double": False}
    assert events[3]["payload"] == {"from": 0, "to": 9, "passed_go": False}

    replay = engine()
    replayed = []
    for row in load_jsonl(files.actions_path):
        _, before, decision, _ = replay.advance_until_decision()
        decision_schema.validate(decision)
        assert decision["decision_id"] == row["decision_id"]
        assert validate_action_payload(row["action"]) == (True, [])
        assert row["decision_meta"] == {"valid": True, "error": None}
        _, after, _, _ = replay.apply_action(row["action"], decision_meta=row["decision_meta"])
        replayed.extend(before + after)
    assert replay.is_game_over() and replayed == events
    final = live.get_snapshot()
    state_schema.validate(final)
    assert replay.get_snapshot() == final
    return files, events, final


def test_illegal_bid_retries_against_the_same_auction_then_settles(tmp_path):
    router = Script("start_auction", tool("bid_auction", bid_amount=0), tool("bid_auction", bid_amount=25),
                    "drop_out", "drop_out", "drop_out", "end_turn")
    files, _, final = _play_turn(tmp_path, router)
    assert final["board"][9]["owner_id"] == "p2" and final["players"][1]["cash"] == 1475

    # Only the action belongs to the client. Check the real accepted bid at
    # this boundary rather than maintaining a separate synthetic payload.
    bid = next(row["action"] for row in load_jsonl(files.actions_path) if row["action"]["action"] == "bid_auction")
    assert validate_action_payload(bid)[0]
    assert not validate_action_payload({**bid, "args": {"bid_amount": "25"}})[0]
    assert not validate_action_payload({**bid, "public_message": None})[0]
    assert not validate_action_payload({**bid, "decision_meta": {"valid": True}})[0]
    assert not validate_action_payload({**bid, "action": "win_auction"})[0]

    first_bid, retry, next_bid = router.calls[1:4]
    params = {t["function"]["name"]: t["function"]["parameters"] for t in first_bid["tools"]}
    assert set(params) == {"bid_auction", "drop_out"}
    assert "bid_amount" in params["bid_auction"]["required"] and "bid_amount" in params["bid_auction"]["properties"]
    focus = json.loads(first_bid["messages"][1]["content"])["action_state"]
    assert focus["decision_type"] == "AUCTION_BID_DECISION"
    assert set(focus["available_actions"]) == params.keys()
    assert not {"cash", "position", "space_index"}.intersection(focus["scenario"])
    assert focus["scenario"]["property_space"] == "CONNECTICUT_AVENUE"
    assert (focus["scenario"]["current_high_bid"], focus["scenario"]["min_next_bid"]) == (0, 1)
    correction = json.loads(retry["messages"][1]["content"])["action_state"]
    notes = correction["scenario"].pop("notes")
    assert correction == focus and any("Previous action was not legal in the current game state" in n for n in notes)
    assert json.loads(next_bid["messages"][1]["content"])["action_state"]["scenario"]["min_next_bid"] == 26
    resolved = load_jsonl(files.decisions_path)[3]
    invalid, valid = resolved["attempts"]
    assert resolved["retry_used"] and not resolved["fallback_used"]
    assert (invalid["outcome"], invalid["reason"], valid["outcome"]) == ("illogical", "bid_below_minimum", "valid")


def test_replay_matches_event_stream_with_trade(tmp_path):
    offer = {"cash": 0, "properties": ["CONNECTICUT_AVENUE"], "get_out_of_jail_cards": 0}
    request = {"cash": 160, "properties": [], "get_out_of_jail_cards": 0}
    trade = tool("propose_trade", to_player_id="p2", offer=offer, request=request)
    router = Script("buy_property", trade, "accept_trade", "end_turn")
    files, events, final = _play_turn(tmp_path, router)
    assert final["board"][9]["owner_id"] == "p2"
    assert [p["cash"] for p in final["players"]] == [1540, 1340, 1500, 1500]
    purchase, = [event for event in events if event["type"] == "PROPERTY_PURCHASED"]
    assert purchase["payload"] == {"player_id": "p1", "space_index": 9, "price": 120}
    focus = json.loads(router.calls[2]["messages"][1]["content"])["action_state"]
    assert focus["decision_type"] == "TRADE_RESPONSE_DECISION" and focus["actor_player_id"] == "p2"
    assert set(focus["available_actions"]) == {"accept_trade", "reject_trade", "counter_trade"}
    assert focus["scenario"] == {
        "counterparty_player_id": "p1", "max_exchanges": 20, "exchange_index": 0, "history": [],
        "current_offer": {"from_player_id": "p1", "if_you_accept": {"you_give": request, "you_receive": offer}},
    }

    report = json.loads(files.replay_report_path.read_text())
    assert report["status"] == report["state_status"] == report["artifact_status"] == "passed"
    assert report["original_canonical_hash"] == report["replay_canonical_hash"]
    assert [s["event"] for s in load_jsonl(files.replay_steps_path)] == events
    navigation = json.loads(files.replay_navigation_path.read_text())
    assert [events[i]["type"] for i in navigation["negotiations"]] == ["TRADE_PROPOSED", "TRADE_ACCEPTED"]
    assert len(navigation["model_decisions"]) == 8
    flags = load_jsonl(files.replay_flags_path)
    assert [f["step_index"] for f in flags] == navigation["important_steps"]

    # Alter only an observation. The same economic outcome must still replay.
    response = next(e for e in events if e["type"] == "LLM_DECISION_RESPONSE")
    response["payload"].update(valid=False, error="fallback:illogical_after_retry")
    files.events_path.write_text("".join(json.dumps(event) + "\n" for event in events))
    report = write_replay_verification_artifacts(files)
    assert report["status"] == "state_passed_artifact_failed"
    assert json.loads(files.state_replay_report_path.read_text())["status"] == "passed"
    artifact = json.loads(files.artifact_replay_report_path.read_text())
    assert artifact["status"] == "failed" and artifact["first_mismatch_original_event"] == response
