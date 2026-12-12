"""Engine-backed one-debt episodes with the archived respondent projection."""
from monopoly_engine.board import SPACE_KEY_BY_INDEX

from .. import study
from ..check_engine import check_payment, command, engine_menu, open_debt


class Position:
    def __init__(self, case, episode_id):
        self.case = case
        self.target, = case["targets"]
        self.history = []
        self.engine, self.opening_events = open_debt(case, episode_id)
        self.initial_decision = self.decision
        prior = "mortgage:" + case["common_pledge"]
        if prior not in engine_menu(self.initial_decision):
            raise ValueError("Unavailable prior pledge")
        self.prior = command(self.engine, prior)
        _, events, _, _ = self.engine.apply_action(self.prior)
        self.opening_events.extend(events)
        check_payment(self.opening_events, case["bill"], False)
        self.state = study.start(case)
        self._check_balances()

    def _check_balances(self):
        payer = self.engine.state.players[0]
        if payer.cash != self.state["cash"] or payer.bankrupt != self.state["declared"]:
            raise ValueError("Engine and independent cash ledger disagree")
        if not payer.bankrupt:
            actual = {SPACE_KEY_BY_INDEX[d.index]: (d.mortgaged, d.houses)
                      for d in self.engine.state.board if d.owner_id == "p1"}
            expected = {d["key"]: (d["key"] in self.state["pledged"],
                                    0 if self.state["sold_house"] else d["houses"])
                        for d in self.case["deeds"]}
            if actual != expected:
                raise ValueError("Engine and independent collateral ledger disagree")

    @property
    def decision(self):
        d = self.engine._pending_decision
        if not d or d["decision_type"] != "LIQUIDATION_DECISION" or d["player_id"] != "p1":
            raise ValueError("No active financing decision")
        return d

    def view(self):
        view = study.prompt(self.case, self.target, self.history, self.state)
        menu = engine_menu(self.decision)
        if set(view["legal_actions"]) != menu or len(view["legal_actions"]) != len(menu):
            raise ValueError("Projected actions differ from the engine menu")
        return view

    def apply(self, action):
        if action not in self.view()["legal_actions"]:
            raise ValueError("Action is absent from the current engine decision")
        move = command(self.engine, action)
        _, events, _, _ = self.engine.apply_action(move)
        self.state = study.step(self.case, self.state, action)
        self.history.append(action)
        self._check_balances()
        check_payment(events, self.case["bill"], self.state["paid"])
        if any(e["type"] == "ACTION_REJECTED" for e in events):
            raise ValueError("Unexpected engine settlement")
        return move, events
