"""
Wipe the old database and rebuild it with this version's schema.

For upgrading a VM that still holds a previous version's data: instead of
migrating old rows (whose derived KPIs were computed by older rules), we start
clean and reload history from eTrans with initial_load. Steps:

  1. Refuse if another session of the app's DB user is connected. That means an
     old backend (or anything else) is still running and would keep writing
     while we drop tables. Stop it first.
  2. Back up the whole database (raw GPS pings excluded, like the nightly job)
     as backups/pre_clean_smart_truck_<ts>.sql.gz. The prefix keeps it out of
     the nightly rotation, so it is not deleted after 14 days.
  3. Drop every table, view and routine in DB_NAME (the database itself stays,
     so its grants stay too).
  4. Apply every migration (backend.app.core.bootstrap), same as a first boot.

--keep-geofences keeps geofences / geofence_purposes / geofence_purpose_types,
for fences someone imported or edited by hand. Everything else in those tables
(derived fences) is rebuilt from data anyway.

Run with the NEW image while the stack is stopped (deploy.sh --clean-db does
this for you):
    docker compose run --rm --no-deps -T backend \
        python scripts/clean_database.py --yes --confirm-db smart_truck
"""

import argparse
import logging
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

import pymysql  # noqa: E402

from config.settings import settings  # noqa: E402

logger = logging.getLogger("clean_database")

GEOFENCE_TABLES = ("geofences", "geofence_purposes", "geofence_purpose_types")


def _connect():
    return pymysql.connect(host=settings.DB_HOST, port=settings.DB_PORT,
                           user=settings.DB_USER, password=settings.DB_PASSWORD,
                           database=settings.DB_NAME, charset="utf8mb4",
                           autocommit=True, read_timeout=3600, write_timeout=3600)


def other_sessions(conn) -> list[tuple]:
    """Other connections of the same DB user (always visible to that user)."""
    with conn.cursor() as cur:
        cur.execute("SELECT ID, HOST, DB, COMMAND, TIME FROM information_schema.PROCESSLIST "
                    "WHERE USER = SUBSTRING_INDEX(CURRENT_USER(), '@', 1) "
                    "AND ID <> CONNECTION_ID()")
        return list(cur.fetchall())


def backup() -> Path:
    from backend.app.services.db_maintenance import run_backup
    r = run_backup()
    src = Path(settings.BACKUP_DIR) / r["backup_file"]
    dst = src.with_name("pre_clean_" + src.name)
    src.rename(dst)
    logger.info("Backup: %s (%.1f MB, excluded %s)", dst, r["size_mb"], r["excluded_tables"])
    return dst


def drop_everything(conn, keep: set[str]) -> dict:
    db = settings.DB_NAME
    with conn.cursor() as cur:
        cur.execute("SELECT TABLE_NAME, TABLE_TYPE FROM information_schema.TABLES "
                    "WHERE TABLE_SCHEMA = %s", (db,))
        objects = cur.fetchall()
        cur.execute("SELECT ROUTINE_NAME, ROUTINE_TYPE FROM information_schema.ROUTINES "
                    "WHERE ROUTINE_SCHEMA = %s", (db,))
        routines = cur.fetchall()

        cur.execute("SET FOREIGN_KEY_CHECKS = 0")
        dropped, kept = [], []
        try:
            for name, kind in objects:
                if name in keep:
                    kept.append(name)
                    continue
                what = "VIEW" if kind == "VIEW" else "TABLE"
                cur.execute(f"DROP {what} IF EXISTS `{db}`.`{name}`")
                dropped.append(name)
            for name, kind in routines:
                cur.execute(f"DROP {kind} IF EXISTS `{db}`.`{name}`")
        finally:
            cur.execute("SET FOREIGN_KEY_CHECKS = 1")
    logger.info("Dropped %d tables/views and %d routines; kept %s",
                len(dropped), len(routines), kept or "none")
    return {"dropped": len(dropped), "routines": len(routines), "kept": kept}


def rebuild_schema() -> dict:
    from backend.app.core.bootstrap import bootstrap_database
    settings.AUTO_MIGRATE = True   # the schema is the point of this run
    r = bootstrap_database()
    if r.get("status") != "ok":
        failed = [m for m in r.get("migrations", []) if "error" in m]
        raise RuntimeError(f"schema rebuild is {r.get('status')}: {failed}")
    return r


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    ap = argparse.ArgumentParser(description="Wipe the database and rebuild this version's schema.")
    ap.add_argument("--yes", action="store_true", help="required: confirms the wipe")
    ap.add_argument("--confirm-db", required=True, help="must equal DB_NAME, so the wrong database is never wiped")
    ap.add_argument("--keep-geofences", action="store_true", help="keep hand-made geofences")
    ap.add_argument("--no-backup", action="store_true", help="skip the backup (only if you made one yourself)")
    ap.add_argument("--ignore-sessions", action="store_true",
                    help="wipe even if other sessions of the DB user are connected")
    a = ap.parse_args()

    if not a.yes or a.confirm_db != settings.DB_NAME:
        print(f"Refusing: pass --yes --confirm-db {settings.DB_NAME} "
              f"(DB_HOST={settings.DB_HOST}, DB_NAME={settings.DB_NAME}).", file=sys.stderr)
        return 2

    from config.database import init_database
    init_database()        # a VM with no database yet: nothing to wipe, just build
    conn = _connect()
    try:
        others = other_sessions(conn)
        if others and not a.ignore_sessions:
            print("Refusing: other connections of this DB user are open, so an old app is "
                  "probably still running and would keep writing:", file=sys.stderr)
            for row in others:
                print(f"   id={row[0]} host={row[1]} db={row[2]} {row[3]} {row[4]}s", file=sys.stderr)
            print("Stop it (old containers / service), then re-run. "
                  "--ignore-sessions overrides.", file=sys.stderr)
            return 3

        if not a.no_backup:
            backup()
        keep = set(GEOFENCE_TABLES) if a.keep_geofences else set()
        drop_everything(conn, keep)
    finally:
        conn.close()

    rebuild_schema()
    logger.info("Database '%s' is clean and on the current schema. "
                "Next: load history with backend.app.services.initial_load.", settings.DB_NAME)
    return 0


if __name__ == "__main__":
    sys.exit(main())
