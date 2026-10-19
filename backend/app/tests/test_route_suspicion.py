"""Suspicious stops and GPS-dark classification (route_suspicion)."""
from datetime import datetime, timedelta

import pandas as pd

from backend.app.services import route_suspicion as rs

DEPT = datetime(2026, 9, 10, 6)


def _win():
    return pd.DataFrame({"trip_id": [1, 2, 3], "transporter": ["A", "A", "B"],
                         "dept_dt": [DEPT] * 3, "ata_dt": [DEPT + timedelta(hours=40)] * 3,
                         "has_stop_data": [True] * 3})


def _sil(trip, dev, minutes, jump_km, h=5, moving=0):
    return {"i_trip_no": trip, "s_asset_id": f"V{trip}", "s_device_id": dev, "s_trans_name": "A",
            "dt_from": DEPT + timedelta(hours=h), "dt_to": DEPT + timedelta(hours=h, minutes=minutes),
            "d_minutes": float(minutes), "d_lat_from": 23.0, "d_lng_from": 86.0, "d_lat_to": 23.0,
            "d_lng_to": 86.0, "d_jump_km": float(jump_km), "b_moving_before": moving}


def test_parked_silences_are_judged_against_the_devices_own_check_in():
    rows = ([_sil(1, "D60", 60, 0.1, h=k) for k in range(1, 8)]     # checks in hourly
            + [_sil(1, "D60", 150, 0.2, h=9)]                       # > 2 x 60: an outage
            + [_sil(2, "D90", 90, 0.1, h=k) for k in range(1, 6)]   # checks in every 90 min
            + [_sil(2, "D90", 150, 0.1, h=9)]                       # < 2 x 90: just a check-in
            + [_sil(3, "D60", 45, 30.0, h=12, moving=1)])           # vanished, 30 km later: 40 km/h
    out = rs.classify_silences(pd.DataFrame(rows), _win())
    kinds = dict(zip(zip(out["i_trip_no"], out["d_minutes"]), out["kind"]))
    assert kinds[(1, 60.0)] == "check_in"
    assert kinds[(1, 150.0)] == "parked_outage"
    assert kinds[(2, 150.0)] == "check_in"
    assert kinds[(3, 45.0)] == "moving_blackout"


def test_device_that_never_checks_in_is_not_counted_as_dark():
    # parked silences of every length, no interval dominates -> no check-in device
    rows = [_sil(1, "DX", m, 0.1, h=k) for k, m in enumerate(range(30, 240, 7), start=1)]
    beats = rs.device_heartbeats(pd.DataFrame(rows))
    assert beats["DX"] is None
    out = rs.classify_silences(pd.DataFrame(rows), _win())
    assert set(out["kind"]) == {"no_check_in_device"}


def _halt(trip, vehicle, minutes, lat, lng, progress=50, carrier="A"):
    return {"i_trip_no": trip, "s_asset_id": vehicle, "transporter": carrier, "d_duration_min": float(minutes),
            "d_lat": lat, "d_long": lng, "progress_pct": float(progress),
            "dt_start": DEPT + timedelta(hours=progress * 0.4), "halt_type": "Halt",
            "dt_end": DEPT + timedelta(hours=progress * 0.4, minutes=minutes), "i_ping_count": 12,
            "i_spread_m": 40, "d_max_gap_min": 5.0, "s_wpnt": "X", "i_wpnt_mt": 9000}


def test_suspicious_stop_rule_keeps_only_lonely_long_stops_on_busy_roads(monkeypatch):
    busy_lonely = rs._cell(23.5, 85.5)          # 50 trips pass, 1 vehicle ever stopped
    busy_common = rs._cell(23.6, 85.4)          # 50 trips pass, 6 vehicles stop: a known halt
    quiet = rs._cell(23.7, 85.3)                # only 5 trips pass: "few stopped" means nothing
    by_dhaba = rs._cell(23.8, 85.2)             # busy + lonely, but a named dhaba 70 m away
    grid = {busy_lonely: {"i_trips_passing": 50, "i_stop_vehicles": 1, "s_stop_vehicles": '["V1"]'},
            busy_common: {"i_trips_passing": 50, "i_stop_vehicles": 6, "s_stop_vehicles": '["a","b","c"]'},
            quiet: {"i_trips_passing": 5, "i_stop_vehicles": 1, "s_stop_vehicles": '["V1"]'},
            by_dhaba: {"i_trips_passing": 50, "i_stop_vehicles": 1, "s_stop_vehicles": '["V3"]'}}
    monkeypatch.setattr(rs, "_grid_around", lambda conn, cells: grid)
    monkeypatch.setattr(rs, "_utility_points", lambda conn: pd.DataFrame(
        [{"name": "SHARMA DHABA", "kind": "food_rest", "lat": 23.8005, "lng": 85.2005}]))
    halts = pd.DataFrame([
        _halt(1, "V1", 45, 23.5, 85.5),                 # KEPT
        _halt(1, "V1", 15, 23.5, 85.5),                 # too short
        _halt(1, "V1", 300, 23.5, 85.5),                # > 4 h: parking, not a quick stop
        {**_halt(1, "V1", 150, 23.5, 85.5), "dt_start": DEPT.replace(hour=22)},  # night stay
        _halt(1, "V1", 45, 23.5, 85.5, progress=95),    # last 10% of the trip
        _halt(2, "V2", 45, 23.6, 85.4),                 # 6 vehicles stop there
        _halt(2, "V2", 45, 23.7, 85.3),                 # quiet road
        _halt(3, "V3", 45, 23.8, 85.2, carrier="B"),    # next to a dhaba -> removed by the utility check
    ])
    out = rs.suspicious_stops(None, halts, _win(), (22.8, 86.2), (25.0, 84.0), None, pd.DataFrame())
    assert [(x["trip_id"], x["minutes"]) for x in out["stops"]] == [(1, 45.0)]
    steps = [f["remaining"] for f in out["funnel"]]
    assert steps[0] == 8 and steps[-1] == 1
    assert steps[-2] == 2          # the dhaba stop survives every check but the utility one
    assert out["disclaimer"].startswith("A lead to investigate")
