"""KPI proof 03 — TTA Analytics: Transporters, Routes & Lanes, Geo Map, Heatmaps,
Fleet & Vehicles (+ the /transporters composite scorecard).

API = the live /tta/dashboard/* endpoints the pages call. SQL = an independent
recomputation from tta_trips LEFT JOIN tta_trip_metrics (1:1 on i_trip_no).
Medians/quantiles/correlations/percentile ranks are computed in plain Python
from SQL-fetched raw values (no pandas, so no shared code path).
"""
import math
import os
import sys
from collections import Counter, defaultdict

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _common import api, sql, one, check, done  # noqa: E402

WINDOWS = {"Aug": ("2026-08-01", "2026-08-31"), "Sep": ("2026-09-01", "2026-09-30")}

FROM = """FROM tta_trips t LEFT JOIN tta_trip_metrics m ON m.i_trip_no = t.i_trip_no
WHERE t.dt_trip_start >= %s AND t.dt_trip_start < DATE_ADD(%s, INTERVAL 1 DAY)"""
OT = """(CASE WHEN LOCATE('on time', LOWER(m.s_delivery_status)) > 0 THEN 1
              WHEN LOCATE('delay', LOWER(m.s_delivery_status)) > 0 THEN 0
              WHEN m.i_delivery_delta_min IS NOT NULL THEN (m.i_delivery_delta_min <= 0) END)"""
TR = "(CASE WHEN m.i_transit_time_min > 0 THEN m.i_transit_time_min / 60 END)"
PL = """(CASE WHEN TIMESTAMPDIFF(SECOND, t.dt_trip_start, t.dt_trip_eta) > 0
              THEN TIMESTAMPDIFF(SECOND, t.dt_trip_start, t.dt_trip_eta) / 3600 END)"""
SPD = """(CASE WHEN m.i_moving_time_min > 0
               AND m.d_distance_travelled_km / (m.i_moving_time_min / 60) > 1
               AND m.d_distance_travelled_km / (m.i_moving_time_min / 60) <= 110
              THEN m.d_distance_travelled_km / (m.i_moving_time_min / 60) END)"""
TRANS_KEY = "UPPER(TRIM(t.s_trans_name)) COLLATE utf8mb4_bin"
OWN_MKT = """(CASE WHEN m.s_service_provider IS NULL OR TRIM(m.s_service_provider) = ''
                   OR LOWER(TRIM(m.s_service_provider)) = 'none' THEN NULL
              WHEN LOWER(m.s_service_provider) LIKE '%%own%%' THEN 'Own'
              WHEN LOWER(m.s_service_provider) LIKE '%%market%%' THEN 'Market'
              ELSE m.s_service_provider END)"""
VCAT = """(CASE WHEN t.s_asset_type IS NULL OR TRIM(t.s_asset_type) = ''
                     OR UPPER(TRIM(t.s_asset_type)) = 'NONE' THEN 'UNSPECIFIED'
               WHEN UPPER(t.s_asset_type) LIKE '%%TRAILER%%' THEN 'TRAILER'
               WHEN UPPER(t.s_asset_type) REGEXP 'LCV|PICKUP|PICK UP|407|ACE|LIGHT|MINI' THEN 'LIGHT VEHICLE'
               WHEN UPPER(t.s_asset_type) REGEXP 'TRUCK|HYVA|TIPPER|TANKER|HEAVY|LPT|10 W|12 W|14 W|16 W|6 W|TAURUS'
                    THEN 'HEAVY VEHICLE'
               ELSE 'SPEC/OTHER' END)"""


def r1(v):
    return None if v is None else round(float(v), 1)


def r2(v):
    return None if v is None else round(float(v), 2)


def otd(on, n):
    return None if not n else round(100 * float(on) / float(n), 1)


