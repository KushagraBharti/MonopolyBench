"""Read the board contract for offline reports without importing the engine."""
from __future__ import annotations

import json
import re
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Any


def load_board_spec() -> dict[str, Any]:
    for parent in Path(__file__).resolve().parents:
        path = parent / "contracts" / "data" / "board.json"
        if path.is_file():
            return json.loads(path.read_text(encoding="utf-8"))
    raise RuntimeError("Repo root not found (expected contracts/data/board.json).")


def normalize_space_key(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9]+", "_", name.strip()).strip("_").upper()


@dataclass(slots=True)
class Deed:
    index: int
    key: str
    kind: str
    group: str
    price: int
    house_cost: int
    owner_id: str | None = None
    mortgaged: bool = False
    houses: int = 0
    hotel: bool = False

    @property
    def building_value(self) -> int:
        return self.house_cost * (5 if self.hotel else self.houses)

    @property
    def mortgage_liability(self) -> int:
        return self.price // 2 if self.mortgaged else 0


class Holdings:
    """Project recorded deed events for both summary and scorecard valuations."""

    def __init__(self, board: dict[str, Any]):
        self.deeds: dict[int, Deed] = {}
        self.color_groups: dict[str, list[Deed]] = {}
        self.bankruptcy_losses: Counter[str] = Counter()
        self.creditors: dict[str, str] = {}
        costs = board["house_cost_by_group"]
        for space in board["spaces"]:
            if space.get("price") is None:
                continue
            group = space.get("color_group") or space["group"]
            deed = Deed(space["index"], normalize_space_key(space["name"]), space["kind"], group,
                        space["price"], costs.get(group, 0))
            self.deeds[deed.index] = deed
            if deed.kind == "PROPERTY":
                self.color_groups.setdefault(group, []).append(deed)

    def owned(self, player_id: str) -> list[Deed]:
        return [deed for deed in self.deeds.values() if deed.owner_id == player_id]

    def space_key(self, index: int) -> str:
        return self.deeds[index].key if index in self.deeds else f"SPACE_{index}"

    def observe(self, event_type: str, payload: dict[str, Any]) -> None:
        if event_type == "CASH_CHANGED" and payload.get("reason") == "BANKRUPTCY_ASSETS_TO_BANK":
            player_id = payload.get("player_id")
            if isinstance(player_id, str):
                for deed in self.owned(player_id):
                    self.bankruptcy_losses[player_id] += 1
                    deed.owner_id = None
                    deed.mortgaged = deed.hotel = False
                    deed.houses = 0
            return

        index = payload.get("space_index")
        if not isinstance(index, int) or index not in self.deeds:
            return
        deed = self.deeds[index]
        if event_type == "PROPERTY_PURCHASED":
            # The engine records transfers to a creditor as zero-price purchases.
            buyer = payload.get("player_id")
            if isinstance(buyer, str):
                if payload.get("price") == 0 and deed.owner_id is not None:
                    self.bankruptcy_losses[deed.owner_id] += 1
                    self.creditors[deed.owner_id] = buyer
                deed.owner_id = buyer
        elif event_type == "PROPERTY_TRANSFERRED":
            deed.owner_id = payload.get("to_player_id")
            deed.mortgaged = bool(payload.get("mortgaged", deed.mortgaged))
        elif event_type in {"PROPERTY_MORTGAGED", "PROPERTY_UNMORTGAGED"}:
            deed.mortgaged = event_type == "PROPERTY_MORTGAGED"
        elif event_type in {"HOUSE_BUILT", "HOUSE_SOLD"}:
            count = payload.get("count", 0)
            if isinstance(count, int):
                deed.houses += count if event_type == "HOUSE_BUILT" else -count
        elif event_type in {"HOTEL_BUILT", "HOTEL_SOLD"}:
            deed.hotel = event_type == "HOTEL_BUILT"
            deed.houses = 0 if deed.hotel else 4
