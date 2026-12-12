"""Read the board contract for offline reports without importing the engine."""
from __future__ import annotations

import json
import re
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
