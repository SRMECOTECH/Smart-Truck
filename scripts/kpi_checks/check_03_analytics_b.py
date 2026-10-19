"""KPI proof 03 — TTA Analytics: Transporters, Routes & Lanes, Geo Map, Heatmaps,
Fleet & Vehicles (+ the /transporters composite scorecard behind the league rows).

API = the live /tta/dashboard/* endpoints the pages call. SQL = an independent
recomputation from tta_trips LEFT JOIN tta_trip_metrics (1:1 on i_trip_no).
Medians/quantiles/correlations/percentile ranks are computed in plain Python
from SQL-fetched raw values (no pandas, so no shared code path).

Runs: W1 = Aug, W2 = Sep at the page default (ZONAL, since 2026-10-13 scope is
exclusive), plus W2 with trip_scope=LOCAL. Writes the per-KPI proof JSON to kpi_audit3/03_analytics_b.json
(override with KPI_OUT=path) and exits 1 on any mismatch.
"""
import json
import math
import os
import re
import time
import sys
import urllib.parse
from collections import defaultdict

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _common  # noqa: E402
from _common import sql, check, done  # noqa: E402

OUT = os.getenv("KPI_OUT", r"D:\SANJOY\SmartTruck\kpi_audit3\03_analytics_b.json")
# (window, label, dates, trip_scope sent to the API). Scope is exclusive since
# 2026-10-13: no param = ZONAL (the default), LOCAL is the only variant.
RUNS = [("W1", "default", ("2026-08-01", "2026-08-31"), None),
        ("W2", "default", ("2026-09-01", "2026-09-30"), None),
        ("W2", "trip_scope=LOCAL", ("2026-09-01", "2026-09-30"), "LOCAL")]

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
# "00:00" detention with no gate-out = not released yet, not a zero wait (load_df)
DET = "(CASE WHEN m.dt_ata_out IS NULL AND m.i_detention_min = 0 THEN NULL ELSE m.i_detention_min END)"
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

# ---------------------------------------------------------------- recording
_api_cache = {}
PROOFS = defaultdict(list)
EXTRA = {}  # key -> {"formula", "upstream"} taken from the W1 default run


def call(path, **params):
    """GET /api/v1<path>; returns (relative url as called, json)."""
    params = {k: v for k, v in params.items() if v is not None}
    url = f"/api/v1{path}" + ("?" + urllib.parse.urlencode(params) if params else "")
    for attempt in range(6):  # the user's backend sometimes drops a connection while it reloads data
        if url in _api_cache:
            break
        try:
            _api_cache[url] = _common.api(path, **params)
        except (ConnectionError, OSError) as e:
            if attempt == 5:
                raise
            print(f"  retry {url}: {e}")
            time.sleep(20)
    return url, _api_cache[url]


def Q(query, args=()):
    """Run SQL; returns (rows, the exact query on one line with args bound)."""
    rows = sql(query, args)
    with _common._conn.cursor() as cur:
        text = cur.mogrify(query, args)
    return rows, re.sub(r"\s+", " ", text).strip()


def val(v):
    return v if isinstance(v, (str, int, float)) or v is None else json.dumps(v, default=str, ensure_ascii=False)


def prove(key, win, scope, url, api_value, sql_text, sql_value, ok=None, tol=0.0,
          formula=None, upstream=None):
    name = f"{win}/{scope} {key}"
    if ok is None:
        ok = check(name, api_value, sql_value, tol)
    else:
        _common._results.append(ok)
        print(f"{'MATCH   ' if ok else 'MISMATCH'} | {name} | API={val(api_value)} | SQL={val(sql_value)}")
    PROOFS[key].append({"window": win, "scope": scope, "api_call": url, "api_value": val(api_value),
                        "sql": sql_text, "sql_value": val(sql_value),
                        "status": "MATCH" if ok else "MISMATCH"})
    if win == "W1" and scope == "default" and key not in EXTRA:
        EXTRA[key] = {"formula": formula, "upstream": upstream or []}


# ---------------------------------------------------------------- math helpers
def r1(v):
    return None if v is None else round(float(v), 1)


def r2(v):
    return None if v is None else round(float(v), 2)


def otd(on, n):
    return None if not n else round(100 * float(on) / float(n), 1)


def eq(a, b, tol):
    if a is None or b is None:
        return a is None and b is None
    return abs(float(a) - float(b)) <= tol + 1e-9


def quantile(sorted_v, q):
    """Linear-interpolation quantile (the 'type 7' definition)."""
    pos = (len(sorted_v) - 1) * q
    lo = math.floor(pos)
    hi = min(lo + 1, len(sorted_v) - 1)
    return sorted_v[lo] + (sorted_v[hi] - sorted_v[lo]) * (pos - lo)


def pearson(pairs):
    pairs = [(float(x), float(y)) for x, y in pairs if x is not None and y is not None]
    n = len(pairs)
    if n < 2:
        return None, n
    mx = sum(p[0] for p in pairs) / n
    my = sum(p[1] for p in pairs) / n
    sxy = sum((x - mx) * (y - my) for x, y in pairs)
    sxx = sum((x - mx) ** 2 for x, _ in pairs)
    syy = sum((y - my) ** 2 for _, y in pairs)
    return (round(sxy / math.sqrt(sxx * syy), 2) if sxx and syy else None), n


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


def ols(p):
    n = len(p)
    if n < 2:
        return None
    sx = sum(x for x, _ in p); sy = sum(y for _, y in p)
    sxx = sum(x * x for x, _ in p); sxy = sum(x * y for x, y in p)
    d = n * sxx - sx * sx
    return (n * sxy - sx * sy) / d if d else None


# ---------------------------------------------------------------- SQL builders
def frm(scope):
    s = (" AND t.s_trip_scope = 'LOCAL'" if scope == "LOCAL"
         else " AND COALESCE(t.s_trip_scope, 'ZONAL') = 'ZONAL'")  # default feed = ZONAL
    return f"""FROM tta_trips t LEFT JOIN tta_trip_metrics m ON m.i_trip_no = t.i_trip_no
WHERE t.dt_trip_start >= %s AND t.dt_trip_start < DATE_ADD(%s, INTERVAL 1 DAY){s}"""


def group_sql(key, w, scope):
    rows, text = Q(f"""
        SELECT {key} AS k, COUNT(*) trips,
               SUM({OT} = 1) ot_on, COUNT({OT}) ot_n,
               AVG({TR}) tr, AVG({PL}) pl,
               AVG(CASE WHEN {TR} IS NOT NULL AND {PL} IS NOT NULL THEN {TR} - {PL} END) sv,
               AVG({DET} / 60) det,
               AVG(m.d_distance_travelled_km) akm, SUM(m.d_distance_travelled_km) tkm,
               AVG({SPD}) spd,
               SUM(COALESCE(m.i_speed_violation, 0)) viol, COUNT(m.i_speed_violation) viol_n,
               AVG(m.d_uptime_pct) gps,
               COUNT(DISTINCT BINARY t.s_asset_id) veh,
               COUNT(DISTINCT BINARY t.s_dest_node_name) dests
        {frm(scope)} AND {key} IS NOT NULL GROUP BY k""", w)
    return {r["k"]: r for r in rows}, text


def expected_row(r, total):
    vpt = None if not r["viol_n"] else round(float(r["viol"]) / r["viol_n"], 1)
    return {
        "trips": r["trips"], "otd_pct": otd(r["ot_on"], r["ot_n"]), "ot_n": int(r["ot_n"]),
        "avg_transit_hours": r2(r["tr"]), "avg_planned_transit_hours": r2(r["pl"]),
        "schedule_variance_hours": r1(r["sv"]), "avg_detention_hours": r2(r["det"]),
        "avg_distance_km": r2(r["akm"]), "total_km": r2(r["tkm"]),
        "avg_speed_kmph": r2(r["spd"]), "speed_violations": int(r["viol"] or 0),
        "violations_per_trip": vpt, "avg_gps_uptime": r2(r["gps"]),
        "vehicles": r["veh"], "destinations": r["dests"],
        "share_pct": round(100 * r["trips"] / total, 1) if total else None,
    }


TOLS = {"otd_pct": 0.1, "schedule_variance_hours": 0.1, "violations_per_trip": 0.1, "share_pct": 0.1}


