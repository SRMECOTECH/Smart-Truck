"""KPI proof: TTA Analytics — Executive Overview, Time & Trends, Distributions,
Data Explorer. Live API vs independent SQL on the raw tables tta_trips +
tta_trip_metrics (the endpoints read those same raw tables through a 60 s
in-process cache, no summary table, so there is nothing to go stale).

Windows: W1 = 2026-08-01..31, W2 = 2026-09-01..30 at the default scope (ZONAL;
scope is exclusive since 2026-10-13, no both-feeds view), plus W2 with
trip_scope=LOCAL. Read-only.

    python scripts/kpi_checks/check_02_analytics_a.py
writes the proof JSON to KPI_OUT (default D:/SANJOY/SmartTruck/kpi_audit3/02_analytics_a.json).
"""
import datetime as dt
import decimal
import json
import os
import sys
import time
import urllib.parse
from collections import defaultdict

import numpy as np
import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _common as C  # noqa: E402

OUT = os.getenv("KPI_OUT", r"D:\SANJOY\SmartTruck\kpi_audit3\02_analytics_a.json")
VARIANTS = [
    ("W1", "default", "2026-08-01", "2026-08-31", {}, " AND t.s_trip_scope = 'ZONAL'"),
    ("W2", "default", "2026-09-01", "2026-09-30", {}, " AND t.s_trip_scope = 'ZONAL'"),
    ("W2", "trip_scope=LOCAL", "2026-09-01", "2026-09-30", {"trip_scope": "LOCAL"},
     " AND t.s_trip_scope = 'LOCAL'"),
]
# detention: a 0 with no gate-out is the feed's "not released yet" placeholder
DET = "(CASE WHEN m.dt_ata_out IS NULL AND m.i_detention_min = 0 THEN NULL ELSE m.i_detention_min END)"
# on-time flag written independently of the service: provider status first,
# then the sign of the delivery delta; NULL = no outcome
OT = ("(CASE WHEN LOWER(m.s_delivery_status) LIKE '%%on time%%' THEN 1 "
      "WHEN LOWER(m.s_delivery_status) LIKE '%%delay%%' THEN 0 "
      "WHEN m.i_delivery_delta_min IS NOT NULL THEN (m.i_delivery_delta_min <= 0) END)")
FROM = ("FROM tta_trips t LEFT JOIN tta_trip_metrics m ON m.i_trip_no = t.i_trip_no "
        "WHERE t.dt_trip_start >= %s AND t.dt_trip_start < %s")

PROOFS = defaultdict(list)
CTX = {}


# ---------------------------------------------------------------- helpers
def norm(v):
    if isinstance(v, decimal.Decimal):
        return int(v) if v == v.to_integral_value() and v.as_tuple().exponent >= 0 else float(v)
    if isinstance(v, (np.floating,)):
        return None if np.isnan(v) else float(v)
    if isinstance(v, (np.integer,)):
        return int(v)
    if isinstance(v, float) and np.isnan(v):
        return None
    if isinstance(v, (dt.date, dt.datetime)):
        return v.isoformat(sep=" ")[:16] if isinstance(v, dt.datetime) else v.isoformat()
    if isinstance(v, dict):
        return {str(k): norm(x) for k, x in v.items()}
    if isinstance(v, (list, tuple)):
        return [norm(x) for x in v]
    return v


def same(a, s, tol):
    if isinstance(a, dict) or isinstance(s, dict):
        return (isinstance(a, dict) and isinstance(s, dict) and a.keys() == s.keys()
                and all(same(a[k], s[k], tol) for k in a))
    if isinstance(a, list) or isinstance(s, list):
        return (isinstance(a, list) and isinstance(s, list) and len(a) == len(s)
                and all(same(x, y, tol) for x, y in zip(a, s)))
    if isinstance(a, (int, float)) and isinstance(s, (int, float)) \
            and not isinstance(a, bool) and not isinstance(s, bool):
        return abs(a - s) <= tol + 1e-9
    return a == s


def fmt(v):
    if v is None:
        return "null"
    if isinstance(v, float):
        return f"{v:.4f}".rstrip("0").rstrip(".")
    if isinstance(v, (dict, list)):
        return json.dumps(v, ensure_ascii=False, default=str)
    return str(v)


def one_line(s):
    return " ".join(str(s).split())


def get(path, **p):
    p = {k: v for k, v in p.items() if v is not None}
    for attempt in range(4):  # the shared backend drops connections under load
        try:
            return f"/api/v1{path}?{urllib.parse.urlencode(p)}", C.api(path, **p)
        except (ConnectionError, OSError):
            if attempt == 3:
                raise
            time.sleep(20)


def run(q, args=()):
    rows = [norm(r) for r in C.sql(q, args)]
    with C._conn.cursor() as cur:
        text = cur.mogrify(q, args)
    return rows, one_line(text)


def prove(kid, win, scope, call, a, sql_text, s, tol=0.0, item=None):
    a, s = norm(a), norm(s)
    ok = same(a, s, tol)
    C._results.append(ok)
    print(f"{'MATCH   ' if ok else 'MISMATCH'} | {kid} {item or ''} {win} {scope} | "
          f"API={fmt(a)[:120]} | SQL={fmt(s)[:120]}")
    rec = {"window": win, "scope": scope}
    if item:
        rec["item"] = item
    rec.update(api_call=call, api_value=fmt(a), sql=one_line(sql_text), sql_value=fmt(s),
               status="MATCH" if ok else "MISMATCH")
    PROOFS[kid].append(rec)


def skew(v):
    """Adjusted Fisher-Pearson sample skewness (what pandas .skew() reports)."""
    n, m = len(v), v.mean()
    s2, s3 = ((v - m) ** 2).sum() / n, ((v - m) ** 3).sum() / n
    return np.sqrt(n * (n - 1)) / (n - 2) * s3 / s2 ** 1.5


def r(v, d):
    return None if v is None else round(float(v), d)


def trailing(periods, values, idx, width):
    """Frontend moving average: mean of the periods present in the trailing
    `width` calendar periods (Overview.tsx:42-49, Trends.tsx:27-44)."""
    out = {}
    for p in periods:
        t = idx(p)
        w = [values[q] for q in periods if t - width < idx(q) <= t]
        out[p] = round(sum(w) / len(w), 2)
    return out


def day_idx(p):
    return dt.date.fromisoformat(p).toordinal()


def week_idx_api(p):  # ISO 'YYYY-Www' -> Monday ordinal / 7
    return dt.date.fromisocalendar(int(p[:4]), int(p[6:]), 1).toordinal() // 7


