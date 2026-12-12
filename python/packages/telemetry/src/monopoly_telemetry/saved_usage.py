"""Keep decision attempts, transport records and recorded charges distinct."""
from __future__ import annotations

from collections import defaultdict
from math import fsum
from pathlib import Path
import statistics

from .execution_cost import reported_amount, token_count
from .research_logs import ResearchLogs, Row, read_rows
from .usage import cost_totals

Tables = dict[str, list[Row]]
TOKENS = ("input_tokens", "output_tokens", "total_tokens", "reasoning_tokens", "cached_tokens")


def _usage(run: Path, logs: ResearchLogs, hashes: dict[str, str]) -> list[Row]:
    """Require each resolved attempt once. Extra physical calls stay in spend, never in move counts."""
    expected = {(key, n): a for key, d in logs.decisions.items() for n, a in enumerate(d["attempts"])}
    calls: list[Row] = []
    seen: set[str] = set()
    if not (run / "usage_attempts.jsonl").is_file():
        if expected:
            raise ValueError("Missing attempt ledger")
        return []
    for i, u in enumerate(read_rows(run, "usage_attempts.jsonl", hashes)):
        call_id = u.get("call_id")
        key, n = u["decision_id"], u["attempt_index"]
        d = logs.decisions.get(key)
        if (u["run_id"] != logs.run_id or type(n) is not int or n < 0
                or (call_id is not None and (not isinstance(call_id, str) or not call_id or call_id in seen))):
            raise ValueError(f"Invalid or repeated usage call on line {i + 1}")
        if call_id is not None:
            seen.add(call_id)
        # An interrupted call may share an attempt index with its eventual replacement.
        linked = u.get("applied", True)
        if type(linked) is not bool:
            raise ValueError(f"{key}: ambiguous usage linkage")
        if d and any(u.get(k) != d.get(k) for k in ("player_id", "turn_index", "decision_type")
                     if linked or u.get(k) is not None):
            raise ValueError(f"{key}: attempt {n} does not match the decision")
        matched = expected.pop((key, n), None) if linked else None
        if linked:
            if matched is None or matched.get("call_id") != call_id:
                raise ValueError(f"{key}: attempt {n} does not match the decision")
            for source, field in (("requested_model", "requested_model_id"), ("response_condition", "response_condition")):
                if matched.get(source) and u.get(field) and matched[source] != u[field]:
                    raise ValueError(f"{key}: attempt {n} has conflicting {field}")
        elif not call_id:
            raise ValueError("Unlinked physical call needs a unique call_id")
        participant = (d or {}).get("openrouter_model_id") or u.get("participant_model_id") or u.get("openrouter_model_id")
        if u.get("participant_model_id") and participant != u["participant_model_id"]:
            raise ValueError(f"{key}: participant and decision differ")
        cost = reported_amount(u.get("cost"))
        if u.get("cost_status", "known") != "known":
            cost = None
        row = {k: v for k, v in u.items() if k != "raw_usage"}
        # A new physical call can reuse an interrupted stage. Its outcome must
        # never be copied onto the earlier unlinked charge.
        attempt = matched or {}
        row.update(resolver_outcome=attempt.get("outcome"), resolver_reason=attempt.get("reason"),
                   response_model_id=attempt.get("response_model"), delivery_issue=attempt.get("delivery_issue"))
        # Preserve the saved accounting convention. Separately count gateway
        # credits plus upstream charges only for explicit customer-key calls.
        raw = u.get("raw_usage")
        byok = raw.get("is_byok") if isinstance(raw, dict) else None
        gateway = reported_amount(u.get("gateway_charge"))
        upstream = reported_amount(u.get("upstream_inference_cost"))
        row["reported_is_byok"] = byok if type(byok) is bool else None
        row["credit_plus_byok"] = None
        if cost is not None and gateway is not None:
            if byok is False:
                row["credit_plus_byok"] = gateway
            elif byok is True and upstream is not None:
                row["credit_plus_byok"] = reported_amount(gateway + upstream)
        row.update(call_index=i, participant_model_id=participant, linked_attempt=linked, cost=cost,
                   latency_ms=token_count(u.get("latency_ms")))
        aliases = {"input_tokens": "prompt_tokens", "output_tokens": "completion_tokens", "cached_tokens": "cache_read_tokens"}
        for k in TOKENS:
            row[k] = token_count(u.get(k), u.get(aliases[k]) if k in aliases else None)
        calls.append(row)
    if expected:
        raise ValueError(f"Missing usage for {len(expected)} resolved attempts")
    return calls


