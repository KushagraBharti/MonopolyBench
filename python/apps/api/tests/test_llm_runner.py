import asyncio
import json
from dataclasses import replace

import pytest
from runner_scripts import Script, roster, runner, tool

from monopoly_arena import OpenRouterResult, build_single_player_config
from monopoly_arena.replay_verification import completed_run_exists
from monopoly_engine import load_jsonl
from monopoly_telemetry import init_run_files


def test_static_run_artifacts_are_written_without_system_prompt_text(tmp_path):
    files = init_run_files(tmp_path / "runs", "game")
    provider = {"only": ["test"], "allow_fallbacks": False}
    players = [replace(p, system_prompt=f"private instructions for {p.player_id}", provider=provider) for p in roster()]
    settings = dict(seed=321, max_turns=7, ts_step_ms=5, max_trade_exchanges=3, max_auction_actions=9)
    runner(files, Script(), players=players, **settings)

    config = json.loads(files.run_config_path.read_text())
    public = json.loads(files.players_path.read_text())["players"]
    seats = json.loads(files.seat_assignment_path.read_text())["assignments"]
    assert settings.items() <= config.items()
    assert config["prompt_pipeline"]["status"] == "versioned_refusal_recovery"
    assert config["response_policy"]["fallback_models"] == {"anthropic/claude-opus-5.5": "anthropic/claude-opus-4.8"}
    assert config["players"] == public and config["seat_assignment"] == seats
    assert all(p["system_prompt_logged"] is False and p["provider"] == provider for p in public)
    assert "private instructions" not in json.dumps(config)
    assert [(s["player_id"], s["seat_index"], s["turn_order"]) for s in seats] == [
        (p.player_id, i, i) for i, p in enumerate(players)
    ]
    recovery = json.loads((files.run_dir / "recovery_prompts.json").read_text())
    assert recovery == {p.player_id: p.system_prompt for p in players}


def test_generation_endpoint_backfills_usage_artifacts(tmp_path):
    class MeteredScript(Script):
        async def get_generation(self, generation_id):
            data = {
                "id": generation_id, "total_cost": {"gen-1": 0.0015, "gen-2": 0}[generation_id],
                "usage": 0.009, "tokens_prompt": 10, "tokens_completion": 25,
                "native_tokens_prompt": 11, "native_tokens_completion": 26,
                "native_tokens_reasoning": 5, "native_tokens_cached": 3,
            }
            return OpenRouterResult(True, 200, {"data": data}, None, None, "metadata")

    files = init_run_files(tmp_path / "runs", "game")
    asyncio.run(runner(files, MeteredScript("buy_property", "end_turn")).run())
    paid, free = load_jsonl(files.usage_attempts_path)
    assert paid["accounting_status"] == "actual_openrouter_usage"
    assert paid["accounting_source"] == "chat_completion_usage_with_generation_backfill"
    assert (paid["prompt_tokens"], paid["completion_tokens"], paid["total_tokens"]) == (10, 25, 35)
    assert (paid["native_prompt_tokens"], paid["native_completion_tokens"], paid["native_total_tokens"]) == (11, 26, 37)
    assert (paid["reasoning_tokens"], paid["cached_tokens"]) == (5, 3)
    assert (paid["cost"], free["cost"]) == (0.0015, 0)
    assert json.loads(files.cost_report_path.read_text())["total_actual_cost"] == 0.0015


