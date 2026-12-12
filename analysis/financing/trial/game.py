"""Engine-backed one-debt episodes with the archived respondent projection."""
from hashlib import sha256
import json

from monopoly_engine.board import SPACE_KEY_BY_INDEX
from monopoly_engine.models import DEFAULT_HOUSES, DEFAULT_STARTING_CASH

from .. import study
from ..check_engine import check_payment, command, engine_menu, open_debt


class Position:
    def __init__(self, case, episode_id):
        self.case = case
        self.target, = case["targets"]
        self.history = []
        self.engine, self.opening_events = open_debt(case, episode_id)
        self.opening_snapshot = self.engine.get_snapshot()
        self.transitions = []
        prior = "mortgage:" + case["common_pledge"]
        if prior not in engine_menu(self.decision):
            raise ValueError("Unavailable prior pledge")
        _, events = self._advance(prior)
        check_payment(self.opening_events + events, case["bill"], False)
        self.state = study.start(case)
        self._check_balances()

    def _advance(self, action):
        decision = self.decision
        move = command(self.engine, action)
        _, events, _, after = self.engine.apply_action(move)
        if not events or after is None or any(e["type"] == "ACTION_REJECTED" for e in events):
            raise ValueError("Unexpected engine settlement")
        self.transitions.append({"decision": decision, "action": move, "events": events, "after": after})
        return move, events

    def commitment(self):
        data = [self.opening_snapshot, self.opening_events, self.transitions, self.pending]
        canonical = json.dumps(data, sort_keys=True, separators=(",", ":"), allow_nan=False)
        return sha256(canonical.encode()).digest()

    def _check_balances(self):
        payer, creditor = self.engine.state.players
        if payer.cash != self.state["cash"] or payer.bankrupt != self.state["declared"]:
            raise ValueError("Engine and independent cash ledger disagree")
        deeds = self.case["deeds"]
        due = self.case["bill"] if self.state["paid"] else 0
        if payer.bankrupt:
            due = self.case["entry_cash"] + sum(d["principal"] for d in deeds if d["key"] in self.state["pledged"])
            if self.state["sold_house"]:
                due += sum(d["houses"] * d["house_sale_value"] for d in deeds)
        if creditor.cash != DEFAULT_STARTING_CASH + due or payer.bankrupt_to != ("p2" if payer.bankrupt else None):
            raise ValueError("Incorrect creditor settlement")
        owner = "p2" if payer.bankrupt else "p1"
        actual = {SPACE_KEY_BY_INDEX[d.index]: (d.owner_id, d.mortgaged, d.houses)
                  for d in self.engine.state.board if d.owner_id is not None}
        expected = {d["key"]: (owner, d["key"] in self.state["pledged"], 0 if self.state["sold_house"] else d["houses"])
                    for d in deeds}
        houses = sum(n for _, _, n in expected.values())
        if actual != expected or self.engine.state.bank.houses_remaining + houses != DEFAULT_HOUSES:
            raise ValueError("Engine and independent collateral ledger disagree")

    @property
    def pending(self):
        # A settled bill can lead directly to an unrelated post-turn decision.
        return self.engine._pending_decision

    @property
    def decision(self):
        d = self.pending
        if not d or d["decision_type"] != "LIQUIDATION_DECISION" or d["player_id"] != "p1":
            raise ValueError("No active financing decision")
        debt = d["liquidation"]
        gap = self.case["bill"] - self.engine.state.players[0].cash
        if (debt["owed_amount"], debt["owed_to_player_id"], debt["reason"], debt["shortfall"]) != (
                self.case["bill"], "p2", "AUDIT_BILL", gap):
            raise ValueError("Engine requested a different obligation")
        return d

    def view(self):
        view = study.prompt(self.case, self.target, self.history, self.state)
        menu = engine_menu(self.decision)
        if set(view["legal_actions"]) != menu or len(view["legal_actions"]) != len(menu):
            raise ValueError("Projected actions differ from the engine menu")
        return view

    def apply(self, action):
        if action not in engine_menu(self.decision):
            raise ValueError("Action is absent from the current engine decision")
        predicted = study.step(self.case, self.state, action)
        move, events = self._advance(action)
        self.state = predicted
        self.history.append(action)
        self._check_balances()
        check_payment(events, self.case["bill"], self.state["paid"])
        return move, events
