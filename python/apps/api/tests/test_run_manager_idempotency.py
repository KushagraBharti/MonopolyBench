"""Exercise the local runner with a scripted transport, including the work before its first await."""
import asyncio
from dataclasses import replace
import json

import pytest
from fastapi.testclient import TestClient

from monopoly_api import main
from monopoly_api.run_manager import RunManager
from monopoly_arena import OpenRouterResult
from monopoly_arena.replay_verification import completed_run_exists
from monopoly_arena.treatment import local_run_id, treatment_fingerprint
from monopoly_engine.replay import load_jsonl
from monopoly_telemetry import init_run_files
from monopoly_telemetry.commit import write_commit
from runner_scripts import Script, roster, validator


class Client(Script):
    closed = 0

    async def aclose(self):
        self.closed += 1


def test_start_twice_and_stop_before_first_tick_preserves_one_replayable_game(tmp_path):
    class StoppedClient(Client):
        async def get_models(self):
            pytest.fail("A stopped game must also skip pricing requests")

    async def play():
        client = StoppedClient()
        manager = RunManager(tmp_path, openrouter_factory=lambda: client)
        run_id = await manager.start_run(123, roster())
        assert await manager.start_run(123, roster()) == run_id
        await manager.pause()
        assert manager.get_status()["paused"]
        await manager.stop_run()
        assert client.closed == 1 and not client.calls
        assert not manager.get_status()["running"] and not manager.get_status()["paused"]
        files = init_run_files(tmp_path, run_id)
        started, ended = load_jsonl(files.events_path)
        assert started["type"] == "GAME_STARTED" and ended["type"] == "GAME_ENDED"
        assert ended["payload"]["reason"] == "STOPPED" and not files.actions_path.exists()
        done = json.loads((files.run_dir / "completion.json").read_text())
        assert done["replay_status"] == "passed" and done["finalized"] and not done["complete"]
        before = files.events_path.read_bytes()
        with pytest.raises(ValueError, match="operator-stopped"):
            await manager.recover_run(run_id)
        assert files.events_path.read_bytes() == before
    asyncio.run(play())


def test_interrupted_pricing_can_recover_a_game_that_never_requests_a_decision(tmp_path):
    async def play():
        pricing = asyncio.Event()

        class SlowPricing(Client):
            async def get_models(self):
                pricing.set()
                await asyncio.Event().wait()

        manager = RunManager(tmp_path, openrouter_factory=SlowPricing)
        run_id = await manager.start_run(32, roster(), max_turns=1)
        await asyncio.wait_for(pricing.wait(), 2)
        manager._runner_task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await manager._runner_task

        client = Client()
        manager = RunManager(tmp_path, openrouter_factory=lambda: client)
        files = init_run_files(tmp_path, run_id)
        late = files.run_dir / "calls"
        late.mkdir()
        with pytest.raises(ValueError, match="later artifacts"):
            await manager.recover_run(run_id)
        late.rmdir()
        await manager.recover_run(run_id)
        await manager._runner_task
        assert completed_run_exists(files.run_dir)
        assert not client.calls and not load_jsonl(files.actions_path)
        assert load_jsonl(files.events_path)[-1]["payload"]["reason"] == "TURN_LIMIT"
    asyncio.run(play())


def test_stop_during_a_call_saves_its_action_and_releases_resources_even_if_http_disconnects(tmp_path):
    async def play():
        waiting, release = asyncio.Event(), asyncio.Event()

        class SlowClient(Client):
            async def create_chat_completion(self, **request):
                waiting.set()
                await release.wait()
                return await super().create_chat_completion(**request)

        client = SlowClient("buy_property")
        manager = RunManager(tmp_path, openrouter_factory=lambda: client)
        run_id = await manager.start_run(123, roster(), max_turns=1)
        await asyncio.wait_for(waiting.wait(), 2)
        assert await manager.start_run(123, roster(), max_turns=1) == run_id
        await manager.pause()
        other = RunManager(tmp_path, openrouter_factory=lambda: pytest.fail("Reserved run opened twice"))
        with pytest.raises(ValueError, match="active writer"):
            await other.recover_run(run_id)
        with pytest.raises(ValueError, match="active writer"):
            await other.start_run(123, roster(), max_turns=1)
        await manager.resume()
        await manager.pause()
        stop = asyncio.create_task(manager.stop_run())
        await asyncio.sleep(0)
        stop.cancel()
        await asyncio.gather(stop, return_exceptions=True)
        release.set()
        await asyncio.wait_for(manager.stop_run(), 2)
        files = init_run_files(tmp_path, run_id)
        action, = load_jsonl(files.actions_path)
        assert action["action"]["action"] == "buy_property"
        assert len(client.calls) == client.closed == 1
        assert manager.get_decision_bundle(action["decision_id"])["final_action"] == action["action"]
        assert load_jsonl(files.events_path)[-1]["type"] == "GAME_ENDED"
    asyncio.run(play())


