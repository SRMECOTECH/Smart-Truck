"""Suspicious stops (pilferage leads) and GPS going dark, for one lane.

A stop is a LEAD, never evidence of theft: there is no loss signal anywhere in
the data (no delivered-vs-invoiced quantity, no seal or fuel sensor — see
KPI_FEASIBILITY KPI 2 / B3). Every response says so.

The rule was set by measuring, then trying to refute each assumption
(2026-10-04, KPI 8 "Suspicious stops"):

* "Few vehicles stop here" means nothing unless many vehicles PASS here —
  candidate places had a median of 64 passing trips vs 601 for other long stops.
  So stopping is judged against traffic through the same spot.
* "No dhaba / pump nearby" cannot come from OpenStreetMap — it maps almost no
  dhabas on rural highways, so an empty result proves nothing. The feed's own
  named places (419 fuel/food/parking/toll/weighbridge points) are used, by true
  distance, not i_wpnt_mt (that is the node *behind* the truck).
* A ping silence while parked is the device's check-in interval (62% are exactly
  55-65 min; some devices 90 min; 11% of devices never check in). An outage is
  judged per device, and "GPS dark" is a carrier/vehicle pattern, not a place
  one: recurring dark places were gates and yards, and one carrier's devices
  produced half of all moving blackouts.
"""
import json
import logging
import re
from collections import Counter, defaultdict
from math import radians, cos

import numpy as np
import pandas as pd

from backend.app.services.tta_dashboard import _rnd
from backend.app.services.tta_hotspot_clusters import AMENITY_PATTERNS

logger = logging.getLogger(__name__)

CELL_DEG = 0.0025            # ~275 m grid for the place table
DENSIFY_DEG = 0.002          # trail points at most this far apart before gridding

# --- suspicious stop rule ---------------------------------------------------
# 30 min - 4 h: the pilferage signature centres on 30-60 min (KPI 2 design);
# first run with a 6 h cap let 5-6 h night sleeps through on long hauls.
SUSPECT_MIN_MIN, SUSPECT_MAX_MIN = 30, 240
# A night stay is not a lead (user rule): a stop starting 20:00-05:59 that runs
# 2 h or more is a driver sleeping, wherever it is.
NIGHT_HOURS = {20, 21, 22, 23, 0, 1, 2, 3, 4, 5}
NIGHT_STAY_MIN = 120
MIN_CARRIER_TRIPS = 5                        # a carrier needs this many trips before it is flagged
# Two trucks standing at the same lonely spot at the same time is the classic
# transfer pattern (found in the first real run: two SIDHU trucks, same minute,
# 210 min, 33 km from any pump). Another vehicle's stop within ~500 m that
# overlaps by this much marks the stop high priority.
MEET_RADIUS_DEG = 0.0045
MEET_OVERLAP_MIN = 15
ROUTE_FROM, ROUTE_TO = 0.10, 0.90            # not the first / last 10% of the trip
END_CLEAR_KM = 20                            # and not within 20 km of either end of the lane
MAX_STOP_VEHICLES = 2                        # at most 2 vehicles ever stopped within ~750 m
MIN_TRIPS_PASSING = 30                       # ...while 30+ trips drove past
UTILITY_CLEAR_M = 2000                       # no named fuel/food/parking/toll/weighbridge within 2 km

# --- GPS silences -------------------------------------------------------------
MOVING_JUMP_KM, MOVING_MIN_KMPH = 5.0, 10.0  # reappears 5 km+ away at 10 km/h+ implied
PARKED_JUMP_KM = 0.5
HEARTBEAT_FALLBACK_MIN = 180                 # outage threshold when a device's interval is unknown
HEARTBEAT_MIN_SHARE = 0.10                   # below this share at one interval = "no check-in"
CORROBORATE_KM = 30                          # a blackout this close to a suspicious stop backs it up
DARK_FLAG_RATIO = 2.0                        # carrier dark-trip rate this many times the lane's


def _cell(lat: float, lng: float) -> tuple[int, int]:
    return int(round(lat / CELL_DEG)), int(round(lng / CELL_DEG))


def _hav_m(lat1, lng1, lat2, lng2):
    lat1, lng1, lat2, lng2 = map(np.radians, (lat1, lng1, lat2, lng2))
    h = np.sin((lat2 - lat1) / 2) ** 2 + np.cos(lat1) * np.cos(lat2) * np.sin((lng2 - lng1) / 2) ** 2
    return 2 * 6371008.8 * np.arcsin(np.sqrt(h))


