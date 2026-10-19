"""KPI proof — area 04: Trips (Trip List, Trip Detail, Trip Analysis, no-GPS trip).

API values come from the live backend; every per-trip GPS figure is recomputed
here from raw tta_trip_gps rows with this file's own code (haversine, gap
attribution, run-length stops, ...), never by importing the analysis service.

Trip List: since 2026-10-04 /tta/trips takes date_from/date_to (on dt_trip_start,
end day inclusive) and trip_scope (ZONAL default | LOCAL; one feed only since 2026-10-13, ALL is a 400).
Proved for all-time, W1 = Aug 2026, W2 = Sep 2026 at the default (ZONAL), plus
W2 LOCAL and all-time LOCAL. Drills must count the same trips as their card.

GET /tta/trips/{no}/plant-delay and /weather are NOT called: both write a cache
row on a miss (plant-delay also calls the LLM), and this audit is read-only.
Plant delay is recomputed from the pings + stored fence visits and also checked
against the service called in-process (read-only path, no cache).

    python scripts/kpi_checks/check_04_trips.py
    KPI04_PROOFS=out.json python scripts/kpi_checks/check_04_trips.py   # also dump every proof
"""
import json
import os
import sys
import urllib.parse
from decimal import Decimal, ROUND_HALF_UP
from math import asin, cos, radians, sin, sqrt

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _common import api, sql, one, check, done  # noqa: E402

TRIPS = {  # key: (trip_no, window it belongs to)
    "X": (30009783, "W2"),   # ZONAL JAMSHEDPUR -> JAIPUR, Sep
    "A": (29581892, "W1"),   # ZONAL JAMSHEDPUR -> Jajpur Road, Aug, no ATA-out, KOHIMA teleport
    "N": (28844567, "all-time"),  # ZONAL Jul, pings purged (no GPS)
    "L": (778954, "W2"),     # LOCAL Sep (ORDER BY RAND(20261001))
    "Z": (29170599, "W1"),   # ZONAL Aug (ORDER BY RAND(20261001))
    "L2": (786876, "W2"),    # LOCAL Sep (ORDER BY RAND(20261005)), 158 pings, ATA, no km
    "Z2": (29563727, "W1"),  # ZONAL Aug (ORDER BY RAND(20261005)), JAMSHEDPUR -> Jajpur Road
    "HZ": (30054641, "W2"),  # handbook sample Trip Z: ZONAL JAMSHEDPUR -> KANPUR, departed 2026-09-25
    "HL": (776712, "W2"),    # handbook sample Trip L: LOCAL JAMSHEDPUR -> CRM BARA, departed 2026-09-10
}
WINDOWS = {"all-time": ("", ""), "W1": ("2026-08-01", "2026-08-31"), "W2": ("2026-09-01", "2026-09-30")}
GAP_CAP = 15.0
MAX_HOP_KPH = 150.0
PROOFS, UP = [], {}


def one_line(s):
    return " ".join(str(s).split()).replace("%%", "%")  # as sent: pymysql turns %% into %


def call(path, **params):
    """api() plus the exact relative URL, for the proof record."""
    q = urllib.parse.urlencode({k: v for k, v in params.items() if v not in (None, "")})
    for attempt in range(3):  # the shared backend sometimes drops a connection under load
        try:
            return api(path, **{k: v for k, v in params.items() if v not in (None, "")}), path + (f"?{q}" if q else "")
        except ConnectionError:
            if attempt == 2:
                raise


def _same(a, b, tol):
    """Element-wise compare (lists), numbers within tol, Decimal == float."""
    if isinstance(a, (list, tuple)) and isinstance(b, (list, tuple)):
        return len(a) == len(b) and all(_same(x, y, tol) for x, y in zip(a, b))
    num = lambda v: float(v) if isinstance(v, (int, float, Decimal)) and not isinstance(v, bool) else v  # noqa: E731
    a, b = num(a), num(b)
    if isinstance(a, float) and isinstance(b, float):
        return abs(a - b) <= tol + 1e-9
    return a == b


def proof(kpi, window, scope, api_call, api_value, sql_text, sql_value, tol=0.0, label=""):
    name = f"{kpi} [{window}/{scope}]{' ' + label if label else ''}"
    if isinstance(api_value, (list, tuple)):
        ok = _same(api_value, sql_value, tol)
        check(name + f" | API={api_value} | SQL={sql_value}", ok, True)
    else:
        ok = check(name, api_value, sql_value, tol)
    PROOFS.append(dict(kpi=kpi, window=window, scope=scope, label=label, api_call=api_call,
                       api_value=api_value, sql=one_line(sql_text), sql_value=sql_value,
                       status="MATCH" if ok else "MISMATCH"))
    return ok


def hav(lat1, lng1, lat2, lng2):
    lat1, lng1, lat2, lng2 = map(radians, (lat1, lng1, lat2, lng2))
    a = sin((lat2 - lat1) / 2) ** 2 + cos(lat1) * cos(lat2) * sin((lng2 - lng1) / 2) ** 2
    return 2 * 6371.0088 * asin(sqrt(a))


def mins(a, b):
    return (b - a).total_seconds() / 60.0


GPS_SQL = ("SELECT dt_message, d_lat, d_long, i_speed, i_status_speed_kmph, is_moving, s_wpnt1, "
           "s_wpnt1_st_abbr, i_cdist FROM tta_trip_gps WHERE i_trip_no = {no} ORDER BY dt_message")


