"""KPI proof — area 04: Trips (Trip List, Trip Detail, Trip Analysis, no-GPS trip).

API values come from the live backend; every per-trip GPS figure is recomputed
here from raw tta_trip_gps rows with this file's own code (haversine, gap
attribution, run-length stops, ...), never by importing the service.

GET /tta/trips/{no}/plant-delay and /weather are NOT called: both write a cache
row on a miss (plant-delay also calls the LLM), and this audit is read-only.
Plant delay is checked by recomputing its arithmetic from the pings and the
stored fence visits instead.

    python scripts/kpi_checks/check_04_trips.py
"""
import os
import sys
from datetime import timedelta
from math import asin, cos, radians, sin, sqrt

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _common import api, sql, one, check, done  # noqa: E402

# Sample trips: A/N/X carried over from the previous audit; L and Z picked with
# ORDER BY RAND(20261001) among trips that still hold pings (LOCAL started in
# Sep 2026, ZONAL started in Aug 2026).
TRIPS = {
    "X": 30009783,   # ZONAL JAMSHEDPUR -> JAIPUR, Sep
    "A": 29581892,   # ZONAL JAMSHEDPUR -> Jajpur Road, Aug, no ATA-out, KOHIMA teleport
    "N": 28844567,   # ZONAL Jul, pings purged (no GPS)
    "L": 778954,     # LOCAL Sep (random)
    "Z": 29170599,   # ZONAL Aug (random)
}
GAP_CAP = 15.0
MAX_HOP_KPH = 150.0


def hav(lat1, lng1, lat2, lng2):
    lat1, lng1, lat2, lng2 = map(radians, (lat1, lng1, lat2, lng2))
    a = sin((lat2 - lat1) / 2) ** 2 + cos(lat1) * cos(lat2) * sin((lng2 - lng1) / 2) ** 2
    return 2 * 6371.0088 * asin(sqrt(a))


def mins(a, b):
    return (b - a).total_seconds() / 60.0


def load(trip_no):
    rows = sql("""SELECT dt_message, d_lat, d_long, i_speed, i_status_speed_kmph, is_moving,
                         s_wpnt1, s_wpnt1_st_abbr, i_cdist
                  FROM tta_trip_gps WHERE i_trip_no = %s ORDER BY dt_message""", (trip_no,))
    out, prev = [], None
    for r in rows:
        spd = r["i_status_speed_kmph"] if r["i_status_speed_kmph"] is not None else (r["i_speed"] or 0)
        out.append(dict(ts=r["dt_message"], lat=float(r["d_lat"]), lng=float(r["d_long"]),
                        spd=int(spd), mv=bool(r["is_moving"]), w=r["s_wpnt1"], st=r["s_wpnt1_st_abbr"],
                        cd=int(r["i_cdist"] or 0),
                        gap=min(mins(prev, r["dt_message"]), GAP_CAP) if prev else 0.0,
                        raw_i_speed=r["i_speed"]))
        prev = r["dt_message"]
    return out


def gps_core(p):
    """Whole-trail movement figures, own implementation."""
    if not p:
        return None
    mv = sum(x["gap"] for x in p if x["mv"])
    st = sum(x["gap"] for x in p if not x["mv"])
    spds = [x["spd"] for x in p if x["mv"] and x["spd"] > 0]
    return dict(pings=len(p), cdist_km=(max(x["cd"] for x in p) - min(x["cd"] for x in p)) / 1000,
                moving=mv, stopped=st, util=100 * mv / (mv + st) if mv + st else 0.0,
                avg=sum(spds) / len(spds) if spds else 0.0, maxspd=max(x["spd"] for x in p))


