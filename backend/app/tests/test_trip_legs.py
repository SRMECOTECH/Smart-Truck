"""Each provider row of a multi-drop trip lands as its own tta_trip_legs row."""
from backend.app.services import tta_ingestion as ti


class FakeCursor:
    def __init__(self):
        self.calls = []

    def execute(self, sql, args=None):
        self.calls.append((sql, args))


def _row(seq, consignee, ata):
    return {"trip_no": "30158779", "trip_seq": str(seq), "consignee": consignee, "destination": "BANGALORE CITY",
            "ata": ata, "transit_time": "2 Days 21:42", "detention": "14:56", "distance_travelled": "886.67",
            "delivery_status": "On Time", "dept_date": "04-10-2026 08:00:00", "transporter": "X"}


def test_every_leg_is_upserted_with_its_own_seq_and_consignee():
    cur = FakeCursor()
    for seq, cne, ata in ((2, "TATA STEEL LIMITED", "06-10-2026 23:08:29"), (1, "TT STEEL SERVICE", "07-10-2026 16:42:29")):
        raw = _row(seq, cne, ata)
        t = ti.map_trip_row(raw)
        ti._upsert_leg(cur, t, ti.map_metrics_row(raw, t["i_trip_no"]))
    assert len(cur.calls) == 2
    for sql, args in cur.calls:
        assert sql.startswith("INSERT INTO tta_trip_legs") and "ON DUPLICATE KEY UPDATE" in sql
    cols = [c.strip() for c in cur.calls[0][0].split("(", 1)[1].split(")", 1)[0].split(",")]
    rows = [dict(zip(cols, a)) for _, a in cur.calls]
    assert [(r["i_trip_seq"], r["s_cne_name"]) for r in rows] == [(2, "TATA STEEL LIMITED"), (1, "TT STEEL SERVICE")]
    assert all(r["i_trip_no"] == 30158779 for r in rows)


def test_a_failed_leg_fails_its_record():
    """Changed 2026-10-23: a leg that cannot be stored used to be swallowed with a
    log line, leaving a trip with no delivery row (a silent KPI gap). It now
    raises, so ingest_blocks rolls the record back and lists it as missing."""
    import pytest

    class Boom(FakeCursor):
        def execute(self, sql, args=None):
            raise RuntimeError("table missing")
    raw = _row(1, "A", "06-10-2026 23:08:29")
    t = ti.map_trip_row(raw)
    with pytest.raises(RuntimeError):
        ti._upsert_leg(Boom(), t, ti.map_metrics_row(raw, t["i_trip_no"]))


class _Cur:
    """Enough of a pymysql cursor for ingest_blocks; the leg insert of trip
    102 fails the way a bad value would."""
    def __init__(self, conn):
        self.conn = conn

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def execute(self, sql, args=None):
        if sql.startswith("INSERT INTO tta_trip_legs") and args and 102 in args:
            raise ValueError("Incorrect datetime value")
        self.conn.statements.append(sql)
        return 1

    def executemany(self, sql, rows):
        return len(rows)

    def fetchone(self):
        return None

    def fetchall(self):
        return []


class _Conn:
    def __init__(self):
        self.statements, self.commits, self.rollbacks = [], 0, 0

    def cursor(self):
        return _Cur(self)

    def commit(self):
        self.commits += 1

    def rollback(self):
        self.rollbacks += 1


def test_one_bad_record_is_rolled_back_and_listed_the_rest_are_stored():
    """One record that cannot be stored no longer fails the batch (and with it
    every run over that window): it is rolled back and reported in failed_keys
    for the run's reconciliation; the next record is stored."""
    good, bad = _row(1, "A", "06-10-2026 23:08:29"), _row(1, "B", "06-10-2026 23:08:29")
    good["trip_no"], bad["trip_no"] = "101", "102"
    conn = _Conn()
    out = ti.ingest_blocks(conn, [{"vehicle": "V1", "trip": bad, "gps": []},
                                  {"vehicle": "V2", "trip": good, "gps": []}],
                           refresh_waypoint_registry=False)
    assert out["trips_upserted"] == 1
    assert list(out["failed_keys"]) == [(102, 1)]
    reason, error = out["failed_keys"][(102, 1)]
    assert reason == "ingest error" and "Incorrect datetime value" in error
    assert conn.rollbacks >= 1 and conn.commits >= 1


def _ingest_with_leg_error(monkeypatch, exc):
    good, bad = _row(1, "A", "06-10-2026 23:08:29"), _row(1, "B", "06-10-2026 23:08:29")
    good["trip_no"], bad["trip_no"] = "101", "102"

    def execute(self, sql, args=None):
        if sql.startswith("INSERT INTO tta_trip_legs") and args and 102 in args:
            raise exc
        self.conn.statements.append(sql)
        return 1
    monkeypatch.setattr(_Cur, "execute", execute)
    return ti.ingest_blocks(_Conn(), [{"vehicle": "V1", "trip": bad, "gps": []},
                                      {"vehicle": "V2", "trip": good, "gps": []}],
                            refresh_waypoint_registry=False)


def test_a_bad_value_error_from_mysql_fails_only_that_record(monkeypatch):
    """1292 'Incorrect datetime value' arrives as pymysql OperationalError; it
    used to fail the whole run, every run, freezing the feed (review 2026-10-23)."""
    import pymysql
    out = _ingest_with_leg_error(monkeypatch, pymysql.err.OperationalError(1292, "Incorrect datetime value"))
    assert out["trips_upserted"] == 1 and list(out["failed_keys"]) == [(102, 1)]


def test_a_lost_connection_fails_the_run(monkeypatch):
    import pymysql
    import pytest
    with pytest.raises(pymysql.err.OperationalError):
        _ingest_with_leg_error(monkeypatch, pymysql.err.OperationalError(2013, "Lost connection"))
