"""KPI proof: TTA Analytics — Executive Overview, Time & Trends, Distributions,
Data Explorer. API values vs independent SQL on tta_trips + tta_trip_metrics.

Read-only. Windows: Aug 2026 and Sep 2026 (+ consignor 540 and LOCAL-only
spot checks). Run: python scripts/kpi_checks/check_02_analytics_a.py
"""
import datetime as dt
import os
import sys

import numpy as np
import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _common import api, sql, one, check, done  # noqa: E402

WINDOWS = {"Aug": ("2026-08-01", "2026-08-31"), "Sep": ("2026-09-01", "2026-09-30")}

# on-time flag, written independently of the service: provider status first,
# then the sign of the delivery delta; NULL = no outcome
OT = ("CASE WHEN LOWER(m.s_delivery_status) LIKE '%%on time%%' THEN 1 "
      "WHEN LOWER(m.s_delivery_status) LIKE '%%delay%%' THEN 0 "
      "WHEN m.i_delivery_delta_min IS NOT NULL THEN (m.i_delivery_delta_min <= 0) END")
FROM = ("FROM tta_trips t LEFT JOIN tta_trip_metrics m ON m.i_trip_no = t.i_trip_no "
        "WHERE t.dt_trip_start >= %s AND t.dt_trip_start < %s")


def bounds(d_from, d_to):
    return d_from, (dt.date.fromisoformat(d_to) + dt.timedelta(days=1)).isoformat()


def headline(lo, hi, extra="", args=()):
    """Every Overview card from raw tables in one aggregate query."""
    return sql(f"""
      SELECT COUNT(*) trips,
             COUNT(DISTINCT UPPER(TRIM(t.s_trans_name))) transporters,
             COUNT(DISTINCT t.s_asset_id) vehicles,
             SUM(m.d_distance_travelled_km) total_km,
             100 * SUM({OT} = 1) / SUM({OT} IS NOT NULL) otd,
             AVG(CASE WHEN m.i_transit_time_min > 0 THEN m.i_transit_time_min / 60 END) avg_transit,
             AVG(CASE WHEN ({OT}) = 0 THEN m.i_delivery_delta_min / 60 END) delay_late,
             AVG(m.i_detention_min / 60) detention,
             AVG(m.i_plant_vivo_min / 60) vivo,
             AVG(CASE WHEN t.dt_trip_start >= t.dt_booking
                      THEN TIMESTAMPDIFF(SECOND, t.dt_booking, t.dt_trip_start) / 3600 END) lead_h,
             SUM(m.i_speed_violation) sv, COUNT(m.i_speed_violation) sv_n,
             AVG(m.d_uptime_pct) uptime,
             SUM(TRIM(COALESCE(m.s_service_provider, '')) <> '') prov_n,
             100 * SUM(LOWER(m.s_service_provider) LIKE '%%market%%')
                 / NULLIF(SUM(TRIM(COALESCE(m.s_service_provider, '')) <> ''), 0) market
      {FROM} {extra}""", (lo, hi) + tuple(args))[0]


