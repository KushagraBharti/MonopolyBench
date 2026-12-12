"""Verify archival bytes and source identities without dispatching, scoring or modifying a game."""
from __future__ import annotations

import argparse
import csv
from hashlib import sha256
import io
from itertools import product
import json
from pathlib import Path
import subprocess
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
ARCHIVE = ROOT / "analysis/research_protocol"
INDEX = ROOT / "docs/research_protocol/archive.json"
REVIEWS = {
    "frontier-191-mock-83265-81ed4937-openai-gpt-5-5": "mock-83265-81ed4937",
    "frontier-mini-273-mock-44910-42ec35c5-gemini-3-flash-preview": "mock-44910-42ec35c5",
}
REVIEW_CONTRACT = "d1fd4544f9104532701549347067d86630f041a932b64ad829d53b2f3e6cef18"
Row = dict[str, Any]


def require(ok: bool, problem: str) -> None:
    if not ok:
        raise ValueError(problem)


def digest(blob: bytes) -> str:
    return sha256(blob).hexdigest()


def tree(hashes: dict[str, str]) -> str:
    return digest(b"".join(f"{key}\0{value}\n".encode() for key, value in sorted(hashes.items())))


def index(rows: Any, key: str) -> dict[str, Row]:
    result = {}
    for row in rows:
        identifier = row[key]
        require(isinstance(identifier, str) and bool(identifier) and identifier not in result,
                f"Missing or duplicate {key}: {identifier!r}")
        result[identifier] = row
    return result


def review(folder: Path, run_id: str) -> int:
    """A header and a count alone let a repeated decision replace an omitted one."""
    root = folder / "analysis"
    raw = (root / "manifests/unified_qualitative_contract.json").read_bytes()
    require(digest(raw) == REVIEW_CONTRACT, f"{folder}: changed review contract")
    contract = json.loads(raw)
    require(all((root / name).is_file() for name in contract["required_paths"]), f"{folder}: incomplete review")
    require(json.loads((folder / "run/summary.json").read_bytes())["run_id"] == run_id, "Wrong source game")
    with (folder / "run/actions.jsonl").open("rb") as f:
        actions = index(map(json.loads, f), "decision_id")
    with (folder / "run/decisions.jsonl").open("rb") as f:
        resolved = index(({"decision_id": d["decision_id"], "player": d["player_id"], "action": d["final_action"]}
                          for d in map(json.loads, f) if d["phase"] == "decision_resolved"), "decision_id")
    require(bool(actions) and actions.keys() == resolved.keys(), "Unmatched actions and decisions")
    for key, a in actions.items():
        require(a["actor_player_id"] == resolved[key]["player"] and a["action"] == resolved[key]["action"],
                f"{key}: resolution and action differ")
    for name, fields in contract["csv_schemas"].items():
        with (root / "review" / name).open(encoding="utf-8-sig", newline="") as f:
            rows = csv.DictReader(f)
            require(rows.fieldnames == fields, f"{name}: header drift")
            if name == "decision_coverage.csv":
                coverage = index(rows, "decision_id")
                require(coverage.keys() == actions.keys(), "Missing or foreign decision coverage")
                for key, c in coverage.items():
                    a = actions[key]
                    require(c["player_id"] == a["actor_player_id"] and int(c["turn_index"]) == a["turn_index"]
                            and c["action_type"] == a["action"]["action"]
                            and json.loads(c["action_args_json"]) == a["action"]["args"], f"{key}: bad CSV link")
    remaining = set(actions)
    spec = contract["review_packet"]
    with (root / "review/review_packet.jsonl").open("rb") as f:
        for row in map(json.loads, f):
            require(row["schema_version"] == spec["schema_version"] and list(row) == spec["ordered_fields"],
                    "Unexpected packet schema or field order")
            if row["packet_type"] != "decision":
                continue
            key = row["decision_id"]
            require(key in remaining, f"{key}: extra decision packet")
            remaining.remove(key)
            a = actions[key]
            require(row["player_id"] == row["actor_player_id"] == a["actor_player_id"]
                    and row["turn_index"] == a["turn_index"] and row["chosen_action"] == row["applied_action"]
                    and all(row["applied_action"][k] == a["action"][k] for k in ("action", "args")),
                    f"{key}: packet and applied action disagree")
    require(not remaining, "Missing decision packets")
    return len(actions)