# ============================================================================
# Place grid (rebuilt in full; derived from durable tables only)
# ============================================================================

def refresh_place_grid(conn) -> dict:
    """Rebuild gps_place_grid from every line-haul trail and every stop event."""
    passing = Counter()
    with conn.cursor() as cur:
        cur.execute("SELECT j_polyline FROM tta_trip_route WHERE i_raw_pings > 0")
        for r in cur.fetchall():
            pts = json.loads(r["j_polyline"] or "[]")
            cells = set()
            for (a, b), (c, d) in zip(pts, pts[1:] or pts):
                steps = max(1, int(max(abs(c - a), abs(d - b)) / DENSIFY_DEG))
                for k in range(steps + 1):
                    cells.add(_cell(a + (c - a) * k / steps, b + (d - b) * k / steps))
            passing.update(cells)
        cur.execute("SELECT d_lat, d_long, s_asset_id FROM gps_stop_events")
        stops, vehicles = Counter(), defaultdict(set)
        for r in cur.fetchall():
            c = _cell(float(r["d_lat"]), float(r["d_long"]))
            stops[c] += 1
            if r["s_asset_id"]:
                vehicles[c].add(r["s_asset_id"])
    cells = set(passing) | set(stops)
    if not cells:
        return {"cells": 0, "note": "no trails or stops to build from"}
    rows = [(la, lo, passing.get((la, lo), 0), stops.get((la, lo), 0), len(vehicles.get((la, lo), ())),
             json.dumps(sorted(vehicles.get((la, lo), ()))[:3])) for la, lo in cells]
    with conn.cursor() as cur:
        cur.execute("DELETE FROM gps_place_grid")
        for i in range(0, len(rows), 5000):
            cur.executemany("""INSERT INTO gps_place_grid
                (i_lat_idx, i_lng_idx, i_trips_passing, i_stops, i_stop_vehicles, s_stop_vehicles)
                VALUES (%s,%s,%s,%s,%s,%s)""", rows[i:i + 5000])
    conn.commit()
    return {"cells": len(rows), "cells_passed": len(passing), "cells_with_stops": len(stops)}


def _grid_around(conn, cells: set) -> dict:
    """Grid rows for the 3x3 neighbourhoods of the given cells."""
    want = {(a + i, b + j) for a, b in cells for i in (-1, 0, 1) for j in (-1, 0, 1)}
    if not want:
        return {}
    out, lat_rng = {}, sorted({a for a, _ in want})
    with conn.cursor() as cur:
        for i in range(0, len(lat_rng), 400):
            chunk = lat_rng[i:i + 400]
            ph = ",".join(["%s"] * len(chunk))
            cur.execute(f"""SELECT i_lat_idx, i_lng_idx, i_trips_passing, i_stop_vehicles, s_stop_vehicles
                            FROM gps_place_grid WHERE i_lat_idx IN ({ph})""", chunk)
            for r in cur.fetchall():
                k = (r["i_lat_idx"], r["i_lng_idx"])
                if k in want:
                    out[k] = r
    return out


def _utility_points(conn) -> pd.DataFrame:
    """Feed-named places that are fuel / food / parking / toll / weighbridge."""
    rx = [(kind, re.compile(p, re.I)) for kind, p in AMENITY_PATTERNS]
    with conn.cursor() as cur:
        cur.execute("SELECT s_wpnt, d_lat, d_long FROM tta_waypoints WHERE d_lat IS NOT NULL")
        rows = []
        for r in cur.fetchall():
            kind = next((k for k, x in rx if x.search(r["s_wpnt"] or "")), None)
            if kind:
                rows.append({"name": r["s_wpnt"], "kind": kind, "lat": float(r["d_lat"]), "lng": float(r["d_long"])})
    return pd.DataFrame(rows, columns=["name", "kind", "lat", "lng"])


# ============================================================================
# Suspicious stops
# ============================================================================

