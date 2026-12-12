"""Time local export code on literal unit-test data and padded I/O records, never on saved games."""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
import platform
import resource
import runpy
import statistics
import subprocess
import sys
import tarfile
from tempfile import TemporaryDirectory
import time

ROOT = Path(__file__).resolve().parents[1]
BASE = "b96ba5e04ab629bdfbce0be75df3baac74a90869"
BEFORE_PLOTS = "728cba134fc0d0fd8e10d73feb2e3ea989f99137"
AFTER_PLOTS = "69653c2672e03fab64a17f6fce1546c9e78557a4"
SHARED_BOARD = "40c19a7fbb799a8796a86f0799133b61d746f063"
MATCHED = ("cloud-prior", "cloud-plots", "cloud-shared")
LOGS = ("events.jsonl", "actions.jsonl", "decisions.jsonl")
SRC = Path("python/packages/telemetry/src")


def _pad(directory: Path) -> None:
    directory.mkdir(parents=True)
    with ((directory / LOGS[0]).open("w") as events, (directory / LOGS[1]).open("w") as actions,
          (directory / LOGS[2]).open("w") as decisions):
        for i in range(512):
            key = str(i)
            header = dict(run_id="io", player_id="seat", decision_id=key, turn_index=i, decision_type="record")
            action = dict(action="record", decision_id=key, args={})
            for offset, kind in enumerate(("LLM_DECISION_REQUESTED", "LLM_DECISION_RESPONSE")):
                print(json.dumps(dict(seq=2*i+offset, event_id=("e" if offset else "r")+key, type=kind,
                                      run_id="io", turn_index=i, payload={"decision_id": key})), file=events)
            print(json.dumps(dict(decision_id=key, actor_player_id="seat", action=action)), file=actions)
            print(json.dumps(dict(header, phase="decision_started", padding="X"*16384)), file=decisions)
            print(json.dumps(dict(header, phase="decision_resolved", final_action=action, applied=True,
                                  emitted_event_ids=["e"+key], padding="Y"*32768)), file=decisions)


