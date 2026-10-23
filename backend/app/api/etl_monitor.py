"""ETL Monitor: control, validate and replay both feeds (2026-10-23).

Mounted under /api/v1/tta/sync/etl, so nginx serves it to ADMIN_ALLOW_CIDRS
only (reads included): this page can start, stop and replay loads.

    GET  /overview                     both feeds: state, progress, last run, checks
    POST /{feed}/run                   run now (feed = zonal | local)
    POST /{feed}/stop?force=false      Stop after the current batch / Force stop
    POST /{feed}/pause | /resume       hold / restart the schedule
    POST /{feed}/enable | /disable     switch the feed on / off
    PUT  /{feed}/settings              interval_minutes, lookback_minutes
    GET  /runs                         recent runs of both feeds, with reconciliation
    POST /runs/{id}/replay             re-run that run's window
    GET  /reconciliation               daily eTrans-vs-app check results
    POST /reconcile                    run the check now (scope, days | day)
    GET  /missing                      records not stored, with the reason
    POST /missing/retry                replay missing records (ids | scope)
"""
import json
from datetime import date, datetime, timedelta

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException
from pydantic import BaseModel

from backend.app.core.config import settings
from backend.app.core.database import get_db
from backend.app.services import etl_control, etl_reconcile
from backend.app.services.tta_api_sync import (LOCAL_WATERMARK_KEY, WATERMARK_KEY, get_recent_runs,
                                               get_watermark, run_backfill, run_sync, sync_busy)
from backend.app.services.tta_local_sync import run_local_backfill, run_local_sync
from backend.app.services.tta_sync_config import (get_local_config, get_sync_config,
                                                  save_local_config, save_sync_config)

router = APIRouter(prefix="/tta/sync/etl", tags=["ETL Monitor"])

FEEDS = {"zonal": "ZONAL", "local": "LOCAL"}


def _scope(feed: str) -> str:
    s = FEEDS.get(feed.lower())
    if not s:
        raise HTTPException(404, "feed must be 'zonal' or 'local'")
    return s


def _ready(scope: str) -> bool:
    return settings.TMS_SYNC_READY if scope == "ZONAL" else settings.TMS_LOCAL_SYNC_READY


def _cfg(conn, scope: str) -> dict:
    return get_sync_config(conn) if scope == "ZONAL" else get_local_config(conn)


def _save(conn, scope: str, patch: dict) -> dict:
    return save_sync_config(conn, patch) if scope == "ZONAL" else save_local_config(conn, patch)


def _reschedule() -> None:
    from backend.app.core.scheduler import apply_all
    apply_all()


def _start(background_tasks: BackgroundTasks, fn, *args) -> dict:
    if sync_busy():
        return {"status": "already_running", "active": etl_control.active()}
    background_tasks.add_task(fn, *args)
    return {"status": "started"}


# ------------------------------------------------------------------ #
# Overview
# ------------------------------------------------------------------ #

def _iso(v):
    return v.isoformat() if isinstance(v, (datetime, date)) else v


def _feed_overview(conn, scope: str, active: dict) -> dict:
    from backend.app.core.scheduler import get_local_next_run_time, get_next_run_time
    cfg = _cfg(conn, scope)
    wm = get_watermark(conn, WATERMARK_KEY if scope == "ZONAL" else LOCAL_WATERMARK_KEY)
    runs = get_recent_runs(conn, limit=1, trip_scope=scope)
    with conn.cursor() as cur:
        cur.execute("SELECT COUNT(*) AS n FROM etl_missing_records WHERE s_trip_scope=%s AND dt_resolved IS NULL",
                    (scope,))
        missing_open = int(cur.fetchone()["n"])
        cur.execute("""SELECT COUNT(*) AS days, SUM(s_status='match') AS matched,
                              SUM(s_status='mismatch') AS mismatched, SUM(s_status='error') AS errors,
                              MAX(dt_checked) AS last_checked
                       FROM etl_reconciliation WHERE s_trip_scope=%s AND d_day >= CURDATE() - INTERVAL %s DAY""",
                    (scope, settings.RECONCILE_DAYS))
        chk = cur.fetchone() or {}
    running_here = active.get("feed") in (scope, "ALL")
    return {
        "scope": scope, "ready": _ready(scope),
        "enabled": bool(cfg.get("enabled")), "paused": bool(cfg.get("paused")),
        "interval_minutes": cfg.get("interval_minutes"), "lookback_minutes": cfg.get("lookback_minutes"),
        "watermark": _iso(wm),
        "data_age_minutes": round((datetime.now() - wm).total_seconds() / 60) if wm else None,
        "next_run": get_next_run_time() if scope == "ZONAL" else get_local_next_run_time(),
        "running": running_here, "progress": active if running_here else None,
        "last_run": runs[0] if runs else None,
        "missing_open": missing_open,
        "check": {"days": int(chk.get("days") or 0), "matched": int(chk.get("matched") or 0),
                  "mismatched": int(chk.get("mismatched") or 0), "errors": int(chk.get("errors") or 0),
                  "last_checked": _iso(chk.get("last_checked"))},
    }


