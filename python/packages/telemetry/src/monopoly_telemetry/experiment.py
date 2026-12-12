from __future__ import annotations

from collections import Counter, defaultdict
from datetime import datetime, timezone
from heapq import nlargest
from pathlib import Path
from typing import Any

from .execution_cost import reported_amount
from .run_files import RunFiles
from .usage import USAGE_FIELDS, Charges, checked_attempts
from .writer_jsonl import iter_jsonl_strict, write_jsonl

Row = dict[str, Any]


EXPERIMENT_MANIFEST_VERSION = "experiment_manifest_v1"
REVIEW_COST_AGGREGATE_VERSION = "review_cost_aggregate_v2"
OPENROUTER_REASONING_POLICY_VERSION = "openrouter_reasoning_effort_only_v1"

PROVIDER_REASONING_SEMANTICS = {
    "openai": {
        "native_control": "reasoning effort",
        "openrouter_low_mapping": "OpenRouter routes effort=low to the provider's low reasoning-effort control when supported.",
        "token_budget_policy": "No max_tokens or reasoning token budget is set by MonopolyBench.",
    },
    "anthropic": {
        "native_control": "extended thinking budget semantics",
        "openrouter_low_mapping": "OpenRouter abstracts Claude thinking controls behind effort=low when supported.",
        "token_budget_policy": "No explicit thinking budget is set by MonopolyBench.",
    },
    "google": {
        "native_control": "Gemini thinking level/budget semantics",
        "openrouter_low_mapping": "OpenRouter maps effort=low to the lowest supported Gemini thinking control for the route.",
        "token_budget_policy": "No thinkingBudget, maxOutputTokens, or max_tokens setting is set by MonopolyBench.",
    },
    "x-ai": {
        "native_control": "reasoning_effort",
        "openrouter_low_mapping": "OpenRouter routes effort=low to xAI's low reasoning-effort control when supported.",
        "token_budget_policy": "No max_tokens or reasoning token budget is set by MonopolyBench.",
    },
    "unknown": {
        "native_control": "provider-specific reasoning control, if supported",
        "openrouter_low_mapping": "OpenRouter receives effort=low; provider-native semantics should be checked for this model route.",
        "token_budget_policy": "No max_tokens or reasoning token budget is set by MonopolyBench.",
    },
}


def build_experiment_manifest(
    *,
    experiment_id: str,
    benchmark_tracks: list[str],
    models: list[dict[str, Any]] | list[str],
    reasoning_policy: dict[str, Any] | None,
    batch_type: str | None = None,
    run_count: int | None = None,
) -> dict[str, Any]:
    model_rows = [_model_manifest_row(model, reasoning_policy) for model in models]
    return {
        "schema_version": "v1",
        "experiment_manifest_version": EXPERIMENT_MANIFEST_VERSION,
        "experiment_id": experiment_id,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "gateway": "openrouter",
        "gateway_policy": {
            "status": "openrouter_only",
            "direct_provider_apis_used": False,
        },
        "batch_type": batch_type,
        "benchmark_tracks": benchmark_tracks,
        "run_count": run_count,
        "exact_model_ids": [row["openrouter_model_id"] for row in model_rows],
        "models": model_rows,
        "reasoning_policy": _reasoning_policy(reasoning_policy),
        "max_token_policy": {
            "max_tokens_set": False,
            "reasoning_max_tokens_set": False,
            "note": "MonopolyBench does not set max_tokens, max_completion_tokens, reasoning.max_tokens, thinkingBudget, or provider token-budget controls.",
        },
        "usage_accounting": {
            "source": "openrouter_actuals_only",
            "local_tokenizer_estimates_used": False,
            "per_call_artifacts": ["usage_attempts.jsonl"],
            "per_decision_artifacts": ["usage_decisions.jsonl"],
            "aggregate_artifacts": ["usage.json", "cost_report.json", "token_report.json", "review_cost_aggregate.json"],
            "fields": list(USAGE_FIELDS),
        },
        "prompt_pipeline": {
            "status": "unchanged",
            "note": "Experiment manifests and accounting artifacts are post-hoc/control metadata and are not injected into prompts.",
        },
    }


