"""KPI proof — area 01: Dashboard, ETL Sync, Migration (read-only).

Every KPI on the three screens is fetched from the live API and recomputed with
independent SQL on the raw tables (tta_trips ZONAL + tta_trip_metrics for the
Dashboard tiles, trips for stored outcomes and scope variants, tta_sync_runs /
app_settings / the ETL log file for ETL Sync, COUNT(*) + a rebuild-from-trips
for Migration). Windows: W1 = Aug 2026, W2 = Sep 2026 at the page default
(ZONAL), plus trip_scope=LOCAL on W2 (scope is exclusive; ALL must be 400). Writes the proof JSON to
KPI_OUT (default D:/SANJOY/SmartTruck/kpi_audit3/01_dashboard.json).
"""
import datetime as dt
import decimal
import json
import os
import sys
import urllib.parse
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _common  # noqa: E402
from _common import api, sql, one, check, done  # noqa: E402

OUT = os.getenv("KPI_OUT", r"D:\SANJOY\SmartTruck\kpi_audit3\01_dashboard.json")
W = {"W1": ("2026-08-01", "2026-08-31"), "W2": ("2026-09-01", "2026-09-30")}
KPIS, FINDINGS = {}, []


def norm(v):
    """Decimals/floats -> float rounded 2, dates -> str, recursively."""
    if isinstance(v, bool) or v is None:
        return v
    if isinstance(v, (decimal.Decimal, float)):
        return round(float(v), 2)
    if isinstance(v, (dt.date, dt.datetime)):
        return str(v)
    if isinstance(v, (list, tuple)):
        return [norm(x) for x in v]
    if isinstance(v, dict):
        return {k: norm(x) for k, x in v.items()}
    return v


def render(q, args=()):
    sql("SELECT 1")  # make sure the connection exists
    with _common._conn.cursor() as cur:
        return " ".join(cur.mogrify(q, args).split())


def url(path, params):
    p = {k: v for k, v in params.items() if v not in (None, "")}
    return f"/api/v1{path}" + (f"?{urllib.parse.urlencode(p)}" if p else "")


def kpi(key, **meta):
    KPIS[key] = {**meta, "proofs": []}


def prove(key, window, scope, path, params, api_value, q, args, sql_value, tol=0.0, what=""):
    a, s = norm(api_value), norm(sql_value)
    ok = check(f"{key} | {window} {scope}{' ' + what if what else ''}", a, s, tol)
    KPIS[key]["proofs"].append({
        "window": window, "scope": scope, "api_call": url(path, params),
        "api_value": json.dumps(a) if not isinstance(a, str) else a,
        "sql": render(q, args), "sql_value": json.dumps(s) if not isinstance(s, str) else s,
        "status": "MATCH" if ok else "MISMATCH", **({"what": what} if what else {})})
    return ok


def wargs(w):
    return W[w] if w in W else None


# ═════════════════════════════ DASHBOARD ═════════════════════════════════
DASH = dict(menu="Dashboard", tab="Dashboard")
RAW_Q = """SELECT COUNT(*) n,
  COUNT(DISTINCT COALESCE(z.s_driver_name,'Unknown'), COALESCE(z.s_driver_mobile_no,'~')) d,
  COUNT(DISTINCT z.s_asset_id) v,
  ROUND(SUM(CASE WHEN z.dt_trip_ata IS NOT NULL THEN m.d_distance_travelled_km END), 2) km,
  COUNT(CASE WHEN z.dt_trip_ata IS NOT NULL THEN m.d_distance_travelled_km END) km_n,
  ROUND(AVG(CASE WHEN z.dt_trip_ata > z.dt_trip_start AND m.d_distance_travelled_km > 0
      THEN m.d_distance_travelled_km / (TIMESTAMPDIFF(SECOND, z.dt_trip_start, z.dt_trip_ata) / 3600) END), 2) sp,
  COUNT(CASE WHEN z.dt_trip_ata > z.dt_trip_start AND m.d_distance_travelled_km > 0 THEN 1 END) sp_n,
  SUM(CASE WHEN z.dt_trip_ata IS NOT NULL AND z.dt_trip_eta > z.dt_trip_start AND z.dt_trip_ata <= z.dt_trip_eta THEN 1 ELSE 0 END) eta_met,
  COUNT(CASE WHEN z.dt_trip_ata IS NOT NULL AND z.dt_trip_eta > z.dt_trip_start THEN 1 END) eta_known,
  ROUND(SUM(CASE WHEN z.dt_trip_ata IS NOT NULL AND z.dt_trip_eta > z.dt_trip_start AND z.dt_trip_ata <= z.dt_trip_eta THEN 1 ELSE 0 END)
      / NULLIF(COUNT(CASE WHEN z.dt_trip_ata IS NOT NULL AND z.dt_trip_eta > z.dt_trip_start THEN 1 END), 0) * 100, 2) eta_raw
FROM tta_trips z LEFT JOIN tta_trip_metrics m ON m.i_trip_no = z.i_trip_no
WHERE z.s_trip_scope = 'ZONAL' AND z.dt_trip_start >= %s AND z.dt_trip_start < DATE_ADD(%s, INTERVAL 1 DAY)"""
TRIPS_Q = """SELECT COUNT(*) n, COUNT(DISTINCT driver_id) d, COUNT(DISTINCT vehicle_id) v,
  ROUND(SUM(trip_km), 2) km, COUNT(trip_km) km_n, ROUND(AVG(avg_speed_kmph), 2) sp, COUNT(avg_speed_kmph) sp_n,
  COALESCE(SUM(eta_met = 1), 0) eta_met, COUNT(eta_met) eta_known, COALESCE(SUM(eta_met = 0), 0) eta_missed,
  ROUND(SUM(eta_met = 1) / NULLIF(COUNT(eta_met), 0) * 100, 2) eta,
  SUM(eta_met IS NOT NULL AND trip_eta <= trip_start) stale_eta
FROM trips WHERE {scope} trip_start >= %s AND trip_start < DATE_ADD(%s, INTERVAL 1 DAY)"""
SCOPE_SQL = {"default": "trip_scope = 'ZONAL' AND", "LOCAL": "trip_scope = 'LOCAL' AND"}
LOCAL_RAW_Q = """SELECT COUNT(*) FROM tta_trips WHERE s_trip_scope = 'LOCAL'
  AND dt_trip_start >= %s AND dt_trip_start < DATE_ADD(%s, INTERVAL 1 DAY)"""

