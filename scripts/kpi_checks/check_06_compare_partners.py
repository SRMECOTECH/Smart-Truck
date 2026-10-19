"""06 - Compare & Benchmark / Transporters / Consignors / Consignees.

Every KPI on these pages, proved API vs independent SQL on the raw tables.

Transporter pages read tta_trips + tta_trip_metrics through pandas
(tta_dashboard.load_df). Here every per-trip derivation is re-done in SQL from
the raw tables, aggregated in SQL, and only medians / quantiles / percentile
ranks are finished in plain Python (no pandas, no import of the app's code).
Trip Compare replays the GPS trail in SQL (window functions on tta_trip_gps).
Consignor / Consignee pages read the legacy `trips` table; re-done in SQL too.

Windows: W1 = 2026-08, W2 = 2026-09 at the default scope (ZONAL; one feed at a
time since 2026-10-13, there is no ALL), plus W2 with trip_scope=LOCAL. On the
`trips`-table pages LOCAL is legitimately empty (local backfill pending).
Trip Compare is per trip.

    python scripts/kpi_checks/check_06_compare_partners.py
    KPI_OUT=<path.json> python ...        # where the per-KPI proof JSON goes
Read-only: GET requests and SELECTs only.
"""
import datetime
import decimal
import json
import math
import os
import statistics
import sys
import urllib.error
import urllib.parse

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _common  # noqa: E402
from _common import one, sql  # noqa: E402

sys.stdout.reconfigure(encoding="utf-8")

OUT = os.getenv("KPI_OUT", r"D:\SANJOY\SmartTruck\kpi_audit3\06_compare_partners.json")
WIN = {"W1": ("2026-08-01", "2026-08-31"), "W2": ("2026-09-01", "2026-09-30")}
CNR = 540
MANORATH = "M/s Manorath Services Private Ltd."
HIND = "Hind Transport"
TATA = "TATA STEEL LIMITED"
RUNGTA = "RUNGTA AGENCIES PRIVATE LIMITED"
COMPARE = [MANORATH, "KABRA TRANSPORT PVT. LTD.", "Virk Eenterprises"]
BIN = "COLLATE utf8mb4_0900_bin"           # pandas nunique is case-sensitive

TI = "backend/app/services/transporter_insights.py"
PI = "backend/app/services/partner_insights.py"
TA = "backend/app/services/tta_analysis.py"


# ==========================================================================
# proof plumbing
# ==========================================================================
def norm(v):
    if isinstance(v, decimal.Decimal):
        return float(v)
    if isinstance(v, (datetime.datetime, datetime.date)):
        return str(v)
    if isinstance(v, dict):
        return {str(k): norm(x) for k, x in v.items()}
    if isinstance(v, (list, tuple)):
        return [norm(x) for x in v]
    if isinstance(v, float) and math.isnan(v):
        return None
    return v


def same(a, b, tol=0.0):
    if a is None or b is None:
        return a is None and b is None
    if isinstance(a, bool) or isinstance(b, bool):
        return a == b
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        return abs(a - b) <= tol + 1e-9
    if isinstance(a, dict) and isinstance(b, dict):
        return a.keys() == b.keys() and all(same(a[k], b[k], tol) for k in a)
    if isinstance(a, list) and isinstance(b, list):
        return len(a) == len(b) and all(same(x, y, tol) for x, y in zip(a, b))
    return str(a) == str(b)


def show(v):
    v = norm(v)
    return v if isinstance(v, str) else json.dumps(v, ensure_ascii=False)


def call(path, **params):
    """GET; returns (the exact call string, parsed JSON or {'_http': code})."""
    params = {k: v for k, v in params.items() if v not in (None, "")}
    q = urllib.parse.urlencode(params)
    shown = f"/api/v1{path}" + (f"?{q}" if q else "")
    try:
        return shown, _common.api(path, **params)
    except urllib.error.HTTPError as e:
        return shown, {"_http": e.code}


def render(query, args=()):
    sql("SELECT 1")
    with _common._conn.cursor() as c:
        return " ".join(c.mogrify(query, args).split())


def q(query, args=()):
    """rows + the exact SQL text that ran."""
    return sql(query, args), render(query, args)


KPIS: dict = {}


def kpi(key, menu, tab, name, chart, objective, source, formula="", stats="OK", note="", verdict=None):
    if key not in KPIS:
        KPIS[key] = {"menu": menu, "tab": tab, "kpi": name, "chart": chart, "objective": objective,
                     "formula": formula, "source": source, "upstream": [], "proofs": [],
                     "stats": stats, "verdict": verdict, "note": note}
    return key


def fill(key, formula=None, upstream=None):
    if formula is not None:
        KPIS[key]["formula"] = formula
    if upstream is not None:
        KPIS[key]["upstream"] = [[str(a), str(norm(b))] for a, b in upstream]


def prove(key, window, scope, api_call, api_value, sql_text, sql_value, tol=0.0):
    a, s = norm(api_value), norm(sql_value)
    ok = same(a, s, tol)
    _common._results.append(ok)
    k = KPIS[key]
    print(f"{'MATCH   ' if ok else 'MISMATCH'} | {k['tab']} > {k['kpi']} [{window} {scope}] | "
          f"API={show(a)[:160]} | SQL={show(s)[:160]}")
    k["proofs"].append({"window": window, "scope": scope, "api_call": api_call, "api_value": show(a),
                        "sql": sql_text, "sql_value": show(s), "status": "MATCH" if ok else "MISMATCH"})
    return ok


def r1(v):
    return None if v is None else round(float(v), 1)


def r2(v):
    return None if v is None else round(float(v), 2)


def qtl(xs, p):
    """pandas Series.quantile (linear)."""
    xs = sorted(xs)
    h = (len(xs) - 1) * p
    lo = math.floor(h)
    return xs[lo] if lo + 1 >= len(xs) else xs[lo] + (h - lo) * (xs[lo + 1] - xs[lo])


# ==========================================================================
# Transporters: per-trip derivations in SQL (same rules load_df documents)
# ==========================================================================
TRIP_CTE = """
WITH b AS (
  SELECT UPPER(TRIM(t.s_trans_name)) AS k, t.i_trip_no, t.s_trip_scope AS scope,
    CASE WHEN m.i_transit_time_min > 0 THEN m.i_transit_time_min / 60 END AS tr,
    CASE WHEN t.dt_trip_eta > t.dt_trip_start
         THEN TIMESTAMPDIFF(SECOND, t.dt_trip_start, t.dt_trip_eta) / 3600 END AS pl,
    -- feed sends 00:00 detention before gate-out: unknown, not 0
    CASE WHEN m.dt_ata_out IS NULL AND m.i_detention_min = 0 THEN NULL ELSE m.i_detention_min END / 60 AS det,
    m.i_plant_vivo_min / 60 AS pv,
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
    CASE WHEN TRIM(COALESCE(t.s_asset_type, '')) IN ('', 'NONE') THEN 'UNSPECIFIED'
         WHEN UPPER(t.s_asset_type) LIKE '%%TRAILER%%' THEN 'TRAILER'
         WHEN UPPER(t.s_asset_type) REGEXP 'LCV|PICKUP|PICK UP|407|ACE|LIGHT|MINI' THEN 'LIGHT VEHICLE'
         WHEN UPPER(t.s_asset_type) REGEXP 'TRUCK|HYVA|TIPPER|TANKER|HEAVY|LPT|10 W|12 W|14 W|16 W|6 W|TAURUS'
              THEN 'HEAVY VEHICLE'
         ELSE 'SPEC/OTHER' END AS vc,
    m.s_delivery_status AS ds, m.s_tag AS dev,
    t.s_asset_id AS veh, t.s_driver_name AS drv, t.s_org_node_name AS org,
    t.s_dest_node_name AS dest, t.s_cnr_name AS cnr, t.dt_trip_start AS dept
  FROM tta_trips t LEFT JOIN tta_trip_metrics m ON m.i_trip_no = t.i_trip_no
  WHERE t.dt_trip_start >= %s AND t.dt_trip_start < %s + INTERVAL 1 DAY {extra}
)
"""


def cte(scope=""):
    return TRIP_CTE.replace("{extra}", f"AND t.s_trip_scope = '{scope}'" if scope else "")


def canon_names():
    """Display name per case-folded key = most used spelling, ALL-TIME (as load_df)."""
    rows = sql(f"""SELECT UPPER(TRIM(s_trans_name)) k, s_trans_name {BIN} n, COUNT(*) c
                   FROM tta_trips GROUP BY 1, 2 ORDER BY c DESC""")
    out = {}
    for r in rows:
        out.setdefault(r["k"], r["n"])
    return out


CANON = canon_names()
# sample carriers: present in ZONAL W1, ZONAL W2 and LOCAL W2 (since 2026-10-13 feeds are never mixed)
MANORATH = CANON["SIDHU TRAILOR SERVICE"]
COMPARE = [CANON[x] for x in ("KABRA TRANSPORT PVT. LTD.", "SIDHU TRAILOR SERVICE", "VIRK CARGO MOVERS")]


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


SC_SQL = """
  SELECT k, COUNT(*) trips,
    ROUND(100 * AVG(ot), 1) otd, COUNT(ot) otd_n, SUM(ot) otd_on,
    AVG(tr) tr, AVG(pl) pl, AVG(tr - pl) sv_h, AVG(det) det, AVG(pv) pv, AVG(lead_h) lead_h,
    AVG(km) avg_km, SUM(km) total_km, AVG(spd) spd,
    COALESCE(SUM(sv), 0) viol, COUNT(sv) viol_n, AVG(up) up,
    100 * SUM(om = 'Market') / NULLIF(COUNT(om), 0) mkt,
    COUNT(DISTINCT veh {BIN}) vehicles, COUNT(DISTINCT drv {BIN}) drivers,
    COUNT(DISTINCT dest {BIN}) destinations, COUNT(DISTINCT cnr {BIN}) consignors,
    COUNT(DISTINCT DATE(dept)) active_days, DATE(MIN(dept)) first_trip, DATE(MAX(dept)) last_trip,
    AVG(CASE WHEN ot = 0 THEN dd END) late_h
  FROM b GROUP BY k""".replace("{BIN}", BIN)


