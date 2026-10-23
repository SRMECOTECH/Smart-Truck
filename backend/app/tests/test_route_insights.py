"""Route Analysis foundations: route trace reduction and the lane baseline."""
import json
from datetime import datetime, timedelta

import pandas as pd

from backend.app.services import route_insights, route_suspicion
from backend.app.services.route_insights import (_promise_hours, build_variants, classify_halts, lane_analysis,
                                                 lane_baseline, lane_trips)
from backend.app.services.trip_route import line_haul, summarize_route


def _ping(lat, lng, name, mt):
    # archive rows arrive as strings; the reducer must accept both
    return {"d_lat": str(lat), "d_long": str(lng), "s_wpnt1": name, "i_wpnt1_mt": mt}


def test_route_landmarks_collapse_and_skip_far_places():
    pings = [_ping(22.80, 86.10, "PLANT", 100), _ping(22.81, 86.11, "PLANT", 300),
             _ping(22.90, 86.20, "FAR VILLAGE", 9000),      # not passed: 9 km off
             _ping(23.00, 86.30, "CHANDIL", 500), _ping(23.10, 86.40, "CHANDIL", 800),
             _ping(23.30, 85.30, "RANCHI", 50)]
    r = summarize_route(pings)
    assert r["s_landmarks"] == "PLANT > CHANDIL > RANCHI"
    marks = json.loads(r["j_landmarks"])
    assert [m[0] for m in marks] == ["PLANT", "CHANDIL", "RANCHI"]
    assert marks[0][1] < marks[1][1] < marks[2][1]       # cumulative km rises
    assert r["d_km"] > 100


def test_route_simplifies_a_straight_road():
    # 200 collinear pings ~1 km apart collapse to the two end points
    pings = [_ping(22.0 + i * 0.009, 86.0, "X", 5000) for i in range(200)]
    r = summarize_route(pings)
    assert r["i_raw_pings"] == 200 and r["i_points"] == 2
    assert summarize_route([_ping(0, 0, None, None)]) is None


def test_route_km_ignores_parked_jitter_and_bad_fixes():
    t0 = datetime(2026, 9, 1, 8)
    pings = []
    # parked 5 h: fixes wander ~20 m around one spot every 5 min
    for i in range(60):
        p = _ping(22.8 + (0.0002 if i % 2 else 0), 86.1, "PLANT", 100)
        p["dt_message"] = t0 + timedelta(minutes=5 * i)
        pings.append(p)
    # one bad fix 300 km away, one minute later
    bad = _ping(25.5, 86.1, "PLANT", 100)
    bad["dt_message"] = t0 + timedelta(minutes=296)
    pings.append(bad)
    # then a real 10 km drive over 15 min
    end = _ping(22.89, 86.1, "RANCHI", 100)
    end["dt_message"] = t0 + timedelta(minutes=315)
    pings.append(end)
    r = summarize_route(pings)
    assert 9 < r["d_km"] < 11
    assert all(lat < 23 for lat, _ in json.loads(r["j_polyline"]))   # bad fix dropped


def test_line_haul_keeps_dispatch_to_arrival():
    t0 = datetime(2026, 9, 1)
    pings = [{"dt_message": t0 + timedelta(hours=h)} for h in range(10)]
    trip = {"dt_trip_start": t0 + timedelta(hours=2), "dt_trip_ata": t0 + timedelta(hours=6),
            "dt_trip_end": t0 + timedelta(hours=9)}
    assert len(line_haul(pings, trip)) == 5                       # hours 2..6
    assert len(line_haul(pings, {**trip, "dt_trip_ata": None})) == 8   # falls back to end


def _lane(n, transit_h, start=datetime(2026, 8, 1)):
    return pd.DataFrame({
        "origin": [" Jamshedpur"] * n, "destination": ["RANCHI "] * n,
        "dept_dt": [start + timedelta(days=i) for i in range(n)],
        "ata_dt": [start + timedelta(days=i, hours=transit_h[i]) for i in range(n)],
        "transit_hours": transit_h,
    })