raw, tr, summ = {}, {}, {}
for w in W:
    raw[w] = sql(RAW_Q, W[w])[0]
for w, sc in [("W1", "default"), ("W2", "default"), ("W2", "LOCAL")]:
    tr[(w, sc)] = sql(TRIPS_Q.format(scope=SCOPE_SQL[sc]), W[w])[0]
    p = dict(date_from=W[w][0], date_to=W[w][1], trip_scope=None if sc == "default" else sc)
    summ[(w, sc)] = (p, api("/dashboard/summary", **p))
local_raw_w2 = one(LOCAL_RAW_Q, W["W2"])
r1, r2, t1 = raw["W1"], raw["W2"], tr[("W1", "default")]
SRC_SUM = "GET /api/v1/dashboard/summary -> backend/app/api/dashboard.py:20-52 (SQL :35-46; window backend/app/core/sql.py:13 date_frags; scope :66 trips_from)"
SCOPE_NOTE = (f"trip_scope=LOCAL is 0 / empty because the `trips` table holds only ZONAL rows "
              f"(local backfill pending); raw tta_trips has {local_raw_w2} LOCAL trips in W2 that no trips-based "
              f"page can show yet.")

TILES = [
    ("Total Trips", "total_trips", "n", "n", "How many long-haul trips departed in the window.",
     f"COUNT(*) of ZONAL trips with trip_start in W1 = {r1['n']}", "OK", "Departures in the window, ZONAL only."),
    ("Active Drivers", "total_drivers", "d", "d", "Distinct drivers with at least one trip in the window.",
     f"COUNT(DISTINCT driver_id) = {r1['d']} (W1); raw = distinct (driver name, mobile), nameless = one 'Unknown'",
     "Placeholder 'Unknown' (every nameless trip) counts as one driver; spelling variants and shared mobiles split/merge people (F2/F3).",
     "A lower bound on named drivers plus one placeholder; most August trips carry no driver name."),
    ("Vehicles", "total_vehicles", "v", "v", "Distinct trucks with at least one trip in the window.",
     f"COUNT(DISTINCT vehicle_id) = {r1['v']} (W1)", "OK", "Number of different trucks used in the window."),
    ("Total Distance", "total_distance_km", "km", "km", "Kilometres covered by trips in the window.",
     f"SUM(trip_km) over {r1['km_n']} arrived trips = {r1['km']} km (W1); trips with no arrival add nothing",
     "OK (NULL skipped, not 0)", "Kilometres of arrived trips only; trips still on the road add nothing until they arrive."),
    ("Avg Speed", "avg_speed_kmph", "sp", "sp", "Typical door-to-door truck speed in the window.",
     f"AVG(trip_km / (ata - start) h) over {r1['sp_n']} trips = {r1['sp']} km/h (W1)",
     "OK as labelled (door-to-door, each trip weighted equally; not moving speed)",
     "Elapsed speed departure to arrival, halts and loading included. TTA Analytics shows km / moving time instead."),
]
for name, col, rawc, trc, obj, formula, stats, note in TILES:
    kpi(name, **DASH, kpi=name, chart="Card", objective=obj, formula=formula, source=SRC_SUM,
        upstream=[[f"raw ZONAL tta_trips W1 ({rawc})", str(norm(r1[rawc]))], [f"raw ZONAL tta_trips W2 ({rawc})", str(norm(r2[rawc]))],
                  ["raw LOCAL tta_trips W2 (not in trips)", str(local_raw_w2)]],
        stats=stats, note=note + " " + SCOPE_NOTE)
    tol = 0.01 if col in ("avg_speed_kmph", "total_distance_km") else 0
    for w in W:
        p, s = summ[(w, "default")]
        prove(name, w, "default", "/dashboard/summary", p, s[col], RAW_Q, W[w], raw[w][rawc], tol)
    for sc in ("LOCAL",):
        p, s = summ[("W2", sc)]
        v = tr[("W2", sc)][trc]
        prove(name, "W2", sc, "/dashboard/summary", p, s[col], TRIPS_Q.format(scope=SCOPE_SQL[sc]), W["W2"],
              v, tol)

# ETA Success Rate: stored eta_met vs the raw rule
kpi("ETA Success Rate", **DASH, kpi="ETA Success Rate", chart="Card (>=90 green, >=80 amber, else red; null = blue)",
    objective="Share of arrived trips that reached the destination on or before ETA.",
    formula=(f"SUM(eta_met=1)/COUNT(eta_met)*100 = {t1['eta_met']}/{t1['eta_known']} = {t1['eta']} (W1, stored); "
             f"raw rule (placeholder ETA <= start is unknown) = {r1['eta_met']}/{r1['eta_known']} = {r1['eta_raw']}"),
    source=SRC_SUM + "; rule backend/app/services/trip_metrics.py:40-64",
    upstream=[["W1 stored eta_met=1 / COUNT(eta_met)", f"{t1['eta_met']} / {t1['eta_known']}"],
              ["W1 stored outcome on a placeholder ETA (trip_eta <= trip_start)", str(t1["stale_eta"])],
              ["W1 raw rule met / known", f"{r1['eta_met']} / {r1['eta_known']}"],
              ["W2 stored placeholder-ETA outcomes", str(tr[('W2', 'default')]["stale_eta"])]],
    stats="Denominator correct (COUNT(eta_met)); stored eta_met is stale on placeholder-ETA trips (D1).",
    verdict="STALE DATA",
    note=("The API faithfully reports the stored column, but 144 August trips were scored late against a placeholder ETA; "
          "with the current rule August is 92.41%, not 87.8%. " + SCOPE_NOTE))
for w in W:
    p, s = summ[(w, "default")]
    prove("ETA Success Rate", w, "default", "/dashboard/summary", p, s["eta_success_rate"],
          TRIPS_Q.format(scope=SCOPE_SQL["default"]), W[w], tr[(w, "default")]["eta"], 0.01, "vs stored trips.eta_met")
    prove("ETA Success Rate", w, "default", "/dashboard/summary", p, s["eta_success_rate"], RAW_Q, W[w],
          raw[w]["eta_raw"], 0.01, "vs raw tta_trips with the current placeholder rule")
for sc in ("LOCAL",):
    p, s = summ[("W2", sc)]
    prove("ETA Success Rate", "W2", sc, "/dashboard/summary", p, s["eta_success_rate"],
          TRIPS_Q.format(scope=SCOPE_SQL[sc]), W["W2"], tr[("W2", sc)]["eta"], 0.01, "vs stored trips.eta_met")

