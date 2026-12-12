# `monopoly_api`

FastAPI + WebSocket server that runs games and streams events/snapshots to the UI.

## Responsibilities
- Starts/stops runs and reports status (`/run/start`, `/run/stop`, `/run/status`).
- WebSocket fanout (`/ws`) for:
  - `HELLO`
  - `SNAPSHOT`
  - `EVENT`
  - `ERROR`
- Wires together engine + arena + telemetry; the API should stay thin.

## Cloud reads and rollout

The cloud UI opts into smaller responses. Omitting these parameters keeps the original full reads and launch responses.

- `GET /api/dashboard?view=cards` and `GET /api/campaigns?view=cards` return list data and connection status. Open a job or campaign for its controls, budgets and boards.
- For `/api/games` and `/api/smoke`, add `?summary=true` to the preparation POST (`/prepare`) for review settings and demo status, and to the launch POST for ordered job IDs. Retry a lost launch response with the same preparation and idempotency key.
- `/api/jobs/{job_id}/ws?tail=500` sends one initial board with up to 500 committed events. Positive limits are capped at 500. With no commits, live delivery starts at the first commit. Reconnect with `after` and `generation` to receive every missing commit. Omit `tail` for full history.

Ship the API first, or ship the matching UI and API together as in the container. Roll back the UI first or restore the previous image as a unit. Open tabs that receive legacy lists offer a reload. No database or artifact migration is needed. As with other builds, drain active games before changing the worker build identity.

See the [measurements and compatibility checks](../../../docs/archive/cloud-inspection-2026-12-11/README.md).

## Dev
```bash
cd python
uv sync --all-packages
cd apps/api
uv run python -m uvicorn monopoly_api.main:app --host 127.0.0.1 --port 8000 --reload
```

## Tests
```bash
cd python/apps/api
uv run pytest
```
