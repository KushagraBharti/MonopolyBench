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


def test_run_start_existing_run_returns_client_error_without_mutating_files(tmp_path, monkeypatch):
    from monopoly_telemetry import init_run_files
    manager = RunManager(tmp_path, openrouter_factory=lambda: pytest.fail("No provider client should be created"))
    players = build_player_configs(requested_players=None, config_path=api_main.settings.players_config_path)
    run_id = manager._generate_run_id(123, players, max_turns=5, max_trade_exchanges=20, max_auction_actions=200)
    files = init_run_files(tmp_path, run_id)
    files.write_event({"type": "ORIGINAL", "seq": 0})
    original = files.events_path.read_bytes()
    monkeypatch.setattr(api_main, "run_manager", manager)
    response = TestClient(app, raise_server_exceptions=False).post("/run/start", json={"seed": 123, "max_turns": 5})
    assert response.status_code == 400
    assert "already exists" in response.json()["detail"]
    assert "recovery" in response.json()["detail"]
    assert files.events_path.read_bytes() == original


def test_start_preserves_a_free_route_and_records_the_generated_seed(tmp_path, monkeypatch):
    from runner_scripts import Script
    from monopoly_arena import OpenRouterResult

    players = [{"player_id": f"p{i}", "openrouter_model_id": "openai/gpt-oss-120b:free"} for i in range(1, 5)]
    config = tmp_path / "players.json"
    config.write_text(json.dumps({"players": players}))
    monkeypatch.setattr(api_main, "settings", replace(api_main.settings, players_config_path=config))
    monkeypatch.setattr(api_main.secrets, "randbits", lambda bits: 4_294_967_291 if bits == 32 else 0)
    rejected = OpenRouterResult(False, 429, None, "Offline", "http_429", None)
    manager = RunManager(tmp_path, openrouter_factory=lambda: Script(rejected))
    monkeypatch.setattr(api_main, "run_manager", manager)
    with TestClient(app) as client:
        assert client.post("/run/start", json={"players": players}).json()["run_id"].startswith("mock-4294967291-")
        assert client.post("/run/start", json={"seed": 0}).json()["run_id"].startswith("mock-0-")
        player = client.get("/run/status").json()["players"][0]
        client.post("/run/stop")
    assert player["openrouter_model_id"] == "openai/gpt-oss-120b:free"
    assert player["model_display_name"] == "gpt-oss-120b:free"
