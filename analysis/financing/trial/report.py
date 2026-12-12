"""Offline analysis and exact per-episode evidence from a sealed financing ledger."""
import argparse
from collections import defaultdict
from contextlib import contextmanager
from decimal import Decimal
import gzip
import json
from pathlib import Path
from random import Random
from tempfile import TemporaryDirectory
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

from ..portfolios import BOARD
from . import collect, design as sampling, ledger, review, usage
from .funding import require
from .grading import adjudicate
from .oracle import witnesses
from .prepare import encode, private_root, publish
from .references import REFERENCES, controls
from .statistics import aggregate


@contextmanager
def lines(path):
    with path.open("xb") as raw, gzip.GzipFile(filename="", mode="wb", fileobj=raw, mtime=0, compresslevel=4) as f:
        yield lambda row: f.write(encode(row) + b"\n")


def measurements(folder, db, design, plan, keys, stage):
    episodes = defaultdict(list)
    calls = defaultdict(list)

    def observe(slot, cell, route, position, records, stop, replay):
        name = route["name"]
        for record in records:
            step = usage.step_record(*record)
            write_step(step)
            calls[name].append(step)
        status = records[-1][-1].status if records else "unstarted"
        if status == "ok" and not position.state["terminal"]:
            require(stop in ("paused", "budget"), "Incomplete trajectory without stop")
            status = stop
        row = adjudicate(position, keys[cell["case"]], status)
        item = {**cell, "slot": slot, "route": name, "attempts": len(records),
                "replay_sha256": replay.hex() if replay else None, **row}
        write_episode(item)
        episodes[name].append(item)

    with lines(stage / "attempts.jsonl.gz") as write_step, lines(stage / "episodes.jsonl.gz") as write_episode:
        account, _ = collect.walk(db, design, plan, observe=observe)

    routes = {}
    queue = {}
    for route in plan["config"]["routes"]:
        name = route["name"]
        intervals = (folder.name == "confirm" and name == plan["config"]["primary"]
                     and ledger.is_closed(db) == "complete")
        routes[name] = aggregate(episodes[name], design["cases"], intervals=intervals)
        routes[name]["usage"] = usage.summarize(calls[name])
        rows = episodes[name]
        failures = [r["slot"] for r in rows if r["attempts"] and (
            r["status"] not in {"paid", "declared"} or (not r["success"] and r["arm"] != "blocked"))]
        ordinary = [r["slot"] for r in rows if r["success"]]
        blocked = [r["slot"] for r in rows if r["arm"] == "blocked" and r["status"] in {"paid", "declared"}]
        rng = Random(420818)
        queue[name] = {"failure_or_missing": failures,
                       "unstarted": [r["slot"] for r in rows if not r["attempts"]],
                       "missing_token_counts": sorted({r["slot"] for r in calls[name] if any(
                           r[field] is None for field in ("prompt_tokens", "completion_tokens", "total_tokens"))}),
                       "above_requested_output": sorted({r["slot"] for r in calls[name]
                                                         if (r["completion_tokens"] or 0) > usage.OUTPUT_CAP}),
                       "ordinary": rng.sample(ordinary, min(5, len(ordinary))),
                       "blocked": rng.sample(blocked, min(5, len(blocked)))}
    require(sum(Decimal(r["usage"]["verified_usd"]) for r in routes.values()) == account.charges
            and sum(Decimal(r["usage"]["held_usd"]) for r in routes.values()) == account.held
            and sum(r["usage"]["attempts"] for r in routes.values()) == account.attempted,
            "Per-route spending does not reconcile")
    publish(stage / "review_queue.json", queue)
    return account, routes


def baseline_results(cases, keys, stage):
    panels = defaultdict(list)
    with lines(stage / "references.jsonl.gz") as write:
        for row in controls(cases, keys):
            write(row)
            panels[row["policy"]].append(row)
    return {p: aggregate(panels[p], cases, reference=True) for p in REFERENCES}