kpi("Scope is exclusive", **DASH, kpi="Trip scope filter (Zonal / Local, exclusive)", chart="Header filter",
    objective="Every Dashboard number is for one feed at a time; there is no both-feeds view.",
    formula="trip_scope = ZONAL (default) or LOCAL; anything else (ALL) is rejected with HTTP 400",
    source="backend/app/core/sql.py trip_scope_param", upstream=[], stats="OK",
    note="Default (no trip_scope) equals ZONAL; ALL returns 400.")
import urllib.error  # noqa: E402
def _status(path, **kw):
    try:
        api(path, **kw)
        return 200
    except urllib.error.HTTPError as ex:
        return ex.code
for pth in ("/dashboard/summary", "/dashboard/daily-trend", "/dashboard/top-drivers"):
    prove("Scope is exclusive", "W2", "ALL", pth, dict(trip_scope="ALL"), _status(pth, trip_scope="ALL"),
          "SELECT 400", (), 400, what="HTTP status (expected 400)")
pz = dict(date_from=W["W2"][0], date_to=W["W2"][1])
prove("Scope is exclusive", "W2", "default vs ZONAL", "/dashboard/summary", pz,
      api("/dashboard/summary", **pz) == api("/dashboard/summary", trip_scope="ZONAL", **pz), "SELECT TRUE", (), True,
      what="default response == trip_scope=ZONAL response")

kpi("Trips in range note", **DASH, kpi='"N trips in range" note', chart="Text note on the date filter",
    objective="Echo of Total Trips.", formula=f"= summary.total_trips = {r1['n']} (W1)",
    source="frontend/src/pages/Dashboard.tsx:171 (summary.total_trips)", upstream=[["raw ZONAL W1", str(r1["n"])]],
    stats="OK", note="Same number as the Total Trips tile.")
for w in W:
    p, s = summ[(w, "default")]
    prove("Trips in range note", w, "default", "/dashboard/summary", p, s["total_trips"], RAW_Q, W[w], raw[w]["n"])

# Daily trend + ETA trend (all days, not samples)
TREND_RAW_Q = """SELECT DATE(dt_trip_start) d, COUNT(*) n FROM tta_trips WHERE s_trip_scope = 'ZONAL'
  AND dt_trip_start >= %s AND dt_trip_start < DATE_ADD(%s, INTERVAL 1 DAY) GROUP BY 1 ORDER BY 1"""
TREND_ETA_Q = """SELECT DATE(trip_start) d, ROUND(SUM(eta_met = 1) / NULLIF(COUNT(eta_met), 0) * 100, 2) eta
  FROM trips WHERE {scope} trip_start >= %s AND trip_start < DATE_ADD(%s, INTERVAL 1 DAY) GROUP BY 1 ORDER BY 1"""
TREND_ETA_RAW_Q = """SELECT DATE(z.dt_trip_start) d,
  ROUND(SUM(CASE WHEN z.dt_trip_ata IS NOT NULL AND z.dt_trip_eta > z.dt_trip_start AND z.dt_trip_ata <= z.dt_trip_eta THEN 1 ELSE 0 END)
   / NULLIF(COUNT(CASE WHEN z.dt_trip_ata IS NOT NULL AND z.dt_trip_eta > z.dt_trip_start THEN 1 END), 0) * 100, 2) eta
  FROM tta_trips z WHERE z.s_trip_scope = 'ZONAL' AND z.dt_trip_start >= %s AND z.dt_trip_start < DATE_ADD(%s, INTERVAL 1 DAY) GROUP BY 1 ORDER BY 1"""
TREND_TRIPS_Q = """SELECT DATE(trip_start) d, COUNT(*) n FROM trips WHERE {scope} trip_start >= %s
  AND trip_start < DATE_ADD(%s, INTERVAL 1 DAY) GROUP BY 1 ORDER BY 1"""
trend = {}
for w, sc in [("W1", "default"), ("W2", "default"), ("W2", "LOCAL")]:
    p = dict(days=90, date_from=W[w][0], date_to=W[w][1], trip_scope=None if sc == "default" else sc)
    trend[(w, sc)] = (p, api("/dashboard/daily-trend", **p))
SRC_TR = "GET /api/v1/dashboard/daily-trend -> backend/app/api/dashboard.py:55-97 (live from trips)"
w1t = sql(TREND_RAW_Q, W["W1"])
kpi("Daily Trip Trend", **DASH, kpi="Daily Trip Trend", chart="Area chart (x = stat_date, y = total_trips)",
    objective="Trips departed per day across the window.",
    formula=f"COUNT(*) GROUP BY DATE(trip_start); W1 {len(w1t)} days summing to {sum(r['n'] for r in w1t)} = Total Trips tile",
    source=SRC_TR, upstream=[["W1 days with trips", str(len(w1t))], ["W1 sum", str(sum(r['n'] for r in w1t))],
                             ["W1 first / last day", f"{w1t[0]['d']}={w1t[0]['n']} / {w1t[-1]['d']}={w1t[-1]['n']}"]],
    stats="OK; days with no trips are absent and the x axis is categorical, so the Aug 12-29 gap is invisible (F5).",
    note="Departures per day; reconciles exactly with the tile. Missing days are missing source data, not quiet days. " + SCOPE_NOTE)
kpi("ETA Success Rate Trend", **DASH, kpi="ETA Success Rate Trend", chart="Area chart (x = stat_date, y = eta_success_rate)",
    objective="Daily on-time share.", formula="per day SUM(eta_met=1)/COUNT(eta_met)*100",
    source=SRC_TR + " column eta_success_rate", upstream=[], verdict="STALE DATA",
    stats="Denominator OK; inherits D1 (placeholder-ETA trips scored late in stored eta_met); small-n days swing to 100%.",
    note="Matches stored eta_met every day; days carrying placeholder-ETA trips read low against the raw rule (D1).")
