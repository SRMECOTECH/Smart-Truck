"""KPI proof 07: Drivers / Routes / Vehicles (list + detail pages).

These pages read driver_summary / vehicle_summary / route_summary (all-time, no
page date filter). Every summary row is recomputed here from raw `trips` with
the builder's rules (data_migration.refresh_all_summaries BASE_WHERE) for the
rollup (cnr_id=0) and consignor 540, then the live API is compared field by
field for sample entities. The only date-filterable widget (driver trend) is
checked for Aug and Sep 2026. Read-only.
"""
import math
import os
import random
import sys
from collections import defaultdict
from datetime import timedelta

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _common import api, sql, one, check, done  # noqa: E402

CNR = 540
BASE = ("t.eta_data_status = 'available' AND t.trip_duration_minutes IS NOT NULL "
        "AND t.trip_duration_minutes > 0")
# Trips whose ETA is a placeholder copy of the dispatch stamp. Current
# trip_metrics.eta_outcome scores them unknown; the stored rows still say 0.
PH = "(t.trip_eta IS NOT NULL AND t.trip_start IS NOT NULL AND t.trip_eta <= t.trip_start)"
WINDOWS = {"Aug": ("2026-08-01", "2026-08-31"), "Sep": ("2026-09-01", "2026-09-30")}


def f(v):
    return None if v is None else float(v)


def same(a, b, tol=0.006):
    if a is None or b is None:
        return a is None and b is None
    try:
        return abs(float(a) - float(b)) <= tol
    except (TypeError, ValueError):
        return a == b


def r2(x):
    return None if x is None else round(x + 1e-9, 2)


# ---------------------------------------------------------------- raw builders
def eta_cols(adj):
    m = f"(CASE WHEN {PH} THEN NULL ELSE t.eta_met END)" if adj else "t.eta_met"
    d = f"(CASE WHEN {PH} THEN NULL ELSE t.eta_delay_minutes END)" if adj else "t.eta_delay_minutes"
    return m, d


def raw_drivers(cnr=None, adj=False):
    m, d = eta_cols(adj)
    w = BASE + (f" AND t.cnr_id = {int(cnr)}" if cnr else "")
    rows = sql(f"""
        SELECT t.driver_id AS k, COUNT(*) AS total_trips,
               COALESCE(SUM(CASE WHEN {m} = 1 THEN 1 END), 0) AS eta_met_count,
               COUNT({m}) AS eta_known_count,
               ROUND(SUM(CASE WHEN {m} = 1 THEN 1 ELSE 0 END) * 100 / NULLIF(COUNT({m}), 0), 2) AS eta_success_rate,
               ROUND(AVG(t.trip_duration_minutes), 2) AS avg_duration_min,
               ROUND(MAX(t.trip_duration_minutes), 2) AS max_duration_min,
               ROUND(MIN(t.trip_duration_minutes), 2) AS min_duration_min,
               ROUND(AVG(t.avg_speed_kmph), 2) AS avg_speed_kmph,
               COUNT(DISTINCT t.vehicle_id) AS vehicles_used,
               ROUND(SUM(t.trip_km), 2) AS total_distance_km,
               ROUND(AVG(t.trip_km), 2) AS avg_distance_km,
               ROUND(AVG({d}), 2) AS avg_eta_delay_min
        FROM trips t JOIN drivers dr ON dr.id = t.driver_id
        WHERE {w} GROUP BY t.driver_id""")
    return {r["k"]: r for r in rows}


def raw_vehicles(cnr=None, adj=False):
    m, _ = eta_cols(adj)
    w = BASE + (f" AND t.cnr_id = {int(cnr)}" if cnr else "")
    rows = sql(f"""
        SELECT t.vehicle_id AS k, COUNT(*) AS total_trips, COUNT(DISTINCT t.driver_id) AS drivers_used,
               ROUND(AVG(t.avg_speed_kmph), 2) AS avg_speed_kmph,
               ROUND(SUM(t.trip_km), 2) AS total_distance_km, ROUND(AVG(t.trip_km), 2) AS avg_distance_km,
               ROUND(SUM(CASE WHEN {m} = 1 THEN 1 ELSE 0 END) * 100 / NULLIF(COUNT({m}), 0), 2) AS eta_success_rate
        FROM trips t JOIN vehicles v ON v.id = t.vehicle_id
        WHERE {w} GROUP BY t.vehicle_id""")
    return {r["k"]: r for r in rows}


