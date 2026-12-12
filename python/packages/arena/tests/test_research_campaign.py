from __future__ import annotations

import asyncio
import csv
import hashlib
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from monopoly_arena import OpenRouterResult
from monopoly_arena.long_campaign import (
    _credit_gate_stop_reason,
    _preflight_gate_stop_reason,
    build_campaign_plan,
    load_campaign_config,
    run_campaign,
    write_campaign_plan,
)
from monopoly_arena.paths import resolve_repo_root
from monopoly_arena.research_registry import load_seed_registry


def _campaign_config() -> dict:
    return load_campaign_config(Path("campaigns/monopoly-long-v1-smoke.json"))


def test_seed_registry_rejects_duplicate_seeds() -> None:
    registry = load_seed_registry()
    smoke = registry["cohorts"]["smoke"]["seeds"]
    smoke.append(smoke[0].copy())
    with pytest.raises(ValueError, match="duplicate seed"):
        build_campaign_plan(_campaign_config(), seed_registry=registry)


def test_disabled_actors_require_opt_in_and_remain_unrunnable() -> None:
    config = {**_campaign_config(), "model_roster": "frontier"}
    with pytest.raises(ValueError, match="disabled actors"):
        build_campaign_plan(config)
    plan = build_campaign_plan({**config, "allow_disabled_actors": True})
    assert all(not row["runnable_with_long_runner"] for row in plan["run_matrix"])


def _read(path: Path):
    return json.loads(path.read_bytes())


def _rows(path: Path):
    return [json.loads(line) for line in path.read_bytes().splitlines()]


def _check_inventory(root: Path):
    manifest = _read(root / "artifact_manifest.json")
    for entry in manifest["artifacts"]:
        path = root / entry["relative_path"]
        assert path.exists() == entry["exists"]
        if entry["exists"]:
            data = path.read_bytes()
            assert (entry["bytes"], entry["sha256"]) == (len(data), hashlib.sha256(data).hexdigest())


def test_serialized_plan_reproduces_balanced_rotations_and_schedule(tmp_path: Path) -> None:
    root = write_campaign_plan(_campaign_config(), runs_dir=tmp_path)
    rows = _rows(root / "run_matrix.jsonl")
    assert rows == _read(root / "run_matrix.json")["runs"]
    assert _read(root / "campaign_manifest.json")["run_count"] == len(rows) == 8
    assert len({row["run_id"] for row in rows}) == len({row["resume_key"] for row in rows}) == 8
    for seed in (101, 202):
        seats: dict[str, list[int]] = {}
        for row in rows:
            if row["seed"] == seed:
                for actor in row["actors"]:
                    seats.setdefault(actor["roster_actor_ref"], []).append(actor["seat_index"])
        assert set(seats) == {"gpt_oss_120b_low#0", "gpt_oss_120b_medium#1", "qwen3_coder#2", "gpt_oss_120b_low#3"}
        assert all(sorted(indices) == [0, 1, 2, 3] for indices in seats.values())

    schedule = _read(root / "execution_manifest.json")
    assert schedule["concurrency_effective"] == 1
    ordered = _rows(root / "execution_manifest.jsonl")
    assert ordered == schedule["ordered_runs"]
    indices = [row["run_index"] for row in ordered]
    assert sorted(indices) == list(range(8)) and indices != sorted(indices)
    assert [rows[i]["execution_rank"] for i in indices] == list(range(8))
    assert [rows[i]["run_id"] for i in indices] == [row["run_id"] for row in ordered]
    assert all(row["prompt_pipeline"]["status"] == "unchanged" for row in rows)
    _check_inventory(root)


def test_frontier_campaign_rows_pin_provider_routes_without_sampling_overrides() -> None:
    config = {**_campaign_config(), "model_roster": "frontier_medium_4lab", "seat_permutation": "configured_order"}
    row = build_campaign_plan(config)["run_matrix"][0]

    by_actor = {actor["actor_id"]: actor for actor in row["actors"]}
    assert by_actor["openai_gpt_55_medium"]["provider"] == {
        "only": ["openai"],
        "allow_fallbacks": False,
    }
    assert by_actor["openai_gpt_55_medium"]["billing_policy"] == {
        "mode": "byok_required",
        "expected_provider": "OpenAI",
    }
    assert by_actor["claude_opus_48_medium"]["billing_policy"]["mode"] == "openrouter_credits"
    assert by_actor["claude_opus_48_medium"]["provider"]["only"] == ["anthropic"]
    assert by_actor["gemini_31_pro_preview_medium"]["provider"]["only"] == ["google-ai-studio"]
    assert by_actor["grok_43_medium"]["provider"]["only"] == ["xai"]
    assert all(actor["top_p"] is None for actor in row["actors"])