def build_review_cost_aggregate(
    *,
    batch_id: str,
    batch_type: str,
    entries: list[dict[str, Any]],
) -> dict[str, Any]:
    review = ReviewCosts()
    review.extend(entries)
    return review.report(batch_id, batch_type, entries)


_FIELDS = tuple(k for k in USAGE_FIELDS if k != "cost")
_GROUPS = ("openrouter_model_id", "participant_model_id", "run_id", "decision_type", "player_id")


class _Totals:
    """Append reported counts once. Preserve the order and rounding of provider costs."""

    def __init__(self) -> None:
        self.count = 0
        self.charges = Charges()
        self.sums = dict.fromkeys(_FIELDS, 0)
        self.missing: dict[str, int] = defaultdict(int)

    def add(self, row: Row) -> None:
        self.count += 1
        self.charges.add(row.get("cost"))
        for key in _FIELDS:
            value = row.get(key)
            if type(value) is int and value >= 0:
                self.sums[key] += value
            else:
                self.missing[key] += 1

    def values(self, *, incomplete: bool = False) -> Row:
        totals = self.charges.totals()
        if incomplete:
            totals["cost"] = None
        known = {}
        for field, value in self.sums.items():
            if field in self.missing or incomplete:
                totals[field] = None
                if self.missing.get(field, 0) < self.count:
                    known[field] = value
            else:
                totals[field] = value
        if self.missing:
            totals["missing_by_field"] = dict(self.missing)
        if known:
            totals["known_subtotals"] = known
        return totals


def _usage_totals(rows: list[Row]) -> Row:
    group = _Totals()
    for row in rows:
        group.add(row)
    return group.values()


