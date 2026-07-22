"""
Scheduled TMS API Sync
----------------------
Pulls trip + GPS data from the upstream TMS HTTP API and hands it to the
existing idempotent loader (tta_ingestion.ingest_blocks), as an alternative
to CSV/Excel upload.

Duplicate safety (the core requirement) is guaranteed downstream by the DB:
  * tta_trips     — upsert on i_trip_no (PK)
  * trips (legacy)— upsert on dispatch_entry_no (UNIQUE)
  * tta_trip_gps  — INSERT IGNORE on uq_gps_ping (i_trip_no, s_device_id, dt_message)
so re-fetching an overlapping time window never creates duplicate rows.

This module only adds the *fetch*, *watermark* and *run-lock* layers:
  * fetch_blocks(since, until) — auth'd, paginated pull → block list
  * get/set_watermark          — last successful window-end in app_settings
  * run_sync(trigger)          — orchestrates one run (skip-if-running)

Auth (JWT access + refresh, ~10-min access token) lives in tms_auth.py.
"""

import json
import logging
import threading
from datetime import datetime, timedelta

import requests

from config.settings import settings
from config.database import get_connection
from backend.app.services.tms_auth import get_auth_client
from backend.app.services.tta_ingestion import ingest_blocks, clean, parse_dt

logger = logging.getLogger(__name__)

WATERMARK_KEY = "tta_api_sync"

# ---- run state (single in-flight run; mirrors tta_ingestion's tracker) ----
# _sync_lock guards BOTH the scheduled/manual sync AND the backfill, so they
# never run concurrently (skip-if-running covers all triggers).
_sync_lock = threading.Lock()
_state_lock = threading.Lock()
_last_run: dict = {"status": "never"}
_running = False
_backfill_state: dict = {"status": "never"}


# ============================================================== #
# Fetch — eTrans two-endpoint flow:
#   1. POST /vehicle/track/ttaReport/{entity_id}  -> flat trip array
#   2. per trip: GET /vehicle/trip-analysis/waypoints?vehicle=&fromDt=&toDt=
# ============================================================== #

def _url(endpoint: str) -> str:
    base = settings.TMS_API_BASE_URL.rstrip("/")
    return base + (endpoint if endpoint.startswith("/") else "/" + endpoint)


def _auth_headers() -> dict:
    return {"Authorization": f"Bearer {get_auth_client().get_token()}"}


def _request(method: str, url: str, **kw) -> object:
    """Auth'd request with a single 401 invalidate-and-retry."""
    resp = requests.request(method, url, headers=_auth_headers(),
                            timeout=settings.TMS_API_TIMEOUT, **kw)
    if resp.status_code == 401:
        logger.info("TMS 401 — invalidating token and retrying once")
        get_auth_client().invalidate()
        resp = requests.request(method, url, headers=_auth_headers(),
                                timeout=settings.TMS_API_TIMEOUT, **kw)
    resp.raise_for_status()
    return resp.json()


def fetch_trips(entity_id: int, from_date: datetime, to_date: datetime) -> list[dict]:
    """POST the TTA report for one entity over a date window → list of trips."""
    url = f"{_url(settings.TMS_TRIP_ENDPOINT)}/{entity_id}"
    payload = {
        "entity_id": entity_id,
        "entityId": entity_id,
        "closedReason": settings.TMS_CLOSED_REASON,
        "fromDate": from_date.strftime(settings.TMS_TRIP_DATE_FORMAT),
        "toDate": to_date.strftime(settings.TMS_TRIP_DATE_FORMAT),
        "tripStatus": settings.TMS_TRIP_STATUS,
        "tag": "0",
        "vehicle": "ALL",
        "specialcontract": "",
    }
    data = _request("POST", url, json=payload)
    return data if isinstance(data, list) else []


