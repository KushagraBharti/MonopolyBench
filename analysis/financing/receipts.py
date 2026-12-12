"""Audit existing financing receipts and reported counts. No engine or provider calls."""
import argparse
from collections import Counter
from decimal import Decimal, ROUND_CEILING
from hashlib import sha256
import json
from pathlib import Path
from statistics import median

from monopoly_arena.financing import OUTPUT_CAP, request_bytes

from .trial.funding import HISTORICAL_USD, decode, money, require

HERE = Path(__file__).resolve().parent
RECORD = HERE.parents[1] / "docs/review/receipt_totals.json"


class Archive:
    def __init__(self, root):
        self.root = root
        self.sources = {}
        self.ids = set()

    def read(self, path):
        raw = path.read_bytes()
        key = path.relative_to(self.root).as_posix()
        require(key not in self.sources, "Duplicate source read")
        self.sources[key] = sha256(raw).hexdigest()
        return decode(raw)

    def add(self, generation):
        require(isinstance(generation, str) and generation.strip() and generation not in self.ids,
                "Absent or repeated generation")
        self.ids.add(generation)

    def receipt(self, path, marker=None):
        row = self.read(path)
        if marker is not None:
            require((row["case"], row["attempt"]) == (marker["case"], marker["attempt"])
                    and len(marker["request_sha256"]) == 64, "Mismatched earlier attempt")
        require(row["status"] == 200 and not row["transport_error"] and not row["stop_routing"],
                "Unsettled HTTP attempt")
        raw = row["body_utf8"].encode()
        reply = decode(raw)
        self.add(reply["id"])
        usage = reply["usage"]
        byok = usage["is_byok"]
        credits = money(usage["cost"])
        require(type(byok) is bool and (not byok or not credits), "Ambiguous credit charge")
        charge = money(usage["cost_details"]["upstream_inference_cost"]) if byok else credits
        return reply, charge, len(raw), row["elapsed_ms"]

    def fingerprint(self):
        return sha256(json.dumps(self.sources, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def earlier(archive):
    results = {}
    probes = sorted(archive.root.glob("pilot/routing/*.json"))
    usd = Decimal(0)
    for path in probes:
        x = archive.read(path)
        archive.add(x["generation_id"])
        require(x["verified"] and x["completion_byok"] is x["generation_byok"] is x["expected_byok"]
                and money(x["total_cost"]) == money(x["completion_cost"]), "Disputed probe")
        usd += money(x["upstream_cost"] if x["generation_byok"] else x["total_cost"])
    results["routing"] = {"calls": len(probes), "usd": str(usd)}
    for study in ("pilot", "priority_check"):
        root = archive.root / study / "acquisition"
        files = sorted((root / "receipts").glob("*.json"))
        require({p.name for p in files} == {p.name for p in (root / "attempts").glob("*.json")},
                "Earlier attempt without receipt")
        usd = sum(archive.receipt(p, archive.read(root / "attempts" / p.name))[1] for p in files)
        results[study] = {"calls": len(files), "usd": str(usd)}
    return results


def positions(data, routes, schedule, offset):
    result = {}
    for row in data["episodes"]:
        i = row["position"] - offset
        key = row["route"], i
        require(row["route"] in routes and 0 <= i < len(schedule) and key not in result
                and all(row[k] == v for k, v in schedule[i].items()), "Schedule join failed")
        result[key] = row
    require(len(result) == len(routes) * len(schedule), "Missing scheduled slot")
    return result


def route_totals(archive, root, name, schedule, episodes, strict, route):
    counts = Counter()
    charges = [Decimal(0), Decimal(0)]
    durations, outputs, requests = [], [], {}
    after_stop = Decimal(0)
    distinct = set()
    records = root / "completed_acquisition" / name
    attempts = set()
    for i, cell in enumerate(schedule):
        event = episodes[name, i]
        original = strict[name, i]
        history = []
        stop = None
        distinct.add(event["case"])
        counts["passing"] += event["pass" if "pass" in event else "joint"]
        counts["strict_passing"] += original["pass" if "pass" in original else "joint"]
        for step, action in enumerate(event["records"]):
            key = f"{i:02}-{step:02}"
            attempts.add(key)
            marker = archive.read(records / f"{key}.attempt.json")
            reply, charge, received, elapsed = archive.receipt(records / f"{key}.receipt.json")
            for suffix in (".attempt.json", ".receipt.json"):
                old = root / "acquisition" / name / (key + suffix)
                if old.exists():
                    archive.read(old)
                    new = records / old.name
                    require(archive.sources[old.relative_to(archive.root).as_posix()] ==
                            archive.sources[new.relative_to(archive.root).as_posix()], "Initial record edited")
                    counts["retained"] += int(suffix == ".receipt.json")
            raw = marker["request_utf8"].encode()
            view = decode(decode(raw)["messages"][1]["content"])
            digest = sha256(raw).hexdigest()
            require(marker["route"] == name and all(marker[k] == v for k, v in cell.items())
                    and view["keep_unmortgaged"] == cell["target"] and view["your_actions_since_prior_pledge"] == history
                    and marker["menu"] == view["legal_actions"] and digest == marker["request_sha256"]
                    and raw == request_bytes(route, view), "Wire settings or action prefix changed")
            require(reply["model"] == route["model"] and reply["provider"] == route["provider"]
                    and charge == money(action["charge_usd"]), "Route or billed amount changed")
            choice, = reply["choices"]
            selected = choice["message"]["content"].strip()
            require(choice["finish_reason"] == "stop" and action["status"] == "ok"
                    and selected == action["action"] and selected in marker["menu"], "Recorded action mismatch")
            history.append(selected)
            usage = reply["usage"]
            byok = usage["is_byok"]
            charges[int(byok)] += charge
            if byok != route["byok"] and stop is None:
                stop = step
            counts["after_strict_stop"] += stop is not None and step > stop
            if stop is not None and step > stop:
                after_stop += charge
            counts["above_reserve"] += charge > money(marker["reserve_usd"])
            counts["byok"] += byok
            counts["request_bytes"] += len(raw)
            requests[digest] = len(raw)
            counts["response_bytes"] += received
            for k in ("prompt_tokens", "completion_tokens", "total_tokens"):
                require(type(usage[k]) is int and usage[k] >= 0, "Missing core token count")
                counts[k] += usage[k]
            counts["reasoning_tokens"] += usage["completion_tokens_details"]["reasoning_tokens"]
            counts["cached_tokens"] += usage["prompt_tokens_details"]["cached_tokens"]
            outputs.append(usage["completion_tokens"])
            durations.append(elapsed)
        require(history and history == event["history"], "Incomplete recorded episode")
        keep = len(history) if stop is None else stop
        require(original["history"] == history[:keep] and len(original["records"]) == keep + int(stop is not None)
                and (original["stop"] == "route_or_transport") == (stop is not None), "Strict history mismatch")
        counts["payer_stops"] += stop is not None
    for folder, expected in ((records, len(attempts)), (root / "acquisition" / name, counts["retained"])):
        markers, replies = ({p.name.split(".")[0] for p in folder.glob("*." + t + ".json")}
                            for t in ("attempt", "receipt"))
        require(markers == replies and markers <= attempts and len(markers) == expected, "Unaccounted attempt")
    return {**counts, "slots": len(schedule), "portfolios": len(distinct), "calls": len(outputs),
            "unique_requests": len(requests), "unique_request_bytes": sum(requests.values()),
            "completion_median": median(outputs), "completion_max": max(outputs),
            "above_output_cap": sum(t > OUTPUT_CAP for t in outputs),
            "elapsed_ms": sum(durations), "median_ms": median(durations), "above_180s": sum(t > 180000 for t in durations),
            "credits_usd": str(charges[0]), "upstream_byok_usd": str(charges[1]), "after_strict_stop_usd": str(after_stop)}


def totals(rows):
    return sum((Decimal(row["credits_usd"]) + Decimal(row["upstream_byok_usd"])
                for row in rows.values()), Decimal(0))


def study(archive, sub):
    root = archive.root / sub
    manifest = archive.read(root / "manifest.json")
    routes = json.loads((HERE / "trial/routes.example.json").read_bytes())["routes"]
    require(manifest["output_cap"] == OUTPUT_CAP and manifest["routes"] == {
        r["name"]: [r[k] for k in ("model", "endpoint", "provider", "byok", "prompt", "completion")] for r in routes
    }, "Template differs from historical settings")
    original = sub == "plan_study"
    validation = root / ("validation" if original else "validation/final")
    schedule = manifest["schedule"]

    def load(name):
        data = archive.read(validation / name)
        return positions(data, manifest["routes"], schedule, int(original))

    episodes = load("independent_results.json")
    strict = episodes if original else load("strict_independent_results.json")
    return {r["name"]: route_totals(archive, root, r["name"], schedule, episodes, strict, r) for r in routes}


def audit(root):
    archive = Archive(root)
    initial = earlier(archive)
    first = study(archive, "plan_study")
    second = study(archive, "replication")
    account = archive.read(root / "replication/charge_reconciliation/final_account.json")
    usd = sum(Decimal(r["usd"]) for r in initial.values()) + totals(first) + totals(second)
    require(len(archive.ids) == account["distinct_generation_ids_in_author_check"]
            and account["has_unresolved"] is False and usd == money(account["combined_verified_usd"]),
            "Archived account disagrees")
    return {"source_files": len(archive.sources), "source_sha256": archive.fingerprint(),
            "distinct_generations": len(archive.ids), "combined_usd": str(usd),
            "earlier": initial, "original": first, "replication": second}


def check(record):
    groups = (record["original"], record["replication"])
    for group, slots, retained in zip(groups, (16, 64), (149, 271), strict=True):
        require(group.keys() == {"sol", "opus", "gemini", "grok"}, "Missing study route")
        require(sum(row["retained"] for row in group.values()) == retained, "Incorrect prefix inventory")
        for r in group.values():
            require(r["slots"] == slots and r["portfolios"] == 8 and slots <= r["calls"]
                    and 0 <= r["strict_passing"] <= r["passing"] <= slots
                    and r["passing"] - r["strict_passing"] <= r["payer_stops"]
                    and r["prompt_tokens"] + r["completion_tokens"] == r["total_tokens"]
                    and r["unique_requests"] <= r["calls"] and r["unique_request_bytes"] <= r["request_bytes"],
                    "Inconsistent receipt totals")
    rows = [r for group in groups for r in group.values()]
    n = sum(r["calls"] for r in [*record["earlier"].values(), *rows])
    usd = sum(Decimal(r["usd"]) for r in record["earlier"].values()) + sum(totals(g) for g in groups)
    require(n == record["distinct_generations"] == 1117 and usd == money(record["combined_usd"])
            and usd.quantize(Decimal("0.01"), rounding=ROUND_CEILING) == HISTORICAL_USD, "Opening balance mismatch")
    return n, usd


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--archive", type=Path, help="Private historical directory. Compare the underlying records too.")
    args = cli.parse_args()
    record = json.loads(RECORD.read_bytes())
    n, usd = check(record)
    if args.archive:
        require(audit(args.archive) == record, "Underlying evidence differs from the published aggregate")
    print(f"{n} historical generations, USD {usd} total, USD {HISTORICAL_USD} minimum carry-in")
    print("Private receipts checked" if args.archive else "Public arithmetic only")
