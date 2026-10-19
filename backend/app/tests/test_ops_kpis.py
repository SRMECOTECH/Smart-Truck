"""Pure checks for services/ops_kpis.py on a synthetic trip frame (no DB)."""
import numpy as np
import pandas as pd

from backend.app.services import ops_kpis as ops


def _frame(rows):
    df = pd.DataFrame(rows)
    for c in ("dept_dt", "ata_dt", "ata_out_dt", "booking_dt"):
        df[c] = pd.to_datetime(df.get(c))
    return df


def test_sda_is_the_agreed_whole_day_eta_gap(monkeypatch):
    t0 = pd.Timestamp("2026-09-10")
    rows = ([{"destination": "SANAND", "dept_dt": t0, "planned_transit_hours": 144.0}] * 4
            + [{"destination": "SANAND", "dept_dt": t0, "planned_transit_hours": 140.8}]
            + [{"destination": "MIXED", "dept_dt": t0, "planned_transit_hours": h} for h in (24, 48, 72, 96, 120)]
            + [{"destination": "FEW", "dept_dt": t0, "planned_transit_hours": 48.0}] * 4)
    monkeypatch.setattr(ops, "frame", lambda conn, f: _frame(rows))
    sda = ops.sda_by_destination(None, {"date_to": "2026-09-30"})
    assert sda["SANAND"]["sda_days"] == 6 and sda["SANAND"]["agree_pct"] == 80.0
    assert "MIXED" not in sda      # no gap reaches 60% agreement
    assert "FEW" not in sda        # under 5 trips


def test_predictability_bands():
    assert ops._predictability(10, 12) == "reliable"
    assert ops._predictability(10, 15) == "variable"
    assert ops._predictability(10, 20) == "unpredictable"
    assert ops._predictability(None, 5) is None


def test_vendors_rank_only_5_plus_and_never_list_one_vendor_twice(monkeypatch):
    rows = ([{"transporter": "A", "is_on_time": 1.0}] * 6 + [{"transporter": "B", "is_on_time": 0.0}] * 5
            + [{"transporter": "C", "is_on_time": 1.0}] * 2)
    df = _frame([{**r, "origin": "X", "destination": "Y", "consignee": "Z"} for r in rows])
    monkeypatch.setattr(ops, "frame", lambda conn, f: df)
    v = ops.vendors(None, {})
    assert [r["transporter"] for r in v["best"]] == ["A", "B"]
    assert v["worst"] == []        # both ranked vendors are already in "best"
    assert v["ranked"] == 2 and v["too_few_trips"] == 1


def test_unloading_counts_within_limit(monkeypatch):
    t = pd.Timestamp("2026-09-10")
    df = _frame([{"ata_dt": t, "detention_hours": h, "consignee": "K"} for h in (1, 5, 6, 7, np.nan)])
    monkeypatch.setattr(ops, "frame", lambda conn, f: df)
    u = ops.unloading(None, {}, limit_hours=6)
    assert (u["arrivals"], u["within_limit"], u["over_limit"]) == (4, 3, 1)
    assert u["top_consignees_over_limit"][0] == {"consignee": "K", "over_limit": 1, "arrivals": 4, "typical_wait_hours": 5.5}


def _fleet_rows():
    t = pd.Timestamp("2026-09-10")
    def trip(carrier, kind, lane, on_time, transit, veh):
        o, d = lane.split("-")
        return {"transporter": carrier, "own_market": kind, "origin": o, "destination": d, "vehicle_no": veh,
                "dept_dt": t, "ata_dt": t + pd.Timedelta(hours=transit), "transit_hours": float(transit),
                "is_on_time": on_time, "detention_hours": 2.0, "plant_vivo_hours": 4.0, "gps_uptime": 95.0,
                "speed_violations": 0, "has_violation_data": True}
    rows = []
    # SAIZAR runs both kinds: owned faster and on time on the shared lane J-R
    rows += [trip("SAIZAR", "Own", "J-R", 1.0, 10, f"O{i}") for i in range(6)]
    rows += [trip("SAIZAR", "Market", "J-R", 0.0, 14, f"M{i}") for i in range(6)]
    rows += [trip("SAIZAR", "Market", "J-X", 1.0, 20, "M9")]       # hired-only lane: not like for like
    rows += [trip("DARCL", "Market", "J-R", 1.0, 12, f"D{i}") for i in range(5)]
    rows += [trip("LOCALCO", None, "J-L", 1.0, 3, "L1")]           # no mark (as on the LOCAL feed)
    return rows


def test_fleet_mix_shares_and_like_for_like(monkeypatch):
    monkeypatch.setattr(ops, "frame", lambda conn, f: _frame(_fleet_rows()))
    m = ops.fleet_mix(None, {})
    assert m["field_reported"] and m["unknown_trips"] == 1
    assert m["owned"] == {"trips": 6, "share_pct": 33.3, "vehicles": 6, "transporters": 1}
    assert m["hired"]["trips"] == 12 and m["hired"]["transporters"] == 2
    perf = {p["fleet"]: p for p in m["performance"]}
    assert perf["Owned"]["on_time_pct"] == 100.0 and perf["Hired"]["on_time_pct"] == 50.0
    # like for like: SAIZAR only, on the one lane it ran both kinds, hired-only lane left out
    assert [l["transporter"] for l in m["like_for_like"]] == ["SAIZAR"]
    l = m["like_for_like"][0]
    fl = {x["fleet"]: x for x in l["fleets"]}
    assert l["shared_lanes"] == 1 and fl["Hired"]["trips"] == 6 and fl["Owned"]["typical_transit_hours"] == 10.0
    by = {r["transporter"]: r for r in m["by_transporter"]}
    assert by["SAIZAR"]["hired_pct"] == 53.8 and by["DARCL"]["owned_trips"] == 0
    assert m["weekly"][0]["hired_pct"] == 66.7


def test_fleet_mix_says_so_when_the_feed_has_no_mark(monkeypatch):
    rows = [r for r in _fleet_rows() if r["own_market"] is None]
    monkeypatch.setattr(ops, "frame", lambda conn, f: _frame(rows))
    m = ops.fleet_mix(None, {})
    assert m["field_reported"] is False and m["owned"] is None and m["performance"] == []
    assert m["notes"][0].startswith("The provider does not report")


def test_deliveries_is_a_pass_through_now_that_the_frame_is_per_delivery():
    """load_df returns one row per delivery since 2026-10-18; expanding again
    here would duplicate every multi-drop delivery."""
    t = pd.Timestamp("2026-10-01 08:00")
    df = _frame([{"trip_id": 1, "leg": 1, "transporter": "A", "dept_dt": t},
                 {"trip_id": 1, "leg": 2, "transporter": "A", "dept_dt": t}])
    assert ops.deliveries(object(), df) is df
