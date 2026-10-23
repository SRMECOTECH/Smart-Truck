"""Local trip sync — the second eTrans feed.

Mirrors tta_api_sync's shape (fetch trips, fetch each trip's GPS, ingest in
bounded batches, advance a watermark) but against
/vehicle/track/tripDetailsTtaLocalReport, which differs in three ways:

  * one flat report for the whole account, not one POST per entity;
  * a fromDate/toDate window carrying a time, not a bare date;
  * ~529 closed trips a day, roughly two orders of magnitude more than the
    zonal feed.

WHY THE BOUNDED PATH IS NOT OPTIONAL HERE
-----------------------------------------
Fetching a window whole accumulates every trip's pings before ingesting any of
them. On 2026-08-26 a 25-day zonal window built 22,723,069 ping dicts and
exhausted the box. Local runs ~529 closed trips a day with p90 23-hour GPS
windows, so it would reach that shape far faster. Every path here ingests each
batch and lets it go, so peak memory is bounded by (batch x pings-per-trip)
regardless of how wide the window is — measured at 173 MB for 252,332 pings
over a full day.

WHAT IS SHARED WITH THE ZONAL SYNC AND WHAT IS NOT
--------------------------------------------------
Shared: the HTTP layer, the GPS fetcher and its retry/backoff, `ingest_blocks`,
the fence derivation, and `_sync_lock` — so local and zonal serialise instead of
competing for the same bounded GPS worker pool.

Separate: the watermark (`tta_api_sync_local`), the run rows
(`tta_sync_runs.s_trip_scope = 'LOCAL'`) and this module's own running/last-run
state. A local failure must never hold the zonal window, and the ETL screen has
to be able to tell the two feeds apart.
"""
import logging
import threading
from datetime import datetime, timedelta

from config.database import get_connection
from config.settings import settings
from backend.app.services.tta_ingestion import clean, parse_dt, parse_duration_min
from backend.app.services.tta_local_adapter import normalize_local_trip
from backend.app.services.tta_api_sync import (LOCAL_WATERMARK_KEY, _end_early,
                                               _fetch_gps_resilient,
                                               _new_totals, _record_run, _request_retrying,
                                               _sync_lock, _url, cap_window,
                                               get_watermark, ingest_and_derive,
                                               recheck_late_closures, recheck_start,
                                               set_watermark, should_hold,
                                               MAX_HOLD_RUNS)
from backend.app.services.etl_log import log_event
from backend.app.services import etl_control
from backend.app.services.etl_control import StopRequested
from backend.app.services.etl_reconcile import RunRecon, log_run_recon, merge_recon

logger = logging.getLogger(__name__)

# Phase one ingests closed trips only. Open trips would break the invariant
# that every row in tta_trips is a finished journey — see the design spec §11.
CLOSED = "C"
OPEN = "O"

LOCAL_SCOPE = "LOCAL"

# A local trip is a plant-to-plant hop; the observed p90 GPS window is 23 h.
# Anything past this is a corrupt duration string, not a journey.
MAX_TRANSIT_MIN = 30 * 24 * 60      # 30 days

# This module's own state. Deliberately NOT tta_api_sync's `_running` /
# `_last_run`: those drive the zonal panel on the ETL screen, and a local run
# reporting itself there would misattribute both the progress and the result.
_local_state_lock = threading.Lock()
_local_last_run: dict = {"status": "never"}
_local_running = False


def _set_local_running(flag: bool) -> None:
    global _local_running
    with _local_state_lock:
        _local_running = flag


def is_local_running() -> bool:
    with _local_state_lock:
        return _local_running


def get_local_last_run() -> dict:
    with _local_state_lock:
        return dict(_local_last_run)


# ============================================================== #
# Fetch
# ============================================================== #