def raw_routes(cnr=None, adj=False):
    m, _ = eta_cols(adj)
    w = BASE + (f" AND t.cnr_id = {int(cnr)}" if cnr else "")
    rows = sql(f"""
        SELECT CONCAT(lo.name, '||', ld.name) AS k, COUNT(*) AS trip_count,
               ROUND(AVG(t.trip_duration_minutes), 2) AS avg_duration_min,
               ROUND(AVG(t.avg_speed_kmph), 2) AS avg_speed_kmph,
               ROUND(SUM(CASE WHEN {m} = 1 THEN 1 ELSE 0 END) * 100 / NULLIF(COUNT({m}), 0), 2) AS eta_success_rate,
               ROUND(AVG(t.trip_km), 2) AS avg_distance_km
        FROM trips t JOIN locations lo ON lo.id = t.origin_id JOIN locations ld ON ld.id = t.destination_id
        WHERE {w} GROUP BY lo.name, ld.name""")
    return {r["k"]: r for r in rows}


DRV_COLS = ["total_trips", "eta_met_count", "eta_known_count", "eta_success_rate", "avg_duration_min",
            "max_duration_min", "min_duration_min", "avg_speed_kmph", "vehicles_used",
            "total_distance_km", "avg_distance_km", "avg_eta_delay_min"]
VEH_COLS = ["total_trips", "drivers_used", "avg_speed_kmph", "total_distance_km", "avg_distance_km",
            "eta_success_rate"]
RTE_COLS = ["trip_count", "avg_duration_min", "avg_speed_kmph", "eta_success_rate", "avg_distance_km"]


def table(name, key_sql, cnr):
    rows = sql(f"SELECT {key_sql} AS k, s.* FROM {name} s WHERE s.cnr_id = %s", (cnr,))
    return {r["k"]: r for r in rows}


def diff(label, raw, tbl, cols):
    missing = raw.keys() - tbl.keys()
    extra = tbl.keys() - raw.keys()
    differ = [k for k in raw.keys() & tbl.keys() if any(not same(raw[k][c], tbl[k][c]) for c in cols)]
    check(f"{label}: rows", len(tbl), len(raw))
    check(f"{label}: rows missing vs raw", len(missing), 0)
    check(f"{label}: extra rows not in raw", len(extra), 0)
    check(f"{label}: rows with a stale value", len(differ), 0)
    if missing:
        n = sum(raw[k][cols[0]] for k in missing)
        print(f"    info: {len(missing)} missing rows carry {n} trips; e.g. {sorted(missing, key=str)[:5]}")
    if differ:
        print(f"    info: stale e.g. {differ[:5]}")
    return missing, differ


def changed(a, b, col):
    return [k for k in a if k in b and not same(a[k][col], b[k][col])]


# ---------------------------------------------------------------- driver score
def score(row, g, mx):
    """Independent rewrite of the composite: smoothed ETA 35 / experience 25 /
    speed band 20 / raw ETA 20, priors g (fleet mean ETA) and mx (max trips)."""
    n = int(row["total_trips"] or 0)
    raw = float(row["eta_success_rate"]) if row["eta_success_rate"] is not None else g
    sp = float(row["avg_speed_kmph"] or 0)
    eta_s = (n * raw + 15 * g) / (n + 15)
    exp_s = min(100.0, math.log1p(n) / math.log1p(mx) * 100) if mx > 0 else 0
    if 20 <= sp <= 40:
        sp_s = 100.0
    elif sp < 20:
        sp_s = max(0.0, sp / 20 * 100)
    else:
        sp_s = max(0.0, 100 - (sp - 40) * 2.5)
    return round(0.35 * eta_s + 0.25 * exp_s + 0.20 * sp_s + 0.20 * min(raw, 100), 1)


def priors(raw):
    rates = [float(r["eta_success_rate"]) for r in raw.values() if r["eta_success_rate"] is not None]
    return sum(rates) / len(rates), max(int(r["total_trips"]) for r in raw.values())


