"""Time one incremental publication sequence over disposable, handwritten ledgers.

Run from the repository root in a fresh Python process for each sample. Record
logical file sizes on full reads and replaced reports, excluding fixture creation
and post-timing digest checks. No engine, provider requests or archived data.
"""

import argparse
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path
import resource
import sys
from tempfile import TemporaryDirectory
from time import perf_counter
from unittest.mock import patch


def line(row):
    return json.dumps(row, separators=(",", ":")) + "\n"


def make_entry(folder, i):
    run = folder / f"case-{i:02d}"
    run.mkdir()
    players = [
        {
            "player_id": f"p{k}",
            "openrouter_model_id": f"model/{k}",
            "seat_index": k,
            "decision_count": 0,
            "valid_first_response_count": 0,
            "retries_used": 0,
            "fallbacks_used": 0,
            "winner": k == 1,
            "final_net_worth_estimate": 1100,
            "final_rank": k + 1,
        }
        for k in range(4)
    ]
    usage = {}
    with (run / "usage_attempts.jsonl").open("w") as calls, (run / "usage_decisions.jsonl").open("w") as decisions:
        for d in range(350):
            player = players[d % 4]
            player["decision_count"] += 1
            model = player["openrouter_model_id"]
            group = usage.setdefault(model, {"cost": 0.0, "decision_count": 0, "total_tokens": 0})
            group["decision_count"] += 1
            retry = d < 85
            fallback = d < 3
            player["valid_first_response_count"] += int(not retry)
            player["retries_used"] += int(retry)
            player["fallbacks_used"] += int(fallback)
            base = dict(
                schema_version="v1",
                usage_accounting_version="usage_accounting_v3",
                run_id=run.name,
                decision_id=f"{run.name}-decision-{d:06d}",
                turn_index=d // 2,
                decision_type="POST_TURN_ACTION_DECISION",
                player_id=player["player_id"],
                openrouter_model_id=model,
                model_display_name=model,
                retry_used=retry,
                fallback_used=fallback,
                fallback_reason="after_retry" if fallback else None,
            )
            for n in range(1 + int(retry)):
                ok = n == 1 or not retry
                price = 0.02 if ok else None
                tokens = 6200 if ok else None
                group["total_tokens"] += tokens or 0
                group["cost"] = round(group["cost"] + (price or 0), 10)
                call = f"call{i:02d}{d:05d}{n}"
                raw = (
                    {
                        "prompt_tokens": 6000,
                        "completion_tokens": 200,
                        "total_tokens": 6200,
                        "cost": 0.02,
                        "is_byok": False,
                        "prompt_tokens_details": {"cached_tokens": 0, "cache_write_tokens": 0},
                        "completion_tokens_details": {"reasoning_tokens": 42},
                        "cost_details": {"upstream_inference_cost": 0.02},
                    }
                    if ok
                    else {}
                )
                calls.write(
                    line(
                        dict(
                            base,
                            call_id=call,
                            attempt_index=n,
                            requested_model_id=model,
                            participant_model_id=model,
                            participant_model_display_name=model,
                            fallback_model_used=False,
                            response_condition="standard",
                            openrouter_request_id=call,
                            openrouter_status_code=200,
                            generation_id=call,
                            finish_reason="tool_calls",
                            accounting_status="actual_openrouter_usage" if ok else "missing_openrouter_usage",
                            accounting_source="usage",
                            cost=price,
                            cost_status="known" if ok else "unknown",
                            gateway_charge=price,
                            upstream_inference_cost=price,
                            raw_usage=raw,
                            input_tokens=6000 if ok else None,
                            output_tokens=200 if ok else None,
                            cache_read_tokens=0,
                            prompt_tokens=6000 if ok else None,
                            completion_tokens=200 if ok else None,
                            total_tokens=tokens,
                            native_prompt_tokens=None,
                            native_completion_tokens=None,
                            native_total_tokens=None,
                            reasoning_tokens=42 if ok else None,
                            cached_tokens=None,
                            cache_write_tokens=None,
                            latency_ms=1000 + d,
                            error_type=None,
                        )
                    )
                )
            decisions.write(
                line(
                    dict(
                        base,
                        attempt_count=1 + int(retry),
                        fallback_attempt_count=0,
                        fallback_models_used=[],
                        accounting_status="partial_openrouter_usage" if retry else "actual_openrouter_usage",
                        prompt_tokens=6000,
                        input_tokens=6000,
                        completion_tokens=200,
                        output_tokens=200,
                        total_tokens=6200,
                        reasoning_tokens=42,
                        latency_ms=1000 + d,
                        native_prompt_tokens=None,
                        native_completion_tokens=None,
                        native_total_tokens=None,
                        cached_tokens=None,
                        cost=None if retry else 0.02,
                    )
                )
            )
    for kind, count, pad in [("failure", 112, 860), ("trace", 336, 470)]:
        with (run / f"{kind}_findings.jsonl").open("w") as file:
            for j in range(count):
                file.write(
                    line(
                        dict(
                            schema_version="v1",
                            failure_taxonomy_version="fixture-v1",
                            trace_analyzer_version="fixture-v2",
                            run_id=run.name,
                            kind=kind,
                            finding_id=f"{kind}-{j}",
                            model_id=f"model/{j % 4}",
                            player_id=f"p{j % 4}",
                            finding_type=kind,
                            severity=("high", "medium", "low")[j % 3],
                            human_review_required=False,
                            details={"padding": "e" * pad},
                        )
                    )
                )
    with (run / "review_queue.jsonl").open("w") as queue:
        for j in range(169):
            queue.write(
                line(
                    dict(
                        run_id=run.name,
                        queue_item_id=f"review-{j}",
                        artifact_paths={"path": "review.jsonl"},
                        padding="q" * 590,
                    )
                )
            )
    for value in usage.values():
        value["known_cost_subtotal"] = value["cost"]
        value["cost"] = None
    return {
        "run_id": run.name,
        "run_index": i,
        "run_dir": str(run),
        "status": "completed",
        "scorecard": {"scorecard_version": "scorecard_v4", "players": players},
        "usage": {"by_model": usage, "attempt_count": 435, "totals": {"total_tokens": 350 * 6200}},
        "cost_report": {"by_model": usage, "total_actual_cost": None, "known_cost_subtotal": 350 * 0.02},
    }


