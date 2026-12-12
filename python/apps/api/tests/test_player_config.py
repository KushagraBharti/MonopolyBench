import json
from dataclasses import replace

import pytest
from fastapi.testclient import TestClient

import monopoly_api.main as api_main
from monopoly_api.main import app
from monopoly_api.player_config import build_player_configs
from monopoly_api.run_manager import RunManager


def test_start_validates_the_roster_and_limits_before_creating_a_client(tmp_path, monkeypatch):
    manager = RunManager(tmp_path, openrouter_factory=lambda: pytest.fail("client created for invalid roster"))
    monkeypatch.setattr(api_main, "run_manager", manager)
    roster = [{"player_id": f"p{i}"} for i in range(1, 5)]
    config = tmp_path / "players.json"
    for wrong in (roster[:-1], [*roster, {"player_id": "p5"}], [*roster, "bad row"]):
        config.write_text(json.dumps({"players": wrong}))
        with pytest.raises(ValueError):
            build_player_configs(requested_players=None, config_path=config)

    client = TestClient(app)
    config.write_text(json.dumps({"players": roster}))
    monkeypatch.setattr(api_main, "settings", replace(api_main.settings, players_config_path=config))
    for bad in ([], roster[:-1], [*roster, {"player_id": "p5"}], [*roster[:-1], roster[0]],
                [*roster[:-1], {"player_id": "p9"}]):
        assert client.post("/run/start", json={"players": bad}).status_code == 400
    for controls in ({"max_tokens": 1}, {"effort": "low", "budget_tokens": 1}, {"effort": []}):
        players = [{**roster[0], "reasoning": controls}, *roster[1:]]
        config.write_text(json.dumps({"players": players}))
        with pytest.raises(ValueError, match="reasoning"):
            build_player_configs(requested_players=None, config_path=config)
        config.write_text(json.dumps({"players": roster}))
        assert client.post("/run/start", json={"players": players}).status_code == 400
    for field in ("max_turns", "max_trade_exchanges", "max_auction_actions"):
        assert client.post("/run/start", json={field: 0}).status_code == 422
    assert not manager.get_status()["running"]


def test_start_preserves_a_free_route_and_records_the_generated_seed(tmp_path, monkeypatch):
    from runner_scripts import Script
    from monopoly_arena import OpenRouterResult

    players = [{"player_id": f"p{i}", "openrouter_model_id": "openai/gpt-oss-120b:free"} for i in range(1, 5)]
    config = tmp_path / "players.json"
    config.write_text(json.dumps({"players": players}))
    monkeypatch.setattr(api_main, "settings", replace(api_main.settings, players_config_path=config))
    monkeypatch.setattr(api_main.secrets, "randbits", lambda bits: 4_294_967_291 if bits == 32 else 0)
    rejected = OpenRouterResult(False, 429, None, "Offline", "http_429", None)
    clients = iter([Script(rejected), Script(rejected)])
    manager = RunManager(tmp_path, openrouter_factory=clients.__next__)
    monkeypatch.setattr(api_main, "run_manager", manager)
    with TestClient(app) as client:
        assert client.post("/run/start", json={"players": players}).json()["run_id"].startswith("mock-4294967291-")
        run_id = client.post("/run/start", json={"seed": 0}).json()["run_id"]
        assert run_id.startswith("mock-0-")
        player = client.get("/run/status").json()["players"][0]
        client.post("/run/stop").raise_for_status()
        events = tmp_path / run_id / "events.jsonl"
        original = events.read_bytes()
        duplicate = client.post("/run/start", json={"seed": 0})
        assert duplicate.status_code == 400
        assert "already exists" in duplicate.json()["detail"] and "recovery" in duplicate.json()["detail"]
        assert events.read_bytes() == original
    assert player["openrouter_model_id"] == "openai/gpt-oss-120b:free"
    assert player["model_display_name"] == "gpt-oss-120b:free"