# ---------------------------------------------------------------- alerts (independent)
def my_alerts(pings_by_trip):
    """Re-derivation of the GPS safety events (thresholds from driver_insights)."""
    by_type, by_sev = defaultdict(int), defaultdict(int)

    def add(tp, sev):
        by_type[tp] += 1
        by_sev[sev] += 1
    for ps in pings_by_trip.values():
        # overspeed runs (>60), kept when peak>=80 or run lasts >=0.5 min
        i = 0
        while i < len(ps):
            if ps[i]["i_speed"] > 60:
                j = i
                while j + 1 < len(ps) and ps[j + 1]["i_speed"] > 60:
                    j += 1
                peak = max(p["i_speed"] for p in ps[i:j + 1])
                mins = (ps[j]["dt_message"] - ps[i]["dt_message"]).total_seconds() / 60
                if peak >= 80 or mins >= 0.5:
                    add("overspeed", "critical" if peak >= 80 else "warning")
                i = j + 1
            else:
                i += 1
        # stationary runs: from first stopped ping to the ping before motion resumes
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
        harsh = sum(1 for a, b in zip(ps, ps[1:])
                    if a["is_moving"] and b["is_moving"]
                    and 0 < (b["dt_message"] - a["dt_message"]).total_seconds() <= 20
                    and abs(b["i_speed"] - a["i_speed"]) >= 15)
        if harsh:
            add("harsh_driving", "warning" if harsh >= 20 else "info")
        night = sum(1 for p in ps if p["is_moving"] and p["dt_message"].hour in {22, 23, 0, 1, 2, 3, 4})
        if night >= 20:
            add("night_driving", "info")
    return dict(by_type), dict(by_sev)


def driver_trip_nos(did):
    return [int(r["dispatch_entry_no"]) for r in sql(
        "SELECT dispatch_entry_no FROM trips WHERE driver_id = %s AND dispatch_entry_no REGEXP '^[0-9]+$'",
        (did,))]


# ============================================================================
print("== A. Summary tables vs raw `trips` (current builder rules) ==")
RAW = {"drv0": raw_drivers(), "drv540": raw_drivers(CNR), "veh0": raw_vehicles(), "veh540": raw_vehicles(CNR),
       "rte0": raw_routes(), "rte540": raw_routes(CNR)}
for cnr, sfx in ((0, "0"), (CNR, "540")):
    diff(f"driver_summary cnr={cnr}", RAW["drv" + sfx], table("driver_summary", "s.driver_id", cnr), DRV_COLS)
    diff(f"vehicle_summary cnr={cnr}", RAW["veh" + sfx], table("vehicle_summary", "s.vehicle_id", cnr), VEH_COLS)
    diff(f"route_summary cnr={cnr}", RAW["rte" + sfx],
         table("route_summary", "CONCAT(s.origin, '||', s.destination)", cnr), RTE_COLS)

# route_time_patterns (no cnr dimension): builder has HAVING COUNT(*)>=2 and no duration>0 filter
rtp_raw = {(r["o"], r["d"], r["h"], r["w"]): r for r in sql(f"""
    SELECT lo.name o, ld.name d, HOUR(t.trip_start) h, DAYOFWEEK(t.trip_start) w, COUNT(*) n,
           ROUND(AVG(t.trip_duration_minutes), 2) dur
    FROM trips t JOIN locations lo ON lo.id = t.origin_id JOIN locations ld ON ld.id = t.destination_id
    WHERE t.trip_start IS NOT NULL AND t.trip_duration_minutes IS NOT NULL AND t.eta_data_status = 'available'
    GROUP BY lo.name, ld.name, HOUR(t.trip_start), DAYOFWEEK(t.trip_start) HAVING COUNT(*) >= 2""")}
rtp_tbl = {(r["origin"], r["destination"], r["hour_of_day"], r["day_of_week"]): r
           for r in sql("SELECT * FROM route_time_patterns")}
check("route_time_patterns: cells", len(rtp_tbl), len(rtp_raw))
check("route_time_patterns: cells with stale trip_count/avg_duration",
      sum(1 for k in rtp_raw if k not in rtp_tbl or rtp_tbl[k]["trip_count"] != rtp_raw[k]["n"]
          or not same(rtp_tbl[k]["avg_duration"], rtp_raw[k]["dur"])), 0)

print("== B. Placeholder ETA (ETA <= dispatch) still scored as late ==")
ph_n = one(f"SELECT COUNT(*) FROM trips t WHERE {BASE} AND {PH} AND t.eta_met = 0")
check("summary-population trips with placeholder ETA still stored eta_met=0 (rule says NULL)", ph_n, 0)
ADJ = {"drv": raw_drivers(adj=True), "veh": raw_vehicles(adj=True), "rte": raw_routes(adj=True)}
fleet = sql(f"""SELECT SUM(t.eta_met = 1) met, COUNT(t.eta_met) known,
                SUM(CASE WHEN NOT {PH} AND t.eta_met = 1 THEN 1 END) met2,
                COUNT(CASE WHEN NOT {PH} THEN t.eta_met END) known2,
                AVG(t.eta_delay_minutes) dly, AVG(CASE WHEN NOT {PH} THEN t.eta_delay_minutes END) dly2
                FROM trips t WHERE {BASE}""")[0]