def _carrier_rates(win: pd.DataFrame, s: pd.DataFrame) -> tuple[float, list[dict]]:
    """Per carrier: suspicious stops per 100 trips with GPS, vs the lane. Every
    carrier with GPS trips is listed, with 0 when none of its stops qualified."""
    gps_trips = win[win["has_stop_data"] & win["ata_dt"].notna()]
    lane_rate = 100 * len(s) / max(len(gps_trips), 1)
    by_carrier = []
    for name, g in gps_trips.groupby("transporter"):
        mine = s[s["transporter"] == name] if len(s) else s
        n = int(len(mine))
        rate = 100 * n / len(g)
        by_carrier.append({"name": name, "trips": int(len(g)), "suspicious": n,
                           "per_100_trips": _rnd(rate, 1),
                           "vehicles": int(mine["s_asset_id"].nunique()) if n else 0,
                           "index": _rnd(rate / lane_rate, 2) if lane_rate else None,
                           # too few trips for a rate to mean anything: listed, never flagged
                           "enough_trips": bool(len(g) >= MIN_CARRIER_TRIPS)})
    by_carrier.sort(key=lambda r: -(r["per_100_trips"] or 0))
    return lane_rate, by_carrier


def suspicious_stops(conn, halts: pd.DataFrame, win: pd.DataFrame, origin_pt, dest_pt,
                     route_km: pd.Series, outages: pd.DataFrame, cnr_id: int | None = None) -> dict:
    """Apply the suspicious-stop rule to a lane's line-haul halts.

    halts: classify_halts() output (in-haul only), with d_lat/d_long/d_duration_min,
    dt_start, s_asset_id, transporter, i_trip_no, halt_type.
    """
    rules = {"min_minutes": SUSPECT_MIN_MIN, "max_minutes": SUSPECT_MAX_MIN,
             "night_stay_min": NIGHT_STAY_MIN, "min_carrier_trips": MIN_CARRIER_TRIPS,
             "route_from": ROUTE_FROM, "route_to": ROUTE_TO, "end_clear_km": END_CLEAR_KM,
             "max_stop_vehicles": MAX_STOP_VEHICLES, "min_trips_passing": MIN_TRIPS_PASSING,
             "utility_clear_m": UTILITY_CLEAR_M}
    empty = {"rules": rules, "checked": 0, "funnel": [], "stops": [], "by_carrier": []}
    if halts is None or halts.empty:
        return empty
    s = halts.copy()
    funnel = [("Halts between dispatch and arrival", len(s))]

    s = s[(s["d_duration_min"] >= SUSPECT_MIN_MIN) & (s["d_duration_min"] <= SUSPECT_MAX_MIN)]
    funnel.append((f"…lasting {SUSPECT_MIN_MIN} min to {SUSPECT_MAX_MIN // 60} h", len(s)))
    night_stay = s["dt_start"].dt.hour.isin(NIGHT_HOURS) & (s["d_duration_min"] >= NIGHT_STAY_MIN)
    s = s[~night_stay]
    funnel.append((f"…that are not a night stay ({NIGHT_STAY_MIN // 60} h+ starting 20:00–05:59)", len(s)))

    # position along the trip by time (share of dispatch -> arrival elapsed when the
    # stop began): every halt has it, unlike a km position on a sparse trail
    s = s[(s["progress_pct"] >= 100 * ROUTE_FROM) & (s["progress_pct"] <= 100 * ROUTE_TO)]
    for pt in (origin_pt, dest_pt):
        if pt is not None:
            s = s[_hav_m(s["d_lat"], s["d_long"], pt[0], pt[1]) > END_CLEAR_KM * 1000]
    funnel.append((f"…in the middle of the trip, {END_CLEAR_KM} km+ from either end", len(s)))
    if s.empty:
        # nothing qualified: still list every carrier, at zero (a blank table read as "no data")
        lane_rate, by_carrier = _carrier_rates(win, s)
        return {**empty, "checked": funnel[0][1], "funnel": _funnel(funnel),
                "lane_per_100_trips": _rnd(lane_rate, 1), "by_carrier": by_carrier}

    # traffic vs stopping, from the all-traffic place grid
    s["cell"] = [_cell(a, b) for a, b in zip(s["d_lat"], s["d_long"])]
    grid = _grid_around(conn, set(s["cell"]))
    passing, vehicles = [], []
    for a, b in s["cell"]:
        nb = [grid.get((a + i, b + j)) for i in (-1, 0, 1) for j in (-1, 0, 1)]
        nb = [g for g in nb if g]
        # passing trips: the busiest cell of the 3x3 (a lower bound on the union)
        passing.append(max((g["i_trips_passing"] for g in nb), default=0))
        vs, many = set(), False
        for g in nb:
            if g["i_stop_vehicles"] > 3:
                many = True
            vs |= set(json.loads(g["s_stop_vehicles"] or "[]"))
        vehicles.append(99 if many else len(vs))
    s["trips_passing"], s["stop_vehicles"] = passing, vehicles
    s = s[s["trips_passing"] >= MIN_TRIPS_PASSING]
    funnel.append((f"…on a road {MIN_TRIPS_PASSING}+ trips drive past", len(s)))
    s = s[s["stop_vehicles"] <= MAX_STOP_VEHICLES]
    funnel.append((f"…where at most {MAX_STOP_VEHICLES} vehicles have ever stopped", len(s)))

    # the same vehicle back at its own spot is a home / known stop, not a lead
    if len(s):
        same = s.groupby(["cell", "s_asset_id"])["i_trip_no"].transform("nunique")
        s = s[same < 2]
    funnel.append(("…and not the same truck returning to a spot it used before", len(s)))

    util = _utility_points(conn)
    if len(s) and len(util):
        d = _hav_m(s["d_lat"].values[:, None], s["d_long"].values[:, None],
                   util["lat"].values[None, :], util["lng"].values[None, :])
        nearest = d.argmin(axis=1)
        s["utility_m"] = d.min(axis=1)
        s["utility_name"] = util["name"].values[nearest]
        s["utility_kind"] = util["kind"].values[nearest]
        s = s[s["utility_m"] > UTILITY_CLEAR_M]
    elif len(s):
        s["utility_m"], s["utility_name"], s["utility_kind"] = np.nan, None, None
    funnel.append((f"…with no named fuel, food, parking, toll or weighbridge point within {UTILITY_CLEAR_M // 1000} km", len(s)))

    # corroboration 1: another truck stood at the same spot at the same time
    s["met_vehicles"] = [_met_vehicles(conn, r, cnr_id) for r in s.itertuples()] if len(s) else []

    # corroboration 2: the same trip's GPS went dark nearby (a moving blackout or
    # a parked outage longer than the device's own check-in interval)
    s["gps_dark_nearby"] = False
    if len(s) and outages is not None and len(outages):
        o = outages[outages["kind"].isin(["moving_blackout", "parked_outage"])]
        for idx, r in s.iterrows():
            t = o[o["i_trip_no"] == r["i_trip_no"]]
            if len(t) and (_hav_m(t["lat"], t["lng"], r["d_lat"], r["d_long"]) <= CORROBORATE_KM * 1000).any():
                s.at[idx, "gps_dark_nearby"] = True

    stops = [{
        "trip_id": int(r.i_trip_no), "vehicle": r.s_asset_id, "transporter": r.transporter,
        "start": r.dt_start.strftime("%Y-%m-%d %H:%M"), "minutes": _rnd(r.d_duration_min, 0),
        "end": r.dt_end.strftime("%Y-%m-%d %H:%M") if pd.notna(r.dt_end) else None,
        # how the stop itself was measured: GPS points inside it, how tightly they
        # sit together, the longest silence inside it, and the feed's nearest place
        "gps_points": int(r.i_ping_count) if pd.notna(r.i_ping_count) else None,
        "spread_m": int(r.i_spread_m) if pd.notna(r.i_spread_m) else None,
        "longest_silence_min": _rnd(r.d_max_gap_min, 0) if pd.notna(r.d_max_gap_min) else None,
        "feed_place": r.s_wpnt, "feed_place_m": int(r.i_wpnt_mt) if pd.notna(r.i_wpnt_mt) else None,
        "hour": int(r.dt_start.hour), "lat": _rnd(r.d_lat, 5), "lng": _rnd(r.d_long, 5),
        "progress_pct": None if pd.isna(r.progress_pct) else int(r.progress_pct),
        "trips_passing": int(r.trips_passing), "stop_vehicles": int(r.stop_vehicles),
        "nearest_utility": r.utility_name, "nearest_utility_kind": r.utility_kind,
        "nearest_utility_km": _rnd(r.utility_m / 1000, 1) if pd.notna(r.utility_m) else None,
        "gps_dark_nearby": bool(r.gps_dark_nearby),
        "met_vehicles": r.met_vehicles,
        "met_once": bool(r.met_once_), "convoy": bool(r.convoy_),
        "priority": "high" if (r.gps_dark_nearby or r.met_once_) else "review",
    } for r in s.assign(met_once_=s["met_vehicles"].map(lambda m: any(not x["convoy"] for x in m)),
                        convoy_=s["met_vehicles"].map(lambda m: any(x["convoy"] for x in m)))
                .assign(_hi=lambda d: d["gps_dark_nearby"] | d["met_once_"])
                .sort_values(["_hi", "d_duration_min"], ascending=[False, False]).itertuples()]

    lane_rate, by_carrier = _carrier_rates(win, s)
    return {"rules": rules, "checked": funnel[0][1], "funnel": _funnel(funnel), "stops": stops,
            "lane_per_100_trips": _rnd(lane_rate, 1), "by_carrier": by_carrier,
            "disclaimer": "A lead to investigate, not evidence of theft: the data has no "
                          "delivered-vs-invoiced quantity, seal, or fuel reading to confirm a loss."}


