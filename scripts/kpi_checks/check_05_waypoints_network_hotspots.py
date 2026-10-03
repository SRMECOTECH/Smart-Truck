"""KPI proof 05: Waypoint Analysis, GPS Network, Pilferage Hotspots, Geofence KPIs.

None of these pages takes a date filter, so every KPI is all-time.
The gps_* rollups, tta_waypoint_stats and gps_stop_clusters were built 30-31 Jul
2026 from pings that retention has since purged (oldest raw ping 2026-08-01), so
they cannot be recomputed from raw. What is proved for them: API == stored table,
and internal consistency between the rollups (sums vs headline cards, registry vs
network, distinct counts not summed). Things computed live from tta_trip_gps are
recomputed from raw.

KPI_SLOW=1 also runs the per-waypoint report (one full scan of tta_trip_gps,
~4 min, because s_wpnt1 has no index).
"""
import os
import sys
import json
import math
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _common import api, sql, one, check, done  # noqa: E402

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
check("WP registry rows disagreeing with gps_waypoint_agg (expect 0; RAMGARH stale)", int(r["bad"]), 0)
check("WP registry SUM(pings) vs network pings card",
      one("SELECT SUM(total_pings) FROM tta_waypoint_stats"),
      one("SELECT pings FROM gps_network_kpi WHERE cnr_id=0"))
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
hl = api("/hotspots", limit=500)
hk = hl["kpis"]
c = sql("""SELECT COUNT(*) n, SUM(b_low_support) ls, SUM(s_amenity_hint IS NOT NULL) am,
                  SUM(i_stops) st, MAX(d_score) top,
                  SUM(b_low_support=0 AND s_amenity_hint IS NULL) q
           FROM gps_stop_clusters WHERE cnr_id=0""")[0]
check("HOT Hotspots found (all clusters)", hk["clusters"], c["n"])
check("HOT low-support toggle count", hk["low_support"], c["ls"])
check("HOT amenity toggle count", hk["amenity_adjacent"], c["am"])
check("HOT Stops clustered", hk["stops"], c["st"])
check("HOT Stops clustered = member rows", hk["stops"],
      one("SELECT COUNT(*) FROM gps_stop_cluster_members m JOIN gps_stop_clusters c ON c.id=m.cluster_id WHERE c.cnr_id=0"))
check("HOT Top score", hk["top_score"], c["top"], 0.01)
check("HOT queue rows (default filters)", len(hl["items"]), c["q"])
it = hl["items"][0]
comp = it["s_components"]
check("HOT top row components sum = score", round(sum(comp[x] for x in ("carriers", "vehicles", "isolation", "dwell", "night")), 2),
      float(it["d_score"]), 0.02)
# re-derive the top score from the stored inputs (weights/refs from tta_hotspot_clusters.py)
sq = lambda v, ref: 0.0 if v <= 0 else min(1.0, math.log1p(v) / math.log1p(ref))  # noqa: E731
score = 100 * (0.30 * sq(it["i_carriers"], 10) + 0.20 * sq(it["i_vehicles"], 25)
               + 0.20 * min(1.0, (it["i_nearest_node_m"] or 0) / 10000)
               + 0.15 * math.exp(-((float(it["d_median_dwell_min"]) - 45) / 30) ** 2 / 2)) + comp["night"]
check("HOT top score re-derived (4 terms + stored night term)", round(score, 2), float(it["d_score"]), 0.05)
cm = sql("""SELECT c.id, c.i_stops, c.i_vehicles, c.i_carriers, c.i_trips,
                   COUNT(*) k, COUNT(DISTINCT e.s_asset_id) v, COUNT(DISTINCT e.s_trans_name) cr,
                   COUNT(DISTINCT e.i_trip_no) t
            FROM gps_stop_clusters c JOIN gps_stop_cluster_members m ON m.cluster_id=c.id
            JOIN gps_stop_events e ON e.id=m.stop_event_id WHERE c.cnr_id=0 GROUP BY c.id""")
check("HOT clusters whose stops/vehicles/trips = members", sum(1 for x in cm if (x["i_stops"], x["i_vehicles"], x["i_trips"]) == (x["k"], x["v"], x["t"])), len(cm))
check("HOT clusters whose carriers = distinct carriers of members (expect all; 10 count case variants twice)",
      sum(1 for x in cm if x["i_carriers"] == x["cr"]), len(cm))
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
      one("SELECT COUNT(*) FROM gps_stop_clusters WHERE cnr_id=540"))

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
inside = api("/drilldown/trip.plant_inside", subject_type="trip", subject_id=30009783, limit=200)
outside = api("/drilldown/trip.plant_outside", subject_type="trip", subject_id=30009783, limit=200)
di = sum(float(x["dwell_min"]) for x in inside["rows"])
do = sum(float(x["dwell_min"]) for x in outside["rows"])
# Tile now splits by category like the drill (FIXED); the stale cache kept the
# distance split until the cache signature was versioned (FIXED, restart needed).
# Residual: tile sums all 80 station runs, drill lists the 17 significant ones.
check("PD Inside plant tile vs category drill (FIXED; stale cache until restart)", pk["in_plant_dwell_min"], di, 10)
check("PD At yards tile vs category drill (FIXED; stale cache until restart; residual = sub-3-min runs)", pk["yard_dwell_min"], do, 30)

# ================================================ Geofence KPIs (API only)
for cnr in (None, 540):
    gk = api("/geofences/kpis", consignor_id=cnr)
    wc = "AND t.i_cnr_id=%s" % cnr if cnr else ""
    q = sql(f"""SELECT COUNT(*) m, COUNT(fm.i_origin_detention_min) ok_o,
                      ROUND(AVG(fm.i_origin_detention_min),1) od, SUM(fm.i_origin_detention_min>240) o240,
                      SUM(fm.i_origin_reentries>0) re, COUNT(fm.i_dest_arrival_lag_min) dl_n,
                      ROUND(AVG(fm.i_dest_arrival_lag_min),1) dl, ROUND(AVG(fm.i_dest_dwell_min),1) dd,
                      ROUND(AVG(fm.i_line_haul_min),1) lh, COUNT(fm.i_line_haul_min) lh_n,
                      ROUND(AVG(fm.i_start_drift_min),1) sd
               FROM tta_trip_fence_metrics fm JOIN tta_trips t ON t.i_trip_no=fm.i_trip_no
               WHERE fm.s_status IN ('ok','partial') {wc}""")[0]
    tot = one(f"SELECT COUNT(*) FROM tta_trips t WHERE 1=1 {wc}")
    tag = f"GEO[{cnr or 'all'}]"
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

done()