class ReviewCosts:
    """Append validated run ledgers. Reports use the same path for one run or many."""

    def __init__(self) -> None:
        self._runs: set[str] = set()
        self._call_ids: set[str] = set()
        self.total = _Totals()
        self.counts: Counter[str] = Counter()
        self.calls: list[Row] = []
        self.decisions: list[Row] = []
        self.missing_attempts = self.missing_decisions = 0
        self.groups: dict[str, dict[str, _Totals]] = {k: defaultdict(_Totals) for k in _GROUPS}
        self.by_turn: list[Row] = []

    def extend(self, entries: list[Row]) -> None:
        calls, decisions, missing, missing_decisions = _collect_usage_rows(entries, self._runs, self._call_ids)
        self.missing_attempts += missing
        self.missing_decisions += missing_decisions
        self.calls.extend(calls)
        self.decisions.extend(decisions)
        # A retry flag is repeated on the original request and every retry.
        # Index 1 identifies each retried decision exactly once, even with recovery.
        linked = [r for r in calls if r.get("applied", True)]
        self.counts.update(
            retry_call_count=sum(r["attempt_index"] > 0 for r in linked),
            retry_decision_count=sum(r["attempt_index"] == 1 for r in linked),
            calls_on_retried_decisions=sum(bool(r.get("retry_used")) for r in linked),
            fallback_call_count=sum(r.get("fallback_model_used") is True for r in calls),
            missing_fallback_model_flags=sum("fallback_model_used" not in r for r in calls),
            fallback_decision_count=sum(r["attempt_index"] == 0 and bool(r.get("fallback_used")) for r in linked),
            calls_on_fallback_decisions=sum(bool(r.get("fallback_used")) for r in linked),
            linked_decision_count=sum(r["attempt_index"] == 0 for r in linked),
            unlinked_call_count=len(calls) - len(linked),
            missing_usage_call_count=sum(r.get("accounting_status") == "missing_openrouter_usage" for r in calls),
        )
        self.by_turn.extend(_group_by_turn(calls))
        self.by_turn.sort(key=lambda r: (r["run_id"], r["turn_index"]))
        for row in calls:
            self.total.add(row)
            for field, groups in self.groups.items():
                key = row.get(field)
                if field == "participant_model_id" and not key:
                    key = row.get("openrouter_model_id")
                groups[key or "unknown"].add(row)

    def _group(self, field: str) -> Row:
        return {name: {"count": group.count, **group.values()} for name, group in self.groups[field].items()}

    def report(self, batch_id: str, batch_type: str, entries: list[Row]) -> Row:
        calls = self.calls
        totals = self.total.values(incomplete=bool(self.missing_attempts))
        totals.update(self.counts)
        if self.counts["missing_fallback_model_flags"]:
            totals["fallback_call_count"] = None
        queue, eligible = _manual_review_queue(entries, calls, self.decisions)
        return {
            "schema_version": "v1",
            "review_cost_aggregate_version": REVIEW_COST_AGGREGATE_VERSION,
            "review_metrics_version": "review_metrics_v2",
            "batch_id": batch_id,
            "batch_type": batch_type,
            "created_at": datetime.now(timezone.utc).isoformat(),
            "source": "openrouter_actuals_only",
            "local_tokenizer_estimates_used": False,
            "run_count": len(entries),
            "call_count": len(calls),
            "decision_count": len(self.decisions),
            "missing_usage_ledger_count": self.missing_attempts,
            "missing_decision_ledger_count": self.missing_decisions,
            "totals": totals,
            "by_model": self._group("openrouter_model_id"),
            "by_participant": self._group("participant_model_id"),
            "by_run": self._group("run_id"),
            "by_decision_type": self._group("decision_type"),
            "by_player": self._group("player_id"),
            "by_turn": self.by_turn,
            "per_call": calls,
            "per_decision": self.decisions,
            "manual_review_queue": queue,
            "eligible_review_items": eligible,
            "omitted_review_items": eligible - len(queue),
        }


def usage_calls_jsonl(aggregate: dict[str, Any]) -> list[dict[str, Any]]:
    calls = aggregate.get("per_call")
    return [row for row in calls if isinstance(row, dict)] if isinstance(calls, list) else []


def write_experiment_review_artifacts(
    run_files: RunFiles,
    *,
    benchmark_tracks: list[str],
    models: list[dict[str, Any]] | list[str],
    reasoning_policy: dict[str, Any] | None,
    batch_type: str,
) -> dict[str, Any]:
    manifest = build_experiment_manifest(
        experiment_id=run_files.run_id,
        benchmark_tracks=benchmark_tracks,
        models=models,
        reasoning_policy=reasoning_policy,
        batch_type=batch_type,
        run_count=1,
    )
    aggregate = build_review_cost_aggregate(
        batch_id=run_files.run_id,
        batch_type=batch_type,
        entries=[
            {
                "run_id": run_files.run_id,
                "run_index": 0,
                "run_dir": str(run_files.run_dir),
                "status": "completed",
            }
        ],
    )
    run_files.write_json_artifact(run_files.experiment_manifest_path, manifest)
    run_files.write_json_artifact(run_files.review_cost_aggregate_path, aggregate)
    write_jsonl(run_files.review_cost_calls_path, usage_calls_jsonl(aggregate))
    return aggregate


