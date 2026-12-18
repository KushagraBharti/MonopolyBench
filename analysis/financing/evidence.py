"""Check the November paper against the stored journals. No engine, generation or scoring."""
from __future__ import annotations

from collections import Counter
from hashlib import sha256
import json
import re
from typing import Any, Iterator

from .evidence_sources import OCTOBER, ROOT, Row, Sources, release, require

SALE = "sell_houses_or_hotel"
LIQUIDATE = "LIQUIDATION_DECISION"
REPLY = "TRADE_RESPONSE_DECISION"
TRADE_EVENT = {"accept_trade": "TRADE_ACCEPTED", "counter_trade": "TRADE_COUNTERED", "reject_trade": "TRADE_REJECTED"}


def match(row: Row, where: str, **expected: Any) -> None:
    for key, value in expected.items():
        require(key in row and row[key] == value, f"{where}: {key}")


def index(rows: list[Row], *keys: str) -> dict[tuple[Any, ...], Row]:
    result = {}
    for row in rows:
        key = tuple(row[k] for k in keys)
        require(key not in result, f"Repeated record {key}")
        result[key] = row
    return result


def payments(signature: list[Any], emitted: list[Row]) -> str | None:
    """An obligation ends on its own settlement, even when a card immediately bills the next player."""
    payer, _, debt, creditor, reason = signature
    cash = [e["payload"] for e in emitted if e["type"] == "CASH_CHANGED"]
    entries = [(c["player_id"], c["delta"]) for c in cash if c["reason"] == reason]
    bankrupt = [c["player_id"] for c in cash if c["reason"] == "BANKRUPTCY"]
    if bankrupt:
        require(bankrupt == [payer] and not entries, "Conflicting terminal events")
        return "bankrupt"
    if not entries:
        return None
    require(entries[0] == (payer, -debt), "Missing exact bill debit")
    if creditor is not None:
        # A single mortgage can fund multiple successive $50 transfers.
        require(entries[1:2] == [(creditor, debt)] and entries.count((creditor, debt)) == 1,
                "Wrong or repeated creditor")
    if len(entries) > (1 if creditor is None else 2):
        require(reason == "ELECTED_CHAIRMAN_PAY_EACH_PLAYER_50" and len(entries) % 2 == 0
                and all(a == (payer, -50) and b[0] != payer and b[1] == 50
                        for a, b in zip(entries[::2], entries[1::2], strict=True)), "Unexpected extra transfers")
    return "paid"


def canonical_bytes(value: Any) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode()


def check_witness(witness: Row, bill: list[Any], debt: Row, board: Row) -> int:
    """Reconcile the three recorded alternatives to declaration without running the engine."""
    key, cash = debt["decision_id"], debt["cash"]
    steps = witness["steps"]
    require(steps and debt["actions"] == ["declare_bankruptcy"], f"Wrong witness opening at {key}")
    for i, step in enumerate(steps):
        events = step["events"]
        match(step, key, decision_id=key, events_sha256=sha256(canonical_bytes(events)).hexdigest())
        response, credit, asset = events[:3]
        match(response, key, type="LLM_DECISION_RESPONSE")
        match(response["payload"], key, decision_id=key, player_id=bill[0], valid=True, action_name=step["action"])
        if step["action"] == SALE:
            house, = step["args"]["sell_plan"]
            match(house, key, kind="HOUSE", count=1)
            deed = house["space_key"]
            kind, reason, amount = "HOUSE_SOLD", "SELL_BUILDING", board["salvage"][deed]
            match(asset["payload"], key, count=1)
        else:
            match(step, key, action="mortgage_property")
            deed = step["args"]["space_key"]
            kind, reason, amount = "PROPERTY_MORTGAGED", "MORTGAGE", board["prices"][deed]
            match(asset["payload"], key, amount=amount)
        match(asset, key, type=kind)
        match(asset["payload"], key, player_id=bill[0], space_index=board["indices"][deed])
        match(credit, key, type="CASH_CHANGED")
        match(credit["payload"], key, player_id=bill[0], reason=reason, delta=amount)
        last = i == len(steps) - 1
        require(sum(e["type"] == "CASH_CHANGED" for e in events) == (3 if last else 1),
                f"Unexpected cash movement in rent witness at {key}")
        cash += amount
        require((cash >= bill[2]) == last and payments(bill, events) == ("paid" if last else None),
                f"Witness settlement at {key}")
        if not last:
            match(events[-1], key, type="LLM_DECISION_REQUESTED")
            key = events[-1]["payload"]["decision_id"]
    match(witness, key, paid=True, cash_after=cash - bill[2])
    return len(steps)


