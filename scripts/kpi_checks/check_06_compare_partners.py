"""06 - Compare & Benchmark / Transporters / Consignors / Consignees.

Transporter pages read tta_trips + tta_trip_metrics through pandas
(tta_dashboard.load_df). Here every per-trip derivation is re-done in SQL from
the raw tables, aggregated in SQL, and only medians / percentile ranks are
finished in plain Python (no pandas, no import of the app's code).
Consignor / Consignee pages read the legacy `trips` table; re-done in SQL too.

    python scripts/kpi_checks/check_06_compare_partners.py
"""
import os
import statistics
import sys
import urllib.parse

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _common import api, check, done, one, sql  # noqa: E402

sys.stdout.reconfigure(encoding="utf-8")

AUG = ("2026-08-01", "2026-08-31")
SEP = ("2026-09-01", "2026-09-30")
CNR = 540
MANORATH = "M/s Manorath Services Private Ltd."
OTHER_CARRIER = "Hind Transport"           # 2nd sample carrier (picked at random, runs both months)
TATA = "TATA STEEL LIMITED"
OTHER_CONSIGNEE = "RUNGTA AGENCIES PRIVATE LIMITED"  # 2nd sample consignee (picked at random)
COMPARE = [MANORATH, "KABRA TRANSPORT PVT. LTD.", "Virk Eenterprises"]
BIN = "COLLATE utf8mb4_0900_bin"           # pandas nunique is case-sensitive

# --------------------------------------------------------------------------
# Per-trip derivations, same rules as the UI documents, written in SQL
# --------------------------------------------------------------------------
TRIP_CTE = f"""
WITH b AS (
  SELECT UPPER(TRIM(t.s_trans_name)) AS k, t.i_trip_no, t.s_trip_scope AS scope,
    CASE WHEN m.i_transit_time_min > 0 THEN m.i_transit_time_min / 60 END AS tr,
    CASE WHEN t.dt_trip_eta > t.dt_trip_start
         THEN TIMESTAMPDIFF(SECOND, t.dt_trip_start, t.dt_trip_eta) / 3600 END AS pl,
    m.i_detention_min / 60 AS det, m.i_plant_vivo_min / 60 AS pv,
    CASE WHEN t.dt_trip_start >= t.dt_booking
         THEN TIMESTAMPDIFF(SECOND, t.dt_booking, t.dt_trip_start) / 3600 END AS lead_h,
    m.d_distance_travelled_km AS km, m.i_speed_violation AS sv, m.d_uptime_pct AS up,
    CASE WHEN m.i_moving_time_min > 0
          AND m.d_distance_travelled_km / (m.i_moving_time_min / 60) > 1
          AND m.d_distance_travelled_km / (m.i_moving_time_min / 60) <= 110
         THEN m.d_distance_travelled_km / (m.i_moving_time_min / 60) END AS spd,
    CASE WHEN LOWER(m.s_delivery_status) LIKE '%%on time%%' THEN 1
         WHEN LOWER(m.s_delivery_status) LIKE '%%delay%%' THEN 0
         WHEN m.i_delivery_delta_min IS NOT NULL THEN (m.i_delivery_delta_min <= 0) END AS ot,
    m.i_delivery_delta_min / 60 AS dd,
    CASE WHEN m.s_service_provider IS NULL OR TRIM(m.s_service_provider) IN ('', 'none') THEN NULL
         WHEN LOWER(m.s_service_provider) LIKE '%%own%%' THEN 'Own'
         WHEN LOWER(m.s_service_provider) LIKE '%%market%%' THEN 'Market'
         ELSE m.s_service_provider END AS om,
    m.s_delivery_status AS ds,
    t.s_asset_id AS veh, t.s_driver_name AS drv, t.s_org_node_name AS org,
    t.s_dest_node_name AS dest, t.s_cnr_name AS cnr, t.dt_trip_start AS dept
  FROM tta_trips t LEFT JOIN tta_trip_metrics m ON m.i_trip_no = t.i_trip_no
  WHERE t.dt_trip_start >= %s AND t.dt_trip_start < %s + INTERVAL 1 DAY {{extra}}
)
"""


def cte(extra=""):
    return TRIP_CTE.replace("{extra}", extra)


def r1(v):
    return None if v is None else round(float(v), 1)


def canon_names():
    """Display name per case-folded key = most used spelling, ALL-TIME (as load_df)."""
    rows = sql(f"""SELECT UPPER(TRIM(s_trans_name)) k, s_trans_name {BIN} n, COUNT(*) c
                   FROM tta_trips GROUP BY 1, 2 ORDER BY c DESC""")
    out = {}
    for r in rows:
        out.setdefault(r["k"], r["n"])
    return out


CANON = canon_names()


def pct_rank(vals, ascending):
    """pandas rank(pct=True, method='average'); None stays None."""
    idx = [i for i, v in enumerate(vals) if v is not None]
    srt = sorted(idx, key=lambda i: vals[i] if ascending else -vals[i])
    out = [None] * len(vals)
    i = 0
    while i < len(srt):
        j = i
        while j + 1 < len(srt) and vals[srt[j + 1]] == vals[srt[i]]:
            j += 1
        for p in range(i, j + 1):
            out[srt[p]] = ((i + j) / 2 + 1) / len(srt)
        i = j + 1
    return out


