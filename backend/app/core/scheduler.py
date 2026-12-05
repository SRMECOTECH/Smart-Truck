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


RECONCILE_JOB_ID = "etl_reconcile"


def _zonal_cfg() -> dict:
    """Zonal schedule settings from the DB (ETL screen / Monitor); .env seed if
    the DB cannot be read."""
    try:
        from config.database import db_session
        from backend.app.services.tta_sync_config import get_sync_config
        with db_session() as conn:
            return get_sync_config(conn)
    except Exception:  # noqa: BLE001
        logger.warning("Zonal config unreadable - using .env values", exc_info=True)
        return {"enabled": settings.TMS_SYNC_ENABLED, "paused": False,
                "interval_minutes": settings.TMS_SYNC_INTERVAL_MINUTES}


def _local_cfg() -> dict:
    """Local schedule settings from the DB; .env seed if the DB cannot be read."""
    try:
        from config.database import db_session
        from backend.app.services.tta_sync_config import get_local_config
        with db_session() as conn:
            return get_local_config(conn)
    except Exception:  # noqa: BLE001
        logger.warning("Local config unreadable - using .env values", exc_info=True)
        return {"enabled": settings.TMS_LOCAL_SYNC_ENABLED, "paused": False,
                "interval_minutes": settings.TMS_LOCAL_SYNC_INTERVAL_MINUTES}


def _runnable(cfg: dict) -> bool:
    return bool(cfg.get("enabled")) and not cfg.get("paused")


def apply_all() -> None:
    """(Re)schedule everything from the stored settings of both feeds. Call
    after any change from the ETL screen or the ETL Monitor."""
    cfg = _zonal_cfg()
    apply_config(_runnable(cfg) and settings.TMS_SYNC_READY,
                 int(cfg.get("interval_minutes") or 60),
                 feed_on=bool(cfg.get("enabled")) and settings.TMS_SYNC_READY)


def _job() -> None:
    # Imported lazily so importing this module never drags in the sync stack.
    if not _runnable(_zonal_cfg()):
        logger.info("Zonal sync tick skipped: disabled or paused")
        return
    from backend.app.services.tta_api_sync import run_sync
    run_sync(trigger="scheduled")


def _reconcile_job() -> None:
    """Nightly: each running feed's recent departure days against eTrans."""
    scopes = tuple(s for s, cfg in (("ZONAL", _zonal_cfg()), ("LOCAL", _local_cfg()))
                   if _runnable(cfg))
    if not scopes:
        return
    from backend.app.services.etl_reconcile import run_reconcile
    from backend.app.services.db_maintenance import record_maintenance
    try:
        res = run_reconcile(scopes, trigger="scheduled")
        result = {"status": res["status"], **res.get("summary", {})}
    except Exception as e:  # noqa: BLE001
        logger.exception("Nightly reconcile failed")
        result = {"status": "error", "error": str(e)[:300]}
    record_maintenance("maint_last_reconcile", result)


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
    Scheduled after the purge, but an overrunning purge is harmless: it only
    deletes from tta_trip_gps, which the dump leaves out, and the dump is one
    consistent snapshot (--single-transaction)."""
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
    if not _runnable(_local_cfg()):
        logger.info("Local sync tick skipped: disabled or paused")
        return
    from backend.app.services.tta_local_sync import run_local_sync
    run_local_sync(trigger="scheduled")


def apply_local_config() -> None:
    """(Re)schedule the LOCAL feed job from settings. Idempotent.

    Deliberately independent of the zonal `enabled` flag. The two feeds have
    separate watermarks precisely so one cannot hold the other, and folding
    them into a single switch would undo that: turning the zonal sync off for
    an afternoon would silently stop the local feed too, and the local backlog
    grows at ~529 trips a day.

    On by default (TMS_LOCAL_SYNC_ENABLED seeds 1); enabled / paused / interval
    live in the DB (ETL Monitor) once saved.
    """
    sched = _ensure_scheduler()
    cfg = _local_cfg()
    if _runnable(cfg) and settings.TMS_LOCAL_SYNC_READY:
        minutes = max(1, int(cfg.get("interval_minutes") or 15))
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
        logger.info("LOCAL trip sync not scheduled (enabled=%s paused=%s ready=%s)",
                    cfg.get("enabled"), cfg.get("paused"), settings.TMS_LOCAL_SYNC_READY)


def _ensure_scheduler() -> BackgroundScheduler:
    global _scheduler
    if _scheduler is None:
        _scheduler = BackgroundScheduler(timezone="UTC")
        _scheduler.start()
        logger.info("BackgroundScheduler started")
    return _scheduler


def apply_config(enabled: bool, interval_minutes: int, feed_on: bool | None = None) -> None:
    """(Re)schedule the sync job to match the given config. Idempotent —
    call it on startup and whenever the schedule is edited from the screen.
    `enabled` = run the zonal sync on its schedule; `feed_on` = the zonal feed
    is switched on at all (a PAUSED feed still gets its purge, backup and
    rollups). Prefer apply_all(), which reads both feeds' stored settings."""
    if feed_on is None:
        feed_on = enabled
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
    local_cfg = _local_cfg()
    local_on = bool(local_cfg.get("enabled")) and settings.TMS_LOCAL_SYNC_READY
    wp_hours = settings.TMS_WAYPOINT_REFRESH_HOURS
    if (feed_on or local_on) and wp_hours and wp_hours > 0:
        # Re-adding restarts an interval trigger's countdown, and every settings
        # save re-applies - saves more often than wp_hours would push the
        # rebuild back forever. Keep the pending run (or the new interval's, if
        # sooner).
        due = datetime.now(timezone.utc) + timedelta(hours=wp_hours)
        pending = getattr(sched.get_job(WP_JOB_ID), "next_run_time", None)
        sched.add_job(
            _waypoint_job,
            trigger=IntervalTrigger(hours=wp_hours),
            id=WP_JOB_ID,
            next_run_time=min(pending, due) if pending else due,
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
    if feed_on or local_on:
        daily = [(_purge_job, settings.GPS_PURGE_TIME, PURGE_JOB_ID, "GPS retention purge"),
                 (_backup_job, settings.BACKUP_TIME, BACKUP_JOB_ID, "Daily database backup")]
        if settings.RECONCILE_DAYS > 0:
            daily.append((_reconcile_job, settings.RECONCILE_TIME, RECONCILE_JOB_ID,
                          "Daily check against eTrans"))
        for fn, at, jid, name in daily:
            # One bad HH:MM in .env skips that job, loudly - it must not stop
            # the rest, and above all not the local feed scheduled below.
            try:
                sched.add_job(fn, trigger=_daily_ist(at), id=jid, misfire_grace_time=3 * 3600,
                              name=name, max_instances=1, coalesce=True, replace_existing=True)
                logger.info("%s scheduled daily at %s IST", name, at)
            except Exception:  # noqa: BLE001
                logger.exception("%s NOT scheduled: bad time %r (use HH:MM)", name, at)
    else:
        for jid in (PURGE_JOB_ID, BACKUP_JOB_ID, RECONCILE_JOB_ID):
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