CONVOY_MIN_TOGETHER = 2     # stopped together this often on one trip = travelling as a convoy


def _met_vehicles(conn, r, cnr_id: int | None = None) -> list[dict]:
    """Other vehicles whose stop overlapped this one by MEET_OVERLAP_MIN+ within
    ~500 m (any trip, any lane; only the viewer's consignor when `cnr_id` is set,
    since each meeting names the other truck, its carrier and its trip).

    `together` counts how many separate times the pair stood together during
    this trip (dispatch -> arrival). Two trucks of one carrier often drive as a
    convoy and stop together everywhere — measured on the first run: the same
    SIDHU pair co-stopped twice in one day at two lonely spots. A convoy is shown
    but is not a lead on its own; a single meeting at a lonely spot is."""
    if conn is None:
        return []
    end = r.dt_start + pd.Timedelta(minutes=float(r.d_duration_min))
    with conn.cursor() as cur:
        cur.execute("""SELECT s_asset_id, s_trans_name, MIN(i_trip_no) AS trip_no, MIN(dt_start) AS dt_start,
                              MAX(dt_end) AS dt_end, MIN(d_lat) AS d_lat, MIN(d_long) AS d_long
                       FROM gps_stop_events
                       WHERE d_lat BETWEEN %s AND %s AND d_long BETWEEN %s AND %s
                         AND s_asset_id <> %s
                         AND TIMESTAMPDIFF(MINUTE, GREATEST(dt_start, %s), LEAST(dt_end, %s)) >= %s
                         AND (%s IS NULL OR cnr_id = %s)
                       GROUP BY s_asset_id, s_trans_name""",
                    (r.d_lat - MEET_RADIUS_DEG, r.d_lat + MEET_RADIUS_DEG,
                     r.d_long - MEET_RADIUS_DEG, r.d_long + MEET_RADIUS_DEG,
                     r.s_asset_id or "", r.dt_start.floor("s").to_pydatetime(),
                     end.floor("s").to_pydatetime(), MEET_OVERLAP_MIN, cnr_id, cnr_id))
        met = cur.fetchall()
        out = []
        for m in met:
            # how many of this vehicle's stops on this trip overlapped one of the other's, nearby
            cur.execute("""SELECT COUNT(*) AS n FROM gps_stop_events a
                           JOIN gps_stop_events b
                             ON b.s_asset_id = %s
                            AND ABS(a.d_lat - b.d_lat) <= %s AND ABS(a.d_long - b.d_long) <= %s
                            AND TIMESTAMPDIFF(MINUTE, GREATEST(a.dt_start, b.dt_start), LEAST(a.dt_end, b.dt_end)) >= %s
                           WHERE a.i_trip_no = %s AND a.dt_start BETWEEN %s AND %s""",
                        (m["s_asset_id"], MEET_RADIUS_DEG, MEET_RADIUS_DEG, MEET_OVERLAP_MIN,
                         int(r.i_trip_no), r.dept_dt.floor("s").to_pydatetime(), r.ata_dt.floor("s").to_pydatetime()))
            together = int(cur.fetchone()["n"])
            out.append({"vehicle": m["s_asset_id"], "transporter": m["s_trans_name"], "together": together,
                        "convoy": together >= CONVOY_MIN_TOGETHER,
                        # the other truck's own stop, so the meeting can be checked
                        "trip_id": int(m["trip_no"]),
                        "start": m["dt_start"].strftime("%Y-%m-%d %H:%M"),
                        "end": m["dt_end"].strftime("%Y-%m-%d %H:%M"),
                        "lat": _rnd(m["d_lat"], 5), "lng": _rnd(m["d_long"], 5)})
    return out


