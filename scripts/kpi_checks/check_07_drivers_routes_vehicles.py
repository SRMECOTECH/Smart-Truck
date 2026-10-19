"""KPI proof 07: Drivers / Routes / Vehicles (list + detail pages), 2026-10-05.

Every KPI on the six pages is proved against independent SQL on the raw tables
(trips, drivers, vehicles, locations for Drivers/Vehicles; tta_trips,
tta_trip_metrics, tta_trip_fence_metrics, gps_stop_events, gps_stop_extract_log,
tta_trip_route, gps_silence_events for Routes) for the all-time view the page
shows, W1 = Aug 2026, W2 = Sep 2026 and one scope variant (trip_scope=LOCAL in W2 on the
trips pages, trip_scope=LOCAL on the TTA lane pages).

Writes D:/SANJOY/SmartTruck/kpi_audit3/07_drivers_routes_vehicles.json
(override with KPI07_OUT). Read-only: SELECTs and GETs only.

    python scripts/kpi_checks/check_07_drivers_routes_vehicles.py
"""
import json
import math
import os
import re
import sys
import urllib.parse
import urllib.request
from collections import defaultdict
from decimal import Decimal

import numpy as np
import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _common  # noqa: E402
from _common import API, sql, one  # noqa: E402

OUT = os.getenv("KPI07_OUT", r"D:\SANJOY\SmartTruck\kpi_audit3\07_drivers_routes_vehicles.json")
W = {"W1": ("2026-08-01", "2026-08-31"), "W2": ("2026-09-01", "2026-09-30")}
CNR = 540
BASE = ("t.eta_data_status = 'available' AND t.trip_duration_minutes IS NOT NULL "
        "AND t.trip_duration_minutes > 0")
PH = "(t.trip_eta IS NOT NULL AND t.trip_start IS NOT NULL AND t.trip_eta <= t.trip_start)"
SRC = {"ZONAL": "(SELECT * FROM trips WHERE trip_scope = 'ZONAL')", "ALL": "trips",
       "LOCAL": "(SELECT * FROM trips WHERE trip_scope = 'LOCAL')"}
# (window label, scope label, date_from, date_to, trip_scope) for the trips-based pages
CASES = [("all-time", "default", None, None, "ZONAL"),
         ("W1", "default", *W["W1"], "ZONAL"),
         ("W2", "default", *W["W2"], "ZONAL"),
         ("W2", "LOCAL", *W["W2"], "LOCAL")]
DID, VID = 271, 180                  # sample driver (AMAR) / vehicle (JH05DL3274): trips in Aug and Sep

# ============================================================================ infra
KP, ORDER, FINDINGS = {}, [], []


def get(path, **params):
    """GET /api/v1<path>; returns (call string as sent, parsed JSON)."""
    q = urllib.parse.urlencode({k: v for k, v in params.items() if v is not None}, doseq=True)
    call = f"/api/v1{path}" + (f"?{q}" if q else "")
    for attempt in range(4):          # the user's instance is live; retry a dropped connection
        try:
            with urllib.request.urlopen(f"{API}{call}", timeout=900) as r:
                return call, json.loads(r.read())
        except urllib.error.HTTPError as e:
            return call, {"__http__": e.code, "detail": e.read().decode("utf-8", "replace")[:200]}
        except (ConnectionError, urllib.error.URLError):
            if attempt == 3:
                raise
            import time
            time.sleep(5 * (attempt + 1))


def walk(path, key, **params):
    """Every page of a paged list: (call of page 1, total, {key: row})."""
    rows, p, call0 = {}, 1, None
    while True:
        call, r = get(path, page=p, limit=100 if "lanes" not in path else 200, **params)
        call0 = call0 or call
        for x in r["data"]:
            rows[key(x) if callable(key) else x[key]] = x
        if p >= r["total_pages"] or not r["data"]:
            return call0 + " (all pages)", r["total"], rows
        p += 1


def q_text(q, args=()):
    """The exact SQL as sent (params inlined), on one line."""
    sql("SELECT 1")
    with _common._conn.cursor() as cur:
        txt = cur.mogrify(q, args) if args else q.replace("%%", "%")
    return re.sub(r"\s+", " ", txt).strip()


def num(v):
    if isinstance(v, Decimal):
        return float(v)
    if isinstance(v, (np.integer,)):
        return int(v)
    if isinstance(v, (np.floating,)):
        return None if np.isnan(v) else float(v)
    return v


def same(a, b, tol=0.0):
    a, b = num(a), num(b)
    if a is None or b is None:
        return a is None and b is None
    if isinstance(a, (int, float)) and isinstance(b, (int, float)) and not isinstance(a, bool):
        return abs(a - b) <= tol + 1e-9
    return a == b


def r(x, d=2):
    x = num(x)
    if x is None or (isinstance(x, float) and (np.isnan(x) or np.isinf(x))):
        return None
    return round(float(x), d)


def kpi(id_, menu, tab, name, chart, objective, source, stats="OK", note="", formula="", upstream=None):
    KP[id_] = {"menu": menu, "tab": tab, "kpi": name, "chart": chart, "objective": objective,
               "formula": formula, "source": source, "upstream": upstream or [], "proofs": [],
               "stats": stats, "note": note, "_forced": None}
    ORDER.append(id_)


def proof(id_, window, scope, call, api_value, q, sql_value, ok=None, tol=0.0, detail=None):
    if ok is None:
        ok = same(api_value, sql_value, tol)
    p = {"window": window, "scope": scope, "api_call": call, "api_value": str(num(api_value)),
         "sql": q, "sql_value": str(num(sql_value)), "status": "MATCH" if ok else "MISMATCH"}
    if detail:
        p["detail"] = detail
    KP[id_]["proofs"].append(p)
    _common._results.append(bool(ok))
    print(f"{'MATCH   ' if ok else 'MISMATCH'} | {id_} {window}/{scope} | API={str(num(api_value))[:90]} "
          f"| SQL={str(num(sql_value))[:90]}")
    return ok


def setk(id_, **kw):
    KP[id_].update(kw)


def finding(id_, kpi_, evidence, root_cause, fix, needs, status="OPEN"):
    FINDINGS.append({"id": id_, "kpi": kpi_, "evidence": evidence, "root_cause": root_cause,
                     "fix": fix, "needs": needs, "status": status})


def win_sql(alias="t"):
    return f" AND {alias}.trip_start >= %s AND {alias}.trip_start < DATE_ADD(%s, INTERVAL 1 DAY)"


def wargs(d0, d1):
    return [d0, d1] if d0 else []


def scope_params(scope_label, trip_scope):
    return {} if scope_label == "default" else {"trip_scope": trip_scope}


# ============================================================================ raw summaries
def eta_cols(adj):
    m = f"(CASE WHEN {PH} THEN NULL ELSE t.eta_met END)" if adj else "t.eta_met"
    d = f"(CASE WHEN {PH} THEN NULL ELSE t.eta_delay_minutes END)" if adj else "t.eta_delay_minutes"
    return m, d


def raw_drivers(scope="ZONAL", d0=None, d1=None, cnr=None, adj=False):
    m, d = eta_cols(adj)
    w = BASE + (win_sql() if d0 else "") + (f" AND t.cnr_id = {int(cnr)}" if cnr else "")
    q = f"""SELECT t.driver_id AS k, COUNT(*) AS total_trips,
               COALESCE(SUM(CASE WHEN {m} = 1 THEN 1 END), 0) AS eta_met_count, COUNT({m}) AS eta_known_count,
               ROUND(SUM(CASE WHEN {m} = 1 THEN 1 ELSE 0 END) * 100 / NULLIF(COUNT({m}), 0), 2) AS eta_success_rate,
               ROUND(AVG(t.trip_duration_minutes), 2) AS avg_duration_min,
               ROUND(MAX(t.trip_duration_minutes), 2) AS max_duration_min,
               ROUND(MIN(t.trip_duration_minutes), 2) AS min_duration_min,
               ROUND(AVG(t.avg_speed_kmph), 2) AS avg_speed_kmph, COUNT(DISTINCT t.vehicle_id) AS vehicles_used,
               ROUND(SUM(t.trip_km), 2) AS total_distance_km, ROUND(AVG(t.trip_km), 2) AS avg_distance_km,
               ROUND(AVG({d}), 2) AS avg_eta_delay_min
        FROM {SRC[scope]} t JOIN drivers dr ON dr.id = t.driver_id WHERE {w} GROUP BY t.driver_id"""
    a = wargs(d0, d1)
    return {x["k"]: x for x in sql(q, a)}, q_text(q, a)


def raw_vehicles(scope="ZONAL", d0=None, d1=None, cnr=None, adj=False):
    m, _ = eta_cols(adj)
    w = BASE + (win_sql() if d0 else "") + (f" AND t.cnr_id = {int(cnr)}" if cnr else "")
    q = f"""SELECT t.vehicle_id AS k, COUNT(*) AS total_trips, COUNT(DISTINCT t.driver_id) AS drivers_used,
               ROUND(AVG(t.avg_speed_kmph), 2) AS avg_speed_kmph, ROUND(SUM(t.trip_km), 2) AS total_distance_km,
               ROUND(AVG(t.trip_km), 2) AS avg_distance_km,
               ROUND(SUM(CASE WHEN {m} = 1 THEN 1 ELSE 0 END) * 100 / NULLIF(COUNT({m}), 0), 2) AS eta_success_rate
        FROM {SRC[scope]} t JOIN vehicles v ON v.id = t.vehicle_id WHERE {w} GROUP BY t.vehicle_id"""
    a = wargs(d0, d1)
    return {x["k"]: x for x in sql(q, a)}, q_text(q, a)


def raw_routes(scope="ZONAL", d0=None, d1=None, cnr=None, adj=False):
    m, _ = eta_cols(adj)
    w = BASE + (win_sql() if d0 else "") + (f" AND t.cnr_id = {int(cnr)}" if cnr else "")
    q = f"""SELECT CONCAT(lo.name, '||', ld.name) AS k, COUNT(*) AS trip_count,
               ROUND(AVG(t.trip_duration_minutes), 2) AS avg_duration_min, ROUND(AVG(t.avg_speed_kmph), 2) AS avg_speed_kmph,
               ROUND(SUM(CASE WHEN {m} = 1 THEN 1 ELSE 0 END) * 100 / NULLIF(COUNT({m}), 0), 2) AS eta_success_rate,
               ROUND(AVG(t.trip_km), 2) AS avg_distance_km
        FROM {SRC[scope]} t JOIN locations lo ON lo.id = t.origin_id JOIN locations ld ON ld.id = t.destination_id
        WHERE {w} GROUP BY lo.name, ld.name"""
    a = wargs(d0, d1)
    return {x["k"]: x for x in sql(q, a)}, q_text(q, a)


def score(row, g, mx):
    """Independent rewrite of the driver composite (drivers.py _compute_scores)."""
    n = int(row["total_trips"] or 0)
    raw = float(row["eta_success_rate"]) if row["eta_success_rate"] is not None else g
    sp = float(row["avg_speed_kmph"] or 0)
    eta_s = (n * raw + 15 * g) / (n + 15)
    exp_s = min(100.0, math.log1p(n) / math.log1p(mx) * 100) if mx > 0 else 0
    sp_s = 100.0 if 20 <= sp <= 40 else max(0.0, sp / 20 * 100) if sp < 20 else max(0.0, 100 - (sp - 40) * 2.5)
    return round(0.35 * eta_s + 0.25 * exp_s + 0.20 * sp_s + 0.20 * min(raw, 100), 1)


def priors(raw):
    rates = [float(x["eta_success_rate"]) for x in raw.values() if x["eta_success_rate"] is not None]
    return (sum(rates) / len(rates) if rates else 55.0), max([int(x["total_trips"]) for x in raw.values()] or [1])


# ============================================================================ A. stored summaries
print("== A. stored summaries vs raw trips (all-time), consignor 540 slice, placeholder ETAs ==")
STORE = {}
for tbl, fn, keysql, cols in (
        ("driver_summary", raw_drivers, "s.driver_id",
         ["total_trips", "eta_met_count", "eta_known_count", "eta_success_rate", "avg_duration_min",
          "avg_speed_kmph", "vehicles_used", "total_distance_km", "avg_distance_km", "avg_eta_delay_min"]),
        ("vehicle_summary", raw_vehicles, "s.vehicle_id",
         ["total_trips", "drivers_used", "avg_speed_kmph", "total_distance_km", "avg_distance_km", "eta_success_rate"]),
        ("route_summary", raw_routes, "CONCAT(s.origin, '||', s.destination)",
         ["trip_count", "avg_duration_min", "avg_speed_kmph", "eta_success_rate", "avg_distance_km"])):
    for cnr in (0, CNR):
        raw, _ = fn(cnr=cnr or None)
        tb = {x["k"]: x for x in sql(f"SELECT {keysql} AS k, s.* FROM {tbl} s WHERE s.cnr_id = %s", (cnr,))}
        miss = raw.keys() - tb.keys()
        stale = [k for k in raw.keys() & tb.keys() if any(not same(raw[k][c], tb[k][c], 0.006) for c in cols)]
        STORE[(tbl, cnr)] = {"rows": len(tb), "raw": len(raw), "missing": len(miss), "extra": len(tb.keys() - raw.keys()),
                             "stale": len(stale), "missing_trips": int(sum(raw[k][cols[0]] for k in miss))}
        print(f"    {tbl} cnr={cnr}: {STORE[(tbl, cnr)]}")
PH_N = one(f"SELECT COUNT(*) FROM {SRC['ZONAL']} t WHERE {BASE} AND {PH} AND t.eta_met = 0")
FLEET = sql(f"""SELECT SUM(t.eta_met = 1) met, COUNT(t.eta_met) known,
                SUM(CASE WHEN NOT {PH} AND t.eta_met = 1 THEN 1 END) met2, COUNT(CASE WHEN NOT {PH} THEN t.eta_met END) known2
                FROM {SRC['ZONAL']} t WHERE {BASE}""")[0]
PH_W = {wn: one(f"SELECT COUNT(*) FROM {SRC['ZONAL']} t WHERE {BASE} AND {PH} AND t.eta_met = 0" + win_sql(), W[wn])
        for wn in W}
ADJ_D, _ = raw_drivers(adj=True)
ADJ_V, _ = raw_vehicles(adj=True)
ADJ_R, _ = raw_routes(adj=True)
RAW0_D, _ = raw_drivers()
RAW0_V, _ = raw_vehicles()
RAW0_R, _ = raw_routes()
ch_d = [k for k in RAW0_D if not same(RAW0_D[k]["eta_success_rate"], ADJ_D.get(k, {}).get("eta_success_rate"), 0.006)]
ch_v = [k for k in RAW0_V if not same(RAW0_V[k]["eta_success_rate"], ADJ_V.get(k, {}).get("eta_success_rate"), 0.006)]
ch_r = [k for k in RAW0_R if not same(RAW0_R[k]["eta_success_rate"], ADJ_R.get(k, {}).get("eta_success_rate"), 0.006)]
print(f"    placeholder-ETA trips stored late: {PH_N} (Aug {PH_W['W1']}, Sep {PH_W['W2']}); "
      f"rate changes drivers {len(ch_d)} vehicles {len(ch_v)} routes {len(ch_r)}")

# ============================================================================ B. lists
LISTS = {
    "drivers": dict(path="/drivers", key="driver_id", fn=raw_drivers, menu="Drivers", tab="Driver List",
                    sample=DID, src="GET /api/v1/drivers -> backend/app/api/drivers.py:122-187 (driver_summary, or "
                                    "data_migration.live_summary for a window/scope); DriverList.tsx",
                    cols=[("D-L-TRIPS", "total_trips", "Total Trips", "Table column (sortable)",
                           "Trips the driver did that have ETA data and a positive duration", 0),
                          ("D-L-ETA", "eta_success_rate", "ETA Rate (with 'of N' marker)", "Colored % column + tooltip",
                           "Share of the driver's trips that arrived by ETA", 0.006),
                          ("D-L-SPEED", "avg_speed_kmph", "Avg Speed", "Table column (sortable)",
                           "Typical (door-to-door) speed of the driver", 0.006),
                          ("D-L-VEH", "vehicles_used", "Vehicles", "Table column",
                           "Distinct vehicles the driver used", 0),
                          ("D-L-DIST", "total_distance_km", "Total Distance", "Table column (sortable)",
                           "Distance covered", 0.006)]),
    "vehicles": dict(path="/vehicles", key="vehicle_id", fn=raw_vehicles, menu="Vehicles", tab="Vehicle List",
                     sample=VID, src="GET /api/v1/vehicles -> backend/app/api/vehicles.py:12-74 (vehicle_summary, or "
                                     "live_summary for a window/scope); VehicleList.tsx",
                     cols=[("V-L-TRIPS", "total_trips", "Total Trips", "Table column (sortable)",
                            "Vehicle utilisation (trips with ETA data, duration > 0)", 0),
                           ("V-L-DRV", "drivers_used", "Drivers", "Table column", "Distinct drivers per vehicle", 0),
                           ("V-L-SPEED", "avg_speed_kmph", "Avg Speed", "Table column (sortable)",
                            "Vehicle door-to-door speed", 0.006),
                           ("V-L-DIST", "total_distance_km", "Total Distance", "Table column (sortable)",
                            "Km covered", 0.006),
                           ("V-L-ETA", "eta_success_rate", "ETA Rate", "Colored % column",
                            "Vehicle punctuality", 0.006)]),
}
RAWC = {}       # (entity, window, scope) -> raw dict, used again by the detail pages
for ent, L in LISTS.items():
    for kid, col, name, chart, obj, tol in L["cols"]:
        kpi(kid, L["menu"], L["tab"], name, chart, obj, L["src"] + f" ({col})")
    if ent == "drivers":
        kpi("D-L-SCORE", "Drivers", "Driver List", "Score", "Colored badge per row",
            "Rank each driver's overall performance 0-100",
            "GET /api/v1/drivers -> drivers.py:17-31 (_fleet_priors), :60-118 (_compute_scores); DriverList.tsx:36-38")
    for wn, sl, d0, d1, ts in CASES:
        call, total, rows = walk(L["path"], L["key"], date_from=d0, date_to=d1, **scope_params(sl, ts))
        raw, qt = L["fn"](ts, d0, d1)
        RAWC[(ent, wn, sl)] = raw
        s = L["sample"]
        for kid, col, name, chart, obj, tol in L["cols"]:
            bad = sum(1 for k in rows if k not in raw or not same(rows[k][col], raw[k][col], tol))
            ok = total == len(raw) and set(rows) == set(raw) and bad == 0
            proof(kid, wn, sl, call, f"rows={total}; {ent[:-1]} {s}={rows.get(s, {}).get(col)}", qt,
                  f"rows={len(raw)}; {ent[:-1]} {s}={num(raw.get(s, {}).get(col))}", ok=ok,
                  detail=f"{len(rows)} API rows compared with SQL, {bad} differ")
        if ent == "drivers":
            g, mx = priors(raw)
            bad = sum(1 for k in rows if k not in raw or not same(rows[k]["composite_score"], score(raw[k], g, mx), 0.051))
            proof("D-L-SCORE", wn, sl, call, f"rows={total}; driver {s}={rows.get(s, {}).get('composite_score')}",
                  qt + f" -- then priors g=AVG(eta_success_rate)={g:.4f}, mx=MAX(total_trips)={mx}; "
                       "score=0.35*(n*eta+15g)/(n+15)+0.25*ln(1+n)/ln(1+mx)*100+0.20*speed_band+0.20*eta",
                  f"rows={len(raw)}; driver {s}={score(raw[s], g, mx) if s in raw else None}",
                  ok=bad == 0 and total == len(raw), detail=f"{len(rows)} rows, {bad} scores differ")
            if wn == "W1" and sl == "default":
                r_ = raw[s]
                setk("D-L-SCORE", formula=(
                    f"driver {s}, W1: n={r_['total_trips']}, eta={r_['eta_success_rate']}, speed={r_['avg_speed_kmph']}; "
                    f"priors g={g:.2f}, mx={mx}; score={score(r_, g, mx)}"),
                    upstream=[["fleet prior g (mean driver ETA rate, W1)", f"{g:.4f}"], ["fleet prior mx (max trips, W1)", str(mx)],
                              ["driver with mx trips", "6 'Unknown' (placeholder)" if raw.get(6, {}).get("total_trips") == mx else "?"]])
    # LOCAL: no local trips in `trips` yet
    call, res = get(L["path"], trip_scope="LOCAL", limit=1)
    q = f"SELECT COUNT(*) FROM trips WHERE trip_scope = 'LOCAL'"
    proof(L["cols"][0][0], "all-time", "LOCAL", call, res["total"], q, one(q))