def fetch_local_trips(from_dt: datetime, to_dt: datetime,
                      status: str = CLOSED) -> list[dict]:
    """POST the local trip report for one window -> list of trip records."""
    fmt = settings.TMS_LOCAL_TRIP_DATE_FORMAT
    payload = {
        "fromDate": from_dt.strftime(fmt),
        "toDate": to_dt.strftime(fmt),
        "tripStatus": status,
    }
    data = _request_retrying("POST", _url(settings.TMS_LOCAL_TRIP_ENDPOINT),
                             kind="trips_local", json=payload)
    return data if isinstance(data, list) else []


def local_gps_window(trip: dict):
    """(start, end) bounding a local trip's GPS trail, or (None, None).

    Takes an ALREADY-NORMALISED trip, so the keys are canonical.

        start = booking_date          (the vehicle entering the plant)
        end   = ata                   (from ata_time — the real arrival)
                or dept_date + transit_time
                or None

    `delivery_date` is deliberately not a candidate. It is date-only on
    318/529 rows, so using it would truncate a trail at midnight of the
    delivery day — hours before the truck actually arrived, and after the
    interesting part of the journey.

    The middle branch matters: 255 of 529 trips arrive with no `ata_time`, and
    departure-plus-declared-transit recovers a usable window for 209 of them.
    The last branch is existing behaviour, not new — a trip with no resolvable
    window is still ingested, with an empty trail.
    """
    start = parse_dt(trip.get("booking_date")) or parse_dt(trip.get("dept_date"))
    end = parse_dt(trip.get("ata"))
    if end is None:
        dept = parse_dt(trip.get("dept_date"))
        transit_min = parse_duration_min(trip.get("transit_time"))
        # `transit_min is not None`, not a truthiness test: a 0-minute transit
        # is a measurement, and the backwards-window guard below is what should
        # reject it -- not an accident of falsiness.
        if dept and transit_min is not None:
            # The feed's duration is unbounded text. "9999999 Days" raised
            # OverflowError out of this call, which sits OUTSIDE
            # _build_local_block_safe's try, aborting the whole run and holding
            # the watermark -- so every later run refetched the same window and
            # died identically, forever. Clamp instead: a trip claiming more
            # than MAX_TRANSIT_MIN of transit has a broken duration, not a long
            # journey, and gets no window rather than a trail ending in 4764.
            if transit_min > MAX_TRANSIT_MIN:
                logger.warning("Trip %s declares %s min of transit -- ignoring as junk",
                               trip.get("trip_no"), transit_min)
            else:
                end = dept + timedelta(minutes=transit_min)
    if start and end and end <= start:
        # A window that runs backwards fetches nothing useful and would be
        # reported as a successful empty trail. Treat it as unresolvable.
        return start, None
    return start, end


def _build_local_block_safe(trip: dict) -> tuple[dict, object]:
    """Assemble one {vehicle, trip, gps} block for a local trip.

    Same contract as tta_api_sync._build_block_safe: on a GPS fetch that fails
    every retry the trip is still returned (so the trip row lands) but flagged,
    and the caller holds the watermark so the window is retried. GPS is never
    silently dropped. The only difference is which stamps bound the window.
    """
    vehicle = clean(trip.get("vehicle_no"))
    trip_no = trip.get("trip_no") or trip.get("i_trip_no")
    frm, to = local_gps_window(trip)
    if not (vehicle and frm and to):
        # No resolvable GPS window — nothing to fetch, not a failure.
        return {"vehicle": vehicle, "trip": trip, "gps": []}, None
    try:
        gps = _fetch_gps_resilient(vehicle, frm, to)
        return {"vehicle": vehicle, "trip": trip, "gps": gps}, None
    except StopRequested:
        raise
    except Exception as e:  # noqa: BLE001
        logger.error("Local GPS fetch permanently failed for trip %s (%s) after %d tries: %s",
                     trip_no, vehicle, settings.TMS_GPS_RETRIES, e)
        return {"vehicle": vehicle, "trip": trip, "gps": []}, trip_no


