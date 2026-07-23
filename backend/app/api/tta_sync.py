"""
TMS API Sync endpoints.
Manual trigger + status for the scheduled trip/GPS API ingestion.

Workflow:
    POST /api/v1/tta/sync/run     -> trigger a sync now (background)
    GET  /api/v1/tta/sync/status  -> running flag, watermark, last run, next run
    GET  /api/v1/tta/sync/config  -> effective config (password masked)
"""

from datetime import datetime

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException
from pydantic import BaseModel

from backend.app.core.config import settings
from backend.app.core.database import get_db
from backend.app.core.scheduler import get_next_run_time, apply_config
from backend.app.services.tta_api_sync import (
    run_sync, run_backfill, get_sync_status, get_backfill_status, get_recent_runs, is_running,
)
from backend.app.services.tta_sync_config import get_sync_config, save_sync_config

router = APIRouter(prefix="/tta/sync", tags=["TMS API Sync"])


def _parse_date(s: str) -> datetime:
    for fmt in ("%Y-%m-%d", "%Y/%m/%d", "%d-%m-%Y", "%d/%m/%Y"):
        try:
            return datetime.strptime(s.strip(), fmt)
        except ValueError:
            continue
    raise HTTPException(422, f"Unparseable date: {s!r} (use YYYY-MM-DD)")


@router.post("/run")
def trigger_sync(background_tasks: BackgroundTasks):
    """Trigger a sync now. Runs in the background (opens its own DB connection).
    Returns 'already_running' if a sync is in flight (skip-if-running)."""
    if not settings.TMS_SYNC_READY:
        return {
            "status": "not_configured",
            "message": "Set TMS_AUTH_URL, TMS_API_BASE_URL, TMS_USERNAME, TMS_AUTH_KEY in .env",
        }
    if is_running():
        return {"status": "already_running",
                "message": "A sync is in progress. Poll GET /api/v1/tta/sync/status"}

    background_tasks.add_task(run_sync, None, "manual")
    return {"status": "started",
            "message": "Sync started in background. Poll GET /api/v1/tta/sync/status"}


@router.get("/status")
def sync_status(conn=Depends(get_db)):
    """Running flag, last-synced watermark, last run summary, next scheduled run."""
    status = get_sync_status(conn)
    status["next_scheduled_run"] = get_next_run_time()
    return status


@router.get("/runs")
def sync_runs(limit: int = 10, conn=Depends(get_db)):
    """Recent scheduled/manual runs with records processed into tta_trips
    (trips_upserted) and tta_trip_gps (gps_inserted)."""
    return {"runs": get_recent_runs(conn, min(max(limit, 1), 100))}


@router.get("/logs")
def sync_logs(limit: int = 200, kind: str = "", errors_only: bool = False):
    """Today's ETL event log: each external call's payload (secrets masked),
    time, response status and exception detail. Only same-day logs are kept."""
    from backend.app.services.etl_log import read_events
    return read_events(
        limit=min(max(limit, 1), 2000),
        kind=kind or None,
        status_filter="error" if errors_only else None,
    )


# ---- Screen-editable schedule config ----------------------------------- #

class SyncSettingsBody(BaseModel):
    enabled: bool | None = None
    interval_minutes: int | None = None
    lookback_minutes: int | None = None
    entity_ids: list[int] | None = None


@router.get("/settings")
def get_settings(conn=Depends(get_db)):
    """Effective ETL config (DB-persisted, seeded from .env)."""
    cfg = get_sync_config(conn)
    cfg["next_scheduled_run"] = get_next_run_time()
    cfg["ready"] = settings.TMS_SYNC_READY
    return cfg


@router.put("/settings")
def update_settings(body: SyncSettingsBody, conn=Depends(get_db)):
    """Persist schedule config and re-apply it to the live scheduler."""
    try:
        cfg = save_sync_config(conn, body.model_dump(exclude_none=True))
    except ValueError as e:
        raise HTTPException(422, str(e))
    # Re-apply to the running scheduler so changes take effect immediately.
    apply_config(bool(cfg.get("enabled")), int(cfg.get("interval_minutes", 60)))
    cfg["next_scheduled_run"] = get_next_run_time()
    return {"status": "ok", **cfg}


# ---- Bounded backfill -------------------------------------------------- #

class BackfillBody(BaseModel):
    from_date: str
    to_date: str
    chunk_days: int = 1


@router.post("/backfill")
def trigger_backfill(body: BackfillBody, background_tasks: BackgroundTasks):
    """Backfill a historical date range in day-sized chunks (background)."""
    if not settings.TMS_SYNC_READY:
        return {"status": "not_configured"}
    if is_running():
        return {"status": "already_running",
                "message": "A sync/backfill is in progress. Poll GET /api/v1/tta/sync/backfill/status"}
    frm = _parse_date(body.from_date)
    to = _parse_date(body.to_date)
    if frm > to:
        raise HTTPException(422, "from_date must be on or before to_date")

    background_tasks.add_task(run_backfill, frm, to, body.chunk_days, None)
    return {"status": "started",
            "message": f"Backfill {frm.date()} .. {to.date()} started. "
                       "Poll GET /api/v1/tta/sync/backfill/status"}


@router.get("/backfill/status")
def backfill_status():
    """Live backfill progress."""
    return get_backfill_status()


@router.get("/config")
def sync_config():
    """Effective TMS config. TMS_AUTH_KEY is masked."""
    return {
        "enabled": settings.TMS_SYNC_ENABLED,
        "ready": settings.TMS_SYNC_READY,
        "auth_url": settings.TMS_AUTH_URL,
        "refresh_url": settings.TMS_REFRESH_URL,
        "username": settings.TMS_USERNAME,
        "access_mode": settings.TMS_ACCESS_MODE,
        "auth_key_set": bool(settings.TMS_AUTH_KEY),
        "api_base_url": settings.TMS_API_BASE_URL,
        "trip_endpoint": settings.TMS_TRIP_ENDPOINT,
        "gps_endpoint": settings.TMS_GPS_ENDPOINT,
        "entity_ids": settings.TMS_ENTITY_ID_LIST,
        "trip_status": settings.TMS_TRIP_STATUS,
        "closed_reason": settings.TMS_CLOSED_REASON,
        "interval_minutes": settings.TMS_SYNC_INTERVAL_MINUTES,
        "lookback_minutes": settings.TMS_SYNC_LOOKBACK_MINUTES,
        "token_skew_seconds": settings.TMS_TOKEN_SKEW_SECONDS,
        "next_scheduled_run": get_next_run_time(),
    }