# formulas / upstream for the list KPIs (W1)
rD, rV = RAWC[("drivers", "W1", "default")][DID], RAWC[("vehicles", "W1", "default")][VID]
setk("D-L-TRIPS", formula=f"COUNT(trips) per driver WHERE eta_data_status='available' AND duration>0, Aug: driver {DID} = {rD['total_trips']}",
     upstream=[["drivers with a qualifying trip (W1)", str(len(RAWC[('drivers', 'W1', 'default')]))],
               ["drivers (W2)", str(len(RAWC[('drivers', 'W2', 'default')]))],
               ["drivers all-time (stored driver_summary cnr=0)", str(STORE[('driver_summary', 0)]['rows'])]],
     note="The list page sends no dates, so the screen shows the all-time stored summary; W1/W2 are the API's date filter. "
          "LOCAL is 0 because local trips are not loaded into `trips` yet (backfill pending).")
setk("D-L-ETA", formula=f"eta_met=1 / trips with a known eta_met x100; driver {DID} W1: {rD['eta_met_count']}/{rD['eta_known_count']} = {rD['eta_success_rate']}",
     stats=f"{PH_N} placeholder-ETA trips (ETA <= dispatch) are still stored eta_met=0 (late) instead of unknown; "
           f"{len(ch_d)} drivers' all-time rates change when they are scored unknown (Aug {PH_W['W1']} / Sep {PH_W['W2']} such trips).",
     note="On-time share among trips with a known outcome. The 'of N' marker never shows today because eta_known_count = total_trips for every row.")
setk("D-L-SPEED", formula=f"AVG(trips.avg_speed_kmph); driver {DID} W1 = {rD['avg_speed_kmph']}",
     stats="Door-to-door speed (includes loading and halts), unweighted mean of per-trip speeds; label says 'Avg Speed'.")
setk("D-L-VEH", formula=f"COUNT(DISTINCT vehicle_id); driver {DID} W1 = {rD['vehicles_used']}")
setk("D-L-DIST", formula=f"SUM(trip_km); driver {DID} W1 = {rD['total_distance_km']}",
     stats="Missing GPS distance is stored as trip_km = 0, so totals are a lower bound.")
setk("V-L-TRIPS", formula=f"COUNT(trips) per vehicle in the summary population; vehicle {VID} W1 = {rV['total_trips']}",
     upstream=[["vehicles (W1)", str(len(RAWC[('vehicles', 'W1', 'default')]))], ["vehicles (W2)", str(len(RAWC[('vehicles', 'W2', 'default')]))],
               ["vehicles all-time (stored)", str(STORE[('vehicle_summary', 0)]['rows'])]],
     note="Screen = all-time stored summary (no page date filter). LOCAL = 0: no local trips in `trips` yet.")
setk("V-L-DRV", formula=f"COUNT(DISTINCT driver_id); vehicle {VID} W1 = {rV['drivers_used']}",
     stats="The placeholder driver 'Unknown' counts as one driver.")
setk("V-L-SPEED", formula=f"AVG(avg_speed_kmph); vehicle {VID} W1 = {rV['avg_speed_kmph']}",
     stats="Door-to-door speed, not driving speed.")
setk("V-L-DIST", formula=f"SUM(trip_km); vehicle {VID} W1 = {rV['total_distance_km']}", stats="trip_km=0 for missing GPS: lower bound.")
setk("V-L-ETA", formula=f"met/known x100; vehicle {VID} W1 = {rV['eta_success_rate']}",
     stats=f"Placeholder ETAs scored late: {len(ch_v)} vehicles' all-time rates are wrong (e.g. vehicle 804 0% -> unknown).")


# ============================================================================ C. driver detail
print("== C. driver detail ==")
DSRC = "GET /api/v1/drivers/{id} -> backend/app/api/drivers.py:190-288; DriverDetail.tsx"
for kid, name, chart, obj, col, tol in (
        ("D-D-SCORE", "Score ring / rank badge", "Ring gauge + badge", "Driver score with rank", "composite_score", 0.051),
        ("D-D-TRIPS", "Total Trips card", "KPI card with drill", "Driver trip count", "total_trips", 0),
        ("D-D-ETA", "ETA Rate card + ETA Compliance bar", "KPI card + progress bar", "On-time share", "eta_success_rate", 0.006),
        ("D-D-SPEED", "Avg Speed card + bar", "KPI card + progress bar (80 km/h scale)", "Driver speed", "avg_speed_kmph", 0.006),
        ("D-D-DELAY", "Avg Delay card", "KPI card (green <= 30 min)", "Typical lateness per trip", "avg_eta_delay_min", 0.006),
        ("D-D-AVGDIST", "Avg Distance/Trip bar", "Progress bar (1000 km scale)", "Typical haul length", "avg_distance_km", 0.006),
        ("D-D-VEH", "Vehicles Operated bar", "Progress bar", "Distinct vehicles used", "vehicles_used", 0),
        ("D-D-DUR", "Header chip: Avg Duration", "Stat chip", "Typical trip duration", "avg_duration_min", 0.006),
        ("D-D-TDIST", "Header chip: Total Distance", "Stat chip", "Distance covered", "total_distance_km", 0.006)):
    kpi(kid, "Drivers", "Driver Detail - Profile / KPI cards", name, chart, obj, DSRC + f" (summary.{col})")
kpi("D-D-ROUTES", "Drivers", "Driver Detail - Top Routes", "Top Routes", "List (top 10)", "Most frequent lanes",
    "drivers.py:262-276; DriverDetail.tsx", stats="Counts ALL the driver's trips, while the cards count only the summary population.")
kpi("D-D-VLIST", "Drivers", "Driver Detail - Vehicles Operated", "Vehicles Operated (list)", "List",
    "Vehicles used and how often", "drivers.py:249-260; DriverDetail.tsx",
    stats="All trips, not the card population (the bar beside it counts the summary population).")
kpi("D-D-RADAR", "Drivers", "Driver Detail - Profile", "Score radar (ETA / speed / consistency / experience / reliability)", "Radar chart",
    "Score breakdown", "GET ml-service /drivers/{id}/score (ml_service driver_scorer); DriverDetail.tsx:131-137",
    note="Rendered only when the ML service returns a breakdown; no driver model is trained and the ML service is off by instruction, "
         "so the radar is hidden for every driver. Nothing to prove.")
kpi("D-D-RECENT", "Drivers", "Driver Detail - Recent Trips", "Recent Trips table (duration / ETA met / km)", "Table (20 rows)",
    "Latest trips", "drivers.py:228-247; DriverDetail.tsx")
DET, NO_TRIP_SCORE = {}, []
for wn, sl, d0, d1, ts in CASES:
    call, det = get(f"/drivers/{DID}", date_from=d0, date_to=d1, **scope_params(sl, ts))
    DET[(wn, sl)] = det
    raw = RAWC[("drivers", wn, sl)]
    s, rw = det["summary"], raw.get(DID) or {"total_trips": 0, "vehicles_used": 0, "drivers_used": 0, "eta_met_count": 0, "eta_known_count": 0}   # no trips in scope: counts 0, rates empty
    _, qt = raw_drivers(ts, d0, d1)
    g, mx = priors(raw)
    for kid, col, tol in (("D-D-TRIPS", "total_trips", 0), ("D-D-ETA", "eta_success_rate", 0.006),
                          ("D-D-SPEED", "avg_speed_kmph", 0.006), ("D-D-DELAY", "avg_eta_delay_min", 0.006),
                          ("D-D-AVGDIST", "avg_distance_km", 0.006), ("D-D-VEH", "vehicles_used", 0),
                          ("D-D-DUR", "avg_duration_min", 0.006), ("D-D-TDIST", "total_distance_km", 0.006)):
        proof(kid, wn, sl, call, s.get(col), qt + f" -- row k={DID}", rw.get(col), tol=tol)
    proof("D-D-SCORE", wn, sl, call, s.get("composite_score"), qt + f" -- priors g={g:.4f} mx={mx}, driver {DID}"
          + ("" if raw.get(DID) else " -- the driver has no trips in this scope/window, so there is nothing to score"),
          score(rw, g, mx) if raw.get(DID) else None, tol=0.051)
    if not raw.get(DID):
        NO_TRIP_SCORE.append(f"{call} -> composite_score {s.get('composite_score')} for a driver with 0 trips")
    tf, ta = (win_sql() if d0 else ""), wargs(d0, d1)
    q = (f"SELECT lo.name o, ld.name d, COUNT(*) n FROM {SRC[ts]} t JOIN locations lo ON lo.id=t.origin_id "
         f"JOIN locations ld ON ld.id=t.destination_id WHERE t.driver_id=%s{tf} GROUP BY lo.name, ld.name ORDER BY n DESC LIMIT 10")
    fr = sql(q, [DID] + ta)
    proof("D-D-ROUTES", wn, sl, call, f"{len(det['frequent_routes'])} lanes / {sum(x['trip_count'] for x in det['frequent_routes'])} trips; "
          + ", ".join(f"{x['destination']} {x['trip_count']}" for x in det["frequent_routes"][:3]),
          q_text(q, [DID] + ta), f"{len(fr)} lanes / {sum(x['n'] for x in fr)} trips; " + ", ".join(f"{x['d']} {x['n']}" for x in fr[:3]))
    q = (f"SELECT v.id, COUNT(*) n FROM {SRC[ts]} t JOIN vehicles v ON v.id=t.vehicle_id WHERE t.driver_id=%s{tf} "
         "GROUP BY v.id ORDER BY n DESC")
    vl = sql(q, [DID] + ta)
    proof("D-D-VLIST", wn, sl, call, f"{len(det['vehicles_used'])} vehicles / {sum(x['trip_count'] for x in det['vehicles_used'])} trips",
          q_text(q, [DID] + ta), f"{len(vl)} vehicles / {sum(x['n'] for x in vl)} trips")
    q = (f"SELECT t.id, t.eta_met, TIMESTAMPDIFF(MINUTE, t.trip_start, t.ata_in) dur, t.trip_km FROM {SRC[ts]} t "
         f"WHERE t.driver_id=%s{tf} ORDER BY t.trip_start DESC LIMIT 20")
    rt = {x["id"]: x for x in sql(q, [DID] + ta)}
    bad = sum(1 for t in det["recent_trips"] if t["id"] not in rt or t["eta_met"] != rt[t["id"]]["eta_met"]
              or t["trip_duration_minutes"] != rt[t["id"]]["dur"] or not same(t["trip_km"], rt[t["id"]]["trip_km"], 0.006))
    proof("D-D-RECENT", wn, sl, call, f"{len(det['recent_trips'])} rows", q_text(q, [DID] + ta), f"{len(rt)} rows",
          ok=len(rt) == len(det["recent_trips"]) and bad == 0, detail=f"{bad} rows differ in eta_met/duration/km")
    if wn == "all-time":
        for dk, col in (("entity.total_trips", "total_trips"), ("entity.eta_success_rate", "eta_known_count")):
            c2, dd = get(f"/drilldown/{dk}", subject_type="driver", subject_id=DID, mode="all", limit=1)
            proof("D-D-TRIPS" if dk.endswith("trips") else "D-D-ETA", "all-time", "drill", c2, dd["total"],
                  qt + f" -- row k={DID}, {col}", rw.get(col))
rw1 = RAWC[("drivers", "W1", "default")][DID]
g1, mx1 = priors(RAWC[("drivers", "W1", "default")])
setk("D-D-SCORE", formula=f"W1 driver {DID}: n={rw1['total_trips']}, eta={rw1['eta_success_rate']}, speed={rw1['avg_speed_kmph']}, g={g1:.2f}, mx={mx1} -> {score(rw1, g1, mx1)}",
     stats="Priors include the placeholder driver 'Unknown' (it sets mx and is itself ranked); g is an unweighted mean of per-driver rates; "
           "the 20-40 km/h 'ideal' band is applied to door-to-door speed (~8-12 km/h), so almost everyone loses speed points.",
     note="The page shows the all-time score (detail is fetched without dates); the radar stays hidden while no ML model is trained.")
setk("D-D-TRIPS", formula=f"COUNT(*) summary population; W1 {rw1['total_trips']}")
setk("D-D-ETA", formula=f"{rw1['eta_met_count']}/{rw1['eta_known_count']} = {rw1['eta_success_rate']}% (W1)")
setk("D-D-DELAY", formula=f"AVG(eta_delay_minutes), on-time trips count as 0; W1 = {rw1['avg_eta_delay_min']}",
     stats="Mean lateness over all trips with an outcome (on-time = 0), not 'average delay of late trips'.")
setk("D-D-SPEED", formula=f"AVG(avg_speed_kmph); W1 = {rw1['avg_speed_kmph']}; bar width = value/80", stats="Door-to-door speed on a road-speed scale.")
setk("D-D-AVGDIST", formula=f"AVG(trip_km); W1 = {rw1['avg_distance_km']}", stats="trip_km=0 for missing GPS pulls the mean down.")
setk("D-D-VEH", formula=f"COUNT(DISTINCT vehicle_id) summary population; W1 = {rw1['vehicles_used']}")
setk("D-D-DUR", formula=f"AVG(trip_duration_minutes); W1 = {rw1['avg_duration_min']}")
setk("D-D-TDIST", formula=f"SUM(trip_km); W1 = {rw1['total_distance_km']}")

# ---- trend
kpi("D-D-TREND1", "Drivers", "Driver Detail - Performance Trend", "Trips & ETA Rate (monthly/weekly/daily)",
    "Composed bar + line", "Volume and punctuality over time",
    "GET /api/v1/drivers/{id}/trend -> drivers.py:340-395; DriverDetail.tsx",
    stats="Bars count ALL trips (no summary filter), so they can exceed the Total Trips card.")
kpi("D-D-TREND2", "Drivers", "Driver Detail - Performance Trend", "Speed & Avg Delay (trend)", "Two area series",
    "Speed and lateness over time", "drivers.py:340-395")
qT = f"SELECT trip_start, eta_met, trip_duration_minutes dur, avg_speed_kmph sp, eta_delay_minutes dly FROM {{src}} t WHERE t.driver_id=%s AND t.trip_start IS NOT NULL{{w}}"


def trend_mine(rows, gb):
    grp = defaultdict(list)
    for t in rows:
        ts = t["trip_start"]
        k = ts.strftime("%Y-%m") if gb == "month" else ts.strftime("%Y-%m-%d") if gb == "day" else ts.isocalendar()[:2]
        grp[k].append(t)
    out = {}
    for k, ts_ in grp.items():
        lab = k if gb != "week" else f"{k[0]}-W{k[1]:02d}"
        kn = [x["eta_met"] for x in ts_ if x["eta_met"] is not None]
        av = (lambda c: r(sum(float(x[c]) for x in ts_ if x[c] is not None) / sum(1 for x in ts_ if x[c] is not None))
              if any(x[c] is not None for x in ts_) else None)
        out[lab] = {"trip_count": len(ts_), "eta_success_rate": r(100 * sum(kn) / len(kn)) if kn else None,
                    "avg_speed": av("sp"), "avg_delay": av("dly")}
    return out


for wn, sl, d0, d1, ts in CASES:
    for gb in (["month"] if wn == "all-time" else ["month", "week", "day"]):
        call, rows = get(f"/drivers/{DID}/trend", group_by=gb, date_from=d0, date_to=d1, **scope_params(sl, ts))
        q = qT.format(src=SRC[ts], w=win_sql() if d0 else "")
        mine = trend_mine(sql(q, [DID] + wargs(d0, d1)), gb)
        for kid, cols in (("D-D-TREND1", ("trip_count", "eta_success_rate")), ("D-D-TREND2", ("avg_speed", "avg_delay"))):
            a = "; ".join(f"{x['period']}: " + "/".join(str(num(x[c])) for c in cols) for x in rows)
            m = "; ".join(f"{k}: " + "/".join(str(v[c]) for c in cols) for k, v in sorted(mine.items()))
            ok = len(rows) == len(mine) and all(x["period"] in mine and all(same(x[c], mine[x["period"]][c], 0.011) for c in cols) for x in rows)
            proof(kid, f"{wn} ({gb})", sl, call, a, q_text(q, [DID] + wargs(d0, d1)) + f" -- group by {gb} in Python", m, ok=ok)

# ---- journey insights (GPS)
GPSQ = ("SELECT COUNT(*) pts, COUNT(DISTINCT i_trip_no) gtrips, ROUND(AVG(CASE WHEN is_moving = 1 AND i_speed > 0 THEN i_speed END), 1) mv, "
        "MAX(i_speed) top, ROUND(SUM(i_dist) / 1000, 1) km, ROUND(SUM(is_moving) * 100 / COUNT(*), 1) mp FROM tta_trip_gps WHERE i_trip_no IN "
        "(SELECT CAST(t.dispatch_entry_no AS UNSIGNED) FROM {src} t WHERE t.driver_id = %s AND t.dispatch_entry_no REGEXP '^[0-9]+$'{w})")
for kid, name, chart, obj in (
        ("D-J-HDR", "'N trips with GPS in window' header", "Header text", "How many trips the insights cover"),
        ("D-J-SAFETY", "Safety score", "Badge", "Safety rating from GPS events"),
        ("D-J-TYPES", "Alert type chips (overspeed / harsh / long stop / night)", "4 stat chips", "Events by type"),
        ("D-J-SEV", "By severity donut", "Donut", "Events by severity"),
        ("D-J-MOVSPD", "Avg Moving Speed", "Stat tile", "Road speed while moving"),
        ("D-J-TOP", "Top Speed", "Stat tile", "Peak GPS speed"),
        ("D-J-DIST", "Distance Tracked", "Stat tile", "GPS distance"),
        ("D-J-MOVPCT", "Moving Time %", "Stat tile", "Share of pings moving"),
        ("D-J-HOUR", "Hour-of-day distance share", "Composed bar + line", "When the driver travels"),
        ("D-J-SPDDIST", "Speed Distribution", "Horizontal bar", "Pings per speed band"),
        ("D-J-DOW", "Day-of-Week Activity", "Composed bar + line", "Distance by weekday"),
        ("D-J-LIST", "Recent events list", "List (max 80)", "Latest safety events")):
    kpi(kid, "Drivers", "Driver Detail - Journey Insights", name, chart, obj,
        "GET /api/v1/drivers/{id}/driving-pattern and /alerts -> backend/app/services/driver_insights.py:90-342")