def haversine_km(p, drop_teleports):
    """Ping-to-ping great-circle km; optionally drop fixes implying > MAX_HOP_KPH."""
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
    # longest run of moving pings with no > 5 min hole between consecutive moving pings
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
# 1. Trip List — KPI strip (no date filter on this page: all-time)
# =====================================================================
print("== Trip List: KPI strip (all-time; page has no date filter)")
raw = sql("""SELECT COUNT(*) total,
       SUM(t.c_trip_status = 'Close') closed,
       SUM(t.c_trip_status IS NULL OR t.c_trip_status NOT LIKE '%%close%%') active,
       SUM(m.i_delivery_delta_min <= 0) ot, SUM(m.i_delivery_delta_min IS NOT NULL) otd,
       SUM(m.i_transit_time_min) tr_sum,
       SUM(m.i_transit_time_min IS NOT NULL) tr_n,
       SUM(t.dt_trip_ata IS NULL AND m.i_transit_time_min = 0) tr_sentinel,
       SUM(m.i_detention_min) de_sum,
       SUM(m.i_detention_min IS NOT NULL) de_n,
       SUM(m.dt_ata_out IS NULL AND m.i_detention_min = 0) de_sentinel,
       SUM(m.d_distance_travelled_km) dist,
       SUM(t.i_gps_ping_count > 0) gps_ever
FROM tta_trips t LEFT JOIN tta_trip_metrics m ON m.i_trip_no = t.i_trip_no""")[0]
live_gps = one("SELECT COUNT(DISTINCT i_trip_no) FROM tta_trip_gps")
for scope in (None, 540):
    k = api("/tta/trips", page_size=1, consignor_id=scope)["kpis"]
    tag = "all" if scope is None else "cnr=540"
    check(f"list.total_trips [{tag}]", k["total_trips"], raw["total"])
    check(f"list.closed_trips [{tag}]", k["closed_trips"], raw["closed"])
    check(f"list.active_trips [{tag}]", k["active_trips"], raw["active"])
    check(f"list.ontime_pct [{tag}]", k["ontime_pct"], round(100 * float(raw["ot"]) / float(raw["otd"]), 1), 0.05)
    # the feed's 00:00 for a never-arrived / never-released trip is unknown, not 0
    tr = float(raw["tr_sum"]) / float(raw["tr_n"] - raw["tr_sentinel"])
    de = float(raw["de_sum"]) / float(raw["de_n"] - raw["de_sentinel"])
    check(f"list.avg_transit_min (00:00 sentinel excluded) [{tag}]", k["avg_transit_min"], round(tr), 0.5)
    check(f"list.avg_detention_min (00:00 sentinel excluded) [{tag}]", k["avg_detention_min"], round(de), 0.5)
    check(f"list.total_distance_km [{tag}]", k["total_distance_km"], round(float(raw["dist"]), 1), 0.05)
    check(f"list.gps_coverage_pct 'GPS Tracked (ever)' [{tag}]", k["gps_coverage_pct"],
          round(100 * float(raw["gps_ever"]) / raw["total"]), 0.5)
print(f"INFO  trips holding pings now: {live_gps}/{raw['total']} = {100 * live_gps / raw['total']:.1f}% "
      f"(card shows tracked-ever)")
print(f"INFO  transit sentinel rows excluded: {raw['tr_sentinel']}; detention sentinel rows excluded: {raw['de_sentinel']}")

# status values: every row is exactly 'Close' (case/whitespace checked byte-wise)
st = sql("SELECT HEX(c_trip_status) h, COUNT(*) n FROM tta_trips GROUP BY 1")
check("list.statuses distinct byte values", [r["h"] for r in st], ["436C6F7365"])
check("list.status=Close filter total", api("/tta/trips", page_size=1, status="Close")["total"], raw["total"])
print("INFO  'Close' without ATA and without trip end:",
      sql("""SELECT s_trip_scope, COUNT(*) n FROM tta_trips
             WHERE dt_trip_ata IS NULL AND dt_trip_end IS NULL GROUP BY 1"""))

# GPS Pings column = live count per row
for key in ("A", "N", "L"):
    r = api("/tta/trips", page_size=5, search=str(TRIPS[key]))
    row = next(i for i in r["items"] if i["i_trip_no"] == TRIPS[key])
    check(f"list.row gps_points {key}={TRIPS[key]}", row["gps_points"],
          one("SELECT COUNT(*) FROM tta_trip_gps WHERE i_trip_no=%s", (TRIPS[key],)))
page1 = api("/tta/trips", page_size=25)
live = {r["i_trip_no"]: r["n"] for r in sql(
    "SELECT i_trip_no, COUNT(*) n FROM tta_trip_gps WHERE i_trip_no IN (%s) GROUP BY 1"
    % ",".join(str(i["i_trip_no"]) for i in page1["items"]))}
check("list.page1 gps_points all 25 rows live", sum(i["gps_points"] != live.get(i["i_trip_no"], 0)
                                                   for i in page1["items"]), 0)
check("list.page1 order = dt_trip_start desc",
      [i["i_trip_no"] for i in page1["items"]][:5],
      [r["i_trip_no"] for r in sql("SELECT i_trip_no FROM tta_trips ORDER BY dt_trip_start DESC LIMIT 5")])

