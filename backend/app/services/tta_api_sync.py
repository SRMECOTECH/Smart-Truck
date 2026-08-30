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
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta

import requests

from config.settings import settings
from config.database import get_connection
from backend.app.services.tms_auth import get_auth_client
from backend.app.services.tta_ingestion import ingest_blocks, clean, parse_dt
from backend.app.services.etl_log import log_event

logger = logging.getLogger(__name__)


def _err_status(e) -> object:
    r = getattr(e, "response", None)
    return getattr(r, "status_code", None) if r is not None else None

WATERMARK_KEY = "tta_api_sync"
# The local feed keeps its own watermark so a local GPS failure never holds the
# zonal window (and vice versa).
LOCAL_WATERMARK_KEY = "tta_api_sync_local"

# ---- run state (single in-flight run; mirrors tta_ingestion's tracker) ----
# _sync_lock guards BOTH the scheduled/manual sync AND the backfill, so they
# never run concurrently (skip-if-running covers all triggers).
_sync_lock = threading.Lock()
_state_lock = threading.Lock()
_last_run: dict = {"status": "never"}
_running = False
_backfill_state: dict = {"status": "never"}
# Separate lock so a (slow) waypoint-registry rebuild never blocks a sync and
# never overlaps another rebuild. It writes tta_waypoints/_stats only, which
# syncs don't touch, so running alongside a sync is safe.
_wp_lock = threading.Lock()


# ============================================================== #
# Fetch — eTrans two-endpoint flow:
#   1. POST /vehicle/track/ttaReport/{entity_id}  -> flat trip array
#   2. per trip: GET /vehicle/trip-analysis/waypoints?vehicle=&fromDt=&toDt=
# ============================================================== #

def _url(endpoint: str) -> str:
    base = settings.TMS_API_BASE_URL.rstrip("/")
    return base + (endpoint if endpoint.startswith("/") else "/" + endpoint)


def _request(method: str, url: str, kind: str = "api", **kw) -> object:
    """Auth'd request with a single 401 invalidate-and-retry. Thread-safe:
    passes the failed token to invalidate() so concurrent callers don't
    stampede the login endpoint. Every call is recorded to the ETL log."""
    auth = get_auth_client()
    t0 = time.perf_counter()
    payload, params = kw.get("json"), kw.get("params")
    try:
        token = auth.get_token()
        resp = requests.request(method, url, headers={"Authorization": f"Bearer {token}"},
                                timeout=settings.TMS_API_TIMEOUT, **kw)
        if resp.status_code == 401:
            logger.info("TMS 401 — invalidating token and retrying once")
            auth.invalidate(token)
            token = auth.get_token()
            resp = requests.request(method, url, headers={"Authorization": f"Bearer {token}"},
                                    timeout=settings.TMS_API_TIMEOUT, **kw)
        resp.raise_for_status()
        data = resp.json()
    except Exception as e:
        log_event(kind, method=method, url=url, payload=payload, params=params,
                  status=_err_status(e), elapsed_ms=round((time.perf_counter() - t0) * 1000),
                  error=str(e))
        raise
    log_event(kind, method=method, url=url, payload=payload, params=params,
              status=resp.status_code, elapsed_ms=round((time.perf_counter() - t0) * 1000))
    return data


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
    data = _request("POST", url, kind="trips", json=payload)
    return data if isinstance(data, list) else []


def fetch_gps(vehicle: str, from_dt: datetime, to_dt: datetime) -> list[dict]:
    """GET the waypoint/ping trail for one vehicle over its trip window."""
    params = {
        "vehicle": vehicle,
        "fromDt": from_dt.strftime(settings.TMS_GPS_DATETIME_FORMAT),
        "toDt": to_dt.strftime(settings.TMS_GPS_DATETIME_FORMAT),
    }
    data = _request("GET", _url(settings.TMS_GPS_ENDPOINT), kind="gps", params=params)
    return data if isinstance(data, list) else []


def _fetch_gps_resilient(vehicle: str, frm: datetime, to: datetime) -> list[dict]:
    """fetch_gps with bounded retries + linear backoff on transient errors.
    Raises the last error if every attempt fails (caller treats as a failure,
    never as 'no pings')."""
    last = None
    for attempt in range(1, max(1, settings.TMS_GPS_RETRIES) + 1):
        try:
            return fetch_gps(vehicle, frm, to)
        except Exception as e:  # noqa: BLE001 — network/HTTP errors are retriable
            last = e
            if attempt < settings.TMS_GPS_RETRIES:
                time.sleep(settings.TMS_GPS_RETRY_BACKOFF * attempt)
    raise last if last else RuntimeError("GPS fetch failed")