def test_baseline_mix_campaign_rows_expose_runner_baseline_strategies() -> None:
    config = {**_campaign_config(), "model_roster": "baseline_mix", "seat_permutation": "configured_order"}
    rows = build_campaign_plan(config)["run_matrix"]

    assert len(rows) == 2
    assert all(row["contains_baseline"] for row in rows)
    assert all(row["runnable_with_current_batch_runner"] is False for row in rows)
    assert all(row["runnable_with_long_runner"] is True for row in rows)
    assert rows[0]["baseline_strategies"] == {
        "p2": "random_legal",
        "p3": "always_buy",
        "p4": "cash_conservative",
    }


class _Account:
    def __init__(self, available):
        self.available = available

    async def create_chat_completion(self, **_kwargs):
        pytest.fail("A closed campaign gate allowed generation")

    async def get_models(self):
        return OpenRouterResult(True, 200, {"data": []}, None, None, "models")

    async def get_credits(self):
        data = {"total_credits": 200, "total_usage": 200 - self.available}
        return OpenRouterResult(True, 200, {"data": data}, None, None, "credits")


def _offline():
    pytest.fail("An offline campaign tried to construct an OpenRouter client")


def _baseline(**overrides):
    return {**_campaign_config(), "model_roster": "baseline_field", "seat_permutation": "configured_order",
            "max_turns": 2, "cost_budget": 1, **overrides}


def _execute(root: Path, config: dict, **kwargs):
    return asyncio.run(run_campaign(config, runs_dir=root, openrouter_factory=_offline, force_execute=True, **kwargs))


def test_offline_execution_preserves_evidence_across_planning_and_limited_resume(tmp_path: Path) -> None:
    config = _baseline()
    first = _execute(tmp_path, config, max_runs=1)
    assert first["status_counts"] == {"completed": 1, "not_started_max_runs_limit": 1}
    root = Path(first["campaign_dir"])
    original = _rows(root / "results.jsonl")[0]
    launch = _read(root / "credits_before.json")
    result = _execute(tmp_path, config, max_runs=1)
    assert result["status_counts"] == {"completed": 1, "resumed_completed": 1}
    assert result["actual_cost"] == 0 and result["cost_coverage"] == "complete"
    entries = _read(root / "run_results.json")["runs"]
    assert entries[0] == {**original, "status": "resumed_completed"}
    assert _read(root / "credits_before.json") == launch
    assert _rows(root / "results.jsonl") == entries
    with (root / "results.csv").open(newline="", encoding="utf-8") as stream:
        assert [(r["run_id"], r["actor_id"], r["seat_index"]) for r in csv.DictReader(stream)] == [
            (e["run_id"], p["actor_id"], str(p["seat_index"])) for e in entries for p in e["players"]
        ]
    for row in entries:
        assert row["artifact_counts"]["prompts"] == row["usage"]["attempt_count"] == 0
        assert row["cost_report"]["total_actual_cost"] == 0
        assert row["cost_report"]["cost_coverage"] == "complete"
        assert all(player["actor_type"] == "baseline" for player in row["players"])
    leaders = _read(root / "leaderboard.json")["rows"]
    assert leaders and all(row["actor_type"] == "baseline" for row in leaders)
    _check_inventory(root)

    def evidence():
        return {file.name: file.read_bytes() for file in root.iterdir() if file.is_file()}

    original = evidence()
    dry = asyncio.run(run_campaign(config, runs_dir=tmp_path, openrouter_factory=_offline))
    assert dry["status"] == "dry_run_only"
    write_campaign_plan(config, runs_dir=tmp_path)
    with pytest.raises(ValueError, match="campaign_id"):
        write_campaign_plan(_baseline(max_turns=3), runs_dir=tmp_path)
    assert evidence() == original
    expected = {"resumed_completed": 2}
    assert _execute(tmp_path, config, max_runs=0)["status_counts"] == expected
    assert _execute(tmp_path, _baseline(cost_budget=0))["status_counts"] == expected
    with pytest.raises(FileExistsError, match="resume"):
        _execute(tmp_path, _baseline(resume=False))
    archived = tmp_path / entries[0]["run_id"]
    archived.rename(tmp_path / "moved")
    with pytest.raises(ValueError, match="missing run"):
        _execute(tmp_path, config)
    assert not archived.exists() and evidence() == original


def test_dry_run_cannot_be_overridden_by_execution_flags(tmp_path: Path, monkeypatch) -> None:
    import monopoly_arena.long_campaign as campaign

    monkeypatch.setattr(campaign, "run_campaign", lambda *a, **kw: pytest.fail("CLI started execution"))
    args = ["--config", "campaigns/monopoly-long-v1-smoke.json", "--runs-dir", str(tmp_path)]
    for flags in (["--dry-run", "--execute", "--force-execute"], ["--execute", "--max-runs", "-1"]):
        with pytest.raises(SystemExit) as exc:
            campaign.main([*args, *flags])
        assert exc.value.code == 2
    assert not list(tmp_path.iterdir())