def scorecard(win, scope="", min_trips=3):
    """Independent scorecard: (dict canonical-name -> row, exact SQL)."""
    rows, text = q(cte(scope) + SC_SQL, win)
    med = {}
    for r in sql(cte(scope) + "SELECT k, tr FROM b WHERE tr IS NOT NULL", win):
        med.setdefault(r["k"], []).append(float(r["tr"]))
    total = sum(r["trips"] for r in rows)
    sc = {}
    for r in rows:
        n = CANON[r["k"]]
        sc[n] = {
            "name": n, "trips": r["trips"], "otd_pct": r1(r["otd"]), "otd_n": r["otd_n"],
            "otd_on": int(r["otd_on"] or 0),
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
    weights = [("otd_pct", False, .40), ("schedule_variance_hours", True, .15),
               ("avg_detention_hours", True, .15), ("violations_per_trip", True, .15),
               ("avg_gps_uptime", False, .15)]
    qd = [r for r in sc.values() if r["trips"] >= min_trips]
    num = [0.0] * len(qd)
    den = 0.0
    measured = [False] * len(qd)
    for col, low, w in weights:
        vals = [r[col] for r in qd]
        if sum(v is not None for v in vals) < 2:
            continue
        pr = pct_rank(vals, ascending=not low)
        num = [a_ + w * (0.5 if p is None else p) for a_, p in zip(num, pr)]
        den += w
        measured = [m_ or v is not None for m_, v in zip(measured, vals)]
    for r, s, m_ in zip(qd, num, measured):
        r["score"] = round(100 * s / den, 1) if (m_ and den) else None
    scored = [r for r in qd if r["score"] is not None]
    for r in sc.values():
        r.setdefault("score", None)
        s = r["score"]
        r["grade"] = "—" if s is None else next((g for c, g in [(80, "A"), (65, "B"), (50, "C"), (35, "D")] if s >= c), "E")
        r["rank"] = None if s is None else 1 + sum(1 for o in scored if o["score"] > s)
        r["qualified"] = r["trips"] >= min_trips
    return sc, text


def fleet_of(sc, win, scope=""):
    qd = [r for r in sc.values() if r["qualified"]] or list(sc.values())

    def med(c):
        v = [r[c] for r in qd if r[c] is not None]
        return r1(statistics.median(v)) if v else None
    agg, text = q(cte(scope) + "SELECT COUNT(*) n, ROUND(100*AVG(ot),1) otd, COUNT(ot) known, SUM(ot) ontime, "
                  "SUM(km) km, COUNT(km) km_n FROM b", win)
    agg = agg[0]
    shares = sorted((r["share_pct"] for r in sc.values()), reverse=True)
    return {"transporters": len(sc), "qualified": sum(r["qualified"] for r in sc.values()), "trips": agg["n"],
            "otd_pct": r1(agg["otd"]), "median_otd_pct": med("otd_pct"),
            "median_transit_hours": med("avg_transit_hours"),
            "median_schedule_variance_hours": med("schedule_variance_hours"),
            "median_detention_hours": med("avg_detention_hours"),
            "median_dispatch_lead_hours": med("avg_dispatch_lead_hours"),
            "median_violations_per_trip": med("violations_per_trip"),
            "median_gps_uptime": med("avg_gps_uptime"), "median_speed_kmph": med("avg_speed_kmph"),
            "total_km": None if agg["km"] is None else round(float(agg["km"])),
            "top3_share_pct": round(sum(shares[:3]), 1),
            "hhi": round(sum((s / 100) ** 2 for s in shares) * 10000),
            "_known": agg["known"], "_ontime": int(agg["ontime"] or 0), "_km_n": agg["km_n"]}, text


# column -> (label on the List page or None, label on Compare head-to-head or None, better)
COLS = {
    "grade": ("Grade", "Grade", None), "score": ("Score", "Composite score", "high"),
    "rank": (None, "Rank in fleet", "low"), "trips": ("Trips", "Trips", "high"),
    "share_pct": ("Share", "Share of freight", None), "active_days": (None, "Active days", "high"),
    "vehicles": ("Vehicles", "Vehicles deployed", "high"),
    "trips_per_vehicle": (None, "Trips per vehicle", "high"),
    "destinations": ("Dests", "Destinations served", "high"),
    "total_km": ("Distance", "Total distance", "high"), "otd_pct": ("On-Time %", "On-time delivery", "high"),
    "schedule_variance_hours": ("Vs plan", "Vs own promised ETA", "low"),
    "avg_delay_when_late_hours": (None, "Avg slip when late", "low"),
    "avg_transit_hours": ("Transit", "Avg transit", "low"),
    "median_transit_hours": (None, "Median transit", "low"),
    "avg_detention_hours": ("Detention", "Detention at plant", "low"),
    "avg_plant_vivo_hours": (None, "Plant-to-VIVO", "low"),
    "avg_dispatch_lead_hours": (None, "Dispatch lead", "low"),
    "avg_distance_km": (None, "Avg trip distance", None), "avg_speed_kmph": (None, "Avg speed", "high"),
    "market_pct": (None, "Market (hired) trucks", None),
    "violations_per_trip": ("Alerts/trip", "Speed alerts / trip", "low"),
    "speed_violations": (None, "Speed alerts (total)", None),
    "avg_gps_uptime": ("GPS %", "GPS uptime", "high"), "drivers": (None, "Drivers seen", None),
    "last_trip": ("Last Trip", None, None),
    # returned by the API and documented, not drawn as a column today
    "avg_planned_transit_hours": (None, None, None), "consignors": (None, None, None),
    "first_trip": (None, None, None),
}
COL_FORMULA = {
    "trips": "COUNT(trips) per case-folded carrier name",
    "share_pct": "100 * carrier trips / trips with a carrier",
    "otd_pct": "100 * on-time / trips with a known outcome (status 'on time'=1, 'delay'=0, else delivery delta <= 0)",
    "avg_transit_hours": "mean(i_transit_time_min/60) over trips with transit > 0",
    "median_transit_hours": "median(i_transit_time_min/60) over trips with transit > 0",
    "avg_planned_transit_hours": "mean(ETA - departure) in h where > 0",
    "schedule_variance_hours": "mean over trips with both of (transit h - planned h)",
    "avg_detention_hours": "mean(i_detention_min/60) over trips that report it (ZONAL)",
    "avg_plant_vivo_hours": "mean(i_plant_vivo_min/60)",
    "avg_dispatch_lead_hours": "mean(departure - booking) in h, negatives dropped",
    "avg_distance_km": "mean(d_distance_travelled_km)",
    "total_km": "sum(d_distance_travelled_km), null when no trip has distance",
    "avg_speed_kmph": "mean of km / moving h per trip, kept in (1, 110]",
    "speed_violations": "sum(i_speed_violation)",
    "violations_per_trip": "sum(i_speed_violation) / trips that report it",
    "avg_gps_uptime": "mean(d_uptime_pct)",
    "market_pct": "100 * Market / trips with a known own/market value",
    "vehicles": "distinct s_asset_id", "drivers": "distinct s_driver_name",
    "destinations": "distinct s_dest_node_name", "consignors": "distinct s_cnr_name",
    "active_days": "distinct departure dates", "first_trip": "min departure date",
    "last_trip": "max departure date", "avg_delay_when_late_hours": "mean(delivery delta h) over late trips",
    "trips_per_vehicle": "trips / vehicles",
    "score": "100 * sum(w * percentile rank) / sum(w); w OTD .40, vs-plan .15, detention .15, alerts/trip .15, "
             "GPS .15; ranks over carriers with >= 3 trips, missing = 0.5, unscored when nothing measured",
    "grade": "A >= 80, B >= 65, C >= 50, D >= 35, else E (from score)",
    "rank": "1 + carriers with a higher score",
}

TTA_VARIANTS = [("W1", "default", "ZONAL"), ("W2", "default", "ZONAL"), ("W2", "LOCAL", "LOCAL")]


def tta_params(wtag, scope):
    d0, d1 = WIN[wtag]
    return {"date_from": d0, "date_to": d1, "trip_scope": "LOCAL" if scope == "LOCAL" else None}


SC, FLEET, SCSQL, FLSQL = {}, {}, {}, {}
for wtag, stag, scope in TTA_VARIANTS:
    SC[(wtag, stag)], SCSQL[(wtag, stag)] = scorecard(WIN[wtag], scope)
    FLEET[(wtag, stag)], FLSQL[(wtag, stag)] = fleet_of(SC[(wtag, stag)], WIN[wtag], scope)

SCORE_NOTE = (" Scorecard SQL + plain-Python median and percentile rank (pandas rank pct, average ties) "
              "in scripts/kpi_checks/check_06_compare_partners.py.")

# ==========================================================================
# Transporters > Transporter List
# ==========================================================================
M_T, T_L = "Transporters", "Transporter List"
SRC_L = f"GET /api/v1/transporters -> backend/app/api/transporters.py:15 -> {TI}:194 list_transporters (_scorecard :101, _fleet_benchmark :167)"
kpi("tl_carriers", M_T, T_L, "Carriers", "KPI card", "number of carriers in the window", SRC_L,
    stats="Overstated: punctuation variants of one company still count twice (F1).")
kpi("tl_trips", M_T, T_L, "Trips", "KPI card", "trips in the window (both feeds by default)", SRC_L)
kpi("tl_otd", M_T, T_L, "Fleet On-Time", "KPI card", "fleet on-time delivery %", SRC_L,
    stats="Denominator is trips with a known outcome only; the card does not say how few that is (F5).")
kpi("tl_distance", M_T, T_L, "Distance", "KPI card", "total km in the window", SRC_L,
    stats="OK (F14 fixed: no distance in scope now shows '-', not 0 km).",
    note="LOCAL trips carry no distance.")
kpi("tl_top3", M_T, T_L, "Top-3 Share (+ HHI)", "KPI card", "freight concentration", SRC_L,
    stats="HHI built from shares already rounded to 0.1 (error < 1 point); understated while names are split (F1).")
for col, (lbl, _, _) in COLS.items():
    if lbl:
        kpi(f"tl_col_{col}", M_T, T_L, f"Scorecard column: {lbl}", "table column",
            f"per-carrier {lbl}", SRC_L, formula=COL_FORMULA.get(col, ""),
            stats=("Imputed 0.5 percentile for missing axes drives scores of LOCAL-heavy carriers (F13)."
                   if col in ("score", "grade") else "OK"),
            note="Every carrier in the window compared." + (SCORE_NOTE if col in ("score", "grade") else ""))
SRC_O = f"GET /api/v1/transporters/analytics/overview -> backend/app/api/transporters.py:44 -> {TI}:302 overview_analytics"
kpi("tl_best", M_T, T_L, "Best Overall Score / Needs Attention", "HBar", "top / bottom 10 scored carriers",
    SRC_L + " ; frontend/src/pages/TransporterList.tsx:82-86")
kpi("tl_trends", M_T, T_L, "Volume Split / On-Time Trend / Transit Trend", "stacked bar / lines",
    "per-period movement of the top 8 carriers by trips", SRC_O)
kpi("tl_heatmap", M_T, T_L, "On-Time Consistency", "matrix", "OTD per month for the top 8 carriers",
    SRC_O + " -> backend/app/services/tta_dashboard.py:489 heatmap_pivot")
kpi("tl_box", M_T, T_L, "Transit-Time Spread / Detention Spread", "box plots",
    "distribution per carrier (top 8 by count of non-null values)",
    SRC_O + " -> backend/app/services/tta_dashboard.py:563 boxplot",
    stats="The 8 carriers here are picked by non-null count, not trips, so differ from the trend charts (L7).")
kpi("tl_mix", M_T, T_L, "Own vs Market / Vehicle Categories / Delivery Outcomes by Carrier", "stacked bars (counts)",
    "mix per top-8 carrier", SRC_O + f" -> {TI}:238 _stack",
    stats="Bars count known values only, so LOCAL-heavy carriers have short bars (label, open).")
kpi("tl_movers", M_T, T_L, "Improving vs Slipping", "HBar", "OTD change vs the previous equal-length window",
    SRC_O + f" -> {TI}:249 _movers",
    stats="Previous window has no minimum trip count and is anchored on the first/last departure, not the requested dates (L8).")
kpi("tl_pareto", M_T, T_L, "Freight Concentration (Pareto)", "bar + cumulative line",
    "how few carriers carry most freight", SRC_L + " ; frontend/src/pages/TransporterList.tsx:100-108",
    stats="Split names flatten the curve (F1).")
kpi("tl_lanes", M_T, T_L, "Single-Carrier Lanes", "table", "lanes exposed to one carrier",
    SRC_O + f" -> {TI}:277 _lane_dependency")
kpi("tl_rankings", M_T, T_L, "Speed Alerts per Trip / GPS Uptime rankings", "HBar",
    "worst 10 carriers on alerts and GPS", SRC_L + " ; frontend/src/pages/TransporterList.tsx:110-117")
kpi("tl_radar", M_T, T_L, "Risk Map / Comparison radar / Freight Share Treemap", "bubble / radar / treemap",
    "shape of the carriers", SRC_L + " ; frontend/src/pages/TransporterList.tsx:88-144",
    note="Pure frontend arithmetic on scorecard columns proved above; proof re-runs the radar min-max on API rows vs SQL rows.")


def radar(rows, names, axes, missing_val):
    out = {}
    for key, inv in axes:
        vals = [r[key] for r in rows if r.get(key) is not None]
        lo, hi = (min(vals), max(vals)) if vals else (0, 0)
        for n in names:
            v = next((r.get(key) for r in rows if r["name"] == n), None)
            if v is None or hi == lo:
                out[f"{key}|{n}"] = missing_val(v)
                continue
            x = 100 * (v - lo) / (hi - lo)
            out[f"{key}|{n}"] = round(100 - x if inv else x)
    return out


def nonnull(g):
    """periods where every carrier value is null are not returned (pandas pivot_table drops them)"""
    return [p for p in g if any(v is not None for k_, v in p.items() if k_ != "period")]


def coldict(rows, col):
    return {r["name"]: r.get(col) for r in rows}


for wtag, stag, scope in TTA_VARIANTS:
    sc, fl, wk = SC[(wtag, stag)], FLEET[(wtag, stag)], (wtag, stag)
    c_, d = call("/transporters", **tta_params(wtag, scope))
    rows = d.get("data", [])
    afl = d.get("fleet", {})
    prove("tl_carriers", wtag, stag, c_, afl.get("transporters"), SCSQL[wk], fl["transporters"])
    prove("tl_trips", wtag, stag, c_, afl.get("trips"), FLSQL[wk], fl["trips"])
    prove("tl_otd", wtag, stag, c_, afl.get("otd_pct"), FLSQL[wk], fl["otd_pct"], 0.1)
    prove("tl_distance", wtag, stag, c_, afl.get("total_km"), FLSQL[wk], fl["total_km"], 1)
    prove("tl_top3", wtag, stag, c_, [afl.get("top3_share_pct"), afl.get("hhi")], SCSQL[wk],
          [fl["top3_share_pct"], fl["hhi"]], 1)
    if wtag == "W1" and stag == "default":
        fill("tl_carriers", f"count of case-folded s_trans_name = {fl['transporters']}",
             [["case-folded carrier names (W1)", fl["transporters"]],
              ["raw spellings (W1)", one("SELECT COUNT(DISTINCT s_trans_name " + BIN + ") FROM tta_trips WHERE dt_trip_start>=%s AND dt_trip_start<%s + INTERVAL 1 DAY", WIN["W1"])]])
        fill("tl_trips", f"COUNT(*) tta_trips with departure in W1 = {fl['trips']}",
             [["tta_trips W1", fl["trips"]]] + [[f"of which {r['s']}", r["n"]] for r in sql(
                 "SELECT s_trip_scope s, COUNT(*) n FROM tta_trips WHERE dt_trip_start>=%s AND dt_trip_start<%s + INTERVAL 1 DAY GROUP BY 1", WIN["W1"])])
        fill("tl_otd", f"100 * {fl['_ontime']} / {fl['_known']} = {fl['otd_pct']}",
             [["trips (W1)", fl["trips"]], ["with a known outcome", fl["_known"]], ["on time", fl["_ontime"]]])
        fill("tl_distance", f"sum(d_distance_travelled_km) over {fl['_km_n']} trips = {fl['total_km']}",
             [["trips with distance (W1)", fl["_km_n"]], ["sum km", fl["total_km"]]])
        top = sorted((r["share_pct"] for r in sc.values()), reverse=True)[:3]
        fill("tl_top3", f"{' + '.join(map(str, top))} = {fl['top3_share_pct']} ; HHI = 10000 * sum((share/100)^2) = {fl['hhi']}",
             [["top three shares %", top]])
    for col, (lbl, _, _) in COLS.items():
        if not lbl:
            continue
        tol = 1 if col == "total_km" else 0.1
        prove(f"tl_col_{col}", wtag, stag, c_, coldict(rows, col), SCSQL[wk],
              {n: r[col] for n, r in sc.items()}, tol)
        if wtag == "W1" and stag == "default" and MANORATH in sc:
            m = sc[MANORATH]
            fill(f"tl_col_{col}", f"{COL_FORMULA.get(col, '')} ; W1 {MANORATH} = {m[col]}",
                 [[f"{MANORATH} trips (W1)", m["trips"]], ["with known outcome", m["otd_n"]],
                  ["on time", m["otd_on"]]])
    # best / needs attention
    scored = [r for r in rows if r.get("score") is not None]
    sq = [r for r in sc.values() if r["score"] is not None]
    # equal scores: the page keeps API order (trips desc); both sides here break ties by name
    def bw(rr):
        return {"best": [(r["name"], r["score"]) for r in sorted(rr, key=lambda r: (-r["score"], r["name"]))[:10]],
                "worst": [(r["name"], r["score"]) for r in sorted(rr, key=lambda r: (r["score"], r["name"]))[:10]]}
    prove("tl_best", wtag, stag, c_, bw(scored), SCSQL[wk], bw(sq), 0.1)
    # pareto (frontend math)
    def pareto(rr):
        tot = sum(r["trips"] for r in rr) or 1
        cum, out = 0, []
        for r in sorted(rr, key=lambda r: -r["trips"])[:15]:
            cum += r["trips"]
            out.append([r["trips"], round(1000 * cum / tot) / 10])
        return out
    prove("tl_pareto", wtag, stag, c_, pareto(rows), SCSQL[wk], pareto(list(sc.values())), 0.1)
    # rankings (frontend math)
    def rankings(rr):
        a = sorted([r for r in rr if r.get("violations_per_trip") is not None], key=lambda r: -r["violations_per_trip"])[:10]
        g = sorted([r for r in rr if r.get("avg_gps_uptime") is not None], key=lambda r: r["avg_gps_uptime"])[:10]
        return {"alerts": [r["violations_per_trip"] for r in a], "gps": [r["avg_gps_uptime"] for r in g]}
    prove("tl_rankings", wtag, stag, c_, rankings(rows), SCSQL[wk], rankings(list(sc.values())), 0.1)
    axes = [("otd_pct", False), ("avg_transit_hours", True), ("avg_detention_hours", True),
            ("violations_per_trip", True), ("avg_gps_uptime", False), ("schedule_variance_hours", True)]
    pool_a = [r for r in rows if r.get("score") is not None] or rows
    pool_s = [r for r in sc.values() if r["score"] is not None] or list(sc.values())
    pick = [r["name"] for r in pool_a[:3]]   # page default: first 3 of the pool (API order = trips desc)
    prove("tl_radar", wtag, stag, c_, radar(pool_a, pick, axes, lambda v: 50), SCSQL[wk],
          radar(pool_s, pick, axes, lambda v: 50), 1)

    # ---------------- analytics overview ----------------
    c_, ov = call("/transporters/analytics/overview", granularity="M", **tta_params(wtag, scope))
    top8 = [r["name"] for r in sorted(sc.values(), key=lambda r: -r["trips"])[:8]]
    keys8 = tuple(n.upper() for n in top8) or ("",)
    ph = ",".join(["%s"] * len(keys8))
    tr_rows, tr_sql = q(cte(scope) + f"""SELECT k, DATE_FORMAT(dept,'%%Y-%%m') mo, COUNT(*) n,
        ROUND(100*AVG(ot),1) o, ROUND(AVG(tr),1) t FROM b WHERE k IN ({ph}) GROUP BY k, mo ORDER BY mo""",
                       (*WIN[wtag], *keys8))
    months = sorted({r["mo"] for r in tr_rows})

    def grid(field, zero):
        return [{"period": mo, **{CANON[k]: next((r[field] for r in tr_rows if r["k"] == k and r["mo"] == mo), zero)
                                  for k in keys8}} for mo in months]

    def api_grid(lst):
        return [{"period": p["period"], **{n: p.get(n) for n in top8}} for p in lst]
    prove("tl_trends", wtag, stag, c_,
          {"top_names": ov.get("top_names"), "trips": api_grid(ov.get("trend_trips", [])),
           "otd": api_grid(ov.get("trend_otd", [])), "transit": api_grid(ov.get("trend_transit", []))},
          tr_sql, {"top_names": top8, "trips": grid("n", 0), "otd": nonnull(grid("o", None)), "transit": nonnull(grid("t", None))}, 0.1)
    hm = ov.get("heatmap_otd", {})
    api_hm = {f"{r}|{c}": v for r, vals in zip(hm.get("rows", []), hm.get("values", []))
              for c, v in zip(hm.get("cols", []), vals)}
    hm_cols = sorted({r["mo"] for r in tr_rows if r["o"] is not None})
    sql_hm = {f"{CANON[k]}|{mo}": next((float(r["o"]) for r in tr_rows if r["k"] == k and r["mo"] == mo and r["o"] is not None), None)
              for k in keys8 for mo in hm_cols}
    prove("tl_heatmap", wtag, stag, c_, api_hm, tr_sql, sql_hm, 0.1)
    # boxes: top 8 by non-null count
    box_api, box_sql, bsql = {}, {}, ""
    for key, colx in (("boxplot_transit", "tr"), ("boxplot_detention", "det")):
        vals_rows, bsql_ = q(cte(scope) + f"SELECT k, {colx} v FROM b WHERE {colx} IS NOT NULL AND k IS NOT NULL", WIN[wtag])
        bsql = bsql + " ; " + bsql_ if bsql else bsql_
        byk = {}
        for r in vals_rows:
            byk.setdefault(r["k"], []).append(float(r["v"]))
        topk = sorted(byk, key=lambda k: -len(byk[k]))[:8]
        box_sql[key] = {CANON[k]: [len(byk[k]), r2(qtl(byk[k], .25)), r2(qtl(byk[k], .5)), r2(qtl(byk[k], .75))]
                        for k in topk}
        box_api[key] = {b["group"]: [b["count"], b["q1"], b["median"], b["q3"]] for b in ov.get(key, [])}
    prove("tl_box", wtag, stag, c_, box_api, bsql, box_sql, 0.01)
    # mixes
    mx_rows, mx_sql = q(cte(scope) + f"""SELECT k, 'mix_own_market' f, om c, COUNT(*) n FROM b WHERE k IN ({ph}) AND om IS NOT NULL GROUP BY k, om
        UNION ALL SELECT k, 'mix_category', vc, COUNT(*) FROM b WHERE k IN ({ph}) GROUP BY k, vc
        UNION ALL SELECT k, 'mix_delivery', ds, COUNT(*) FROM b WHERE k IN ({ph}) AND ds IS NOT NULL GROUP BY k, ds""",
                        (*WIN[wtag], *keys8, *keys8, *keys8))
    mx_sql_v = {}
    for r in mx_rows:
        mx_sql_v.setdefault(r["f"], {}).setdefault(CANON[r["k"]], {})[str(r["c"])] = r["n"]
    mx_api_v = {}
    for f_ in ("mix_own_market", "mix_category", "mix_delivery"):
        for row in ov.get(f_, {}).get("rows", []):
            cats = {k: v for k, v in row.items() if k != "name" and v}
            if cats:
                mx_api_v.setdefault(f_, {})[row["name"]] = cats
    prove("tl_mix", wtag, stag, c_, mx_api_v, mx_sql, mx_sql_v)
    # movers
    span = sql(cte(scope) + "SELECT MIN(dept) a, MAX(dept) z FROM b", WIN[wtag])[0]
    if span["a"] is not None:
        prev_from = span["a"] - max(span["z"] - span["a"], datetime.timedelta(days=1))
        scope_sql = f"AND t.s_trip_scope = '{scope}'" if scope else ""
        pv_rows, pv_sql = q(f"""SELECT UPPER(TRIM(t.s_trans_name)) k, COUNT(*) n, ROUND(100*AVG(CASE
            WHEN LOWER(m.s_delivery_status) LIKE '%%on time%%' THEN 1 WHEN LOWER(m.s_delivery_status) LIKE '%%delay%%' THEN 0
            WHEN m.i_delivery_delta_min IS NOT NULL THEN (m.i_delivery_delta_min<=0) END),1) o
            FROM tta_trips t LEFT JOIN tta_trip_metrics m ON m.i_trip_no=t.i_trip_no
            WHERE t.dt_trip_start>=%s AND t.dt_trip_start<%s {scope_sql} GROUP BY 1""", (prev_from, span["a"]))
        prev = {r["k"]: r for r in pv_rows}
        mv_sql = []
        for n, r in sc.items():
            p = prev.get(n.upper())
            if r["trips"] >= 3 and p and p["o"] is not None and r["otd_pct"] is not None:
                mv_sql.append((n, p["n"], float(p["o"]), round(r["otd_pct"] - float(p["o"]), 1)))
        mv_sql.sort(key=lambda x: (-x[3], x[0]))
        mv_api = sorted(((m_["name"], m_["prev_trips"], m_["prev_otd_pct"], m_["otd_delta"]) for m_ in ov.get("movers", [])),
                        key=lambda x: (-x[3], x[0]))
        prove("tl_movers", wtag, stag, c_, mv_api, pv_sql, mv_sql, 0.1)
    # lane dependency
    ld_rows, ld_sql = q(cte(scope) + """SELECT CONCAT(COALESCE(org,'?'),' → ',dest) lane, COUNT(*) n, COUNT(DISTINCT k) c,
        ROUND(100*AVG(ot),1) o, ROUND(AVG(tr),1) t FROM b WHERE dest IS NOT NULL AND k IS NOT NULL
        GROUP BY lane ORDER BY c, n DESC""", WIN[wtag])
    api_ld = {r["lane"]: [r["trips"], r["carriers"], r["otd_pct"], r["avg_transit_hours"]] for r in ov.get("lane_dependency", [])}
    sql_ld = {r["lane"]: [r["n"], r["c"], r["o"], r["t"]] for r in ld_rows if r["lane"] in api_ld}
    prove("tl_lanes", wtag, stag, c_,
          {"rows": api_ld, "lanes_total": ov.get("lane_dependency_total"), "single": ov.get("single_carrier_lanes"),
           "top15_trip_counts": [r["trips"] for r in ov.get("lane_dependency", [])]},
          ld_sql,
          {"rows": sql_ld, "lanes_total": len(ld_rows), "single": sum(r["c"] == 1 for r in ld_rows),
           "top15_trip_counts": [r["n"] for r in ld_rows[:15]]}, 0.1)

# ==========================================================================
# Transporters > Transporter Detail (Manorath + Hind Transport)
# ==========================================================================
T_D = "Transporter Detail"
SRC_D = f"GET /api/v1/transporters/<name> -> backend/app/api/transporters.py:55 -> {TI}:581 transporter_detail"
DETAIL_CARDS = [("trips", "Trips"), ("otd_pct", "On-Time %"), ("score", "Composite Score"), ("total_km", "Distance"),
                ("avg_transit_hours", "Avg transit"), ("schedule_variance_hours", "Vs plan"),
                ("avg_detention_hours", "Detention"), ("avg_dispatch_lead_hours", "Dispatch lead"),
                ("avg_gps_uptime", "GPS uptime"), ("violations_per_trip", "Alerts / trip"),
                ("vehicles", "Vehicles"), ("drivers", "Drivers")]
for col, lbl in DETAIL_CARDS:
    kpi(f"td_{col}", M_T, T_D, lbl, "KPI card" if col in ("trips", "otd_pct", "score", "total_km") else "mini KPI",
        f"carrier {lbl}", SRC_D, formula=COL_FORMULA.get(col, ""),
        stats="Imputed mid-pack fill drives scores of LOCAL-heavy carriers (F13)." if col == "score" else "OK",
        note=f"Same scorecard row as the list; proved for {MANORATH} and {HIND}." + (SCORE_NOTE if col == "score" else ""))
kpi("td_rank", M_T, T_D, "Fleet rank (#rank of qualified)", "text", "position among scored carriers", SRC_D)
kpi("td_insights", M_T, T_D, "Assessment (insights) OTD gap", "bullets", "plain-English gap vs fleet median",
    SRC_D + f" -> {TI}:517 _insights", stats="'Better than typical' transit/alerts for LOCAL-heavy carriers reflects the trip mix, not quality (F5).")
kpi("td_median", M_T, T_D, "Against the Median Carrier (fleet medians)", "paired bars", "fleet benchmark medians",
    SRC_D + f" -> {TI}:167 _fleet_benchmark", note="Median over carriers with >= 3 trips.")
kpi("td_monthly", M_T, T_D, "Monthly Trend", "bar + lines", "per-month trips / OTD / transit / km", SRC_D + f" -> {TI}:380 _monthly")
kpi("td_donuts", M_T, T_D, "Delivery Outcomes / Own vs Market / Vehicle Categories donuts", "donuts",
    "mix of the carrier's trips incl. Unknown", SRC_D + f" -> {TI}:366 _mix")
kpi("td_lanes", M_T, T_D, "Lanes Served", "table", "per-lane trips/OTD/transit/vs-plan", SRC_D + f" -> {TI}:395 _lanes")
kpi("td_vehtab", M_T, T_D, "Vehicles Deployed / Drivers", "tables", "top vehicles and drivers by trips",
    SRC_D + f" -> {TI}:419,441 _vehicles/_drivers")
kpi("td_spread", M_T, T_D, "Transit-Time Spread / Detention Spread (Median, P90, IQR, CV)", "histogram + strip",
    "distribution of transit and detention", SRC_D + f" -> {TI}:460 _spread", note="Sample sd (ddof=1).")
kpi("td_rhythm", M_T, T_D, "Departure Rhythm", "weekday x hour heatmap", "when the carrier dispatches", SRC_D + f" -> {TI}:485 _rhythm")
kpi("td_peers", M_T, T_D, "Peer Ranking", "table", "qualified carriers ordered by score",
    SRC_D + " ; frontend/src/pages/TransporterDetail.tsx:301",
    stats="OK (L9 fixed: the '#' column renders the scorecard rank, ties share one, unscored shows '—').")
kpi("td_risk", M_T, T_D, "Worst Delays / Recent Trips", "tables", "worst late trips and newest trips",
    SRC_D + f" -> {TI}:508 _risk_trips")

for wtag, stag, scope in TTA_VARIANTS:
    sc, fl, wk = SC[(wtag, stag)], FLEET[(wtag, stag)], (wtag, stag)
    for name in (MANORATH, HIND):
        k = name.upper()
        c_, d = call("/transporters/" + urllib.parse.quote(name, safe=""), **tta_params(wtag, scope))
        tag = f"{stag} {name}"
        s = sc.get(name, {})
        kp = d.get("kpis", {})
        for col, _ in DETAIL_CARDS:
            prove(f"td_{col}", wtag, tag, c_, kp.get(col), SCSQL[wk], s.get(col), 1 if col == "total_km" else 0.1)
            if wtag == "W1" and stag == "default" and name == MANORATH:
                fill(f"td_{col}", f"{COL_FORMULA.get(col, '')} ; W1 {name} = {s.get(col)}",
                     [[f"{name} trips (W1)", s["trips"]], ["with known outcome", s["otd_n"]], ["on time", s["otd_on"]]])
        prove("td_rank", wtag, tag, c_, [kp.get("rank"), d.get("fleet", {}).get("qualified")], SCSQL[wk],
              [s.get("rank"), fl["qualified"]])
        ins = next((i["text"] for i in d.get("insights", []) if i["text"].startswith("On-time delivery")), None)
        if s.get("otd_pct") is not None and fl["median_otd_pct"]:
            gap = round(s["otd_pct"] - fl["median_otd_pct"], 1)
            exp = ("in line" if abs(gap) / fl["median_otd_pct"] < 0.05 else f"{abs(gap)} pp")
        else:
            exp = None
        got = None if ins is None else ("in line" if "in line" in ins else (exp if exp and f"{exp} " in ins else ins))
        prove("td_insights", wtag, tag, c_, got, SCSQL[wk], exp)
        meds = ["median_otd_pct", "median_transit_hours", "median_schedule_variance_hours", "median_detention_hours",
                "median_dispatch_lead_hours", "median_violations_per_trip", "median_gps_uptime", "median_speed_kmph"]
        prove("td_median", wtag, tag, c_, {m: d.get("fleet", {}).get(m) for m in meds}, SCSQL[wk],
              {m: fl[m] for m in meds}, 0.1)
        mon, mon_sql = q(cte(scope) + """SELECT DATE_FORMAT(dept,'%%Y-%%m') mo, COUNT(*) n, ROUND(100*AVG(ot),1) o,
            ROUND(AVG(tr),2) t, ROUND(AVG(det),2) dt, ROUND(SUM(km),2) km, COALESCE(SUM(sv),0) v
            FROM b WHERE k=%s GROUP BY 1 ORDER BY 1""", (*WIN[wtag], k))
        prove("td_monthly", wtag, tag, c_,
              [[m["month"], m["trips"], m["otd_pct"], m["avg_transit_hours"], m["avg_detention_hours"], m["total_km"], m["speed_violations"]]
               for m in d.get("monthly", [])], mon_sql,
              [[m["mo"], m["n"], m["o"], m["t"], m["dt"], m["km"], m["v"]] for m in mon], 0.01)
        dn, dn_sql = q(cte(scope) + """SELECT 'delivery' f, COALESCE(ds,'Unknown') c, COUNT(*) n FROM b WHERE k=%s GROUP BY 2
            UNION ALL SELECT 'own_market', COALESCE(om,'Unknown'), COUNT(*) FROM b WHERE k=%s GROUP BY 2
            UNION ALL SELECT 'vehicle_category', vc, COUNT(*) FROM b WHERE k=%s GROUP BY 2
            UNION ALL SELECT 'consignor_mix', COALESCE(cnr,'Unknown'), COUNT(*) FROM b WHERE k=%s GROUP BY 2
            UNION ALL SELECT 'device_type', COALESCE(dev,'Unknown'), COUNT(*) FROM b WHERE k=%s GROUP BY 2""",
                       (*WIN[wtag], k, k, k, k, k))
        sv_ = {}
        for r in dn:
            sv_.setdefault(r["f"], {})[r["c"]] = r["n"]
        prove("td_donuts", wtag, tag, c_,
              {f_: {m["name"]: m["trips"] for m in d.get(f_, [])} for f_ in sv_}, dn_sql, sv_)
        ln, ln_sql = q(cte(scope) + """SELECT CONCAT(org,' → ',dest) lane, COUNT(*) n, ROUND(100*AVG(ot),1) o,
            ROUND(AVG(tr),1) t, ROUND(AVG(tr-pl),1) s FROM b WHERE k=%s AND dest IS NOT NULL AND org IS NOT NULL
            GROUP BY org, dest ORDER BY n DESC""", (*WIN[wtag], k))
        api_l = {l["lane"]: [l["trips"], l["otd_pct"], l["avg_transit_hours"], l["schedule_variance_hours"]] for l in d.get("lanes", [])}
        prove("td_lanes", wtag, tag, c_,
              {"lanes": api_l, "trip_counts": [l["trips"] for l in d.get("lanes", [])]}, ln_sql,
              {"lanes": {l["lane"]: [l["n"], l["o"], l["t"], l["s"]] for l in ln if l["lane"] in api_l},
               "trip_counts": [l["n"] for l in ln[:12]]}, 0.1)
        vh, vh_sql = q(cte(scope) + """SELECT 'v' f, veh {BIN} x, COUNT(*) n, ROUND(100*AVG(ot),1) o FROM b WHERE k=%s AND veh IS NOT NULL GROUP BY x
            UNION ALL SELECT 'd', drv {BIN} x, COUNT(*), ROUND(100*AVG(ot),1) FROM b WHERE k=%s AND TRIM(COALESCE(drv,''))<>'' GROUP BY x""".replace("{BIN}", BIN),
                       (*WIN[wtag], k, k))
        vv = sorted([r for r in vh if r["f"] == "v"], key=lambda r: -r["n"])
        dv = sorted([r for r in vh if r["f"] == "d"], key=lambda r: -r["n"])
        av = {r["vehicle_no"]: [r["trips"], r["otd_pct"]] for r in d.get("vehicles", [])}
        ad = {r["name"]: [r["trips"], r["otd_pct"]] for r in d.get("drivers", [])}
        prove("td_vehtab", wtag, tag, c_,
              {"vehicles": av, "drivers": ad, "veh_counts": [r["trips"] for r in d.get("vehicles", [])],
               "drv_counts": [r["trips"] for r in d.get("drivers", [])]}, vh_sql,
              {"vehicles": {r["x"]: [r["n"], r["o"]] for r in vv if r["x"] in av},
               "drivers": {r["x"]: [r["n"], r["o"]] for r in dv if r["x"] in ad},
               "veh_counts": [r["n"] for r in vv[:12]], "drv_counts": [r["n"] for r in dv[:12]]}, 0.1)
        sp_sql_txt, sp_sql = "", {}
        for key, colx in (("transit_spread", "tr"), ("detention_spread", "det")):
            vals_r, t_ = q(cte(scope) + f"SELECT {colx} v FROM b WHERE k=%s AND {colx} IS NOT NULL", (*WIN[wtag], k))
            sp_sql_txt = sp_sql_txt + " ; " + t_ if sp_sql_txt else t_
            v = [float(r["v"]) for r in vals_r]
            sp_sql[key] = ({"count": len(v), "median": r2(qtl(v, .5)), "q1": r2(qtl(v, .25)), "q3": r2(qtl(v, .75)),
                            "p90": r2(qtl(v, .9)),
                            "cv_pct": r1(100 * statistics.stdev(v) / statistics.mean(v)) if statistics.mean(v) else None}
                           if len(v) >= 2 else {})
        prove("td_spread", wtag, tag, c_,
              {key: {x: d.get(key, {}).get("stats", {}).get(x) for x in sp_sql[key]} for key in sp_sql},
              sp_sql_txt, sp_sql, 0.01)
        rh, rh_sql = q(cte(scope) + "SELECT WEEKDAY(dept) w, HOUR(dept) h, COUNT(*) n FROM b WHERE k=%s GROUP BY 1, 2", (*WIN[wtag], k))
        mat = [[0] * 24 for _ in range(7)]
        for r in rh:
            mat[r["w"]][r["h"]] = r["n"]
        prove("td_rhythm", wtag, tag, c_, d.get("rhythm", {}).get("values"), rh_sql, mat)
        peers_api = [(p["name"], p["score"], p["grade"]) for p in d.get("peers", [])]
        peers_sql = [(r["name"], r["score"], r["grade"]) for r in sorted(
            (r for r in sc.values() if r["qualified"]), key=lambda r: (r["score"] is None, -(r["score"] or 0)))]
        # the page prints i+1 in the '#' column; the right number is the carrier's rank ('—' when unscored)
        prove("td_peers", wtag, tag, c_,
              {"peers": sorted(peers_api, key=str),
               "hash_column": {p["name"]: p.get("rank") if p.get("rank") is not None else "—" for p in d.get("peers", [])}},
              SCSQL[wk], {"peers": sorted(peers_sql, key=str),
                          "hash_column": {p[0]: sc[p[0]]["rank"] if sc[p[0]]["rank"] is not None else "—" for p in peers_api}}, 0.1)
        rk, rk_sql = q(cte(scope) + "SELECT i_trip_no, ROUND(dd,2) dd FROM b WHERE k=%s AND dd > 0 ORDER BY dd DESC, i_trip_no LIMIT 15",
                       (*WIN[wtag], k))
        rc, rc_sql = q(cte(scope) + "SELECT i_trip_no FROM b WHERE k=%s ORDER BY dept DESC LIMIT 25", (*WIN[wtag], k))
        prove("td_risk", wtag, tag, c_,
              {"worst": [[r["trip_id"], r["delivery_delta_hours"]] for r in d.get("risk_trips", [])][:1],
               "worst_n": len(d.get("risk_trips", [])), "recent_n": len(d.get("recent_trips", [])),
               "recent_newest": [r["dept_dt"] for r in d.get("recent_trips", [])][:1]},
              rk_sql + " ; " + rc_sql,
              {"worst": [[r["i_trip_no"], r["dd"]] for r in rk][:1], "worst_n": len(rk), "recent_n": len(rc),
               "recent_newest": [one(cte(scope) + "SELECT DATE_FORMAT(MAX(dept),'%%Y-%%m-%%d %%H:%%i') FROM b WHERE k=%s", (*WIN[wtag], k))]
               if rc else []}, 0.01)

# ==========================================================================
# Compare & Benchmark > Transporters
# ==========================================================================
M_C, T_CT = "Compare & Benchmark", "Transporters"
SRC_C = f"GET /api/v1/transporters/compare -> backend/app/api/transporters.py:27 -> {TI}:714 compare_transporters"
kpi("ct_pick", M_C, T_CT, "Carrier pick list + 'N trips · N carriers in window'", "multiselect + note",
    "candidates and window size", "GET /api/v1/transporters -> " + TI + ":194 ; frontend/src/components/compare/TransporterCompare.tsx:126,265",
    stats="Punctuation variants can be picked as two carriers (F1).")
kpi("ct_tiles", M_C, T_CT, "Per-carrier tiles Trips / On-time / Transit / Detention", "4 tiles per carrier",
    "headline per carrier", SRC_C, stats="Denominator of on-time not shown; can be a handful of trips (F5).")
for col, (_, lbl, _) in COLS.items():
    if lbl:
        kpi(f"ct_row_{col}", M_C, T_CT, f"Head-to-head row: {lbl}", "table row with trophy", f"side-by-side {lbl}",
            SRC_C + " ; frontend/src/components/compare/TransporterCompare.tsx:66-97", formula=COL_FORMULA.get(col, ""),
            note=f"Picked carriers: {', '.join(COMPARE)}." + (SCORE_NOTE if col in ("score", "grade", "rank") else ""))
kpi("ct_cv", M_C, T_CT, "Head-to-head row: Transit variability (CV)", "table row with trophy", "predictability",
    SRC_C + f" -> {TI}:460 _spread", formula="100 * stdev(transit h, ddof=1) / mean(transit h)",
    stats="Mixing LOCAL (~4-10 h) and ZONAL (~45 h) trips inflates it (F5).")
kpi("ct_fleet", M_C, T_CT, "Fleet median column", "table column", "fleet reference values", SRC_C,
    stats="OK (F14 fixed: fleet 'Total distance' is null when no trip in scope has a distance).")
kpi("ct_trophy", M_C, T_CT, "Winner banner (metric wins) + lane wins", "banner",
    "who wins most rows / most shared lanes", "frontend/src/components/compare/TransporterCompare.tsx:194-224",
    stats="Ties go to the first pick; a 1-trip lane cell can win a lane (open, low).",
    note="Trophy tally recomputed with the page's rules from API values and from SQL values.")
kpi("ct_radar", M_C, T_CT, "Performance fingerprint radar", "radar", "relative shape",
    "frontend/src/components/compare/TransporterCompare.tsx:227-249", note="Min-max per axis over the picked carriers; with 2 carriers every axis is 0 or 100.")
kpi("ct_trends", M_C, T_CT, "On-time trend / Volume split / Transit trend", "lines / bars", "per-period movement",
    SRC_C + f" -> {TI}:770-785")
kpi("ct_box", M_C, T_CT, "Transit / Detention spread boxes", "box plots", "distribution per carrier", SRC_C + f" -> {TI}:639 _box")
kpi("ct_lanes", M_C, T_CT, "Same lane, different carrier (incl. lane Distance)", "table", "like-for-like lane comparison",
    SRC_C + f" -> {TI}:664 _shared_lanes", stats="Cells with 1-3 trips get trophies like 150-trip cells; read the trip count.")
kpi("ct_mix", M_C, T_CT, "Delivery outcomes / Own vs market / Vehicle categories", "100% stacked bars",
    "mix per carrier incl. Unknown", SRC_C + f" -> {TI}:366 _mix ; TransporterCompare.tsx:100-113")
kpi("ct_insights", M_C, T_CT, "Per-carrier verdicts (OTD gap) and busiest lanes", "bullet list / list",
    "plain-English strengths and weaknesses", SRC_C + f" -> {TI}:517 _insights, :395 _lanes")
kpi("ct_names", M_C, T_CT, "Name handling (case variant resolves to the merged carrier)", "n/a",
    "a carrier must not benchmark against itself", SRC_C + f" -> {TI}:733 ; {TI}:589",
    stats="Case variants merged; punctuation variants still split (F1).")

for wtag, stag, scope in TTA_VARIANTS:
    sc, fl, wk = SC[(wtag, stag)], FLEET[(wtag, stag)], (wtag, stag)
    c_, lst = call("/transporters", **tta_params(wtag, scope))
    prove("ct_pick", wtag, stag, c_, [lst.get("fleet", {}).get("trips"), lst.get("fleet", {}).get("transporters")],
          FLSQL[wk], [fl["trips"], fl["transporters"]])
    c_, c = call("/transporters/compare", names="||".join(COMPARE), granularity="M", **tta_params(wtag, scope))
    cars = c.get("carriers", [])
    byn = {x["name"]: x for x in cars}
    prove("ct_tiles", wtag, stag, c_,
          {x["name"]: [x["trips"], x["kpis"].get("otd_pct"), x["kpis"].get("avg_transit_hours"), x["kpis"].get("avg_detention_hours")] for x in cars},
          SCSQL[wk], {n: [sc[n]["trips"], sc[n]["otd_pct"], sc[n]["avg_transit_hours"], sc[n]["avg_detention_hours"]] for n in COMPARE if n in sc}, 0.1)
    if wtag == "W1" and stag == "default":
        fill("ct_tiles", "on-time = on-time / trips with known outcome; transit/detention = mean over non-null",
             [[f"{n} trips / known / on time (W1)", f"{sc[n]['trips']} / {sc[n]['otd_n']} / {sc[n]['otd_on']}"] for n in COMPARE])
    for col, (_, lbl, _) in COLS.items():
        if lbl:
            prove(f"ct_row_{col}", wtag, stag, c_,
                  {x["name"]: (x["trips"] if col == "trips" else x["kpis"].get(col)) for x in cars}, SCSQL[wk],
                  {n: sc[n][col] for n in COMPARE if n in sc}, 1 if col == "total_km" else 0.1)
    cv_sql, cv_txt = {}, ""
    for n in COMPARE:
        vv_, t_ = q(cte(scope) + "SELECT tr FROM b WHERE k=%s AND tr IS NOT NULL", (*WIN[wtag], n.upper()))
        cv_txt = t_ if not cv_txt else cv_txt
        v = [float(r["tr"]) for r in vv_]
        cv_sql[n] = r1(100 * statistics.stdev(v) / statistics.mean(v)) if len(v) >= 2 and statistics.mean(v) else None
    prove("ct_cv", wtag, stag, c_, {x["name"]: x["transit_spread"].get("stats", {}).get("cv_pct") for x in cars},
          cv_txt.replace(f"'{COMPARE[0].upper()}'", "<each carrier>"), {n: cv_sql[n] for n in COMPARE if n in byn}, 0.1)
    meds = ["trips", "qualified", "total_km", "median_otd_pct", "median_schedule_variance_hours", "median_transit_hours",
            "median_detention_hours", "median_dispatch_lead_hours", "median_speed_kmph", "median_violations_per_trip",
            "median_gps_uptime"]
    prove("ct_fleet", wtag, stag, c_, {m: c.get("fleet", {}).get(m) for m in meds}, FLSQL[wk], {m: fl[m] for m in meds}, 1)
    # trophies + lane wins with the page's rules
    def winner(vals, better):
        if not better or any(v is None for v in vals):
            return None
        b = max(vals) if better == "high" else min(vals)
        return vals.index(b)
    rows_def = [(col, b) for col, (_, lbl, b) in COLS.items() if lbl and b]
    def tally(get, getcv):
        w = [0] * len(COMPARE)
        per = {}
        for col, b in rows_def:
            i = winner([get(n, col) for n in COMPARE], b)
            per[col] = None if i is None else COMPARE[i]
            if i is not None:
                w[i] += 1
        i = winner([getcv(n) for n in COMPARE], "low")
        per["cv_pct"] = None if i is None else COMPARE[i]
        if i is not None:
            w[i] += 1
        return per, w
    if all(n in byn for n in COMPARE):
        api_per, api_w = tally(lambda n, col: byn[n]["trips"] if col == "trips" else byn[n]["kpis"].get(col),
                               lambda n: byn[n]["transit_spread"].get("stats", {}).get("cv_pct"))
        sql_per, sql_w = tally(lambda n, col: sc[n][col], lambda n: cv_sql[n])
        lane_w_api = [0] * len(COMPARE)
        for l in c.get("shared_lanes", []):
            vals = [(cell or {}).get("avg_transit_hours") for cell in l["cells"]]
            ok = [(v, i) for i, v in enumerate(vals) if v is not None]
            if ok:
                lane_w_api[min(ok)[1]] += 1
        prove("ct_trophy", wtag, stag, c_, {"rows": api_per, "wins": api_w}, SCSQL[wk], {"rows": sql_per, "wins": sql_w})
        axes = [("otd_pct", False), ("avg_transit_hours", True), ("avg_detention_hours", True),
                ("violations_per_trip", True), ("avg_gps_uptime", False), ("schedule_variance_hours", True)]
        prove("ct_radar", wtag, stag, c_,
              radar([{"name": n, **byn[n]["kpis"]} for n in COMPARE], COMPARE, axes, lambda v: 50 if v is None else 100),
              SCSQL[wk], radar([sc[n] for n in COMPARE], COMPARE, axes, lambda v: 50 if v is None else 100), 1)
    keys3 = tuple(n.upper() for n in COMPARE)
    tr3, tr3_sql = q(cte(scope) + """SELECT k, DATE_FORMAT(dept,'%%Y-%%m') mo, COUNT(*) n, ROUND(100*AVG(ot),1) o, ROUND(AVG(tr),1) t
        FROM b WHERE k IN (%s,%s,%s) GROUP BY k, mo ORDER BY mo""", (*WIN[wtag], *keys3))
    names_c = c.get("names", COMPARE)
    def g3(field, zero):
        return [{"period": mo, **{CANON[k_]: next((r[field] for r in tr3 if r["k"] == k_ and r["mo"] == mo), zero)
                                  for k_ in keys3 if CANON[k_] in names_c}} for mo in sorted({r["mo"] for r in tr3})]
    prove("ct_trends", wtag, stag, c_,
          {"trips": c.get("trend_trips"), "otd": c.get("trend_otd"), "transit": c.get("trend_transit")}, tr3_sql,
          {"trips": g3("n", 0), "otd": nonnull(g3("o", None)), "transit": nonnull(g3("t", None))}, 0.1)
    bx_api, bx_sql, bx_txt = {}, {}, ""
    for key, colx in (("box_transit", "tr"), ("box_detention", "det")):
        bx_api[key] = {b["group"]: [b["count"], b["q1"], b["median"], b["q3"], b["mean"]] for b in c.get(key, [])}
        bx_sql[key] = {}
        for n in COMPARE:
            vr, t_ = q(cte(scope) + f"SELECT {colx} v FROM b WHERE k=%s AND {colx} IS NOT NULL", (*WIN[wtag], n.upper()))
            bx_txt = bx_txt or t_
            v = [float(r["v"]) for r in vr]
            if len(v) >= 2:
                bx_sql[key][n] = [len(v), r2(qtl(v, .25)), r2(qtl(v, .5)), r2(qtl(v, .75)), r2(statistics.mean(v))]
    prove("ct_box", wtag, stag, c_, bx_api, bx_txt.replace(f"'{COMPARE[0].upper()}'", "<each carrier>"), bx_sql, 0.01)
    sl, sl_sql = q(cte(scope) + """SELECT CONCAT(COALESCE(org,'?'),' → ',dest) lane, k, COUNT(*) n, ROUND(100*AVG(ot),1) o,
        ROUND(AVG(tr),1) t, ROUND(AVG(det),1) d, AVG(km) km FROM b WHERE k IN (%s,%s,%s) AND dest IS NOT NULL
        GROUP BY lane, k""", (*WIN[wtag], *keys3))
    lanes = {}
    for r in sl:
        lanes.setdefault(r["lane"], {})[CANON[r["k"]]] = r
    lane_km = {r["lane"]: r["a"] for r in sql(cte(scope) + """SELECT CONCAT(COALESCE(org,'?'),' → ',dest) lane, AVG(km) a
        FROM b WHERE k IN (%s,%s,%s) AND dest IS NOT NULL GROUP BY lane""", (*WIN[wtag], *keys3))}
    sl_sql_v = []
    for lane, by in lanes.items():
        if len(by) < 2:
            continue
        sl_sql_v.append({"lane": lane, "carriers": len(by), "trips": sum(x["n"] for x in by.values()),
                         "avg_distance_km": r1(lane_km.get(lane)),
                         "cells": [None if n not in by else [by[n]["n"], by[n]["o"], by[n]["t"], by[n]["d"]] for n in names_c]})
    sl_sql_v.sort(key=lambda r: (-r["carriers"], -r["trips"], r["lane"]))
    sl_api = sorted(({"lane": l["lane"], "carriers": l["carriers"], "trips": l["trips"], "avg_distance_km": l["avg_distance_km"],
                      "cells": [None if x is None else [x["trips"], x["otd_pct"], x["avg_transit_hours"], x["avg_detention_hours"]]
                                for x in l["cells"]]} for l in c.get("shared_lanes", [])),
                    key=lambda r: (-r["carriers"], -r["trips"], r["lane"]))
    prove("ct_lanes", wtag, stag, c_, sl_api, sl_sql, sl_sql_v[:20], 0.1)
    mx, mx_sql = q(cte(scope) + """SELECT k, 'delivery' f, COALESCE(ds,'Unknown') c, COUNT(*) n FROM b WHERE k IN (%s,%s,%s) GROUP BY k, c
        UNION ALL SELECT k, 'own_market', COALESCE(om,'Unknown'), COUNT(*) FROM b WHERE k IN (%s,%s,%s) GROUP BY k, 3
        UNION ALL SELECT k, 'vehicle_category', vc, COUNT(*) FROM b WHERE k IN (%s,%s,%s) GROUP BY k, 3""",
                   (*WIN[wtag], *keys3, *keys3, *keys3))
    mxs = {}
    for r in mx:
        mxs.setdefault(CANON[r["k"]], {}).setdefault(r["f"], {})[r["c"]] = r["n"]
    prove("ct_mix", wtag, stag, c_, {x["name"]: {f_: {m["name"]: m["trips"] for m in x[f_]} for f_ in ("delivery", "own_market", "vehicle_category")}
                                     for x in cars}, mx_sql, mxs)
    ins_api, ins_sql = {}, {}
    for x in cars:
        n = x["name"]
        t = next((i["text"] for i in x.get("insights", []) if i["text"].startswith("On-time delivery")), None)
        s_ = sc.get(n, {})
        if s_.get("otd_pct") is not None and fl["median_otd_pct"]:
            gap = round(s_["otd_pct"] - fl["median_otd_pct"], 1)
            ins_sql[n] = "in line" if abs(gap) / fl["median_otd_pct"] < 0.05 else f"{abs(gap)} pp"
        else:
            ins_sql[n] = None
        ins_api[n] = None if t is None else ("in line" if "in line" in t else (ins_sql[n] if ins_sql[n] and f"{ins_sql[n]} " in t else t))
        ins_api[n + " | top lane trips"] = (x.get("lanes") or [{}])[0].get("trips")
        ins_sql[n + " | top lane trips"] = one(cte(scope) + """SELECT COUNT(*) n FROM b WHERE k=%s AND dest IS NOT NULL AND org IS NOT NULL
            GROUP BY org, dest ORDER BY n DESC LIMIT 1""", (*WIN[wtag], n.upper()))
    prove("ct_insights", wtag, stag, c_, ins_api, SCSQL[wk], ins_sql)

# a case variant must resolve to the merged carrier (W1 only, default scope)
alt = one(f"""SELECT s_trans_name {BIN} FROM tta_trips WHERE UPPER(TRIM(s_trans_name))='UTILITY TRANSPORT COMPANY'
              AND s_trans_name {BIN} <> %s LIMIT 1""", (CANON["UTILITY TRANSPORT COMPANY"],))
c_, d = call("/transporters/compare", names=f"{alt}||kabra transport pvt. ltd.", **tta_params("W1", "ZONAL"))
prove("ct_names", "W1", "default", c_, [[x["name"], x["trips"]] for x in d.get("carriers", [])], SCSQL[("W1", "default")],
      [[CANON["UTILITY TRANSPORT COMPANY"], SC[("W1", "default")][CANON["UTILITY TRANSPORT COMPANY"]]["trips"]],
       ["KABRA TRANSPORT PVT. LTD.", SC[("W1", "default")]["KABRA TRANSPORT PVT. LTD."]["trips"]]])
c_, d = call("/transporters/" + urllib.parse.quote(alt, safe=""), **tta_params("W1", "ZONAL"))
prove("ct_names", "W1", "default (detail lookup)", c_, d.get("kpis", {}).get("trips"), SCSQL[("W1", "default")],
      SC[("W1", "default")][CANON["UTILITY TRANSPORT COMPANY"]]["trips"])

# ==========================================================================
# Compare & Benchmark > Trips
# ==========================================================================
T_CTR = "Trips"
SRC_TC = f"GET /api/v1/tta/compare?trips=... -> backend/app/api/tta.py:384 -> {TA}:561 build_trip_analysis"
kpi("tc_picker", M_C, T_CTR, "Trip picker list ('N trips')", "selectable chips + filters", "let the user pick 2-4 trips",
    "GET /api/v1/tta/trips -> backend/app/api/tta.py:158 ; frontend/src/components/compare/TripCompare.tsx:64",
    note="The API caps a page at 200 rows; search is sent to the server so any trip is reachable.")
TC = [("tc_dist", "GPS Distance (km)", "(max i_cdist - min i_cdist) / 1000 over the trip's pings", f"{TA}:107 _gps_stats"),
      ("tc_transit", "Transit Time", "i_transit_time_min; 0 with no ATA = unknown", f"{TA}:605"),
      ("tc_util", "Utilization %", "100 * moving min / (moving + stopped min); gap per ping capped at 15 min", f"{TA}:107"),
      ("tc_avgspd", "Avg Moving Speed (km/h)", "mean speed of moving pings with speed > 0", f"{TA}:107"),
      ("tc_maxspd", "Max Speed (km/h)", "max ping speed (i_status_speed_kmph, else i_speed)", f"{TA}:107"),
      ("tc_det", "Detention", "i_detention_min; 0 with no ATA-out = unknown", f"{TA}:608"),
      ("tc_stops", "Total Stops", "runs of consecutive stopped pings lasting >= 5 min", f"{TA}:130 _detect_stops"),
      ("tc_stoph", "Stopped Hours", "sum of those stop runs (each rounded to a minute) / 60", f"{TA}:232"),
      ("tc_score", "Driving Score", "100 - overspeed% * 1.5 - harsh per 100 pings * 4 - night% * 0.2, clipped 0-100", f"{TA}:324"),
      ("tc_night", "Night Driving %", "moving pings 22:00-04:59 / moving pings", f"{TA}:366"),
      ("tc_over", "Overspeed %", "pings > 60 km/h / all pings", f"{TA}:302,367"),
      ("tc_harsh", "Harsh Events", "speed jumps > 25 km/h between pings <= 5 min apart (accel + brake)", f"{TA}:350"),
      ("tc_cost", "Total Cost (₹)", "fuel (km / kmpl + stop h * idle lph) * price + tracked h * wage", f"{TA}:533"),
      ("tc_cpk", "Cost / km (₹)", "total cost / GPS km (0 when km = 0)", f"{TA}:553"),
      ("tc_fuel", "Fuel Cost (₹)", "(km / kmpl + stop h * idle lph) * fuel price", f"{TA}:539"),
      ("tc_idle", "Idle Fuel Waste (₹)", "stop h * idle lph * fuel price", f"{TA}:552"),
      ("tc_phases", "Lifecycle phases (duration min)", "booking->dept, dept->ATA, ATA->ATA-out, ATA-out->closing; negative -> 0", f"{TA}:196 _build_phases"),
      ("tc_zones", "Speed zones (%)", "share of moving pings <20, 20-40, 40-60, >=60 km/h", f"{TA}:313"),
      ("tc_winner", "Winner banner (metric wins)", "count of rows each trip wins; a row with a missing value has no winner; ties -> first",
       "frontend/src/components/compare/TripCompare.tsx:157-171")]
TC_STATS = {
    "tc_score": "A trip that barely moved scores near 100 (30113169: 2.9 km, score 100); no movement reads as perfect driving.",
    "tc_cpk": "Explodes on short GPS trails (30113169: 2.9 km -> about 1357 INR/km); compare only trips on the same lane.",
    "tc_winner": "Four of the scored rows are the same cost model, so cost weighs heavily in the tally; ties go to the first trip.",
    "tc_dist": "A trip with no pings returns 0.0, not null (backend sentinel; the page treats it as no winner).",
}
for key, name, fx, src in TC:
    kpi(key, M_C, T_CTR, name, "head-to-head row" if key not in ("tc_phases", "tc_zones", "tc_winner") else "bars / banner",
        "trip head-to-head", SRC_TC + f" -> {src}", formula=fx,
        stats=TC_STATS.get(key, "OK"),
        note="Per trip, not date-filtered. GPS replayed in SQL with window functions over tta_trip_gps ordered by dt_message.")

for wtag in ("W1", "W2"):
    d0, d1 = WIN[wtag]
    c_, tl = call("/tta/trips", page=1, page_size=200, date_from=d0, date_to=d1)
    n_, t_ = q("SELECT COUNT(*) n FROM tta_trips WHERE s_trip_scope='ZONAL' AND dt_trip_start >= %s AND dt_trip_start < DATE_ADD(%s, INTERVAL 1 DAY)", (d0, d1))
    prove("tc_picker", wtag, "default", c_, [tl.get("total"), len(tl.get("items", []))], t_, [n_[0]["n"], min(200, n_[0]["n"])])
c_, tl = call("/tta/trips", page=1, page_size=200, date_from=WIN["W2"][0], date_to=WIN["W2"][1], trip_scope="LOCAL")
n_, t_ = q("SELECT COUNT(*) n FROM tta_trips WHERE s_trip_scope='LOCAL' AND dt_trip_start >= %s AND dt_trip_start < DATE_ADD(%s, INTERVAL 1 DAY)", WIN["W2"])
prove("tc_picker", "W2", "LOCAL", c_, [tl.get("total"), len(tl.get("items", []))], t_, [n_[0]["n"], min(200, n_[0]["n"])])
c_, tl = call("/tta/trips", page=1, page_size=200, search="29170599")
prove("tc_picker", "all-time", "search=29170599", c_, [r["i_trip_no"] for r in tl.get("items", [])][:1], "SELECT 29170599", [29170599])

gps_trips = [r["i_trip_no"] for r in sql("""SELECT g.i_trip_no FROM tta_trip_gps g JOIN tta_trips t ON t.i_trip_no = g.i_trip_no
    WHERE t.s_trip_scope='ZONAL' GROUP BY g.i_trip_no HAVING COUNT(*) > 500 ORDER BY g.i_trip_no DESC LIMIT 2""")]
TRIPS = [29170599] + gps_trips
c_, cmpd = call("/tta/compare", trips=",".join(map(str, TRIPS)))
A = {t["overview"]["trip_no"]: t for t in cmpd.get("trips", [])}
ph3 = ",".join(["%s"] * len(TRIPS))
GPS_SQL = f"""WITH p AS (SELECT i_trip_no tn, dt_message ts, COALESCE(i_status_speed_kmph, i_speed, 0) spd,
  COALESCE(is_moving, 0) mv, COALESCE(i_cdist, 0) cd,
  LEAST(COALESCE(TIMESTAMPDIFF(MICROSECOND, LAG(dt_message) OVER w, dt_message) / 60000000, 0), 15) gap,
  LAG(COALESCE(i_status_speed_kmph, i_speed, 0)) OVER w pspd
  FROM tta_trip_gps WHERE i_trip_no IN ({ph3}) WINDOW w AS (PARTITION BY i_trip_no ORDER BY dt_message))
SELECT tn, COUNT(*) pings, (MAX(cd) - MIN(cd)) / 1000 km, SUM(IF(mv, gap, 0)) mov, SUM(IF(mv, 0, gap)) stp,
  AVG(IF(mv AND spd > 0, spd, NULL)) avg_mv, MAX(spd) max_spd, SUM(mv AND spd > 0) n_mv,
  SUM(mv AND spd > 0 AND spd < 20) z1, SUM(mv AND spd >= 20 AND spd < 40) z2, SUM(mv AND spd >= 40 AND spd < 60) z3,
  SUM(mv AND spd >= 60) z4, SUM(spd > 60) over_n, SUM(mv) mv_n, SUM(mv AND (HOUR(ts) >= 22 OR HOUR(ts) <= 4)) night_n,
  SUM(pspd IS NOT NULL AND gap <= 5 AND spd - pspd > 25) acc, SUM(pspd IS NOT NULL AND gap <= 5 AND spd - pspd < -25) brk
FROM p GROUP BY tn"""
g_rows, g_sql = q(GPS_SQL, TRIPS)
G = {r["tn"]: {k: (float(v) if isinstance(v, decimal.Decimal) else v) for k, v in r.items()} for r in g_rows}
STOP_SQL = f"""WITH p AS (SELECT i_trip_no tn, dt_message ts, COALESCE(is_moving, 0) mv,
  ROW_NUMBER() OVER (PARTITION BY i_trip_no ORDER BY dt_message) rn FROM tta_trip_gps WHERE i_trip_no IN ({ph3})),
s AS (SELECT tn, ts, rn - ROW_NUMBER() OVER (PARTITION BY tn ORDER BY rn) grp FROM p WHERE mv = 0)
SELECT tn, TIMESTAMPDIFF(MICROSECOND, MIN(ts), MAX(ts)) / 60000000 mins FROM s GROUP BY tn, grp HAVING mins >= 5"""
s_rows, s_sql = q(STOP_SQL, TRIPS)
ST = {}
for r in s_rows:
    ST.setdefault(r["tn"], []).append(round(float(r["mins"])))
M_SQL = f"""SELECT t.i_trip_no tn, CASE WHEN t.dt_trip_ata IS NULL AND m.i_transit_time_min = 0 THEN NULL ELSE m.i_transit_time_min END tr,
  CASE WHEN m.dt_ata_out IS NULL AND m.i_detention_min = 0 THEN NULL ELSE m.i_detention_min END det,
  TIMESTAMPDIFF(SECOND, t.dt_booking, t.dt_trip_start) / 60 p1, TIMESTAMPDIFF(SECOND, t.dt_trip_start, t.dt_trip_ata) / 60 p2,
  TIMESTAMPDIFF(SECOND, t.dt_trip_ata, m.dt_ata_out) / 60 p3, TIMESTAMPDIFF(SECOND, m.dt_ata_out, t.dt_trip_end) / 60 p4
  FROM tta_trips t LEFT JOIN tta_trip_metrics m ON m.i_trip_no = t.i_trip_no WHERE t.i_trip_no IN ({ph3})"""
m_rows, m_sql = q(M_SQL, TRIPS)
MT = {r["tn"]: r for r in m_rows}
cost_cfg, cfg_sql = q("SELECT s_value FROM app_settings WHERE s_key = 'cost_model'")
CFG = {"fuel_price_per_liter": 100.0, "fuel_efficiency_kmpl": 4.0, "driver_wage_per_hour": 150.0, "idle_fuel_consumption_lph": 1.5}
if cost_cfg:
    CFG.update({k: float(v) for k, v in json.loads(cost_cfg[0]["s_value"]).items() if k in CFG})


def tsql(no):
    g = G.get(no)
    if not g:
        return {}
    pings = g["pings"]
    mov, stp = g["mov"] or 0.0, g["stp"] or 0.0
    km = round(g["km"], 2)
    over = round(100 * g["over_n"] / max(pings, 1), 1)
    harsh = int(g["acc"] + g["brk"])
    night = round(100 * g["night_n"] / max(g["mv_n"], 1), 1)
    score = round(max(0.0, min(100.0, 100 - over * 1.5 - round(100 * harsh / max(pings, 1), 1) * 4 - night * 0.2)))
    mh, sh = round(mov, 1) / 60, round(stp, 1) / 60
    mf, idl = km / CFG["fuel_efficiency_kmpl"], sh * CFG["idle_fuel_consumption_lph"]
    fuel = (mf + idl) * CFG["fuel_price_per_liter"]
    total = fuel + (mh + sh) * CFG["driver_wage_per_hour"]
    stops = ST.get(no, [])
    m = MT[no]
    ph = [None if m[p] is None else max(0.0, round(float(m[p]), 1)) for p in ("p1", "p2", "p3", "p4")]
    n_mv = g["n_mv"] or 0
    return {"tc_dist": km, "tc_transit": m["tr"], "tc_det": m["det"],
            "tc_util": round(100 * mov / (mov + stp), 1) if mov + stp > 0 else 0.0,
            "tc_avgspd": round(g["avg_mv"], 1) if g["avg_mv"] is not None else 0.0, "tc_maxspd": int(g["max_spd"]),
            "tc_stops": len(stops), "tc_stoph": round(sum(stops) / 60, 1), "tc_score": score, "tc_night": night,
            "tc_over": over, "tc_harsh": harsh, "tc_cost": round(total), "tc_cpk": round(total / km, 1) if km > 0 else 0,
            "tc_fuel": round(fuel), "tc_idle": round(idl * CFG["fuel_price_per_liter"]), "tc_phases": ph,
            "tc_zones": [round(100 * int(g[z]) / n_mv, 1) for z in ("z1", "z2", "z3", "z4")] if n_mv else None}


def tapi(t):
    o, kp = t["overview"], t["overview"]["kpis"]
    z = t.get("speed", {}).get("zones") or {}
    return {"tc_dist": kp.get("distance_km"), "tc_transit": kp.get("transit_time_min"), "tc_det": kp.get("detention_min"),
            "tc_util": kp.get("utilization_pct"), "tc_avgspd": kp.get("avg_moving_speed"), "tc_maxspd": kp.get("max_speed"),
            "tc_stops": t["stops_kpis"].get("total_stops"), "tc_stoph": t["stops_kpis"].get("total_stop_hours"),
            "tc_score": t["driving"].get("score"), "tc_night": t["driving"].get("kpis", {}).get("night_driving_pct"),
            "tc_over": t.get("speed", {}).get("kpis", {}).get("overspeed_pct"),
            "tc_harsh": (None if t["driving"].get("kpis", {}).get("harsh_accel") is None else
                         t["driving"]["kpis"]["harsh_accel"] + t["driving"]["kpis"]["harsh_brake"]),
            "tc_cost": t["cost"].get("total_cost_inr"), "tc_cpk": t["cost"].get("cost_per_km"),
            "tc_fuel": t["cost"].get("fuel_cost_inr"), "tc_idle": t["cost"].get("idle_waste_inr"),
            "tc_phases": [p["duration_min"] for p in t.get("phases", [])],
            "tc_zones": [z.get(x) for x in ("slow_pct", "moderate_pct", "normal_pct", "high_pct")] if z else None,
            "_route": o.get("route")}


SQLV = {no: tsql(no) for no in TRIPS}
APIV = {no: tapi(A[no]) for no in TRIPS if no in A}
SQL_OF = {"tc_transit": m_sql, "tc_det": m_sql, "tc_phases": m_sql, "tc_stops": s_sql, "tc_stoph": s_sql,
          "tc_cost": g_sql + " ; " + cfg_sql, "tc_cpk": g_sql + " ; " + cfg_sql, "tc_fuel": g_sql + " ; " + cfg_sql,
          "tc_idle": g_sql + " ; " + cfg_sql}
TOL = {"tc_cost": 1, "tc_fuel": 1, "tc_idle": 1, "tc_cpk": 0.1, "tc_dist": 0.01, "tc_util": 0.1, "tc_avgspd": 0.1,
       "tc_stoph": 0.1, "tc_night": 0.1, "tc_over": 0.1, "tc_phases": 0.1, "tc_zones": 0.1}
for key, *_ in TC:
    if key == "tc_winner":
        continue
    prove(key, "all-time", f"trips {','.join(map(str, TRIPS))}", c_, {no: APIV.get(no, {}).get(key) for no in TRIPS},
          SQL_OF.get(key, g_sql), {no: SQLV[no].get(key) for no in TRIPS}, TOL.get(key, 0))
fill("tc_dist", upstream=[[f"{no} pings", int(G[no]["pings"]) if no in G else 0] for no in TRIPS])
# winner banner, page rules (TripCompare.tsx METRICS val/better)
WIN_ROWS = [("tc_transit", "low", lambda v: v if v and v > 0 else None), ("tc_util", "high", None),
            ("tc_avgspd", "high", None), ("tc_det", "low", None), ("tc_stops", "low", None), ("tc_stoph", "low", None),
            ("tc_score", "high", None), ("tc_night", "low", None), ("tc_over", "low", None), ("tc_harsh", "low", None),
            ("tc_cost", "low", None), ("tc_cpk", "low", lambda v: v if v and v > 0 else None), ("tc_fuel", "low", None),
            ("tc_idle", "low", None)]


def wins(V):
    w = [0] * len(TRIPS)
    for key, better, f in WIN_ROWS:
        vals = [(f or (lambda v: v))(V.get(no, {}).get(key)) for no in TRIPS]
        if any(v is None for v in vals):
            continue
        b = max(vals) if better == "high" else min(vals)
        w[vals.index(b)] += 1
    return w


prove("tc_winner", "all-time", f"trips {','.join(map(str, TRIPS))}", c_, wins(APIV), g_sql + " ; " + s_sql + " ; " + m_sql, wins(SQLV))

# ==========================================================================
# Consignors / Consignees (legacy `trips`)
# ==========================================================================
M_CN, T_CNL, T_CND = "Consignors", "Consignor List", "Consignor Detail (540)"
M_CE, T_CEL, T_CED = "Consignees", "Consignee List", "Consignee Detail"
SRC_CNL = f"GET /api/v1/consignors/overview -> backend/app/api/consignors.py:43 -> {PI}:203 list_consignors"
SRC_CND = f"GET /api/v1/consignors/540/detail -> backend/app/api/consignors.py:51 -> {PI}:230 consignor_detail + _detail :33"
SRC_CEL = f"GET /api/v1/consignees -> backend/app/api/consignees.py:16 -> {PI}:141 list_consignees"
SRC_CED = f"GET /api/v1/consignees/<name> -> backend/app/api/consignees.py:25 -> {PI}:178 consignee_detail + _detail :33"
PNOTE = ("Reads the `trips` table, which holds ZONAL trips only (local backfill pending): with trip_scope=LOCAL the page is "
         "legitimately empty. `trips` is not stale: consignor 540 W1/W2 trip counts and OTD equal the raw tta_trips ZONAL feed.")
kpi("cnl_count", M_CN, T_CNL, "Consignors", "stat", "number of consignors with trips", SRC_CNL, note=PNOTE)
kpi("cnl_trips", M_CN, T_CNL, "Total Trips", "stat", "trips of all consignors", SRC_CNL + " ; frontend/src/pages/ConsignorList.tsx:35",
    verdict=None,
    stats="ZONAL only; not comparable to TTA pages without saying so.", note=PNOTE)
kpi("cnl_cne", M_CN, T_CNL, "Consignees Served", "stat", "distinct consignees", SRC_CNL + " ; ConsignorList.tsx:43",
    stats="UI sums per-consignor distinct counts; would double count with more than one consignor (L10).", note=PNOTE)
CN_COLS = [("name", "Consignor (name)"), ("trips", "Trips"), ("otd_pct", "On-Time %"), ("consignees", "Consignees"),
           ("total_km", "Distance"), ("avg_speed", "Avg Speed (incl. stops)"), ("vehicles", "Vehicles"),
           ("drivers", "Drivers"), ("last_trip", "Last Trip")]
for col, lbl in CN_COLS:
    kpi(f"cnl_col_{col}", M_CN, T_CNL, f"Table column: {lbl}", "table column", f"per-consignor {lbl}", SRC_CNL,
        stats=("Display name is one plant's master name for consignor 540 (L2)." if col == "name" else
               "Avg of per-trip trip_km/duration incl. stops, not moving speed (label says so)." if col == "avg_speed" else "OK"),
        note=PNOTE)
CARDS = [("trips", "Total Trips"), ("otd_pct", "On-Time %"), ("total_km", "Distance"), ("avg_speed", "Avg Speed (incl. stops)"),
         ("avg_duration_min", "Avg Transit"), ("destinations", "Destinations"), ("vehicles", "Vehicles"), ("drivers", "Drivers")]
for pre, menu, tab, src in (("cnd", M_CN, T_CND, SRC_CND), ("ced", M_CE, T_CED, SRC_CED)):
    for col, lbl in CARDS:
        kpi(f"{pre}_{col}", menu, tab, lbl, "KPI card", lbl, src + " ; frontend/src/components/partners/PartnerProfile.tsx:52-69",
            stats="Avg Transit = mean trip_duration_minutes (whole trip)." if col == "avg_duration_min" else "OK", note=PNOTE)
    kpi(f"{pre}_monthly", menu, tab, "Monthly Trend", "bars + line", "per-month trips / OTD / km", src, note=PNOTE)
    kpi(f"{pre}_delivery", menu, tab, "Delivery Outcomes", "donut", "split by provider delivery status", src,
        note=PNOTE + " Joined to tta_trip_metrics by dispatch_entry_no.")
    kpi(f"{pre}_routes", menu, tab, "Top Routes", "table", "top 10 lanes", src)
    kpi(f"{pre}_topdrivers", menu, tab, "Top Drivers", "table", "top 10 drivers", src,
        stats="Placeholder driver 'Unknown' ranks as a driver (open data issue).")
    kpi(f"{pre}_topvehicles", menu, tab, "Top Vehicles", "table", "top 10 vehicles", src)
    kpi(f"{pre}_recent", menu, tab, "Recent Trips (ETA badge)", "table", "20 newest trips; Unknown badge for NULL eta_met", src)
kpi("cnd_top_cne", M_CN, T_CND, "Top Consignees", "table", "top 10 consignees of the consignor", SRC_CND,
    stats="Top consignee is one of several Tata Steel spellings (F1b).")
kpi("cel_count", M_CE, T_CEL, "Consignees", "stat", "number of consignee names", SRC_CEL,
    stats="286 names all-time, about 269 after case/punctuation fold (F1b).", note=PNOTE)
kpi("cel_trips", M_CE, T_CEL, "Total Trips", "stat", "sum of rows", SRC_CEL + " ; frontend/src/pages/ConsigneeList.tsx:36",
    note=PNOTE + " Trips with no customer are not in any row.")
kpi("cel_otd", M_CE, T_CEL, "Fleet On-Time", "stat", "weighted OTD", SRC_CEL + " ; ConsigneeList.tsx:38-39",
    formula="sum(otd_pct * otd_known_trips) / sum(otd_known_trips)", note=PNOTE)
CE_COLS = [("trips", "Trips"), ("otd_pct", "On-Time %"), ("total_km", "Distance"), ("avg_speed", "Avg Speed (incl. stops)"),
           ("destinations", "Destinations"), ("vehicles", "Vehicles"), ("last_trip", "Last Trip")]
for col, lbl in CE_COLS:
    kpi(f"cel_col_{col}", M_CE, T_CEL, f"Table column: {lbl}", "table column", f"per-consignee {lbl}", SRC_CEL, note=PNOTE)

P_VARIANTS = [("W1", "default", "ZONAL"), ("W2", "default", "ZONAL"), ("W2", "LOCAL", "LOCAL")]


def src_of(scope):
    return {"ZONAL": "(SELECT * FROM trips WHERE trip_scope = 'ZONAL')", "LOCAL": "(SELECT * FROM trips WHERE trip_scope = 'LOCAL')",
            "ALL": "trips"}[scope]


PW = "t.trip_start >= %s AND t.trip_start < DATE_ADD(%s, INTERVAL 1 DAY)"
for wtag, stag, scope in P_VARIANTS:
    d0, d1 = WIN[wtag]
    pp = {"date_from": d0, "date_to": d1, "trip_scope": None if stag == "default" else scope}
    src = src_of(scope)
    # ---- Consignor list
    c_, ov = call("/consignors/overview", **pp)
    rows_s, t_ = q(f"""SELECT t.cnr_id id, co.s_cnr_name name, COUNT(*) trips, ROUND(100*SUM(t.eta_met)/COUNT(t.eta_met),1) otd_pct,
        COUNT(DISTINCT t.customer_id) consignees, ROUND(SUM(t.trip_km),1) total_km, ROUND(AVG(t.avg_speed_kmph),1) avg_speed,
        COUNT(DISTINCT t.vehicle_id) vehicles, COUNT(DISTINCT t.driver_id) drivers, MAX(t.trip_start) last_trip
        FROM {src} t LEFT JOIN consignors co ON co.i_cnr_id = t.cnr_id WHERE {PW} GROUP BY t.cnr_id, co.s_cnr_name""", (d0, d1))
    arows = ov.get("data", [])
    prove("cnl_trips", wtag, stag, c_, sum(r["trips"] for r in arows), t_, sum(r["trips"] for r in rows_s))
    prove("cnl_count", wtag, stag, c_, ov.get("total"), t_, len(rows_s))
    prove("cnl_cne", wtag, stag, c_, sum(r["consignees"] for r in arows), t_, sum(r["consignees"] for r in rows_s))
    for col, _ in CN_COLS:
        prove(f"cnl_col_{col}", wtag, stag, c_, {str(r["id"]): r.get(col) for r in arows}, t_,
              {str(r["id"]): r[col] for r in rows_s}, 0.1)
    if stag == "default":
        # `trips` is the store these pages read; prove it is not stale against the raw TTA feed
        tt, ttt = q("""SELECT COUNT(*) n, ROUND(100*AVG(CASE WHEN LOWER(m.s_delivery_status) LIKE '%%on time%%' THEN 1
            WHEN LOWER(m.s_delivery_status) LIKE '%%delay%%' THEN 0 WHEN m.i_delivery_delta_min IS NOT NULL
            THEN (m.i_delivery_delta_min <= 0) END),1) o FROM tta_trips t LEFT JOIN tta_trip_metrics m ON m.i_trip_no = t.i_trip_no
            WHERE t.s_trip_scope = 'ZONAL' AND t.i_cnr_id = %s AND t.dt_trip_start >= %s AND t.dt_trip_start < DATE_ADD(%s, INTERVAL 1 DAY)""",
                    (CNR, d0, d1))
        c_s, ov_s = call("/consignors/overview", **pp)
        r540 = next((r for r in ov_s.get("data", []) if r["id"] == CNR), {})
        prove("cnl_trips", wtag, "default vs raw tta_trips (staleness)", c_s, r540.get("trips"), ttt, tt[0]["n"])
        prove("cnl_col_otd_pct", wtag, "default vs raw tta_trips (staleness)", c_s, r540.get("otd_pct"), ttt, tt[0]["o"], 0.1)
    if wtag == "W1" and stag == "default":
        kn = sql(f"SELECT COUNT(t.eta_met) k, SUM(t.eta_met) o FROM {src} t WHERE {PW}", (d0, d1))[0]
        fill("cnl_col_otd_pct", f"100 * {kn['o']} / {kn['k']} = {rows_s[0]['otd_pct'] if rows_s else None}",
             [["trips (W1, ZONAL)", rows_s[0]["trips"] if rows_s else 0], ["with eta_met", kn["k"]], ["eta met", kn["o"]]])
        fill("cnl_trips", f"COUNT(*) trips W1 ZONAL = {sum(r['trips'] for r in rows_s)}",
             [["trips W1 ZONAL", sum(r["trips"] for r in rows_s)], ["trips W1 LOCAL", one(f"SELECT COUNT(*) FROM trips t WHERE t.trip_scope='LOCAL' AND {PW}", (d0, d1))],
              ["tta_trips W1 LOCAL (not in trips yet)", one("SELECT COUNT(*) FROM tta_trips WHERE s_trip_scope='LOCAL' AND dt_trip_start >= %s AND dt_trip_start < DATE_ADD(%s, INTERVAL 1 DAY)", (d0, d1))]])

    # ---- Consignor detail 540 + Consignee details
    for pre, path, where, wargs in (("cnd", f"/consignors/{CNR}/detail", "t.cnr_id = %s", (CNR,)),
                                    ("ced", "/consignees/" + urllib.parse.quote(TATA, safe=""),
                                     "t.customer_id IN (SELECT id FROM customers WHERE cne_name = %s)", (TATA,)),
                                    ("ced", "/consignees/" + urllib.parse.quote(RUNGTA, safe=""),
                                     "t.customer_id IN (SELECT id FROM customers WHERE cne_name = %s)", (RUNGTA,))):
        c_, d = call(path, **pp)
        tag = stag if pre == "cnd" else f"{stag} {wargs[0]}"
        args = (*wargs, d0, d1)
        kr, kt = q(f"""SELECT COUNT(*) trips, ROUND(100*SUM(t.eta_met)/COUNT(t.eta_met),1) otd_pct, COUNT(t.eta_met) known,
            SUM(t.eta_met) met, ROUND(SUM(t.trip_km),1) total_km, ROUND(AVG(t.avg_speed_kmph),1) avg_speed,
            ROUND(AVG(t.trip_duration_minutes),1) avg_duration_min, COUNT(DISTINCT t.destination_id) destinations,
            COUNT(DISTINCT t.vehicle_id) vehicles, COUNT(DISTINCT t.driver_id) drivers FROM {src} t WHERE {where} AND {PW}""", args)
        kr = kr[0]
        for col, _ in CARDS:
            prove(f"{pre}_{col}", wtag, tag, c_, d.get("kpis", {}).get(col), kt, kr[col], 0.1)
            if wtag == "W1" and stag == "default" and wargs[0] in (CNR, TATA):
                fill(f"{pre}_{col}", f"W1 {wargs[0]}: {col} = {norm(kr[col])}" + (f" = 100 * {norm(kr['met'])} / {kr['known']}" if col == "otd_pct" else ""),
                     [[f"{wargs[0]} trips (W1, ZONAL)", kr["trips"]], ["with eta_met", kr["known"]], ["eta met", kr["met"]]])
        mo, mt = q(f"""SELECT DATE_FORMAT(t.trip_start,'%%Y-%%m') mo, COUNT(*) n, ROUND(100*SUM(t.eta_met)/COUNT(t.eta_met),1) o,
            ROUND(SUM(t.trip_km),1) km FROM {src} t WHERE {where} AND {PW} GROUP BY 1 ORDER BY 1""", args)
        prove(f"{pre}_monthly", wtag, tag, c_, [[m["month"], m["trips"], m["otd_pct"], m["total_km"]] for m in d.get("monthly", [])],
              mt, [[m["mo"], m["n"], m["o"], m["km"]] for m in mo], 0.1)
        dl, dt = q(f"""SELECT COALESCE(m.s_delivery_status,'Unknown') s, COUNT(*) n FROM {src} t
            LEFT JOIN tta_trip_metrics m ON m.i_trip_no = CAST(t.dispatch_entry_no AS UNSIGNED) WHERE {where} AND {PW} GROUP BY 1""", args)
        prove(f"{pre}_delivery", wtag, tag, c_, {x["status"]: x["trips"] for x in d.get("delivery", [])}, dt, {r["s"]: r["n"] for r in dl})
        rt, rtt = q(f"""SELECT lo.name o, ld.name d, COUNT(*) n, ROUND(100*SUM(t.eta_met)/COUNT(t.eta_met),1) otd FROM {src} t
            JOIN locations lo ON lo.id = t.origin_id JOIN locations ld ON ld.id = t.destination_id WHERE {where} AND {PW}
            GROUP BY lo.name, ld.name ORDER BY n DESC, lo.name, ld.name LIMIT 10""", args)
        prove(f"{pre}_routes", wtag, tag, c_, [[r["origin"], r["destination"], r["trips"], r["otd_pct"]] for r in d.get("top_routes", [])],
              rtt, [[r["o"], r["d"], r["n"], r["otd"]] for r in rt], 0.1)
        dr, drt = q(f"""SELECT dv.id, dv.name, COUNT(*) n FROM {src} t JOIN drivers dv ON dv.id = t.driver_id WHERE {where} AND {PW}
            GROUP BY dv.id, dv.name ORDER BY n DESC, dv.id LIMIT 10""", args)
        prove(f"{pre}_topdrivers", wtag, tag, c_, [[r["driver_id"], r["driver_name"], r["trips"]] for r in d.get("top_drivers", [])],
              drt, [[r["id"], r["name"], r["n"]] for r in dr])
        vh, vht = q(f"""SELECT v.id, v.asset_id, COUNT(*) n, ROUND(100*SUM(t.eta_met)/COUNT(t.eta_met),1) otd FROM {src} t
            JOIN vehicles v ON v.id = t.vehicle_id WHERE {where} AND {PW} GROUP BY v.id, v.asset_id ORDER BY n DESC, v.id LIMIT 10""", args)
        prove(f"{pre}_topvehicles", wtag, tag, c_, [[r["vehicle_id"], r["asset_id"], r["trips"], r["otd_pct"]] for r in d.get("top_vehicles", [])],
              vht, [[r["id"], r["asset_id"], r["n"], r["otd"]] for r in vh], 0.1)
        rc, rct = q(f"""SELECT t.id, t.eta_met FROM {src} t WHERE {where} AND {PW} ORDER BY t.trip_start DESC, t.id DESC LIMIT 20""", args)
        prove(f"{pre}_recent", wtag, tag, c_,
              {"ids": [r["id"] for r in d.get("recent_trips", [])], "null_eta": sum(r["eta_met"] is None for r in d.get("recent_trips", []))},
              rct, {"ids": [r["id"] for r in rc], "null_eta": sum(r["eta_met"] is None for r in rc)})
        if pre == "cnd":
            tc_, tct = q(f"""SELECT c.cne_name n, COUNT(*) t, ROUND(100*SUM(t.eta_met)/COUNT(t.eta_met),1) o FROM {src} t
                JOIN customers c ON c.id = t.customer_id WHERE {where} AND {PW} AND c.cne_name IS NOT NULL AND c.cne_name <> ''
                GROUP BY c.cne_name ORDER BY t DESC, c.cne_name LIMIT 10""", args)
            prove("cnd_top_cne", wtag, tag, c_, [[r["consignee"], r["trips"], r["otd_pct"]] for r in d.get("top_consignees", [])],
                  tct, [[r["n"], r["t"], r["o"]] for r in tc_], 0.1)

    # ---- Consignee list
    c_, cl = call("/consignees", **pp)
    ce, cet = q(f"""SELECT c.cne_name consignee, COUNT(*) trips, ROUND(100*SUM(t.eta_met)/COUNT(t.eta_met),1) otd_pct,
        COUNT(t.eta_met) known, SUM(t.eta_met) met, ROUND(SUM(t.trip_km),1) total_km, ROUND(AVG(t.avg_speed_kmph),1) avg_speed,
        COUNT(DISTINCT t.destination_id) destinations, COUNT(DISTINCT t.vehicle_id) vehicles, MAX(t.trip_start) last_trip
        FROM {src} t JOIN customers c ON c.id = t.customer_id WHERE c.cne_name IS NOT NULL AND c.cne_name <> '' AND {PW}
        GROUP BY c.cne_name""", (d0, d1))
    ar = cl.get("data", [])
    prove("cel_count", wtag, stag, c_, cl.get("total"), cet, len(ce))
    prove("cel_trips", wtag, stag, c_, sum(r["trips"] for r in ar), cet, sum(r["trips"] for r in ce))
    kn_a = sum(r["otd_known_trips"] for r in ar)
    kn_s = sum(r["known"] for r in ce)
    prove("cel_otd", wtag, stag, c_, round(sum((r["otd_pct"] or 0) * r["otd_known_trips"] for r in ar) / kn_a, 1) if kn_a else None,
          cet, round(100 * float(sum(r["met"] or 0 for r in ce)) / kn_s, 1) if kn_s else None, 0.1)
    if wtag == "W1" and stag == "default":
        fill("cel_otd", f"100 * {sum(int(r['met'] or 0) for r in ce)} / {kn_s}",
             [["consignee trips with eta_met (W1)", kn_s], ["eta met", sum(int(r["met"] or 0) for r in ce)]])
        fill("cel_trips", upstream=[["trips W1 ZONAL", one(f"SELECT COUNT(*) FROM {src} t WHERE {PW}", (d0, d1))],
                                    ["of which no consignee name", one(f"SELECT COUNT(*) FROM {src} t LEFT JOIN customers c ON c.id=t.customer_id WHERE {PW} AND (c.cne_name IS NULL OR c.cne_name='')", (d0, d1))]])
    for col, _ in CE_COLS:
        prove(f"cel_col_{col}", wtag, stag, c_, {r["consignee"].upper(): r.get(col) for r in ar}, cet,
              {r["consignee"].upper(): r[col] for r in ce}, 0.1)

# all-time consignor name and drills (card <-> drill reconcile), default scope
c_, ov = call("/consignors/overview")
nm, nmt = q("SELECT s_cnr_name FROM consignors WHERE i_cnr_id = %s", (CNR,))
prove("cnl_col_name", "all-time", "default", c_, ov["data"][0]["name"] if ov.get("data") else None, nmt, nm[0]["s_cnr_name"])
for key, kw, sqltext, args in (
        ("cnd_trips", dict(mode="all", limit=1, trip_scope="ZONAL", consignor_id=CNR, date_from=WIN["W1"][0], date_to=WIN["W1"][1]),
         f"SELECT COUNT(*) FROM trips t WHERE t.trip_scope='ZONAL' AND t.cnr_id=%s AND {PW}", (CNR, *WIN["W1"])),
        ("ced_trips", dict(mode="all", limit=1, trip_scope="ZONAL", subject_type="consignee", subject_id=TATA,
                           date_from=WIN["W1"][0], date_to=WIN["W1"][1]),
         f"SELECT COUNT(*) FROM trips t WHERE t.trip_scope='ZONAL' AND t.customer_id IN (SELECT id FROM customers WHERE cne_name=%s) AND {PW}",
         (TATA, *WIN["W1"]))):
    c_, dr = call("/drilldown/analytics.trips", **kw)
    prove(key, "W1", "drill (ZONAL)", c_, dr.get("total"), render(sqltext, args), one(sqltext, args))

# ==========================================================================
# verdicts + JSON
# ==========================================================================
FINDINGS = [
    {"id": "F1", "kpi": "Transporter Carriers / Share / Top-3 / Pareto / Compare pick list",
     "evidence": "Punctuation variants of one company are separate carriers, e.g. W1 'M/s Manorath Services Private Ltd.' 456 trips + "
                 "'MANORATH SERVICES PRIVATE LTD.' 103; 'KABRA TRANSPORT PVT. LTD.' 344 + 'KABRA TRANSPORT PVT LTD' 18; "
                 "SELECT UPPER(s_trans_name), COUNT(*) FROM tta_trips WHERE dt_trip_start >= '2026-08-01' AND dt_trip_start < '2026-09-01' GROUP BY 1",
     "root_cause": "backend/app/services/tta_dashboard.py:181-184 folds case only",
     "fix": "Business confirms the pairs; add a transporter alias table and map in load_df before the case fold.",
     "needs": "decision"},
    {"id": "F1b", "kpi": "Consignee count / Top Consignees",
     "evidence": "Tata Steel Ltd appears under 6+ spellings (TATA STEEL LIMITED, Tata Steel Ltd., TATA STEEL LTD, M/s Tata Steel Limited, ...).",
     "root_cause": f"{PI}:166 groups by raw customers.cne_name",
     "fix": "Add customers.cne_group (or a mapping table) and group by it.", "needs": "db write"},
    {"id": "F5", "kpi": "Fleet On-Time / per-carrier OTD / transit averages",
     "status": "PARTLY FIXED: since 2026-10-13 the default is ZONAL and feeds are never mixed; the card still does not show its denominator.",
     "evidence": f"Fleet On-Time (ZONAL) W1 rests on {FLEET[('W1', 'default')]['_known']} of "
                 f"{FLEET[('W1', 'default')]['trips']} trips, W2 on {FLEET[('W2', 'default')]['_known']} of {FLEET[('W2', 'default')]['trips']} "
                 "trips with a known delivery outcome; the card does not show that denominator.",
     "root_cause": "frontend/src/pages/TransporterList.tsx Fleet On-Time card shows fleet.otd_pct only",
     "fix": "Show 'n of N trips' under the card.",
     "needs": "decision"},
    {"id": "F13", "kpi": "Composite score / grade / rank",
     "evidence": f"W2 LOCAL: {sum(1 for r in SC[('W2', 'LOCAL')].values() if r['qualified'] and sum(r[c] is None for c in ('otd_pct', 'schedule_variance_hours', 'avg_detention_hours', 'violations_per_trip', 'avg_gps_uptime')) >= 4)} of {FLEET[('W2', 'LOCAL')]['qualified']} qualified carriers have 4 of 5 score inputs missing; up to 85% of their score weight is the 0.5 fill. On ZONAL (default) W2 the same applies to {sum(1 for r in SC[('W2', 'default')].values() if r['qualified'] and sum(r[c] is None for c in ('otd_pct', 'schedule_variance_hours', 'avg_detention_hours', 'violations_per_trip', 'avg_gps_uptime')) >= 4)} of {FLEET[('W2', 'default')]['qualified']}.",
     "root_cause": f"{TI}:85 pct.fillna(0.5)",
     "fix": "Score only over measured axes with a minimum (e.g. OTD known on >= 10 trips), or default to ZONAL.",
     "needs": "decision"},
    {"id": "L2", "kpi": "Consignor List name / Consignor Detail title",
     "evidence": f"Consignor 540 is shown as consignors.s_cnr_name = '{nm[0]['s_cnr_name']}' (one plant; the master row keeps changing: "
                 "'TATA STEEL-SANFAB' -> 'TATA STEEL- TSPDL' -> now this). 17 plant names sit under id 540.",
     "root_cause": "consignors master row for i_cnr_id 540 (written by sync)", "fix": "UPDATE consignors SET s_cnr_name='<group name>' WHERE i_cnr_id=540, and stop the sync overwriting it.",
     "needs": "db write"},
    {"id": "F14", "kpi": "Transporter List > Distance card; Compare > fleet 'Total distance'",
     "evidence": "(2026-10-05) W1 trip_scopes=LOCAL: /transporters fleet.total_km = 0.0, but no LOCAL trip has a distance (SQL SUM = NULL). "
                 "formatDistance(0) prints '0 km' instead of '-'.",
     "root_cause": f"{TI}:187 _rnd(df['distance_km'].sum(skipna=True), 0) (pandas sum of all-NaN = 0)",
     "fix": "df['distance_km'].sum(min_count=1), as the per-carrier total_km already does (F10).", "needs": "code",
     "status": "FIXED (transporter_insights.py:187 now sum(min_count=1); re-run: W1 LOCAL fleet.total_km = null = SQL)"},
    {"id": "L9", "kpi": "Transporter Detail > Peer Ranking '#' column",
     "evidence": "Ties and unscored carriers now exist: W1 'K RAJ AGENCIES' (56.6, tied with Kabra) shows #20 but its rank is 19; "
                 "W2 Roshan Enterprises #16 vs rank 15, ASHMI #21 vs 20, MANORATH (alt) #29 vs 28, CALCUTTA CARRIERS #39 vs 38, "
                 "and the unscored 'K RAJ AGENCIES .' gets #49 instead of '—'.",
     "root_cause": "frontend/src/pages/TransporterDetail.tsx:299 prints {i + 1}",
     "fix": "Return rank in peers (transporter_insights.py transporter_detail peers column list) and render p.rank ?? '—'.", "needs": "code",
     "status": "FIXED (peers carry rank, TransporterDetail.tsx:301 renders p.rank ?? '—'; re-run: every peer rank = SQL rank, all windows)"},
    {"id": "L7", "kpi": "Transporter List boxplots", "evidence": "Top 8 picked by non-null count, a different carrier set from the trend charts.",
     "root_cause": "backend/app/services/tta_dashboard.py:570", "fix": "Pass the overview's top_names into boxplot.", "needs": "code"},
    {"id": "L8", "kpi": "Improving vs Slipping", "evidence": "Previous window anchored on first/last departure, no minimum previous trips.",
     "root_cause": f"{TI}:330-338", "fix": "Anchor on the requested dates and require >= min_trips in the previous window.", "needs": "code"},
    {"id": "L10", "kpi": "Consignors Served", "evidence": "UI sums per-consignor distinct consignee counts; fine with one consignor, double counts with more.",
     "root_cause": "frontend/src/pages/ConsignorList.tsx:43", "fix": "Return a distinct count from /consignors/overview.", "needs": "code"},
]
for k in KPIS.values():
    if k["verdict"] is None:
        st = [p["status"] for p in k["proofs"]]
        k["verdict"] = "NOT VERIFIABLE" if not st else ("PROVEN" if all(s == "MATCH" for s in st) else "MISMATCH")
    if not k["formula"]:
        k["formula"] = k["objective"]
    if "W1" not in k["formula"] and k["proofs"]:
        p0 = next((p for p in k["proofs"] if p["window"] == "W1" and p["scope"].startswith("default")), k["proofs"][0])
        v = p0["sql_value"]
        k["formula"] += f" ; {p0['window']} {p0['scope']}: " + (v if len(v) <= 300 else v[:300] + " ...")
    if not k["upstream"] and k["proofs"]:
        p0 = next((p for p in k["proofs"] if p["window"] == "W1" and p["scope"].startswith("default")), k["proofs"][0])
        k["upstream"] = [[f"SQL result ({p0['window']} {p0['scope']})", p0["sql_value"][:300]]]
for k in KPIS.values():
    if k["verdict"] == "MISMATCH" and not any(f"({f['id']})" in k["stats"] for f in FINDINGS):
        print(f"WARNING: MISMATCH without a finding: {k['tab']} > {k['kpi']}")
out = {"area": "06 Compare & Benchmark / Transporters / Consignors / Consignees", "kpis": list(KPIS.values()), "findings": FINDINGS}
os.makedirs(os.path.dirname(OUT), exist_ok=True)
with open(OUT, "w", encoding="utf-8") as fh:
    json.dump(out, fh, ensure_ascii=False, indent=1)
cnt = {}
for k in KPIS.values():
    cnt[k["verdict"]] = cnt.get(k["verdict"], 0) + 1
print(f"-- KPIs: {len(KPIS)} {cnt} ; JSON -> {OUT}")
_common.done()