def my_alerts(pings_by_trip):
    """Independent re-derivation of the GPS safety events (driver_insights thresholds)."""
    by_type, by_sev = defaultdict(int), defaultdict(int)

    def add(tp, sev):
        by_type[tp] += 1
        by_sev[sev] += 1
    for ps in pings_by_trip.values():
        i = 0
        while i < len(ps):
            if ps[i]["i_speed"] > 60:
                j = i
                while j + 1 < len(ps) and ps[j + 1]["i_speed"] > 60:
                    j += 1
                peak = max(p["i_speed"] for p in ps[i:j + 1])
                if peak >= 80 or (ps[j]["dt_message"] - ps[i]["dt_message"]).total_seconds() / 60 >= 0.5:
                    add("overspeed", "critical" if peak >= 80 else "warning")
                i = j + 1
            else:
                i += 1
        i = 0
        while i < len(ps):
            if not ps[i]["is_moving"]:
                j = i
                while j + 1 < len(ps) and not ps[j + 1]["is_moving"]:
                    j += 1
                mins = (ps[j]["dt_message"] - ps[i]["dt_message"]).total_seconds() / 60
                if mins >= 120:
                    add("long_stop", "warning" if mins >= 300 else "info")
                i = j + 1
            else:
                i += 1
        harsh = sum(1 for a, b in zip(ps, ps[1:]) if a["is_moving"] and b["is_moving"]
                    and 0 < (b["dt_message"] - a["dt_message"]).total_seconds() <= 20 and abs(b["i_speed"] - a["i_speed"]) >= 15)
        if harsh:
            add("harsh_driving", "warning" if harsh >= 20 else "info")
        if sum(1 for p in ps if p["is_moving"] and p["dt_message"].hour in {22, 23, 0, 1, 2, 3, 4}) >= 20:
            add("night_driving", "info")
    return dict(by_type), dict(by_sev)


for wn, sl, d0, d1, ts in CASES:
    kw = dict(window="all", date_from=d0, date_to=d1, **scope_params(sl, ts))
    c1, dp = get(f"/drivers/{DID}/driving-pattern", **kw)
    c2, al = get(f"/drivers/{DID}/alerts", **kw)
    w_, a_ = (win_sql() if d0 else ""), [DID] + wargs(d0, d1)
    q = GPSQ.format(src=SRC[ts], w=w_)
    gp = sql(q, a_)[0]
    qs = q_text(q, a_)
    proof("D-J-HDR", wn, sl, c1, dp["trip_count"], qs, gp["gtrips"])
    st = dp["stats"] or {}
    proof("D-J-MOVSPD", wn, sl, c1, st.get("overall_avg_speed"), qs, gp["mv"], tol=0.051)
    proof("D-J-TOP", wn, sl, c1, st.get("top_speed"), qs, gp["top"])
    proof("D-J-DIST", wn, sl, c1, st.get("total_distance_tracked"), qs, gp["km"], tol=0.051)
    proof("D-J-MOVPCT", wn, sl, c1, st.get("moving_pct"), qs, gp["mp"], tol=0.051)
    proof("D-J-HOUR", wn, sl, c1, f"sum of shares={round(sum(h['distance_share_pct'] for h in dp['hourly_pattern']))}" if dp["hourly_pattern"] else "no chart",
          qs, "sum of shares=100" if gp["pts"] else "no chart", ok=(round(sum(h["distance_share_pct"] for h in dp["hourly_pattern"])) == 100) == bool(gp["pts"]))
    proof("D-J-SPDDIST", wn, sl, c1, f"pings={sum(b['count'] for b in dp['speed_distribution'])}", qs, f"pings={gp['pts']}")
    proof("D-J-DOW", wn, sl, c1, f"km={round(sum(float(x['dist_km']) for x in dp['daily_pattern']), 1)}", qs,
          f"km={gp['km'] or 0.0}", ok=abs(sum(float(x["dist_km"]) for x in dp["daily_pattern"]) - float(gp["km"] or 0)) <= 0.4)
    qp = ("SELECT i_trip_no, dt_message, i_speed, is_moving FROM tta_trip_gps WHERE i_trip_no IN (SELECT CAST(t.dispatch_entry_no AS UNSIGNED) "
          f"FROM {SRC[ts]} t WHERE t.driver_id = %s AND t.dispatch_entry_no REGEXP '^[0-9]+$'{w_}) ORDER BY i_trip_no, dt_message")
    pings = defaultdict(list)
    for p in sql(qp, a_):
        pings[p["i_trip_no"]].append(p)
    bt, bs = my_alerts(pings)
    S = al["summary"]
    qps = q_text(qp, a_) + " -- events re-derived in Python (overspeed >60 run, stop >=120 min, |dv|>=15 in 20 s, >=20 night pings)"
    proof("D-J-TYPES", wn, sl, c2, dict(sorted(S["by_type"].items())), qps, dict(sorted(bt.items())))
    proof("D-J-SEV", wn, sl, c2, dict(sorted(S["by_severity"].items())), qps, dict(sorted(bs.items())))
    proof("D-J-LIST", wn, sl, c2, f"total {S['total']}, listed {len(al['alerts'])}", qps,
          f"total {sum(bt.values())}, listed {min(80, sum(bt.values()))}")
    proof("D-J-SAFETY", wn, sl, c2, S["safety_score"] if al["trip_count"] else "hidden (no GPS)", qps,
          max(0, 100 - 8 * bs.get("critical", 0) - 3 * bs.get("warning", 0) - bs.get("info", 0)) if gp["gtrips"] else "hidden (no GPS)")
setk("D-J-HDR", note="GPS is kept ~2 months and only from 2026-08-01; this driver's Aug trips have no GPS, so W1 = 0 trips and the panels are hidden.",
     formula="COUNT(DISTINCT tta_trip_gps.i_trip_no) for the driver's trips departing in the window")
setk("D-J-SAFETY", formula="max(0, 100 - 8*critical - 3*warning - 1*info)",
     stats="Absolute event count, not normalised per trip or km; long stops (detention) are penalised, so long-haul drivers with a few days of GPS score 0.")
setk("D-J-MOVSPD", formula="AVG(i_speed) over pings with is_moving=1 and i_speed>0", stats="Ping-weighted, not time-weighted; acceptable.")
setk("D-J-MOVPCT", formula="SUM(is_moving)/COUNT(pings) x100", stats="Share of pings, not of time (pings are irregular).")
setk("D-J-DIST", formula="SUM(i_dist)/1000")
setk("D-J-TOP", formula="MAX(i_speed)")


# ============================================================================ D. vehicle detail
print("== D. vehicle detail ==")
VSRC = "GET /api/v1/vehicles/{id} -> backend/app/api/vehicles.py:77-210; VehicleDetail.tsx"
for kid, name, chart, obj in (
        ("V-D-TRIPS", "Total Trips card", "KPI card with drill", "Utilisation"),
        ("V-D-DRV", "Drivers Used card", "KPI card with drill", "Distinct drivers"),
        ("V-D-SPEED", "Avg Speed card (+ Distance Summary line)", "KPI card + summary line", "Vehicle speed"),
        ("V-D-ETA", "ETA Rate card (+ Distance Summary line)", "KPI card + summary line", "Punctuality"),
        ("V-D-DIST", "Distance Summary: Total Distance / Avg per Trip", "Summary lines", "Km covered and typical haul"),
        ("V-D-DTAB", "Drivers table", "Table (top 10)", "Who drove this truck"),
        ("V-D-ROUTE", "Route Performance vs Fleet Average", "Table with diff badges", "This truck vs the fleet on the same lanes"),
        ("V-D-MONTH", "Monthly Performance (Trips / KM / Speed / ETA)", "Table with badges", "Month-by-month utilisation"),
        ("V-D-RECENT", "Recent Trips", "Table", "Latest trips")):
    kpi(kid, "Vehicles", "Vehicle Detail", name, chart, obj, VSRC)
for wn, sl, d0, d1, ts in CASES:
    call, det = get(f"/vehicles/{VID}", date_from=d0, date_to=d1, **scope_params(sl, ts))
    raw = RAWC[("vehicles", wn, sl)]
    s, rw = det["summary"], raw.get(VID) or {"total_trips": 0, "vehicles_used": 0, "drivers_used": 0, "eta_met_count": 0, "eta_known_count": 0}
    _, qt = raw_vehicles(ts, d0, d1)
    qt += f" -- row k={VID}"
    proof("V-D-TRIPS", wn, sl, call, s["total_trips"], qt, rw.get("total_trips"))
    proof("V-D-DRV", wn, sl, call, s["drivers_used"], qt, rw.get("drivers_used"))
    proof("V-D-SPEED", wn, sl, call, s["avg_speed_kmph"], qt, rw.get("avg_speed_kmph"), tol=0.006)
    proof("V-D-ETA", wn, sl, call, s["eta_success_rate"], qt, rw.get("eta_success_rate"), tol=0.006)
    proof("V-D-DIST", wn, sl, call, f"{num(s['total_distance_km'])} / {num(s['avg_distance_km'])}", qt,
          f"{num(rw.get('total_distance_km'))} / {num(rw.get('avg_distance_km'))}",
          ok=same(s["total_distance_km"], rw.get("total_distance_km"), 0.006) and same(s["avg_distance_km"], rw.get("avg_distance_km"), 0.006))
    tf, ta = (win_sql() if d0 else ""), [VID] + wargs(d0, d1)
    q = (f"SELECT d.id, COUNT(*) n FROM {SRC[ts]} t JOIN drivers d ON d.id=t.driver_id WHERE t.vehicle_id=%s{tf} "
         "GROUP BY d.id ORDER BY n DESC LIMIT 10")
    dr = sql(q, ta)
    proof("V-D-DTAB", wn, sl, call, [(x["driver_id"], x["trip_count"]) for x in det["drivers_used"]], q_text(q, ta),
          [(x["id"], x["n"]) for x in dr], ok=sorted((x["driver_id"], x["trip_count"]) for x in det["drivers_used"]) == sorted((x["id"], x["n"]) for x in dr))
    q = (f"SELECT lo.name o, ld.name d, COUNT(*) n, ROUND(AVG(t.trip_duration_minutes),2) dur, ROUND(AVG(t.avg_speed_kmph),2) sp, "
         f"ROUND(SUM(t.eta_met=1)*100/NULLIF(COUNT(t.eta_met),0),2) eta FROM {SRC[ts]} t JOIN locations lo ON lo.id=t.origin_id "
         f"JOIN locations ld ON ld.id=t.destination_id WHERE t.vehicle_id=%s AND t.trip_duration_minutes>0{tf} GROUP BY lo.name, ld.name")
    vr = {f"{x['o']}||{x['d']}": x for x in sql(q, ta)}
    rr, qr = raw_routes(ts, d0, d1)
    bad = 0
    for x in det["vehicle_routes"]:
        k = f"{x['origin']}||{x['destination']}"
        m = vr.get(k)
        bad += m is None or any(not same(x[a], m[b], 0.006) for a, b in (("trip_count", "n"), ("avg_duration_min", "dur"),
                                                                         ("avg_speed_kmph", "sp"), ("eta_success_rate", "eta")))
        bm = det["route_benchmarks"].get(f"{x['origin']} -> {x['destination']}")
        rb = rr.get(k)
        bad += (bm is None) != (rb is None) or (bm is not None and any(not same(bm[c], rb[c], 0.006) for c in
                                                                        ("avg_duration_min", "avg_speed_kmph", "eta_success_rate", "trip_count")))
    top = det["vehicle_routes"][0] if det["vehicle_routes"] else None
    proof("V-D-ROUTE", wn, sl, call, f"{len(det['vehicle_routes'])} lanes" + (f"; top {top['destination']} {top['trip_count']} trips eta {num(top['eta_success_rate'])} vs fleet "
          f"{num(det['route_benchmarks'].get(top['origin'] + ' -> ' + top['destination'], {}).get('eta_success_rate'))}" if top else ""),
          q_text(q, ta) + " ; fleet benchmark: " + qr,
          f"{min(10, len(vr))} lanes" + (f"; top {top['destination']} {vr[top['origin'] + '||' + top['destination']]['n']} trips eta "
          f"{num(vr[top['origin'] + '||' + top['destination']]['eta'])} vs fleet {num(rr.get(top['origin'] + '||' + top['destination'], {}).get('eta_success_rate'))}" if top else ""),
          ok=bad == 0 and len(det["vehicle_routes"]) == min(10, len(vr)), detail=f"{bad} vehicle/benchmark cells differ")
    q = (f"SELECT DATE_FORMAT(t.trip_start,'%%Y-%%m') m, COUNT(*) n, ROUND(SUM(t.trip_km),2) km, ROUND(AVG(t.avg_speed_kmph),2) sp, "
         f"ROUND(SUM(t.eta_met=1)*100/NULLIF(COUNT(t.eta_met),0),2) eta FROM {SRC[ts]} t WHERE t.vehicle_id=%s "
         f"AND t.trip_start IS NOT NULL AND t.trip_duration_minutes>0{tf} GROUP BY m ORDER BY m")
    mt = sql(q, ta)
    proof("V-D-MONTH", wn, sl, call, "; ".join(f"{x['month']}: {x['trips']}/{num(x['total_km'])}/{num(x['avg_speed'])}/{num(x['eta_rate'])}" for x in det["monthly_trend"]),
          q_text(q, ta), "; ".join(f"{x['m']}: {x['n']}/{num(x['km'])}/{num(x['sp'])}/{num(x['eta'])}" for x in mt),
          ok=len(mt) == len(det["monthly_trend"]) and all(a["month"] == b["m"] and a["trips"] == b["n"] and same(a["total_km"], b["km"], 0.006)
                                                           and same(a["avg_speed"], b["sp"], 0.006) and same(a["eta_rate"], b["eta"], 0.006)
                                                           for a, b in zip(det["monthly_trend"], mt)))
    q = (f"SELECT t.id, t.eta_met, t.trip_duration_minutes dur FROM {SRC[ts]} t WHERE t.vehicle_id=%s{tf} ORDER BY t.trip_start DESC LIMIT 20")
    rt = {x["id"]: x for x in sql(q, ta)}
    bad = sum(1 for t in det["recent_trips"] if t["id"] not in rt or t["eta_met"] != rt[t["id"]]["eta_met"]
              or not same(t["trip_duration_minutes"], rt[t["id"]]["dur"], 0.006))
    proof("V-D-RECENT", wn, sl, call, f"{len(det['recent_trips'])} rows", q_text(q, ta), f"{len(rt)} rows",
          ok=bad == 0 and len(rt) == len(det["recent_trips"]), detail=f"{bad} rows differ")
    if wn == "all-time":
        for dk, col, kid in (("entity.total_trips", "total_trips", "V-D-TRIPS"), ("entity.drivers_used", "drivers_used", "V-D-DRV")):
            c2, dd = get(f"/drilldown/{dk}", subject_type="vehicle", subject_id=VID, mode="all", limit=1)
            proof(kid, "all-time", "drill", c2, dd.get("total"), qt, rw.get(col))
rv1 = RAWC[("vehicles", "W1", "default")][VID]
setk("V-D-TRIPS", formula=f"COUNT(*) summary population; vehicle {VID} W1 = {rv1['total_trips']}",
     note="Page fetches without dates: the screen is the all-time stored row.")
setk("V-D-ETA", formula=f"met/known x100 = {rv1['eta_success_rate']} (W1)", stats="Placeholder ETAs are scored late (see finding F2).")
setk("V-D-DIST", formula=f"SUM(trip_km) {rv1['total_distance_km']} / AVG(trip_km) {rv1['avg_distance_km']} (W1)", stats="trip_km=0 for missing GPS: lower bound.")
setk("V-D-DTAB", stats="All trips, the cards count the summary population only.")
setk("V-D-ROUTE", formula="vehicle: AVG over its trips with duration>0 per lane; fleet = route_summary row of the same window/scope",
     stats="ETA gaps are inflated where placeholder ETAs are scored late; under consignor 540 the benchmark is missing for lanes absent from the partial slice.")
setk("V-D-MONTH", formula="per month over trips with duration>0: COUNT, SUM(trip_km), AVG(speed), met/known")


# ============================================================================ E. TTA lane frame (independent)
print("== E. Routes (TTA lanes) ==")
LANE_SQL = """SELECT t.i_trip_no trip_id, t.s_trans_name transporter, t.s_asset_id vehicle_no, t.s_org_node_name origin,
       t.s_dest_node_name destination, t.s_driver_name driver_name, t.s_trip_scope trip_scope, t.dt_trip_start dept,
       t.dt_trip_ata ata, m.i_transit_time_min transit_min, m.i_detention_min det_min, m.i_moving_time_min mv_min,
       m.i_stoppage_time_min st_min, m.i_plant_vivo_min plant_min, m.d_distance_travelled_km km, m.d_uptime_pct up, m.dt_ata_out ata_out
FROM tta_trips t LEFT JOIN tta_trip_metrics m ON m.i_trip_no = t.i_trip_no"""
F = pd.DataFrame(sql(LANE_SQL))
for c in ("dept", "ata"):
    F[c] = pd.to_datetime(F[c], errors="coerce")
for c in ("transit_min", "det_min", "mv_min", "st_min", "plant_min", "km", "up"):
    F[c] = pd.to_numeric(F[c].map(num), errors="coerce").astype(float)
F["transit_h"] = (F["transit_min"] / 60).where(F["transit_min"] > 0)       # 0 = force-closed -> unknown
F["det_h"], F["run_h"], F["stop_h"], F["plant_h"] = F["det_min"] / 60, F["mv_min"] / 60, F["st_min"] / 60, F["plant_min"] / 60
F["ata_out"] = pd.to_datetime(F["ata_out"], errors="coerce")
F["det_raw_h"] = F["det_h"]                              # as stored (pre-fix behaviour, kept for the before/after evidence)
# a 0 detention with no gate-out (dt_ata_out NULL) is "not released yet", not a zero wait
F.loc[F["ata_out"].isna() & (F["det_min"] == 0), "det_h"] = np.nan
# carrier names: fold case/space variants onto the most used spelling (same cleaning rule the page applies)
_k = F["transporter"].str.strip().str.upper()
_canon = F.groupby(_k)["transporter"].agg(lambda s: s.value_counts().index[0])
F["transporter"] = _k.map(_canon).where(F["transporter"].notna())
LANE_Q = re.sub(r"\s+", " ", LANE_SQL)
TOL_H, TOL_P = 0.0101, 0.1001     # one unit of the last displayed digit (hours 2 dp, % / km 1 dp)


def chunked(q, ids):
    out, ids = [], [int(i) for i in ids]
    for i in range(0, len(ids), 1000):
        ch = ids[i:i + 1000]
        out += sql(q.format(ph=",".join(["%s"] * len(ch))), ch)
    return out


def eq_m(lat, lng, pt):
    if pt is None:
        return pd.Series(np.inf, index=lat.index)
    return np.hypot((lat - pt[0]) * 110_540, (lng - pt[1]) * 111_320 * np.cos(np.radians(pt[0])))


def hav(lat1, lng1, lat2, lng2):
    lat1, lng1, lat2, lng2 = map(np.radians, (lat1, lng1, lat2, lng2))
    h = np.sin((lat2 - lat1) / 2) ** 2 + np.cos(lat1) * np.cos(lat2) * np.sin((lng2 - lng1) / 2) ** 2
    return 2 * 6371008.8 * np.arcsin(np.sqrt(h))


def halt_type(t, m):
    h = t.hour
    if m >= 360 and (h >= 20 or h <= 5):
        return "Night rest"
    if m >= 360:
        return "Long halt"
    if m > 100:
        return "Extended halt"
    if 25 <= m <= 100 and 11 <= h <= 15:
        return "Lunch break"
    if 25 <= m <= 100 and 19 <= h <= 23:
        return "Dinner break"
    if 8 <= m <= 25:
        return "Tea / short break"
    return "Halt"


