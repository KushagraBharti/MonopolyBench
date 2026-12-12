import asyncio
import json
import pytest
from monopoly_arena import OpenRouterResult
from monopoly_microbench.runner import MicroRunConfig, run_scenario, run_suite, run_batch


@pytest.mark.parametrize("entrypoint", ["suite", "batch"])
def test_entire_selection_is_screened_before_client_creation(tmp_path, entrypoint):
    def client_factory():
        pytest.fail("Provider client constructed before fixture preflight")

    kwargs = {"suite_id": "micro-v1", "runs_dir": tmp_path, "openrouter_factory": client_factory}
    if entrypoint == "suite":
        coroutine = run_suite(**kwargs, model_id="test/model")
    else:
        selection = ["buy-or-auction-vermont-light-blue-tempo-01", "build-red-third-house-kentucky-05"]
        coroutine = run_batch(**kwargs, model_ids=["test/model"], scenario_ids=selection)
    with pytest.raises(ValueError, match="build-red-third-house-kentucky-05"):
        asyncio.run(coroutine)
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("failure", ["exception", "account"])
def test_failed_micro_request_closes_client_and_accounts_for_call(tmp_path, failure):
    class Client:
        closed = False

        async def create_chat_completion(self, **kwargs):
            if failure == "exception":
                raise RuntimeError("Connection lost after submission")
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
    assert attempt["call_status"] == ("in_flight" if failure == "exception" else "received")
    assert attempt["cost_status"] == "unknown"
    assert not (run_dir / "actions.jsonl").exists()
    assert not (run_dir / "result.json").exists()
