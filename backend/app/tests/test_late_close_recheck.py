"""Late-close recheck: trips that close after their departure left the window.

Both eTrans feeds filter on departure time and return closed trips only, so a
trip is invisible to the run that covers its departure if it is still open.
Measured 2026-10-18: 81% of zonal records close on a later date than they
depart. These tests pin the recheck that picks them up on later runs.
"""
from datetime import datetime

import pytest

from backend.app.services import tta_api_sync as zs


def _trip(no, seq=None):
    t = {"trip_no": no, "vehicle_no": f"V{no}"}
    if seq is not None:
        t["trip_seq"] = seq
    return t


def _ok_builder(trips):
    return [{"vehicle": t["vehicle_no"], "trip": t, "gps": [{"p": 1}]} for t in trips], []


def _run(monkeypatch, feed, known=(), builder=_ok_builder, windows=None, changed=()):
    ingested, built = [], []
    monkeypatch.setattr(zs, "stored_legs", lambda conn, keys: set(known) & set(keys))
    monkeypatch.setattr(zs, "changed_legs",
                        lambda conn, trips: {zs.leg_key(t) for t in trips} & set(changed))
    monkeypatch.setattr(zs, "ingest_and_derive",
                        lambda conn, blocks, totals: ingested.extend(blocks))

    def build(trips):
        built.extend(trips)
        return builder(trips)

    res = zs.recheck_late_closures(None, windows or [(datetime(2026, 10, 17),) * 2],
                                   lambda s, u: list(feed), build, zs._new_totals())
    return res, [b["trip"]["trip_no"] for b in ingested], built


class TestLegKey:
    def test_feed_without_trip_seq_is_seq_1(self):
        assert zs.leg_key(_trip(30285171)) == (30285171, 1)

    def test_multi_drop_legs_are_distinct(self):
        assert zs.leg_key(_trip(30272978, 2)) == (30272978, 2)

    def test_string_trip_numbers_match_stored_ints(self):
        assert zs.leg_key({"trip_no": "776712"}) == (776712, 1)

    def test_unusable_trip_number_is_none(self):
        assert zs.leg_key({"trip_no": "NA"}) is None


class TestRecheck:
    def test_only_unstored_legs_are_built_and_ingested(self, monkeypatch):
        """GPS is fetched for new closures only — re-asking a 10-day window
        must not re-pull every stored trip's trail."""
        feed = [_trip(1), _trip(2), _trip(3)]
        res, ingested, built = _run(monkeypatch, feed, known={(1, 1), (3, 1)})
        assert [t["trip_no"] for t in built] == [2]
        assert ingested == [2]
        assert res == {"recheck_records": 3, "recheck_new": 1, "recheck_updated": 0,
                       "recheck_gps_failed": 0}

    def test_a_new_second_delivery_of_a_stored_trip_is_picked_up(self, monkeypatch):
        feed = [_trip(10, 1), _trip(10, 2)]
        _, ingested, _ = _run(monkeypatch, feed, known={(10, 1)})
        assert ingested == [10]

    def test_gps_failure_is_not_ingested_so_it_is_retried(self, monkeypatch):
        """Ingesting a GPS-failed trip would store an empty trail and mark the
        leg as known, so no later run would ever fetch its GPS."""
        def builder(trips):
            blocks, _ = _ok_builder(trips)
            return blocks, ["2"]          # the feed reports trip_no as given
        res, ingested, _ = _run(monkeypatch, [_trip(1), _trip(2)], builder=builder)
        assert ingested == [1]
        assert res["recheck_gps_failed"] == 1

    def test_nothing_new_ingests_nothing(self, monkeypatch):
        res, ingested, built = _run(monkeypatch, [_trip(1)], known={(1, 1)})
        assert ingested == [] and built == []
        assert res["recheck_new"] == 0

    def test_a_stored_leg_that_changed_in_etrans_is_re_ingested(self, monkeypatch):
        """eTrans fills in release time / detention after closing (30284265)."""
        res, ingested, _ = _run(monkeypatch, [_trip(1), _trip(2)], known={(1, 1), (2, 1)},
                                changed={(2, 1)})
        assert ingested == [2]
        assert res["recheck_updated"] == 1

    def test_every_window_is_asked(self, monkeypatch):
        asked = []
        monkeypatch.setattr(zs, "changed_legs", lambda conn, trips: set())
        monkeypatch.setattr(zs, "stored_legs", lambda conn, keys: set())
        monkeypatch.setattr(zs, "ingest_and_derive", lambda *a: None)
        wins = [(datetime(2026, 10, d), datetime(2026, 10, d)) for d in (8, 9, 10)]
        zs.recheck_late_closures(None, wins, lambda s, u: asked.append(s) or [],
                                 _ok_builder, zs._new_totals())
        assert asked == [w[0] for w in wins]


class _FakeSched:
    def __init__(self):
        self.jobs = {}

    def add_job(self, fn, trigger, id, **kw):  # noqa: A002 - apscheduler's name
        self.jobs[id] = fn

    def get_job(self, jid):
        return self.jobs.get(jid)

    def remove_job(self, jid):
        self.jobs.pop(jid, None)


