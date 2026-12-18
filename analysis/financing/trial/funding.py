"""OpenRouter route, price and billing checks. Grades play no role in spending."""
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation, ROUND_CEILING
import json
import re

from monopoly_arena.financing import OUTPUT_CAP, parse_choice

# Earlier reconciled expenditure rounded up to the next cent. No approval carries over.
HISTORICAL_USD = Decimal("8.37")
# OpenRouter's standard BYOK rate after any account allowance. A local
# collector cannot establish how much allowance other workloads have used.
BYOK_FEE = Decimal("0.05")
UNIT = Decimal("1e-18")
MAX_AMOUNT = Decimal("100000000")
FIELDS = {"name", "model", "endpoint", "provider", "byok", "prompt", "completion", "reserve_usd"}
SLUG = r"[a-zA-Z0-9][a-zA-Z0-9_.-]*"


def require(ok, message):
    if not ok:
        raise ValueError(message)


def unique_object(pairs):
    parsed = dict(pairs)
    require(len(pairs) == len(parsed), "Duplicate JSON field")
    return parsed


def decode(raw):
    def reject(value):
        raise ValueError(f"Nonfinite number {value}")
    try:
        return json.loads(raw, object_pairs_hook=unique_object, parse_float=Decimal, parse_constant=reject)
    except InvalidOperation:
        raise ValueError("Unrepresentable JSON number") from None


def price_limit(text):
    """Provider prices go on the wire as JSON numbers. Never silently round a ceiling."""
    value = float(text)
    require(money(value) == money(text), "Price limit would be rounded in the request")
    return value


def money(value, *, hold=False):
    """Bound individual prices and receipts. Retain up to 18 decimal places."""
    if isinstance(value, str):
        require(re.fullmatch(r"(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?", value),
                "Invalid dollar amount")
    try:
        result = Decimal(str(value))
    except InvalidOperation:
        raise ValueError("Invalid dollar amount") from None
    require(result.is_finite() and result >= 0, "Invalid dollar amount")
    if result > MAX_AMOUNT:
        # A hold is a floor pending manual reconciliation, never an upper bound.
        require(hold, "Dollar amount outside the accounting range")
        return MAX_AMOUNT
    if result.as_tuple().exponent < -18:
        rounded = result.quantize(UNIT, rounding=ROUND_CEILING)
        require(hold or rounded == result, "Dollar amount exceeds supported precision")
        result = rounded.normalize()
    if not result and result.as_tuple().exponent > 0:
        return Decimal(0)
    return result


def check_routes(config):
    require(set(config) == {"primary", "routes"} and isinstance(config["routes"], list), "Invalid route list")
    names, models = set(), set()
    for r in config["routes"]:
        require(set(r) == FIELDS and re.fullmatch(SLUG, r["name"])
                and re.fullmatch(f"{SLUG}/{SLUG}", r["model"])
                and re.fullmatch(f"{SLUG}(/{SLUG}){{0,3}}", r["endpoint"])
                and isinstance(r["provider"], str) and r["provider"].strip()
                and type(r["byok"]) is bool, "Invalid pinned route")
        require(r["name"] not in names and r["model"] not in models, "Duplicate route or model")
        names.add(r["name"])
        models.add(r["model"])
        require(all(type(r[k]) in (int, float) and money(r[k]) > 0 for k in ("prompt", "completion"))
                and type(r["reserve_usd"]) in (str, int) and money(r["reserve_usd"]) > 0,
                "Supply numeric token prices and an exact string or integer for the dollar reserve")
    require(config["primary"] in names, "Select one primary route")


def check_endpoint(route, raw):
    """Enforce a floor on the operator reserve, independent of requested output."""
    listing = decode(raw)
    require(isinstance(listing, dict) and listing.get("error") is None, "Price lookup reported an error")
    data = listing["data"]
    require(data["id"] == route["model"], "Wrong model in endpoint listing")
    # A base provider slug also matches its regional and variant suffixes.
    prefix = route["endpoint"] + "/"
    matches = [e for e in data["endpoints"] if isinstance(e.get("tag"), str)
               and (e["tag"] + "/").startswith(prefix) and type(e.get("status")) is int and e["status"] == 0]
    eligible = 0
    for e in matches:
        prices = e["pricing"]
        if (money(prices["prompt"]) * 1_000_000 > money(route["prompt"])
                or money(prices["completion"]) * 1_000_000 > money(route["completion"])
                or "max_tokens" not in e["supported_parameters"]):
            continue
        require(e["provider_name"] == route["provider"] and e.get("model_id", data["id"]) == data["id"],
                "Ambiguous provider route")
        check_exposure(e, route)
        eligible += 1
    require(eligible, "No active route within price caps supports max_tokens")


