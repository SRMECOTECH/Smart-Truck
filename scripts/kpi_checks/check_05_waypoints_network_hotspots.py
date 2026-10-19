"""KPI proof 05: Waypoint Analysis, GPS Network, Pilferage Hotspots, Geofence KPIs.

Waypoint Analysis and GPS Network have no date/scope filter (the endpoints
ignore date_from/date_to/trip_scope; proved below), so they are all-time.
Pilferage Hotspots (/hotspots list) and Geofence KPIs take date_from/date_to
(trip departure, end day inclusive) and trip_scope = ZONAL (default) | LOCAL,
one feed at a time; W1 = Aug and W2 = Sep at ZONAL plus W2 LOCAL are proved.
The gps_* rollups, tta_waypoint_stats and gps_stop_clusters were built 30-31 Jul
2026 from pings that retention has since purged (oldest raw ping 2026-08-01), so
they cannot be recomputed from raw. What is proved for them: API == stored table,
and internal consistency between the rollups (sums vs headline cards, registry vs
network, distinct counts not summed). Things computed live from tta_trip_gps are
recomputed from raw.

KPI_SLOW=1 also runs the per-waypoint report (one full scan of tta_trip_gps,
~4 min, because s_wpnt1 has no index).
KPI_PROOFS_OUT=<file> writes every check (api call, sql, both values) as JSON.
"""
import os
import sys
import json
import math
import time
import urllib.parse

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _common  # noqa: E402

# Thin recording wrappers: each check carries the last API call and the SQL run
# since the previous check (params inlined), so the proofs can be exported.
_rec, _last, _fresh = [], {"api": None, "sql": []}, [True]


def api(path, **params):
    q = urllib.parse.urlencode({k: v for k, v in params.items() if v is not None}, doseq=True)
    _last["api"] = path + (f"?{q}" if q else "")
    return _common.api(path, **params)


def sql(query, args=()):
    rows = _common.sql(query, args)
    if _fresh[0]:
        _last["sql"], _fresh[0] = [], False
    with _common._conn.cursor() as cur:
        _last["sql"].append(" ".join(cur.mogrify(query, args or None).split()))
    return rows


def one(query, args=()):
    rows = sql(query, args)
    return next(iter(rows[0].values())) if rows else None


def check(name, api_value, sql_value, tol=0.0, api_call=None, sql_text=None):
    ok = _common.check(name, api_value, sql_value, tol)
    _rec.append({"name": name, "api_call": api_call or _last["api"], "api_value": str(api_value),
                 "sql": sql_text or " ; ".join(_last["sql"]), "sql_value": str(sql_value),
                 "status": "MATCH" if ok else "MISMATCH"})
    _fresh[0] = True
    return ok


def done():
    if os.getenv("KPI_PROOFS_OUT"):
        with open(os.environ["KPI_PROOFS_OUT"], "w", encoding="utf-8") as f:
            json.dump(_rec, f, indent=1, default=str)
    _common.done()


N = lambda v: None if v is None else float(v)  # noqa: E731

# ---------------------------------------------------------------- as-of dates
print("as-of: tta_waypoint_stats", one("SELECT MAX(last_refreshed) FROM tta_waypoint_stats"),
      "| gps_network_kpi", one("SELECT MAX(dt_refreshed) FROM gps_network_kpi"),
      "| gps_stop_clusters", one("SELECT MAX(dt_refreshed) FROM gps_stop_clusters"),
      "| raw pings from", one("SELECT MIN(dt_message) FROM tta_trip_gps"))

# ============================================================ Waypoint Analysis
wl = api("/tta/waypoints", page_size=25)
k = wl["kpis"]
check("WP Waypoints Registered", k["waypoints"], one("SELECT COUNT(*) FROM tta_waypoints"))
check("WP registry total rows", wl["total"], one("SELECT COUNT(*) FROM tta_waypoints"))
s = sql("""SELECT SUM(s.stop_events) ev, SUM(s.stopped_min) sm, MAX(s.longest_stop_min) lg
           FROM tta_waypoints w LEFT JOIN tta_waypoint_stats s ON s.waypoint_id = w.id""")[0]
check("WP Stop Events Stored", k["total_stop_events"], s["ev"])
check("WP Total Standstill (min)", k["total_stopped_min"], s["sm"], 0.1)
check("WP Longest Single Stop (min)", k["longest_stop_min"], s["lg"], 0.1)
check("WP Worst Waypoint", k["worst_waypoint"],
      one("SELECT w.s_wpnt FROM tta_waypoints w JOIN tta_waypoint_stats s ON s.waypoint_id=w.id "
          "ORDER BY s.stopped_min DESC LIMIT 1"))
top = sql("""SELECT w.id, s.stopped_min, s.stop_events, s.longest_stop_min, s.total_trips,
                    s.total_vehicles, s.total_pings
             FROM tta_waypoints w LEFT JOIN tta_waypoint_stats s ON s.waypoint_id=w.id
             ORDER BY s.stopped_min DESC LIMIT 25""")