@router.get("/overview")
def overview(conn=Depends(get_db)):
    active = etl_control.active()
    return {"busy": sync_busy(), "active": active,
            "feeds": {f: _feed_overview(conn, s, active) for f, s in FEEDS.items()},
            "reconcile_days": settings.RECONCILE_DAYS}


# ------------------------------------------------------------------ #
# Controls
# ------------------------------------------------------------------ #

@router.post("/{feed}/run")
def run_now(feed: str, background_tasks: BackgroundTasks):
    """Runs even while paused (an explicit ask); not while disabled."""
    scope = _scope(feed)
    if not _ready(scope):
        return {"status": "not_configured"}
    return _start(background_tasks, run_sync if scope == "ZONAL" else run_local_sync, None, "manual")


@router.post("/{feed}/stop")
def stop(feed: str, force: bool = False):
    scope = _scope(feed)
    ok = etl_control.request_stop(scope, force=force) or (
        etl_control.active().get("feed") == "ALL" and etl_control.request_stop(None, force=force))
    return {"status": "stopping" if ok else "not_running", "force": force,
            "active": etl_control.active()}


def _set(conn, scope: str, patch: dict, stop_running: bool) -> dict:
    cfg = _save(conn, scope, patch)
    _reschedule()
    stopped = etl_control.request_stop(scope) if stop_running else False
    return {"status": "ok", "config": cfg, "stopping_current_run": stopped}


@router.post("/{feed}/pause")
def pause(feed: str, conn=Depends(get_db)):
    """Hold the schedule and stop the current run after its batch."""
    return _set(conn, _scope(feed), {"paused": True}, stop_running=True)


@router.post("/{feed}/resume")
def resume(feed: str, background_tasks: BackgroundTasks, conn=Depends(get_db)):
    """Restart the schedule and catch up now."""
    scope = _scope(feed)
    out = _set(conn, scope, {"paused": False}, stop_running=False)
    if out["config"].get("enabled") and _ready(scope):
        out["run"] = _start(background_tasks, run_sync if scope == "ZONAL" else run_local_sync,
                            None, "resume")
    return out


@router.post("/{feed}/enable")
def enable(feed: str, conn=Depends(get_db)):
    return _set(conn, _scope(feed), {"enabled": True, "paused": False}, stop_running=False)


@router.post("/{feed}/disable")
def disable(feed: str, conn=Depends(get_db)):
    return _set(conn, _scope(feed), {"enabled": False}, stop_running=True)


class FeedSettings(BaseModel):
    interval_minutes: int | None = None
    lookback_minutes: int | None = None


@router.put("/{feed}/settings")
def feed_settings(feed: str, body: FeedSettings, conn=Depends(get_db)):
    try:
        return _set(conn, _scope(feed), body.model_dump(exclude_none=True), stop_running=False)
    except ValueError as e:
        raise HTTPException(422, str(e))


# ------------------------------------------------------------------ #
# Runs and replay
# ------------------------------------------------------------------ #

@router.get("/runs")
def runs(scope: str | None = None, limit: int = 30, conn=Depends(get_db)):
    return {"runs": get_recent_runs(conn, limit=min(max(limit, 1), 200),
                                    trip_scope=scope.upper() if scope else None)}