def _collect_local_trips(since: datetime, until: datetime,
                         status: str = CLOSED, sink: RunRecon | None = None) -> list[dict]:
    """Trip headers only (one cheap POST) — no GPS yet, already normalised.

    Normalisation happens HERE rather than at ingest because the GPS window is
    resolved from canonical keys: the feed sends `dt_booking` / `ata_time`, and
    `local_gps_window` reads `booking_date` / `ata`. Doing it later would leave
    every trip windowless and every trail empty.
    """
    raw = fetch_local_trips(since, until, status)
    trips, unkeyed = [], []
    for rec in raw:
        if rec.get("trip_no") is None and rec.get("i_trip_no") is None:
            unkeyed.append(rec)
            continue
        # One unreadable record used to abort the whole fetch (and so the
        # whole window); now it is listed as missing with the error.
        try:
            trips.append(normalize_local_trip(rec, status=status,
                                              cnr_id=settings.TMS_LOCAL_CNR_ID))
        except Exception as e:  # noqa: BLE001
            logger.exception("Local record %s could not be read", rec.get("trip_no"))
            if sink is not None:
                sink.bad_record(rec, "could not read record", f"{type(e).__name__}: {e}"[:500])
    if sink is not None:
        sink.seen(trips)
        sink.raw += len(unkeyed)
        sink.unkeyed.extend(unkeyed)
    logger.info("Local feed: %d trip(s) [%s .. %s] status=%s",
                len(trips), since, until, status)
    return trips


def _build_local_batch(trips: list[dict]) -> tuple[list[dict], list]:
    """Pull GPS for one bounded slice of local trips."""
    from concurrent.futures import ThreadPoolExecutor

    blocks: list[dict] = []
    failed: list = []
    workers = max(1, settings.TMS_GPS_WORKERS)
    if workers == 1 or len(trips) <= 1:
        results = (_build_local_block_safe(t) for t in trips)
    else:
        # get_token() is thread-safe and refreshes transparently, so a long
        # parallel pull spanning the ~10-min token life stays authenticated.
        with ThreadPoolExecutor(max_workers=workers) as ex:
            results = list(ex.map(_build_local_block_safe, trips))

    for block, fail in results:
        blocks.append(block)
        if fail is not None:
            failed.append(fail)
    return blocks, failed


def iter_local_block_batches(since: datetime, until: datetime,
                             status: str = CLOSED, batch_size: int | None = None,
                             sink: RunRecon | None = None):
    """Yield (blocks, failed) in bounded batches. The ONLY fetch path here.

    There is deliberately no "whole window" variant: at 529 trips/day with p90
    23-hour GPS windows, materialising a window at once is the shape that
    exhausted the box on 2026-08-26.
    """
    size = batch_size or max(1, settings.TMS_GPS_BATCH_SIZE)
    trips = _collect_local_trips(since, until, status, sink=sink)
    n_blocks = n_gps = n_failed = 0

    for i in range(0, len(trips), size):
        etl_control.progress(phase="GPS + store", records_done=i, records_total=len(trips))
        blocks, failed = _build_local_batch(trips[i:i + size])
        n_blocks += len(blocks)
        n_gps += sum(len(b["gps"]) for b in blocks)
        n_failed += len(failed)
        yield blocks, failed

    logger.info("Local fetch: %d trip block(s), %d GPS ping(s), %d GPS failure(s) "
                "[%d workers, batch=%d]",
                n_blocks, n_gps, n_failed, max(1, settings.TMS_GPS_WORKERS), size)


# ============================================================== #
# Orchestrator
# ============================================================== #