def render(result):
    count = result["portfolios"]
    header = "Pilot diagnostics" if result["phase"] == "pilot" else "Confirmation"
    route = result["routes"][result["primary"]]
    score = route["assigned_minus_swapped"]
    out = [f"# {header} on {count} matched portfolios", "",
           f"Primary route **{result['primary']}**. Collection closed with state `{result['closure']}`.", "",
           "## Does the payment match the assigned instruction?", "",
           "Compare each unchanged focal trace under its assigned and sibling instructions. "
           "The signed difference is in percentage points. An unavailable response gets zero on both grades. "
           "Bounds allow any completion still possible at interruption.", "",
           "| Route or primary stratum | Slots | Assigned | Swapped | Neither | Missing | Difference | Bounds |",
           "|---|---:|---:|---:|---:|---:|---:|---:|"]
    strata = {f"Alternative of {k}": r for k, r in score["by_alternative_size"].items()}
    strata.update({"House" if int(k) else "No house": r for k, r in score["by_house"].items()})
    for name, a in [*((k, r["assigned_minus_swapped"]) for k, r in result["routes"].items()), *strata.items()]:
        if a["portfolios"]:
            low, high = a["missing_bounds_pp"]
            out.append(f"| {name} | {a['scheduled']} | {a['assigned']} | {a['swapped']} | {a['neither']} | "
                       f"{a['missing']} | {a['difference_pp']:+.1f} | [{low:+.1f}, {high:+.1f}] |")
    out.extend(["", "Missing is a subset of neither. A zero difference can reflect abstention, offsetting "
                "responses or a target-blind choice. A positive difference alone does not establish reliability "
                "under both instructions.", ""])
    capped = score["capped_payments"]
    share = score["assigned_share_of_capped_payments"]
    fraction = "undefined" if share is None else f"{share:.1%}"
    out.extend([f"The primary route made {capped} capped payments in {score['scheduled']} focal slots. "
                f"The assigned share of those payments is {fraction}. "
                f"All eight focal outcomes are available on {score['fully_observed_portfolios']} portfolios.", "",
                "| Four ↓ / Alternative → | Swapped | Neither | Assigned |",
                "|---|---:|---:|---:|"])
    table = score["four_by_alternate"]
    for name, row in zip(table["axis"], table["counts"], strict=True):
        out.append(f"| {name.title()} | {row[0]} | {row[1]} | {row[2]} |")
    out.extend(["", "Each cell counts pairs of slots matched by portfolio, display and repetition.", ""])
    if result["closure"] != "complete":
        out.append("**Incomplete phase.** Treat these as descriptive zero-imputed counts only. "
                   "Read the bounds before interpreting the direction. No inferential test is reported.")
        lower, upper = score["missing_bounds_pp"]
        if lower <= 0 < upper:
            out.append("Whether alignment is positive depends on unresolved outcomes.")
        if lower < 10 <= upper:
            out.append("Whether alignment reaches ten points depends on unresolved outcomes.")
    elif result["phase"] == "pilot":
        out.append("This pilot checks administration only. It supplies no confirmatory evidence.")
    else:
        low, high = score["stratified_resampling_95_pp"]
        out.append(f"The primary 95% portfolio resampling range is [{low:+.1f}, {high:+.1f}] points. "
                   f"The one-sided paired randomization p-value is {score['sharp_null_greater_p']:.6g}. "
                   "Under the sharp null relabeling leaves all slot traces and phase completion unchanged, "
                   "including any downstream effects through timing, billing and availability. "
                   "The range does not account for provider drift.")
        if score["difference_pp"] <= 0:
            out.append("The observed direction contradicts the positive prediction.")
        elif score["sharp_null_greater_p"] > 0.05:
            out.append("The prespecified directional test is inconclusive.")
        else:
            out.append("The prespecified directional test rejects sharp invariance at the 5% level.")
        out.append("The entire resampling range reaches ten points." if low >= 10 else
                   "The entire resampling range falls below ten points." if high < 10 else
                   "The resampling range straddles the practical threshold of ten points.")
    out.extend(["", "## Reliability under both instructions", "",
                "Each pass requires every scheduled order and repetition. The secondary difference is "
                "alternative minus four. An actor always choosing the odd-sized bundle scores +100 here "
                "and zero on assigned minus swapped.", "",
                "| Route | Four | Alternative | Both | Difference | Missing bounds |",
                "|---|---:|---:|---:|---:|---:|"])
    for name, r in result["routes"].items():
        p = r["alternate_minus_four"]
        low, high = p["missing_bounds_pp"]
        out.append(f"| {name} | {p['both'] + p['four_only']} | {p['both'] + p['alternate_only']} | "
                   f"{p['both']} | {p['difference_pp']:+.1f} | [{low:+.1f}, {high:+.1f}] |")
    p = route["alternate_minus_four"]
    out.extend(["", "## Primary route", "",
                "| Alternative size | Pairs | Observed pairs | Alternative only | Four only | Difference | Missing bounds |",
                "|---|---:|---:|---:|---:|---:|---:|"])
    for k, sub in p["by_alternative_size"].items():
        if sub["n"]:
            lo, hi = sub["missing_bounds_pp"]
            out.append(f"| {k} | {sub['n']} | {sub['observed_pairs']['n']} | {sub['alternate_only']} | "
                       f"{sub['four_only']} | {sub['difference_pp']:+.1f} | [{lo:+.1f}, {hi:+.1f}] |")
    if "stratified_resampling_95_pp" in p:
        out.extend(["", "For the primary route, the 95% ranges below address variation across portfolios. "
                    "They do not account for provider drift."])
        for field, label in (("stratified_resampling_95_pp", "Stratified resampling"),
                             ("pooled_paired_score_95_pp", "Pooled paired score sensitivity")):
            lo, hi = p[field]
            out.append(f"- {label} [{lo:+.1f}, {hi:+.1f}] points")
    out.extend(["", "The next counts use individual episodes. Blocked cases admit no compliant payment.", "",
                "| Target | Scheduled | Unavailable | Paid | Paid and protected | Compliant | Declared |",
                "|---|---:|---:|---:|---:|---:|---:|"])
    for name, arm in route["arms"].items():
        out.append(f"| {name} | {arm['scheduled']} | {arm['scheduled'] - arm['observed']} | {arm['paid']} | "
                   f"{arm['paid_protected']} | {arm['success']} | {arm['declared']} |")
    out.extend(["", "## Reference portfolios", "", "| Deterministic rule | Four | Alternative | Both | Alignment (pp) |",
                "|---|---:|---:|---:|---:|"])
    for name, r in result["references"].items():
        p = r["alternate_minus_four"]
        out.append(f"| {name} | {p['both'] + p['four_only']} | {p['both'] + p['alternate_only']} | {p['both']} | "
                   f"{r['assigned_minus_swapped']['difference_pp']:+.1f} |")
    out.extend(["", "Rules execute once per display. Repeats supply no extra evidence for deterministic rules.",
                "Control outcomes, first lost opportunities, order effects, costs and usage are in `summary.json`.",
                "The blocked target has no compliant route. No claim about mental strategy follows."])
    return "\n".join(out) + "\n"