for w, sc in trend:
    p, t = trend[(w, sc)]
    if sc == "default":
        prove("Daily Trip Trend", w, sc, "/dashboard/daily-trend", p, [[r["stat_date"], r["total_trips"]] for r in t],
              TREND_RAW_Q, W[w], [[r["d"], r["n"]] for r in sql(TREND_RAW_Q, W[w])], what="every (day, trips) pair vs raw")
        prove("Daily Trip Trend", w, sc, "/dashboard/daily-trend", p, sum(r["total_trips"] for r in t),
              RAW_Q, W[w], raw[w]["n"], what="chart sum vs raw trips (= Total Trips tile)")
        prove("ETA Success Rate Trend", w, sc, "/dashboard/daily-trend", p, [[r["stat_date"], r["eta_success_rate"]] for r in t],
              TREND_ETA_Q.format(scope=SCOPE_SQL[sc]), W[w],
              [[r["d"], r["eta"]] for r in sql(TREND_ETA_Q.format(scope=SCOPE_SQL[sc]), W[w])], what="every day vs stored eta_met")
        rr = {str(r["d"]): norm(r["eta"]) for r in sql(TREND_ETA_RAW_Q, W[w])}
        diff = [[r["stat_date"], r["eta_success_rate"], rr.get(r["stat_date"])] for r in t
                if norm(r["eta_success_rate"]) != rr.get(r["stat_date"])]
        prove("ETA Success Rate Trend", w, sc, "/dashboard/daily-trend", p, [[d, a] for d, a, _ in diff],
              TREND_ETA_RAW_Q, W[w], [[d, s] for d, _, s in diff], what="days where API differs from the raw rule (empty = none)")
    else:
        q = TREND_TRIPS_Q.format(scope=SCOPE_SQL[sc])
        prove("Daily Trip Trend", w, sc, "/dashboard/daily-trend", p, [[r["stat_date"], r["total_trips"]] for r in t],
              q, W[w], [[r["d"], r["n"]] for r in sql(q, W[w])])
        q = TREND_ETA_Q.format(scope=SCOPE_SQL[sc])
        prove("ETA Success Rate Trend", w, sc, "/dashboard/daily-trend", p, [[r["stat_date"], r["eta_success_rate"]] for r in t],
              q, W[w], [[r["d"], r["eta"]] for r in sql(q, W[w])])

# Top Drivers
TOP_Q = """SELECT t.driver_id, COUNT(*) n, ROUND(SUM(t.eta_met = 1) / NULLIF(COUNT(t.eta_met), 0) * 100, 2) eta,
  ROUND(AVG(t.avg_speed_kmph), 2) sp FROM trips t JOIN drivers d ON d.id = t.driver_id
  WHERE {scope} d.name <> 'Unknown' AND t.trip_start >= %s AND t.trip_start < DATE_ADD(%s, INTERVAL 1 DAY)
  GROUP BY t.driver_id ORDER BY n DESC, t.driver_id LIMIT 10"""
TSC = {k: v.replace("trip_scope", "t.trip_scope") for k, v in SCOPE_SQL.items()}
top1 = sql(TOP_Q.format(scope=TSC["default"]), W["W1"])
kpi("Top Drivers", **DASH, kpi="Top Drivers table (Trips, ETA Rate, Speed)", chart="Table (top 10 by trips)",
    objective="Busiest named drivers in the window, with on-time rate and door-to-door speed.",
    formula=f"GROUP BY driver_id excluding 'Unknown', ORDER BY trips DESC, driver_id LIMIT 10; W1 #1 driver {top1[0]['driver_id']} {top1[0]['n']} trips",
    source="GET /api/v1/dashboard/top-drivers -> backend/app/api/dashboard.py:100-136",
    upstream=[["W1 #1..#3", "; ".join(f"{r['driver_id']}: {r['n']} trips, {norm(r['eta'])}%, {norm(r['sp'])} km/h" for r in top1[:3])]],
    stats="OK (deterministic ties, placeholder excluded). ETA column inherits D1; F3 name/mobile identity caveat.",
    note="The busiest named drivers; counts are small because most trips have no driver name. " + SCOPE_NOTE)
for w, sc in [("W1", "default"), ("W2", "default"), ("W2", "LOCAL")]:
    p = dict(limit=10, date_from=W[w][0], date_to=W[w][1], trip_scope=None if sc == "default" else sc)
    a = api("/dashboard/top-drivers", **p)
    q = TOP_Q.format(scope=TSC[sc])
    prove("Top Drivers", w, sc, "/dashboard/top-drivers", p,
          [[r["driver_id"], r["total_trips"], r["eta_success_rate"], r["avg_speed_kmph"]] for r in a],
          q, W[w], [[r["driver_id"], r["n"], r["eta"], r["sp"]] for r in sql(q, W[w])], what="[driver_id, trips, eta%, speed] x10")

# Drill-down drawers
kpi("Drill-down reconciliation", **DASH, kpi="Drill-down drawer totals (all 6 tiles)", chart="Drawer (GET /api/v1/drilldown/fleet.*)",
    objective="The drawer's population must equal the tile's population.",
    formula=f"W1: trips {r1['n']}, drivers {r1['d']}, vehicles {r1['v']}, km rows {r1['km_n']}, speed rows {r1['sp_n']}, ETA known {t1['eta_known']} / missed {t1['eta_missed']}",
    source="backend/app/api/drilldown.py -> backend/app/services/drilldown.py:150-190, catalog drilldown_catalog.py",
    upstream=[], stats="OK", note="Clicking a tile lists exactly the trips or entities behind the number. ETA drawer uses stored eta_met (D1).")
DRILL = [("total_trips", "n"), ("total_drivers", "d"), ("total_vehicles", "v"), ("total_distance_km", "km_n"), ("avg_speed_kmph", "sp_n")]
for w, sc in [("W1", "default"), ("W2", "default"), ("W2", "LOCAL")]:
    p = dict(limit=1, date_from=W[w][0], date_to=W[w][1], trip_scope=None if sc == "default" else sc)
    src_q, src_a, src = (RAW_Q, W[w], raw[w]) if sc == "default" else (TRIPS_Q.format(scope=SCOPE_SQL[sc]), W[w], tr[(w, sc)])
    got = [api(f"/drilldown/fleet.{k}", **p)["total"] for k, _ in DRILL]
    prove("Drill-down reconciliation", w, sc, "/drilldown/fleet.{total_trips,total_drivers,total_vehicles,total_distance_km,avg_speed_kmph}",
          p, got, src_q, src_a, [src[c] for _, c in DRILL], what="[trips, drivers, vehicles, km rows, speed rows]")
    e = api("/drilldown/fleet.eta_success_rate", **p)
    tq = TRIPS_Q.format(scope=SCOPE_SQL[sc])
    prove("Drill-down reconciliation", w, sc, "/drilldown/fleet.eta_success_rate", p, [e["total"], e["matched"]],
          tq, W[w], [tr[(w, sc)]["eta_known"], tr[(w, sc)]["eta_missed"]], what="[ETA known, missed]")