def _funnel(steps) -> list[dict]:
    return [{"step": label, "remaining": int(n)} for label, n in steps]


# ============================================================================
# GPS silences -> outages, per device
# ============================================================================

def load_silences(conn, trip_ids) -> pd.DataFrame:
    from backend.app.services.route_insights import _chunked
    rows = _chunked(conn, """SELECT i_trip_no, s_asset_id, s_device_id, s_trans_name, dt_from, dt_to,
                                    d_minutes, d_lat_from, d_lng_from, d_lat_to, d_lng_to,
                                    d_jump_km, b_moving_before
                             FROM gps_silence_events WHERE i_trip_no IN ({ph})""", trip_ids)
    df = pd.DataFrame(rows)
    if df.empty:
        return df
    for c in ("d_minutes", "d_lat_from", "d_lng_from", "d_lat_to", "d_lng_to", "d_jump_km"):
        df[c] = df[c].astype(float)
    df["dt_from"] = pd.to_datetime(df["dt_from"])
    df["dt_to"] = pd.to_datetime(df["dt_to"])
    return df


def device_heartbeats(sil: pd.DataFrame) -> dict:
    """Each device's parked check-in interval: the most common parked silence
    length (5-min buckets, 30-240 min), or None when no interval holds even
    HEARTBEAT_MIN_SHARE of its parked silences (a device that never checks in)."""
    parked = sil[sil["d_jump_km"] <= PARKED_JUMP_KM]
    out = {}
    for dev, g in parked.groupby("s_device_id"):
        b = (g["d_minutes"].clip(upper=240) / 5).round() * 5
        b = b[(b >= 30) & (b <= 240)]
        if len(b) < 3:
            out[dev] = "unknown"
            continue
        top, share = b.value_counts().index[0], b.value_counts(normalize=True).iloc[0]
        out[dev] = float(top) if share >= HEARTBEAT_MIN_SHARE else None
    return out