def test_rejected_call_can_resume_the_same_private_decision_without_replaying_a_purchase(tmp_path):
    costs = iter((0.001, 0.002, 0.004))

    class PricedScript(Script):
        async def create_chat_completion(self, **request):
            reply = await super().create_chat_completion(**request)
            if reply.ok:
                reply.response_json["usage"] = {"cost": next(costs)}
            return reply

    files = init_run_files(tmp_path / "runs", "game")
    players = roster()
    players[0] = build_single_player_config(player_id="p1", name="P1", openrouter_model_id="anthropic/claude-opus-5.5")
    refusal = OpenRouterResult(True, 200, {"choices": [{"message": {"refusal": "Declined"}}]}, None, None, "refused")
    rejected = OpenRouterResult(False, 429, None, "Rate limited", "http_429", None)
    router = PricedScript(tool("buy_property", private_thought="Remember the purchase"), refusal, rejected)
    game = runner(files, router, players=players)
    with pytest.raises(RuntimeError, match="Infrastructure failure"):
        asyncio.run(game.run())

    events = load_jsonl(files.events_path)
    actions = load_jsonl(files.actions_path)
    assert events[-1]["type"] == "LLM_DECISION_REQUESTED" and not files.summary_path.exists()
    assert [row["action"]["action"] for row in actions] == ["buy_property"]
    pending = events[-1]["payload"]["decision_id"]
    original = json.loads((files.prompts_dir / f"decision_{pending}_parsed.json").read_text())
    assert original["outcome"] == "refused" and original["sequence_meta"]["response_condition"] == "standard"
    path = files.prompts_dir / f"decision_{pending}_retry1_parsed.json"
    failed = path.read_bytes()
    parsed = json.loads(failed)
    assert parsed["sequence_meta"]["response_condition"] == "same_model_without_private_thought"
    assert parsed["final_action"] is None and parsed["fallback_used"] is False
    assert parsed["openrouter_error_type"] == parsed["reason"] == "http_429"
    assert parsed["outcome"] == "infrastructure_failure"
    ledger = files.run_dir / "calls"
    original_calls = {p: p.read_bytes() for p in ledger.glob("*.json")}
    assert len(original_calls) == len(router.calls) == 3

    retry = PricedScript({"type": "function", "function": {"name": "end_turn", "arguments": '{"public_message":""}'}})
    recovered = runner(files, retry, players=players, resume_actions=actions, resume_events=events)
    assert recovered.get_snapshot() == game.get_snapshot()
    asyncio.run(recovered.run())
    assert retry.calls == [router.calls[-1]]
    assert "Remember the purchase" in retry.calls[0]["messages"][1]["content"]
    archived, = (files.prompts_dir / "prior_evidence").glob(f"{path.name}.*")
    assert archived.read_bytes() == failed
    correction = json.loads(path.read_bytes())
    assert correction["final_action"]["action"] == "end_turn" and "private_thought" not in correction["final_action"]
    assert correction["outcome"] == "valid" and not correction["fallback_used"]
    assert correction["requested_model"] == retry.calls[0]["model"] == players[0].openrouter_model_id
    assert correction["sequence_meta"]["model_fallback_used"] is False
    assert [r["phase"] for r in load_jsonl(files.decisions_path) if r["decision_id"] == pending] == [
        "decision_started", "decision_resolved",
    ]
    assert [row["action"]["action"] for row in load_jsonl(files.actions_path)] == ["buy_property", "end_turn"]
    assert completed_run_exists(files.run_dir)

    # The rejection and its replacement share an attempt index, but are distinct calls.
    assert all(p.read_bytes() == data for p, data in original_calls.items())
    records = [json.loads(p.read_bytes()) for p in ledger.glob("*.json")]
    attempts = load_jsonl(files.usage_attempts_path)
    usage = json.loads(files.usage_path.read_bytes())
    assert usage["attempt_count"] == len(records) == len(attempts) == 4
    call_ids = {row["call_id"] for row in attempts}
    assert len(call_ids) == 4 and call_ids == {row["call_id"] for row in records}
    rejected_call, = [row for row in attempts if row.get("error_type") == "http_429"]
    assert (rejected_call["decision_id"], rejected_call["attempt_index"], rejected_call["cost"]) == (pending, 1, None)
    summary = json.loads(files.summary_path.read_bytes())["token_usage"]
    assert usage["totals"]["cost"] is summary["total_cost"] is None
    assert usage["known_cost_subtotal"] == summary["known_cost_subtotal"] == 0.007


def test_pause_gates_both_submission_and_application_of_a_returned_action(tmp_path):
    async def play():
        files = init_run_files(tmp_path / "runs", "game")
        requested = asyncio.Event()
        rejected = asyncio.Event()
        responding = asyncio.Event()

        class PausingScript(Script):
            async def create_chat_completion(self, **request):
                if len(self.calls) < 2:
                    game.pause()
                    (responding if self.calls else rejected).set()
                return await super().create_chat_completion(**request)

        async def on_event(event):
            files.write_event(event)
            if event["type"] == "LLM_DECISION_REQUESTED" and not requested.is_set():
                game.pause()
                requested.set()

        router = PausingScript("invalid", "buy_property", "end_turn")
        game = runner(files, router)
        task = asyncio.create_task(game.run(on_event=on_event))
        await requested.wait()
        assert game.is_paused() and not router.calls and not load_jsonl(files.decisions_path)
        before = game.get_snapshot()
        game.resume()
        await rejected.wait()
        calls = files.run_dir / "calls"
        first, = calls.glob("*.json")
        while json.loads(first.read_bytes())["status"] != "received":
            await asyncio.sleep(0)
        assert game.is_paused() and len(list(calls.glob("*.json"))) == 1
        game.resume()
        await responding.wait()
        while not game.has_pending_resolution() and not files.actions_path.exists() and not task.done():
            await asyncio.sleep(0)
        assert game.is_paused() and game.has_pending_resolution()
        assert game.get_snapshot() == before and not files.actions_path.exists()
        response, = files.prompts_dir.glob("*_retry1_response.json")
        assert json.loads(response.read_text())["id"] == "gen-2"
        game.resume()
        await task
        assert [a["action"]["action"] for a in load_jsonl(files.actions_path)] == ["buy_property", "end_turn"]

    asyncio.run(asyncio.wait_for(play(), timeout=3))
