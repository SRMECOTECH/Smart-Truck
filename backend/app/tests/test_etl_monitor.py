"""ETL Monitor (2026-10-23): stop / force stop, retries, reconciliation,
history-load fixes, pause. No database needed."""
from datetime import date

import pytest
import requests

from backend.app.services import etl_control
from backend.app.services.etl_control import StopRequested


@pytest.fixture(autouse=True)
def _clean_control():
    etl_control.end()
    yield
    etl_control.end()


# ---- Stop / Force stop ------------------------------------------------------

def test_stop_lands_at_the_batch_boundary_force_also_before_each_call():
    etl_control.begin("ZONAL", "sync", "manual")
    assert etl_control.request_stop("ZONAL") is True
    etl_control.check_force()                     # plain Stop: eTrans calls carry on
    with pytest.raises(StopRequested) as e:
        etl_control.checkpoint()                  # ...and the run ends after its batch
    assert e.value.force is False

    etl_control.request_stop("ZONAL", force=True)
    with pytest.raises(StopRequested) as e:
        etl_control.check_force()                 # Force: before the next eTrans call
    assert e.value.force is True


def test_stop_only_reaches_the_feed_that_is_running():
    assert etl_control.request_stop("ZONAL") is False          # nothing running
    etl_control.begin("LOCAL", "sync", "scheduled")
    assert etl_control.request_stop("ZONAL") is False          # other feed
    assert etl_control.request_stop("LOCAL") is True
    etl_control.end()
    etl_control.checkpoint()                                   # a new run starts clean


# ---- eTrans retries ---------------------------------------------------------

class _Resp:
    def __init__(self, code, headers=None):
        self.status_code, self.headers = code, headers or {}


def _http_error(code, headers=None):
    return requests.HTTPError(f"{code}", response=_Resp(code, headers))


def test_trip_list_call_retries_429_and_5xx_then_succeeds(monkeypatch):
    from backend.app.services import tta_api_sync as zs
    calls, waits = [], []

    def fake(method, url, kind="api", **kw):
        calls.append(1)
        if len(calls) == 1:
            raise _http_error(429, {"Retry-After": "7"})
        if len(calls) == 2:
            raise _http_error(503)
        return [{"trip_no": 1}]
    monkeypatch.setattr(zs, "_request", fake)
    monkeypatch.setattr(zs.etl_control, "sleep", waits.append)
    monkeypatch.setattr(type(zs.settings), "TMS_TRIP_RETRIES", 4)
    assert zs._request_retrying("POST", "u", kind="trips") == [{"trip_no": 1}]
    assert waits == [7.0, 15.0]                   # eTrans' Retry-After, then back-off


def test_a_client_error_is_not_retried(monkeypatch):
    from backend.app.services import tta_api_sync as zs
    calls = []

    def fake(*a, **k):
        calls.append(1)
        raise _http_error(400)
    monkeypatch.setattr(zs, "_request", fake)
    with pytest.raises(requests.HTTPError):
        zs._request_retrying("POST", "u")
    assert len(calls) == 1


def test_force_stop_interrupts_a_retry_wait(monkeypatch):
    from backend.app.services import tta_api_sync as zs

    def fake(*a, **k):
        raise requests.ConnectionError("reset")
    monkeypatch.setattr(zs, "_request", fake)
    etl_control.begin("ZONAL", "sync", "manual")
    etl_control.request_stop("ZONAL", force=True)
    with pytest.raises(StopRequested):
        zs._request_retrying("POST", "u")


# ---- Reconciliation ---------------------------------------------------------