print(f"    info: fleet ETA over summary population {fleet['met']}/{fleet['known']} = "
      f"{100 * fleet['met'] / fleet['known']:.2f}% -> {fleet['met2']}/{fleet['known2']} = "
      f"{100 * fleet['met2'] / fleet['known2']:.2f}% after backfill; avg delay "
      f"{float(fleet['dly']):.2f} -> {float(fleet['dly2']):.2f} min")
for lab, k, col in (("drivers", "drv", "eta_success_rate"), ("drivers", "drv", "avg_eta_delay_min"),
                    ("vehicles", "veh", "eta_success_rate"), ("routes", "rte", "eta_success_rate")):
    ch = changed(RAW[k + "0"], ADJ[k], col)
    to_null = [x for x in ch if ADJ[k][x][col] is None]
    big = max((abs(f(RAW[k + "0"][x][col]) - (f(ADJ[k][x][col]) or 0)) for x in ch if ADJ[k][x][col] is not None),
              default=0)
    print(f"    info: {lab}.{col}: {len(ch)} rows change ({len(to_null)} become NULL/unknown), "
          f"largest shift among the rest {big:.2f}")
g0, mx0 = priors(RAW["drv0"])
g1, mx1 = priors(ADJ["drv"])
sc0 = {k: score(r, g0, mx0) for k, r in RAW["drv0"].items()}
sc1 = {k: score(r, g1, mx1) for k, r in ADJ["drv"].items()}
dsc = [k for k in sc0 if abs(sc0[k] - sc1[k]) >= 0.1]
print(f"    info: driver score priors g={g0:.4f} mx={mx0} -> g={g1:.4f} mx={mx1}; "
      f"{len(dsc)} of {len(sc0)} scores move >=0.1, max move "
      f"{max((abs(sc0[k] - sc1[k]) for k in sc0), default=0):.1f}")

# ============================================================================
print("== C. Lists ==")
for path, key, raw, cols, idk in (("/drivers", "drv", RAW["drv0"], DRV_COLS, "driver_id"),
                                  ("/vehicles", "veh", RAW["veh0"], VEH_COLS, "vehicle_id"),
                                  ("/routes", "rte", RAW["rte0"], [c for c in RTE_COLS if c != "avg_speed_kmph"], None)):
    res = api(path, limit=100)
    check(f"{path} total (all-time)", res["total"], len(raw))
    bad = 0
    for r in res["data"]:
        k = r[idk] if idk else f"{r['origin']}||{r['destination']}"
        bad += any(not same(r[c], raw[k][c]) for c in cols) if k in raw else 1
    check(f"{path} page 1 (100 rows): rows differing from raw", bad, 0)
    top = sorted(raw.values(), key=lambda x: -x[cols[0]])[0]
    check(f"{path} top row {cols[0]}", res["data"][0][cols[0]], top[cols[0]])
    res_s = api(path, limit=1, consignor_id=CNR)
    check(f"{path}?consignor_id={CNR} total", res_s["total"], len(RAW[key + "540"]))

print("== D. Driver composite score: list / search / detail vs independent Python ==")
lst = api("/drivers", limit=100)["data"]
bad = [r["driver_id"] for r in lst if not same(r["composite_score"], sc0[r["driver_id"]], 0.05)]
check("score on list page 1 (100 rows): rows differing from independent score", len(bad), 0)
by_eta = api("/drivers", limit=50, sort_by="eta_success_rate", sort_order="asc")["data"]
check("score on list sorted by ETA asc (50 rows): rows differing",
      sum(1 for r in by_eta if not same(r["composite_score"], sc0[r["driver_id"]], 0.05)), 0)

# ============================================================================
rng = random.Random(20261001)
named = sorted(k for k, r in RAW["drv0"].items() if r["total_trips"] >= 3 and k != 6)
DRIVERS = [485, 494, rng.choice(named)]
vehs = sorted(k for k, r in RAW["veh0"].items() if r["total_trips"] >= 3)
VEHICLES = [804, rng.choice(vehs)]
rts = sorted(RAW["rte0"])
ROUTES = ["JAMSHEDPUR||CRM BARA", rng.choice(rts)]
print(f"   samples: drivers {DRIVERS}, vehicles {VEHICLES}, routes {ROUTES}")

