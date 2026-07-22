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

from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.interval import IntervalTrigger

logger = logging.getLogger(__name__)

_scheduler: BackgroundScheduler | None = None
JOB_ID = "tms_api_sync"


def _job() -> None:
    # Imported lazily so importing this module never drags in the sync stack.
    from backend.app.services.tta_api_sync import run_sync
    run_sync(trigger="scheduled")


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
            max_instances=1,      # never run two ticks concurrently
            coalesce=True,        # collapse missed ticks into one
            replace_existing=True,
        )
        logger.info("TMS sync scheduled every %d min", interval_minutes)
    else:
        if sched.get_job(JOB_ID):
            sched.remove_job(JOB_ID)
            logger.info("TMS sync schedule removed (disabled)")


def stop_scheduler() -> None:
    global _scheduler
    if _scheduler is not None:
        _scheduler.shutdown(wait=False)
        _scheduler = None
        logger.info("BackgroundScheduler stopped")


def get_next_run_time() -> str | None:
    if _scheduler is None:
        return None
    job = _scheduler.get_job(JOB_ID)
    return job.next_run_time.isoformat() if job and job.next_run_time else None