def _build_block_safe(trip: dict) -> tuple[dict, object]:
    """Assemble one {vehicle, trip, gps} block, fetching the trip's GPS trail
    windowed by its own booking_date → ata_out.

    Returns (block, failed_trip_no_or_None). On a GPS fetch that fails after
    all retries, the trip is still returned (so the trip row is ingested) but
    with empty gps AND flagged as failed — the caller then holds the watermark
    so the window (and this trip's GPS) is retried next run. GPS is never
    silently dropped.
    """
    vehicle = clean(trip.get("vehicle_no"))
    trip_no = trip.get("trip_no") or trip.get("i_trip_no")
    frm = parse_dt(trip.get("booking_date")) or parse_dt(trip.get("dept_date"))
    to = (parse_dt(trip.get("ata_out")) or parse_dt(trip.get("ata"))
          or parse_dt(trip.get("trip_closing_dt")))
    if not (vehicle and frm and to):
        # No resolvable GPS window — nothing to fetch, not a failure.
        return {"vehicle": vehicle, "trip": trip, "gps": []}, None
    try:
        gps = _fetch_gps_resilient(vehicle, frm, to)
        return {"vehicle": vehicle, "trip": trip, "gps": gps}, None
    except Exception as e:  # noqa: BLE001
        logger.error("GPS fetch permanently failed for trip %s (%s) after %d tries: %s",
                     trip_no, vehicle, settings.TMS_GPS_RETRIES, e)
        return {"vehicle": vehicle, "trip": trip, "gps": []}, trip_no


def fetch_blocks(since: datetime, until: datetime,
                 entity_ids: list[int]) -> tuple[list[dict], list]:
    """Fetch trips (+ per-trip GPS) for the given entities over the window.

    Trips are fetched sequentially (one cheap POST per entity); the per-trip
    GPS pulls — the real bottleneck — run in a bounded thread pool. Returns
    (blocks, failed_trip_nos); a non-empty failure list means some GPS could
    not be fetched and the window should be retried (watermark held).
    """
    trips: list[dict] = []
    for entity_id in entity_ids:
        entity_trips = fetch_trips(entity_id, since, until)
        logger.info("TMS entity %s: %d trip(s) [%s .. %s]",
                    entity_id, len(entity_trips),
                    since.strftime(settings.TMS_TRIP_DATE_FORMAT),
                    until.strftime(settings.TMS_TRIP_DATE_FORMAT))
        for trip in entity_trips:
            if trip.get("trip_no") is not None or trip.get("i_trip_no") is not None:
                trips.append(trip)

    blocks: list[dict] = []
    failed: list = []
    workers = max(1, settings.TMS_GPS_WORKERS)
    if workers == 1 or len(trips) <= 1:
        results = (_build_block_safe(t) for t in trips)
    else:
        # get_token() is thread-safe and refreshes transparently, so a long
        # parallel pull spanning the ~10-min token life stays authenticated.
        with ThreadPoolExecutor(max_workers=workers) as ex:
            results = list(ex.map(_build_block_safe, trips))

    for block, fail in results:
        blocks.append(block)
        if fail is not None:
            failed.append(fail)

    total_gps = sum(len(b["gps"]) for b in blocks)
    logger.info("TMS fetch: %d trip block(s), %d GPS ping(s), %d GPS failure(s) [%d workers]",
                len(blocks), total_gps, len(failed), workers)
    return blocks, failed


# ============================================================== #
# Watermark (last successful window-end, persisted in app_settings)
# ============================================================== #

def get_watermark(conn, key: str = WATERMARK_KEY) -> datetime | None:
    with conn.cursor() as cur:
        cur.execute("SELECT s_value FROM app_settings WHERE s_key=%s", (key,))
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