def scorecard(win, min_trips=3):
    """Independent scorecard: dict canonical-name -> row."""
    a = (win[0], win[1])
    rows = sql(cte() + f"""
      SELECT k, COUNT(*) trips,
        ROUND(100 * AVG(ot), 1) otd, COUNT(ot) otd_n,
        AVG(tr) tr, AVG(pl) pl, AVG(tr - pl) sv_h, AVG(det) det, AVG(pv) pv, AVG(lead_h) lead_h,
        AVG(km) avg_km, SUM(km) total_km, AVG(spd) spd,
        COALESCE(SUM(sv), 0) viol, COUNT(sv) viol_n, AVG(up) up,
        100 * SUM(om = 'Market') / NULLIF(COUNT(om), 0) mkt,
        COUNT(DISTINCT veh {BIN}) vehicles, COUNT(DISTINCT drv {BIN}) drivers,
        COUNT(DISTINCT dest {BIN}) destinations, COUNT(DISTINCT cnr {BIN}) consignors,
        COUNT(DISTINCT DATE(dept)) active_days, DATE(MIN(dept)) first_trip, DATE(MAX(dept)) last_trip,
        AVG(CASE WHEN ot = 0 THEN dd END) late_h
      FROM b GROUP BY k""", a)
    med = {}
    for r in sql(cte() + "SELECT k, tr FROM b WHERE tr IS NOT NULL", a):
        med.setdefault(r["k"], []).append(float(r["tr"]))
    total = sum(r["trips"] for r in rows)
    sc = {}
    for r in rows:
        n = CANON[r["k"]]
        sc[n] = {
            "name": n, "trips": r["trips"], "otd_pct": r1(r["otd"]), "otd_n": r["otd_n"],
            "avg_transit_hours": r1(r["tr"]),
            "median_transit_hours": r1(statistics.median(med[r["k"]])) if r["k"] in med else None,
            "avg_planned_transit_hours": r1(r["pl"]), "schedule_variance_hours": r1(r["sv_h"]),
            "avg_detention_hours": r1(r["det"]), "avg_plant_vivo_hours": r1(r["pv"]),
            "avg_dispatch_lead_hours": r1(r["lead_h"]), "avg_distance_km": r1(r["avg_km"]),
            "total_km": None if r["total_km"] is None else round(float(r["total_km"])),
            "avg_speed_kmph": r1(r["spd"]), "speed_violations": int(r["viol"]),
            "violations_per_trip": r1(r["viol"] / r["viol_n"]) if r["viol_n"] else None,
            "avg_gps_uptime": r1(r["up"]), "market_pct": r1(r["mkt"]),
            "vehicles": r["vehicles"], "drivers": r["drivers"], "destinations": r["destinations"],
            "consignors": r["consignors"], "active_days": r["active_days"],
            "first_trip": str(r["first_trip"]), "last_trip": str(r["last_trip"]),
            "avg_delay_when_late_hours": r1(r["late_h"]),
            "share_pct": round(100 * r["trips"] / total, 1),
            "trips_per_vehicle": round(r["trips"] / r["vehicles"], 1) if r["vehicles"] else None,
        }
    # composite score: weighted percentile ranks over carriers with >= min_trips
    weights = [("otd_pct", False, .40), ("schedule_variance_hours", True, .15),
               ("avg_detention_hours", True, .15), ("violations_per_trip", True, .15),
               ("avg_gps_uptime", False, .15)]
    q = [r for r in sc.values() if r["trips"] >= min_trips]
    num = [0.0] * len(q)
    den = 0.0
    measured = [False] * len(q)
    for col, low, w in weights:
        vals = [r[col] for r in q]
        if sum(v is not None for v in vals) < 2:
            continue
        pr = pct_rank(vals, ascending=not low)
        num = [a_ + w * (0.5 if p is None else p) for a_, p in zip(num, pr)]
        den += w
        measured = [m_ or v is not None for m_, v in zip(measured, vals)]
    for r, s, m_ in zip(q, num, measured):
        # no measured axis at all -> unscored (mid-pack fill alone is not a score)
        r["score"] = round(100 * s / den, 1) if m_ else None
    q = [r for r in q if r["score"] is not None]
    for r in sc.values():
        r.setdefault("score", None)
        s = r["score"]
        r["grade"] = "—" if s is None else next((g for c, g in [(80, "A"), (65, "B"), (50, "C"), (35, "D")] if s >= c), "E")
        r["rank"] = None if s is None else 1 + sum(1 for o in q if o["score"] > s)
        r["qualified"] = r["trips"] >= min_trips  # still counted in fleet medians
    return sc


