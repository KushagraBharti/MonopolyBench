"""Private, lossless evidence. One verified ledger pass for any number of selected trajectories."""
from collections import defaultdict
from contextlib import nullcontext
import json
import os
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

from . import collect, ledger, usage
from .funding import require
from .prepare import checksum, digest, encode, private_root, staged_directory

GROUPS = ("failure_or_missing", "ordinary", "blocked", "above_requested_output", "missing_token_counts")


def member(filename):
    info = ZipInfo(filename)  # Stable timestamps make a second export byte-comparable.
    info.compress_type = ZIP_DEFLATED
    return info


def artifacts(position, records):
    yield "state/opening.json", encode(position.opening_snapshot) + b"\n"
    events, actions, decisions = list(position.opening_events), [], []
    for i, move in enumerate(position.transitions):
        d, changes = move["decision"], move["events"]
        decisions.append(d)
        actions.append({"decision_id": d["decision_id"], "source": "prior" if i == 0 else "respondent",
                        "action": move["action"], "first_seq": changes[0]["seq"], "last_seq": changes[-1]["seq"]})
        events.extend(changes)
        yield "state/" + d["decision_id"] + ".after.json", encode(move["after"]) + b"\n"
    if position.pending:
        decisions.append(position.pending)
    for record in records:
        prefix = "prompts/" + record.row["decision"] + ".attempt-0"
        yield prefix + ".request.json", record.request
        if record.row["code"]:
            yield prefix + ".response.bin", record.response
        yield prefix + ".meta.json", encode(usage.step_record(record)) + b"\n"
    for stem, rows in (("events", events), ("decisions", decisions), ("actions", actions)):
        yield stem + ".jsonl", b"".join(encode(r) + b"\n" for r in rows)


def select(folder, report_sha, identity, expected, groups):
    stage = folder / "analysis"
    raw = (stage / "manifest.json").read_bytes()
    require(digest(raw) == report_sha, "Review manifest changed")
    manifest = json.loads(raw)
    queue = (stage / "review_queue.json").read_bytes()
    require(manifest["ledger_sha256"] == expected and manifest["plan_sha256"] == identity
            and digest(queue) == manifest["files"]["review_queue.json"], "Wrong or changed review queue")
    wanted = defaultdict(list)
    for name, flags in json.loads(queue).items():
        for group in GROUPS:
            if group in groups:
                for slot in flags[group]:
                    require(type(slot) is int and slot >= 0, "Invalid review slot")
                    wanted[name, slot].append(group)
    return wanted


def export(folder, expected, destination, *, single=None, report_sha=None, groups=GROUPS):
    folder, destination = private_root(folder), private_root(destination)
    require(not any(destination.is_relative_to(folder / part) for part in ("analysis", "collection", "parents")),
            "Keep traces separate from the original evidence")
    require((single is None) != (report_sha is None), "Select one slot or a pinned review queue")
    require(groups and set(groups) <= set(GROUPS), "Unknown review group")
    design, plan, identity = collect.load(folder)
    path = folder / "collection/ledger.sqlite"
    wanted = {single: []} if single is not None else select(folder, report_sha, identity, expected, groups)
    index = []

    def capture(slot, cell, route, position, records, stop, replay):
        name = route["name"]
        if (name, slot) not in wanted:
            return
        reasons = wanted.pop((name, slot))
        require(records and replay, "No attempt for slot")
        directory = f"trace-{len(index) + 1:05d}/" if bundle else ""

        def write(filename, raw):
            if bundle:
                bundle.writestr(member(directory + filename), raw)
            else:
                target = stage / filename
                target.parent.mkdir(exist_ok=True)
                target.write_bytes(raw)
            return digest(raw)

        hashes = {k: write(k, raw) for k, raw in artifacts(position, records)}
        manifest = {"ledger_sha256": expected, "plan_sha256": identity, "slot": slot, "route": name,
                    "cell": cell, "position": position.case,
                    "pending_decision_id": position.pending["decision_id"] if position.pending else None,
                    "replay_sha256": replay.hex(), "files": dict(sorted(hashes.items()))}
        commitment = write("manifest.json", encode(manifest) + b"\n")
        index.append({"slot": slot, "route": name, "groups": reasons, "directory": directory,
                      "manifest_sha256": commitment})

    with staged_directory(destination) as stage, ledger.locked(path, identity) as db:
        require(ledger.is_closed(db) and checksum(path) == expected, "Unsealed or changed ledger")
        archive = stage / "traces.zip"
        with (ZipFile(archive, "x") if single is None else nullcontext()) as bundle:
            collect.walk(db, design, plan, observe=capture)
            require(not wanted, "Unknown route or slot")
            if bundle:
                catalog = {"schema": "financing-traces/v1", "ledger_sha256": expected, "report_sha256": report_sha,
                           "groups": sorted(set(groups)), "traces": index}
                bundle.writestr(member("index.json"), encode(catalog) + b"\n")
        if single is None:
            with archive.open("rb") as f:
                os.fsync(f.fileno())
            return {"traces": len(index), "bytes": archive.stat().st_size, "sha256": checksum(archive)}


def extract(folder, expected, name, slot, destination):
    """Expand one trajectory, including its supplied prior pledge and any pending decision."""
    return export(folder, expected, destination, single=(name, slot))
