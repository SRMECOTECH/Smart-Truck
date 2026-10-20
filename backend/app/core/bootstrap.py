"""
Automatic database bootstrap — runs once on backend startup.

Goal: a fresh machine only needs an *empty* MySQL server. Starting the app
creates the `smart_truck` database (if missing) and every table/column, so the
first JSON upload to /api/v1/tta/upload works with no "table doesn't exist"
errors.

Every step is idempotent and safe to run on each boot:
  1. CREATE DATABASE IF NOT EXISTS               (config.database.init_database)
  2. migrations/schema.sql                        (legacy tables — CREATE IF NOT EXISTS)
  3. migrations/schema_tta.sql                    (TTA trips + GPS tables)
  4. migrations/add_consignor_dimension.sql       (cnr_id on summary tables)
  5. migrations/schema_plant_delay_cache.sql      (plant-delay + LLM insight cache)
  6. migrations/add_trip_closed_at.sql            (closure split off trips.trip_end)
  7. migrations/schema_hotspots.sql               (stop events + pilferage hotspots)
  8. migrations/schema_geofence.sql               (geofence master + fence-crossing metrics)
  9. migrations/schema_geofence_purposes.sql      (fence purposes + boundary versioning)
 10. migrations/widen_fence_role.sql              (s_role VARCHAR(12) -> VARCHAR(32))
 11. migrations/schema_trip_route.sql             (per-trip route trace, survives GPS purge)
 12. migrations/schema_route_suspicion.sql       (GPS silences + place grid for suspicious stops)
 13. migrations/schema_trip_legs.sql             (one row per delivery leg of a multi-drop trip)
 14. migrations/schema_trip_deliveries.sql       (legacy trips one row per delivery; summary delivery counts)
 15. migrations/schema_gps_trip_facts.sql        (per-trip GPS facts; KPIs never read raw pings)

Controlled by settings.AUTO_MIGRATE (env AUTO_MIGRATE, default on).
"""

import logging
from pathlib import Path

import pymysql

from config.database import get_connection, init_database
from config.settings import settings

logger = logging.getLogger(__name__)

MIGRATIONS_DIR = Path(settings.PROJECT_ROOT) / "migrations"

# MySQL error codes that mean "this statement was already applied on a previous
# boot" — safe to skip so the whole run stays idempotent.
_ALREADY_APPLIED = {
    1050,  # table already exists
    1060,  # duplicate column name (re-running an ADD COLUMN migration)
    1061,  # duplicate key name
    1068,  # multiple primary key defined (PK already reshaped)
    1091,  # can't DROP; column/key doesn't exist
    1826,  # duplicate foreign key constraint name
}


def _split_statements(sql: str) -> list[str]:
    """Strip full-line SQL comments and split into individual statements.

    The schema files hardcode `USE smart_truck;`. We drop those lines and rely
    on the connection's selected database instead, so DB_NAME is respected and
    tables never leak into a differently-named database.
    """
    lines = []
    for ln in sql.splitlines():
        s = ln.strip()
        if s.startswith("--"):
            continue
        if s.upper().startswith("USE "):
            continue
        lines.append(ln)
    return [s.strip() for s in "\n".join(lines).split(";") if s.strip()]


def _apply_sql_file(conn, filename: str) -> dict:
    """Execute every statement in a migration file, tolerating already-applied
    errors so re-running on a populated DB is a no-op."""
    path = MIGRATIONS_DIR / filename
    if not path.exists():
        logger.warning("Bootstrap: migration file missing, skipping: %s", path)
        return {"file": filename, "applied": 0, "skipped": 0, "missing": True}

    applied = skipped = 0
    with conn.cursor() as cur:
        for stmt in _split_statements(path.read_text(encoding="utf-8")):
            try:
                cur.execute(stmt)
                applied += 1
            except pymysql.err.OperationalError as e:
                if e.args and e.args[0] in _ALREADY_APPLIED:
                    skipped += 1
                    continue
                raise
    conn.commit()
    logger.info("Bootstrap: %s -> %d applied, %d already-present", filename, applied, skipped)
    return {"file": filename, "applied": applied, "skipped": skipped}