def fleet_of(sc, win):
    q = [r for r in sc.values() if r["qualified"]]

    def med(c):
        v = [r[c] for r in q if r[c] is not None]
        return r1(statistics.median(v)) if v else None
    otd = one(cte() + "SELECT ROUND(100*AVG(ot),1) FROM b", win)
    km = one(cte() + "SELECT SUM(km) FROM b", win)
    shares = sorted((r["share_pct"] for r in sc.values()), reverse=True)
    return {"transporters": len(sc), "qualified": len(q), "trips": sum(r["trips"] for r in sc.values()),
            "otd_pct": r1(otd), "median_otd_pct": med("otd_pct"),
            "median_transit_hours": med("avg_transit_hours"),
            "median_schedule_variance_hours": med("schedule_variance_hours"),
            "median_detention_hours": med("avg_detention_hours"),
            "median_dispatch_lead_hours": med("avg_dispatch_lead_hours"),
            "median_violations_per_trip": med("violations_per_trip"),
            "median_gps_uptime": med("avg_gps_uptime"), "median_speed_kmph": med("avg_speed_kmph"),
            "total_km": None if km is None else round(float(km)),
            "top3_share_pct": round(sum(shares[:3]), 1),
            "hhi": round(sum((s / 100) ** 2 for s in shares) * 10000)}


COLS = ["trips", "otd_pct", "avg_transit_hours", "median_transit_hours",
        "avg_planned_transit_hours", "schedule_variance_hours", "avg_detention_hours",
        "avg_plant_vivo_hours", "avg_dispatch_lead_hours", "avg_distance_km", "total_km",
        "avg_speed_kmph", "speed_violations", "violations_per_trip", "avg_gps_uptime",
        "market_pct", "vehicles", "drivers", "destinations", "consignors", "active_days",
        "first_trip", "last_trip", "avg_delay_when_late_hours", "share_pct",
        "trips_per_vehicle", "score", "grade", "rank"]


def same(a, b, tol=0.1):
    if a is None or b is None:
        return a is None and b is None
    if isinstance(b, (int, float)) and not isinstance(b, bool):
        return abs(float(a) - float(b)) <= tol + 1e-9
    return str(a) == str(b)


def check_scorecard(tag, api_rows, sc, cols=COLS):
    """One check per column: number of carriers whose API value differs from SQL."""
    by = {r["name"]: r for r in api_rows}
    check(f"{tag} carrier count (case-folded names)", len(by), len(sc))
    for c in cols:
        bad = [n for n in sc if n in by and not same(by[n].get(c), sc[n][c],
                                                    0.1 if c not in ("total_km",) else 1)]
        check(f"{tag} column {c}: carriers mismatching" + (f" e.g. {bad[0]} API={by[bad[0]].get(c)} SQL={sc[bad[0]][c]}" if bad else ""),
              len(bad), 0)


# ==========================================================================
# Transporters > Transporter List  (+ Compare pick list)
# ==========================================================================
SC, FLEET = {}, {}
for tag, win in (("Aug", AUG), ("Sep", SEP)):
    d = api("/transporters", date_from=win[0], date_to=win[1])
    SC[tag] = sc = scorecard(win)
    FLEET[tag] = fl = fleet_of(sc, win)
    print(f"--- Transporter List {tag}")
    for key in ("transporters", "qualified", "trips", "otd_pct", "total_km", "top3_share_pct", "hhi",
                "median_otd_pct", "median_transit_hours", "median_schedule_variance_hours",
                "median_detention_hours", "median_dispatch_lead_hours",
                "median_violations_per_trip", "median_gps_uptime", "median_speed_kmph"):
        check(f"List {tag} fleet.{key}", d["fleet"].get(key), fl[key], 0 if key in ("transporters", "qualified", "trips") else (1 if key in ("total_km", "hhi") else 0.1))
    check(f"List {tag} total rows", d["total"], len(sc))
    check_scorecard(f"List {tag}", d["data"], sc)
    # fleet on-time = trips with known outcome only
    n_known = one(cte() + "SELECT COUNT(ot) FROM b", win)
    n_on = one(cte() + "SELECT SUM(ot) FROM b", win)
    print(f"    fleet on-time {tag}: {n_on}/{n_known} known of {fl['trips']} trips")
    # card drill-downs reconcile with the cards
    dt = api("/drilldown/analytics.trips", limit=1, date_from=win[0], date_to=win[1])
    check(f"List {tag} Trips card drill total", dt["total"], fl["trips"])
    dt = api("/drilldown/analytics.transporters", limit=1, date_from=win[0], date_to=win[1])
    check(f"List {tag} Carriers card drill total", dt["total"], fl["transporters"])
    dt = api("/drilldown/analytics.otd_pct", limit=1, date_from=win[0], date_to=win[1])
    check(f"List {tag} Fleet On-Time drill (with outcome, late)", (dt["total"], dt["matched"]),
          (n_known, n_known - int(n_on)))

# consignor scope: scoped list must equal raw filtered by cnr_id
ds = api("/transporters", date_from=AUG[0], date_to=AUG[1], consignor_id=CNR)
check("List Aug scoped(540) trips = raw cnr_id filter",
      ds["fleet"]["trips"], one("SELECT COUNT(*) FROM tta_trips WHERE i_cnr_id=%s AND dt_trip_start>=%s AND dt_trip_start<%s + INTERVAL 1 DAY", (CNR, *AUG)))
check("List Aug scoped(540) otd_pct = raw cnr_id filter", ds["fleet"]["otd_pct"],
      r1(one(cte("AND t.i_cnr_id = 540") + "SELECT 100*AVG(ot) FROM b", AUG)), 0.1)