def test_every_upstream_record_is_stored_or_listed_with_its_reason(monkeypatch):
    from backend.app.services import etl_reconcile as er
    listed, resolved = [], []
    # Trip 3 is stored, but as the OTHER feed's leg: stored_in_scope (this
    # feed only) does not return it, so the scope conflict is listed.
    monkeypatch.setattr(er, "stored_in_scope", lambda conn, scope, keys: {(1, 1), (2, 1)} & set(keys))
    monkeypatch.setattr(er, "record_missing", lambda conn, scope, rows: listed.extend(rows))
    monkeypatch.setattr(er, "resolve_keys", lambda conn, scope, keys: resolved.extend(keys) or 0)

    rec = er.RunRecon("ZONAL")
    rec.seen([{"trip_no": "1"}, {"trip_no": "2"}, {"trip_no": "2"},     # 2 sent twice
              {"trip_no": "3"}, {"trip_no": "4", "trip_seq": "2.0"}, {"vehicle_no": "X"}])
    rec.bad_record({"trip_no": "5"}, "could not read record", "ValueError: bad date")
    out = rec.finish(None, failed={(3, 1): ("scope conflict", "LOCAL stored")})

    assert out["upstream_records"] == 7 and out["upstream_legs"] == 4 and out["duplicates"] == 1
    assert out["stored_records"] == 2 and out["missing_records"] == 4
    assert out["missing_by_reason"] == {"scope conflict": 1, "not stored": 1,
                                        er.NO_KEY_REASON: 1, "could not read record": 1}
    keyed = {k: reason for k, _, reason, _ in listed if k}
    assert keyed == {(3, 1): "scope conflict", (4, 2): "not stored"}     # "2.0" read as seq 2
    # An unreadable record is listed WITHOUT a key, so Retry never stores the
    # raw (unnormalised) record - a raw local record would land as ZONAL.
    assert [k for k, _, reason, _ in listed if reason == "could not read record"] == [None]
    assert sorted(resolved) == [(1, 1), (2, 1)]


def test_a_failed_update_of_a_stored_leg_is_listed(monkeypatch):
    """The leg exists from an earlier load, but this run's update failed."""
    from backend.app.services import etl_reconcile as er
    listed = []
    monkeypatch.setattr(er, "stored_in_scope", lambda conn, scope, keys: set(keys))
    monkeypatch.setattr(er, "record_missing", lambda conn, scope, rows: listed.extend(rows))
    monkeypatch.setattr(er, "resolve_keys", lambda conn, scope, keys: 0)
    rec = er.RunRecon("LOCAL")
    rec.seen([{"trip_no": "7"}, {"trip_no": "8"}])
    out = rec.finish(None, failed={(8, 1): ("ingest error", "OperationalError: (1292, ...)")})
    assert out["stored_records"] == 1 and out["missing_records"] == 1
    assert [(k, r) for k, _, r, _ in listed] == [((8, 1), "ingest error")]


def test_reconciliation_failure_never_fails_the_run(monkeypatch):
    from backend.app.services import etl_reconcile as er

    def boom(*a, **k):
        raise RuntimeError("Table 'etl_missing_records' doesn't exist")
    monkeypatch.setattr(er, "stored_in_scope", lambda conn, scope, keys: set())
    monkeypatch.setattr(er, "record_missing", boom)

    class Conn:
        def rollback(self):
            pass
    rec = er.RunRecon("ZONAL")
    rec.seen([{"trip_no": "1"}])
    out = rec.finish(Conn())
    assert "reconciliation failed" in out["error"] and out["upstream_records"] == 1


def test_daily_check_fails_on_an_extra_trip_not_only_a_missing_one(monkeypatch):
    """The day's count must equal eTrans's both ways: a delivery the app holds
    for that day that eTrans did not return is a mismatch too."""
    from backend.app.services import etl_reconcile as er
    saved = {}
    monkeypatch.setattr(er, "_fetch_day", lambda conn, scope, day, recon: recon.seen([{"trip_no": "1"}]))
    monkeypatch.setattr(er, "stored_in_scope", lambda conn, scope, keys: set(keys))
    monkeypatch.setattr(er, "record_missing", lambda *a: None)
    monkeypatch.setattr(er, "resolve_keys", lambda *a: 0)
    monkeypatch.setattr(er, "_save_day", lambda conn, scope, day, r: saved.update(r))
    monkeypatch.setattr(er, "log_event", lambda *a, **k: None)

    monkeypatch.setattr(er, "_app_legs", lambda conn, scope, day: {(1, 1)})
    assert er.reconcile_day(None, "LOCAL", date(2026, 10, 23))["status"] == "match"

    monkeypatch.setattr(er, "_app_legs", lambda conn, scope, day: {(1, 1), (2, 1)})
    out = er.reconcile_day(None, "LOCAL", date(2026, 10, 23))
    assert out["status"] == "mismatch" and out["extra"] == 1 and out["extra_keys"] == ["2-1"]


