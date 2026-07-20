"""
In-Plant / Pre-Dispatch Delay Analyzer
--------------------------------------
Reconstructs, purely from the GPS ping trail, *where and why* a truck
lost time in and around the origin plant before it got on the line-haul.

Why this exists (and why the declared metrics are not enough):
  The provider stamps a `dt_trip_start` (gate-out) and an `i_plant_vivo_min`
  ("vehicle-in/vehicle-out") figure. In the real data these hide the story.
  Trip 28844885 reads 37 h of "plant vivo", yet the GPS shows the truck
  cleared SLAG GATE in ~5 min and then sat *outside* the plant at
  DARCL YARD-PARDIH (a transporter yard ~10 km out) stopped for 11 h.
  The ping trail is the only source that tells you the delay was a yard
  wait, not loading — so we drive the whole analysis off GPS, not stamps.

Approach:
  1. Anchor the origin from the first few minutes of pings.
  2. Find the moment the truck leaves the origin region for good
     (last ping within `radius_km` of the anchor) — this is the true
     end of the pre-dispatch window, independent of the dispatch stamp.
  3. Consolidate the origin-window pings into station visits, rank by
     stopped time, and classify each (gate queue / weighbridge / yard
     wait / loading / plant floor).
  4. Name the bottleneck, attribute the delay reason, and quantify the
     excess against a turnaround benchmark.

The output is a plain dict, ready to be JSON-serialised by the API and
handed to the LLM insight layer (llm_insights.py).
"""

import logging
from math import radians, sin, cos, asin, sqrt

from backend.app.services.tta_analysis import _load_bundle, _fmt, _gps_stats

logger = logging.getLogger(__name__)

# --- Tunables ---
ORIGIN_ANCHOR_MIN = 10.0     # minutes of pings used to fix the origin anchor
DEFAULT_RADIUS_KM = 25.0     # "origin region" — covers plant + nearby yards
IN_PLANT_KM = 3.0            # within this of the anchor == physically in the plant
STATION_MIN_DWELL = 3.0      # ignore drive-through waypoints below this (minutes)
DEFAULT_BENCHMARK_MIN = 240.0  # expected in-plant turnaround (4 h) for excess calc


def _haversine_km(lat1, lng1, lat2, lng2):
    lat1, lng1, lat2, lng2 = map(radians, (lat1, lng1, lat2, lng2))
    dlat, dlng = lat2 - lat1, lng2 - lng1
    a = sin(dlat / 2) ** 2 + cos(lat1) * cos(lat2) * sin(dlng / 2) ** 2
    return 2 * asin(sqrt(a)) * 6371.0088


def _classify_station(waypoint: str | None, dist_km: float) -> tuple[str, str]:
    """Return (category, basis) from the waypoint name + distance."""
    w = (waypoint or "").upper()

    def has(*keys):
        return any(k in w for k in keys)

    if has("WEIGH", "WB", "KANTA", "DHARM"):
        return "Weighbridge", "weighbridge keyword"
    if has("PARKING", "YARD", "DARCL", "TRANSPORT NAGAR", "TPT NAGAR", "TRUCK"):
        return "Yard / parking wait", "parking/yard keyword"
    if has("GATE", "OUT POINT", "OUT PONT", "CHECK POST", "BARRIER"):
        return "Gate queue", "gate keyword"
    if has("DOCK", "BAY", "LOAD", "SHED", "WHARF", "SIDING", "WORKS", "PLANT"):
        return "Loading / plant floor", "loading keyword"
    if dist_km <= IN_PLANT_KM:
        return "Inside plant", f"within {IN_PLANT_KM:g} km of origin anchor"
    return "Standing / halt", "no station keyword"