def test_failed_run_is_visible_and_recovery_uses_the_same_prompt_and_commits_once(tmp_path):
    async def play():
        first = Client(OpenRouterResult(False, 429, None, "private provider payload", "http_429", None))
        second = Client("buy_property", "end_turn")
        manager = RunManager(tmp_path, openrouter_factory=iter((first, second)).__next__)
        players = [replace(p, system_prompt="Private " + p.player_id) for p in roster()]
        run_id = await manager.start_run(123, players, max_turns=1)
        await manager._runner_task
        status = manager.get_status()
        assert not status["running"] and status["error"]
        assert "private" not in str(status).lower()
        await manager.stop_run()
        prompts_path = tmp_path / run_id / "recovery_prompts.json"
        initial = prompts_path.read_bytes()
        # Even a seat that hasn't acted yet must resume with its actual prompt.
        prompts_path.write_text(json.dumps({**json.loads(initial), "p4": "different"}))
        with pytest.raises(ValueError, match="run id"):
            await manager.recover_run(run_id)
        assert manager.get_status() == status and not second.calls
        prompts_path.write_bytes(initial)
        assert await manager.recover_run(run_id) == run_id
        assert await manager.recover_run(run_id) == run_id
        await manager._runner_task
        assert first.closed == second.closed == 1
        assert first.calls[0] == second.calls[0]
        assert not manager.get_status().get("error")
        assert len(manager.get_recent_decisions(10)) == 2
        files = init_run_files(tmp_path, run_id)
        assert len(load_jsonl(files.actions_path)) == 2
        assert json.loads((files.run_dir / "completion.json").read_text())["complete"]
        with pytest.raises(ValueError, match="Completed"):
            await manager.recover_run(run_id)
    asyncio.run(play())


def test_rejected_recovery_never_publishes_another_run_or_appends_unverified_repairs(tmp_path):
    files = init_run_files(tmp_path, "rejected")
    config = {"run_id": files.run_id, "seed": 123, "max_turns": None,
              "treatment_fingerprint": treatment_fingerprint(),
              "players": [{**p.to_status(), "system_prompt": p.system_prompt} for p in roster()]}
    write_commit(files, {"decision_id": "d1", "action": {"action": "end_turn"}},
                 {"decision_id": "d1", "phase": "decision_resolved"}, [{"seq": 1, "type": "EXPECTED"}])
    files.write_event({"seq": 0, "type": "MISMATCH"})
    files.write_summary({"run_id": "rejected"})
    clients = []

    def client():
        clients.append(Client())
        return clients[-1]

    manager = RunManager(tmp_path, openrouter_factory=client)
    for changed, reason in [
        ({"run_id": "wrong"}, "run id"),
        ({"treatment_fingerprint": None}, "treatment"),
        ({"treatment_fingerprint": "other"}, "treatment"),
        ({"players": config["players"][:1]*4}, "duplicate"),
        ({"max_turns": True}, "max_turns"),
        ({"seed": None}, "seed"),
        ({}, "mismatch"),
    ]:
        files.write_run_config({**config, **changed})
        before = {p: p.read_bytes() for p in files.run_dir.rglob("*") if p.is_file()}
        with pytest.raises(ValueError, match=reason):
            asyncio.run(manager.recover_run("rejected"))
        assert manager.get_status()["run_id"] is None
        assert {p: p.read_bytes() for p in files.run_dir.rglob("*") if p.is_file()} == before
    assert all(c.closed == 1 and not c.calls for c in clients)


def test_run_identity_separates_prompts_routes_reasoning_and_executable_changes(monkeypatch):
    players = roster()
    kwargs = {"seed": 5, "players": players, "max_turns": 5, "max_trade_exchanges": 20, "max_auction_actions": 200}
    ids = {local_run_id("mock", **kwargs)}
    first = players[0]
    for change in ({"provider": {"only": ["openai"]}}, {"reasoning": {"effort": "high"}}, {"system_prompt": "other"}):
        players[0] = replace(first, **change)
        ids.add(local_run_id("mock", **kwargs))
    players[0] = first
    monkeypatch.setattr("monopoly_arena.treatment.treatment_fingerprint", lambda: "other")
    assert len(ids) == 4 and local_run_id("mock", **kwargs) not in ids


def test_status_is_opt_in_and_ordered_with_the_same_replay_received_by_legacy_viewers(tmp_path, monkeypatch):
    manager = RunManager(tmp_path, openrouter_factory=lambda: Client("buy_property", "end_turn"))
    monkeypatch.setattr(main, "run_manager", manager)
    check = validator("local_live")
    with TestClient(main.app) as client, client.websocket_connect("/ws") as old:
        assert old.receive_json()["type"] == "HELLO"
        assert old.receive_json()["payload"]["run_id"] == "idle"
        with client.websocket_connect("/ws?status=1") as live:
            opening = [live.receive_json() for _ in range(3)]
            assert [row["type"] for row in opening] == ["HELLO", "SNAPSHOT", "STATUS"]
            for row in opening:
                check.validate(row)
            assert opening[-1]["payload"]["connected_clients"] == 2
            run_id = client.post("/run/start", json={"seed": 123, "max_turns": 1}).json()["run_id"]
            events, statuses = [], []
            for _ in range(60):
                row = live.receive_json()
                check.validate(row)
                assert row["payload"]["run_id"] == run_id
                if row["type"] == "STATUS":
                    statuses.append(row["payload"]["running"])
                    if not statuses[-1]:
                        break
                else:
                    assert row == old.receive_json()
                    if row["type"] == "EVENT":
                        events.append(row["payload"])
            assert statuses == [True, False]
            assert events == load_jsonl(tmp_path / run_id / "events.jsonl")
            assert events[-1]["type"] == "GAME_ENDED"
        assert client.get("/run/status").json()["connected_clients"] == 1
    assert manager.get_status()["connected_clients"] == 0