def test_chunk_reconciliations_add_up():
    from backend.app.services.etl_reconcile import merge_recon
    a = {"upstream_records": 10, "upstream_legs": 9, "upstream_trips": 8, "duplicates": 1,
         "stored_records": 8, "missing_records": 1, "missing_by_reason": {"not stored": 1}}
    b = {"upstream_records": 5, "upstream_legs": 5, "upstream_trips": 5, "duplicates": 0,
         "stored_records": 4, "missing_records": 1, "missing_by_reason": {"ingest error": 1}}
    t = merge_recon(merge_recon(None, a), b)
    assert t["upstream_records"] == 15 and t["stored_records"] == 12 and t["missing_records"] == 2
    assert t["missing_by_reason"] == {"not stored": 1, "ingest error": 1}
    assert a["missing_by_reason"] == {"not stored": 1}          # inputs untouched


def test_only_a_lost_connection_fails_the_run():
    """pymysql reports server errors like 1292 (bad datetime) as
    OperationalError; those are one bad record, not a reason to fail every run."""
    import pymysql
    from backend.app.services.tta_ingestion import _is_connection_error
    assert not _is_connection_error(pymysql.err.OperationalError(1292, "Incorrect datetime value"))
    assert not _is_connection_error(pymysql.err.OperationalError(1213, "Deadlock found"))
    assert not _is_connection_error(pymysql.err.DataError(1406, "Data too long"))
    assert _is_connection_error(pymysql.err.OperationalError(2013, "Lost connection"))
    assert _is_connection_error(pymysql.err.OperationalError(2006, "MySQL server has gone away"))
    assert _is_connection_error(pymysql.err.InterfaceError(0, ""))


def test_a_bad_maintenance_time_does_not_stop_the_local_feed(monkeypatch):
    from backend.app.core import scheduler as sc
    jobs = {}

    class Fake:
        def add_job(self, fn, trigger, id, **kw):  # noqa: A002
            jobs[id] = fn

        def get_job(self, jid):
            return jobs.get(jid)

        def remove_job(self, jid):
            jobs.pop(jid, None)
    monkeypatch.setattr(sc, "_ensure_scheduler", lambda: Fake())
    monkeypatch.setattr(sc, "_zonal_cfg", lambda: {"enabled": True, "paused": False, "interval_minutes": 60})
    monkeypatch.setattr(sc, "_local_cfg", lambda: {"enabled": True, "paused": False, "interval_minutes": 15})
    monkeypatch.setattr(type(sc.settings), "TMS_SYNC_READY", property(lambda s: True))
    monkeypatch.setattr(type(sc.settings), "TMS_LOCAL_SYNC_READY", property(lambda s: True))
    monkeypatch.setattr(type(sc.settings), "BACKUP_TIME", "3am")
    sc.apply_all()
    assert sc.LOCAL_JOB_ID in jobs and sc.PURGE_JOB_ID in jobs and sc.RECONCILE_JOB_ID in jobs
    assert sc.BACKUP_JOB_ID not in jobs          # the bad one is skipped, loudly


def test_daily_check_days_never_go_before_the_first_stored_departure(monkeypatch):
    from datetime import datetime
    from backend.app.services import etl_reconcile as er
    from backend.app.services import tta_api_sync as zs
    monkeypatch.setattr(zs, "recheck_start",
                        lambda conn, scope, wanted: max(wanted, datetime(2026, 10, 18)))
    days = er.check_days(None, "ZONAL", 30, last=date(2026, 10, 22))
    assert days[0] == date(2026, 10, 18) and days[-1] == date(2026, 10, 22) and len(days) == 5
    monkeypatch.setattr(zs, "recheck_start", lambda conn, scope, wanted: None)
    assert er.check_days(None, "LOCAL", 30, last=date(2026, 10, 22)) == []


