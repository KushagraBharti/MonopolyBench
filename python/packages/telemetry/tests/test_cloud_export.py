import hashlib
import io
import json
import sys
import zipfile

import pytest

from monopoly_telemetry import cloud_export
from monopoly_telemetry.execution_cost import call_cost, execution_cost_report
from monopoly_telemetry.export import package_zip, unpack_verified
from monopoly_telemetry.inventory import write_inventory, verify_inventory, tree_hash
from monopoly_telemetry.usage import _normalize_usage
from monopoly_telemetry.writer_jsonl import read_jsonl_strict, write_jsonl


def test_byok_cost_keeps_missing_unknown_and_zero_distinct():
    assert call_cost({"is_byok": True, "cost": 0, "cost_details": {"upstream_inference_cost": 2}})["total_cost"] == 2
    assert call_cost({"cost": 0})["cost_status"] == "known"
    assert call_cost({"is_byok": True, "cost": 0})["total_cost"] is None
    assert call_cost({})["cost_status"] == "missing"
    assert call_cost({}, unknown=True)["cost_status"] == "unknown"
    # Usage v2 rule: a zero gateway charge adds the upstream bill even without a BYOK flag,
    # while a credit charge already includes it.
    assert call_cost({"cost": 0, "cost_details": {"upstream_inference_cost": 1.25}})["total_cost"] == 1.25
    assert call_cost({"cost": 0.5, "cost_details": {"upstream_inference_cost": 0.4}})["total_cost"] == 0.5
    assert call_cost({"cost": 0.1, "is_byok": True, "cost_details": {"upstream_inference_cost": 1}})["total_cost"] == 1.1


def test_report_counts_unusable_charges_as_missing_and_retains_the_known_subtotal(tmp_path):
    from monopoly_telemetry.usage import cost_totals
    broken = [{"cost": value} for value in ("unavailable", True, float("nan"), -1, 10**500)]
    broken.append({"cost": 0, "is_byok": True, "cost_details": []})
    usages = [*broken, {"cost": 0}, {"cost": 0.75}]
    rows = [_normalize_usage(usage, {}) for usage in usages]
    assert [row["cost"] for row in rows] == [None] * len(broken) + [0, 0.75]
    report = execution_cost_report(tmp_path, [
        {"call_id": str(i), **call_cost(usage)} for i, usage in enumerate(usages)
    ])
    costs = cost_totals(rows)
    assert report["known_total"] == costs["known_cost_subtotal"] == 0.75
    assert report["missing_calls"] == costs["missing_cost_attempt_count"] == len(broken)
    assert costs["cost"] is None


def test_package_round_trip_and_tamper_detection(tmp_path):
    source = tmp_path / "source"
    (source / "run").mkdir(parents=True)
    (source / "run" / "events.jsonl").write_text('{"x":1}\n')
    large = b'{"decision_id":"sample"}\n' * 60000
    (source / "run" / "decisions.jsonl").write_bytes(large)
    manifest = write_inventory(source)
    archive = tmp_path / "game.zip"
    package_zip(source, archive)
    restored = tmp_path / "restored"
    assert unpack_verified(archive, restored) == manifest
    assert manifest["files"][0]["sha256"] == hashlib.sha256(large).hexdigest()
    assert manifest["files"][0]["bytes"] == len(large)
    assert tree_hash(list(reversed(manifest["files"]))) == manifest["tree_sha256"]
    with pytest.raises(ValueError, match="empty staging directory"):
        unpack_verified(archive, restored)
    (restored / "run" / "events.jsonl").write_text('{"x":2}\n')
    with pytest.raises(ValueError, match="mismatch"):
        verify_inventory(restored)


@pytest.mark.parametrize("name", ["../escape", "/absolute", "C:/escape", "a\\b"])
def test_export_rejects_unsafe_paths(tmp_path, name):
    archive = tmp_path / "bad.zip"
    with zipfile.ZipFile(archive, "w") as handle:
        handle.writestr("valid", b"safe")
        handle.writestr(name, b"bad")
    with pytest.raises(ValueError, match="Unsafe inventory path"):
        unpack_verified(archive, tmp_path / "result")
    assert not (tmp_path / "result" / "valid").exists()


