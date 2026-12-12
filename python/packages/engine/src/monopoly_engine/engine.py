from __future__ import annotations

import math
from typing import Any

from .board import (
    GROUP_INDEXES,
    HOUSE_COST_BY_GROUP,
    OWNABLE_KINDS,
    PROPERTY_RENT_TABLES,
    RAILROAD_RENTS,
    SPACE_KEY_BY_INDEX,
    SPACE_INDEX_BY_KEY,
    TAX_AMOUNTS,
    UTILITY_RENT_MULTIPLIER,
    build_board,
    normalize_space_key,
)
from .cards import (
    CARD_CASH_DELTAS,
    CARD_DESTINATIONS,
    CHANCE_CARDS,
    COMMUNITY_CHEST_CARDS,
    NEAREST_SPACES,
    REPAIR_RATES,
)
from .models import (
    AuctionState,
    BankState,
    GameState,
    PlayerState,
    SpaceState,
    TradeBundle,
    TradeExchange,
    TradeThread,
)
from .rng import DeterministicRng

DecisionPoint = dict[str, Any]
Event = dict[str, Any]
StepResult = tuple[GameState, list[Event], DecisionPoint | None, dict[str, Any] | None]

JAIL_FINE = 50
HOUSE_LIMIT = 4
HOTEL_HOUSE_EQUIV = 5
UTILITY_CARD_MULTIPLIER = 10
DEFAULT_MAX_TRADE_EXCHANGES = 20
DEFAULT_MAX_AUCTION_ACTIONS = 200
MAX_TRADE_EXCHANGES_CAP = 200
MAX_AUCTION_ACTIONS_CAP = 1000


def _integer(value: Any) -> bool:
    """JSON Schema integer values exclude booleans and fractional numbers."""
    return type(value) is int or (type(value) is float and value.is_integer())


