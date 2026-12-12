import type { ActionName } from "./actions";
import type { SchemaVersion, StateSnapshot } from "./state";

export type DecisionType =
  | "PRE_ROLL"
  | "POST_LAND"
  | "JAIL_DECISION"
  | "BUY_OR_AUCTION_DECISION"
  | "POST_TURN_ACTION_DECISION"
  | "LIQUIDATION_DECISION"
  | "AUCTION_BID_DECISION"
  | "TRADE_PROPOSE_DECISION"
  | "TRADE_RESPONSE_DECISION"
  | "END_TURN";

export interface UiHints {
  highlight_space_indices?: number[];
}

export interface EmptyArgsSchema {
  type: "object";
  additionalProperties: false;
}

export interface SpaceIndexArgsSchema {
  type: "object";
  additionalProperties: false;
  required: ["space_index"];
  properties: {
    space_index: {
      type: "integer";
      minimum: 0;
      maximum: 39;
    };
  };
}

export interface NoopArgsSchema {
  type: "object";
  additionalProperties: false;
  required: ["reason"];
  properties: {
    reason: {
      type: "string";
    };
  };
}

export interface SpaceKeyArgsSchema {
  type: "object";
  additionalProperties: false;
  required: ["space_key"];
  properties: {
    space_key: {
      type: "string";
    };
  };
}

export interface BidAmountArgsSchema {
  type: "object";
  additionalProperties: false;
  required: ["bid_amount"];
  properties: {
    bid_amount: {
      type: "integer";
      minimum: 0;
    };
  };
}

export interface TradeBundleSchema {
  type: "object";
  additionalProperties: false;
  required: ["cash", "properties", "get_out_of_jail_cards"];
  properties: {
    cash: {
      type: "integer";
      minimum: 0;
    };
    properties: {
      type: "array";
      items: {
        type: "string";
      };
    };
    get_out_of_jail_cards: {
      type: "integer";
      minimum: 0;
    };
  };
}

export interface ProposeTradeArgsSchema {
  type: "object";
  additionalProperties: false;
  required: ["to_player_id", "offer", "request"];
  properties: {
    to_player_id: {
      type: "string";
    };
    offer: TradeBundleSchema;
    request: TradeBundleSchema;
  };
}

export interface CounterTradeArgsSchema {
  type: "object";
  additionalProperties: false;
  required: ["offer", "request"];
  properties: {
    offer: TradeBundleSchema;
    request: TradeBundleSchema;
  };
}

export interface BuildPlanItemSchema {
  type: "object";
  /** The engine sets false. Frozen v1 fixtures omit this field. */
  additionalProperties?: false;
  required: ["space_key", "kind", "count"];
  properties: {
    space_key: {
      type: "string";
    };
    kind: {
      type: "string";
      enum: ["HOUSE", "HOTEL"];
    };
    count: {
      type: "integer";
      minimum: 1;
    };
  };
}

export interface BuildPlanArgsSchema {
  type: "object";
  additionalProperties: false;
  required: ["build_plan"];
  properties: {
    build_plan: {
      type: "array";
      minItems: 1;
      items: BuildPlanItemSchema;
    };
  };
}

export interface SellPlanArgsSchema {
  type: "object";
  additionalProperties: false;
  required: ["sell_plan"];
  properties: {
    sell_plan: {
      type: "array";
      minItems: 1;
      items: BuildPlanItemSchema;
    };
  };
}

export interface BaseLegalAction {
  ui_hints?: UiHints;
}

interface MenuItem<Name extends ActionName, Arguments> extends BaseLegalAction {
  action: Name;
  args_schema: Arguments;
}

export type RollDiceLegalAction = MenuItem<"ROLL_DICE", EmptyArgsSchema>;
export type BuyPropertyLegalAction = MenuItem<"buy_property", EmptyArgsSchema>;
export type StartAuctionLegalAction = MenuItem<"start_auction", EmptyArgsSchema>;
export type BidAuctionLegalAction = MenuItem<"bid_auction", BidAmountArgsSchema>;
export type DropOutLegalAction = MenuItem<"drop_out", EmptyArgsSchema>;
export type ProposeTradeLegalAction = MenuItem<"propose_trade", ProposeTradeArgsSchema>;
export type AcceptTradeLegalAction = MenuItem<"accept_trade", EmptyArgsSchema>;
export type RejectTradeLegalAction = MenuItem<"reject_trade", EmptyArgsSchema>;
export type CounterTradeLegalAction = MenuItem<"counter_trade", CounterTradeArgsSchema>;
export type PayJailFineLegalAction = MenuItem<"pay_jail_fine", EmptyArgsSchema>;
export type UseJailCardLegalAction = MenuItem<"use_get_out_of_jail_card", EmptyArgsSchema>;
export type RollForDoublesLegalAction = MenuItem<"roll_for_doubles", EmptyArgsSchema>;
export type EndTurnLegalAction = MenuItem<"end_turn", EmptyArgsSchema>;
export type MortgagePropertyLegalAction = MenuItem<"mortgage_property", SpaceKeyArgsSchema>;
export type UnmortgagePropertyLegalAction = MenuItem<"unmortgage_property", SpaceKeyArgsSchema>;
export type BuildHousesOrHotelLegalAction = MenuItem<"build_houses_or_hotel", BuildPlanArgsSchema>;
export type SellHousesOrHotelLegalAction = MenuItem<"sell_houses_or_hotel", SellPlanArgsSchema>;
export type DeclareBankruptcyLegalAction = MenuItem<"declare_bankruptcy", EmptyArgsSchema>;
export type NoopLegalAction = MenuItem<"NOOP", NoopArgsSchema>;

export type LegalAction =
  | RollDiceLegalAction
  | BuyPropertyLegalAction
  | StartAuctionLegalAction
  | BidAuctionLegalAction
  | DropOutLegalAction
  | ProposeTradeLegalAction
  | AcceptTradeLegalAction
  | RejectTradeLegalAction
  | CounterTradeLegalAction
  | PayJailFineLegalAction
  | UseJailCardLegalAction
  | RollForDoublesLegalAction
  | EndTurnLegalAction
  | MortgagePropertyLegalAction
  | UnmortgagePropertyLegalAction
  | BuildHousesOrHotelLegalAction
  | SellHousesOrHotelLegalAction
  | DeclareBankruptcyLegalAction
  | NoopLegalAction;

export interface DecisionPoint {
  schema_version: SchemaVersion;
  run_id: string;
  decision_id: string;
  turn_index: number;
  player_id: string;
  decision_type: DecisionType;
  state: StateSnapshot;
  legal_actions: LegalAction[];
  post_turn?: {
    options: {
      can_trade_with: string[];
      max_trade_exchanges?: number;
      mortgageable_space_indices: number[];
      unmortgageable_space_indices: number[];
      buildable_space_indices: number[];
      sellable_building_space_indices: number[];
    };
  };
  liquidation?: {
    owed_amount: number;
    owed_to_player_id?: string | null;
    reason: string;
    shortfall: number;
    options: {
      mortgageable_space_indices: number[];
      sellable_building_space_indices: number[];
    };
  };
}