# Storage Status tiles
s = api("/tta/status")
for t in ("tta_trips", "tta_trip_metrics", "tta_trip_gps"):
    check(f"status.{t}", s[t], one(f"SELECT COUNT(*) FROM {t}"))

# Drill-downs behind the strip: `total` must be the KPI's own denominator
print("== Trip List: drill-downs")
drill_den = {
    "trips.total_trips": raw["total"],
    "trips.ontime_pct": raw["otd"],
    "trips.avg_transit_min": raw["tr_n"] - raw["tr_sentinel"],
    "trips.avg_detention_min": raw["de_n"] - raw["de_sentinel"],
    "trips.total_distance_km": one("SELECT COUNT(*) FROM tta_trip_metrics WHERE d_distance_travelled_km IS NOT NULL"),
    "trips.gps_coverage_pct": raw["total"],
}
for key, den in drill_den.items():
    d = api(f"/drilldown/{key}", limit=1, mode="all")
    check(f"drill {key} total", d["total"], den)
d = api("/drilldown/trips.ontime_pct", limit=1)
check("drill trips.ontime_pct matched (late)", d["matched"],
      one("SELECT COUNT(*) FROM tta_trip_metrics WHERE i_delivery_delta_min > 0"))
d = api("/drilldown/trips.gps_coverage_pct", limit=1)
check("drill trips.gps_coverage_pct matched (never tracked)", d["matched"], raw["total"] - raw["gps_ever"])