class Engine:
    def __init__(
        self,
        *,
        seed: int,
        players: list[dict[str, Any]],
        run_id: str,
        max_turns: int | None = 30,
        start_ts_ms: int = 0,
        ts_step_ms: int = 250,
        allow_extra_turns: bool = True,
        max_trade_exchanges: int = DEFAULT_MAX_TRADE_EXCHANGES,
        max_auction_actions: int = DEFAULT_MAX_AUCTION_ACTIONS,
    ) -> None:
        self.run_id = run_id
        self._rng = DeterministicRng(seed)
        self._max_turns = max_turns
        self._start_ts_ms = start_ts_ms
        self._ts_step_ms = ts_step_ms
        self._allow_extra_turns = allow_extra_turns
        self._max_trade_exchanges = min(MAX_TRADE_EXCHANGES_CAP, max(1, int(max_trade_exchanges)))
        self._max_auction_actions = min(MAX_AUCTION_ACTIONS_CAP, max(1, int(max_auction_actions)))
        self._seq = 0
        self._started = False
        self._stop_reason: str | None = None
        self._decision_seq = 0
        self._pending_decision: DecisionPoint | None = None
        self._pending_turn: dict[str, Any] | None = None
        self._pending_payment: dict[str, Any] | None = None
        self._debt_continuation: dict[str, Any] | None = None
        self._applied_decision_ids: set[str] = set()
        self.state = create_initial_state(run_id, seed, players)
        self._jail_index = next(
            (space.index for space in self.state.board if space.kind == "JAIL"),
            10,
        )
        self._chance_deck = self._rng.shuffle(CHANCE_CARDS)
        self._community_chest_deck = self._rng.shuffle(COMMUNITY_CHEST_CARDS)
        self._jail_card_sources: dict[str, list[str]] = {
            player.player_id: [] for player in self.state.players
        }

    def request_stop(self, reason: str = "STOPPED") -> None:
        self._stop_reason = reason

    @property
    def event_count(self) -> int:
        return self._seq

    @property
    def action_count(self) -> int:
        return len(self._applied_decision_ids)

    def is_game_over(self) -> bool:
        return self.state.phase == "GAME_OVER"

    def get_snapshot(self) -> dict[str, Any]:
        return self.state.to_snapshot()

    def advance_until_decision(self, max_steps: int = 1) -> StepResult:
        events: list[Event] = []
        if max_steps <= 0 or self.is_game_over():
            return self.state, events, self._pending_decision, None
        decision = self._advance(events, max_steps)
        return self.state, events, decision, self.get_snapshot()

    def _advance(self, events: list[Event], max_steps: int) -> DecisionPoint | None:
        """Append transitions directly so replay need not build unused step snapshots."""
        if not self._started:
            events.append(self._build_event("GAME_STARTED", self._actor_engine(), {}, turn_index=0))
            self._started = True
        if self._stop_reason is not None:
            # An operator can end play between an action and its follow-up menu.
            # Keep the request event, but never require a fabricated response.
            self._pending_decision = None
            self._pending_turn = None
        if self._pending_decision is not None or self.is_game_over():
            return self._pending_decision
        if self._should_end_game():
            self._finish_game(events)
            return None
        for _ in range(max_steps):
            self._run_turn(events)
            if self._pending_decision is not None:
                return self._pending_decision
            if self._should_end_game():
                self._finish_game(events)
                break
        return None

    def _request_decision(
        self,
        decision: DecisionPoint,
        events: list[Event],
        *,
        rolled_double: bool = False,
        space_index: int | None = None,
    ) -> DecisionPoint:
        # The menu already contains its historical pre-activation board. Only the
        # returned step snapshot should reflect the newly active decision phase.
        self.state.phase = "AWAITING_DECISION"
        self._pending_decision = decision
        self._pending_turn = {"rolled_double": rolled_double, "space_index": space_index}
        events.append(
            self._build_event(
                "LLM_DECISION_REQUESTED",
                self._actor_engine(),
                {
                    "decision_id": decision["decision_id"],
                    "player_id": decision["player_id"],
                    "decision_type": decision["decision_type"],
                },
                turn_index=self.state.turn_index,
            )
        )
        return decision

    def apply_action(
        self,
        action: dict[str, Any],
        *,
        decision_meta: dict[str, Any] | None = None,
    ) -> StepResult:
        events: list[Event] = []
        decision = self._apply_action(action, events, decision_meta=decision_meta)
        return self.state, events, decision, self.get_snapshot()

    def _apply_action(
        self,
        action: dict[str, Any],
        events: list[Event],
        *,
        decision_meta: dict[str, Any] | None,
    ) -> DecisionPoint | None:
        decision_id = action.get("decision_id")
        if isinstance(decision_id, str) and decision_id in self._applied_decision_ids:
            raise ValueError("Decision id already applied.")
        if self._pending_decision is None or self._pending_turn is None:
            raise ValueError("No pending decision to apply.")

        decision = self._pending_decision
        errors = self.validate_action_for_decision(action, decision)
        if errors:
            raise ValueError(errors[0])
        self._applied_decision_ids.add(decision["decision_id"])

        pending_turn = self._pending_turn
        player_id = decision["player_id"]
        meta_valid = True
        meta_error = None
        if decision_meta is not None:
            meta_valid = bool(decision_meta.get("valid", True))
            meta_error = decision_meta.get("error")
        events.append(
            self._build_event(
                "LLM_DECISION_RESPONSE",
                self._actor_player(player_id),
                {
                    "decision_id": decision["decision_id"],
                    "player_id": player_id,
                    "action_name": action["action"],
                    "valid": meta_valid,
                    "error": meta_error,
                },
                turn_index=self.state.turn_index,
            )
        )

        for field, event_type, key in (
            ("public_message", "LLM_PUBLIC_MESSAGE", "message"),
            ("private_thought", "LLM_PRIVATE_THOUGHT", "thought"),
        ):
            if field in action:
                events.append(
                    self._build_event(
                        event_type,
                        self._actor_player(player_id),
                        {"player_id": player_id, key: action[field], "decision_id": decision["decision_id"]},
                        turn_index=self.state.turn_index,
                    )
                )

        action_name = action["action"]
        player = self._find_player(player_id)
        if player is None:
            raise ValueError(f"Unknown player for decision: {player_id}")

        decision_type = decision.get("decision_type")
        self._pending_decision = None
        self._pending_turn = None

        rolled_double = bool(pending_turn.get("rolled_double"))
        if decision_type == "BUY_OR_AUCTION_DECISION":
            space_index = int(pending_turn["space_index"])
            if action_name == "buy_property":
                self._apply_property_purchase(player, self.state.board[space_index], events)
            elif action_name == "start_auction":
                self._start_auction(player, space_index, events, rolled_double=rolled_double)
            else:
                raise ValueError(f"Unsupported action: {action_name}")
            if self._pending_decision is None:
                self._maybe_start_post_turn_decision(events, player, rolled_double=rolled_double)

        elif decision_type == "JAIL_DECISION":
            self._apply_jail_action(player, action_name, events)

        elif decision_type == "AUCTION_BID_DECISION":
            auction = self.state.auction
            if auction is None:
                raise ValueError("No active auction for decision.")
            if action_name == "bid_auction":
                self._apply_auction_bid(player, auction, int(action["args"]["bid_amount"]), events)
            elif action_name == "drop_out":
                self._apply_auction_drop_out(player, auction, events)
            else:
                raise ValueError(f"Unsupported action: {action_name}")
            if self.state.auction is not None:
                self.state.active_player_id = auction.active_bidders_player_ids[auction.current_bidder_index]
                self._request_decision(self._build_auction_bid_decision(auction), events)

        elif decision_type == "TRADE_RESPONSE_DECISION":
            trade = self.state.trade
            if trade is None:
                raise ValueError("No active trade for decision.")
            if action_name == "counter_trade":
                self._apply_trade_counter(player, trade, action, events)
            else:
                if action_name == "accept_trade":
                    self._apply_trade_accept(trade, events)
                elif action_name == "reject_trade":
                    events.append(
                        self._build_event(
                            "TRADE_REJECTED",
                            self._actor_player(player_id),
                            self._trade_event_payload(trade),
                            turn_index=self.state.turn_index,
                        )
                    )
                else:
                    raise ValueError(f"Unsupported action: {action_name}")
                self.state.trade = None
                self._resume_post_turn_after_trade(trade, events)

        elif decision_type == "POST_TURN_ACTION_DECISION":
            if action_name == "end_turn":
                self._end_turn(
                    events,
                    player,
                    allow_extra_turn=rolled_double and not player.bankrupt and not player.in_jail,
                )
            elif action_name == "propose_trade":
                self._start_trade(player, action, events, rolled_double=rolled_double)
            else:
                self._apply_property_action(player, action, events)
                self._maybe_start_post_turn_decision(events, player, rolled_double=rolled_double)

        elif decision_type == "LIQUIDATION_DECISION":
            if self._pending_payment is None:
                raise ValueError("Missing pending payment context for liquidation.")
            if action_name == "declare_bankruptcy":
                creditor_id = self._pending_payment["payment"]["to_player_id"]
                creditor = self._find_player(creditor_id) if creditor_id else None
                self._handle_bankruptcy(player, creditor, events, turn_index=self.state.turn_index)
                self._pending_payment = None
                self._continue_after_debt(player, events)
            else:
                self._apply_property_action(player, action, events)
                self._resolve_pending_payment(player, events, turn_index=self.state.turn_index)
        else:
            raise ValueError(f"Unsupported decision type: {decision_type}")

        if self._pending_decision is None and self._should_end_game():
            self._finish_game(events)
        return self._pending_decision

    def _apply_property_action(
        self, player: PlayerState, action: dict[str, Any], events: list[Event],
    ) -> None:
        action_name = action["action"]
        if action_name == "mortgage_property":
            self._apply_mortgage(player, action, events)
        elif action_name == "unmortgage_property":
            self._apply_unmortgage(player, action, events)
        elif action_name in {"build_houses_or_hotel", "sell_houses_or_hotel"}:
            self._apply_building_plan(player, action, events)
        else:
            raise ValueError(f"Unsupported action: {action_name}")

    def _apply_jail_action(self, player: PlayerState, action: str, events: list[Event]) -> None:
        turn_index = self.state.turn_index
        if action == "roll_for_doubles":
            d1, d2 = self._roll_dice(player, events)
            if d1 == d2:
                player.in_jail = False
                player.jail_turns = 0
                player.doubles_count = 0
                # Doubles used to leave jail do not grant another turn.
                self._move_after_dice(player, d1 + d2, events, rolled_double=False)
                return
            player.jail_turns += 1
            if player.jail_turns < 3:
                self._end_turn(events, player, allow_extra_turn=False)
                return
            # Preserve this roll while financing the forced third-attempt fine.
            self._debt_continuation = {"kind": "jail", "steps": d1 + d2}
            payment = self._build_payment_entry(JAIL_FINE, None, "JAIL_FINE", kind="JAIL")
            debt = self._request_payment(player, payment, events, turn_index=turn_index, rolled_double=False)
            if debt is not None:
                self._request_decision(debt, events)
            else:
                self._continue_after_debt(player, events)
            return
        if action == "pay_jail_fine":
            self._apply_cash_delta(player, -JAIL_FINE, "JAIL_FINE", events, turn_index=turn_index)
        elif action == "use_get_out_of_jail_card":
            player.get_out_of_jail_cards -= 1
            self._return_jail_card(player)
        else:
            raise ValueError(f"Unsupported action: {action}")
        player.in_jail = False
        player.jail_turns = 0
        self._roll_and_move(player, events)

    def build_summary(self) -> dict[str, Any]:
        winner_id = self._determine_winner()
        return {
            "run_id": self.run_id,
            "winner_player_id": winner_id,
            "turn_count": self.state.turn_index,
            "reason": self._stop_reason or "TURN_LIMIT",
        }

    def _run_turn(self, events: list[Event]) -> None:
        player = self._current_player()
        if player.bankrupt:
            self.state.active_player_id = self._next_active_player_id(player.player_id)
            return

        self.state.phase = "START_TURN"
        self.state.active_player_id = player.player_id
        events.append(self._build_event("TURN_STARTED", self._actor_engine(), {}, turn_index=self.state.turn_index))
        if not player.in_jail:
            self._roll_and_move(player, events)
        elif player.jail_turns >= 3 and player.cash < JAIL_FINE:
            self._handle_bankruptcy(player, None, events, turn_index=self.state.turn_index)
            player.in_jail = False
            player.jail_turns = 0
            self._end_turn(events, player, allow_extra_turn=False)
        else:
            self._request_decision(self._build_jail_decision(player), events)

    def _send_player_to_jail(
        self,
        player: PlayerState,
        events: list[Event],
        *,
        reason: str,
        turn_index: int,
    ) -> None:
        from_pos = player.position
        player.position = self._jail_index
        player.in_jail = True
        player.jail_turns = 0
        player.doubles_count = 0
        if from_pos != self._jail_index:
            events.append(
                self._build_event(
                    "PLAYER_MOVED",
                    self._actor_player(player.player_id),
                    {"from": from_pos, "to": self._jail_index, "passed_go": False},
                    turn_index=turn_index,
                )
            )
        events.append(
            self._build_event(
                "SENT_TO_JAIL",
                self._actor_player(player.player_id),
                {"player_id": player.player_id, "reason": reason},
                turn_index=turn_index,
            )
        )

    def _roll_dice(self, player: PlayerState, events: list[Event]) -> tuple[int, int]:
        d1, d2 = self._rng.roll_dice()
        self.state.phase = "RESOLVING_MOVE"
        events.append(
            self._build_event(
                "DICE_ROLLED",
                self._actor_player(player.player_id),
                {"d1": d1, "d2": d2, "is_double": d1 == d2},
                turn_index=self.state.turn_index,
            )
        )
        return d1, d2

    def _roll_and_move(self, player: PlayerState, events: list[Event]) -> None:
        d1, d2 = self._roll_dice(player, events)
        rolled_double = d1 == d2 and self._allow_extra_turns
        player.doubles_count = player.doubles_count + 1 if rolled_double else 0
        if player.doubles_count >= 3:
            self._send_player_to_jail(player, events, reason="THREE_DOUBLES", turn_index=self.state.turn_index)
            self._end_turn(events, player, allow_extra_turn=False)
            return
        self._move_after_dice(player, d1 + d2, events, rolled_double=rolled_double)

    def _move_after_dice(
        self,
        player: PlayerState,
        steps: int,
        events: list[Event],
        *,
        rolled_double: bool,
    ) -> DecisionPoint | None:
        turn_index = self.state.turn_index
        target = self._move_player_no_resolve(
            player, player.position + steps, events, turn_index=turn_index, collect_go=True,
        )
        decision, space_index = self._resolve_landing(
            player, self.state.board[target], steps, events, turn_index=turn_index, rolled_double=rolled_double,
        )
        if decision is not None:
            return self._request_decision(
                decision, events, rolled_double=rolled_double, space_index=space_index,
            )
        return self._maybe_start_post_turn_decision(events, player, rolled_double=rolled_double)

    def _resolve_landing(
        self,
        player: PlayerState,
        space: SpaceState,
        dice_total: int,
        events: list[Event],
        *,
        turn_index: int,
        rolled_double: bool,
    ) -> tuple[DecisionPoint | None, int | None]:
        if space.kind in {"CHANCE", "COMMUNITY_CHEST"}:
            return self._draw_card(
                space.kind, player, events, turn_index=turn_index, rolled_double=rolled_double,
            )
        if space.kind in OWNABLE_KINDS:
            if space.owner_id is None:
                self.state.phase = "AWAITING_DECISION"
                return self._build_buy_or_auction_decision(player, space), space.index
            if space.owner_id == player.player_id:
                return None, None
            owner = self._find_player(space.owner_id)
            if owner is None or owner.bankrupt or space.mortgaged:
                return None, None
            rent = self._calculate_rent(space, owner, dice_total)
            if rent > 0:
                decision = self._pay_rent(
                    player,
                    owner,
                    rent,
                    space.index,
                    events,
                    turn_index=turn_index,
                    rolled_double=rolled_double,
                )
                if decision is not None:
                    return decision, space.index
            return None, None
        if space.kind == "TAX":
            amount = TAX_AMOUNTS.get(space.index, 0)
            if amount > 0:
                reason = "TAX_INCOME" if space.index == 4 else "TAX_LUXURY"
                decision = self._pay_tax(
                    player,
                    amount,
                    reason,
                    events,
                    turn_index=turn_index,
                    rolled_double=rolled_double,
                )
                if decision is not None:
                    return decision, space.index
            return None, None
        if space.kind == "GO_TO_JAIL":
            self._send_player_to_jail(
                player,
                events,
                reason="GO_TO_JAIL",
                turn_index=turn_index,
            )
        return None, None

    def _draw_card(
        self,
        deck_type: str,
        player: PlayerState,
        events: list[Event],
        *,
        turn_index: int,
        rolled_double: bool,
    ) -> tuple[DecisionPoint | None, int | None]:
        deck = self._chance_deck if deck_type == "CHANCE" else self._community_chest_deck
        if not deck:
            return None, None
        card_id = deck.pop(0)
        events.append(
            self._build_event(
                "CARD_DRAWN",
                self._actor_player(player.player_id),
                {"deck_type": deck_type, "card_id": card_id},
                turn_index=turn_index,
            )
        )
        if card_id == "GET_OUT_OF_JAIL_FREE":
            player.get_out_of_jail_cards += 1
            self._jail_card_sources.setdefault(player.player_id, []).append(deck_type)
            return None, None
        decision, decision_space_index = self._apply_card_effect(
            deck_type,
            card_id,
            player,
            events,
            turn_index=turn_index,
            rolled_double=rolled_double,
        )
        deck.append(card_id)
        return decision, decision_space_index

    def _apply_card_effect(
        self,
        deck_type: str,
        card_id: str,
        player: PlayerState,
        events: list[Event],
        *,
        turn_index: int,
        rolled_double: bool,
    ) -> tuple[DecisionPoint | None, int | None]:
        if card_id in CARD_DESTINATIONS:
            return self._move_player_to(
                player, SPACE_INDEX_BY_KEY[CARD_DESTINATIONS[card_id]], events,
                turn_index=turn_index, collect_go=True, rolled_double=rolled_double,
            )
        if card_id == "GO_BACK_3_SPACES":
            return self._move_player_to(
                player, player.position - 3, events,
                turn_index=turn_index, collect_go=False, rolled_double=rolled_double,
            )
        if card_id == "GO_TO_JAIL":
            self._send_player_to_jail(player, events, reason=f"{deck_type}_CARD", turn_index=turn_index)
            return None, None
        if card_id in NEAREST_SPACES:
            return self._nearest_card_landing(
                NEAREST_SPACES[card_id], player, events, turn_index=turn_index, rolled_double=rolled_double,
            )
        if card_id == "BIRTHDAY_COLLECT_10_FROM_EACH_PLAYER":
            self._debt_continuation = {
                "kind": "birthday",
                "recipient": player.player_id,
                "rolled_double": rolled_double,
                "payers": [
                    other.player_id for other in self.state.players
                    if other.player_id != player.player_id and not other.bankrupt
                ],
            }
            return self._collect_birthday(events), None
        if card_id == "ELECTED_CHAIRMAN_PAY_EACH_PLAYER_50":
            payments = [
                self._build_payment_entry(50, other.player_id, card_id, kind="CARD")
                for other in self.state.players
                if other.player_id != player.player_id and not other.bankrupt
            ]
        else:
            delta = CARD_CASH_DELTAS.get(card_id, 0)
            if card_id in REPAIR_RATES:
                delta = -self._repairs_cost(player.player_id, *REPAIR_RATES[card_id])
            if delta >= 0:
                if delta:
                    self._apply_cash_delta(player, delta, card_id, events, turn_index=turn_index)
                return None, None
            payments = [self._build_payment_entry(-delta, None, card_id, kind="CARD")]
        decision = self._process_payment_queue(
            player, payments, events, turn_index=turn_index, rolled_double=rolled_double,
        )
        return (decision, player.position) if decision else (None, None)

    def _nearest_card_landing(
        self,
        kind: str,
        player: PlayerState,
        events: list[Event],
        *,
        turn_index: int,
        rolled_double: bool,
    ) -> tuple[DecisionPoint | None, int | None]:
        target = self._find_next_index(player.position, kind)
        space = self.state.board[target]
        self._move_player_no_resolve(player, target, events, turn_index=turn_index, collect_go=True)
        if space.owner_id is None or space.owner_id == player.player_id or space.mortgaged:
            return self._resolve_landing(
                player, space, 0, events, turn_index=turn_index, rolled_double=rolled_double,
            )
        owner = self._find_player(space.owner_id)
        if owner is None or owner.bankrupt:
            return None, None
        if kind == "UTILITY":
            d1, d2 = self._rng.roll_dice()
            events.append(
                self._build_event(
                    "DICE_ROLLED",
                    self._actor_player(player.player_id),
                    {"d1": d1, "d2": d2, "is_double": d1 == d2, "reason": "CARD_UTILITY_RENT"},
                    turn_index=turn_index,
                )
            )
            rent = (d1 + d2) * UTILITY_CARD_MULTIPLIER
        else:
            rent = self._calculate_rent(space, owner, 0) * 2
        decision = self._pay_rent(
            player, owner, rent, target, events, turn_index=turn_index, rolled_double=rolled_double,
        )
        return (decision, target) if decision else (None, None)

    def _move_player_to(
        self,
        player: PlayerState,
        target_index: int,
        events: list[Event],
        *,
        turn_index: int,
        collect_go: bool,
        rolled_double: bool,
    ) -> tuple[DecisionPoint | None, int | None]:
        target = self._move_player_no_resolve(
            player,
            target_index,
            events,
            turn_index=turn_index,
            collect_go=collect_go,
        )
        space = self.state.board[target]
        return self._resolve_landing(
            player,
            space,
            0,
            events,
            turn_index=turn_index,
            rolled_double=rolled_double,
        )

    def _move_player_no_resolve(
        self,
        player: PlayerState,
        target_index: int,
        events: list[Event],
        *,
        turn_index: int,
        collect_go: bool,
    ) -> int:
        from_pos = player.position
        board_size = len(self.state.board)
        target = target_index % board_size
        passed_go = collect_go and target < from_pos
        player.position = target
        events.append(
            self._build_event(
                "PLAYER_MOVED",
                self._actor_player(player.player_id),
                {"from": from_pos, "to": target, "passed_go": passed_go},
                turn_index=turn_index,
            )
        )
        if passed_go:
            self._apply_cash_delta(player, 200, "PASS_GO", events, turn_index=turn_index)
        return target

    def _find_next_index(self, start_index: int, kind: str) -> int:
        board_size = len(self.state.board)
        for offset in range(1, board_size + 1):
            idx = (start_index + offset) % board_size
            if self.state.board[idx].kind == kind:
                return idx
        return start_index

    def _repairs_cost(self, player_id: str, house_cost: int, hotel_cost: int) -> int:
        houses = 0
        hotels = 0
        for space in self.state.board:
            if space.owner_id != player_id:
                continue
            houses += int(space.houses)
            if space.hotel:
                hotels += 1
        return (houses * house_cost) + (hotels * hotel_cost)

    def _return_jail_card(self, player: PlayerState) -> None:
        sources = self._jail_card_sources.get(player.player_id, [])
        deck_type = sources.pop(0) if sources else "CHANCE"
        deck = self._chance_deck if deck_type == "CHANCE" else self._community_chest_deck
        deck.append("GET_OUT_OF_JAIL_FREE")

    def _build_decision(
        self,
        player_id: str,
        decision_type: str,
        legal_actions: list[dict[str, Any]],
        **context: dict[str, Any],
    ) -> DecisionPoint:
        decision_id = f"{self.run_id}-dec-{self._decision_seq:06d}"
        self._decision_seq += 1
        return {
            "schema_version": "v1",
            "run_id": self.run_id,
            "decision_id": decision_id,
            "turn_index": self.state.turn_index,
            "player_id": player_id,
            "decision_type": decision_type,
            "state": self.get_snapshot(),
            **context,
            "legal_actions": legal_actions,
        }

    def _build_buy_or_auction_decision(self, player: PlayerState, space: SpaceState) -> DecisionPoint:
        legal_actions: list[dict[str, Any]] = []
        if space.price is not None and player.cash >= space.price:
            legal_actions.append(self._build_space_action("buy_property", highlight=[space.index]))
        legal_actions.append(self._build_space_action("start_auction"))
        return self._build_decision(player.player_id, "BUY_OR_AUCTION_DECISION", legal_actions)

    def _build_auction_bid_decision(self, auction: AuctionState) -> DecisionPoint:
        legal_actions: list[dict[str, Any]] = [
            self._build_space_action(
                "bid_auction",
                args_schema=self._args_schema_bid_amount(),
            ),
            self._build_space_action("drop_out"),
        ]
        return self._build_decision(
            auction.current_bidder or auction.initiator_player_id, "AUCTION_BID_DECISION", legal_actions,
        )

    def _build_jail_decision(self, player: PlayerState) -> DecisionPoint:
        legal_actions: list[dict[str, Any]] = []
        if player.cash >= JAIL_FINE:
            legal_actions.append(self._build_space_action("pay_jail_fine"))
        if player.jail_turns < 3:
            legal_actions.append(self._build_space_action("roll_for_doubles"))
            if player.get_out_of_jail_cards > 0:
                legal_actions.append(self._build_space_action("use_get_out_of_jail_card"))
        return self._build_decision(player.player_id, "JAIL_DECISION", legal_actions)

    def _build_post_turn_action_decision(self, player: PlayerState) -> DecisionPoint:
        options = self._compute_post_turn_options(player)
        options["max_trade_exchanges"] = self._max_trade_exchanges
        legal_actions: list[dict[str, Any]] = [
            self._build_space_action("end_turn"),
        ]
        if options["can_trade_with"]:
            legal_actions.append(
                self._build_space_action(
                    "propose_trade",
                    args_schema=self._args_schema_trade_offer(include_to_player=True),
                )
            )
        legal_actions.extend(self._property_actions(options))
        return self._build_decision(
            player.player_id, "POST_TURN_ACTION_DECISION", legal_actions, post_turn={"options": options},
        )

    def _build_liquidation_decision(
        self,
        player: PlayerState,
        payment: dict[str, Any],
        *,
        options: dict[str, list[int]],
    ) -> DecisionPoint:
        legal_actions = self._property_actions(options)
        legal_actions.append(self._build_space_action("declare_bankruptcy"))
        owed_amount = int(payment.get("amount", 0))
        return self._build_decision(
            player.player_id, "LIQUIDATION_DECISION", legal_actions,
            liquidation={
                "owed_amount": owed_amount,
                "owed_to_player_id": payment.get("to_player_id"),
                "reason": payment.get("reason"),
                "shortfall": max(owed_amount - player.cash, 0),
                "options": options,
            },
        )

    def _property_actions(self, options: dict[str, Any]) -> list[dict[str, Any]]:
        # This order is part of the model's legal-action menu.
        actions = []
        if options["mortgageable_space_indices"]:
            actions.append(self._build_space_action("mortgage_property", args_schema=self._args_schema_space_key()))
        if options.get("unmortgageable_space_indices"):
            actions.append(self._build_space_action("unmortgage_property", args_schema=self._args_schema_space_key()))
        if options.get("buildable_space_indices"):
            actions.append(self._build_space_action(
                "build_houses_or_hotel", args_schema=self._args_schema_plan("build_plan"),
            ))
        if options["sellable_building_space_indices"]:
            actions.append(self._build_space_action(
                "sell_houses_or_hotel", args_schema=self._args_schema_plan("sell_plan"),
            ))
        return actions

    def _compute_post_turn_options(self, player: PlayerState) -> dict[str, Any]:
        mortgageable, unmortgageable = self._mortgage_options(player)
        buildable, sellable = self._building_options(player)
        return {
            "can_trade_with": [
                other.player_id
                for other in self.state.players
                if other.player_id != player.player_id and not other.bankrupt
            ],
            "mortgageable_space_indices": mortgageable,
            "unmortgageable_space_indices": unmortgageable,
            "buildable_space_indices": buildable,
            "sellable_building_space_indices": sellable,
        }

    def _compute_liquidation_options(self, player: PlayerState) -> dict[str, list[int]]:
        mortgageable, _ = self._mortgage_options(player)
        _, sellable = self._building_options(player)
        return {
            "mortgageable_space_indices": mortgageable,
            "sellable_building_space_indices": sellable,
        }

    def _maybe_start_post_turn_decision(
        self,
        events: list[Event],
        player: PlayerState,
        *,
        rolled_double: bool,
    ) -> DecisionPoint | None:
        if player.bankrupt or player.in_jail:
            self._end_turn(events, player, allow_extra_turn=False)
            return None
        return self._request_decision(
            self._build_post_turn_action_decision(player), events, rolled_double=rolled_double,
        )

    def _auction_bidders_in_order(self, start_after_id: str) -> list[str]:
        if not self.state.players:
            return []
        try:
            start_index = next(
                idx for idx, candidate in enumerate(self.state.players) if candidate.player_id == start_after_id
            )
        except StopIteration:
            start_index = -1
        ordered: list[str] = []
        for offset in range(1, len(self.state.players) + 1):
            candidate = self.state.players[(start_index + offset) % len(self.state.players)]
            if candidate.bankrupt:
                continue
            ordered.append(candidate.player_id)
        return ordered

    def _start_auction(
        self,
        player: PlayerState,
        space_index: int,
        events: list[Event],
        *,
        rolled_double: bool,
    ) -> DecisionPoint | None:
        space = self.state.board[space_index]
        if space.owner_id is not None or space.kind not in OWNABLE_KINDS:
            return None
        property_space_key = SPACE_KEY_BY_INDEX.get(space.index) or normalize_space_key(space.name)
        bidders = self._auction_bidders_in_order(player.player_id)
        if not bidders:
            return None
        auction = AuctionState(
            property_space_key=property_space_key,
            property_space_index=space.index,
            current_high_bid=0,
            current_leader_player_id=None,
            active_bidders_player_ids=bidders,
            current_bidder_index=0,
            initiator_player_id=player.player_id,
            turn_owner_player_id=player.player_id,
            rolled_double=rolled_double,
            action_count=0,
            history=[],
        )
        self.state.auction = auction
        current_bidder = auction.active_bidders_player_ids[auction.current_bidder_index]
        self.state.active_player_id = current_bidder
        self.state.phase = "AWAITING_DECISION"
        events.append(
            self._build_event(
                "AUCTION_STARTED",
                self._actor_engine(),
                {
                    "property_space": property_space_key,
                    "initiator_player_id": player.player_id,
                },
                turn_index=self.state.turn_index,
            )
        )
        return self._request_decision(self._build_auction_bid_decision(auction), events)

    def _apply_auction_bid(
        self,
        player: PlayerState,
        auction: AuctionState,
        bid_amount: int,
        events: list[Event],
    ) -> None:
        auction.action_count += 1
        auction.current_high_bid = bid_amount
        auction.current_leader_player_id = player.player_id
        auction.history.append(
            {
                "index": auction.action_count,
                "action": "BID",
                "player_id": player.player_id,
                "bid_amount": int(bid_amount),
            }
        )
        events.append(
            self._build_event(
                "AUCTION_BID_PLACED",
                self._actor_player(player.player_id),
                {
                    "property_space": auction.property_space_key,
                    "bidder_player_id": player.player_id,
                    "bid_amount": bid_amount,
                },
                turn_index=self.state.turn_index,
            )
        )
        if auction.active_bidders_player_ids:
            auction.current_bidder_index = (auction.current_bidder_index + 1) % len(
                auction.active_bidders_player_ids
            )
        self._maybe_finish_auction(auction, events)

    def _apply_auction_drop_out(
        self,
        player: PlayerState,
        auction: AuctionState,
        events: list[Event],
    ) -> None:
        if not auction.active_bidders_player_ids:
            return
        auction.action_count += 1
        dropped = auction.active_bidders_player_ids.pop(auction.current_bidder_index)
        auction.history.append(
            {
                "index": auction.action_count,
                "action": "DROP_OUT",
                "player_id": dropped,
            }
        )
        events.append(
            self._build_event(
                "AUCTION_PLAYER_DROPPED",
                self._actor_player(player.player_id),
                {
                    "property_space": auction.property_space_key,
                    "player_id": dropped,
                },
                turn_index=self.state.turn_index,
            )
        )
        if auction.active_bidders_player_ids:
            if auction.current_bidder_index >= len(auction.active_bidders_player_ids):
                auction.current_bidder_index = 0
        self._maybe_finish_auction(auction, events)

    def _maybe_finish_auction(self, auction: AuctionState, events: list[Event]) -> None:
        if len(auction.active_bidders_player_ids) > 1:
            if auction.action_count >= self._max_auction_actions:
                self._finalize_auction(auction, events, reason="MAX_ACTIONS")
            return
        if auction.current_leader_player_id is not None:
            self._finalize_auction(auction, events, reason="SOLD")
            return
        if auction.active_bidders_player_ids:
            return
        self._finalize_auction(auction, events, reason="NO_BIDS")

    def _finalize_auction(self, auction: AuctionState, events: list[Event], *, reason: str) -> None:
        space = self.state.board[auction.property_space_index]
        winner_id = auction.current_leader_player_id
        winning_bid = auction.current_high_bid if winner_id is not None else None
        if winner_id is not None and winning_bid is not None:
            winner = self._find_player(winner_id)
            if winner is not None:
                self._apply_property_purchase(winner, space, events, auction_price=winning_bid)
        events.append(
            self._build_event(
                "AUCTION_ENDED",
                self._actor_engine(),
                {
                    "property_space": auction.property_space_key,
                    "winner_player_id": winner_id,
                    "winning_bid": winning_bid,
                    "reason": reason,
                },
                turn_index=self.state.turn_index,
            )
        )
        self.state.auction = None
        turn_owner = self._find_player(auction.turn_owner_player_id)
        if turn_owner is None:
            return
        self.state.active_player_id = turn_owner.player_id
        self._maybe_start_post_turn_decision(events, turn_owner, rolled_double=auction.rolled_double)

    def _trade_other_player_id(self, trade: TradeThread, player_id: str) -> str:
        if player_id == trade.initiator_player_id:
            return trade.counterparty_player_id
        if player_id == trade.counterparty_player_id:
            return trade.initiator_player_id
        raise ValueError("Player is not part of active trade.")

    def _trade_event_payload(self, trade: TradeThread) -> dict[str, Any]:
        return {
            "initiator_player_id": trade.initiator_player_id,
            "counterparty_player_id": trade.counterparty_player_id,
            "exchange_index": trade.exchange_index,
            "max_exchanges": trade.max_exchanges,
            "offer": trade.current_offer.offer.to_snapshot(),
            "request": trade.current_offer.request.to_snapshot(),
        }

    def _parse_trade_bundle(self, payload: dict[str, Any], *, field_name: str) -> TradeBundle:
        if not isinstance(payload, dict):
            raise ValueError(f"Invalid trade bundle for {field_name}.")
        if not _integer(payload.get("cash")) or not _integer(payload.get("get_out_of_jail_cards")):
            raise ValueError("Trade cash and jail card counts must be integers.")
        cash = int(payload.get("cash", 0))
        properties = payload.get("properties")
        cards = int(payload.get("get_out_of_jail_cards", 0))
        if cash < 0 or cards < 0:
            raise ValueError("Trade bundle values must be non-negative.")
        if not isinstance(properties, list):
            raise ValueError("Trade bundle properties must be a list.")
        normalized: list[str] = []
        for entry in properties:
            if not isinstance(entry, str):
                raise ValueError("Trade bundle properties must be strings.")
            normalized.append(normalize_space_key(entry))
        if len(set(normalized)) != len(normalized):
            raise ValueError("Duplicate properties in trade bundle.")
        return TradeBundle(cash=cash, properties=normalized, get_out_of_jail_cards=cards)

    def _validate_trade_bundle(
        self,
        bundle: TradeBundle,
        owner: PlayerState,
        *,
        allow_cash_overdraft: bool,
    ) -> None:
        if bundle.cash < 0 or bundle.get_out_of_jail_cards < 0:
            raise ValueError("Trade bundle contains negative values.")
        if not allow_cash_overdraft and owner.cash < bundle.cash:
            raise ValueError("Insufficient cash for trade bundle.")
        if owner.get_out_of_jail_cards < bundle.get_out_of_jail_cards:
            raise ValueError("Insufficient jail cards for trade bundle.")
        for space_key in bundle.properties:
            space_index = self._space_index_from_key(space_key)
            if space_index is None:
                raise ValueError("Unknown trade property.")
            space = self.state.board[space_index]
            if space.owner_id != owner.player_id:
                raise ValueError("Trade property not owned by player.")
            if space.houses > 0 or space.hotel:
                raise ValueError("Cannot trade property with buildings.")
            if space.group and self._group_has_buildings(space.group):
                raise ValueError("Cannot trade property in a developed group.")
            if space.kind not in OWNABLE_KINDS:
                raise ValueError("Invalid trade property.")

    def _trade_interest_cost(self, properties: list[str]) -> int:
        total = 0
        for space_key in properties:
            space_index = self._space_index_from_key(space_key)
            if space_index is None:
                raise ValueError("Unknown trade property.")
            space = self.state.board[space_index]
            if space.mortgaged:
                total += int(math.ceil(self._mortgage_value(space) * 0.1))
        return total

    def _trade_cash_after(
        self,
        offerer: PlayerState,
        receiver: PlayerState,
        offer: TradeBundle,
        request: TradeBundle,
    ) -> tuple[int, int]:
        offerer_interest = self._trade_interest_cost(request.properties)
        receiver_interest = self._trade_interest_cost(offer.properties)
        offerer_cash_after = offerer.cash - offer.cash + request.cash - offerer_interest
        receiver_cash_after = receiver.cash - request.cash + offer.cash - receiver_interest
        return offerer_cash_after, receiver_cash_after

    def _can_accept_trade(self, trade: TradeThread) -> bool:
        try:
            self._validate_trade_acceptance(trade)
        except ValueError:
            return False
        return True

    def _validate_trade_acceptance(self, trade: TradeThread) -> tuple[PlayerState, PlayerState]:
        offerer = self._find_player(trade.current_offer.from_player_id)
        if offerer is None:
            raise ValueError("Missing trade offerer.")
        receiver_id = self._trade_other_player_id(trade, offerer.player_id)
        receiver = self._find_player(receiver_id)
        if receiver is None:
            raise ValueError("Missing trade receiver.")
        self._validate_trade_bundle(trade.current_offer.offer, offerer, allow_cash_overdraft=True)
        self._validate_trade_bundle(trade.current_offer.request, receiver, allow_cash_overdraft=True)
        offerer_cash_after, receiver_cash_after = self._trade_cash_after(
            offerer,
            receiver,
            trade.current_offer.offer,
            trade.current_offer.request,
        )
        if offerer_cash_after < 0 or receiver_cash_after < 0:
            raise ValueError("Trade would result in negative cash.")
        return offerer, receiver

    def _transfer_property(
        self,
        space_index: int,
        *,
        from_player_id: str,
        to_player_id: str,
        events: list[Event],
    ) -> None:
        space = self.state.board[space_index]
        space.owner_id = to_player_id
        events.append(
            self._build_event(
                "PROPERTY_TRANSFERRED",
                self._actor_engine(),
                {
                    "from_player_id": from_player_id,
                    "to_player_id": to_player_id,
                    "space_index": space_index,
                    "mortgaged": space.mortgaged,
                },
                turn_index=self.state.turn_index,
            )
        )

    def _transfer_jail_cards(
        self,
        from_player: PlayerState,
        to_player: PlayerState,
        count: int,
    ) -> None:
        if count <= 0:
            return
        if from_player.get_out_of_jail_cards < count:
            raise ValueError("Insufficient jail cards to transfer.")
        sources = self._jail_card_sources.get(from_player.player_id, [])
        if len(sources) < count:
            raise ValueError("Missing jail card sources for transfer.")
        from_player.get_out_of_jail_cards -= count
        to_player.get_out_of_jail_cards += count
        for _ in range(count):
            source = sources.pop(0)
            self._jail_card_sources.setdefault(to_player.player_id, []).append(source)

    def _apply_trade_accept(self, trade: TradeThread, events: list[Event]) -> None:
        offerer, receiver = self._validate_trade_acceptance(trade)
        events.append(
            self._build_event(
                "TRADE_ACCEPTED",
                self._actor_player(receiver.player_id),
                self._trade_event_payload(trade),
                turn_index=self.state.turn_index,
            )
        )

        offer = trade.current_offer.offer
        request = trade.current_offer.request

        if offer.cash:
            self._apply_cash_delta(offerer, -offer.cash, "TRADE_CASH", events, turn_index=self.state.turn_index)
            self._apply_cash_delta(receiver, offer.cash, "TRADE_CASH", events, turn_index=self.state.turn_index)
        if request.cash:
            self._apply_cash_delta(receiver, -request.cash, "TRADE_CASH", events, turn_index=self.state.turn_index)
            self._apply_cash_delta(offerer, request.cash, "TRADE_CASH", events, turn_index=self.state.turn_index)

        for source, target, bundle in ((offerer, receiver, offer), (receiver, offerer, request)):
            for key in bundle.properties:
                index = self._space_index_from_key(key)
                if index is None:
                    raise ValueError("Unknown trade property.")
                self._transfer_property(
                    index, from_player_id=source.player_id, to_player_id=target.player_id, events=events,
                )

        self._transfer_jail_cards(offerer, receiver, offer.get_out_of_jail_cards)
        self._transfer_jail_cards(receiver, offerer, request.get_out_of_jail_cards)

        for recipient, bundle in ((offerer, request), (receiver, offer)):
            interest = self._trade_interest_cost(bundle.properties)
            if interest:
                self._apply_cash_delta(
                    recipient, -interest, "MORTGAGE_INTEREST", events, turn_index=self.state.turn_index,
                )

    def _apply_trade_counter(
        self,
        player: PlayerState,
        trade: TradeThread,
        action: dict[str, Any],
        events: list[Event],
    ) -> DecisionPoint | None:
        counterparty, exchange = self._validate_trade_exchange(player, action, trade=trade)
        trade.history.append(trade.current_offer)
        trade.current_offer = exchange
        trade.exchange_index += 1
        events.append(
            self._build_event(
                "TRADE_COUNTERED",
                self._actor_player(player.player_id),
                self._trade_event_payload(trade),
                turn_index=self.state.turn_index,
            )
        )
        if trade.exchange_index >= trade.max_exchanges:
            payload = self._trade_event_payload(trade)
            payload["reason"] = "MAX_EXCHANGES"
            events.append(
                self._build_event(
                    "TRADE_EXPIRED",
                    self._actor_engine(),
                    payload,
                    turn_index=self.state.turn_index,
                )
            )
            self.state.trade = None
            return self._resume_post_turn_after_trade(trade, events)

        return self._request_decision(
            self._build_trade_response_decision(trade, actor_player_id=counterparty.player_id), events,
        )

    def _build_trade_response_decision(
        self,
        trade: TradeThread,
        *,
        actor_player_id: str,
    ) -> DecisionPoint:
        legal_actions: list[dict[str, Any]] = []
        if actor_player_id != trade.current_offer.from_player_id and self._can_accept_trade(trade):
            legal_actions.append(self._build_space_action("accept_trade"))
        legal_actions.append(self._build_space_action("reject_trade"))
        legal_actions.append(
            self._build_space_action(
                "counter_trade",
                args_schema=self._args_schema_trade_offer(include_to_player=False),
            )
        )
        return self._build_decision(actor_player_id, "TRADE_RESPONSE_DECISION", legal_actions)

    def _start_trade(
        self,
        player: PlayerState,
        action: dict[str, Any],
        events: list[Event],
        *,
        rolled_double: bool,
    ) -> DecisionPoint | None:
        counterparty, exchange = self._validate_trade_exchange(player, action)
        trade = TradeThread(
            initiator_player_id=player.player_id,
            counterparty_player_id=counterparty.player_id,
            max_exchanges=self._max_trade_exchanges,
            exchange_index=0,
            history=[],
            current_offer=exchange,
            turn_owner_player_id=player.player_id,
            rolled_double=rolled_double,
        )
        self.state.trade = trade
        events.append(
            self._build_event(
                "TRADE_PROPOSED",
                self._actor_player(player.player_id),
                self._trade_event_payload(trade),
                turn_index=self.state.turn_index,
            )
        )
        return self._request_decision(
            self._build_trade_response_decision(trade, actor_player_id=counterparty.player_id), events,
        )

    def _resume_post_turn_after_trade(
        self,
        trade: TradeThread,
        events: list[Event],
    ) -> DecisionPoint | None:
        turn_owner = self._find_player(trade.turn_owner_player_id)
        if turn_owner is None:
            return None
        return self._maybe_start_post_turn_decision(
            events,
            turn_owner,
            rolled_double=trade.rolled_double,
        )

    def _build_space_action(
        self,
        action_name: str,
        *,
        args_schema: dict[str, Any] | None = None,
        highlight: list[int] | None = None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "action": action_name,
            "args_schema": args_schema
            or {
                "type": "object",
                "additionalProperties": False,
            },
        }
        if highlight:
            payload["ui_hints"] = {"highlight_space_indices": highlight}
        return payload

    @staticmethod
    def _args_schema_space_key() -> dict[str, Any]:
        return {
            "type": "object",
            "additionalProperties": False,
            "required": ["space_key"],
            "properties": {"space_key": {"type": "string"}},
        }

    @staticmethod
    def _args_schema_bid_amount() -> dict[str, Any]:
        return {
            "type": "object",
            "additionalProperties": False,
            "required": ["bid_amount"],
            "properties": {
                "bid_amount": {
                    "type": "integer",
                    "minimum": 0,
                }
            },
        }

    @staticmethod
    def _args_schema_trade_bundle() -> dict[str, Any]:
        return {
            "type": "object",
            "additionalProperties": False,
            "required": ["cash", "properties", "get_out_of_jail_cards"],
            "properties": {
                "cash": {"type": "integer", "minimum": 0},
                "properties": {"type": "array", "items": {"type": "string"}},
                "get_out_of_jail_cards": {"type": "integer", "minimum": 0},
            },
        }

    def _args_schema_trade_offer(self, *, include_to_player: bool) -> dict[str, Any]:
        required = ["offer", "request"]
        properties: dict[str, Any] = {
            "offer": self._args_schema_trade_bundle(),
            "request": self._args_schema_trade_bundle(),
        }
        if include_to_player:
            required = ["to_player_id", "offer", "request"]
            properties["to_player_id"] = {"type": "string"}
        return {
            "type": "object",
            "additionalProperties": False,
            "required": required,
            "properties": properties,
        }

    @staticmethod
    def _args_schema_plan(field_name: str) -> dict[str, Any]:
        return {
            "type": "object",
            "additionalProperties": False,
            "required": [field_name],
            "properties": {
                field_name: {
                    "type": "array",
                    "minItems": 1,
                    "items": {
                        "type": "object",
                        "additionalProperties": False,
                        "required": ["space_key", "kind", "count"],
                        "properties": {
                            "space_key": {"type": "string"},
                            "kind": {"type": "string", "enum": ["HOUSE", "HOTEL"]},
                            "count": {"type": "integer", "minimum": 1},
                        },
                    },
                }
            },
        }

    @staticmethod
    def _build_payment_entry(
        amount: int,
        to_player_id: str | None,
        reason: str,
        *,
        kind: str,
        space_index: int | None = None,
    ) -> dict[str, Any]:
        return {
            "amount": int(amount),
            "to_player_id": to_player_id,
            "reason": reason,
            "kind": kind,
            "space_index": space_index,
        }

    def _collect_birthday(self, events: list[Event]) -> DecisionPoint | None:
        context = self._debt_continuation
        assert context is not None
        while context["payers"]:
            payer = self._find_player(context["payers"].pop(0))
            assert payer is not None
            payment = self._build_payment_entry(10, context["recipient"],
                                                "BIRTHDAY_COLLECT_10_FROM_EACH_PLAYER", kind="CARD")
            decision = self._request_payment(payer, payment, events,
                                            turn_index=self.state.turn_index, rolled_double=False)
            if decision is not None:
                return decision
        self._debt_continuation = None
        return None

    def _continue_after_debt(self, payer: PlayerState, events: list[Event],
                             *, rolled_double: bool = False) -> DecisionPoint | None:
        if self._should_end_game():
            self._debt_continuation = None
            self._finish_game(events)
            return None
        context = self._debt_continuation
        if context and context["kind"] == "birthday":
            decision = self._collect_birthday(events)
            if decision is not None:
                return self._request_decision(decision, events)
            recipient = self._find_player(context["recipient"])
            assert recipient is not None
            return self._maybe_start_post_turn_decision(events, recipient,
                                                       rolled_double=context["rolled_double"])
        self._debt_continuation = None
        if payer.bankrupt:
            self._end_turn(events, payer, allow_extra_turn=False)
            return None
        if context and context["kind"] == "jail":
            payer.in_jail = False
            payer.jail_turns = 0
            payer.doubles_count = 0
            return self._move_after_dice(payer, context["steps"], events, rolled_double=False)
        return self._maybe_start_post_turn_decision(events, payer, rolled_double=rolled_double)

    def _request_payment(
        self,
        payer: PlayerState,
        payment: dict[str, Any],
        events: list[Event],
        *,
        turn_index: int,
        rolled_double: bool,
    ) -> DecisionPoint | None:
        return self._process_payment_queue(
            payer, [payment], events, turn_index=turn_index, rolled_double=rolled_double,
        )

    def _process_payment_queue(
        self,
        payer: PlayerState,
        payments: list[dict[str, Any]],
        events: list[Event],
        *,
        turn_index: int,
        rolled_double: bool,
    ) -> DecisionPoint | None:
        for index, payment in enumerate(payments):
            amount = int(payment.get("amount", 0))
            if amount <= 0:
                continue
            if payer.cash >= amount:
                self._apply_payment(payer, payment, events, turn_index=turn_index)
                continue
            self._pending_payment = {
                "player_id": payer.player_id,
                "payment": payment,
                "remaining_payments": payments[index + 1:],
                "rolled_double": rolled_double,
            }
            options = self._compute_liquidation_options(payer)
            return self._build_liquidation_decision(payer, payment, options=options)
        return None

    def _apply_payment(
        self,
        payer: PlayerState,
        payment: dict[str, Any],
        events: list[Event],
        *,
        turn_index: int,
    ) -> None:
        amount = int(payment.get("amount", 0))
        if amount <= 0:
            return
        reason = str(payment.get("reason", "PAYMENT"))
        to_player_id = payment.get("to_player_id")
        self._apply_cash_delta(payer, -amount, reason, events, turn_index=turn_index)
        if to_player_id:
            creditor = self._find_player(str(to_player_id))
            if creditor is not None:
                self._apply_cash_delta(creditor, amount, reason, events, turn_index=turn_index)
        if (
            payment.get("kind") == "RENT"
            and payment.get("space_index") is not None
            and to_player_id
        ):
            space_index = int(payment.get("space_index", 0))
            events.append(
                self._build_event(
                    "RENT_PAID",
                    self._actor_player(payer.player_id),
                    {
                        "from_player_id": payer.player_id,
                        "to_player_id": str(to_player_id),
                        "amount": amount,
                        "space_index": space_index,
                    },
                    turn_index=turn_index,
                )
            )

    def _resolve_pending_payment(
        self,
        payer: PlayerState,
        events: list[Event],
        *,
        turn_index: int,
    ) -> DecisionPoint | None:
        pending = self._pending_payment
        if pending is None:
            return None
        payment = pending.get("payment", {})
        remaining = pending["remaining_payments"]
        rolled_double = bool(pending.get("rolled_double", False))
        amount = int(payment.get("amount", 0))
        if payer.cash < amount:
            options = self._compute_liquidation_options(payer)
            if not options["mortgageable_space_indices"] and not options["sellable_building_space_indices"]:
                creditor_id = payment.get("to_player_id")
                creditor = self._find_player(creditor_id) if creditor_id else None
                self._handle_bankruptcy(payer, creditor, events, turn_index=turn_index)
                self._pending_payment = None
                return self._continue_after_debt(payer, events)
            return self._request_decision(
                self._build_liquidation_decision(payer, payment, options=options),
                events, rolled_double=rolled_double,
            )
        self._apply_payment(payer, payment, events, turn_index=turn_index)
        self._pending_payment = None
        next_decision = self._process_payment_queue(
            payer,
            remaining,
            events,
            turn_index=turn_index,
            rolled_double=rolled_double,
        )
        if next_decision is not None:
            return self._request_decision(next_decision, events, rolled_double=rolled_double)
        return self._continue_after_debt(payer, events, rolled_double=rolled_double)

    def _space_index_from_key(self, space_key: str | None) -> int | None:
        if not space_key:
            return None
        if isinstance(space_key, str) and space_key in SPACE_INDEX_BY_KEY:
            return SPACE_INDEX_BY_KEY[space_key]
        return SPACE_INDEX_BY_KEY.get(normalize_space_key(str(space_key)))

    @staticmethod
    def _house_value(space: SpaceState) -> int:
        if space.hotel:
            return HOTEL_HOUSE_EQUIV
        return int(space.houses)

    def _group_has_buildings(self, group: str) -> bool:
        indices = GROUP_INDEXES.get(group, [])
        return any(
            self.state.board[index].houses > 0 or self.state.board[index].hotel for index in indices
        )

    def _group_has_mortgaged(self, group: str) -> bool:
        indices = GROUP_INDEXES.get(group, [])
        return any(self.state.board[index].mortgaged for index in indices)

    @staticmethod
    def _mortgage_value(space: SpaceState) -> int:
        price = space.price or 0
        return price // 2

    def _unmortgage_cost(self, space: SpaceState) -> int:
        value = self._mortgage_value(space)
        # Replay compatibility: this treatment used float ceiling, even at exact dollar boundaries.
        return math.ceil(value * 1.1)

    def _mortgage_options(self, player: PlayerState) -> tuple[list[int], list[int]]:
        mortgageable, unmortgageable = [], []
        developed = {space.group for space in self.state.board if space.group and (space.houses or space.hotel)}
        for space in self.state.board:
            if space.owner_id != player.player_id:
                continue
            if space.mortgaged:
                if player.cash >= self._unmortgage_cost(space):
                    unmortgageable.append(space.index)
            elif not space.houses and not space.hotel and space.group not in developed:
                mortgageable.append(space.index)
        return mortgageable, unmortgageable

    def _building_options(self, player: PlayerState) -> tuple[list[int], list[int]]:
        buildable, sellable = [], []
        bank = self.state.bank
        for group, indices in GROUP_INDEXES.items():
            if not self._has_monopoly(player.player_id, group):
                continue
            levels = [self._house_value(self.state.board[index]) for index in indices]
            lowest, highest = min(levels), max(levels)
            can_build = player.cash >= HOUSE_COST_BY_GROUP.get(group, 0) and not self._group_has_mortgaged(group)
            for index, level in zip(indices, levels):
                if can_build and level == lowest:
                    if level < HOUSE_LIMIT and bank.houses_remaining > 0:
                        buildable.append(index)
                    elif level == HOUSE_LIMIT and bank.hotels_remaining > 0:
                        buildable.append(index)
                if level == highest and level > 0:
                    if level != HOTEL_HOUSE_EQUIV or bank.houses_remaining >= HOUSE_LIMIT:
                        sellable.append(index)
        return buildable, sellable

    def _apply_mortgage(self, player: PlayerState, action: dict[str, Any], events: list[Event]) -> None:
        space = self._validate_mortgage_action(player, action)
        value = self._mortgage_value(space)
        space.mortgaged = True
        self._apply_cash_delta(player, value, "MORTGAGE", events, turn_index=self.state.turn_index)
        events.append(
            self._build_event(
                "PROPERTY_MORTGAGED",
                self._actor_player(player.player_id),
                {"player_id": player.player_id, "space_index": space.index, "amount": value},
                turn_index=self.state.turn_index,
            )
        )

    def _apply_unmortgage(self, player: PlayerState, action: dict[str, Any], events: list[Event]) -> None:
        space, cost = self._validate_unmortgage_action(player, action)
        space.mortgaged = False
        self._apply_cash_delta(player, -cost, "UNMORTGAGE", events, turn_index=self.state.turn_index)
        events.append(
            self._build_event(
                "PROPERTY_UNMORTGAGED",
                self._actor_player(player.player_id),
                {"player_id": player.player_id, "space_index": space.index, "amount": cost},
                turn_index=self.state.turn_index,
            )
        )

    def _apply_building_plan(self, player: PlayerState, action: dict[str, Any], events: list[Event]) -> None:
        building = action["action"] == "build_houses_or_hotel"
        plan = self._parse_plan(action, "build_plan" if building else "sell_plan")
        if building:
            result = self._validate_build_plan(player, plan)
            delta, reason, operation = -result["total_cost"], "BUILD", "BUILT"
        else:
            result = self._validate_sell_plan(player, plan)
            delta, reason, operation = result["total_proceeds"], "SELL_BUILDING", "SOLD"
        self.state.bank.houses_remaining += result["bank_houses_delta"]
        self.state.bank.hotels_remaining += result["bank_hotels_delta"]
        if delta:
            self._apply_cash_delta(player, delta, reason, events, turn_index=self.state.turn_index)
        for item in plan:
            space = self.state.board[item["space_index"]]
            if item["kind"] == "HOUSE":
                space.houses += item["count"] if building else -item["count"]
            else:
                space.hotel = building
                space.houses = 0 if building else HOUSE_LIMIT
            events.append(
                self._build_event(
                    f"{item['kind']}_{operation}",
                    self._actor_player(player.player_id),
                    {"player_id": player.player_id, "space_index": space.index, "count": item["count"]},
                    turn_index=self.state.turn_index,
                )
            )

    def _parse_plan(self, action: dict[str, Any], field_name: str) -> list[dict[str, Any]]:
        args = action.get("args", {})
        raw_plan = args.get(field_name)
        if not isinstance(raw_plan, list):
            raise ValueError("Invalid plan payload.")
        if not raw_plan:
            raise ValueError(f"Empty {field_name.removesuffix('_plan')} plan.")
        plan: list[dict[str, Any]] = []
        for item in raw_plan:
            if not isinstance(item, dict):
                raise ValueError("Invalid plan item.")
            space_key = item.get("space_key")
            kind = item.get("kind")
            count = item.get("count")
            if not isinstance(kind, str):
                raise ValueError("Invalid building kind.")
            if type(count) is not int or count <= 0:
                raise ValueError("Invalid building count.")
            space_index = self._space_index_from_key(space_key)
            if space_index is None:
                raise ValueError("Unknown space_key.")
            plan.append(
                {
                    "space_index": space_index,
                    "kind": kind.upper(),
                    "count": count,
                }
            )
        return plan

    def _validate_build_plan(self, player: PlayerState, plan: list[dict[str, Any]]) -> dict[str, int]:
        temp: dict[int, tuple[int, bool]] = {
            space.index: (space.houses, space.hotel) for space in self.state.board
        }
        bank_houses_delta = 0
        bank_hotels_delta = 0
        total_cost = 0

        for item in plan:
            space = self.state.board[item["space_index"]]
            kind = item["kind"]
            count = item["count"]
            if space.owner_id != player.player_id:
                raise ValueError("Cannot build on unowned property.")
            if space.kind != "PROPERTY" or not space.group or space.group in {"RAILROAD", "UTILITY"}:
                raise ValueError("Invalid build target.")
            if not all(
                self.state.board[index].owner_id == player.player_id
                for index in GROUP_INDEXES.get(space.group, [])
            ):
                raise ValueError("Cannot build without monopoly.")
            if self._group_has_mortgaged(space.group):
                raise ValueError("Cannot build on mortgaged group.")
            house_cost = HOUSE_COST_BY_GROUP.get(space.group, 0)
            houses, hotel = temp[space.index]
            if kind == "HOUSE":
                if hotel:
                    raise ValueError("Cannot build house on hotel.")
                if houses + count > HOUSE_LIMIT:
                    raise ValueError("Too many houses.")
                temp[space.index] = (houses + count, False)
                bank_houses_delta -= count
                total_cost += house_cost * count
            elif kind == "HOTEL":
                if count != 1:
                    raise ValueError("Hotel build count must be 1.")
                if hotel or houses != HOUSE_LIMIT:
                    raise ValueError("Hotel requires four houses.")
                temp[space.index] = (0, True)
                bank_hotels_delta -= 1
                bank_houses_delta += HOUSE_LIMIT
                total_cost += house_cost
            else:
                raise ValueError("Unknown build kind.")

            # Inventory must be available before a later hotel returns houses.
            if self.state.bank.houses_remaining + bank_houses_delta < 0:
                raise ValueError("Bank houses exhausted during build plan.")
            if self.state.bank.hotels_remaining + bank_hotels_delta < 0:
                raise ValueError("Bank hotels exhausted during build plan.")
            levels = [HOTEL_HOUSE_EQUIV if temp[index][1] else temp[index][0]
                      for index in GROUP_INDEXES[space.group]]
            if max(levels) - min(levels) > 1:
                raise ValueError("Uneven intermediate building operation; interleave purchases across the group.")

        if player.cash < total_cost:
            raise ValueError("Insufficient cash to build.")

        return {
            "bank_houses_delta": bank_houses_delta,
            "bank_hotels_delta": bank_hotels_delta,
            "total_cost": total_cost,
        }

    def _validate_sell_plan(self, player: PlayerState, plan: list[dict[str, Any]]) -> dict[str, int]:
        temp: dict[int, tuple[int, bool]] = {
            space.index: (space.houses, space.hotel) for space in self.state.board
        }
        bank_houses_delta = 0
        bank_hotels_delta = 0
        total_proceeds = 0
        # Historical sales settle atomically. Check inventory and evenness on the
        # final plan, unlike purchases which must be legal after every item.
        touched_groups: dict[str, None] = {}

        for item in plan:
            space = self.state.board[item["space_index"]]
            kind = item["kind"]
            count = item["count"]
            if space.owner_id != player.player_id:
                raise ValueError("Cannot sell on unowned property.")
            if space.kind != "PROPERTY" or not space.group or space.group in {"RAILROAD", "UTILITY"}:
                raise ValueError("Invalid sell target.")
            house_cost = HOUSE_COST_BY_GROUP.get(space.group, 0)
            houses, hotel = temp[space.index]
            if kind == "HOUSE":
                if hotel:
                    raise ValueError("Cannot sell house from hotel.")
                if houses < count:
                    raise ValueError("Not enough houses to sell.")
                temp[space.index] = (houses - count, False)
                bank_houses_delta += count
                total_proceeds += (house_cost * count) // 2
            elif kind == "HOTEL":
                if count != 1:
                    raise ValueError("Hotel sell count must be 1.")
                if not hotel:
                    raise ValueError("No hotel to sell.")
                temp[space.index] = (HOUSE_LIMIT, False)
                bank_hotels_delta += 1
                bank_houses_delta -= HOUSE_LIMIT
                total_proceeds += house_cost // 2
            else:
                raise ValueError("Unknown sell kind.")
            touched_groups[space.group] = None

        if self.state.bank.houses_remaining + bank_houses_delta < 0:
            raise ValueError("Insufficient bank houses for hotel sale.")
        for group in touched_groups:
            indices = GROUP_INDEXES.get(group, [])
            values = [
                HOTEL_HOUSE_EQUIV if temp[index][1] else temp[index][0] for index in indices
            ]
            if values and max(values) - min(values) > 1:
                raise ValueError("Uneven building across group.")

        return {
            "bank_houses_delta": bank_houses_delta,
            "bank_hotels_delta": bank_hotels_delta,
            "total_proceeds": total_proceeds,
        }

    def _calculate_rent(self, space: SpaceState, owner: PlayerState, dice_total: int) -> int:
        if space.kind == "UTILITY":
            owned = self._count_owned(owner.player_id, "UTILITY")
            multiplier = UTILITY_RENT_MULTIPLIER.get(owned, 4)
            return dice_total * multiplier
        if space.kind == "RAILROAD":
            owned = self._count_owned(owner.player_id, "RAILROAD")
            if owned <= 0:
                return 0
            return RAILROAD_RENTS[min(owned, 4) - 1]
        rent_table = PROPERTY_RENT_TABLES.get(space.index)
        if not rent_table:
            return 0
        if space.hotel:
            return rent_table[5]
        if space.houses > 0:
            return rent_table[space.houses]
        base_rent = rent_table[0]
        if space.group and self._has_monopoly(owner.player_id, space.group):
            base_rent *= 2
        return base_rent

    def _has_monopoly(self, player_id: str, group: str) -> bool:
        if group in {"RAILROAD", "UTILITY"}:
            return False
        indices = GROUP_INDEXES.get(group)
        if not indices:
            return False
        return all(
            self.state.board[index].owner_id == player_id
            for index in indices
        )

    def _count_owned(self, player_id: str, kind: str) -> int:
        return sum(1 for space in self.state.board if space.kind == kind and space.owner_id == player_id)

    def _pay_rent(
        self,
        payer: PlayerState,
        owner: PlayerState,
        amount: int,
        space_index: int,
        events: list[Event],
        *,
        turn_index: int,
        rolled_double: bool,
    ) -> DecisionPoint | None:
        payment = self._build_payment_entry(
            amount,
            owner.player_id,
            "RENT",
            kind="RENT",
            space_index=space_index,
        )
        return self._request_payment(
            payer,
            payment,
            events,
            turn_index=turn_index,
            rolled_double=rolled_double,
        )

    def _pay_tax(
        self,
        payer: PlayerState,
        amount: int,
        reason: str,
        events: list[Event],
        *,
        turn_index: int,
        rolled_double: bool,
    ) -> DecisionPoint | None:
        payment = self._build_payment_entry(amount, None, reason, kind="TAX")
        return self._request_payment(
            payer,
            payment,
            events,
            turn_index=turn_index,
            rolled_double=rolled_double,
        )

    def _handle_bankruptcy(
        self,
        player: PlayerState,
        creditor: PlayerState | None,
        events: list[Event],
        *,
        turn_index: int,
    ) -> None:
        if player.bankrupt:
            return
        remaining_cash = player.cash
        player.bankrupt = True
        player.bankrupt_to = creditor.player_id if creditor else None
        player.doubles_count = 0
        if player.get_out_of_jail_cards:
            if creditor is not None:
                self._transfer_jail_cards(player, creditor, player.get_out_of_jail_cards)
            else:
                while player.get_out_of_jail_cards:
                    self._return_jail_card(player)
                    player.get_out_of_jail_cards -= 1
        if remaining_cash > 0:
            self._apply_cash_delta(
                player,
                -remaining_cash,
                "BANKRUPTCY_CASH",
                events,
                turn_index=turn_index,
            )
            if creditor is not None:
                self._apply_cash_delta(
                    creditor,
                    remaining_cash,
                    "BANKRUPTCY_CASH",
                    events,
                    turn_index=turn_index,
                )
        events.append(
            self._build_event(
                "CASH_CHANGED",
                self._actor_player(player.player_id),
                {"player_id": player.player_id, "delta": 0, "reason": "BANKRUPTCY"},
                turn_index=turn_index,
            )
        )

        for space in self.state.board:
            if space.owner_id != player.player_id:
                continue
            if creditor is not None:
                space.owner_id = creditor.player_id
                events.append(
                    self._build_event(
                        "PROPERTY_PURCHASED",
                        self._actor_player(creditor.player_id),
                        {"player_id": creditor.player_id, "space_index": space.index, "price": 0},
                        turn_index=turn_index,
                    )
                )
            else:
                if space.hotel:
                    self.state.bank.hotels_remaining += 1
                if space.houses > 0:
                    self.state.bank.houses_remaining += space.houses
                space.owner_id = None
                space.mortgaged = False
                space.houses = 0
                space.hotel = False
        if creditor is None:
            events.append(
                self._build_event(
                    "CASH_CHANGED",
                    self._actor_player(player.player_id),
                    {"player_id": player.player_id, "delta": 0, "reason": "BANKRUPTCY_ASSETS_TO_BANK"},
                    turn_index=turn_index,
                )
            )

    def _apply_property_purchase(
        self,
        player: PlayerState,
        space: SpaceState,
        events: list[Event],
        *,
        auction_price: int | None = None,
    ) -> None:
        if space.owner_id is not None:
            raise ValueError("Property is already owned.")
        price = auction_price if auction_price is not None else (space.price or 0)
        if player.cash < price:
            if auction_price is not None:
                raise ValueError("Insufficient cash for auction bid.")
            raise ValueError("Insufficient cash to buy property.")
        space.owner_id = player.player_id
        events.append(
            self._build_event(
                "PROPERTY_PURCHASED",
                self._actor_player(player.player_id),
                {"player_id": player.player_id, "space_index": space.index, "price": price},
                turn_index=self.state.turn_index,
            )
        )
        reason = "auction_bid" if auction_price is not None else "buy_property"
        self._apply_cash_delta(player, -price, reason, events, turn_index=self.state.turn_index)

    def _apply_cash_delta(
        self,
        player: PlayerState,
        delta: int,
        reason: str,
        events: list[Event],
        *,
        turn_index: int,
    ) -> None:
        player.cash += delta
        events.append(
            self._build_event(
                "CASH_CHANGED",
                self._actor_player(player.player_id),
                {"player_id": player.player_id, "delta": delta, "reason": reason},
                turn_index=turn_index,
            )
        )

    def _end_turn(self, events: list[Event], player: PlayerState, *, allow_extra_turn: bool) -> None:
        self.state.phase = "END_TURN"
        events.append(self._build_event("TURN_ENDED", self._actor_engine(), {}, turn_index=self.state.turn_index))
        self.state.turn_index += 1
        if not self._allow_extra_turns:
            player.doubles_count = 0
        if allow_extra_turn and self._allow_extra_turns:
            next_player_id = player.player_id
        else:
            next_player_id = self._next_active_player_id(player.player_id)
        self.state.active_player_id = next_player_id
        self.state.phase = "START_TURN"

    def _should_end_game(self) -> bool:
        if self._stop_reason is not None:
            return True
        if self._max_turns is not None and self.state.turn_index >= self._max_turns:
            self._stop_reason = "TURN_LIMIT"
            return True
        if self._active_player_count() <= 1 and self.state.players:
            self._stop_reason = "BANKRUPTCY"
            return True
        return False

    def _finish_game(self, events: list[Event]) -> None:
        if self.state.phase == "GAME_OVER":
            return
        winner_id = self._determine_winner()
        self.state.phase = "GAME_OVER"
        self.state.active_player_id = winner_id
        events.append(
            self._build_event(
                "GAME_ENDED",
                self._actor_engine(),
                {"winner_player_id": winner_id, "reason": self._stop_reason or "TURN_LIMIT"},
                turn_index=max(self.state.turn_index, 0),
            )
        )

    def _current_player(self) -> PlayerState:
        player = self._find_player(self.state.active_player_id)
        return player or self.state.players[0]

    def _find_player(self, player_id: str) -> PlayerState | None:
        for player in self.state.players:
            if player.player_id == player_id:
                return player
        return None

    def validate_action_for_decision(
        self,
        action: dict[str, Any],
        decision: DecisionPoint | None = None,
    ) -> list[str]:
        target_decision = decision or self._pending_decision
        if target_decision is None:
            return ["No pending decision to validate."]
        try:
            error = self._validate_action(action, target_decision)
        except ValueError as exc:
            return [str(exc)]
        return [error] if error else []

    def _next_active_player_id(self, current_id: str) -> str:
        if not self.state.players:
            return ""
        try:
            start_index = next(
                idx for idx, player in enumerate(self.state.players) if player.player_id == current_id
            )
        except StopIteration:
            start_index = 0
        for offset in range(1, len(self.state.players) + 1):
            candidate = self.state.players[(start_index + offset) % len(self.state.players)]
            if not candidate.bankrupt:
                return candidate.player_id
        return current_id

    def _active_player_count(self) -> int:
        return sum(1 for player in self.state.players if not player.bankrupt)

    def _determine_winner(self) -> str:
        active_players = [player for player in self.state.players if not player.bankrupt]
        if active_players:
            winner = max(active_players, key=self._winner_score)
            return winner.player_id
        winner = max(self.state.players, key=self._winner_score)
        return winner.player_id

    def _winner_score(self, player: PlayerState) -> tuple[int, int, int]:
        property_value = 0
        building_value = 0
        mortgage_liability = 0
        for space in self.state.board:
            if space.owner_id != player.player_id:
                continue
            price = int(space.price or 0)
            property_value += price
            if space.mortgaged:
                mortgage_liability += price // 2
            if space.group:
                house_cost = int(HOUSE_COST_BY_GROUP.get(space.group, 0))
                building_value += int(space.houses) * house_cost
                if space.hotel:
                    building_value += HOTEL_HOUSE_EQUIV * house_cost
        net_worth = player.cash + property_value + building_value - mortgage_liability
        return net_worth, player.cash, property_value + building_value

    def _validate_action(self, action: dict[str, Any], decision: DecisionPoint) -> str | None:
        if action.get("schema_version") != "v1":
            return "Invalid schema_version"
        if action.get("decision_id") != decision["decision_id"]:
            return "Decision id mismatch"
        allowed = {entry["action"] for entry in decision.get("legal_actions", [])}
        if not isinstance(action.get("action"), str) or action.get("action") not in allowed:
            return "Action not legal for decision"
        action_name = action.get("action")
        player = self._find_player(str(decision.get("player_id")))
        if player is None:
            return "Unknown player for decision"
        if action_name in {"buy_property", "start_auction"}:
            pending_turn = self._pending_turn
            if pending_turn is None:
                return "Missing pending turn"
            space_index = pending_turn.get("space_index")
            if space_index is None:
                return "Missing pending space_index"
            space = self.state.board[int(space_index)]
            if space.owner_id is not None:
                return "Property is already owned."
            if action_name == "buy_property" and player.cash < (space.price or 0):
                return "Insufficient cash to buy property."
        if action_name in {"mortgage_property", "unmortgage_property"}:
            args = action.get("args")
            if not isinstance(args, dict) or "space_key" not in args:
                return "Missing space_key"
            if action_name == "mortgage_property":
                self._validate_mortgage_action(player, action)
            else:
                self._validate_unmortgage_action(player, action)
        if action_name in {"build_houses_or_hotel", "sell_houses_or_hotel"}:
            args = action.get("args")
            building = action_name == "build_houses_or_hotel"
            key = "build_plan" if building else "sell_plan"
            if not isinstance(args, dict) or key not in args:
                return f"Missing {key}"
            plan = self._parse_plan(action, key)
            if building:
                self._validate_build_plan(player, plan)
            else:
                self._validate_sell_plan(player, plan)
        if action_name == "bid_auction":
            args = action.get("args")
            if not isinstance(args, dict) or "bid_amount" not in args:
                return "Missing bid_amount"
            if self.state.auction is None:
                return "No active auction"
            if not _integer(args["bid_amount"]):
                return "Invalid bid_amount"
            bid_amount = int(args["bid_amount"])
            min_next_bid = self.state.auction.current_high_bid + 1
            if bid_amount < min_next_bid:
                return "Bid below minimum"
            if player.cash < bid_amount:
                return "Insufficient cash for bid"
            current_bidder = self.state.auction.current_bidder
            if current_bidder and current_bidder != player.player_id:
                return "Not current bidder"
        if action_name == "drop_out":
            if self.state.auction is None:
                return "No active auction"
        if action_name == "pay_jail_fine":
            if player.cash < JAIL_FINE:
                return "Insufficient cash to pay jail fine."
        if action_name == "use_get_out_of_jail_card":
            if player.get_out_of_jail_cards <= 0:
                return "No get out of jail cards available."
        if action_name in {"propose_trade", "counter_trade"}:
            trade = self.state.trade
            if action_name == "propose_trade" and trade is not None:
                return "Trade already active"
            if action_name == "counter_trade" and trade is None:
                return "No active trade"
            args = action.get("args")
            if not isinstance(args, dict):
                return "Missing trade args"
            if "offer" not in args or "request" not in args or (trade is None and "to_player_id" not in args):
                return "Missing trade fields"
            self._validate_trade_exchange(player, action, trade=trade)
        if action_name in {"accept_trade", "reject_trade"}:
            if self.state.trade is None:
                return "No active trade"
            if action_name == "accept_trade":
                self._validate_trade_acceptance(self.state.trade)
        return None

    def _validate_mortgage_action(self, player: PlayerState, action: dict[str, Any]) -> SpaceState:
        args = action.get("args", {})
        space_index = self._space_index_from_key(args.get("space_key"))
        if space_index is None:
            raise ValueError("Unknown space_key for mortgage.")
        space = self.state.board[space_index]
        if space.owner_id != player.player_id:
            raise ValueError("Cannot mortgage unowned property.")
        if space.mortgaged:
            raise ValueError("Property already mortgaged.")
        if space.houses > 0 or space.hotel:
            raise ValueError("Cannot mortgage property with buildings.")
        if space.group and self._group_has_buildings(space.group):
            raise ValueError("Cannot mortgage while group has buildings.")
        return space

    def _validate_unmortgage_action(self, player: PlayerState, action: dict[str, Any]) -> tuple[SpaceState, int]:
        args = action.get("args", {})
        space_index = self._space_index_from_key(args.get("space_key"))
        if space_index is None:
            raise ValueError("Unknown space_key for unmortgage.")
        space = self.state.board[space_index]
        if space.owner_id != player.player_id:
            raise ValueError("Cannot unmortgage unowned property.")
        if not space.mortgaged:
            raise ValueError("Property not mortgaged.")
        cost = self._unmortgage_cost(space)
        if player.cash < cost:
            raise ValueError("Insufficient cash to unmortgage.")
        return space, cost

    def _validate_trade_exchange(
        self,
        player: PlayerState,
        action: dict[str, Any],
        *,
        trade: TradeThread | None = None,
    ) -> tuple[PlayerState, TradeExchange]:
        args = action.get("args", {})
        if trade is None:
            to_player_id = args.get("to_player_id")
            if not isinstance(to_player_id, str):
                raise ValueError("Missing trade counterparty.")
            if to_player_id == player.player_id:
                raise ValueError("Cannot trade with self.")
            counterparty = self._find_player(to_player_id)
            if counterparty is None or counterparty.bankrupt:
                raise ValueError("Invalid trade counterparty.")
        else:
            counterparty = self._find_player(self._trade_other_player_id(trade, player.player_id))
            if counterparty is None:
                raise ValueError("Missing trade counterparty.")
        offer = self._parse_trade_bundle(args.get("offer"), field_name="offer")
        request = self._parse_trade_bundle(args.get("request"), field_name="request")
        self._validate_trade_bundle(offer, player, allow_cash_overdraft=False)
        self._validate_trade_bundle(request, counterparty, allow_cash_overdraft=True)
        return counterparty, TradeExchange(player.player_id, offer, request)

    def _build_event(
        self,
        event_type: str,
        actor: dict[str, Any],
        payload: dict[str, Any],
        *,
        turn_index: int,
    ) -> Event:
        seq = self._seq
        ts_ms = self._start_ts_ms + (self._seq * self._ts_step_ms)
        self._seq += 1
        return {
            "schema_version": "v1",
            "run_id": self.run_id,
            "event_id": f"{self.run_id}-evt-{seq:06d}",
            "seq": seq,
            "turn_index": turn_index,
            "ts_ms": ts_ms,
            "actor": actor,
            "type": event_type,
            "payload": payload,
        }

    @staticmethod
    def _actor_engine() -> dict[str, Any]:
        return {"kind": "ENGINE", "player_id": None}

    @staticmethod
    def _actor_player(player_id: str) -> dict[str, Any]:
        return {"kind": "PLAYER", "player_id": player_id}


def create_initial_state(
    run_id: str,
    seed: int,
    players: list[dict[str, Any]],
) -> GameState:
    player_state: list[PlayerState] = [
        PlayerState(player_id=player["player_id"], name=player["name"]) for player in players
    ]
    active_player_id = player_state[0].player_id if player_state else ""
    return GameState(
        run_id=run_id,
        seed=seed,
        turn_index=0,
        phase="START_TURN",
        active_player_id=active_player_id,
        players=player_state,
        bank=BankState(),
        board=build_board(),
    )


def advance_until_decision(engine: Engine, max_steps: int = 1) -> StepResult:
    return engine.advance_until_decision(max_steps=max_steps)