print("== E. Driver detail ==")
for did in DRIVERS:
    raw = RAW["drv0"][did]
    det = api(f"/drivers/{did}")
    s = det["summary"]
    for c in DRV_COLS:
        check(f"driver {did} {c}", s[c], raw[c], 0.006)
    check(f"driver {did} score: detail vs independent", s["composite_score"], sc0[did], 0.05)
    mob = s["driver_mobile"] or s["driver_name"]
    hit = [r for r in api("/drivers", search=mob, limit=100)["data"] if r["driver_id"] == did]
    check(f"driver {did} score: search '{mob}' vs detail", hit[0]["composite_score"] if hit else None,
          s["composite_score"], 0.05)
    check(f"driver {did} ETA rate under current eta_outcome rule (placeholder ETA = unknown)",
          s["eta_success_rate"], ADJ["drv"].get(did, {}).get("eta_success_rate"), 0.006)
    sd = api(f"/drivers/{did}", consignor_id=CNR).get("summary")
    g5, mx5 = priors(RAW["drv540"])
    check(f"driver {did} score under consignor {CNR} (priors from raw 540 trips)",
          sd["composite_score"] if sd else None, score(RAW["drv540"][did], g5, mx5), 0.05)
    # siblings on the page: all trips, no arrival filter
    allt = sql("SELECT COUNT(*) n, COUNT(DISTINCT vehicle_id) v FROM trips WHERE driver_id = %s", (did,))[0]
    check(f"driver {did} Vehicles Operated list: rows", len(det["vehicles_used"]), allt["v"])
    check(f"driver {did} Vehicles Operated list: trip sum", sum(v["trip_count"] for v in det["vehicles_used"]), allt["n"])
    fr = sql("""SELECT lo.name o, ld.name d, COUNT(*) n FROM trips t JOIN locations lo ON lo.id=t.origin_id
                JOIN locations ld ON ld.id=t.destination_id WHERE t.driver_id=%s GROUP BY lo.name, ld.name
                ORDER BY n DESC LIMIT 10""", (did,))
    check(f"driver {did} Top Routes: rows / trip sum",
          (len(det["frequent_routes"]), sum(r["trip_count"] for r in det["frequent_routes"])),
          (len(fr), sum(r["n"] for r in fr)))
    rt = {r["id"]: r for r in sql("""SELECT id, eta_met, TIMESTAMPDIFF(MINUTE, trip_start, ata_in) dur, trip_km
                                      FROM trips WHERE driver_id=%s ORDER BY trip_start DESC LIMIT 20""", (did,))}
    check(f"driver {did} Recent Trips: rows", len(det["recent_trips"]), len(rt))
    check(f"driver {did} Recent Trips: rows with eta_met/duration/km differing",
          sum(1 for t in det["recent_trips"] if t["id"] not in rt or t["eta_met"] != rt[t["id"]]["eta_met"]
              or t["trip_duration_minutes"] != rt[t["id"]]["dur"] or not same(t["trip_km"], rt[t["id"]]["trip_km"])), 0)
    for kpi, col in (("entity.total_trips", "total_trips"), ("entity.eta_success_rate", "eta_known_count")):
        dd = api(f"/drilldown/{kpi}", subject_type="driver", subject_id=did, mode="all", limit=1)
        check(f"driver {did} drill {kpi} total vs card population", dd["total"], s[col])

    # ---- trend, every grouping x window
    trips = sql("""SELECT trip_start, eta_met, trip_duration_minutes dur, avg_speed_kmph sp, trip_km km,
                   eta_delay_minutes dly FROM trips WHERE driver_id=%s AND trip_start IS NOT NULL""", (did,))
    for wname, (d0, d1) in list(WINDOWS.items()) + [("all", (None, None))]:
        for gb in ("month", "week", "day"):
            api_rows = api(f"/drivers/{did}/trend", group_by=gb, date_from=d0, date_to=d1)
            sel = [t for t in trips if (not d0 or str(t["trip_start"]) >= d0)
                   and (not d1 or str(t["trip_start"]) < d1 + " 99")]
            grp = defaultdict(list)
            for t in sel:
                ts = t["trip_start"]
                if gb == "month":
                    k = ts.strftime("%Y-%m")
                elif gb == "day":
                    k = ts.strftime("%Y-%m-%d")
                else:
                    k = ts.isocalendar()[:2]
                grp[k].append(t)
            mine = {}
            for k, ts_ in grp.items():
                lab = k if gb != "week" else f"{min(x['trip_start'] for x in ts_).year}-W{k[1]:02d}"
                kn = [x["eta_met"] for x in ts_ if x["eta_met"] is not None]
                av = lambda c: r2(sum(float(x[c]) for x in ts_ if x[c] is not None) /
                                  max(1, sum(1 for x in ts_ if x[c] is not None))) \
                    if any(x[c] is not None for x in ts_) else None
                mine[lab] = {"trip_count": len(ts_), "eta_success_rate": r2(100 * sum(kn) / len(kn)) if kn else None,
                             "avg_speed": av("sp"), "avg_delay": av("dly"), "avg_duration": av("dur")}
            badp = [r["period"] for r in api_rows if r["period"] not in mine or any(
                not same(r[c], mine[r["period"]][c], 0.011) for c in mine[r["period"]])]
            check(f"driver {did} trend {gb} {wname}: periods / trips / periods differing",
                  (len(api_rows), sum(r["trip_count"] for r in api_rows), len(badp)),
                  (len(mine), sum(v["trip_count"] for v in mine.values()), 0))

    # ---- journey insights (GPS); trip_count is checked in-process against the fixed code
    tn = driver_trip_nos(did)
    ins = ",".join(map(str, tn)) or "0"
    gps = sql(f"""SELECT COUNT(*) pts, COUNT(DISTINCT i_trip_no) gtrips,
                  AVG(CASE WHEN is_moving = 1 AND i_speed > 0 THEN i_speed END) mv, MAX(i_speed) top,
                  SUM(i_dist) / 1000 km, SUM(is_moving) * 100 / COUNT(*) mp
                  FROM tta_trip_gps WHERE i_trip_no IN ({ins})""")[0]
    dp = api(f"/drivers/{did}/driving-pattern", window="all")
    st = dp["stats"] or {}
    if gps["pts"]:
        check(f"driver {did} Avg Moving Speed", st.get("overall_avg_speed"), round(float(gps["mv"]), 1), 0.05)
        check(f"driver {did} Top Speed", st.get("top_speed"), gps["top"])
        check(f"driver {did} Distance Tracked km", st.get("total_distance_tracked"), round(float(gps["km"]), 1), 0.05)
        check(f"driver {did} Moving Time %", st.get("moving_pct"), round(float(gps["mp"]), 1), 0.05)
        hp = sum(h["distance_share_pct"] for h in dp["hourly_pattern"])
        check(f"driver {did} hourly distance shares sum to 100", round(hp), 100, 1)
        check(f"driver {did} speed distribution sums to GPS points",
              sum(b["count"] for b in dp["speed_distribution"]), gps["pts"])
        check(f"driver {did} day-of-week km sums to Distance Tracked",
              round(sum(float(d["dist_km"]) for d in dp["daily_pattern"]), 1), round(float(gps["km"]), 1), 0.4)
    check(f"driver {did} Journey Insights header trips (API, server pre-fix)", dp["trip_count"], gps["gtrips"])
    pings = defaultdict(list)
    for p in sql(f"""SELECT i_trip_no, dt_message, i_speed, is_moving FROM tta_trip_gps
                     WHERE i_trip_no IN ({ins}) ORDER BY i_trip_no, dt_message"""):
        pings[p["i_trip_no"]].append(p)
    bt, bs = my_alerts(pings)
    al = api(f"/drivers/{did}/alerts", window="all")["summary"]
    check(f"driver {did} alerts by type", dict(sorted(al["by_type"].items())), dict(sorted(bt.items())))
    check(f"driver {did} alerts by severity", dict(sorted(al["by_severity"].items())), dict(sorted(bs.items())))
    check(f"driver {did} safety score = max(0,100-8c-3w-1i)", al["safety_score"],
          max(0, 100 - 8 * bs.get("critical", 0) - 3 * bs.get("warning", 0) - bs.get("info", 0)))

