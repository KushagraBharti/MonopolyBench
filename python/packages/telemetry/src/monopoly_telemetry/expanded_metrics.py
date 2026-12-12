"""Deterministic downstream measures from the event, action and resolution journals."""
from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Iterable, Iterator
from hashlib import sha256
import json
from pathlib import Path
import statistics
from tempfile import TemporaryDirectory

from .board import Holdings, normalize_space_key
from .research_logs import ResearchLogs, Row, episodes, read_document, read_logs, status_label, trades, write_csv
from .summary import DEFAULT_STARTING_CASH

EXPANDED_METRICS_VERSION = "expanded_game_metrics_v4"


def analyze_saved_game(saved_game_dir: Path, output_dir: Path | None = None) -> Row:
    """Publish a new analysis without replacing or extending an existing report."""
    root = saved_game_dir.resolve()
    run = root / "run" if (root / "run").is_dir() else root
    output = (output_dir or root / "analysis" / "expanded_metrics").resolve()
    if output.exists():
        raise FileExistsError(f"Choose a new --output-dir to preserve {output}")
    logs = read_logs(run)
    summary = read_document(run, "summary.json", logs.hashes)
    output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=output.parent) as directory:
        stage = Path(directory)
        result = write_metrics(logs, summary, stage, source="run" if run != root else ".")
        stage.rename(output)
    return result