def test_lane_baseline_confidence_tiers():
    grade_from = datetime(2026, 9, 1)
    assert lane_baseline(_lane(9, [10.0] * 9), grade_from)["confidence"] == "none"
    low = lane_baseline(_lane(12, [10.0] * 12), grade_from)
    assert low["confidence"] == "low" and low["baseline_hours"] == 10.0


def test_lane_baseline_is_frozen_before_the_graded_window(monkeypatch):
    # This tests the freezing rule, not the length: the fixture's history spans
    # more than the 30-day default, so pin the length it was written for.
    monkeypatch.setattr(type(route_insights.settings), "ROUTE_STD_DAYS", 90)
    # 40 trips in August at 1..40 h, then 10 slow September trips at 100 h
    aug = _lane(40, [float(h) for h in range(1, 41)], start=datetime(2026, 7, 23))
    sep = _lane(10, [100.0] * 10, start=datetime(2026, 9, 2))
    lane = lane_trips(pd.concat([aug, sep]), "JAMSHEDPUR", "ranchi")
    b = lane_baseline(lane, grade_from=datetime(2026, 9, 1))
    # September's slow trips must not move their own yardstick
    assert b["trips"] == 40 and b["confidence"] == "high"
    assert b["baseline_hours"] == 34.15 and b["p50_hours"] == 20.5


def _trips(carrier, scope, n, transit_h, start, **extra):
    rows = []
    for i in range(n):
        dept = start + timedelta(hours=6 * i)
        rows.append({
            "trip_id": hash((carrier, scope, i, start)) % 10**9, "transporter": carrier,
            "trip_scope": scope, "origin": "JAMSHEDPUR", "destination": "RANCHI",
            "dept_dt": dept, "ata_dt": dept + timedelta(hours=transit_h[i % len(transit_h)]),
            "transit_hours": transit_h[i % len(transit_h)],
            "detention_hours": extra.get("det", 1.0), "plant_vivo_hours": 2.0,
            "run_hours": None, "stop_hours": None, "distance_km": None, "gps_uptime": None,
            "driver_name": f"D-{carrier}", "vehicle_no": f"V-{carrier}-{i}", "trip_status": "Close",
        })
    return rows


def test_lane_ranks_carriers_and_grades_each_feed_against_its_own_baseline(monkeypatch):
    monkeypatch.setattr(route_insights, "_fence_origin_minutes", lambda conn, ids: {})
    monkeypatch.setattr(route_insights, "_load_halts",
                        lambda conn, win: (pd.DataFrame(), set(), pd.DataFrame()))
    monkeypatch.setattr(route_suspicion, "load_silences", lambda conn, ids: pd.DataFrame())
    hist, win = datetime(2026, 8, 1), datetime(2026, 9, 2)
    rows = (_trips("HIST", "ZONAL", 40, [10.0], hist)          # ZONAL baseline: 10 h
            + _trips("HIST", "LOCAL", 40, [2.0], hist)         # LOCAL baseline: 2 h
            + _trips("FAST", "ZONAL", 10, [9.0], win)          # under its baseline
            + _trips("SLOW", "ZONAL", 10, [14.0, 16.0], win, det=6.0)
            + _trips("CITY", "LOCAL", 10, [3.0], win))         # late vs LOCAL 2 h, fine vs 10 h
    df = pd.DataFrame(rows)
    res = lane_analysis(None, df, "jamshedpur", "ranchi", "2026-09-01", "2026-09-30")

    assert res["baselines"]["ZONAL"]["baseline_hours"] == 10.0
    assert res["baselines"]["LOCAL"]["baseline_hours"] == 2.0
    by = {r["name"]: r for r in res["transporters"]}
    assert by["FAST"]["on_time_pct"] == 100.0
    assert by["CITY"]["on_time_pct"] == 0.0               # graded against LOCAL, not ZONAL
    assert by["SLOW"]["dest_detention_breach_pct"] == 100.0
    assert res["best"] == "FAST" and res["worst"] == "SLOW"
    assert res["overview"]["graded_trips"] == 30