def load(trip_no):
    rows = sql(GPS_SQL.format(no=int(trip_no)))
    out, prev = [], None
    for r in rows:
        spd = r["i_status_speed_kmph"] if r["i_status_speed_kmph"] is not None else (r["i_speed"] or 0)
        out.append(dict(ts=r["dt_message"], lat=float(r["d_lat"]), lng=float(r["d_long"]),
                        spd=int(spd), mv=bool(r["is_moving"]), w=r["s_wpnt1"], st=r["s_wpnt1_st_abbr"],
                        cd=int(r["i_cdist"] or 0),
                        gap=min(mins(prev, r["dt_message"]), GAP_CAP) if prev else 0.0))
        prev = r["dt_message"]
    return out


def gps_core(p):
    if not p:
        return None
    mv = sum(x["gap"] for x in p if x["mv"])
    st = sum(x["gap"] for x in p if not x["mv"])
    spds = [x["spd"] for x in p if x["mv"] and x["spd"] > 0]
    return dict(pings=len(p), cdist_km=(max(x["cd"] for x in p) - min(x["cd"] for x in p)) / 1000,
                moving=mv, stopped=st, util=100 * mv / (mv + st) if mv + st else 0.0,
                avg=sum(spds) / len(spds) if spds else 0.0, maxspd=max(x["spd"] for x in p))


def haversine_km(p, drop_teleports):
    tot, last, dropped = 0.0, None, 0
    for x in p:
        if last is not None:
            d = hav(last["lat"], last["lng"], x["lat"], x["lng"])
            h = max(mins(last["ts"], x["ts"]) / 60, 1 / 3600)
            if drop_teleports and d / h > MAX_HOP_KPH:
                dropped += 1
                continue
            tot += d
        last = x
    return tot, dropped


def stops(p):
    blocks, cur = [], []
    for x in p:
        if not x["mv"]:
            cur.append(x)
        else:
            if cur:
                blocks.append(cur)
            cur = []
    if cur:
        blocks.append(cur)
    ev = []
    for b in blocks:
        m = mins(b[0]["ts"], b[-1]["ts"])
        if m >= 5:
            names = [x["w"] for x in b if x["w"]]
            top = max(names.count(n) for n in names) if names else 0
            ev.append(dict(start=b[0]["ts"], minutes=round(m), candidates={n for n in names if names.count(n) == top}))
    return ev


def driving(p):
    acc = brk = 0
    for a, b in zip(p, p[1:]):
        if mins(a["ts"], b["ts"]) > 5:
            continue
        d = b["spd"] - a["spd"]
        acc += d > 25
        brk += d < -25
    mvp = [x for x in p if x["mv"]]
    night = sum(1 for x in mvp if x["ts"].hour >= 22 or x["ts"].hour <= 4)
    night_pct = round(100 * night / max(len(mvp), 1), 1)
    over_pct = round(100 * sum(x["spd"] > 60 for x in p) / len(p), 1)
    h100 = round(100 * (acc + brk) / len(p), 1)
    score = round(max(0.0, min(100.0, 100 - over_pct * 1.5 - h100 * 4 - night_pct * 0.2)))
    best, start, last = 0.0, None, None
    for x in mvp:
        if start is None or mins(last, x["ts"]) > 5:
            start = x["ts"]
        last = x["ts"]
        best = max(best, mins(start, last))
    hours = {}
    for x in p:
        h = hours.setdefault(x["ts"].hour, [0, 0])
        h[0] += 1
        h[1] += x["mv"]
    pct = {h: round(100 * v[1] / v[0]) for h, v in hours.items()}
    peak = min(h for h in range(24) if pct.get(h, 0) == max([0] + list(pct.values())))
    return dict(acc=acc, brk=brk, h100=h100, night=night_pct, over=over_pct, score=score,
                longest=round(best), peak=f"{peak:02d}")


def waypoints(p, drop_teleports=False):
    seq = p
    if drop_teleports:
        seq, last = [], None
        for x in p:
            if last is not None:
                h = max(mins(last["ts"], x["ts"]) / 60, 1 / 3600)
                if hav(last["lat"], last["lng"], x["lat"], x["lng"]) / h > MAX_HOP_KPH:
                    continue
            seq.append(x)
            last = x
    visits, prev = 0, object()
    for x in seq:
        w = x["w"] or "—"
        if w != prev:
            visits += 1
            prev = w
    states, cross, ps = [], 0, None
    for x in seq:
        if x["st"]:
            if ps and x["st"] != ps:
                cross += 1
            ps = x["st"]
            if x["st"] not in states:
                states.append(x["st"])
    return dict(touched=len({x["w"] for x in seq if x["w"]}), visits=visits, states=states, cross=cross)


def window(p, a, b):
    return [x for x in p if a <= x["ts"] < b] if a is not None and b is not None else []


# =====================================================================
# 1. Trip List — KPI strip, per window and scope
# =====================================================================
def where_sql(win, trip_scope):
    a, b = WINDOWS[win]
    w = []
    if a:
        w.append(f"t.dt_trip_start >= '{a}' AND t.dt_trip_start < DATE_ADD('{b}', INTERVAL 1 DAY)")
    w.append(f"t.s_trip_scope = '{trip_scope or 'ZONAL'}'")  # one feed, ZONAL default
    return ("WHERE " + " AND ".join(w)) if w else ""