def _pilot():
    return load_campaign_config("campaigns/monopoly-long-v1-e1-pilot-random-v1.json")


def _preflight():
    registry = resolve_repo_root() / "contracts/research/monopoly_long_v1_model_rosters.json"
    return {
        "preflight_version": "openrouter_campaign_preflight_v2",
        "observed_at_utc": datetime.now(timezone.utc).isoformat(),
        "roster_id": "frontier_medium_4lab",
        "credits": {"available_credits": 110.0},
        "verdict": {
            "all_tool_calls_ready": True, "all_billing_policies_satisfied": True,
            "openai_byok_ready": True, "all_routes_ready": True,
            "paid_pilot_authorized_by_preflight": True,
        },
        "provenance": {"registry_sha256": hashlib.sha256(registry.read_bytes()).hexdigest()},
    }


def test_pilot_stops_before_first_call_on_low_credit_or_missing_authorization(tmp_path):
    path = tmp_path / "preflight.json"
    config = {**_pilot(), "execution_preflight_path": str(path)}
    receipt = _preflight()
    for credits, status, reason in (
        (10, "credit", "available_credit_10.0_below_required_110.0"),
        (110, "preflight", "preflight_gate_not_authorized"),
    ):
        receipt["verdict"]["paid_pilot_authorized_by_preflight"] = status == "credit"
        path.write_text(json.dumps(receipt))
        class Account(_Account):
            async def get_credits(self):
                with pytest.raises(ValueError, match="active writer"):
                    write_campaign_plan(config, runs_dir=tmp_path / status)
                return await super().get_credits()

        result = asyncio.run(run_campaign(config, runs_dir=tmp_path / status,
                                          openrouter_factory=Account(credits), force_execute=True))
        assert result["stop_reason"] == reason and result["actual_cost"] == 0
        rows = _read(Path(result["campaign_dir"]) / "run_results.json")["runs"]
        assert len(rows) == 8 and all(row["status"] == f"not_started_{status}_gate" for row in rows)


def test_only_current_authorized_receipts_and_valid_accounting_can_open_gate():
    config = _pilot()
    payload = _preflight()
    snapshot = {"status": "ok", "payload": payload}
    assert _preflight_gate_stop_reason(config, snapshot) is None
    for flag in payload["verdict"]:
        payload["verdict"][flag] = "false"
        assert _preflight_gate_stop_reason(config, snapshot)
        payload["verdict"][flag] = True
    for invalid in (True, float("nan"), float("inf"), -1.0):
        payload["credits"]["available_credits"] = invalid
        assert _preflight_gate_stop_reason(config, snapshot) == "preflight_gate_available_credit_missing"
        for key in ("total_credits", "total_usage"):
            credits = {"total_credits": 110.0, "total_usage": 0.0, key: invalid}
            live = {"status": "ok", "data": {"data": credits}}
            assert _credit_gate_stop_reason(config, live) == "credit_gate_accounting_missing_required_110.0"
    payload["credits"]["available_credits"] = 110.0
    now = datetime.now(timezone.utc)
    payload["observed_at_utc"] = (now - timedelta(hours=7)).isoformat()
    assert _preflight_gate_stop_reason(config, snapshot).startswith("preflight_gate_stale")
    payload["observed_at_utc"] = (now + timedelta(days=1)).isoformat()
    assert _preflight_gate_stop_reason(config, snapshot) == "preflight_gate_timestamp_invalid"


class _BillingAccount(_Account):
    def __init__(self, is_byok, *, missing_cost=False):
        super().__init__(100)
        self.is_byok = is_byok
        self.missing_cost = missing_cost
        self.calls = 0

    async def create_chat_completion(self, **request):
        self.calls += 1
        assert request["provider"] == {"only": ["openai"], "allow_fallbacks": False}
        tool = request["tools"][0]["function"]["name"]
        response = {
            "id": f"generation-{self.calls}", "model": request["model"], "provider": "OpenAI",
            "usage": {"is_byok": self.is_byok, "cost": 0.25, "total_tokens": 30,
                      "cost_details": {"upstream_inference_cost": 0.01}},
            "choices": [{"finish_reason": "tool_calls", "message": {"tool_calls": [
                {"type": "function", "function": {"name": tool,
                    "arguments": '{"public_message":"","private_thought":"fixture"}'}}
            ]}}],
        }
        if self.missing_cost and self.calls == 2:
            del response["usage"]["cost"]
        return OpenRouterResult(True, 200, response, None, None, response["id"])


