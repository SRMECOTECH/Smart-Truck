"""Trip scope column: the ZONAL/LOCAL dimension every KPI filters on.

The migration's DEFAULT is load-bearing — it is what marks the pre-existing
zonal trips, so there is no separate backfill step that could be skipped.
"""
import pytest

from backend.app.core.database import get_connection

TRIP_COLS = ["s_trip_scope", "s_load_plant", "s_load_plant_code",
             "s_dest_node_code", "s_cne_code", "i_ext_geo_id"]


@pytest.fixture
def conn(db_available):
    c = get_connection()
    yield c
    c.close()


def _columns(conn, table):
    with conn.cursor() as cur:
        cur.execute(
            "SELECT COLUMN_NAME, COLUMN_DEFAULT, IS_NULLABLE, DATA_TYPE "
            "FROM information_schema.COLUMNS "
            "WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = %s", (table,))
        return {r["COLUMN_NAME"]: r for r in cur.fetchall()}


def test_trip_scope_columns_exist(conn):
    cols = _columns(conn, "tta_trips")
    for name in TRIP_COLS:
        assert name in cols, f"{name} missing from tta_trips"


def test_ship_to_address_exists(conn):
    assert "s_ship_to_address" in _columns(conn, "tta_trip_metrics")


def test_scope_defaults_to_zonal_and_is_not_null(conn):
    col = _columns(conn, "tta_trips")["s_trip_scope"]
    assert col["IS_NULLABLE"] == "NO"
    assert col["COLUMN_DEFAULT"] == "ZONAL"


def test_every_existing_trip_is_marked(conn):
    """No row may be left without a scope — an unscoped row would vanish from
    every scope-filtered KPI without appearing in either bucket."""
    with conn.cursor() as cur:
        cur.execute("SELECT COUNT(*) n FROM tta_trips WHERE s_trip_scope IS NULL "
                    "OR s_trip_scope NOT IN ('ZONAL','LOCAL')")
        assert cur.fetchone()["n"] == 0


def test_scope_index_exists(conn):
    with conn.cursor() as cur:
        cur.execute("SHOW INDEX FROM tta_trips WHERE Key_name = 'idx_tta_trips_scope'")
        assert cur.fetchall(), "idx_tta_trips_scope missing"


def test_migration_is_idempotent(conn):
    """bootstrap swallows duplicate-column/-key errnos, so a second apply is a
    no-op. Re-running the whole file must not raise."""
    from backend.app.core.bootstrap import _apply_sql_file
    _apply_sql_file(conn, "add_trip_scope.sql")
    _apply_sql_file(conn, "add_trip_scope.sql")