LIST_SQL = """SELECT COUNT(*) total,
       SUM(t.c_trip_status = 'Close') closed,
       SUM(t.c_trip_status IS NULL OR t.c_trip_status NOT LIKE '%%close%%') active,
       SUM(m.i_delivery_delta_min <= 0) ot, SUM(m.i_delivery_delta_min IS NOT NULL) otd,
       SUM(t.dt_trip_ata <= t.dt_trip_eta) ot_stamp, SUM(t.dt_trip_ata IS NOT NULL AND t.dt_trip_eta IS NOT NULL) otd_stamp,
       SUM(m.i_transit_time_min) tr_sum, SUM(m.i_transit_time_min IS NOT NULL) tr_n,
       SUM(t.dt_trip_ata IS NULL AND m.i_transit_time_min = 0) tr_sentinel,
       SUM(m.i_detention_min) de_sum, SUM(m.i_detention_min IS NOT NULL) de_n,
       SUM(m.dt_ata_out IS NULL AND m.i_detention_min = 0) de_sentinel,
       SUM(m.d_distance_travelled_km) dist, SUM(m.d_distance_travelled_km IS NOT NULL) dist_n,
       SUM(t.i_gps_ping_count > 0) gps_ever,
       SUM(EXISTS(SELECT 1 FROM tta_trip_gps g WHERE g.i_trip_no = t.i_trip_no)) gps_now
FROM tta_trips t LEFT JOIN tta_trip_metrics m ON m.i_trip_no = t.i_trip_no {where}"""

print("== Trip List: KPI strip")
LIST_RAW = {}
variants = [("all-time", "default"), ("W1", "default"), ("W2", "default"), ("W2", "LOCAL"), ("all-time", "LOCAL")]
for win, sc in variants:
    ts = "" if sc == "default" else sc
    a, b = WINDOWS[win]
    q = LIST_SQL.format(where=where_sql(win, ts))
    raw = sql(q)[0]
    LIST_RAW[(win, sc)] = raw
    r, url = call("/tta/trips", page_size=1, date_from=a, date_to=b, trip_scope=ts)
    k = r["kpis"]
    f = lambda v: float(v) if v is not None else None  # noqa: E731
    tr_n = int((raw["tr_n"] or 0) - (raw["tr_sentinel"] or 0))
    de_n = int((raw["de_n"] or 0) - (raw["de_sentinel"] or 0))
    exp = {
        "Total Trips": raw["total"],
        "Closed": raw["closed"],
        "Active": raw["active"],
        "On-Time %": round(100 * f(raw["ot"]) / f(raw["otd"]), 1) if raw["otd"] else None,
        "Avg Transit": round(f(raw["tr_sum"]) / tr_n) if tr_n else None,
        "Avg Detention": round(f(raw["de_sum"]) / de_n) if de_n else None,
        "Total Distance": float(Decimal(raw["dist"]).quantize(Decimal("0.1"), ROUND_HALF_UP)) if raw["dist"] is not None else None,
        "GPS Tracked (ever)": round(100 * f(raw["gps_ever"]) / raw["total"]) if raw["total"] else None,
    }
    keys = {"Total Trips": "total_trips", "Closed": "closed_trips", "Active": "active_trips",
            "On-Time %": "ontime_pct", "Avg Transit": "avg_transit_min", "Avg Detention": "avg_detention_min",
            "Total Distance": "total_distance_km", "GPS Tracked (ever)": "gps_coverage_pct"}
    tols = {"On-Time %": 0.05, "Avg Transit": 0.5, "Avg Detention": 0.5, "Total Distance": 0.05,
            "GPS Tracked (ever)": 0.5}
    for name, key in keys.items():
        proof(f"Trip List|{name}", win, sc, url, k[key], q, exp[name], tols.get(name, 0.0))
    proof("Trip List|Total Trips", win, sc, url, r["total"], q, raw["total"], label="'All Trips (N)' header")
    UP[(win, sc)] = dict(raw, tr_kept=tr_n, de_kept=de_n)
    print(f"INFO  {win}/{sc}: total={raw['total']} delta-rows={raw['otd']} ETA+ATA stamped={raw['otd_stamp']} "
          f"on-time by stamps={raw['ot_stamp']} transit kept={tr_n} (sentinel {raw['tr_sentinel']}) "
          f"detention kept={de_n} (sentinel {raw['de_sentinel']}) km rows={raw['dist_n']} "
          f"tracked ever={raw['gps_ever']} holding pings now={raw['gps_now']}")

# status values: every row is exactly 'Close'
q = "SELECT HEX(c_trip_status) h, COUNT(*) n FROM tta_trips GROUP BY 1"
proof("Trip List|Closed", "all-time", "default", "(byte check, no API)", ["436C6F7365"], q,
      [r["h"] for r in sql(q)], label="distinct status byte values")
r, url = call("/tta/trips", page_size=1, status="Close", date_from="2026-09-01", date_to="2026-09-30")
proof("Trip List|Closed", "W2", "default", url, r["total"], LIST_SQL.format(where=where_sql("W2", "")),
      LIST_RAW[("W2", "default")]["total"], label="status=Close filter total")