# metric -> (raw column(s) query, how numpy turns the rows into values)
DIST = {
    "transit_hours": ("m.i_transit_time_min v", "m.i_transit_time_min > 0", lambda d: d["v"] / 60),
    "distance_km": ("m.d_distance_travelled_km v", "m.d_distance_travelled_km IS NOT NULL", lambda d: d["v"]),
    "detention_hours": (f"{DET} v", f"{DET} IS NOT NULL", lambda d: d["v"] / 60),
    "delivery_delta_hours": ("m.i_delivery_delta_min v", "m.i_delivery_delta_min IS NOT NULL",
                             lambda d: d["v"] / 60),
    "avg_speed_kmph": ("m.d_distance_travelled_km km, m.i_moving_time_min mv",
                       "m.d_distance_travelled_km IS NOT NULL AND m.i_moving_time_min > 0",
                       lambda d: (lambda s: s[(s > 1) & (s <= 110)])(d["km"] / (d["mv"] / 60))),
    "plant_vivo_hours": ("m.i_plant_vivo_min v", "m.i_plant_vivo_min IS NOT NULL", lambda d: d["v"] / 60),
    "dispatch_lead_hours": ("TIMESTAMPDIFF(SECOND, t.dt_booking, t.dt_trip_start) v",
                            "t.dt_booking IS NOT NULL AND t.dt_trip_start >= t.dt_booking",
                            lambda d: d["v"] / 3600),
    "gps_uptime": ("m.d_uptime_pct v", "m.d_uptime_pct IS NOT NULL", lambda d: d["v"]),
}
NP_NOTE = {
    "transit_hours": "v/60", "distance_km": "v", "detention_hours": "v/60",
    "delivery_delta_hours": "v/60", "avg_speed_kmph": "km/(mv/60) kept in (1,110]",
    "plant_vivo_hours": "v/60", "dispatch_lead_hours": "v/3600", "gps_uptime": "v",
}