check("WP table rows on page 1", len(wl["items"]), len(top))
for i in (0, 1, 24):
    a, b = wl["items"][i], top[i]
    check(f"WP table row {i + 1} id/standstill/trips/pings",
          (a["id"], N(a["stopped_min"]), a["total_trips"], a["total_pings"]),
          (b["id"], N(b["stopped_min"]), b["total_trips"], b["total_pings"]))
# Internal consistency: the registry and gps_waypoint_agg are built from the same
# pings with the same gap rule, so every waypoint must agree. RAMGARH does not:
# case-variant spelling ('Ramgarh') made refresh_waypoints skip it (fixed in code,
# data corrects on the next rebuild - which must not run, see F-12).
r = sql("""SELECT COUNT(*) n,
                  SUM(a.pings <> s.total_pings OR a.trips <> s.total_trips
                      OR a.vehicles <> s.total_vehicles
                      OR ABS(a.stopped_hours - ROUND(s.stopped_min / 60, 1)) > 0.1) bad
           FROM gps_waypoint_agg a JOIN tta_waypoints w ON w.s_wpnt = a.waypoint
           JOIN tta_waypoint_stats s ON s.waypoint_id = w.id WHERE a.cnr_id = 0""")[0]
check("WP registry rows disagreeing with gps_waypoint_agg (expect 0; RAMGARH stale)", int(r["bad"]), 0, api_call="n/a (stored tables only)")
check("WP registry SUM(pings) vs network pings card",
      one("SELECT SUM(total_pings) FROM tta_waypoint_stats"),
      one("SELECT pings FROM gps_network_kpi WHERE cnr_id=0"), api_call="n/a (stored tables only)")
# Two stop measures on one table: events x avg stop (uncapped first-to-last
# blocks) vs standstill (15-min gap cap). They should agree; they do not (F-10).
r = sql("""SELECT ROUND(SUM(avg_stop_min * stop_events), 1) ev_min, ROUND(SUM(stopped_min), 1) st_min,
                  SUM(avg_stop_min * stop_events > stopped_min + 0.5) over_n FROM tta_waypoint_stats""")[0]
check("WP events x avg stop vs Standstill (expect equal; F-10)", r["ev_min"], r["st_min"], 0.1,
      api_call="n/a (stored tables only)")
print("   waypoints where event-minutes exceed standstill:", r["over_n"])
sc = api("/tta/waypoints", consignor_id=540)
check("WP scoped (540) -> scoped_unavailable", (sc.get("scoped_unavailable"), sc["total"]), (True, 0))

if os.getenv("KPI_SLOW"):
    t0 = time.time()
    d = api("/tta/waypoints/592")
    print(f"   per-waypoint report took {time.time() - t0:.0f}s (UI timeout is 30s)")
    v = d["visits"]
    trips = [x["i_trip_no"] for x in sql(
        "SELECT i_trip_no FROM tta_trip_gps WHERE s_wpnt1='TSPDL BARA' GROUP BY i_trip_no "
        "ORDER BY MIN(dt_message) DESC LIMIT 50")]
    check("WP report 592 visit trips = latest 50 trips at waypoint", [x["i_trip_no"] for x in v], trips)

# ================================================================= GPS Network
nw = api("/tta/analytics/waypoints", limit=25)
kp = sql("SELECT * FROM gps_network_kpi WHERE cnr_id=0")[0]
for key in ("pings", "waypoints", "states", "trips", "vehicles"):
    check(f"NET {key} card vs gps_network_kpi", nw["kpis"][key], kp[key])
# internal consistency across the five rollups
check("NET pings card = SUM(gps_waypoint_agg.pings)", nw["kpis"]["pings"],
      one("SELECT SUM(pings) FROM gps_waypoint_agg WHERE cnr_id=0"))
check("NET pings card = SUM(gps_state_agg.pings)", nw["kpis"]["pings"],
      one("SELECT SUM(pings) FROM gps_state_agg WHERE cnr_id=0"))
check("NET pings card = SUM(gps_grid_agg 'all' weight)", nw["kpis"]["pings"],
      one("SELECT SUM(weight) FROM gps_grid_agg WHERE cnr_id=0 AND mode='all'"))
check("NET waypoints card = COUNT(gps_waypoint_agg)", nw["kpis"]["waypoints"],
      one("SELECT COUNT(*) FROM gps_waypoint_agg WHERE cnr_id=0"))
check("NET states card = COUNT(gps_state_agg)", nw["kpis"]["states"],
      one("SELECT COUNT(*) FROM gps_state_agg WHERE cnr_id=0"))
check("NET trips card >= busiest state trips (distinct, not summed)",
      nw["kpis"]["trips"] >= one("SELECT MAX(trips) FROM gps_state_agg WHERE cnr_id=0"), True)