def _costs(calls: list[Row]) -> Row:
    result = cost_totals(calls)
    result["missing_cost_calls"] = result.pop("missing_cost_attempt_count")
    explicit = cost_totals(calls, field="credit_plus_byok")
    return {**result, "credit_plus_byok": explicit["cost"],
            "known_credit_plus_byok_subtotal": explicit["known_cost_subtotal"],
            "missing_credit_plus_byok_calls": explicit["missing_cost_attempt_count"]}


def _totals(calls: list[Row]) -> Row:
    result = _costs(calls)
    result["calls"] = len(calls)
    for key in (*TOKENS, "latency_ms"):
        values = [c[key] for c in calls if c[key] is not None]
        result[f"missing_{key}_calls"] = len(calls) - len(values)
        result[f"known_{key}_subtotal"] = sum(values)
        result[key] = sum(values) if len(values) == len(calls) else None
    return result


def _by_seat(player: str, calls: list[Row], decisions: list[Row], config: Row) -> Row:
    models = {c["participant_model_id"] for c in calls if c.get("participant_model_id")}
    if config.get("openrouter_model_id"):
        models.add(config["openrouter_model_id"])
    if len(models) > 1:
        raise ValueError(f"{player}: multiple participant models for one seat")
    rescue = [c for c in calls if c.get("fallback_model_used") is True]
    costs = cost_totals(rescue)
    latency = [c["latency_ms"] for c in calls if c["latency_ms"] is not None]
    row = {
        "player_id": player, "openrouter_model_id": next(iter(models), None),
        "model_display_name": config.get("model_display_name"), **_totals(calls),
        "retry_attempts": sum(c["linked_attempt"] and c["attempt_index"] > 0 for c in calls),
        "unlinked_calls": sum(not c["linked_attempt"] for c in calls),
        "fallback_rows": sum(bool(d.get("fallback_used")) for d in decisions),
        "fallback_model_calls": len(rescue),
        "fallback_models": ";".join(sorted({c["requested_model_id"] for c in rescue if c.get("requested_model_id")})),
        "fallback_model_cost": costs["cost"], "fallback_model_known_cost_subtotal": costs["known_cost_subtotal"],
        "median_latency_ms": statistics.median(latency) if latency else None,
        "avg_latency_ms": round(statistics.mean(latency), 2) if latency else None,
        "p95_latency_ms": statistics.quantiles(latency, n=100, method="inclusive")[94] if len(latency) > 1
                          else next(iter(latency), None),
        "max_latency_ms": max(latency, default=None),
    }
    for name in ("output_tokens", "reasoning_tokens"):
        row["max_" + name] = max((c[name] for c in calls if c[name] is not None), default=None)
    return row