def table_proof(key, fld, api_rows, exp, keyfn, url, sql_text, win, scope, namekey="name",
                show=3, **kw):
    """Compare one column on ALL rows; values shown = row count + first rows."""
    by = {keyfn(r[namekey]): r for r in api_rows}
    tol = TOLS.get(fld, 0.011)
    bad = [k for k, e in exp.items() if k not in by or not eq(by[k].get(fld), e[fld], tol)]
    bad += [k for k in by if k not in exp]
    head = api_rows[:show]
    a = f"{len(api_rows)} rows; " + "; ".join(f"{r[namekey]}={r.get(fld)}" for r in head)
    s = f"{len(exp)} rows; " + "; ".join(f"{r[namekey]}={exp.get(keyfn(r[namekey]), {}).get(fld)}" for r in head)
    if fld == "trips":
        a += f"; sum {sum(r['trips'] for r in api_rows)}"
        s += f"; sum {sum(e['trips'] for e in exp.values())}"
    a += f"; rows differing from SQL {len(bad)}"
    s += "; rows differing 0"
    if bad:
        k = bad[0]
        print(f"         e.g. {k}: API={by.get(k, {}).get(fld)} SQL={exp.get(k, {}).get(fld)}")
    if head and not kw.get("formula"):
        e0 = exp.get(keyfn(head[0][namekey]), {})
        kw["formula"] = (f"{fld} for {head[0][namekey]} = {e0.get(fld)} "
                         f"(from {e0.get('trips')} trips; all {len(exp)} rows compared)")
    prove(key, win, scope, url, a, sql_text, s, ok=not bad, **kw)


LEAGUE = [("t_trips", "trips"), ("t_share", "share_pct"), ("t_otd", "otd_pct"),
          ("t_transit", "avg_transit_hours"), ("t_vsplan", "schedule_variance_hours"),
          ("t_det", "avg_detention_hours"), ("t_km", "total_km"), ("t_alerts", "violations_per_trip"),
          ("t_gps", "avg_gps_uptime"), ("t_veh", "vehicles"), ("t_dests", "destinations")]
LANE_COLS = [("l_trips", "trips"), ("l_otd", "otd_pct"), ("l_actual", "avg_transit_hours"),
             ("l_planned", "avg_planned_transit_hours"), ("l_var", "schedule_variance_hours"),
             ("l_km", "avg_distance_km"), ("l_speed", "avg_speed_kmph"), ("l_det", "avg_detention_hours")]
UP = lambda n: n.strip().upper()  # noqa: E731
SAME = lambda n: n  # noqa: E731