def _model_manifest_row(model: dict[str, Any] | str, reasoning_policy: dict[str, Any] | None) -> dict[str, Any]:
    if isinstance(model, dict):
        model_id = str(model.get("openrouter_model_id") or model.get("model_id") or model.get("id") or "unknown")
        display_name = model.get("model_display_name") or model.get("display_name")
        reasoning = model.get("reasoning") if isinstance(model.get("reasoning"), dict) else reasoning_policy
    else:
        model_id = str(model)
        display_name = None
        reasoning = reasoning_policy
    provider = _provider_from_model_id(model_id)
    return {
        "openrouter_model_id": model_id,
        "model_display_name": display_name,
        "provider": provider,
        "openrouter_provider_routing": model.get("provider") if isinstance(model, dict) else None,
        "reasoning": _reasoning_policy(reasoning)["request_payload"],
        "provider_native_reasoning_semantics": PROVIDER_REASONING_SEMANTICS.get(
            provider,
            PROVIDER_REASONING_SEMANTICS["unknown"],
        ),
    }


def _reasoning_policy(reasoning_policy: dict[str, Any] | None) -> dict[str, Any]:
    if reasoning_policy is None:
        return {
            "policy_id": "none",
            "policy_version": OPENROUTER_REASONING_POLICY_VERSION,
            "request_payload": None,
            "effort": None,
        }
    effort = reasoning_policy.get("effort") if isinstance(reasoning_policy, dict) else None
    return {
        "policy_id": f"effort_{effort}_v1" if effort else "custom_effort_v1",
        "policy_version": OPENROUTER_REASONING_POLICY_VERSION,
        "request_payload": {"effort": effort} if effort else dict(reasoning_policy),
        "effort": effort,
    }


def _provider_from_model_id(model_id: str) -> str:
    return model_id.split("/", 1)[0] if "/" in model_id else "unknown"


def _collect_usage_rows(
    entries: list[Row], seen: set[str], call_ids: set[str],
) -> tuple[list[Row], list[Row], int, int]:
    calls: list[Row] = []
    decisions: list[Row] = []
    missing = missing_decisions = 0
    for entry in entries:
        run_id = entry.get("run_id")
        if not isinstance(run_id, str) or not run_id or run_id in seen:
            raise ValueError("Missing or repeated review run ID")
        seen.add(run_id)
        if not entry.get("run_dir"):
            missing += 1
            missing_decisions += 1
            continue
        run = Path(entry["run_dir"])
        source = dict(batch_run_id=run_id, batch_run_index=entry.get("run_index"),
                      batch_status=entry.get("status"), run_dir=str(run))
        attempts, summaries = run / "usage_attempts.jsonl", run / "usage_decisions.jsonl"
        observed = attempts.is_file()
        missing += not observed
        by_decision: dict[str, list[Row]] = defaultdict(list)
        for call in checked_attempts(iter_jsonl_strict(attempts), run_id, call_ids=call_ids):
            by_decision[call["decision_id"]].append(call)
            if call.get("cost_status", "known") != "known":
                call["cost"] = None
            call.update(source)
            calls.append(call)
        if not summaries.is_file():
            missing_decisions += 1
            continue
        linked = set()
        for decision in iter_jsonl_strict(summaries):
            key = decision.get("decision_id")
            n = decision.get("attempt_count")
            if (decision.get("run_id") != run_id or not isinstance(key, str) or not key or key in linked
                    or type(n) is not int or n < 1):
                raise ValueError(f"{run_id}: conflicting decision usage")
            linked.add(key)
            if observed:
                _check_decision(decision, by_decision.pop(key, []))
            decision.update(source)
            decisions.append(decision)
        if by_decision:
            raise ValueError(f"{run_id}: decision usage is missing calls")
    for rows in calls, decisions:
        for row in rows:
            if row.get("input_tokens") is None:
                row["input_tokens"] = row.get("prompt_tokens")
            if row.get("output_tokens") is None:
                row["output_tokens"] = row.get("completion_tokens")
    return calls, decisions, missing, missing_decisions


