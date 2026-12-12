"""Profile reading the existing excluded test fixture. No sampler, real policies or service."""
import argparse
from collections import Counter
import io
import json
import os
from pathlib import Path
import resource
import subprocess
import sys
import time
from unittest.mock import patch
from zipfile import ZipFile

from .test_collection import scripted_fixture
from .test_trial import example
from .trial import ledger, prepare, report
from .trial.funding import require


def offline(event, args):
    if event in {"socket.connect", "socket.sendto"}:
        raise RuntimeError("The fixture must remain offline")


def worker(mode, folder, ledger_sha, report_sha, output):
    sys.addaudithook(offline)
    phase = Path(folder)
    root = Path(output)
    counts = Counter()
    original = ledger.records

    def records(db):
        counts["passes"] += 1
        for row in original(db):
            counts["attempt_rows"] += 1
            counts["compressed_join_bytes"] += len(row["request"]) + len(row["response"])
            yield row

    def charge(event, args):
        if event == "open" and args[0] == str(phase / "collection/ledger.sqlite"):
            counts["digest_bytes"] += (phase / "collection/ledger.sqlite").stat().st_size

    sys.addaudithook(charge)

    def cli(*options):
        with patch.object(sys, "argv", ["report", *map(str, options)]), patch.object(sys, "stdout", io.StringIO()):
            report.main()

    # The parent supplies one immutable database to every worker. Only the
    # hand-written example from the unit test may be used to verify its design.
    with (patch.dict(prepare.PHASES, pilot=1), patch.object(prepare, "draw", return_value=[example()]),
          patch.object(prepare, "prior_holdings", return_value=set()), patch.object(ledger, "records", records)):
        start = time.perf_counter_ns()
        if mode == "individual":
            flags = json.loads((phase / "analysis/review_queue.json").read_bytes())["sol"]
            for slot in sorted(set(flags["failure_or_missing"] + flags["missing_token_counts"])):
                cli("extract", phase, "--ledger-sha256", ledger_sha, "--route", "sol", "--slot", slot,
                    "--out", root / str(slot))
        else:
            cli("pack", phase, "--ledger-sha256", ledger_sha, "--report-sha256", report_sha,
                "--group", "failure_or_missing", "--group", "missing_token_counts", "--out", root)
        elapsed = time.perf_counter_ns() - start
    rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    files = [p for p in root.rglob("*") if p.is_file()]
    if mode == "individual":
        actual = {p.relative_to(root).as_posix(): prepare.checksum(p) for p in files}
    else:
        with ZipFile(root / "traces.zip") as z:
            traces = json.loads(z.read("index.json"))["traces"]
            require(len(traces) == 8, "Wrong queue size")
            actual = {str(t["slot"]) + "/" + k.removeprefix(t["directory"]): prepare.digest(z.read(k))
                      for t in traces for k in z.namelist() if k.startswith(t["directory"])}
    return {"mode": mode, "wall_ns": elapsed, "peak_mib": rss / (2**20 if sys.platform == "darwin" else 1024),
            "output_bytes": sum(p.stat().st_size for p in files), "files": len(files), **counts,
            "evidence": actual}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repeat", type=int, default=7)
    args = parser.parse_args()
    require(args.repeat >= 2 and os.environ.get("MB_TEST_MODE") == "1", "Set MB_TEST_MODE=1, use two or more repeats")
    sys.addaudithook(offline)
    samples = []
    with scripted_fixture() as (folder, send_mock, _):
        ledger_sha = send_mock()["ledger_sha256"]
        report_sha = report.report(folder, ledger_sha)
        reference = None
        for i in range(args.repeat + 1):
            for mode in (("individual", "batch") if i % 2 == 0 else ("batch", "individual")):
                out = folder / f"{mode}-{i}"
                cmd = ("import json,sys; from analysis.financing.profile_traces import worker; "
                       "print(json.dumps(worker(*sys.argv[1:])))")
                sample = json.loads(subprocess.check_output([sys.executable, "-B", "-c", cmd, mode, str(folder),
                                                             ledger_sha, report_sha, str(out)]))
                evidence = sample.pop("evidence")
                if reference is None:
                    reference = evidence
                require(reference == evidence and evidence, "Extracted source bytes differ")
                if i:
                    samples.append({"round": i, "identical_members": len(reference), **sample})
        require(prepare.checksum(folder / "collection/ledger.sqlite") == ledger_sha, "Ledger changed")
    for result in samples:
        print(json.dumps(result, separators=(",", ":")))


if __name__ == "__main__":
    main()
