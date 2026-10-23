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
  * iter_block_batches(since, until, entities) — auth'd pull in BOUNDED
    batches; the only fetch path. The unbounded fetch_blocks() it
    replaced is gone: it materialised 22,723,069 ping dicts on
    2026-08-26 and exhausted the machine.
  * get/set_watermark          — last successful window-end in app_settings
  * run_sync(trigger)          — orchestrates one run (skip-if-running)

Auth (JWT access + refresh, ~10-min access token) lives in tms_auth.py.
"""

import json
import os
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
from backend.app.services import etl_control
from backend.app.services.etl_control import StopRequested
from backend.app.services.etl_reconcile import RunRecon, log_run_recon, merge_recon

logger = logging.getLogger(__name__)


def _err_status(e) -> object:
    r = getattr(e, "response", None)
    return getattr(r, "status_code", None) if r is not None else None

WATERMARK_KEY = "tta_api_sync"
# The local feed keeps its own watermark so a local GPS failure never holds the
# zonal window (and vice versa).
LOCAL_WATERMARK_KEY = "tta_api_sync_local"

class _SyncLock:
    """Thread lock + MySQL GET_LOCK: one sync at a time across ALL processes.

    A plain threading.Lock only serialises syncs inside one process. On
    2026-10-18 two backends were running on :8090 (one started 17 Oct and never
    stopped); each had its own scheduler and its own lock, so both could sync
    at once against the same tables. The named DB lock closes that: it belongs
    to a dedicated connection, so MySQL releases it by itself if the process
    dies — a crash can never leave the sync locked.

    Same interface as threading.Lock (acquire(blocking=False) / release()), so
    every caller is unchanged.
    """
    # GET_LOCK names are server-wide: scope by database so a staging copy on
    # the same MySQL does not block production (and vice versa).
    NAME = f"smart_truck_tms_sync:{settings.DB_NAME}"[:64]

    def __init__(self):
        self._local = threading.Lock()
        self._conn = None

    def acquire(self, blocking: bool = True) -> bool:
        if not self._local.acquire(blocking=blocking):
            return False
        try:
            conn = get_connection()
            with conn.cursor() as cur:
                # The lock lives as long as this idle connection. MySQL's default
                # wait_timeout (8 h) dropped it mid-way through a 9 h backfill on
                # 2026-10-19, silently freeing the lock for the last hour.
                cur.execute("SET SESSION wait_timeout = 86400")
                cur.execute("SELECT GET_LOCK(%s, %s) AS got", (self.NAME, 10 if blocking else 0))
                got = (cur.fetchone() or {}).get("got") == 1
        except Exception:  # noqa: BLE001 — no DB means no sync anyway
            logger.exception("Could not take the cross-process sync lock")
            got, conn = False, None
        if not got:
            if conn is not None:
                conn.close()
            self._local.release()
            logger.info("Sync lock held by another process — skipping")
            return False
        self._conn = conn
        return True

    def release(self) -> None:
        conn, self._conn = self._conn, None
        try:
            if conn is not None:
                with conn.cursor() as cur:
                    cur.execute("SELECT RELEASE_LOCK(%s)", (self.NAME,))
                conn.close()
        except Exception:  # noqa: BLE001 — closing the connection frees it anyway
            logger.warning("Sync lock release failed; connection drop frees it", exc_info=True)
        finally:
            self._local.release()


def sync_busy() -> bool:
    """True when any sync/backfill/purge holds the lock — here or in another
    process (an initial-load CLI, a second backend). The trigger endpoints check
    this so they never report "started" for a run that would silently skip."""
    if _sync_lock._local.locked():
        return True
    try:
        conn = get_connection()
        try:
            with conn.cursor() as cur:
                cur.execute("SELECT IS_USED_LOCK(%s) AS h", (_SyncLock.NAME,))
                return (cur.fetchone() or {}).get("h") is not None
        finally:
            conn.close()
    except Exception:  # noqa: BLE001 — DB down: the run itself will report it
        return False


# ---- run state (single in-flight run; mirrors tta_ingestion's tracker) ----
# _sync_lock guards BOTH the scheduled/manual sync AND the backfill, so they
# never run concurrently (skip-if-running covers all triggers) — in this
# process and in any other backend pointed at the same database.
_sync_lock = _SyncLock()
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
    etl_control.check_force()      # Force stop lands before the next eTrans call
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


RETRY_STATUS = (429, 500, 502, 503, 504)


def _request_retrying(method: str, url: str, kind: str = "api", **kw) -> object:
    """_request with back-off retries for trip-list calls (TMS_TRIP_RETRIES).

    A trip-list call that fails costs the whole window, so a passing eTrans
    hiccup (429 rate limit, 5xx, timeout, dropped connection) is retried after
    5 s, 15 s, 45 s ... (or eTrans' own Retry-After). Other 4xx are not
    retried: asking again cannot fix them. GPS calls keep their own retry
    (_fetch_gps_resilient), so this is not layered under them."""
    tries = max(1, settings.TMS_TRIP_RETRIES)
    for attempt in range(1, tries + 1):
        try:
            return _request(method, url, kind=kind, **kw)
        except StopRequested:
            raise
        except requests.HTTPError as e:
            code = _err_status(e)
            if code not in RETRY_STATUS or attempt == tries:
                raise
            retry_after = getattr(getattr(e, "response", None), "headers", {}).get("Retry-After")
            wait = min(120.0, float(retry_after)) if (retry_after or "").isdigit() else 5.0 * 3 ** (attempt - 1)
        except (requests.ConnectionError, requests.Timeout):
            if attempt == tries:
                raise
            wait = 5.0 * 3 ** (attempt - 1)
        logger.warning("eTrans %s %s failed (attempt %d/%d) - retrying in %.0fs", method, url,
                       attempt, tries, wait)
        etl_control.sleep(wait)
    raise RuntimeError("unreachable")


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
    data = _request_retrying("POST", url, kind="trips", json=payload)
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
        except StopRequested:
            raise
        except Exception as e:  # noqa: BLE001 — network/HTTP errors are retriable
            last = e
            if attempt < settings.TMS_GPS_RETRIES:
                etl_control.sleep(settings.TMS_GPS_RETRY_BACKOFF * attempt)
    raise last if last else RuntimeError("GPS fetch failed")


def zonal_gps_window_ok(trip: dict) -> bool:
    """A GPS trail can be asked for: vehicle + start + end (as below)."""
    return bool(clean(trip.get("vehicle_no"))
                and (parse_dt(trip.get("booking_date")) or parse_dt(trip.get("dept_date")))
                and (parse_dt(trip.get("ata_out")) or parse_dt(trip.get("ata"))
                     or parse_dt(trip.get("trip_closing_dt"))))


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
    except StopRequested:
        raise
    except Exception as e:  # noqa: BLE001
        logger.error("GPS fetch permanently failed for trip %s (%s) after %d tries: %s",
                     trip_no, vehicle, settings.TMS_GPS_RETRIES, e)
        return {"vehicle": vehicle, "trip": trip, "gps": []}, trip_no


def _collect_trips(since: datetime, until: datetime,
                   entity_ids: list[int], sink: RunRecon | None = None) -> list[dict]:
    """Trip headers only (one cheap POST per entity) — no GPS yet.
    `sink` sees every record eTrans returned, before any filtering, so the
    run's reconciliation can account for each one."""
    trips: list[dict] = []
    for entity_id in entity_ids:
        entity_trips = fetch_trips(entity_id, since, until)
        if sink is not None:
            sink.seen(entity_trips)
        logger.info("TMS entity %s: %d trip(s) [%s .. %s]",
                    entity_id, len(entity_trips),
                    since.strftime(settings.TMS_TRIP_DATE_FORMAT),
                    until.strftime(settings.TMS_TRIP_DATE_FORMAT))
        for trip in entity_trips:
            if trip.get("trip_no") is not None or trip.get("i_trip_no") is not None:
                trips.append(trip)
    return trips


def _block_trip_no(block: dict):
    """Trip number out of a fetched block, matching how ingest resolves it.

    The upstream sends `trip_no`; `i_trip_no` is accepted for the same reason
    tta_ingestion accepts both.
    """
    trip = (block or {}).get("trip") or {}
    for key in ("trip_no", "i_trip_no"):
        val = trip.get(key)
        if val is not None:
            try:
                return int(val)
            except (TypeError, ValueError):
                return None
    return None


def _build_batch(trips: list[dict]) -> tuple[list[dict], list]:
    """Pull GPS for one bounded slice of trips."""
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
    return blocks, failed


def iter_block_batches(since: datetime, until: datetime, entity_ids: list[int],
                       batch_size: int | None = None, sink: RunRecon | None = None):
    """Yield (blocks, failed) in bounded batches.

    THE ONLY FETCH PATH. The caller ingests each batch and lets it go, so peak
    memory is bounded by (batch_size x pings-per-trip) instead of the entire
    window — measured at 173 MB for 252,332 pings. Fetching a 25-day window
    whole produced 22,723,069 ping dicts on 2026-08-26 and exhausted the
    machine; the helper that did that has been removed rather than deprecated,
    so the shape cannot come back by accident.

    `failed` is per-batch; a caller that holds the watermark on failure should
    accumulate across batches (a non-empty list anywhere means the window was
    not fully captured).
    """
    size = batch_size or max(1, settings.TMS_GPS_BATCH_SIZE)
    trips = _collect_trips(since, until, entity_ids, sink=sink)
    workers = max(1, settings.TMS_GPS_WORKERS)
    n_blocks = n_gps = n_failed = 0

    for i in range(0, len(trips), size):
        etl_control.progress(phase="GPS + store", records_done=i, records_total=len(trips))
        blocks, failed = _build_batch(trips[i:i + size])
        n_blocks += len(blocks)
        n_gps += sum(len(b["gps"]) for b in blocks)
        n_failed += len(failed)
        yield blocks, failed

    logger.info("TMS fetch: %d trip block(s), %d GPS ping(s), %d GPS failure(s) "
                "[%d workers, batch=%d]", n_blocks, n_gps, n_failed, workers, size)


# ============================================================== #
# Bounded hold — liveness when a GPS fetch will never succeed
# ============================================================== #

# How many consecutive runs may hold the watermark for the SAME window before
# the feed gives up on those trips and moves on.
MAX_HOLD_RUNS = int(os.getenv("TMS_SYNC_MAX_HOLD_RUNS", "3"))


def _hold_key(watermark_key: str) -> str:
    return f"{watermark_key}_hold"


def should_hold(conn, watermark_key: str, window_end: datetime,
                failures: list) -> tuple:
    """Decide whether to hold the watermark. Returns (hold, attempts, giving_up).

    Holding on a GPS failure is right for a blip and catastrophic for a
    permanent one. Before the window cap, a held watermark meant the next
    window simply grew; with the cap it is PINNED, so a single trip whose GPS
    can never be fetched -- a decommissioned device, a vehicle the upstream no
    longer knows -- freezes the feed forever while every run reports
    "partial". At ~529 local trips a day that is close to inevitable.

    So the hold is bounded. The same window may be retried MAX_HOLD_RUNS times;
    after that the watermark advances and the trips are reported as
    permanently deferred, because a stalled feed is a worse outcome than a
    known gap somebody can re-backfill.
    """
    if not failures:
        _clear_hold(conn, watermark_key)
        return False, 0, False

    key = _hold_key(watermark_key)
    stamp = window_end.isoformat()
    with conn.cursor() as cur:
        cur.execute("SELECT s_value FROM app_settings WHERE s_key = %s", (key,))
        row = cur.fetchone()
    prev = {}
    if row and row.get("s_value"):
        try:
            prev = json.loads(row["s_value"]) if isinstance(row["s_value"], str) else row["s_value"]
        except (TypeError, ValueError):
            prev = {}
    attempts = (prev.get("attempts", 0) + 1) if prev.get("window_end") == stamp else 1

    if attempts >= MAX_HOLD_RUNS:
        _clear_hold(conn, watermark_key)
        return False, attempts, True

    with conn.cursor() as cur:
        cur.execute(
            "INSERT INTO app_settings (s_key, s_value) VALUES (%s, %s) "
            "ON DUPLICATE KEY UPDATE s_value = VALUES(s_value)",
            (key, json.dumps({"window_end": stamp, "attempts": attempts})),
        )
    conn.commit()
    return True, attempts, False


def _clear_hold(conn, watermark_key: str) -> None:
    with conn.cursor() as cur:
        cur.execute("DELETE FROM app_settings WHERE s_key = %s", (_hold_key(watermark_key),))
    conn.commit()


def cap_window(window_start: datetime, window_end: datetime,
               anchor: datetime | None = None) -> tuple:
    """Clamp a sync window to TMS_SYNC_MAX_WINDOW_HOURS. Returns (end, capped).

    Moves the END, never the start. Clamping the start would silently skip the
    backlog; clamping the end makes a backlogged feed advance one bounded step
    per run and walk forward until it catches up, because the watermark is set
    to whatever end we actually covered.

    `anchor` is the point progress is measured FROM -- the watermark. It must
    not default to `window_start`, because window_start is already
    `watermark - lookback`: capping from there means each run advances
    (cap - lookback) instead of cap, and at lookback >= cap the watermark stops
    moving or moves BACKWARDS while every run still reports "ok". Measured with
    a 24h cap: lookback 120min advances 22h, lookback 1440min advances 0h
    (frozen forever), lookback 1500min goes -1h per run. `lookback_minutes` is
    operator-editable and validated only as 0..100000, so this was reachable
    from the ETL screen.

    This is what makes re-enabling a long-idle schedule safe. Memory is already
    bounded by the batched fetch, but wall clock is not: with the zonal
    watermark at 2026-08-01, a run started on 2026-08-31 would have asked for
    30.6 days -- ~92,000 trips at one GPS request each -- and held the shared
    sync lock for the whole of it.
    """
    max_hours = int(getattr(settings, "TMS_SYNC_MAX_WINDOW_HOURS", 0) or 0)
    if max_hours <= 0:
        return window_end, False
    limit = (anchor or window_start) + timedelta(hours=max_hours)
    if window_end <= limit:
        return window_end, False
    return limit, True


# ============================================================== #
# Batch ingest + derive — shared by the zonal and local pipelines
# ============================================================== #

def _new_totals() -> dict:
    return {"trips_upserted": 0, "gps_inserted": 0, "gps_skipped": 0,
            "legacy_trips_synced": 0, "scope_conflicts": 0,
            "blocks_fetched": 0, "trips_with_gps": 0,
            "fence_metrics_derived": 0, "fence_by_status": {}, "errors": []}


def ingest_and_derive(conn, blocks: list[dict], totals: dict) -> None:
    """Ingest ONE batch and derive its fence metrics, accumulating into `totals`.

    The unit of work is a batch, not a window. Both pipelines call this once
    per batch and then let the batch go, which is what bounds peak memory —
    see iter_block_batches.

    Fence metrics are derived HERE, inline, and deliberately not on a separate
    cadence. tta_trip_gps is purged after GPS_RETENTION_DAYS, so a ping-derived
    metric has exactly one chance to be computed: now, while the pings that
    feed it are in front of us. Deferring it to a nightly job is precisely how
    stop-event extraction lost 4,258 trips permanently. It is also why the
    purge refuses to delete pings for a trip with no tta_trip_fence_metrics
    row — if this step fails, pings back up instead of disappearing.
    """
    if not blocks:
        return
    totals["blocks_fetched"] += len(blocks)
    totals["trips_with_gps"] += sum(1 for b in blocks if b.get("gps"))

    # Skip the inline waypoint-registry rebuild — it runs on its own cadence
    # (run_waypoint_refresh) so the per-run path stays fast.
    summary = ingest_blocks(conn, blocks, refresh_waypoint_registry=False)
    for key in ("trips_upserted", "gps_inserted", "gps_skipped",
                "legacy_trips_synced", "scope_conflicts"):
        totals[key] += summary.get(key, 0)
    totals["errors"].extend(summary.get("errors", []))
    totals.setdefault("failed_keys", {}).update(summary.get("failed_keys", {}))

    trip_nos = [n for n in (_block_trip_no(b) for b in blocks) if n is not None]
    if not trip_nos:
        return
    try:
        from backend.app.services.geofence import derive_fence_metrics
        res = derive_fence_metrics(conn, trip_nos)
        totals["fence_metrics_derived"] += res.get("processed", 0)
        for k, v in (res.get("by_status") or {}).items():
            totals["fence_by_status"][k] = totals["fence_by_status"].get(k, 0) + v
    except Exception as e:  # noqa: BLE001
        # Never fail a sync over derivation: the trips and pings are already
        # stored, and the purge guard holds those pings until a later run.
        logger.exception("Geofence derivation failed for a batch")
        totals["errors"].append(f"geofence derivation: {e}")

    # Same one-chance rule for stop events and the route trace: both are read
    # from pings and must exist before the purge (whose guard checks them too).
    try:
        from backend.app.services.tta_hotspots import extract_trips
        totals["stops_extracted"] = (totals.get("stops_extracted", 0)
                                     + extract_trips(conn, trip_nos)["stops_written"])
    except Exception as e:  # noqa: BLE001
        conn.rollback()
        logger.exception("Stop extraction failed for a batch")
        totals["errors"].append(f"stop extraction: {e}")
    try:
        from backend.app.services.trip_route import build_trip_routes
        totals["routes_built"] = (totals.get("routes_built", 0)
                                  + build_trip_routes(conn, trip_nos)["trips_built"])
    except Exception as e:  # noqa: BLE001
        conn.rollback()
        logger.exception("Route trace build failed for a batch")
        totals["errors"].append(f"route trace: {e}")
    # Per-trip GPS facts behind every GPS KPI (network, waypoints, driver
    # pattern/alerts, anchors). Same one-chance rule: the purge refuses a
    # trip's pings until its gps_trip_summary row exists.
    try:
        from backend.app.services.gps_trip_facts import derive_trip_facts
        totals["facts_derived"] = (totals.get("facts_derived", 0)
                                   + derive_trip_facts(conn, trip_nos)["trips"])
    except Exception as e:  # noqa: BLE001
        conn.rollback()
        logger.exception("GPS fact derivation failed for a batch")
        totals["errors"].append(f"gps facts: {e}")


# ============================================================== #
# Late-close recheck — shared by the zonal and local pipelines
# ============================================================== #

def leg_key(trip: dict):
    """(trip_no, trip_seq) of one feed record — the tta_trip_legs key.

    One record per delivery; a feed that sends no trip_seq is a single-leg
    trip, stored as seq 1 (same default as tta_ingestion's leg upsert).
    """
    # Same reading as the ingest (tta_ingestion._record_key / parse_int), so
    # a "2.0" sequence is not reported as a record without a trip number.
    from backend.app.services.tta_ingestion import _record_key
    return _record_key(trip)


def stored_legs(conn, keys) -> set:
    """Subset of `keys` ((trip_no, trip_seq) pairs) already in tta_trip_legs."""
    trip_nos = sorted({k[0] for k in keys if k})
    found: set = set()
    with conn.cursor() as cur:
        for i in range(0, len(trip_nos), 1000):
            chunk = trip_nos[i:i + 1000]
            cur.execute(
                "SELECT i_trip_no, i_trip_seq FROM tta_trip_legs WHERE i_trip_no IN ("
                + ",".join(["%s"] * len(chunk)) + ")", chunk)
            found.update((int(r["i_trip_no"]), int(r["i_trip_seq"])) for r in cur.fetchall())
    return found


# Fields eTrans keeps filling in AFTER a trip closes. Measured 2026-10-18: trip
# 30284265 drop 1 was stored at 20:33:56 with no release; eTrans recorded the
# gate-out at 20:36:15 with 01:26 detention. A recheck that only looks for
# unseen legs never picks that up, so stored legs are compared on these.
MUTABLE_LEG_COLS = ("dt_trip_ata", "dt_ata_out", "dt_trip_end", "s_delivery_status",
                    "i_delivery_delta_min", "i_transit_time_min", "i_detention_min",
                    "d_distance_travelled_km", "s_close_reason")


def changed_legs(conn, trips: list[dict]) -> set:
    """(trip_no, trip_seq) of feed records whose stored leg differs on any
    MUTABLE_LEG_COLS — compared through the ingestion's own mappers, so a
    difference is a real change in eTrans, not a formatting one."""
    from backend.app.services.tta_ingestion import map_metrics_row, map_trip_row
    keys = {leg_key(t): t for t in trips if leg_key(t)}
    trip_nos = sorted({k[0] for k in keys})
    stored = {}
    with conn.cursor() as cur:
        for i in range(0, len(trip_nos), 1000):
            chunk = trip_nos[i:i + 1000]
            cur.execute(f"SELECT i_trip_no, i_trip_seq, {', '.join(MUTABLE_LEG_COLS)} FROM tta_trip_legs "
                        "WHERE i_trip_no IN (" + ",".join(["%s"] * len(chunk)) + ")", chunk)
            stored.update({(int(r["i_trip_no"]), int(r["i_trip_seq"])): r for r in cur.fetchall()})

    def same(a, b):
        if a is None or b is None:
            return a is None and b is None
        try:
            return abs(float(a) - float(b)) < 1e-6
        except (TypeError, ValueError):
            return (a.replace(microsecond=0) == b.replace(microsecond=0)
                    if isinstance(a, datetime) and isinstance(b, datetime) else str(a) == str(b))

    out = set()
    for k, t in keys.items():
        row = stored.get(k)
        if row is None:
            continue
        fresh = {**map_trip_row(t), **map_metrics_row(t, k[0])}
        if any(not same(fresh.get(c), row.get(c)) for c in MUTABLE_LEG_COLS):
            out.add(k)
    return out


def recheck_start(conn, scope: str, wanted: datetime):
    """Where a recheck may begin: `wanted`, but never before the earliest
    departure already stored for the feed.

    The recheck fills holes inside the period the app already covers; it must
    not extend history backwards. After a reset that starts the feed at "the
    last day", an unclamped 96 h recheck would quietly backfill four days.
    Returns None when the feed has nothing stored yet (nothing to recheck).
    """
    with conn.cursor() as cur:
        cur.execute("SELECT MIN(dt_trip_start) AS first FROM tta_trips WHERE s_trip_scope = %s",
                    (scope,))
        row = cur.fetchone()
    first = row and row.get("first")
    if first is None:
        return None
    return max(wanted, first)


def gps_missing(conn, trip_nos) -> set:
    """Trips stored with no GPS pings at all (a GPS fetch that failed every
    retry, then the watermark gave up after MAX_HOLD_RUNS)."""
    ids = sorted({int(t) for t in trip_nos})
    out: set = set()
    with conn.cursor() as cur:
        for i in range(0, len(ids), 1000):
            chunk = ids[i:i + 1000]
            cur.execute("SELECT i_trip_no FROM tta_trips WHERE i_gps_ping_count = 0 AND i_trip_no IN ("
                        + ",".join(["%s"] * len(chunk)) + ")", chunk)
            out.update(int(r["i_trip_no"]) for r in cur.fetchall())
    return out


def recheck_late_closures(conn, windows, collect, build_batch, totals: dict,
                          has_gps_window=None) -> dict:
    """Ingest trips that closed after their departure left the sync window.

    Both eTrans feeds filter on departure time and return closed trips only,
    so a trip is invisible until it closes — typically after the window that
    covered its departure has been synced and the watermark has moved on.
    Without this, those trips are never fetched (see TMS_SYNC_RECHECK_DAYS).

    `windows` are (since, until) departure ranges; `collect(since, until)`
    returns feed records; `build_batch(trips)` returns (blocks, failed) the
    way the feed's own GPS builder does. Only legs NOT already stored are
    built, so GPS is fetched for new closures only and the cost of a recheck
    is one trip-list request per window.

    A trip whose GPS fetch fails is NOT ingested here: ingesting it would
    store it with an empty trail and mark it as known, so no later run would
    retry its GPS. Left out, the next run's recheck picks it up again. The
    watermark is never held for a recheck — the window is re-asked every run.

    GPS gaps are repaired the same way: a stored leg whose trip has no pings
    but whose record has a resolvable GPS window (`has_gps_window`) is
    re-fetched. Without this, a trip whose GPS failed every retry was stored
    with an empty trail and never fetched again. Trips with no possible window
    (most of the ~14% GPS-less LOCAL trips) are not retried.
    """
    found = new = failed_n = updated = 0
    size = max(1, settings.TMS_GPS_BATCH_SIZE)
    for wi, (since, until) in enumerate(windows):
        etl_control.checkpoint()
        etl_control.progress(phase=f"late-close re-check {wi + 1}/{len(windows)}")
        trips = collect(since, until)
        keys = [leg_key(t) for t in trips]
        known = stored_legs(conn, keys)
        # ...and legs eTrans has changed since we stored them (release time,
        # detention etc. arrive after closing). Their GPS is re-requested too;
        # duplicate pings are ignored, so that only costs the request.
        changed = changed_legs(conn, [t for t, k in zip(trips, keys) if k in known])
        if has_gps_window is not None:
            no_gps = gps_missing(conn, [k[0] for k in known])
            changed |= {k for t, k in zip(trips, keys)
                        if k in known and k[0] in no_gps and has_gps_window(t)}
        updated += len(changed)
        fresh = [t for t, k in zip(trips, keys) if k and (k not in known or k in changed)]
        found += len(trips)
        for i in range(0, len(fresh), size):
            blocks, failed = build_batch(fresh[i:i + size])
            bad = {str(f) for f in failed}
            failed_n += len(bad)
            ok = [b for b in blocks if str(_block_trip_no(b)) not in bad]
            new += len(ok)
            ingest_and_derive(conn, ok, totals)
            etl_control.checkpoint()
    if new or failed_n:
        logger.info("Late-close recheck: %d record(s) in feed, %d ingested (%d of them changed "
                    "since stored), %d GPS-failed (retried next run)", found, new, updated, failed_n)
    return {"recheck_records": found, "recheck_new": new, "recheck_updated": updated,
            "recheck_gps_failed": failed_n}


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
    s_trip_scope VARCHAR(10) NOT NULL DEFAULT 'ZONAL',  -- which feed this run pulled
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
        # Columns added to a table created before they existed. This table is
        # created by inline DDL rather than a migrations/ file, so additions
        # follow this tolerated-ALTER pattern to keep its definition in one
        # place. Without s_trip_scope the ETL screen cannot tell a local run
        # from a zonal one — both feeds write here.
        for ddl in (
            "ALTER TABLE tta_sync_runs ADD COLUMN gps_failed INT DEFAULT 0",
            "ALTER TABLE tta_sync_runs ADD COLUMN s_trip_scope VARCHAR(10) "
            "NOT NULL DEFAULT 'ZONAL'",
            # Reconciliation (2026-10-23): what eTrans returned for the run's
            # window vs what reached tta_trip_legs. NULL = not reconciled
            # (stopped or failed before the end, or a run from before this).
            "ALTER TABLE tta_sync_runs ADD COLUMN i_upstream_records INT NULL",
            "ALTER TABLE tta_sync_runs ADD COLUMN i_stored_records INT NULL",
            "ALTER TABLE tta_sync_runs ADD COLUMN i_missing_records INT NULL",
            "ALTER TABLE tta_sync_runs ADD COLUMN j_detail JSON NULL",
        ):
            try:
                cur.execute(ddl)
            except Exception:
                pass  # column already present
    conn.commit()


def _record_run(conn, row: dict, _retry: bool = False) -> int | None:
    """Persist one run to tta_sync_runs (best-effort; never breaks a sync).
    Returns the run id. `recon` (RunRecon.finish output) fills the
    reconciliation columns; the window is recorded for EVERY outcome, errors
    included, so any run can be replayed."""
    try:
        try:
            conn.rollback()     # a failed run may have left a transaction open
        except Exception:  # noqa: BLE001
            pass
        _bootstrap_runs(conn)
        recon = row.get("recon") or {}
        detail = {k: row[k] for k in ("recon", "errors", "force") if row.get(k)}
        with conn.cursor() as cur:
            cur.execute(
                """INSERT INTO tta_sync_runs
                   (trigger_type, status, window_start, window_end, blocks_fetched,
                    trips_upserted, gps_inserted, gps_skipped, gps_failed, legacy_trips_synced,
                    s_trip_scope, error, started_at, finished_at, elapsed_seconds,
                    i_upstream_records, i_stored_records, i_missing_records, j_detail)
                   VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
                (row.get("trigger"), row.get("status"),
                 row.get("window_start"), row.get("window_end"), row.get("blocks_fetched", 0),
                 row.get("trips_upserted", 0), row.get("gps_inserted", 0), row.get("gps_skipped", 0),
                 row.get("gps_failed", 0), row.get("legacy_trips_synced", 0),
                 row.get("trip_scope", "ZONAL"), (row.get("error") or None) and str(row["error"])[:4000],
                 row.get("started_at"), row.get("finished_at"), row.get("elapsed_seconds"),
                 recon.get("upstream_records"), recon.get("stored_records"),
                 recon.get("missing_records"),
                 json.dumps(detail, default=str) if detail else None),
            )
            run_id = cur.lastrowid
        conn.commit()
        return run_id
    except Exception as e:
        # The commonest failure is the one that killed the run: a lost DB
        # connection. Record it on a fresh one, or the run (and its window,
        # needed for replay) is missing from the history.
        if not _retry:
            try:
                fresh = get_connection()
                try:
                    return _record_run(fresh, row, _retry=True)
                finally:
                    fresh.close()
            except Exception:  # noqa: BLE001
                pass
        logger.warning("Could not record sync run: %s", e)
        return None


def get_recent_runs(conn, limit: int = 10, trip_scope: str | None = None) -> list[dict]:
    """Last N scheduled/manual runs, newest first.

    `trip_scope` ('ZONAL' | 'LOCAL') narrows to one feed. Both feeds write here,
    so an unfiltered list interleaves them — the column is what lets the ETL
    screen keep them apart.
    """
    _bootstrap_runs(conn)
    where, args = "", []
    if trip_scope:
        where = "WHERE s_trip_scope = %s"
        args.append(trip_scope.strip().upper())
    with conn.cursor() as cur:
        cur.execute(
            """SELECT id, trigger_type, status, window_start, window_end,
                      blocks_fetched, trips_upserted, gps_inserted, gps_skipped,
                      gps_failed, legacy_trips_synced, s_trip_scope, error,
                      started_at, finished_at, elapsed_seconds, created_at,
                      i_upstream_records, i_stored_records, i_missing_records, j_detail
               FROM tta_sync_runs {} ORDER BY id DESC LIMIT %s""".format(where),
            args + [int(limit)],
        )
        rows = cur.fetchall()
    for r in rows:
        for k in ("window_start", "window_end", "started_at", "finished_at", "created_at"):
            if r.get(k) is not None:
                r[k] = r[k].isoformat()
        if r.get("elapsed_seconds") is not None:
            r["elapsed_seconds"] = float(r["elapsed_seconds"])
        if isinstance(r.get("j_detail"), str):
            try:
                r["j_detail"] = json.loads(r["j_detail"])
            except ValueError:
                pass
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
    etl_control.begin("ZONAL", "sync", trigger)
    recon = RunRecon("ZONAL")
    totals = _new_totals()
    window_start = window_end = None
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
        window_end, window_capped = cap_window(window_start, window_end,
                                               anchor=watermark)
        if window_capped:
            backlog_h = round((datetime.now() - window_end).total_seconds() / 3600, 1)
            logger.warning(
                "Sync window capped at %dh: covering %s .. %s, %sh of backlog remains. "
                "The watermark advances to the covered end, so the next run continues "
                "from there until the feed catches up.",
                settings.TMS_SYNC_MAX_WINDOW_HOURS, window_start, window_end, backlog_h)

        log_event("run", status="started", detail=trigger,
                  window_start=window_start.isoformat(), window_end=window_end.isoformat(),
                  entities=entity_ids)

        # BOUNDED, BATCHED FETCH — never the whole window at once.
        #
        # This used to fetch the whole window at once, materialising every
        # trip's pings before ingesting. On 2026-08-26 a 25-day window built
        # 22,723,069 ping dicts and exhausted the machine, and the zonal sync
        # has been switched off ever since. iter_block_batches ingests each
        # batch and lets it go, so peak memory is bounded by
        # (TMS_GPS_BATCH_SIZE x pings-per-trip) REGARDLESS of how wide the
        # window is — measured at 173 MB for 252,332 pings on the local feed,
        # where the same shape would have been ~47 GB unbounded.
        #
        # Widening the window can no longer widen the memory; it only costs
        # time. That is the property that makes this safe to re-enable.
        etl_control.progress(phase="fetching trip list", window_start=window_start.isoformat(),
                             window_end=window_end.isoformat())
        gps_failures: list = []
        for blocks, failed in iter_block_batches(window_start, window_end, entity_ids, sink=recon):
            gps_failures.extend(failed)
            ingest_and_derive(conn, blocks, totals)
            etl_control.checkpoint()

        # The zonal feed filters on departure DATE, so recheck day by day.
        recheck = {}
        since = (recheck_start(conn, "ZONAL",
                               window_start - timedelta(days=settings.TMS_SYNC_RECHECK_DAYS))
                 if settings.TMS_SYNC_RECHECK_DAYS > 0 else None)
        if since is not None:
            first = since.date()
            days = [datetime.combine(first + timedelta(days=i), datetime.min.time())
                    for i in range((window_start.date() - first).days + 1)]
            recheck = recheck_late_closures(
                conn, [(d, d) for d in days],
                lambda s, u: _collect_trips(s, u, entity_ids), _build_batch, totals,
                has_gps_window=zonal_gps_window_ok)

        summary = totals
        fence = {"processed": totals["fence_metrics_derived"],
                 "by_status": totals["fence_by_status"]}

        # Every record eTrans returned for the window, against tta_trip_legs.
        # Whatever did not land is on etl_missing_records with its reason and
        # is retried by the daily check or one click; the watermark still moves
        # (one bad record must not freeze the feed).
        etl_control.progress(phase="reconciling")
        rec = recon.finish(conn, totals.get("failed_keys"))
        log_run_recon("ZONAL", window_start, window_end, rec)

        # Advance the watermark ONLY when the window is fully captured. If any
        # trip's GPS could not be fetched, HOLD the watermark so the whole
        # window (and that trip's GPS) is retried next run — no GPS is lost.
        # The trip rows themselves are already ingested (idempotent), so this
        # only re-pulls; dedup absorbs the overlap.
        hold, hold_attempts, gave_up = should_hold(conn, WATERMARK_KEY, window_end,
                                                   gps_failures)
        if hold:
            logger.warning("Holding watermark (attempt %d/%d): %d trip(s) had GPS "
                           "fetch failures, retrying this window next run: %s",
                           hold_attempts, MAX_HOLD_RUNS, len(gps_failures),
                           gps_failures[:20])
        else:
            if gave_up:
                logger.error("GIVING UP on %d trip(s) whose GPS failed %d runs in a row; "
                             "advancing the watermark so the feed does not stall. "
                             "Re-backfill %s..%s to fill the gap. Trips: %s",
                             len(gps_failures), hold_attempts,
                             window_start, window_end, gps_failures[:50])
                summary.setdefault("errors", []).append(
                    f"{len(gps_failures)} trip(s) GPS permanently deferred after "
                    f"{hold_attempts} attempts; re-backfill {window_start:%Y-%m-%d} "
                    f"..{window_end:%Y-%m-%d}")
            set_watermark(conn, window_end)

        # Per-run breakdown for the ETL log.
        # Counted as the batches went by — there is no whole-window block list
        # to measure any more, which is the entire point.
        trips_fetched = totals["blocks_fetched"]             # returned by trip API
        trips_passed = summary.get("trips_upserted", 0)      # stored into tta_trips
        trips_failed = max(0, trips_fetched - trips_passed)  # couldn't be ingested
        trips_with_gps = totals["trips_with_gps"]            # got >=1 ping
        gps_deferred = len(gps_failures)                     # GPS fetch failed → retry

        status = "partial" if (gps_failures or rec["missing_records"] or rec.get("error")) else "ok"
        result = {
            "status": status,
            "trigger": trigger,
            "window_start": window_start.isoformat(),
            "window_end": window_end.isoformat(),
            "reconciliation": rec,
            "blocks_fetched": trips_fetched,
            "trips_fetched": trips_fetched,
            "trips_passed": trips_passed,
            "trips_failed": trips_failed,
            "trips_with_gps": trips_with_gps,
            "trips_upserted": trips_passed,
            "gps_inserted": summary.get("gps_inserted", 0),
            "gps_skipped": summary.get("gps_skipped", 0),
            "gps_failed": gps_deferred,
            "watermark_advanced": not hold,
            "gps_hold_attempt": hold_attempts,
            "gps_permanently_deferred": gave_up,
            "window_capped": window_capped,
            **recheck,
            "backlog_hours": (round((datetime.now() - window_end).total_seconds() / 3600, 1)
                              if window_capped else 0),
            "legacy_trips_synced": summary.get("legacy_trips_synced", 0),
            "fence_metrics_derived": fence.get("processed", 0),
            "fence_metrics_by_status": fence.get("by_status", {}),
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
            "blocks_fetched": totals["blocks_fetched"],
            "trips_upserted": summary.get("trips_upserted", 0),
            "gps_inserted": summary.get("gps_inserted", 0),
            "gps_skipped": summary.get("gps_skipped", 0),
            "gps_failed": len(gps_failures),
            "legacy_trips_synced": summary.get("legacy_trips_synced", 0),
            "error": "; ".join(filter(None, [
                f"{rec['missing_records']} record(s) not stored" if rec["missing_records"] else None,
                f"{len(gps_failures)} trip(s) GPS deferred for retry" if gps_failures else None])) or None,
            "started_at": started, "finished_at": datetime.now(),
            "elapsed_seconds": result["elapsed_seconds"],
            "recon": rec, "errors": summary.get("errors", [])[:20],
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

    except StopRequested as s:
        out = _end_early(conn, "ZONAL", trigger, started, window_start, window_end, totals,
                         "stopped", s.reason, s.force)
    except Exception as e:
        logger.exception("TMS sync failed (%s)", trigger)
        out = _end_early(conn, "ZONAL", trigger, started, window_start, window_end, totals,
                         "error", str(e), False)
    finally:
        _set_running(False)
        etl_control.end()
        if own_conn and conn is not None:
            conn.close()
        _sync_lock.release()
    with _state_lock:
        _last_run.clear()
        _last_run.update(out)
    return out


def _end_early(conn, scope, trigger, started, window_start, window_end, totals,
               status, message, force) -> dict:
    """A run that was stopped or failed: record it WITH its window and what it
    stored so far, so it can be replayed in one click. The watermark is not
    advanced, so the next scheduled run redoes the window anyway."""
    elapsed = round((datetime.now() - started).total_seconds(), 1)
    log_event("run", status=status, detail=f"{scope.lower()}:{trigger}", error=message,
              elapsed_ms=round(elapsed * 1000))
    out = {"status": status, "scope": scope, "trigger": trigger, "error": message,
           "window_start": window_start.isoformat() if window_start else None,
           "window_end": window_end.isoformat() if window_end else None,
           "trips_upserted": totals.get("trips_upserted", 0),
           "started_at": started.isoformat(), "finished_at": datetime.now().isoformat(),
           "elapsed_seconds": elapsed}
    if conn is not None:
        out["run_id"] = _record_run(conn, {
            "trigger": trigger, "status": status, "trip_scope": scope, "error": message,
            "window_start": window_start, "window_end": window_end,
            "blocks_fetched": totals.get("blocks_fetched", 0),
            "trips_upserted": totals.get("trips_upserted", 0),
            "gps_inserted": totals.get("gps_inserted", 0),
            "gps_skipped": totals.get("gps_skipped", 0),
            "legacy_trips_synced": totals.get("legacy_trips_synced", 0),
            "errors": totals.get("errors", [])[:20], "force": force,
            "started_at": started, "finished_at": datetime.now(), "elapsed_seconds": elapsed})
    return out


def run_waypoint_refresh(conn=None, force: bool = False) -> dict:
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
        # 1. Catch-up first: per-trip work a load batch missed (a failed
        #    derivation, or pings loaded before the step existed). Needs the
        #    trip's raw pings, which are kept GPS_RETENTION_DAYS.
        from backend.app.services.tta_hotspots import run_stop_extraction
        from backend.app.services.trip_route import build_trip_routes, pending_route_trips
        from backend.app.services.route_suspicion import refresh_place_grid
        from backend.app.services.gps_trip_facts import derive_trip_facts, pending_fact_trips
        catchup = {"facts": derive_trip_facts(conn, pending_fact_trips(conn)),
                   "stops": run_stop_extraction(conn),
                   "routes": build_trip_routes(conn, pending_route_trips(conn))}
        # 2. Registry + network rollups, built from the per-trip facts (never
        #    raw pings), so they keep full history after pings are purged.
        from backend.app.services.tta_waypoints import refresh_waypoints
        from backend.app.services.tta_network import refresh_network_aggregates
        res = refresh_waypoints(conn, force=force)
        net = refresh_network_aggregates(conn)
        # all-traffic grid behind the suspicious-stop rule; full rebuild
        # from durable tables, so safe on this cadence
        catchup["place_grid"] = refresh_place_grid(conn)
        # Hotspot clusters (anchors -> masking -> clustering -> scoring), built
        # from gps_stop_events. Nothing scheduled this: it only ran from
        # scripts/build_hotspots.py, so after the 2026-10-18 reset the Hotspots
        # page stayed empty with 3,523 stop events waiting. Full rebuild from
        # durable tables, so safe on this cadence; never fails the refresh.
        try:
            from backend.app.services.tta_hotspot_clusters import refresh_clusters
            catchup["hotspot_clusters"] = refresh_clusters(conn)
        except Exception as e:  # noqa: BLE001
            conn.rollback()
            logger.exception("Hotspot cluster rebuild failed")
            catchup["hotspot_clusters"] = {"status": "error", "error": str(e)}
        elapsed = round((datetime.now() - started).total_seconds(), 1)
        logger.info("Waypoint + network refresh in %.1fs: registry=%s net=%s catchup=%s",
                    elapsed, res, net, catchup)
        return {"status": "ok", "elapsed_seconds": elapsed, "result": res,
                "network_aggregates": net, "catchup": catchup}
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
    # _last_run lives in process memory and resets on every restart; fall back
    # to the newest persisted ZONAL run so the panel doesn't claim "never".
    if last_run.get("status") == "never":
        try:
            with conn.cursor() as cur:
                cur.execute(
                    """SELECT trigger_type, status, error, blocks_fetched, trips_upserted,
                              gps_inserted, gps_skipped, gps_failed, started_at,
                              finished_at, elapsed_seconds
                       FROM tta_sync_runs WHERE s_trip_scope = 'ZONAL'
                       ORDER BY id DESC LIMIT 1""")
                r = cur.fetchone()
            if r:
                last_run = {
                    "status": r["status"], "trigger": r["trigger_type"], "error": r["error"],
                    "blocks_fetched": r["blocks_fetched"], "trips_upserted": r["trips_upserted"],
                    "gps_inserted": r["gps_inserted"], "gps_skipped": r["gps_skipped"],
                    "gps_failed": r["gps_failed"],
                    "started_at": r["started_at"].isoformat() if r["started_at"] else None,
                    "finished_at": r["finished_at"].isoformat() if r["finished_at"] else None,
                    "elapsed_seconds": (float(r["elapsed_seconds"])
                                        if r["elapsed_seconds"] is not None else None),
                }
        except Exception as e:
            logger.warning("Could not read last sync run: %s", e)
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
    etl_control.begin("ZONAL", "backfill", "backfill", window_start=from_date.isoformat(),
                      window_end=to_date.isoformat())
    rec_total = None       # chunk-by-chunk reconciliation, summed
    failed_chunks = 0
    totals = {"trips": 0, "gps_ins": 0, "gps_skip": 0, "gps_fail": 0}
    try:
        if own_conn:
            # A day of ingest + derivation can outlast the 300 s request default.
            conn = get_connection(read_timeout=3600, write_timeout=3600)

        from backend.app.services.tta_sync_config import get_sync_config, effective_entity_ids
        entity_ids = effective_entity_ids(get_sync_config(conn))

        chunks_done = 0
        cursor = from_date
        while cursor <= to_date:
            etl_control.checkpoint()
            chunk_end = min(cursor + step - timedelta(days=1), to_date)
            logger.info("Backfill chunk %d/%d: %s .. %s",
                        chunks_done + 1, total_chunks,
                        cursor.date(), chunk_end.date())
            etl_control.progress(phase=f"backfill chunk {chunks_done + 1}/{total_chunks} "
                                       f"({cursor.date()})")
            try:
                # Bounded per chunk AND within it: a chunk is a date range, but
                # a single day of a busy entity is still enough pings to matter,
                # so the batches inside it are ingested and released one at a
                # time rather than accumulated.
                chunk_totals = _new_totals()
                gps_failures: list = []
                chunk_recon = RunRecon("ZONAL")
                for blocks, failed in iter_block_batches(cursor, chunk_end, entity_ids, sink=chunk_recon):
                    gps_failures.extend(failed)
                    ingest_and_derive(conn, blocks, chunk_totals)
                    etl_control.checkpoint()
                # Reconciled per chunk: a later chunk failing must not leave
                # this chunk's unstored records off the list (old history is
                # out of the daily check's reach).
                rec_total = merge_recon(rec_total, chunk_recon.finish(conn, chunk_totals.get("failed_keys")))
                totals["trips"] += chunk_totals["trips_upserted"]
                totals["gps_ins"] += chunk_totals["gps_inserted"]
                totals["gps_skip"] += chunk_totals["gps_skipped"]
                totals["gps_fail"] += len(gps_failures)
                if gps_failures:
                    # No data lost: re-run this range (idempotent) to fill the
                    # deferred GPS; flag it so the operator knows.
                    _set_backfill(errors=_backfill_state["errors"] + [
                        f"{cursor.date()}..{chunk_end.date()}: {len(gps_failures)} "
                        f"trip(s) GPS deferred — re-run this range to fill"])
            except StopRequested:
                raise
            except Exception as e:
                logger.exception("Backfill chunk failed (%s..%s)", cursor.date(), chunk_end.date())
                failed_chunks += 1
                try:
                    conn.rollback()
                except Exception:  # noqa: BLE001 — connection gone: open a new one
                    conn = get_connection(read_timeout=3600, write_timeout=3600)
                _set_backfill(errors=_backfill_state["errors"] + [
                    f"{cursor.date()}..{chunk_end.date()}: {e}"])
            chunks_done += 1
            _set_backfill(chunks_done=chunks_done, trips_upserted=totals["trips"],
                          gps_inserted=totals["gps_ins"], gps_skipped=totals["gps_skip"],
                          gps_failed=totals["gps_fail"],
                          percent=round(chunks_done / total_chunks * 100, 1))
            cursor += step

        # Reconciled only when every chunk ran: after a failed chunk its
        # records were never asked for, so they would wrongly read as missing.
        rec = rec_total
        if rec:
            log_run_recon("ZONAL", from_date.date(), to_date.date(), rec)
        status = ("partial" if (totals["gps_fail"] or failed_chunks or _backfill_state["errors"]
                                or (rec and (rec["missing_records"] or rec.get("error")))) else "ok")
        result = {
            "status": status,
            "from_date": from_date.isoformat(), "to_date": to_date.isoformat(),
            "chunk_days": chunk_days, "chunks": total_chunks, "failed_chunks": failed_chunks,
            "trips_upserted": totals["trips"], "gps_inserted": totals["gps_ins"],
            "gps_skipped": totals["gps_skip"], "gps_failed": totals["gps_fail"],
            "reconciliation": rec,
            "finished_at": datetime.now().isoformat(),
            "elapsed_seconds": round((datetime.now() - started).total_seconds(), 1),
        }
        # The status is final BEFORE it is published: the panel used to show
        # "ok" while the run row said "partial".
        _set_backfill(**result, percent=100.0)
        # Visible in the run history like every other run (it wasn't before).
        result["run_id"] = _record_run(conn, {
            "trigger": "backfill", "status": status, "trip_scope": "ZONAL",
            "window_start": from_date, "window_end": to_date,
            "blocks_fetched": total_chunks, "trips_upserted": totals["trips"],
            "gps_inserted": totals["gps_ins"], "gps_skipped": totals["gps_skip"],
            "gps_failed": totals["gps_fail"],
            "error": "; ".join(_backfill_state["errors"][:5]) or None,
            "recon": rec,
            "started_at": started, "finished_at": datetime.now(),
            "elapsed_seconds": result["elapsed_seconds"]})
        logger.info("Backfill done: %d chunks (%d failed), %d trips, %d gps (+%d dup skipped) in %.0fs",
                    total_chunks, failed_chunks, totals["trips"], totals["gps_ins"],
                    totals["gps_skip"], result["elapsed_seconds"])
        return result
    except StopRequested as s:
        _set_backfill(status="stopped", finished_at=datetime.now().isoformat())
        out = _end_early(conn, "ZONAL", "backfill", started, from_date, to_date,
                         {"trips_upserted": totals["trips"], "gps_inserted": totals["gps_ins"],
                          "gps_skipped": totals["gps_skip"]},
                         "stopped", s.reason, s.force)
        return out
    except Exception as e:
        logger.exception("Backfill failed")
        _set_backfill(status="error", error=str(e), finished_at=datetime.now().isoformat())
        return _end_early(conn, "ZONAL", "backfill", started, from_date, to_date,
                          {"trips_upserted": totals["trips"]}, "error", str(e), False)
    finally:
        etl_control.end()
        if own_conn and conn is not None:
            conn.close()
        _sync_lock.release()