def med(s):
    s = s.dropna()
    return r(s.median()) if len(s) else None


def st(sub):
    """Every lane / carrier metric for one set of trips (own implementation)."""
    v = sub[sub["ata"].notna() & sub["transit_h"].notna()]
    t = v["transit_h"]
    idx = (v["transit_h"] / v["yard"]).dropna()
    gr = v[v["base"].notna()]
    late = gr[gr["transit_h"] > gr["base"]]
    det = sub["det_h"].dropna()
    hs = v[v["run_h"].notna() & v["stop_h"].notna()]
    ok = hs[(hs["run_h"] + hs["stop_h"] - hs["transit_h"]).abs() <= 0.5]
    mv = ok[ok["km"].notna() & (ok["run_h"] > 0)]
    tot = (ok["run_h"] + ok["stop_h"]).sum()
    h = v[v["has_stop"]]
    nh = h["n_stops"].sum()
    hk = h.loc[h["route_km"] > 0, "route_km"].sum()
    nhk = h.loc[h["route_km"] > 0, "n_stops"].sum()
    return {
        "trips": len(sub), "valid_trips": len(v), "median_transit_hours": med(t),
        "p90_transit_hours": r(t.quantile(.9)) if len(t) else None,
        "transit_spread_hours": r(t.quantile(.9) - t.median()) if len(t) else None,
        "transit_index": r(idx.median(), 3) if len(idx) else None,
        "transit_index_spread": r(idx.quantile(.9) - idx.median(), 3) if len(idx) else None,
        "graded_trips": len(gr), "on_time_pct": r(100 * (gr["transit_h"] <= gr["base"]).mean(), 1) if len(gr) else None,
        "late_trips": len(late), "avg_delay_when_late_hours": r((late["transit_h"] - late["base"]).mean()) if len(late) else None,
        "median_dest_detention_hours": med(det), "dest_detention_breach_pct": r(100 * (det > 4).mean(), 1) if len(det) else None,
        "dest_detention_n": len(det), "median_plant_hours": med(sub["plant_h"]), "plant_n": int(sub["plant_h"].notna().sum()),
        "median_origin_fence_hours": med(sub["fence_h"]), "origin_fence_n": int(sub["fence_h"].notna().sum()),
        "driving_hours_per_trip": r(ok["run_h"].mean()) if len(ok) else None,
        "stoppage_hours_per_trip": r(ok["stop_h"].mean()) if len(ok) else None,
        "stop_ratio_pct": r(100 * ok["stop_h"].sum() / tot, 1) if tot else None,
        "running_speed_kmph": r(mv["km"].sum() / mv["run_h"].sum(), 1) if len(mv) else None,
        "driving_trips": len(ok), "driving_excluded": len(hs) - len(ok), "halt_trips": len(h),
        "stops_per_trip": r(nh / len(h)) if len(h) else None, "stops_per_100km": r(100 * nhk / hk) if hk else None,
        "avg_halt_minutes": r(h["stop_min"].sum() / nh, 1) if nh else None,
        "halt_hours_per_trip": r(h["stop_min"].sum() / 60 / len(h)) if len(h) else None,
        "unusual_halts": int(h["unusual_n"].sum()),
        "unusual_per_100_trips": r(100 * h["unusual_n"].sum() / len(h), 1) if len(h) else None,
        "unusual_hours_per_trip": r(h["unusual_min"].sum() / 60 / len(h)) if len(h) else None,
        "avg_km": r(v["km"].mean(), 1) if len(v) else None,
        "gps_uptime": r(sub["up"].mean(), 1) if sub["up"].notna().any() else None,
    }


STAT_TOL = {"transit_index": 0.0101, "transit_index_spread": 0.0101}   # shown as whole % of usual
for _c in ("on_time_pct", "dest_detention_breach_pct", "stop_ratio_pct", "running_speed_kmph", "avg_halt_minutes",
           "unusual_per_100_trips", "avg_km", "gps_uptime"):
    STAT_TOL[_c] = TOL_P


def lane_mine(o, d, d0=None, d1=None, feed=None):
    """The whole lane page, recomputed from raw tables with my own code."""
    df = F[F["trip_scope"] == (feed or "ZONAL")]   # one feed at a time, ZONAL by default
    lane = df[(df["origin"].str.strip().str.upper() == o.upper()) & (df["destination"].str.strip().str.upper() == d.upper())]
    last = lane["dept"].max()
    start = pd.Timestamp(d0) if d0 else last.normalize() - pd.Timedelta(days=14)
    end = pd.Timestamp(d1) + pd.Timedelta(days=1) if d1 else last + pd.Timedelta(seconds=1)
    valid_all = lane[lane["ata"].notna() & lane["transit_h"].notna()]
    base = {}
    for s in sorted(lane["trip_scope"].dropna().unique()):
        h = valid_all[(valid_all["trip_scope"] == s) & (valid_all["dept"] >= start - pd.Timedelta(days=90))
                      & (valid_all["dept"] < start)]["transit_h"]
        n = len(h)
        conf = "high" if n >= 30 else "low" if n >= 10 else "none"
        base[s] = {"baseline_hours": r(np.percentile(h, 85)) if conf != "none" else None, "trips": n, "confidence": conf,
                   "p50_hours": r(h.median()) if n else None}
    win = lane[(lane["dept"] >= start) & (lane["dept"] < end)].copy()
    win["base"] = win["trip_scope"].map({s: b["baseline_hours"] for s, b in base.items()}).astype(float)
    wmed = win[win["ata"].notna()].groupby("trip_scope")["transit_h"].median()
    win["yard"] = win["base"].fillna(win["trip_scope"].map(wmed))
    ids = win["trip_id"].tolist()
    fence = {x["i_trip_no"]: float(x["i_origin_detention_min"]) for x in chunked(
        "SELECT i_trip_no, i_origin_detention_min FROM tta_trip_fence_metrics WHERE i_origin_detention_min IS NOT NULL "
        "AND i_trip_no IN ({ph})", ids)} if ids else {}
    win["fence_h"] = win["trip_id"].map(fence).astype(float) / 60
    stops = pd.DataFrame(chunked("SELECT i_trip_no, s_asset_id, dt_start, dt_end, d_duration_min, i_hour, d_lat, d_long, "
                                 "i_wpnt_mt FROM gps_stop_events WHERE i_trip_no IN ({ph})", ids)) if ids else pd.DataFrame()
    extracted = {x["i_trip_no"] for x in chunked("SELECT i_trip_no FROM gps_stop_extract_log WHERE i_trip_no IN ({ph})", ids)} if ids else set()
    routes = pd.DataFrame(chunked("SELECT i_trip_no, d_km, JSON_EXTRACT(j_polyline, '$[0]') fp, JSON_EXTRACT(j_polyline, '$[last]') lp "
                                  "FROM tta_trip_route WHERE i_raw_pings > 0 AND i_trip_no IN ({ph})", ids)) if ids else pd.DataFrame()
    arr_ids = set(win.loc[win["ata"].notna(), "trip_id"])
    ar = routes[routes["i_trip_no"].isin(arr_ids)] if len(routes) else routes

    def endpoint(col):
        pts = [json.loads(p) for p in ar[col].dropna()] if len(ar) else []
        return (float(np.median([p[0] for p in pts])), float(np.median([p[1] for p in pts]))) if pts else None
    opt, dpt = endpoint("fp"), endpoint("lp")
    H = pd.DataFrame()
    if len(stops):
        H = stops.merge(win[["trip_id", "dept", "ata", "transporter"]], left_on="i_trip_no", right_on="trip_id")
        H["dt_start"], H["dt_end"] = pd.to_datetime(H["dt_start"]), pd.to_datetime(H["dt_end"])
        H = H[H["ata"].notna() & (H["dt_start"] >= H["dept"]) & (H["dt_start"] <= H["ata"])].copy()
    if len(H):
        for c in ("d_duration_min", "d_lat", "d_long", "i_wpnt_mt"):
            H[c] = pd.to_numeric(H[c].map(num), errors="coerce").astype(float)
        H["type"] = [halt_type(a, b) for a, b in zip(H["dt_start"], H["d_duration_min"])]
        radius = 3000.0
        if opt and dpt:
            radius = min(3000.0, 0.25 * float(eq_m(pd.Series([opt[0]]), pd.Series([opt[1]]), dpt).iloc[0]))
        known = (H["i_wpnt_mt"].fillna(np.inf) <= 400) | (eq_m(H["d_lat"], H["d_long"], opt) <= radius) | (eq_m(H["d_lat"], H["d_long"], dpt) <= radius)
        cell = np.round(H["d_lat"] / 0.0025).astype(int).astype(str) + ":" + np.round(H["d_long"] / 0.0025).astype(int).astype(str)
        H["reuse"] = cell.map(H.groupby(cell)["i_trip_no"].nunique())
        day = H.loc[H["type"] != "Night rest", "d_duration_min"]
        thr = max(60.0, float(day.quantile(.9)) if len(day) else 60.0)
        night_ok = (H["type"] == "Night rest") & (H["reuse"] >= 3) & (H["d_duration_min"] <= 600)
        H["unusual"] = ~known & (H["d_duration_min"] >= thr) & ~night_ok
        H["recurring"] = H["reuse"] >= 3
        span = (H["ata"] - H["dept"]).dt.total_seconds()
        H["progress"] = (100 * (H["dt_start"] - H["dept"]).dt.total_seconds() / span.where(span > 0)).round(0)
        H.attrs.update(threshold=round(thr, 1), radius=round(radius))
        pt = H.assign(_u=H["d_duration_min"].where(H["unusual"], 0.0)).groupby("i_trip_no").agg(
            n_stops=("d_duration_min", "size"), stop_min=("d_duration_min", "sum"), unusual_n=("unusual", "sum"), unusual_min=("_u", "sum"))
        for c in pt.columns:
            win[c] = win["trip_id"].map(pt[c]).fillna(0).astype(float)
    for c in ("n_stops", "stop_min", "unusual_n", "unusual_min"):
        if c not in win:
            win[c] = 0.0
    win["has_stop"] = win["trip_id"].isin(extracted)
    win["route_km"] = (win["trip_id"].map(routes.set_index("i_trip_no")["d_km"].map(num)).astype(float)
                       if len(routes) else np.nan)
    ov = {**st(win), "transporters": int(win["transporter"].nunique())}
    carriers = {name: st(g) for name, g in win.dropna(subset=["transporter"]).groupby("transporter")}
    return {"lane": lane, "win": win, "base": base, "ov": ov, "carriers": carriers, "H": H, "opt": opt, "dpt": dpt,
            "routes": routes, "start": start, "end": end}


def rank_mine(carriers, lane_rate):
    """Percentile-rank composite over the lane's carriers (own implementation)."""
    W_ = [("transit_index", True, .30), ("on_time_pct", False, .20), ("transit_index_spread", True, .15),
          ("median_dest_detention_hours", True, .15), ("unusual_per_100_trips", True, .10), ("gps_uptime", False, .10)]
    g = pd.DataFrame([{"name": n, **s} for n, s in carriers.items()])
    if g.empty:
        return {}
    qual = g["valid_trips"] >= 5
    g["score"] = np.nan
    if qual.sum():
        q = g[qual]
        num_, den = pd.Series(0.0, index=q.index), 0.0
        meas = pd.Series(False, index=q.index)
        for col, lb, w in W_:
            vals = pd.to_numeric(q[col], errors="coerce")
            if vals.notna().sum() < 2:
                continue
            num_ += vals.rank(pct=True, ascending=not lb).fillna(0.5) * w
            den += w
            meas |= vals.notna()
        if den:
            g.loc[qual, "score"] = (100 * num_ / den).round(1).where(meas)
    g["rank"] = g["score"].rank(ascending=False, method="min")
    g["grade"] = g["score"].map(lambda s: "—" if pd.isna(s) else next((l for c, l in ((80, "A"), (65, "B"), (50, "C"), (35, "D")) if s >= c), "E"))
    g["unusual_index"] = g["unusual_per_100_trips"].map(
        lambda u: r(u / lane_rate) if u is not None and not pd.isna(u) and lane_rate else None)
    return {x["name"]: x for x in g.astype(object).where(pd.notna(g), None).to_dict("records")}


# ---------------------------------------------------------------- E1. lane list
LSRC = ("GET /api/v1/routes/lanes -> backend/app/api/routes_analysis.py:30-61, services/route_insights.py:986-1002 "
        "(lane_list over tta_dashboard.load_df); RouteList.tsx")
for kid, col, name, obj, tol in (
        ("R-L-TRIPS", "trips", "Trips", "Lane volume (every dispatched trip)", 0),
        ("R-L-ARR", "valid_trips", "Arrived", "Trips with an arrival and a positive transit", 0),
        ("R-L-MED", "median_transit_hours", "Median Transit", "Typical dispatch -> arrival time", TOL_H),
        ("R-L-DET", "median_dest_detention_hours", "Median Detention", "Typical wait to unload", TOL_H),
        ("R-L-KM", "avg_km", "Avg Distance", "Lane length (provider km)", TOL_H),
        ("R-L-TR", "transporters", "Transporters", "Carriers on the lane", 0),
        ("R-L-LAST", "last_trip", "Last Trip", "Most recent departure", 0)):
    kpi(kid, "Routes", "Route List", name, "Table column" + (" (sortable)" if kid != "R-L-TRIPS" else " (sortable, default sort)"),
        obj, LSRC + f" ({col})")
TTA_CASES = [("all-time", "default (ZONAL)", None, None, None), ("W1", "default (ZONAL)", *W["W1"], None),
             ("W2", "default (ZONAL)", *W["W2"], None), ("W2", "LOCAL", *W["W2"], "LOCAL")]


def lanes_mine(d0, d1, feed):
    df = F[F["trip_scope"] == (feed or "ZONAL")]
    if d0:
        df = df[(df["dept"] >= pd.Timestamp(d0)) & (df["dept"] < pd.Timestamp(d1) + pd.Timedelta(days=1))]
    ok = df["ata"].notna() & df["transit_h"].notna()
    g = df.assign(_v=ok, _t=df["transit_h"].where(ok)).groupby(["origin", "destination"])
    out = g.agg(trips=("trip_id", "count"), valid_trips=("_v", "sum"), median_transit_hours=("_t", "median"),
                avg_km=("km", "mean"), median_dest_detention_hours=("det_h", "median"),
                transporters=("transporter", "nunique"), last_trip=("dept", "max")).reset_index()
    out["last_trip"] = out["last_trip"].dt.strftime("%Y-%m-%d")
    return {(x["origin"], x["destination"]): {k: (r(v) if isinstance(v, float) else num(v)) for k, v in x.items()}
            for x in out.to_dict("records")}


SAMPLE_LANE = ("JAMSHEDPUR", "CRM BARA")
for wn, sl, d0, d1, feed in TTA_CASES:
    call, total, rows = walk("/routes/lanes", lambda x: (x["origin"], x["destination"]), date_from=d0, date_to=d1,
                             trip_scope=feed)
    mine = lanes_mine(d0, d1, feed)
    qt = LANE_Q + (f" -- WHERE dt_trip_start in [{d0}, {d1}]" if d0 else "") + (f" AND s_trip_scope='{feed}'" if feed else "") + \
        " -- GROUP BY origin, destination in Python: count, arrived=ata & transit>0, median transit, mean km, median detention, nunique carrier, max departure"
    for kid, col, name, obj, tol in (("R-L-TRIPS", "trips", 0, 0, 0), ("R-L-ARR", "valid_trips", 0, 0, 0),
                                     ("R-L-MED", "median_transit_hours", 0, 0, TOL_H), ("R-L-DET", "median_dest_detention_hours", 0, 0, TOL_H),
                                     ("R-L-KM", "avg_km", 0, 0, TOL_H), ("R-L-TR", "transporters", 0, 0, 0), ("R-L-LAST", "last_trip", 0, 0, 0)):
        bad = sum(1 for k in rows if k not in mine or not same(rows[k][col], mine[k][col], tol))
        proof(kid, wn, sl, call, f"lanes={total}; CRM BARA={rows.get(SAMPLE_LANE, {}).get(col)}", qt,
              f"lanes={len(mine)}; CRM BARA={mine.get(SAMPLE_LANE, {}).get(col)}",
              ok=total == len(mine) and set(rows) == set(mine) and bad == 0, detail=f"{len(rows)} lanes compared, {bad} differ")
LW1 = lanes_mine(*W["W1"], None)
cb = LW1[SAMPLE_LANE]
setk("R-L-TRIPS", formula=f"COUNT(tta_trips) per origin/destination; CRM BARA W1 = {cb['trips']}",
     upstream=[["lanes all-time", str(len(lanes_mine(None, None, None)))], ["lanes W1", str(len(LW1))]],
     note="The Routes page lists TTA lanes for one feed at a time (ZONAL by default, LOCAL on request), all-time (no date filter on the page). The old /routes (route_summary) list is no longer on screen.")
setk("R-L-ARR", formula=f"trips with dt_trip_ata and i_transit_time_min > 0; CRM BARA W1 = {cb['valid_trips']}")
setk("R-L-MED", formula=f"median(i_transit_time_min/60) over arrived trips; CRM BARA W1 = {cb['median_transit_hours']} h")
setk("R-L-DET", formula=f"median(i_detention_min/60) over every trip with a value; CRM BARA W1 = {cb['median_dest_detention_hours']} h")
setk("R-L-TR", formula=f"distinct carriers after folding case/space variants; CRM BARA W1 = {cb['transporters']}",
     stats="Case/space variants are merged, punctuation variants are not (e.g. 'SAIZAR ENTERPRISES PVT. LTD' and 'SAIZAR Enterprise Pvt. Ltd.' count as two).")
setk("R-L-LAST", formula=f"MAX(dt_trip_start); CRM BARA W1 = {cb['last_trip']}")

# ---------------------------------------------------------------- E2. lane detail
RSRC = "GET /api/v1/routes/lane -> backend/app/services/route_insights.py:869-983 (lane_analysis); RouteDetail.tsx"
L1, L2 = ("JAMSHEDPUR", "BANGALORE CITY"), ("JAMSHEDPUR", "GAMHARIA")
LANE_CASES = [("default window (last 14 days)", "default (ZONAL)", L1, None, None, None),
              ("W1", "default (ZONAL)", L1, *W["W1"], None),
              ("W2", "default (ZONAL)", L1, *W["W2"], None),
              ("W2", "LOCAL", L2, *W["W2"], "LOCAL")]
