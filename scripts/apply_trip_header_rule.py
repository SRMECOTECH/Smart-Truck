"""
Re-derive every multi-drop trip's header from its delivery legs.

Run after changing TRIP_HEADER_BOOKING / TRIP_HEADER_CLOSE in .env (and
restarting the backend), so trips already stored follow the new rule too.
New syncs apply the rule on their own.

Legs stored before 2026-10-18 have no per-delivery booking time / close
reason; their header values are kept as they are (never set to NULL). To give
them per-delivery values, re-run the zonal backfill for their dates first.

Usage:
  python scripts/apply_trip_header_rule.py            # apply
  python scripts/apply_trip_header_rule.py --dry-run  # count only
"""

import argparse
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

from config.database import get_connection
from config.settings import settings
from backend.app.services.tta_ingestion import apply_trip_header_rule


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[1])
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()

    conn = get_connection()
    with conn.cursor() as cur:
        cur.execute("SELECT i_trip_no FROM tta_trip_legs GROUP BY i_trip_no HAVING COUNT(*) > 1")
        trips = [r["i_trip_no"] for r in cur.fetchall()]
        print(f"rule: booking={settings.TRIP_HEADER_BOOKING} close={settings.TRIP_HEADER_CLOSE}; "
              f"{len(trips)} multi-drop trip(s)")
        if a.dry_run:
            return
        for t in trips:
            apply_trip_header_rule(cur, t)
    conn.commit()
    print(f"applied to {len(trips)} trip(s)")


if __name__ == "__main__":
    main()