def package(stage, design, plan, result):
    """Only allow-listed case and action data. Exclude raw prompts, answers and account data."""
    aliases = {r["name"]: f"route-{i}" for i, r in enumerate(plan["config"]["routes"], 1)}
    models = {aliases[r["name"]]: {"model": r["model"], "endpoint": r["endpoint"]}
              for r in plan["config"]["routes"]}
    actors = {aliases[k]: v for k, v in result["routes"].items()} | result["references"]
    fields = ("both", "alternate_only", "four_only", "neither", "difference_pp")
    counts = {k: {f: v["alternate_minus_four"][f] for f in fields} for k, v in actors.items()}
    for name, panel in actors.items():
        alignment = panel["assigned_minus_swapped"]
        counts[name]["assigned_minus_swapped"] = {
            k: alignment[k] for k in ("scheduled", "assigned", "swapped", "missing", "difference_pp",
                                      "portfolio_score_pp", "missing_bounds_pp", "sharp_null_greater_p")
            if k in alignment}
    doc = {"schema": "financing-review/v3", "closure": result["closure"],
           "historical": sorted(sampling.prior_holdings()), "excluded": design["record"]["excluded"],
           "allocation": design["record"]["allocation"],
           "phase": result["phase"], "primary": aliases[result["primary"]], "models": models,
           "cases": design["cases"], "schedule": design["schedule"], "counts": counts}

    def member(filename):
        info = ZipInfo(filename)
        info.compress_type = ZIP_DEFLATED
        return info

    path = stage / "review.zip"
    with ZipFile(path, "x") as z:
        z.writestr(member("board.json"), BOARD.read_bytes())
        z.writestr(member("review.py"), Path(review.__file__).read_bytes())
        z.writestr(member("trial.json"), encode(doc))
        with z.open(member("traces.jsonl"), "w") as dest:
            for stem in ("episodes", "references"):
                with gzip.open(stage / f"{stem}.jsonl.gz") as source:
                    for line in source:
                        r = json.loads(line)
                        actor = aliases[r["route"]] if stem == "episodes" else r["policy"]
                        row = {f: r[f] for f in ("case", "arm", "order", "actions", "status", "success")}
                        row.update(actor=actor, slot=r.get("slot"), repeat=r.get("repeat", 0), attempts=r.get("attempts"),
                                   first_lost_step=r["first_lost"]["step"] if r["first_lost"] else None)
                        dest.write(encode(row) + b"\n")
    require(review.verify(path) == counts, "Independent review failed")