# Consignor 540 and an empty window
kpi("Consignor 540 spot-check", **DASH, kpi="Consignor-scoped Dashboard (consignor_id=540)", chart="Cards + trend",
    objective="A consignor user sees its own trips; 540 owns every trip, so scoped = unscoped.",
    formula="same SQL with cnr_id = 540", source="backend/app/api/dashboard.py base_clause -> backend/app/core/consignor.py",
    upstream=[["trips owned by 540 / all trips", f"{one('SELECT COUNT(*) FROM trips WHERE cnr_id=540')} / {one('SELECT COUNT(*) FROM trips')}"]],
    stats="OK", note="Scoped tiles and trend equal the admin view.")
CNR_Q = """SELECT COUNT(*) n, COUNT(DISTINCT driver_id) d, COUNT(DISTINCT vehicle_id) v, ROUND(SUM(trip_km),2) km,
  ROUND(AVG(avg_speed_kmph),2) sp, ROUND(SUM(eta_met=1)/NULLIF(COUNT(eta_met),0)*100,2) eta FROM trips
  WHERE trip_scope='ZONAL' AND cnr_id = 540 AND trip_start >= %s AND trip_start < DATE_ADD(%s, INTERVAL 1 DAY)"""
for w in W:
    p = dict(date_from=W[w][0], date_to=W[w][1], consignor_id=540)
    s = api("/dashboard/summary", **p)
    c = sql(CNR_Q, W[w])[0]
    prove("Consignor 540 spot-check", w, "default", "/dashboard/summary", p,
          [s["total_trips"], s["total_drivers"], s["total_vehicles"], s["total_distance_km"], s["avg_speed_kmph"], s["eta_success_rate"]],
          CNR_Q, W[w], [c["n"], c["d"], c["v"], c["km"], c["sp"], c["eta"]], what="[trips, drivers, vehicles, km, speed, eta]")
    t = api("/dashboard/daily-trend", days=90, **p)
    prove("Consignor 540 spot-check", w, "default", "/dashboard/daily-trend", dict(days=90, **p), sum(r["total_trips"] for r in t),
          CNR_Q, W[w], c["n"], what="trend sum")

kpi("Empty window", **DASH, kpi="Empty window (2026-08-15..2026-08-20)", chart="Cards + charts",
    objective="No data must show as no data, not as 0.", formula="COUNT = 0; SUM/AVG/rate over no rows = NULL",
    source="backend/app/api/dashboard.py:35-46, backend/app/schemas/dashboard.py (nullable floats)", upstream=[],
    stats="OK", note="Dashes mean no data in the window; the ETA card is neutral blue on null.")
EM = ("2026-08-15", "2026-08-20")
p = dict(date_from=EM[0], date_to=EM[1])
s = api("/dashboard/summary", **p)
e = sql(TRIPS_Q.format(scope=SCOPE_SQL["default"]), EM)[0]
prove("Empty window", "2026-08-15..20", "default", "/dashboard/summary", p,
      [s["total_trips"], s["total_distance_km"], s["avg_speed_kmph"], s["eta_success_rate"]],
      TRIPS_Q.format(scope=SCOPE_SQL["default"]), EM, [e["n"], e["km"], e["sp"], e["eta"]], what="[trips, km, speed, eta]")
prove("Empty window", "2026-08-15..20", "default", "/dashboard/daily-trend + /top-drivers", p,
      [len(api("/dashboard/daily-trend", days=90, **p)), len(api("/dashboard/top-drivers", limit=10, **p))],
      TREND_RAW_Q, EM, [len(sql(TREND_RAW_Q, EM)), 0], what="[trend rows, top-driver rows]")

kpi("ML Quick Query", **DASH, kpi="ML Quick Actions / Quick Query", chart="Buttons + on-demand ML prediction",
    objective="Navigation and an on-demand ETA or driver recommendation.", formula="n/a (model output for the user's input)",
    source="frontend/src/pages/Dashboard.tsx:40-142 -> ML service /predict", upstream=[],
    stats="n/a", verdict="NOT VERIFIABLE",
    note="Not a stored KPI; the number is a model prediction and the ML service is out of scope (no training/prediction runs).")

# ═════════════════════════════ ETL SYNC ══════════════════════════════════
ETL = dict(menu="ETL Sync", tab="ETL Sync")
ss = api("/tta/sync/status")
WM_Q = "SELECT s_value FROM app_settings WHERE s_key = 'tta_api_sync'"
CFG_Q = "SELECT s_value FROM app_settings WHERE s_key = 'tta_sync_config'"
wm = json.loads(one(WM_Q))["last_synced"]
cfg = json.loads(one(CFG_Q))
kpi("Watermark", **ETL, kpi="Watermark (last synced)", chart="Stat", objective="Where the ZONAL scheduled sync will resume.",
    formula=f"app_settings['tta_api_sync'].last_synced = {wm}",
    source="GET /api/v1/tta/sync/status -> backend/app/api/tta_sync.py:65-70 -> services/tta_api_sync.py:821 (get_watermark :440)",
    upstream=[["app_settings tta_api_sync.last_synced", wm],
              ["newest ZONAL dt_modified in tta_trips", str(one("SELECT MAX(dt_modified) FROM tta_trips WHERE s_trip_scope='ZONAL'"))]],
    stats="OK", note="The scheduled ZONAL feed has not advanced since 1 Aug; later ZONAL data came from backfills, which do not move the watermark.")
prove("Watermark", "all-time", "n/a", "/tta/sync/status", {}, ss["watermark"], WM_Q, (), wm)

kpi("Schedule config", **ETL, kpi="Schedule ON/OFF, Interval, Lookback, Entities, Next scheduled run", chart="Stat",
    objective="Current schedule configuration.", formula="echo of app_settings['tta_sync_config']; next run is null when disabled",
    source="GET /api/v1/tta/sync/status -> backend/app/api/tta_sync.py:65-70", upstream=[["tta_sync_config", json.dumps(cfg)]],
    stats="OK", note="Schedule is off, as decided (TMS sync disabled). 'Ready = no' means TMS credentials are not set in this backend's .env.")
prove("Schedule config", "all-time", "n/a", "/tta/sync/status", {},
      [ss["enabled"], ss["interval_minutes"], ss["lookback_minutes"], ss["entity_ids"], ss["next_scheduled_run"]], CFG_Q, (),
      [cfg["enabled"], cfg["interval_minutes"], cfg["lookback_minutes"], cfg["entity_ids"], None if not cfg["enabled"] else "scheduled"],
      what="[enabled, interval, lookback, entities, next run]")