def classify_silences(sil: pd.DataFrame, win: pd.DataFrame) -> pd.DataFrame:
    """Label line-haul silences: moving_blackout | parked_outage | check_in | no_check_in_device.
    Only the first two are 'GPS went dark'."""
    if sil.empty:
        return sil
    t = win.set_index("trip_id")[["dept_dt", "ata_dt", "transporter"]]
    s = sil.join(t, on="i_trip_no", how="inner")
    s = s[s["ata_dt"].notna() & (s["dt_from"] >= s["dept_dt"]) & (s["dt_from"] <= s["ata_dt"])].copy()
    if s.empty:
        return s
    beats = device_heartbeats(sil)
    kmph = s["d_jump_km"] / (s["d_minutes"] / 60)
    kinds, intervals = [], []
    for r, v in zip(s.itertuples(), kmph):
        beat = beats.get(r.s_device_id, "unknown")
        intervals.append(beat if isinstance(beat, float) else None)
        if r.d_jump_km > MOVING_JUMP_KM and v >= MOVING_MIN_KMPH:
            kinds.append("moving_blackout")
        elif r.d_jump_km <= PARKED_JUMP_KM:
            if beat is None:
                kinds.append("no_check_in_device")
            else:
                limit = 2 * beat if isinstance(beat, float) else HEARTBEAT_FALLBACK_MIN
                kinds.append("parked_outage" if r.d_minutes > limit else "check_in")
        else:
            kinds.append("check_in")      # short hop or crawl: not judged
    s["kind"] = kinds
    s["device_interval_min"] = intervals
    s["implied_kmph"] = kmph
    s["lat"], s["lng"] = s["d_lat_from"], s["d_lng_from"]
    return s