def archive_files(root: Path, catalog: Row) -> tuple[dict[str, str], dict[str, str], dict[str, bytes]]:
    # One read per path. Store digests and just the small inputs used for structural checks.
    raw, original, inputs = {}, {}, {}
    for path in sorted(root.rglob("*")):
        require(not path.is_symlink(), f"{path}: linked archival evidence")
        if not path.is_file():
            continue
        key, data = path.relative_to(root).as_posix(), path.read_bytes()
        raw[key] = digest(data)
        # The fixture extractor copied selection.json unchanged. The authoring
        # machine wrote the other multi-line outputs with CRLF.
        original[key] = raw[key] if path.name == "selection.json" else digest(data.replace(b"\n", b"\r\n"))
        if path.name in {"generated_hashes.json", "manifest.json", "execution_precheck.json",
                         "calls.jsonl", "e1_validation.json", "calibration_manifest.json",
                         "packets.jsonl", "adjudication.csv"} or path.name.startswith("coder_"):
            inputs[key] = data
    require(len(raw) == catalog["protocol_files"] and tree(raw) == catalog["protocol_sha256"],
            "The deposited protocol tree changed. Check Git, untracked files and line endings.")
    return raw, original, inputs


def fixtures(version: int, data: dict[str, bytes], hashes: dict[str, str]) -> Row:
    suffix = "" if version == 1 else "_v2"
    base = "architecture_proof/fixtures" + suffix + "/"
    plan = "architecture_proof/repetition_plan" + suffix + "/"
    meta = json.loads(data[base + "manifest.json"])
    files = {k.removeprefix(base): v for k, v in hashes.items() if k.startswith(base) and k != base + "manifest.json"}
    require(tree(files) == meta["collection_tree_sha256"] and files["selection.json"] == meta["selection_sha256"],
            f"{base}: authoring tree or selection mismatch")
    selected = index(meta["fixtures"], "fixture_id")
    require(len(selected) == meta["fixture_count"] > 0, "Missing fixture")
    for key, row in selected.items():
        sub = row["relative_path"] + "/"
        require(tree({p.removeprefix(sub): h for p, h in files.items() if p.startswith(sub)})
                == row["fixture_tree_sha256"], f"{key}: fixture tree mismatch")
    m = json.loads(data[plan + "manifest.json"])
    pre = json.loads(data[f"pilot/fixture_repetition_execution_e0{suffix}/execution_precheck.json"])
    require(m["source_fixture_collection_tree_sha256"] == meta["collection_tree_sha256"]
            and m["source_fixture_manifest_sha256"] == hashes[base + "manifest.json"]
            and m["calls_jsonl_sha256"] == pre["plan"]["calls_sha256"] == hashes[plan + "calls.jsonl"]
            and pre["plan"]["manifest_sha256"] == hashes[plan + "manifest.json"], "Unbound precheck or repetition plan")
    require(pre["provider_calls"] == m["provider_calls"] == 0 and not pre["paid_execution"]["authorized"]
            and m["status"] == "planned_not_executed", "Unexpected execution evidence in the archive")
    models = index(m["models"], "model_id")
    pending = set(product(selected, models, range(m["repetitions_per_model_fixture"])))
    calls = index(map(json.loads, io.BytesIO(data[plan + "calls.jsonl"])), "repetition_id")
    require(len(calls) == m["planned_call_count"] == len(pending), "Call count mismatch")
    for rank, c in enumerate(calls.values()):
        cell = (c["fixture_id"], c["model_id"], c["repetition_index"])
        require(c["execution_rank"] == rank and c["status"] == "planned" and cell in pending, f"Invalid planned cell {cell}")
        pending.remove(cell)
        row = selected[c["fixture_id"]]
        require(all(c[k] == row[k] for k in ("source_run_id", "source_decision_id")), "Unbound decision")
        require(all(c[k] == models[c["model_id"]][k] for k in ("actor_id", "reasoning", "provider_constraint")),
                "Unbound model route")
        sub = row["relative_path"] + "/"
        for part, ext in (("system", "txt"), ("user", "json"), ("tools", "json")):
            filename = part + "." + ext
            require(files[sub + "source/original_" + filename] == files[sub + "reconstructed/regenerated_" + filename]
                    == c[part + "_sha256"], f"{sub}: {part} bytes differ from the plan")
    return {"fixtures": len(selected), "planned": len(calls), "executed": 0,
            "recorded_persisted_input_precheck": pre["prompt_integrity"]["passed"],
            "reconstructed_collection_sha256": tree(files)}