def group_sql(key, w):
    """Independent per-group aggregates; returns {key: row}."""
    rows = sql(f"""
        SELECT {key} AS k, COUNT(*) trips,
               SUM({OT} = 1) ot_on, COUNT({OT}) ot_n,
               AVG({TR}) tr, AVG({PL}) pl,
               AVG(CASE WHEN {TR} IS NOT NULL AND {PL} IS NOT NULL THEN {TR} - {PL} END) sv,
               AVG(m.i_detention_min / 60) det,
               AVG(m.d_distance_travelled_km) akm, SUM(m.d_distance_travelled_km) tkm,
               AVG({SPD}) spd,
               SUM(COALESCE(m.i_speed_violation, 0)) viol, COUNT(m.i_speed_violation) viol_n,
               AVG(m.d_uptime_pct) gps,
               COUNT(DISTINCT BINARY t.s_asset_id) veh,
               COUNT(DISTINCT BINARY t.s_dest_node_name) dests
        {FROM} AND {key} IS NOT NULL GROUP BY k""", w)
    return {r["k"]: r for r in rows}


def expected_row(r, total):
    vpt = None if not r["viol_n"] else round(float(r["viol"]) / r["viol_n"], 1)
    return {
        "trips": r["trips"], "otd_pct": otd(r["ot_on"], r["ot_n"]),
        "avg_transit_hours": r2(r["tr"]), "avg_planned_transit_hours": r2(r["pl"]),
        "schedule_variance_hours": r1(r["sv"]), "avg_detention_hours": r2(r["det"]),
        "avg_distance_km": r2(r["akm"]), "total_km": r2(r["tkm"]),
        "avg_speed_kmph": r2(r["spd"]), "speed_violations": int(r["viol"]),
        "violations_per_trip": vpt, "avg_gps_uptime": r2(r["gps"]),
        "vehicles": r["veh"], "destinations": r["dests"],
        "share_pct": round(100 * r["trips"] / total, 1),
    }


TOLS = {"otd_pct": 0.1, "schedule_variance_hours": 0.1, "violations_per_trip": 0.1,
        "share_pct": 0.1}


def eq(a, b, tol):
    if a is None or b is None:
        return a is None and b is None
    return abs(float(a) - float(b)) <= tol + 1e-9


def compare_rows(label, api_rows, exp, keyfn=lambda n: n):
    """Row count + one check per field over ALL rows (mismatch count must be 0)."""
    check(f"{label} row count", len(api_rows), len(exp))
    by = {keyfn(r["name"]): r for r in api_rows}
    fields = ["trips", "otd_pct", "avg_transit_hours", "avg_planned_transit_hours",
              "schedule_variance_hours", "avg_detention_hours", "avg_distance_km",
              "total_km", "avg_speed_kmph", "speed_violations", "violations_per_trip",
              "avg_gps_uptime", "vehicles", "destinations", "share_pct"]
    for fld in fields:
        bad = [k for k, e in exp.items()
               if k not in by or not eq(by[k].get(fld), e[fld], TOLS.get(fld, 0.011))]
        check(f"{label} {fld}: rows differing", len(bad), 0)
        if bad:
            k = bad[0]
            print(f"         e.g. {k}: API={by.get(k, {}).get(fld)} SQL={exp[k][fld]}")


def quantile(sorted_v, q):
    """Linear-interpolation quantile (the 'type 7' definition)."""
    pos = (len(sorted_v) - 1) * q
    lo = math.floor(pos)
    hi = min(lo + 1, len(sorted_v) - 1)
    return sorted_v[lo] + (sorted_v[hi] - sorted_v[lo]) * (pos - lo)


def pearson(pairs):
    pairs = [(float(x), float(y)) for x, y in pairs if x is not None and y is not None]
    n = len(pairs)
    mx = sum(p[0] for p in pairs) / n
    my = sum(p[1] for p in pairs) / n
    sxy = sum((x - mx) * (y - my) for x, y in pairs)
    sxx = sum((x - mx) ** 2 for x, _ in pairs)
    syy = sum((y - my) ** 2 for _, y in pairs)
    return round(sxy / math.sqrt(sxx * syy), 2), n


def pct_rank(vals, ascending):
    """Average-tie percentile rank over non-null values (rank / n)."""
    present = [(i, v) for i, v in enumerate(vals) if v is not None]
    srt = sorted(present, key=lambda p: p[1] if ascending else -p[1])
    out = [None] * len(vals)
    i = 0
    while i < len(srt):
        j = i
        while j + 1 < len(srt) and srt[j + 1][1] == srt[i][1]:
            j += 1
        avg = (i + j) / 2 + 1
        for k in range(i, j + 1):
            out[srt[k][0]] = avg / len(srt)
        i = j + 1
    return out