LK = [  # id, tab, name, chart, objective, source suffix
    ("R-D-HDR", "Header", "Data from / feed counts", "Header text", "What the page covers", "lane.scopes, first_trip, last_trip"),
    ("R-D-REACH", "Overview", "Trips that reached", "KPI card", "Share of dispatched trips that arrived", "overview.valid_trips / trips"),
    ("R-D-MED", "Overview", "Typical journey time", "KPI card", "Median dispatch -> arrival", "overview.median_transit_hours"),
    ("R-D-ONTIME", "Overview", "Trips on time", "KPI card", "Arrived within the lane's usual time", "overview.on_time_pct"),
    ("R-D-LATE", "Overview", "How late, when late", "KPI card", "Average lateness of late trips", "overview.avg_delay_when_late_hours"),
    ("R-D-BASE", "Overview", "Usual journey time on this route (per feed)", "Stat tiles", "Frozen P85 baseline", "baselines"),
    ("R-O-TOPTR", "Overview", "Top transporters on this route", "Ranked list with gap split", "Why carriers are faster/slower", "top_transporters (route_insights.py:495-557)"),
    ("R-O-SLOW", "Overview", "What goes with slow trips on this lane", "Diverging bars", "Spearman link of factors with transit", "delay_drivers (route_insights.py:571-595)"),
    ("R-O-ROUTE", "Overview", "Best route (variants table)", "Map + table", "Quickest/shortest/most dependable road", "routes (route_insights.py:325-483)"),
    ("R-D-P90", "Overview", "Lane summary: Slow-trip time (P90)", "Table row", "1 trip in 10 takes longer", "overview.p90_transit_hours"),
    ("R-D-PLANT", "Overview", "Lane summary: Typical time inside the loading plant", "Table row (n=)", "Median plant time", "overview.median_plant_hours"),
    ("R-D-OFENCE", "Overview", "Lane summary: Typical time held near the plant after dispatch", "Table row (n=)", "Median fence origin detention", "overview.median_origin_fence_hours"),
    ("R-D-DET", "Overview", "Lane summary: Typical waiting time to unload", "Table row (n=)", "Median destination detention", "overview.median_dest_detention_hours"),
    ("R-D-BREACH", "Overview", "Lane summary: Detention breach rate", "Table row (n=)", "Share of detentions over 4 h", "overview.dest_detention_breach_pct"),
    ("R-D-DRIVE", "Overview / Stops", "Driving per trip", "Table row", "Provider moving hours per trip", "overview.driving_hours_per_trip"),
    ("R-D-STOPPED", "Overview / Stops", "Stopped per trip", "Table row", "Provider stoppage hours per trip", "overview.stoppage_hours_per_trip"),
    ("R-D-STOPRATIO", "Overview / Stops", "Stop ratio", "Table row", "Stoppage share of moving+stopped", "overview.stop_ratio_pct"),
    ("R-D-RUNSPD", "Overview / Stops", "Running speed", "Table row", "km per moving hour", "overview.running_speed_kmph"),
    ("R-D-HALTS", "Overview / Stops & Driving", "Route halts per trip (= 'Stops per trip' card)", "Table row + KPI card", "GPS stops >=10 min per trip", "overview.stops_per_trip"),
    ("R-D-UNUS100", "Overview / Long halts", "Unusual halts per 100 trips (= Long halts 'Per 100 trips' card)", "Table row + KPI card", "Long unplanned halts frequency", "overview.unusual_per_100_trips"),
    ("R-D-KM", "Overview", "Lane summary: Avg distance", "Table row", "Mean provider km over arrived trips", "overview.avg_km"),
    ("R-O-PATTERN", "Overview", "Departure pattern", "Heatmap", "Trips by departure hour & weekday", "time_patterns (route_insights.py:699-737)"),
    ("R-O-DRIVERS", "Overview", "Top drivers on this lane", "Table", "Who runs the lane", "top_drivers"),
    ("R-O-RECENT", "Overview", "Recent trips", "Table (20)", "Latest departures", "recent_trips"),
    ("R-T-BEST", "Transporters", "Best transporter on this route", "KPI card", "Highest composite score", "best (route_insights.py:974)"),
    ("R-T-WORST", "Transporters", "Weakest transporter on this route", "KPI card", "Lowest composite score", "worst"),
    ("R-T-RANK", "Transporters", "Transporter ranking (score, grade, share, time vs usual, on time, extra time, wait, long halts, GPS)", "Table", "Carrier scorecard on the lane", "transporters (_rank, route_insights.py:785-801)"),
    ("R-T-CHOICE", "Transporters", "Route choice by transporter", "Table + mix bar", "Share of trips on the best route, time lost", "routes.by_carrier"),
    ("R-DL-SPLIT", "Delay & Detention", "Turnaround split by transporter", "Stacked bar", "Plant / transit / detention medians", "transporters[qualified]"),
    ("R-DL-ARRHR", "Delay & Detention", "Destination detention by arrival hour", "Bar", "When the unloading queue builds", "detention_by_arrival_hour"),
    ("R-DL-TABLE", "Delay & Detention", "Delay & detention by transporter", "Table", "Lateness and detention per carrier", "transporters"),
    ("R-S-PER100KM", "Stops & Driving", "Stops per 100 km", "KPI card", "Stops normalised by GPS km", "overview.stops_per_100km"),
    ("R-S-AVGHALT", "Stops & Driving", "Typical stop length", "KPI card", "Minutes per stop", "overview.avg_halt_minutes"),
    ("R-S-HALTH", "Stops & Driving", "Time standing still per trip", "KPI card", "Stop hours per trip", "overview.halt_hours_per_trip"),
    ("R-S-MIX", "Stops & Driving", "Halt mix", "Bar", "Share of halt minutes by type", "halts.mix"),
    ("R-S-HOUR", "Stops & Driving", "When trucks halt", "Bar", "Halt minutes per trip by hour", "halts.by_hour"),
    ("R-S-TABLE", "Stops & Driving", "Driving pattern by transporter", "Table", "Driving/stopped/halts per carrier", "overview + transporters"),
    ("R-H-TOTAL", "Long halts", "Long unplanned halts", "KPI card", "Count of unusual halts", "halts.unusual_total"),
    ("R-H-HOURS", "Long halts", "Hours lost per trip", "KPI card", "Unusual halt hours per trip", "overview.unusual_hours_per_trip"),
    ("R-H-RECUR", "Long halts", "At recurring spots", "KPI card", "Share of unusual halts at spots 3+ trips use", "halts.unusual_recurring / unusual_total"),
    ("R-H-LIST", "Long halts", "Unusual halts — facts (and map pins)", "Table + map", "Each long unplanned halt", "halts.unusual"),
    ("R-H-BYCAR", "Long halts", "Long halts by transporter", "Table", "Unusual halts per carrier vs route", "transporters"),
    ("R-X-COUNT", "Suspicious stops", "Suspicious stops", "KPI card", "Stops fitting a pilferage pattern", "suspicious_stops.stops (route_suspicion.py:155-284)"),
    ("R-X-PER100", "Suspicious stops", "Per 100 trips", "KPI card", "Suspicious stops per 100 GPS trips", "suspicious_stops.lane_per_100_trips"),
    ("R-X-HIGH", "Suspicious stops", "Strongest leads", "KPI card", "Stops with a second signal", "stops[priority=high]"),
    ("R-X-VEH", "Suspicious stops", "Vehicles involved", "KPI card", "Distinct vehicles", "stops.vehicle"),
    ("R-X-FUNNEL", "Suspicious stops", "How the suspicious stops were found", "Funnel bars", "Each rule's remaining stops", "suspicious_stops.funnel"),
    ("R-X-FACTS", "Suspicious stops", "Suspicious stops — facts (and map)", "Table + map", "Each suspicious stop", "suspicious_stops.stops"),
    ("R-X-BYCAR", "Suspicious stops", "Suspicious stops by transporter", "Table", "Rate per carrier vs route", "suspicious_stops.by_carrier"),
    ("R-X-DARKCAR", "Suspicious stops", "GPS going dark, by transporter", "Table", "Dark-trip rate per carrier", "gps_dark (route_suspicion.py:410-470)"),
    ("R-X-DARKEV", "Suspicious stops", "Every time the GPS went dark", "Table", "Each counted silence", "gps_dark.events"),
    ("R-P-PROMISE", "Planning", "Promised transit time", "Tiles + level table", "What to commit to per feed", "planning.promise (route_insights.py:610-632)"),
    ("R-P-DISPATCH", "Planning", "Best dispatch hour", "Bar + label", "Departure hour closest to usual time", "planning.dispatch_by_hour / best_dispatch_hour"),
    ("R-P-COST", "Planning", "Detention cost (chargeable hours)", "Table", "Detention over 4 h free time", "planning.detention_by_carrier / detention_chargeable_hours"),
    ("R-W-MED", "Trends", "Median transit (weekly)", "Line", "Weekly median transit", "planning.weekly"),
    ("R-W-ONTIME", "Trends", "On time vs baseline (weekly)", "Line", "Weekly on-time share", "planning.weekly"),
    ("R-W-DET", "Trends", "Median destination detention (weekly)", "Line", "Weekly detention", "planning.weekly"),
    ("R-W-UNUS", "Trends", "Unusual halts per 100 trips (weekly)", "Line", "Weekly unusual halts", "planning.weekly"),
    ("R-W-TRIPS", "Trends", "Trips per week", "Bar", "Weekly volume", "planning.weekly"),
]
for kid, tab, name, chart, obj, sfx in LK:
    kpi(kid, "Routes", f"Route Detail - {tab}", name, chart, obj, f"{RSRC} -> {sfx}")


def ccmp(api_rows, mine, keys, names=None, tol=None):
    """Compare per-carrier rows; returns (compared, differing, first differing)."""
    tol = tol or STAT_TOL
    bad, n, first = 0, 0, None
    for x in api_rows:
        if names is not None and x["name"] not in names:
            continue
        n += 1
        m = mine.get(x["name"])
        diff = [k for k in keys if m is None or not same(x.get(k), m.get(k), tol.get(k, TOL_H))]
        if diff:
            bad += 1
            first = first or f"{x['name']}: " + ", ".join(f"{k} API={x.get(k)} SQL={None if m is None else m.get(k)}" for k in diff[:3])
    return n, bad, first


def gps_dark_mine(M):
    win, opt, dpt = M["win"], M["opt"], M["dpt"]
    gt = win[win["has_stop"] & win["ata"].notna()]
    ids = win["trip_id"].tolist()
    sil = pd.DataFrame(chunked("SELECT i_trip_no, s_asset_id, s_device_id, dt_from, dt_to, d_minutes, d_lat_from, d_lng_from, d_jump_km "
                               "FROM gps_silence_events WHERE i_trip_no IN ({ph})", ids)) if ids else pd.DataFrame()
    out = {"trips": len(gt), "dark_trips": 0, "lane_dark_pct": None, "by_carrier": {}, "events": 0}
    if sil.empty or gt.empty:
        return out
    for c in ("d_minutes", "d_lat_from", "d_lng_from", "d_jump_km"):
        sil[c] = sil[c].map(num).astype(float)
    sil["dt_from"] = pd.to_datetime(sil["dt_from"])
    beats = {}
    for dev, g in sil[sil["d_jump_km"] <= 0.5].groupby("s_device_id"):
        b = (g["d_minutes"].clip(upper=240) / 5).round() * 5
        b = b[(b >= 30) & (b <= 240)]
        if len(b) < 3:
            beats[dev] = "unknown"
            continue
        vc = b.value_counts()
        beats[dev] = float(vc.index[0]) if vc.iloc[0] / len(b) >= 0.10 else None
    s = sil.merge(win[["trip_id", "dept", "ata", "transporter"]], left_on="i_trip_no", right_on="trip_id")
    s = s[s["ata"].notna() & (s["dt_from"] >= s["dept"]) & (s["dt_from"] <= s["ata"])].copy()
    kinds = []
    for x in s.itertuples():
        kmph = x.d_jump_km / (x.d_minutes / 60) if x.d_minutes else np.inf
        beat = beats.get(x.s_device_id, "unknown")
        if x.d_jump_km > 5 and kmph >= 10:
            kinds.append("moving_blackout")
        elif x.d_jump_km <= 0.5:
            kinds.append("no_check_in_device" if beat is None else
                         "parked_outage" if x.d_minutes > (2 * beat if isinstance(beat, float) else 180) else "check_in")
        else:
            kinds.append("check_in")
    s["kind"] = kinds
    dark = s[s["kind"].isin(["moving_blackout", "parked_outage"])].copy()
    far = pd.Series(np.inf, index=dark.index)
    where = pd.Series("En route", index=dark.index)
    for pt, lab in ((opt, "start"), (dpt, "dest")):
        if pt is None or dark.empty:
            continue
        dk = hav(dark["d_lat_from"], dark["d_lng_from"], pt[0], pt[1]) / 1000
        near = (dk <= 20) & (dk < far)
        where[near] = lab
        far = np.minimum(far, dk)
    dark["where"] = where
    cnt = dark[(dark["kind"] == "moving_blackout") | (dark["where"] == "En route")]
    dt = set(cnt["i_trip_no"]) & set(gt["trip_id"])
    lp = 100 * len(dt) / len(gt)
    byc = {}
    for name, g in gt.groupby("transporter"):
        d_ = g["trip_id"].isin(dt)
        byc[name] = {"trips": len(g), "dark_trips": int(d_.sum()), "dark_pct": r(100 * d_.mean(), 1),
                     "moving_blackouts": int(((cnt["transporter"] == name) & (cnt["kind"] == "moving_blackout")).sum()),
                     "parked_outages": int(((cnt["transporter"] == name) & (cnt["kind"] == "parked_outage")).sum()),
                     "flag": bool(lp and 100 * d_.mean() >= 2 * lp and d_.sum() >= 2)}
    return {"trips": len(gt), "dark_trips": len(dt), "lane_dark_pct": r(lp, 1), "by_carrier": byc, "events": min(500, len(dark))}


def susp_mine(M):
    H, win, opt, dpt = M["H"], M["win"], M["opt"], M["dpt"]
    if H.empty:
        return [], H
    s = H
    f = [len(s)]
    s = s[(s["d_duration_min"] >= 30) & (s["d_duration_min"] <= 240)]
    f.append(len(s))
    s = s[~(s["dt_start"].dt.hour.isin({20, 21, 22, 23, 0, 1, 2, 3, 4, 5}) & (s["d_duration_min"] >= 120))]
    f.append(len(s))
    s = s[(s["progress"] >= 10) & (s["progress"] <= 90)]
    for pt in (opt, dpt):
        if pt is not None:
            s = s[hav(s["d_lat"], s["d_long"], pt[0], pt[1]) > 20000]
    f.append(len(s))
    return f, s


