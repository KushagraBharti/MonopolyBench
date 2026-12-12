"""Optional recorded-spend thresholds, independent of prompts and game state."""
from __future__ import annotations

from collections.abc import Iterable, Iterator
import json
import sqlite3
from typing import Any, Literal, TypedDict

from monopoly_telemetry.execution_cost import execution_cost, reported_amount

from .execution_policy import OperationalPause
from .job_store import JobStore


class BudgetScope(TypedDict):
    scope: Literal["job", "campaign"]
    limit: float
    known_total: float
    unaccounted_calls: int
    in_flight_calls: int


class BudgetStatus(TypedDict):
    blocked: bool
    reason: Literal["budget", "budget_unknown"] | None
    detail: str
    scopes: list[BudgetScope]


def _limit(config_json: str) -> float | None:
    value = json.loads(config_json).get("cost_budget")
    if value is None:
        return None
    limit = reported_amount(value)
    if not limit:
        raise ValueError("cost_budget must be a positive finite USD amount")
    return limit


def _scope(scope: Literal["job", "campaign"], limit: float,
           calls: Iterable[sqlite3.Row]) -> BudgetScope:
    in_flight = missing = 0

    def amounts() -> Iterator[float]:
        nonlocal in_flight, missing
        for call in calls:
            if call["state"] == "intent":
                in_flight += 1
                continue
            amount = reported_amount(call["total_cost"])
            if amount is not None:
                yield amount
            if amount is None or call["cost_status"] != "known":
                missing += 1

    return {"scope": scope, "limit": limit, "known_total": sum(amounts()),
            "unaccounted_calls": missing, "in_flight_calls": in_flight}


_BUDGET_COLUMNS = "calls.state, calls.total_cost, calls.cost_status"
_JOB_CALLS = f"SELECT {_BUDGET_COLUMNS} FROM calls WHERE job_id=? ORDER BY rowid"
_CAMPAIGN_CALLS = (f"SELECT {_BUDGET_COLUMNS} FROM calls WHERE job_id IN "
                   "(SELECT job_id FROM jobs WHERE campaign_id=?) ORDER BY rowid")


def _decide(scopes: list[BudgetScope]) -> BudgetStatus:
    for scope in scopes:
        if scope["known_total"] >= scope["limit"]:
            return {"blocked": True, "reason": "budget", "scopes": scopes,
                    "detail": f"{scope['scope'].capitalize()} recorded spend ${scope['known_total']:.6g} reached the ${scope['limit']:.6g} budget."}
    for scope in scopes:
        if scope["unaccounted_calls"]:
            return {"blocked": True, "reason": "budget_unknown", "scopes": scopes,
                    "detail": f"{scope['scope'].capitalize()} budget cannot be checked: {scope['unaccounted_calls']} settled call(s) have missing or unknown cost."}
    return {"blocked": False, "reason": None, "detail": "", "scopes": scopes}


def budget_status(store: JobStore, job_id: str) -> BudgetStatus:
    """Return a read-only budget decision from one ledger snapshot.

    Optional top-level cost_budget values are positive finite USD numbers. Null
    or absent values disable that scope. Invalid limits raise ValueError; an
    unknown job raises KeyError. Scopes are ordered job then campaign. Campaign
    accounting includes every attached job and rerun, regardless of job status.

    A reached limit takes precedence over unaccounted settled calls in either
    scope. Otherwise any missing/unknown settled cost blocks capped execution.
    Intent calls are disclosed as in flight and excluded from accounting. This
    is a recorded-spend threshold, not a reservation or guaranteed hard cap;
    concurrent/in-flight requests can overshoot. No ledger or job state changes.
    """
    with store.connect() as db:
        db.execute("BEGIN")
        return _status(db, _job(db, job_id))


def _job(db: sqlite3.Connection, job_id: str) -> sqlite3.Row:
    job = db.execute("""SELECT jobs.job_id,jobs.status,pause_reason,jobs.config_json,campaign_id,
        campaigns.config_json AS campaign_config FROM jobs
        LEFT JOIN campaigns USING(campaign_id) WHERE job_id=?""", (job_id,)).fetchone()
    if job is None:
        raise KeyError(job_id)
    return job


def _status(db: sqlite3.Connection, job: sqlite3.Row) -> BudgetStatus:
    scopes: list[BudgetScope] = []
    limit = _limit(job["config_json"])
    if limit is not None:
        scopes.append(_scope("job", limit, db.execute(_JOB_CALLS, (job["job_id"],))))
    if job["campaign_config"] is not None:
        limit = _limit(job["campaign_config"])
        if limit is not None:
            scopes.append(_scope("campaign", limit, db.execute(_CAMPAIGN_CALLS, (job["campaign_id"],))))
    return _decide(scopes)