ld = sql("SELECT waypoint, stopped_hours, moving_hours, trips, vehicles, pings FROM gps_waypoint_agg "
         "WHERE cnr_id=0 ORDER BY stopped_hours DESC LIMIT 25")
check("NET dwell leaders rows", len(nw["leaders"]), len(ld))
for i in (0, 1, 11):
    a, b = nw["leaders"][i], ld[i]
    check(f"NET leader {i + 1}", (a["waypoint"], N(a["stopped_hours"]), a["trips"], a["pings"]),
          (b["waypoint"], N(b["stopped_hours"]), b["trips"], b["pings"]))
check("NET leader 1 stopped h = registry stopped_min/60", N(nw["leaders"][0]["stopped_hours"]),
      round(float(one("SELECT s.stopped_min FROM tta_waypoint_stats s JOIN tta_waypoints w "
                      "ON w.id=s.waypoint_id WHERE w.s_wpnt=%s", (nw["leaders"][0]["waypoint"],))) / 60, 1), 0.1)
for mode in ("all", "stops"):
    h = api("/tta/analytics/heatmap", mode=mode)
    g = sql("SELECT MAX(weight) mx, LEAST(COUNT(*), 20000) n FROM gps_grid_agg WHERE cnr_id=0 AND mode=%s", (mode,))[0]
    check(f"NET heatmap {mode} max_weight / cells", (h["max_weight"], h["cell_count"]), (g["mx"], g["n"]))
check("NET heatmap stops weight = stopped pings <= all pings",
      one("SELECT SUM(weight) FROM gps_grid_agg WHERE cnr_id=0 AND mode='stops'")
      <= one("SELECT SUM(weight) FROM gps_grid_agg WHERE cnr_id=0 AND mode='all'"), True)
wh = api("/tta/analytics/waypoint-hours", top_n=12)
hs = sql("SELECT waypoint, SUM(stopped_min) t FROM gps_waypoint_hour_agg WHERE cnr_id=0 "
         "GROUP BY waypoint ORDER BY SUM(stopped_min) DESC LIMIT 12")
check("NET waypoint x hour: 12 waypoints in order", wh["waypoints"], [x["waypoint"] for x in hs])
check("NET waypoint x hour: row totals", [m["total_min"] for m in wh["matrix"]], [int(x["t"]) for x in hs])
check("NET waypoint x hour: TSPDL BARA total vs registry stopped_min (per-hour rounding)",
      wh["matrix"][0]["total_min"], float(one("SELECT s.stopped_min FROM tta_waypoint_stats s JOIN tta_waypoints w "
                                               "ON w.id=s.waypoint_id WHERE w.s_wpnt=%s", (wh["waypoints"][0],))), 12)
st = api("/tta/analytics/states")["states"]
ss = sql("SELECT state, trips, vehicles, pings, moving_hours, stopped_hours FROM gps_state_agg "
         "WHERE cnr_id=0 ORDER BY pings DESC")
check("NET state table rows", len(st), len(ss))
check("NET state table SUM(pings)", sum(x["pings"] for x in st), sum(x["pings"] for x in ss))
for i in (0, 1):
    check(f"NET state row {st[i]['state']}", (st[i]["trips"], st[i]["vehicles"], st[i]["pings"], N(st[i]["stopped_hours"])),
          (ss[i]["trips"], ss[i]["vehicles"], ss[i]["pings"], N(ss[i]["stopped_hours"])))
dr = api("/drilldown/network.states", mode="all", limit=50)
by = {x["state"]: x for x in ss}
check("NET States drill total = States card", dr["total"], nw["kpis"]["states"])
bad = [x["state"] for x in dr["rows"]
       if (int(x["trips"]), int(x["vehicles"]), int(x["pings"]), float(x["stopped_hours"]))
       != (by[x["state"]]["trips"], by[x["state"]]["vehicles"], by[x["state"]]["pings"], float(by[x["state"]]["stopped_hours"]))]
check("NET States drill rows matching gps_state_agg (FIXED: pings/hours, restart needed)", len(dr["rows"]) - len(bad), len(ss))
check("NET States drill SUM(waypoints) = Waypoints card", sum(int(x["waypoints"]) for x in dr["rows"]), nw["kpis"]["waypoints"])
ms = api("/tta/maintenance/status")
g = sql("SELECT COUNT(*) c, MIN(dt_message) a, MAX(dt_message) b FROM tta_trip_gps")[0]
check("NET Data Lifecycle GPS Pings Stored (live raw)", ms["gps"]["pings"], g["c"])
check("NET Data Lifecycle oldest ping", str(ms["gps"]["oldest"])[:19].replace("T", " "), str(g["a"]))
nws = api("/tta/analytics/waypoints", consignor_id=540)
check("NET scoped 540 pings card", nws["kpis"]["pings"], one("SELECT pings FROM gps_network_kpi WHERE cnr_id=540"))