def gps_dark_section(outages: pd.DataFrame, win: pd.DataFrame, origin_pt=None, dest_pt=None) -> dict:
    """GPS going dark, by carrier and vehicle (dark-trip rate vs the lane).

    Each event says WHERE it happened. A truck parked at the plant or yard with
    its device off (seen on the first run: 9-17 h silences inside the Jamshedpur
    yard) is a device / yard matter, not something on the road, so parked
    silences within END_CLEAR_KM of either end are listed but do not count
    toward a carrier's rate or flag. Vanishing while moving counts anywhere."""
    gps_trips = win[win["has_stop_data"] & win["ata_dt"].notna()]
    rules = {"moving_jump_km": MOVING_JUMP_KM, "moving_min_kmph": MOVING_MIN_KMPH,
             "fallback_minutes": HEARTBEAT_FALLBACK_MIN, "flag_ratio": DARK_FLAG_RATIO}
    if outages is None or outages.empty or gps_trips.empty:
        return {"rules": rules, "trips": int(len(gps_trips)), "dark_trips": 0, "lane_dark_pct": None,
                "by_carrier": [], "by_vehicle": [], "events": [], "no_check_in_devices": 0}
    dark = outages[outages["kind"].isin(["moving_blackout", "parked_outage"])].copy()
    far = pd.Series(np.inf, index=dark.index)
    where = pd.Series("En route", index=dark.index)
    for pt, label in ((origin_pt, "Near the start"), (dest_pt, "Near the destination")):
        if pt is None or dark.empty:
            continue
        d_km = _hav_m(dark["d_lat_from"], dark["d_lng_from"], pt[0], pt[1]) / 1000
        near = (d_km <= END_CLEAR_KM) & (d_km < far)
        where[near] = label
        far = np.minimum(far, d_km)
    dark["where"] = where
    dark["end_km"] = far
    counted = dark[(dark["kind"] == "moving_blackout") | (dark["where"] == "En route")]
    dark_trips = set(counted["i_trip_no"])
    lane_pct = 100 * len(dark_trips & set(gps_trips["trip_id"])) / len(gps_trips)
    by_carrier = []
    for name, g in gps_trips.groupby("transporter"):
        d = g["trip_id"].isin(dark_trips)
        pct = 100 * d.mean()
        by_carrier.append({"name": name, "trips": int(len(g)), "dark_trips": int(d.sum()),
                           "dark_pct": _rnd(pct, 1),
                           "moving_blackouts": int(((counted["transporter"] == name) & (counted["kind"] == "moving_blackout")).sum()),
                           "parked_outages": int(((counted["transporter"] == name) & (counted["kind"] == "parked_outage")).sum()),
                           "parked_at_ends": int(((dark["transporter"] == name) & (dark["kind"] == "parked_outage")
                                                  & (dark["where"] != "En route")).sum()),
                           "flag": bool(lane_pct and pct >= DARK_FLAG_RATIO * lane_pct and d.sum() >= 2)})
    by_carrier.sort(key=lambda r: -(r["dark_pct"] or 0))
    by_vehicle = (counted.groupby(["s_asset_id", "transporter"])["i_trip_no"].nunique()
                      .reset_index(name="dark_trips").sort_values("dark_trips", ascending=False).head(15))
    # every dark event with both ends of the silence: last GPS point before it and
    # first point after it — the raw facts anyone can check against the GPS feed
    events = [{"trip_id": int(r.i_trip_no), "vehicle": r.s_asset_id, "transporter": r.transporter,
               "device": r.s_device_id, "kind": r.kind,
               "from": r.dt_from.strftime("%Y-%m-%d %H:%M:%S"), "to": r.dt_to.strftime("%Y-%m-%d %H:%M:%S"),
               "minutes": _rnd(r.d_minutes, 0), "jump_km": _rnd(r.d_jump_km, 1),
               "implied_kmph": _rnd(r.implied_kmph, 0),
               "lat": _rnd(r.d_lat_from, 5), "lng": _rnd(r.d_lng_from, 5),
               "lat_to": _rnd(r.d_lat_to, 5), "lng_to": _rnd(r.d_lng_to, 5),
               "moving_before": bool(r.b_moving_before),
               "where": r.where, "end_km": _rnd(r.end_km, 1) if np.isfinite(r.end_km) else None,
               "counted": bool(r.kind == "moving_blackout" or r.where == "En route"),
               "device_interval_min": _rnd(r.device_interval_min, 0) if pd.notna(r.device_interval_min) else None}
              for r in dark.sort_values("d_minutes", ascending=False).head(500).itertuples()]
    return {"rules": rules, "trips": int(len(gps_trips)), "dark_trips": len(dark_trips & set(gps_trips["trip_id"])),
            "lane_dark_pct": _rnd(lane_pct, 1), "by_carrier": by_carrier,
            "by_vehicle": by_vehicle.to_dict("records"), "events": events,
            "no_check_in_devices": int(outages.loc[outages["kind"] == "no_check_in_device", "s_device_id"].nunique())}