def run(win, scope, w, sc):
    d0, d1 = w
    P = {"date_from": d0, "date_to": d1, "trip_scope": sc}
    F = frm(sc)
    trows, ttext = Q(f"SELECT COUNT(*) n, SUM(t.s_trip_scope = 'LOCAL') local_n {F}", w)
    total, local_n = trows[0]["n"], int(trows[0]["local_n"] or 0)
    print(f"\n===== {win} {scope} {d0}..{d1}: {total} trips ({local_n} LOCAL) =====")

    # ------------------------------------------------------------ Transporters
    url_g, g = call("/tta/dashboard/group", by="transporter", min_trips=1, **P)
    g = g["rows"]
    tx, tx_sql = group_sql(TRANS_KEY, w, sc)
    exp_t = {k: expected_row(r, total) for k, r in tx.items()}
    top = g[0] if g else None
    for key, fld in LEAGUE:
        kw = {}
        if top and win == "W1":
            e = tx[UP(top["name"])]
            kw = {"t_trips": {"formula": f"COUNT(*) per carrier; {top['name']} = {e['trips']}; rows sum to {total}",
                              "upstream": [["trips in window", str(total)], ["of which LOCAL", str(local_n)],
                                           ["carriers (case/space folded)", str(len(exp_t))]]},
                  "t_share": {"formula": f"100 * {e['trips']} / {total} = {exp_t[UP(top['name'])]['share_pct']}"},
                  "t_otd": {"formula": f"on time / trips with an outcome = {int(e['ot_on'] or 0)} / {e['ot_n']} = {otd(e['ot_on'], e['ot_n'])} ({top['name']})",
                            "upstream": [[f"{top['name']} trips", str(e['trips'])], ["with a delivery outcome", str(e['ot_n'])],
                                         ["on time", str(int(e['ot_on'] or 0))]]},
                  "t_alerts": {"formula": f"SUM(i_speed_violation) / trips reporting it = {int(e['viol'])} / {e['viol_n']} ({top['name']})"},
                  }.get(key, {})
        table_proof(key, fld, g, exp_t, UP, url_g, tx_sql, win, scope, **kw)

    # best / worst OTD + risk map (frontend: trips >= 20 and otd not null)
    qual = sorted([(k, e) for k, e in exp_t.items() if e["trips"] >= 20 and e["otd_pct"] is not None],
                  key=lambda kv: -kv[1]["otd_pct"])
    api_q = [r for r in g if r["trips"] >= 20 and r["otd_pct"] is not None]
    thin = sum(1 for _, e in qual if e["ot_n"] < 20)
    a = (len(api_q), max((r["otd_pct"] for r in api_q), default=None))
    s = (len(qual), qual[0][1]["otd_pct"] if qual else None)
    prove("t_best", win, scope, url_g, f"qualifying {a[0]}; top OTD {a[1]}", tx_sql,
          f"qualifying {s[0]}; top OTD {s[1]}", ok=a == s,
          formula=f"carriers with >= 20 trips and an OTD: {s[0]}; best = {s[1]}; {thin} of them have < 20 outcomes")
    a = (len(api_q), min((r["otd_pct"] for r in api_q), default=None))
    s = (len(qual), qual[-1][1]["otd_pct"] if qual else None)
    prove("t_worst", win, scope, url_g, f"qualifying {a[0]}; bottom OTD {a[1]}", tx_sql,
          f"qualifying {s[0]}; bottom OTD {s[1]}", ok=a == s,
          formula=f"same pool of {s[0]} carriers; worst = {s[1]}")
    a = sum(1 for r in api_q if r["avg_transit_hours"] is not None)
    s = sum(1 for _, e in qual if e["avg_transit_hours"] is not None)
    prove("t_risk", win, scope, url_g, f"{a} bubbles", tx_sql, f"{s} bubbles",
          formula=f"one bubble per qualifying carrier with transit and OTD = {s}")

    # radar: pool trips >= 20 in API order, default first 3; min-max per axis, null -> 50
    pool_a = [r for r in g if r["trips"] >= 20]
    pool_s = sorted([(k, e) for k, e in exp_t.items() if e["trips"] >= 20], key=lambda kv: -kv[1]["trips"])

    def norm(vals_all, v, invert=False):
        vals = [x for x in vals_all if x is not None]
        if v is None or not vals or max(vals) == min(vals):
            return 50
        n = 100 * (v - min(vals)) / (max(vals) - min(vals))
        return round(100 - n if invert else n)
    axes = [("otd_pct", False), ("avg_transit_hours", True), ("avg_detention_hours", True),
            ("violations_per_trip", True), ("avg_gps_uptime", False)]
    a = [[norm([r[f] for r in pool_a], r[f], inv) for f, inv in axes] for r in pool_a[:3]]
    s = [[norm([e[f] for _, e in pool_s], e[f], inv) for f, inv in axes] for _, e in pool_s[:3]]
    prove("t_radar", win, scope, url_g, a, tx_sql, s,
          formula=f"top 3 by trips, axes [OTD, transit, detention, alerts, GPS] scaled 0-100 over {len(pool_s)} carriers: {s}")

    # box plot: top 10 by count of transit values
    url_b, bx = call("/tta/dashboard/boxplot", group_by="transporter", metric="transit_hours", top=10, **P)
    bx = bx["groups"] if isinstance(bx, dict) else bx
    trrows, trtext = Q(f"SELECT {TRANS_KEY} k, {TR} v {F} AND {TR} IS NOT NULL", w)
    trv = defaultdict(list)
    for r in trrows:
        trv[r["k"]].append(float(r["v"]))
    ranked = sorted(trv.items(), key=lambda kv: -len(kv[1]))
    if bx:
        b = bx[0]
        v = sorted(trv[UP(b["group"])])
        q1, md, q3 = quantile(v, .25), quantile(v, .5), quantile(v, .75)
        lo = min(x for x in v if x >= q1 - 1.5 * (q3 - q1))
        hi = max(x for x in v if x <= q3 + 1.5 * (q3 - q1))
        a = [len(bx), b["group"], b["count"], b["q1"], b["median"], b["q3"], b["whisker_lo"], b["whisker_hi"]]
        s = [min(10, len(ranked)), b["group"], len(v), r2(q1), r2(md), r2(q3), r2(lo), r2(hi)]
        ok = a == s and len(v) == len(ranked[0][1])
    else:
        a, s, ok = [0], [min(10, len(ranked))], len(ranked) == 0
    prove("t_box", win, scope, url_b, a, trtext, s, ok=ok,
          formula=f"[groups, leader, n, Q1, median, Q3, whisker lo, whisker hi] = {s}")

    # composite scorecard (/transporters) recomputed from the SQL aggregates
    url_s, scj = call("/transporters", **P)
    rows = scj["data"]
    qk = [k for k in exp_t if exp_t[k]["trips"] >= scj["min_trips"]]
    rounded = {
        "otd_pct": {k: exp_t[k]["otd_pct"] for k in qk},
        "schedule_variance_hours": {k: exp_t[k]["schedule_variance_hours"] for k in qk},
        "avg_detention_hours": {k: r1(tx[k]["det"]) for k in qk},
        "violations_per_trip": {k: exp_t[k]["violations_per_trip"] for k in qk},
        "avg_gps_uptime": {k: r1(tx[k]["gps"]) for k in qk},
    }
    weights = [("otd_pct", False, .4), ("schedule_variance_hours", True, .15),
               ("avg_detention_hours", True, .15), ("violations_per_trip", True, .15),
               ("avg_gps_uptime", False, .15)]
    num = {k: 0.0 for k in qk}
    den, measured = 0.0, set()
    for col, lower, wt in weights:
        vals = [None if rounded[col][k] is None else float(rounded[col][k]) for k in qk]
        if sum(v is not None for v in vals) < 2:
            continue
        for k, p in zip(qk, pct_rank(vals, ascending=not lower)):
            num[k] += (0.5 if p is None else p) * wt
            if p is not None:
                measured.add(k)
        den += wt
    s_exp = {k: (round(100 * num[k] / den, 1) if den and k in measured else None) for k in qk}
    api_sc = {UP(r["name"]): r for r in rows}
    order = sorted((v for v in s_exp.values() if v is not None), reverse=True)
    bad_s = sum(1 for k in qk if not eq(api_sc.get(k, {}).get("score"), s_exp[k], 0.1))
    bad_g = sum(1 for k in qk if api_sc.get(k, {}).get("grade") != grade(s_exp[k]))
    bad_r = sum(1 for k in qk if api_sc.get(k, {}).get("rank") !=
                (None if s_exp[k] is None else order.index(s_exp[k]) + 1))
    best_k = max((k for k in qk if s_exp[k] is not None), key=lambda k: s_exp[k], default=None)
    a_best = api_sc.get(best_k, {}) if best_k else {}
    a = (f"carriers {len(rows)}; qualified {scj['fleet'].get('qualified')}; #1 {a_best.get('name')} "
         f"{a_best.get('score')} {a_best.get('grade')}; rows differing score/grade/rank {bad_s}/{bad_g}/{bad_r}")
    s = (f"carriers {len(exp_t)}; qualified {len(qk)}; #1 {a_best.get('name')} "
         f"{s_exp.get(best_k)} {grade(s_exp.get(best_k))}; rows differing 0/0/0")
    prove("t_score", win, scope, url_s, a, tx_sql + " -- then per-axis average-tie percentile rank on the 1-dp values, weights .40/.15/.15/.15/.15, missing axis = 0.5",
          s, ok=(bad_s, bad_g, bad_r) == (0, 0, 0) and len(rows) == len(exp_t)
          and scj["fleet"].get("qualified") == len(qk),
          formula=f"score = 100 * sum(w * pct_rank) / sum(w); #1 {a_best.get('name')} = {s_exp.get(best_k)}")

    # ------------------------------------------------------------ Routes & Lanes
    url_l, lanes = call("/tta/dashboard/group", by="destination", min_trips=1, **P)
    lanes = lanes["rows"]
    dx, dx_sql = group_sql("t.s_dest_node_name COLLATE utf8mb4_bin", w, sc)
    exp_d = {k: expected_row(r, total) for k, r in dx.items()}
    for key, fld in LANE_COLS:
        kw = {}
        if key == "l_trips" and win == "W1":
            kw = {"formula": f"COUNT(*) per destination, rows sum to {total}",
                  "upstream": [["destinations", str(len(exp_d))], ["trips", str(total)]]}
        table_proof(key, fld, lanes, exp_d, SAME, url_l, dx_sql, win, scope, **kw)
    floor3 = 3 if len(lanes) >= 20 else 1
    s10 = 10 if len(lanes) >= 20 else 1
    v5 = 5 if len(lanes) >= 20 else 1
    pts = [(float(dx[k]["akm"]), float(dx[k]["tr"])) for k, e in exp_d.items()
           if e["trips"] >= floor3 and dx[k]["akm"] is not None and dx[k]["tr"] is not None]
    apts = [(r["avg_distance_km"], r["avg_transit_hours"]) for r in lanes
            if r["trips"] >= floor3 and r["avg_distance_km"] is not None and r["avg_transit_hours"] is not None]
    sa, ss = ols(apts), ols(pts)
    a = (len(apts), None if sa is None else round(sa, 4))
    s = (len(pts), None if ss is None else round(ss, 4))
    prove("l_scatter", win, scope, url_l, f"points {a[0]}; slope {a[1]} h/km", dx_sql,
          f"points {s[0]}; slope {s[1]} h/km", ok=a[0] == s[0] and eq(a[1], s[1], 0.0005),
          formula=f"unweighted OLS of lane avg transit on lane avg km over {s[0]} lanes (>= {floor3} trips): slope {s[1]}")
    slow_a = sorted([r for r in lanes if r["trips"] >= s10 and r["avg_speed_kmph"] is not None],
                    key=lambda r: r["avg_speed_kmph"])[:3]
    slow_s = sorted([(k, e) for k, e in exp_d.items() if e["trips"] >= s10 and e["avg_speed_kmph"] is not None],
                    key=lambda kv: kv[1]["avg_speed_kmph"])[:3]
    a = [[r["name"], r["avg_speed_kmph"]] for r in slow_a]
    s = [[k, e["avg_speed_kmph"]] for k, e in slow_s]
    prove("l_slow", win, scope, url_l, a, dx_sql, s, formula=f"lowest AVG(distance / moving h) among lanes >= {s10} trips: {s}")
    var_s = [(k, e["schedule_variance_hours"]) for k, e in exp_d.items()
             if e["trips"] >= v5 and e["schedule_variance_hours"] is not None]
    var_a = [(r["name"], r["schedule_variance_hours"]) for r in lanes
             if r["trips"] >= v5 and r["schedule_variance_hours"] is not None]
    mx = lambda L, f: f(L, key=lambda x: x[1]) if L else (None, None)  # noqa: E731
    a, s = mx(var_a, max), mx(var_s, max)
    prove("l_behind", win, scope, url_l, f"lanes {len(var_a)}; behind (>0) {sum(v > 0 for _, v in var_a)}; top {a[0]} {a[1]}",
          dx_sql, f"lanes {len(var_s)}; behind (>0) {sum(v > 0 for _, v in var_s)}; top {s[0]} {s[1]}",
          ok=len(var_a) == len(var_s) and eq(a[1], s[1], 0.1),
          formula=f"max AVG(transit - plan) per lane, lanes >= {v5} trips: {s[0]} {s[1]} h")
    a, s = mx(var_a, min), mx(var_s, min)
    prove("l_ahead", win, scope, url_l, f"lanes {len(var_a)}; top {a[0]} {a[1]}", dx_sql,
          f"lanes {len(var_s)}; top {s[0]} {s[1]}", ok=len(var_a) == len(var_s) and eq(a[1], s[1], 0.1),
          formula=f"min AVG(transit - plan) per lane: {s[0]} {s[1]} h")
    a = sum(r["trips"] for r in lanes[:40])
    s = sum(sorted((e["trips"] for e in exp_d.values()), reverse=True)[:40])
    prove("l_treemap", win, scope, url_l, a, dx_sql, s,
          formula=f"trips in the 40 busiest lanes = {s} of {total}")

    # ------------------------------------------------------------ Geo Map
    url_geo, geo = call("/tta/dashboard/geo", **P)
    pts_g = geo["points"]
    mapped = sum(p["trips"] for p in pts_g)
    unm = sum(u["trips"] for u in geo["unmapped"])
    exp_pct = round(100 * mapped / total, 1) if total else 0
    prove("g_pct", win, scope, url_geo, f"mapped_pct {geo['mapped_pct']}; mapped {mapped} + unmapped {unm}",
          ttext, f"total {total}; 100 * {mapped} / {total} = {exp_pct}",
          ok=mapped + unm == total and eq(geo["mapped_pct"], exp_pct, 0.05),
          formula=f"100 * mapped {mapped} / all {total} = {exp_pct}")
    by_name = defaultdict(int)
    for p in pts_g + geo["unmapped"]:
        by_name[p["destination"]] += p["trips"]
    bad = sum(1 for k, e in exp_d.items() if by_name.get(k) != e["trips"])
    dup = len(pts_g) - len({p["destination"] for p in pts_g})
    big = max(pts_g, key=lambda p: p["trips"]) if pts_g else {}
    prove("g_flow", win, scope, url_geo,
          f"points {len(pts_g)}; duplicate destinations {dup}; {big.get('destination')}={big.get('trips')}; destinations whose trips differ from SQL {bad}",
          dx_sql, f"destinations {len(exp_d)}; {big.get('destination')}={exp_d.get(big.get('destination'), {}).get('trips')}; differing 0",
          ok=bad == 0 and dup == 0, formula=f"one bubble per destination; largest {big.get('destination')} = {big.get('trips')} trips")
    badd = [p["destination"] for p in pts_g if not all(
        eq(p[f], exp_d[p["destination"]][f], TOLS.get(f, 0.011))
        for f in ("trips", "otd_pct", "avg_transit_hours", "avg_distance_km", "total_km"))]
    if badd:
        print(f"         e.g. {badd[0]}")
    a = f"{len(pts_g)} rows; " + "; ".join(
        f"{p['destination']}={[p['trips'], p['otd_pct'], p['avg_transit_hours'], p['avg_distance_km'], p['total_km']]}"
        for p in sorted(pts_g, key=lambda p: -p["trips"])[:2]) + f"; rows differing {len(badd)}"
    s = f"{len(pts_g)} rows; " + "; ".join(
        f"{p['destination']}={[exp_d[p['destination']][f] for f in ('trips', 'otd_pct', 'avg_transit_hours', 'avg_distance_km', 'total_km')]}"
        for p in sorted(pts_g, key=lambda p: -p["trips"])[:2]) + "; rows differing 0"
    prove("g_detail", win, scope, url_geo, a, dx_sql, s, ok=not badd,
          formula="per mapped destination: [trips, OTD %, avg transit h, avg km, total km]")
    a = [[u["destination"], u["trips"]] for u in geo["unmapped"]]
    prove("g_unmapped", win, scope, url_geo, a, ttext, f"total {total} - mapped {mapped} = {total - mapped}",
          ok=sum(x[1] for x in a) == total - mapped and all(u["destination"] in exp_d for u in geo["unmapped"]),
          formula=f"trips not geocoded = {total} - {mapped} = {total - mapped}")

    # ------------------------------------------------------------ Heatmaps
    url_dh, dh = call("/tta/dashboard/heatmap/dow-hour", **P)
    dh = dh["values"]
    crows, ctext = Q(f"SELECT WEEKDAY(t.dt_trip_start) d, HOUR(t.dt_trip_start) h, COUNT(*) n {F} GROUP BY 1, 2", w)
    cells = {(r["d"], r["h"]): r["n"] for r in crows}
    bad = sum(1 for d in range(7) for h in range(24) if dh[d][h] != cells.get((d, h), 0))
    pk = max(cells, key=cells.get) if cells else (0, 0)
    prove("h_dow", win, scope, url_dh,
          f"sum {sum(map(sum, dh))}; peak (dow {pk[0]}, {pk[1]}h) = {dh[pk[0]][pk[1]]}; cells differing {bad} of 168",
          ctext, f"sum {sum(cells.values())}; peak (dow {pk[0]}, {pk[1]}h) = {cells.get(pk, 0)}; cells differing 0",
          ok=bad == 0, formula=f"COUNT(*) per (WEEKDAY, HOUR); peak cell {pk} = {cells.get(pk, 0)}")

    mrows, mtext = Q(f"""SELECT {TRANS_KEY} k, DATE_FORMAT(t.dt_trip_start, '%%Y-%%m') mo, COUNT(*) n,
                                SUM({OT} = 1) on_, COUNT({OT}) ot_n, AVG({TR}) tr,
                                AVG({DET} / 60) det, AVG(m.d_uptime_pct) gps
                         {F} GROUP BY 1, 2""", w)
    parts_a, parts_s, total_bad, urls = [], [], 0, []
    top12 = sorted(exp_t.items(), key=lambda kv: -kv[1]["trips"])
    cut = top12[11][1]["trips"] if len(top12) >= 12 else 0
    rows_ok = True
    for metric, f in [("trips", lambda r: r["n"]), ("otd_pct", lambda r: otd(r["on_"], r["ot_n"])),
                      ("transit_hours", lambda r: r1(r["tr"])), ("detention_hours", lambda r: r1(r["det"])),
                      ("gps_uptime", lambda r: r1(r["gps"]))]:
        u, pv = call("/tta/dashboard/heatmap/pivot", rows="transporter", cols="dept_month", metric=metric, top=12, **P)
        urls.append(u)
        cell = {(r["k"], r["mo"]): f(r) for r in mrows}
        bad = sum(1 for i, name in enumerate(pv["rows"]) for j, mo in enumerate(pv["cols"])
                  if not eq(pv["values"][i][j], cell.get((UP(name), mo)), 0.1))
        if not pv["cols"]:  # API dropped every column: SQL must have no value either
            bad += sum(1 for (k, _), v in cell.items() if v is not None and k in {UP(n) for n in pv["rows"]})
        total_bad += bad
        rows_ok &= all(exp_t[UP(n)]["trips"] >= cut for n in pv["rows"]) and len(pv["rows"]) == min(12, len(top12))
        if pv["rows"]:
            c0 = pv["cols"][0] if pv["cols"] else None  # all-null metric -> no columns
            parts_a.append(f"{metric}: {pv['rows'][0]}={pv['values'][0][0] if c0 else None}")
            r0 = UP(pv["rows"][0])
            parts_s.append(f"{metric}: {pv['rows'][0]}={cell.get((r0, c0)) if c0 else [v for (k, _), v in cell.items() if k == r0 and v is not None] or None}")
    prove("h_tmonth", win, scope, " ; ".join(urls),
          "; ".join(parts_a) + f"; cells differing (5 metrics) {total_bad}; rows are top 12 by trips {rows_ok}",
          mtext, "; ".join(parts_s) + "; cells differing 0; rows are top 12 by trips True",
          ok=total_bad == 0 and rows_ok, formula="carrier x month mean of the metric, top 12 carriers by trips")
    url_dm, dm = call("/tta/dashboard/heatmap/pivot", rows="destination", cols="dept_month", metric="trips", top=15, **P)
    drows, dtext = Q(f"SELECT t.s_dest_node_name COLLATE utf8mb4_bin k, DATE_FORMAT(t.dt_trip_start, '%%Y-%%m') mo, COUNT(*) n {F} GROUP BY 1, 2", w)
    dcell = {(r["k"], r["mo"]): r["n"] for r in drows}
    bad = sum(1 for i, n in enumerate(dm["rows"]) for j, mo in enumerate(dm["cols"])
              if (dm["values"][i][j] or 0) != dcell.get((n, mo), 0))
    top15 = sorted(exp_d.items(), key=lambda kv: -kv[1]["trips"])[:15]
    a = f"rows {len(dm['rows'])} x cols {dm['cols']}; first {dm['rows'][0] if dm['rows'] else None}={dm['values'][0][0] if dm['rows'] else None}; cells differing {bad}"
    s = f"rows {len(top15)} x cols {dm['cols']}; first {top15[0][0] if top15 else None}={top15[0][1]['trips'] if top15 else None}; cells differing 0"
    prove("h_dmonth", win, scope, url_dm, a, dtext, s, ok=bad == 0 and len(dm["rows"]) == len(top15),
          formula=f"COUNT(*) per (destination, month), top 15 destinations; first = {s}")

    url_c, cr = call("/tta/dashboard/correlation", **P)
    lab = cr["labels"]
    rrows, rtext = Q(f"""SELECT {TR} tr, {PL} pl, m.d_distance_travelled_km km,
                                m.i_stoppage_time_min / 60 st, m.i_delivery_delta_min / 60 dl,
                                m.i_speed_violation sv {F}""", w)
    colmap = {"transit_hours": "tr", "planned_transit_hours": "pl", "distance_km": "km",
              "stop_hours": "st", "delivery_delta_hours": "dl", "speed_violations": "sv"}
    eligible = {c: sum(r[k] is not None for r in rrows) > 10 for c, k in colmap.items()}
    a, s, ok = [], [], True
    for x, y in [("transit_hours", "distance_km"), ("stop_hours", "delivery_delta_hours"),
                 ("transit_hours", "planned_transit_hours"), ("speed_violations", "transit_hours")]:
        av = cr["values"][lab.index(x)][lab.index(y)] if x in lab and y in lab else None
        sv, n = pearson([(r[colmap[x]], r[colmap[y]]) for r in rrows]) if eligible[x] and eligible[y] else (None, 0)
        ok &= eq(av, sv, 0.01)
        a.append(f"{x}~{y}={av}")
        s.append(f"{x}~{y}={sv} (n={n})")
    prove("h_corr", win, scope, url_c, "; ".join(a), rtext, "; ".join(s), ok=ok,
          formula="pairwise-complete Pearson r: " + "; ".join(s))

    # ------------------------------------------------------------ Fleet & Vehicles
    url_f, fl = call("/tta/dashboard/fleet", **P)
    om, om_sql = group_sql(OWN_MKT, w, sc)
    exp_om = {k: expected_row(r, total) for k, r in om.items()}
    for key, fld in [("f_trips", "trips"), ("f_otd", "otd_pct"), ("f_transit", "avg_transit_hours"),
                     ("f_veh", "vehicles")]:
        kw = {}
        if key == "f_trips" and win == "W1":
            kw = {"formula": f"COUNT(*) per own/market class; classified {sum(e['trips'] for e in exp_om.values())} of {total} (LOCAL has no class)",
                  "upstream": [["trips", str(total)], ["LOCAL (unclassified)", str(local_n)]]}
        table_proof(key, fld, fl["own_market"], exp_om, SAME, url_f, om_sql, win, scope, show=2, **kw)
    # card drill-downs must reconcile with the Own card
    if "Own" in om:
        o = om["Own"]
        own_tr = Q(f"SELECT COUNT({TR}) n {F} AND {OWN_MKT} = 'Own'", w)[0][0]["n"]
        for key, dk, want in [("f_trips", "analytics.trips", (o["trips"], o["trips"])),
                              ("f_otd", "analytics.otd_pct", (o["ot_n"], o["ot_n"] - int(o["ot_on"] or 0))),
                              ("f_transit", "analytics.avg_transit_hours", (own_tr, own_tr)),
                              ("f_veh", "analytics.vehicles", (o["veh"], o["veh"]))]:
            u, d = call(f"/drilldown/{dk}", own_market="Own", limit=1, **P)
            got = (d["total"], d["matched"])
            prove(key, win, scope + " (Own card drill)", u, f"total/matched {list(got)}", om_sql,
                  f"total/matched {list(want)}", ok=got == tuple(want))
    a = sorted([r["name"], r["avg_gps_uptime"], r["violations_per_trip"], r["avg_detention_hours"]] for r in fl["own_market"])
    s = sorted([k, e["avg_gps_uptime"], e["violations_per_trip"], e["avg_detention_hours"]] for k, e in exp_om.items())
    ok = len(a) == len(s) and all(x[0] == y[0] and eq(x[1], y[1], 0.011) and eq(x[2], y[2], 0.1) and eq(x[3], y[3], 0.011)
                                  for x, y in zip(a, s))
    prove("f_bars", win, scope, url_f, a, om_sql, s, ok=ok,
          formula=f"[class, GPS %, alerts/trip, detention h] (OTD and transit proven on the cards): {s}")
    vrows, vtext = Q(f"SELECT {VCAT} k, COUNT(*) n {F} GROUP BY 1", w)
    a = {r["name"]: r["trips"] for r in fl["vehicle_category"]}
    s = {r["k"]: r["n"] for r in vrows}
    prove("f_vcat", win, scope, url_f, a, vtext, s, formula=f"COUNT(*) per derived vehicle category: {s}")
    dt, dt_sql = group_sql("m.s_tag COLLATE utf8mb4_bin", w, sc)
    a = [[r["name"], r["trips"], r["avg_gps_uptime"]] for r in fl["device_type"]]
    s = [[k, r["trips"], r2(r["gps"])] for k, r in dt.items()]
    prove("f_tag", win, scope, url_f, a, dt_sql, s, formula=f"COUNT and AVG(uptime) per m.s_tag: {s}")
    am, am_sql = group_sql("m.s_asset_make COLLATE utf8mb4_bin", w, sc)
    a = sorted([r["name"], r["trips"], r["otd_pct"]] for r in fl["asset_make"])
    s = sorted([k, r["trips"], otd(r["ot_on"], r["ot_n"])] for k, r in am.items())
    prove("f_make", win, scope, url_f, a, am_sql, s, formula=f"COUNT and OTD per m.s_asset_make ({len(s)} makes)")

    veh, vh_text = Q(f"""SELECT t.s_asset_id COLLATE utf8mb4_bin v, COUNT(*) trips,
                         SUM(COALESCE(m.i_speed_violation, 0)) viol, AVG(m.d_uptime_pct) gps,
                         COUNT(m.d_uptime_pct) gps_n, SUM(m.d_distance_travelled_km) km
                  {F} AND t.s_asset_id IS NOT NULL GROUP BY 1""", w)
    vv = {r["v"]: r for r in veh}
    tv = fl["top_violating_vehicles"]
    top15 = sorted(veh, key=lambda r: -r["viol"])[:15]
    badv = sum(1 for r in tv if r["vehicle_no"] not in vv or r["trips"] != vv[r["vehicle_no"]]["trips"]
               or r["violations"] != int(vv[r["vehicle_no"]]["viol"])
               or not eq(r["total_km"], r2(vv[r["vehicle_no"]]["km"]), 0.011)
               or not eq(r["avg_gps_uptime"], r2(vv[r["vehicle_no"]]["gps"]), 0.011))
    a = f"alerts {[r['violations'] for r in tv]}; rows whose trips/alerts/GPS/km differ {badv}"
    s = f"alerts {[int(r['viol']) for r in top15]}; rows differing 0"
    prove("f_viol", win, scope, url_f, a, vh_text, s, ok=badv == 0 and [r["violations"] for r in tv] == [int(r["viol"]) for r in top15],
          formula=f"SUM(i_speed_violation) per vehicle, top 15; #1 {top15[0]['v'] if top15 else None} = {int(top15[0]['viol']) if top15 else None}")
    low = sorted([r for r in veh if r["gps"] is not None and r["gps"] < 80 and r["gps_n"] >= 2],
                 key=lambda r: r["gps"])[:15]
    lg = fl["low_gps_vehicles"]
    badl = sum(1 for x, y in zip(lg, low) if x["vehicle_no"] != y["v"] or not eq(x["avg_gps_uptime"], y["gps"], 0.011)
               or x["trips"] != y["trips"] or not eq(x["total_km"], r2(y["km"]), 0.011))
    a = f"rows {len(lg)}; " + "; ".join(f"{r['vehicle_no']}={r['avg_gps_uptime']}" for r in lg[:3]) + f"; rows differing {badl}"
    s = f"rows {len(low)}; " + "; ".join(f"{r['v']}={r2(r['gps'])}" for r in low[:3]) + "; rows differing 0"
    prove("f_lowgps", win, scope, url_f, a, vh_text, s, ok=len(lg) == len(low) and badl == 0,
          formula=f"vehicles with AVG(uptime) < 80 over >= 2 readings, worst first: {len(low)}")

    url_h, ds = call("/tta/dashboard/distribution", metric="gps_uptime", **P)
    urows, utext = Q(f"SELECT m.d_uptime_pct u {F} AND m.d_uptime_pct IS NOT NULL", w)
    up = sorted(float(r["u"]) for r in urows)
    st = ds.get("stats") or {}
    if up:
        last = ds["histogram"][-1]
        a = [st.get("count"), st.get("mean"), st.get("median"), sum(b["count"] for b in ds["histogram"]), last["count"]]
        s = [len(up), r2(sum(up) / len(up)), r2(quantile(up, .5)), len(up),
             sum(1 for u in up if u >= last["bin_start"] - 0.005)]
        ok = a[0] == s[0] and eq(a[1], s[1], 0.011) and eq(a[2], s[2], 0.011) and a[3:] == s[3:]
    else:
        a, s, ok = [st.get("count"), len(ds["histogram"])], [None, 0], not st and not ds["histogram"]
    prove("f_hist", win, scope, url_h, a, utext, s, ok=ok,
          formula=f"[n, mean, median, bins sum, top-bin count] = {s}")

    # consignor scope (one headline, W1 only)
    if win == "W1":
        u, gs = call("/tta/dashboard/group", by="transporter", min_trips=1, consignor_id=540, **P)
        crow, ctext2 = Q(f"SELECT COUNT(*) n {F} AND t.i_cnr_id = 540", w)
        prove("t_trips", win, "consignor_id=540", u, sum(r["trips"] for r in gs["rows"]), ctext2, crow[0]["n"])