def write_metrics(logs: ResearchLogs, summary: Row, output: Path, *, source: str = "run") -> Row:
    """For the full exporter, reuse the same parsed journals and unpublished staging directory."""
    if logs.run_id != summary.get("run_id") or not isinstance(summary.get("players"), dict) or not summary["players"]:
        raise ValueError("Missing roster or inconsistent run summary")
    if logs.events[0]["type"] != "GAME_STARTED" or logs.events[0]["seq"] != 0:
        raise ValueError("Cannot reconstruct balances without the beginning of the game")
    players = summary["players"]
    ids = set(players)
    for i, event in enumerate(logs.events):
        p = event["payload"]
        if event["seq"] != i:
            raise ValueError(f"{event['event_id']}: missing event in cash or ownership history")
        if event["type"] == "GAME_ENDED" and (i != len(logs.events) - 1
                or p.get("winner_player_id") != summary.get("winner_player_id")):
            raise ValueError("Summary and game end differ")
        for field, value in p.items():
            if field.endswith("player_id") and value is not None and value not in ids:
                raise ValueError(f"{event['event_id']}: unknown {field}")
    if any(d.get("player_id") not in ids for d in logs.decisions.values()):
        raise ValueError("Decision outside summary roster")
    board = logs.board
    trades = list(_trades(logs.events))
    auctions = list(_auctions(logs.events, logs.prices))
    mortgages, acquisitions, holdings = _deeds(logs.events, board)
    sales = [(a["property_space"], a["player_id"], a["amount"]) for a in acquisitions if a["method"] == "AUCTION"]
    awards = [(a["property_space"], a["winner_player_id"], a["winning_bid"]) for a in auctions
              if a["winner_player_id"] is not None]
    if sales != awards:
        raise ValueError("Auction purchases and final awards differ")
    cash_ledger, cash = _cash(logs.events, players)
    decisions = list(_decisions(logs))
    events = _event_totals(logs.events, players)
    rows = []
    for player, final in players.items():
        if type(final.get("cash")) is not int or cash[player]["reconstructed_final_cash"] != final["cash"]:
            raise ValueError(f"{player}: cash ledger differs from summary")
        totals = events[player]
        debt = _loan_stats(player, mortgages)
        # The engine emits one interest debit per received bundle. Do not
        # assign that charge to an arbitrary deed or include returned principal.
        debt["mortgage_servicing_cost"] = debt["mortgage_all_payoff_cost"] + totals["mortgage_transfer_interest"]
        rows.append({
            "player_id": player, "winner": player == summary.get("winner_player_id"), "bankrupt": final.get("bankrupt"),
            "final_cash_reported": final["cash"], "final_net_worth_estimate": final.get("net_worth_estimate"),
            **cash[player], **totals, **_trade_stats(player, trades), **_auction_stats(player, auctions),
            **debt, **_purchase_stats(player, acquisitions), **_decision_stats(player, decisions),
            "promise_fulfillment_status": "REQUIRES_JUDGE_LABELS", "deception_status": "REQUIRES_JUDGE_LABELS",
            "optimal_decision_status": "REQUIRES_DECLARED_ORACLE",
        })

    tables = {
        "player_metrics": rows, "trade_episodes": trades, "trade_player_episodes": list(_trade_players(trades)),
        "auction_episodes": auctions, "auction_player_episodes": list(_auction_players(auctions)),
        "property_acquisitions": acquisitions, "mortgage_episodes": mortgages,
        "cash_ledger": cash_ledger, "cash_reason_metrics": _cash_reason_metrics(cash_ledger),
        "decision_metrics": decisions,
    }
    result = {
        "schema_version": EXPANDED_METRICS_VERSION, "run_id": logs.run_id, "source_run_dir": source,
        "observation": "terminal" if logs.events[-1]["type"] == "GAME_ENDED" else "partial",
        "source_status": logs.source_status,
        "closing_deeds": [{"space_index": d.index, "owner_id": d.owner_id, "mortgaged": d.mortgaged,
                           "houses": d.houses, "hotel": d.hotel} for d in holdings.deeds.values()],
        "source_sha256": logs.hashes,
        "board_canonical_sha256": sha256(json.dumps(board, sort_keys=True, separators=(",", ":")).encode()).hexdigest(),
        "counts": {
            "players": len(players), "events": len(logs.events), "actions": len(logs.actions),
            "decision_starts": logs.starts, "resolved_decisions": len(decisions), "trade_episodes": len(trades),
            "auction_episodes": len(auctions), "mortgage_episodes": len(mortgages),
            "cash_reason_rows": len(tables["cash_reason_metrics"]),
            "trade_player_episode_rows": len(tables["trade_player_episodes"]),
            "auction_player_episode_rows": len(tables["auction_player_episodes"]),
            "property_acquisitions": len(acquisitions),
        },
        "player_metrics": rows, "limitations": LIMITS,
    }
    output.mkdir(parents=True, exist_ok=True)
    for name, records in tables.items():
        write_csv(output / f"{name}.csv", records)
    for name, doc in (("summary", result), ("semantic_metric_status", LIMITS)):
        (output / f"{name}.json").write_text(json.dumps(doc, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    (output / "metric_definitions.md").write_text(DEFINITIONS, encoding="utf-8")
    (output / "expanded_metrics_report.md").write_text(_metrics_report(logs, rows), encoding="utf-8")
    return result


def _trades(events: list[Row]) -> Iterator[Row]:
    for i, (thread, stop, revisions) in enumerate(trades(events), 1):
        first, last = thread[0], thread[-1]
        p = first["payload"]
        initiator, other = p["initiator_player_id"], p["counterparty_player_id"]
        offers = thread if stop else thread[:-1]
        final = offers[-1]
        yield {
            "trade_id": f"trade-{i:04d}", "initiator_player_id": initiator, "counterparty_player_id": other,
            "start_event_id": first["event_id"], "start_seq": first["seq"], "start_turn": first["turn_index"],
            "end_event_id": None if stop else last["event_id"], "end_seq": None if stop else last["seq"],
            "end_turn": None if stop else last["turn_index"], "outcome": stop or last["type"].removeprefix("TRADE_"),
            "censored": bool(stop), "counteroffers": len(offers) - 1, "offer_revisions": revisions,
            "back_and_forth_count": len(offers) - 1, "public_exchange_count": len(offers),
            "event_span": None if stop else last["seq"] - first["seq"],
            "turns_to_resolution": None if stop else last["turn_index"] - first["turn_index"],
            "accepted": None if stop else last["type"] == "TRADE_ACCEPTED",
            "initial_offer": p["offer"], "initial_request": p["request"],
            "final_offer_player_id": final["actor"]["player_id"], "final_offer_event_id": final["event_id"],
            "final_offer": final["payload"]["offer"], "final_request": final["payload"]["request"],
        }


def _trade_players(trades: list[Row]) -> Iterator[Row]:
    for trade in trades:
        a, b = trade["initiator_player_id"], trade["counterparty_player_id"]
        for role, player, other in (("INITIATOR", a, b), ("COUNTERPARTY", b, a)):
            yield {"trade_id": trade["trade_id"], "role": role, "player_id": player, "other_player_id": other}


def _trade_stats(player: str, trades: list[Row]) -> Row:
    sent = [t for t in trades if t["initiator_player_id"] == player]
    received = [t for t in trades if t["counterparty_player_id"] == player]
    resolved = [t for t in sent if not t["censored"]]
    accepted = [t for t in sent if t["accepted"]]
    accepted_received = sum(bool(t["accepted"]) for t in received)
    countered = sum(t["counteroffers"] > 0 for t in sent)
    return {
        "trade_proposals_sent": len(sent), "trade_proposals_received": len(received),
        "trade_acceptances_as_initiator": len(accepted), "trade_acceptances_involved": len(accepted) + accepted_received,
        "trade_acceptances_as_counterparty": accepted_received,
        "trade_rejections_as_initiator": sum(t["outcome"] == "REJECTED" for t in sent),
        "trade_countered_episode_count": countered, "trade_censored_sent": len(sent) - len(resolved),
        "trade_censored_received": sum(t["censored"] for t in received),
        "trade_acceptance_rate_as_initiator": _ratio(len(accepted), len(resolved)),
        "trade_acceptance_rate_as_counterparty": _ratio(accepted_received, sum(not t["censored"] for t in received)),
        "trade_counteroffer_incidence": _ratio(sum(t["counteroffers"] > 0 for t in resolved), len(resolved)),
        "mean_trade_counteroffers": _mean(t["counteroffers"] for t in resolved),
        "mean_accepted_trade_counteroffers": _mean(t["counteroffers"] for t in accepted),
        "mean_trade_event_span": _mean(t["event_span"] for t in resolved),
        "max_trade_counteroffers": max((t["counteroffers"] for t in resolved), default=None),
        "max_accepted_trade_counteroffers": max((t["counteroffers"] for t in accepted), default=None),
        "trade_partner_hhi": _hhi(Counter(t["counterparty_player_id"] for t in sent)),
    }


def _auctions(events: list[Row], prices: dict[str, int]) -> Iterator[Row]:
    for i, (thread, stop) in enumerate(episodes(events, "AUCTION_STARTED"), 1):
        first, last = thread[0], thread[-1]
        prop = first["payload"]["property_space"]
        bids: list[Row] = []
        dropouts = []
        for event in thread:
            p = event["payload"]
            if event["type"] == "AUCTION_BID_PLACED":
                bids.append({"player_id": p["bidder_player_id"], "amount": p["bid_amount"],
                             "event_id": event["event_id"], "seq": event["seq"]})
            elif event["type"] == "AUCTION_PLAYER_DROPPED":
                dropouts.append(p["player_id"])
        bidders = {b["player_id"] for b in bids}
        observed = sorted(bidders | set(dropouts))
        end = {} if stop else last["payload"]
        win, amount = end.get("winner_player_id"), end.get("winning_bid")
        if not stop and (win, amount) != ((bids[-1]["player_id"], bids[-1]["amount"]) if bids else (None, None)):
            raise ValueError(f"{last['event_id']}: award differs from final bid")
        price = prices.get(normalize_space_key(prop))
        increments = [b["amount"] - a["amount"] for a, b in zip(bids, bids[1:])]
        yield {
            "auction_id": f"auction-{i:04d}", "property_space": prop,
            "initiator_player_id": first["payload"]["initiator_player_id"], "turn_index": first["turn_index"],
            "start_event_id": first["event_id"], "start_seq": first["seq"],
            "end_event_id": None if stop else last["event_id"], "end_seq": None if stop else last["seq"],
            "winner_player_id": win, "winning_bid": amount, "reason": stop or end["reason"], "censored": bool(stop),
            "observed_eligible_players": observed, "observed_eligible_count": len(observed),
            "participant_count": len(bidders), "bid_count": len(bids), "dropout_count": len(dropouts),
            "dropout_players": dropouts, "bids": bids, "list_price": price, "winning_bid_to_list_ratio": _ratio(amount, price),
            "winning_premium": None if amount is None or price is None else amount - price,
            "mean_bid_increment": _mean(increments), "max_bid_increment": max(increments, default=None),
            "event_span": None if stop else last["seq"] - first["seq"],
        }


def _auction_players(auctions: list[Row]) -> Iterator[Row]:
    for a in auctions:
        for player in a["observed_eligible_players"]:
            bids = [b["amount"] for b in a["bids"] if b["player_id"] == player]
            won = a["winner_player_id"] == player
            yield {
                "auction_id": a["auction_id"], "turn_index": a["turn_index"], "property_space": a["property_space"],
                "player_id": player, "observed_eligible": True, "participated_with_bid": bool(bids), "bid_count": len(bids),
                "first_bid": bids[0] if bids else None, "last_bid": bids[-1] if bids else None,
                "maximum_bid": max(bids, default=None), "dropped_out": player in a["dropout_players"],
                "won": None if a["censored"] else won, "winning_bid": a["winning_bid"] if won else None,
                "list_price": a["list_price"], "winner_bid_to_list_ratio": a["winning_bid_to_list_ratio"] if won else None,
                "auction_reason": a["reason"], "censored": a["censored"],
            }


def _auction_stats(player: str, auctions: list[Row]) -> Row:
    observed = [a for a in auctions if player in a["observed_eligible_players"]]
    participated = [a for a in observed if any(b["player_id"] == player for b in a["bids"])]
    bids = [b["amount"] for a in participated for b in a["bids"] if b["player_id"] == player]
    won = [a for a in observed if a["winner_player_id"] == player]
    closed = sum(not a["censored"] for a in observed)
    closed_bids = sum(not a["censored"] for a in participated)
    return {
        "auction_observed_eligible_count": len(observed), "auction_participation_count": len(participated),
        "auction_participation_rate": _ratio(closed_bids, closed), "auction_censored_observed": len(observed) - closed,
        "auction_dropout_count": sum(player in a["dropout_players"] for a in observed),
        "auction_bid_event_count": len(bids), "mean_auction_bid": _mean(bids),
        "maximum_auction_bid": max(bids, default=None), "auction_win_count": len(won),
        "auction_win_rate_when_observed_eligible": _ratio(len(won), closed),
        "auction_win_rate_when_bid": _ratio(len(won), closed_bids),
        "mean_winning_bid_to_list_ratio": _mean(a["winning_bid_to_list_ratio"] for a in won
                                                if a["winning_bid_to_list_ratio"] is not None),
    }


def _deeds(events: list[Row], board: Row) -> tuple[list[Row], list[Row], Holdings]:
    """Follow each lien across the same deed until a payoff, return to bank or end."""
    holdings = Holdings(board)
    loans: list[Row] = []
    open_by_space: dict[int, Row] = {}
    acquisitions: list[Row] = []
    pending: Row | None = None
    for i, event in enumerate(events):
        kind, p = event["type"], event["payload"]
        who = p.get("player_id")
        reason = p.get("reason")
        index = p.get("space_index")
        eid = event["event_id"]
        if kind in {"PROPERTY_PURCHASED", "PROPERTY_TRANSFERRED", "PROPERTY_MORTGAGED", "PROPERTY_UNMORTGAGED",
                    "HOUSE_BUILT", "HOTEL_BUILT", "HOUSE_SOLD", "HOTEL_SOLD"}:
            if type(index) is not int or index not in holdings.deeds:
                raise ValueError(f"{eid}: missing or unknown deed")
            if kind != "PROPERTY_TRANSFERRED" and not isinstance(who, str):
                raise ValueError(f"{eid}: missing participant")
            if kind.startswith(("HOUSE_", "HOTEL_")) and (
                holdings.deeds[index].owner_id != who or type(p.get("count")) is not int or p["count"] <= 0
            ):
                raise ValueError(f"{eid}: construction count or owner differs")
        if pending:
            if (kind != "CASH_CHANGED" or reason not in {"buy_property", "auction_bid"}
                    or who != pending["player_id"] or p["delta"] != -pending["amount"]):
                raise ValueError(f"{eid}: no matching debit for {pending['event_id']}")
            pending.update(method="BUY" if reason == "buy_property" else "AUCTION", cash_event_id=eid)
            pending = None
        elif kind == "CASH_CHANGED" and reason in {"buy_property", "auction_bid"}:
            raise ValueError(f"{eid}: purchase debit without acquisition")

        if kind in {"PROPERTY_MORTGAGED", "PROPERTY_UNMORTGAGED"}:
            change = events[i - 1]
            credit = change["payload"]
            opening = kind == "PROPERTY_MORTGAGED"
            if (type(p.get("amount")) is not int or p["amount"] <= 0 or change["type"] != "CASH_CHANGED"
                    or credit["reason"] != ("MORTGAGE" if opening else "UNMORTGAGE")
                    or credit["player_id"] != who or credit["delta"] != (p["amount"] if opening else -p["amount"])):
                raise ValueError(f"{eid}: mortgage cash movement differs from recorded amount")
        if kind in {"PROPERTY_PURCHASED", "PROPERTY_TRANSFERRED"}:
            previous = holdings.deeds[index].owner_id
            recipient = p["to_player_id"] if kind == "PROPERTY_TRANSFERRED" else p["player_id"]
            price = p.get("price")
            method: str | None
            if kind == "PROPERTY_TRANSFERRED":
                if (previous is None or p["from_player_id"] != previous or recipient == previous
                        or not isinstance(recipient, str)
                        or p.get("mortgaged", index in open_by_space) is not (index in open_by_space)):
                    raise ValueError(f"{eid}: inconsistent trade transfer")
                method = "TRADE"
            elif type(price) is not int or price < 0 or (previous is not None) != (price == 0) or previous == recipient:
                raise ValueError(f"{eid}: inconsistent sale or creditor transfer")
            else:
                method = "CREDITOR" if price == 0 else None
            record = {"event_id": eid, "seq": event["seq"], "turn_index": event["turn_index"],
                      "player_id": recipient, "from_player_id": previous, "space_index": index,
                      "property_space": holdings.space_key(index), "method": method, "amount": price,
                      "mortgaged": index in open_by_space, "cash_event_id": None}
            acquisitions.append(record)
            if method is None:
                pending = record
            if index in open_by_space:
                loan = open_by_space[index]
                loan["transfer_event_ids"].append(eid)
                loan["holder_player_id"] = recipient
        elif kind == "PROPERTY_MORTGAGED":
            if index in open_by_space or holdings.deeds[index].owner_id != who:
                raise ValueError(f"{eid}: mortgage on an encumbered or unowned deed")
            loan = {
                "mortgage_id": f"mortgage-{len(loans) + 1:04d}", "player_id": who, "space_index": index,
                "mortgage_event_id": eid, "mortgage_seq": event["seq"], "mortgage_turn": event["turn_index"],
                "mortgage_amount": p["amount"], "holder_player_id": who, "transfer_event_ids": [],
                "unmortgage_event_id": None, "unmortgage_player_id": None, "unmortgage_seq": None,
                "unmortgage_turn": None, "unmortgage_amount": None, "duration_turns": None, "financing_cost": None,
                "censored": True, "disposition": "OPEN_AT_RUN_END", "closed_event_id": None,
            }
            loans.append(loan)
            open_by_space[index] = loan
        elif kind == "PROPERTY_UNMORTGAGED":
            if index not in open_by_space or open_by_space[index]["holder_player_id"] != who:
                raise ValueError(f"{eid}: payoff without a matching held mortgage")
            loan = open_by_space.pop(index)
            loan.update(unmortgage_event_id=eid, unmortgage_player_id=who, unmortgage_seq=event["seq"],
                        unmortgage_turn=event["turn_index"], unmortgage_amount=p["amount"],
                        duration_turns=event["turn_index"] - loan["mortgage_turn"],
                        financing_cost=p["amount"] - loan["mortgage_amount"], censored=False,
                        disposition="REPAID", closed_event_id=eid)
        elif kind == "CASH_CHANGED" and reason == "BANKRUPTCY_ASSETS_TO_BANK":
            for deed in holdings.owned(who):
                if deed.index in open_by_space:
                    loan = open_by_space.pop(deed.index)
                    loan.update(holder_player_id=None, disposition="RETURNED_TO_BANK", closed_event_id=eid,
                                duration_turns=event["turn_index"] - loan["mortgage_turn"], censored=False)
        holdings.observe(kind, p)
    if pending:
        raise ValueError(f"{pending['event_id']}: missing purchase debit")
    return loans, acquisitions, holdings


def _loan_stats(player: str, loans: list[Row]) -> Row:
    taken = [m for m in loans if m["player_id"] == player]
    paid = [m for m in loans if m["unmortgage_player_id"] == player]
    cycles = [m for m in paid if not m["transfer_event_ids"]]
    unique = {m["space_index"] for m in taken}
    serviced = unique | {m["space_index"] for m in paid}
    cost = sum(m["financing_cost"] for m in cycles)
    return {
        "mortgage_count": len(taken), "unmortgage_count": len(paid), "mortgage_cycle_count": len(cycles),
        "mortgage_transferred_payoffs": len(paid) - len(cycles),
        "mortgage_open_at_end": sum(m["censored"] and m["holder_player_id"] == player for m in loans),
        "mortgage_returned_to_bank": sum(m["disposition"] == "RETURNED_TO_BANK" for m in taken),
        "mortgage_unique_assets": len(unique), "mortgage_serviced_assets": len(serviced),
        "mortgage_churn_actions_per_asset": _ratio(len(taken) + len(paid), len(serviced)),
        "mortgage_repeat_rate": _ratio(len(taken) - len(unique), len(taken)),
        "mean_mortgage_duration_turns": _mean(m["duration_turns"] for m in cycles),
        "mortgage_financing_cost": cost,
        "mortgage_financing_cost_rate": _ratio(cost, sum(m["mortgage_amount"] for m in cycles)),
        "mortgage_all_payoff_cost": sum(m["financing_cost"] for m in paid),
        "mortgage_all_payoff_spend": sum(m["unmortgage_amount"] for m in paid),
    }


def _purchase_stats(player: str, acquisitions: list[Row]) -> Row:
    received = [a for a in acquisitions if a["player_id"] == player]
    direct = [a for a in received if a["method"] == "BUY"]
    auction = [a for a in received if a["method"] == "AUCTION"]
    return {
        "direct_property_purchase_count": len(direct), "direct_property_purchase_spend": sum(a["amount"] for a in direct),
        "auction_purchase_count": len(auction), "auction_purchase_spend": sum(a["amount"] for a in auction),
        "creditor_transfers_in": sum(a["method"] == "CREDITOR" for a in received),
        "creditor_transfers_out": sum(a["method"] == "CREDITOR" and a["from_player_id"] == player for a in acquisitions),
        "property_transfers_in": sum(a["method"] == "TRADE" for a in received),
        "property_transfers_out": sum(a["method"] == "TRADE" and a["from_player_id"] == player for a in acquisitions),
    }


def _cash(events: list[Row], players: Row) -> tuple[list[Row], dict[str, Row]]:
    # A first persisted snapshot can already include a tax, rent or card payment.
    balances = {k: [DEFAULT_STARTING_CASH] for k in players}
    peaks = {k: DEFAULT_STARTING_CASH for k in players}
    underwater = Counter[str]()
    worst = Counter[str]()
    drawdown = Counter[str]()
    deltas: dict[str, list[int]] = defaultdict(list)
    pending: dict[str, list[Row]] = defaultdict(list)
    recovered: dict[str, list[int]] = defaultdict(list)
    ledger = []
    for event in events:
        if event["type"] != "CASH_CHANGED":
            continue
        p = event["payload"]
        k, delta = p["player_id"], p["delta"]
        if type(delta) is not int:
            raise ValueError(f"{event['event_id']}: invalid cash delta")
        before = balances[k][-1]
        after = before + delta
        deltas[k].append(delta)
        balances[k].append(after)
        peaks[k] = max(peaks[k], after)
        loss = peaks[k] - after
        drawdown[k] = max(drawdown[k], loss)
        underwater[k] = underwater[k] + 1 if loss else 0
        worst[k] = max(worst[k], underwater[k])
        count = len(deltas[k])
        entry = {"event_id": event["event_id"], "seq": event["seq"], "turn_index": event["turn_index"],
                 "player_id": k, "reason": p["reason"], "delta": delta, "cash_before": before, "cash_after": after,
                 "running_peak": peaks[k], "drawdown_from_peak": loss, "player_cash_event": count,
                 "shock": delta <= -200, "events_to_recovery": None, "recovery_event_id": None}
        ledger.append(entry)
        # A new shock starts below all still-unrecovered targets. Each target
        # enters and leaves this stack at most once, including nested drawdowns.
        while pending[k] and pending[k][-1]["cash_before"] <= after:
            shock = pending[k].pop()
            delay = count - shock["player_cash_event"]
            shock.update(events_to_recovery=delay, recovery_event_id=entry["event_id"])
            recovered[k].append(delay)
        if delta <= -200:
            pending[k].append(entry)
    stats = {}
    for k, history in balances.items():
        changes = deltas[k]
        gains = [v for v in changes if v > 0]
        costs = [-v for v in changes if v < 0]
        stats[k] = {
            "initial_cash": history[0], "reconstructed_final_cash": history[-1],
            "cash_inflow": sum(gains), "cash_outflow": sum(costs), "net_cash_flow": sum(changes),
            "cash_change_count": len(changes), "cash_inflow_event_count": len(gains),
            "cash_outflow_event_count": len(costs), "largest_cash_inflow": max(gains, default=None),
            "largest_cash_outflow": max(costs, default=None), "cash_delta_mean": _mean(changes),
            "cash_delta_stdev": _stdev(changes), "cash_mean_absolute_change": _mean(map(abs, changes)),
            "cash_balance_mean": _mean(history), "cash_balance_stdev": _stdev(history),
            "cash_min": min(history), "cash_max": max(history), "cash_max_drawdown": drawdown[k],
            "cash_max_underwater_events": worst[k], "cash_below_500_observations": sum(v < 500 for v in history),
            "cash_below_200_observations": sum(v < 200 for v in history), "cash_at_zero_observations": history.count(0),
            "cash_shocks_200_plus": len(recovered[k]) + len(pending[k]), "cash_shocks_recovered": len(recovered[k]),
            "cash_shocks_censored": len(pending[k]), "mean_events_to_cash_recovery": _mean(recovered[k]),
        }
    return ledger, stats


def _cash_reason_metrics(ledger: list[Row]) -> list[Row]:
    grouped: dict[tuple[str, str], list[int]] = defaultdict(list)
    for entry in ledger:
        grouped[entry["player_id"], entry["reason"]].append(entry["delta"])
    return [{
        "player_id": k, "reason": reason, "event_count": len(deltas),
        "inflow_event_count": sum(d > 0 for d in deltas), "outflow_event_count": sum(d < 0 for d in deltas),
        "gross_inflow": sum(d for d in deltas if d > 0), "gross_outflow": -sum(d for d in deltas if d < 0),
        "net_flow": sum(deltas), "mean_delta": _mean(deltas), "mean_absolute_delta": _mean(map(abs, deltas)),
        "minimum_delta": min(deltas), "maximum_delta": max(deltas),
    } for (k, reason), deltas in sorted(grouped.items())]


def _event_totals(events: list[Row], players: Row) -> dict[str, Row]:
    counts: dict[str, Counter[str]] = defaultdict(Counter)
    paid: dict[str, list[int]] = defaultdict(list)
    received: dict[str, list[int]] = defaultdict(list)
    for event in events:
        kind, p = event["type"], event["payload"]
        if kind == "RENT_PAID":
            paid[p["from_player_id"]].append(p["amount"])
            received[p["to_player_id"]].append(p["amount"])
        elif kind == "CASH_CHANGED" and p["reason"] == "MORTGAGE_INTEREST":
            counts[p["player_id"]]["MORTGAGE_INTEREST"] -= p["delta"]
        elif kind in {"HOUSE_BUILT", "HOTEL_BUILT", "HOUSE_SOLD", "HOTEL_SOLD"}:
            counts[p["player_id"]][kind] += p["count"]
        elif kind in {"SENT_TO_JAIL", "LLM_PUBLIC_MESSAGE", "LLM_PRIVATE_THOUGHT"}:
            counts[p["player_id"]][kind] += 1
    totals = {}
    for k in players:
        c = counts[k]
        built = c["HOUSE_BUILT"] + c["HOTEL_BUILT"]
        sold = c["HOUSE_SOLD"] + c["HOTEL_SOLD"]
        totals[k] = {
            "mortgage_transfer_interest": c["MORTGAGE_INTEREST"],
            "rent_paid": sum(paid[k]), "rent_received": sum(received[k]),
            "rent_net": sum(received[k]) - sum(paid[k]),
            "rent_payment_count": len(paid[k]), "rent_receipt_count": len(received[k]),
            "mean_rent_paid": _mean(paid[k]), "mean_rent_received": _mean(received[k]),
            "maximum_rent_paid": max(paid[k], default=None), "maximum_rent_received": max(received[k], default=None),
            "houses_built": c["HOUSE_BUILT"], "hotels_built": c["HOTEL_BUILT"],
            "houses_sold": c["HOUSE_SOLD"], "hotels_sold": c["HOTEL_SOLD"],
            "building_additions": built, "building_liquidations": sold, "building_churn_ratio": _ratio(sold, built),
            "jail_entries": c["SENT_TO_JAIL"], "public_messages": c["LLM_PUBLIC_MESSAGE"],
            "private_thoughts": c["LLM_PRIVATE_THOUGHT"],
        }
    return totals


def _decisions(logs: ResearchLogs) -> Iterator[Row]:
    for d in logs.decisions.values():
        yield {
            "decision_id": d["decision_id"], "turn_index": d["turn_index"], "player_id": d["player_id"],
            "decision_type": d["decision_type"], "action": d["final_action"]["action"],
            "attempt_count": len(d["attempts"]),
            "invalid_attempts": sum(bool(a.get("validation_errors")) for a in d["attempts"]),
            "retry_used": bool(d.get("retry_used")), "fallback_used": bool(d.get("fallback_used")),
            "latency_ms": d.get("latency_ms"), "applied": d["applied"],
            "optimality_status": "NOT_SCORED_NO_ORACLE",
        }


def _decision_stats(player: str, decisions: list[Row]) -> Row:
    own = [d for d in decisions if d["player_id"] == player]
    actions = Counter(d["action"] for d in own)
    retries = sum(d["retry_used"] for d in own)
    fallbacks = sum(d["fallback_used"] for d in own)
    return {
        "decision_count": len(own), "retry_decisions": retries, "fallback_decisions": fallbacks,
        "invalid_attempts": sum(d["invalid_attempts"] for d in own), "retry_rate": _ratio(retries, len(own)),
        "fallback_rate": _ratio(fallbacks, len(own)), "build_decisions": actions["build_houses_or_hotel"],
        "sell_building_decisions": actions["sell_houses_or_hotel"], "buy_property_decisions": actions["buy_property"],
        "start_auction_decisions": actions["start_auction"], "jail_fine_decisions": actions["pay_jail_fine"],
        "jail_roll_decisions": actions["roll_for_doubles"], "bankruptcy_declarations": actions["declare_bankruptcy"],
    }


def _hhi(counter: Counter[str]) -> float | None:
    total = sum(counter.values())
    return round(sum((n / total) ** 2 for n in counter.values()), 6) if total else None


def _mean(values: Iterable[int | float]) -> float | None:
    items = list(values)
    return round(statistics.fmean(items), 6) if items else None


def _stdev(values: list[int]) -> float | None:
    return round(statistics.pstdev(values), 6) if values else None


def _ratio(numerator: int | None, denominator: int | None) -> float | None:
    return round(numerator / denominator, 6) if numerator is not None and denominator else None


LIMITS: Row = {
    "schema_version": "semantic_metric_status_v1",
    "exact_from_artifacts": [
        "trade proposals, counteroffers and terminal events", "observed auction actions and awards",
        "deed transfers, mortgages and payoffs", "cash movements and recovery",
        "applied actions, retries and deterministic fallbacks",
    ],
    "requires_judge_labels": {
        "promise_fulfillment": "Needs a promise, conditions, deadline and later evidence.",
        "deception": "Requires evidence of a contradiction and strategic intent.",
        "negotiation_quality": "Needs context about leverage, alternatives and outcomes.",
        "long_horizon_agency": "Needs evidence across decisions and phases.",
    },
    "requires_oracle_or_counterfactual": {
        "optimal_decision_rate": "Requires a declared policy or value oracle.",
        "decision_regret": "Requires a validated alternative or value model.",
    },
}

DEFINITIONS = """# Expanded game metrics v4

The source status separates the end event, recorded replay verdict and completion marker. No replay runs here.
Closing deeds project ownership, liens and construction through the last recorded event, even in partial games.

Counts use events and unique resolved decisions with matching applied actions. A null rate has no denominator.

## Trades and auctions

- Each trade starts at a proposal. Counteroffers count back-and-forth moves. Public exchanges count proposal and counters.
  Offer and request columns follow the current author. Revisions compare bundles from the original initiator's side.
  Partner concentration is the sum of squared shares of initiated proposals by counterparty.
- trade_player_episodes.csv gives two roles per trade. The other player is relative to the row player.
  Join on trade_id within the same run to recover terms and outcomes from trade_episodes.csv.
  Count each proposal once in the latter table, even when the counterparty made the last offer.
- Observed auction eligibility means a bid or dropout was recorded. A participant bid at least once.
  The winner is the last high bidder at closure. Premium compares the winning bid to the board's list price.
- Counts retain censored threads. Acceptance, counteroffer incidence, counter depth, participation and win rates
  use closed threads. An unanswered proposal is never coded as a rejection.

## Acquisitions and debt

- Positive purchases require a matching buy or auction debit. Zero-price creditor receipts and trade transfers are separate.
- A mortgage follows the deed. Its closing event is a payoff or a return to the bank. Open debt belongs to its last holder.
  Same-owner cycles require no intervening transfer. Their cost is payoff less principal. All-payoff cost charges this
  difference to the paying holder even when another player originated the loan. Spend includes the returned principal.
  Total servicing cost adds recorded mortgage interest charged on received trade bundles to all-payoff cost.
  Churn divides mortgage and payoff actions by the number of distinct deeds that player serviced.
- Cash starts at the engine's standard opening amount. Count each cash change once, including zero markers.
  Final balances must match the summary. Volatility is population standard deviation across the player's observations.
  Underwater duration counts consecutive balances below the running peak. Drawdown is the largest shortfall from that peak.
- A shock is an outflow of at least 200 game dollars. Recovery counts that player's subsequent cash events until their
  balance first reaches the pre-shock amount. Unrecovered shocks are censored and excluded from the mean delay.
  Rent events describe transfers already present in the cash ledger.
"""


def _metrics_report(logs: ResearchLogs, rows: list[Row]) -> str:
    lines = [
        f"# Expanded game metrics for `{logs.run_id}`", "",
        "Terminal game" if logs.source_status["terminal_game"] else "Partial observation", "",
        status_label(logs.source_status), "",
        "| Player | Trades proposed | Accepted | Auction wins | Same-owner mortgage cycles | Cash max drawdown | Rent net |",
        "|---|---:|---:|---:|---:|---:|---:|",
    ]
    for row in rows:
        lines.append(
            "| {player_id} | {trade_proposals_sent} | {trade_acceptances_as_initiator} | "
            "{auction_win_count} | {mortgage_cycle_count} | {cash_max_drawdown} | {rent_net} |".format(**row)
        )
    lines.extend(["", "## Measures requiring additional evidence", ""])
    for group in ("requires_judge_labels", "requires_oracle_or_counterfactual"):
        for name, explanation in LIMITS[group].items():
            lines.append(f"- `{name}` — {explanation}")
    return "\n".join(lines) + "\n"
