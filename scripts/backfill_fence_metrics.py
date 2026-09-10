"""
Backfill geofence crossing metrics for trips whose GPS pings still exist.

WHAT THIS CAN AND CANNOT DO
---------------------------
It can process every trip that still has pings. It cannot recover a trip whose
pings have been purged — GPS_RETENTION_DAYS is 10, and the metrics are derived
from the trail itself, so once the trail is gone the answer is gone with it.
That is why derivation normally runs inside the sync (tta_api_sync.run_sync),
where the pings are guaranteed to be present. Use this script for:

  * the first run after fences are imported, to process the recent backlog
  * repairing trips after a fence boundary is corrected
  * clearing whatever the purge guard is holding back

Safe to re-run and safe to interrupt: each trip is written independently and a
re-run simply recomputes it.

Usage:
  python scripts/backfill_fence_metrics.py                # everything with pings
  python scripts/backfill_fence_metrics.py --status       # report only, no writes
  python scripts/backfill_fence_metrics.py --blocked-only # just what the purge is holding
  python scripts/backfill_fence_metrics.py --batch 200    # smaller commits
  python scripts/backfill_fence_metrics.py --limit 500    # cap the run
"""

import argparse
import logging
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

from config.database import get_conn
from config.logging_config import setup_logging
from config.settings import settings

setup_logging(service_name="backfill-fence-metrics")
logger = logging.getLogger(__name__)


def _print_status(conn):
    with conn.cursor() as cur:
        cur.execute("SELECT COUNT(DISTINCT i_trip_no) AS c FROM tta_trip_gps")
        with_pings = cur.fetchone()["c"]
        cur.execute("SELECT COUNT(*) AS c FROM tta_trips")
        trips = cur.fetchone()["c"]
        cur.execute("SELECT COUNT(*) AS c FROM tta_trip_fence_metrics")
        derived = cur.fetchone()["c"]
        cur.execute("""SELECT s_status, COUNT(*) AS n
                       FROM tta_trip_fence_metrics GROUP BY s_status ORDER BY n DESC""")
        by_status = {r["s_status"]: r["n"] for r in cur.fetchall()}
        cur.execute("""SELECT COUNT(DISTINCT g.i_trip_no) AS c FROM tta_trip_gps g
                       WHERE NOT EXISTS (SELECT 1 FROM tta_trip_fence_metrics fm
                                         WHERE fm.i_trip_no = g.i_trip_no)""")
        pending = cur.fetchone()["c"]
        cur.execute("""SELECT s_role, COUNT(*) AS n FROM geofences
                       WHERE b_active = 1 GROUP BY s_role""")
        fences = {r["s_role"]: r["n"] for r in cur.fetchall()}
        cur.execute("""SELECT COUNT(*) AS n, ROUND(AVG(i_origin_detention_min)) AS avg_min,
                              MAX(i_origin_detention_min) AS max_min
                       FROM tta_trip_fence_metrics
                       WHERE i_origin_detention_min IS NOT NULL""")
        od = cur.fetchone()

    print("\n--- Geofence metrics ---")
    print(f"  active fences      : {fences or 'NONE — import or derive first'}")
    print(f"  trips (total)      : {trips:,}")
    print(f"  trips with pings   : {with_pings:,}   "
          f"(GPS_RETENTION_DAYS={settings.GPS_RETENTION_DAYS})")
    print(f"  metrics rows       : {derived:,}  {by_status}")
    print(f"  PENDING (has pings, not yet derived): {pending:,}")
    if pending:
        print("    ^ these are what the purge guard is holding back")
    if od["n"]:
        print(f"  origin detention   : n={od['n']:,} avg={od['avg_min']} min "
              f"max={od['max_min']} min")
    print("\n  Trips whose pings were already purged can never be backfilled.")


def _pending_trips(conn, blocked_only: bool, limit: int | None):
    """Trips that still have pings and no metrics row yet.

    `blocked_only` narrows to the ones the purge is actually waiting on — past
    the retention window and therefore holding disk that should have rotated.
    """
    where = """NOT EXISTS (SELECT 1 FROM tta_trip_fence_metrics fm
                           WHERE fm.i_trip_no = g.i_trip_no)"""
    args = []
    if blocked_only:
        where += """ AND EXISTS (
            SELECT 1 FROM tta_trips t
            WHERE t.i_trip_no = g.i_trip_no
              AND COALESCE(t.dt_trip_end, t.dt_trip_ata, t.dt_trip_start)
                  < NOW() - INTERVAL %s DAY)"""
        args.append(settings.GPS_RETENTION_DAYS)
    sql = f"""SELECT DISTINCT g.i_trip_no FROM tta_trip_gps g
              WHERE {where} ORDER BY g.i_trip_no"""
    if limit:
        sql += " LIMIT %s"
        args.append(limit)
    with conn.cursor() as cur:
        cur.execute(sql, args)
        return [r["i_trip_no"] for r in cur.fetchall()]


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--status", action="store_true", help="report only, no writes")
    ap.add_argument("--blocked-only", action="store_true",
                    help="only trips the purge guard is holding back")
    ap.add_argument("--all", action="store_true",
                    help="recompute trips that already have metrics (after a fence change)")
    ap.add_argument("--batch", type=int, default=50, help="commit every N trips")
    ap.add_argument("--limit", type=int, default=None, help="cap the number of trips")
    args = ap.parse_args()

    # Batch aggregation over the GPS table can run for minutes on a wide
    # backlog — same generous timeout run_waypoint_refresh uses.
    conn = get_conn(read_timeout=3600, write_timeout=3600)
    try:
        with conn.cursor() as cur:
            cur.execute("""SELECT COUNT(*) AS c FROM information_schema.tables
                           WHERE table_schema = DATABASE() AND table_name = 'geofences'""")
            if not cur.fetchone()["c"]:
                print("geofences table missing — start the backend once so "
                      "bootstrap applies migrations/schema_geofence.sql, or apply it by hand.")
                return 1
            cur.execute("SELECT COUNT(*) AS c FROM geofences WHERE b_active = 1")
            if not cur.fetchone()["c"]:
                print("No active fences. Import boundaries "
                      "(POST /api/v1/geofences/import) or derive fallbacks "
                      "(POST /api/v1/geofences/derive) before backfilling — "
                      "otherwise every trip resolves to 'no_fence'.")
                return 1

        if args.status:
            _print_status(conn)
            return 0

        if args.all:
            with conn.cursor() as cur:
                sql = "SELECT DISTINCT i_trip_no FROM tta_trip_gps ORDER BY i_trip_no"
                params = ()
                if args.limit:
                    sql += " LIMIT %s"
                    params = (args.limit,)
                cur.execute(sql, params)
                trip_nos = [r["i_trip_no"] for r in cur.fetchall()]
        else:
            trip_nos = _pending_trips(conn, args.blocked_only, args.limit)

        if not trip_nos:
            print("nothing to do — every trip with surviving pings already has metrics")
            _print_status(conn)
            return 0

        print(f"deriving fence metrics for {len(trip_nos):,} trip(s)...")
        from backend.app.services.geofence import derive_fence_metrics
        res = derive_fence_metrics(conn, trip_nos, commit_every=args.batch)
        print(f"done: {res['processed']:,} processed  {res['by_status']}")
        _print_status(conn)
        return 0
    finally:
        conn.close()


if __name__ == "__main__":
    sys.exit(main())