def events_for(game: int, run: str, events: list[Row], files: Sources, replay: Row) -> None:
    """Compare stored events with the separately frozen October per-event and stream digests."""
    hashes = files.document(f"{OCTOBER}/inputs/g{game:02}/event_hashes.json")
    stream = sha256()
    for i, (event, expected) in enumerate(zip(events, hashes, strict=True)):
        match(event, f"G{game} event {i}", seq=i, run_id=run, event_id=f"{run}-evt-{i:06}")
        canonical = canonical_bytes(event)
        require(sha256(canonical).hexdigest() == expected, f"G{game} event {i} differs from October")
        stream.update(canonical + b"\n")
    match(replay, run, game=game, terminal=True, canonical_events=len(events),
          canonical_event_stream_sha256=stream.hexdigest())


def decisions(folder: str, run: str, events: list[Row], files: Sources) -> Iterator[tuple[int, Row, Row, list[Row]]]:
    journal = files.journal(folder + "/decisions.jsonl")
    actions = files.journal(folder + "/actions.jsonl")
    n = 0
    last = -1
    for i, (action, start, end) in enumerate(zip(actions, journal, journal, strict=True)):
        key = f"{run}-dec-{i:06}"
        player = action["actor_player_id"]
        kind = action["decision_type"]
        match(action, key, decision_id=key)
        for phase, row in (("decision_started", start), ("decision_resolved", end)):
            match(row, key, run_id=run, decision_id=key, phase=phase, player_id=player,
                  decision_type=kind, turn_index=action["turn_index"])
        match(end, key, applied=True, final_action=action["action"], retry_used=len(end["attempts"]) > 1)
        require(action["action"]["decision_id"] == key and 1 <= len(end["attempts"]) <= 2, key)
        lo, hi = end["emitted_event_seq_start"], end["emitted_event_seq_end"]
        require(0 < lo <= hi < len(events) and lo > last, f"Out-of-order events at {key}")
        emitted = events[lo:hi + 1]
        match(end, key, emitted_event_ids=[e["event_id"] for e in emitted],
              emitted_event_types=[e["type"] for e in emitted])
        request, response = events[lo - 1], emitted[0]
        require(request["type"] == "LLM_DECISION_REQUESTED" and response["type"] == "LLM_DECISION_RESPONSE", key)
        match(request["payload"], key, decision_id=key, player_id=player, decision_type=kind)
        match(response["payload"], key, decision_id=key, player_id=player,
              action_name=action["action"]["action"], valid=not end["fallback_used"])
        n += 1
        last = hi
        yield i, start, end, emitted
    for name in ("LLM_DECISION_REQUESTED", "LLM_DECISION_RESPONSE"):
        require(n == sum(e["type"] == name for e in events), f"Unmatched {name}")


def offer(row: Row, folder: str, i: int, start: Row, end: Row, emitted: list[Row], offered: Row,
          groups: dict[str, set[str]], names: dict[str, str]) -> None:
    key = start["decision_id"]
    action = end["final_action"]["action"]
    response, = [e for e in emitted if e["type"] == TRADE_EVENT[action]]
    state = start["prompt_payload"]["action_state"]
    scenario = state["scenario"]
    terms = scenario["current_offer"]
    proposal = offered["payload"]
    author = offered["actor"]["player_id"]
    recipient = start["player_id"]
    match(terms, key, from_player_id=author,
          if_you_accept={"you_give": proposal["request"], "you_receive": proposal["offer"]})
    match(scenario, key, exchange_index=proposal["exchange_index"], counterparty_player_id=author)
    match(row, key, source_run=folder, decision_id=key, decision=i, decision_source_line=2 * i + 1,
          turn=start["turn_index"], offer_decision=i - 1, offer_seq=offered["seq"], response_seq=response["seq"],
          initiator=proposal["initiator_player_id"], author=author, recipient=recipient,
          author_model=names[author], recipient_model=names[recipient],
          response=action, exchange_index=proposal["exchange_index"], offer=proposal["offer"],
          request=proposal["request"], accept_available="accept_trade" in state["available_actions"],
          attempt_count=len(end["attempts"]), retry_used=end["retry_used"], fallback_used=end["fallback_used"])
    require(response["actor"]["player_id"] == recipient != author, f"Wrong responder at {key}")
    state = start["prompt_payload"]["game_state"]
    people = {p["player_id"]: p for p in [state["you"], *state["others"]]}
    for role, player, give, take in (("author", author, "offer", "request"),
                                     ("recipient", recipient, "request", "offer")):
        held = {h["space_key"] for h in people[player]["holdings"]["owned"]}
        outgoing = set(proposal[give]["properties"])
        incoming = set(proposal[take]["properties"])
        require(outgoing <= held and not held & incoming, f"Wrong trade orientation at {key}")
        after = (held - outgoing) | incoming
        completed = {name for name, deeds in groups.items() if deeds <= after and not deeds <= held}
        require(completed == set(row[role + "_new_groups"]), f"Wrong color completion at {key}")
    cell = {(False, False): "neither", (True, False): "author_only", (False, True): "recipient_only",
            (True, True): "both"}[bool(row["author_new_groups"]), bool(row["recipient_new_groups"])]
    match(row, key, completion_cell=cell)


