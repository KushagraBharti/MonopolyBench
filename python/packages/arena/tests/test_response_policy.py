"""Regressions for live Grok text responses and Claude partial refusals."""
import asyncio
import json
from functools import partial

import httpx
import pytest

from monopoly_arena.cloud_preflight import preflight
from monopoly_arena.decision_resolver import SharedDecisionResolver, parse_tool_calls, tool_call_to_action
from monopoly_arena.job_store import JobStore
from monopoly_arena.llm_runner import LlmRunner
from monopoly_arena.openrouter_client import OpenRouterClient, OpenRouterResult
from monopoly_arena.player_config import build_single_player_config
from monopoly_arena.prompting import (
    PromptMemory, build_compact_decision, build_openrouter_tools,
    build_prompt_bundle, build_space_key_by_index,
)
from monopoly_engine import Engine, load_jsonl
from monopoly_telemetry import init_run_files


def tool_response(name="buy_property", *, private=True):
    return {"choices": [{"finish_reason": "tool_calls", "message": {"tool_calls": [
        {"id": "tool-1", "type": "function", "function": {
            "name": name, "arguments": json.dumps({"public_message": "", **({"private_thought": "test"} if private else {})}),
        }},
    ]}}]}


def refused_response(with_tool=True):
    response = tool_response("start_auction")
    choice = response["choices"][0]
    choice["message"]["refusal"] = "Provider declined this request."
    if not with_tool:
        choice["message"].pop("tool_calls")
    return response


class ScriptedClient:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    async def create_chat_completion(self, **payload):
        self.calls.append(payload)
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        if isinstance(response, OpenRouterResult):
            return response
        return OpenRouterResult(True, 200, response, None, None, "test", response_text=json.dumps(response))


def resolve(tmp_path, responses, model="anthropic/claude-opus-5.5"):
    engine = Engine(seed=42, run_id="response-policy", players=[
        {"player_id": f"p{i+1}", "name": f"Player {i+1}"} for i in range(4)
    ])
    _, _, decision, _ = engine.advance_until_decision(max_steps=100)
    assert decision is not None
    client = ScriptedClient(responses)
    files = init_run_files(tmp_path / "runs", "response-policy")
    spaces = build_space_key_by_index()
    memory = PromptMemory(space_key_by_index=spaces)
    player = build_single_player_config(player_id=decision["player_id"], name="Player", openrouter_model_id=model,
                                        reasoning={"effort": "medium"})
    resolver = SharedDecisionResolver(openrouter=client, run_files=files, prompt_memory=memory,
        space_key_by_index=spaces, rules_validator=lambda d, a: engine.validate_action_for_decision(a, d))

    async def record(entry):
        files.write_decision(entry)

    outcome = asyncio.run(resolver.resolve_decision(decision=decision, player_config=player, log_writer=record))
    return outcome, client, files, decision, player, memory


def test_durable_call_reuse_requires_matching_intent_and_unbroken_history(tmp_path):
    # Each definite rejection allows a fresh submission of the same decision.
    for failure in (
        OpenRouterResult(False, None, None, "Missing key", "no_api_key", None),
        OpenRouterResult(False, 401, None, "Unauthorized", "http_4xx", None),
        OpenRouterResult(False, 402, None, "Out of credit", "http_4xx", None),
    ):
        with pytest.raises(RuntimeError, match=failure.error):
            resolve(tmp_path, [failure])
    accepted, _, files, *_ = resolve(tmp_path, [tool_response()])
    cached, client, *_ = resolve(tmp_path, [])
    assert not client.calls and cached.action == accepted.action
    assert cached.attempts[0].call_id == accepted.attempts[0].call_id
    receipts = files.run_dir / "calls"
    assert len({json.loads(p.read_bytes())["call_id"] for p in receipts.glob("*.json")}) == 4
    with pytest.raises(RuntimeError, match="differs"):
        resolve(tmp_path, [], model="changed")
    next(receipts.glob("*-1.json")).unlink()
    with pytest.raises(RuntimeError, match="history has a gap"):
        resolve(tmp_path, [])