def test_unusual_halts_skip_known_places_short_stops_and_ordinary_night_rests():
    dept = datetime(2026, 9, 10, 6)
    win = pd.DataFrame({"trip_id": [1, 2, 3, 4], "transporter": ["A", "B", "C", "D"],
                        "dept_dt": [dept] * 4, "ata_dt": [dept + timedelta(hours=40)] * 4})
    dest = (23.30, 85.30)

    def halt(trip, h, minutes, lat, lng, wpnt_mt):
        return {"i_trip_no": trip, "s_asset_id": "V", "dt_start": dept + timedelta(hours=h),
                "dt_end": dept + timedelta(hours=h, minutes=minutes), "d_duration_min": minutes,
                "i_hour": (6 + h) % 24, "d_lat": lat, "d_long": lng, "s_wpnt": "X", "i_wpnt_mt": wpnt_mt}

    stops = pd.DataFrame([
        halt(1, 2, 240, 22.90, 86.00, 150),      # long, but at a named node -> known place
        halt(1, 5, 240, 23.301, 85.301, 9000),   # long, isolated, but 150 m from the destination
        halt(1, 8, 20, 22.95, 86.05, 9000),      # isolated but short
        halt(1, 10, 240, 23.05, 85.80, 9000),    # long + isolated, daytime -> UNUSUAL
        # 7 h night rest at 23:00 in a lay-by three trips use -> ordinary
        halt(2, 17, 420, 23.10, 85.70, 9000), halt(3, 17, 420, 23.1001, 85.7001, 9000),
        halt(4, 17, 420, 23.1002, 85.7002, 9000),
        halt(1, 17, 420, 23.20, 85.50, 9000),    # same night rest, alone on an empty road -> UNUSUAL
        halt(1, 18, 2300, 23.1003, 85.7003, 9000),  # 38 h from 00:00 at the busy lay-by: no 'sleep' excuse
        halt(1, 50, 300, 23.00, 85.90, 9000),    # after arrival: not a route halt at all
    ])
    s = classify_halts(stops, win, origin_pt=(22.80, 86.10), dest_pt=dest)

    assert len(s) == 9                                   # the post-arrival halt is dropped
    unusual = s[s["unusual"]]
    assert sorted(zip(unusual["i_trip_no"], unusual["d_duration_min"])) == [(1, 240), (1, 420), (1, 2300)]
    assert set(s.loc[s["d_duration_min"] == 420, "halt_type"]) == {"Night rest"}


def test_route_variants_ignore_dispatch_gates_and_incomplete_trails():
    origin, dest = (22.80, 86.20), (24.00, 85.00)
    routes, trips = [], []

    def trip(tid, via, hours, first=origin, last=dest, arrived=True):
        # a different plant gate at km 1 on every trip must not split the road
        marks = [[f"GATE {tid}", 1.0]] + [[n, km] for n, km in zip(via, (20.0, 50.0, 80.0))] + [["DEST YARD", 99.0]]
        routes.append({"i_trip_no": tid, "d_km": 100.0, "j_landmarks": json.dumps(marks),
                       "first_pt": json.dumps(list(first)), "last_pt": json.dumps(list(last))})
        dept = datetime(2026, 9, 1) + timedelta(hours=tid)
        trips.append({"trip_id": tid, "transporter": "T1" if tid % 2 else "T2",
                      "ata_dt": dept + timedelta(hours=hours) if arrived else None,
                      "transit_hours": hours, "yardstick_hours": 12.0})

    for i in range(6):
        trip(i, ["XA", "XB", "XC"], 10.0)             # fast road
        trip(10 + i, ["PA", "PB", "PC"], 14.0)        # slow road
    trip(30, ["XA", "XB", "XC"], 9.0, first=(21.0, 88.0))   # trail starts 250 km away: incomplete
    trip(31, ["ZA", "ZB", "ZC"], 1.0, arrived=False)        # never arrived: ignored entirely

    b = build_variants(pd.DataFrame(routes), pd.DataFrame(trips), origin, dest)
    assert [v["trips"] for v in b["variants"]] == [6, 6]
    best, other = b["variants"]
    assert best["landmarks"] == ["XA", "XB", "XC"] and best["best"] and best["fastest"]
    assert other["landmarks"] == ["PA", "PB", "PC"]
    assert best["score"] < other["score"]
    assert b["incomplete_trips"] == 1 and b["complete_trips"] == 12
    assert 31 not in b["assignment"]