print("== E2. Journey Insights fix, verified in-process (server needs restart) ==")
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..")))
from config.database import get_connection  # noqa: E402
from backend.app.services.driver_insights import build_driving_pattern, build_driver_alerts  # noqa: E402
_c = get_connection()
nogps = one("""SELECT t.driver_id FROM trips t JOIN driver_summary s ON s.driver_id = t.driver_id AND s.cnr_id = 0
               LEFT JOIN (SELECT DISTINCT i_trip_no FROM tta_trip_gps) g ON g.i_trip_no = t.dispatch_entry_no
               GROUP BY t.driver_id HAVING SUM(g.i_trip_no IS NOT NULL) = 0 ORDER BY COUNT(*) DESC, t.driver_id LIMIT 1""")
for did in DRIVERS[:2] + [nogps]:
    ins = ",".join(map(str, driver_trip_nos(did))) or "0"
    g = one(f"SELECT COUNT(DISTINCT i_trip_no) FROM tta_trip_gps WHERE i_trip_no IN ({ins})")
    p = build_driving_pattern(_c, did, "all")
    a = build_driver_alerts(_c, did, "all")
    check(f"[in-process] driver {did} driving-pattern trip_count = trips with GPS", p["trip_count"], g)
    check(f"[in-process] driver {did} alerts trip_count = trips with GPS", a["trip_count"], g)
    if not g:
        check(f"[in-process] driver {did} (no GPS) pattern stats is null, not zeros", p["stats"], None)
