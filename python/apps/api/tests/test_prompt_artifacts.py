import asyncio
import json

import pytest
from runner_scripts import Script, engine, roster, runner, tool, validator

from monopoly_arena import OpenRouterResult, build_single_player_config
from monopoly_arena.prompting import (
    PromptMemory, build_compact_decision, build_openrouter_tools,
    build_prompt_bundle, build_space_key_by_index,
)
from monopoly_engine import load_jsonl
from monopoly_telemetry import init_run_files


def test_retry_artifacts_identify_each_request_and_the_action_actually_applied(tmp_path):
    files = init_run_files(tmp_path / "runs", "game")
    router = Script(tool("buy_property", space_index="9"), "buy_property", "end_turn", "bad_tool", "bad_tool", "end_turn")
    asyncio.run(runner(files, router, max_turns=2).run())

    events = load_jsonl(files.events_path)
    assert [(e["payload"]["d1"], e["payload"]["d2"]) for e in events if e["type"] == "DICE_ROLLED"] == [
        (3, 6), (4, 1),
    ]
    rows = load_jsonl(files.decisions_path)
    actions = load_jsonl(files.actions_path)
    assert [a["action"]["action"] for a in actions] == ["buy_property", "end_turn"] * 2
    assert [r["phase"] for r in rows] == ["decision_started", "decision_resolved"] * 4
    assert [(r["retry_used"], r["fallback_reason"]) for r in rows[1::2]] == [
        (True, None), (False, None), (True, "malformed_after_retry"), (False, None),
    ]

    calls = iter(router.calls)
    for started, resolved, applied in zip(rows[::2], rows[1::2], actions, strict=True):
        decision_id = applied["decision_id"]
        assert started["decision_id"] == resolved["decision_id"] == decision_id
        assert started["request_start_ms"] is not None
        assert json.loads(started["prompt_payload_raw"]) == started["prompt_payload"]
        assert resolved["applied"] and resolved["final_action"] == applied["action"]
        assert resolved["request_start_ms"] == resolved["attempts"][0]["request_start_ms"]
        assert resolved["response_end_ms"] == resolved["attempts"][-1]["response_end_ms"]
        assert resolved["latency_ms"] >= 0
        emitted = events[resolved["emitted_event_seq_start"]:resolved["emitted_event_seq_end"] + 1]
        assert [e["event_id"] for e in emitted] == resolved["emitted_event_ids"]
        assert [e["type"] for e in emitted] == resolved["emitted_event_types"]
        assert emitted[0]["type"] == "LLM_DECISION_RESPONSE"
        response = emitted[0]["payload"]
        assert response["decision_id"] == decision_id
        assert response["valid"] is (not resolved["fallback_used"])
        assert response["error"] == ("fallback:malformed_after_retry" if resolved["fallback_reason"] else None)

        for index, attempt in enumerate(resolved["attempts"]):
            call = next(calls)
            prefix = f"decision_{decision_id}" + (f"_retry{index}" if index else "")
            system, user = call["messages"]
            assert (files.prompts_dir / f"{prefix}_system.txt").read_text() == system["content"]
            assert json.loads((files.prompts_dir / f"{prefix}_user.json").read_text()) == json.loads(user["content"])
            assert json.loads((files.prompts_dir / f"{prefix}_tools.json").read_text()) == call["tools"]
            assert json.loads((files.prompts_dir / f"{prefix}_response.json").read_text()) == attempt["raw_response"]
            parsed = json.loads((files.prompts_dir / f"{prefix}_parsed.json").read_text())
            assert (parsed["decision_id"], parsed["attempt_index"]) == (decision_id, index)
            assert parsed["final_action"] == applied["action"]
            assert parsed["validation_errors"] == attempt["validation_errors"]
    assert next(calls, None) is None
    assert [[a["outcome"] for a in row["attempts"]] for row in rows[1::2]] == [
        ["malformed", "valid"], ["valid"], ["malformed", "malformed"], ["valid"],
    ]