# ---------------- Transporter analytics overview (charts) ----------------
for tag, win in (("Aug", AUG), ("Sep", SEP)):
    ov = api("/transporters/analytics/overview", date_from=win[0], date_to=win[1], granularity="M")
    sc = SC[tag]
    top = sorted(sc.values(), key=lambda r: -r["trips"])[:8]
    check(f"Overview {tag} top_names (top 8 by trips)", ov["top_names"], [r["name"] for r in top])
    tt = {n: sum(p.get(n) or 0 for p in ov["trend_trips"]) for n in ov["top_names"]}
    check(f"Overview {tag} Volume split: trips summed over months, top 8",
          sum(tt.values()), sum(r["trips"] for r in top))
    if ov["trend_otd"]:
        n0 = ov["top_names"][0]
        check(f"Overview {tag} On-time trend {n0} {ov['trend_otd'][-1]['period']}",
              ov["trend_otd"][-1].get(n0), sc[n0]["otd_pct"] if len(ov["trend_otd"]) == 1 else
              r1(one(cte() + "SELECT 100*AVG(ot) FROM b WHERE k=%s AND DATE_FORMAT(dept,'%%Y-%%m')=%s",
                     (*win, n0.upper(), ov["trend_otd"][-1]["period"]))), 0.1)
    # boxplot: first box
    for key, col in (("boxplot_transit", "tr"), ("boxplot_detention", "det")):
        if ov[key]:
            b0 = ov[key][0]
            vals = [float(r["v"]) for r in sql(cte() + f"SELECT {col} v FROM b WHERE k=%s AND {col} IS NOT NULL",
                                              (*win, b0["group"].strip().upper()))]
            check(f"Overview {tag} {key} {b0['group']} count", b0["count"], len(vals))
            check(f"Overview {tag} {key} {b0['group']} median", b0["median"], statistics.median(vals), 0.01)
    # mixes: Manorath own/market and delivery counts
    for key, col in (("mix_own_market", "om"), ("mix_delivery", "ds")):
        row = next((r for r in ov[key]["rows"] if r["name"] == MANORATH), None)
        if row:
            raw = {str(r["c"]): r["n"] for r in sql(cte() + f"SELECT {col} c, COUNT(*) n FROM b WHERE k=%s AND {col} IS NOT NULL GROUP BY 1",
                                                     (*win, MANORATH.upper()))}
            check(f"Overview {tag} {key} {MANORATH} counts", {k: v for k, v in row.items() if k != "name" and v}, raw)
    # movers: previous window = equal span before first departure
    if ov["movers"]:
        mv = ov["movers"][0]
        span = sql(cte() + "SELECT MIN(dept) a, MAX(dept) z FROM b", win)[0]
        prev_from = span["a"] - max(span["z"] - span["a"], __import__("datetime").timedelta(days=1))
        pr = sql("""SELECT COUNT(*) n, ROUND(100*AVG(CASE WHEN LOWER(m.s_delivery_status) LIKE '%%on time%%' THEN 1
                     WHEN LOWER(m.s_delivery_status) LIKE '%%delay%%' THEN 0
                     WHEN m.i_delivery_delta_min IS NOT NULL THEN (m.i_delivery_delta_min<=0) END),1) o
                    FROM tta_trips t LEFT JOIN tta_trip_metrics m ON m.i_trip_no=t.i_trip_no
                    WHERE UPPER(TRIM(t.s_trans_name))=%s AND t.dt_trip_start>=%s AND t.dt_trip_start<%s""",
                 (mv["name"].upper(), prev_from, span["a"]))[0]
        check(f"Overview {tag} movers top {mv['name']} prev_trips", mv["prev_trips"], pr["n"])
        check(f"Overview {tag} movers top {mv['name']} prev_otd", mv["prev_otd_pct"], r1(pr["o"]), 0.1)
        check(f"Overview {tag} movers top {mv['name']} otd_delta", mv["otd_delta"],
              r1(sc[mv["name"]]["otd_pct"] - r1(pr["o"])), 0.1)
    # lane dependency: first row
    if ov["lane_dependency"]:
        ld = ov["lane_dependency"][0]
        org, dest = ld["lane"].split(" → ")
        r = sql(cte() + "SELECT COUNT(*) n, COUNT(DISTINCT k) c, ROUND(100*AVG(ot),1) o FROM b WHERE org=%s AND dest=%s",
                (*win, org, dest))[0]
        check(f"Overview {tag} single-carrier lane '{ld['lane']}' trips/carriers",
              (ld["trips"], ld["carriers"]), (r["n"], r["c"]))