from backend.app.api.drivers import get_driver_trend  # noqa: E402
from backend.app.core.consignor import ConsignorScope  # noqa: E402
wk = get_driver_trend(485, "2026-08-01", "2026-09-30", "week", ConsignorScope(), _c)
check("[in-process] driver 485 weekly trend labels (ISO year %x) unchanged for 2026",
      [r["period"] for r in wk], [r["period"] for r in api("/drivers/485/trend", group_by="week",
                                                           date_from="2026-08-01", date_to="2026-09-30")])
n_nogps = one("""SELECT COUNT(*) FROM (SELECT t.driver_id FROM trips t
                 JOIN driver_summary s ON s.driver_id = t.driver_id AND s.cnr_id = 0
                 LEFT JOIN (SELECT DISTINCT i_trip_no FROM tta_trip_gps) g ON g.i_trip_no = t.dispatch_entry_no
                 GROUP BY t.driver_id HAVING SUM(g.i_trip_no IS NOT NULL) = 0) x""")
print(f"    info: {n_nogps} listed drivers have no GPS at all; pre-fix their page said 'clean driving, safety 100'")

print("== F. Vehicle detail ==")
for vid in VEHICLES:
    raw = RAW["veh0"][vid]
    det = api(f"/vehicles/{vid}")
    s = det["summary"]
    for c in VEH_COLS:
        check(f"vehicle {vid} {c}", s[c], raw[c], 0.006)
    check(f"vehicle {vid} ETA rate under current eta_outcome rule", s["eta_success_rate"],
          ADJ["veh"][vid]["eta_success_rate"], 0.006)
    sv = api(f"/vehicles/{vid}", consignor_id=CNR).get("summary")
    check(f"vehicle {vid} total_trips under consignor {CNR}", sv["total_trips"] if sv else None,
          RAW["veh540"][vid]["total_trips"])
    dr = sql("""SELECT COUNT(DISTINCT driver_id) n, COUNT(*) t FROM trips WHERE vehicle_id=%s""", (vid,))[0]
    check(f"vehicle {vid} Drivers table rows / trips (all trips)",
          (len(det["drivers_used"]), sum(d["trip_count"] for d in det["drivers_used"])), (min(10, dr["n"]), dr["t"]))
    vr = {f"{r['o']} -> {r['d']}": r for r in sql("""
        SELECT lo.name o, ld.name d, COUNT(*) n, ROUND(AVG(t.trip_duration_minutes),2) dur,
               ROUND(AVG(t.avg_speed_kmph),2) sp,
               ROUND(SUM(t.eta_met=1)*100/NULLIF(COUNT(t.eta_met),0),2) eta
        FROM trips t JOIN locations lo ON lo.id=t.origin_id JOIN locations ld ON ld.id=t.destination_id
        WHERE t.vehicle_id=%s AND t.trip_duration_minutes>0 GROUP BY lo.name, ld.name""", (vid,))}
    check(f"vehicle {vid} Route vs Fleet: rows / rows differing",
          (len(det["vehicle_routes"]), sum(1 for r in det["vehicle_routes"]
           if any(not same(r[a], vr[f"{r['origin']} -> {r['destination']}"][b]) for a, b in
                  (("trip_count", "n"), ("avg_duration_min", "dur"), ("avg_speed_kmph", "sp"),
                   ("eta_success_rate", "eta"))))), (min(10, len(vr)), 0))
    bm_bad = sum(1 for key, b in det["route_benchmarks"].items()
                 if any(not same(b[c], RAW["rte0"][key.replace(" -> ", "||")][c]) for c in RTE_COLS))
    check(f"vehicle {vid} fleet benchmarks: present / differing from raw route",
          (len(det["route_benchmarks"]), bm_bad), (len(det["vehicle_routes"]), 0))
    mt = {r["m"]: r for r in sql("""
        SELECT DATE_FORMAT(trip_start,'%%Y-%%m') m, COUNT(*) n, ROUND(SUM(trip_km),2) km,
               ROUND(AVG(avg_speed_kmph),2) sp, ROUND(SUM(eta_met=1)*100/NULLIF(COUNT(eta_met),0),2) eta
        FROM trips WHERE vehicle_id=%s AND trip_start IS NOT NULL AND trip_duration_minutes>0 GROUP BY m""", (vid,))}
    check(f"vehicle {vid} Monthly Performance: rows / rows differing",
          (len(det["monthly_trend"]), sum(1 for r in det["monthly_trend"] if any(
              not same(r[a], mt[r["month"]][b]) for a, b in (("trips", "n"), ("total_km", "km"),
                                                              ("avg_speed", "sp"), ("eta_rate", "eta"))))),
          (len(mt), 0))
    check(f"vehicle {vid} Monthly trips sum = Total Trips card",
          sum(r["trips"] for r in det["monthly_trend"]), s["total_trips"])
    rt = {r["id"]: r for r in sql("""SELECT id, eta_met, trip_duration_minutes dur FROM trips
                                      WHERE vehicle_id=%s ORDER BY trip_start DESC LIMIT 20""", (vid,))}
    check(f"vehicle {vid} Recent Trips rows / differing", (len(det["recent_trips"]), sum(
        1 for t in det["recent_trips"] if t["id"] not in rt or t["eta_met"] != rt[t["id"]]["eta_met"]
        or not same(t["trip_duration_minutes"], rt[t["id"]]["dur"]))), (len(rt), 0))