@pytest.fixture(scope="module")
def metered_game(tmp_path_factory):
    class MeteredScript(Script):
        async def create_chat_completion(self, **request):
            reply = await super().create_chat_completion(**request)
            # Two equal gateway charges. Only an absent flag may inherit the generation's BYOK status.
            if reply.response_json["id"] != "gen-3":
                missing = reply.response_json["id"] == "gen-1"
                reply.response_json["usage"] = {
                    "cost": None if missing else 0.5, "is_byok": None if missing else False,
                    "cost_details": {"upstream_inference_cost": None},
                }
            return reply

        async def get_generation(self, generation_id):
            data = {
                "id": generation_id, "total_cost": {"gen-1": 0.5, "gen-2": 0.5, "gen-3": 0}[generation_id],
                "usage": 0.009,
                "tokens_prompt": 10, "tokens_completion": 25,
                "native_tokens_prompt": 11, "native_tokens_completion": 26,
                "native_tokens_reasoning": 5, "native_tokens_cached": 3,
            }
            if generation_id != "gen-3":
                data.update(is_byok=True, upstream_inference_cost=1.25)
            return OpenRouterResult(True, 200, {"data": data}, None, None, "metadata")

    files = init_run_files(tmp_path_factory.mktemp("metered"), "game")
    players = roster()
    players[0] = build_single_player_config(player_id="p1", name="P1", openrouter_model_id="openai/gpt-oss-120b:free",
                                            reasoning={"effort": "low"})
    # Seed 44 sends p2 to the deed just bought by p1.
    router = MeteredScript(tool("buy_property", public_message="Mine.", private_thought="Secret bid"),
                           tool("end_turn", public_message="Holding cash."), "end_turn")
    asyncio.run(runner(files, router, seed=44, max_turns=2, players=players).run())
    return files, router


def test_generation_endpoint_backfills_usage_artifacts(metered_game):
    files, _ = metered_game
    byok, paid, free = load_jsonl(files.usage_attempts_path)
    assert [row["generation_id"] for row in (byok, paid, free)] == ["gen-1", "gen-2", "gen-3"]
    assert paid["accounting_status"] == "actual_openrouter_usage"
    assert paid["accounting_source"] == "chat_completion_usage_with_generation_backfill"
    assert (paid["prompt_tokens"], paid["completion_tokens"], paid["total_tokens"]) == (10, 25, 35)
    assert (paid["native_prompt_tokens"], paid["native_completion_tokens"], paid["native_total_tokens"]) == (11, 26, 37)
    assert (paid["reasoning_tokens"], paid["cached_tokens"]) == (5, 3)
    assert (byok["cost"], paid["cost"], free["cost"]) == (1.75, 0.5, 0)
    assert json.loads(files.cost_report_path.read_bytes())["total_actual_cost"] == 2.25


def test_player_settings_and_private_memory_stay_with_their_seat(metered_game):
    files, router = metered_game
    buy, post, rent = router.calls
    started, resolved, *_ = load_jsonl(files.decisions_path)
    prefix = f"decision_{started['decision_id']}"
    request = json.loads((files.quality_dir / f"{prefix}_request.txt").read_text())
    payload = json.loads((files.prompts_dir / f"{prefix}_user.json").read_text())
    assert request == buy
    assert request["model"] == resolved["openrouter_model_id"] == "openai/gpt-oss-120b:free"
    assert resolved["model_display_name"] == "gpt-oss-120b:free"
    assert not {"temperature", "max_tokens", "max_completion_tokens"}.intersection(request)
    assert request["reasoning"] == resolved["reasoning"] == payload["llm"]["reasoning"] == {"effort": "low"}
    assert "reasoning" not in rent and "Secret bid" not in json.dumps(rent)

    assert set(payload) == {"game_state", "action_state", "llm"}
    game, focus = payload["game_state"], payload["action_state"]
    assert set(game) == {"title", "metadata", "you", "others", "bank", "memory"}
    assert game["title"] == "game_state" and game["metadata"] == {"turn_index": 0, "you_player_id": "p1"}
    assert game["you"]["position"] == focus["scenario"]["landed_space"] == "ORIENTAL_AVENUE"
    assert len(game["others"]) == 3 and "space_name" not in json.dumps(game)
    assert all(p["get_out_of_jail_cards"] == 0 and "has_get_out_of_jail_card" not in p
               for p in [game["you"], *game["others"]])
    assert set(game["bank"]) == {"houses_remaining", "hotels_remaining", "unowned_space_keys"}
    assert set(focus) == {"title", "decision_type", "actor_player_id", "scenario", "available_actions"}
    assert focus["title"] == "action_state" and focus["actor_player_id"] == "p1"
    assert focus["decision_type"] == "BUY_OR_AUCTION_DECISION"
    assert set(focus["available_actions"]) == {"buy_property", "start_auction"}

    owner = json.loads(post["messages"][1]["content"])["game_state"]
    deed, = owner["you"]["holdings"]["owned"]
    assert deed["space_key"] == "ORIENTAL_AVENUE" and "name" not in deed
    assert deed["space_key"] not in owner["bank"]["unowned_space_keys"]
    assert owner["memory"]["your_private_thoughts_last_10"] == [{"turn_index": 0, "thought": "Secret bid"}]
    memory = json.loads(rent["messages"][1]["content"])["game_state"]["memory"]
    assert memory["your_private_thoughts_last_10"] == []
    assert [(row["turn_index"], row["player_id"], row["action"], row["message"])
            for row in memory["public_timeline_last_20"]] == [
        (0, "p1", "bought ORIENTAL_AVENUE for $100", "Mine."), (0, "p1", "ended turn", "Holding cash."),
        (1, "p2", "paid $6 rent to p1 on ORIENTAL_AVENUE", None),
    ]


