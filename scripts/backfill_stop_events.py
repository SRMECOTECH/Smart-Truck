"""
Backfill coordinate-level stop events from the GPS trail (Phase 1 of pilferage
hotspot discovery).

Applies migrations/schema_hotspots.sql, then extracts every pending trip in
bounded batches until the queue is empty.

Safe to re-run and safe to interrupt: progress is recorded per trip in
gps_stop_extract_log, so a second run resumes rather than repeats, and a
Ctrl-C loses at most the batch in flight.

Usage:
  python scripts/backfill_stop_events.py                 # backfill everything
  python scripts/backfill_stop_events.py --batch 200     # smaller batches
  python scripts/backfill_stop_events.py --max-batches 1 # one batch, then stop
  python scripts/backfill_stop_events.py --status        # report only, no writes
"""

import sys
import argparse
import logging
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

from config.database import get_conn
from config.logging_config import setup_logging

setup_logging(service_name="backfill-stop-events")
logger = logging.getLogger(__name__)


def _print_status(conn):
    from backend.app.services.tta_hotspots import stop_extraction_status
    st = stop_extraction_status(conn)
    c = st["corpus"]
    stops = c["stops"] or 0
    print("\n--- Stop-event corpus ---")
    print(f"  stops              : {stops:,}")
    print(f"  trips / vehicles   : {c['trips'] or 0:,} / {c['vehicles'] or 0:,}")
    print(f"  carriers           : {c['carriers'] or 0:,}")
    print(f"  avg duration (min) : {c['avg_duration_min']}")
    if stops:
        print(f"  isolated (>2km)    : {c['isolated_stops']:,} "
              f"({100 * c['isolated_stops'] / stops:.1f}%)")
        print(f"  night (22:00-05:00): {c['night_stops']:,} "
              f"({100 * c['night_stops'] / stops:.1f}%)")
        print(f"  CANDIDATES         : {c['candidate_stops']:,} "
              f"({100 * c['candidate_stops'] / stops:.1f}%)  "
              f"[20-90 min AND >2km out, Phase 2 input]")
    print(f"  window             : {c['first_stop']} -> {c['last_stop']}")
    print(f"  trips extracted    : {st['trips_extracted']:,} "
          f"({st['trips_without_stops']:,} with no qualifying stop)")
    print(f"  trips pending      : {st['trips_pending']:,}\n")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--batch", type=int, default=250, help="trips per batch")
    ap.add_argument("--max-batches", type=int, default=0, help="0 = until drained")
    ap.add_argument("--status", action="store_true", help="report only, no writes")
    args = ap.parse_args()

    conn = get_conn()
    try:
        if args.status:
            _print_status(conn)
            return 0

        from backend.app.services.tta_hotspots import (
            run_hotspot_schema, run_stop_extraction, stop_extraction_status,
        )

        print(run_hotspot_schema(conn))

        totals = {"trips": 0, "stops": 0, "failed": 0}
        rejected: dict = {}
        batch_no = 0
        prev_pending = None
        while True:
            batch_no += 1
            res = run_stop_extraction(conn, limit=args.batch)
            if res.get("status") != "ok":
                print(f"extraction {res.get('status')}: {res.get('reason')}")
                break

            # Anti-spin guard: a batch that processes trips without reducing the
            # queue means those trips keep re-qualifying as pending. Stop and say
            # so rather than hammering the DB in a loop.
            pending = stop_extraction_status(conn)["trips_pending"]
            if prev_pending is not None and pending >= prev_pending and res["trips_processed"]:
                print(f"WARNING: queue not shrinking ({prev_pending} -> {pending}); "
                      f"stopping. Trips may be re-qualifying (sync in flight?).")
                break
            prev_pending = pending

            totals["trips"] += res["trips_processed"]
            totals["stops"] += res["stops_written"]
            totals["failed"] += res["trips_failed"]
            for k, v in res["rejected"].items():
                rejected[k] = rejected.get(k, 0) + v

            print(f"batch {batch_no}: {res['trips_processed']} trips -> "
                  f"{res['stops_written']} stops")

            if res["trips_processed"] == 0:
                break
            if args.max_batches and batch_no >= args.max_batches:
                print("max-batches reached; queue not drained")
                break

        print(f"\ndone: {totals['trips']:,} trips -> {totals['stops']:,} stops "
              f"({totals['failed']} failed)")
        print(f"rejected blocks: {rejected}")
        _print_status(conn)
        return 0
    finally:
        conn.close()


if __name__ == "__main__":
    sys.exit(main())