print("== G. Route detail ==")
for rk in ROUTES:
    o, d = rk.split("||")
    raw = RAW["rte0"][rk]
    det = api("/routes/detail", origin=o, destination=d)
    s = det["summary"]
    for c in RTE_COLS:
        check(f"route {o}->{d} {c}", s[c], raw[c], 0.006)
    check(f"route {o}->{d} ETA rate under current eta_outcome rule", s["eta_success_rate"],
          ADJ["rte"][rk]["eta_success_rate"], 0.006)
    ss = api("/routes/detail", origin=o, destination=d, consignor_id=CNR)["summary"]
    check(f"route {o}->{d} trip_count under consignor {CNR}", ss["trip_count"] if ss else None,
          RAW["rte540"][rk]["trip_count"])
    tp = [v for k, v in rtp_raw.items() if k[0] == o and k[1] == d]
    check(f"route {o}->{d} heatmap cells / trips", (len(det["time_patterns"]),
          sum(c["trip_count"] for c in det["time_patterns"])), (len(tp), sum(v["n"] for v in tp)))
    print(f"    info: heatmap covers {sum(v['n'] for v in tp)} of {raw['trip_count']} card trips "
          "(HAVING>=2 drops 1-trip cells; builder has no duration>0 filter)")
    td = sql("""SELECT d.id, COUNT(*) n, ROUND(AVG(t.trip_duration_minutes),2) dur,
                ROUND(SUM(t.eta_met=1)*100/NULLIF(COUNT(t.eta_met),0),2) eta
                FROM trips t JOIN drivers d ON d.id=t.driver_id JOIN locations lo ON lo.id=t.origin_id
                JOIN locations ld ON ld.id=t.destination_id WHERE lo.name=%s AND ld.name=%s
                GROUP BY d.id ORDER BY n DESC, d.id LIMIT 10""", (o, d))
    tdm = {r["id"]: r for r in td}
    check(f"route {o}->{d} Top Drivers rows / differing", (len(det["top_drivers"]), sum(
        1 for r in det["top_drivers"] if r["driver_id"] not in tdm or r["trip_count"] != tdm[r["driver_id"]]["n"]
        or not same(r["avg_duration"], tdm[r["driver_id"]]["dur"]) or not same(r["eta_rate"], tdm[r["driver_id"]]["eta"]))),
        (len(td), 0))
    rt = {r["id"]: r["eta_met"] for r in sql("""SELECT t.id, t.eta_met FROM trips t JOIN locations lo ON lo.id=t.origin_id
            JOIN locations ld ON ld.id=t.destination_id WHERE lo.name=%s AND ld.name=%s
            ORDER BY t.trip_start DESC LIMIT 20""", (o, d))}
    check(f"route {o}->{d} Recent Trips rows / eta_met differing", (len(det["recent_trips"]), sum(
        1 for t in det["recent_trips"] if rt.get(t["id"], "x") != t["eta_met"])), (len(rt), 0))
    dd = api("/drilldown/entity.total_trips", subject_type="route", subject_id=rk, mode="all", limit=1)
    check(f"route {o}->{d} drill total vs Trip Count card", dd["total"], s["trip_count"])

done()
