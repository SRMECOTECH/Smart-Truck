"""First load of history on a fresh database (production go-live, 2026-10).

The scheduled syncs only move forward from their watermark — a fresh install
would never load any history, and Route Analysis / SDA need ~44 days of it
(30-day baseline + the 14-day window). This walks the requested days one at a
time, oldest first, zonal then local, through the normal backfill code
(same ingest, same derived KPIs).

Resumable: the last completed day per feed is saved in app_settings
(initial_load_<feed>), so after a restart, a crash or a container redeploy the
same command continues from the next day. Re-running a day is safe (idempotent).
Each day holds the sync lock only while it runs, so scheduled syncs keep
working between days; if one is running we wait for it.

Run inside the backend container on the VM:
    docker compose exec backend python -m backend.app.services.initial_load --days 44
    docker compose exec backend python -m backend.app.services.initial_load --status
"""
import argparse
import json
import logging
import time
from datetime import date, datetime, timedelta

from config.database import get_connection
from config.settings import settings

logger = logging.getLogger("initial_load")

FEEDS = ("zonal", "local")
WAIT_S = 60          # a scheduled sync holds the lock: wait, then retry
MAX_TRIES = 3        # per day, for real errors (not "busy")


def _key(feed: str) -> str:
    return f"initial_load_{feed}"


def _get_cursor(feed: str) -> date | None:
    conn = get_connection()
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT s_value FROM app_settings WHERE s_key=%s", (_key(feed),))
            row = cur.fetchone()
        if not row:
            return None
        v = json.loads(row["s_value"]) if isinstance(row["s_value"], str) else row["s_value"]
        return date.fromisoformat(v["done_through"])
    finally:
        conn.close()


def _set_cursor(feed: str, day: date, result: dict) -> None:
    conn = get_connection()
    try:
        payload = json.dumps({"done_through": day.isoformat(), "status": result.get("status"),
                              "trips": result.get("trips_upserted"), "at": datetime.now().isoformat()})
        with conn.cursor() as cur:
            cur.execute("INSERT INTO app_settings (s_key, s_value) VALUES (%s, %s) "
                        "ON DUPLICATE KEY UPDATE s_value=VALUES(s_value)", (_key(feed), payload))
        conn.commit()
    finally:
        conn.close()


def _get_failed(feed: str) -> list[date]:
    """Days that failed every retry in an earlier run - retried first next run
    (the cursor moves past them, so without this they were never loaded)."""
    conn = get_connection()
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT s_value FROM app_settings WHERE s_key=%s", (_key(feed) + "_failed",))
            row = cur.fetchone()
        v = json.loads(row["s_value"]) if row and isinstance(row["s_value"], str) else (row or {}).get("s_value")
        return [date.fromisoformat(d) for d in (v or [])]
    finally:
        conn.close()


def _set_failed(feed: str, days) -> None:
    conn = get_connection()
    try:
        with conn.cursor() as cur:
            cur.execute("INSERT INTO app_settings (s_key, s_value) VALUES (%s, %s) "
                        "ON DUPLICATE KEY UPDATE s_value=VALUES(s_value)",
                        (_key(feed) + "_failed", json.dumps(sorted(d.isoformat() for d in days))))
        conn.commit()
    finally:
        conn.close()


def _run_day(feed: str, day: date) -> dict:
    start = datetime.combine(day, datetime.min.time())
    if feed == "zonal":
        from backend.app.services.tta_api_sync import run_backfill
        return run_backfill(start, start)                       # inclusive date
    from backend.app.services.tta_local_sync import run_local_backfill
    return run_local_backfill(start, start + timedelta(days=1))  # exclusive end


def _day_ok(r: dict) -> bool:
    """Loaded: ok, or partial ONLY for GPS gaps / listed records. A backfill
    reports "partial" also when a chunk's fetch failed outright, and those days
    were counted as done and never retried (found 2026-10-23)."""
    return r.get("status") in ("ok", "partial") and not r.get("failed_chunks")


def _load_day(feed: str, day: date) -> dict:
    """One day, waiting while a scheduled sync holds the lock, MAX_TRIES on errors."""
    tries = 0
    while True:
        r = _run_day(feed, day)
        if r.get("status") == "already_running":
            logger.info("%s %s: a sync holds the lock, waiting %ss", feed, day, WAIT_S)
            time.sleep(WAIT_S)
            continue
        if _day_ok(r) or r.get("status") == "stopped" or tries + 1 >= MAX_TRIES:
            break
        tries += 1
        logger.warning("%s %s failed (%s), retry %d/%d", feed, day, r.get("error"), tries, MAX_TRIES)
        time.sleep(WAIT_S)
    logger.info("%s %s: %s, %s trips", feed, day, r.get("status"), r.get("trips_upserted"))
    return r


def load(days: int, feeds=FEEDS, until: date | None = None) -> dict:
    until = until or date.today()
    first = until - timedelta(days=days - 1)
    summary = {}
    for feed in feeds:
        if feed == "local" and not settings.TMS_LOCAL_SYNC_READY:
            logger.warning("LOCAL feed not configured — skipped")
            continue
        done = _get_cursor(feed)
        start = max(first, done + timedelta(days=1)) if done else first
        failed = set(_get_failed(feed))
        retry = sorted(d for d in failed if d < start)
        new = [start + timedelta(days=i) for i in range((until - start).days + 1)]
        for day in retry + new:
            r = _load_day(feed, day)
            if r.get("status") == "stopped":
                # A stop request (etl_control, when load() runs inside the
                # backend) ends the load; the cursor stays on the last loaded
                # day, so the same command continues from here.
                logger.warning("%s %s: stopped - run the same command again to continue", feed, day)
                summary[feed] = {"stopped_at": day.isoformat(),
                                 "failed_days": sorted(d.isoformat() for d in failed)}
                summary["stopped"] = True
                return summary
            if _day_ok(r):
                failed.discard(day)
            else:
                failed.add(day)
            _set_failed(feed, failed)
            if day >= start:
                _set_cursor(feed, day, r)
        summary[feed] = {"through": until.isoformat(),
                         "failed_days": sorted(d.isoformat() for d in failed)}
        if failed:
            logger.error("%s: %d day(s) still failing, run the same command again to retry: %s",
                         feed, len(failed), summary[feed]["failed_days"])

    # Rollups (network, waypoints, hotspots) from the facts just derived.
    from backend.app.services.tta_api_sync import run_waypoint_refresh
    summary["refresh"] = run_waypoint_refresh().get("status")
    return summary


def status() -> dict:
    return {f: (_get_cursor(f) or "not started").__str__() for f in FEEDS}


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    ap = argparse.ArgumentParser(description="Load history into a fresh database (resumable).")
    ap.add_argument("--days", type=int, default=44, help="days of history ending today (default 44)")
    ap.add_argument("--feed", choices=("zonal", "local", "both"), default="both")
    ap.add_argument("--status", action="store_true", help="show progress and exit")
    a = ap.parse_args()
    if a.status:
        print(json.dumps(status(), indent=2))
        return
    feeds = FEEDS if a.feed == "both" else (a.feed,)
    print(json.dumps(load(a.days, feeds), indent=2, default=str))


if __name__ == "__main__":
    main()
