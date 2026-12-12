import type { SchemaVersion } from "./state";

export type ActionName = Action["action"];

export type EmptyArgs = Record<string, never>;
export type SpaceKeyArgs = { space_key: string };
export type BidAuctionArgs = { bid_amount: number };
export type TradeBundle = {
  cash: number;
  properties: string[];
  get_out_of_jail_cards: number;
};
export type TradeOfferArgs = { offer: TradeBundle; request: TradeBundle };
export type ProposeTradeArgs = TradeOfferArgs & { to_player_id: string };

export type BuildingKind = "HOUSE" | "HOTEL";

export interface BuildPlanItem {
  space_key: string;
  kind: BuildingKind;
  count: number;
}

export interface BuildPlanArgs {
  build_plan: BuildPlanItem[];
}

export interface SellPlanArgs {
  sell_plan: BuildPlanItem[];
}

export interface BaseAction<Name extends string = ActionName, Args extends object = object> {
  schema_version: SchemaVersion;
  decision_id: string;
  action: Name;
  args: Args;
  public_message?: string;
  private_thought?: string;
}

export type RollDiceAction = BaseAction<"ROLL_DICE", EmptyArgs>;
export type BuyPropertyAction = BaseAction<"buy_property", EmptyArgs>;
export type StartAuctionAction = BaseAction<"start_auction", EmptyArgs>;
export type BidAuctionAction = BaseAction<"bid_auction", BidAuctionArgs>;
export type DropOutAction = BaseAction<"drop_out", EmptyArgs>;
export type ProposeTradeAction = BaseAction<"propose_trade", ProposeTradeArgs>;
export type AcceptTradeAction = BaseAction<"accept_trade", EmptyArgs>;
export type RejectTradeAction = BaseAction<"reject_trade", EmptyArgs>;
export type CounterTradeAction = BaseAction<"counter_trade", TradeOfferArgs>;
export type PayBailAction = BaseAction<"pay_jail_fine", EmptyArgs>;
export type UseJailCardAction = BaseAction<"use_get_out_of_jail_card", EmptyArgs>;
export type RollForDoublesAction = BaseAction<"roll_for_doubles", EmptyArgs>;
export type EndTurnAction = BaseAction<"end_turn", EmptyArgs>;
export type MortgagePropertyAction = BaseAction<"mortgage_property", SpaceKeyArgs>;
export type UnmortgagePropertyAction = BaseAction<"unmortgage_property", SpaceKeyArgs>;
export type BuildHousesOrHotelAction = BaseAction<"build_houses_or_hotel", BuildPlanArgs>;
export type SellHousesOrHotelAction = BaseAction<"sell_houses_or_hotel", SellPlanArgs>;
export type DeclareBankruptcyAction = BaseAction<"declare_bankruptcy", EmptyArgs>;
export type NoopAction = BaseAction<"NOOP", { reason: string }>;

export type Action =
  | RollDiceAction
  | BuyPropertyAction
  | StartAuctionAction
  | BidAuctionAction
  | DropOutAction
  | ProposeTradeAction
  | AcceptTradeAction
  | RejectTradeAction
  | CounterTradeAction
  | PayBailAction
  | UseJailCardAction
  | RollForDoublesAction
  | EndTurnAction
  | MortgagePropertyAction
  | UnmortgagePropertyAction
  | BuildHousesOrHotelAction
  | SellHousesOrHotelAction
  | DeclareBankruptcyAction
  | NoopAction;