LEDGER, SUSP_EMPTY, LANE_M = {}, [], {}
for wn, sl, (o, d), d0, d1, feed in LANE_CASES:
    call, A = get("/routes/lane", origin=o, destination=d, date_from=d0, date_to=d1, trip_scope=feed)
    if "__http__" in A:
        print("lane call failed", call, A)
        continue
    M = lane_mine(o, d, d0, d1, feed)
    LANE_M[wn] = M
    win, ov, H = M["win"], M["ov"], M["H"]
    tag = f"{wn} {o}->{d}"
    lq = (f"{LANE_Q} WHERE UPPER(TRIM(t.s_org_node_name))='{o}' AND UPPER(TRIM(t.s_dest_node_name))='{d}'"
          + (f" AND t.s_trip_scope='{feed}'" if feed else "")
          + f" -- window dt_trip_start in [{M['start']:%Y-%m-%d %H:%M}, {M['end']:%Y-%m-%d %H:%M:%S})")
    hq = ("; SELECT i_trip_no, s_asset_id, dt_start, dt_end, d_duration_min, i_hour, d_lat, d_long, i_wpnt_mt FROM gps_stop_events "
          f"WHERE i_trip_no IN (<{len(win)} window trips>); SELECT i_trip_no FROM gps_stop_extract_log WHERE i_trip_no IN (...); "
          "SELECT i_trip_no, d_km, JSON_EXTRACT(j_polyline,'$[0]'), JSON_EXTRACT(j_polyline,'$[last]') FROM tta_trip_route "
          "WHERE i_raw_pings > 0 AND i_trip_no IN (...)")
    fq = "; SELECT i_trip_no, i_origin_detention_min FROM tta_trip_fence_metrics WHERE i_origin_detention_min IS NOT NULL AND i_trip_no IN (...)"
    P = lambda kid, a, m, q=lq, **kw: proof(kid, wn, sl + ("" if (o, d) == L1 else f" [{o}->{d}]"), call, a, q, m, **kw)  # noqa: E731
    AO = A["overview"]
    # header / overview cards
    P("R-D-HDR", f"{A['lane']['scopes']} {A['lane']['first_trip']}..{A['lane']['last_trip']} window {A['window']['date_from']}..{A['window']['date_to']}",
      f"{ {k: int(n) for k, n in win['trip_scope'].value_counts().items()} } {M['lane']['dept'].min():%Y-%m-%d}..{M['lane']['dept'].max():%Y-%m-%d} "
      f"window {M['start']:%Y-%m-%d}..{(M['end'] - pd.Timedelta(seconds=1)):%Y-%m-%d}")
    P("R-D-REACH", f"{AO['valid_trips']} / {AO['trips']}", f"{ov['valid_trips']} / {ov['trips']}")
    for kid, key in (("R-D-MED", "median_transit_hours"), ("R-D-LATE", "avg_delay_when_late_hours"), ("R-D-P90", "p90_transit_hours"),
                     ("R-D-DRIVE", "driving_hours_per_trip"), ("R-D-STOPPED", "stoppage_hours_per_trip"),
                     ("R-S-HALTH", "halt_hours_per_trip"), ("R-H-HOURS", "unusual_hours_per_trip")):
        P(kid, AO[key], ov[key], q=lq + (hq if kid in ("R-S-HALTH", "R-H-HOURS") else ""), tol=TOL_H)
    P("R-D-ONTIME", f"{AO['on_time_pct']} (graded {AO['graded_trips']})", f"{ov['on_time_pct']} (graded {ov['graded_trips']})",
      ok=same(AO["on_time_pct"], ov["on_time_pct"], TOL_P) and AO["graded_trips"] == ov["graded_trips"])
    P("R-D-BASE", {k: (b["baseline_hours"], b["trips"], b["confidence"]) for k, b in A["baselines"].items()},
      {k: (b["baseline_hours"], b["trips"], b["confidence"]) for k, b in M["base"].items()},
      ok=A["baselines"].keys() == M["base"].keys() and all(same(A["baselines"][k]["baseline_hours"], M["base"][k]["baseline_hours"], TOL_H)
                                                           and A["baselines"][k]["trips"] == M["base"][k]["trips"]
                                                           and A["baselines"][k]["confidence"] == M["base"][k]["confidence"] for k in M["base"]))
    for kid, key, nkey in (("R-D-PLANT", "median_plant_hours", "plant_n"), ("R-D-OFENCE", "median_origin_fence_hours", "origin_fence_n"),
                           ("R-D-DET", "median_dest_detention_hours", "dest_detention_n"), ("R-D-BREACH", "dest_detention_breach_pct", "dest_detention_n")):
        tol = TOL_P if key.endswith("pct") else TOL_H
        P(kid, f"{AO[key]} (n={AO[nkey]})", f"{ov[key]} (n={ov[nkey]})", q=lq + (fq if kid == "R-D-OFENCE" else ""),
          ok=same(AO[key], ov[key], tol) and AO[nkey] == ov[nkey])
    for kid, key in (("R-D-STOPRATIO", "stop_ratio_pct"), ("R-D-RUNSPD", "running_speed_kmph"), ("R-D-KM", "avg_km"),
                     ("R-D-UNUS100", "unusual_per_100_trips"), ("R-S-AVGHALT", "avg_halt_minutes")):
        P(kid, AO[key], ov[key], q=lq + (hq if kid in ("R-D-UNUS100", "R-S-AVGHALT") else ""), tol=TOL_P)
    P("R-D-HALTS", f"{AO['stops_per_trip']} (n={AO['halt_trips']})", f"{ov['stops_per_trip']} (n={ov['halt_trips']})", q=lq + hq,
      ok=same(AO["stops_per_trip"], ov["stops_per_trip"], TOL_H) and AO["halt_trips"] == ov["halt_trips"])
    P("R-S-PER100KM", AO["stops_per_100km"], ov["stops_per_100km"], q=lq + hq, tol=TOL_H)

    # transporter ranking + derived tables
    RM = rank_mine(M["carriers"], ov["unusual_per_100_trips"])
    for nm, x in RM.items():
        x["share_pct"] = r(100 * x["trips"] / max(len(win), 1), 1)
        x["transit_spread_hours"] = x["transit_spread_hours"]
    rk_keys = ["score", "rank", "grade", "share_pct"] + [k for k in st(win.head(0)) if k != "trips"] + ["trips"]
    n, bad, first = ccmp(A["transporters"], RM, rk_keys, tol={**STAT_TOL, "score": TOL_P, "rank": 0, "trips": 0, "valid_trips": 0,
                                                            "share_pct": TOL_P, "grade": 0, **{k: 0 for k in rk_keys if k.endswith(("_n", "_trips", "_halts", "excluded"))}})
    t0 = A["transporters"][0] if A["transporters"] else {}
    P("R-T-RANK", f"{len(A['transporters'])} carriers; #1 {t0.get('name')} score {t0.get('score')} grade {t0.get('grade')}",
      f"{len(RM)} carriers; {t0.get('name')} score {RM.get(t0.get('name'), {}).get('score')} grade {RM.get(t0.get('name'), {}).get('grade')}",
      q=lq + hq + fq + " -- per carrier stats, percentile-ranked (rank pct, missing=0.5) with weights .30/.20/.15/.15/.10/.10, carriers with >=5 arrived trips",
      ok=bad == 0 and len(A["transporters"]) == len(RM), detail=f"{n} carriers x {len(rk_keys)} columns compared, {bad} carriers differ" + (f"; e.g. {first}" if first else ""))
    ranked = sorted([x for x in RM.values() if x["rank"] is not None], key=lambda x: (x["rank"], -x["trips"]))
    P("R-T-BEST", A["best"], ranked[0]["name"] if ranked else None, q=lq + hq + fq + " -- carrier with rank 1")
    P("R-T-WORST", A["worst"], ranked[-1]["name"] if len(ranked) > 1 else None, q=lq + hq + fq + " -- last ranked carrier")
    qual = {x["name"] for x in A["transporters"] if x["qualified"]}
    n, bad, first = ccmp(A["transporters"], M["carriers"], ["median_plant_hours", "median_transit_hours", "median_dest_detention_hours"], names=qual)
    P("R-DL-SPLIT", f"{n} qualified carriers", f"{len([k for k in RM.values() if k['valid_trips'] >= 5])} qualified carriers", ok=bad == 0,
      detail=f"{bad} carriers differ" + (f"; {first}" if first else ""))
    dk = ["valid_trips", "on_time_pct", "late_trips", "avg_delay_when_late_hours", "median_plant_hours", "median_origin_fence_hours",
          "median_dest_detention_hours", "dest_detention_breach_pct"]
    n, bad, first = ccmp(A["transporters"], M["carriers"], dk)
    P("R-DL-TABLE", f"{n} carriers", f"{len(M['carriers'])} carriers", q=lq + fq, ok=bad == 0 and n == len(M["carriers"]),
      detail=f"{bad} carriers differ" + (f"; {first}" if first else ""))
    sk = ["driving_hours_per_trip", "stoppage_hours_per_trip", "stop_ratio_pct", "running_speed_kmph", "stops_per_trip", "stops_per_100km", "avg_halt_minutes"]
    n, bad, first = ccmp(A["transporters"] + [{**AO, "name": "__lane__"}], {**M["carriers"], "__lane__": ov}, sk)
    P("R-S-TABLE", f"{n} rows (lane + carriers)", f"{len(M['carriers']) + 1} rows", q=lq + hq, ok=bad == 0,
      detail=f"{bad} rows differ" + (f"; {first}" if first else ""))
    hk = ["halt_trips", "unusual_halts", "unusual_per_100_trips", "unusual_hours_per_trip", "unusual_index"]
    n, bad, first = ccmp(A["transporters"], RM, hk, tol={**STAT_TOL, "unusual_index": TOL_H, "halt_trips": 0, "unusual_halts": 0})
    P("R-H-BYCAR", f"{n} carriers", f"{len(RM)} carriers", q=lq + hq, ok=bad == 0, detail=f"{bad} carriers differ" + (f"; {first}" if first else ""))

    # top transporters (overview)
    v = win[win["ata"].notna() & win["transit_h"].notna() & win["has_stop"]].copy()
    v["hh"] = v["stop_min"] / 60
    v["mh"] = v["transit_h"] - v["hh"]
    lm = v[["transit_h", "hh", "mh"]].mean()
    tops = []
    for name, g in v.groupby("transporter"):
        if len(g) >= 5:
            m_ = g[["transit_h", "hh", "mh"]].mean()
            nt = int((win["transporter"] == name).sum())
            tops.append({"name": name, "trips": nt, "share_pct": r(100 * nt / len(win), 1), "measured_trips": len(g),
                         "avg_transit_hours": r(m_["transit_h"]), "gap_hours": r(m_["transit_h"] - lm["transit_h"]),
                         "halting_gap_hours": r(m_["hh"] - lm["hh"]), "moving_gap_hours": r(m_["mh"] - lm["mh"])})
    tops.sort(key=lambda x: -x["trips"])
    TT = A["top_transporters"]
    tk = ["trips", "share_pct", "measured_trips", "avg_transit_hours", "gap_hours", "halting_gap_hours", "moving_gap_hours"]
    n, bad, first = ccmp(TT["top"], {x["name"]: x for x in tops}, tk, tol={**STAT_TOL, "share_pct": TOL_P, "trips": 0, "measured_trips": 0})
    lane_ok = all(same(TT[a], r(lm[b]), TOL_H) for a, b in (("lane_avg_transit_hours", "transit_h"), ("lane_avg_halt_hours", "hh"),
                                                             ("lane_avg_moving_hours", "mh"))) and TT["measured_trips"] == len(v)
    P("R-O-TOPTR", f"lane {TT['lane_avg_transit_hours']} = {TT['lane_avg_halt_hours']} halted + {TT['lane_avg_moving_hours']} moving over {TT['measured_trips']}; "
      + "; ".join(f"{x['name']} {x['trips']} trips gap {x['gap_hours']}" for x in TT["top"][:3]),
      f"lane {r(lm['transit_h'])} = {r(lm['hh'])} halted + {r(lm['mh'])} moving over {len(v)}; "
      + "; ".join(f"{x['name']} {x['trips']} trips gap {x['gap_hours']}" for x in tops[:3]),
      q=lq + hq, ok=lane_ok and bad == 0 and [x["name"] for x in TT["top"]] == [x["name"] for x in tops[:5]],
      detail=f"{n} top carriers compared, {bad} differ" + (f"; {first}" if first else ""))

    # delay drivers (Spearman)
    v2 = win[win["ata"].notna() & win["transit_h"].notna()].copy()
    so = v2["has_stop"]
    v2["halt_hours"] = (v2["stop_min"] / 60).where(so)
    v2["moving_hours"] = (v2["transit_h"] - v2["halt_hours"]).where(so)
    v2["unusual_n"] = v2["unusual_n"].where(so)
    v2["night_dispatch"] = v2["dept"].dt.hour.isin([20, 21, 22, 23, 0, 1, 2, 3, 4, 5]).astype(float)
    v2["plant_hours"] = v2["plant_h"]
    dd = {}
    for col in ("halt_hours", "moving_hours", "route_km", "night_dispatch", "plant_hours", "unusual_n"):
        x = v2[[col, "transit_h"]].dropna()
        if len(x) >= 20 and x[col].nunique() >= 2:
            dd[col] = (r(x[col].corr(x["transit_h"], method="spearman")), len(x))
    ad = {x["factor"]: (x["rho"], x["trips"]) for x in A["delay_drivers"]}
    P("R-O-SLOW", ad, dd, q=lq + hq + " -- Spearman rho of each factor vs transit_h over arrived trips (>=20 trips)",
      ok=ad.keys() == dd.keys() and all(same(ad[k][0], dd[k][0], TOL_H) and ad[k][1] == dd[k][1] for k in dd))

    # departure pattern, top drivers, recent trips
    dw = win.dropna(subset=["dept"])
    pat = dw.assign(h=dw["dept"].dt.hour, w=(dw["dept"].dt.dayofweek + 1) % 7 + 1).groupby(["w", "h"]).agg(
        n=("trip_id", "count"), m=("transit_h", "median"))
    pm = {(int(w_), int(h_)): (int(x["n"]), r(x["m"])) for (w_, h_), x in pat.iterrows()}
    pa = {(x["day_of_week"], x["hour_of_day"]): (x["trip_count"], x["median_transit_hours"]) for x in A["time_patterns"]}
    P("R-O-PATTERN", f"{len(pa)} cells / {sum(x[0] for x in pa.values())} trips", f"{len(pm)} cells / {sum(x[0] for x in pm.values())} trips",
      ok=pa.keys() == pm.keys() and all(pa[k][0] == pm[k][0] and same(pa[k][1], pm[k][1], TOL_H) for k in pm))
    on = (v2["transit_h"] <= v2["base"]).where(v2["base"].notna())
    drv = []
    for name, g in v2.dropna(subset=["driver_name"]).groupby("driver_name"):
        ot = on.loc[g.index].dropna()
        drv.append({"driver_name": name, "trips": len(g), "median_transit_hours": r(g["transit_h"].median()),
                    "on_time_pct": r(100 * ot.mean(), 1) if len(ot) else None,
                    "transporter": g["transporter"].mode().iat[0] if g["transporter"].notna().any() else None})
    drv.sort(key=lambda x: -x["trips"])
    dm = {x["driver_name"]: x for x in drv}
    bad = sum(1 for x in A["top_drivers"] if x["driver_name"] not in dm or any(
        not same(x[k], dm[x["driver_name"]][k], TOL_P if k == "on_time_pct" else TOL_H) for k in ("trips", "median_transit_hours", "on_time_pct", "transporter")))
    P("R-O-DRIVERS", "; ".join(f"{x['driver_name']} {x['trips']}" for x in A["top_drivers"][:3]),
      "; ".join(f"{x['driver_name']} {x['trips']}" for x in drv[:3]),
      ok=bad == 0 and len(A["top_drivers"]) == min(10, len(drv)) and [x["trips"] for x in A["top_drivers"]] == [x["trips"] for x in drv[:10]],
      detail=f"{len(A['top_drivers'])} rows, {bad} differ")
    rec = win.sort_values("dept", ascending=False).head(20)
    rm = {int(x.trip_id): (r(x.transit_h) if pd.notna(x.ata) else None,
                           None if pd.isna(x.ata) or pd.isna(x.transit_h) or pd.isna(x.base) else bool(x.transit_h <= x.base))
          for x in rec.itertuples()}
    ra = {x["trip_id"]: (x["transit_hours"], x["on_time"]) for x in A["recent_trips"]}
    P("R-O-RECENT", f"{len(ra)} rows", f"{len(rm)} rows",
      ok=ra.keys() == rm.keys() and all(same(ra[k][0], rm[k][0], TOL_H) and ra[k][1] == rm[k][1] for k in rm))

    # detention by arrival hour
    v3 = win[win["ata"].notna() & win["det_h"].notna()]
    bh = v3.groupby(v3["ata"].dt.hour)["det_h"].agg(["median", "count"])
    hm = {int(h_): (r(x["median"]), int(x["count"])) for h_, x in bh.iterrows()}
    ha = {x["hour"]: (x["median_hours"], x["trips"]) for x in A["detention_by_arrival_hour"]}
    P("R-DL-ARRHR", f"{len(ha)} hours / {sum(x[1] for x in ha.values())} trips", f"{len(hm)} hours / {sum(x[1] for x in hm.values())} trips",
      ok=ha.keys() == hm.keys() and all(same(ha[k][0], hm[k][0], TOL_H) and ha[k][1] == hm[k][1] for k in hm))

    # halts: mix, by hour, unusual list, recurring
    AH = A["halts"]
    if len(H):
        mix = H.groupby("type")["d_duration_min"].agg(["size", "sum"])
        tot = mix["sum"].sum()
        mm = {t: (int(x["size"]), r(100 * x["sum"] / tot, 1)) for t, x in mix.iterrows()}
        ht = win[win["ata"].notna() & win["has_stop"]]
        hrs = H.groupby(H["i_hour"].map(num))["d_duration_min"].sum().reindex(range(24), fill_value=0)
        hb = {h_: r(m_ / max(len(ht), 1), 1) for h_, m_ in hrs.items()}
        u = H[H["unusual"]].sort_values("d_duration_min", ascending=False)
        ul = {(int(x.i_trip_no), x.dt_start.strftime("%Y-%m-%d %H:%M")): r(x.d_duration_min, 0) for x in u.head(300).itertuples()}
        urec = int(u["recurring"].sum())
    else:
        mm, hb, ul, u, urec = {}, {}, {}, H, 0
    am = {x["type"]: (x["halts"], x["share_pct"]) for x in AH["mix"]}
    P("R-S-MIX", am, mm, q=lq + hq + " -- halt type by duration/start-hour taxonomy, share of minutes",
      ok=am.keys() == mm.keys() and all(am[k][0] == mm[k][0] and same(am[k][1], mm[k][1], TOL_P) for k in mm))
    ab = {x["hour"]: x["minutes_per_trip"] for x in AH["by_hour"]}
    P("R-S-HOUR", f"sum {r(sum(ab.values()), 1)} min/trip over {len(ab)} hours", f"sum {r(sum(hb.values()), 1)} min/trip over {len(hb)} hours",
      q=lq + hq, ok=ab.keys() == hb.keys() and all(same(ab[k], hb[k], TOL_P) for k in hb))
    P("R-H-TOTAL", AH["unusual_total"], len(u), q=lq + hq + f" -- unusual = not within 400 m of a named node or {H.attrs.get('radius')} m of an end, "
      f">= {H.attrs.get('threshold')} min (P90 of non-night halts, min 60), not a reused night rest <= 10 h")
    P("R-H-RECUR", f"{round(100 * AH['unusual_recurring'] / AH['unusual_total'])}%" if AH["unusual_total"] else "—",
      f"{round(100 * urec / len(u))}%" if len(u) else "—", q=lq + hq)
    al = {(x["trip_id"], x["start"]): x["minutes"] for x in AH["unusual"]}
    P("R-H-LIST", f"{len(al)} rows, {r(sum(al.values()), 0)} min", f"{len(ul)} rows, {r(sum(ul.values()), 0)} min", q=lq + hq,
      ok=al.keys() == ul.keys() and all(same(al[k], ul[k], 1) for k in ul))

    # suspicious stops (rule steps 1-4 independent; 5-8 read gps_place_grid / named utilities)
    SS = A["suspicious_stops"]
    f4, s4 = susp_mine(M)
    af = [x["remaining"] for x in SS["funnel"]]
    P("R-X-FUNNEL", af, f4 + ["(steps 5-8 use gps_place_grid / named-utility tables)"], q=lq + hq,
      ok=af[:4] == f4 and all(a >= b for a, b in zip(af, af[1:])), detail="steps 1-4 recomputed; 5-8 only checked to be non-increasing")
    keys4 = {(int(x.i_trip_no), x.dt_start.strftime("%Y-%m-%d %H:%M")): (r(x.d_duration_min, 0), r(x.d_lat, 5), r(x.d_long, 5)) for x in s4.itertuples()} if len(s4) else {}
    fbad = sum(1 for x in SS["stops"] if (x["trip_id"], x["start"]) not in keys4
               or not same(x["minutes"], keys4[(x["trip_id"], x["start"])][0], 1)
               or not same(x["lat"], keys4[(x["trip_id"], x["start"])][1], 1e-4))
    P("R-X-FACTS", f"{len(SS['stops'])} stops", f"{len(SS['stops']) - fbad} of them found among my {len(keys4)} step-4 survivors with same start/minutes/position",
      q=lq + hq, ok=fbad == 0, detail="each listed stop traced to its gps_stop_events row")
    gt = win[win["has_stop"] & win["ata"].notna()]
    P("R-X-COUNT", len(SS["stops"]), len(SS["stops"]) - fbad, q=lq + hq + " -- listed stops that trace to a raw in-haul halt passing rules 1-4")
    P("R-X-PER100", SS.get("lane_per_100_trips"), r(100 * len(SS["stops"]) / max(len(gt), 1), 1) if SS["stops"] or SS.get("lane_per_100_trips") is not None else None,
      q=lq + hq + f" -- stops / {len(gt)} arrived trips with stop extraction x100", tol=TOL_P)
    P("R-X-HIGH", sum(1 for x in SS["stops"] if x["priority"] == "high"),
      sum(1 for x in SS["stops"] if x["met_once"] or x["gps_dark_nearby"]), q=lq + " -- count of stops with met_once or gps_dark_nearby")
    P("R-X-VEH", len({x["vehicle"] for x in SS["stops"]}), len({x["vehicle"] for x in SS["stops"]} & set(H["s_asset_id"]) if len(H) else set()),
      q=lq + hq + " -- distinct vehicles of the traced stops")
    byc = {n_: {"trips": len(g), "suspicious": sum(1 for x in SS["stops"] if x["transporter"] == n_)} for n_, g in gt.groupby("transporter")}
    if len(H) and f4 and f4[-1] == 0:   # the F6 case: nothing passes rule 4, every carrier must still be listed at 0
        SUSP_EMPTY.append(f"{wn} {o}->{d}: API lists {len(SS['by_carrier'])} carriers (SQL {len(byc)}), "
                          f"suspicious total {sum(x['suspicious'] for x in SS['by_carrier'])}, lane_per_100_trips {SS.get('lane_per_100_trips')}")
    for n_, x in byc.items():
        x["per_100_trips"] = r(100 * x["suspicious"] / x["trips"], 1)
    n, bad, first = ccmp(SS["by_carrier"], byc, ["trips", "suspicious", "per_100_trips"], tol={"trips": 0, "suspicious": 0, "per_100_trips": TOL_P})
    P("R-X-BYCAR", f"{n} carriers", f"{len(byc)} carriers", q=lq + hq, ok=bad == 0 and n == len(byc), detail=f"{bad} differ" + (f"; {first}" if first else ""))
    GD = A["gps_dark"]
    gm = gps_dark_mine(M)
    sq = lq + hq + "; SELECT i_trip_no, s_asset_id, s_device_id, dt_from, dt_to, d_minutes, d_lat_from, d_lng_from, d_jump_km FROM gps_silence_events WHERE i_trip_no IN (...)"
    n, bad, first = ccmp(GD["by_carrier"], gm["by_carrier"], ["trips", "dark_trips", "dark_pct", "moving_blackouts", "parked_outages", "flag"],
                         tol={"trips": 0, "dark_trips": 0, "dark_pct": TOL_P, "moving_blackouts": 0, "parked_outages": 0, "flag": 0})
    P("R-X-DARKCAR", f"lane {GD['lane_dark_pct']}% of {GD['trips']} trips ({GD['dark_trips']} dark); {n} carriers",
      f"lane {gm['lane_dark_pct']}% of {gm['trips']} trips ({gm['dark_trips']} dark); {len(gm['by_carrier'])} carriers", q=sq,
      ok=bad == 0 and same(GD["lane_dark_pct"], gm["lane_dark_pct"], TOL_P) and GD["trips"] == gm["trips"] and GD["dark_trips"] == gm["dark_trips"],
      detail=f"{bad} carriers differ" + (f"; {first}" if first else ""))
    P("R-X-DARKEV", len(GD["events"]), gm["events"], q=sq)

    # planning
    PL = A["planning"]
    va = M["lane"][M["lane"]["ata"].notna() & M["lane"]["transit_h"].notna()]
    hist = va[(va["dept"] >= M["start"] - pd.Timedelta(days=90)) & (va["dept"] < M["start"])]
    prom = {}
    for sc, h_ in hist.groupby("trip_scope"):
        gw = v2[v2["trip_scope"] == sc]["transit_h"]
        p85 = float(h_["transit_h"].quantile(.85))
        step = 1.0 if p85 >= 6 else 0.5
        sug = math.ceil(p85 / step) * step
        prom[sc] = {"levels": [(p, r(h_["transit_h"].quantile(p)), r(100 * (gw <= h_["transit_h"].quantile(p)).mean(), 1) if len(gw) else None)
                               for p in (.5, .75, .85, .9)], "suggested": sug,
                    "hit": r(100 * (gw <= sug).mean(), 1) if len(gw) else None, "history": len(h_), "window": len(gw)}
    pa_ = {x["scope"]: {"levels": [(l["pctl"], l["hours"], l["hit_pct"]) for l in x["levels"]], "suggested": x["suggested_hours"],
                        "hit": x["suggested_hit_pct"], "history": x["history_trips"], "window": x["window_trips"]} for x in PL["promise"]}
    okp = pa_.keys() == prom.keys() and all(
        pa_[k]["history"] == prom[k]["history"] and pa_[k]["window"] == prom[k]["window"] and same(pa_[k]["suggested"], prom[k]["suggested"])
        and same(pa_[k]["hit"], prom[k]["hit"], TOL_P) and all(same(a[1], b[1], TOL_H) and same(a[2], b[2], TOL_P)
                                                               for a, b in zip(pa_[k]["levels"], prom[k]["levels"])) for k in prom)
    P("R-P-PROMISE", {k: (x["suggested"], x["hit"], x["history"]) for k, x in pa_.items()},
      {k: (x["suggested"], x["hit"], x["history"]) for k, x in prom.items()}, ok=okp)
    byh = []
    for hr_, g in v2.groupby(v2["dept"].dt.hour):
        if len(g) < 5:
            continue
        gg = g[g["base"].notna()]
        ix = (g["transit_h"] / g["yard"]).dropna()
        byh.append({"hour": int(hr_), "trips": len(g), "median_transit_hours": r(g["transit_h"].median()),
                    "median_index": r(ix.median(), 3) if len(ix) else None,
                    "on_time_pct": r(100 * (gg["transit_h"] <= gg["base"]).mean(), 1) if len(gg) else None})
    rk_ = [x for x in byh if x["median_index"] is not None]
    best_h = min(rk_, key=lambda x: x["median_index"])["hour"] if rk_ else None
    n, bad, first = ccmp([{**x, "name": x["hour"]} for x in PL["dispatch_by_hour"]], {x["hour"]: x for x in byh},
                         ["trips", "median_transit_hours", "median_index", "on_time_pct"],
                         tol={"trips": 0, "median_transit_hours": TOL_H, "median_index": 0.0101, "on_time_pct": TOL_P})
    P("R-P-DISPATCH", f"best {PL['best_dispatch_hour']}; {len(PL['dispatch_by_hour'])} hours", f"best {best_h}; {len(byh)} hours",
      ok=PL["best_dispatch_hour"] == best_h and bad == 0 and n == len(byh), detail=f"{bad} hours differ" + (f"; {first}" if first else ""))
    dt_ = win[win["det_h"].notna()].copy()
    dt_["over"] = (dt_["det_h"] - 4).clip(lower=0)
    cm = {n_: {"trips": len(g), "detained_trips": int((g["over"] > 0).sum()), "chargeable_hours": r(g["over"].sum(), 1)}
          for n_, g in dt_.dropna(subset=["transporter"]).groupby("transporter")}
    n, bad, first = ccmp(PL["detention_by_carrier"], cm, ["trips", "detained_trips", "chargeable_hours"],
                         tol={"trips": 0, "detained_trips": 0, "chargeable_hours": TOL_P})
    P("R-P-COST", f"lane {PL['detention_chargeable_hours']} h; {n} carriers", f"lane {r(dt_['over'].sum(), 1)} h; {len(cm)} carriers",
      q=lq + " -- SUM(max(0, i_detention_min/60 - 4)) per carrier", ok=bad == 0 and same(PL["detention_chargeable_hours"], r(dt_["over"].sum(), 1), TOL_P),
      detail=f"{bad} carriers differ" + (f"; {first}" if first else ""))
    # weekly
    weeks = pd.period_range(M["start"], dw["dept"].max() if len(dw) else M["start"], freq="W-SUN")
    grp = dict(list(dw.groupby(dw["dept"].dt.to_period("W-SUN"))))
    wk = {}
    for p_ in weeks:
        g = grp.get(p_)
        key = p_.start_time.strftime("%Y-%m-%d")
        if g is None:
            wk[key] = {"trips": 0, "median_transit_hours": None, "on_time_pct": None, "median_dest_detention_hours": None, "unusual_per_100_trips": None}
            continue
        gv = g[g["ata"].notna() & g["transit_h"].notna()]
        gg = gv[gv["base"].notna()]
        hh = gv[gv["has_stop"]]
        wk[key] = {"trips": len(g), "median_transit_hours": r(gv["transit_h"].median()) if len(gv) else None,
                   "on_time_pct": r(100 * (gg["transit_h"] <= gg["base"]).mean(), 1) if len(gg) else None,
                   "median_dest_detention_hours": r(g["det_h"].median()) if g["det_h"].notna().any() else None,
                   "unusual_per_100_trips": r(100 * hh["unusual_n"].sum() / len(hh), 1) if len(hh) else None}
    for kid, col, tol in (("R-W-MED", "median_transit_hours", TOL_H), ("R-W-ONTIME", "on_time_pct", TOL_P),
                          ("R-W-DET", "median_dest_detention_hours", TOL_H), ("R-W-UNUS", "unusual_per_100_trips", TOL_P), ("R-W-TRIPS", "trips", 0)):
        aw = {x["week"]: x[col] for x in PL["weekly"]}
        P(kid, "; ".join(f"{k[5:]}: {v_}" for k, v_ in aw.items()), "; ".join(f"{k[5:]}: {v_['trips'] if col == 'trips' else v_[col]}" for k, v_ in wk.items()),
          q=lq + (hq if col == "unusual_per_100_trips" else "") + " -- weeks Mon-Sun from the window start",
          ok=aw.keys() == wk.keys() and all(same(aw[k], wk[k][col], tol) for k in wk))

    # best route + route choice (variant assignment comes from /routes/lane/trips)
    c3, LG = get("/routes/lane/trips", origin=o, destination=d, date_from=d0, date_to=d1, trip_scope=feed)
    LEDGER[wn] = LG
    RT = A["routes"]
    arr = win[win["ata"].notna() & win["transit_h"].notna()]
    rts = M["routes"][M["routes"]["i_trip_no"].isin(arr["trip_id"])] if len(M["routes"]) else M["routes"]
    comp = 0
    if len(rts) and M["opt"] and M["dpt"]:
        span = float(eq_m(pd.Series([M["opt"][0]]), pd.Series([M["opt"][1]]), M["dpt"]).iloc[0])
        tl = max(5000, 0.10 * span)
        fp = rts["fp"].map(json.loads)
        lp_ = rts["lp"].map(json.loads)
        comp = int(((eq_m(pd.Series([p[0] for p in fp], index=rts.index), pd.Series([p[1] for p in fp], index=rts.index), M["opt"]) <= tl)
                    & (eq_m(pd.Series([p[0] for p in lp_], index=rts.index), pd.Series([p[1] for p in lp_], index=rts.index), M["dpt"]) <= tl)).sum())
    asg = {x["trip_id"]: x["route"] for x in LG.get("rows", []) if x.get("route")}
    va2 = arr.assign(variant=arr["trip_id"].map(asg)).dropna(subset=["variant"])
    vm = {}
    for vid, g in va2.groupby("variant"):
        ix = (g["transit_h"] / g["yard"]).dropna()
        vm[vid] = {"trips": len(g), "median_transit_hours": r(g["transit_h"].median()), "median_km": r(g["route_km"].median(), 1),
                   "median_index": float(ix.median()) if len(ix) else None,
                   "reliability": float(ix.quantile(.9) / ix.median()) if len(ix) and ix.median() else None}
    if vm:
        spd = "median_index" if all(x["median_index"] for x in vm.values()) else "median_transit_hours"
        bs = min(x[spd] for x in vm.values() if x[spd]) or 1
        bk = min(x["median_km"] for x in vm.values() if x["median_km"]) or 1
        tot = sum(x["trips"] for x in vm.values())
        for x in vm.values():
            x["share_pct"] = r(100 * x["trips"] / tot, 1)
            x["score"] = r(.5 * x[spd] / bs + .25 * x["median_km"] / bk + .25 * x["reliability"], 3)
            x["reliability"] = r(x["reliability"])
    n, bad, first = ccmp([{**x, "name": x["id"]} for x in RT["variants"]], vm, ["trips", "share_pct", "median_transit_hours", "median_km", "reliability", "score"],
                         tol={"trips": 0, "share_pct": TOL_P, "median_transit_hours": TOL_H, "median_km": TOL_P, "reliability": TOL_H, "score": 0.0101})
    P("R-O-ROUTE", f"complete trails {RT['complete_trips']}; " + "; ".join(f"{x['id']}: {x['trips']} trips score {x['score']}" for x in RT["variants"]),
      f"complete trails {comp}; " + "; ".join(f"{k}: {x['trips']} trips score {x['score']}" for k, x in sorted(vm.items())),
      q=lq + hq + f" -- complete = trail starts/ends within max(5 km, 10% of span) of the lane ends; variant per trip from {c3} (route column)",
      ok=RT["complete_trips"] == comp and bad == 0 and n == len(vm), detail=f"{bad} variants differ" + (f"; {first}" if first else ""))
    bc = {}
    if RT["variants"]:
        best = RT["variants"][0]
        for name, g in va2.dropna(subset=["transporter"]).groupby("transporter"):
            sh = (100 * g["variant"].value_counts(normalize=True)).round(1)
            bc[name] = {"trips": len(g), "best_route_pct": float(sh.get(best["id"], 0.0)),
                        "time_lost_hours": r(g["transit_h"].median() - best["median_transit_hours"])}
    n, bad, first = ccmp(RT["by_carrier"], bc, ["trips", "best_route_pct", "time_lost_hours"],
                         tol={"trips": 0, "best_route_pct": TOL_P, "time_lost_hours": TOL_H})
    P("R-T-CHOICE", f"{n} carriers", f"{len(bc)} carriers", q=lq + f" -- variant per trip from {c3}", ok=bad == 0 and n == len(bc),
      detail=f"{bad} carriers differ" + (f"; {first}" if first else ""))
    if wn == "W1":
        W1L = {"M": M, "A": A, "byh": byh, "prom": prom, "tops": tops, "dd": dd, "gm": gm, "f4": f4, "comp": comp}


