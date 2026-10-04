"""
Catch up the ping-derived tables Route Analysis reads: stop events
(gps_stop_events) and route traces (tta_trip_route).

Two sources:
  live     — trips whose pings are still in tta_trip_gps but were never
             processed (the sync does this per batch now; this clears backlog).
  archive  — backups/archive/gps_*.jsonl.gz written by the purge. Those files
             are the only remaining copy of purged trails, so this is how the
             trips lost before 2026-10 get their stops and routes back. The
             purge writes one trip at a time in time order, so a trip's rows are
             contiguous and the file is streamed, never loaded whole.

Safe to re-run: archive mode skips trips that already have stops / a route.

Usage:
  python scripts/catchup_trip_derivations.py --status
  python scripts/catchup_trip_derivations.py                 # live backlog
  python scripts/catchup_trip_derivations.py --archive       # every archive file
  python scripts/catchup_trip_derivations.py --archive backups/archive/gps_X.jsonl.gz
"""

import argparse
import gzip
import itertools
import json
import logging
import sys
from datetime import datetime
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

from config.database import get_conn
from config.logging_config import setup_logging
from config.settings import settings

setup_logging(service_name="catchup-trip-derivations")
logger = logging.getLogger(__name__)


def _status(conn):
    with conn.cursor() as cur:
        cur.execute("""SELECT COUNT(*) AS stops, COUNT(DISTINCT i_trip_no) AS trips,
                              MIN(dt_start) AS first, MAX(dt_start) AS last
                       FROM gps_stop_events""")
        s = cur.fetchone()
        cur.execute("""SELECT COUNT(*) AS n, SUM(i_raw_pings > 0) AS with_path
                       FROM tta_trip_route""")
        r = cur.fetchone()
        cur.execute("SELECT COUNT(*) AS c FROM tta_trips")
        trips = cur.fetchone()["c"]
    print(f"trips                : {trips:,}")
    print(f"stop events          : {s['stops']:,} on {s['trips']:,} trips "
          f"({s['first']} .. {s['last']})")
    print(f"route traces         : {r['n'] or 0:,} rows, {r['with_path'] or 0:,} with a path")


def _live(conn, rebuild_before=None):
    from backend.app.services.tta_hotspots import run_stop_extraction
    from backend.app.services.trip_route import build_trip_routes, pending_route_trips
    while True:
        res = run_stop_extraction(conn)
        print(f"stops: {res}")
        if res.get("status") != "ok" or not res.get("more_pending"):
            break
    while True:
        trip_nos = pending_route_trips(conn, built_before=rebuild_before)
        if not trip_nos:
            break
        print(f"routes: {build_trip_routes(conn, trip_nos)}")


def _archive_rows(path: Path):
    with gzip.open(path, "rt", encoding="utf-8") as f:
        for line in f:
            row = json.loads(line)
            row["dt_message"] = datetime.fromisoformat(row["dt_message"])
            yield row


def _archive(conn, paths, rebuild_routes=False):
    from backend.app.services.tta_hotspots import save_trip_stops
    from backend.app.services.trip_route import (EMPTY_ROUTE, line_haul, save_route,
                                                 summarize_route)
    tally = {"rejected_too_few_pings": 0, "rejected_too_short": 0,
             "rejected_drifting": 0, "skipped_no_pings": 0}
    done = {"trips": 0, "unknown_trip": 0, "routes": 0, "stops_trips": 0, "stops": 0}
    for path in paths:
        print(f"reading {path.name} ...")
        for trip_no, grp in itertools.groupby(_archive_rows(path), key=lambda r: r["i_trip_no"]):
            pings = sorted(grp, key=lambda r: r["dt_message"])
            done["trips"] += 1
            with conn.cursor() as cur:
                cur.execute("""SELECT i_trip_no, i_cnr_id, s_asset_id, i_trans_id,
                                      s_trans_name, i_gps_ping_count,
                                      dt_trip_start, dt_trip_ata, dt_trip_end
                               FROM tta_trips WHERE i_trip_no = %s""", (trip_no,))
                trip = cur.fetchone()
                if not trip:
                    done["unknown_trip"] += 1
                    continue
                cur.execute("""SELECT i_raw_pings FROM tta_trip_route
                               WHERE i_trip_no = %s""", (trip_no,))
                have_route = (cur.fetchone() or {}).get("i_raw_pings")
                cur.execute("SELECT 1 FROM gps_stop_events WHERE i_trip_no = %s LIMIT 1",
                            (trip_no,))
                have_stops = cur.fetchone() is not None
                if rebuild_routes or not have_route:
                    row = summarize_route(line_haul(pings, trip)) or EMPTY_ROUTE
                    save_route(cur, trip_no, trip["i_cnr_id"], row)
                    done["routes"] += 1
            conn.commit()
            if not have_stops:
                done["stops"] += save_trip_stops(conn, trip, pings, tally)
                done["stops_trips"] += 1
            if done["trips"] % 500 == 0:
                print(f"  {done}")
    print(f"archive done: {done} rejected={tally}")