def worker(root, n, mode):
    from monopoly_arena import batch_artifacts as batch

    entries = [make_entry(root, i) for i in range(n)]
    paths = batch.batch_paths(root, "meter")
    inputs = {p: p.stat().st_size for p in root.glob("case-*/*.jsonl")}
    # The publisher streams each opened ledger or fingerprint to EOF.
    reads = Counter()
    opens = Counter()
    verify = Counter()
    open_file = Path.open

    def tracked(p, *a, **kw):
        if p in inputs:
            reads[p.name] += inputs[p]
            opens[p.name] += 1
        elif paths["batch_dir"] in p.parents and a and a[0] == "rb":
            verify[p.name] += p.stat().st_size
        return open_file(p, *a, **kw)

    wall = []
    written = Counter()
    digests = []
    previous = {}
    kw = {"reports": batch.BatchReports()} if mode == "reuse" else {}
    with patch.object(Path, "open", tracked):
        for j in [*range(1, n + 1), n]:
            start = perf_counter()
            batch.write_batch_dynamic_artifacts(
                paths=paths,
                config={"batch_id": "meter"},
                run_entries=entries[:j],
                credits_before={},
                credits_after={},
                budget_stop_reason=None,
                **kw,
            )
            wall.append(round((perf_counter() - start) * 1000, 3))
            for p in paths["batch_dir"].rglob("*"):
                if p.is_file():
                    stat = p.stat()
                    sig = (stat.st_ino, stat.st_mtime_ns, stat.st_ctime_ns, stat.st_size)
                    if previous.get(p) != sig:
                        written[p.name] += stat.st_size
                        previous[p] = sig
    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    aggregate = json.loads(paths["review_cost_aggregate"].read_bytes())
    assert aggregate["call_count"] == n * (350 + 85)
    assert aggregate["decision_count"] == n * 350
    assert aggregate["totals"]["cost"] is None
    with paths["top_findings"].open() as findings:
        assert sum(1 for _ in findings) == 200
    assert len(aggregate["manual_review_queue"]) <= 500
    for name in ["review_cost_calls", "review_queue", "top_findings", "failure_summary", "review_cost_aggregate"]:
        data = paths[name].read_bytes().replace(str(root).encode(), b"ROOT")
        if name == "review_cost_aggregate":
            doc = json.loads(data)
            doc.pop("created_at")
            data = line(doc).encode()
        digests.append(sha256(data).hexdigest())
    for artifact in json.loads(paths["artifact_manifest"].read_bytes())["artifacts"]:
        if artifact["exists"]:
            data = Path(artifact["path"]).read_bytes()
            assert len(data) == artifact["bytes"] and sha256(data).hexdigest() == artifact["sha256"]
    return {
        "reads": reads,
        "opens": opens,
        "verified": sum(verify.values()),
        "written": written,
        "total_read": sum(reads.values()),
        "total_written": sum(written.values()),
        "elapsed_ms": round(sum(wall), 2),
        "refresh_ms": wall,
        "mib": round(peak / (1048576 if sys.platform == "darwin" else 1024), 2),
        "digests": digests,
    }


if __name__ == "__main__":
    opts = argparse.ArgumentParser(description=__doc__)
    opts.add_argument("--games", type=int, default=20)
    opts.add_argument("--mode", choices=["fresh", "reuse"], required=True)
    args = opts.parse_args()
    if args.games < 1:
        opts.error("games must be positive")
    Path("output/peer-audit").mkdir(exist_ok=True, parents=True)
    with TemporaryDirectory(dir="output/peer-audit") as tmp:
        print(json.dumps(worker(Path(tmp).resolve(), args.games, args.mode)))