def check_exposure(e, route):
    context, output = e["context_length"], e.get("max_completion_tokens")
    if output is None:
        output = context
    require(type(context) is int and type(output) is int and min(context, output) >= OUTPUT_CAP,
            "Invalid endpoint context or output limit")
    prices = e["pricing"]
    prompt, completion = money(prices["prompt"]), money(prices["completion"])
    cached = max(money(prices.get(k, 0)) for k in ("input_cache_read", "input_cache_write"))
    reasoning = money(prices.get("internal_reasoning", 0))
    minimum = context * max(prompt, cached) + output * max(completion, reasoning) + money(prices.get("request", 0))
    if route["byok"]:
        minimum += minimum * BYOK_FEE
    require(minimum <= money(route["reserve_usd"]), "Reserve below published full-request exposure")


@dataclass(frozen=True)
class Result:
    status: str
    action: str | None
    charge: Decimal | None
    held: Decimal
    generation: str | None = None


def unresolved(usage, reserve):
    """An unverified receipt can still show exposure beyond the original reserve."""
    if not isinstance(usage, dict):
        return reserve
    details = usage.get("cost_details")
    upstream = details.get("upstream_inference_cost") if isinstance(details, dict) else None
    amounts = [Decimal(0)]
    for raw in (usage.get("cost"), upstream):
        try:
            amounts.append(money(raw, hold=True))
        except ValueError:
            pass
    observed = max(amounts) if usage.get("is_byok") is False else sum(amounts)
    return max(observed, reserve)


def read_response(route, menu, status, raw, error, seen):
    """Parse once and release the decoded text after checking the received channel."""
    try:
        value = decode(raw)
    except (ValueError, RecursionError):
        value = None
    data = value if isinstance(value, dict) else {}
    result = interpret(route, menu, status, data, error, seen)
    if result.action is not None:
        choice, = data["choices"]
        require(choice["finish_reason"] == "stop" and choice["message"]["content"].strip() == result.action,
                "Response/selection mismatch")
    usage = data.get("usage")
    return result, usage if isinstance(usage, dict) else None


def interpret(route, menu, status, data, error, seen):
    """A rejection of model text does not erase a valid bill, including a zero."""
    reserve = money(route["reserve_usd"])
    if status is None:
        return Result("missing_receipt", None, None, reserve)
    action, outcome = (None, "transport") if error or status != 200 else parse_choice(data, menu)
    usage = None
    try:
        usage = data["usage"]
        credit = money(usage["cost"])
        byok = usage["is_byok"]
        require(type(byok) is bool, "Payer unavailable")
        upstream = money(usage["cost_details"]["upstream_inference_cost"]) if byok else Decimal(0)
        charge = credit + upstream
        generation = data["id"]
        require(isinstance(generation, str) and generation.strip(), "Missing generation")
    except (ValueError, KeyError, TypeError, RecursionError):
        return Result("transport" if outcome == "transport" else "unverified", None, None,
                      unresolved(usage, reserve))
    if generation in seen:
        return Result("duplicate_generation", None, None, max(reserve, charge))
    seen.add(generation)
    if outcome == "transport":
        return Result("transport", None, None, max(reserve, charge), generation)
    if (data.get("provider") != route["provider"] or data.get("model") != route["model"]
            or byok != route["byok"]):
        return Result("route_mismatch", None, None, max(reserve, charge), generation)
    if byok and credit:
        # Do not assume a second charge is a fee or admit it under the
        # frozen zero-credit rule. This is distinct from a change of payer.
        return Result("byok_credit_charge", None, None, max(reserve, charge), generation)
    if charge > reserve:
        return Result("over_reserve", None, charge, Decimal(0), generation)
    return Result(outcome, action, charge, Decimal(0), generation)
