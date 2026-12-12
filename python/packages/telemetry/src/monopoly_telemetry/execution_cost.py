from __future__ import annotations

from collections.abc import Iterable
import math
from pathlib import Path
import sqlite3
from typing import Any

from .run_files import read_json_object


def _object(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def first_number(*values: Any) -> int | float | None:
    """Use the first finite provider number, retaining zero and rejecting booleans."""
    for value in values:
        if type(value) is int or (type(value) is float and math.isfinite(value)):
            return value
    return None


def reported_amount(*values: Any) -> float | None:
    """The first usable USD charge. Zero is meaningful, invalid amounts are missing."""
    for value in values:
        if type(value) not in (float, int) or value < 0:
            continue
        try:
            if math.isfinite(value):
                return float(value)
        except OverflowError:
            continue
    return None


def generation_id_from_response(response: dict[str, Any]) -> str | None:
    """Use one generation identity for metadata lookups, the ledger and usage exports."""
    metadata = response.get("openrouter_metadata")
    for value in (response.get("id"), response.get("generation_id"),
                  metadata.get("generation_id") if isinstance(metadata, dict) else None):
        if isinstance(value, str) and value.strip():
            return value
    return None


def matches_generation(data: dict[str, Any], expected: str | None) -> bool:
    """Older observations omit the ID. Every ID they do supply must match the request."""
    return all(
        isinstance(data[key], str) and data[key] == expected
        for key in ("id", "generation_id") if key in data
    )


def call_cost(
    usage: dict[str, Any] | None,
    *,
    unknown: bool = False,
    raw: dict[str, Any] | None = None,
    generation: dict[str, Any] | None = None,
) -> dict[str, Any]:
    usage, raw, generation = _object(usage), _object(raw), _object(generation)
    charge = reported_amount(usage.get("cost"), raw.get("cost"), raw.get("total_cost"),
                             generation.get("total_cost"), generation.get("usage"))
    details = usage.get("cost_details")
    upstream = reported_amount(
        details.get("upstream_inference_cost") if isinstance(details, dict) else None,
        generation.get("upstream_inference_cost"),
    )
    byok = next((source["is_byok"] for source in (usage, raw, generation)
                 if isinstance(source.get("is_byok"), bool)), None)
    if charge is not None and upstream is not None and adds_upstream(charge, upstream, byok):
        total = reported_amount(charge + upstream)
    elif charge is not None and byok is not True:
        total = charge
    else:
        total = None  # A BYOK gateway fee does not reveal the provider's bill.
    return {"is_byok": byok, "usage_cost": charge, "upstream_cost": upstream, "total_cost": total,
            "cost_status": "unknown" if unknown else "known" if total is not None else "missing"}


def adds_upstream(charge: float | None, upstream: float | None, byok: bool | None) -> bool:
    """Usage accounting v2 rule: upstream cost is already inside credit charges and is
    additive only with explicit BYOK evidence or a zero gateway charge."""
    return charge is not None and upstream is not None and (byok is True or charge == 0)


def execution_cost(calls: Iterable[dict[str, Any] | sqlite3.Row]) -> dict[str, Any]:
    """Use the same valid amounts and summation order as capped execution."""
    totals, gateway, provider = [], [], []
    count = missing = unknown = 0
    for call in calls:
        get = call.__getitem__ if isinstance(call, sqlite3.Row) else call.get
        count += 1
        total = reported_amount(get("total_cost"))
        charge = reported_amount(get("usage_cost"))
        upstream = reported_amount(get("upstream_cost"))
        if total is not None:
            totals.append(total)
        if charge is not None:
            gateway.append(charge)
        if upstream is not None and adds_upstream(charge, upstream, bool(get("is_byok"))):
            provider.append(upstream)
        status = get("cost_status")
        if status == "unknown":
            unknown += 1
        elif status != "known" or total is None:
            missing += 1
    return {"version": "execution_cost_v1", "calls": count, "known_total": sum(totals),
            "openrouter_charge": sum(gateway), "provider_charge": sum(provider),
            "missing_calls": missing, "unknown_calls": unknown}


def _catalog(directory: Path) -> dict[str, dict[str, Any]]:
    pricing = read_json_object(directory / "pricing_start.json")
    models = _object(pricing.get("response_json")).get("data")
    if not isinstance(models, list):
        return {}
    return {entry["id"]: entry["pricing"] for entry in models
            if isinstance(entry, dict) and isinstance(entry.get("id"), str)
            and isinstance(entry.get("pricing"), dict)}


def execution_cost_report(directory: Path, calls: list[dict[str, Any]]) -> dict[str, Any]:
    """Estimate only unsettled charges. The ledger already owns the actual bill."""
    prices = None
    rows = []
    for call in calls:
        row = {**call, "estimated_cost": None, "estimated_input_tokens": None, "estimate_source": None}
        rows.append(row)
        if call.get("cost_status") == "known" and reported_amount(call.get("total_cost")) is not None:
            continue
        if prices is None:
            prices = _catalog(directory)
        if not prices:
            continue
        intent = read_json_object(directory / "calls" / f"{call['call_id']}.intent.json")
        model = _object(intent.get("payload")).get("model")
        price = prices.get(model, {}) if isinstance(model, str) else {}
        prompt_price = _price(price.get("prompt"))
        if prompt_price is None:
            continue

        response = read_json_object(directory / "calls" / f"{call['call_id']}.response.json")
        usage = _object(_object(response.get("response_json")).get("usage"))
        inputs = token_count(usage.get("prompt_tokens"))
        source = "reported_tokens_start_catalog"
        if inputs is None:
            raw = intent.get("payload_raw")
            if not isinstance(raw, str) or not raw:
                continue
            inputs = (len(raw) + 3) // 4
            source = "characters_div_four_input_only_start_catalog"
        output = token_count(usage.get("completion_tokens")) or 0
        try:
            estimate = reported_amount(inputs * prompt_price + output * (_price(price.get("completion")) or 0.0))
        except OverflowError:
            continue
        if estimate is not None:
            row.update(estimated_cost=estimate, estimated_input_tokens=inputs, estimate_source=source)
    return {**execution_cost(calls), "call_details": rows,
            "estimated_unaccounted_cost": sum(row["estimated_cost"] for row in rows if row["estimated_cost"] is not None)}


def token_count(*values: Any) -> int | None:
    for value in values:
        number = first_number(value)
        if number is not None and number >= 0 and (isinstance(number, int) or number.is_integer()):
            return int(number)
    return None


def _price(value: Any) -> float | None:
    """Catalog prices are numeric strings; anything unparseable is unavailable."""
    if isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return number if math.isfinite(number) and number >= 0 else None