# ---- History load ------------------------------------------------------------

def test_a_day_whose_fetch_failed_is_not_counted_as_loaded():
    from backend.app.services.initial_load import _day_ok
    assert _day_ok({"status": "ok"})
    assert _day_ok({"status": "partial", "failed_chunks": 0})        # GPS gaps only
    assert not _day_ok({"status": "partial", "failed_chunks": 1})    # the bug: was "done"
    assert not _day_ok({"status": "error"})


def test_a_stopped_day_ends_the_load_without_moving_the_cursor(monkeypatch):
    from backend.app.services import initial_load as il
    store = {"cursor": None}
    monkeypatch.setattr(il, "_run_day", lambda feed, day: {"status": "stopped"})
    monkeypatch.setattr(il, "_get_cursor", lambda f: store["cursor"])
    monkeypatch.setattr(il, "_set_cursor", lambda f, d, r: store.__setitem__("cursor", d))
    monkeypatch.setattr(il, "_get_failed", lambda f: [])
    monkeypatch.setattr(il, "_set_failed", lambda f, days: None)
    out = il.load(3, feeds=("zonal",), until=date(2026, 10, 22))
    assert out["stopped"] is True and store["cursor"] is None


# ---- Pause ----------------------------------------------------------------------

def test_a_paused_feed_keeps_maintenance_but_not_its_sync(monkeypatch):
    from backend.app.core import scheduler as sc
    jobs = {}

    class Fake:
        def add_job(self, fn, trigger, id, **kw):  # noqa: A002
            jobs[id] = fn

        def get_job(self, jid):
            return jobs.get(jid)

        def remove_job(self, jid):
            jobs.pop(jid, None)
    monkeypatch.setattr(sc, "_ensure_scheduler", lambda: Fake())
    monkeypatch.setattr(sc, "_zonal_cfg", lambda: {"enabled": True, "paused": True, "interval_minutes": 60})
    monkeypatch.setattr(sc, "_local_cfg", lambda: {"enabled": True, "paused": True, "interval_minutes": 15})
    monkeypatch.setattr(type(sc.settings), "TMS_SYNC_READY", property(lambda s: True))
    monkeypatch.setattr(type(sc.settings), "TMS_LOCAL_SYNC_READY", property(lambda s: True))
    sc.apply_all()
    assert sc.JOB_ID not in jobs and sc.LOCAL_JOB_ID not in jobs           # held
    assert {sc.PURGE_JOB_ID, sc.BACKUP_JOB_ID, sc.RECONCILE_JOB_ID} <= set(jobs)

    monkeypatch.setattr(sc, "_zonal_cfg", lambda: {"enabled": True, "paused": False, "interval_minutes": 60})
    sc.apply_all()
    assert sc.JOB_ID in jobs                                                # resumed


def test_shutdown_force_stops_the_load_and_says_why():
    """A backend restart killed a run, recorded as an error ("cannot schedule new
    futures after interpreter shutdown", 2026-10-23) and turned health to failing."""
    import threading
    etl_control.begin("ZONAL", "sync", "scheduled")
    seen = {}

    def run():
        try:
            while True:
                etl_control.check_force()
        except StopRequested as s:
            seen["reason"], seen["force"] = s.reason, s.force
            etl_control.end()
    t = threading.Thread(target=run)
    t.start()
    assert etl_control.stop_for_shutdown(timeout_s=5) is True
    t.join(timeout=5)
    assert seen == {"reason": "stopped: backend shutting down", "force": True}
    assert etl_control.active() == {}
    assert etl_control.stop_for_shutdown(timeout_s=0.1) is False      # nothing running