# ---------------------------------------------------------------- KPI catalogue
TS = "backend/app/services/tta_dashboard.py"
GRP = f"GET /api/v1/tta/dashboard/group?by=transporter&min_trips=1 -> {TS}:408-448 (_group_summary_df)"
LNG = f"GET /api/v1/tta/dashboard/group?by=destination&min_trips=1 -> {TS}:408-448 (_group_summary_df)"
FLT = f"GET /api/v1/tta/dashboard/fleet -> {TS}:615-640"
GEO = f"GET /api/v1/tta/dashboard/geo -> {TS}:451-473"
SMALL = "Floor counts trips, not trips with an outcome (F5)."
META = {
    # key: (tab, kpi, chart, objective, source, stats, note)
    "t_trips": ("Transporters", "League Table — Trips", "Table", "Trip volume per carrier.", GRP + ", case fold :180-188; Transporters.tsx:27", "OK",
                "Rows add up to the headline trip count. Case/space variants are folded; punctuation variants are not (F7)."),
    "t_share": ("Transporters", "League Table — Share", "Table (progress bar)", "Carrier share of all filtered trips.", GRP + " (:438)", "OK", "Share of all trips in the window and scope."),
    "t_otd": ("Transporters", "League Table — OTD %", "Table", "On-time rate per carrier.", GRP + " (:416, _otd :313)",
              "Denominator is trips with an outcome (correct), but LOCAL trips carry no outcome, so LOCAL-heavy carriers rest on tiny samples (F5).",
              "Of trips with a known delivery result, the share on time. Under trip_scope=LOCAL every carrier is null: the LOCAL feed carries no delivery status or delta."),
    "t_transit": ("Transporters", "League Table — Transit", "Table", "Average actual transit hours per carrier.", GRP + " (:419)",
                  "OK as a trip mean; it mostly reflects each carrier's LOCAL/ZONAL mix.", "Average hours on the road per trip that has a transit time."),
    "t_vsplan": ("Transporters", "League Table — Vs plan", "Table", "Mean of (transit - planned window) per trip.", GRP + " (:422, :441; sched_var load_df :170)",
                 "OK (paired per-trip mean). Most planned windows are a 24 h default ETA (F12).", "Negative = faster than the planned window, which is usually the default 24 h ETA."),
    "t_det": ("Transporters", "League Table — Detention", "Table", "Average detention hours per carrier.", GRP + " (:423; placeholder rule load_df :160-162)", "OK (NULL excluded, not 0). A 0-minute detention with no gate-out is the feed's 'not released yet' placeholder and is now NULL (load_df :160-162), which raised averages, e.g. W1 Manorath 0.68 -> 3.37 h.", "LOCAL trips carry no detention, so LOCAL-only carriers show '—'."),
    "t_km": ("Transporters", "League Table — Total km", "Table", "GPS distance run per carrier.", GRP + " (:426, sum min_count=1)", "OK — a carrier with no distance now shows null, not 0 (earlier F1 fix is live).",
             "LOCAL trips have no distance; under trip_scope=LOCAL every row is '—'."),
    "t_alerts": ("Transporters", "League Table — Alerts/trip", "Table", "Speed alerts per trip that reports telemetry.", GRP + " (:427-436)", "OK — denominator is trips with telemetry.",
                 "The feed seems to count pings over the limit, not events (≈2000 on one trip)."),
    "t_gps": ("Transporters", "League Table — GPS %", "Table", "Average GPS uptime per carrier.", GRP + " (:429)", "OK", "ZONAL trips only carry uptime."),
    "t_veh": ("Transporters", "League Table — Vehicles", "Table", "Distinct vehicles per carrier.", GRP + " (:430)", "OK", "Case-sensitive distinct vehicle numbers."),
    "t_dests": ("Transporters", "League Table — Dests", "Table", "Distinct destinations per carrier.", GRP + " (:431)", "OK", "Breadth of route coverage."),
    "t_best": ("Transporters", "Best OTD %", "Horizontal bar", "Top 10 carriers by OTD with >= 20 trips.", GRP + "; Transporters.tsx:38-43", SMALL,
               "Check the outcome count behind any 100% before rewarding a carrier. LOCAL scope: no carrier qualifies (no outcomes), chart is empty."),
    "t_worst": ("Transporters", "Worst OTD %", "Horizontal bar", "Bottom 10 carriers by OTD with >= 20 trips.", GRP + "; Transporters.tsx:44", SMALL + " Punctuation variants still split (F7).",
                "Merge name variants and check sample size before acting."),
    "t_risk": ("Transporters", "Risk Map", "Scatter / bubble", "Carrier transit (x) vs OTD (y), size trips, colour detention.", GRP + "; Transporters.tsx:75-80",
               SMALL + " x-axis mostly reflects LOCAL/ZONAL mix.", "Big bubbles bottom-right = lots of freight on slow, unreliable carriers."),
    "t_radar": ("Transporters", "Head-to-head Radar", "Radar", "Top 3 carriers on 5 axes, min-max scaled over carriers >= 20 trips.", GRP + "; Transporters.tsx:47-73 (client)",
                "A carrier with no data on an axis is drawn at 50, like a mid-pack carrier; one outlier stretches Violations/Transit (F9).",
                "Bigger shape = better, but 50 can mean 'no data'. Under LOCAL scope four of five axes are all 50."),
    "t_box": ("Transporters", "Transit Time Spread", "Box plot", "Transit spread for the 10 carriers with the most transit values.", f"GET /api/v1/tta/dashboard/boxplot -> {TS}:566-590",
              "OK (linear quantiles, 1.5 IQR whiskers).", "Short box = predictable carrier."),
    "t_score": ("Transporters", "Composite score / grade / rank (/transporters, opened from a league row)", "Table",
                "0-100 score from percentile ranks of OTD 40%, vs plan, detention, alerts, GPS 15% each.",
                "GET /api/v1/transporters -> backend/app/services/transporter_insights.py:66-160 (composite_score, _scorecard)",
                "OTD weighs 40% but is ranked on tiny samples; qualification counts trips not measured trips; ranks are taken on 1-dp values (F6). A carrier measured on one axis (15% of the weight) still gets a full grade (F15).",
                "A relative league position, not an absolute mark. Under trip_scope=LOCAL only the vs-plan axis has data, so every carrier gets an A-E grade from vs-default-ETA alone (F15)."),
    "l_trips": ("Routes & Lanes", "Lane Performance — Trips", "Table", "Trips per destination (lane).", LNG + "; Lanes.tsx:19-27", "OK (reconciles to total)", "The page hides lanes with < 3 trips when there are >= 20 lanes."),
    "l_otd": ("Routes & Lanes", "Lane Performance — OTD %", "Table", "On-time rate per lane.", LNG + " (:416)", "Denominator OK; single-outcome lanes show 100% (F5).", "Share of known deliveries on time."),
    "l_actual": ("Routes & Lanes", "Lane Performance — Actual (h)", "Table", "Average actual transit per lane.", LNG + " (:419)", "OK", "Hours from departure to arrival."),
    "l_planned": ("Routes & Lanes", "Lane Performance — Planned (h)", "Table", "Average planned window (ETA - departure).", LNG + " (:421)", "OK; mostly the 24 h default ETA (F12).", "The promised window."),
    "l_var": ("Routes & Lanes", "Lane Performance — Variance", "Table", "Mean (transit - plan) per lane.", LNG + " (:422, :441)", "OK (paired)", "Negative = faster than promised."),
    "l_km": ("Routes & Lanes", "Lane Performance — Avg km", "Table", "Average GPS distance per lane.", LNG + " (:425)", "OK", "LOCAL lanes have no distance."),
    "l_speed": ("Routes & Lanes", "Lane Performance — Speed", "Table", "Average moving speed per lane.", LNG + " (:427; derivation load_df :190-194)", "OK", "Distance / moving time, kept in (1, 110] km/h."),
    "l_det": ("Routes & Lanes", "Lane Performance — Detention (h)", "Table", "Average detention per lane.", LNG + " (:423)", "OK (same not-released-yet placeholder rule as the league table)", "Hours held on this lane."),
    "l_scatter": ("Routes & Lanes", "Distance vs Transit Time", "Scatter with fitted line", "Lanes slower than their distance justifies.", LNG + "; Lanes.tsx:38-55 (client OLS)",
                  "Fit is unweighted and 1/slope is a marginal pace, not door-to-door speed (F14).", "Lanes well above the line are slow for their distance. Empty under LOCAL scope (no distance)."),
    "l_slow": ("Routes & Lanes", "Slowest Corridors", "Horizontal bar", "10 lowest moving speeds, lanes >= 10 trips.", LNG + "; Lanes.tsx:57-60", "OK", "Stop and queue time are not in this number. Empty under LOCAL scope."),
    "l_behind": ("Routes & Lanes", "Most Behind Plan", "Horizontal bar", "Largest positive variance, lanes >= 5 trips.", LNG + "; Lanes.tsx:62-63", SMALL + " Only a handful of lanes are actually behind; the rest of the bars are negative.",
                 "Check the paired-trip count behind the top bar."),
    "l_ahead": ("Routes & Lanes", "Most Ahead of Plan", "Horizontal bar", "Most negative variance, lanes >= 5 trips.", LNG + "; Lanes.tsx:64", SMALL, "Slack in the promised window."),
    "l_treemap": ("Routes & Lanes", "Lane Volume Treemap", "Treemap", "Top 40 lanes by trips, coloured by OTD.", LNG + "; Lanes.tsx:66-68", "OK (null OTD tiles neutral)", "Big red tiles = most volume at risk."),
    "g_pct": ("Geo Map", "% of trips drawable (mapped_pct)", "Card text", "Share of trips whose destination could be geocoded.", GEO + " (:472; geocoding load_df :232-246)",
              "OK; an empty window returns 0 instead of null (F13).", "The geocoder itself is app code, so SQL proves the total and that mapped + unmapped = total."),
    "g_flow": ("Geo Map", "Outbound Flow Network (arcs + bubbles)", "Map", "Plant -> destination flows, bubble = trips.", GEO + " (:456-464); GeoFlowMap.tsx", "OK — one point per destination.", "Bigger bubble = more trips; per-destination trips equal the Lanes table."),
    "g_detail": ("Geo Map", "Destination Detail — Trips / OTD % / Transit (h) / Avg km / Total km", "Table", "Every mapped destination with volume and service metrics.", GEO + " (:458-464); GeoMap.tsx:66-82",
                 "OK", "'-' in Total km means no GPS distance (LOCAL)."),
    "g_unmapped": ("Geo Map", "Not Geolocated", "Table", "Destinations the geocoder could not place.", GEO + " (:466-471)", "OK", "Add these names to the city dictionary."),
    "h_dow": ("Heatmaps", "Departure Rhythm — Weekday x Hour", "Heatmap", "Departures by weekday and hour.", f"GET /api/v1/tta/dashboard/heatmap/dow-hour -> {TS}:480-489", "OK (wall-clock IST as stored)", "Dark cells are gate rush hours."),
    "h_tmonth": ("Heatmaps", "Top Transporters x Month (OTD % / Trips / Transit / Detention / GPS)", "Heatmap", "Per-carrier monthly value, top 12 by trips.",
                 f"GET /api/v1/tta/dashboard/heatmap/pivot?rows=transporter -> {TS}:492-517", "Numbers OK; a one-month window gives one column, so the 'read along a row' advice cannot be followed (F10).",
                 "Widen the date range to see a trend."),
    "h_dmonth": ("Heatmaps", "Top Destinations x Month (Trip Volume)", "Heatmap", "Trips per top-15 destination per month.", f"GET /api/v1/tta/dashboard/heatmap/pivot?rows=destination&metric=trips -> {TS}:492-517",
                 "OK; one column in a one-month window (F10).", "Shifting dark cells = demand moving."),
    "h_corr": ("Heatmaps", "Correlation Matrix", "Heatmap (diverging)", "Pearson r between numeric trip metrics.", f"GET /api/v1/tta/dashboard/correlation -> {TS}:520-537",
               "OK — no-telemetry trips are excluded from speed_violations (earlier F2 fix is live).", "Stop time barely relates to delay, contrary to the card text example. Under LOCAL scope only transit~plan exists."),
    "f_trips": ("Fleet & Vehicles", "Own / Market fleet card — Trips", "Card", "Trips per fleet class.", FLT + "; Fleet.tsx:56-60; drill analytics.trips",
                "Numbers OK, but the cards cover ZONAL trips only and do not say so (F8).", "LOCAL trips have no own/market class; under trip_scope=LOCAL the cards disappear."),
    "f_otd": ("Fleet & Vehicles", "Own / Market fleet card — OTD", "Card", "On-time rate by fleet class.", FLT + "; drill analytics.otd_pct", "OK", "Own is on a much smaller sample."),
    "f_transit": ("Fleet & Vehicles", "Own / Market fleet card — Transit", "Card", "Average transit by class.", FLT + "; drill analytics.avg_transit_hours", "OK", "Own runs longer hauls, so not like-for-like."),
    "f_veh": ("Fleet & Vehicles", "Own / Market fleet card — Vehicles", "Card", "Distinct vehicles by class.", FLT + "; drill analytics.vehicles", "OK", "Number of different trucks per class."),
    "f_bars": ("Fleet & Vehicles", "Own vs Market (grouped bars)", "Bar (grouped)", "Own vs Market on OTD, transit, detention, alerts/trip, GPS.", FLT + "; Fleet.tsx:26-39",
               "Numbers OK; mixed units on one axis (F11).", "OTD and transit bars are the card values proven above."),
    "f_vcat": ("Fleet & Vehicles", "Trips by Vehicle Category", "Donut", "Fleet mix by derived vehicle category.", FLT + " (:618; _vehicle_category :111-122)", "OK (reconciles to total)", "Keyword classification of the asset type."),
    "f_tag": ("Fleet & Vehicles", "GPS Device / Tag Type", "Horizontal bar", "Trips by device tag, coloured by uptime.", FLT + " (:620)", "OK; one tag value exists (F8).", "LOCAL trips carry no tag; empty under LOCAL scope."),
    "f_make": ("Fleet & Vehicles", "Asset Make Performance", "Horizontal bar", "Trips by make, coloured by OTD.", FLT + " (:621)", "OK; under 1% of trips carry a make.", "Indicative only, as the card says."),
    "f_viol": ("Fleet & Vehicles", "Top Speed-violating Vehicles", "Table", "15 vehicles with most speed alerts.", FLT + " (:625-634)", "OK",
               "Trips, Alerts, GPS % and Total km checked per row. Under LOCAL scope every vehicle has 0 alerts, so the 15 rows are an arbitrary pick of zero-alert vehicles."),
    "f_lowgps": ("Fleet & Vehicles", "Low GPS-uptime Vehicles", "Table", "Vehicles < 80% uptime over >= 2 readings.", FLT + " (:636-639)", "OK (floor counts readings)", "Tracking blind spots."),
    "f_hist": ("Fleet & Vehicles", "GPS Uptime Distribution", "Histogram", "Spread of per-trip GPS uptime.", f"GET /api/v1/tta/dashboard/distribution?metric=gps_uptime -> {TS}:540-563",
               "OK (bins sum to n)", "Most trips fully tracked. Empty under LOCAL scope (no uptime)."),
}