def fetch_gps(vehicle: str, from_dt: datetime, to_dt: datetime) -> list[dict]:
    """GET the waypoint/ping trail for one vehicle over its trip window."""
    params = {
        "vehicle": vehicle,
        "fromDt": from_dt.strftime(settings.TMS_GPS_DATETIME_FORMAT),
        "toDt": to_dt.strftime(settings.TMS_GPS_DATETIME_FORMAT),
    }
    data = _request("GET", _url(settings.TMS_GPS_ENDPOINT), params=params)
    return data if isinstance(data, list) else []


def _build_block(trip: dict) -> dict:
    """Assemble one {vehicle, trip, gps} block: fetch the trip's GPS trail
    windowed by its own booking_date → ata_out. The raw eTrans field names
    map straight onto ingest_blocks' existing mappers."""
    vehicle = clean(trip.get("vehicle_no"))
    gps: list = []
    # GPS window: booking → ata_out (with sensible fallbacks per the trip fields)
    frm = parse_dt(trip.get("booking_date")) or parse_dt(trip.get("dept_date"))
    to = (parse_dt(trip.get("ata_out")) or parse_dt(trip.get("ata"))
          or parse_dt(trip.get("trip_closing_dt")))
    if vehicle and frm and to:
        try:
            gps = fetch_gps(vehicle, frm, to)
        except Exception as e:
            logger.warning("GPS fetch failed for trip %s (%s): %s",
                           trip.get("trip_no"), vehicle, e)
    return {"vehicle": vehicle, "trip": trip, "gps": gps}


def fetch_blocks(since: datetime, until: datetime, entity_ids: list[int]) -> list[dict]:
    """Fetch trips (+ per-trip GPS) for the given entities over the window.

    get_token() is re-checked on every request, so a long pull spanning the
    ~10-min access-token life refreshes transparently.
    """
    blocks: list[dict] = []
    for entity_id in entity_ids:
        trips = fetch_trips(entity_id, since, until)
        logger.info("TMS entity %s: %d trip(s) [%s .. %s]",
                    entity_id, len(trips),
                    since.strftime(settings.TMS_TRIP_DATE_FORMAT),
                    until.strftime(settings.TMS_TRIP_DATE_FORMAT))
        for trip in trips:
            if trip.get("trip_no") is None and trip.get("i_trip_no") is None:
                continue
            blocks.append(_build_block(trip))
    total_gps = sum(len(b["gps"]) for b in blocks)
    logger.info("TMS fetch: %d trip block(s), %d GPS ping(s) total",
                len(blocks), total_gps)
    return blocks


# ============================================================== #
# Watermark (last successful window-end, persisted in app_settings)
# ============================================================== #

def get_watermark(conn) -> datetime | None:
    with conn.cursor() as cur:
        cur.execute("SELECT s_value FROM app_settings WHERE s_key=%s", (WATERMARK_KEY,))
        row = cur.fetchone()
    if not row or not row.get("s_value"):
        return None
    val = row["s_value"]
    data = json.loads(val) if isinstance(val, str) else val
    ts = data.get("last_synced")
    if not ts:
        return None
    try:
        return datetime.fromisoformat(ts)
    except ValueError:
        return None


def set_watermark(conn, ts: datetime) -> None:
    payload = json.dumps({"last_synced": ts.isoformat()})
    with conn.cursor() as cur:
        cur.execute(
            "INSERT INTO app_settings (s_key, s_value) VALUES (%s, %s) "
            "ON DUPLICATE KEY UPDATE s_value=VALUES(s_value)",
            (WATERMARK_KEY, payload),
        )
    conn.commit()


# ============================================================== #
# Run history — one persisted row per scheduled/manual sync run
# ============================================================== #

