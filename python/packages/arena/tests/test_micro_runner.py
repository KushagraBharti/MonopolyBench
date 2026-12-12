import asyncio
import json

import pytest

from monopoly_arena import MicroRunner, OpenRouterResult, build_single_player_config
from monopoly_arena.micro_scenarios import load_micro_scenario
from monopoly_arena.prompting import build_trade_propose_decision_focus
from monopoly_telemetry import build_run_files


def tool(name, **args):
    arguments = {"public_message": "", "private_thought": "test", **args}
    return {"id": "call-1", "type": "function", "function": {"name": name, "arguments": json.dumps(arguments)}}


class ScriptedOpenRouter:
    def __init__(self, *replies):
        self.replies = iter(replies)
        self.calls = []

    async def create_chat_completion(self, **kwargs):
        self.calls.append(kwargs)
        message = {"role": "assistant", "tool_calls": next(self.replies)}
        payload = {"id": "test", "choices": [{"message": message}]}
        return OpenRouterResult(True, 200, payload, None, None, "request", response_text=json.dumps(payload))


def standalone(tmp_path, scenario_id, *replies):
    files = build_run_files(tmp_path / "runs" / "micro", "example", quality_base_dir=tmp_path / "quality_check" / "micro")
    router = ScriptedOpenRouter(*replies)
    scenario = load_micro_scenario(scenario_id)
    player = build_single_player_config(player_id=scenario["focal_player_id"], name="Alpha", openrouter_model_id="test/model")
    runner = MicroRunner(scenario=scenario, player_config=player, run_id=files.run_id, openrouter=router, run_files=files)
    return runner, router, files


def test_standalone_runner_screens_the_reference_before_a_provider_call(tmp_path):
    runner, router, files = standalone(tmp_path, "build-red-third-house-kentucky-05")
    with pytest.raises(ValueError, match="Quarantined.*unowned property"):
        asyncio.run(runner.run())
    assert not router.calls and not files.decisions_path.exists()


def test_post_turn_rejects_multiple_calls_then_accepts_one_mortgage_without_end_turn(tmp_path):
    mortgage = tool("mortgage_property", space_key="READING_RAILROAD")
    runner, router, files = standalone(tmp_path, "build-dark-blue-hotel-fame-trap-20", [mortgage, tool("end_turn")], [mortgage])
    result = asyncio.run(runner.run())
    outcome = result["outcome"]
    assert len(router.calls) == 2 and outcome.retry_used and not outcome.fallback_used
    first, second = outcome.attempts
    assert (first.outcome, first.reason) == ("malformed", "multiple_tool_calls")
    assert first.validation_errors == ["Expected exactly one tool call, got 2"]
    assert second.outcome == "valid" and not second.validation_errors
    assert outcome.action["action"] == "mortgage_property" and outcome.action["args"] == {"space_key": "READING_RAILROAD"}
    assert outcome.sequence_meta["parsed_tool_calls_count"] == 1
    retry = files.prompts_dir / f"decision_{result['decision']['decision_id']}_retry1_parsed.json"
    assert json.loads(retry.read_bytes())["final_action"] == outcome.action


def test_trade_propose_focus_handles_non_dict_post_turn_and_options():
    decision = load_micro_scenario("trade-propose-water-works-for-new-york-01")["decision_point"]
    decision["state"]["players"][2]["bankrupt"] = True
    decision["post_turn"] = ["unexpected"]
    focus = build_trade_propose_decision_focus(decision)
    assert focus["scenario"]["max_exchanges"] is None
    assert focus["scenario"]["eligible_counterparties_player_ids"] == ["p2", "p4"]


def test_shared_decision_resolver_uses_deterministic_fallback_after_second_failure(tmp_path):
    runner, router, _ = standalone(tmp_path, "auction-illinois-min-raise-red-completion-01",
                                   [tool("illegal_bid")], [tool("still_illegal")])
    result = asyncio.run(runner.run())
    outcome = result["outcome"]
    assert outcome.retry_used and outcome.fallback_used and len(router.calls) == 2
    assert outcome.fallback_reason == "malformed_after_retry"
    assert outcome.action["action"] == "bid_auction"
    current_bid = result["decision"]["state"]["auction"]["current_high_bid"]
    assert outcome.action["args"] == {"bid_amount": current_bid + 1}
    assert outcome.action["private_thought"] == "fallback"


def test_micro_runner_writes_isolated_artifacts(tmp_path):
    scenario_id = "buy-or-auction-vermont-light-blue-tempo-01"
    runner, router, files = standalone(tmp_path, scenario_id, [tool("buy_property")])
    result = asyncio.run(runner.run())
    summary = json.loads(files.summary_path.read_bytes())
    assert summary == result["summary"] and summary["mode"] == "micro"
    assert summary["scenario_id"] == scenario_id
    assert json.loads((files.run_dir / "scenario.json").read_bytes()) == result["scenario"]
    snapshot = files.snapshots_dir / f"turn_{result['decision']['turn_index']:04d}.json"
    assert json.loads(snapshot.read_bytes()) == result["decision"]["state"]
    started, resolved = map(json.loads, files.decisions_path.read_bytes().splitlines())
    action = json.loads(files.actions_path.read_bytes())
    assert started["phase"] == "decision_started" and resolved["phase"] == "decision_resolved"
    assert action["action"] == summary["result"]["final_action"] and action["action"]["action"] == "buy_property"
    assert not summary["result"]["fallback_used"] and not summary["result"]["retry_used"]
    prefix = "decision_" + started["decision_id"]
    assert (files.prompts_dir / (prefix + "_user.json")).is_file()
    assert (files.prompts_dir / (prefix + "_parsed.json")).is_file()
    assert (files.quality_dir / (prefix + "_request.txt")).is_file()
    assert files.usage_path.is_file()
    with pytest.raises(FileExistsError):
        asyncio.run(runner.run())
    assert len(router.calls) == 1