def calibration(data: dict[str, bytes]) -> Row:
    folder = "pilot/communication_calibration_e0/"
    packets = index(map(json.loads, io.BytesIO(data[folder + "packets.jsonl"])), "episode_id")
    for role in ("coder_a", "coder_b", "coder_c", "adjudication"):
        name = role if role == "adjudication" else role + "_labels"
        labels = csv.DictReader(io.StringIO(data[folder + name + ".csv"].decode("utf-8-sig"), newline=""))
        rows = index(labels, "episode_id")
        require(rows.keys() == packets.keys() and not any(value for r in rows.values()
                for k, value in r.items() if k != "episode_id"), "Changed coder returns")
        if role != "adjudication":
            copy = index(map(json.loads, io.BytesIO(data[folder + role + "_packets.jsonl"])), "episode_id")
            require(copy == packets, "Coder packets disagree")
    messages = [m for p in packets.values() for m in p["public_messages"]]
    self_reply = sum(any(m["speaker_id"] == p["public_messages"][0]["speaker_id"] for m in p["counterparty_messages"])
                     for p in packets.values() if p["public_messages"])
    frozen = json.loads(data[folder + "calibration_manifest.json"])
    require(not frozen["calibration_passed"] and frozen["human_coder_count_completed"] == 0, "Changed coding status")
    return {"packets": len(packets), "public_messages": len(messages),
            "messages_without_decision_ref": sum(not m.get("decision_ref") for m in messages),
            "first_speaker_in_counterparty_messages": self_reply,
            "packets_with_recipients": sum(bool(p["recipient_ids"]) for p in packets.values()),
            "coder_returns": 0}


def verify(catalog: Row) -> Row:
    raw, original, data = archive_files(ARCHIVE, catalog)
    crlf: dict[str, dict[str, int]] = {}
    for path, blob in data.items():
        if path.endswith("generated_hashes.json"):
            base = path.removesuffix("generated_hashes.json").removesuffix("provenance/")
            group = base.split("/")[1]
            for row in json.loads(blob)["files"]:
                key = base + row["relative_path"]
                require(row["sha256"] in {raw[key], original[key]}, f"{key}: unexplained byte change")
                counts = crlf.setdefault(group, {"checked": 0, "matched_only_after_crlf": 0})
                counts["checked"] += 1
                counts["matched_only_after_crlf"] += raw[key] != row["sha256"]
    proof = json.loads(data["architecture_proof/manifest.json"])
    for name, h in proof["generated_output_hashes"].items():
        require(original["architecture_proof/" + name] == h, "Unexplained architecture proof change")
    e1 = json.loads(data["pilot/e1_validation.json"])["execution_validation"]
    require(not e1["empirical_gate_passed"] and not e1["results_present"] and not e1["recorded_cell_count"],
            "Unexpected E1 result")
    return {
        "scope": "historical evidence only", "eligible_for_execution": False,
        "deposited_files": len(raw), "deposited_tree_sha256": tree(raw), "generated_file_checks": crlf,
        "historical_authoring_bytes": {f"v{v}": fixtures(v, data, original) for v in (1, 2)},
        "qualitative_decisions": {key: review(ROOT / "saved_games" / name, key) for name, key in REVIEWS.items()},
        "communication": calibration(data), "e1_planned": e1["planned_cell_count"], "e1_recorded": 0,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check-sources", action="store_true", help="Also require the pinned local Git objects")
    args = parser.parse_args()
    catalog = json.loads(INDEX.read_bytes())
    result = verify(catalog)
    if args.check_sources:
        for path, expected in catalog["retired"].items():
            source = subprocess.check_output(["git", "show", f"{catalog['revision']}:{path}"], cwd=ROOT)
            require(digest(source) == expected, f"{path}: incorrect archival source")
        result["verified_retired_sources"] = len(catalog["retired"])
    print(json.dumps(result, sort_keys=True, indent=2))


if __name__ == "__main__":
    main()
