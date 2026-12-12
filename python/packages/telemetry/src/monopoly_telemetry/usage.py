from __future__ import annotations

from collections.abc import Iterable, Iterator
from typing import Any

from .execution_cost import call_cost, generation_id_from_response, matches_generation, reported_amount, token_count
from .run_files import RunFiles, evidence_paths
from .writer_jsonl import decode_json, read_jsonl_strict, write_jsonl


USAGE_ACCOUNTING_VERSION = "usage_accounting_v3"
USAGE_FIELDS = (
    "prompt_tokens",
    "input_tokens",
    "completion_tokens",
    "output_tokens",
    "total_tokens",
    "native_prompt_tokens",
    "native_completion_tokens",
    "native_total_tokens",
    "reasoning_tokens",
    "cached_tokens",
    "cache_read_tokens",
    "cache_write_tokens",
    "cost",
    "latency_ms",
)

# Why a configured fallback model served an attempt. Response conditions come from the
# arena's versioned refusal-recovery policy; accounting only describes them.
FALLBACK_TRIGGERS = {"fallback_without_private_thought": "explicit_provider_refusal_after_same_model_retry"}


def _usage_for_decisions(
    run_files: RunFiles, decisions: list[dict[str, Any]],
) -> tuple[dict[str, Any], list[dict[str, Any]], list[dict[str, Any]]]:
    attempts = _all_attempt_usage_rows(run_files, decisions)
    per_decision = _decision_usage_rows(attempts)
    return _aggregate_usage(run_files.run_id, attempts, per_decision), attempts, per_decision


def build_usage_report(run_files: RunFiles, *, byok_aware: bool = False) -> dict[str, Any]:
    report, _, _ = _usage_for_decisions(run_files, read_jsonl_strict(run_files.decisions_path))
    if byok_aware:
        report["source"] = "openrouter_and_byok_actuals"
    return report


def write_usage_artifacts(run_files: RunFiles) -> dict[str, Any]:
    report, attempt_rows, decision_rows = _usage_for_decisions(
        run_files, read_jsonl_strict(run_files.decisions_path)
    )
    write_jsonl(run_files.usage_attempts_path, attempt_rows)
    write_jsonl(run_files.usage_decisions_path, decision_rows)
    run_files.write_json_artifact(run_files.usage_path, report)
    run_files.write_json_artifact(run_files.cost_report_path, _cost_report(report))
    return report


def _all_attempt_usage_rows(run_files: RunFiles, decisions: list[dict[str, Any]]) -> list[dict[str, Any]]:
    rows = _attempt_usage_rows(decisions)
    participants = {row.get("decision_id"): row for row in decisions if row.get("decision_id")}
    accounted_calls = {row["call_id"] for row in rows if row.get("call_id")}
    legacy_accounted = {(row["decision_id"], row["attempt_index"]) for row in rows if not row.get("call_id")}
    for path in evidence_paths(run_files.run_dir / "calls"):
        call = decode_json(path.read_bytes())
        if call["call_id"] in accounted_calls or (call["decision_id"], call["attempt_index"]) in legacy_accounted:
            continue
        result = _dict(call.get("result"))
        raw = _dict(result.get("response_json"))
        normalized = _normalize_usage(_dict(raw.get("usage")), raw)
        decision = _dict(participants.get(call["decision_id"]))
        requested = call["request"].get("model")
        participant = decision.get("openrouter_model_id") or requested
        fallback = bool(requested and participant and requested != participant)
        # Older call records predate the saved condition; do not guess why a fallback ran.
        condition = call.get("response_condition") or ("unrecorded" if fallback else "standard")
        rows.append({**normalized, "run_id": run_files.run_id, "decision_id": call["decision_id"],
                     "attempt_index": call["attempt_index"], "player_id": call.get("player_id"),
                     "turn_index": call.get("turn_index"), "decision_type": call.get("decision_type"),
                     "openrouter_model_id": raw.get("model") or requested, "call_id": call["call_id"],
                     "participant_model_id": participant,
                     "participant_model_display_name": decision.get("model_display_name") or participant,
                     "requested_model_id": requested, "response_condition": condition,
                     "fallback_model_used": fallback,
                     "call_status": call["status"], "input_tokens": normalized["prompt_tokens"],
                     "output_tokens": normalized["completion_tokens"],
                     "accounting_status": "actual_openrouter_usage" if normalized["usage_seen"] else "missing_openrouter_usage",
                     "error_type": result.get("error_type"), "applied": False})
    return rows