def _worker(mode: str, home: Path, folder: Path) -> dict:
    sys.path[:0] = [str(home / SRC), str(home)]
    run = folder / "run"
    reads: Counter[str] = Counter()
    tracked = {str(run / k): k for k in LOGS}
    inputs = {str(p): p.stat().st_size for p in run.rglob("*") if p.is_file()}
    inputs[str(home / "contracts/data/board.json")] = (home / "contracts/data/board.json").stat().st_size
    input_reads: Counter[str] = Counter()

    def opened(event, args):
        if event == "open" and args[0] in tracked:
            reads[tracked[args[0]]] += 1
        if event == "open" and args[0] in inputs:
            input_reads[args[0]] += 1
        if event in {"socket.connect", "socket.sendto"}:
            raise RuntimeError("Profiling must stay offline")

    sys.addaudithook(opened)
    if mode.startswith("io"):
        from monopoly_telemetry.research_logs import read_logs
        from monopoly_telemetry.writer_jsonl import read_jsonl_strict

        start = time.perf_counter()
        if mode == "io-original":
            # The two v1 loader bodies. Release each temporary first pass before starting the second.
            for k in LOGS:
                with (run / k).open(encoding="utf-8") as f:
                    [json.loads(line.strip()) for line in f if line.strip()]
            events, actions, decisions = (
                [json.loads(line) for line in (run / k).read_text(encoding="utf-8").splitlines() if line.strip()]
                for k in LOGS
            )
        elif mode == "io-once":
            events, actions, decisions = (read_jsonl_strict(run / k) for k in LOGS)
        else:
            logs = read_logs(run, review=True)
            events, actions, decisions = logs.events, logs.actions, list(logs.decisions.values())
        elapsed = time.perf_counter() - start
        evidence = [[{k: v for k, v in e.items() if k != "source_decision_id"} for e in events], actions,
                    [[d["decision_id"], d["player_id"], d["turn_index"], d["emitted_event_ids"], d["final_action"]]
                     for d in decisions if d["phase"] == "decision_resolved"]]
        digest = sha256(json.dumps(evidence, sort_keys=True).encode()).hexdigest()
        units = len(actions)
    else:
        start = time.perf_counter()
        from scripts import standardize_saved_games as standard
        standard.SAVED_ROOT = folder.parent
        if mode == "cloud-original":
            setattr(standard, "GLOBAL_ARCHIVE_ROOT", folder.parent / "archive")
        if mode == "tables":
            standard.export_archive(folder, folder.parent / "tables", plots=False)
        else:
            standard.generate_analysis(folder)
        elapsed = time.perf_counter() - start
        units, digest = 1, None
    rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    output = folder.parent / "tables" if mode == "tables" else folder
    # Digest outside the timer. Only compare byte identity across the two
    # pinned optimizations. Subsequent releases can change the table schema.
    product = {p.relative_to(output).as_posix(): p for p in output.rglob("*") if p.is_file() and run not in p.parents}
    all_files = None
    if mode in MATCHED or mode == "cloud-current":
        mapping = {k: sha256(v.read_bytes()).hexdigest() for k, v in product.items()}
        if "analysis/manifest.json" not in mapping:
            raise ValueError("No analysis product")
        evidence = {k: v for k, v in mapping.items() if not k.endswith(".png")}
        digest = sha256(json.dumps(evidence, sort_keys=True).encode()).hexdigest()
        all_files = sha256(json.dumps(mapping, sort_keys=True).encode()).hexdigest()
    return {"mode": mode, "seconds": elapsed, "units_per_second": units / elapsed, "product_sha256": all_files,
            "input_bytes": sum(inputs[k] * n for k, n in input_reads.items()),
            "input_opens": sum(input_reads.values()),
            "peak_mib": rss / (2**20 if sys.platform == "darwin" else 1024), "common_sha256": digest,
            "journal_opens": sum(reads.values()), "journal_bytes": sum(n * (run / k).stat().st_size for k, n in reads.items()),
            "product_bytes": sum(p.stat().st_size for p in product.values())}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repeat", type=int, default=5)
    parser.add_argument("--io-only", action="store_true", help="Skip PNG and table generation")
    args = parser.parse_args()
    if args.repeat < 2:
        parser.error("Repeat at least twice")
    out = ROOT / "output"
    out.mkdir(exist_ok=True)
    modes = ["io-original", "io-once", "io-projected"]
    with TemporaryDirectory(dir=out) as tmp:
        scratch = Path(tmp)
        _pad(scratch / "bytes/run")
        refs = {"cloud-original": BASE, "cloud-prior": BEFORE_PLOTS, "cloud-plots": AFTER_PLOTS,
                "cloud-shared": SHARED_BOARD}
        homes = {m: scratch / m for m in refs}
        if not args.io_only:
            for mode, ref in refs.items():
                tree = subprocess.check_output(["git", "archive", ref, "scripts/standardize_saved_games.py",
                                                str(SRC), "contracts/data/board.json"], cwd=ROOT)
                with tarfile.open(fileobj=BytesIO(tree)) as archive:
                    archive.extractall(homes[mode], filter="data")
            factory = runpy.run_path(str(ROOT / "python/packages/telemetry/tests/test_expanded_metrics.py"))["_make_saved_game"]
            modes += ["cloud-original", *MATCHED, "cloud-current", "tables"]
        fixtures = set()
        samples = defaultdict(list)
        for i in range(args.repeat + 1):
            for mode in (modes if i % 2 == 0 else modes[::-1]):
                home = homes.get(mode, ROOT)
                folder = scratch / "bytes"
                if not mode.startswith("io"):
                    folder = scratch / f"{i}-{mode}" / "fixture"
                    factory(folder)
                    files = {p.relative_to(folder).as_posix(): sha256(p.read_bytes()).hexdigest()
                             for p in (folder / "run").rglob("*") if p.is_file()}
                    files["board"] = sha256((home / "contracts/data/board.json").read_bytes()).hexdigest()
                    fixtures.add(sha256(json.dumps(files, sort_keys=True).encode()).hexdigest())
                command = ("import runpy, sys, json, pathlib; worker = runpy.run_path(sys.argv[1])['_worker']; "
                           "print(json.dumps(worker(sys.argv[2], pathlib.Path(sys.argv[3]), pathlib.Path(sys.argv[4]))))")
                raw = subprocess.check_output([sys.executable, "-B", "-c", command, str(Path(__file__).resolve()),
                                               mode, str(home), str(folder)], cwd=home, env={**os.environ, "MPLBACKEND": "Agg"})
                result = json.loads(raw)
                if i:
                    samples[mode].append(result)
        if len({r["common_sha256"] for mode in modes[:3] for r in samples[mode]}) != 1:
            raise ValueError("Loader projections differ")
        if not args.io_only:
            if len(fixtures) != 1:
                raise ValueError("Export inputs differ")
            if len({r["common_sha256"] for m in MATCHED for r in samples[m]}) != 1:
                raise ValueError("Rendering changed the non-PNG export")
            if len({r["product_sha256"] for m in MATCHED[1:] for r in samples[m]}) != 1:
                raise ValueError("Sharing the board changed the export")
            if len({r["product_sha256"] for r in samples["cloud-current"]}) != 1:
                raise ValueError("Repeated exports of the same inputs differ")
        metrics = ("seconds", "units_per_second", "peak_mib", "journal_opens", "journal_bytes", "input_opens",
                   "input_bytes", "product_bytes")
        summary = {m: {k: [func(r[k] for r in samples[m]) for func in (min, statistics.median, max)]
                       for k in metrics} for m in modes}
        print(json.dumps({"python": platform.python_version(), "platform": platform.platform(), "base": BASE,
                          "before_plots": BEFORE_PLOTS, "after_plots": AFTER_PLOTS, "shared_board": SHARED_BOARD,
                          "input_sha256": next(iter(fixtures), None),
                          "min_median_max": summary, "samples": samples}, indent=2))


if __name__ == "__main__":
    main()