def check_worker(store: JobStore, db: sqlite3.Connection, job_id: str, *, settling: bool = False) -> None:
    """Admit a step or a new call in the caller's ledger transaction."""
    job = _job(db, job_id)
    pause = store.control_pause(db)
    if pause:
        raise OperationalPause(pause)
    if job["status"] not in {"running", "queued", "recovering"}:
        raise OperationalPause(job["pause_reason"] or "operator")
    # Finishing an interrupted request can require only its saved response.
    # Every fresh POST, including a retry, still requires a spending check.
    if not settling:
        _require_budget(_status(db, job))


_COST_COLUMNS = "calls.is_byok, calls.usage_cost, calls.upstream_cost, calls.total_cost, calls.cost_status"


def account_cost(db: sqlite3.Connection) -> dict[str, Any]:
    """The same totals as a full ledger export, without model and transport metadata."""
    return execution_cost(db.execute(f"SELECT {_COST_COLUMNS} FROM calls ORDER BY rowid"))


def read_job_spending(
    db: sqlite3.Connection, jobs: list[dict[str, Any]], *, include_costs: bool = True,
) -> tuple[dict[str, BudgetStatus], dict[str, dict[str, Any]]]:
    """Read one ordered ledger for the current response, never for worker admission.

    Include every sibling (even archived reruns and jobs outside this page) in a
    capped campaign. Per-job totals and limits refer only to that job's calls.
    """
    limits: dict[str, float | None] = {}
    for job in jobs:
        try:
            limits[job["job_id"]] = _limit(job["config_json"])
        except ValueError:
            # A bad limit on a different job must not invalidate a bulk
            # readiness check. Its caller falls back to budget_status.
            if include_costs:
                raise
    campaign_ids = list(dict.fromkeys(job["campaign_id"] for job in jobs if job["campaign_id"] is not None))
    capped: dict[str, float] = {}
    if campaign_ids:
        marks = ",".join("?" for _ in campaign_ids)
        for row in db.execute(f"SELECT campaign_id,config_json FROM campaigns WHERE campaign_id IN ({marks})", campaign_ids):
            limit = _limit(row["config_json"])
            if limit is not None:
                capped[row["campaign_id"]] = limit

    by_job: dict[str, list[sqlite3.Row]] = {
        key: [] for key, limit in limits.items() if include_costs or limit is not None
    }
    # Read only the columns used by this consumer. Preserve rowid order across
    # jobs so a page or a rerun cannot change the rounding at the threshold.
    by_campaign: dict[str, list[sqlite3.Row]] = {key: [] for key in capped}
    members: dict[str, str] = {}
    if capped:
        marks = ",".join("?" for _ in capped)
        members = dict(db.execute(f"SELECT job_id,campaign_id FROM jobs WHERE campaign_id IN ({marks})", list(capped)))
    ids = list(dict.fromkeys((*by_job, *members)))
    if ids:
        columns = f"calls.job_id, calls.state, {_COST_COLUMNS}" if include_costs else f"calls.job_id, {_BUDGET_COLUMNS}"
        marks = ",".join("?" for _ in ids)
        for call in db.execute(f"SELECT {columns} FROM calls WHERE job_id IN ({marks}) ORDER BY rowid", ids):
            key = call["job_id"]
            if key in by_job:
                by_job[key].append(call)
            if key in members:
                by_campaign[members[key]].append(call)
    shared = {key: _scope("campaign", limit, by_campaign[key]) for key, limit in capped.items()}
    statuses = {}
    costs = {}
    for job in jobs:
        job_id = job["job_id"]
        if job_id not in limits:
            continue
        scopes: list[BudgetScope] = []
        limit = limits[job_id]
        if limit is not None:
            scopes.append(_scope("job", limit, by_job[job_id]))
        if job["campaign_id"] in shared:
            scopes.append(shared[job["campaign_id"]].copy())
        statuses[job_id] = _decide(scopes)
        if include_costs:
            costs[job_id] = execution_cost(by_job[job_id])
    return statuses, costs


def campaign_budget_statuses(store: JobStore, campaign_id: str) -> dict[str, BudgetStatus]:
    """All attached jobs in insertion order. An invalid job requires a fresh single read."""
    with store.connect() as db:
        db.execute("BEGIN")
        jobs = [dict(row) for row in db.execute(
            "SELECT job_id,config_json,campaign_id FROM jobs WHERE campaign_id=? ORDER BY rowid", (campaign_id,)
        )]
        return read_job_spending(db, jobs, include_costs=False)[0]


def _require_budget(status: BudgetStatus) -> None:
    if status["reason"] is not None:
        raise OperationalPause(status["reason"], status["detail"])


def check_budget(store: JobStore, job_id: str) -> None:
    """Raise OperationalPause with budget_status reason/detail when blocked."""
    _require_budget(budget_status(store, job_id))


budget_guard = check_budget