def _billing_run(root, account, **options):
    config = {**_campaign_config(), "model_roster": "frontier_medium_4lab", "max_turns": 1,
              "seat_permutation": "configured_order", "continue_on_failure": True}
    result = asyncio.run(run_campaign(config, runs_dir=root, openrouter_factory=account, force_execute=True, **options))
    rows = _rows(Path(result["campaign_dir"]) / "results.jsonl")
    return result, Path(rows[0]["run_dir"])


def test_confirmed_billing_allows_the_requested_move(tmp_path, monkeypatch):
    import monopoly_arena.long_campaign as campaign

    account = _BillingAccount(True)
    partial, _ = _billing_run(tmp_path, account, max_runs=1)
    folder = Path(partial["campaign_dir"])
    assert _read(folder / "execution_result.json")["completed_count"] == 1

    def interrupted(*args, **kwargs):
        raise OSError("interrupted before report publication")

    with monkeypatch.context() as m:
        m.setattr(campaign, "_write_campaign_dynamic_artifacts", interrupted)
        with pytest.raises(OSError, match="report publication"):
            _billing_run(tmp_path, account)
    observations = {p: p.read_bytes() for p in folder.glob("*.json") if p.name.startswith(
        ("credits_", "endpoint_snapshot_", "execution_preflight_snapshot")
    )}
    assert len(observations) == 5 and account.calls == 4
    result, run = _billing_run(tmp_path, account)
    assert result["completed_count"] == 2 and result["actual_cost"] == 1.04
    assert _read(folder / "execution_result.json")["completed_count"] == 2
    assert _read(folder / "budget_report.json")["actual_cost"] == 1.04
    assert _read(folder / "run_results.json")["runs"] == _rows(folder / "results.jsonl")
    assert all(path.read_bytes() == body for path, body in observations.items())
    _check_inventory(folder)
    assert account.calls == 4
    first = _rows(run / "actions.jsonl")[0]
    assert first["action"]["action"] == "buy_property" and first["decision_meta"]["valid"]
    assert not (run / "billing_policy_violation.json").exists()


def test_billing_failure_preserves_the_charge_and_stops_before_action(tmp_path):
    account = _BillingAccount(False)
    result, run = _billing_run(tmp_path, account)
    assert account.calls == 1
    assert _read(run / "billing_policy_violation.json")["violations"] == ["required_byok_not_confirmed"]
    assert not (run / "actions.jsonl").exists() or not _rows(run / "actions.jsonl")
    call, = (run / "calls").glob("*.json")
    assert _read(call)["status"] == "received"
    assert result["actual_cost"] == 0.25
    assert result["status_counts"] == {"failed": 1, "not_started_after_failure": 1}
    retried, _ = _billing_run(tmp_path, account)
    assert account.calls == 1 and retried["status_counts"] == result["status_counts"]


def test_zero_budget_stops_before_first_cell(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="budget_policy"):
        _execute(tmp_path, _baseline(budget_policy="stop_immediatly", cost_budget=0))
    assert not list(tmp_path.iterdir())
    result = _execute(tmp_path, _baseline(cost_budget=0))
    assert result["status_counts"] == {"not_started_budget_stop": 2}
    assert result["actual_cost"] == 0


def test_incomplete_cell_halts_and_prior_spend_survives_reordering(tmp_path: Path) -> None:
    config = _baseline()
    plan = build_campaign_plan(config)
    first, last = sorted(plan["run_matrix"], key=lambda row: row["execution_rank"])
    prior = tmp_path / last["run_id"]
    prior.mkdir()
    (prior / "cost_report.json").write_text('{"total_actual_cost":1,"cost_coverage":"complete"}')
    result = _execute(tmp_path, {**config, "continue_on_failure": True})
    assert result["actual_cost"] == 1
    assert result["status_counts"] == {"not_started_budget_stop": 1, "failed": 1}
    assert not (tmp_path / first["run_id"]).exists()

    # With the cost gate open, the incomplete cell itself must still halt new work.
    result = _execute(tmp_path, {**config, "cost_budget": 10})
    assert result["status_counts"] == {"failed": 1, "not_started_after_failure": 1}
    assert not (tmp_path / first["run_id"]).exists()


def test_incomplete_receipt_stops_new_work_even_if_failures_may_continue(tmp_path):
    account = _BillingAccount(True, missing_cost=True)
    result, _ = _billing_run(tmp_path, account)
    assert account.calls == 2
    assert result["stop_reason"] == "incomplete_cost_coverage_cannot_verify_remaining_budget"
    assert result["status_counts"] == {"completed": 1, "not_started_budget_stop": 1}
    report = _read(Path(result["campaign_dir"]) / "budget_report.json")
    for totals in (result, report):
        assert totals["actual_cost"] is None and totals["known_cost_subtotal"] == 0.26