@router.post("/runs/{run_id}/replay")
def replay_run(run_id: int, background_tasks: BackgroundTasks, conn=Depends(get_db)):
    """Re-run exactly that run's window (idempotent; does not move the watermark)."""
    with conn.cursor() as cur:
        cur.execute("SELECT s_trip_scope, window_start, window_end FROM tta_sync_runs WHERE id=%s", (run_id,))
        r = cur.fetchone()
    if not r:
        raise HTTPException(404, "run not found")
    if not (r["window_start"] and r["window_end"]):
        raise HTTPException(400, "this run recorded no window (older than 2026-10-23); "
                                 "use the backfill on the ETL screen")
    if r["s_trip_scope"] == "ZONAL":
        # The zonal feed filters on departure DATE: replay whole days.
        frm = datetime.combine(r["window_start"].date(), datetime.min.time())
        to = datetime.combine(r["window_end"].date(), datetime.min.time())
        out = _start(background_tasks, run_backfill, frm, to, 1, None)
    else:
        out = _start(background_tasks, run_local_backfill, r["window_start"], r["window_end"], 24, "C", None)
    return {**out, "scope": r["s_trip_scope"], "window_start": _iso(r["window_start"]),
            "window_end": _iso(r["window_end"])}


# ------------------------------------------------------------------ #
# Daily check against eTrans
# ------------------------------------------------------------------ #

@router.get("/reconciliation")
def reconciliation(scope: str | None = None, days: int = 30, conn=Depends(get_db)):
    rows = etl_reconcile.recent_days(conn, scope.upper() if scope else None, min(max(days, 1), 120))
    for r in rows:
        for k in ("j_missing", "j_extra"):
            if isinstance(r.get(k), str):
                r[k] = json.loads(r[k])
        r["d_day"] = _iso(r["d_day"])
        r["dt_checked"] = _iso(r["dt_checked"])
    return {"days": rows}


class ReconcileBody(BaseModel):
    scope: str = "ALL"            # ZONAL | LOCAL | ALL
    days: int | None = None       # back from yesterday (default RECONCILE_DAYS)
    day: str | None = None        # one departure day, YYYY-MM-DD


@router.post("/reconcile")
def reconcile_now(body: ReconcileBody, background_tasks: BackgroundTasks):
    scope = body.scope.upper()
    scopes = etl_reconcile.SCOPES if scope == "ALL" else (scope,)
    if any(s not in etl_reconcile.SCOPES for s in scopes):
        raise HTTPException(422, "scope must be ZONAL, LOCAL or ALL")
    first = last = None
    if body.day:
        try:
            first = last = date.fromisoformat(body.day)
        except ValueError:
            raise HTTPException(422, "day must be YYYY-MM-DD")
    return _start(background_tasks, etl_reconcile.run_reconcile, scopes, body.days, first, last, "manual")


# ------------------------------------------------------------------ #
# Missing records
# ------------------------------------------------------------------ #

@router.get("/missing")
def missing(scope: str | None = None, status: str = "open", limit: int = 300, conn=Depends(get_db)):
    rows = etl_reconcile.list_missing(conn, scope.upper() if scope else None, status, min(max(limit, 1), 2000))
    for r in rows:
        for k in ("dt_departure", "dt_first_seen", "dt_last_seen", "dt_resolved"):
            r[k] = _iso(r.get(k))
    return {"records": rows}


class RetryBody(BaseModel):
    ids: list[int] | None = None
    scope: str | None = None


def _retry_job(ids, scope) -> dict:
    """Replay missing records under the sync lock (they fetch GPS and write)."""
    from config.database import get_connection
    from backend.app.services.tta_api_sync import _sync_lock
    if not _sync_lock.acquire(blocking=False):
        return {"status": "already_running"}
    etl_control.begin(scope or "ALL", "replay", "manual")
    conn = None
    try:
        conn = get_connection(read_timeout=3600, write_timeout=3600)
        return {"status": "ok", **etl_reconcile.retry_missing(conn, ids, scope)}
    except etl_control.StopRequested:
        return {"status": "stopped"}
    finally:
        etl_control.end()
        if conn is not None:
            conn.close()
        _sync_lock.release()


@router.post("/missing/retry")
def retry(body: RetryBody, background_tasks: BackgroundTasks):
    scope = body.scope.upper() if body.scope else None
    if scope and scope not in etl_reconcile.SCOPES:
        raise HTTPException(422, "scope must be ZONAL or LOCAL")
    return _start(background_tasks, _retry_job, body.ids, scope)