FINDINGS = [
    {"id": "F5", "kpi": "Best OTD %, Worst OTD %, Risk Map, Most Behind Plan, Most Ahead of Plan, Lane OTD %",
     "evidence": "Floors count trips, not trips with an outcome / paired variance. W2 (ZONAL): 4 of 25 qualifying carriers have < 20 outcomes — KUNKAL 100.0% on 12 outcomes of 31 trips, KABRA TRANSPORT PVT. LTD. 100.0% on 7 of 23, M.D. MOVERS 9 of 20, NITIN 64.3% on 14 of 26. W1: 1 of 34 (Green Planet 19 of 24). Most Behind Plan W2 #1 SINGUR +95.4 h rests on 1 trip with both transit and plan out of 9.",
     "root_cause": "frontend/src/pages/analytics/Transporters.tsx:38-41 and Lanes.tsx:62-64 filter on r.trips",
     "fix": "/group already returns otd_known_trips (tta_dashboard.py:418); filter Best/Worst/Risk on otd_known_trips >= minTrips. Add sched_var_trips = count of sched_var_hours to /group and filter Most Behind/Ahead on it.",
     "needs": "code"},
    {"id": "F6", "kpi": "Composite score / grade / rank",
     "evidence": "OTD is 40% of the score yet ranked on tiny samples (Sep: 16+ qualified carriers have < 5 outcomes); qualification is trips >= 3; ranks use 1-dp display values, which flips a grade in each window (script prints which).",
     "root_cause": "backend/app/services/transporter_insights.py:73 (qual on trips) and :155-158 (rounding before composite_score at :160)",
     "fix": "Score before rounding; require >= N outcomes per axis or shrink OTD toward the fleet rate.", "needs": "decision"},
    {"id": "F7", "kpi": "League Table, Best/Worst OTD, heatmap rows, scorecard",
     "evidence": "Punctuation variants still split: 'Kabra Transport Pvt Ltd' vs 'KABRA TRANSPORT PVT. LTD.', 'M/s Manorath Services Private Ltd.' vs 'MANORATH SERVICES', SAIZAR, WESTERN CARRIERS, K RAJ AGENCIES.",
     "root_cause": "backend/app/services/tta_dashboard.py:180-188 folds only case/space",
     "fix": "Business-owned transporter alias table applied in load_df.", "needs": "decision"},
    {"id": "F8", "kpi": "Own/Market cards and bars, Device tag",
     "evidence": "Since 2026-10-13 the Fleet tab shows one feed at a time. Under trip_scope=LOCAL (W2) the Own/Market cards, the Own vs Market bars, the device-tag bars and the asset-make bars are all empty, and the page does not say why.",
     "root_cause": "data: tta_trip_metrics.s_service_provider / s_tag are NULL on LOCAL rows; label at frontend/src/pages/analytics/Fleet.tsx:83-84",
     "fix": "When the LOCAL feed is selected, show 'Local trips carry no own/market class, device tag or make' instead of empty cards.", "needs": "code"},
    {"id": "F15", "kpi": "Composite score / grade / rank (/transporters)",
     "evidence": "With trip_scope=LOCAL (W2) OTD, detention, alerts and GPS are all null, yet 26 of the 28 qualified carriers get scores and grades from the vs-plan axis alone: KABRA TRANSPORT PVT. LTD. 84.6 A, SIDHU TRAILOR SERVICE 69.2 B, M/s Manorath Services Private Ltd. 23.1 E. vs plan is mostly the 24 h default ETA (F12), so these grades say little about carrier quality.",
     "root_cause": "backend/app/services/transporter_insights.py:80-91 (composite_score scores any carrier with at least one measured axis; den is the weight of the axes that exist fleet-wide, not of the carrier's own axes)",
     "fix": "Leave a carrier unscored unless its measured axes cover at least half the weight (or OTD is measured on >= N outcomes); show 'not enough data' instead of a grade.",
     "needs": "decision"},
    {"id": "F9", "kpi": "Head-to-head Radar",
     "evidence": "A carrier with no value on an axis is drawn at 50 (Sep default top-3 includes LOCAL-only carriers with no OTD/detention/alerts/GPS); outliers squash Violations/Transit to 98-100 for most carriers.",
     "root_cause": "frontend/src/pages/analytics/Transporters.tsx:66-67 (v == null -> 50), min-max :63-70",
     "fix": "Leave the point out when there is no data; rank-based scaling.", "needs": "decision"},
    {"id": "F10", "kpi": "Top Transporters x Month, Top Destinations x Month",
     "evidence": "A one-month window returns one column, so trends cannot be read.",
     "root_cause": "frontend/src/pages/analytics/Heatmaps.tsx:31-33 always cols=dept_month",
     "fix": "Use dept_week when the window is <= 62 days.", "needs": "code"},
    {"id": "F11", "kpi": "Own vs Market grouped bars", "evidence": "Alerts/trip (100s) share an axis with detention h and %s.",
     "root_cause": "frontend/src/pages/analytics/Fleet.tsx:26-39, 85-91", "fix": "One small chart per KPI.", "needs": "code"},
    {"id": "F12", "kpi": "Vs plan, Planned (h), Variance, Most Behind / Ahead",
     "evidence": "Most planned windows are exactly 24 h — the feed stamps ETA = start + 24 h.",
     "root_cause": "data (provider feed)", "fix": "Label as 'vs default ETA' until real plans arrive.", "needs": "decision"},
    {"id": "F13", "kpi": "% of trips drawable", "evidence": "Empty window returns mapped_pct 0 ('0% drawable') instead of null.",
     "root_cause": "backend/app/services/tta_dashboard.py:454 and :472", "fix": "Return null and let GeoMap.tsx hide the sentence.", "needs": "code"},
    {"id": "F14", "kpi": "Distance vs Transit Time",
     "evidence": "'Fleet pace ≈ N km/h door-to-door' is 1/slope of an unweighted OLS over lane means — a marginal pace with a large intercept, not a door-to-door speed.",
     "root_cause": "frontend/src/pages/analytics/Lanes.tsx:46-55, 70-72", "fix": "Call it 'marginal pace' or weight by trips.", "needs": "code"},
]


