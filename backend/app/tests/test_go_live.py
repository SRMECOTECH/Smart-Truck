"""Go-live hardening (2026-10): GPS-gap repair, initial load resume, migration
isolation, data-freshness status page."""
from datetime import date, datetime, timedelta

from backend.app.services import tta_api_sync as zs


def _trip(no, vehicle="JH05AB1234", ata="18-10-2026 10:00:00"):
    return {"trip_no": no, "vehicle_no": vehicle, "booking_date": "17-10-2026 08:00:00", "ata": ata}


def _run_recheck(monkeypatch, feed, known, no_gps):
    ingested = []
    monkeypatch.setattr(zs, "stored_legs", lambda conn, keys: set(known) & set(keys))
    monkeypatch.setattr(zs, "changed_legs", lambda conn, trips: set())
    monkeypatch.setattr(zs, "gps_missing", lambda conn, ids: set(no_gps) & set(ids))
    monkeypatch.setattr(zs, "ingest_and_derive", lambda conn, blocks, totals: ingested.extend(blocks))
    build = lambda trips: ([{"vehicle": t["vehicle_no"], "trip": t, "gps": [1]} for t in trips], [])
    res = zs.recheck_late_closures(None, [(datetime(2026, 10, 17),) * 2], lambda s, u: list(feed),
                                   build, zs._new_totals(), has_gps_window=zs.zonal_gps_window_ok)
    return res, [b["trip"]["trip_no"] for b in ingested]


class TestGpsGapRepair:
    def test_stored_trip_without_pings_is_refetched(self, monkeypatch):
        res, ingested = _run_recheck(monkeypatch, [_trip(1), _trip(2)], known={(1, 1), (2, 1)}, no_gps={2})
        assert ingested == [2] and res["recheck_updated"] == 1

    def test_no_window_means_no_retry(self, monkeypatch):
        """No arrival/close and no vehicle: nothing could be fetched, so don't ask every run."""
        t = _trip(3, vehicle=None, ata=None)
        _, ingested = _run_recheck(monkeypatch, [t], known={(3, 1)}, no_gps={3})
        assert ingested == []


class TestInitialLoad:
    def test_resumes_after_last_done_day_and_waits_when_busy(self, monkeypatch):
        from backend.app.services import initial_load as il
        calls, saved = [], {}
        busy = {"n": 1}

        def run_day(feed, day):
            if busy["n"]:
                busy["n"] -= 1
                return {"status": "already_running"}
            calls.append((feed, day))
            return {"status": "ok", "trips_upserted": 5}
        monkeypatch.setattr(il, "_run_day", run_day)
        monkeypatch.setattr(il, "_get_cursor", lambda f: date(2026, 10, 18))
        monkeypatch.setattr(il, "_set_cursor", lambda f, d, r: saved.__setitem__(f, d))
        monkeypatch.setattr(il, "_get_failed", lambda f: [])
        monkeypatch.setattr(il, "_set_failed", lambda f, days: None)
        monkeypatch.setattr(il.time, "sleep", lambda s: None)
        monkeypatch.setattr("backend.app.services.tta_api_sync.run_waypoint_refresh",
                            lambda: {"status": "ok"})
        out = il.load(5, feeds=("zonal",), until=date(2026, 10, 20))
        assert calls == [("zonal", date(2026, 10, 19)), ("zonal", date(2026, 10, 20))]
        assert saved["zonal"] == date(2026, 10, 20) and out["zonal"]["failed_days"] == []


    def test_a_failed_day_is_retried_on_the_next_run(self, monkeypatch):
        """Found 2026-10-21: a day that failed every retry advanced the cursor, so
        re-running the command never loaded it again."""
        from backend.app.services import initial_load as il
        store = {"cursor": None, "failed": []}
        bad = {date(2026, 10, 19)}
        calls = []

        def run_day(feed, day):
            calls.append(day)
            return {"status": "error"} if day in bad else {"status": "ok"}
        monkeypatch.setattr(il, "_run_day", run_day)
        monkeypatch.setattr(il, "_get_cursor", lambda f: store["cursor"])
        monkeypatch.setattr(il, "_set_cursor", lambda f, d, r: store.__setitem__("cursor", d))
        monkeypatch.setattr(il, "_get_failed", lambda f: list(store["failed"]))
        monkeypatch.setattr(il, "_set_failed", lambda f, days: store.__setitem__("failed", sorted(days)))
        monkeypatch.setattr(il.time, "sleep", lambda s: None)
        monkeypatch.setattr("backend.app.services.tta_api_sync.run_waypoint_refresh",
                            lambda: {"status": "ok"})

        out = il.load(3, feeds=("zonal",), until=date(2026, 10, 20))
        assert out["zonal"]["failed_days"] == ["2026-10-19"]
        assert store["cursor"] == date(2026, 10, 20)

        bad.clear(); calls.clear()                      # eTrans is back
        out = il.load(3, feeds=("zonal",), until=date(2026, 10, 20))
        assert calls == [date(2026, 10, 19)], "only the failed day is re-run"
        assert out["zonal"]["failed_days"] == [] and store["failed"] == []

def test_one_failing_migration_does_not_stop_the_rest(monkeypatch):
    from backend.app.core import bootstrap as b
    applied = []

    def fake_apply(conn, f):
        if f == "schema_hotspots.sql":
            raise RuntimeError("boom")
        applied.append(f)
        return {"file": f}

    class _C:
        def rollback(self): pass
        def close(self): pass
    monkeypatch.setattr(b, "_apply_sql_file", fake_apply)
    monkeypatch.setattr(b, "init_database", lambda: None)
    monkeypatch.setattr(b, "get_connection", lambda **k: _C())
    monkeypatch.setattr(type(b.settings), "AUTO_MIGRATE", True)
    r = b.bootstrap_database()
    assert r["status"] == "partial"
    assert "schema_gps_trip_facts.sql" in applied, "later files must still apply"
    assert b.BOOTSTRAP_STATE["failed"][0]["file"] == "schema_hotspots.sql"
    b.BOOTSTRAP_STATE.update({"status": "ok", "failed": []})