def _cloud_calls(execution: Row, usage: list[Row], decisions: dict[str, Row]) -> tuple[Row, list[Row]]:
    """A provider retry may never appear in the resolver's attempt list."""
    rows = execution.get("call_details")
    if (execution.get("version") != "execution_cost_v1" or not isinstance(rows, list)
            or type(execution.get("calls")) is not int or execution["calls"] != len(rows)):
        raise ValueError("Incomplete cloud execution ledger")
    remaining = {u.get("call_id"): u for u in usage}
    if None in remaining:
        raise ValueError("Cloud usage requires physical call IDs")
    seen: set[str] = set()
    extra: list[Row] = []
    known = []
    unknown = 0
    for c in rows:
        key, call_id = c["decision_id"], c["call_id"]
        stage, transport = c["resolver_stage"], c["transport_attempt"]
        if (not isinstance(call_id, str) or not call_id or call_id in seen or key not in decisions
                or type(stage) is not int or not 0 <= stage < len(decisions[key]["attempts"])
                or type(transport) is not int or transport < 0):
            raise ValueError(f"{key}: invalid or repeated cloud call")
        seen.add(call_id)
        amount = reported_amount(c.get("total_cost"))
        status = c.get("cost_status")
        if status == "known" and amount is not None:
            known.append(amount)
        elif status == "unknown":
            unknown += 1
        elif status != "missing":
            raise ValueError(f"{key}: invalid cloud cost evidence")
        u = remaining.pop(call_id, None)
        if u is None:
            extra.append({k: c.get(k) for k in (
                "call_id", "decision_id", "resolver_stage", "transport_attempt", "state",
                "error_type", "http_status", "generation_id", "total_cost", "cost_status")})
        elif (u["decision_id"] != key or u["attempt_index"] != stage
              or (u.get("generation_id") and c.get("generation_id") and u["generation_id"] != c["generation_id"])):
            raise ValueError(f"{key}: usage belongs to another cloud call")
        else:
            u["transport_attempt"] = transport
    if remaining:
        raise ValueError("Cloud execution ledger is missing usage calls")
    subtotal = round(fsum(known), 10)
    return {
        "cloud_call_records": len(rows), "cloud_calls_outside_usage": len(extra),
        "cloud_missing_cost_calls": len(rows) - len(known) - unknown, "cloud_unknown_cost_calls": unknown,
        "cloud_known_cost_subtotal": subtotal, "cloud_cost": subtotal if len(known) == len(rows) else None,
    }, extra


def usage_tables(run: Path, logs: ResearchLogs, hashes: dict[str, str], roster: dict[str, Row],
                 execution: Row | None) -> tuple[Row, Tables]:
    calls = _usage(run, logs, hashes)
    summary = {"usage_rows": len(calls), **_costs(calls)}
    tables: Tables = {}
    if execution is not None:
        counts, tables["cloud_calls_outside_usage"] = _cloud_calls(execution, calls, logs.decisions)
        summary.update(counts)
    seats: dict[str, list[Row]] = defaultdict(list)
    turns: dict[int | None, list[Row]] = defaultdict(list)
    pairs: dict[tuple[int | None, str], list[Row]] = defaultdict(list)
    for c in calls:
        pid, turn = c.get("player_id"), c.get("turn_index")
        if pid not in roster and (pid is not None or c["linked_attempt"]):
            raise ValueError(f"Unknown participant on usage line {c['call_index'] + 1}")
        seat = pid or "unattributed"
        seats[seat].append(c)
        turns[turn].append(c)
        pairs[turn, seat].append(c)
    tables.update({
        "per_call_usage": calls,
        "model_usage": [_by_seat(p, seats[p], [d for d in logs.decisions.values() if d["player_id"] == p], roster.get(p, {}))
                        for p in sorted(set(roster) | set(seats))],
        "per_turn_usage_total": [{"turn_index": t, **_totals(turns[t])}
                                 for t in sorted(turns, key=lambda x: -1 if x is None else x)],
        "per_turn_usage_by_player": [{"turn_index": t, "player_id": p, **_totals(group)}
                                     for (t, p), group in pairs.items()],
    })
    for name, field in (("costliest", "cost"), ("slowest", "latency_ms"),
                        ("output_token", "output_tokens"), ("reasoning_token", "reasoning_tokens")):
        known = [c for c in calls if c[field] is not None]
        tables[f"top_{name}_calls"] = sorted(known, key=lambda c: -c[field])[:30]
    return summary, tables