# ========================================================== Pilferage Hotspots
# Since 2026-10-13 the list is one feed at a time (ZONAL default), so even the
# undated call re-scores every 30 Jul place from its member stops on ZONAL trips
# (tta_hotspot_clusters.py _filtered_clusters). Re-derived here independently:
# own member SQL + the published scoring rules (_score, DEFAULT_WEIGHTS; no
# app_settings override exists).
W = {"carriers": 0.30, "vehicles": 0.20, "isolation": 0.20, "dwell": 0.15, "night": 0.15}
sq = lambda v, ref: 0.0 if v <= 0 else min(1.0, math.log1p(v) / math.log1p(ref))  # noqa: E731
umed = lambda xs: sorted(xs)[len(xs) // 2] if xs else None  # noqa: E731  (service uses the upper median)


def rescore(scope="ZONAL", a=None, b=None):
    cond = "t.s_trip_scope = %s" + (" AND t.dt_trip_start >= %s AND t.dt_trip_start < DATE_ADD(%s, INTERVAL 1 DAY)" if a else "")
    args = (scope,) + ((a, b) if a else ())
    mem = sql(f"""SELECT m.cluster_id, e.i_trip_no, e.s_asset_id, e.s_trans_name, e.d_duration_min, e.i_hour,
                         c.i_nearest_node_m, c.s_amenity_hint
                  FROM gps_stop_cluster_members m JOIN gps_stop_clusters c ON c.id = m.cluster_id
                  JOIN gps_stop_events e ON e.id = m.stop_event_id JOIN tta_trips t ON t.i_trip_no = e.i_trip_no
                  WHERE c.cnr_id = 0 AND {cond}""", args)
    base = float(one(f"""SELECT AVG(e.i_hour < 5 OR e.i_hour >= 22) FROM gps_stop_events e
                         JOIN tta_trips t ON t.i_trip_no = e.i_trip_no
                         WHERE e.s_place_class = 'unclassified' AND {cond}""", args) or 0)
    by = {}
    for m in mem:
        by.setdefault(m["cluster_id"], []).append(m)
    out = {}
    for cid, ms in by.items():
        n = len(ms)
        veh = len({m["s_asset_id"] for m in ms if m["s_asset_id"]})
        car = len({m["s_trans_name"].strip().casefold() for m in ms if m["s_trans_name"]})
        night = sum(1 for m in ms if m["i_hour"] < 5 or m["i_hour"] >= 22) / n
        adj = (5 * base + n * night) / (5 + n)
        dwell = float(umed([float(m["d_duration_min"]) for m in ms if m["d_duration_min"] is not None]) or 0)
        terms = {"carriers": sq(car, 10), "vehicles": sq(veh, 25),
                 "isolation": min(1.0, (ms[0]["i_nearest_node_m"] or 0) / 10000),
                 "dwell": math.exp(-(((dwell - 45) / 30) ** 2) / 2),
                 "night": min(1.0, adj / max(2 * base, 1e-6))}
        out[cid] = {"stops": n, "vehicles": veh, "carriers": car, "score": round(100 * sum(W[k] * terms[k] for k in W), 2),
                    "low": int(n < 4 or veh < 3 or car < 2), "amenity": ms[0]["s_amenity_hint"]}
    return out


hl = api("/hotspots", limit=500)
hk = hl["kpis"]
rz = rescore("ZONAL")
check("HOT Hotspots found (places with ZONAL member stops)", hk["clusters"], len(rz))
check("HOT Hotspots found = all stored places", hk["clusters"], one("SELECT COUNT(*) FROM gps_stop_clusters WHERE cnr_id=0"))
check("HOT low-support toggle count", hk["low_support"], sum(x["low"] for x in rz.values()))
check("HOT amenity toggle count", hk["amenity_adjacent"], sum(x["amenity"] is not None for x in rz.values()))
check("HOT Stops clustered", hk["stops"], sum(x["stops"] for x in rz.values()))
check("HOT Top score (re-scored on ZONAL stops)", hk["top_score"], max(x["score"] for x in rz.values()), 0.01)
check("HOT queue rows (default filters)", len(hl["items"]), sum(1 for x in rz.values() if not x["low"] and x["amenity"] is None))
api_rows = {x["id"]: x for x in hl["items"]}
check("HOT queue rows whose score/stops/vehicles/carriers = re-derivation",
      sum(1 for cid, x in api_rows.items()
          if (abs(float(x["d_score"]) - rz[cid]["score"]) <= 0.01, x["i_stops"], x["i_vehicles"], x["i_carriers"])
          == (True, rz[cid]["stops"], rz[cid]["vehicles"], rz[cid]["carriers"])), len(api_rows))
it = hl["items"][0]
comp = it["s_components"]
check("HOT top row components sum = score", round(sum(comp[x] for x in ("carriers", "vehicles", "isolation", "dwell", "night")), 2),
      float(it["d_score"]), 0.02, sql_text="n/a (API components vs API score)")
cm = sql("""SELECT c.id, c.i_carriers, COUNT(DISTINCT LOWER(TRIM(e.s_trans_name))) cr
            FROM gps_stop_clusters c JOIN gps_stop_cluster_members m ON m.cluster_id=c.id
            JOIN gps_stop_events e ON e.id=m.stop_event_id WHERE c.cnr_id=0 GROUP BY c.id""")
print("   stored (not served) i_carriers still one too high in", sum(1 for x in cm if x["i_carriers"] != x["cr"]), "of", len(cm), "places (F-05)")
hd = api(f"/hotspots/{it['id']}")
check("HOT evidence: members = Stops tile", len(hd["members"]), hd["cluster"]["i_stops"])
check("HOT evidence: hour strip sum = Stops", sum(hd["hour_profile"]), hd["cluster"]["i_stops"])
check("HOT evidence: carrier mix sum = Stops", sum(x["stops"] for x in hd["carrier_mix"]), hd["cluster"]["i_stops"])
check("HOT evidence: night share = members 22-04h / stops",
      round(sum(n for h, n in enumerate(hd["hour_profile"]) if h < 5 or h >= 22) / hd["cluster"]["i_stops"], 4),
      float(hd["cluster"]["d_night_share"]), 0.0001)
hs_ = api("/hotspots/status")
cs = sql("""SELECT COUNT(*) stops, COUNT(DISTINCT i_trip_no) trips, COUNT(DISTINCT s_asset_id) veh,
                   COUNT(DISTINCT s_trans_name) car, MIN(dt_start) a, MAX(dt_start) b FROM gps_stop_events""")[0]
check("HOT Stop corpus", hs_["corpus"]["stops"], cs["stops"])
check("HOT support line trips/vehicles/carriers", (hs_["corpus"]["trips"], hs_["corpus"]["vehicles"], hs_["corpus"]["carriers"]),
      (cs["trips"], cs["veh"], cs["car"]))
check("HOT window last stop", str(hs_["corpus"]["last_stop"]).replace("T", " "), str(cs["b"]))
check("HOT last built", str(hs_["clusters"]["last_built"]).replace("T", " "),
      str(one("SELECT MAX(dt_refreshed) FROM gps_stop_clusters WHERE cnr_id=0")))
check("HOT trips extracted", hs_["trips_extracted"], one("SELECT COUNT(*) FROM gps_stop_extract_log"))
check("HOT trips pending", hs_["trips_pending"], one(
    """SELECT COUNT(*) FROM tta_trips t LEFT JOIN gps_stop_extract_log l ON l.i_trip_no=t.i_trip_no
       WHERE t.i_gps_ping_count > 0 AND (l.i_trip_no IS NULL OR t.i_gps_ping_count > l.i_ping_count)"""))
print("   of those, trips with pings still held:", one(
    """SELECT COUNT(*) FROM tta_trips t LEFT JOIN gps_stop_extract_log l ON l.i_trip_no=t.i_trip_no
       WHERE t.i_gps_ping_count > 0 AND (l.i_trip_no IS NULL OR t.i_gps_ping_count > l.i_ping_count)
         AND EXISTS (SELECT 1 FROM tta_trip_gps g WHERE g.i_trip_no=t.i_trip_no)"""))
check("HOT scoped 540 clusters", api("/hotspots", consignor_id=540)["kpis"]["clusters"],
      one("SELECT COUNT(DISTINCT c.id) FROM gps_stop_clusters c JOIN gps_stop_cluster_members m ON m.cluster_id=c.id JOIN gps_stop_events e ON e.id=m.stop_event_id JOIN tta_trips t ON t.i_trip_no=e.i_trip_no WHERE c.cnr_id=540 AND t.s_trip_scope='ZONAL'"))

# ============================================== Plant delay (trip 30009783)
pd = api("/tta/trips/30009783/plant-delay", insights="false")
pk = pd["kpis"]
w0, w1 = pd["window"]["from_ts"].replace("T", " "), pd["window"]["to_ts"].replace("T", " ")
check("PD origin window from = first ping", w0, str(one("SELECT MIN(dt_message) FROM tta_trip_gps WHERE i_trip_no=30009783")))
gw = sql("""SELECT COUNT(*) n,
                   SUM(CASE WHEN is_moving=1 THEN gap END) mv, SUM(CASE WHEN is_moving=0 THEN gap END) sp
            FROM (SELECT dt_message, is_moving,
                         LEAST(COALESCE(TIMESTAMPDIFF(SECOND, LAG(dt_message) OVER (ORDER BY dt_message), dt_message), 0)/60, 15) gap
                  FROM tta_trip_gps WHERE i_trip_no=30009783) x WHERE dt_message <= %s""", (w1,))[0]
check("PD Origin window (min)", pk["origin_window_min"],
      round((one("SELECT TIMESTAMPDIFF(SECOND, %s, %s)", (w0, w1))) / 60))
check("PD pings in window", pk["pings"], gw["n"])
check("PD moving min", pk["moving_min"], round(float(gw["mv"])), 1)
check("PD stopped min", pk["stopped_min"], round(float(gw["sp"])), 1)
check("PD Non-driving = window - moving", pk["idle_min"], pk["origin_window_min"] - round(float(gw["mv"])), 1)
check("PD vs benchmark", pk["excess_over_benchmark_min"], pk["idle_min"] - 240)
check("PD declared plant vivo", pd["declared"]["plant_vivo_min"],
      one("SELECT i_plant_vivo_min FROM tta_trip_metrics WHERE i_trip_no=30009783"))
dr_ = pd["delay_reason"]
check("PD primary delay reason share = top station dwell / idle", dr_["share_of_idle_pct"],
      round(100 * pd["stations"][0]["dwell_min"] / pk["idle_min"]), 0.5,
      api_call="/tta/trips/30009783/plant-delay?insights=false", sql_text="n/a (API internal)")
check("PD leaderboard = named runs with dwell >= 3 min", len(pd["stations"]),
      sum(1 for x in pd["all_stations"] if x["waypoint"] != "—" and x["dwell_min"] >= 3),
      api_call="/tta/trips/30009783/plant-delay?insights=false", sql_text="n/a (API internal)")
check("PD leaderboard rows = drill trip.plant_stations rows", len(pd["stations"]),
      api("/drilldown/trip.plant_stations", subject_type="trip", subject_id=30009783, limit=200)["total"],
      sql_text="n/a (tile vs drill)")
inside = api("/drilldown/trip.plant_inside", subject_type="trip", subject_id=30009783, limit=200)
outside = api("/drilldown/trip.plant_outside", subject_type="trip", subject_id=30009783, limit=200)
di = sum(float(x["dwell_min"]) for x in inside["rows"])
do = sum(float(x["dwell_min"]) for x in outside["rows"])
# Tile now splits by category like the drill (FIXED); the stale cache kept the
# distance split until the cache signature was versioned (FIXED, restart needed).
# Residual: tile sums all 80 station runs, drill lists the 17 significant ones.
check("PD Inside plant tile vs category drill (FIXED; stale cache until restart)", pk["in_plant_dwell_min"], di, 10, api_call="/tta/trips/30009783/plant-delay?insights=false vs /drilldown/trip.plant_inside?subject_type=trip&subject_id=30009783&limit=200", sql_text="n/a (tile vs drill rows summed)")
check("PD At yards tile vs category drill (FIXED; stale cache until restart; residual = sub-3-min runs)", pk["yard_dwell_min"], do, 30, api_call="/tta/trips/30009783/plant-delay?insights=false vs /drilldown/trip.plant_outside?subject_type=trip&subject_id=30009783&limit=200", sql_text="n/a (tile vs drill rows summed)")

# ================================================ Geofence KPIs (API only)
for cnr in (None, 540):
    gk = api("/geofences/kpis", consignor_id=cnr)
    # default is ZONAL only since 2026-10-13 (core/sql.py resolve_trip_scope)
    wc = "AND t.s_trip_scope='ZONAL'" + (" AND t.i_cnr_id=%s" % cnr if cnr else "")
    q = sql(f"""SELECT COUNT(*) m, COUNT(fm.i_origin_detention_min) ok_o,
                      ROUND(AVG(fm.i_origin_detention_min),1) od, SUM(fm.i_origin_detention_min>240) o240,
                      SUM(fm.i_origin_reentries>0) re, COUNT(fm.i_dest_arrival_lag_min) dl_n,
                      ROUND(AVG(fm.i_dest_arrival_lag_min),1) dl, ROUND(AVG(fm.i_dest_dwell_min),1) dd,
                      ROUND(AVG(fm.i_line_haul_min),1) lh, COUNT(fm.i_line_haul_min) lh_n,
                      ROUND(AVG(fm.i_start_drift_min),1) sd
               FROM tta_trip_fence_metrics fm JOIN tta_trips t ON t.i_trip_no=fm.i_trip_no
               WHERE fm.s_status IN ('ok','partial') {wc}""")[0]
    tot = one(f"SELECT COUNT(*) FROM tta_trips t WHERE 1=1 {wc}")
    tag = f"GEO[{cnr or 'all'}]"  # all-time, ZONAL
    check(f"{tag} trips_total", gk["trips_total"], tot)
    check(f"{tag} trips_measured", gk["trips_measured"], q["m"])
    check(f"{tag} coverage_pct", gk["coverage_pct"], round(100 * q["m"] / tot, 2), 0.01)
    if cnr:
        continue
    check(f"{tag} origin_detention_avg_min", gk["origin_detention_avg_min"], q["od"], 0.1)
    check(f"{tag} origin_detention_rate_pct", gk["origin_detention_rate_pct"], round(100 * q["o240"] / q["ok_o"], 2), 0.01)
    check(f"{tag} origin_reentry_rate_pct", gk["origin_reentry_rate_pct"], round(100 * q["re"] / q["m"], 2), 0.01)
    check(f"{tag} dest_arrival_lag_avg_min", gk["dest_arrival_lag_avg_min"], q["dl"], 0.1)
    check(f"{tag} dest_dwell_avg_min", gk["dest_dwell_avg_min"], q["dd"], 0.1)
    check(f"{tag} line_haul_avg_min", gk["line_haul_avg_min"], q["lh"], 0.1)
    check(f"{tag} start_drift_avg_min", gk["start_drift_avg_min"], q["sd"], 0.1)
    check(f"{tag} denominators", gk["denominators"],
          {"origin_detention": q["ok_o"], "dest_arrival_lag": q["dl_n"], "line_haul": q["lh_n"]})


# ============================================ date windows and trip scope
WINS = {"W1": ("2026-08-01", "2026-08-31"), "W2": ("2026-09-01", "2026-09-30")}
WIN_SQL = "t.dt_trip_start >= %s AND t.dt_trip_start < DATE_ADD(%s, INTERVAL 1 DAY)"

# --- Waypoint Analysis / GPS Network: no date dimension. The rollups carry only
# their build stamp, and the endpoints silently ignore the filter params.
check("ROLLUP date columns other than build stamps", 0,
      one("""SELECT COUNT(*) FROM information_schema.columns WHERE table_schema = DATABASE()
             AND table_name IN ('gps_network_kpi','gps_waypoint_agg','gps_state_agg','gps_grid_agg',
                                'gps_waypoint_hour_agg','tta_waypoint_stats')
             AND data_type IN ('date','datetime','timestamp')
             AND column_name NOT IN ('dt_refreshed','last_refreshed')"""),
      api_call="n/a (schema)")
for path, kw, key in (("/tta/analytics/waypoints", {"limit": 25}, "kpis"),
                      ("/tta/analytics/states", {}, "states"),
                      ("/tta/waypoints", {"page_size": 25}, "kpis")):
    base = api(path, **kw)[key]
    flt = api(path, **kw, date_from="2026-08-01", date_to="2026-08-31", trip_scope="LOCAL")[key]
    check(f"FILTER ignored: {path} with W1 + LOCAL returns the all-time body", flt == base, True,
          sql_text="n/a (same endpoint with and without date_from/date_to/trip_scope)")

# --- Pilferage Hotspots: places are the 30 Jul clusters; their member stops all
# sit on trips that departed 13-29 Jul (ZONAL), so Aug/Sep and LOCAL have none.
mm = sql("""SELECT MIN(t.dt_trip_start) a, MAX(t.dt_trip_start) b, SUM(t.s_trip_scope = 'LOCAL') loc
            FROM gps_stop_cluster_members m JOIN gps_stop_clusters c ON c.id = m.cluster_id
            JOIN gps_stop_events e ON e.id = m.stop_event_id JOIN tta_trips t ON t.i_trip_no = e.i_trip_no
            WHERE c.cnr_id = 0""")[0]
print("   member stops' trips departed", mm["a"], "..", mm["b"], "| LOCAL member stops:", mm["loc"])


for w, (a, b), sc in [("W1", WINS["W1"], "ZONAL"), ("W2", WINS["W2"], "ZONAL"), ("W2 LOCAL", WINS["W2"], "LOCAL"),
                      ("JUL control", ("2026-07-01", "2026-07-31"), "ZONAL")]:
    h = api("/hotspots", limit=500, date_from=a, date_to=b, trip_scope=None if sc == "ZONAL" else sc)
    r = rescore(sc, a, b)
    check(f"HOT[{w}] places (clusters)", h["kpis"]["clusters"], len(r))
    check(f"HOT[{w}] stops clustered", h["kpis"]["stops"], sum(x["stops"] for x in r.values()))
    check(f"HOT[{w}] low-support places", h["kpis"]["low_support"], sum(x["low"] for x in r.values()))
    check(f"HOT[{w}] queue rows / top score", (len(h["items"]), h["kpis"]["top_score"]),
          (sum(1 for x in r.values() if not x["low"] and x["amenity"] is None),
           max((x["score"] for x in r.values()), default=None)))
    if not r:
        print("   raw stops on those trips, none in a 30 Jul place:", one(
            "SELECT COUNT(*) FROM gps_stop_events e JOIN tta_trips t ON t.i_trip_no = e.i_trip_no WHERE "
            + WIN_SQL + " AND t.s_trip_scope = %s", (a, b, sc)))

# --- Geofence KPIs: default = ZONAL; LOCAL variant.


def geo_sql(a, b, sc):
    cond = WIN_SQL + " AND t.s_trip_scope = %s"
    args = (a, b, sc)
    q = sql(f"""SELECT COUNT(*) m, COUNT(fm.i_origin_detention_min) ok_o,
                       ROUND(AVG(fm.i_origin_detention_min),1) od, SUM(fm.i_origin_detention_min>240) o240,
                       SUM(fm.i_origin_reentries>0) re, COUNT(fm.i_dest_arrival_lag_min) dl_n,
                       ROUND(AVG(fm.i_dest_arrival_lag_min),1) dl, ROUND(AVG(fm.i_dest_dwell_min),1) dd,
                       ROUND(AVG(fm.i_line_haul_min),1) lh, COUNT(fm.i_line_haul_min) lh_n,
                       ROUND(AVG(fm.i_start_drift_min),1) sd
                FROM tta_trip_fence_metrics fm JOIN tta_trips t ON t.i_trip_no = fm.i_trip_no
                WHERE fm.s_status IN ('ok','partial') AND {cond}""", args)[0]
    q["tot"] = one(f"SELECT COUNT(*) FROM tta_trips t WHERE {cond}", args)
    return q


pct = lambda n, d: round(100 * float(n) / d, 2) if d else None  # noqa: E731
for w, (a, b), sc in [("W1", WINS["W1"], "ZONAL"), ("W2", WINS["W2"], "ZONAL"), ("W2 LOCAL", WINS["W2"], "LOCAL")]:
    gk = api("/geofences/kpis", date_from=a, date_to=b, trip_scope=None if sc == "ZONAL" else sc)
    q = geo_sql(a, b, sc)
    tag = f"GEO[{w}]"
    check(f"{tag} trips_total", gk["trips_total"], q["tot"])
    check(f"{tag} trips_measured", gk["trips_measured"], q["m"])
    check(f"{tag} coverage_pct", gk["coverage_pct"], pct(q["m"], q["tot"]), 0.01)
    check(f"{tag} origin_detention_avg_min", gk["origin_detention_avg_min"], q["od"], 0.1)
    check(f"{tag} origin_detention_rate_pct", gk["origin_detention_rate_pct"], pct(q["o240"] or 0, q["ok_o"]), 0.01)
    check(f"{tag} origin_reentry_rate_pct", gk["origin_reentry_rate_pct"], pct(q["re"] or 0, q["m"]), 0.01)
    check(f"{tag} dest_arrival_lag_avg_min", gk["dest_arrival_lag_avg_min"], q["dl"], 0.1)
    check(f"{tag} dest_dwell_avg_min", gk["dest_dwell_avg_min"], q["dd"], 0.1)
    check(f"{tag} line_haul_avg_min", gk["line_haul_avg_min"], q["lh"], 0.1)
    check(f"{tag} start_drift_avg_min", gk["start_drift_avg_min"], q["sd"], 0.1)
    check(f"{tag} denominators", gk["denominators"],
          {"origin_detention": q["ok_o"], "dest_arrival_lag": q["dl_n"], "line_haul": q["lh_n"]})

# --- tta_trip_fence_metrics is derived at sync from raw pings: re-derive a
# sample per window from tta_trip_gps with the service's own functions, nothing
# persisted (_persist stubbed out), and compare with the stored row.
from config.database import get_connection  # noqa: E402
import backend.app.services.geofence as _geo  # noqa: E402
_geo._persist = lambda *a, **k: None
FIELDS = ("s_status", "i_origin_detention_min", "i_origin_reentries", "i_start_drift_min",
          "i_dest_arrival_lag_min", "i_dest_dwell_min", "i_line_haul_min", "i_pings_used")
gconn = get_connection()
try:
    for w, (a, b), sc in [("W1", WINS["W1"], "ZONAL"), ("W2", WINS["W2"], "ZONAL"), ("W2 LOCAL", WINS["W2"], "LOCAL")]:
        rows = sql(f"""SELECT fm.* FROM tta_trip_fence_metrics fm JOIN tta_trips t ON t.i_trip_no = fm.i_trip_no
                       WHERE fm.s_status IN ('ok','partial') AND {WIN_SQL} AND t.s_trip_scope = '{sc}'
                         AND fm.dt_computed > (SELECT MAX(g.dt_message) FROM tta_trip_gps g WHERE g.i_trip_no = fm.i_trip_no)
                       ORDER BY CRC32(fm.i_trip_no) LIMIT 15""", (a, b))
        same = sum(all(_geo.derive_trip(gconn, r["i_trip_no"]).get(f) == r[f] for f in FIELDS) for r in rows)
        check(f"GEO[{w}] stored fence metrics re-derived from raw pings (sample)", same, len(rows),
              api_call="n/a (geofence.derive_trip in-process, persist disabled)")
finally:
    gconn.rollback()
    gconn.close()

done()
