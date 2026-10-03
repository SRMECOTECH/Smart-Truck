"""
Standalone script to refresh all summary tables in MySQL.
Supports two modes:
  - Full refresh (default): DELETE + re-INSERT all summary data
  - Incremental refresh (--incremental): Only update drivers/routes/vehicles
    that have new trips since last refresh

Usage:
  python scripts/refresh_summaries.py              # Full refresh
  python scripts/refresh_summaries.py --incremental # Incremental (faster for large DBs)
"""

import sys
import argparse
import logging
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

from config.database import get_conn
from config.logging_config import setup_logging

setup_logging(service_name="refresh-summaries")
logger = logging.getLogger(__name__)


def refresh_full(conn):
    """Full refresh — delete all and re-insert."""
    from migrations.migrate_data import refresh_summaries
    refresh_summaries(conn)


def refresh_incremental(conn):
    """
    Incremental refresh — only update drivers/routes/vehicles that have
    new trips since the last summary refresh. Much faster for large DBs.
    """
    logger.info("Starting incremental summary refresh...")

    with conn.cursor() as cur:
        # Find the latest refresh timestamp across summary tables
        cur.execute("SELECT MAX(last_refreshed) AS lr FROM driver_summary")
        row = cur.fetchone()
        last_refreshed = row["lr"] if row and row["lr"] else "2000-01-01"
        logger.info(f"Last refresh: {last_refreshed}")

        # Find drivers with new trips since last refresh
        cur.execute("""
            SELECT DISTINCT driver_id FROM trips
            WHERE (dt_created > %s OR dt_updated > %s)
              AND driver_id IS NOT NULL
              AND trip_duration_minutes > 0
              AND eta_data_status = 'available'
        """, (last_refreshed, last_refreshed))
        changed_drivers = [r["driver_id"] for r in cur.fetchall()]
        logger.info(f"Drivers with new data: {len(changed_drivers)}")

        # Find routes with new trips
        cur.execute("""
            SELECT DISTINCT origin_id, destination_id FROM trips
            WHERE (dt_created > %s OR dt_updated > %s)
              AND origin_id IS NOT NULL AND destination_id IS NOT NULL
              AND trip_duration_minutes > 0
              AND eta_data_status = 'available'
        """, (last_refreshed, last_refreshed))
        changed_routes = cur.fetchall()
        logger.info(f"Routes with new data: {len(changed_routes)}")

        # Find vehicles with new trips
        cur.execute("""
            SELECT DISTINCT vehicle_id FROM trips
            WHERE (dt_created > %s OR dt_updated > %s)
              AND vehicle_id IS NOT NULL
              AND trip_duration_minutes > 0
              AND eta_data_status = 'available'
        """, (last_refreshed, last_refreshed))
        changed_vehicles = [r["vehicle_id"] for r in cur.fetchall()]
        logger.info(f"Vehicles with new data: {len(changed_vehicles)}")

    if not changed_drivers and not changed_routes and not changed_vehicles:
        logger.info("No new data since last refresh. Skipping.")
        return

    # The service rebuilds each touched entity's rollup (cnr_id=0) AND
    # per-consignor rows, plus route time patterns and the touched days of
    # daily_fleet_stats. The hand-rolled per-table refreshes this script used
    # to run re-inserted rollup rows only and wiped consignor-scoped data.
    from backend.app.services.data_migration import refresh_summaries_incremental
    with conn.cursor() as cur:
        cur.execute("""
            SELECT DISTINCT DATE(trip_start) AS d FROM trips
            WHERE (dt_created > %s OR dt_updated > %s) AND trip_start IS NOT NULL
        """, (last_refreshed, last_refreshed))
        changed_dates = [r["d"] for r in cur.fetchall()]
    refresh_summaries_incremental(conn, {
        "driver_ids": changed_drivers,
        "vehicle_ids": changed_vehicles,
        "routes": [(r["origin_id"], r["destination_id"]) for r in changed_routes],
        "dates": changed_dates,
    })
    conn.commit()

    # customer_summary has no consignor dimension; small enough to rebuild
    _refresh_customer_summary(conn)

    logger.info("Incremental refresh complete!")


def _refresh_customer_summary(conn):
    """Full refresh of customer summary table."""
    with conn.cursor() as cur:
        cur.execute("DELETE FROM customer_summary")
        cur.execute("""
            INSERT INTO customer_summary
            (customer_id, customer_name, total_trips, total_distance_km, avg_distance_km,
             avg_duration_min, eta_success_rate, unique_routes, unique_drivers, unique_vehicles,
             first_trip_date, last_trip_date, avg_trips_per_week)
            SELECT
                c.id,
                c.cne_name,
                COUNT(*),
                ROUND(SUM(t.trip_km), 2),
                ROUND(AVG(t.trip_km), 2),
                ROUND(AVG(t.trip_duration_minutes), 2),
                ROUND(SUM(CASE WHEN t.eta_met = 1 THEN 1 ELSE 0 END) / NULLIF(COUNT(t.eta_met), 0) * 100, 2),
                COUNT(DISTINCT CONCAT(t.origin_id, '-', t.destination_id)),
                COUNT(DISTINCT t.driver_id),
                COUNT(DISTINCT t.vehicle_id),
                MIN(DATE(t.trip_start)),
                MAX(DATE(t.trip_start)),
                ROUND(COUNT(*) / NULLIF(DATEDIFF(MAX(t.trip_start), MIN(t.trip_start)) / 7.0, 0), 2)
            FROM trips t
            JOIN customers c ON t.customer_id = c.id
            WHERE t.trip_duration_minutes IS NOT NULL
              AND t.trip_duration_minutes > 0
              AND t.eta_data_status = 'available'
            GROUP BY c.id, c.cne_name
        """)
    conn.commit()
    logger.info("  Customer summary refreshed")


def main():
    parser = argparse.ArgumentParser(description="Refresh summary tables")
    parser.add_argument("--incremental", "-i", action="store_true",
                        help="Incremental refresh (only changed entities)")
    args = parser.parse_args()

    conn = get_conn()
    try:
        if args.incremental:
            logger.info("Running INCREMENTAL summary refresh...")
            refresh_incremental(conn)
        else:
            logger.info("Running FULL summary refresh...")
            refresh_full(conn)
        logger.info("All summaries refreshed!")
    finally:
        conn.close()


if __name__ == "__main__":
    main()