# ==========================================================================
# Transporters > Transporter Detail (Manorath + one random carrier)
# ==========================================================================
for tag, win in (("Aug", AUG), ("Sep", SEP)):
    for name in (MANORATH, OTHER_CARRIER):
        d = api("/transporters/" + urllib.parse.quote(name, safe=""), date_from=win[0], date_to=win[1])
        sc, k = SC[tag][name], name.upper()
        check_scorecard(f"Detail {tag} {name} kpis", [d["kpis"]], {name: sc})
        mon = sql(cte() + "SELECT DATE_FORMAT(dept,'%%Y-%%m') mo, COUNT(*) n, ROUND(100*AVG(ot),1) o FROM b WHERE k=%s GROUP BY 1 ORDER BY 1", (*win, k))
        check(f"Detail {tag} {name} monthly trend (month, trips, otd)",
              [(m["month"], m["trips"], m["otd_pct"]) for m in d["monthly"]],
              [(m["mo"], m["n"], r1(m["o"])) for m in mon])
        lanes = sql(cte() + "SELECT org, dest, COUNT(*) n, ROUND(100*AVG(ot),1) o, AVG(tr) t, AVG(tr-pl) s FROM b WHERE k=%s AND dest IS NOT NULL GROUP BY org, dest ORDER BY n DESC LIMIT 2", (*win, k))
        for i, l in enumerate(lanes[:2]):
            a = d["lanes"][i]
            check(f"Detail {tag} {name} lane #{i+1} {l['org']}→{l['dest']} trips/otd/transit/vs-plan",
                  (a["trips"], a["otd_pct"], a["avg_transit_hours"], a["schedule_variance_hours"]),
                  (l["n"], r1(l["o"]), r1(l["t"]), r1(l["s"])))
        v = sql(cte() + "SELECT veh, COUNT(*) n FROM b WHERE k=%s AND veh IS NOT NULL GROUP BY veh ORDER BY n DESC LIMIT 1", (*win, k))[0]
        check(f"Detail {tag} {name} top vehicle trips", d["vehicles"][0]["trips"], v["n"])
        dl = {r["c"]: r["n"] for r in sql(cte() + "SELECT COALESCE(ds,'Unknown') c, COUNT(*) n FROM b WHERE k=%s GROUP BY 1", (*win, k))}
        check(f"Detail {tag} {name} delivery donut incl. Unknown (sums to trips)", {m["name"]: m["trips"] for m in d["delivery"]}, dl)
        check(f"Detail {tag} {name} departure rhythm cell sum", sum(map(sum, d["rhythm"]["values"])), sc["trips"])
        ts = sorted(float(r["tr"]) for r in sql(cte() + "SELECT tr FROM b WHERE k=%s AND tr IS NOT NULL", (*win, k)))
        if len(ts) >= 2:
            st = d["transit_spread"]["stats"]
            check(f"Detail {tag} {name} transit spread n/median", (st["count"], st["median"]),
                  (len(ts), round(statistics.median(ts), 2)))
            check(f"Detail {tag} {name} transit CV %", st["cv_pct"],
                  round(100 * statistics.stdev(ts) / statistics.mean(ts), 1), 0.1)
        risk = sql(cte() + "SELECT i_trip_no, dd FROM b WHERE k=%s AND dd > 0 ORDER BY dd DESC LIMIT 1", (*win, k))
        check(f"Detail {tag} {name} worst delay trip", (d["risk_trips"][0]["trip_id"], d["risk_trips"][0]["delivery_delta_hours"]) if d["risk_trips"] else None,
              (risk[0]["i_trip_no"], round(float(risk[0]["dd"]), 2)) if risk else None)
        check(f"Detail {tag} {name} fleet rank of qualified", (d["kpis"].get("rank"), d["fleet"]["qualified"]),
              (sc["rank"], FLEET[tag]["qualified"]))
        ins = next((i["text"] for i in d["insights"] if i["text"].startswith("On-time delivery")), None)
        if ins and sc["otd_pct"] is not None and "in line with" not in ins:  # within 5% -> no gap printed
            gap = abs(round(sc["otd_pct"] - FLEET[tag]["median_otd_pct"], 1))
            check(f"Detail {tag} {name} insight OTD gap in pp", f"{gap} pp" in ins, True)

# a minority / other-case spelling must resolve to the merged carrier
alt = one(f"""SELECT s_trans_name {BIN} FROM tta_trips WHERE UPPER(TRIM(s_trans_name))='UTILITY TRANSPORT COMPANY'
              AND s_trans_name {BIN} <> %s LIMIT 1""", (CANON["UTILITY TRANSPORT COMPANY"],))
try:
    d = api("/transporters/" + urllib.parse.quote(alt, safe=""), date_from=AUG[0], date_to=AUG[1])
    got = d["kpis"].get("trips")
except Exception as e:  # noqa: BLE001
    got = f"HTTP error {e}"
check(f"Detail Aug lookup by other-case spelling '{alt}' trips", got,
      SC["Aug"][CANON["UTILITY TRANSPORT COMPANY"]]["trips"])