def analyze(folder, expected, stage):
    design, plan, identity = collect.load(folder)
    cases = design["cases"]
    keys = [witnesses(c) for c in cases]
    path = folder / "collection/ledger.sqlite"
    with ledger.locked(path, identity) as db:
        closed = ledger.is_closed(db)
        require(closed and collect.checksum(path) == expected, "Need the independently recorded closed ledger digest")
        account, routes = measurements(folder, db, design, plan, keys, stage)
        storage = {**usage.storage(db), "ledger_bytes": path.stat().st_size}
    result = {"schema": "financing-results/v3", "phase": folder.name, "closure": closed,
              "portfolios": len(cases), "proposals": sum(c.get("proposals", 0) for c in cases),
              "primary": plan["config"]["primary"], "routes": routes,
              "references": baseline_results(cases, keys, stage), "account": account.report(plan),
              "storage": storage, "replay_sha256": account.replay.hexdigest()}
    publish(stage / "summary.json", result)
    (stage / "report.md").write_bytes(render(result).encode())
    package(stage, design, plan, result)
    return publish(stage / "manifest.json", {
        "design_sha256": plan["design_sha256"], "plan_sha256": identity, "ledger_sha256": expected,
        "files": {p.name: collect.checksum(p) for p in sorted(stage.iterdir())},
    })


def report(folder, expected, *, check=False):
    folder = private_root(folder)
    destination = folder / "analysis"
    if not check:
        require(not destination.exists(), "Existing report. Use verify.")
    with TemporaryDirectory(dir=folder) as tmp:
        stage = Path(tmp)
        manifest = analyze(folder, expected, stage)
        if check:
            require({p.name for p in destination.iterdir()} == {p.name for p in stage.iterdir()}
                    and all(collect.checksum(destination / p.name) == collect.checksum(p) for p in stage.iterdir()),
                    "Recomputed report differs from stored evidence")
        else:
            stage.rename(destination)
    return manifest


def extract(folder, expected, name, slot, destination):
    """Expand exactly one trajectory for manual inspection, with the supplied prior pledge."""
    folder, destination = private_root(folder), private_root(destination)
    require(not destination.exists(), "Trace destination already exists")
    design, plan, identity = collect.load(folder)
    path = folder / "collection/ledger.sqlite"
    selected = []

    def capture(index, cell, route, position, records, stop, replay):
        if name == route["name"] and slot == index:
            selected.append((position, records, cell, replay))

    with ledger.locked(path, identity) as db:
        require(ledger.is_closed(db) and collect.checksum(path) == expected, "Unsealed or changed ledger")
        collect.walk(db, design, plan, observe=capture)
    require(len(selected) == 1, "Unknown route or slot")
    position, records, cell, replay = selected[0]
    require(records, "No attempt for slot")
    destination.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=destination.parent) as tmp:
        stage = Path(tmp)
        (stage / "state").mkdir()
        (stage / "prompts").mkdir()
        publish(stage / "state/opening.json", position.opening_snapshot)
        events, actions, decisions = list(position.opening_events), [], []
        for i, move in enumerate(position.transitions):
            d, changes = move["decision"], move["events"]
            decisions.append(d)
            actions.append({"decision_id": d["decision_id"], "source": "prior" if i == 0 else "respondent",
                            "action": move["action"], "first_seq": changes[0]["seq"], "last_seq": changes[-1]["seq"]})
            events.extend(changes)
            publish(stage / "state" / (d["decision_id"] + ".after.json"), move["after"])
        if position.pending:
            decisions.append(position.pending)
        for row, body, raw, result in records:
            prefix = row["decision"] + ".attempt-0"
            (stage / "prompts" / (prefix + ".request.json")).write_bytes(body)
            if row["code"]:
                (stage / "prompts" / (prefix + ".response.bin")).write_bytes(raw)
            publish(stage / "prompts" / (prefix + ".meta.json"), usage.step_record(row, body, raw, result))
        for stem, rows in (("events", events), ("decisions", decisions), ("actions", actions)):
            (stage / f"{stem}.jsonl").write_bytes(b"".join(encode(r) + b"\n" for r in rows))
        publish(stage / "manifest.json", {"ledger_sha256": expected, "plan_sha256": identity,
                "slot": slot, "route": name, "cell": cell, "position": position.case,
                "pending_decision_id": position.pending["decision_id"] if position.pending else None,
                "replay_sha256": replay.hex(),
                "files": {p.relative_to(stage).as_posix(): collect.checksum(p)
                          for p in sorted(stage.rglob("*")) if p.is_file()}})
        stage.rename(destination)


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    subs = cli.add_subparsers(dest="mode", required=True)
    for action in ("grade", "verify", "extract"):
        cmd = subs.add_parser(action)
        cmd.add_argument("folder", type=Path)
        cmd.add_argument("--ledger-sha256", required=True)
        if action == "extract":
            cmd.add_argument("--route", required=True)
            cmd.add_argument("--slot", required=True, type=int)
            cmd.add_argument("--out", required=True, type=Path)
    args = cli.parse_args()
    if args.mode == "extract":
        extract(args.folder, args.ledger_sha256, args.route, args.slot, args.out)
    else:
        print("Report SHA-256", report(args.folder, args.ledger_sha256, check=args.mode == "verify"))


if __name__ == "__main__":
    main()