def test_promise_rounds_up_to_a_holdable_commitment():
    assert _promise_hours(56.59) == 57.0      # long haul: next whole hour
    assert _promise_hours(6.0) == 6.0
    assert _promise_hours(4.28) == 4.5        # short run: next half hour
    assert _promise_hours(4.5) == 4.5


def test_planning_promise_uses_history_before_the_window(monkeypatch):
    monkeypatch.setattr(type(route_insights.settings), "ROUTE_STD_DAYS", 90)   # see the freezing test
    monkeypatch.setattr(route_insights, "_fence_origin_minutes", lambda conn, ids: {})
    monkeypatch.setattr(route_insights, "_load_halts",
                        lambda conn, win: (pd.DataFrame(), set(), pd.DataFrame()))
    monkeypatch.setattr(route_suspicion, "load_silences", lambda conn, ids: pd.DataFrame())
    hist = _trips("H", "ZONAL", 40, [float(h) for h in range(1, 41)], datetime(2026, 8, 1))
    late = _trips("L", "ZONAL", 10, [100.0], datetime(2026, 9, 2))
    res = lane_analysis(None, pd.DataFrame(hist + late), "JAMSHEDPUR", "RANCHI", "2026-09-01", "2026-09-30")
    p = res["planning"]["promise"][0]
    assert p["history_trips"] == 40 and p["window_trips"] == 10
    assert p["suggested_hours"] == 35.0                 # P85 of 1..40 = 34.15 -> 35
    assert p["suggested_hit_pct"] == 0.0                # every 100 h trip in the window misses it


def test_baseline_reads_exactly_route_std_days_before_the_window(monkeypatch):
    """ROUTE_STD_DAYS (30 since 2026-10-19) bounds the history the baseline reads."""
    monkeypatch.setattr(type(route_insights.settings), "ROUTE_STD_DAYS", 30)
    old = _lane(20, [10.0] * 20, start=datetime(2026, 7, 1))     # > 30 days before: ignored
    recent = _lane(12, [50.0] * 12, start=datetime(2026, 8, 20))  # inside the 30 days
    lane = lane_trips(pd.concat([old, recent]), "JAMSHEDPUR", "ranchi")
    b = lane_baseline(lane, grade_from=datetime(2026, 9, 1))
    assert b["baseline_from"] == "2026-08-02"
    assert b["trips"] == 12 and b["baseline_hours"] == 50.0


def test_spearman_needs_no_scipy_and_matches_pandas(monkeypatch):
    """The VM image has no scipy; pandas' method="spearman" crashed the lane page
    (2026-10-22). _spearman must give pandas' answer, ties included."""
    import sys
    import pandas as pd
    import pytest
    from backend.app.services.route_insights import _spearman
    a = pd.Series([1, 2, 2, 3, 5, 8, 8, 8, 13, 21], dtype=float)
    b = pd.Series([10, 9, 9, 7, 7, 4, 6, 2, 1, 1], dtype=float)
    stats = pytest.importorskip("scipy.stats")
    expected = float(stats.spearmanr(a, b).statistic)
    monkeypatch.setitem(sys.modules, "scipy", None)          # as in the image
    monkeypatch.setitem(sys.modules, "scipy.stats", None)
    assert abs(_spearman(a, b) - expected) < 1e-12


def test_long_evidence_windows_are_thinned_not_refused():
    """A 41 h long halt answered 400 (12 h cap, 2026-10-22). Any window is served;
    over the point cap it is thinned evenly, first and last point kept."""
    from backend.app.api.routes_analysis import EVIDENCE_MAX_POINTS, _thin
    pts = list(range(4213))
    out = _thin(pts)
    assert len(out) <= EVIDENCE_MAX_POINTS
    assert out[0] == 0 and out[-1] == 4212
    assert out == sorted(set(out)), "evenly spaced, no duplicates"
    assert _thin(list(range(10))) == list(range(10))
    just_over = _thin(list(range(EVIDENCE_MAX_POINTS + 1)))
    assert len(just_over) == EVIDENCE_MAX_POINTS, "the cap is used, not half of it"
    assert just_over[0] == 0 and just_over[-1] == EVIDENCE_MAX_POINTS
    assert len(set(just_over)) == len(just_over)