class TestFeedState:
    class _Cur:
        def __init__(self, wm, runs):
            self.wm, self.runs, self.last = wm, runs, None

        def execute(self, sql, params=None):
            self.last = sql

        def fetchone(self):
            return {"s_value": '{"last_synced": "%s"}' % self.wm} if self.wm else None

        def fetchall(self):
            return self.runs

    def _state(self, wm_age_min, runs, enabled=True):
        from backend.app.api.health import _feed
        now = datetime(2026, 10, 20, 12, 0)
        wm = (now - timedelta(minutes=wm_age_min)).isoformat() if wm_age_min is not None else None
        return _feed(self._Cur(wm, runs), "ZONAL", "k", enabled, 60, now)["state"]

    def test_ok_stale_failing_off(self):
        ok_run = [{"status": "ok", "finished_at": None, "error": None, "gps_failed": 0}]
        err = {"status": "error", "finished_at": None, "error": "x", "gps_failed": 0}
        assert self._state(30, ok_run) == "ok"
        assert self._state(200, ok_run) == "stale"          # > 3 x 60 min
        assert self._state(None, []) == "stale"             # never synced
        assert self._state(30, [err, err]) == "failing"
        assert self._state(30, [err]) == "ok"               # one blip is not failing
        assert self._state(30, ok_run, enabled=False) == "off"


def test_syncs_first_run_minutes_after_boot_not_an_interval_later(monkeypatch):
    """Found in the staging rehearsal (2026-10-20): interval jobs first fired one
    full interval after boot, so every deploy froze zonal data for an hour."""
    from datetime import timezone
    from backend.app.core import scheduler as sc
    added = {}

    class Fake:
        def add_job(self, fn, trigger, id, **kw):  # noqa: A002
            added[id] = kw
        def get_job(self, jid):
            return None
        def remove_job(self, jid):
            pass

    monkeypatch.setattr(sc, "_ensure_scheduler", lambda: Fake())
    monkeypatch.setattr(sc, "_local_cfg", lambda: {"enabled": True, "paused": False, "interval_minutes": 15})
    monkeypatch.setattr(type(sc.settings), "TMS_LOCAL_SYNC_READY", property(lambda s: True))
    sc.apply_config(True, 60)
    now = datetime.now(timezone.utc)
    zonal, local = added[sc.JOB_ID]["next_run_time"], added[sc.LOCAL_JOB_ID]["next_run_time"]
    assert zonal and zonal - now < timedelta(minutes=10)
    assert local and local - now < timedelta(minutes=10)
    assert zonal != local, "staggered so they don't meet at the sync lock"
    # APScheduler's 1 s default grace silently dropped late ticks in staging.
    for jid, kw in added.items():
        assert (kw.get("misfire_grace_time") or 0) >= 60, f"{jid}: a late tick must still run"


def test_backup_dump_is_restorable_with_the_mysql_client():
    """The image's mysqldump is MariaDB's; its output did not restore into MySQL 8
    (found 2026-10-21): sandbox line, values for generated columns, view DEFINER."""
    from backend.app.services.db_maintenance import mysql_compat
    dump = [rb"/*M!999999\- enable the sandbox mode */ " + b"\n",
            b"CREATE TABLE `trips` (\n",
            b"  `trip_no` bigint DEFAULT NULL,\n",
            b"  `trip_key` varchar(64) GENERATED ALWAYS AS (coalesce(`trip_no`,`x`)) STORED,\n",
            b"  PRIMARY KEY (`id`)\n",
            b"INSERT INTO `trips` VALUES (1,'1');\n",
            b"/*!50013 DEFINER=`someone`@`%` SQL SECURITY DEFINER */\n"]
    out = b"".join(mysql_compat(iter(dump))).decode()
    assert "M!999999" not in out and "DEFINER=" not in out
    assert "  `trip_key` varchar(64) DEFAULT NULL,\n" in out
    assert out.rstrip().endswith("ALTER TABLE `trips` MODIFY `trip_key` varchar(64) "
                                 "GENERATED ALWAYS AS (coalesce(`trip_no`,`x`)) STORED;")


def test_backup_filter_keeps_the_comma_on_windows_line_endings():
    """mysqldump.exe writes CRLF; the filter dropped the comma after trip_key (2026-10-22)."""
    from backend.app.services.db_maintenance import mysql_compat
    dump = [b"CREATE TABLE `trips` (\r\n",
            b"  `trip_key` varchar(64) GENERATED ALWAYS AS (coalesce(`a`,`b`)) STORED,\r\n",
            b"  KEY `k` (`trip_key`)\r\n"]
    out = b"".join(mysql_compat(iter(dump)))
    assert b"  `trip_key` varchar(64) DEFAULT NULL,\r\n" in out
    assert out.rstrip().endswith(b"GENERATED ALWAYS AS (coalesce(`a`,`b`)) STORED;")


def test_maintenance_times_are_ist_and_configurable():
    from datetime import datetime
    from zoneinfo import ZoneInfo
    from backend.app.core.scheduler import _daily_ist
    t = _daily_ist("02:30")
    nxt = t.get_next_fire_time(None, datetime(2026, 10, 22, 12, 0, tzinfo=ZoneInfo("Asia/Kolkata")))
    assert (nxt.hour, nxt.minute) == (2, 30) and nxt.utcoffset().total_seconds() == 19800