def _silences(conn, paths):
    """Record GPS silences (gps_silence_events) for every trip whose pings we
    still have — live table first, then the purge archives — then rebuild the
    place grid the suspicious-stop rule reads."""
    from backend.app.services.route_suspicion import refresh_place_grid
    from backend.app.services.tta_hotspots import save_trip_silences
    trip_cols = "i_trip_no, i_cnr_id, s_asset_id, s_trans_name"
    # Resumable: trips that already have silence rows are skipped (a trip with
    # none is simply redone — cheap). Long runs get cut off; just run it again.
    with conn.cursor() as cur:
        cur.execute("SELECT DISTINCT i_trip_no FROM gps_silence_events")
        done_trips = {r["i_trip_no"] for r in cur.fetchall()}
        cur.execute(f"""SELECT {trip_cols} FROM tta_trips t
                        WHERE EXISTS (SELECT 1 FROM tta_trip_gps g WHERE g.i_trip_no = t.i_trip_no)""")
        live = [t for t in cur.fetchall() if t["i_trip_no"] not in done_trips]
    print(f"live trips with pings still to do: {len(live)} (already done: {len(done_trips)})", flush=True)
    n = 0
    for i, t in enumerate(live, 1):
        with conn.cursor() as cur:
            cur.execute("""SELECT dt_message, d_lat, d_long, is_moving, i_speed, s_device_id
                           FROM tta_trip_gps WHERE i_trip_no = %s ORDER BY dt_message""", (t["i_trip_no"],))
            pings = cur.fetchall()
        if pings:
            n += save_trip_silences(conn, t, pings)
        if i % 1000 == 0:
            print(f"  live {i}/{len(live)}  silences so far {n}", flush=True)
    seen = {t["i_trip_no"] for t in live} | done_trips
    for path in paths:
        print(f"reading {path.name} ...", flush=True)
        for trip_no, grp in itertools.groupby(_archive_rows(path), key=lambda r: r["i_trip_no"]):
            if trip_no in seen:
                continue
            with conn.cursor() as cur:
                cur.execute(f"SELECT {trip_cols} FROM tta_trips WHERE i_trip_no = %s", (trip_no,))
                t = cur.fetchone()
            pings = sorted(grp, key=lambda r: r["dt_message"])
            if t and pings:
                n += save_trip_silences(conn, t, pings)
    print(f"silences recorded: {n}", flush=True)
    print(f"place grid: {refresh_place_grid(conn)}", flush=True)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--status", action="store_true", help="report only, no writes")
    ap.add_argument("--archive", nargs="*", metavar="FILE",
                    help="replay purge archives (default: every gps_*.jsonl.gz)")
    ap.add_argument("--rebuild-routes", action="store_true",
                    help="rewrite existing route rows too (after the route logic changed)")
    ap.add_argument("--silences", action="store_true",
                    help="record GPS silences from live pings + archives, then rebuild the place grid")
    args = ap.parse_args()

    conn = get_conn(read_timeout=3600, write_timeout=3600)
    try:
        if args.status:
            _status(conn)
            return 0
        if args.silences:
            _silences(conn, sorted((Path(settings.BACKUP_DIR) / "archive").glob("gps_*.jsonl.gz")))
            return 0
        if args.archive is not None:
            paths = ([Path(p) for p in args.archive] or
                     sorted((Path(settings.BACKUP_DIR) / "archive").glob("gps_*.jsonl.gz")))
            _archive(conn, paths, rebuild_routes=args.rebuild_routes)
        else:
            with conn.cursor() as cur:
                cur.execute("SELECT NOW() AS now")
                started = cur.fetchone()["now"]
            _live(conn, rebuild_before=started if args.rebuild_routes else None)
        _status(conn)
        return 0
    finally:
        conn.close()


if __name__ == "__main__":
    sys.exit(main())
