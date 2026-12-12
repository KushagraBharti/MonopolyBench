"""Record each physical POST and reuse responses at the exact resolver stage."""
from __future__ import annotations

import asyncio
from dataclasses import asdict, replace
import hashlib
import json
import os
from pathlib import Path
import time
from typing import Any
import uuid

from monopoly_telemetry.execution_cost import call_cost, generation_id_from_response
from monopoly_telemetry.writer_jsonl import atomic_write, decode_json
from .budget import check_worker
from .execution_policy import OperationalPause, UNKNOWN_PER_DECISION, UNKNOWN_PER_GAME, error_pause, worker_limits
from .job_store import JobStore, encode, read_state
from .openrouter_client import OpenRouterClient, OpenRouterResult
from .route_validator import validate_route


class CloudClient(OpenRouterClient):
    # The resolver must not add a second call journal or deadline around this client.
    durable_call_records = True

    def __init__(self, store: JobStore, job_id: str):
        super().__init__(max_retries=0, base_url=os.getenv("MB_OPENROUTER_BASE_URL", "https://openrouter.ai/api/v1"))
        self.store, self.job_id = store, job_id
        self.directory = store.root / "jobs" / job_id / "calls"
        self.decision_id = ""
        self.stage = 0
        self.observation_scope = "start"

    def begin_decision(self, decision_id: str) -> None:
        self.decision_id, self.stage = decision_id, 0

    def boundary(self, *, settling: bool = False) -> None:
        with self.store.connect() as db:
            db.execute("BEGIN")
            check_worker(self.store, db, self.job_id, settling=settling)
        self._require_storage()

    def _require_storage(self) -> None:
        if not worker_limits().has_space(self.store.root):
            raise OperationalPause("storage")

    def _saved_response(self, call_id: str, state: str) -> OpenRouterResult | None:
        path = self.directory / f"{call_id}.response.json"
        receipt = self.directory / f"{call_id}.response.sha256"
        if not path.exists():
            # A receipt proves the POST returned even before the ledger update.
            if receipt.exists() or state not in {"intent", "unknown"}:
                raise OperationalPause("saved_response_missing_or_corrupt", f"Saved response missing for {call_id}")
            if state == "intent":
                self.store.execute("UPDATE calls SET state='unknown',cost_status='unknown' WHERE call_id=?", (call_id,))
            return None
        payload = path.read_bytes()
        if not receipt.exists() or receipt.read_bytes() != hashlib.sha256(payload).hexdigest().encode():
            raise OperationalPause("saved_response_missing_or_corrupt", f"Saved response hash mismatch for {call_id}")
        result = OpenRouterResult(**decode_json(payload))
        if state in {"intent", "unknown"}:
            # A settled call can already include charges from the later generation lookup.
            self._record_result(call_id, result)
        return result

    async def create_chat_completion(self, **kwargs: Any) -> OpenRouterResult:
        stage = self.stage
        self.stage += 1
        raw = json.dumps(kwargs, separators=(",", ":"), ensure_ascii=True)
        digest = hashlib.sha256(raw.encode()).hexdigest()
        with self.store.connect() as db:
            db.execute("BEGIN")
            previous = db.execute("""SELECT call_id,state,transport_attempt FROM calls
                WHERE job_id=? AND decision_id=? AND resolver_stage=? ORDER BY rowid""",
                (self.job_id, self.decision_id, stage)).fetchall()
            pause = db.execute("SELECT retries_used FROM pauses WHERE job_id=?", (self.job_id,)).fetchone()
            retry_epoch = read_state(db, "resume_epoch:" + self.job_id, 0)
            db.commit()  # A saved response can settle a previous intent on another connection.
            attempt_limit = 1 if pause else 3
            outage_round = pause["retries_used"] + 1 if pause else 0
            start_attempt = 0

            def check_retry(result: OpenRouterResult, attempt: int) -> None:
                reason = error_pause(result.status_code, result.error_type, result.response_text)
                if reason != "provider_unavailable" or attempt + 1 >= attempt_limit:
                    raise OperationalPause(reason, result.error_type or "request failed")

            for call in previous:
                intent = decode_json((self.directory / f"{call['call_id']}.intent.json").read_bytes())
                if intent["payload_sha256"] != digest:
                    raise ValueError("Resumed resolver request differs from saved payload")
                saved = self._saved_response(call["call_id"], call["state"])
                if saved is None:
                    continue
                if saved.ok or saved.error_type == "invalid_json":
                    if saved.ok:
                        validate_route(kwargs, saved.response_json or {})
                    return replace(saved, call_id=call["call_id"])
                if intent.get("outage_round", 0) == outage_round and intent.get("retry_epoch", 0) == retry_epoch:
                    check_retry(saved, call["transport_attempt"])
                    start_attempt = max(start_attempt, call["transport_attempt"] + 1)
            unknown = db.execute("SELECT decision_id FROM calls WHERE job_id=? AND state='unknown'", (self.job_id,)).fetchall()
        if len(unknown) > UNKNOWN_PER_GAME or sum(c["decision_id"] == self.decision_id for c in unknown) > UNKNOWN_PER_DECISION:
            raise ValueError("Interrupted-request repeat limit exceeded")
        for attempt in range(start_attempt, attempt_limit):
            self._require_storage()
            if os.getenv("MB_TEST_MODE") == "1":
                self._extra_headers = {"X-MB-Mock-Decision": self.decision_id, "X-MB-Mock-Stage": str(stage), "X-MB-Mock-Attempt": str(attempt)}
            call_id = uuid.uuid4().hex
            intent = encode({
                "call_id": call_id, "decision_id": self.decision_id, "resolver_stage": stage,
                "transport_attempt": attempt, "outage_round": outage_round, "retry_epoch": retry_epoch,
                "payload": kwargs, "payload_raw": raw, "payload_sha256": digest, "after_interruption": bool(unknown),
            }).encode()
            # Persist the request before admission. Never hold up other workers on the file sync.
            path = self.directory / f"{call_id}.intent.json"
            atomic_write(path, intent)
            with self.store.connect() as db:
                db.execute("BEGIN IMMEDIATE")
                try:
                    check_worker(self.store, db, self.job_id)
                except (OperationalPause, ValueError):
                    path.unlink()
                    raise
                db.execute("""INSERT INTO calls(call_id,job_id,decision_id,resolver_stage,transport_attempt,
                    state,cost_status,created_at) VALUES(?,?,?,?,?,'intent','unknown',?)""",
                    (call_id, self.job_id, self.decision_id, stage, attempt, time.time()))
            try:
                result = await asyncio.wait_for(super().create_chat_completion(**kwargs), worker_limits().request_deadline)
            except asyncio.TimeoutError:
                result = OpenRouterResult(False, None, None, "Total deadline exceeded", "total_timeout", None, raw)
            response_bytes = encode(asdict(result)).encode()
            atomic_write(self.directory / f"{call_id}.response.sha256", hashlib.sha256(response_bytes).hexdigest().encode())
            atomic_write(self.directory / f"{call_id}.response.json", response_bytes)
            self._record_result(call_id, result)
            if result.ok:
                validate_route(kwargs, result.response_json or {})
                return replace(result, call_id=call_id)
            if result.error_type == "invalid_json":
                return replace(result, call_id=call_id)
            check_retry(result, attempt)
            await asyncio.sleep(0.5 * 2**attempt)
        raise AssertionError("Unreachable")

    def _record_result(self, call_id: str, result: OpenRouterResult) -> None:
        body = result.response_json or {}
        cost = call_cost(body.get("usage"), raw=body, unknown=result.error_type in {"network_error", "total_timeout"})
        self.store.execute("""UPDATE calls SET state=?,http_status=?,error_type=?,model_returned=?,provider_returned=?,
            generation_id=?,is_byok=?,usage_cost=?,upstream_cost=?,total_cost=?,cost_status=?,
            completed_at=COALESCE(completed_at,?) WHERE call_id=?""", (
                "responded" if result.ok else "failed", result.status_code, result.error_type,
                body.get("model"), body.get("provider"), generation_id_from_response(body),
                cost["is_byok"], cost["usage_cost"], cost["upstream_cost"], cost["total_cost"],
                cost["cost_status"], time.time(), call_id))

    async def get_generation(self, generation_id: str) -> OpenRouterResult:
        # A provider ID alone is not a physical call key. Only the successful
        # POST at this decision and stage can own the lookup, including on replay.
        stage = (self.job_id, self.decision_id, self.stage - 1, generation_id)
        result = await super().get_generation(generation_id)
        if not result.ok:
            return result
        calls = self.store.rows("""SELECT call_id,is_byok,usage_cost,upstream_cost,total_cost,cost_status FROM calls
            WHERE job_id=? AND decision_id=? AND resolver_stage=? AND generation_id=?
            AND state='responded' AND cost_status!='unknown'""", stage)
        if not calls:
            return result
        call, = calls
        cost = call_cost({
            "is_byok": None if call["is_byok"] is None else bool(call["is_byok"]),
            "cost": call["usage_cost"], "cost_details": {"upstream_inference_cost": call["upstream_cost"]},
        }, generation=result.generation_data)
        fields = ("is_byok", "usage_cost", "upstream_cost", "total_cost", "cost_status")
        if any(cost[key] != call[key] for key in fields):
            self.store.execute("UPDATE calls SET is_byok=?,usage_cost=?,upstream_cost=?,total_cost=?,cost_status=? WHERE call_id=?",
                               (*[cost[key] for key in fields], call["call_id"]))
        return result

    async def _get_json(self, **kwargs: Any) -> OpenRouterResult:
        def observation(scope: object) -> Path:
            name = hashlib.sha256(encode([scope, kwargs]).encode()).hexdigest()
            return self.directory.parent / "observations" / f"{name}.json"

        # Catalog and credit observations belong to the job. A generation
        # receipt belongs to the successful POST at one decision and stage.
        path = observation(self.observation_scope)
        if kwargs["path"] == "/generation":
            legacy = path
            stage = self.stage - 1
            path = observation([self.observation_scope, self.decision_id, stage])
            if not path.exists() and legacy.is_file():
                owners = self.store.rows("""SELECT decision_id,resolver_stage FROM calls
                    WHERE job_id=? AND generation_id=? AND state='responded'""",
                    (self.job_id, kwargs["params"]["id"]))
                if owners == [{"decision_id": self.decision_id, "resolver_stage": stage}]:
                    # Pin an unambiguous pre-upgrade observation to its owner
                    # before another stage can reuse the same generation ID.
                    atomic_write(path, legacy.read_bytes())
        if path.exists():
            return OpenRouterResult(**decode_json(path.read_bytes()))
        try:
            result = await asyncio.wait_for(super()._get_json(**kwargs), 60)
        except asyncio.TimeoutError:
            result = OpenRouterResult(False, None, None, "Metadata deadline exceeded", "total_timeout", None)
        atomic_write(path, encode(asdict(result)).encode())
        return result