# Trips table: GPS Pings column = live count, order = dt_trip_start desc, under each window
print("== Trip List: table")
for win, sc in (("W1", "default"), ("W2", "default"), ("W2", "LOCAL")):
    a, b = WINDOWS[win]
    ts = "" if sc == "default" else sc
    page1, url = call("/tta/trips", page_size=25, date_from=a, date_to=b, trip_scope=ts)
    ids = ",".join(str(i["i_trip_no"]) for i in page1["items"])
    q = f"SELECT i_trip_no, COUNT(*) n FROM tta_trip_gps WHERE i_trip_no IN ({ids}) GROUP BY 1"
    live = {x["i_trip_no"]: x["n"] for x in sql(q)}
    proof("Trip List|Trips table", win, sc, url,
          [i["gps_points"] for i in page1["items"]], q, [live.get(i["i_trip_no"], 0) for i in page1["items"]],
          label="GPS Pings column, 25 rows")
    q = f"SELECT t.i_trip_no FROM tta_trips t {where_sql(win, ts)} ORDER BY t.dt_trip_start DESC LIMIT 5"
    proof("Trip List|Trips table", win, sc, url, [i["i_trip_no"] for i in page1["items"]][:5], q,
          [x["i_trip_no"] for x in sql(q)], label="row order (first 5)")
    q = (f"SELECT t.i_trip_no, m.i_transit_time_min, m.d_distance_travelled_km FROM tta_trips t LEFT JOIN "
         f"tta_trip_metrics m ON m.i_trip_no=t.i_trip_no WHERE t.i_trip_no IN ({ids})")
    rows = {x["i_trip_no"]: x for x in sql(q)}
    proof("Trip List|Trips table", win, sc, url,
          [[i["i_transit_time_min"], i["d_distance_travelled_km"]] for i in page1["items"]], q,
          [[rows[i["i_trip_no"]]["i_transit_time_min"], rows[i["i_trip_no"]]["d_distance_travelled_km"]]
           for i in page1["items"]], label="Transit and Distance columns, 25 rows")
for key in ("A", "N", "L", "L2", "Z2", "HZ", "HL"):
    no, win = TRIPS[key]
    r, url = call("/tta/trips", page_size=5, search=str(no),
                  trip_scope=one(f"SELECT s_trip_scope FROM tta_trips WHERE i_trip_no={no}"))
    row = next(i for i in r["items"] if i["i_trip_no"] == no)
    q = f"SELECT COUNT(*) FROM tta_trip_gps WHERE i_trip_no={no}"
    proof("Trip List|Trips table", win, "default", url, row["gps_points"], q, one(q),
          label=f"GPS Pings searched trip {key}={no}")

# one feed at a time: trip_scope=ALL is refused
import urllib.error  # noqa: E402
for bad in ("ALL",):
    try:
        call("/tta/trips", page_size=1, trip_scope=bad)
        code = 200
    except urllib.error.HTTPError as e:
        code = e.code
    proof("Trip List|Total Trips", "all-time", bad, f"/tta/trips?page_size=1&trip_scope={bad}", code,
          "(no SQL: request must be rejected)", 400, label="trip_scope=ALL is a 400")

# Storage Status tiles (unfiltered by design: globalFilter.ts UNFILTERED)
s, url = call("/tta/status")
for t in ("tta_trips", "tta_trip_metrics", "tta_trip_gps"):
    q = f"SELECT COUNT(*) FROM {t}"
    proof("Trip List|Storage Status", "all-time", "default", url, s[t], q, one(q), label=t)

# Drill-downs behind the strip: the page sends the same date/scope params to the drawer
print("== Trip List: drill-downs (drawer total must equal the card's own denominator)")
drill_den = {
    "trips.total_trips": lambda r: r["total"],
    "trips.ontime_pct": lambda r: r["otd"],
    "trips.avg_transit_min": lambda r: r["tr_n"] - r["tr_sentinel"],
    "trips.avg_detention_min": lambda r: (r["de_n"] or 0) - (r["de_sentinel"] or 0),
    "trips.total_distance_km": lambda r: r["dist_n"],
    "trips.gps_coverage_pct": lambda r: r["total"],
}
for win, sc in (("all-time", "default"), ("W1", "default"), ("W2", "default"), ("W2", "LOCAL")):
    a, b = WINDOWS[win]
    ts = "" if sc == "default" else sc
    raw = LIST_RAW[(win, sc)]
    for key, den in drill_den.items():
        d, url = call(f"/drilldown/{key}", limit=1, mode="all", date_from=a, date_to=b, trip_scope=ts)
        proof("Trip List|KPI drill-down drawers", win, sc, url, d["total"],
              LIST_SQL.format(where=where_sql(win, ts)), den(raw), label=key)