# ==========================================================================
# Compare & Benchmark > Transporters
# ==========================================================================
for tag, win in (("Aug", AUG), ("Sep", SEP)):
    c = api("/transporters/compare", names="||".join(COMPARE), date_from=win[0], date_to=win[1], granularity="M")
    sc = SC[tag]
    check(f"Compare {tag} fleet = list fleet", {k: c["fleet"].get(k) for k in ("trips", "transporters", "qualified", "otd_pct")},
          {k: FLEET[tag][k] for k in ("trips", "transporters", "qualified", "otd_pct")})
    for car in c["carriers"]:
        check(f"Compare {tag} {car['name']} trips", car["trips"], sc[car["name"]]["trips"])
        check_scorecard(f"Compare {tag} {car['name']} kpis", [car["kpis"]], {car["name"]: sc[car["name"]]},
                        ["otd_pct", "avg_transit_hours", "avg_detention_hours", "schedule_variance_hours",
                         "market_pct", "violations_per_trip", "avg_gps_uptime", "score", "rank"])
    # head-to-head winners (better=high/low rows) recomputed from SQL values
    rows = [("score", "high"), ("rank", "low"), ("trips", "high"), ("otd_pct", "high"),
            ("schedule_variance_hours", "low"), ("avg_transit_hours", "low"),
            ("avg_detention_hours", "low"), ("violations_per_trip", "low"), ("avg_gps_uptime", "high")]
    for col, better in rows:
        av = [(car["kpis"].get(col) if col != "trips" else car["trips"]) for car in c["carriers"]]
        sv = [sc[n][col] for n in COMPARE]
        def win_of(v):
            if any(x is None for x in v):
                return None
            b = max(v) if better == "high" else min(v)
            return COMPARE[v.index(b)]
        check(f"Compare {tag} trophy row {col}", win_of(av), win_of(sv))
    # shared lanes: first lane cells
    if c["shared_lanes"]:
        sl = c["shared_lanes"][0]
        org, dest = sl["lane"].split(" → ")
        for n, cell in zip(COMPARE, sl["cells"]):
            r = sql(cte() + "SELECT COUNT(*) n, ROUND(100*AVG(ot),1) o, AVG(tr) t FROM b WHERE k=%s AND org=%s AND dest=%s",
                    (*win, n.upper(), org, dest))[0]
            check(f"Compare {tag} shared lane '{sl['lane']}' {n} trips/otd/transit",
                  None if cell is None else (cell["trips"], cell["otd_pct"], cell["avg_transit_hours"]),
                  None if not r["n"] else (r["n"], r1(r["o"]), r1(r["t"])))
        km = sql(cte() + "SELECT AVG(km) a FROM b WHERE k IN (%s,%s,%s) AND org=%s AND dest=%s",
                 (*win, *(n.upper() for n in COMPARE), org, dest))[0]["a"]
        check(f"Compare {tag} shared lane '{sl['lane']}' distance = lane's trip-weighted mean",
              sl["avg_distance_km"], r1(km), 0.1)
    # box transit medians
    for b in c["box_transit"]:
        vals = [float(r["tr"]) for r in sql(cte() + "SELECT tr FROM b WHERE k=%s AND tr IS NOT NULL", (*win, b["group"].upper()))]
        check(f"Compare {tag} transit box {b['group']} n/median", (b["count"], b["median"]),
              (len(vals), round(statistics.median(vals), 2)))
    # trend trips sum
    check(f"Compare {tag} Volume split sum", sum(sum(v for k, v in p.items() if k != "period") for p in c["trend_trips"]),
          sum(sc[n]["trips"] for n in COMPARE))

# ==========================================================================
# Compare & Benchmark > Trips
# ==========================================================================
tl = api("/tta/trips", page=1, page_size=500)
check("Trip picker rows returned (page_size 500 asked)", len(tl["items"]), min(200, tl["total"]))
check("Trip picker total", tl["total"], one("SELECT COUNT(*) FROM tta_trips"))
srch = api("/tta/trips", page=1, page_size=200, search="29170599")
check("Trip picker server-side search reaches an August trip", [r["i_trip_no"] for r in srch["items"]][:1], [29170599])
gps_trips = [r["i_trip_no"] for r in sql("""SELECT g.i_trip_no FROM tta_trip_gps g JOIN tta_trips t ON t.i_trip_no = g.i_trip_no
    WHERE t.s_trip_scope='ZONAL' GROUP BY g.i_trip_no HAVING COUNT(*) > 500 ORDER BY g.i_trip_no DESC LIMIT 2""")]
trips = [29170599] + gps_trips
cmpd = api("/tta/compare", trips=",".join(map(str, trips)))
for t in cmpd["trips"]:
    no = t["overview"]["trip_no"]
    # feed sends 0 for a trip that never arrived / was never released: unknown, not 0
    m = sql("""SELECT CASE WHEN t.dt_trip_ata IS NULL AND m.i_transit_time_min = 0 THEN NULL ELSE m.i_transit_time_min END tr,
                      CASE WHEN m.dt_ata_out IS NULL AND m.i_detention_min = 0 THEN NULL ELSE m.i_detention_min END det
               FROM tta_trips t JOIN tta_trip_metrics m ON m.i_trip_no = t.i_trip_no WHERE t.i_trip_no=%s""", (no,))
    m = m[0] if m else {"tr": None, "det": None}
    check(f"Trip compare {no} transit min", t["overview"]["kpis"]["transit_time_min"], m["tr"])
    check(f"Trip compare {no} detention min", t["overview"]["kpis"]["detention_min"], m["det"])
    g = sql("SELECT (MAX(COALESCE(i_cdist,0))-MIN(COALESCE(i_cdist,0)))/1000 d, COUNT(*) n FROM tta_trip_gps WHERE i_trip_no=%s", (no,))[0]
    # no pings -> the endpoint's documented 0.0 sentinel (finding F9)
    check(f"Trip compare {no} GPS distance km ({g['n']} pings)", t["overview"]["kpis"]["distance_km"],
          0.0 if not g["n"] else round(float(g["d"]), 2), 0.01)