_RUNS_DDL = """
CREATE TABLE IF NOT EXISTS tta_sync_runs (
    id BIGINT AUTO_INCREMENT PRIMARY KEY,
    trigger_type VARCHAR(20),
    status VARCHAR(20),
    window_start DATETIME NULL,
    window_end DATETIME NULL,
    blocks_fetched INT DEFAULT 0,
    trips_upserted INT DEFAULT 0,          -- records into tta_trips
    gps_inserted INT DEFAULT 0,            -- records into tta_trip_gps
    gps_skipped INT DEFAULT 0,             -- duplicate pings ignored
    legacy_trips_synced INT DEFAULT 0,
    error TEXT NULL,
    started_at DATETIME NULL,
    finished_at DATETIME NULL,
    elapsed_seconds DECIMAL(10,1) NULL,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    INDEX idx_sync_runs_created (created_at DESC)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
"""


def _bootstrap_runs(conn):
    with conn.cursor() as cur:
        cur.execute(_RUNS_DDL)
    conn.commit()


def _record_run(conn, row: dict) -> None:
    """Persist one run to tta_sync_runs (best-effort; never breaks a sync)."""
    try:
        _bootstrap_runs(conn)
        with conn.cursor() as cur:
            cur.execute(
                """INSERT INTO tta_sync_runs
                   (trigger_type, status, window_start, window_end, blocks_fetched,
                    trips_upserted, gps_inserted, gps_skipped, legacy_trips_synced,
                    error, started_at, finished_at, elapsed_seconds)
                   VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
                (row.get("trigger"), row.get("status"),
                 row.get("window_start"), row.get("window_end"), row.get("blocks_fetched", 0),
                 row.get("trips_upserted", 0), row.get("gps_inserted", 0), row.get("gps_skipped", 0),
                 row.get("legacy_trips_synced", 0), row.get("error"),
                 row.get("started_at"), row.get("finished_at"), row.get("elapsed_seconds")),
            )
        conn.commit()
    except Exception as e:
        logger.warning("Could not record sync run: %s", e)


def get_recent_runs(conn, limit: int = 10) -> list[dict]:
    """Last N scheduled/manual runs, newest first."""
    _bootstrap_runs(conn)
    with conn.cursor() as cur:
        cur.execute(
            """SELECT id, trigger_type, status, window_start, window_end,
                      blocks_fetched, trips_upserted, gps_inserted, gps_skipped,
                      legacy_trips_synced, error, started_at, finished_at,
                      elapsed_seconds, created_at
               FROM tta_sync_runs ORDER BY id DESC LIMIT %s""",
            (int(limit),),
        )
        rows = cur.fetchall()
    for r in rows:
        for k in ("window_start", "window_end", "started_at", "finished_at", "created_at"):
            if r.get(k) is not None:
                r[k] = r[k].isoformat()
        if r.get("elapsed_seconds") is not None:
            r["elapsed_seconds"] = float(r["elapsed_seconds"])
    return rows


# ============================================================== #
# Orchestrator
# ============================================================== #

def _set_running(flag: bool, **extra) -> None:
    global _running
    with _state_lock:
        _running = flag
        _last_run.update(extra)


def is_running() -> bool:
    with _state_lock:
        return _running


def run_sync(conn=None, trigger: str = "scheduled") -> dict:
    """Run one sync cycle. Skips (returns 'already_running') if one is in flight.

    Opens its own DB connection when `conn` is None (scheduler / background
    task); pass a connection to reuse an existing one.
    """
    if not _sync_lock.acquire(blocking=False):
        logger.info("TMS sync already running — skipping %s trigger", trigger)
        return {"status": "already_running"}

    own_conn = conn is None
    started = datetime.now()
    _set_running(True, status="running", trigger=trigger, started_at=started.isoformat(),
                 error=None)
    try:
        if own_conn:
            conn = get_connection()

        # Effective config (DB-persisted, screen-editable) drives lookback +
        # which entities to pull.
        from backend.app.services.tta_sync_config import get_sync_config, effective_entity_ids
        cfg = get_sync_config(conn)
        entity_ids = effective_entity_ids(cfg)

        window_end = datetime.now()
        lookback = timedelta(minutes=cfg.get("lookback_minutes", settings.TMS_SYNC_LOOKBACK_MINUTES))
        watermark = get_watermark(conn)
        # Always re-fetch a lookback overlap so nothing slips between runs; the
        # DB dedup absorbs the re-fetched rows.
        window_start = (watermark or window_end) - lookback

        blocks = fetch_blocks(window_start, window_end, entity_ids)

        if blocks:
            summary = ingest_blocks(conn, blocks)
        else:
            summary = {"status": "ok", "trips_upserted": 0,
                       "gps_inserted": 0, "gps_skipped": 0, "errors": []}

        # Advance the watermark ONLY after a successful ingest.
        set_watermark(conn, window_end)

        result = {
            "status": "ok",
            "trigger": trigger,
            "window_start": window_start.isoformat(),
            "window_end": window_end.isoformat(),
            "blocks_fetched": len(blocks),
            "trips_upserted": summary.get("trips_upserted", 0),
            "gps_inserted": summary.get("gps_inserted", 0),
            "gps_skipped": summary.get("gps_skipped", 0),
            "legacy_trips_synced": summary.get("legacy_trips_synced", 0),
            "errors": summary.get("errors", []),
            "finished_at": datetime.now().isoformat(),
            "elapsed_seconds": round((datetime.now() - started).total_seconds(), 1),
        }
        logger.info("TMS sync ok (%s): %d blocks, %d trips, %d gps (+%d dup skipped)",
                    trigger, result["blocks_fetched"], result["trips_upserted"],
                    result["gps_inserted"], result["gps_skipped"])
        _record_run(conn, {
            "trigger": trigger, "status": "ok",
            "window_start": window_start, "window_end": window_end,
            "blocks_fetched": len(blocks),
            "trips_upserted": summary.get("trips_upserted", 0),
            "gps_inserted": summary.get("gps_inserted", 0),
            "gps_skipped": summary.get("gps_skipped", 0),
            "legacy_trips_synced": summary.get("legacy_trips_synced", 0),
            "error": None, "started_at": started, "finished_at": datetime.now(),
            "elapsed_seconds": result["elapsed_seconds"],
        })
        with _state_lock:
            _last_run.clear()
            _last_run.update(result)
        return result

    except Exception as e:
        logger.exception("TMS sync failed (%s)", trigger)
        err = {
            "status": "error",
            "trigger": trigger,
            "error": str(e),
            "started_at": started.isoformat(),
            "finished_at": datetime.now().isoformat(),
        }
        with _state_lock:
            _last_run.clear()
            _last_run.update(err)
        if conn is not None:
            _record_run(conn, {"trigger": trigger, "status": "error", "error": str(e),
                               "started_at": started, "finished_at": datetime.now()})
        # Watermark intentionally NOT advanced — next run retries this window.
        return err
    finally:
        _set_running(False)
        if own_conn and conn is not None:
            conn.close()
        _sync_lock.release()


def get_sync_status(conn) -> dict:
    """Snapshot for the /tta/sync/status endpoint."""
    from backend.app.services.tta_sync_config import get_sync_config, effective_entity_ids
    watermark = None
    try:
        wm = get_watermark(conn)
        watermark = wm.isoformat() if wm else None
    except Exception as e:
        logger.warning("Could not read watermark: %s", e)
    cfg = get_sync_config(conn)
    with _state_lock:
        last_run = dict(_last_run)
        running = _running
        backfill = dict(_backfill_state)
    return {
        "running": running,
        "enabled": cfg.get("enabled"),
        "ready": settings.TMS_SYNC_READY,
        "interval_minutes": cfg.get("interval_minutes"),
        "lookback_minutes": cfg.get("lookback_minutes"),
        "entity_ids": effective_entity_ids(cfg),
        "watermark": watermark,
        "auth": get_auth_client().status(),
        "last_run": last_run,
        "backfill": backfill,
    }


# ============================================================== #
# Bounded backfill — historical range in day-sized chunks
# ============================================================== #

def get_backfill_status() -> dict:
    with _state_lock:
        return dict(_backfill_state)


def _set_backfill(**extra) -> None:
    with _state_lock:
        _backfill_state.update(extra)


def run_backfill(from_date: datetime, to_date: datetime,
                 chunk_days: int = 1, conn=None) -> dict:
    """Backfill a historical [from_date, to_date] range in day-sized chunks.

    Shares the sync run-lock (won't overlap a scheduled run). Does NOT move the
    live watermark — backfill fills history; the scheduled sync owns the tail.
    Each chunk is fetched + ingested independently, so a mid-run failure keeps
    the chunks already committed. Dedup makes re-running a range safe.
    """
    if from_date > to_date:
        return {"status": "error", "error": "from_date must be <= to_date"}
    if not _sync_lock.acquire(blocking=False):
        logger.info("Sync/backfill already running — backfill skipped")
        return {"status": "already_running"}

    own_conn = conn is None
    started = datetime.now()
    chunk_days = max(1, int(chunk_days))
    step = timedelta(days=chunk_days)
    total_chunks = 0
    cursor = from_date
    while cursor <= to_date:
        total_chunks += 1
        cursor += step

    _set_backfill(status="running", started_at=started.isoformat(),
                  from_date=from_date.isoformat(), to_date=to_date.isoformat(),
                  chunk_days=chunk_days, total_chunks=total_chunks,
                  chunks_done=0, trips_upserted=0, gps_inserted=0,
                  gps_skipped=0, errors=[], error=None)
    try:
        if own_conn:
            conn = get_connection()

        from backend.app.services.tta_sync_config import get_sync_config, effective_entity_ids
        entity_ids = effective_entity_ids(get_sync_config(conn))

        totals = {"trips": 0, "gps_ins": 0, "gps_skip": 0}
        chunks_done = 0
        cursor = from_date
        while cursor <= to_date:
            chunk_end = min(cursor + step - timedelta(days=1), to_date)
            logger.info("Backfill chunk %d/%d: %s .. %s",
                        chunks_done + 1, total_chunks,
                        cursor.date(), chunk_end.date())
            try:
                blocks = fetch_blocks(cursor, chunk_end, entity_ids)
                if blocks:
                    summary = ingest_blocks(conn, blocks)
                    totals["trips"] += summary.get("trips_upserted", 0)
                    totals["gps_ins"] += summary.get("gps_inserted", 0)
                    totals["gps_skip"] += summary.get("gps_skipped", 0)
            except Exception as e:
                logger.exception("Backfill chunk failed (%s..%s)", cursor.date(), chunk_end.date())
                _set_backfill(errors=_backfill_state["errors"] + [
                    f"{cursor.date()}..{chunk_end.date()}: {e}"])
            chunks_done += 1
            _set_backfill(chunks_done=chunks_done, trips_upserted=totals["trips"],
                          gps_inserted=totals["gps_ins"], gps_skipped=totals["gps_skip"],
                          percent=round(chunks_done / total_chunks * 100, 1))
            cursor += step

        result = {
            "status": "ok",
            "from_date": from_date.isoformat(), "to_date": to_date.isoformat(),
            "chunk_days": chunk_days, "chunks": total_chunks,
            "trips_upserted": totals["trips"], "gps_inserted": totals["gps_ins"],
            "gps_skipped": totals["gps_skip"],
            "finished_at": datetime.now().isoformat(),
            "elapsed_seconds": round((datetime.now() - started).total_seconds(), 1),
        }
        _set_backfill(**result, percent=100.0)
        logger.info("Backfill done: %d chunks, %d trips, %d gps (+%d dup skipped) in %.0fs",
                    total_chunks, totals["trips"], totals["gps_ins"], totals["gps_skip"],
                    result["elapsed_seconds"])
        return result
    except Exception as e:
        logger.exception("Backfill failed")
        _set_backfill(status="error", error=str(e), finished_at=datetime.now().isoformat())
        return {"status": "error", "error": str(e)}
    finally:
        if own_conn and conn is not None:
            conn.close()
        _sync_lock.release()
