"""Matched regrading in fresh processes. Traces and profiling run outside timing."""
import argparse
import cProfile
from hashlib import sha256
import json
from pathlib import Path
import resource
import subprocess
import sys
from time import perf_counter

from run import score

MODES = ["replay", "verify", "stream"]


def encode(row):
    return (json.dumps(row, separators=(",", ":")) + "\n").encode()


def worker(work, mode, trace=False):
    counters = {"steps": 0, "view_bytes": 0, "action_bytes": 0}
    digest = sha256()

    def record(view, action):
        for name, obj in (("view", view), ("action", action)):
            data = encode(obj)
            digest.update(data)
            counters[name + "_bytes"] += len(data)
        counters["steps"] += 1

    output = work / (mode + ".jsonl")
    start = perf_counter()
    with (work / "cases.jsonl").open("rb") as source, output.open("wb") as dest:
        for line in source:
            dest.write(encode(score(json.loads(line), mode, record if trace else None)))
    elapsed = perf_counter() - start
    rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return {"mode": mode, "seconds": elapsed, "rss_bytes": rss if sys.platform == "darwin" else rss * 1024,
            "rows": sha256(output.read_bytes()).hexdigest(),
            "trace": dict(counters, sha256=digest.hexdigest()) if trace else None}


def compare(rows, work):
    work.mkdir(parents=True, exist_ok=False)
    cases = work / "cases.jsonl"
    with rows.open("rb") as source, cases.open("xb") as dest:
        n = 0
        for line in source:
            dest.write(encode(json.loads(line)["case"]))
            n += 1
    expected = sha256(rows.read_bytes()).hexdigest()
    print(json.dumps({"portfolios": n, "bytes_in": cases.stat().st_size, "bytes_out": rows.stat().st_size}))
    baseline = None
    for mode in MODES:
        trial = worker(work, mode, trace=True)
        if trial["rows"] != expected or baseline and baseline != trial["trace"]:
            raise ValueError("Input, action or result drift")
        baseline = trial["trace"]
        print(json.dumps(trial), flush=True)
    for rep in range(6):
        for mode in MODES[rep % 3:] + MODES[:rep % 3]:
            data = subprocess.check_output([sys.executable, "-B", __file__, str(rows), str(work), "--mode", mode])
            if json.loads(data)["rows"] != expected:
                raise ValueError("Regrade differs")
            print(data.decode().strip(), flush=True)
    for mode in MODES:
        profile = cProfile.Profile()
        profile.runcall(worker, work, mode)
        profile.dump_stats(str(work / (mode + ".prof")))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("rows", type=Path)
    parser.add_argument("work", type=Path)
    parser.add_argument("--mode", choices=MODES)
    args = parser.parse_args()
    if args.mode:
        print(json.dumps(worker(args.work, args.mode)))
    else:
        compare(args.rows.resolve(), args.work.resolve())