# ==========================================================================
# Consignors (legacy `trips`, ZONAL only, all-time)
# ==========================================================================
ov = api("/consignors/overview")
raw = sql("""SELECT COUNT(*) n, ROUND(SUM(trip_km),1) km, ROUND(AVG(avg_speed_kmph),1) spd,
             ROUND(100*SUM(eta_met)/COUNT(eta_met),1) otd, COUNT(eta_met) known,
             COUNT(DISTINCT customer_id) cne, COUNT(DISTINCT destination_id) dst,
             COUNT(DISTINCT vehicle_id) veh, COUNT(DISTINCT driver_id) drv, MAX(trip_start) last
             FROM trips WHERE cnr_id=%s""", (CNR,))[0]
check("Consignor list rows", ov["total"], one("SELECT COUNT(DISTINCT cnr_id) FROM trips"))
r = ov["data"][0]
for a_, s_ in (("trips", "n"), ("total_km", "km"), ("avg_speed", "spd"), ("otd_pct", "otd"),
               ("consignees", "cne"), ("destinations", "dst"), ("vehicles", "veh"), ("drivers", "drv")):
    check(f"Consignor list 540 {a_}", r[a_], raw[s_], 0.1 if a_ in ("avg_speed", "otd_pct", "total_km") else 0)
check("Consignor list 540 last_trip", r["last_trip"], str(raw["last"]))
check("Consignor list 540 name = consignors master", r["name"], one("SELECT s_cnr_name FROM consignors WHERE i_cnr_id=%s", (CNR,)))
check("Consignor list scoped(540) = unscoped raw", api("/consignors/overview", consignor_id=CNR)["data"][0]["trips"], raw["n"])

det = api(f"/consignors/{CNR}/detail")
k = det["kpis"]
dur = one("SELECT ROUND(AVG(trip_duration_minutes),1) FROM trips WHERE cnr_id=%s", (CNR,))
for a_, s_ in (("trips", raw["n"]), ("otd_pct", raw["otd"]), ("total_km", raw["km"]), ("avg_speed", raw["spd"]),
               ("avg_duration_min", dur), ("destinations", raw["dst"]), ("vehicles", raw["veh"]), ("drivers", raw["drv"])):
    check(f"Consignor detail 540 {a_}", k[a_], s_, 0.1 if isinstance(s_, float) or a_ in ("total_km", "avg_duration_min") else 0)
mon = sql("""SELECT DATE_FORMAT(trip_start,'%%Y-%%m') mo, COUNT(*) n, ROUND(100*SUM(eta_met)/COUNT(eta_met),1) o
             FROM trips WHERE cnr_id=%s AND trip_start IS NOT NULL GROUP BY 1 ORDER BY 1""", (CNR,))
check("Consignor detail 540 monthly (month,trips,otd)", [(m["month"], m["trips"], float(m["otd_pct"])) for m in det["monthly"]],
      [(m["mo"], m["n"], float(m["o"])) for m in mon])
dl = {r["s"]: r["n"] for r in sql("""SELECT COALESCE(m.s_delivery_status,'Unknown') s, COUNT(*) n FROM trips t
      LEFT JOIN tta_trip_metrics m ON m.i_trip_no = CAST(t.dispatch_entry_no AS UNSIGNED) WHERE t.cnr_id=%s GROUP BY 1""", (CNR,))}
check("Consignor detail 540 delivery donut", {d["status"]: d["trips"] for d in det["delivery"]}, dl)
check("Consignor detail 540 delivery donut sums to trips", sum(d["trips"] for d in det["delivery"]), raw["n"])
tc = sql("""SELECT c.cne_name n, COUNT(*) t, ROUND(100*SUM(eta_met)/COUNT(eta_met),1) o FROM trips t JOIN customers c ON c.id=t.customer_id
            WHERE t.cnr_id=%s AND c.cne_name<>'' GROUP BY c.cne_name ORDER BY t DESC LIMIT 1""", (CNR,))[0]
check("Consignor detail 540 top consignee", (det["top_consignees"][0]["consignee"], det["top_consignees"][0]["trips"], det["top_consignees"][0]["otd_pct"]),
      (tc["n"], tc["t"], float(tc["o"])))
rt = sql("""SELECT lo.name o, ld.name d, COUNT(*) t FROM trips t JOIN locations lo ON lo.id=t.origin_id
            JOIN locations ld ON ld.id=t.destination_id WHERE t.cnr_id=%s GROUP BY lo.name, ld.name ORDER BY t DESC LIMIT 1""", (CNR,))[0]
check("Consignor detail 540 top route", (det["top_routes"][0]["origin"], det["top_routes"][0]["destination"], det["top_routes"][0]["trips"]),
      (rt["o"], rt["d"], rt["t"]))
check("Consignor detail 540 recent trips with NULL eta_met (badge must show Unknown)",
      sum(1 for t in det["recent_trips"] if t["eta_met"] is None),
      one("SELECT SUM(eta_met IS NULL) FROM (SELECT eta_met FROM trips WHERE cnr_id=%s ORDER BY trip_start DESC LIMIT 20) x", (CNR,)))
check("Consignor detail scoped(540) trips = raw cnr_id", api(f"/consignors/{CNR}/detail", consignor_id=CNR)["kpis"]["trips"], raw["n"])