class TestRollupRefreshSchedule:
    """The rollup rebuild must follow ANY enabled feed, not just zonal."""

    def _apply(self, monkeypatch, zonal, local):
        from backend.app.core import scheduler as sc
        fake = _FakeSched()
        monkeypatch.setattr(sc, "_ensure_scheduler", lambda: fake)
        monkeypatch.setattr(sc, "_local_cfg", lambda: {"enabled": local, "paused": False,
                                                      "interval_minutes": 15})
        monkeypatch.setattr(type(sc.settings), "TMS_LOCAL_SYNC_READY", property(lambda s: True))
        monkeypatch.setattr(type(sc.settings), "TMS_WAYPOINT_REFRESH_HOURS", 6)
        sc.apply_config(zonal, 30)
        return sc, fake

    def test_local_only_still_rebuilds_rollups(self, monkeypatch):
        sc, fake = self._apply(monkeypatch, zonal=False, local=True)
        assert sc.WP_JOB_ID in fake.jobs and sc.JOB_ID not in fake.jobs

    def test_zonal_only_rebuilds_rollups(self, monkeypatch):
        sc, fake = self._apply(monkeypatch, zonal=True, local=False)
        assert sc.WP_JOB_ID in fake.jobs and sc.JOB_ID in fake.jobs

    def test_no_feed_no_rebuild(self, monkeypatch):
        sc, fake = self._apply(monkeypatch, zonal=False, local=False)
        assert sc.WP_JOB_ID not in fake.jobs

    def test_reapply_keeps_rollup_countdown(self, monkeypatch):
        # A settings save re-applies; it must not restart the 6 h countdown.
        from datetime import timedelta, timezone
        from types import SimpleNamespace
        sc, fake = self._apply(monkeypatch, zonal=True, local=False)
        soon = datetime.now(timezone.utc) + timedelta(minutes=10)
        fake.jobs[sc.WP_JOB_ID] = SimpleNamespace(next_run_time=soon)
        seen, add = {}, fake.add_job
        fake.add_job = lambda fn, trigger, id, **kw: (  # noqa: A002
            seen.update(kw) if id == sc.WP_JOB_ID else None, add(fn, trigger, id, **kw))
        sc.apply_config(True, 30)
        assert seen["next_run_time"] == soon


class _FakeConn:
    def __init__(self, first):
        self.first = first

    def cursor(self):
        conn = self

        class _Cur:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def execute(self, sql, params=None):
                pass

            def fetchone(self):
                return {"first": conn.first}
        return _Cur()


class TestRecheckStart:
    """The recheck fills holes in the covered period; it never extends it."""

    def test_clamped_to_first_stored_departure(self):
        first = datetime(2026, 10, 17, 13, 0)
        assert zs.recheck_start(_FakeConn(first), "LOCAL", datetime(2026, 10, 14)) == first

    def test_full_lookback_once_history_is_older(self):
        wanted = datetime(2026, 10, 14)
        assert zs.recheck_start(_FakeConn(datetime(2026, 9, 1)), "LOCAL", wanted) == wanted

    def test_empty_feed_has_nothing_to_recheck(self):
        assert zs.recheck_start(_FakeConn(None), "ZONAL", datetime(2026, 10, 14)) is None


@pytest.mark.usefixtures("db_available")   # GET_LOCK needs a real MySQL
class TestCrossProcessSyncLock:
    """Two backends on one database must not sync at once (2026-10-18)."""

    @pytest.fixture(autouse=True)
    def _test_lock_name(self, monkeypatch):
        # a real sync/backfill holding the production lock must not decide these
        monkeypatch.setattr(zs._SyncLock, "NAME", "smart_truck_tms_sync_test")

    def test_second_process_is_refused_while_first_holds(self):
        a, b = zs._SyncLock(), zs._SyncLock()   # separate instances = separate processes
        assert a.acquire(blocking=False)
        try:
            assert b.acquire(blocking=False) is False
        finally:
            a.release()
        assert b.acquire(blocking=False), "lock must be free again after release"
        b.release()

    def test_refusal_leaves_the_local_lock_free(self):
        a, b = zs._SyncLock(), zs._SyncLock()
        assert a.acquire(blocking=False)
        try:
            b.acquire(blocking=False)
            assert b._local.acquire(blocking=False), "a refused acquire must not keep the thread lock"
            b._local.release()
        finally:
            a.release()


class _RowsConn:
    """Fake connection whose every SELECT returns `rows`."""
    def __init__(self, rows):
        self.rows = rows

    def cursor(self):
        rows = self.rows

        class _Cur:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def execute(self, sql, params=None):
                pass

            def fetchall(self):
                return rows
        return _Cur()


class TestChangedLegs:
    REC = {"trip_no": 30284265, "trip_seq": 1, "ata": "18-10-2026 19:10:00",
           "ata_out": "18-10-2026 20:36:15", "detention": "01:26",
           "trip_closing_dt": "18-Oct-2026 19:10:00", "delivery_status": "On Time Delivery",
           "transit_time": "05:00", "distance_travelled": "120.5",
           "trip_closed_reason": "DESTINATION REACHED"}

    def _stored(self, **over):
        row = {"i_trip_no": 30284265, "i_trip_seq": 1,
               "dt_trip_ata": datetime(2026, 10, 18, 19, 10), "dt_ata_out": datetime(2026, 10, 18, 20, 36, 15),
               "dt_trip_end": datetime(2026, 10, 18, 19, 10), "s_delivery_status": "On Time Delivery",
               "i_delivery_delta_min": None, "i_transit_time_min": 300, "i_detention_min": 86,
               "d_distance_travelled_km": 120.5, "s_close_reason": "DESTINATION REACHED"}
        row.update(over)
        return row

    def test_unchanged_record_is_not_reported(self):
        assert zs.changed_legs(_RowsConn([self._stored()]), [self.REC]) == set()

    def test_release_arriving_after_close_is_a_change(self):
        stored = self._stored(dt_ata_out=None, i_detention_min=0)
        assert zs.changed_legs(_RowsConn([stored]), [self.REC]) == {(30284265, 1)}

    def test_unstored_leg_is_not_a_change(self):
        assert zs.changed_legs(_RowsConn([]), [self.REC]) == set()