# ---------------------------------------------------------------- one variant
def variant(W, SC, d_from, d_to, extra_p, ext):
    lo = d_from
    hi = (dt.date.fromisoformat(d_to) + dt.timedelta(days=1)).isoformat()
    F = FROM + ext
    A = (lo, hi)
    P = dict(date_from=d_from, date_to=d_to, **extra_p)
    ctx = CTX.setdefault((W, SC), {})

    def agg(key, cols):
        rows, text = run(f"SELECT {cols} {F}", A)
        ctx[key] = rows[0]
        return rows[0], text

    def pv(kid, a, s, text, tol=0.0, item=None, call=None):
        prove(kid, W, SC, call or kcall, a, text, s, tol, item)

    # ---------------- Executive Overview cards + strip
    kcall, k = get("/tta/dashboard/kpis", **P)
    cur, prev = k["current"], k["previous"]

    row, t = agg("trips", "COUNT(*) v, SUM(t.s_trip_scope='ZONAL') zonal, SUM(t.s_trip_scope='LOCAL') local")
    pv("O1", cur.get("trips"), row["v"], t)
    row, t = agg("otd", f"SUM({OT} = 1) on_time, SUM({OT} = 0) late, SUM({OT} IS NOT NULL) known, "
                        f"100 * SUM({OT} = 1) / SUM({OT} IS NOT NULL) v")
    pv("O2", cur.get("otd_pct"), r(row["v"], 4), t, 0.05)
    pv("O16", {"otd": cur.get("otd_pct"),
               "band": None if cur.get("otd_pct") is None else
               ("green" if cur["otd_pct"] >= 95 else "amber" if cur["otd_pct"] >= 0.85 * 95 else "red")},
       {"otd": r(row["v"], 1),
        "band": None if row["v"] is None else
        ("green" if row["v"] >= 95 else "amber" if row["v"] >= 0.85 * 95 else "red")}, t, 0.05)
    pv("O18", None if cur.get("otd_pct") is None else [cur["otd_pct"], round(100 - cur["otd_pct"], 1)],
       None if row["v"] is None else [r(row["v"], 1), r(100 - row["v"], 1)], t, 0.05)
    row, t = agg("transit", "COUNT(CASE WHEN m.i_transit_time_min > 0 THEN 1 END) n, "
                            "AVG(CASE WHEN m.i_transit_time_min > 0 THEN m.i_transit_time_min / 60 END) v")
    pv("O3", cur.get("avg_transit_hours"), r(row["v"], 4), t, 0.05)
    row, t = agg("km", "COUNT(m.d_distance_travelled_km) n, SUM(m.d_distance_travelled_km) v")
    pv("O4", cur.get("total_km"), r(row["v"], 2), t, 0.5)
    row, t = agg("trans", "COUNT(DISTINCT UPPER(TRIM(t.s_trans_name))) v, COUNT(DISTINCT t.s_trans_name) raw_v")
    pv("O5", cur.get("transporters"), row["v"], t)
    row, t = agg("veh", "COUNT(DISTINCT t.s_asset_id) v")
    pv("O6", cur.get("vehicles"), row["v"], t)
    row, t = agg("det", f"COUNT({DET}) n, AVG({DET} / 60) v, "
                        "SUM(m.dt_ata_out IS NULL AND m.i_detention_min = 0) placeholder")
    pv("O7", cur.get("avg_detention_hours"), r(row["v"], 4), t, 0.05)
    row, t = agg("sv", "SUM(m.i_speed_violation) total, COUNT(m.i_speed_violation) n, "
                       "SUM(m.i_speed_violation) / COUNT(m.i_speed_violation) v")
    pv("O8", cur.get("avg_violations_per_trip"), r(row["v"], 4), t, 0.05)
    rows, t = run(f"SELECT m.i_transit_time_min v {F} AND m.i_transit_time_min > 0", A)
    tv = np.array([x["v"] for x in rows], dtype=float) / 60
    ctx["median"] = float(np.median(tv)) if len(tv) else None
    pv("O9", cur.get("median_transit_hours"), r(ctx["median"], 4),
       t + " -- then numpy.median(v/60)", 0.05)
    row, t = agg("late", f"COUNT(CASE WHEN {OT} = 0 THEN m.i_delivery_delta_min END) n, "
                         f"AVG(CASE WHEN {OT} = 0 THEN m.i_delivery_delta_min / 60 END) v")
    pv("O10", cur.get("avg_delay_when_late_hours"), r(row["v"], 4), t, 0.05)
    row, t = agg("vivo", "COUNT(m.i_plant_vivo_min) n, AVG(m.i_plant_vivo_min / 60) v")
    pv("O11", cur.get("avg_plant_vivo_hours"), r(row["v"], 4), t, 0.05)
    row, t = agg("lead", "COUNT(CASE WHEN t.dt_trip_start >= t.dt_booking THEN 1 END) n, "
                         "SUM(t.dt_trip_start = t.dt_booking) zero, "
                         "AVG(CASE WHEN t.dt_trip_start >= t.dt_booking "
                         "THEN TIMESTAMPDIFF(SECOND, t.dt_booking, t.dt_trip_start) / 3600 END) v")
    pv("O12", cur.get("avg_dispatch_lead_hours"), r(row["v"], 4), t, 0.05)
    row, t = agg("up", "COUNT(m.d_uptime_pct) n, AVG(m.d_uptime_pct) v")
    pv("O13", cur.get("avg_gps_uptime"), r(row["v"], 4), t, 0.05)
    row, t = agg("mk", "SUM(LOWER(m.s_service_provider) LIKE '%%market%%' AND LOWER(m.s_service_provider) "
                       "NOT LIKE '%%own%%') market, SUM(LOWER(m.s_service_provider) LIKE '%%own%%') own, "
                       "SUM(TRIM(COALESCE(m.s_service_provider, '')) NOT IN ('', 'none')) known, "
                       "100 * SUM(LOWER(m.s_service_provider) LIKE '%%market%%' AND LOWER(m.s_service_provider) "
                       "NOT LIKE '%%own%%') / NULLIF(SUM(TRIM(COALESCE(m.s_service_provider, '')) NOT IN "
                       "('', 'none')), 0) v")
    pv("O14", cur.get("market_share_pct"), r(row["v"], 4), t, 0.05)

    # drill reconciliation: the drill opened from a tile lists the KPI's denominator
    for kid, key, expect in [("O2", "analytics.otd_pct", ctx["otd"]["known"]),
                             ("O3", "analytics.avg_transit_hours", ctx["transit"]["n"]),
                             ("O8", "analytics.avg_violations_per_trip", ctx["sv"]["n"]),
                             ("O14", "analytics.market_share_pct", ctx["mk"]["known"])]:
        call, d = get(f"/drilldown/{key}", limit=1, **P)
        prove(kid, W, SC, call, d["total"], ctx_text[kid](F, A), expect, item="drill total = KPI denominator")

    if W == "W1" and SC == "default":
        call, ks = get("/tta/dashboard/kpis", consignor_id=540, **P)
        row, t = run(f"SELECT COUNT(*) v {F} AND t.i_cnr_id = %s", A + (540,))
        prove("O1", W, "consignor_id=540", call, ks["current"]["trips"], t, row[0]["v"])

    # ---------------- Overview daily series (O15 volume + 7-day avg, O17 transit vs OTD)
    dcall, ts = get("/tta/dashboard/timeseries", granularity="D", **P)
    ser = ts["series"]
    rows, dtext = run(
        f"SELECT DATE_FORMAT(t.dt_trip_start, '%%Y-%%m-%%d') p, COUNT(*) n, "
        f"100 * SUM({OT} = 1) / SUM({OT} IS NOT NULL) otd, "
        f"AVG(CASE WHEN m.i_transit_time_min > 0 THEN m.i_transit_time_min / 60 END) tr, "
        f"AVG({DET} / 60) det, SUM(m.d_distance_travelled_km) km, "
        f"SUM(m.i_speed_violation) sv, "
        f"AVG(CASE WHEN t.dt_trip_start >= t.dt_booking "
        f"THEN TIMESTAMPDIFF(SECOND, t.dt_booking, t.dt_trip_start) / 3600 END) lead_h "
        f"{F} GROUP BY p ORDER BY p", A)
    daily = {x["p"]: x for x in rows}
    ctx["daily"] = daily
    api_n = {x["period"]: x["trips"] for x in ser}
    sql_n = {p: x["n"] for p, x in daily.items()}
    prove("O15", W, SC, dcall, api_n, dtext, sql_n, item="daily trips (every day)")
    prove("O15", W, SC, dcall, trailing(list(api_n), api_n, day_idx, 7), dtext + " -- then trailing 7 calendar days mean",
          trailing(list(sql_n), sql_n, day_idx, 7), 0.01, item="7-day avg (every day)")
    prove("O17", W, SC, dcall, {x["period"]: x["avg_transit_hours"] for x in ser}, dtext,
          {p: r(x["tr"], 4) for p, x in daily.items()}, 0.01, item="daily avg transit h")
    prove("O17", W, SC, dcall, {x["period"]: x["otd_pct"] for x in ser}, dtext,
          {p: r(x["otd"], 4) for p, x in daily.items()}, 0.05, item="daily OTD %")

    # ---------------- O19 top destinations
    gcall, dest = get("/tta/dashboard/group", by="destination", min_trips=1, **P)
    rows, gtext = run(f"SELECT t.s_dest_node_name name, COUNT(*) n, "
                      f"100 * SUM({OT} = 1) / SUM({OT} IS NOT NULL) otd {F} "
                      f"AND t.s_dest_node_name IS NOT NULL GROUP BY t.s_dest_node_name ORDER BY n DESC, name", A)
    ctx["dest"] = rows
    prove("O19", W, SC, gcall, len(dest["rows"]), gtext + " -- row count", len(rows), item="destination rows")
    prove("O19", W, SC, gcall, {x["name"]: [x["trips"], x["otd_pct"]] for x in dest["rows"][:10]}, gtext,
          {x["name"]: [x["n"], r(x["otd"], 4)] for x in rows[:10]}, 0.05, item="top 10 trips + OTD colour")

    # ---------------- O20 transporter donut (top 10 + Others, shares of all trips)
    tcall, tr = get("/tta/dashboard/group", by="transporter", min_trips=1, **P)
    rows, ttext = run(f"SELECT UPPER(TRIM(t.s_trans_name)) name, COUNT(*) n {F} "
                      f"AND t.s_trans_name IS NOT NULL GROUP BY name ORDER BY n DESC", A)
    ctx["trans_rows"] = rows
    top = [x["trips"] for x in tr["rows"][:10]]
    total = cur.get("trips", 0)
    stop = [x["n"] for x in rows[:10]]
    strips = ctx["trips"]["v"]
    prove("O20", W, SC, tcall, {"rows": len(tr["rows"]), "top10": top, "others": total - sum(top),
                                "top1_share_pct": round(100 * top[0] / total, 1) if top else None},
          ttext, {"rows": len(rows), "top10": stop, "others": strips - sum(stop),
                  "top1_share_pct": r(100 * stop[0] / strips, 4) if stop else None}, 0.05,
          item="slices (trips) + Others")

    # ---------------- O21 funnel
    fcall, fun = get("/tta/dashboard/funnel", **P)
    row, t = agg("fun", "COUNT(t.dt_booking) b, COUNT(t.dt_trip_start) s, COUNT(t.dt_trip_ata) a, "
                        "COUNT(m.dt_ata_out) o, COUNT(t.dt_trip_end) e, COUNT(m.s_delivery_status) st")
    names = ["Booked", "Departed plant", "Arrived at destination", "Unloaded (gate-out)",
             "Trip closed", "Delivery status recorded"]
    prove("O21", W, SC, fcall, {x["stage"]: x["count"] for x in fun["stages"]}, t,
          dict(zip(names, [row[c] for c in ("b", "s", "a", "o", "e", "st")])))

    # ---------------- O22 previous equal-length window
    span = dt.date.fromisoformat(hi) - dt.date.fromisoformat(lo)
    plo = (dt.date.fromisoformat(lo) - span).isoformat()
    prow, ptext = run(f"SELECT COUNT(*) trips, 100 * SUM({OT} = 1) / SUM({OT} IS NOT NULL) otd, "
                      f"100 * SUM(LOWER(m.s_service_provider) LIKE '%%market%%' AND LOWER(m.s_service_provider) "
                      f"NOT LIKE '%%own%%') / NULLIF(SUM(TRIM(COALESCE(m.s_service_provider, '')) NOT IN "
                      f"('', 'none')), 0) market, "
                      f"SUM(m.i_speed_violation) / COUNT(m.i_speed_violation) alerts {F}", (plo, lo))
    prow = prow[0]
    ctx["prev"] = dict(prow, plo=plo)
    prove("O22", W, SC, kcall,
          {"prev_trips": prev.get("trips"), "prev_otd": prev.get("otd_pct"),
           "prev_market": prev.get("market_share_pct"), "prev_alerts": prev.get("avg_violations_per_trip"),
           "delta_trips_pct": k["delta_pct"].get("trips")}, ptext,
          {"prev_trips": prow["trips"], "prev_otd": r(prow["otd"], 4), "prev_market": r(prow["market"], 4),
           "prev_alerts": r(prow["alerts"], 4),
           "delta_trips_pct": r(100 * (strips - prow["trips"]) / prow["trips"], 4) if prow["trips"] else None},
          0.05, item=f"previous window [{plo}, {lo})")

    # ---------------- Time & Trends: D / W / M series
    def grouped(fmt_):
        return run(
            f"SELECT DATE_FORMAT(t.dt_trip_start, '{fmt_}') p, COUNT(*) n, "
            f"100 * SUM({OT} = 1) / SUM({OT} IS NOT NULL) otd, "
            f"AVG(CASE WHEN m.i_transit_time_min > 0 THEN m.i_transit_time_min / 60 END) tr, "
            f"AVG({DET} / 60) det, SUM(m.d_distance_travelled_km) km, "
            f"SUM(m.i_speed_violation) sv, COALESCE(SUM(m.i_speed_violation), 0) sv0, "
            f"AVG(CASE WHEN t.dt_trip_start >= t.dt_booking "
            f"THEN TIMESTAMPDIFF(SECOND, t.dt_booking, t.dt_trip_start) / 3600 END) lead_h, "
            f"MIN(DATE(t.dt_trip_start) - INTERVAL WEEKDAY(t.dt_trip_start) DAY) monday "
            f"{F} GROUP BY p ORDER BY p", A)

    G = {"D": grouped("%%Y-%%m-%%d"), "W": grouped("%%x-W%%v"), "M": grouped("%%Y-%%m")}
    S = {}
    for g in ("D", "W", "M"):
        S[g] = get("/tta/dashboard/timeseries", granularity=g, **P)
    ctx["W"] = G["W"][0]
    for g in ("D", "W", "M"):
        call, s = S[g]
        rows, text = G[g]
        sr = s["series"]
        prove("T1", W, SC, call, {x["period"]: x["trips"] for x in sr}, text,
              {x["p"]: x["n"] for x in rows}, item=f"{g} trips per period")
        if g in ("D", "W"):
            an = {x["period"]: x["trips"] for x in sr}
            sn = {x["p"]: x["n"] for x in rows}
            mon = {x["p"]: x["monday"] for x in rows}
            sidx = day_idx if g == "D" else (lambda p: dt.date.fromisoformat(mon[p]).toordinal() // 7)
            prove("T1", W, SC, call, trailing(list(an), an, day_idx if g == "D" else week_idx_api, 3),
                  text + " -- then mean over periods present in the trailing 3 calendar periods (week = its Monday)",
                  trailing(list(sn), sn, sidx, 3), 0.01, item=f"{g} 3-period avg")
            for kid, akey, skey, tol in [("T2", "otd_pct", "otd", 0.05),
                                         ("T3", "avg_transit_hours", "tr", 0.01),
                                         ("T3", "avg_detention_hours", "det", 0.01),
                                         ("T4", "avg_dispatch_lead_hours", "lead_h", 0.01),
                                         ("T5", "total_km", "km", 0.01),
                                         ("T6", "speed_violations", "sv", 0)]:
                prove(kid, W, SC, call, {x["period"]: x[akey] for x in sr}, text,
                      {x["p"]: r(x[skey], 4) for x in rows}, tol, item=f"{g} {akey}")
        prove("T6", W, SC, call, sum(x["speed_violations"] for x in sr), text + " -- SUM(sv) over periods",
              sum(x["sv0"] for x in rows), item=f"{g} total violations (NULL as 0)")

    # ---------------- Distributions
    for i, metric in enumerate(DIST, start=1):
        cols, cond, conv = DIST[metric]
        call, dist = get("/tta/dashboard/distribution", metric=metric, **P)
        rows, text = run(f"SELECT {cols} {F} AND {cond}", A)
        d = pd.DataFrame(rows, columns=[c.split()[-1] for c in cols.split(", ")]).astype(float)
        v = np.asarray(conv(d), dtype=float) if len(d) else np.array([])
        v = v[~np.isnan(v)]
        text = text + f" -- then numpy on {NP_NOTE[metric]}: mean, median, std(ddof=1), percentile(linear), adjusted Fisher-Pearson skew"
        st = dist["stats"]
        keys = ["count", "mean", "median", "std", "p10", "p90", "p95", "skew"]
        if len(v):
            sv_ = {"count": len(v), "mean": v.mean(), "median": np.median(v), "std": v.std(ddof=1),
                   "p10": np.percentile(v, 10), "p90": np.percentile(v, 90), "p95": np.percentile(v, 95),
                   "skew": skew(v)}
            sv_ = {k_: r(x, 4) if k_ != "count" else x for k_, x in sv_.items()}
        else:
            sv_ = {}
        ctx[f"dist_{metric}"] = sv_
        prove(f"D{i}", W, SC, call, {k_: st[k_] for k_ in keys} if st else {}, text, sv_, 0.01,
              item="8 stat tiles")
        nb = min(40, max(int(len(v) ** 0.5) + 1, 5)) if len(v) else 0
        prove("D9", W, SC, call, {"bins": len(dist["histogram"]), "sum": sum(b["count"] for b in dist["histogram"])},
              text, {"bins": nb, "sum": len(v)}, item=f"{metric} histogram")
        prove("D10", W, SC, call,
              [dist["ecdf"][-1]["value"], dist["ecdf"][-1]["pct"], len(dist["ecdf"])] if dist["ecdf"] else [],
              text, [r(v.max(), 2), 100.0, min(len(v), 300)] if len(v) else [], 0.005,
              item=f"{metric} ECDF last point + points")

    # box plot, transit hours by transporter, top 10
    call, box = get("/tta/dashboard/boxplot", group_by="transporter", metric="transit_hours", top=10, **P)
    rows, text = run(f"SELECT UPPER(TRIM(t.s_trans_name)) g, m.i_transit_time_min v {F} "
                     f"AND m.i_transit_time_min > 0 AND t.s_trans_name IS NOT NULL", A)
    bd = pd.DataFrame(rows, columns=["g", "v"])
    bd["v"] = bd["v"].astype(float) / 60
    exp = {}
    for g_, n_ in bd["g"].value_counts().head(10).items():
        x = bd.loc[bd["g"] == g_, "v"].to_numpy()
        exp[g_] = [int(n_), r(np.percentile(x, 25), 4), r(np.median(x), 4), r(np.percentile(x, 75), 4)]
    ctx["box"] = exp
    prove("D11", W, SC, call, {b["group"].strip().upper(): [b["count"], b["q1"], b["median"], b["q3"]]
                               for b in box["groups"]},
          text + " -- then per group numpy percentile 25/50/75 of v/60, top 10 by count", exp, 0.01,
          item="top 10 groups n, q1, median, q3")

    # anomaly table
    call, out = get("/tta/dashboard/outliers", z=3, **P)
    rows, text = run(f"SELECT t.i_trip_no id, t.s_trip_scope sc, t.s_dest_node_name dest, "
                     f"m.i_transit_time_min v {F} AND m.i_transit_time_min > 0 AND t.s_dest_node_name IS NOT NULL", A)
    ad = pd.DataFrame(rows, columns=["id", "sc", "dest", "v"])
    ad["v"] = ad["v"].astype(float) / 60
    gg = ad.groupby(["sc", "dest"])["v"]
    z = ((ad["v"] - gg.transform("mean")) / gg.transform("std").replace(0, np.nan)).round(2)
    fl = ad[(gg.transform("count") >= 8) & (z.abs() >= 3)].assign(z=z)
    fl = fl.reindex(fl["z"].abs().sort_values(ascending=False).index)
    ctx["anom"] = {"n": len(fl), "top": int(fl.iloc[0]["id"]) if len(fl) else None,
                   "top_z": float(fl.iloc[0]["z"]) if len(fl) else None}
    prove("D12", W, SC, call,
          {"rows": len(out["rows"]), "top_trip": out["rows"][0]["trip_id"] if out["rows"] else None,
           "trip_ids": sorted(x["trip_id"] for x in out["rows"])},
          text + " -- then pandas: z=(v/60-mean)/std per (scope, destination) with n>=8, keep |z|>=3, top 200 by |z|",
          {"rows": min(len(fl), 200), "top_trip": ctx["anom"]["top"],
           "trip_ids": sorted(int(x) for x in fl["id"].head(200))}, item="flagged trips")

    # ---------------- Data Explorer
    call, rec = get("/tta/dashboard/records", limit=500, **P)
    row, t = run(f"SELECT COUNT(*) total, LEAST(COUNT(*), 500) returned {F}", A)
    prove("E1", W, SC, call, {"total": rec["total"], "returned": rec["returned"]}, t, row[0])
    rows, t = run(f"SELECT t.i_trip_no id, t.dt_trip_start d, m.i_speed_violation sv {F} "
                  f"ORDER BY t.dt_trip_start DESC LIMIT 500", A)
    ctx["rec"] = {"first": rows[0]["d"], "last": rows[-1]["d"]}
    prove("E2", W, SC, call, {"first_dept": rec["rows"][0]["dept_dt"], "row500_dept": rec["rows"][-1]["dept_dt"]},
          t, {"first_dept": rows[0]["d"], "row500_dept": rows[-1]["d"]}, item="newest-first bounds")
    nosv = {x["id"] for x in rows if x["sv"] is None}
    prove("E2", W, SC, call, sorted({x["speed_violations"] for x in rec["rows"] if x["trip_id"] in nosv}, key=str),
          t + " -- Alerts value for trips whose i_speed_violation IS NULL",
          [None] if nosv else [], item="Alerts column on trips with no telemetry")


def _drill_sql(cond_col):
    return lambda F, A: run(f"SELECT COUNT(*) v {F} AND {cond_col}", A)[1]


ctx_text = {
    "O2": _drill_sql(f"{OT} IS NOT NULL"),
    "O3": _drill_sql("m.i_transit_time_min > 0"),
    "O8": _drill_sql("m.i_speed_violation IS NOT NULL"),
    "O14": _drill_sql("TRIM(COALESCE(m.s_service_provider, '')) NOT IN ('', 'none')"),
}

for v_ in VARIANTS:
    variant(*v_)

# ================================================================ catalogue
c1, c2 = CTX[("W1", "default")], CTX[("W2", "default")]
cl = CTX[("W2", "trip_scope=LOCAL")]
S_API = "backend/app/api/tta_dashboard.py"
S_SVC = "backend/app/services/tta_dashboard.py"
KP = f"GET /tta/dashboard/kpis -> {S_API}:87 -> {S_SVC}:357 (_kpi_block :330)"
TS = f"GET /tta/dashboard/timeseries -> {S_API}:93 -> {S_SVC}:385"
DS = f"GET /tta/dashboard/distribution -> {S_API}:153 -> {S_SVC}:539"
MIX = ("Default view is ZONAL only; switch Trip scope to LOCAL for the local feed, which has no outcome, km, detention, "
       "uptime, telemetry or own/market, so read the number with the Trip scope filter.")


def f1(v, d=1):
    return "null" if v is None else f"{v:.{d}f}"


M = [
    ("O1", "Executive Overview", "Total Trips", "Card", "How many trips departed in the window.",
     f"COUNT(*) of tta_trips with dt_trip_start in window = {c1['trips']['v']}", KP,
     [["W1 trips (ZONAL / LOCAL)", f"{c1['trips']['v']} ({c1['trips']['zonal']} / {c1['trips']['local']})"],
      ["W2 trips (ZONAL / LOCAL)", f"{c2['trips']['v']} ({c2['trips']['zonal']} / {c2['trips']['local']})"]],
     "OK", f"ZONAL trips dispatched (default scope). W2 LOCAL has {cl['trips']['v']} trips of its own, shown only with Trip scope = LOCAL."),
    ("O2", "Executive Overview", "On-time Delivery %", "Card", "Share of delivered trips that arrived on time.",
     f"on time / trips with an outcome x 100 = {c1['otd']['on_time']} / {c1['otd']['known']} x 100 = {f1(c1['otd']['v'])}",
     KP + "; line :341 (_otd :312, is_on_time :199-205)",
     [["W1 trips with an outcome", str(c1['otd']['known'])], ["of which on time", str(c1['otd']['on_time'])],
      ["W2 trips with an outcome", str(c2['otd']['known'])], ["of which on time", str(c2['otd']['on_time'])]],
     "OK - denominator is trips with a delivery status (else delta sign); LOCAL trips never have one, so LOCAL = null.",
     "About 88 of 100 ZONAL deliveries are on time, under the 95% target. LOCAL scope shows no value by design."),
    ("O3", "Executive Overview", "Avg Transit", "Card", "Average dispatch-to-arrival hours.",
     f"AVG(i_transit_time_min/60 where > 0) over {c1['transit']['n']} trips = {f1(c1['transit']['v'])} h",
     KP + "; line :342 (0 = force-closed -> missing :156-157)",
     [["W1 trips with transit > 0", str(c1['transit']['n'])], ["W2 trips with transit > 0", str(c2['transit']['n'])],
      ["W2 LOCAL avg transit h", f1(cl['transit']['v'], 2)]],
     "OK - ZONAL only by default; W2 LOCAL is " + f1(cl['transit']['v']) + " h, a different kind of journey.",
     MIX),
    ("O4", "Executive Overview", "Total Distance", "Card", "Kilometres covered.",
     f"SUM(d_distance_travelled_km) over {c1['km']['n']} trips = {f1(c1['km']['v'], 2)} km (shown rounded)",
     KP + "; line :339",
     [["W1 trips reporting km", str(c1['km']['n'])], ["W2 trips reporting km", str(c2['km']['n'])],
      ["W2 LOCAL trips reporting km", str(cl['km']['n'])]],
     "OK - null (not 0) when no trip reports km.", "ZONAL km only; LOCAL trips carry no distance."),
    ("O5", "Executive Overview", "Active Transporters", "Card", "Distinct carriers in the window.",
     f"COUNT(DISTINCT UPPER(TRIM(s_trans_name))) = {c1['trans']['v']}",
     KP + "; line :336 (case fold :187-190)",
     [["W1 distinct names (case/space folded)", str(c1['trans']['v'])],
      ["W2 distinct names (case/space folded)", str(c2['trans']['v'])]],
     "Overstated: punctuation variants of one carrier ('M/s Manorath Services Private Ltd.' / 'MANORATH SERVICES PRIVATE LTD.') still count twice (F5).",
     "Number of carrier names used; real carriers are about 5 fewer until an alias map exists."),
    ("O6", "Executive Overview", "Unique Vehicles", "Card", "Distinct vehicles that ran trips.",
     f"COUNT(DISTINCT s_asset_id) = {c1['veh']['v']}", KP + "; line :337",
     [["W1 vehicles", str(c1['veh']['v'])], ["W2 vehicles", str(c2['veh']['v'])]], "OK",
     "Size of the fleet that moved in the window."),
    ("O7", "Executive Overview", "Avg Detention", "Card", "Average hours trucks are held for loading/unloading.",
     f"AVG(i_detention_min/60, 0 with no gate-out = missing) over {c1['det']['n']} trips = {f1(c1['det']['v'])} h", KP + "; line :345 (no gate-out placeholder :158-161)",
     [["W1 trips with detention", str(c1['det']['n'])], ["W1 0-min placeholders dropped (no gate-out)", str(c1['det']['placeholder'])],
      ["W2 trips with detention", str(c2['det']['n'])], ["W2 0-min placeholders dropped (no gate-out)", str(c2['det']['placeholder'])]],
     f"OK, but skewed: medians are {f1(c1['dist_detention_hours'].get('median'))} h (W1) and "
     f"{f1(c2['dist_detention_hours'].get('median'))} h (W2).",
     "ZONAL only. A few very long holds pull the mean far above the typical wait."),
    ("O8", "Executive Overview", "Speed Alerts / Trip", "Card", "Speed violations per trip that reports telemetry.",
     f"SUM(i_speed_violation) / trips reporting it = {c1['sv']['total']} / {c1['sv']['n']} = {f1(c1['sv']['v'])}",
     KP + "; line :349 (has_violation_data :179-180)",
     [["W1 violations / reporting trips", f"{c1['sv']['total']} / {c1['sv']['n']}"],
      ["W2 violations / reporting trips", f"{c2['sv']['total']} / {c2['sv']['n']}"]],
     "OK - LOCAL trips (no telemetry) are excluded from the denominator.",
     "Violations are telemetry pings, so the per-trip number is large."),
    ("O9", "Executive Overview", "Median transit", "Card (secondary strip)", "Typical journey time, robust to outliers.",
     f"median of {c1['transit']['n']} transit values (h, > 0) = {f1(c1['median'], 3)} -> {f1(c1['median'])}",
     KP + "; line :343",
     [["W1 values", str(c1['transit']['n'])], ["W2 values", str(c2['transit']['n'])],
      ["W2 LOCAL median h", f1(cl['median'], 2)]],
     "OK; one feed at a time.", MIX),
    ("O10", "Executive Overview", "Avg delay when late", "Card (secondary strip)", "Size of the delay on late trips.",
     f"AVG(i_delivery_delta_min/60) over {c1['late']['n']} late trips = {f1(c1['late']['v'])} h", KP + "; line :344 (late set :333)",
     [["W1 late trips with a delta", str(c1['late']['n'])], ["W2 late trips with a delta", str(c2['late']['n'])]],
     "OK. The eye text says ata - eta; the code uses the provider delta.", "A late ZONAL trip is about 19-21 h late on average."),
    ("O11", "Executive Overview", "Plant vivo", "Card (secondary strip)", "Average in-plant dwell hours.",
     f"AVG(i_plant_vivo_min/60) over {c1['vivo']['n']} trips = {f1(c1['vivo']['v'])} h", KP + "; line :346",
     [["W1 trips with vivo", str(c1['vivo']['n'])], ["W2 trips with vivo", str(c2['vivo']['n'])],
      ["W2 LOCAL avg vivo h", f1(cl['vivo']['v'], 2)]],
     "OK; one feed at a time.", "Hours trucks spend inside the plant; LOCAL turns faster."),
    ("O12", "Executive Overview", "Dispatch lead", "Card (secondary strip)", "Average booking-to-dispatch hours.",
     f"AVG(dt_trip_start - dt_booking, negatives dropped) over {c1['lead']['n']} trips = {f1(c1['lead']['v'])} h",
     KP + "; line :347 (negatives -> missing :170,173)",
     [["W1 trips with lead >= 0", str(c1['lead']['n'])], ["W1 booking == start", str(c1['lead']['zero'])],
      ["W2 trips with lead >= 0", str(c2['lead']['n'])], ["W2 booking == start", str(c2['lead']['zero'])]],
     f"Biased low: booking time equals start time on {c1['lead']['zero']} (W1) / {c2['lead']['zero']} (W2) trips.",
     "Read as a lower bound on booking-to-gate time."),
    ("O13", "Executive Overview", "GPS uptime", "Card (secondary strip)", "Tracking coverage quality.",
     f"AVG(d_uptime_pct) over {c1['up']['n']} trips = {f1(c1['up']['v'])} %", KP + "; line :350",
     [["W1 trips with uptime", str(c1['up']['n'])], ["W2 trips with uptime", str(c2['up']['n'])]],
     "OK (simple mean of per-trip percentages).", "ZONAL trucks are tracked 96-98% of the journey; LOCAL reports none."),
    ("O14", "Executive Overview", "Market share", "Card (secondary strip)", "Share of trips run on hired vehicles.",
     f"Market / (Market + Own) = {c1['mk']['market']} / {(c1['mk']['market'] or 0) + (c1['mk']['own'] or 0)} = {f1(c1['mk']['v'])} %",
     KP + "; line :353 (_own_market :124)",
     [["W1 market / own", f"{c1['mk']['market']} / {c1['mk']['own']}"],
      ["W2 market / own", f"{c2['mk']['market']} / {c2['mk']['own']}"]],
     "OK - denominator is trips with own/market known.", "About 95% of ZONAL trips run on hired trucks."),
    ("O15", "Executive Overview", "Daily Dispatch Volume (+ 7-day avg)", "Area + dashed line",
     "Daily trip count and its trend.",
     f"COUNT(*) per DATE(dt_trip_start) over {len(c1['daily'])} days (sum {c1['trips']['v']}); 7-day avg = mean of the days present in the trailing 7 calendar days",
     f"{TS} ; 7-day avg frontend/src/pages/analytics/Overview.tsx:42-49",
     [["W1 days with trips", str(len(c1['daily']))], ["W2 days with trips", str(len(c2['daily']))]],
     "OK. Days without rows are missing data, not zero dispatch; the average is over days present.",
     "ZONAL has no trips Aug 12-29 and Sep 1-19 (feed coverage), so those days are absent, not zero."),
    ("O16", "Executive Overview", "OTD vs Target", "Gauge", "OTD against the 95% target.",
     f"needle = {f1(c1['otd']['v'])}; amber band 80.75-95 (0.85 x target)",
     "same /kpis payload -> frontend/src/pages/analytics/Overview.tsx:109-112, components/charts/GaugeChart.tsx:26-48",
     [["target", "95"], ["W1 OTD", f1(c1['otd']['v'])], ["W2 OTD", f1(c2['otd']['v'])]], "OK",
     "OTD is 6-7 points under target in both months."),
    ("O17", "Executive Overview", "Transit Time vs On-time Performance", "Dual-axis line",
     "Daily avg transit (left) vs daily OTD % (right).", "per day AVG(transit h > 0) and on-time / known x 100",
     TS + " (D) -> Overview.tsx:116-122", [["W1 days", str(len(c1['daily']))], ["W2 days", str(len(c2['daily']))]],
     "OK; ZONAL only by default. LOCAL scope has no OTD (null line).",
     "Filter by Trip scope before reading a trend."),
    ("O18", "Executive Overview", "Delivery Status Split", "Donut", "On-time vs delayed share.",
     f"[otd, 100 - otd] = [{f1(c1['otd']['v'])}, {f1(100 - c1['otd']['v'])}]",
     "same /kpis payload -> Overview.tsx:50-53,124-128",
     [["W1 on time / late", f"{c1['otd']['on_time']} / {c1['otd']['late']}"],
      ["W2 on time / late", f"{c2['otd']['on_time']} / {c2['otd']['late']}"]],
     "OK; covers only trips with an outcome.", "Same as OTD, drawn as a split."),
    ("O19", "Executive Overview", "Top 10 Destinations", "Horizontal bar coloured by OTD",
     "Busiest destinations and their OTD.",
     f"GROUP BY s_dest_node_name -> COUNT, OTD; top 10 by trips; #1 {c1['dest'][0]['name']} {c1['dest'][0]['n']} trips",
     f"GET /tta/dashboard/group?by=destination -> {S_API}:101 -> {S_SVC}:402-447",
     [["W1 destinations", str(len(c1['dest']))], ["W2 destinations", str(len(c2['dest']))]],
     "OK; one feed at a time. Under LOCAL scope the bars have no OTD colour (no outcome).",
     "Read the colour only where the destination has a fair number of ZONAL trips."),
    ("O20", "Executive Overview", "Volume Share - Top 10 Transporters", "Donut", "Carrier concentration.",
     f"top-10 slices + Others = trips - top-10 sum; #1 = {c1['trans_rows'][0]['n']} / {c1['trips']['v']}",
     f"GET /tta/dashboard/group?by=transporter -> {S_SVC}:402-447 ; slices Overview.tsx:137-147",
     [["W1 top-10 trips", str(sum(x['n'] for x in c1['trans_rows'][:10]))],
      ["W2 top-10 trips", str(sum(x['n'] for x in c2['trans_rows'][:10]))]],
     "OK; punctuation variants of a carrier still split its slice (F5).", "The biggest carrier moves about 10% of trips."),
    ("O21", "Executive Overview", "Trip Lifecycle Funnel", "Funnel stages", "How many trips record each milestone.",
     "COUNT(non-null) of dt_booking, dt_trip_start, dt_trip_ata, m.dt_ata_out, dt_trip_end, s_delivery_status = "
     + " / ".join(str(c1['fun'][c]) for c in ('b', 's', 'a', 'o', 'e', 'st')),
     f"GET /tta/dashboard/funnel -> {S_API}:117 -> {S_SVC}:642",
     [["W1 stages", " / ".join(str(c1['fun'][c]) for c in ('b', 's', 'a', 'o', 'e', 'st'))],
      ["W2 stages", " / ".join(str(c2['fun'][c]) for c in ('b', 's', 'a', 'o', 'e', 'st'))]],
     "Not a strict funnel: 'Trip closed' exceeds 'Arrived' in both months.",
     "Missing arrivals are tracking gaps, not lost trucks."),
    ("O22", "Executive Overview", "Previous-period comparison (previous / delta_pct)",
     "API block (used by MCP tta_dashboard_kpis, not drawn on Overview)",
     "Same KPIs for the equal-length window just before, and % change.",
     f"previous = [{c1['prev']['plo']}, 2026-08-01): trips {c1['prev']['trips']}; delta = ({c1['trips']['v']} - {c1['prev']['trips']}) / {c1['prev']['trips']} x 100",
     KP + "; previous window :361-372",
     [["W1 previous trips", str(c1['prev']['trips'])], ["W2 previous trips (Aug 2-31)", str(c2['prev']['trips'])]],
     "Equal-length, not calendar month; delta_pct is relative change even for percentages.",
     "Both deltas are dominated by ZONAL feed coverage gaps, not operations."),
    ("T1", "Time & Trends", "Trip Volume (Daily / Weekly / Monthly) + 3-period avg", "Bar + dashed line",
     "Dispatch pulse per period.",
     f"COUNT(*) per period (ISO week for W); 3-period avg = mean of periods present in the trailing 3 calendar periods; W1 weeks "
     + ", ".join(f"{x['p']} {x['n']}" for x in c1['W']),
     f"{TS} -> frontend/src/pages/analytics/Trends.tsx:24-44,68-74",
     [["W1 weeks", ", ".join(f"{x['p']}={x['n']}" for x in c1['W'])],
      ["W2 weeks", ", ".join(f"{x['p']}={x['n']}" for x in c2['W'])]],
     "OK; edge weeks are partial (W1's first and last ISO weeks hold 2 and 1 days).", "Volume per period."),
    ("T2", "Time & Trends", "On-time Delivery % Trend", "Line with 95% reference", "OTD per period.",
     "on time / trips with an outcome x 100 per period", TS + " -> Trends.tsx:76-81",
     [["W1 weeks", str(len(c1['W']))], ["W2 weeks", str(len(c2['W']))]],
     "OK; null on LOCAL-only periods. Single days with few trips are noisy.", "OTD per period, ZONAL trips only."),
    ("T3", "Time & Trends", "Transit & Detention Hours", "Area + line", "Journey and waiting time per period.",
     "AVG(transit h > 0), AVG(detention h) per period", TS + " -> Trends.tsx:83-89",
     [["W1 weeks", str(len(c1['W']))], ["W2 weeks", str(len(c2['W']))]],
     "OK; one feed at a time.", "Detention exists for ZONAL only."),
    ("T4", "Time & Trends", "Dispatch Lead Time", "Line", "Booking-to-dispatch hours per period.",
     "AVG(start - booking), negatives dropped, per period", TS + " -> Trends.tsx:91-96",
     [["W1 weeks", str(len(c1['W']))], ["W2 weeks", str(len(c2['W']))]],
     "Biased low by booking == start rows (see Dispatch lead).", "Lower bound on booking-to-gate time."),
    ("T5", "Time & Trends", "Distance Covered", "Area", "Total km per period.",
     "SUM(d_distance_travelled_km) per period, null when no trip reports km", TS + " -> Trends.tsx:98-103",
     [["W1 weeks", str(len(c1['W']))], ["W2 weeks", str(len(c2['W']))]], "OK (null, not 0, on LOCAL-only periods).",
     "ZONAL km per period."),
    ("T6", "Time & Trends", "Speed Violations", "Bar", "Violation events per period.",
     "SUM(i_speed_violation) per period", TS + f" -> Trends.tsx:105-110 ; zero-fill {S_SVC}:181",
     [["W1 weeks", ", ".join(f"{x['p']}={x['sv']}" for x in c1['W'])],
      ["W2 weeks", ", ".join(f"{x['p']}={x['sv']}" for x in c2['W'])]],
     "Periods with no telemetry at all (LOCAL-only days/weeks) plot 0 instead of no data (F3). Totals are right.",
     "A 0 on a LOCAL-only period means no data, not safe driving."),
]
DMETA = {
    "transit_hours": ("Transit hours", "P95 is the promise-safe value.", "OK"),
    "distance_km": ("Distance (km)", "ZONAL only; long-haul tail.", "0-km trips are kept as real values (likely bad telemetry)."),
    "detention_hours": ("Detention hours", "Half of released ZONAL trucks wait under about 5 h; a long tail inflates the mean. Trips not yet released (0 min, no gate-out) are excluded.", "OK"),
    "delivery_delta_hours": ("Delivery delta (h, +late)", "Median trip arrives about a day before ETA, so ETAs are padded.",
                             f"Tile drill opens the OTD population ({c1['otd']['known']}) not the delta population ({c1['dist_delivery_delta_hours'].get('count')}) in W1 (F4)."),
    "avg_speed_kmph": ("Avg speed (km/h)", "Typical moving speed 30-37 km/h.", "A few averages above 80 km/h pass the 110 cap."),
    "plant_vivo_hours": ("Plant vivo hours", "In-plant dwell spread.", "OK"),
    "dispatch_lead_hours": ("Dispatch lead hours", "Use P90 rather than the median while booking times copy start times.",
                            "Median is pulled to 0 by booking == start rows."),
    "gps_uptime": ("GPS uptime %", "For uptime the useful tail is P10, not P95.", "OK"),
}
for i, (mkey, (lab, note, stats)) in enumerate(DMETA.items(), start=1):
    s1 = c1[f"dist_{mkey}"]
    M.append((f"D{i}", "Distributions", f"Stats tiles - {lab}", "8 stat tiles (Count, Mean, Median, Std dev, P10, P90, P95, Skew)",
              f"Shape of the {lab} distribution.",
              "W1 " + ", ".join(f"{k_} {s1[k_]}" for k_ in s1) if s1 else "no values",
              f"{DS}; stats :546-551 -> frontend/src/pages/analytics/Distributions.tsx:63-80",
              [["W1 values", str(s1.get("count", 0))], ["W2 values", str(c2[f'dist_{mkey}'].get('count', 0))],
               ["W2 LOCAL values", str(cl[f'dist_{mkey}'].get('count', 0))]], stats, note))
M += [
    ("D9", "Distributions", "Histogram", "Histogram with mean/median markers", "Frequency of values for the selected metric.",
     "np.histogram(values, bins = min(40, max(int(sqrt(n))+1, 5))); bin counts sum to n",
     f"{DS}; bins :553-556 -> Distributions.tsx:83-88", [["metrics checked", "8 per window"]], "OK",
     "Where most trips sit and how long the tail is."),
    ("D10", "Distributions", "Cumulative Distribution (ECDF)", "Step line with P95 marker",
     "Share of trips at or below each value.", "sorted values, <= 300 evenly spaced points, pct = (i+1)/n x 100; last point = max at 100%",
     f"{DS}; ECDF :557-562 -> Distributions.tsx:89-95", [["metrics checked", "8 per window"]], "OK",
     "Read across at 95% for the promise-safe value."),
    ("D11", "Distributions", "Spread by Transporter (box plot)", "Box plot, top 10 groups",
     "Compare centre and spread across carriers.",
     "per transporter (case-folded) quartiles 25/50/75 (linear) of transit h; top 10 by non-null count",
     f"GET /tta/dashboard/boxplot -> {S_API}:162 -> {S_SVC}:565 -> Distributions.tsx:97-106",
     [["W1 #1 group", f"{next(iter(c1['box']))} n={next(iter(c1['box'].values()))[0]}"],
      ["W2 #1 group", f"{next(iter(c2['box']))} n={next(iter(c2['box'].values()))[0]}"]],
     "OK; punctuation variants of a carrier are separate boxes (F5).", "Narrow boxes = predictable carriers."),
    ("D12", "Distributions", "Automated Anomaly Detection", "Table",
     "Trips whose transit is far from the norm for their feed + destination.",
     f"z = (transit - mean) / std per (trip scope, destination), n >= 8, |z| >= 3, top 200 by |z| -> {c1['anom']['n']} rows, top trip {c1['anom']['top']} (z {c1['anom']['top_z']})",
     f"GET /tta/dashboard/outliers -> {S_API}:182 -> {S_SVC}:592-611 -> Distributions.tsx:108-145",
     [["W1 flagged", str(c1['anom']['n'])], ["W2 flagged", str(c2['anom']['n'])], ["W2 LOCAL flagged", str(cl['anom']['n'])]],
     "OK - baseline is per feed since the 2026-10-01 fix.", "Each row is a trip to question (breakdown, diversion, bad data)."),
    ("E1", "Data Explorer", "Filtered trip count ('showing N of M filtered trips')", "Header counter",
     "How many trips match the filter bar.", f"total = COUNT(*) = {c1['trips']['v']}; returned = min(500, total)",
     f"GET /tta/dashboard/records?limit=500 -> {S_API}:190 -> {S_SVC}:690 -> frontend/src/pages/analytics/Explorer.tsx:19,51-52",
     [["W1 total", str(c1['trips']['v'])], ["W2 total", str(c2['trips']['v'])]],
     "OK. After a quick-search, N counts matches inside the loaded rows only.", "M is the true filtered total."),
    ("E2", "Data Explorer", "Trip records table", "Table (newest first, cap 5000)", "Raw filtered rows for inspection/export.",
     f"ORDER BY dt_trip_start DESC LIMIT 500: first {c1['rec']['first']}, 500th {c1['rec']['last']}",
     f"{S_SVC}:690-698 (RECORD_COLS :677)", [["W1 first / 500th dept", f"{c1['rec']['first']} / {c1['rec']['last']}"]],
     "Order and bounds OK; the Alerts column shows 0 for trips with no telemetry (F3).",
     "Row-level view behind every tile above."),
]

kpis = []
for kid, tab, name, chart, obj, formula, src, up, stats, note in M:
    proofs = PROOFS[kid]
    bad = [p for p in proofs if p["status"] != "MATCH"]
    kpis.append({"id": kid, "menu": "TTA Analytics", "tab": tab, "kpi": name, "chart": chart, "objective": obj,
                 "formula": formula, "source": src, "upstream": up, "proofs": proofs, "stats": stats,
                 "verdict": "MISMATCH" if bad else "PROVEN", "note": note})

findings = [
    {"id": "F3", "kpi": "Time & Trends > Speed Violations; Data Explorer > Alerts column",
     "evidence": "Periods and trips with no telemetry (all LOCAL) come back as 0; raw SUM/value is NULL. "
                 "Under trip_scope=LOCAL every W2 day and week is API 0 vs SQL NULL and the Explorer Alerts column shows 0; ZONAL (default) matches. Totals match.",
     "root_cause": f"{S_SVC}:181 df['speed_violations'] = _sv.fillna(0).astype(int); timeseries :396 sums it",
     "fix": "In timeseries (and group/_kpi_block sums) return None for a period where has_violation_data is all False, "
            "e.g. speed_violations=('speed_violations', lambda s: s.sum() if df.loc[s.index, 'has_violation_data'].any() else None); "
            "in records() blank the value where has_violation_data is False. Charts already skip null; check MCP consumers accept null.",
     "needs": "code"},
    {"id": "F4", "kpi": "Distributions > Delivery delta tiles (drill)",
     "evidence": f"W1 tile Count {c1['dist_delivery_delta_hours'].get('count')} vs drill analytics.otd_pct total {c1['otd']['known']} "
                 "(trips with a status but no delta).",
     "root_cause": "no drill catalogue key with denominator = delivery_delta_hours not null; backend/app/tests/test_drilldown.py:37-39 ties analytics.* keys to _kpi_block keys",
     "fix": "Accept and document, or allow distribution-only drill keys and add one with denominator _notna('delivery_delta_hours').",
     "needs": "decision"},
    {"id": "F5", "kpi": "Active Transporters, transporter donut, box plot",
     "evidence": f"W1 {c1['trans']['v']} folded names; punctuation variants remain separate "
                 "('M/s Manorath Services Private Ltd.' / 'MANORATH SERVICES PRIVATE LTD.', 'KABRA TRANSPORT PVT. LTD.' / 'Kabra Transport Pvt Ltd', ...).",
     "root_cause": "source feed tta_trips.s_trans_name; backend/app/services/tta_dashboard.py:187-190 folds case/space only",
     "fix": "Business-owned transporter alias table applied at ingestion.", "needs": "db write"},
]
for f in findings:
    print("FINDING", f["id"], f["kpi"])
with open(OUT, "w", encoding="utf-8") as fh:
    json.dump({"area": "TTA Analytics - Executive Overview, Time & Trends, Distributions, Data Explorer",
               "kpis": kpis, "findings": findings}, fh, ensure_ascii=False, indent=1)
print("verdicts:", {v: sum(k_["verdict"] == v for k_ in kpis) for v in ("PROVEN", "MISMATCH")}, "->", OUT)
C.done()
