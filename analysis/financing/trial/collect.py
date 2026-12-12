"""Freeze, collect once and seal a study. Only 'send' contacts OpenRouter."""
import argparse
from collections import Counter
from contextlib import nullcontext
from dataclasses import dataclass, field
from decimal import Decimal
from hashlib import sha256
import json
from pathlib import Path
from typing import Any

import httpx
from monopoly_arena import financing

from . import ledger
from .design import MAX_STEPS, display
from .funding import HISTORICAL_USD, check_routes, money, price_limit, read_response, require, unique_object
from .game import Position
from .prepare import ROOT, checksum, digest, encode, private_root, publish, reviewed_pilot, staged_directory, verify


@dataclass
class Account:
    attempted: int = 0
    charges: Decimal = Decimal(0)
    held: Decimal = Decimal(0)
    generations: set = field(default_factory=set)
    statuses: Counter = field(default_factory=Counter)
    replay: Any = field(default_factory=sha256)

    def enter(self, result):
        self.attempted += 1
        self.charges += result.charge or Decimal(0)
        self.held += result.held
        self.statuses[result.status] += 1

    def report(self, plan):
        ceiling = money(plan["ceiling_usd"])
        exposure = money(plan["prior_usd"]) + self.charges + self.held
        return {"attempts": self.attempted, "verified_usd": str(self.charges), "held_usd": str(self.held),
                "prior_usd": plan["prior_usd"], "cumulative_ceiling_usd": plan["ceiling_usd"],
                "charges_plus_holds_usd": str(exposure),
                "remaining_usd": str(ceiling - exposure) if not self.held else None,
                "status": dict(self.statuses), "billing_complete": not self.held}


def assignments(design, routes):
    for slot, cell in enumerate(design["schedule"]):
        start = slot % len(routes)
        for route in routes[start:] + routes[:start]:
            yield slot, cell, route


def walk(db, design, plan, *, sender=None, limit=None, observe=None):
    """Consume a contiguous prefix in order. A committed request is never eligible again."""
    routes = plan["config"]["routes"]
    checked = ledger.check_catalog(db, {r["name"]: r for r in routes})
    existing = ledger.records(db)
    account = Account(generations=set(plan.get("_pilot_generations", ())))
    available = money(plan["ceiling_usd"]) - money(plan["prior_usd"])
    sent = 0
    stop = None
    for slot, cell, route in assignments(design, routes):
        if stop and observe is None:
            break
        item = display(design["cases"][cell["case"]], cell)
        episode = f'{route["name"]}-{slot}'
        position = Position(item, episode)
        previous = account.attempted
        records = []
        while not stop and not position.state["terminal"]:
            step = len(position.history)
            require(step < MAX_STEPS, "Unsettled at decision bound")
            view = position.view()
            body = financing.request_bytes(route, view)
            key = (account.attempted, slot, route["name"], step, position.decision["decision_id"],
                   str(route["reserve_usd"]), digest(body))
            row = next(existing, None)
            affordable = account.charges + account.held + money(route["reserve_usd"]) <= available
            if row is not None:
                require(affordable, "Attempt outside the frozen budget")
                raw = ledger.unpack(row, key, checked)
                status, error = row["code"], row["error"]
            elif not affordable:
                stop = "budget"
                break
            elif sender is None or sent == limit:
                stop = "paused"
                break
            else:
                status, raw, error = sender.send(key, body)
                sent += 1
            result, details = read_response(route, view["legal_actions"], status, raw, error, account.generations)
            account.enter(result)
            if observe:
                records.append(ledger.Attempt(row, body, raw, details, result))
            if result.held or result.status == "over_reserve":
                stop = result.status
                break
            if result.action is None:
                break
            position.apply(result.action)
        replay = position.commitment() if account.attempted > previous else None
        if replay:
            account.replay.update(replay)
        if observe:
            observe(slot, cell, route, position, records, stop, replay)
    require(next(existing, None) is None, "Extra record after budget, failure or final slot")
    closure = db.execute("SELECT reason, replay FROM closure").fetchone()
    if closure:
        expected = "paused" if closure["reason"] == "operator_stop" else closure["reason"]
        require((stop or "complete") == expected and closure["replay"] == account.replay.hexdigest(),
                "Closure does not match engine replay")
    return account, stop or "complete"


def starting_cost(folder, config, accepted, opening=None):
    require(folder.name in ("pilot", "confirm"), "Unknown phase")
    if folder.name == "pilot":
        require(accepted is None, "A pilot cannot inherit a confirmation")
        require(type(opening) in (str, int, Decimal), "Reconcile all earlier study costs and unresolved holds first")
        previous = money(opening)
        require(previous >= HISTORICAL_USD, "Cannot discard previous expenditure")
        return previous, set()
    require(accepted, "Review and accept the sealed pilot report before confirmation")
    pilot = folder.parent / "pilot"
    prior, plan, plan_sha = load(pilot)
    require(plan["config"] == config, "Route change requires a new protocol")
    ledger_sha = reviewed_pilot(pilot, accepted, plan["design_sha256"])
    path = pilot / "collection/ledger.sqlite"
    with ledger.locked(path, plan_sha) as db:
        require(ledger.is_closed(db) == "complete" and checksum(path) == ledger_sha, "Pilot incomplete or changed")
        account, reason = walk(db, prior, plan)
        require(reason == "complete" and not account.held, "Unverified pilot")
        return money(plan["prior_usd"]) + account.charges, account.generations


