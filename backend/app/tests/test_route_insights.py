"""Route Analysis foundations: route trace reduction and the lane baseline."""
import json
from datetime import datetime, timedelta

import pandas as pd

from backend.app.services import route_insights
from backend.app.services.route_insights import lane_analysis, lane_baseline, lane_trips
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


def test_lane_baseline_is_frozen_before_the_graded_window():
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
        })
    return rows


def test_lane_ranks_carriers_and_grades_each_feed_against_its_own_baseline(monkeypatch):
    monkeypatch.setattr(route_insights, "_fence_origin_minutes", lambda conn, ids: {})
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
