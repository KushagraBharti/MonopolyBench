"""Provider accounting from sealed attempt bytes. Unknown observations remain explicit."""
from collections import Counter
from decimal import Decimal

from monopoly_arena.financing import OUTPUT_CAP

from .funding import decode, require

FIELDS = ("prompt_tokens", "completion_tokens", "total_tokens", "reasoning_tokens", "cached_tokens")


def tokens(data, field):
    v = data.get(field) if isinstance(data, dict) else None
    return v if type(v) is int and 0 <= v < 2**63 else None


def step_record(row, body, raw, result):
    try:
        payload = decode(raw)
    except (ValueError, RecursionError):
        payload = None
    usage = payload.get("usage") if isinstance(payload, dict) else None
    if not isinstance(usage, dict):
        usage = {}
    data = {
        "seq": row["seq"], "route": row["route"], "slot": row["slot"], "step": row["step"],
        "decision_id": row["decision"], "attempt": 0, "request_sha256": row["prompt"],
        "response_sha256": row["receipt_sha"], "status": result.status, "http_status": row["code"],
        "request_bytes": len(body), "response_bytes": len(raw) if row["code"] else None,
        "request_bytes_with_http_response": len(body) if row["code"] else None,
        "elapsed_ns": row["elapsed_ns"], "action": result.action, "transport_error": row["error"],
        "charge_usd": str(result.charge) if result.charge is not None else None,
        "held_usd": str(result.held),
        "prompt_tokens": tokens(usage, "prompt_tokens"), "completion_tokens": tokens(usage, "completion_tokens"),
        "total_tokens": tokens(usage, "total_tokens"),
        "reasoning_tokens": tokens(usage.get("completion_tokens_details"), "reasoning_tokens"),
        "cached_tokens": tokens(usage.get("prompt_tokens_details"), "cached_tokens"),
    }
    # Check the selected action against the received channel, not a saved label.
    if result.action is not None:
        choice, = payload["choices"]
        require(choice["finish_reason"] == "stop" and choice["message"]["content"].strip() == result.action,
                "Response/selection mismatch")
        shown = decode(decode(body)["messages"][1]["content"])
        require(result.action in shown["legal_actions"], "Response absent from wire menu")
    return data


def distribution(values):
    observed = sorted(v for v in values if v is not None)
    n = len(observed)
    total = sum(observed)
    median = observed[n // 2] if n else None
    if n and n % 2 == 0:
        median = (observed[n // 2 - 1] + observed[n // 2]) / 2
    return {"known": n, "missing": len(values) - n, "observed_sum": total,
            "total": total if n == len(values) else None,
            "median": median,
            "p95": observed[(95 * n - 1) // 100] if n else None,
            "maximum": observed[-1] if n else None}


def summarize(steps):
    costs = [Decimal(r["charge_usd"]) for r in steps if r["charge_usd"] is not None]
    verified = str(sum(costs, Decimal(0)))
    return {
        "attempts": len(steps), "retries": 0, "receipts": sum(r["http_status"] is not None for r in steps),
        "http_responses": sum(bool(r["http_status"]) for r in steps),
        "status": dict(Counter(r["status"] for r in steps)), "verified_usd": verified,
        "total_usd": verified if len(costs) == len(steps) else None, "unverified": len(steps) - len(costs),
        "held_usd": str(sum((Decimal(r["held_usd"]) for r in steps), Decimal(0))),
        "above_requested_output": sum(r["completion_tokens"] is not None and r["completion_tokens"] > OUTPUT_CAP
                                      for r in steps),
        "measurements": {field: distribution([r[field] for r in steps])
                         for field in (*FIELDS, "elapsed_ns", "request_bytes", "request_bytes_with_http_response",
                                       "response_bytes")},
    }


def storage(db):
    catalog = db.execute("SELECT code, bytes, eligible, elapsed_ns FROM checks ORDER BY id").fetchall()
    incoming = distribution([r["bytes"] if r["code"] else None for r in catalog])
    n, blobs = db.execute("SELECT count(*), coalesce(sum(length(body)), 0) FROM prompts").fetchone()
    return {"unique_requests": n, "compressed_prompt_bytes": blobs,
            "compressed_receipt_bytes": db.execute("SELECT coalesce(sum(length(body)), 0) FROM receipts").fetchone()[0],
            "price_checks": len(catalog), "eligible_price_checks": sum(r["eligible"] for r in catalog),
            "price_statuses": dict(Counter(str(r["code"]) if r["code"] else
                                           "transport" if r["code"] == 0 else "missing" for r in catalog)),
            "price_request_body_bytes": 0, "price_response_body_bytes": incoming["total"],
            "price_response_bytes": incoming, "price_elapsed_ns": distribution([r["elapsed_ns"] for r in catalog])}
