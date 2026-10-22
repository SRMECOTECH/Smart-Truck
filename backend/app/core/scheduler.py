"""
APScheduler wiring for the TMS API sync.
----------------------------------------
A single in-process BackgroundScheduler runs tta_api_sync.run_sync on an
interval. The live schedule (enabled + interval) comes from the DB-persisted,
screen-editable config (tta_sync_config) — apply_config() (re)schedules at
runtime, so changing the interval from the ETL screen takes effect without a
restart.

Overlap protection is defence-in-depth:
  * scheduler level — max_instances=1, coalesce=True (a tick is dropped if the
    previous one is still running), and
  * run level — run_sync's own non-blocking lock (skip-if-running), which also
    covers manual triggers / backfill firing alongside a scheduled tick.
"""

import logging
from datetime import datetime, timedelta, timezone

from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.interval import IntervalTrigger

from config.settings import settings

# First tick soon after (re)scheduling instead of one full interval later:
# otherwise every deploy/restart froze zonal data for up to an hour. Zonal and
# local are staggered so they don't meet at the shared sync lock.
FIRST_RUN_DELAY_MIN = {"zonal": 2, "local": 5}
# APScheduler's default misfire_grace_time is 1 s: a tick that fires even 1 s
# late (busy process, host asleep) is DROPPED. Seen in the staging rehearsal
# (2026-10-20: local runs missed by 1.1 s and 3.6 s, skipped). Every job below
# gets a grace of its own interval; coalesce=True folds a backlog into one run.


def _first_run(feed: str) -> datetime:
    return datetime.now(timezone.utc) + timedelta(minutes=FIRST_RUN_DELAY_MIN[feed])


def _daily_ist(hhmm: str) -> CronTrigger:
    """Daily trigger at "HH:MM" India time (GPS_PURGE_TIME / BACKUP_TIME).
    A bad value fails at startup, where it is seen, not silently at 3 am."""
    h, m = (int(x) for x in hhmm.strip().split(":"))
    return CronTrigger(hour=h, minute=m, timezone="Asia/Kolkata")

logger = logging.getLogger(__name__)

_scheduler: BackgroundScheduler | None = None
JOB_ID = "tms_api_sync"
WP_JOB_ID = "tms_waypoint_refresh"
LOCAL_JOB_ID = "tms_local_sync"
PURGE_JOB_ID = "gps_retention_purge"
BACKUP_JOB_ID = "daily_backup"


def _job() -> None:
    # Imported lazily so importing this module never drags in the sync stack.
    from backend.app.services.tta_api_sync import run_sync
    run_sync(trigger="scheduled")


def _waypoint_job() -> None:
    from backend.app.services.tta_api_sync import run_waypoint_refresh
    run_waypoint_refresh()


def _purge_job() -> None:
    """Archive + delete pings of trips that ended > GPS_RETENTION_DAYS ago.
    Takes the sync lock so it never runs alongside a load (a trip being loaded
    needs its pings until its facts are derived; the purge guard checks that
    too). Busy -> skipped, tomorrow catches up."""
    from backend.app.core.database import get_connection
    from backend.app.services.db_maintenance import run_gps_purge
    from backend.app.services.tta_api_sync import _sync_lock
    if not _sync_lock.acquire(blocking=False):
        logger.info("GPS purge skipped: a sync is running")
        return
    from backend.app.services.db_maintenance import record_maintenance
    try:
        conn = get_connection(read_timeout=3600, write_timeout=3600)
        try:
            result = run_gps_purge(conn)
            logger.info("GPS purge: %s", result)
        finally:
            conn.close()
    except Exception as e:  # noqa: BLE001
        logger.exception("GPS purge failed")
        result = {"status": "error", "error": str(e)[:300]}
    finally:
        _sync_lock.release()
    record_maintenance("maint_last_purge", result)


def _backup_job() -> None:
    """Daily mysqldump (raw pings excluded, see run_backup) + binlog trim.
    Runs after the purge so the dump is of the trimmed database."""
    from backend.app.core.database import get_connection
    from backend.app.services.db_maintenance import record_maintenance, run_backup, run_binlog_purge
    try:
        result = run_backup()
        conn = get_connection()
        try:
            result["binlog"] = str(run_binlog_purge(conn).get("status"))
        finally:
            conn.close()
        logger.info("Backup: %s", result)
    except Exception as e:  # noqa: BLE001
        logger.exception("Backup failed")
        result = {"status": "error", "error": str(e)[:300]}
    record_maintenance("maint_last_backup", result)


def _local_job() -> None:
    from backend.app.services.tta_local_sync import run_local_sync
    run_local_sync(trigger="scheduled")


