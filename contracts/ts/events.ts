import type { SchemaVersion } from "./state";

export type EventType = Event["type"];

export type ActorKind = "ENGINE" | "PLAYER" | "ARENA" | "SYSTEM";

export interface Actor {
  kind: ActorKind;
  player_id: string | null;
}

export interface BaseEvent<Name extends string = EventType, Payload extends Record<string, unknown> = Record<string, unknown>> {
  schema_version: SchemaVersion;
  run_id: string;
  event_id: string;
  seq: number;
  turn_index: number;
  ts_ms: number;
  actor: Actor;
  type: Name;
  payload: Payload;
}

export type GameStartedEvent = BaseEvent<"GAME_STARTED", Record<string, never>>;

export type TurnStartedEvent = BaseEvent<"TURN_STARTED", Record<string, never>>;

export type DiceRolledEvent = BaseEvent<"DICE_ROLLED", {
  d1: number;
  d2: number;
  is_double: boolean;
  reason?: string;
}>;

export type PlayerMovedEvent = BaseEvent<"PLAYER_MOVED", {
  from: number;
  to: number;
  passed_go: boolean;
}>;

export type CashChangedEvent = BaseEvent<"CASH_CHANGED", {
  player_id: string;
  delta: number;
  reason: string;
}>;

export type PropertyPurchasedEvent = BaseEvent<"PROPERTY_PURCHASED", {
  player_id: string;
  space_index: number;
  price: number;
}>;

export type PropertyTransferredEvent = BaseEvent<"PROPERTY_TRANSFERRED", {
  from_player_id: string | null;
  to_player_id: string | null;
  space_index: number;
  mortgaged: boolean;
}>;

export type AuctionStartedEvent = BaseEvent<"AUCTION_STARTED", {
  property_space: string;
  initiator_player_id: string;
}>;

export type AuctionBidPlacedEvent = BaseEvent<"AUCTION_BID_PLACED", {
  property_space: string;
  bidder_player_id: string;
  bid_amount: number;
}>;

export type AuctionPlayerDroppedEvent = BaseEvent<"AUCTION_PLAYER_DROPPED", {
  property_space: string;
  player_id: string;
}>;

export type AuctionEndedEvent = BaseEvent<"AUCTION_ENDED", {
  property_space: string;
  winner_player_id: string | null;
  winning_bid: number | null;
  reason: "SOLD" | "NO_BIDS" | "MAX_ACTIONS";
}>;

export type TradeBundle = {
  cash: number;
  properties: string[];
  get_out_of_jail_cards: number;
};

export interface TradePayload extends Record<string, unknown> {
  initiator_player_id: string;
  counterparty_player_id: string;
  exchange_index: number;
  max_exchanges: number;
  offer: TradeBundle;
  request: TradeBundle;
  reason?: string;
}

export type TradeProposedEvent = BaseEvent<"TRADE_PROPOSED", TradePayload>;

export type TradeCounteredEvent = BaseEvent<"TRADE_COUNTERED", TradePayload>;

export type TradeAcceptedEvent = BaseEvent<"TRADE_ACCEPTED", TradePayload>;

export type TradeRejectedEvent = BaseEvent<"TRADE_REJECTED", TradePayload>;

export type TradeExpiredEvent = BaseEvent<"TRADE_EXPIRED", TradePayload>;

export type RentPaidEvent = BaseEvent<"RENT_PAID", {
  from_player_id: string;
  to_player_id: string;
  amount: number;
  space_index: number;
}>;

export type SentToJailEvent = BaseEvent<"SENT_TO_JAIL", {
  player_id: string;
  reason: string;
}>;

export type CardDrawnEvent = BaseEvent<"CARD_DRAWN", {
  deck_type: "CHANCE" | "COMMUNITY_CHEST";
  card_id: string;
}>;

type BuildingPayload = { player_id: string; space_index: number; count: number };
type MortgagePayload = { player_id: string; space_index: number; amount: number };

export type HouseBuiltEvent = BaseEvent<"HOUSE_BUILT", BuildingPayload>;

export type HotelBuiltEvent = BaseEvent<"HOTEL_BUILT", BuildingPayload>;

export type HouseSoldEvent = BaseEvent<"HOUSE_SOLD", BuildingPayload>;

export type HotelSoldEvent = BaseEvent<"HOTEL_SOLD", BuildingPayload>;

export type PropertyMortgagedEvent = BaseEvent<"PROPERTY_MORTGAGED", MortgagePayload>;

export type PropertyUnmortgagedEvent = BaseEvent<"PROPERTY_UNMORTGAGED", MortgagePayload>;

export type TurnEndedEvent = BaseEvent<"TURN_ENDED", Record<string, never>>;

export type GameEndedEvent = BaseEvent<"GAME_ENDED", {
  winner_player_id: string;
  reason: string;
}>;

export type LlmDecisionRequestedEvent = BaseEvent<"LLM_DECISION_REQUESTED", {
  decision_id: string;
  player_id: string;
  decision_type: string;
}>;

export type LlmDecisionResponseEvent = BaseEvent<"LLM_DECISION_RESPONSE", {
  decision_id: string;
  player_id: string;
  action_name: string;
  valid: boolean;
  error: string | null;
}>;

export type LlmPublicMessageEvent = BaseEvent<"LLM_PUBLIC_MESSAGE", {
  player_id: string;
  message: string;
  decision_id?: string;
}>;

export type LlmPrivateThoughtEvent = BaseEvent<"LLM_PRIVATE_THOUGHT", {
  player_id: string;
  thought: string;
  decision_id?: string;
}>;

export type Event =
  | GameStartedEvent
  | TurnStartedEvent
  | DiceRolledEvent
  | PlayerMovedEvent
  | CashChangedEvent
  | PropertyPurchasedEvent
  | PropertyTransferredEvent
  | AuctionStartedEvent
  | AuctionBidPlacedEvent
  | AuctionPlayerDroppedEvent
  | AuctionEndedEvent
  | TradeProposedEvent
  | TradeCounteredEvent
  | TradeAcceptedEvent
  | TradeRejectedEvent
  | TradeExpiredEvent
  | RentPaidEvent
  | SentToJailEvent
  | CardDrawnEvent
  | HouseBuiltEvent
  | HotelBuiltEvent
  | HouseSoldEvent
  | HotelSoldEvent
  | PropertyMortgagedEvent
  | PropertyUnmortgagedEvent
  | TurnEndedEvent
  | GameEndedEvent
  | LlmDecisionRequestedEvent
  | LlmDecisionResponseEvent
  | LlmPublicMessageEvent
  | LlmPrivateThoughtEvent;