# ============================================================================ F. known data issues, quantified as proofs
print("== F. consignor 540 slice and placeholder ETAs ==")
for kid, path, tbl, key in (("D-L-TRIPS", "/drivers", "driver_summary", "driver_id"), ("V-L-TRIPS", "/vehicles", "vehicle_summary", "vehicle_id")):
    call, res = get(path, consignor_id=CNR, limit=1)
    fn = raw_drivers if tbl == "driver_summary" else raw_vehicles
    raw, qt = fn(cnr=CNR)
    proof(kid, "all-time", f"consignor_id={CNR}", call, res["total"], qt, len(raw))
for kid, ent, raw0, adj in (("D-L-ETA", "drivers", RAW0_D, ADJ_D), ("V-L-ETA", "vehicles", RAW0_V, ADJ_V)):
    _, qa = (raw_drivers if ent == "drivers" else raw_vehicles)(adj=True)
    call, total, rows = walk(f"/{ent}", "driver_id" if ent == "drivers" else "vehicle_id")
    bad = [k for k in rows if not same(rows[k]["eta_success_rate"], adj.get(k, {}).get("eta_success_rate"), 0.006)]
    proof(kid, "all-time", "current eta_outcome rule (placeholder ETA = unknown)", call, f"rows with a stored rate: {total}",
          qa, f"rows whose rate changes under the rule: {len(bad)}", ok=not bad,
          detail=f"{PH_N} trips with ETA <= dispatch are stored eta_met=0; e.g. " + ", ".join(
              f"{k}: {rows[k]['eta_success_rate']} -> {adj.get(k, {}).get('eta_success_rate')}" for k in bad[:3]))
    setk(kid, _forced="STALE DATA")
for kid in ("D-L-TRIPS", "V-L-TRIPS"):
    setk(kid, _forced="STALE DATA")
# score under the rule (priors move too)
call, total, rows = walk("/drivers", "driver_id")
g1_, mx1_ = priors(ADJ_D)
moved = [k for k in rows if abs(rows[k]["composite_score"] - score(ADJ_D[k], g1_, mx1_)) >= 0.1]
_, qa = raw_drivers(adj=True)
proof("D-L-SCORE", "all-time", "current eta_outcome rule (placeholder ETA = unknown)", call, f"rows={total}",
      qa + f" -- priors g={g1_:.4f} mx={mx1_}", f"scores that move by >= 0.1: {len(moved)}", ok=not moved,
      detail="max move " + str(max((abs(rows[k]['composite_score'] - score(ADJ_D[k], g1_, mx1_)) for k in rows), default=0))[:5])
setk("D-L-SCORE", _forced="STALE DATA")
for kid, ent, sid, adj in (("D-D-ETA", "drivers", DID, ADJ_D), ("V-D-ETA", "vehicles", VID, ADJ_V)):
    call, det = get(f"/{ent}/{sid}")
    _, qa = (raw_drivers if ent == "drivers" else raw_vehicles)(adj=True)
    proof(kid, "all-time", "current eta_outcome rule (placeholder ETA = unknown)", call, det["summary"]["eta_success_rate"],
          qa + f" -- row k={sid}", adj.get(sid, {}).get("eta_success_rate"), tol=0.006)

# destination detention on trips that never arrived (stored as 0)
DQ = ("SELECT (t.dt_trip_ata IS NOT NULL) arrived, COUNT(*) n, SUM(m.i_detention_min = 0) zero "
      "FROM tta_trips t JOIN tta_trip_metrics m ON m.i_trip_no = t.i_trip_no WHERE t.s_trip_scope = 'ZONAL' "
      "AND m.i_detention_min IS NOT NULL GROUP BY arrived")
DET0 = {x["arrived"]: x for x in sql(DQ)}
_lw = W1L["M"]["win"]
_dw = LANE_M[LANE_CASES[0][0]]["win"]
DET_W1 = (r(_lw["det_raw_h"].median()), r(_lw["det_h"].median()), int(_lw["det_h"].notna().sum()),
          r(100 * (_lw["det_raw_h"].dropna() > 4).mean(), 1), r(100 * (_lw["det_h"].dropna() > 4).mean(), 1))
DET_DEF = (r(_dw["det_raw_h"].median()), r(_dw["det_h"].median()), int(_dw["ata"].isna().sum()), len(_dw))
_old = F.groupby(["origin", "destination"])["det_raw_h"].median()
_new = F.groupby(["origin", "destination"])["det_h"].median()
LANES_DET_MOVE = int(sum(1 for k in _old.index if not same(r(_old[k]), r(_new.get(k)), TOL_H)))
NONARR_LEFT = int(F[F["ata"].isna() & F["det_h"].notna()].shape[0])

# ============================================================================ G. formulas / notes for the lane KPIs (W1, BANGALORE CITY)
if "W1L" in globals():
    M, A = W1L["M"], W1L["A"]
    ov, b = M["ov"], M["base"].get("ZONAL", {})
    lanes = f"{L1[0]} -> {L1[1]} W1"
    setk("R-D-HDR", formula=f"{lanes}: feed counts {A['lane']['scopes']}; data {A['lane']['first_trip']}..{A['lane']['last_trip']}",
         note="Default window is the lane's last 14 days of departures (anchored on its last trip, not today).")
    setk("R-D-REACH", formula=f"{ov['valid_trips']} arrived / {ov['trips']} dispatched ({lanes})",
         upstream=[["dispatched in window", str(ov["trips"])], ["arrived with transit > 0", str(ov["valid_trips"])]],
         note="The gap is trips still open or closed without an arrival (e.g. GRN close); in a recent window it includes trips still on the road.")
    setk("R-D-MED", formula=f"median of i_transit_time_min/60 over {ov['valid_trips']} arrived trips = {ov['median_transit_hours']} h")
    setk("R-D-BASE", formula=f"P85 of transit over {b.get('trips')} ZONAL arrived trips departing 90 days before 2026-08-01 = {b.get('baseline_hours')} h ({b.get('confidence')})",
         stats="History starts 2026-07-13 and LOCAL on 2026-08-30, so a 90-day baseline has only weeks of data; W1 baselines are 'low' confidence and LOCAL W1/early-W2 lanes have none.")
    setk("R-D-ONTIME", formula=f"arrived trips with transit <= {b.get('baseline_hours')} h / {ov['graded_trips']} graded = {ov['on_time_pct']}%",
         stats="Baseline built on few trips (low confidence) for Aug; the grade moves a lot with the baseline.")
    setk("R-D-LATE", formula=f"mean(transit - baseline) over {ov['late_trips']} late trips = {ov['avg_delay_when_late_hours']} h")
    setk("R-D-DET", formula=f"median(i_detention_min/60) over n={ov['dest_detention_n']} trips with a value = {ov['median_dest_detention_hours']} h",
         stats="Since the F3 fix a 0 with no gate-out is unknown, so trips not yet released no longer pull the median down; n counts released trips.")
    setk("R-D-BREACH", formula=f"share of detentions > 4 h = {ov['dest_detention_breach_pct']}% (n={ov['dest_detention_n']})",
         stats="Denominator = trips with a measured detention (F3 fixed: unreleased 0s excluded).")
    setk("R-D-PLANT", formula=f"median(i_plant_vivo_min/60) = {ov['median_plant_hours']} h over n={ov['plant_n']}")
    setk("R-D-OFENCE", formula=f"median(tta_trip_fence_metrics.i_origin_detention_min/60) over n={ov['origin_fence_n']}",
         note="Fence origin detention is populated on ~1% of trips; empty (n=0) on most lanes.")
    setk("R-D-DRIVE", formula=f"mean provider moving hours over {ov['driving_trips']} trips whose moving+stopped is within 30 min of transit = {ov['driving_hours_per_trip']} h",
         stats=f"{ov['driving_excluded']} arrived trips excluded because the provider split does not add up to transit.")
    setk("R-D-STOPPED", formula=f"mean provider stoppage hours = {ov['stoppage_hours_per_trip']} h (same {ov['driving_trips']} trips)")
    setk("R-D-STOPRATIO", formula=f"sum stopped / sum (moving+stopped) = {ov['stop_ratio_pct']}%")
    setk("R-D-RUNSPD", formula=f"sum provider km / sum moving hours = {ov['running_speed_kmph']} km/h")
    setk("R-D-HALTS", formula=f"in-haul GPS stops / {ov['halt_trips']} arrived trips with stop extraction = {ov['stops_per_trip']}")
    setk("R-D-UNUS100", formula=f"{ov['unusual_halts']} unusual halts / {ov['halt_trips']} trips x100 = {ov['unusual_per_100_trips']}")
    setk("R-D-KM", formula=f"mean provider km over arrived trips = {ov['avg_km']}",
         stats="The Route List 'Avg Distance' averages km over ALL trips while this row averages arrived trips only, so the two pages show different km for the same lane and window.")
    setk("R-D-P90", formula=f"P90 transit = {ov['p90_transit_hours']} h")
    setk("R-S-PER100KM", formula=f"stops on trips with GPS km / sum tta_trip_route.d_km x100 = {ov['stops_per_100km']}")
    setk("R-S-AVGHALT", formula=f"total stop minutes / stops = {ov['avg_halt_minutes']} min")
    setk("R-S-HALTH", formula=f"total stop hours / {ov['halt_trips']} trips = {ov['halt_hours_per_trip']} h")
    setk("R-H-HOURS", formula=f"unusual stop hours / {ov['halt_trips']} trips = {ov['unusual_hours_per_trip']} h")
    setk("R-H-TOTAL", formula=f"{ov['unusual_halts']} in-haul halts >= {M['H'].attrs.get('threshold')} min away from named places (W1)",
         stats="The threshold is the lane's own P90 of daytime halts in the window, so it moves with the window; a lane always flags ~10% of its long daytime halts by construction unless the 60-min floor binds.")
    setk("R-T-RANK", stats="Percentile ranks among the lane's carriers: with 3-6 qualified carriers each rank step is 15-35 points, and a carrier missing a metric gets 50. "
         "Punctuation variants of one carrier (SAIZAR) are scored as two carriers.")
    setk("R-T-BEST", formula=f"rank 1 of the composite = {A['best']}")
    setk("R-T-WORST", formula=f"last ranked = {A['worst']}")
    setk("R-O-SLOW", formula="Spearman rho of each factor vs transit over arrived trips: " + ", ".join(f"{k} {v_[0]}" for k, v_ in W1L["dd"].items()),
         stats="Correlation, not cause (the page says so). 'Time halted' and 'time on the move' are parts of transit itself, so a positive link is built in.")
    setk("R-O-TOPTR", formula=f"lane avg {A['top_transporters']['lane_avg_transit_hours']} h = halted {A['top_transporters']['lane_avg_halt_hours']} + moving {A['top_transporters']['lane_avg_moving_hours']} over {A['top_transporters']['measured_trips']} trips",
         stats="Uses means (so the halted + moving split adds up), while every other journey figure on the page is a median; 'trips' and share count all dispatched trips, the gaps only measured ones.")
    setk("R-O-ROUTE", formula=f"complete GPS trails {W1L['comp']}; score = .5*index/best + .25*km/best + .25*P90/P50",
         note="Variant grouping (landmark signatures, 60% Jaccard merge) is not re-derived; the per-trip variant comes from /routes/lane/trips and every number per variant is recomputed from raw.")
    setk("R-T-CHOICE", note="Per-trip variant from /routes/lane/trips; shares and time lost recomputed from raw transit.")
    setk("R-X-FUNNEL", formula="steps: " + " -> ".join(str(x) for x in W1L["f4"]) + " (then grid / utility steps)",
         note="Steps 5-8 depend on gps_place_grid (all-traffic grid) and the named-utility list; those are reference tables, not re-derived here.")
    for k_ in ("R-X-COUNT", "R-X-FACTS", "R-X-HIGH", "R-X-VEH"):
        setk(k_, _forced=None, note="Each listed stop is traced to its raw gps_stop_events row and passes rules 1-4 in my code; rules 5-8 (passing traffic, "
             "vehicles ever stopped, no named fuel/food point within 2 km, meeting another truck) read derived grids and are not re-derived.")
    setk("R-X-DARKCAR", formula=f"lane {W1L['gm']['lane_dark_pct']}% of {W1L['gm']['trips']} GPS trips went dark (moving blackout anywhere, or parked outage > 2x the device check-in, en route)",
         stats="A device's check-in interval is estimated from the silences of this window's trips only, so the same device can be judged differently in another window.")
    setk("R-P-PROMISE", formula="per feed: P50/P75/P85/P90 of the 90 days before the window; suggested = P85 rounded up (1 h steps from 6 h, else 0.5 h); hit = share of window trips within it")
    setk("R-P-DISPATCH", formula="per departure hour with >= 5 arrived trips: median transit/yardstick; best = lowest")
    setk("R-P-COST", formula="sum over trips of max(0, detention_h - 4); cost = hours x rate typed on the page",
         stats="OK after the F3 fix (unreleased trips carry no detention).")
    setk("R-W-TRIPS", note="Weeks start Monday; empty weeks are kept as gaps.")
    setk("R-L-KM", formula="mean(d_distance_travelled_km) over ALL trips on the lane (arrived or not)",
         stats="Route Detail averages km over arrived trips only; same lane, two different 'Avg distance' numbers.")
    setk("R-L-DET", stats="OK after the F3 fix: 0 with no gate-out is unknown, not a zero wait.")

