"""Optional recorded-spend thresholds, independent of prompts and game state."""
from __future__ import annotations

import json
import math
import sqlite3
from typing import Any, Literal, TypedDict

from monopoly_telemetry.execution_cost import execution_cost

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
    try:
        valid = type(value) in {int, float} and math.isfinite(value) and value > 0
    except OverflowError:
        valid = False
    if not valid:
        raise ValueError("cost_budget must be a positive finite USD amount")
    return float(value)


def _scope(scope: Literal["job", "campaign"], limit: float,
           calls: list[sqlite3.Row]) -> BudgetScope:
    settled = [call for call in calls if call["state"] != "intent"]
    # Malformed ledger amounts are unaccounted, never usable reported charges.
    accounted = [call for call in settled if type(call["total_cost"]) in {int, float}
                 and math.isfinite(call["total_cost"]) and call["total_cost"] >= 0]
    return {"scope": scope, "limit": limit,
            # Preserve execution_cost's Python summation order, including tiny charges.
            "known_total": sum(call["total_cost"] for call in accounted),
            "unaccounted_calls": len(settled) - sum(call["cost_status"] == "known" for call in accounted),
            "in_flight_calls": len(calls) - len(settled)}


_BUDGET_COLUMNS = "calls.job_id, calls.state, calls.total_cost, calls.cost_status"
_JOB_CALLS = f"SELECT {_BUDGET_COLUMNS} FROM calls WHERE job_id=? ORDER BY rowid"
_CAMPAIGN_CALLS = (f"SELECT {_BUDGET_COLUMNS} FROM calls JOIN jobs ON jobs.job_id=calls.job_id "
                   "WHERE jobs.campaign_id=? ORDER BY calls.rowid")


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
    scopes: list[BudgetScope] = []
    with store.connect() as db:
        db.execute("BEGIN")
        job = db.execute("SELECT config_json,campaign_id FROM jobs WHERE job_id=?", (job_id,)).fetchone()
        if job is None:
            raise KeyError(job_id)
        limit = _limit(job["config_json"])
        if limit is not None:
            calls = db.execute(_JOB_CALLS, (job_id,)).fetchall()
            scopes.append(_scope("job", limit, calls))
        if job["campaign_id"] is not None:
            campaign = db.execute("SELECT config_json FROM campaigns WHERE campaign_id=?", (job["campaign_id"],)).fetchone()
            limit = _limit(campaign["config_json"]) if campaign else None
            if limit is not None:
                calls = db.execute(_CAMPAIGN_CALLS, (job["campaign_id"],)).fetchall()
                scopes.append(_scope("campaign", limit, calls))
    return _decide(scopes)


_COST_COLUMNS = "calls.is_byok, calls.usage_cost, calls.upstream_cost, calls.total_cost, calls.cost_status"


def account_cost(db: sqlite3.Connection) -> dict[str, Any]:
    """The same totals as a full ledger export, without model and transport metadata."""
    return execution_cost([dict(row) for row in db.execute(f"SELECT {_COST_COLUMNS} FROM calls ORDER BY rowid")])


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
        columns = f"calls.job_id, calls.state, {_COST_COLUMNS}" if include_costs else _BUDGET_COLUMNS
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
            costs[job_id] = execution_cost([dict(row) for row in by_job[job_id]])
    return statuses, costs


def campaign_budget_statuses(store: JobStore, campaign_id: str) -> dict[str, BudgetStatus]:
    """All attached jobs in insertion order. An invalid job requires a fresh single read."""
    with store.connect() as db:
        db.execute("BEGIN")
        jobs = [dict(row) for row in db.execute(
            "SELECT job_id,config_json,campaign_id FROM jobs WHERE campaign_id=? ORDER BY rowid", (campaign_id,)
        )]
        return read_job_spending(db, jobs, include_costs=False)[0]


def check_budget(store: JobStore, job_id: str) -> None:
    """Raise OperationalPause with budget_status reason/detail when blocked."""
    status = budget_status(store, job_id)
    if status["reason"] is not None:
        raise OperationalPause(status["reason"], status["detail"])


# Both names expose the same read-only guard for API admission and client use.
budget_guard = check_budget