def bootstrap_database() -> dict:
    """Ensure the database and all tables exist. Idempotent; safe on every boot."""
    if not settings.AUTO_MIGRATE:
        logger.info("Bootstrap: AUTO_MIGRATE disabled, skipping schema setup.")
        return {"status": "disabled"}

    # 1. Create the database itself if the server is empty.
    init_database()

    # 2-4. Apply schema files (order matters: base tables before the ALTERs).
    conn = get_connection()
    try:
        results = [
            _apply_sql_file(conn, "schema.sql"),
            _apply_sql_file(conn, "schema_tta.sql"),
            _apply_sql_file(conn, "add_consignor_dimension.sql"),
            _apply_sql_file(conn, "schema_plant_delay_cache.sql"),
            _apply_sql_file(conn, "add_gps_ping_count.sql"),
            # Splits the administrative closure off trips.trip_end, which now
            # means the arrival only. Must be applied before any request is
            # served: /trips selects trip_closed_at.
            _apply_sql_file(conn, "add_trip_closed_at.sql"),
            # Denominator of driver_summary.eta_success_rate, so consumers can
            # tell "100% of 10" from "100% of the 2 we know about".
            _apply_sql_file(conn, "add_eta_known_count.sql"),
            # Pilferage-hotspot tables. Without this a fresh deploy would 500 on
            # GET /hotspots ("table doesn't exist") instead of returning an empty
            # queue — the extract/refresh endpoints create the schema themselves,
            # but a read must not depend on a write having run first.
            _apply_sql_file(conn, "schema_hotspots.sql"),
            # Geofence master + the fence-crossing metrics derived from it.
            # Must come after schema_tta.sql (FKs to tta_trips) and after
            # schema_hotspots.sql (the derive path seeds fences from
            # gps_facility_anchors). db_maintenance's purge guard reads
            # tta_trip_fence_metrics, so a boot that skipped this file would
            # make the purge refuse everything.
            _apply_sql_file(conn, "schema_geofence.sql"),
            # Fence PURPOSE as its own table, plus boundary versioning. Additive
            # only: s_role and uq_fence are untouched, so resolve_fence and every
            # existing metric keep working. Swapping the unique key is phase 1b and
            # collides on JAMSHEDPUR -- see
            # docs/superpowers/decisions/2026-09-05-geofence-model.md.
            _apply_sql_file(conn, "schema_geofence_purposes.sql"),
            # s_role is VARCHAR(12) and the purpose vocabulary it draws from is
            # VARCHAR(32); LOADING_PLANT is 13 characters and raises 1406 under
            # STRICT_TRANS_TABLES, or truncates silently without it. Pure
            # widening, after the purposes file that introduces the vocabulary.
            _apply_sql_file(conn, "widen_fence_role.sql"),
            # Trip scope (ZONAL/LOCAL) + the local feed's own columns. Must run
            # after schema_tta.sql. The DEFAULT marks every existing row as
            # ZONAL as it applies, so no backfill step exists to be skipped.
            _apply_sql_file(conn, "add_trip_scope.sql"),
            # trips.trip_scope: local trips are mirrored into `trips` too; every
            # reader filters through core.sql.trips_from() (ZONAL by default).
            _apply_sql_file(conn, "add_trips_scope.sql"),
            # Per-trip route trace for Route Analysis. db_maintenance's purge
            # guard reads it, so like schema_geofence.sql it must exist on boot.
            _apply_sql_file(conn, "schema_trip_route.sql"),
            # GPS silences + the place grid behind the suspicious-stop rule.
            _apply_sql_file(conn, "schema_route_suspicion.sql"),
            # One row per delivery leg; the trip tables keep one leg per trip number.
            _apply_sql_file(conn, "schema_trip_legs.sql"),
            # Legacy `trips` one row per delivery: trip_no / trip_key + the
            # summaries' delivery counts. After schema_tta.sql (joins tta_trips).
            _apply_sql_file(conn, "schema_trip_deliveries.sql"),
            # Per-trip GPS facts: every GPS KPI reads these, never raw pings,
            # so pings can be purged after GPS_RETENTION_DAYS.
            _apply_sql_file(conn, "schema_gps_trip_facts.sql"),
        ]
    finally:
        conn.close()

    logger.info("Bootstrap: database '%s' ready.", settings.DB_NAME)
    return {"status": "ok", "database": settings.DB_NAME, "migrations": results}
