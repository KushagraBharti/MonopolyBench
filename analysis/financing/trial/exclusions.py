"""Rebuild public digests from existing ownership records only. No experiment code."""
from hashlib import sha256
import json
from pathlib import Path
import sys
from zipfile import ZipFile

from ..portfolios import BOARD, footprint, make_deeds

HISTORY = {
    "full_bank/inputs/entries.jsonl": "bae2975d11bb5c1bccf9ce8ff4a06153b305af7b1956c9ec089cfdd0df4e5b8c",
    "cash_transfer/earlier_outcomes.jsonl": "65d613795e287d2a10308538bf45f5029dce2bd2d3c09518bc66e372e8cc5958",
}
# Exclude both hand-worked examples and the discarded cap-only design example.
EXAMPLES = (
    "PACIFIC_AVENUE NORTH_CAROLINA_AVENUE READING_RAILROAD PENNSYLVANIA_RAILROAD SHORT_LINE "
    "VIRGINIA_AVENUE ST_CHARLES_PLACE STATES_AVENUE BOARDWALK ILLINOIS_AVENUE",
    "PACIFIC_AVENUE NORTH_CAROLINA_AVENUE READING_RAILROAD PENNSYLVANIA_RAILROAD SHORT_LINE "
    "VIRGINIA_AVENUE ST_CHARLES_PLACE STATES_AVENUE BOARDWALK ATLANTIC_AVENUE",
    "BOARDWALK ST_JAMES_PLACE KENTUCKY_AVENUE READING_RAILROAD PENNSYLVANIA_RAILROAD B_O_RAILROAD "
    "SHORT_LINE VIRGINIA_AVENUE ILLINOIS_AVENUE PARK_PLACE",
)


def identities(deeds, prior=None):
    """Also block a rearrangement of identical dollar amounts under new deed names."""
    result = {footprint(deeds)}
    for old in deeds:
        if prior is None or old["key"] == prior:
            pool = sorted(d["principal"] for d in deeds if d["key"] != old["key"])
            result.add(sha256(("pool:" + ",".join(map(str, pool))).encode()).hexdigest())
    return result


def historical(path):
    holdings = {tuple(sorted(row.split())) for row in EXAMPLES}
    with ZipFile(path) as archive:
        for name, expected in HISTORY.items():
            raw = archive.read(name)
            if sha256(raw).hexdigest() != expected:
                raise ValueError(f"Historical source mismatch in {name}")
            for line in raw.splitlines():
                row = json.loads(line)
                items = row["holdings"] if "holdings" in row else row["holding_state"]
                if len(items) == 10:
                    holdings.add(tuple(sorted(d.get("space_key") or d["key"] for d in items)))
    if len(holdings) != 8 + len(EXAMPLES):
        raise ValueError("Historical ownership census differs")
    deeds = {d["key"]: d for d in make_deeds(json.loads(BOARD.read_bytes()))}
    return sorted(set().union(*(identities([deeds[k] for k in row]) for row in holdings)))


if __name__ == "__main__":
    print(*historical(Path(sys.argv[1])), sep="\n")