# ==========================================================================
# Consignees
# ==========================================================================
cl = api("/consignees")
rows = sql("""SELECT c.cne_name n, COUNT(*) t, SUM(t.eta_met) on_t, COUNT(t.eta_met) known
              FROM trips t JOIN customers c ON c.id=t.customer_id WHERE c.cne_name<>'' GROUP BY c.cne_name""")
check("Consignee list count", cl["total"], len(rows))
check("Consignee list Total Trips (sum of rows)", sum(r["trips"] for r in cl["data"]), sum(r["t"] for r in rows))
known = sum(r["otd_known_trips"] for r in cl["data"])
ui_fleet = sum((r["otd_pct"] or 0) * r["otd_known_trips"] for r in cl["data"]) / known
check("Consignee list Fleet On-Time (weighted by known outcome, as UI now computes)", round(ui_fleet, 1),
      round(100 * float(sum(r["on_t"] or 0 for r in rows)) / sum(r["known"] for r in rows), 1), 0.1)
check("Consignee list scoped(540) count = unscoped", api("/consignees", consignor_id=CNR)["total"], len(rows))
for name in (TATA, OTHER_CONSIGNEE):
    d = api("/consignees/" + urllib.parse.quote(name, safe=""))
    s = sql("""SELECT COUNT(*) n, ROUND(100*SUM(eta_met)/COUNT(eta_met),1) o, COUNT(eta_met) kn, ROUND(SUM(trip_km),1) km,
               ROUND(AVG(avg_speed_kmph),1) spd, ROUND(AVG(trip_duration_minutes),1) dur,
               COUNT(DISTINCT destination_id) dst, COUNT(DISTINCT vehicle_id) veh, COUNT(DISTINCT driver_id) drv
               FROM trips WHERE customer_id IN (SELECT id FROM customers WHERE cne_name=%s)""", (name,))[0]
    k = d["kpis"]
    check(f"Consignee {name} trips/otd/km/speed/dur/dest/veh/drv",
          (k["trips"], k["otd_pct"], k["total_km"], k["avg_speed"], k["avg_duration_min"], k["destinations"], k["vehicles"], k["drivers"]),
          (s["n"], s["o"] and float(s["o"]), s["km"] and float(s["km"]), s["spd"] and float(s["spd"]), s["dur"] and float(s["dur"]), s["dst"], s["veh"], s["drv"]))
    mon = sql("""SELECT DATE_FORMAT(trip_start,'%%Y-%%m') mo, COUNT(*) n FROM trips
                 WHERE customer_id IN (SELECT id FROM customers WHERE cne_name=%s) GROUP BY 1 ORDER BY 1""", (name,))
    check(f"Consignee {name} monthly trips", [(m["month"], m["trips"]) for m in d["monthly"]], [(m["mo"], m["n"]) for m in mon])
    check(f"Consignee {name} delivery donut sums to trips", sum(x["trips"] for x in d["delivery"]), s["n"])
    check(f"Consignee {name} scoped(540) = raw", api("/consignees/" + urllib.parse.quote(name, safe=""), consignor_id=CNR)["kpis"]["trips"], s["n"])

# drill-downs behind the partner cards must reconcile with the card (ZONAL-only `trips`)
dr = api("/drilldown/analytics.trips", mode="all", limit=1, trip_scopes="ZONAL", consignor_id=CNR)
check("Consignor 540 Total Trips drill (ZONAL + consignor id) = card", dr["total"], raw["n"])
dr = api("/drilldown/analytics.otd_pct", mode="exceptions", limit=1, trip_scopes="ZONAL", consignor_id=CNR)
check("Consignor 540 On-Time drill: trips with outcome / late = card denominators",
      (dr["total"], dr["matched"]), (raw["known"], raw["known"] - one("SELECT SUM(eta_met) FROM trips WHERE cnr_id=%s", (CNR,))))
dr = api("/drilldown/analytics.trips", mode="all", limit=1, trip_scopes="ZONAL")
check("Consignee list Total Trips drill (ZONAL) vs card (card drops 10 trips with no customer)",
      dr["total"], one("SELECT COUNT(*) FROM trips"))
for name in (TATA, OTHER_CONSIGNEE):
    dr = api("/drilldown/analytics.trips", mode="all", limit=1, trip_scopes="ZONAL", subject_type="consignee", subject_id=name)
    # card matches cne_name case-insensitively (MySQL ci collation); the drill must too
    check(f"Consignee {name} Total Trips drill (ZONAL, consignee subject) = card", dr["total"],
          one("SELECT COUNT(*) FROM trips WHERE customer_id IN (SELECT id FROM customers WHERE cne_name=%s)", (name,)))

# spelling variants: reported, never merged without a mapping
var = sql("""SELECT c.cne_name COLLATE utf8mb4_0900_bin n, COUNT(*) t FROM trips t JOIN customers c ON c.id=t.customer_id
             WHERE UPPER(c.cne_name) LIKE 'TATA STEEL L%%' OR UPPER(c.cne_name) LIKE 'M/S TATA STEEL L%%' GROUP BY 1 ORDER BY t DESC""")
print("    INFO names starting 'Tata Steel L' (spelling variants + stockyards/divisions; not merged, no mapping exists):",
      [(v["n"], v["t"]) for v in var], "total", sum(v["t"] for v in var))
done()