def raw(lo, hi):
    rows = sql(f"""
      SELECT t.i_trip_no trip_id, UPPER(TRIM(t.s_trans_name)) tr, t.s_dest_node_name dest,
             t.s_trip_scope scope,
             t.dt_trip_start dept, t.dt_booking booking,
             {OT} ot, m.i_delivery_delta_min dd, m.i_transit_time_min tr_min,
             m.i_detention_min det, m.i_moving_time_min mov, m.i_plant_vivo_min vivo,
             m.d_distance_travelled_km km, m.i_speed_violation sv, m.d_uptime_pct up,
             t.dt_trip_ata ata, m.dt_ata_out ata_out, t.dt_trip_end tend, m.s_delivery_status st
      {FROM}""", (lo, hi))
    df = pd.DataFrame(rows)
    for c in ("dd", "tr_min", "det", "mov", "vivo", "km", "sv", "up", "ot"):
        df[c] = pd.to_numeric(df[c], errors="coerce").astype(float)
    df["dept"] = pd.to_datetime(df["dept"])
    df["booking"] = pd.to_datetime(df["booking"])
    # metric definitions as the page labels them
    df["transit_hours"] = (df["tr_min"] / 60).where(df["tr_min"] > 0)
    df["distance_km"] = df["km"]
    df["detention_hours"] = df["det"] / 60
    df["delivery_delta_hours"] = df["dd"] / 60
    spd = df["km"] / (df["mov"] / 60)
    df["avg_speed_kmph"] = spd.where((spd > 1) & (spd <= 110))
    df["plant_vivo_hours"] = df["vivo"] / 60
    lead = (df["dept"] - df["booking"]).dt.total_seconds() / 3600
    df["dispatch_lead_hours"] = lead.where(lead >= 0)
    df["gps_uptime"] = df["up"]
    return df


def skew(v):
    """Adjusted Fisher-Pearson sample skewness (what pandas .skew() reports)."""
    n = len(v)
    m = v.mean()
    s2 = ((v - m) ** 2).sum() / n
    s3 = ((v - m) ** 3).sum() / n
    return np.sqrt(n * (n - 1)) / (n - 2) * s3 / s2 ** 1.5


