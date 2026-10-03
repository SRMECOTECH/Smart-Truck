"""KPI proof — area 01: Dashboard, ETL Sync, Migration (read-only).

Independent SQL reads the raw feed tables (tta_trips ZONAL + tta_trip_metrics)
where possible; ETA outcome is checked against stored trips.eta_met, plus a
data check that no stored outcome is judged against a placeholder ETA.
"""
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _common import api, sql, one, check, done  # noqa: E402

WINDOWS = [("Aug", "2026-08-01", "2026-08-31", "2026-09-01"),
           ("Sep", "2026-09-01", "2026-09-30", "2026-10-01"),
           ("All", "", "", None)]

RAW = """FROM tta_trips z LEFT JOIN tta_trip_metrics m ON m.i_trip_no = z.i_trip_no
         WHERE z.s_trip_scope = 'ZONAL' {w}"""


def win(col, lo, hi_excl):
    if not lo:
        return "", ()
    return f"AND {col} >= %s AND {col} < %s", (lo, hi_excl)


# ── Dashboard ────────────────────────────────────────────────────────────
for tag, lo, hi, hx in WINDOWS:
    p = dict(date_from=lo or None, date_to=hi or None)
    s = api("/dashboard/summary", **p)
    w, a = win("z.dt_trip_start", lo, hx)
    raw = sql(f"""SELECT COUNT(*) n, COUNT(DISTINCT z.s_asset_id) v,
        COUNT(DISTINCT COALESCE(z.s_driver_name,'Unknown'), COALESCE(z.s_driver_mobile_no,'~')) d,
        ROUND(SUM(CASE WHEN z.dt_trip_ata IS NOT NULL THEN m.d_distance_travelled_km END), 2) km,
        ROUND(AVG(CASE WHEN z.dt_trip_ata > z.dt_trip_start AND m.d_distance_travelled_km > 0
             THEN m.d_distance_travelled_km / (TIMESTAMPDIFF(SECOND, z.dt_trip_start, z.dt_trip_ata) / 3600) END), 2) sp
        {RAW.format(w=w)}""", a)[0]
    tw, ta = win("trip_start", lo, hx)
    eta = one(f"""SELECT ROUND(SUM(eta_met = 1) / NULLIF(COUNT(eta_met), 0) * 100, 2)
                  FROM trips WHERE 1=1 {tw}""", ta)
    check(f"{tag} Total Trips", s["total_trips"], raw["n"])
    check(f"{tag} Active Drivers", s["total_drivers"], raw["d"])
    check(f"{tag} Vehicles", s["total_vehicles"], raw["v"])
    check(f"{tag} Total Distance km", s["total_distance_km"], raw["km"], 0.01)
    check(f"{tag} Avg Speed km/h", s["avg_speed_kmph"], raw["sp"], 0.1)
    check(f"{tag} ETA Success % (stored eta_met)", s["eta_success_rate"], eta, 0.1)
    stale = one(f"""SELECT COUNT(*) FROM trips WHERE eta_met IS NOT NULL
                    AND trip_eta <= trip_start {tw}""", ta)
    check(f"{tag} DATA stale eta_met on placeholder ETA (expect 0, OPEN D1)", 0, stale)

    # Daily Trip Trend / ETA trend — must reconcile with the tiles.
    tr = api("/dashboard/daily-trend", days=3650 if not lo else 90, **p)
    rows = sql(f"""SELECT DATE(trip_start) d, COUNT(*) n,
                   ROUND(SUM(eta_met = 1) / NULLIF(COUNT(eta_met), 0) * 100, 2) eta,
                   COUNT(DISTINCT driver_id) drv
                   FROM trips WHERE trip_start IS NOT NULL {tw} GROUP BY 1 ORDER BY 1""", ta)
    check(f"{tag} Trend rows", len(tr), len(rows))
    check(f"{tag} Trend sum = Total Trips tile", sum(r["total_trips"] for r in tr), s["total_trips"])
    check(f"{tag} Trend sum vs SQL", sum(r["total_trips"] for r in tr), sum(r["n"] for r in rows))
    for i in sorted({0, len(rows) // 2, len(rows) - 1}) if rows else []:
        r, q = tr[i], rows[i]
        check(f"{tag} Trend {q['d']} trips", r["total_trips"], q["n"])
        check(f"{tag} Trend {q['d']} ETA %", r["eta_success_rate"], q["eta"], 0.01)
        check(f"{tag} Trend {q['d']} active drivers", r["active_drivers"], q["drv"])

    # Top Drivers — live, Unknown placeholder excluded, ties broken by id.
    td = api("/dashboard/top-drivers", limit=10, **p)
    exp = sql(f"""SELECT t.driver_id, COUNT(*) n,
                  ROUND(SUM(t.eta_met = 1) / NULLIF(COUNT(t.eta_met), 0) * 100, 2) eta,
                  ROUND(AVG(t.avg_speed_kmph), 2) sp
                  FROM trips t JOIN drivers d ON d.id = t.driver_id
                  WHERE d.name <> 'Unknown' {win('t.trip_start', lo, hx)[0]}
                  GROUP BY t.driver_id ORDER BY n DESC, t.driver_id LIMIT 10""", ta)
    check(f"{tag} Top Drivers ids/order", [r["driver_id"] for r in td], [r["driver_id"] for r in exp])
    check(f"{tag} Top Drivers has no 'Unknown'", any(r["driver_name"] == "Unknown" for r in td), False)
    for r, q in list(zip(td, exp))[:3]:
        check(f"{tag} Top Driver {q['driver_id']} trips", r["total_trips"], q["n"])
        check(f"{tag} Top Driver {q['driver_id']} ETA %", r["eta_success_rate"], q["eta"], 0.01)
        check(f"{tag} Top Driver {q['driver_id']} speed", r["avg_speed_kmph"], q["sp"], 0.01)

    # Drill-down drawers reconcile with the tiles.
    if lo:
        for key, want in [("total_trips", s["total_trips"]), ("total_drivers", s["total_drivers"]),
                          ("total_vehicles", s["total_vehicles"])]:
            check(f"{tag} drill fleet.{key} total", api(f"/drilldown/fleet.{key}", limit=1, **p)["total"], want)
        e = api("/drilldown/fleet.eta_success_rate", limit=1, **p)
        check(f"{tag} drill ETA rate recompute", round((e["total"] - e["matched"]) / e["total"] * 100, 2),
              s["eta_success_rate"], 0.01)
        check(f"{tag} drill fleet.total_distance_km total",
              api("/drilldown/fleet.total_distance_km", limit=1, **p)["total"],
              one(f"SELECT COUNT(trip_km) FROM trips WHERE 1=1 {tw}", ta))
        check(f"{tag} drill fleet.avg_speed_kmph total",
              api("/drilldown/fleet.avg_speed_kmph", limit=1, **p)["total"],
              one(f"SELECT COUNT(avg_speed_kmph) FROM trips WHERE 1=1 {tw}", ta))

# Consignor scope (540) and an empty window.
sc = api("/dashboard/summary", date_from="2026-08-01", date_to="2026-08-31", consignor_id=540)
check("Aug cnr540 Total Trips", sc["total_trips"],
      one("SELECT COUNT(*) FROM trips WHERE cnr_id=540 AND trip_start>='2026-08-01' AND trip_start<'2026-09-01'"))
st = api("/dashboard/daily-trend", days=90, date_from="2026-08-01", date_to="2026-08-31", consignor_id=540)
check("Aug cnr540 Trend sum = tile", sum(r["total_trips"] for r in st), sc["total_trips"])
em = api("/dashboard/summary", date_from="2026-08-15", date_to="2026-08-20")
check("Empty window trips = 0", em["total_trips"], 0)
check("Empty window ETA % is null (not 0)", em["eta_success_rate"], None)
check("Empty window speed is null (not 0)", em["avg_speed_kmph"], None)

# ── ETL Sync ─────────────────────────────────────────────────────────────
ss = api("/tta/sync/status")
wm = json.loads(one("SELECT s_value FROM app_settings WHERE s_key='tta_api_sync'"))["last_synced"]
check("ETL Watermark", ss["watermark"], wm)
cfg = json.loads(one("SELECT s_value FROM app_settings WHERE s_key='tta_sync_config'"))
check("ETL Schedule enabled", ss["enabled"], cfg["enabled"])
check("ETL Interval min", ss["interval_minutes"], cfg["interval_minutes"])
check("ETL Lookback min", ss["lookback_minutes"], cfg["lookback_minutes"])
check("ETL Entities", ss["entity_ids"], cfg["entity_ids"])
last = sql("SELECT status, trips_upserted FROM tta_sync_runs WHERE s_trip_scope='ZONAL' ORDER BY id DESC LIMIT 1")
check("ETL Last run status (FIXED F8, needs restart)", ss["last_run"].get("status"),
      last[0]["status"] if last else "never")
runs = api("/tta/sync/runs", limit=10)["runs"]
db = sql("""SELECT id, trips_upserted, gps_inserted, gps_skipped, gps_failed FROM tta_sync_runs
            WHERE s_trip_scope='ZONAL' ORDER BY id DESC LIMIT 10""")
check("ETL Last 10 Runs ids", [r["id"] for r in runs], [r["id"] for r in db])
check("ETL Last 10 Runs trips_upserted sum", sum(r["trips_upserted"] for r in runs), sum(r["trips_upserted"] for r in db))
check("ETL Last 10 Runs gps_inserted sum", sum(r["gps_inserted"] for r in runs), sum(r["gps_inserted"] for r in db))
check("ETL Last 10 Runs gps_skipped sum", sum(r["gps_skipped"] for r in runs), sum(r["gps_skipped"] for r in db))
check("ETL Last 10 Runs gps_failed sum", sum(r["gps_failed"] or 0 for r in runs), sum(r["gps_failed"] or 0 for r in db))
lg = api("/tta/sync/logs", limit=300)
f = Path(lg["file"])
lines = sum(1 for ln in f.read_text(encoding="utf-8").splitlines() if ln.strip()) if f.exists() else 0
check("ETL Log event count (today)", lg["total"], lines)

# ── Migration ────────────────────────────────────────────────────────────
ms = api("/migrate/status")
for t in ["drivers", "vehicles", "locations", "customers", "trips", "waypoints", "driver_summary",
          "route_summary", "vehicle_summary", "daily_fleet_stats", "route_time_patterns",
          "ml_models", "predictions", "alerts"]:
    check(f"Migration rows {t}", ms[t], one(f"SELECT COUNT(*) FROM {t}"))
check("Migration progress running", api("/migrate/progress")["running"], False)

done()
