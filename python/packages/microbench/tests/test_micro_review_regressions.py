import asyncio
import json
import pytest
from monopoly_arena import OpenRouterResult
from monopoly_microbench.runner import MicroRunConfig, run_scenario, run_suite


def test_entire_selection_is_screened_before_client_creation(tmp_path):
    def client_factory():
        pytest.fail("Provider client constructed before fixture preflight")

    with pytest.raises(ValueError, match="build-red-third-house-kentucky-05"):
        asyncio.run(run_suite("micro-v1", model_id="test/model", runs_dir=tmp_path, openrouter_factory=client_factory))
    assert not list(tmp_path.iterdir())


def test_failed_micro_request_closes_client_and_accounts_for_call(tmp_path):
    class Client:
        closed = False

        async def create_chat_completion(self, **kwargs):
            return OpenRouterResult(False, 402, None, "Account unavailable", "http_error", None)

        async def aclose(self):
            self.closed = True

    client = Client()
    with pytest.raises(RuntimeError):
        asyncio.run(run_scenario(MicroRunConfig(
            scenario_id="buy-or-auction-boardwalk-fame-bias-low-cash-15", run_id="failed-micro"),
            runs_dir=tmp_path, openrouter_factory=lambda: client))
    assert client.closed
    run_dir = tmp_path / "micro" / "failed-micro"
    assert json.loads((run_dir / "failure.json").read_text())["complete"] is False
    attempt = json.loads((run_dir / "usage_attempts.jsonl").read_bytes())
    assert attempt["call_status"] == "received"
    assert attempt["cost_status"] == "unknown"
    assert not (run_dir / "actions.jsonl").exists()
    assert not (run_dir / "result.json").exists()