def run_local_sync(conn=None, trigger: str = "scheduled",
                   status: str = CLOSED) -> dict:
    """Run one local sync cycle. Skips if any sync (local or zonal) is in flight.

    Shares `_sync_lock` with the zonal sync on purpose: both draw on the same
    bounded GPS worker pool and the same upstream, so they serialise rather
    than compete.

    The watermark advances ONLY when the window was fully captured. If any
    trip's GPS could not be fetched the watermark is held, so the whole window
    — and that trip's pings — is retried next run. The trip rows are already
    ingested and the upsert is idempotent, so holding only re-pulls.
    """
    if not settings.TMS_LOCAL_SYNC_READY:
        return {"status": "not_configured",
                "reason": "TMS auth/base URL not set — see TMS_* in .env"}

    if not _sync_lock.acquire(blocking=False):
        logger.info("A sync is already running — skipping local run")
        return {"status": "already_running", "trigger": trigger}

    own_conn = conn is None
    started = datetime.now()
    _set_local_running(True)
    etl_control.begin("LOCAL", "sync", trigger)
    recon = RunRecon(LOCAL_SCOPE)
    totals = _new_totals()
    window_start = window_end = None
    try:
        if own_conn:
            conn = get_connection(read_timeout=3600, write_timeout=3600)

        from backend.app.services.tta_sync_config import get_local_config
        window_end = datetime.now()
        lookback = timedelta(minutes=get_local_config(conn)["lookback_minutes"])
        watermark = get_watermark(conn, key=LOCAL_WATERMARK_KEY)
        # Always re-fetch a lookback overlap so nothing slips between runs; the
        # DB dedup absorbs the re-fetched rows.
        window_start = (watermark or window_end) - lookback
        # Same ceiling as the zonal feed. Local is the one that needs it most:
        # ~529 trips/day at one GPS request each, so an idle week is ~3,700
        # trips in a single tick.
        window_end, window_capped = cap_window(window_start, window_end,
                                               anchor=watermark)
        if window_capped:
            logger.warning("LOCAL sync window capped at %dh: covering %s .. %s. "
                           "The next run continues from there.",
                           settings.TMS_SYNC_MAX_WINDOW_HOURS, window_start, window_end)

        log_event("run", status="started", detail=f"local:{trigger}",
                  window_start=window_start.isoformat(),
                  window_end=window_end.isoformat())

        etl_control.progress(phase="fetching trip list", window_start=window_start.isoformat(),
                             window_end=window_end.isoformat())
        gps_failures: list = []

        for blocks, failed in iter_local_block_batches(window_start, window_end, status, sink=recon):
            gps_failures.extend(failed)
            ingest_and_derive(conn, blocks, totals)
            etl_control.checkpoint()

        # Trips that departed before this window and have closed since. 24 h
        # chunks keep each request the size the backfill already uses.
        recheck = {}
        since = (recheck_start(conn, LOCAL_SCOPE,
                               window_start - timedelta(hours=settings.TMS_LOCAL_RECHECK_HOURS))
                 if settings.TMS_LOCAL_RECHECK_HOURS > 0 else None)
        if since is not None:
            windows = []
            while since < window_start:
                windows.append((since, min(since + timedelta(hours=24), window_start)))
                since += timedelta(hours=24)
            recheck = recheck_late_closures(
                conn, windows, lambda s, u: _collect_local_trips(s, u, status),
                _build_local_batch, totals,
                has_gps_window=lambda t: bool(clean(t.get("vehicle_no"))) and all(local_gps_window(t)))
        blocks_fetched = totals["blocks_fetched"]

        # Every record eTrans returned for the window, against tta_trip_legs.
        etl_control.progress(phase="reconciling")
        rec = recon.finish(conn, totals.get("failed_keys"))
        log_run_recon(LOCAL_SCOPE, window_start, window_end, rec)

        # Bounded hold, not an unconditional one. At ~529 trips a day a
        # permanently-unfetchable GPS trail is close to inevitable, and with
        # the window capped a held watermark is PINNED rather than growing --
        # so an unconditional hold would refetch the same window forever while
        # reporting "partial" each time.
        hold, hold_attempts, gave_up = should_hold(conn, LOCAL_WATERMARK_KEY,
                                                   window_end, gps_failures)
        if hold:
            logger.warning("Holding LOCAL watermark (attempt %d/%d): %d trip(s) had "
                           "GPS fetch failures, retrying this window next run: %s",
                           hold_attempts, MAX_HOLD_RUNS, len(gps_failures),
                           gps_failures[:20])
        else:
            if gave_up:
                logger.error("GIVING UP on %d LOCAL trip(s) whose GPS failed %d runs in "
                             "a row; advancing the watermark so the feed does not stall. "
                             "Re-backfill %s..%s to fill the gap. Trips: %s",
                             len(gps_failures), hold_attempts,
                             window_start, window_end, gps_failures[:50])
                totals["errors"].append(
                    f"{len(gps_failures)} trip(s) GPS permanently deferred after "
                    f"{hold_attempts} attempts; re-backfill "
                    f"{window_start:%Y-%m-%d}..{window_end:%Y-%m-%d}")
            set_watermark(conn, window_end, key=LOCAL_WATERMARK_KEY)

        # A scope conflict is a trip that was SKIPPED — its row and its GPS were
        # dropped. Reporting "ok" would bury that behind a log line.
        run_status = ("partial" if (gps_failures or totals["scope_conflicts"] or rec["missing_records"]
                                   or rec.get("error"))
                      else "ok")
        elapsed = round((datetime.now() - started).total_seconds(), 1)
        result = {
            "status": run_status,
            "scope": LOCAL_SCOPE,
            "reconciliation": rec,
            "trigger": trigger,
            "window_start": window_start.isoformat(),
            "window_end": window_end.isoformat(),
            "blocks_fetched": blocks_fetched,
            "trips_fetched": blocks_fetched,
            "trips_upserted": totals["trips_upserted"],
            "gps_inserted": totals["gps_inserted"],
            "gps_skipped": totals["gps_skipped"],
            "gps_failed": len(gps_failures),
            "scope_conflicts": totals["scope_conflicts"],
            "fence_metrics_derived": totals["fence_metrics_derived"],
            "watermark_advanced": not hold,
            "gps_hold_attempt": hold_attempts,
            "gps_permanently_deferred": gave_up,
            "window_capped": window_capped,
            **recheck,
            "legacy_trips_synced": totals["legacy_trips_synced"],
            "errors": totals["errors"][:20],
            "started_at": started.isoformat(),
            "finished_at": datetime.now().isoformat(),
            "elapsed_seconds": elapsed,
        }
        logger.info("LOCAL sync %s (%s): %d block(s), %d trip(s) upserted, %d ping(s), "
                    "%d dup, %d GPS deferred, %d scope conflict(s) in %.1fs",
                    run_status, trigger, blocks_fetched, totals["trips_upserted"],
                    totals["gps_inserted"], totals["gps_skipped"], len(gps_failures),
                    totals["scope_conflicts"], elapsed)

        _record_run(conn, {
            "trigger": trigger, "status": run_status, "trip_scope": LOCAL_SCOPE,
            "window_start": window_start, "window_end": window_end,
            "blocks_fetched": blocks_fetched,
            "trips_upserted": totals["trips_upserted"],
            "gps_inserted": totals["gps_inserted"],
            "gps_skipped": totals["gps_skipped"],
            "gps_failed": len(gps_failures),
            "legacy_trips_synced": totals["legacy_trips_synced"],
            "error": "; ".join(filter(None, [
                f"{rec['missing_records']} record(s) not stored" if rec["missing_records"] else None,
                f"{len(gps_failures)} trip(s) GPS deferred for retry" if gps_failures else None])) or None,
            "started_at": started, "finished_at": datetime.now(),
            "elapsed_seconds": elapsed,
            "recon": rec, "errors": totals["errors"][:20],
        })
        log_event("run", status=run_status, detail=f"local:{trigger}",
                  elapsed_ms=round(elapsed * 1000),
                  trips_fetched=blocks_fetched,
                  trips_passed=totals["trips_upserted"],
                  gps_records=totals["gps_inserted"],
                  gps_skipped=totals["gps_skipped"],
                  gps_deferred=len(gps_failures),
                  error=(totals["errors"][0] if totals["errors"] else None))

        with _local_state_lock:
            _local_last_run.clear()
            _local_last_run.update(result)
        return result

    except StopRequested as s:
        out = _end_early(conn, LOCAL_SCOPE, trigger, started, window_start, window_end, totals,
                         "stopped", s.reason, s.force)
    except Exception as e:  # noqa: BLE001
        logger.exception("LOCAL sync failed (%s)", trigger)
        # Watermark intentionally NOT advanced — next run retries this window.
        out = _end_early(conn, LOCAL_SCOPE, trigger, started, window_start, window_end, totals,
                         "error", str(e), False)
    finally:
        _set_local_running(False)
        etl_control.end()
        if own_conn and conn is not None:
            conn.close()
        _sync_lock.release()
    with _local_state_lock:
        _local_last_run.clear()
        _local_last_run.update(out)
    return out