# =====================================================================
# 2. Per-trip: Detail KPI row, Trip Info, GPS Track; Analysis sections
#    (per-trip endpoints take no date/scope: the global filter params the
#    page attaches are ignored, so each trip is proved in the window it starts in)
# =====================================================================
for key, (no, win) in TRIPS.items():
    print(f"== Trip {key} = {no} ({win})")
    det, u_det = call(f"/tta/trips/{no}")
    an, u_an = call(f"/tta/trips/{no}/analysis")
    q_t = f"SELECT * FROM tta_trips WHERE i_trip_no={no}"
    q_m = f"SELECT * FROM tta_trip_metrics WHERE i_trip_no={no}"
    t, m = sql(q_t)[0], sql(q_m)[0]
    p = load(no)
    dm, k, gs = det["metrics"], an["overview"]["kpis"], det["gps_summary"]
    q_tm = q_t + "; " + q_m
    q_g = GPS_SQL.format(no=no)

    def pt(kpi, api_value, sql_value, tol=0.0, label="", url=None, q=None, how=""):
        proof(kpi, win, "default", url or u_an, api_value,
              (q or q_g) + (f" -- then Python: {how}" if how else ""), sql_value, tol, label=f"{key}={no}" + (f" {label}" if label else ""))

    # --- Detail KPI row
    pt("Trip Detail|Distance", dm["d_distance_travelled_km"], m["d_distance_travelled_km"], url=u_det, q=q_m)
    tr_raw = mins(t["dt_trip_start"], t["dt_trip_ata"]) if t["dt_trip_ata"] else None
    pt("Trip Detail|Transit Time", dm["i_transit_time_min"],
       round(tr_raw) if tr_raw is not None else m["i_transit_time_min"], 1, url=u_det, q=q_tm,
       how="ATA - trip start in minutes" if tr_raw is not None else "no ATA: provider string")
    pt("Trip Detail|Moving Time", dm["i_moving_time_min"], m["i_moving_time_min"], url=u_det, q=q_m)
    pt("Trip Detail|Stoppage", dm["i_stoppage_time_min"], m["i_stoppage_time_min"], url=u_det, q=q_m)
    pt("Trip Detail|Speed Violations", dm["i_speed_violation"], m["i_speed_violation"], url=u_det, q=q_m)
    pt("Trip Detail|GPS Pings", gs["total_pings"], len(p), url=u_det, how="len(rows)")
    if p and m["i_speed_violation"] is not None:
        print(f"INFO  {key} pings >50 km/h={sum(x['spd'] > 50 for x in p)} >60={sum(x['spd'] > 60 for x in p)} "
              f"provider violations={m['i_speed_violation']}")

    # --- Trip Info
    if t["dt_trip_ata"] and t["dt_trip_eta"] and m["i_delivery_delta_min"] is not None:
        pt("Trip Detail|Delivery (ETA vs ATA)", m["i_delivery_delta_min"],
           round(mins(t["dt_trip_eta"], t["dt_trip_ata"])), 1, url=u_det, q=q_tm, how="ATA - ETA minutes")
    elif t["dt_trip_ata"] and t["dt_trip_eta"]:
        print(f"INFO  {key} has ETA+ATA (ATA-ETA={mins(t['dt_trip_eta'], t['dt_trip_ata']):.0f} min) "
              f"but no provider delivery delta ({m['s_delivery_dur']!r})")
    if m["dt_ata_out"] and t["dt_trip_ata"]:
        pt("Trip Detail|Detention", dm["i_detention_min"], round(mins(t["dt_trip_ata"], m["dt_ata_out"])), 1,
           url=u_det, q=q_tm, how="ATA-out - ATA minutes")
    if m["i_plant_vivo_min"] is not None and t["dt_booking"] and t["dt_trip_start"]:
        pt("Trip Detail|Plant Vivo", m["i_plant_vivo_min"], round(mins(t["dt_booking"], t["dt_trip_start"])), 1,
           url=u_det, q=q_tm, how="trip start - booking minutes")
    pt("Trip Detail|Device Uptime", dm["d_uptime_pct"], m["d_uptime_pct"], url=u_det, q=q_m,
       label="pass-through only")

    # --- GPS Track summary
    if p:
        pt("Trip Detail|First / Last Ping", [gs["first_ping"], gs["last_ping"]],
           [p[0]["ts"].isoformat(), p[-1]["ts"].isoformat()], url=u_det, how="first/last row dt_message")
        pt("Trip Detail|Moving Pings", gs["moving_pings"], sum(x["mv"] for x in p), url=u_det, how="sum(is_moving)")
        pt("Trip Detail|GPS Distance", float(gs["max_cdist_m"]) / 1000, max(x["cd"] for x in p) / 1000, 0.01,
           url=u_det, how="max(i_cdist)/1000")
        pt("Trip Detail|Max Speed", gs["max_speed_kmph"], max(x["spd"] for x in p), url=u_det,
           how="max(coalesce(status speed, i_speed))")
        mvs = [x["spd"] for x in p if x["mv"]]
        pt("Trip Detail|Avg Moving Speed", float(gs["avg_moving_speed_kmph"]), sum(mvs) / len(mvs), 0.05,
           url=u_det, how="mean speed of moving pings incl 0")
        g, u_g = call(f"/tta/trips/{no}/gps", max_points=1500)
        step = max(len(p) // 1500, 1)
        pt("Trip Detail|GPS track map", g["returned"],
           sum(1 for i in range(len(p)) if i % step == 0 or i == len(p) - 1), url=u_g,
           how="keep i where i % (n//1500) == 0 or last")
        hv_raw, _ = haversine_km(p, False)
        hv, dropped = haversine_km(p, True)
        print(f"INFO  {key} whole-trail km: cdist={max(x['cd'] for x in p) / 1000:.2f} "
              f"haversine raw={hv_raw:.2f} w/o >{MAX_HOP_KPH:g} km/h hops={hv:.2f} (dropped {dropped})")
    else:
        pt("Trip Detail|First / Last Ping", [gs["first_ping"], gs["last_ping"]], [None, None], url=u_det)

    # --- Analysis hero
    c = gps_core(p)
    pt("Trip Analysis|No-GPS behaviour", k["has_gps"], bool(p), label="has_gps")
    if not p:
        pt("Trip Analysis|No-GPS behaviour", k["gps_vs_declared_km"], None, label="delta null")
        pt("Trip Analysis|No-GPS behaviour", an["driving"], {}, label="driving empty")
        src = open(os.path.join(os.path.dirname(__file__), "..", "..", "frontend", "src", "pages",
                                "TTATripAnalysis.tsx"), encoding="utf-8").read()
        pt("Trip Analysis|No-GPS behaviour", "if (!k.has_gps) return" in src, True,
           label="frontend guard present", url="(source TTATripAnalysis.tsx)", q="(no SQL)")
        continue
    pt("Trip Analysis|Distance", k["distance_km"], round(c["cdist_km"], 2), 0.01, how="(max-min cdist)/1000")
    pt("Trip Analysis|Utilization", k["utilization_pct"], round(c["util"], 1), 0.1,
       how="100*moving/(moving+stopped), gaps capped 15 min")
    pt("Trip Analysis|Avg Moving Speed", k["avg_moving_speed"], round(c["avg"], 1), 0.1, how="mean spd | moving & spd>0")
    pt("Trip Analysis|GPS time split donut", [k["moving_min"], k["stopped_min"]],
       [round(c["moving"], 1), round(c["stopped"], 1)], 0.1, how="sum capped gaps by moving flag")
    pt("Trip Analysis|Transit Time", k["transit_time_min"],
       None if (t["dt_trip_ata"] is None and m["i_transit_time_min"] == 0) else m["i_transit_time_min"], q=q_tm)
    pt("Trip Analysis|Detention", k["detention_min"],
       None if (m["dt_ata_out"] is None and m["i_detention_min"] == 0) else m["i_detention_min"], q=q_tm)

    bounds = {"loading": (t["dt_booking"], t["dt_trip_start"]), "transit": (t["dt_trip_start"], t["dt_trip_ata"]),
              "unloading": (t["dt_trip_ata"], m["dt_ata_out"]), "closure": (m["dt_ata_out"], t["dt_trip_end"])}
    durs = {kk: (max(0.0, mins(a, b)) if a and b else None) for kk, (a, b) in bounds.items()}
    tot = sum(v or 0 for v in durs.values())
    pa, pe_d, pe_s, pe_p, pe_k = [], [], [], [], []
    for ph in an["phases"]:
        a, b = bounds[ph["key"]]
        sub = window(p, a, b)
        sc_ = gps_core(sub)
        pa.append([ph["key"], ph["duration_min"], ph["share_pct"], ph["gps"]["pings"], ph["gps"]["distance_km"]])
        pe_d.append(None if durs[ph["key"]] is None else round(durs[ph["key"]], 1))
        pe_s.append(round(100 * (durs[ph["key"]] or 0) / tot, 1) if tot else 0.0)
        pe_p.append(len(sub))
        pe_k.append(round(sc_["cdist_km"], 2) if sc_ else 0.0)
    pt("Trip Analysis|Phase durations and share", [x[1] for x in pa], pe_d, 0.1, q=q_tm,
       label="durations loading/transit/unloading/closure", how="stamp differences, negative -> 0")
    pt("Trip Analysis|Phase durations and share", [x[2] for x in pa], pe_s, 0.1, q=q_tm, label="share %")
    pt("Trip Analysis|Phase GPS stats", [x[3] for x in pa], pe_p, label="pings per phase", how="from <= ts < to")
    pt("Trip Analysis|Phase GPS stats", [x[4] for x in pa], pe_k, 0.01, label="km per phase",
       how="max-min cdist inside [from, to)")
    trn = window(p, t["dt_trip_start"], t["dt_trip_ata"])
    if m["d_distance_travelled_km"] is not None and trn:
        tc = gps_core(trn)
        pt("Trip Analysis|GPS distance vs declared", k["gps_vs_declared_km"],
           round(tc["cdist_km"] - float(m["d_distance_travelled_km"]), 1), 0.1,
           q=q_g + "; " + q_m, how="transit-window (max-min cdist)/1000 - declared km")
    else:
        pt("Trip Analysis|GPS distance vs declared", k["gps_vs_declared_km"], None,
           q=q_g + "; " + q_m, how="null: no declared km or no transit pings")

    ev = stops(p)
    sk = an["stops"]["kpis"]
    pt("Trip Analysis|Stops", sk["total_stops"], len(ev), how="run-length non-moving blocks >= 5 min")
    places_lo = len({min(e["candidates"]) for e in ev if e["candidates"]})
    places_hi = len(set().union(*[e["candidates"] for e in ev]) if ev else set())
    pt("Trip Analysis|Stoppage Analysis",
       [sk["total_stops"], sk["total_stop_hours"], sk["longest_stop_min"],
        places_lo <= sk["distinct_places"] <= places_hi,
        round(sum(cc["total_min"] for cc in an["stops"]["categories"]))],
       [len(ev), round(sum(e["minutes"] for e in ev) / 60, 1), max((e["minutes"] for e in ev), default=0),
        True, sum(e["minutes"] for e in ev)], 0.1,
       label="stops / hours / longest / distinct places in tie range / category minutes sum")

    sp = an["speed"]["kpis"]
    spds = [x["spd"] for x in p if x["mv"] and x["spd"] > 0]
    mean = sum(spds) / len(spds) if spds else 0.0
    sd = (sum((s - mean) ** 2 for s in spds) / len(spds)) ** 0.5 if spds else 0.0
    pt("Trip Analysis|Speed cards (avg / max / sigma)", [sp["avg_moving_speed"], sp["max_speed"], sp["speed_std_dev"]],
       [round(mean, 1), max(spds, default=0), round(sd, 1)], 0.1, how="moving pings spd>0, population sigma")
    pt("Trip Analysis|Over-speed Pings", sp["overspeed_pings"], sum(x["spd"] > 60 for x in p), how="count spd>60")
    pt("Trip Analysis|Speed histogram / zones",
       [sum(h["count"] for h in an["speed"]["histogram"]), round(sum(an["speed"]["zones"].values()))],
       [len(spds), 100], 0.3, how="histogram sum = moving pings spd>0; zones sum 100")

    dv, dk = driving(p), an["driving"]["kpis"]
    pt("Trip Analysis|Harsh Acceleration / Braking / per 100",
       [dk["harsh_accel"], dk["harsh_brake"], dk["harsh_per_100_pings"]], [dv["acc"], dv["brk"], dv["h100"]], 0.05,
       how="|dspd|>25 between pings <=5 min apart")
    pt("Trip Analysis|Night / Longest Drive / Peak Hour",
       [dk["night_driving_pct"], dk["longest_continuous_drive_min"], dk["peak_hour"]],
       [dv["night"], dv["longest"], dv["peak"]], 1, how="moving pings 22-04h; moving run no >5 min hole; max moving% hour")
    pt("Trip Analysis|Driving Score", k["driving_score"], dv["score"], 1,
       how="100 - over%*1.5 - harsh100*4 - night%*0.2")
    pt("Trip Analysis|Activity by hour / heatmap",
       [sum(h["pings"] for h in an["driving"]["by_hour"]), sum(h["activity"] for h in an["driving"]["heatmap"])],
       [len(p), len(p)], how="both sum to total pings")
    dly = an["driving"]["daily"]
    pt("Trip Analysis|Daily rhythm", [round(sum(d["drive_hours"] for d in dly), 1), round(sum(d["idle_hours"] for d in dly), 1)],
       [round(c["moving"] / 60, 1), round(c["stopped"] / 60, 1)], 0.1 * len(dly), how="sum per-day hours = whole trail")

    wk, wp = an["waypoints"]["kpis"], waypoints(p)
    pt("Trip Analysis|Waypoints / Visits / States / Border Crossings",
       [wk["waypoints_touched"], wk["visits"], wk["states_crossed"], wk["border_crossings"]],
       [wp["touched"], wp["visits"], wp["states"], wp["cross"]], how="changes of s_wpnt1_st_abbr between stated pings")
    wf = waypoints(p, drop_teleports=True)
    print(f"INFO  {key} without >{MAX_HOP_KPH:g} km/h teleport fixes: states={wf['states']} crossings={wf['cross']}")

    pt("Trip Analysis|Journey progress", an["progress"]["series"][-1]["km"], round(p[-1]["cd"] / 1000, 1), 0.05,
       how="last cdist/1000")

    cp, co = an["cost"]["params"], an["cost"]
    mh, sh = c["moving"] / 60, c["stopped"] / 60
    fuel_l = c["cdist_km"] / cp["fuel_efficiency_kmpl"] + sh * cp["idle_fuel_consumption_lph"]
    total = fuel_l * cp["fuel_price_per_liter"] + (mh + sh) * cp["driver_wage_per_hour"]
    pt("Trip Analysis|Estimated Journey Cost",
       [co["fuel_liters"], co["driver_cost_inr"], co["total_cost_inr"], co["idle_waste_inr"], co["cost_per_km"]],
       [round(fuel_l, 1), round((mh + sh) * cp["driver_wage_per_hour"]), round(total),
        round(sh * cp["idle_fuel_consumption_lph"] * cp["fuel_price_per_liter"]),
        round(total / c["cdist_km"], 1) if c["cdist_km"] else 0], 2,
       how=f"fuel L = km/{cp['fuel_efficiency_kmpl']} + stopped h*{cp['idle_fuel_consumption_lph']}; "
           f"cost = L*{cp['fuel_price_per_liter']} + h*{cp['driver_wage_per_hour']}")

# Force-closed-before-arrival trip: feed "00:00" must surface as unknown
S = 30117681
q = f"SELECT t.dt_trip_ata, m.dt_ata_out, m.i_transit_time_min, m.i_detention_min, m.s_transit_time FROM tta_trips t JOIN tta_trip_metrics m USING(i_trip_no) WHERE i_trip_no={S}"
sm = sql(q)[0]
print(f"== Sentinel trip S = {S}: no ATA, provider transit '{sm['s_transit_time']}' -> {sm['i_transit_time_min']}")
an, u = call(f"/tta/trips/{S}/analysis")
proof("Trip Analysis|Transit Time", "W2", "default", u, an["overview"]["kpis"]["transit_time_min"], q,
      None if sm["dt_trip_ata"] is None and sm["i_transit_time_min"] == 0 else sm["i_transit_time_min"], label=f"S={S}")
proof("Trip Analysis|Detention", "W2", "default", u, an["overview"]["kpis"]["detention_min"], q,
      None if sm["dt_ata_out"] is None and sm["i_detention_min"] == 0 else sm["i_detention_min"], label=f"S={S}")
det, u = call(f"/tta/trips/{S}")
proof("Trip Detail|Transit Time", "W2", "default", u, det["metrics"]["i_transit_time_min"], q,
      sm["i_transit_time_min"], label=f"S={S} stored 0 (frontend renders '-')")

# =====================================================================
# 3. In-Plant Delay — recomputed from pings + stored fence visits (fence mode)
#    or the 25 km radius rule (radius mode); service called in-process.
# =====================================================================
print("== In-Plant Delay (endpoint not called: a cache miss writes tta_plant_delay_cache)")
CATS_IN = {"Gate queue", "Weighbridge", "Loading / plant floor", "Inside plant"}


def classify(w, dist):
    w = (w or "").upper()
    has = lambda *ks: any(x in w for x in ks)  # noqa: E731
    if has("WEIGH", "WB", "KANTA", "DHARM"):
        return "Weighbridge"
    if has("PARKING", "YARD", "DARCL", "TRANSPORT NAGAR", "TPT NAGAR", "TRUCK"):
        return "Yard / parking wait"
    if has("GATE", "OUT POINT", "OUT PONT", "CHECK POST", "BARRIER"):
        return "Gate queue"
    if has("DOCK", "BAY", "LOAD", "SHED", "WHARF", "SIDING", "WORKS", "PLANT"):
        return "Loading / plant floor"
    return "Inside plant" if dist <= 3.0 else "Standing / halt"


try:
    sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..")))
    from backend.app.services.tta_plant_delay import build_plant_delay
    from config.database import get_connection
    svc_conn = get_connection()
except Exception as e:  # noqa: BLE001
    build_plant_delay = None
    print(f"SKIP  plant in-process import: {e}")

for key in ("A", "L", "Z", "X", "L2", "Z2", "HZ", "HL"):
    no, win = TRIPS[key]
    p = load(no)
    st = one(f"SELECT dt_trip_start FROM tta_trips WHERE i_trip_no={no}")
    qf = (f"SELECT MIN(dt_exit) FROM tta_trip_fence_visits WHERE i_trip_no={no} AND s_role='origin' "
          f"AND dt_exit >= (SELECT dt_trip_start FROM tta_trips WHERE i_trip_no={no})")
    exit_ts = one(qf)
    early = [x for x in p if mins(p[0]["ts"], x["ts"]) <= 10] or p[:1]
    alat = sorted(x["lat"] for x in early)[len(early) // 2]
    alng = sorted(x["lng"] for x in early)[len(early) // 2]
    if exit_ts:
        win_p, mode = [x for x in p if x["ts"] < exit_ts], "geofence"
    else:
        last_in = max(i for i, x in enumerate(p) if hav(alat, alng, x["lat"], x["lng"]) <= 25.0) \
            if any(hav(alat, alng, x["lat"], x["lng"]) <= 25.0 for x in p) else 0
        win_p, mode = p[:last_in + 1], "radius"
    wmin = round(mins(win_p[0]["ts"], win_p[-1]["ts"]))
    mv = round(round(sum(x["gap"] for x in win_p if x["mv"]), 1))
    idle = wmin - mv
    # station visits: consecutive same-waypoint runs, wall-clock dwell, classified
    visits, cur = [], None
    for x in win_p:
        w = x["w"] or "—"
        if cur is None or cur[0] != w:
            if cur:
                visits.append(cur)
            cur = [w, x["ts"], x["ts"], 0, 0.0]
        cur[2] = x["ts"]
        cur[3] += 1
        cur[4] += hav(alat, alng, x["lat"], x["lng"])
    if cur:
        visits.append(cur)
    inside = yard = 0.0
    for w, a, b, n, dsum in visits:
        dwell = round(mins(a, b))
        if classify(w, round(dsum / n, 2)) in CATS_IN:
            inside += dwell
        else:
            yard += dwell
    print(f"INFO  {key} {mode} window {win_p[0]['ts']} -> {win_p[-1]['ts']} (start {st}) = {wmin} min, "
          f"moving {mv}, idle {idle}, excess {idle - 240}, inside {inside:.0f}, yards {yard:.0f}")
    if build_plant_delay is None:
        continue
    pd = build_plant_delay(svc_conn, no)
    pk = pd["kpis"]
    proof("In-Plant Delay|Origin window / idle / benchmark / inside / yards", win, "default",
          f"in-process build_plant_delay(conn, {no}) [GET /tta/trips/{no}/plant-delay not called: writes on cache miss]",
          [pd["params"]["boundary"], pk["origin_window_min"], pk["idle_min"], pk["excess_over_benchmark_min"],
           pk["in_plant_dwell_min"], pk["yard_dwell_min"]],
          GPS_SQL.format(no=no) + "; " + qf + " -- then Python: window = first ping -> last ping before fence exit "
          "(else last ping within 25 km of the median first-10-min anchor); idle = window - moving; excess = idle - 240; "
          "inside/yards = wall-clock dwell of same-waypoint runs by keyword class",
          [mode, wmin, idle, idle - 240, inside, yard], 1, label=f"{key}={no} {mode}")

if os.getenv("KPI04_PROOFS"):
    with open(os.getenv("KPI04_PROOFS"), "w", encoding="utf-8") as fh:
        json.dump({"proofs": PROOFS, "upstream": {f"{w}|{s}": v for (w, s), v in UP.items()}}, fh, default=str, indent=1)
done()