if __name__ == "__main__":
    for win, scope, w, sc in RUNS:
        run(win, scope, w, sc)
    kpis = []
    for key, (tab, kpi, chart, obj, src, stats, note) in META.items():
        pr = PROOFS.get(key, [])
        ex = EXTRA.get(key, {})
        kpis.append({"menu": "TTA Analytics", "tab": tab, "kpi": kpi, "chart": chart, "objective": obj,
                     "formula": ex.get("formula") or "", "source": src, "upstream": ex.get("upstream") or [],
                     "proofs": pr, "stats": stats,
                     "verdict": "PROVEN" if pr and all(p["status"] == "MATCH" for p in pr) else
                                ("MISMATCH" if pr else "NOT VERIFIABLE"),
                     "note": note})
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    with open(OUT, "w", encoding="utf-8") as fh:
        json.dump({"area": "TTA Analytics — Transporters, Routes & Lanes, Geo Map, Heatmaps, Fleet & Vehicles",
                   "kpis": kpis, "findings": FINDINGS}, fh, ensure_ascii=False, indent=1)
    verdicts = defaultdict(int)
    for k in kpis:
        verdicts[k["verdict"]] += 1
    print(f"\nJSON -> {OUT}: {len(kpis)} KPIs {dict(verdicts)}")
    done()