def swap_counts(data: Row) -> None:
    """Check the numerator, denominator and seed membership, without running a bootstrap."""
    swaps = [r for r in data["offers"] if r["exchange_index"] == 0 and r["accept_available"]
             and r["offer"]["properties"] and r["request"]["properties"]]
    for label in ("All swaps", "No Grok authors"):
        table = data["revision_analysis"]["stability"][label]
        rows = [r for r in swaps if label == "All swaps" or r["author_model"] != "Grok"]
        for block, counts in enumerate([*table["by_block"], table["counts"]]):
            for cell, expected in zip(("author_only", "neither"), counts, strict=True):
                observed = Counter(r["response"] for r in rows if r["completion_cell"] == cell
                                   and (block == 5 or (r["game"] - 1) // 4 == block))
                require([observed.total(), *(observed[k] for k in TRADE_EVENT)] == expected,
                        f"Swap counts changed in {label}, {block}, {cell}")
        a, b = table["counts"]
        require(100 * (a[3] / a[0] - b[3] / b[0]) == table["gap_pp"], label)


def cohort_table(game: int, config: Row, summary: Row, rotation: int, table: list[list[str]]) -> dict[str, str]:
    short = {"anthropic": "Opus", "openai": "Sol", "google": "Gemini", "x-ai": "Grok"}
    players = config["seat_assignment"]
    names = {p["player_id"]: short[p["openrouter_model_id"].split("/")[0]] for p in players}
    winner = summary["winner_player_id"]
    cells = [game, config["seed"], rotation + 1, summary["turn_count"], names[winner], list(names).index(winner) + 1]
    fields = table[game - 1]
    require(len(table) == 20 and [*fields[:-1], fields[-1].split()[0]] == list(map(str, cells)),
            f"G{game} cohort table")
    return names


def opening(row: Row, folder: str, i: int, start: Row, end: Row, board: Row) -> None:
    key = start["decision_id"]
    payload = start["prompt_payload"]
    state = payload["game_state"]
    scenario = payload["action_state"]["scenario"]
    options = scenario["options"]
    owned = state["you"]["holdings"]["owned"]
    cash = state["you"]["cash"]
    prices = board["prices"]
    initial = sum(prices[k] for k in options["mortgageable_space_keys"])
    all_principal = sum(prices[h["space_key"]] for h in owned if not h["mortgaged"])
    salvage = sum((5 if h["hotel"] else h["houses"]) * board["salvage"][h["space_key"]] for h in owned)
    final = end["attempts"][-1]
    message = final["raw_response"]["choices"][0]["message"]
    match(row, key, decision=i, source=folder + "/decisions.jsonl", decision_id=key,
          turn=start["turn_index"], model=start["model_display_name"], cash=cash, debt=scenario["owed_amount"],
          M0=initial, Mstar=all_principal, S=salvage, U0=cash + salvage + initial, Ustar=cash + salvage + all_principal,
          options=options, holdings=owned, bank=state["bank"], memory=state["memory"],
          applied_action=end["final_action"], attempt_index=len(end["attempts"]) - 1, fallback=end["fallback_used"],
          response_condition=final["response_condition"], provider_reasoning=message.get("reasoning"),
          assistant_content=final.get("assistant_content"))
    require(scenario["shortfall"] == row["debt"] - cash > 0, f"Invalid opening at {key}")


class Debts:
    """Form episodes from raw obligations and settlement events before consulting any paper rows."""

    def __init__(self, data: Row, board: Row, totals: Counter[str]):
        self.board = board
        self.totals = totals
        self.episodes = index(data["episodes_188"], "game", "decision_id")
        self.original = index(data["liquidation_episodes"], "game", "first_decision")
        self.complete = index(data["complete_financing_records"]["rows"], "game", "decision")
        self.preservation = index(data["development_preservation"]["rows"], "game", "decision")
        self.payable = index(data["continuation_premises"], "game", "decision")
        self.necessary = index(data["sixteen_channels"], "game", "decision")
        self.additional = index(data["assessment_subset"]["additional_fields"], "game", "decision")
        self.cases = index(data["historical_audit_results"]["results"], "game", "decision_id")
        self.pending: list[tuple[int, Row, Row]] = []
        self.bill: list[Any] = []

    def observe(self, game: int, folder: str, i: int, start: Row, end: Row, emitted: list[Row]) -> None:
        key = end["decision_id"]
        actor = end["player_id"]
        if end["fallback_used"]:
            match(self.cases.pop((game, key)), key, kind="default", actor=actor)
            self.totals["fallbacks"] += 1
        if end["decision_type"] != LIQUIDATE:
            require(not self.pending, f"Unfinished obligation before {key}")
            return
        self.totals["liquidations"] += 1
        self.totals["liquidation_retries"] += len(end["attempts"]) - 1
        self.totals["liquidation_fallbacks"] += end["fallback_used"]
        scenario = start["prompt_payload"]["action_state"]["scenario"]
        signature = [actor, start["turn_index"], scenario["owed_amount"],
                     scenario.get("owed_to_player_id"), scenario["reason"]]
        require(not self.pending or signature == self.bill, f"Changed bill at {key}")
        self.bill = signature
        self.pending.append((i, start, end))
        result = payments(signature, emitted)
        if result:
            self.close(game, folder, emitted[-1]["seq"], result)
            self.pending.clear()

    def close(self, game: int, folder: str, last_seq: int, result: str) -> None:
        first, start, end = self.pending[0]
        position = game, first
        actions = [r["final_action"]["action"] for _, _, r in self.pending]
        ids = [r["decision_id"] for _, _, r in self.pending]
        debt = self.episodes.pop((game, ids[0]))
        opening(debt, folder, first, start, end, self.board)
        match(debt, ids[0], outcome=result, actions=actions)
        match(self.original.pop(position), ids[0], signature=self.bill, outcome=result, last_seq=last_seq,
              cash=debt["cash"], upper_bound=debt["Ustar"], actions=actions, decisions=ids)
        full = self.complete.pop(position)
        match(full, ids[0], recorded_actions=actions, **{k: debt[k] for k in full.keys() & debt.keys()})
        self.totals["episodes"] += 1
        self.totals[result] += 1
        # The certificates concern the final decision, which can be later than the opening.
        payable = result == "paid"
        if result == "bankrupt":
            cert = self.cases.pop((game, ids[-1]))
            match(cert, ids[-1], kind="elimination", actor=self.bill[0], debt=debt["debt"],
                  classification="declared" if actions[-1] == "declare_bankruptcy" else "automatic")
            self.totals[cert["certificate"]] += 1
            self.totals[cert["classification"]] += 1
            if cert["certificate"] == "legal_payment_witness":
                payable = True
                require(position in {(12, 190), (12, 249), (17, 234)}, "Unexpected payment witness")
                self.totals["witness_steps"] += check_witness(cert["witness"], self.bill, debt, self.board)
            else:
                require((debt["Ustar"] < debt["debt"]) == (cert["certificate"] == "upper_bound_impossibility"),
                        f"Bound disagreement at {ids[0]}")
        if payable:
            self.payable.pop(position)
            self.totals["recorded_payable"] += 1
        if debt["U0"] < debt["debt"] and debt["Mstar"] > debt["M0"]:
            if debt["Ustar"] < debt["debt"]:
                match(self.additional.pop(position), ids[0], jsonl_line_1based=2 * first + 2,
                      source=debt["source"], debt=debt["debt"], U0=debt["U0"], Ustar=debt["Ustar"])
                self.totals["additional_fields"] += 1
            else:
                require(self.necessary.pop(position) == debt, f"Wrong membership at {ids[0]}")
                self.totals["required_collateral"] += 1
        if debt["S"] > 0 and debt["cash"] + debt["M0"] >= debt["debt"]:
            menu = start["prompt_payload"]["action_state"]["available_actions"]
            match(self.preservation.pop(position), ids[0], sale_offered=SALE in menu, initial_menu=menu,
                  actions=actions, sold_buildings=SALE in actions)
            self.totals["buildings"] += 1
            self.totals["kept"] += SALE not in actions
            self.totals["sale_available"] += SALE in menu
            self.totals["kept_with_sale_available"] += SALE in menu and SALE not in actions

    def finish(self) -> None:
        require(not any((self.episodes, self.original, self.complete, self.preservation, self.payable,
                         self.necessary, self.additional, self.cases, self.pending)), "Unmatched financing rows")


def census() -> Counter[str]:
    data = release()
    files = Sources(data)
    board = files.document("contracts/data/board.json")
    spaces = {re.sub("[^A-Z0-9]+", "_", s["name"].upper()).strip("_"): s for s in board["spaces"]}
    groups: dict[str, set[str]] = {}
    for key, space in spaces.items():
        if space["kind"] == "PROPERTY":
            groups.setdefault(space["group"], set()).add(key)
    values = {"indices": {k: s["index"] for k, s in spaces.items()},
              "prices": {k: s["price"] // 2 for k, s in spaces.items() if s.get("price")},
              "salvage": {k: board["house_cost_by_group"].get(s.get("group"), 0) // 2 for k, s in spaces.items()}}
    audit = data["historical_audit_results"]
    offers = index(data["offers"], "game", "decision_id")
    replays = index(audit["historical_replays"], "game")
    totals: Counter[str] = Counter()
    debts = Debts(data, values, totals)
    roster: list[str] = []
    runs: set[str] = set()
    blocks: dict[int, int] = {}
    for game in range(1, 21):
        label = str(game)
        folder = data["game_map"][label]
        config = json.loads((ROOT / folder / "run_config.json").read_bytes())
        run = config["run_id"]
        require(run not in runs, f"Repeated game {game}")
        runs.add(run)
        match(config, run, **files.document(f"{OCTOBER}/inputs/g{game:02}/config.json"))
        summary = files.document(folder + "/summary.json")
        match(config, run, **summary["run_config"])
        match(summary, run, run_id=run, reason="BANKRUPTCY")
        block, rotation = divmod(game - 1, 4)
        names = cohort_table(game, config, summary, rotation, data["cohort_table"])
        seats = [p["openrouter_model_id"] for p in config["seat_assignment"]]
        if not roster:
            roster = seats
        require(len(set(roster)) == 4 and seats == roster[rotation:] + roster[:rotation]
                and blocks.setdefault(block, config["seed"]) == config["seed"], f"Bad rotation in game {game}")
        events = list(files.journal(folder + "/events.jsonl"))
        events_for(game, run, events, files, replays.pop((game,)))
        for name, report in data["historical_replay_reports"][label].items():
            stored = json.loads((ROOT / folder / f"{name}.json").read_bytes())
            require(stored == report and report["status"] == "passed" and report["run_id"] == run, f"{folder}/{name}")
        totals["events"] += len(events)
        previous: list[Row] = []
        offers_seen = 0
        for i, start, end, emitted in decisions(folder, run, events, files):
            key = start["decision_id"]
            totals["decisions"] += 1
            totals["attempts"] += len(end["attempts"])
            debts.observe(game, folder, i, start, end, emitted)
            if start["decision_type"] == REPLY:
                proposed, = [e for e in previous if e["type"] in ("TRADE_PROPOSED", "TRADE_COUNTERED")]
                response = offers.pop((game, key))
                offer(response, folder, i, start, end, emitted, proposed, groups, names)
                offers_seen += 1
                totals["offers"] += 1
                totals["accept_available"] += response["accept_available"]
            previous = emitted
        require(not debts.pending and offers_seen == sum(e["type"] in ("TRADE_PROPOSED", "TRADE_COUNTERED")
                                                    for e in events), f"Open debt or trade in {run}")
    require(len(set(blocks.values())) == 5 and len(data["game_map"]) == 20, "Unbalanced games")
    require(not offers and not replays, "Unmatched offers or replays")
    debts.finish()
    swap_counts(data)
    files.finish()
    totals.update(quote_and_field_references=files.n_fields, decision_input_bytes=files.decision_bytes)
    match(totals, "Reported denominators", decisions=6989, attempts=8679, events=50918, liquidations=338,
          liquidation_retries=101, liquidation_fallbacks=0, fallbacks=66, offers=920, accept_available=918,
          episodes=188, paid=128, bankrupt=60, declared=56, automatic=4, upper_bound_impossibility=56,
          exhaustive_financing_impossibility=1, legal_payment_witness=3, buildings=30, kept=28,
          sale_available=29, kept_with_sale_available=27, recorded_payable=131,
          required_collateral=16, additional_fields=21, witness_steps=18)
    return totals


if __name__ == "__main__":
    print(json.dumps(census(), indent=2, sort_keys=True))