@pytest.mark.parametrize("failure", [
    pytest.param(asyncio.TimeoutError(), id="timeout"),
    pytest.param(OpenRouterResult(False, 503, None, "Unavailable", "http_5xx", None), id="http-503"),
])
def test_unknown_call_outcome_blocks_resubmission(tmp_path, failure):
    with pytest.raises(RuntimeError, match="Infrastructure failure"):
        resolve(tmp_path, [failure])
    with pytest.raises(RuntimeError, match="unknown outcome"):
        resolve(tmp_path, [])


@pytest.mark.parametrize("choices", [
    [None], [{"message": ["not an object"]}], [{"message": {"tool_calls": [None]}}],
], ids=["choice", "message", "tool"])
def test_malformed_completions_retry_and_preserve_evidence(tmp_path, choices):
    invalid = {"choices": choices}
    outcome, client, files, *_ = resolve(tmp_path, [invalid, tool_response()])
    assert len(client.calls) == 2 and outcome.retry_used and not outcome.fallback_used
    assert outcome.attempts[0].outcome == "malformed" and outcome.attempts[0].validation_errors
    assert outcome.action["action"] == "buy_property"
    assert any(json.loads(path.read_text()) == invalid for path in files.prompts_dir.glob("*_response.json"))


def test_property_aliases_match_canonical_engine_keys():
    from monopoly_engine.board import SPACE_KEY_BY_INDEX
    decision = {"decision_id": "d", "legal_actions": [{"action": "mortgage_property"}]}
    action, error = tool_call_to_action(decision, {"name": "mortgage_property", "arguments": {"space_key": "B. & O. Railroad"}})
    assert not error and action["args"]["space_key"] == SPACE_KEY_BY_INDEX[25]


def completion(monkeypatch, body, *, stream=False):
    posted = False
    events = []

    def respond(request):
        nonlocal posted
        assert not posted, "An HTTP 200 response must not trigger another physical POST"
        posted = True
        payload = json.loads(request.content)
        assert payload.get("stream", False) is stream
        headers = {"x-request-id": "http-1"}
        if isinstance(body, httpx.AsyncByteStream):
            return httpx.Response(200, headers={**headers, "x-generation-id": "gen-started"}, stream=body)
        if isinstance(body, dict):
            return httpx.Response(200, headers=headers, json=body)
        return httpx.Response(200, headers=headers, text=body)

    monkeypatch.setattr(httpx, "AsyncClient", partial(httpx.AsyncClient, transport=httpx.MockTransport(respond)))

    async def run():
        async def consume(event):
            events.append(event)

        client = OpenRouterClient(api_key="mock-only", base_url="http://127.0.0.1", max_retries=1,
                                  stream_callback=consume if stream else None)
        try:
            return await client.create_chat_completion(model="model", messages=[])
        finally:
            await client.aclose()

    return asyncio.run(run()), events


def stream_result(monkeypatch, tail):
    first = {"id": "gen-1", "model": "model", "provider": "OpenAI",
             "choices": [{"delta": {"role": "assistant", "content": None}}]}
    start = {"index": 0, "id": "tool-1", "function": {"name": "buy_property", "arguments": '{"public_message":"",'}}
    end = {"index": 0, "function": {"arguments": '"private_thought":"test"}'}}
    chunks = [first, *({"choices": [{"delta": {"tool_calls": [part]}}]} for part in (start, end))]
    wire = "".join(f"data: {json.dumps(chunk)}\n\n" for chunk in chunks)
    return completion(monkeypatch, wire + tail, stream=True)


def test_streamed_usage_and_generation_survive_separate_request_header(monkeypatch):
    usage = {"cost": 0, "is_byok": True, "cost_details": {"upstream_inference_cost": 0.12},
             "completion_tokens_details": {"reasoning_tokens": 13}}
    # Unicode line separators are ordinary text inside an SSE data field.
    note = "Paid\u2028rent\u0085today."
    chunks = [{"choices": [{"delta": {"content": note}}]}, {"choices": [{"delta": {"vendor_marker": 42}}]},
              {"choices": [{"delta": {"content": ""}}]},
              {"choices": [{"delta": {}, "finish_reason": "tool_calls"}]}, {"choices": [], "usage": usage}]
    tail = "".join(f"data: {json.dumps(chunk, ensure_ascii=False)}\n\n" for chunk in chunks) + "data: [DONE]\n\n"
    result, events = stream_result(monkeypatch, tail)
    assert result.ok and result.request_id == "http-1" and result.response_json["id"] == "gen-1"
    assert result.response_json["usage"] == usage and result.response_json["provider"] == "OpenAI"
    call, = parse_tool_calls(result.response_json)[0]
    assert call["name"] == "buy_property" and json.loads(call["arguments"]) == {"public_message": "", "private_thought": "test"}
    assert [e["type"] for e in events] == [
        "tool_name_delta", "tool_arguments_delta", "tool_arguments_delta", "content_delta", "raw_delta",
    ]
    assert events[1]["text"] + events[2]["text"] == call["arguments"]
    assert events[3]["text"] == result.response_json["choices"][0]["message"]["content"] == note
    assert json.loads(events[-1]["text"]) == {"vendor_marker": 42}
    recorded = [json.loads(line) for line in result.response_text.split("\n")]
    assert recorded[0]["choices"][0]["delta"] == {"role": "assistant", "content": None}
    assert recorded[3:] == chunks