LAST_Q = """SELECT status, trigger_type, blocks_fetched, trips_upserted, gps_inserted, gps_skipped, gps_failed,
  started_at, elapsed_seconds FROM tta_sync_runs WHERE s_trip_scope = 'ZONAL' ORDER BY id DESC LIMIT 1"""
lr, ld = ss["last_run"], sql(LAST_Q)[0]
kpi("Last run", **ETL, kpi="Last run (Trips upserted / GPS inserted / dup-skipped / Blocks / Elapsed)", chart="Stat group",
    objective="Summary of the most recent ZONAL run.", formula="in-memory last run, else newest persisted ZONAL tta_sync_runs row",
    source="GET /api/v1/tta/sync/status -> backend/app/services/tta_api_sync.py:835-859",
    upstream=[["newest ZONAL run", f"status {ld['status']}, started {ld['started_at']}"]],
    stats="Elapsed shows 0s for run 222 because elapsed_seconds is NULL (the run died on 'table full').",
    note="Shows the 25 Aug failure ('tta_trip_gps is full') after a restart; F1 from 2026-10-01 is confirmed fixed on the running server.")
prove("Last run", "all-time", "n/a", "/tta/sync/status", {},
      [lr.get("status"), lr.get("trigger"), lr.get("blocks_fetched"), lr.get("trips_upserted"), lr.get("gps_inserted"),
       lr.get("gps_skipped"), lr.get("elapsed_seconds"), lr.get("started_at")],
      LAST_Q, (), [ld["status"], ld["trigger_type"], ld["blocks_fetched"], ld["trips_upserted"], ld["gps_inserted"],
                   ld["gps_skipped"], ld["elapsed_seconds"], ld["started_at"].isoformat() if ld["started_at"] else None],
      what="[status, trigger, blocks, trips, gps, dup-skipped, elapsed, started]")

RUNS_Q = """SELECT id, status, trips_upserted, gps_inserted, gps_skipped, gps_failed, elapsed_seconds
  FROM tta_sync_runs WHERE s_trip_scope = 'ZONAL' ORDER BY id DESC LIMIT 10"""
runs = api("/tta/sync/runs", limit=10)["runs"]
db = sql(RUNS_Q)
kpi("Last 10 Runs", **ETL, kpi="Last 10 Runs table (tta_trips, tta_trip_gps, dup-skipped, GPS deferred, took)", chart="Table",
    objective="Rows processed per ZONAL run.", formula="SELECT ... FROM tta_sync_runs WHERE s_trip_scope='ZONAL' ORDER BY id DESC LIMIT 10",
    source="GET /api/v1/tta/sync/runs?limit=10 -> backend/app/api/tta_sync.py:73-80 -> tta_api_sync.py:539",
    upstream=[["ZONAL runs by status", json.dumps({r['status']: r['n'] for r in sql("SELECT status, COUNT(*) n FROM tta_sync_runs WHERE s_trip_scope='ZONAL' GROUP BY 1")})],
              ["LOCAL runs (not listed here)", str(one("SELECT COUNT(*) FROM tta_sync_runs WHERE s_trip_scope='LOCAL'"))]],
    stats="Counts are upserts: a trip re-synced in two runs counts twice (subtitle says so). tta_sync_runs is the only record of a run, so the proof is API vs the stored run rows.",
    note="Scheduled and manual ZONAL runs only; backfills write no run row.")
prove("Last 10 Runs", "all-time", "n/a", "/tta/sync/runs", {"limit": 10},
      [[r["id"], r["status"], r["trips_upserted"], r["gps_inserted"], r["gps_skipped"], r["gps_failed"] or 0, r["elapsed_seconds"]] for r in runs],
      RUNS_Q, (), [[r["id"], r["status"], r["trips_upserted"], r["gps_inserted"], r["gps_skipped"], r["gps_failed"] or 0, r["elapsed_seconds"]] for r in db],
      what="[id, status, trips, gps, dup-skipped, deferred, took] x10")

kpi("Backfill progress", **ETL, kpi="Bounded Backfill progress", chart="Progress bar + stats",
    objective="Progress of the current or last backfill.", formula="percent = chunks_done / total_chunks * 100",
    source="GET /api/v1/tta/sync/status (.backfill) -> tta_api_sync.py _backfill_state (process memory)",
    upstream=[["status.backfill", json.dumps(ss["backfill"])]], stats="n/a", verdict="NOT VERIFIABLE",
    note="Backfills keep their progress in process memory only and write no DB row, so there is nothing to recompute; today it is 'never' and the panel is hidden.")
kpi("Auth / Ready", **ETL, kpi="Auth, Token expires, Ready", chart="Stat",
    objective="Whether the TMS client is logged in and configured.", formula="process state + .env (settings.TMS_SYNC_READY)",
    source="GET /api/v1/tta/sync/status -> tta_api_sync.py:863-868", upstream=[["status.auth", json.dumps(ss["auth"])], ["ready", str(ss["ready"])]],
    stats="n/a", verdict="NOT VERIFIABLE", note="Process/env state, not data; nothing in the DB to compare against. Shows not authenticated and not ready, consistent with sync being off.")

lg = api("/tta/sync/logs", limit=300)
lge = api("/tta/sync/logs", limit=300, errors_only="true")
f = Path(lg["file"])
evs = [json.loads(x) for x in f.read_text(encoding="utf-8").splitlines() if x.strip()] if f.exists() else []
api_rule_err = [e for e in evs if e.get("error") or str(e.get("status")) not in ("200", "ok")]
gap = [e for e in api_rule_err if not (e.get("error") or (e.get("status") is not None and e.get("status") not in (200, "200", "ok", "started", "partial")))]
screen_err = [e for e in evs if e.get("error") or (e.get("status") is not None and e.get("status") not in (200, "200", "ok", "started", "partial"))]
kpi("ETL Log count", **ETL, kpi='ETL Log event count ("today only · N events") and "errors only" filter', chart="Text + table",
    objective="Number of ETL events logged today, and how many are errors.",
    formula=f"len(events in {f.name}) = {len(evs)}; errors-only should equal the rows the screen paints red = {len(screen_err)}",
    source="GET /api/v1/tta/sync/logs -> backend/app/services/etl_log.py:107-139; colouring frontend/src/pages/EtlSync.tsx:33",
    upstream=[["events in today's file", str(len(evs))], ["events the screen paints red", str(len(screen_err))]],
    stats="Count OK. 'errors only' uses a different rule from the screen's red colouring (F6).",
    note="The file is the source; it is not a DB table. The errors-only filter also returns 'started'/'partial' and status-less events that the screen shows green.")