def _attempt_usage_rows(decisions: list[dict[str, Any]]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for decision in decisions:
        if decision.get("phase") != "decision_resolved":
            continue
        attempts = _list(decision.get("attempts"))
        for index, attempt_value in enumerate(attempts):
            attempt = _dict(attempt_value)
            raw = _dict(attempt.get("raw_response"))
            usage = _dict(raw.get("usage"))
            normalized = _normalize_usage(usage, raw)
            participant = decision.get("openrouter_model_id")
            requested = attempt.get("requested_model") or participant
            rows.append(
                {
                    "schema_version": "v1",
                    "usage_accounting_version": USAGE_ACCOUNTING_VERSION,
                    "run_id": decision.get("run_id"),
                    "decision_id": decision.get("decision_id"),
                    "attempt_index": index,
                    "turn_index": decision.get("turn_index"),
                    "decision_type": decision.get("decision_type"),
                    "player_id": decision.get("player_id"),
                    # openrouter_model_id is the model that served this attempt; the
                    # participant is the seat's configured model, which owns the decision.
                    "openrouter_model_id": raw.get("model") or requested,
                    "model_display_name": raw.get("model") or requested or decision.get("model_display_name"),
                    "participant_model_id": participant,
                    "participant_model_display_name": decision.get("model_display_name") or participant,
                    "requested_model_id": requested,
                    "response_condition": attempt.get("response_condition") or "standard",
                    "fallback_model_used": bool(requested and participant and requested != participant),
                    "openrouter_request_id": attempt.get("openrouter_request_id"),
                    "call_id": attempt.get("call_id"),
                    "openrouter_status_code": attempt.get("openrouter_status_code"),
                    "generation_id": generation_id_from_response(raw),
                    "finish_reason": _finish_reason(raw),
                    "accounting_status": "actual_openrouter_usage" if normalized["usage_seen"] else "missing_openrouter_usage",
                    **{key: value for key, value in normalized.items() if key != "usage_seen"},
                    "input_tokens": normalized["prompt_tokens"],
                    "output_tokens": normalized["completion_tokens"],
                    "raw_usage": usage,
                    "latency_ms": attempt.get("latency_ms"),
                    "retry_used": bool(decision.get("retry_used")),
                    "fallback_used": bool(decision.get("fallback_used")),
                    "fallback_reason": decision.get("fallback_reason"),
                    "error_type": attempt.get("error_type"),
                }
            )
    return rows


def checked_attempts(
    rows: Iterable[dict[str, Any]], run_id: str, *, call_ids: set[str] | None = None,
) -> Iterator[dict[str, Any]]:
    """Physical call IDs are unique. Only resolved calls occupy an attempt index."""
    seen = call_ids if call_ids is not None else set()
    stages: dict[str, int] = {}
    for line, row in enumerate(rows, 1):
        key, n = row.get("decision_id"), row.get("attempt_index")
        call_id, linked = row.get("call_id"), row.get("applied", True)
        if (row.get("run_id") != run_id or not isinstance(key, str) or not key or type(n) is not int or n < 0
                or type(linked) is not bool or (not linked and not call_id)
                or any(type(row[k]) is not bool for k in ("retry_used", "fallback_used", "fallback_model_used") if k in row)
                or (call_id is not None and (not isinstance(call_id, str) or not call_id or call_id in seen))):
            raise ValueError(f"{run_id}: invalid or repeated usage call on line {line}")
        if call_id is not None:
            seen.add(call_id)
        if linked:
            if stages.get(key, 0) != n:
                raise ValueError(f"{key}: missing or repeated resolved attempt {n}")
            stages[key] = n + 1
        yield row


def _decision_usage_rows(attempt_rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    grouped: dict[str, list[dict[str, Any]]] = {}
    for row in attempt_rows:
        decision_id = str(row.get("decision_id") or "")
        grouped.setdefault(decision_id, []).append(row)
    rows: list[dict[str, Any]] = []
    for decision_id, attempts in sorted(grouped.items()):
        first = attempts[0]
        rows.append(
            {
                "schema_version": "v1",
                "usage_accounting_version": USAGE_ACCOUNTING_VERSION,
                "run_id": first.get("run_id"),
                "decision_id": decision_id,
                "turn_index": first.get("turn_index"),
                "decision_type": first.get("decision_type"),
                "player_id": first.get("player_id"),
                "openrouter_model_id": _participant(first),
                "model_display_name": first.get("participant_model_display_name") or first.get("model_display_name"),
                "attempt_count": len(attempts),
                "fallback_attempt_count": sum(1 for row in attempts if row.get("fallback_model_used")),
                "fallback_models_used": sorted({str(row.get("requested_model_id")) for row in attempts
                                                if row.get("fallback_model_used")}),
                "accounting_status": _combined_status(attempts),
                **_totals(attempts),
                "retry_used": any(row.get("retry_used") for row in attempts),
                "fallback_used": any(row.get("fallback_used") for row in attempts),
                "fallback_reason": next((row.get("fallback_reason") for row in attempts if row.get("fallback_reason")), None),
            }
        )
    return rows


def _aggregate_usage(
    run_id: str,
    attempt_rows: list[dict[str, Any]],
    decision_rows: list[dict[str, Any]],
) -> dict[str, Any]:
    costs = cost_totals(attempt_rows)
    # A decision's token subtotal can hide a missing attempt on either side of a retry.
    missing_tokens = sum(row["total_tokens"] is None for row in attempt_rows)
    totals = _totals(decision_rows)
    totals["cost"] = costs["cost"]
    return {
        "schema_version": "v1",
        "usage_accounting_version": USAGE_ACCOUNTING_VERSION,
        "run_id": run_id,
        "source": "openrouter_actuals_only",
        "local_tokenizer_estimates_used": False,
        "attempt_count": len(attempt_rows),
        "decision_count": len(decision_rows),
        "missing_usage_attempt_count": sum(1 for row in attempt_rows if row["accounting_status"] == "missing_openrouter_usage"),
        "missing_cost_attempt_count": costs["missing_cost_attempt_count"],
        "missing_token_attempt_count": missing_tokens,
        "token_coverage": "partial_or_missing" if missing_tokens else "complete",
        "cost_coverage": "complete" if costs["cost"] is not None else "partial_or_missing",
        "known_cost_subtotal": costs["known_cost_subtotal"],
        "fallback_attempt_count": sum(1 for row in attempt_rows if row.get("fallback_model_used")),
        "totals": totals,
        "by_model": _usage_groups(attempt_rows, decision_rows, "openrouter_model_id"),
        "by_player": _usage_groups(attempt_rows, decision_rows, "player_id"),
    }


def _participant(row: dict[str, Any]) -> str:
    return str(row.get("participant_model_id") or row.get("openrouter_model_id") or "unknown")


class Charges:
    """Accumulate in request order. Round only when publishing a snapshot."""

    def __init__(self) -> None:
        self.subtotal = 0.0
        self.missing = 0

    def add(self, raw: Any) -> None:
        value = reported_amount(raw)
        if value is None:
            self.missing += 1
        else:
            self.subtotal += value

    def totals(self) -> dict[str, Any]:
        subtotal = round(self.subtotal, 10)
        return {
            "cost": None if self.missing else subtotal,
            "known_cost_subtotal": subtotal,
            "missing_cost_attempt_count": self.missing,
        }


def cost_totals(rows: list[dict[str, Any]], *, field: str = "cost") -> dict[str, Any]:
    """Only an empty ledger or a price for every call establishes the full cost."""
    charges = Charges()
    for row in rows:
        charges.add(row.get(field))
    return charges.totals()


def _usage_groups(
    attempts: list[dict[str, Any]], decisions: list[dict[str, Any]], field: str,
) -> dict[str, dict[str, Any]]:
    # Fallback calls belong to the participant's seat. Sum spend directly from calls
    # so a missing charge in a retry does not hide a known first-attempt charge.
    by_decision: dict[str, list[dict[str, Any]]] = {}
    by_attempt: dict[str, list[dict[str, Any]]] = {}
    for row in decisions:
        by_decision.setdefault(str(row.get(field) or "unknown"), []).append(row)
    for row in attempts:
        key = _participant(row) if field == "openrouter_model_id" else str(row.get(field) or "unknown")
        by_attempt.setdefault(key, []).append(row)
        by_decision.setdefault(key, [])
    result = {}
    for key, entries in by_decision.items():
        calls = by_attempt.get(key, [])
        costs = cost_totals(calls)
        result[key] = {
            "decision_count": len(entries),
            **_totals(entries),
            "cost": costs["cost"],
            "known_cost_subtotal": costs["known_cost_subtotal"],
            "own_model": _attempt_breakdown([row for row in calls if not row.get("fallback_model_used")]),
            "fallback_models": _fallback_breakdown(calls),
        }
    return result


def _attempt_breakdown(rows: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "attempt_count": len(rows),
        "prompt_tokens": _sum_optional(rows, "prompt_tokens"),
        "completion_tokens": _sum_optional(rows, "completion_tokens"),
        "total_tokens": _sum_optional(rows, "total_tokens"),
        "reasoning_tokens": _sum_optional(rows, "reasoning_tokens"),
        **cost_totals(rows),
    }


def _fallback_breakdown(rows: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """Fallback models nest under the participant that used them, with why and where."""
    by_fallback: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        if row.get("fallback_model_used"):
            by_fallback.setdefault(str(row.get("requested_model_id")), []).append(row)
    breakdown: dict[str, dict[str, Any]] = {}
    for model_id, fallback_rows in sorted(by_fallback.items()):
        conditions = sorted({str(row.get("response_condition") or "standard") for row in fallback_rows})
        decision_ids = sorted({str(row.get("decision_id")) for row in fallback_rows})
        breakdown[model_id] = {
            **_attempt_breakdown(fallback_rows),
            "served_model_ids": sorted({str(row.get("openrouter_model_id")) for row in fallback_rows}),
            "decision_count": len(decision_ids),
            "decision_ids": decision_ids,
            "response_conditions": conditions,
            "triggers": sorted({FALLBACK_TRIGGERS.get(condition, f"unrecognized_condition:{condition}")
                                for condition in conditions}),
        }
    return breakdown


def _cost_report(usage_report: dict[str, Any]) -> dict[str, Any]:
    totals = _dict(usage_report.get("totals"))
    return {
        "schema_version": "v1",
        "usage_accounting_version": USAGE_ACCOUNTING_VERSION,
        "run_id": usage_report.get("run_id"),
        "source": usage_report.get("source"),
        "local_tokenizer_estimates_used": False,
        "total_actual_cost": totals.get("cost"),
        "known_cost_subtotal": usage_report.get("known_cost_subtotal"),
        "cost_coverage": usage_report.get("cost_coverage"),
        "attempt_count": usage_report.get("attempt_count"),
        "missing_cost_attempt_count": usage_report.get("missing_cost_attempt_count"),
        "total_estimated_cost": None,
        "missing_usage_attempt_count": usage_report.get("missing_usage_attempt_count"),
        "by_model": _dict(usage_report.get("by_model")),
        "by_player": _dict(usage_report.get("by_player")),
    }


def _normalize_usage(usage: dict[str, Any], raw: dict[str, Any]) -> dict[str, Any]:
    generation_data = _generation_data(raw)
    native = _dict(usage.get("native_tokens"))
    prompt_details = _dict(usage.get("prompt_tokens_details"))
    completion_details = _dict(usage.get("completion_tokens_details"))
    billing = call_cost(usage, raw=raw, generation=generation_data)
    prompt = token_count(usage.get("prompt_tokens"), generation_data.get("tokens_prompt"))
    completion = token_count(usage.get("completion_tokens"), generation_data.get("tokens_completion"))
    total = token_count(usage.get("total_tokens"), generation_data.get("total_tokens"))
    if total is None and prompt is not None and completion is not None:
        total = prompt + completion
    accounting_source = "missing"
    if usage and generation_data:
        accounting_source = "chat_completion_usage_with_generation_backfill"
    elif usage:
        accounting_source = "chat_completion_usage"
    elif generation_data:
        accounting_source = "generation_endpoint"
    return {
        "usage_seen": bool(usage) or bool(generation_data),
        "accounting_source": accounting_source,
        "prompt_tokens": prompt,
        "completion_tokens": completion,
        "total_tokens": total,
        "native_prompt_tokens": token_count(
            native.get("prompt_tokens"), usage.get("native_prompt_tokens"), generation_data.get("native_tokens_prompt"),
        ),
        "native_completion_tokens": token_count(
            native.get("completion_tokens"), usage.get("native_completion_tokens"),
            generation_data.get("native_tokens_completion"),
        ),
        "native_total_tokens": token_count(
            native.get("total_tokens"), usage.get("native_total_tokens"), _generation_native_total(generation_data),
        ),
        "reasoning_tokens": token_count(
            completion_details.get("reasoning_tokens"), completion_details.get("reasoning"),
            usage.get("reasoning_tokens"), generation_data.get("native_tokens_reasoning"),
        ),
        "cached_tokens": token_count(
            prompt_details.get("cached_tokens"), prompt_details.get("cache_read_tokens"),
            usage.get("cached_tokens"), generation_data.get("native_tokens_cached"),
        ),
        "cache_read_tokens": token_count(prompt_details.get("cache_read_tokens"), usage.get("cache_read_tokens")),
        "cache_write_tokens": token_count(prompt_details.get("cache_write_tokens"), usage.get("cache_write_tokens")),
        "cost": float(billing["total_cost"]) if billing["total_cost"] is not None else None,
        "gateway_charge": float(billing["usage_cost"]) if billing["usage_cost"] is not None else None,
        "upstream_inference_cost": billing["upstream_cost"],
        "cost_status": "known" if billing["total_cost"] is not None else "unknown",
    }


def _finish_reason(raw: dict[str, Any]) -> str | None:
    choices = raw.get("choices") if isinstance(raw.get("choices"), list) else []
    if not choices:
        return None
    first = choices[0] if isinstance(choices[0], dict) else {}
    value = first.get("finish_reason")
    return value if isinstance(value, str) else None


def _generation_data(raw: dict[str, Any]) -> dict[str, Any]:
    metadata = raw.get("openrouter_generation")
    if not isinstance(metadata, dict) or metadata.get("status") != "ok":
        return {}
    data = _dict(metadata.get("data"))
    return data if matches_generation(data, generation_id_from_response(raw)) else {}


def _generation_native_total(generation_data: dict[str, Any]) -> int | None:
    prompt = token_count(generation_data.get("native_tokens_prompt"))
    completion = token_count(generation_data.get("native_tokens_completion"))
    return prompt + completion if prompt is not None and completion is not None else None


def _totals(rows: list[dict[str, Any]]) -> dict[str, Any]:
    return {field: cost_totals(rows)["cost"] if field == "cost" else _sum_optional(rows, field)
            for field in USAGE_FIELDS}


def _combined_status(rows: list[dict[str, Any]]) -> str:
    statuses = {row.get("accounting_status") for row in rows}
    if statuses == {"actual_openrouter_usage"}:
        return "actual_openrouter_usage"
    if "actual_openrouter_usage" in statuses:
        return "partial_openrouter_usage"
    return "missing_openrouter_usage"


def _sum_optional(rows: list[dict[str, Any]], field: str) -> int | None:
    total = None
    for row in rows:
        value = row.get(field)
        if type(value) is int:
            total = (total or 0) + value
    return total


def _dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _list(value: Any) -> list[Any]:
    return value if isinstance(value, list) else []