def _action_state(decision):
    validator("decision").validate(decision)
    prompt = build_prompt_bundle(decision, roster()[0], memory=PromptMemory(),
                                 space_key_by_index=build_space_key_by_index())
    focus = prompt.user_payload["action_state"]
    assert focus["decision_type"] == decision["decision_type"]
    assert {"position", "jail_turns", "cash", "decision_id"}.isdisjoint(focus.keys() | focus["scenario"].keys())
    return focus


def test_jail_menu_excludes_unavailable_card():
    game = engine()
    player = game.state.players[0]
    player.in_jail, player.position = True, 10
    _, _, decision, _ = game.advance_until_decision()
    focus = _action_state(decision)
    assert focus["decision_type"] == "JAIL_DECISION" and "jail_turns" not in json.dumps(focus)
    assert focus["scenario"]["options"] == {
        "can_pay_fine": True, "can_roll_for_doubles": True, "can_use_jail_card": False,
    }
    assert set(focus["available_actions"]) == {"pay_jail_fine", "roll_for_doubles"}


def _owner_with_one_house():
    game = engine()
    for index in (1, 3, 5, 12):
        game.state.board[index].owner_id = "p1"
    game.state.board[1].houses = 1
    game.state.bank.houses_remaining -= 1
    game.state.board[12].mortgaged = True
    return game


def test_post_turn_menu_and_public_memory_follow_a_two_deed_build():
    game = _owner_with_one_house()
    _, _, purchase, _ = game.advance_until_decision()
    _, _, decision, _ = game.apply_action({
        "schema_version": "v1", "decision_id": purchase["decision_id"], "action": "buy_property", "args": {},
    })
    focus = _action_state(decision)
    assert focus["scenario"]["note"].startswith("Choose exactly one post-turn action now.")
    options = focus["scenario"]["options"]
    assert options["buildable_space_keys"] == ["BALTIC_AVENUE"]
    assert options["sellable_building_space_keys"] == ["MEDITERRANEAN_AVENUE"]
    assert options["unmortgageable_space_keys"] == ["ELECTRIC_COMPANY"]
    tools = {tool["function"]["name"]: tool["function"]["parameters"]
             for tool in build_openrouter_tools(build_compact_decision(decision))}
    assert set(focus["available_actions"]) == tools.keys() == {
        "end_turn", "propose_trade", "mortgage_property", "unmortgage_property",
        "build_houses_or_hotel", "sell_houses_or_hotel",
    }
    plan = [{"space_key": key, "kind": "HOUSE", "count": 1}
            for key in ("BALTIC_AVENUE", "MEDITERRANEAN_AVENUE")]
    for action, field in (("build_houses_or_hotel", "build_plan"), ("sell_houses_or_hotel", "sell_plan")):
        assert field in tools[action]["required"] and field in tools[action]["properties"]

    _, events, _, _ = game.apply_action({
        "schema_version": "v1", "decision_id": decision["decision_id"], "action": "build_houses_or_hotel",
        "args": {"build_plan": plan}, "public_message": "Building.", "private_thought": "Internal.",
    })
    memory = PromptMemory()
    for event in events:
        memory.update(event)
    item, = memory.snapshot_for_player("p2")["public_timeline_last_20"]
    assert item["player_id"] == "p1" and item["message"] == "Building."
    assert item["event_type"] == "BUILDINGS_BUILT"
    assert item["action"] == "built 1 house on BALTIC_AVENUE and built 1 house on MEDITERRANEAN_AVENUE"


def test_liquidation_focus_reports_the_debt_and_only_real_financing_options():
    game = _owner_with_one_house()
    game.state.players[0].cash = 90
    for index in (6, 8, 9):
        game.state.board[index].owner_id = "p2"
        game.state.board[index].houses = 3
        game.state.bank.houses_remaining -= 3
    _, _, decision, _ = game.advance_until_decision()
    focus = _action_state(decision)
    scenario = focus["scenario"]
    assert scenario["note"].startswith("Choose exactly one liquidation action now.")
    assert (scenario["owed_to_player_id"], scenario["owed_amount"], scenario["shortfall"]) == ("p2", 300, 210)
    assert scenario["options"] == {
        "mortgageable_space_keys": ["READING_RAILROAD"],
        "sellable_building_space_keys": ["MEDITERRANEAN_AVENUE"],
    }
    assert set(focus["available_actions"]) == {"mortgage_property", "sell_houses_or_hotel", "declare_bankruptcy"}