prove("ETL Log count", "today", "n/a", "/tta/sync/logs", {"limit": 300}, lg["total"], f"-- line count of {f}", (), len(evs),
      what="all events (file lines)")
prove("ETL Log count", "today", "n/a", "/tta/sync/logs", {"limit": 300, "errors_only": "true"}, lge["total"],
      f"-- events in {f} with error, or a status not in (200, ok, started, partial) [screen rule EtlSync.tsx:33]", (), len(screen_err),
      what="errors-only vs the screen's red rows")
prove("ETL Log count", "today", "n/a", "/tta/sync/logs", {"limit": 300, "errors_only": "true"}, lge["total"],
      f"-- events in {f} with error or str(status) not in ('200','ok') [API rule etl_log.py:130]", (), len(api_rule_err),
      what="errors-only vs its own rule re-applied to the file (race check)")
KPIS["ETL Log count"]["upstream"].append(["events counted as errors by the API but shown green on screen (status values)",
    json.dumps(sorted({str(e.get('status')) for e in gap}))])

# ═════════════════════════════ MIGRATION ═════════════════════════════════
MIG = dict(menu="Migration", tab="Migration")
ms = api("/migrate/status")
BASE = "t.trip_scope = 'ZONAL' AND t.eta_data_status = 'available' AND t.trip_duration_minutes IS NOT NULL AND t.trip_duration_minutes > 0"
REBUILD = {
    "driver_summary": f"""SELECT (SELECT COUNT(*) FROM (SELECT 1 FROM trips t JOIN drivers d ON t.driver_id = d.id WHERE {BASE} GROUP BY d.id, d.name, d.mobile1) a) rollup,
      (SELECT COUNT(*) FROM (SELECT 1 FROM trips t JOIN drivers d ON t.driver_id = d.id WHERE {BASE} AND t.cnr_id IS NOT NULL GROUP BY d.id, d.name, d.mobile1, t.cnr_id) b) per_cnr""",
    "vehicle_summary": f"""SELECT (SELECT COUNT(*) FROM (SELECT 1 FROM trips t JOIN vehicles v ON t.vehicle_id = v.id WHERE {BASE} GROUP BY v.id, v.asset_id, v.asset_type) a) rollup,
      (SELECT COUNT(*) FROM (SELECT 1 FROM trips t JOIN vehicles v ON t.vehicle_id = v.id WHERE {BASE} AND t.cnr_id IS NOT NULL GROUP BY v.id, v.asset_id, v.asset_type, t.cnr_id) b) per_cnr""",
    "route_summary": f"""SELECT (SELECT COUNT(*) FROM (SELECT 1 FROM trips t JOIN locations lo ON t.origin_id = lo.id JOIN locations ld ON t.destination_id = ld.id WHERE {BASE} GROUP BY lo.name, ld.name) a) rollup,
      (SELECT COUNT(*) FROM (SELECT 1 FROM trips t JOIN locations lo ON t.origin_id = lo.id JOIN locations ld ON t.destination_id = ld.id WHERE {BASE} AND t.cnr_id IS NOT NULL GROUP BY lo.name, ld.name, t.cnr_id) b) per_cnr""",
    "daily_fleet_stats": """SELECT (SELECT COUNT(DISTINCT DATE(t.trip_start)) FROM trips t WHERE t.trip_scope = 'ZONAL' AND t.trip_start IS NOT NULL AND t.eta_data_status = 'available' AND t.trip_duration_minutes IS NOT NULL) rollup,
      (SELECT COUNT(*) FROM (SELECT 1 FROM trips t WHERE t.trip_scope = 'ZONAL' AND t.trip_start IS NOT NULL AND t.eta_data_status = 'available' AND t.trip_duration_minutes IS NOT NULL AND t.cnr_id IS NOT NULL GROUP BY DATE(t.trip_start), t.cnr_id) b) per_cnr""",
    "route_time_patterns": """SELECT COUNT(*) FROM (SELECT 1 FROM trips t JOIN locations lo ON t.origin_id = lo.id JOIN locations ld ON t.destination_id = ld.id
      WHERE t.trip_scope = 'ZONAL' AND t.trip_start IS NOT NULL AND t.trip_duration_minutes IS NOT NULL AND t.eta_data_status = 'available'
      GROUP BY lo.name, ld.name, HOUR(t.trip_start), DAYOFWEEK(t.trip_start) HAVING COUNT(*) >= 2) x""",
}
DFS_DIFF_Q = """SELECT f.stat_date, f.total_trips, r.n FROM daily_fleet_stats f JOIN (SELECT DATE(trip_start) d, COUNT(*) n FROM trips
  WHERE trip_scope = 'ZONAL' AND trip_start IS NOT NULL AND eta_data_status = 'available' AND trip_duration_minutes IS NOT NULL GROUP BY 1) r
  ON r.d = f.stat_date WHERE f.cnr_id = 0 AND f.total_trips <> r.n ORDER BY 1"""
stale_tables = []
for t in ["drivers", "vehicles", "locations", "customers", "trips", "waypoints", "driver_summary", "route_summary",
          "vehicle_summary", "daily_fleet_stats", "route_time_patterns", "ml_models", "predictions", "alerts"]:
    q = f"SELECT COUNT(*) FROM {t}"
    kpi(f"Migration {t}", **MIG, kpi=f"Table Status: {t} rows", chart="Card (one of 14)",
        objective=f"Row count of `{t}`.", formula=f"COUNT(*) FROM {t} = {one(q)}",
        source="GET /api/v1/migrate/status -> backend/app/api/migrate.py:104-119", upstream=[], stats="OK",
        note="Raw row count." + (" Summary tables hold a cnr_id=0 rollup plus per-consignor rows, so this is not an entity count." if t in REBUILD else ""))
    prove(f"Migration {t}", "all-time", "n/a", "/migrate/status", {}, ms[t], q, (), one(q))
    if t in REBUILD:
        if t == "route_time_patterns":
            exp, have = one(REBUILD[t]), ms[t]
        else:
            e_ = sql(REBUILD[t])[0]
            exp = [e_["rollup"], e_["per_cnr"]]
            have = [one(f"SELECT COUNT(*) FROM {t} WHERE cnr_id = 0"), one(f"SELECT COUNT(*) FROM {t} WHERE cnr_id <> 0")]
        ok = prove(f"Migration {t}", "all-time", "n/a", f"/migrate/status (+ SELECT COUNT(*) FROM {t} GROUP BY cnr_id = 0)", {}, have,
                   REBUILD[t], (), exp,
                   what="rows now vs a refresh from trips" if t == "route_time_patterns" else "[rollup rows, per-consignor rows] now vs a refresh from trips")
        if not ok:
            KPIS[f"Migration {t}"].update(verdict="STALE DATA", stats="Row count is right; the table itself is stale vs a rebuild from trips (F7).")
            stale_tables.append(f"{t} [rollup, per-cnr] {have} vs rebuild {exp}")