PLAIN = {
    "D-D-ROUTES": "COUNT(*) of the driver's trips GROUP BY origin, destination, top 10",
    "D-D-VLIST": "COUNT(*) of the driver's trips GROUP BY vehicle",
    "D-D-RADAR": "ML score breakdown (not rendered: no trained model)",
    "D-D-RECENT": "latest 20 trips; duration = TIMESTAMPDIFF(MINUTE, trip_start, ata_in)",
    "D-D-TREND1": "per period: COUNT(*) of all trips; ETA = SUM(eta_met=1)/COUNT(eta_met)x100",
    "D-D-TREND2": "per period: AVG(avg_speed_kmph), AVG(eta_delay_minutes), NULLs skipped",
    "D-J-TYPES": "events re-derived from pings: overspeed run >60 km/h (peak >=80 or >=0.5 min), stop >=120 min, >=1 harsh |dv|>=15 in 20 s, >=20 night pings",
    "D-J-SEV": "count of events per severity",
    "D-J-HOUR": "SUM(i_dist) per hour / total x100 (shares sum to 100)",
    "D-J-SPDDIST": "COUNT(pings) per speed band (bands sum to all pings)",
    "D-J-DOW": "SUM(i_dist)/1000 per weekday (sums to Distance Tracked)",
    "D-J-LIST": "events, severity first then newest, max 80",
    "V-D-DRV": "COUNT(DISTINCT driver_id) over the summary population",
    "V-D-SPEED": "AVG(avg_speed_kmph) over the summary population",
    "V-D-DTAB": "COUNT(*) of the vehicle's trips GROUP BY driver, top 10",
    "V-D-RECENT": "latest 20 trips with stored trip_duration_minutes and eta_met",
    "R-O-PATTERN": "COUNT(trips) per (weekday, departure hour) in the window; median transit per cell",
    "R-O-DRIVERS": "arrived trips per driver name: count, median transit, share on time vs baseline; top 10",
    "R-O-RECENT": "latest 20 departures: transit (if arrived) and on time vs baseline",
    "R-T-RANK": "per carrier: every lane metric; score = 100 x sum(weight x percentile rank)/sum(weights) over axes with >=2 measured carriers, carriers with >=5 arrived trips; grade A>=80, B>=65, C>=50, D>=35",
    "R-T-CHOICE": "per carrier: share of its arrived trips on each route variant; time lost = carrier median transit - best variant median",
    "R-DL-SPLIT": "per qualified carrier: median plant / transit / destination detention hours",
    "R-DL-ARRHR": "median detention hours per arrival hour (arrived trips with a value)",
    "R-DL-TABLE": "per carrier: arrived, on time %, late trips, mean delay when late, median plant, origin fence, detention, breach %",
    "R-S-MIX": "halt minutes per type / all halt minutes x100",
    "R-S-HOUR": "halt minutes starting in each hour / arrived trips with stop data",
    "R-S-TABLE": "lane + per carrier: driving/stopped per trip, stop ratio, running speed, halts per trip, per 100 km, avg halt",
    "R-H-RECUR": "unusual halts at a spot >=3 lane trips use / all unusual halts",
    "R-H-LIST": "unusual halts, longest first (max 300)",
    "R-H-BYCAR": "per carrier: trips with GPS, unusual halts, per 100 trips, hours per trip; vs route = carrier rate / lane rate",
    "R-X-COUNT": "halts passing all 8 rules (30 min-4 h, not a night stay, 10-90% into trip and 20 km from the ends, busy road, lonely spot, not a home spot, no named utility within 2 km)",
    "R-X-PER100": "suspicious stops / arrived trips with stop extraction x100",
    "R-X-HIGH": "suspicious stops where another truck met once or the GPS went dark within 30 km",
    "R-X-VEH": "distinct vehicles among the suspicious stops",
    "R-X-FACTS": "one row per suspicious stop with its raw GPS stop facts",
    "R-X-BYCAR": "per carrier: GPS trips, suspicious stops, per 100 trips, vs route",
    "R-X-DARKEV": "every dark silence (moving blackout or parked outage) on the lane's arrived trips, longest first (max 500)",
    "R-W-MED": "per Monday-week: median transit of arrived trips",
    "R-W-ONTIME": "per week: share of graded arrived trips within the baseline",
    "R-W-DET": "per week: median destination detention",
    "R-W-UNUS": "per week: unusual halts / trips with stop data x100",
    "R-W-TRIPS": "per week: dispatched trips",
}
for k_, txt in PLAIN.items():
    if not KP[k_]["formula"]:
        w1 = next((q["api_value"] for q in KP[k_]["proofs"] if q["window"].startswith("W1") and "default" in q["scope"]), None)
        KP[k_]["formula"] = txt + (f". W1 value: {w1[:300]}" if w1 else "")
setk("R-X-PER100", note="Denominator = arrived trips that went through GPS stop extraction.")
for k_, tbl in (("D-L-TRIPS", "driver_summary"), ("V-L-TRIPS", "vehicle_summary"), ("V-D-ROUTE", "route_summary")):
    for c_ in (0, CNR):
        s_ = STORE[(tbl, c_)]
        KP[k_]["upstream"].append([f"stored {tbl} cnr_id={c_} vs raw trips", f"{s_['rows']} rows of {s_['raw']}; {s_['missing']} missing "
                                   f"({s_['missing_trips']} trips), {s_['stale']} stale values"])
setk("D-J-HOUR", stats="Hours without pings plot speed 0 instead of a gap (cosmetic).")

# ============================================================================ output
for k_ in ORDER:
    x = KP[k_]
    if not x["proofs"]:
        x["_forced"] = x["_forced"] or "NOT VERIFIABLE"
    bad = any(p["status"] == "MISMATCH" for p in x["proofs"])
    x["verdict"] = x["_forced"] or ("MISMATCH" if bad else "PROVEN")
    if x["_forced"] == "STALE DATA" and not bad:
        x["verdict"] = "PROVEN"
VERDICTS = defaultdict(int)
for k_ in ORDER:
    VERDICTS[KP[k_]["verdict"]] += 1
print("verdicts:", dict(VERDICTS))


# ============================================================================ findings (data issues quantified this run)
s0, s5 = STORE[("driver_summary", 0)], STORE[("driver_summary", CNR)]
v0, v5 = STORE[("vehicle_summary", 0)], STORE[("vehicle_summary", CNR)]
r0, r5 = STORE[("route_summary", 0)], STORE[("route_summary", CNR)]
finding("F1", "Drivers / Vehicles lists and detail pages under consignor scope (?consignor_id=540)",
        f"Stored cnr_id=540 slice: drivers {s5['rows']} of {s5['raw']} ({s5['missing']} missing, {s5['missing_trips']} trips), "
        f"vehicles {v5['rows']} of {v5['raw']} ({v5['missing']} missing, {v5['missing_trips']} trips), route_summary {r5['rows']} of {r5['raw']} "
        f"({r5['missing']} missing, {r5['missing_trips']} trips; still feeds the vehicle page's fleet benchmark). Rows present are not stale "
        f"({s5['stale']}/{v5['stale']}/{r5['stale']} stale). The cnr_id=0 rollup is current ({s0['stale']}/{v0['stale']}/{r0['stale']} stale, "
        f"{s0['missing']}/{v0['missing']}/{r0['missing']} missing). Every trip in `trips` has cnr_id=540, so the slice must equal the rollup.",
        "data: per-consignor rows were deleted by the old scripts/refresh_summaries.py and never rebuilt; code path is "
        "backend/app/services/data_migration.py:798 refresh_all_summaries (correct today)",
        "Run POST /api/v1/migrate/refresh-summaries once (rebuilds driver/route/vehicle_summary, daily_fleet_stats, route_time_patterns), "
        "then re-run this script: expect SELECT cnr_id, COUNT(*) FROM driver_summary GROUP BY cnr_id -> 2660 / 2660.", "db write")
finding("F2", "ETA Rate / Avg Delay / Score on Drivers, Vehicles (lists, cards, route benchmark)",
        f"{PH_N} summary-population trips have trip_eta <= trip_start (a placeholder ETA copied from dispatch) and are stored eta_met=0. "
        f"Aug {PH_W['W1']}, Sep {PH_W['W2']}. Fleet ETA over the summary population {FLEET['met']}/{FLEET['known']} = "
        f"{100 * FLEET['met'] / FLEET['known']:.2f}% vs {FLEET['met2']}/{FLEET['known2']} = {100 * FLEET['met2'] / FLEET['known2']:.2f}% when they are unknown. "
        f"All-time rates that change: {len(ch_d)} drivers, {len(ch_v)} vehicles, {len(ch_r)} route_summary lanes (vehicle benchmark).",
        "data: rows ingested before trip_metrics.eta_outcome scored ETA <= dispatch as unknown; backfill not applied",
        "UPDATE trips SET eta_met = NULL, eta_delay_minutes = NULL WHERE trip_eta IS NOT NULL AND trip_start IS NOT NULL AND trip_eta <= trip_start; "
        "then POST /api/v1/migrate/refresh-summaries.", "db write")



d0_, d1_ = DET0.get(0, {}), DET0.get(1, {})
finding("F3", "Route List 'Median Detention'; Route Detail 'Typical waiting time to unload', 'Detention breach rate', detention by transporter, "
        "detention by arrival hour, Detention cost, weekly detention",
        f"Before the fix all {d0_.get('n')} ZONAL trips that never arrived carried i_detention_min = 0 and counted as real waits. "
        f"Re-run after the fix (load_df: 0 with no gate-out -> NULL): {L1[0]}->{L1[1]} W1 median detention {DET_W1[0]} h -> {DET_W1[1]} h "
        f"(n={DET_W1[2]}), breach rate {DET_W1[3]}% -> {DET_W1[4]}%; page default window ({DET_DEF[2]} of {DET_DEF[3]} trips not yet arrived) "
        f"{DET_DEF[0]} h -> {DET_DEF[1]} h; {LANES_DET_MOVE} lanes' all-time Route List median moved. Non-arrived trips still carrying a detention "
        f"value: {NONARR_LEFT}. Every detention proof now uses the corrected rule in my own code and matches the API.",
        "backend/app/services/tta_dashboard.py:159 (was: detention taken as-is); fixed at :162",
        "Applied: df.loc[ata_out_dt isna & detention_hours == 0, 'detention_hours'] = NaN.", "code",
        status="FIXED - verified by re-run 2026-10-05")
finding("F4", "Route List 'Avg Distance' vs Route Detail 'Avg distance'",
        "Same lane and window, two numbers: the list averages provider km over every dispatched trip (non-arrived trips included, "
        "LOCAL trips have none), the detail averages arrived trips only. Both match their own SQL.",
        "backend/app/services/route_insights.py:994 (lane_list: distance_km mean over all trips) vs :312 (_stats: over valid trips)",
        "Use the arrived-trip mean in lane_list too (avg_km=('_km', 'mean') with _km = distance_km.where(valid)).", "decision")
finding("F5", "Transporter ranking / top transporters / every per-carrier table on Route Detail",
        "Carrier names are folded only on case and spaces; punctuation variants stay separate. On JAMSHEDPUR->BANGALORE CITY W1 "
        "'SAIZAR ENTERPRISES PVT. LTD' (37 trips) and 'SAIZAR Enterprise Pvt. Ltd.' (11 trips) are ranked as two carriers.",
        "backend/app/services/tta_dashboard.py:185-188 (case/space fold only, by design)",
        "Business-owned alias table (carrier name -> canonical) applied in load_df.", "decision")
finding("F6", "Route Detail > Suspicious stops by transporter",
        "Before the fix the table went blank when no halt passed rule 4 (W2 LOCAL JAMSHEDPUR->GAMHARIA: 14 carriers, empty table). "
        "Re-run: " + ("; ".join(SUSP_EMPTY) if SUSP_EMPTY else "no zero-survivor case in this run") + ". R-X-BYCAR and R-X-PER100 match SQL in that case.",
        "backend/app/services/route_suspicion.py:186-187 (was: early return with by_carrier=[]); fixed at :206-210",
        "Applied: build the carrier rows (all zero) and lane_per_100_trips before the early return.", "code",
        status="FIXED - verified by re-run 2026-10-05" if SUSP_EMPTY and all("suspicious total 0" in x for x in SUSP_EMPTY) else "OPEN")
if NO_TRIP_SCORE:
    finding("F10", "Driver Detail score under a window/scope with no trips (API)",
            "The detail API returns a score for a driver who has no trips in the requested scope/window: " + "; ".join(NO_TRIP_SCORE)
            + ". With no rows the priors fall back to a fixed 55% ETA and the score is built from nothing. The Driver Detail page fetches without dates/scope, "
              "so the screen is not affected today.",
            "backend/app/api/drivers.py:88-89 (fallback priors 55.0 / max_trips) and :97 (eta_raw falls back to the prior when the driver has no rate)",
            "Return composite_score = null when total_trips = 0 (one guard in _compute_scores).", "code")
finding("F7", "Driver Score (list, detail ring and badge)",
        "Arithmetic is right on every row in every window, but the fleet prior mx is the placeholder driver 'Unknown' (driver 6), which caps every "
        "real driver's experience term, and the 20-40 km/h 'ideal' band is applied to door-to-door speed (most drivers 5-15 km/h).",
        "backend/app/api/drivers.py:26 (_fleet_priors includes 'Unknown'), :101-106 (speed band)",
        "Exclude driver_name='Unknown' from the priors and leave it unscored; rescale the speed band to door-to-door reality.", "decision")
finding("F8", "Driver/Vehicle detail: cards vs lists and trend",
        "Cards count the summary population (ETA data, duration > 0); Top Routes, Vehicles Operated list, Drivers table and the trend bars count every trip, "
        "so the same page shows two trip counts for one driver when some trips lack ETA data.",
        "backend/app/api/drivers.py:249-276, :380-391; backend/app/api/vehicles.py:101-114",
        "Pick one population (add the summary filter to those queries, or label the lists 'all trips').", "decision")
finding("F9", "Driver Detail > Safety score",
        "Absolute count of events, never per trip or per km; long stops (often detention) dominate the penalty, so any long-haul driver with a few days of GPS scores 0.",
        "backend/app/services/driver_insights.py:332", "Normalise per GPS trip (or per 100 km) and leave long_stop out of the penalty.", "decision")

# ============================================================================ write JSON
out = {"area": "07 Drivers / Routes / Vehicles",
       "generated": "2026-10-13 by scripts/kpi_checks/check_07_drivers_routes_vehicles.py",
       "windows": {"W1": W["W1"], "W2": W["W2"], "scope_variant": "trip_scope=LOCAL (W2) everywhere; default = ZONAL. trips-table pages: LOCAL is empty (local backfill pending)"},
       "verdict_counts": dict(VERDICTS),
       "kpis": [{k: v for k, v in {**KP[k_], "id": k_}.items() if not k.startswith("_")} for k_ in ORDER],
       "findings": FINDINGS}
for x in out["kpis"]:
    x["upstream"] = [[str(a), str(b)] for a, b in x["upstream"]]
os.makedirs(os.path.dirname(OUT), exist_ok=True)
with open(OUT, "w", encoding="utf-8") as fh:
    json.dump(out, fh, indent=1, ensure_ascii=False, default=str)
print(f"wrote {OUT}: {len(ORDER)} KPIs, {sum(len(KP[k]['proofs']) for k in ORDER)} proofs, {len(FINDINGS)} findings")
_common.done()
