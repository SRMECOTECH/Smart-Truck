"""
Build the pilferage hotspot investigation queue (Phase 2).

Runs the full derivation over the stop corpus that
scripts/backfill_stop_events.py produced:
    facility anchors -> masking -> DBSCAN -> scoring

Safe to re-run: clusters are a pure re-derivation and are rebuilt wholesale.
Investigator verdicts in gps_hotspot_labels are keyed on coordinates and are
never touched by a rebuild.

Usage:
  python scripts/build_hotspots.py                  # full rebuild
  python scripts/build_hotspots.py --no-masking     # re-cluster only (faster)
  python scripts/build_hotspots.py --top 20         # show more of the queue
  python scripts/build_hotspots.py --control        # negative control, see below

--control re-runs with masking disabled. The top of that list MUST be plants
and consignees. If it is not, stop extraction or anchoring is broken and
nothing downstream can be trusted.
"""

import sys
import argparse
import logging
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

from config.database import get_conn
from config.logging_config import setup_logging

setup_logging(service_name="build-hotspots")
logger = logging.getLogger(__name__)


def _print_queue(conn, top: int, include_low: bool, include_amenities: bool = False):
    from backend.app.services.tta_hotspot_clusters import list_hotspots
    res = list_hotspots(conn, limit=top, include_low_support=include_low,
                        include_amenities=include_amenities)
    k = res["kpis"]
    print("\n--- Investigation queue ---")
    print(f"  clusters: {k['clusters'] or 0}  "
          f"(low-support {k['low_support'] or 0}, "
          f"amenity-adjacent {k['amenity_adjacent'] or 0})   "
          f"stops clustered: {k['stops'] or 0}   top score: {k['top_score']}")
    print(f"\n{'score':>6} {'lat':>8} {'lon':>8} {'stop':>4} {'veh':>4} {'car':>4} "
          f"{'dwell':>5} {'nite':>5} {'iso_km':>6}  nearest node")
    for c in res["items"]:
        night = float(c["d_night_share"] or 0) * 100
        iso = (c["i_nearest_node_m"] or 0) / 1000
        flag = "!" if c["b_low_support"] else " "
        hint = f" [{c['s_amenity_hint']}]" if c.get("s_amenity_hint") else ""
        name = (c["s_nearest_node"] or "").encode("ascii", "replace").decode()
        print(f"{float(c['d_score']):>6.1f}{flag}{float(c['d_lat']):>8.3f} "
              f"{float(c['d_long']):>8.3f} {c['i_stops']:>4} {c['i_vehicles']:>4} "
              f"{c['i_carriers']:>4} {float(c['d_median_dwell_min'] or 0):>5.0f} "
              f"{night:>4.0f}% {iso:>6.1f}  "
              f"{name[:34]} ({c['i_nearest_node_m'] or 0}m){hint}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--top", type=int, default=15)
    ap.add_argument("--no-masking", action="store_true", help="re-cluster only")
    ap.add_argument("--include-low-support", action="store_true")
    ap.add_argument("--include-amenities", action="store_true",
                    help="show clusters next to fuel stops / dhabas / tolls")
    ap.add_argument("--control", action="store_true",
                    help="negative control: cluster WITHOUT masking")
    args = ap.parse_args()

    conn = get_conn()
    try:
        from backend.app.services.tta_hotspots import run_hotspot_schema
        from backend.app.services.tta_hotspot_clusters import refresh_clusters

        print(run_hotspot_schema(conn))

        if args.control:
            # Negative control: wipe the mask so every stop is a candidate.
            # Plants and consignees must dominate the result.
            with conn.cursor() as cur:
                cur.execute("UPDATE gps_stop_events SET s_place_class = 'unclassified'")
            conn.commit()
            print("\n*** NEGATIVE CONTROL: masking disabled — "
                  "plants/consignees SHOULD dominate ***")
            res = refresh_clusters(conn, run_masking=False)
        else:
            res = refresh_clusters(conn, run_masking=not args.no_masking)

        print(f"\ncandidates       : {res['candidates']:,}")
        print(f"baseline night   : {res['baseline_night_share']}")
        print(f"clusters         : {res['clusters']:,}")
        if "masking" in res:
            print(f"masking          : {res['masking']['classified']}")
        if "anchors" in res:
            print(f"facility anchors : {res['anchors']['anchors']}")
        print(f"weights          : {res['weights']}")

        _print_queue(conn, args.top, args.include_low_support or args.control,
                     args.include_amenities or args.control)

        if args.control:
            print("\nNOTE: stop classes are now all 'unclassified'. "
                  "Re-run without --control to restore the real queue.")
        return 0
    finally:
        conn.close()


if __name__ == "__main__":
    sys.exit(main())