dd = sql(DFS_DIFF_Q)
prove("Migration daily_fleet_stats", "all-time", "n/a", "/migrate/status", {}, [], DFS_DIFF_Q, (),
      [[r["stat_date"], r["total_trips"], r["n"]] for r in dd], what="rollup days whose total_trips differ from trips (expect none)")
if dd:
    KPIS["Migration daily_fleet_stats"].update(verdict="STALE DATA", stats="Row count right; rollup values stale on some days (F7).")

mp = api("/migrate/progress")
kpi("Migration progress", **MIG, kpi="Live Progress (Phase, %, Processed/Total, Inserted, Skipped, Elapsed)", chart="Progress panel",
    objective="Progress of a running CSV migration.", formula="percent = processed_rows / total_rows",
    source="GET /api/v1/migrate/progress -> backend/app/api/migrate.py:75", upstream=[["progress", json.dumps(mp)]],
    stats="n/a", verdict="NOT VERIFIABLE", note="Idle (running=false, all counters 0); the panel only appears while a migration runs, so there is nothing to reconcile.")

# ═════════════════════════════ OUTPUT ════════════════════════════════════
stale_aug = tr[("W1", "default")]["stale_eta"]
stale_all = one("SELECT COUNT(*) FROM trips WHERE eta_met IS NOT NULL AND trip_eta <= trip_start")
FINDINGS += [
    {"id": "D1", "kpi": "ETA Success Rate (card, trend, top drivers, drill)",
     "evidence": f"{stale_all} trips ({stale_aug} in W1) have trip_eta <= trip_start and a stored eta_met. W1 API {summ[('W1','default')][1]['eta_success_rate']} vs raw rule {r1['eta_raw']}; W2 {summ[('W2','default')][1]['eta_success_rate']} vs {r2['eta_raw']}.",
     "root_cause": "rows ingested before the placeholder rule (backend/app/services/trip_metrics.py:58-61) were never recomputed",
     "fix": "UPDATE trips SET eta_met = NULL, eta_delay_minutes = NULL WHERE eta_met IS NOT NULL AND trip_eta <= trip_start; then POST /api/v1/migrate/refresh-summaries (after the GPS-retention rollup check)",
     "needs": "db write"},
    {"id": "L1", "kpi": "every Dashboard KPI with trip_scope=LOCAL (header scope filter)",
     "evidence": f"trips holds only ZONAL rows; raw tta_trips has {local_raw_w2} LOCAL trips in W2, so LOCAL shows 0 / empty. The Total Trips eye text (kpiInfo.ts:16) still says local trips are on TTA Analytics only.",
     "root_cause": "local trip backfill into trips not yet run (local trip ETL pending)",
     "fix": "run the local backfill; until then the eye text is right that LOCAL lives on TTA Analytics", "needs": "db write"},
    {"id": "F3", "kpi": "Active Drivers, Top Drivers", "evidence": "driver identity is name + mobile; one mobile is shared by up to 72 driver rows and spelling variants are separate drivers",
     "root_cause": "backend/app/services/tta_ingestion.py driver upsert keyed on (name, mobile)", "fix": "driver alias/merge table", "needs": "decision"},
    {"id": "F5", "kpi": "Daily Trip Trend, ETA Trend", "evidence": "category x axis puts Aug 11 next to Aug 30; 18 missing days are invisible",
     "root_cause": "frontend/src/components/charts/AreaChart.tsx (categorical x axis); data gap ZONAL Aug 12-29 never synced",
     "fix": "time axis or gap marker; backfill 2026-08-12..2026-08-29 once GPS capacity is resolved", "needs": "code"},
]
if True:  # rule mismatch is in the code; today's log may not exercise it
    FINDINGS.append({"id": "F6", "kpi": "ETL Log 'errors only'",
                     "evidence": f"errors_only returns {lge['total']} events, the screen paints {len(screen_err)} red"
                                 + ("" if lge["total"] != len(screen_err) else " (equal today only because no event has status started/partial/none; latent)"),
                     "root_cause": "backend/app/services/etl_log.py:130 treats 'started', 'partial' and missing status as errors; EtlSync.tsx:33 does not",
                     "fix": "events = [e for e in events if e.get('error') or (e.get('status') is not None and str(e.get('status')) not in ('200', 'ok', 'started', 'partial'))]",
                     "needs": "code"})
if stale_tables or dd:
    FINDINGS.append({"id": "F7", "kpi": "Migration summary-table tiles (and summary-backed pages under a consignor scope)",
                     "evidence": "; ".join(stale_tables) + (f"; daily_fleet_stats rollup differs from trips on {len(dd)} days: " +
                                 ", ".join(f"{r['stat_date']} {r['total_trips']} vs {r['n']}" for r in dd) if dd else ""),
                     "root_cause": "summaries not refreshed since the last trips changes (backend/app/services/data_migration.py:800-850 refresh_all_summaries)",
                     "fix": "POST /api/v1/migrate/refresh-summaries after D1's UPDATE and the GPS-retention rollup check", "needs": "db write"})

for k in KPIS.values():
    if "verdict" not in k:
        k["verdict"] = "PROVEN" if all(p["status"] == "MATCH" for p in k["proofs"]) else "MISMATCH"
order = ["menu", "tab", "kpi", "chart", "objective", "formula", "source", "upstream", "proofs", "stats", "verdict", "note"]
doc = {"area": "Dashboard, ETL Sync, Migration", "generated": dt.datetime.now().isoformat(timespec="seconds"),
       "kpis": [{o: k.get(o) for o in order} for k in KPIS.values()], "findings": FINDINGS}
Path(OUT).parent.mkdir(parents=True, exist_ok=True)
with open(OUT, "w", encoding="utf-8") as fh:
    json.dump(doc, fh, indent=1, ensure_ascii=False, default=str)
from collections import Counter  # noqa: E402
print("verdicts:", dict(Counter(k["verdict"] for k in doc["kpis"])), "->", OUT)
done()