def apply_local_config() -> None:
    """(Re)schedule the LOCAL feed job from settings. Idempotent.

    Deliberately independent of the zonal `enabled` flag. The two feeds have
    separate watermarks precisely so one cannot hold the other, and folding
    them into a single switch would undo that: turning the zonal sync off for
    an afternoon would silently stop the local feed too, and the local backlog
    grows at ~529 trips a day.

    Ships off (TMS_LOCAL_SYNC_ENABLED defaults to 0). Enable it only after a
    supervised backfill has shown the memory profile is sane — local is roughly
    two orders of magnitude more ingestion work than zonal.
    """
    sched = _ensure_scheduler()
    if settings.TMS_LOCAL_SYNC_ENABLED and settings.TMS_LOCAL_SYNC_READY:
        minutes = max(1, int(settings.TMS_LOCAL_SYNC_INTERVAL_MINUTES))
        sched.add_job(
            _local_job,
            trigger=IntervalTrigger(minutes=minutes),
            id=LOCAL_JOB_ID,
            name="TMS LOCAL trip+GPS API sync",
            next_run_time=_first_run("local"),
            misfire_grace_time=minutes * 60,
            max_instances=1,      # never run two ticks concurrently
            coalesce=True,        # collapse missed ticks into one
            replace_existing=True,
        )
        logger.info("LOCAL trip sync scheduled every %d min", minutes)
    else:
        if sched.get_job(LOCAL_JOB_ID):
            sched.remove_job(LOCAL_JOB_ID)
        logger.info("LOCAL trip sync not scheduled (enabled=%s ready=%s)",
                    settings.TMS_LOCAL_SYNC_ENABLED, settings.TMS_LOCAL_SYNC_READY)


def _ensure_scheduler() -> BackgroundScheduler:
    global _scheduler
    if _scheduler is None:
        _scheduler = BackgroundScheduler(timezone="UTC")
        _scheduler.start()
        logger.info("BackgroundScheduler started")
    return _scheduler


def apply_config(enabled: bool, interval_minutes: int) -> None:
    """(Re)schedule the sync job to match the given config. Idempotent —
    call it on startup and whenever the schedule is edited from the screen."""
    sched = _ensure_scheduler()
    if enabled:
        sched.add_job(
            _job,
            trigger=IntervalTrigger(minutes=max(1, int(interval_minutes))),
            id=JOB_ID,
            name="TMS trip+GPS API sync",
            next_run_time=_first_run("zonal"),
            misfire_grace_time=max(1, int(interval_minutes)) * 60,
            max_instances=1,      # never run two ticks concurrently
            coalesce=True,        # collapse missed ticks into one
            replace_existing=True,
        )
        logger.info("TMS sync scheduled every %d min", interval_minutes)
    elif sched.get_job(JOB_ID):
        sched.remove_job(JOB_ID)
        logger.info("TMS sync schedule removed (disabled)")

    # Derived waypoint registry + network rollups, rebuilt on their own (slower)
    # cadence so they stay off the per-sync critical path. Scheduled when EITHER
    # feed runs: this used to hang off the zonal flag alone, so with zonal off
    # and local on (the state since 2026-08-26) gps_state_agg & co. were never
    # rebuilt and the Network drills disagreed with their own tiles (0 vs 11).
    local_on = settings.TMS_LOCAL_SYNC_ENABLED and settings.TMS_LOCAL_SYNC_READY
    wp_hours = settings.TMS_WAYPOINT_REFRESH_HOURS
    if (enabled or local_on) and wp_hours and wp_hours > 0:
        sched.add_job(
            _waypoint_job,
            trigger=IntervalTrigger(hours=wp_hours),
            id=WP_JOB_ID,
            misfire_grace_time=int(wp_hours * 3600),
            name="TMS waypoint registry refresh",
            max_instances=1,
            coalesce=True,
            replace_existing=True,
        )
        logger.info("Waypoint registry refresh scheduled every %sh", wp_hours)
    elif sched.get_job(WP_JOB_ID):
        sched.remove_job(WP_JOB_ID)
        logger.info("Waypoint registry refresh removed (no feed enabled)")

    # Daily GPS retention purge (archived first), whenever a feed is loading.
    # GPS_PURGE_TIME (default 02:30 IST), outside the working day. Every GPS KPI is built
    # from the per-trip facts, so deleting old pings shrinks nothing.
    if enabled or local_on:
        sched.add_job(_purge_job, trigger=_daily_ist(settings.GPS_PURGE_TIME), id=PURGE_JOB_ID,
                      misfire_grace_time=3 * 3600,
                      name="GPS retention purge", max_instances=1, coalesce=True,
                      replace_existing=True)
        logger.info("GPS retention purge scheduled daily (%s days)", settings.GPS_RETENTION_DAYS)
        sched.add_job(_backup_job, trigger=_daily_ist(settings.BACKUP_TIME), id=BACKUP_JOB_ID,
                      misfire_grace_time=3 * 3600,
                      name="Daily database backup", max_instances=1, coalesce=True,
                      replace_existing=True)
    else:
        for jid in (PURGE_JOB_ID, BACKUP_JOB_ID):
            if sched.get_job(jid):
                sched.remove_job(jid)

    # The local feed is scheduled on its own terms, inside this call so there
    # is a single entry point, but NOT gated on the zonal `enabled` above.
    apply_local_config()


def stop_scheduler() -> None:
    global _scheduler
    if _scheduler is not None:
        _scheduler.shutdown(wait=False)
        _scheduler = None
        logger.info("BackgroundScheduler stopped")


def get_next_run_time(job_id: str = JOB_ID) -> str | None:
    if _scheduler is None:
        return None
    job = _scheduler.get_job(job_id)
    return job.next_run_time.isoformat() if job and job.next_run_time else None


def get_local_next_run_time() -> str | None:
    return get_next_run_time(LOCAL_JOB_ID)