def set_watermark(conn, ts: datetime, key: str = WATERMARK_KEY) -> None:
    payload = json.dumps({"last_synced": ts.isoformat()})
    with conn.cursor() as cur:
        cur.execute(
            "INSERT INTO app_settings (s_key, s_value) VALUES (%s, %s) "
            "ON DUPLICATE KEY UPDATE s_value=VALUES(s_value)",
            (key, payload),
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
    gps_failed INT DEFAULT 0,              -- trips whose GPS deferred for retry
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
        # Add gps_failed to a table created before this column existed.
        try:
            cur.execute("ALTER TABLE tta_sync_runs ADD COLUMN gps_failed INT DEFAULT 0")
        except Exception:
            pass  # column already present
    conn.commit()


def _record_run(conn, row: dict) -> None:
    """Persist one run to tta_sync_runs (best-effort; never breaks a sync)."""
    try:
        _bootstrap_runs(conn)
        with conn.cursor() as cur:
            cur.execute(
                """INSERT INTO tta_sync_runs
                   (trigger_type, status, window_start, window_end, blocks_fetched,
                    trips_upserted, gps_inserted, gps_skipped, gps_failed, legacy_trips_synced,
                    error, started_at, finished_at, elapsed_seconds)
                   VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
                (row.get("trigger"), row.get("status"),
                 row.get("window_start"), row.get("window_end"), row.get("blocks_fetched", 0),
                 row.get("trips_upserted", 0), row.get("gps_inserted", 0), row.get("gps_skipped", 0),
                 row.get("gps_failed", 0), row.get("legacy_trips_synced", 0), row.get("error"),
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
                      gps_failed, legacy_trips_synced, error, started_at, finished_at,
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

        log_event("run", status="started", detail=trigger,
                  window_start=window_start.isoformat(), window_end=window_end.isoformat(),
                  entities=entity_ids)

        blocks, gps_failures = fetch_blocks(window_start, window_end, entity_ids)

        if blocks:
            # Skip the inline waypoint-registry rebuild — it runs on its own
            # cadence (run_waypoint_refresh) so the per-run path stays fast.
            summary = ingest_blocks(conn, blocks, refresh_waypoint_registry=False)
        else:
            summary = {"status": "ok", "trips_upserted": 0,
                       "gps_inserted": 0, "gps_skipped": 0, "errors": []}

        # Advance the watermark ONLY when the window is fully captured. If any
        # trip's GPS could not be fetched, HOLD the watermark so the whole
        # window (and that trip's GPS) is retried next run — no GPS is lost.
        # The trip rows themselves are already ingested (idempotent), so this
        # only re-pulls; dedup absorbs the overlap.
        if gps_failures:
            logger.warning("Holding watermark: %d trip(s) had GPS fetch failures "
                           "(will retry next run): %s",
                           len(gps_failures), gps_failures[:20])
        else:
            set_watermark(conn, window_end)

        # Per-run breakdown for the ETL log.
        trips_fetched = len(blocks)                          # returned by trip API
        trips_passed = summary.get("trips_upserted", 0)      # stored into tta_trips
        trips_failed = max(0, trips_fetched - trips_passed)  # couldn't be ingested
        trips_with_gps = sum(1 for b in blocks if b.get("gps"))  # got >=1 ping
        gps_deferred = len(gps_failures)                     # GPS fetch failed → retry

        status = "partial" if gps_failures else "ok"
        result = {
            "status": status,
            "trigger": trigger,
            "window_start": window_start.isoformat(),
            "window_end": window_end.isoformat(),
            "blocks_fetched": trips_fetched,
            "trips_fetched": trips_fetched,
            "trips_passed": trips_passed,
            "trips_failed": trips_failed,
            "trips_with_gps": trips_with_gps,
            "trips_upserted": trips_passed,
            "gps_inserted": summary.get("gps_inserted", 0),
            "gps_skipped": summary.get("gps_skipped", 0),
            "gps_failed": gps_deferred,
            "watermark_advanced": not gps_failures,
            "legacy_trips_synced": summary.get("legacy_trips_synced", 0),
            "errors": summary.get("errors", []),
            "finished_at": datetime.now().isoformat(),
            "elapsed_seconds": round((datetime.now() - started).total_seconds(), 1),
        }
        logger.info("TMS sync %s (%s): fetched=%d passed=%d failed=%d gps_for=%d/%d trips "
                    "(%d pings, %d dup, %d GPS deferred)",
                    status, trigger, trips_fetched, trips_passed, trips_failed,
                    trips_with_gps, trips_fetched, result["gps_inserted"],
                    result["gps_skipped"], gps_deferred)
        _record_run(conn, {
            "trigger": trigger, "status": status,
            "window_start": window_start, "window_end": window_end,
            "blocks_fetched": len(blocks),
            "trips_upserted": summary.get("trips_upserted", 0),
            "gps_inserted": summary.get("gps_inserted", 0),
            "gps_skipped": summary.get("gps_skipped", 0),
            "gps_failed": len(gps_failures),
            "legacy_trips_synced": summary.get("legacy_trips_synced", 0),
            "error": (f"{len(gps_failures)} trip(s) GPS deferred for retry"
                      if gps_failures else None),
            "started_at": started, "finished_at": datetime.now(),
            "elapsed_seconds": result["elapsed_seconds"],
        })
        log_event("run", status=status, detail=trigger,
                  elapsed_ms=round(result["elapsed_seconds"] * 1000),
                  trips_fetched=trips_fetched, trips_passed=trips_passed,
                  trips_failed=trips_failed, trips_with_gps=trips_with_gps,
                  gps_records=result["gps_inserted"], gps_skipped=result["gps_skipped"],
                  gps_deferred=gps_deferred,
                  error=(result["errors"][0] if result["errors"] else None))
        with _state_lock:
            _last_run.clear()
            _last_run.update(result)
        return result

    except Exception as e:
        logger.exception("TMS sync failed (%s)", trigger)
        log_event("run", status="error", detail=trigger, error=str(e),
                  elapsed_ms=round((datetime.now() - started).total_seconds() * 1000))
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


def run_waypoint_refresh(conn=None) -> dict:
    """Rebuild the derived waypoint registry from all GPS. Runs on its own
    cadence (scheduler) or on demand, off the per-sync critical path. Skips if
    another rebuild is already running."""
    if not _wp_lock.acquire(blocking=False):
        logger.info("Waypoint refresh already running — skipping")
        return {"status": "already_running"}
    own_conn = conn is None
    started = datetime.now()
    try:
        if own_conn:
            # Batch aggregation over the whole GPS table can run for minutes —
            # use a generous timeout, not the 300s request-oriented default.
            conn = get_connection(read_timeout=3600, write_timeout=3600)
        from backend.app.services.tta_waypoints import refresh_waypoints
        res = refresh_waypoints(conn)
        # Same "derived from all GPS" cadence: keep the per-trip ping counts and
        # the Network-Analytics aggregates fresh so those reads never scan the
        # billion-row tta_trip_gps live.
        from backend.app.services.tta_network import (
            refresh_gps_ping_counts, refresh_network_aggregates,
        )
        ping_counts = refresh_gps_ping_counts(conn)
        net = refresh_network_aggregates(conn)
        elapsed = round((datetime.now() - started).total_seconds(), 1)
        logger.info("Waypoint + network refresh in %.1fs: registry=%s net=%s", elapsed, res, net)
        return {"status": "ok", "elapsed_seconds": elapsed, "result": res,
                "ping_counts_reconciled": ping_counts, "network_aggregates": net}
    except Exception as e:
        logger.exception("Waypoint refresh failed")
        return {"status": "error", "error": str(e)}
    finally:
        if own_conn and conn is not None:
            conn.close()
        _wp_lock.release()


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

        totals = {"trips": 0, "gps_ins": 0, "gps_skip": 0, "gps_fail": 0}
        chunks_done = 0
        cursor = from_date
        while cursor <= to_date:
            chunk_end = min(cursor + step - timedelta(days=1), to_date)
            logger.info("Backfill chunk %d/%d: %s .. %s",
                        chunks_done + 1, total_chunks,
                        cursor.date(), chunk_end.date())
            try:
                blocks, gps_failures = fetch_blocks(cursor, chunk_end, entity_ids)
                if blocks:
                    summary = ingest_blocks(conn, blocks, refresh_waypoint_registry=False)
                    totals["trips"] += summary.get("trips_upserted", 0)
                    totals["gps_ins"] += summary.get("gps_inserted", 0)
                    totals["gps_skip"] += summary.get("gps_skipped", 0)
                totals["gps_fail"] += len(gps_failures)
                if gps_failures:
                    # No data lost: re-run this range (idempotent) to fill the
                    # deferred GPS; flag it so the operator knows.
                    _set_backfill(errors=_backfill_state["errors"] + [
                        f"{cursor.date()}..{chunk_end.date()}: {len(gps_failures)} "
                        f"trip(s) GPS deferred — re-run this range to fill"])
            except Exception as e:
                logger.exception("Backfill chunk failed (%s..%s)", cursor.date(), chunk_end.date())
                _set_backfill(errors=_backfill_state["errors"] + [
                    f"{cursor.date()}..{chunk_end.date()}: {e}"])
            chunks_done += 1
            _set_backfill(chunks_done=chunks_done, trips_upserted=totals["trips"],
                          gps_inserted=totals["gps_ins"], gps_skipped=totals["gps_skip"],
                          gps_failed=totals["gps_fail"],
                          percent=round(chunks_done / total_chunks * 100, 1))
            cursor += step

        result = {
            "status": "ok" if totals["gps_fail"] == 0 else "partial",
            "from_date": from_date.isoformat(), "to_date": to_date.isoformat(),
            "chunk_days": chunk_days, "chunks": total_chunks,
            "trips_upserted": totals["trips"], "gps_inserted": totals["gps_ins"],
            "gps_skipped": totals["gps_skip"], "gps_failed": totals["gps_fail"],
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