@pytest.mark.parametrize("signal", ["error", "finish_reason"])
def test_http_200_with_provider_error_preserves_evidence_but_fails(monkeypatch, signal):
    body = tool_response()
    body.update(id="gen-1", provider="OpenAI", usage={"cost": 0, "prompt_tokens": 15})
    if signal == "error":
        body["error"] = {"message": "outage", "code": 503}
    else:
        body["choices"][0]["finish_reason"] = "error"
    raw = json.dumps(body)
    result, _ = completion(monkeypatch, raw)
    assert not result.ok and result.error_type == "network_error" and result.status_code == 200
    assert result.response_text == raw and result.response_json == body and result.request_id == "http-1"


def test_error_before_first_stream_event_keeps_provider_usage(monkeypatch):
    body = {"error": {"message": "provider unavailable"}, "usage": {"cost": 0.01}}
    result, _ = completion(monkeypatch, body, stream=True)
    assert not result.ok and result.error_type == "network_error"
    assert json.loads(result.response_text) == body and result.response_json["usage"] == body["usage"]


def test_disconnect_after_generation_headers_never_resubmits(monkeypatch):
    class Interrupted(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b": OPENROUTER PROCESSING\r"
            yield b"\n\r\n"
            raise httpx.ReadError("connection lost")

    result, events = completion(monkeypatch, Interrupted(), stream=True)
    assert not result.ok and not events and result.status_code == 200
    assert result.request_id == "http-1" and result.response_json["generation_id"] == "gen-started"
    assert "choices" not in result.response_json


@pytest.mark.parametrize("chunk,error_type", [
    pytest.param(None, "network_error", id="disconnect"),
    pytest.param({"choices": [{"error": {}}]}, "network_error", id="choice-error"),
    pytest.param({"choices": [{"native_finish_reason": "error"}]}, "network_error", id="provider-error"),
    pytest.param({"choices": [{"delta": {"tool_calls": [{"index": 0.5}]}}]}, "invalid_json", id="invalid-index"),
    pytest.param({"choices": [{"delta": {"tool_calls": [{"function": {"arguments": {}}}]}}]},
                 "invalid_json", id="invalid-arguments"),
])
def test_partial_stream_cannot_apply_an_earlier_tool(monkeypatch, chunk, error_type):
    tail = f"data: {json.dumps(chunk)}\n\ndata: [DONE]\n\n" if chunk else ""
    result, _ = stream_result(monkeypatch, 'data: {"usage":{"cost":0.01}}\n\n' + tail)
    assert not result.ok and result.error_type == error_type
    assert "gen-1" in result.response_text and result.request_id == "http-1"
    assert result.response_json["usage"] == {"cost": 0.01} and "choices" not in result.response_json


def run_one_turn(tmp_path, model, *responses):
    files = init_run_files(tmp_path / "runs", "charged-retry")
    players = [build_single_player_config(player_id=f"p{i}", name=f"P{i}", openrouter_model_id=model)
               for i in range(4)]
    client = ScriptedClient(responses)
    runner = LlmRunner(seed=123, players=players, run_id=files.run_id, openrouter=client,
                       run_files=files, max_turns=1, event_delay_s=0)
    asyncio.run(runner.run())
    assert len(client.calls) == len(responses)
    return files


def test_corrected_malformed_stream_accounts_for_both_attempts(tmp_path, monkeypatch):
    chunk = {"choices": [{"delta": {"tool_calls": True}}],
             "usage": {"cost": 0, "cost_details": {"upstream_inference_cost": 0.13}}}
    tail = f"data: {json.dumps(chunk)}\n\ndata: [DONE]\n\n"
    invalid, _ = stream_result(monkeypatch, tail)
    assert invalid.error_type == "invalid_json" and "choices" not in invalid.response_json
    files = run_one_turn(tmp_path, "model", invalid, {**tool_response(), "usage": {"cost": 0.07}},
                         {**tool_response("end_turn"), "usage": {"cost": 0.09}})
    first, corrected, end = load_jsonl(files.usage_attempts_path)
    assert first["decision_id"] == corrected["decision_id"] != end["decision_id"]
    assert first["gateway_charge"] == 0 and first["upstream_inference_cost"] == 0.13
    assert [first["cost"], corrected["cost"], end["cost"]] == [0.13, 0.07, 0.09]
    assert json.loads(files.cost_report_path.read_text())["total_actual_cost"] == pytest.approx(0.29)


def test_refused_correction_after_text_falls_back_without_switching_models(tmp_path):
    text = {"choices": [{"message": {"content": "no tool"}}]}
    # A refusal first seen on correction must discard the tool and end this decision.
    final = {**tool_response("start_auction"), "stop_reason": "refusal"}
    outcome, client, *_ = resolve(tmp_path, [text, final])
    assert len(client.calls) == 2 and outcome.retry_used and outcome.fallback_used
    assert outcome.fallback_reason == "provider_refusal_after_retry"
    assert outcome.action["action"] == "buy_property"  # Refused proposal was start_auction.
    assert outcome.action["private_thought"] == "fallback"
    assert outcome.attempts[-1].parsed_tool_calls is None


def test_tool_choice_on_initial_call_and_retry_preserves_prompt(tmp_path):
    # JSON in content remains invalid even when it describes a schema-valid move.
    text = {"choices": [{"message": {"content": json.dumps({"name": "buy_property", "arguments": {
        "public_message": "", "private_thought": "test",
    }})}}]}
    corrected = tool_response()
    corrected["choices"][0]["message"].update(content="I refuse their trade.", refusal=None)
    outcome, client, _, decision, player, memory = resolve(tmp_path, [text, corrected], "x-ai/grok-4.7")
    assert outcome.retry_used and not outcome.fallback_used
    assert outcome.attempts[0].reason == "missing_tool_call"
    for index, call in enumerate(client.calls):
        assert call["tool_choice"] == "required"
        assert call["parallel_tool_calls"] is False
        assert call["reasoning"] == {"effort": "medium"}
        assert call["provider"] == player.provider
        assert call["tools"] == build_openrouter_tools(build_compact_decision(decision))
        bundle = build_prompt_bundle(decision, player, memory=memory, space_key_by_index=build_space_key_by_index(),
            retry_errors=["No tool call found"] if index else None, retry_outcome="malformed" if index else None)
        assert call["messages"] == bundle.messages


@pytest.mark.parametrize("chunk", [
    {"choices": [{"delta": {"refusal": "Declined."}}]},
    {"choices": [{"native_finish_reason": "refusal"}]},
    {"choices": [{"finish_reason": "content_filter"}]},
    {"stop_details": {"type": "refusal", "category": "unknown"}},
], ids=["delta", "native", "filtered", "details"])
def test_streamed_refusal_cannot_be_lost_after_tool_deltas(monkeypatch, chunk):
    last = {"choices": [{"delta": {}, "finish_reason": "stop", "native_finish_reason": "stop"}]}
    result, _ = stream_result(monkeypatch, f"data: {json.dumps(chunk)}\n\ndata: {json.dumps(last)}\n\ndata: [DONE]\n\n")
    assert result.ok
    response = result.response_json
    assert response["choices"][0]["message"]["tool_calls"]  # Kept as evidence, never accepted.
    assert parse_tool_calls(response) == (None, "Provider refused the response")


@pytest.mark.parametrize("reject", ["anthropic/claude-opus-5.5", "anthropic/claude-opus-4.8"])
def test_preflight_rejects_refused_primary_and_fallback_tools(tmp_path, monkeypatch, reject):
    calls = []

    def respond(request):
        payload = json.loads(request.content)
        calls.append(payload)
        model = payload["model"]
        response = tool_response(private=model != "anthropic/claude-opus-4.8")
        if model == reject or reject == "anthropic/claude-opus-5.5":
            response["choices"][0]["finish_reason"] = "content_filter"
        response.update(model=model, provider=payload["provider"]["only"][0])
        return httpx.Response(200, json=response)

    monkeypatch.setenv("MB_TEST_MODE", "1")
    monkeypatch.setenv("MB_OPENROUTER_BASE_URL", "http://127.0.0.1")
    monkeypatch.setattr(httpx, "AsyncClient", partial(httpx.AsyncClient, transport=httpx.MockTransport(respond)))
    report = asyncio.run(preflight(JobStore(tmp_path)))
    assert not report["passed"] and "provider refused" in report["error"]
    assert not report["routes"][-1]["valid"] and report["routes"][-1]["model"] == reject
    if reject == "anthropic/claude-opus-5.5":
        assert len(calls) == 3  # Exhaust the primary participant's recovery chain.
    else:
        assert len(calls) == 5
        assert {p["model"]: p["tool_choice"] for p in calls} == {
            "anthropic/claude-opus-5.5": "auto", "openai/gpt-6.1-sol": "auto",
            "google/gemini-4-argon": "auto", "x-ai/grok-4.7": "required",
            "anthropic/claude-opus-4.8": "auto",
        }


def test_refusal_recovery_keeps_reasoning_and_attributes_each_attempt(tmp_path):
    responses = [refused_response(), refused_response(with_tool=False), tool_response(private=False)]
    outcome, client, files, decision, player, memory = resolve(tmp_path, responses)
    assert len(client.calls) == len(responses) and outcome.retry_used and outcome.action["action"] == "buy_property"
    assert not outcome.fallback_used and "private_thought" not in outcome.action
    assert outcome.sequence_meta["model_fallback_used"] is True
    expected_models = [player.openrouter_model_id, player.openrouter_model_id, "anthropic/claude-opus-4.8"]
    assert [a.requested_model for a in outcome.attempts] == [c["model"] for c in client.calls] == expected_models
    assert all(c["reasoning"] == {"effort": "medium"} and c["tool_choice"] == "auto" for c in client.calls)
    assert all(c["provider"] == {"only": ["anthropic"], "allow_fallbacks": False} for c in client.calls)
    expected = build_prompt_bundle(decision, player, memory=memory, space_key_by_index=build_space_key_by_index())
    assert client.calls[0]["messages"] == expected.messages
    for call in client.calls[1:]:
        assert "Use it to reason honestly" not in call["messages"][0]["content"]
        for tool in call["tools"]:
            schema = tool["function"]["parameters"]
            assert "private_thought" not in schema["properties"]
            assert "private_thought" not in schema["required"]
        payload = json.loads(call["messages"][1]["content"])
        assert payload["game_state"] == expected.user_payload["game_state"]
    resolver = SharedDecisionResolver(openrouter=client, run_files=files, prompt_memory=memory,
                                     space_key_by_index=build_space_key_by_index())
    assert resolver.ensure_valid_outcome(decision=decision, outcome=outcome) is outcome
    parsed = sorted(files.prompts_dir.glob('*_parsed.json'))
    assert len(parsed) == len(client.calls)
    for index, attempt in enumerate(outcome.attempts[:-1]):
        assert (attempt.outcome, attempt.reason) == ("refused", "provider_refusal")
        assert attempt.parsed_tool_calls is None and attempt.parsed_tool_call is None
        assert attempt.raw_response == refused_response(with_tool=index == 0)
        saved = json.loads(parsed[index].read_text())
        assert (saved["outcome"], saved["reason"]) == (attempt.outcome, attempt.reason)
    assert json.loads(parsed[-1].read_text())["requested_model"] == client.calls[-1]["model"]
    # Re-entering a saved decision must reuse all stages without new calls.
    recovered = asyncio.run(resolver.resolve_decision(decision=decision, player_config=player, log_writer=None))
    assert recovered.action == outcome.action and len(client.calls) == len(responses)


def test_other_model_refusals_do_not_switch_models(tmp_path):
    # The older Grok model keeps ordinary tool choice even on a correction.
    outcome, client, *_ = resolve(tmp_path, [refused_response(), refused_response()], "x-ai/grok-4.3")
    assert len(client.calls) == 2 and outcome.fallback_used
    assert all(c["model"] == "x-ai/grok-4.3" and c["tool_choice"] == "auto" for c in client.calls)


def test_action_only_retry_does_not_accept_a_new_private_note(tmp_path):
    outcome, client, *_ = resolve(tmp_path, [refused_response(with_tool=False), tool_response()])
    assert len(client.calls) == 2 and outcome.fallback_used
    assert outcome.fallback_reason == "malformed_after_retry"
    assert all(c["model"] == "anthropic/claude-opus-5.5" for c in client.calls)
    assert outcome.attempts[-1].reason == "unexpected_private_thought"


def test_unpriced_fallback_stays_with_its_participant_and_preserves_known_charges(tmp_path):
    participant, alternate = "anthropic/claude-opus-5.5", "anthropic/claude-opus-4.8"
    files = run_one_turn(tmp_path, participant,
                         {**refused_response(), "usage": {"cost": 0.01}},
                         {**refused_response(with_tool=False), "usage": {"cost": 0.005}},
                         {**tool_response(private=False), "model": alternate},
                         {**tool_response("end_turn"), "usage": {"cost": 0.001}})
    rows = load_jsonl(files.usage_attempts_path)
    assert [r["openrouter_model_id"] for r in rows] == [participant, participant, alternate, participant]
    assert {r["participant_model_id"] for r in rows} == {participant}
    assert [r["fallback_model_used"] for r in rows] == [False, False, True, False]
    decisions = {d["decision_id"]: d for d in load_jsonl(files.usage_decisions_path)}
    recovered, ordinary = decisions[rows[0]["decision_id"]], decisions[rows[-1]["decision_id"]]
    assert recovered["openrouter_model_id"] == ordinary["openrouter_model_id"] == participant
    assert recovered["fallback_models_used"] == [alternate] and ordinary["fallback_models_used"] == []
    assert recovered["fallback_attempt_count"] == 1 and ordinary["fallback_attempt_count"] == 0
    report = json.loads(files.usage_path.read_text())
    assert set(report["by_model"]) == {participant} and report["fallback_attempt_count"] == 1
    for seat in (report["by_model"][participant], report["by_player"][rows[0]["player_id"]]):
        assert seat["known_cost_subtotal"] == 0.016 and seat["cost"] is None
        own = seat["own_model"]
        assert (own["attempt_count"], own["cost"], own["missing_cost_attempt_count"]) == (3, 0.016, 0)
        fallback = seat["fallback_models"][alternate]
        assert fallback["attempt_count"] == fallback["decision_count"] == 1
        assert fallback["decision_ids"] == [recovered["decision_id"]]
        assert fallback["cost"] is None and fallback["known_cost_subtotal"] == 0
        assert fallback["missing_cost_attempt_count"] == 1
        assert fallback["response_conditions"] == ["fallback_without_private_thought"]
        assert fallback["triggers"] == ["explicit_provider_refusal_after_same_model_retry"]
        assert fallback["served_model_ids"] == [alternate]


def test_unfinished_fallback_preserves_its_trigger_without_guessing_legacy_metadata(tmp_path):
    from monopoly_telemetry.usage import build_usage_report

    # The resolver has recorded the requests and replies, but the runner has not committed the move.
    paid = {**tool_response(private=False), "usage": {"cost": 0.02}}
    _, _, files, decision, player, _ = resolve(tmp_path, [refused_response(), refused_response(), paid])

    def fallback():
        report = build_usage_report(files)
        assert set(report["by_model"]) == {player.openrouter_model_id}
        return report["by_model"][player.openrouter_model_id]["fallback_models"]["anthropic/claude-opus-4.8"]

    current = fallback()
    assert current["cost"] == pytest.approx(0.02) and current["decision_ids"] == [decision["decision_id"]]
    assert current["triggers"] == ["explicit_provider_refusal_after_same_model_retry"]
    # A legacy durable record predating response conditions still identifies the serving model and bill.
    path, = (p for p in (files.run_dir / "calls").glob("*.json") if json.loads(p.read_bytes())["attempt_index"] == 2)
    record = json.loads(path.read_bytes())
    del record["response_condition"]
    path.write_text(json.dumps(record))
    legacy = fallback()
    assert legacy["triggers"] == ["unrecognized_condition:unrecorded"] and legacy["cost"] == current["cost"]
