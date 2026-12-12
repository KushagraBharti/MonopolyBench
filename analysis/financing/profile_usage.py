"""Synthetic request metadata only. See docs/review/usage_profile.md for the baseline path."""
from collections import defaultdict
from hashlib import sha256
import json
import resource
import sys
import time

from analysis.financing.trial import usage


def rows(n):
    for i in range(n):
        j = i // 4
        yield dict(seq=i, route=str(i % 4), slot=j // 9, step=j % 9, attempt=0, decision_id=f"fixture-{i}",
                   request_sha256=f"{i:064x}", response_sha256=f"{i+1:064x}", status="ok", http_status=200,
                   request_bytes=2400 + i % 100, request_bytes_with_http_response=2400 + i % 100,
                   response_bytes=3400 + i % 1200, elapsed_ns=3000000000 + i,
                   action="fixture", transport_error=None, charge_usd="0.00001", held_usd="0",
                   prompt_tokens=500 + i % 40, completion_tokens=i % 2317,
                   total_tokens=None if i % 77 == 0 else 500 + i % 40 + i % 2317, reasoning_tokens=None, cached_tokens=0)


def measure(n, mode):
    if mode == "lists":
        # Change only the numeric column container.
        usage.array = lambda _: []
    current = mode in {"lists", "columns"}
    if current != hasattr(usage, "RouteUsage") or mode not in {"previous", "lists", "columns"}:
        raise ValueError("Mode must match the source on PYTHONPATH")
    start = time.perf_counter_ns()
    calls = defaultdict(usage.RouteUsage if current else list)
    for row in rows(n):
        calls[row["route"]].append(row)
    stats = {}
    for name, steps in calls.items():
        if current:
            stats[name] = [steps.summary(), steps.flags()]
        else:
            # Queue selections from report.measurements at f45eac70f.
            missing = {r["slot"] for r in steps if any(r[f] is None for f in
                                                       ("prompt_tokens", "completion_tokens", "total_tokens"))}
            above = {r["slot"] for r in steps if (r["completion_tokens"] or 0) > usage.OUTPUT_CAP}
            stats[name] = [usage.summarize(steps), {"missing_token_counts": sorted(missing),
                                                   "above_requested_output": sorted(above)}]
    raw = json.dumps(stats, separators=(",", ":")).encode()
    elapsed = time.perf_counter_ns() - start
    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return {"rows": n, "mode": mode, "ns": elapsed, "peak_bytes": peak if sys.platform == "darwin" else peak * 1024,
            "bytes": len(raw), "sha256": sha256(raw).hexdigest()}


if __name__ == "__main__":
    print(json.dumps(measure(int(sys.argv[1]), sys.argv[2])))