def test_cloud_export_resumes_and_retains_existing_verified_game(tmp_path, monkeypatch):
    source = tmp_path / "source"
    source.mkdir()
    (source / "summary.json").write_text("{}")
    manifest = write_inventory(source)
    archive = tmp_path / "game.zip"
    package_zip(source, archive)
    data = archive.read_bytes()
    entry = {"scope": "job", "job_kind": "single", "scope_id": "job1", "run_id": "run",
             "export_id": "abc", "bytes": len(data), "manifest_sha256": manifest["tree_sha256"]}
    destination = tmp_path / "games"
    destination.mkdir()
    partial = destination / ".abc.zip.partial"
    partial.write_bytes(data[:12])
    requests = []

    def request(req, timeout):
        if req.full_url.endswith("/api/exports"):
            return io.BytesIO(json.dumps([entry]).encode())
        requests.append(req.get_header("Range"))
        start = (15 if len(requests) == 1 else 12) if requests[-1] else 0
        response = io.BytesIO(data[start:])
        response.status = 206 if start else 200
        response.headers = {"Content-Range": f"bytes {start}-{len(data)-1}/{len(data)}"}
        return response

    monkeypatch.setattr(cloud_export, "urlopen", request)
    monkeypatch.setattr(sys, "argv", ["export", "--dest", str(destination), "--url", "https://test.invalid",
                                      "--token", "local-fixture"])
    with pytest.raises(ValueError, match="byte range"):
        cloud_export.main()
    assert partial.read_bytes() == data[:12]
    cloud_export.main()
    cloud_export.main()
    assert requests == ["bytes=12-"] * 2 and not partial.exists()
    target = destination / "single" / "run"
    assert verify_inventory(target) == manifest
    # A full-sized interrupted copy with a bad directory must not wedge every retry.
    entry.update(run_id="second", export_id="def")
    damaged = destination / ".def.zip.partial"
    damaged.write_bytes(b"?" * len(data))
    cloud_export.main()
    assert not damaged.exists() and verify_inventory(destination / "single/second") == manifest
    entry["manifest_sha256"] = "different"
    with pytest.raises(ValueError, match="Existing local package differs"):
        cloud_export.main()
    assert verify_inventory(destination / "single/second") == verify_inventory(target) == manifest
    entry.update(campaign_id="group", cell_index="../..")
    with pytest.raises(ValueError, match="Unsafe inventory path"):
        cloud_export.main()
    assert requests == ["bytes=12-", "bytes=12-", None]


def test_failed_report_replacement_keeps_prior_rows(tmp_path):
    path = tmp_path / "reports" / "usage_attempts.jsonl"
    write_jsonl(path, [{"seq": 1}])

    def interrupted():
        yield {"seq": 2}
        raise OSError("source interrupted")

    with pytest.raises(OSError, match="source interrupted"):
        write_jsonl(path, interrupted())
    assert read_jsonl_strict(path) == [{"seq": 1}]
    assert list(path.parent.iterdir()) == [path]
    write_jsonl(path, [])
    assert path.read_bytes() == b""


def test_live_readers_may_skip_only_an_unterminated_tail(tmp_path):
    path = tmp_path / "events.jsonl"
    path.write_bytes(b'{"seq":1}\n{"seq":2,"partial')
    with pytest.raises(ValueError, match="incomplete trailing record"):
        read_jsonl_strict(path)
    assert read_jsonl_strict(path, allow_partial_tail=True) == [{"seq": 1}]
    path.write_bytes(b'{"seq":1}\n{broken}\n')
    for live in (False, True):
        with pytest.raises(ValueError, match=":2: malformed JSON"):
            read_jsonl_strict(path, allow_partial_tail=live)


def test_estimated_cost_uses_reported_counts_before_heuristics(tmp_path):
    calls = tmp_path / "calls"
    calls.mkdir()
    (tmp_path / "pricing_start.json").write_text(json.dumps({"response_json": {"data": [
        {"id": "test/model", "pricing": {"prompt": "0.000001", "completion": None}},
        {"id": ["invalid"]}, {"id": "other", "pricing": "N/A"}, "not-an-entry"]}}))
    usages = [
        {"prompt_tokens": 100, "completion_tokens": None},
        {"prompt_tokens": 0},
        {"prompt_tokens": None},
        {"prompt_tokens": "lots", "completion_tokens": "?"},
        None,
        [],
    ]
    records = []
    for index, usage in enumerate(usages):
        intent = {"payload": {"model": "test/model"}, "payload_raw": "x" * 800}
        (calls / f"{index}.intent.json").write_text(json.dumps(intent))
        (calls / f"{index}.response.json").write_text(json.dumps({"response_json": {"usage": usage}}))
        records.append({"call_id": str(index), "cost_status": "missing", "total_cost": None})
    report = execution_cost_report(tmp_path, records)
    rows = report["call_details"]
    assert [row["estimated_input_tokens"] for row in rows] == [100, 0, 200, 200, 200, 200]
    assert [row["estimate_source"] for row in rows] == (
        ["reported_tokens_start_catalog"] * 2 + ["characters_div_four_input_only_start_catalog"] * 4
    )
    assert report["estimated_unaccounted_cost"] == pytest.approx(900 * 0.000001)
    assert report["known_total"] == 0 and report["missing_calls"] == len(records)

    (calls / "other.intent.json").write_text(json.dumps({"payload": {"model": "other"}}))
    report = execution_cost_report(tmp_path, [
        {"call_id": "other", "cost_status": "unknown"},
        {"call_id": "0", "cost_status": "known", "total_cost": 0.12},
    ])
    assert report["known_total"] == 0.12 and report["unknown_calls"] == 1
    assert all(row["estimated_cost"] is None for row in report["call_details"])