def _check_decision(decision: Row, calls: list[Row]) -> None:
    key = decision["decision_id"]
    if len(calls) != decision["attempt_count"]:
        raise ValueError(f"{key}: decision and attempt counts disagree")
    for call in calls:
        if call.get("applied", True) and any(call.get(k) != decision.get(k)
                                             for k in ("decision_type", "player_id", "turn_index")):
            raise ValueError(f"{key}: decision and attempt refer to different observations")
    # Historical usage files sometimes saved the known part as the whole.
    # Keep it available while making a partial bill or token sum explicit.
    if len(calls) == 1:
        total = reported_amount(calls[0].get("cost"))
        known = total or 0.0
    else:
        metrics = _usage_totals(calls)
        total, known = metrics["cost"], metrics["known_cost_subtotal"]
        for field in metrics.get("known_subtotals", {}):
            decision[field] = None
        if metrics.get("known_subtotals"):
            decision["known_subtotals"] = metrics["known_subtotals"]
    price = reported_amount(decision.get("cost"))
    if price is not None and abs(price - known) > 1e-9:
        raise ValueError(f"{key}: decision and attempt costs disagree")
    if total is None and price is not None:
        decision["recorded_cost"] = price
        decision["known_cost_subtotal"] = known
    decision["cost"] = total


def _group_by_turn(rows: list[Row]) -> list[Row]:
    groups: dict[tuple[str, int], list[Row]] = defaultdict(list)
    for row in rows:
        turn = row.get("turn_index")
        if type(turn) is int:
            groups[row["run_id"], turn].append(row)
    return [
        {"run_id": run_id, "turn_index": turn, "call_count": len(calls), **_usage_totals(calls)}
        for (run_id, turn), calls in groups.items()
    ]


_REVIEW_FIELDS = (
    "run_id", "run_dir", "decision_id", "attempt_index", "call_id", "turn_index", "decision_type", "player_id",
    "openrouter_model_id", "participant_model_id", "cost", "input_tokens", "output_tokens", "reasoning_tokens",
    "total_tokens", "latency_ms", "retry_used", "fallback_used", "fallback_model_used", "response_condition",
    "accounting_status", "error_type",
)


def _manual_review_queue(entries: list[Row], calls: list[Row], decisions: list[Row]) -> tuple[list[Row], int]:
    """Keep failed runs visible. Spread the remaining review slots over the whole ledger."""
    limit = 500
    failed = [{"queue_item_type": "failed_run", "run_id": e["run_id"], "run_dir": e.get("run_dir"),
               "status": e.get("status"), "error": e.get("error"), "suggested_labels": ["manual_review"]}
              for e in entries if e.get("status") != "completed"]
    queue = failed[:limit]
    reasons: dict[int, list[str]] = defaultdict(list)
    for field, label in (("cost", "high_cost_call"), ("reasoning_tokens", "high_reasoning_tokens_call")):
        valid = (i for i, r in enumerate(calls) if type(r.get(field)) in (int, float) and r[field] > 0)
        for i in nlargest(25, valid, key=lambda i: calls[i][field]):
            reasons[i].append(label)
    priority = list(reasons)
    others = []
    for i, row in enumerate(calls):
        if (not row.get("applied", True) or row.get("fallback_used") or row.get("retry_used") or row["attempt_index"] > 0
                or row.get("accounting_status") == "missing_openrouter_usage"):
            if i not in reasons:
                others.append(i)
            reasons[i].append("reliability_review")
    take = min(len(others), max(0, limit - len(queue) - len(priority)))
    priority.extend(others[(2 * i + 1) * len(others) // (2 * take)] for i in range(take))
    usage = {(r["run_id"], r["decision_id"]): r for r in decisions}
    for i in priority[:limit - len(queue)]:
        row = calls[i]
        item = {k: row.get(k) for k in _REVIEW_FIELDS}
        item.update(queue_item_type=reasons[i][0], reasons=reasons[i], suggested_labels=["manual_review"],
                    linked_attempt=row.get("applied", True))
        key = row["run_id"], row["decision_id"]
        if row.get("applied", True) and key in usage:
            item["decision_usage"] = usage[key]
        queue.append(item)
    return queue, len(failed) + len(reasons)