for wn, (d_from, d_to) in WINDOWS.items():
    lo, hi = bounds(d_from, d_to)
    P = dict(date_from=d_from, date_to=d_to)
    k = api("/tta/dashboard/kpis", **P)
    cur, prev = k["current"], k["previous"]
    h = headline(lo, hi)
    df = raw(lo, hi)

    # ---- Executive Overview: cards + strip
    check(f"{wn} Total Trips", cur["trips"], h["trips"])
    check(f"{wn} On-time Delivery %", cur["otd_pct"], h["otd"], 0.05)
    check(f"{wn} Avg Transit h", cur["avg_transit_hours"], h["avg_transit"], 0.05)
    check(f"{wn} Total Distance km", cur["total_km"], h["total_km"], 0.5)
    check(f"{wn} Active Transporters", cur["transporters"], h["transporters"])
    check(f"{wn} Unique Vehicles", cur["vehicles"], h["vehicles"])
    check(f"{wn} Avg Detention h", cur["avg_detention_hours"], h["detention"], 0.05)
    check(f"{wn} Speed Alerts / Trip", cur["avg_violations_per_trip"],
          float(h["sv"]) / h["sv_n"] if h["sv_n"] else None, 0.05)
    check(f"{wn} Median transit h", cur["median_transit_hours"],
          float(np.median(df["transit_hours"].dropna())), 0.05)
    check(f"{wn} Avg delay when late h", cur["avg_delay_when_late_hours"], h["delay_late"], 0.05)
    check(f"{wn} Plant vivo h", cur["avg_plant_vivo_hours"], h["vivo"], 0.05)
    check(f"{wn} Dispatch lead h", cur["avg_dispatch_lead_hours"], h["lead_h"], 0.05)
    check(f"{wn} GPS uptime %", cur["avg_gps_uptime"], h["uptime"], 0.05)
    check(f"{wn} Market share % (own/market known)", cur["market_share_pct"], h["market"], 0.05)

    # ---- previous equal-length window: [from - span, from)
    span = dt.date.fromisoformat(hi) - dt.date.fromisoformat(lo)
    plo = (dt.date.fromisoformat(lo) - span).isoformat()
    hp = headline(plo, lo)
    check(f"{wn} previous trips [{plo},{lo})", prev["trips"], hp["trips"])
    check(f"{wn} previous OTD %", prev["otd_pct"], hp["otd"], 0.05)
    check(f"{wn} previous market share %", prev["market_share_pct"], hp["market"], 0.05)
    check(f"{wn} previous alerts/trip", prev["avg_violations_per_trip"],
          float(hp["sv"]) / hp["sv_n"], 0.05)
    check(f"{wn} delta trips %", k["delta_pct"]["trips"],
          round(100 * (h["trips"] - hp["trips"]) / hp["trips"], 1), 0.05)

    # ---- consignor scope (all trips are cnr 540 today)
    ks = api("/tta/dashboard/kpis", consignor_id=540, **P)["current"]
    hs = headline(lo, hi, "AND t.i_cnr_id = %s", (540,))
    check(f"{wn} scoped 540 trips", ks["trips"], hs["trips"])
    check(f"{wn} scoped 540 OTD %", ks["otd_pct"], hs["otd"], 0.05)

    # ---- drill reconciliation (total = KPI denominator)
    d = api("/drilldown/analytics.otd_pct", limit=1, **P)
    check(f"{wn} drill otd total", d["total"], int(df["ot"].notna().sum()))
    check(f"{wn} drill otd matched (late)", d["matched"], int((df["ot"] == 0).sum()))
    d = api("/drilldown/analytics.market_share_pct", limit=1, **P)
    check(f"{wn} drill market total", d["total"], h["prov_n"])
    d = api("/drilldown/analytics.avg_violations_per_trip", limit=1, **P)
    check(f"{wn} drill alerts/trip total", d["total"], h["sv_n"])
    d = api("/drilldown/analytics.avg_transit_hours", limit=1, **P)
    check(f"{wn} drill transit total", d["total"], int(df["transit_hours"].notna().sum()))

    # ---- Overview charts
    ts = api("/tta/dashboard/timeseries", granularity="D", **P)["series"]
    daily = {r["d"].isoformat(): r for r in sql(f"""
        SELECT DATE(t.dt_trip_start) d, COUNT(*) n, SUM(m.d_distance_travelled_km) km,
               SUM(m.i_speed_violation) sv, 100 * SUM({OT} = 1) / SUM({OT} IS NOT NULL) otd,
               AVG(CASE WHEN m.i_transit_time_min > 0 THEN m.i_transit_time_min / 60 END) tr
        {FROM} GROUP BY DATE(t.dt_trip_start)""", (lo, hi))}
    check(f"{wn} daily series rows", len(ts), len(daily))
    check(f"{wn} daily trips sum = Total Trips", sum(r["trips"] for r in ts), h["trips"])
    for r in (ts[0], ts[len(ts) // 2], ts[-1]):
        s = daily[r["period"]]
        check(f"{wn} daily {r['period']} trips", r["trips"], s["n"])
        check(f"{wn} daily {r['period']} OTD", r["otd_pct"], s["otd"], 0.05)
        check(f"{wn} daily {r['period']} avg transit", r["avg_transit_hours"], s["tr"], 0.01)
        check(f"{wn} daily {r['period']} km", r["total_km"], s["km"], 0.01)
    # 7-day avg: trailing 7 calendar days (frontend Overview.tsx), mean over days with data
    last = dt.date.fromisoformat(ts[-1]["period"])
    win = [v["n"] for kd, v in daily.items() if 0 <= (last - dt.date.fromisoformat(kd)).days < 7]
    t_last = pd.Timestamp(ts[-1]["period"])
    fe = [x["trips"] for x in ts if t_last - pd.Timedelta(days=7) < pd.Timestamp(x["period"]) <= t_last]
    check(f"{wn} 7-day avg on {last} (calendar window)", sum(fe) / len(fe), sum(win) / len(win), 0.01)

    fun = {s["stage"]: s["count"] for s in api("/tta/dashboard/funnel", **P)["stages"]}
    fs = sql(f"""SELECT COUNT(t.dt_booking) b, COUNT(t.dt_trip_start) s, COUNT(t.dt_trip_ata) a,
                 COUNT(m.dt_ata_out) o, COUNT(t.dt_trip_end) e, COUNT(m.s_delivery_status) st
                 {FROM}""", (lo, hi))[0]
    for stage, col in [("Booked", "b"), ("Departed plant", "s"), ("Arrived at destination", "a"),
                       ("Unloaded (gate-out)", "o"), ("Trip closed", "e"),
                       ("Delivery status recorded", "st")]:
        check(f"{wn} funnel {stage}", fun[stage], fs[col])

    dest = api("/tta/dashboard/group", by="destination", min_trips=1, **P)["rows"]
    sd = sql(f"""SELECT t.s_dest_node_name name, COUNT(*) n,
                 100 * SUM({OT} = 1) / SUM({OT} IS NOT NULL) otd
                 {FROM} GROUP BY t.s_dest_node_name ORDER BY n DESC LIMIT 10""", (lo, hi))
    check(f"{wn} destinations rows", len(dest), one(
        f"SELECT COUNT(DISTINCT t.s_dest_node_name) {FROM}", (lo, hi)))
    for a, s in list(zip(dest[:10], sd))[:3]:
        check(f"{wn} top dest {s['name']} trips", a["trips"], s["n"])
        check(f"{wn} top dest {s['name']} OTD", a["otd_pct"], s["otd"], 0.05)

    trans = api("/tta/dashboard/group", by="transporter", min_trips=1, **P)["rows"]
    st = sql(f"""SELECT UPPER(TRIM(t.s_trans_name)) name, COUNT(*) n {FROM}
                 GROUP BY UPPER(TRIM(t.s_trans_name)) ORDER BY n DESC LIMIT 10""", (lo, hi))
    check(f"{wn} transporter rows", len(trans), h["transporters"])
    check(f"{wn} top-10 transporter trips", sum(r["trips"] for r in trans[:10]),
          sum(r["n"] for r in st))
    check(f"{wn} #1 transporter share %", trans[0]["share_pct"], 100 * st[0]["n"] / h["trips"], 0.05)

    # ---- Time & Trends: W / M totals reconcile with daily
    for g in ("W", "M"):
        ser = api("/tta/dashboard/timeseries", granularity=g, **P)["series"]
        check(f"{wn} {g} trips sum", sum(r["trips"] for r in ser), h["trips"])
        check(f"{wn} {g} km sum", sum(r["total_km"] or 0 for r in ser), h["total_km"], 1)
        check(f"{wn} {g} speed violations sum", sum(r["speed_violations"] for r in ser), h["sv"])
    iso = df["dept"].dt.isocalendar()
    wk = (iso["year"].astype(str) + "-W" + iso["week"].astype(str).str.zfill(2))
    wexp = df.assign(wk=wk).groupby("wk").agg(n=("trip_id", "count"), det=("detention_hours", "mean"),
                                              lead=("dispatch_lead_hours", "mean"))
    serw = api("/tta/dashboard/timeseries", granularity="W", **P)["series"]
    check(f"{wn} W rows", len(serw), len(wexp))
    for r in serw[:2]:
        e = wexp.loc[r["period"]]
        check(f"{wn} W {r['period']} trips", r["trips"], int(e["n"]))
        check(f"{wn} W {r['period']} detention", r["avg_detention_hours"],
              None if pd.isna(e["det"]) else float(e["det"]), 0.01)
        check(f"{wn} W {r['period']} dispatch lead", r["avg_dispatch_lead_hours"], float(e["lead"]), 0.01)

    # ---- Distributions: stats on raw values (numpy / own skew), histogram, ECDF
    for metric in ("transit_hours", "distance_km", "detention_hours", "delivery_delta_hours",
                   "avg_speed_kmph", "plant_vivo_hours", "dispatch_lead_hours", "gps_uptime"):
        dist = api("/tta/dashboard/distribution", metric=metric, **P)
        v = df[metric].dropna().to_numpy(dtype=float)
        s = dist["stats"]
        if not len(v):
            check(f"{wn} dist {metric} empty", s, {})
            continue
        check(f"{wn} dist {metric} count", s["count"], len(v))
        check(f"{wn} dist {metric} mean", s["mean"], v.mean(), 0.01)
        check(f"{wn} dist {metric} median", s["median"], np.median(v), 0.01)
        check(f"{wn} dist {metric} std", s["std"], v.std(ddof=1), 0.01)
        check(f"{wn} dist {metric} p10", s["p10"], np.percentile(v, 10), 0.01)
        check(f"{wn} dist {metric} p90", s["p90"], np.percentile(v, 90), 0.01)
        check(f"{wn} dist {metric} p95", s["p95"], np.percentile(v, 95), 0.01)
        check(f"{wn} dist {metric} skew", s["skew"], skew(v), 0.01)
        check(f"{wn} dist {metric} histogram sum = count",
              sum(b["count"] for b in dist["histogram"]), len(v))
        check(f"{wn} dist {metric} ECDF end", (dist["ecdf"][-1]["value"], dist["ecdf"][-1]["pct"]),
              (round(float(v.max()), 2), 100.0))

    # box plot: top transporter by non-null transit values
    box = api("/tta/dashboard/boxplot", group_by="transporter", metric="transit_hours", top=10, **P)["groups"]
    sub = df.dropna(subset=["transit_hours"])
    top = sub["tr"].value_counts()
    b0 = box[0]
    v = sub.loc[sub["tr"] == b0["group"].strip().upper(), "transit_hours"].to_numpy()
    check(f"{wn} box #1 group n", b0["count"], int(top.iloc[0]))
    check(f"{wn} box {b0['group'][:20]} q1", b0["q1"], np.percentile(v, 25), 0.01)
    check(f"{wn} box {b0['group'][:20]} median", b0["median"], np.median(v), 0.01)
    check(f"{wn} box {b0['group'][:20]} q3", b0["q3"], np.percentile(v, 75), 0.01)

    # anomaly table: z >= 3 on transit within feed + destination (>= 8 trips).
    # FIXED 2026-10-01: was destination only, mixing LOCAL and ZONAL baselines
    sub = sub.dropna(subset=["dest"])
    g = sub.groupby(["scope", "dest"])["transit_hours"]
    z = (sub["transit_hours"] - g.transform("mean")) / g.transform("std").replace(0, np.nan)
    flagged = sub[(g.transform("count") >= 8) & (z.round(2).abs() >= 3)]
    out = api("/tta/dashboard/outliers", z=3, **P)["rows"]
    check(f"{wn} anomalies rows", len(out), min(len(flagged), 200))
    if out:
        top_id = int(flagged.loc[z.loc[flagged.index].abs().idxmax(), "trip_id"])
        check(f"{wn} top anomaly trip", out[0]["trip_id"], top_id)

    # ---- Data Explorer
    rec = api("/tta/dashboard/records", limit=500, **P)
    check(f"{wn} explorer total", rec["total"], h["trips"])
    check(f"{wn} explorer returned", rec["returned"], min(500, h["trips"]))
    check(f"{wn} explorer first row dept", rec["rows"][0]["dept_dt"],
          df["dept"].max().strftime("%Y-%m-%d %H:%M"))

# ---- LOCAL-only window: metrics the feed does not carry must be null, not 0
kl = api("/tta/dashboard/kpis", date_from="2026-09-01", date_to="2026-09-15", trip_scopes="LOCAL")["current"]
check("Sep1-15 LOCAL total_km is null", kl["total_km"], None)
check("Sep1-15 LOCAL market share is null", kl["market_share_pct"], None)
check("Sep1-15 LOCAL alerts/trip is null", kl["avg_violations_per_trip"], None)
check("Sep1-15 LOCAL OTD is null", kl["otd_pct"], None)
check("Sep1-15 LOCAL trips", kl["trips"], one(
    "SELECT COUNT(*) FROM tta_trips WHERE s_trip_scope='LOCAL' AND dt_trip_start >= %s "
    "AND dt_trip_start < %s", ("2026-09-01", "2026-09-16")))

done()