def grade(s):
    if s is None:
        return "—"
    for cut, g in [(80, "A"), (65, "B"), (50, "C"), (35, "D")]:
        if s >= cut:
            return g
    return "E"


for win, (d0, d1) in WINDOWS.items():
    w = (d0, d1)
    P = {"date_from": d0, "date_to": d1}
    total = one(f"SELECT COUNT(*) {FROM}", w)
    print(f"\n===== {win} {d0}..{d1}: {total} trips =====")

    # ------------------------------------------------------------ Transporters
    g = api("/tta/dashboard/group", by="transporter", min_trips=1, **P)["rows"]
    tx = group_sql(TRANS_KEY, w)
    exp_t = {k: expected_row(r, total) for k, r in tx.items()}
    check(f"{win} transporters: league rows sum to total trips", sum(r["trips"] for r in g), total)
    check(f"{win} transporters: case-insensitive carrier count", len(g),
          one(f"SELECT COUNT(DISTINCT {TRANS_KEY}) {FROM}", w))
    compare_rows(f"{win} league", g, exp_t, keyfn=lambda n: n.strip().upper())
    for r in g[:3]:
        e = exp_t[r["name"].strip().upper()]
        check(f"{win} league {r['name'][:28]} trips/OTD/vs-plan",
              (r["trips"], r["otd_pct"], r["schedule_variance_hours"]),
              (e["trips"], e["otd_pct"], e["schedule_variance_hours"]))

    # best / worst OTD (frontend: trips >= 20 and otd not null)
    qual = sorted([(k, e) for k, e in exp_t.items() if e["trips"] >= 20 and e["otd_pct"] is not None],
                  key=lambda kv: -kv[1]["otd_pct"])
    api_q = [r for r in g if r["trips"] >= 20 and r["otd_pct"] is not None]
    check(f"{win} best/worst OTD: qualifying carriers", len(api_q), len(qual))
    check(f"{win} best OTD: top value", max(r["otd_pct"] for r in api_q) if api_q else None,
          qual[0][1]["otd_pct"] if qual else None)
    check(f"{win} worst OTD: bottom value", min(r["otd_pct"] for r in api_q) if api_q else None,
          qual[-1][1]["otd_pct"] if qual else None)
    thin = [k for k, _ in qual if tx[k]["ot_n"] < 20]
    print(f"  INFO {win}: carriers passing the 20-trip floor with <20 OTD outcomes: {len(thin)} {thin[:6]}")
    # risk map: qualified rows with transit
    check(f"{win} risk map bubbles", sum(1 for r in api_q if r["avg_transit_hours"] is not None),
          sum(1 for _, e in qual if e["avg_transit_hours"] is not None))

    # radar default top 3 by volume (min-max over pool trips>=20)
    pool = [r for r in g if r["trips"] >= 20]
    if len(pool) >= 3:
        top3 = sorted(exp_t.items(), key=lambda kv: -kv[1]["trips"])[:3]
        e = exp_t
        poolk = [k for k, v in e.items() if v["trips"] >= 20]
        vals = [e[k]["otd_pct"] for k in poolk if e[k]["otd_pct"] is not None]
        lo, hi = min(vals), max(vals)
        # the page plots a carrier with no OTD at 50 (Transporters.tsx radarData)
        sql_norm = [50 if v["otd_pct"] is None else round(100 * (v["otd_pct"] - lo) / (hi - lo))
                    for _, v in top3]
        av = [x["otd_pct"] for x in pool if x["otd_pct"] is not None]
        alo, ahi = min(av), max(av)
        api_norm = [50 if x["otd_pct"] is None else round(100 * (x["otd_pct"] - alo) / (ahi - alo))
                    for x in pool[:3]]
        check(f"{win} radar OTD axis (top-3 by volume, normalised)", api_norm, sql_norm)

    # box plot: top 10 by count of transit values
    bx = api("/tta/dashboard/boxplot", group_by="transporter", metric="transit_hours", top=10, **P)["groups"]
    trv = defaultdict(list)
    for r in sql(f"SELECT {TRANS_KEY} k, {TR} v {FROM} AND {TR} IS NOT NULL", w):
        trv[r["k"]].append(float(r["v"]))
    ranked = sorted(trv.items(), key=lambda kv: -len(kv[1]))
    check(f"{win} box plot groups", len(bx), min(10, len(ranked)))
    if bx:
        b = bx[0]
        v = sorted(trv[b["group"].strip().upper()])
        q1, md, q3 = quantile(v, .25), quantile(v, .5), quantile(v, .75)
        lo = min(x for x in v if x >= q1 - 1.5 * (q3 - q1))
        hi = max(x for x in v if x <= q3 + 1.5 * (q3 - q1))
        check(f"{win} box {b['group'][:24]} n/q1/med/q3/whiskers",
              (b["count"], b["q1"], b["median"], b["q3"], b["whisker_lo"], b["whisker_hi"]),
              (len(v), r2(q1), r2(md), r2(q3), r2(lo), r2(hi)))
        check(f"{win} box: leader has the most transit values", len(v), len(ranked[0][1]))
        vol_leader = max(exp_t.items(), key=lambda kv: kv[1]["trips"])[0]
        print(f"  INFO {win}: volume leader {vol_leader!r} in box plot: "
              f"{vol_leader in {x['group'].strip().upper() for x in bx}}")

    # median transit (league table column)
    bad = [r["name"] for r in g if not eq(r["median_transit_hours"], (
        quantile(sorted(trv[r["name"].strip().upper()]), .5) if trv.get(r["name"].strip().upper()) else None), 0.011)]
    check(f"{win} league median_transit_hours: rows differing", len(bad), 0)

    # composite scorecard (/transporters) recomputed from the SQL aggregates
    sc = api("/transporters", **P)
    rows = sc["data"]
    keys = list(exp_t)
    qk = [k for k in keys if exp_t[k]["trips"] >= sc["min_trips"]]
    rounded = {  # the service ranks its 1-dp display values
        "otd_pct": {k: exp_t[k]["otd_pct"] for k in qk},
        "schedule_variance_hours": {k: exp_t[k]["schedule_variance_hours"] for k in qk},
        "avg_detention_hours": {k: r1(tx[k]["det"]) for k in qk},
        "violations_per_trip": {k: exp_t[k]["violations_per_trip"] for k in qk},
        "avg_gps_uptime": {k: r1(tx[k]["gps"]) for k in qk},
    }
    raw = {
        "otd_pct": {k: (None if not tx[k]["ot_n"] else float(tx[k]["ot_on"]) / tx[k]["ot_n"]) for k in qk},
        "schedule_variance_hours": {k: tx[k]["sv"] for k in qk},
        "avg_detention_hours": {k: tx[k]["det"] for k in qk},
        "violations_per_trip": {k: (None if not tx[k]["viol_n"] else float(tx[k]["viol"]) / tx[k]["viol_n"]) for k in qk},
        "avg_gps_uptime": {k: tx[k]["gps"] for k in qk},
    }
    weights = [("otd_pct", False, .4), ("schedule_variance_hours", True, .15),
               ("avg_detention_hours", True, .15), ("violations_per_trip", True, .15),
               ("avg_gps_uptime", False, .15)]

    def score(src):
        num = {k: 0.0 for k in qk}
        den = 0.0
        measured = set()
        for col, lower, wt in weights:
            vals = [None if src[col][k] is None else float(src[col][k]) for k in qk]
            if sum(v is not None for v in vals) < 2:
                continue
            pr = pct_rank(vals, ascending=not lower)
            for k, p in zip(qk, pr):
                num[k] += (0.5 if p is None else p) * wt
                if p is not None:
                    measured.add(k)
            den += wt
        # a carrier with no measured axis is unscored (would be 50 from the mid-pack fill alone)
        return {k: (round(100 * num[k] / den, 1) if den and k in measured else None) for k in qk}

    s_exp, s_raw = score(rounded), score(raw)
    api_sc = {r["name"].strip().upper(): r for r in rows}
    check(f"{win} scorecard carriers", len(rows), len(keys))
    check(f"{win} scorecard qualified (trips>=min_trips)", sc["fleet"].get("qualified"), len(qk))
    bad_s = [k for k in qk if not eq(api_sc[k]["score"], s_exp[k], 0.1)]
    check(f"{win} scorecard score: rows differing", len(bad_s), 0)
    bad_g = [k for k in qk if api_sc[k]["grade"] != grade(s_exp[k])]
    check(f"{win} scorecard grade: rows differing", len(bad_g), 0)
    order = sorted((v for v in s_exp.values() if v is not None), reverse=True)
    bad_r = [k for k in qk if api_sc[k]["rank"] != (None if s_exp[k] is None else order.index(s_exp[k]) + 1)]
    check(f"{win} scorecard rank (min-tie): rows differing", len(bad_r), 0)
    both = [k for k in qk if s_exp[k] is not None and s_raw[k] is not None]
    drift = [k for k in both if abs(s_exp[k] - s_raw[k]) >= 0.5]
    grade_flip = [k for k in both if grade(s_exp[k]) != grade(s_raw[k])]
    print(f"  INFO {win}: score on 1-dp values vs unrounded: {len(drift)} carriers move >=0.5 pt, "
          f"{len(grade_flip)} change grade {grade_flip}; max |diff| "
          f"{max((abs(s_exp[k] - s_raw[k]) for k in both), default=0):.1f}; unscored {sum(s_exp[k] is None for k in qk)}")
    print(f"  INFO {win}: qualified carriers with <5 OTD outcomes (ranked anyway): "
          f"{sum(1 for k in qk if tx[k]['ot_n'] < 5)}")

    # ------------------------------------------------------------ Routes & Lanes
    lanes = api("/tta/dashboard/group", by="destination", min_trips=1, **P)["rows"]
    dx = group_sql("t.s_dest_node_name COLLATE utf8mb4_bin", w)
    exp_d = {k: expected_row(r, total) for k, r in dx.items()}
    check(f"{win} lanes: rows sum to total trips", sum(r["trips"] for r in lanes), total)
    compare_rows(f"{win} lanes", lanes, exp_d)
    floor3 = 3 if len(lanes) >= 20 else 1
    check(f"{win} lanes shown (>= {floor3} trips)", sum(1 for r in lanes if r["trips"] >= floor3),
          sum(1 for e in exp_d.values() if e["trips"] >= floor3))
    s10 = 10 if len(lanes) >= 20 else 1
    slow_api = sorted([r for r in lanes if r["trips"] >= s10 and r["avg_speed_kmph"] is not None],
                      key=lambda r: r["avg_speed_kmph"])[:3]
    slow_sql = sorted([(k, e) for k, e in exp_d.items() if e["trips"] >= s10 and e["avg_speed_kmph"] is not None],
                      key=lambda kv: kv[1]["avg_speed_kmph"])[:3]
    check(f"{win} slowest corridors top 3", [(r["name"], r["avg_speed_kmph"]) for r in slow_api],
          [(k, e["avg_speed_kmph"]) for k, e in slow_sql])
    v5 = 5 if len(lanes) >= 20 else 1
    var_sql = [(k, e["schedule_variance_hours"]) for k, e in exp_d.items()
               if e["trips"] >= v5 and e["schedule_variance_hours"] is not None]
    var_api = [(r["name"], r["schedule_variance_hours"]) for r in lanes
               if r["trips"] >= v5 and r["schedule_variance_hours"] is not None]
    check(f"{win} most behind plan: top value", max(v for _, v in var_api), max(v for _, v in var_sql), 0.1)
    check(f"{win} most ahead of plan: top value", min(v for _, v in var_api), min(v for _, v in var_sql), 0.1)
    check(f"{win} lanes behind plan (variance > 0, >= {v5} trips)",
          sum(v > 0 for _, v in var_api), sum(v > 0 for _, v in var_sql))
    tm_sql = sum(sorted((e["trips"] for e in exp_d.values()), reverse=True)[:40])
    check(f"{win} treemap top-40 trips", sum(r["trips"] for r in lanes[:40]), tm_sql)
    # distance vs transit OLS over lane averages (lanes >= floor)
    pts = [(float(dx[k]["akm"]), float(dx[k]["tr"])) for k, e in exp_d.items()
           if e["trips"] >= floor3 and dx[k]["akm"] is not None and dx[k]["tr"] is not None]
    apts = [(r["avg_distance_km"], r["avg_transit_hours"]) for r in lanes
            if r["trips"] >= floor3 and r["avg_distance_km"] is not None and r["avg_transit_hours"] is not None]

    def ols(p):
        n = len(p)
        sx = sum(x for x, _ in p); sy = sum(y for _, y in p)
        sxx = sum(x * x for x, _ in p); sxy = sum(x * y for x, y in p)
        return (n * sxy - sx * sy) / (n * sxx - sx * sx) if n > 1 else None
    check(f"{win} distance-vs-transit points", len(apts), len(pts))
    if len(pts) > 1:
        check(f"{win} distance-vs-transit OLS slope h/km", round(ols(apts), 4), round(ols(pts), 4), 0.0005)

    # ------------------------------------------------------------ Geo Map
    geo = api("/tta/dashboard/geo", **P)
    pts_g = geo["points"]
    mapped = sum(p["trips"] for p in pts_g)
    unm = sum(u["trips"] for u in geo["unmapped"])
    check(f"{win} geo: mapped + unmapped = total trips", mapped + unm, total)
    check(f"{win} geo: one point per destination (duplicate names)",
          len(pts_g) - len({p["destination"] for p in pts_g}), 0)
    check(f"{win} geo mapped_pct", geo["mapped_pct"], round(100 * mapped / total, 1) if total else 0)
    by_name = {}
    for p in pts_g + [{"destination": u["destination"], "trips": u["trips"]} for u in geo["unmapped"]]:
        by_name[p["destination"]] = by_name.get(p["destination"], 0) + p["trips"]
    check(f"{win} geo: per-destination trips equal lanes (rows differing)",
          sum(1 for k, e in exp_d.items() if by_name.get(k) != e["trips"]), 0)
    bad = [p["destination"] for p in pts_g if not (
        eq(p["otd_pct"], exp_d[p["destination"]]["otd_pct"], 0.1)
        and eq(p["avg_transit_hours"], exp_d[p["destination"]]["avg_transit_hours"], 0.011)
        and eq(p["avg_distance_km"], exp_d[p["destination"]]["avg_distance_km"], 0.011)
        and eq(p["total_km"], exp_d[p["destination"]]["total_km"], 0.011))]
    check(f"{win} geo detail OTD/transit/avg km/total km: rows differing", len(bad), 0)
    if bad:
        k = bad[0]; p = next(x for x in pts_g if x["destination"] == k)
        print(f"         e.g. {k}: API={p} SQL={exp_d[k]}")

    # ------------------------------------------------------------ Heatmaps
    dh = api("/tta/dashboard/heatmap/dow-hour", **P)["values"]
    cells = {(r["d"], r["h"]): r["n"] for r in sql(
        f"SELECT WEEKDAY(t.dt_trip_start) d, HOUR(t.dt_trip_start) h, COUNT(*) n {FROM} GROUP BY 1, 2", w)}
    check(f"{win} dow x hour: cells sum to total", sum(map(sum, dh)), total)
    check(f"{win} dow x hour: cells differing (of 168)",
          sum(1 for d in range(7) for h in range(24) if dh[d][h] != cells.get((d, h), 0)), 0)
    pk = max(cells, key=cells.get)
    check(f"{win} dow x hour peak cell {pk}", dh[pk[0]][pk[1]], cells[pk])

    month_rows = sql(f"""SELECT {TRANS_KEY} k, DATE_FORMAT(t.dt_trip_start, '%%Y-%%m') mo, COUNT(*) n,
                                SUM({OT} = 1) on_, COUNT({OT}) ot_n, AVG({TR}) tr,
                                AVG(m.i_detention_min / 60) det, AVG(m.d_uptime_pct) gps
                         {FROM} GROUP BY 1, 2""", w)
    for metric, f in [("trips", lambda r: r["n"]),
                      ("otd_pct", lambda r: otd(r["on_"], r["ot_n"])),
                      ("transit_hours", lambda r: r1(r["tr"])),
                      ("detention_hours", lambda r: r1(r["det"])),
                      ("gps_uptime", lambda r: r1(r["gps"]))]:
        pv = api("/tta/dashboard/heatmap/pivot", rows="transporter", cols="dept_month",
                 metric=metric, top=12, **P)
        cell = {(r["k"], r["mo"]): f(r) for r in month_rows}
        bad = 0
        for i, name in enumerate(pv["rows"]):
            for j, mo in enumerate(pv["cols"]):
                if not eq(pv["values"][i][j], cell.get((name.strip().upper(), mo)), 0.1):
                    bad += 1
        check(f"{win} transporter x month [{metric}] cells differing", bad, 0)
    top12 = sorted(exp_t.items(), key=lambda kv: -kv[1]["trips"])
    cut = top12[11][1]["trips"] if len(top12) >= 12 else 0
    check(f"{win} transporter x month: rows are the top 12 by trips",
          all(exp_t[n.strip().upper()]["trips"] >= cut for n in pv["rows"]) and len(pv["rows"]) == min(12, len(top12)), True)
    dm = api("/tta/dashboard/heatmap/pivot", rows="destination", cols="dept_month", metric="trips", top=15, **P)
    dcell = {(r["k"], r["mo"]): r["n"] for r in sql(
        f"SELECT t.s_dest_node_name COLLATE utf8mb4_bin k, DATE_FORMAT(t.dt_trip_start, '%%Y-%%m') mo, COUNT(*) n {FROM} GROUP BY 1, 2", w)}
    check(f"{win} destination x month cells differing",
          sum(1 for i, n in enumerate(dm["rows"]) for j, mo in enumerate(dm["cols"])
              if (dm["values"][i][j] or 0) != dcell.get((n, mo), 0)), 0)

    cr = api("/tta/dashboard/correlation", **P)
    lab = cr["labels"]
    raw_rows = sql(f"""SELECT {TR} tr, {PL} pl, m.d_distance_travelled_km km,
                              m.i_stoppage_time_min / 60 st, m.i_delivery_delta_min / 60 dl,
                              m.i_speed_violation sv
                       {FROM}""", w)

    def capi(a, b):
        return cr["values"][lab.index(a)][lab.index(b)] if a in lab and b in lab else None
    for a, b, ka, kb in [("transit_hours", "distance_km", "tr", "km"),
                         ("stop_hours", "delivery_delta_hours", "st", "dl"),
                         ("transit_hours", "planned_transit_hours", "tr", "pl"),
                         ("speed_violations", "transit_hours", "sv", "tr")]:
        val, n = pearson([(r[ka], r[kb]) for r in raw_rows])
        check(f"{win} correlation {a} ~ {b} (n={n})", capi(a, b), val, 0.01)

    # ------------------------------------------------------------ Fleet & Vehicles
    fl = api("/tta/dashboard/fleet", **P)
    om = group_sql(OWN_MKT, w)
    compare_rows(f"{win} own/market", fl["own_market"], {k: expected_row(r, total) for k, r in om.items()})
    check(f"{win} own+market trips (classified only)", sum(r["trips"] for r in fl["own_market"]),
          sum(r["trips"] for r in om.values()))
    # card drill-downs (Fleet.tsx): total/matched must reconcile with the card
    if "Own" in om:
        o = om["Own"]
        own_tr = one(f"SELECT COUNT({TR}) {FROM} AND {OWN_MKT} = 'Own'", w)
        for key, want in [("analytics.trips", (o["trips"], o["trips"])),
                          ("analytics.otd_pct", (o["ot_n"], o["ot_n"] - int(o["ot_on"] or 0))),
                          ("analytics.avg_transit_hours", (own_tr, own_tr)),
                          ("analytics.vehicles", (o["veh"], o["veh"]))]:
            d = api(f"/drilldown/{key}", own_market="Own", limit=1, **P)
            check(f"{win} Own card drill {key} total/matched", (d["total"], d["matched"]), want)
    vc = {r["k"]: r["n"] for r in sql(f"SELECT {VCAT} k, COUNT(*) n {FROM} GROUP BY 1", w)}
    check(f"{win} vehicle category donut", {r["name"]: r["trips"] for r in fl["vehicle_category"]}, vc)
    dt = group_sql("m.s_tag COLLATE utf8mb4_bin", w)
    check(f"{win} device tag bars (trips, uptime)",
          [(r["name"], r["trips"], r["avg_gps_uptime"]) for r in fl["device_type"]],
          [(k, r["trips"], r2(r["gps"])) for k, r in dt.items()])
    am = group_sql("m.s_asset_make COLLATE utf8mb4_bin", w)
    check(f"{win} asset make bars (trips, OTD)",
          sorted((r["name"], r["trips"], r["otd_pct"]) for r in fl["asset_make"]),
          sorted((k, r["trips"], otd(r["ot_on"], r["ot_n"])) for k, r in am.items()))
    veh = sql(f"""SELECT t.s_asset_id COLLATE utf8mb4_bin v, COUNT(*) trips,
                         SUM(COALESCE(m.i_speed_violation, 0)) viol, AVG(m.d_uptime_pct) gps,
                         COUNT(m.d_uptime_pct) gps_n, SUM(m.d_distance_travelled_km) km,
                         COUNT(DISTINCT {TRANS_KEY}) carriers
                  {FROM} GROUP BY 1""", w)
    vv = {r["v"]: r for r in veh}
    tv = fl["top_violating_vehicles"]
    top15 = sorted(veh, key=lambda r: -r["viol"])[:15]
    check(f"{win} top violating vehicles: alert counts",
          [r["violations"] for r in tv], [int(r["viol"]) for r in top15])
    check(f"{win} top violating vehicles: trips / km rows differing",
          sum(1 for r in tv if r["trips"] != vv[r["vehicle_no"]]["trips"]
              or not eq(r["total_km"], r2(vv[r["vehicle_no"]]["km"]), 0.011)), 0)
    print(f"  INFO {win}: top-15 violators that ran for >1 carrier: "
          f"{sum(1 for r in tv if vv[r['vehicle_no']]['carriers'] > 1)}")
    low = sorted([r for r in veh if r["gps"] is not None and r["gps"] < 80 and r["gps_n"] >= 2],
                 key=lambda r: r["gps"])[:15]
    lg = fl["low_gps_vehicles"]
    check(f"{win} low-GPS vehicles (>=2 uptime readings): rows", len(lg), len(low))
    check(f"{win} low-GPS vehicles: rows differing (vehicle, uptime +-0.01)",
          sum(1 for a, b in zip(lg, low) if a["vehicle_no"] != b["v"]
              or not eq(a["avg_gps_uptime"], b["gps"], 0.011)), 0)
    if lg:
        print(f"  INFO {win}: worst low-GPS vehicle {lg[0]['vehicle_no']} {lg[0]['avg_gps_uptime']}% over "
              f"{vv[lg[0]['vehicle_no']]['gps_n']} readings / {lg[0]['trips']} trips")
    check(f"{win} low-GPS vehicles: every row has >= 2 readings",
          all(vv[r["vehicle_no"]]["gps_n"] >= 2 for r in lg), True)

    ds = api("/tta/dashboard/distribution", metric="gps_uptime", **P)
    up = sorted(float(r["u"]) for r in sql(f"SELECT m.d_uptime_pct u {FROM} AND m.d_uptime_pct IS NOT NULL", w))
    st = ds.get("stats") or {}
    check(f"{win} uptime histogram count", st.get("count"), len(up) or None)
    if up:
        check(f"{win} uptime mean / median", (st["mean"], st["median"]),
              (r2(sum(up) / len(up)), r2(quantile(up, .5))))
        check(f"{win} uptime histogram bins sum", sum(b["count"] for b in ds["histogram"]), len(up))
        last = ds["histogram"][-1]
        check(f"{win} uptime top bin [{last['bin_start']}, {last['bin_end']}]", last["count"],
              sum(1 for u in up if u >= last["bin_start"] - 0.005))

    # ------------------------------------------------------------ consignor scope (one headline)
    gs = api("/tta/dashboard/group", by="transporter", min_trips=1, consignor_id=540, **P)["rows"]
    check(f"{win} scoped consignor 540: league trips", sum(r["trips"] for r in gs),
          one(f"SELECT COUNT(*) {FROM} AND t.i_cnr_id = 540", w))

done()