# ============================================================== #
# Supervised backfill
# ============================================================== #

_backfill_state: dict = {"running": False, "status": "never"}


def get_local_backfill_status() -> dict:
    with _local_state_lock:
        return dict(_backfill_state)


def run_local_backfill(from_date: datetime, to_date: datetime,
                       chunk_hours: int = 24, status: str = CLOSED,
                       conn=None) -> dict:
    """Ingest a historical range in chunks. Does NOT move the watermark.

    Matching the zonal backfill's contract: a backfill is a catch-up over old
    windows and must never advance the pointer that governs the live schedule,
    or the next scheduled run would skip everything between the backfill's end
    and now.

    Chunked at `chunk_hours` because the local feed returns ~529 closed trips
    per day and each one costs a GPS request. A month asked for in a single
    window is 16,000 trips of GPS in one pass.
    """
    if not settings.TMS_LOCAL_SYNC_READY:
        return {"status": "not_configured",
                "reason": "TMS auth/base URL not set — see TMS_* in .env"}
    if not _sync_lock.acquire(blocking=False):
        return {"status": "already_running"}

    own_conn = conn is None
    started = datetime.now()
    _set_local_running(True)
    with _local_state_lock:
        _backfill_state.update({"running": True, "status": "running",
                                "from": from_date.isoformat(),
                                "to": to_date.isoformat(),
                                "chunks_done": 0, "trips_upserted": 0,
                                "gps_inserted": 0})
    etl_control.begin("LOCAL", "backfill", "backfill", window_start=from_date.isoformat(),
                      window_end=to_date.isoformat())
    rec_total = None       # chunk-by-chunk reconciliation, summed
    totals = _new_totals()
    try:
        if own_conn:
            conn = get_connection(read_timeout=3600, write_timeout=3600)

        chunks = 0
        gps_failures: list = []
        step = timedelta(hours=max(1, int(chunk_hours)))

        # `to_date` is EXCLUSIVE here; the API adds a day so the operator's
        # inclusive "1st .. 31st" covers the 31st. A same-day request used to
        # run zero chunks and return {"status": "ok"}, which reads as "no data
        # that day" rather than "nothing was attempted".
        cursor = from_date
        chunk_errors: list = []
        while cursor < to_date:
            etl_control.checkpoint()
            chunk_end = min(cursor + step, to_date)
            logger.info("Local backfill chunk %s .. %s", cursor, chunk_end)
            etl_control.progress(phase=f"backfill chunk {chunks + 1} ({cursor:%Y-%m-%d %H:%M})")
            # One bad chunk (an eTrans error, a dropped connection) must not
            # abort a multi-day load: record it and carry on, like the zonal
            # backfill. Re-running the range later is safe (idempotent).
            try:
                chunk_recon = RunRecon(LOCAL_SCOPE)
                for blocks, failed in iter_local_block_batches(cursor, chunk_end, status, sink=chunk_recon):
                    gps_failures.extend(failed)
                    ingest_and_derive(conn, blocks, totals)
                    etl_control.checkpoint()
                # Per chunk, so a later failed chunk cannot hide this one's gaps.
                rec_total = merge_recon(rec_total, chunk_recon.finish(conn, totals.get("failed_keys")))
            except StopRequested:
                raise
            except Exception as e:  # noqa: BLE001
                logger.exception("Local backfill chunk failed (%s .. %s)", cursor, chunk_end)
                chunk_errors.append(f"{cursor:%Y-%m-%d %H:%M}..{chunk_end:%Y-%m-%d %H:%M}: {e}")
                try:
                    conn.rollback()
                except Exception:  # noqa: BLE001
                    conn = get_connection(read_timeout=3600, write_timeout=3600)
            chunks += 1
            with _local_state_lock:
                _backfill_state.update({
                    "chunks_done": chunks,
                    "trips_upserted": totals["trips_upserted"],
                    "gps_inserted": totals["gps_inserted"],
                    "cursor": chunk_end.isoformat()})
            cursor = chunk_end

        elapsed = round((datetime.now() - started).total_seconds(), 1)
        # Reconciled only when every chunk ran (a failed chunk's records were
        # never asked for, so they would wrongly read as missing).
        rec = rec_total
        if rec:
            log_run_recon(LOCAL_SCOPE, from_date, to_date, rec)
        run_status = ("partial" if (gps_failures or chunk_errors or (rec and (rec["missing_records"] or rec.get("error"))))
                      else "ok")
        totals["errors"] = chunk_errors + totals["errors"]
        result = {"status": run_status, "scope": LOCAL_SCOPE, "trigger": "backfill",
                  "chunks": chunks, "failed_chunks": len(chunk_errors), "elapsed_seconds": elapsed,
                  "gps_failed": len(gps_failures), "reconciliation": rec,
                  "watermark_advanced": False,
                  **{k: v for k, v in totals.items() if k != "failed_keys"}}
        result["errors"] = totals["errors"][:20]
        logger.info("Local backfill done: %d chunk(s), %d trip(s), %d ping(s) in %.1fs",
                    chunks, totals["trips_upserted"], totals["gps_inserted"], elapsed)
        _record_run(conn, {
            "trigger": "backfill", "status": run_status, "trip_scope": LOCAL_SCOPE,
            "window_start": from_date, "window_end": to_date,
            "blocks_fetched": chunks,
            "trips_upserted": totals["trips_upserted"],
            "gps_inserted": totals["gps_inserted"],
            "gps_skipped": totals["gps_skipped"],
            "gps_failed": len(gps_failures),
            "legacy_trips_synced": totals["legacy_trips_synced"],
            "error": "; ".join(totals["errors"][:5]) or None,
            "recon": rec,
            "started_at": started, "finished_at": datetime.now(),
            "elapsed_seconds": elapsed,
        })
        with _local_state_lock:
            _backfill_state.update({"running": False, **result})
        return result
    except StopRequested as s:
        out = _end_early(conn, LOCAL_SCOPE, "backfill", started, from_date, to_date, totals,
                         "stopped", s.reason, s.force)
        with _local_state_lock:
            _backfill_state.update({"running": False, "status": "stopped"})
        return out
    except Exception as e:  # noqa: BLE001
        logger.exception("Local backfill failed")
        with _local_state_lock:
            _backfill_state.update({"running": False, "status": "error", "error": str(e)})
        return _end_early(conn, LOCAL_SCOPE, "backfill", started, from_date, to_date, totals,
                          "error", str(e), False)
    finally:
        _set_local_running(False)
        etl_control.end()
        if own_conn and conn is not None:
            conn.close()
        _sync_lock.release()