def _origin_anchor(pings):
    """Median lat/lng over the first ORIGIN_ANCHOR_MIN of pings."""
    t0 = pings[0]["ts"]
    early = [p for p in pings
             if (p["ts"] - t0).total_seconds() / 60.0 <= ORIGIN_ANCHOR_MIN] or [pings[0]]
    lats = sorted(p["lat"] for p in early)
    lngs = sorted(p["lng"] for p in early)
    name_pool = [p["wpnt"] for p in early if p["wpnt"]]
    name = max(set(name_pool), key=name_pool.count) if name_pool else None
    return lats[len(lats) // 2], lngs[len(lngs) // 2], name


def _departure_index(pings, anchor_lat, anchor_lng, radius_km):
    """Index of the last ping still within `radius_km` of the anchor.

    Once a truck departs on the line-haul it does not return to the origin
    metro, so the last in-region ping marks the true end of the origin
    window — regardless of what the dispatch stamp says. Returns
    (index, left_origin). If the truck never leaves (e.g. local trip whose
    destination is the origin), the window is the whole trip.
    """
    last_in = 0
    ever_left = False
    for i, p in enumerate(pings):
        d = _haversine_km(anchor_lat, anchor_lng, p["lat"], p["lng"])
        p["_dist_km"] = d
        if d <= radius_km:
            last_in = i
        else:
            ever_left = True
    return last_in, ever_left


def _build_stations(origin_pings):
    """Consolidate consecutive same-waypoint pings into visit rows."""
    visits, cur = [], None
    for p in origin_pings:
        w = p["wpnt"] or "—"
        if cur is None or cur["waypoint"] != w:
            if cur:
                visits.append(cur)
            cur = {"waypoint": w, "arrive": p["ts"], "depart": p["ts"], "pings": 0,
                   "moving_min": 0.0, "stopped_min": 0.0, "dist_sum": 0.0}
        cur["depart"] = p["ts"]
        cur["pings"] += 1
        cur["dist_sum"] += p.get("_dist_km", 0.0)
        cur["moving_min" if p["moving"] else "stopped_min"] += p["gap_min"]
    if cur:
        visits.append(cur)

    stations = []
    for v in visits:
        dwell = (v["depart"] - v["arrive"]).total_seconds() / 60.0
        dist_km = round(v["dist_sum"] / v["pings"], 2) if v["pings"] else 0.0
        category, basis = _classify_station(v["waypoint"], dist_km)
        stations.append({
            "waypoint": v["waypoint"],
            "category": category,
            "category_basis": basis,
            "dist_from_origin_km": dist_km,
            "arrive": _fmt(v["arrive"]),
            "depart": _fmt(v["depart"]),
            "dwell_min": round(dwell, 0),
            "stopped_min": round(v["stopped_min"], 0),
            "moving_min": round(v["moving_min"], 0),
            "pings": v["pings"],
        })
    return stations


def build_plant_delay(conn, trip_no: int,
                      radius_km: float = DEFAULT_RADIUS_KM,
                      benchmark_min: float = DEFAULT_BENCHMARK_MIN) -> dict | None:
    """Full in-plant / pre-dispatch delay bundle for one trip. None if the
    trip does not exist; a `has_gps=False` bundle if it has no pings."""
    trip, metrics, pings = _load_bundle(conn, trip_no)
    if trip is None:
        return None

    route = f"{trip.get('s_org_node_name')} → {trip.get('s_dest_node_name')}"
    declared = {
        "plant_vivo_label": metrics.get("s_plant_vivo"),
        "plant_vivo_min": metrics.get("i_plant_vivo_min"),
        "detention_min": metrics.get("i_detention_min"),
        "dt_trip_start": _fmt(trip.get("dt_trip_start")),
        "dt_booking": _fmt(trip.get("dt_booking")),
    }
    base = {
        "trip_no": trip_no,
        "route": route,
        "origin": trip.get("s_org_node_name"),
        "vehicle": trip.get("s_asset_id"),
        "driver": trip.get("s_driver_name"),
        "transporter": trip.get("s_trans_name"),
        "declared": declared,
    }

    if not pings:
        return {**base, "has_gps": False,
                "note": "No GPS pings stored for this trip."}

    anchor_lat, anchor_lng, anchor_name = _origin_anchor(pings)
    dep_idx, left_origin = _departure_index(pings, anchor_lat, anchor_lng, radius_km)
    origin_pings = pings[:dep_idx + 1]

    stats = _gps_stats(origin_pings)
    stations = _build_stations(origin_pings)

    window_from = origin_pings[0]["ts"]
    window_to = origin_pings[-1]["ts"]
    window_min = round((window_to - window_from).total_seconds() / 60.0, 0)

    # Ping-covered movement accounting (gap-attributed, capped at 15 min/ping).
    moving_min = round(stats["moving_min"], 0)
    stopped_min = round(stats["stopped_min"], 0)
    # Wall-clock the device did NOT report through — during a long park the
    # tracker goes quiet, so this silent time is almost entirely standstill.
    silent_min = round(max(window_min - moving_min - stopped_min, 0), 0)
    # Best estimate of time NOT spent driving = the real "lost" time at origin.
    idle_min = round(window_min - moving_min, 0)

    # Split idle time by geography: physically in the plant vs. origin yards.
    # Use wall-clock dwell (time present), which survives device-silent gaps.
    in_plant_dwell = sum(s["dwell_min"] for s in stations
                         if s["dist_from_origin_km"] <= IN_PLANT_KM)
    yard_dwell = sum(s["dwell_min"] for s in stations
                     if s["dist_from_origin_km"] > IN_PLANT_KM)

    # Rank the stations that actually cost time — by wall-clock dwell, since
    # a long park with sparse pings has small stopped_min but large dwell.
    significant = [s for s in stations
                   if s["waypoint"] != "—" and s["dwell_min"] >= STATION_MIN_DWELL]
    significant.sort(key=lambda s: -s["dwell_min"])

    bottleneck = significant[0] if significant else None
    excess = round(idle_min - benchmark_min, 0)

    # Attribute the delay reason.
    if bottleneck:
        share = round(100 * bottleneck["dwell_min"] / idle_min, 0) if idle_min else 0
        delay_reason = {
            "primary": bottleneck["category"],
            "location": bottleneck["waypoint"],
            "dist_from_origin_km": bottleneck["dist_from_origin_km"],
            "dwell_min": bottleneck["dwell_min"],
            "confirmed_stopped_min": bottleneck["stopped_min"],
            "share_of_idle_pct": share,
            "evidence": (
                f"Truck was present {bottleneck['dwell_min']:.0f} min "
                f"({share:.0f}% of all non-driving time at origin) at "
                f"'{bottleneck['waypoint']}', {bottleneck['dist_from_origin_km']:.1f} km "
                f"from the plant anchor — classified '{bottleneck['category']}'. "
                f"Of that, {bottleneck['stopped_min']:.0f} min is GPS-confirmed "
                f"stationary (the rest is device-silent, presumed parked)."
            ),
            "contributors": [
                {"waypoint": s["waypoint"], "category": s["category"],
                 "dwell_min": s["dwell_min"], "stopped_min": s["stopped_min"],
                 "dist_from_origin_km": s["dist_from_origin_km"]}
                for s in significant[:5]
            ],
        }
    else:
        delay_reason = {
            "primary": "No significant standstill",
            "evidence": "No station accumulated notable stopped time in the origin window.",
            "contributors": [],
        }

    return {
        **base,
        "has_gps": True,
        "params": {
            "radius_km": radius_km,
            "in_plant_km": IN_PLANT_KM,
            "benchmark_min": benchmark_min,
            "station_min_dwell_min": STATION_MIN_DWELL,
        },
        "origin_anchor": {
            "lat": round(anchor_lat, 6), "lng": round(anchor_lng, 6),
            "name": anchor_name,
        },
        "window": {
            "from_ts": _fmt(window_from),
            "to_ts": _fmt(window_to),
            "total_min": window_min,
            "left_origin_region": left_origin,
            "method": (
                "GPS: first ping → last ping within "
                f"{radius_km:g} km of the origin anchor"
            ),
        },
        "kpis": {
            "origin_window_min": window_min,
            "idle_min": idle_min,
            "moving_min": moving_min,
            "stopped_min": stopped_min,
            "device_silent_min": silent_min,
            "utilization_pct": stats["utilization_pct"],
            "in_plant_dwell_min": round(in_plant_dwell, 0),
            "yard_dwell_min": round(yard_dwell, 0),
            "stations_visited": len(stations),
            "benchmark_min": benchmark_min,
            "excess_over_benchmark_min": excess,
            "pings": stats["pings"],
        },
        "delay_reason": delay_reason,
        "stations": significant,
        "all_stations": stations,
    }
