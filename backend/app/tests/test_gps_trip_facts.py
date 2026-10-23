"""Per-trip GPS facts: every GPS KPI is built from these, never raw pings, so
pings can be archived and purged after GPS_RETENTION_DAYS (2026-10-20)."""
from datetime import datetime, timedelta

import pytest

from backend.app.services import db_maintenance
from backend.app.services.driver_insights import trip_alerts


def _ping(t0, minute, speed, moving=True, wpnt="RANCHI"):
    return {"dt_message": t0 + timedelta(minutes=minute), "i_speed": speed,
            "is_moving": moving, "i_dist": 100, "s_wpnt1": wpnt}


class TestTripAlerts:
    """The per-trip rule set, run at ingest and saved to gps_trip_alerts."""
    t0 = datetime(2026, 10, 1, 10, 0)

    def test_sustained_overspeed_is_one_alert(self):
        ps = [_ping(self.t0, m, 70) for m in range(5)] + [_ping(self.t0, 6, 40)]
        a = trip_alerts(1, ps)
        assert [x["alert_type"] for x in a] == ["overspeed"]
        assert a[0]["severity"] == "warning" and a[0]["metadata"]["peak_kph"] == 70

    def test_long_stop_is_flagged(self):
        ps = [_ping(self.t0, 0, 30)] + [_ping(self.t0, m, 0, moving=False) for m in range(1, 200, 10)] \
            + [_ping(self.t0, 205, 30)]
        assert "long_stop" in {x["alert_type"] for x in trip_alerts(1, ps)}

    def test_clean_trip_has_no_alerts(self):
        assert trip_alerts(1, [_ping(self.t0, m, 40) for m in range(0, 60, 5)]) == []


def test_purge_waits_for_gps_facts():
    """A trip's pings may go only once its KPI facts are saved."""
    assert "gps_trip_summary" in db_maintenance.FENCE_GUARD_SQL


def test_purge_is_scheduled_with_any_feed(monkeypatch):
    from backend.app.core import scheduler as sc

    class _Fake:
        def __init__(self):
            self.jobs = {}

        def add_job(self, fn, trigger, id, **kw):  # noqa: A002
            self.jobs[id] = fn

        def get_job(self, jid):
            return self.jobs.get(jid)

        def remove_job(self, jid):
            self.jobs.pop(jid, None)

    fake = _Fake()
    monkeypatch.setattr(sc, "_ensure_scheduler", lambda: fake)
    monkeypatch.setattr(sc, "_local_cfg", lambda: {"enabled": True, "paused": False, "interval_minutes": 15})
    monkeypatch.setattr(type(sc.settings), "TMS_LOCAL_SYNC_READY", property(lambda s: True))
    sc.apply_config(False, 30)
    assert sc.PURGE_JOB_ID in fake.jobs


@pytest.fixture(scope="module")
def conn(db_available):
    from backend.app.core.database import get_connection
    c = get_connection(read_timeout=3600, write_timeout=3600)
    yield c
    c.close()


def test_rederiving_a_trip_never_double_counts(conn):
    from backend.app.services.gps_trip_facts import derive_trip_facts
    with conn.cursor() as cur:
        cur.execute("SELECT i_trip_no FROM tta_trip_gps LIMIT 1")
        row = cur.fetchone()
    if not row:
        pytest.skip("no raw pings stored")
    t = row["i_trip_no"]

    def snap():
        with conn.cursor() as cur:
            cur.execute("SELECT COUNT(*) n, SUM(i_pings) p FROM gps_trip_waypoint_hour WHERE i_trip_no=%s", (t,))
            return cur.fetchone()
    derive_trip_facts(conn, [t])
    first = snap()
    derive_trip_facts(conn, [t])
    assert snap() == first
    with conn.cursor() as cur:
        cur.execute("SELECT COUNT(*) n FROM tta_trip_gps WHERE i_trip_no=%s", (t,))
        assert int(first["p"]) == cur.fetchone()["n"], "facts must account for every ping"