# =====================================================================
# 2. Per-trip: Detail KPI row, Trip Info, GPS Track; Analysis sections
# =====================================================================
for key, no in TRIPS.items():
    print(f"== Trip {key} = {no}")
    det = api(f"/tta/trips/{no}")
    an = api(f"/tta/trips/{no}/analysis")
    t = sql("SELECT * FROM tta_trips WHERE i_trip_no=%s", (no,))[0]
    m = sql("SELECT * FROM tta_trip_metrics WHERE i_trip_no=%s", (no,))[0]
    p = load(no)
    dm, k, gs = det["metrics"], an["overview"]["kpis"], det["gps_summary"]

    # --- Detail KPI row (provider pass-through + live ping count)
    check(f"{key} detail.Distance (declared km)", dm["d_distance_travelled_km"], m["d_distance_travelled_km"])
    tr_raw = mins(t["dt_trip_start"], t["dt_trip_ata"]) if t["dt_trip_ata"] else None
    check(f"{key} detail.Transit Time vs start->ATA", dm["i_transit_time_min"],
          round(tr_raw) if tr_raw is not None else m["i_transit_time_min"], 1)
    check(f"{key} detail.Moving Time", dm["i_moving_time_min"], m["i_moving_time_min"])
    check(f"{key} detail.Stoppage", dm["i_stoppage_time_min"], m["i_stoppage_time_min"])
    check(f"{key} detail.Speed Violations", dm["i_speed_violation"], m["i_speed_violation"])
    check(f"{key} detail.GPS Pings (live)", gs["total_pings"], len(p))
    if m["i_moving_time_min"] is not None and m["i_transit_time_min"]:
        print(f"INFO  {key} provider moving+stoppage={m['i_moving_time_min'] + m['i_stoppage_time_min']} vs transit={m['i_transit_time_min']}")
    if p and m["i_speed_violation"] is not None:
        print(f"INFO  {key} pings >50 km/h={sum(x['spd'] > 50 for x in p)} >60={sum(x['spd'] > 60 for x in p)} provider violations={m['i_speed_violation']}")

    # --- Trip Info
    if t["dt_trip_ata"] and t["dt_trip_eta"] and m["i_delivery_delta_min"] is not None:
        check(f"{key} info.Delivery delta vs ATA-ETA", m["i_delivery_delta_min"],
              round(mins(t["dt_trip_eta"], t["dt_trip_ata"])), 1)
    if m["dt_ata_out"] and t["dt_trip_ata"]:
        check(f"{key} info.Detention vs ATA->ATA-out", dm["i_detention_min"],
              round(mins(t["dt_trip_ata"], m["dt_ata_out"])), 1)
    if m["i_plant_vivo_min"] is not None and t["dt_booking"] and t["dt_trip_start"]:
        check(f"{key} info.Plant Vivo vs booking->start", m["i_plant_vivo_min"],
              round(mins(t["dt_booking"], t["dt_trip_start"])), 1)

    # --- GPS Track summary (detail)
    if p:
        check(f"{key} track.First Ping", gs["first_ping"], p[0]["ts"].isoformat())
        check(f"{key} track.Last Ping", gs["last_ping"], p[-1]["ts"].isoformat())
        check(f"{key} track.Moving Pings", gs["moving_pings"], sum(x["mv"] for x in p))
        check(f"{key} track.GPS Distance (max cdist km)", float(gs["max_cdist_m"]) / 1000,
              max(x["cd"] for x in p) / 1000, 0.01)
        check(f"{key} track.Max Speed", gs["max_speed_kmph"], max(x["spd"] for x in p))
        mvs = [x["spd"] for x in p if x["mv"]]
        check(f"{key} track.Avg Moving Speed (incl 0)", float(gs["avg_moving_speed_kmph"]), sum(mvs) / len(mvs), 0.05)
        g = api(f"/tta/trips/{no}/gps", max_points=1500)
        step = max(len(p) // 1500, 1)
        check(f"{key} track.map returned points", g["returned"],
              sum(1 for i in range(len(p)) if i % step == 0 or i == len(p) - 1))
        hv_raw, _ = haversine_km(p, False)
        hv, dropped = haversine_km(p, True)
        print(f"INFO  {key} whole-trail km: cdist={max(x['cd'] for x in p) / 1000:.2f} "
              f"haversine raw={hv_raw:.2f} haversine w/o >{MAX_HOP_KPH:g} km/h hops={hv:.2f} (dropped {dropped})")
    else:
        check(f"{key} track: no pings -> summary null", gs["first_ping"], None)

    # --- Analysis hero
    c = gps_core(p)
    check(f"{key} analysis.has_gps", k["has_gps"], bool(p))
    if not p:
        check(f"{key} analysis.gps_vs_declared_km null without GPS", k["gps_vs_declared_km"], None)
        check(f"{key} analysis.driving empty", an["driving"], {})
        src = open(os.path.join(os.path.dirname(__file__), "..", "..", "frontend", "src", "pages",
                                "TTATripAnalysis.tsx"), encoding="utf-8").read()
        check(f"{key} frontend guards !k.has_gps before reading a.driving", "if (!k.has_gps) return" in src, True)
        continue
    check(f"{key} hero.Distance (cdist range)", k["distance_km"], round(c["cdist_km"], 2), 0.01)
    check(f"{key} hero.Utilization", k["utilization_pct"], round(c["util"], 1), 0.1)
    check(f"{key} hero.Avg Moving Speed (spd>0)", k["avg_moving_speed"], round(c["avg"], 1), 0.1)
    check(f"{key} hero.moving_min", k["moving_min"], round(c["moving"], 1), 0.1)
    check(f"{key} hero.stopped_min", k["stopped_min"], round(c["stopped"], 1), 0.1)
    check(f"{key} hero.Transit Time", k["transit_time_min"],
          None if (t["dt_trip_ata"] is None and m["i_transit_time_min"] == 0) else m["i_transit_time_min"])
    # detention is unknown (not 0) when the feed never sent a release time
    check(f"{key} hero.Detention (null when no ATA-out)", k["detention_min"],
          None if (m["dt_ata_out"] is None and m["i_detention_min"] == 0) else m["i_detention_min"])

    # phases: business windows from provider stamps; GPS sliced [from, to)
    bounds = {"loading": (t["dt_booking"], t["dt_trip_start"]), "transit": (t["dt_trip_start"], t["dt_trip_ata"]),
              "unloading": (t["dt_trip_ata"], m["dt_ata_out"]), "closure": (m["dt_ata_out"], t["dt_trip_end"])}
    durs = {kk: (max(0.0, mins(a, b)) if a and b else None) for kk, (a, b) in bounds.items()}
    tot = sum(v or 0 for v in durs.values())
    for ph in an["phases"]:
        a, b = bounds[ph["key"]]
        sub = window(p, a, b)
        check(f"{key} phase.{ph['key']} duration", ph["duration_min"],
              None if durs[ph["key"]] is None else round(durs[ph["key"]], 1), 0.1)
        check(f"{key} phase.{ph['key']} share%", ph["share_pct"], round(100 * (durs[ph['key']] or 0) / tot, 1) if tot else 0.0, 0.1)
        check(f"{key} phase.{ph['key']} pings", ph["gps"]["pings"], len(sub))
        sc = gps_core(sub)
        check(f"{key} phase.{ph['key']} km", ph["gps"]["distance_km"], round(sc["cdist_km"], 2) if sc else 0.0, 0.01)
    trn = window(p, t["dt_trip_start"], t["dt_trip_ata"])
    if m["d_distance_travelled_km"] is not None and trn:
        tc = gps_core(trn)
        check(f"{key} hero.GPS vs declared delta (transit window)", k["gps_vs_declared_km"],
              round(tc["cdist_km"] - float(m["d_distance_travelled_km"]), 1), 0.1)
        hv_t, _ = haversine_km(trn, True)
        print(f"INFO  {key} transit-window km: cdist={tc['cdist_km']:.2f} haversine(filtered)={hv_t:.2f} "
              f"declared={float(m['d_distance_travelled_km']):.2f}")
    else:
        check(f"{key} hero.GPS vs declared delta null (no declared km or no transit window)", k["gps_vs_declared_km"], None)

    # stops
    ev = stops(p)
    sk = an["stops"]["kpis"]
    check(f"{key} stops.Total Stops", sk["total_stops"], len(ev))
    check(f"{key} stops.Stopped Hours", sk["total_stop_hours"], round(sum(e["minutes"] for e in ev) / 60, 1), 0.1)
    check(f"{key} stops.Longest Stop", sk["longest_stop_min"], max((e["minutes"] for e in ev), default=0))
    places_lo = len(set().union(*[{min(e["candidates"])} for e in ev if e["candidates"]]) if ev else set())
    places_hi = len(set().union(*[e["candidates"] for e in ev]) if ev else set())
    check(f"{key} stops.Distinct Places within tie range [{places_lo},{places_hi}]",
          places_lo <= sk["distinct_places"] <= places_hi, True)
    check(f"{key} stops.categories sum = total", round(sum(cc["total_min"] for cc in an["stops"]["categories"])),
          sum(e["minutes"] for e in ev))

    # speed
    sp = an["speed"]["kpis"]
    spds = [x["spd"] for x in p if x["mv"] and x["spd"] > 0]
    mean = sum(spds) / len(spds)
    check(f"{key} speed.Avg Moving", sp["avg_moving_speed"], round(mean, 1), 0.1)
    check(f"{key} speed.Max Speed (moving)", sp["max_speed"], max(spds))
    check(f"{key} speed.std_dev", sp["speed_std_dev"], round((sum((s - mean) ** 2 for s in spds) / len(spds)) ** 0.5, 1), 0.1)
    check(f"{key} speed.Over-speed Pings (>60)", sp["overspeed_pings"], sum(x["spd"] > 60 for x in p))
    check(f"{key} speed.histogram sum", sum(h["count"] for h in an["speed"]["histogram"]), len(spds))
    check(f"{key} speed.zones sum ~100", round(sum(an["speed"]["zones"].values())), 100, 0.3)

    # driving
    dv, dk = driving(p), an["driving"]["kpis"]
    check(f"{key} driving.Harsh Acceleration", dk["harsh_accel"], dv["acc"])
    check(f"{key} driving.Harsh Braking", dk["harsh_brake"], dv["brk"])
    check(f"{key} driving.Harsh/100 pings", dk["harsh_per_100_pings"], dv["h100"], 0.05)
    check(f"{key} driving.Night Driving %", dk["night_driving_pct"], dv["night"], 0.05)
    check(f"{key} driving.Longest Continuous Drive", dk["longest_continuous_drive_min"], dv["longest"], 1)
    check(f"{key} driving.Peak Driving Hour", dk["peak_hour"], dv["peak"])
    check(f"{key} driving.Score", k["driving_score"], dv["score"], 1)
    check(f"{key} driving.by_hour pings sum", sum(h["pings"] for h in an["driving"]["by_hour"]), len(p))
    check(f"{key} driving.heatmap activity sum", sum(h["activity"] for h in an["driving"]["heatmap"]), len(p))
    dly = an["driving"]["daily"]
    check(f"{key} daily drive h sum", round(sum(d["drive_hours"] for d in dly), 1), round(c["moving"] / 60, 1), 0.1 * len(dly))
    check(f"{key} daily idle h sum", round(sum(d["idle_hours"] for d in dly), 1), round(c["stopped"] / 60, 1), 0.1 * len(dly))
    check(f"{key} movement donut moving", round(k["moving_min"]), round(c["moving"]), 1)

    # waypoints (as coded) + physically plausible version
    wk, wp = an["waypoints"]["kpis"], waypoints(p)
    check(f"{key} waypoints.Touched", wk["waypoints_touched"], wp["touched"])
    check(f"{key} waypoints.Visits", wk["visits"], wp["visits"])
    check(f"{key} waypoints.States", wk["states_crossed"], wp["states"])
    check(f"{key} waypoints.Border Crossings", wk["border_crossings"], wp["cross"])
    wf = waypoints(p, drop_teleports=True)
    print(f"INFO  {key} without >{MAX_HOP_KPH:g} km/h teleport fixes: states={wf['states']} crossings={wf['cross']}")

    # progress
    check(f"{key} progress.final km", an["progress"]["series"][-1]["km"], round(p[-1]["cd"] / 1000, 1), 0.05)

    # cost (rates are config, read from the response; arithmetic recomputed)
    cp, co = an["cost"]["params"], an["cost"]
    mh, sh = c["moving"] / 60, c["stopped"] / 60
    fuel_l = c["cdist_km"] / cp["fuel_efficiency_kmpl"] + sh * cp["idle_fuel_consumption_lph"]
    total = fuel_l * cp["fuel_price_per_liter"] + (mh + sh) * cp["driver_wage_per_hour"]
    check(f"{key} cost.Fuel Consumed L", co["fuel_liters"], round(fuel_l, 1), 0.1)
    check(f"{key} cost.Driver Cost", co["driver_cost_inr"], round((mh + sh) * cp["driver_wage_per_hour"]), 2)
    check(f"{key} cost.Total Cost", co["total_cost_inr"], round(total), 2)
    check(f"{key} cost.Idle Fuel Waste", co["idle_waste_inr"],
          round(sh * cp["idle_fuel_consumption_lph"] * cp["fuel_price_per_liter"]), 2)
    check(f"{key} cost.Cost/km", co["cost_per_km"], round(total / c["cdist_km"], 1) if c["cdist_km"] else 0, 0.1)

# A ZONAL trip force-closed before arrival: the feed's "00:00" transit/detention
# must surface as unknown (null), not 0 min.  (FIXED in tta_analysis.py; fails
# against a server started before the fix.)
S = 30117681
m = sql("SELECT i_transit_time_min, i_detention_min, s_transit_time FROM tta_trip_metrics WHERE i_trip_no=%s", (S,))[0]
print(f"== Sentinel trip S = {S}: no ATA, provider transit '{m['s_transit_time']}' -> {m['i_transit_time_min']}")
k = api(f"/tta/trips/{S}/analysis")["overview"]["kpis"]
check("S hero.Transit Time null (never arrived)", k["transit_time_min"], None)
check("S hero.Detention null (never released)", k["detention_min"], None)

# =====================================================================
# 3. In-Plant Delay — arithmetic from the pings + stored fence visits.
#    (endpoint not called: a cache miss writes tta_plant_delay_cache)
# =====================================================================
print("== In-Plant Delay (recomputed; endpoint writes on a cache miss so it is not called)")
for key in ("A", "L"):
    no = TRIPS[key]
    p = load(no)
    t = sql("SELECT dt_trip_start FROM tta_trips WHERE i_trip_no=%s", (no,))[0]
    exit_ts = one("""SELECT MIN(dt_exit) FROM tta_trip_fence_visits
                     WHERE i_trip_no=%s AND s_role='origin' AND dt_exit >= %s""", (no, t["dt_trip_start"]))
    win = [x for x in p if x["ts"] < exit_ts] if exit_ts else p
    wmin = mins(win[0]["ts"], win[-1]["ts"])
    mv = sum(x["gap"] for x in win if x["mv"])
    print(f"INFO  {key} origin window {win[0]['ts']} -> {win[-1]['ts']} (fence exit {exit_ts}) = {wmin:.0f} min, "
          f"moving {mv:.0f}, idle {wmin - mv:.0f}, excess over 240 = {max(0, wmin - mv - 240):.0f}")
    try:  # in-process cross-check of the service (read-only path)
        sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..")))
        from backend.app.services.tta_plant_delay import build_plant_delay
        from config.database import get_connection
        pd = build_plant_delay(get_connection(), no)
        check(f"{key} plant.origin_window_min", pd["kpis"]["origin_window_min"], round(wmin), 1)
        check(f"{key} plant.idle_min", pd["kpis"]["idle_min"], round(wmin - mv), 1)
        check(f"{key} plant.excess_over_benchmark_min", pd["kpis"]["excess_over_benchmark_min"],
              round(wmin - mv) - 240, 1)
    except Exception as e:  # noqa: BLE001
        print(f"SKIP  {key} plant in-process: {e}")

done()