def freeze(folder, config, ceiling, accepted=None, opening=None):
    folder = private_root(folder)
    require(not (folder / "analysis").exists(), "Already graded. Restore the original ledger for inspection.")
    check_routes(config)
    design, design_sha = verify(folder)
    require(design["record"]["accepted_pilot"] == accepted, "Pilot approval does not match the draw")
    require(type(ceiling) in (str, int, Decimal), "Use an exact cumulative ceiling")
    if folder.name == "confirm":
        require(opening is None, "Confirmation inherits its pilot's spending")
    prior, _ = starting_cost(folder, config, accepted, opening)
    require(prior + max(money(r["reserve_usd"]) for r in config["routes"]) <= money(ceiling),
            "Cumulative ceiling cannot cover one full reservation on each route in turn")
    destination = folder / "collection"
    plan = {"schema": "financing-collection/v3", "design_sha256": design_sha, "config": config, "prior_usd": str(prior),
            "ceiling_usd": str(ceiling), "pilot_sha256": accepted, "httpx": httpx.__version__,
            "frozen_utc": ledger.utc()}
    with staged_directory(destination) as stage:
        identity = publish(stage / "plan.json", plan)
        ledger.initialize(stage / "ledger.sqlite", identity, destination)
    return identity


def load(folder):
    design, design_sha = verify(folder)
    raw = (folder / "collection/plan.json").read_bytes()
    plan = json.loads(raw, object_pairs_hook=unique_object, parse_float=price_limit)
    check_routes(plan["config"])
    require(plan["schema"] == "financing-collection/v3"
            and raw == encode(plan) + b"\n" and plan["design_sha256"] == design_sha
            and plan["pilot_sha256"] == design["record"]["accepted_pilot"]
            and plan["httpx"] == httpx.__version__, "Plan, environment or design mismatch")
    require(Path(financing.__file__).resolve() == ROOT / "python/packages/arena/src/monopoly_arena/financing.py",
            "Use the gateway in this checkout")
    prior, plan["_pilot_generations"] = starting_cost(folder, plan["config"], plan["pilot_sha256"], plan["prior_usd"])
    require(prior == money(plan["prior_usd"]), "Prior spending mismatch")
    return design, plan, digest(raw)


def operate(folder, mode, *, approved=None, ceiling=None, limit=None):
    folder = private_root(folder)
    design, plan, identity = load(folder)
    path = folder / "collection/ledger.sqlite"
    require(mode in ("status", "send", "close"), "Unknown operation")
    if mode == "send":
        require(identity == approved and type(ceiling) in (str, int, Decimal)
                and money(ceiling) == money(plan["ceiling_usd"]),
                "Approval must match the exact plan and cumulative USD ceiling")
        require(limit is None or limit > 0, "Request limit must be positive")
    with ledger.locked(path, identity, writer=mode != "status") as db:
        closed = ledger.is_closed(db)
        sending = mode == "send" and not closed
        with (financing.client() if sending else nullcontext()) as client:
            sender = ledger.Sender(db, client, plan["config"]["routes"]) if sending else None
            account, reason = walk(db, design, plan, sender=sender, limit=limit)
        if not closed and (mode == "close" or (sending and reason != "paused")):
            closed = "operator_stop" if reason == "paused" else reason
            with db:
                db.execute("INSERT INTO closure VALUES (1, ?, ?, ?)",
                           (closed, ledger.utc(), account.replay.hexdigest()))
        result = {"plan_sha256": identity, "closure": closed, "state": closed or reason,
                  **account.report(plan)}
        if closed:
            result["ledger_sha256"] = checksum(path)
        return result


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    subs = cli.add_subparsers(dest="action", required=True)
    for action in ("freeze", "send", "close", "status"):
        cmd = subs.add_parser(action)
        cmd.add_argument("folder", type=Path)
        if action in ("freeze", "send"):
            cmd.add_argument("--ceiling-usd", required=True, help="Cumulative, including earlier spend and pilot")
        if action == "freeze":
            cmd.add_argument("--routes", type=Path, required=True)
            cmd.add_argument("--prior-usd", help="Reconciled cumulative spend plus holds before this pilot")
            cmd.add_argument("--accept-pilot", help="Reviewed pilot's report manifest SHA-256")
        if action == "send":
            cmd.add_argument("--approve-plan", required=True, help="Frozen SHA-256, only after authorization")
            cmd.add_argument("--max-requests", type=int, help="Pause after this many new model requests")
    args = cli.parse_args()
    if args.action == "freeze":
        config = json.loads(args.routes.read_bytes(), object_pairs_hook=unique_object, parse_float=price_limit)
        print("Plan SHA-256", freeze(args.folder, config, args.ceiling_usd, args.accept_pilot, args.prior_usd))
    elif args.action == "send":
        print(json.dumps(operate(args.folder, "send", approved=args.approve_plan,
                                 ceiling=args.ceiling_usd, limit=args.max_requests)))
    else:
        print(json.dumps(operate(args.folder, args.action)))


if __name__ == "__main__":
    main()
