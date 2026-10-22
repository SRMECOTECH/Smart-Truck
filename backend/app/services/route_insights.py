"""Route Analysis: lane-level (origin -> destination) insights over the TTA frame.

Every function takes the frame from tta_dashboard.load_df, already narrowed by
apply_filters (consignor scope first), so tenant scoping lives in one place.
"""
import numpy as np
import pandas as pd

from backend.app.services.tta_dashboard import GPS_COMPLIANCE_TARGET, _rnd, gps_compliance, one_per_trip, trip_counts
from config.settings import settings

# Lane transporter ranking: (column, lower_is_better, weight). Percentile-ranked
# among the lane's carriers by transporter_insights.composite_score. An axis
# with fewer than two measured carriers drops out and the rest renormalise.
# Speed and consistency rank on transit / the trip's own feed yardstick, not
# raw hours: a 3 h LOCAL city run would otherwise "beat" every 9 h ZONAL haul
# on the same lane while being late against its own 2 h baseline.
RANK_WEIGHTS = [
    ("transit_index", True, 0.30),            # median of transit / yardstick
    ("on_time_pct", False, 0.20),             # vs the lane's frozen baseline, not the ETA
    ("transit_index_spread", True, 0.15),     # P90 - P50 of that ratio: consistency
    ("median_dest_detention_hours", True, 0.15),
    ("unusual_per_100_trips", True, 0.10),
    ("gps_uptime", False, 0.10),
]
# Default graded window. ponytail: fixed 14 days because history is only ~2
# months (LOCAL feed from late Aug) and a frozen baseline needs the time BEFORE
# the window; 30 days left the busiest LOCAL lanes with no baseline at all.
# Widen once a quarter of history exists.
DEFAULT_WINDOW_DAYS = 14
# Unusual halt (Phase 2). A halt inside the line haul is unusual when it is not
# at a known place, is long for this lane, and is not an ordinary night rest.
# Radii are the hotspot classifier's own (tta_hotspot_clusters).
UNUSUAL_MIN_MINUTES = 60
UNUSUAL_LANE_PCTL = 0.90      # ...or longer than this share of the lane's halts
NIGHT_REST_REUSE_TRIPS = 3    # a night rest is ordinary where >= this many lane trips also stop
# ...and only up to this long. The taxonomy calls any 6 h+ night start a "Night
# rest", with no ceiling, so a 38 h halt would otherwise be excused as sleep.
NIGHT_REST_MAX_MIN = 600
# ponytail: location reuse buckets halts on a ~250 m lat/lng grid (cell edges
# can split one lay-by in two); use gps_stop_clusters ids if that matters.
REUSE_CELL_DEG = 0.0025
UNUSUAL_LIST_CAP = 300

# Route variants (Phase 3). A trip's signature is the ordered named places it
# passed EN ROUTE — between 10% and 90% of its own line-haul km, so which plant
# gate it left from does not split the lane — keeping names seen on >= 20% of
# the lane's complete traces. Signatures sharing >= 60% of their places merge.
# Measured 2026-10-03: without the en-route cut, RUDRAPUR split into 17 variants
# by dispatch gate; with it, 2 real roads (via Aurangabad vs via Varanasi).
ENROUTE_FROM, ENROUTE_TO = 0.10, 0.90
COMMON_PLACE_SHARE = 0.20
MERGE_JACCARD = 0.60
VARIANT_MIN_TRIPS = 5
LANDMARK_CAP = 8
# A trace is complete when it starts and ends this close to the lane endpoints.
COMPLETE_TOL_M, COMPLETE_TOL_SHARE = 5000, 0.10
VARIANT_SHOWN = 4            # variants drawn and returned with a polyline
# Route score weights (lower is better): speed, distance, predictability.
ROUTE_W_SPEED, ROUTE_W_KM, ROUTE_W_RELIABILITY = 0.50, 0.25, 0.25
RANK_MIN_TRIPS = 5         # valid trips in the window before a carrier is ranked
DETENTION_BREACH_H = 4.0     # the 240 min benchmark tta_plant_delay already uses
# Provider moving + stoppage must reconcile with transit within this, or the
# trip's driving split is not trusted (only ~75% reconcile within 5 min).
DRIVING_TOLERANCE_H = 0.5


def lane_trips(df: pd.DataFrame, origin: str, destination: str) -> pd.DataFrame:
    """One lane, matched on trimmed upper-cased node names."""
    o = df["origin"].str.strip().str.upper()
    d = df["destination"].str.strip().str.upper()
    return df[(o == origin.strip().upper()) & (d == destination.strip().upper())]


def lane_baseline(lane: pd.DataFrame, grade_from=None) -> dict:
    """Baseline transit time for one lane, FROZEN before the window it grades.

    The feed's ETA is a placeholder (47% are a flat +24 h), so delay is measured
    against the lane's own history: ROUTE_STD_PERCENTILE of transit hours over
    valid (arrived) trips in the ROUTE_STD_DAYS *before* `grade_from`.

    Never from the graded window itself — KPI_FEASIBILITY KPI 1 / B3: a P85 of
    the same window puts 85% of trips under it by construction, so every lane
    grades at ~85% and nothing ranks. Label it "vs Baseline TAT", never "STD"
    (no contracted STD exists; see KPI 1 options A/B).

    `grade_from` = the first day being graded (the page's date_from). Default:
    DEFAULT_WINDOW_DAYS before the lane's latest departure — anchored on the data, not
    today, because with the sync paused "today" leaves every lane empty.
    """
    valid = lane[lane["ata_dt"].notna() & lane["transit_hours"].notna()]
    if valid.empty:
        return {"baseline_hours": None, "p50_hours": None, "trips": 0,
                "confidence": "none", "grade_from": None}
    start = (pd.Timestamp(grade_from) if grade_from is not None
             else valid["dept_dt"].max().normalize() - pd.Timedelta(days=DEFAULT_WINDOW_DAYS))
    win = valid[(valid["dept_dt"] >= start - pd.Timedelta(days=settings.ROUTE_STD_DAYS))
                & (valid["dept_dt"] < start)]
    t = win["transit_hours"]
    n = len(t)
    confidence = ("high" if n >= settings.ROUTE_STD_MIN_TRIPS
                  else "low" if n >= settings.ROUTE_STD_LOW_CONF_TRIPS else "none")
    return {
        "baseline_hours": (round(float(t.quantile(settings.ROUTE_STD_PERCENTILE)), 2)
                           if confidence != "none" else None),
        "p50_hours": round(float(t.median()), 2) if n else None,
        "trips": int(n),
        "confidence": confidence,
        "grade_from": start.strftime("%Y-%m-%d"),
        "baseline_from": (start - pd.Timedelta(days=settings.ROUTE_STD_DAYS)).strftime("%Y-%m-%d"),
        "percentile": settings.ROUTE_STD_PERCENTILE,
    }


def _fence_origin_minutes(conn, trip_ids) -> dict:
    """Fence-measured origin detention (gate-out -> leaving the origin fence).

    A different window from plant time (gate-in -> gate-out, i_plant_vivo_min):
    KPI_FEASIBILITY KPI 7 — origin detention starts exactly where VIVO stops.
    Both are reported, never one substituted for the other.
    """
    out, ids = {}, [int(t) for t in trip_ids]
    for i in range(0, len(ids), 1000):
        chunk = ids[i:i + 1000]
        ph = ",".join(["%s"] * len(chunk))
        with conn.cursor() as cur:
            cur.execute(
                f"""SELECT i_trip_no, i_origin_detention_min FROM tta_trip_fence_metrics
                    WHERE i_origin_detention_min IS NOT NULL AND i_trip_no IN ({ph})""", chunk)
            out.update({r["i_trip_no"]: r["i_origin_detention_min"] for r in cur.fetchall()})
    return out


def _chunked(conn, sql: str, ids, size: int = 1000) -> list[dict]:
    """Run `sql` (with one {ph} IN-list) over ids in chunks; concatenate rows."""
    rows, ids = [], [int(i) for i in ids]
    for i in range(0, len(ids), size):
        chunk = ids[i:i + size]
        with conn.cursor() as cur:
            cur.execute(sql.format(ph=",".join(["%s"] * len(chunk))), chunk)
            rows.extend(cur.fetchall())
    return rows


def _load_halts(conn, win: pd.DataFrame):
    """In-haul stop events, the trips that went through extraction, and each
    trip's line-haul km + first/last point from its route trace."""
    ids = win["trip_id"].tolist()
    stops = pd.DataFrame(_chunked(conn, """
        SELECT i_trip_no, s_asset_id, dt_start, dt_end, d_duration_min, i_hour,
               d_lat, d_long, s_wpnt, i_wpnt_mt, i_ping_count, i_spread_m, d_max_gap_min
        FROM gps_stop_events WHERE i_trip_no IN ({ph})""", ids))
    extracted = {r["i_trip_no"] for r in _chunked(
        conn, "SELECT i_trip_no FROM gps_stop_extract_log WHERE i_trip_no IN ({ph})", ids)}
    routes = pd.DataFrame(_chunked(conn, """
        SELECT i_trip_no, d_km, j_landmarks,
               JSON_EXTRACT(j_polyline, '$[0]') AS first_pt,
               JSON_EXTRACT(j_polyline, '$[last]') AS last_pt
        FROM tta_trip_route WHERE i_raw_pings > 0 AND i_trip_no IN ({ph})""", ids))
    return stops, extracted, routes


def _endpoint(points: pd.Series):
    """Median lat/lng of route-trace endpoints (JSON '[lat, lng]' strings)."""
    import json
    pts = [json.loads(p) for p in points.dropna()]
    if not pts:
        return None
    return float(np.median([p[0] for p in pts])), float(np.median([p[1] for p in pts]))


def _dist_m(lat, lng, pt):
    """Vectorised equirectangular distance in metres (fine at a few km)."""
    if pt is None:
        return pd.Series(np.inf, index=lat.index)
    k = np.cos(np.radians(pt[0]))
    return np.hypot((lat - pt[0]) * 110_540, (lng - pt[1]) * 111_320 * k)


def classify_halts(stops: pd.DataFrame, win: pd.DataFrame, origin_pt, dest_pt) -> pd.DataFrame:
    """Keep line-haul halts, type them, and flag the unusual ones.

    Unusual = all of:
      1. not at a known place: > NODE_MASK_M from the nearest named node and
         > FACILITY_MASK_M from the lane's origin/destination point;
      2. long: >= max(UNUSUAL_MIN_MINUTES, the lane's P90 duration of halts
         other than night rests);
      3. not an ordinary night rest: a 'Night rest' of up to NIGHT_REST_MAX_MIN is
         excused where NIGHT_REST_REUSE_TRIPS+ lane trips also stop.
    """
    from backend.app.services.tta_analysis import _classify_stop
    from backend.app.services.tta_hotspot_clusters import FACILITY_MASK_M, NODE_MASK_M

    if stops.empty:
        return stops
    trips = win.set_index("trip_id")[["dept_dt", "ata_dt", "transporter"]]
    s = stops.join(trips, on="i_trip_no", how="inner")
    s["dt_start"] = pd.to_datetime(s["dt_start"])
    s["dt_end"] = pd.to_datetime(s["dt_end"])
    s = s[s["ata_dt"].notna() & (s["dt_start"] >= s["dept_dt"]) & (s["dt_start"] <= s["ata_dt"])].copy()
    if s.empty:
        return s
    for c in ("d_duration_min", "d_lat", "d_long", "i_wpnt_mt"):
        s[c] = pd.to_numeric(s[c], errors="coerce").astype(float)

    s["halt_type"] = [_classify_stop({"start": t, "minutes": m}, {})[0]
                      for t, m in zip(s["dt_start"], s["d_duration_min"])]
    named = s["i_wpnt_mt"].fillna(np.inf) <= NODE_MASK_M
    # On a short city lane two 3 km circles cover the whole road; cap the
    # facility radius at a quarter of the origin-destination distance.
    radius = FACILITY_MASK_M
    if origin_pt and dest_pt:
        span = float(_dist_m(pd.Series([origin_pt[0]]), pd.Series([origin_pt[1]]), dest_pt).iloc[0])
        radius = min(FACILITY_MASK_M, 0.25 * span)
    facility = ((_dist_m(s["d_lat"], s["d_long"], origin_pt) <= radius)
                | (_dist_m(s["d_lat"], s["d_long"], dest_pt) <= radius))
    s["known_place"] = named | facility

    cell = ((s["d_lat"] / REUSE_CELL_DEG).round().astype(int).astype(str) + ":"
            + (s["d_long"] / REUSE_CELL_DEG).round().astype(int).astype(str))
    s["reuse_trips"] = cell.map(s.groupby(cell)["i_trip_no"].nunique())

    # P90 over non-night-rest halts: on long hauls the 6-7 h night rests would
    # otherwise set the bar so high that a 4 h daytime stop on an empty road
    # never registers. Night rests are judged by rule 3 instead.
    day = s.loc[s["halt_type"] != "Night rest", "d_duration_min"]
    threshold = max(UNUSUAL_MIN_MINUTES,
                    float(day.quantile(UNUSUAL_LANE_PCTL)) if len(day) else UNUSUAL_MIN_MINUTES)
    night_ok = ((s["halt_type"] == "Night rest") & (s["reuse_trips"] >= NIGHT_REST_REUSE_TRIPS)
                & (s["d_duration_min"] <= NIGHT_REST_MAX_MIN))
    s["unusual"] = ~s["known_place"] & (s["d_duration_min"] >= threshold) & ~night_ok
    # Recurring = a spot NIGHT_REST_REUSE_TRIPS+ lane trips use (a staging
    # point or yard): still unusual when this long, but a different story from
    # a lone stop on an empty road, so it is labelled, not hidden.
    s["recurring"] = s["reuse_trips"] >= NIGHT_REST_REUSE_TRIPS
    s.attrs["unusual_threshold_min"] = round(threshold, 1)
    s.attrs["facility_radius_m"] = round(radius)
    span = (s["ata_dt"] - s["dept_dt"]).dt.total_seconds()
    s["progress_pct"] = (100 * (s["dt_start"] - s["dept_dt"]).dt.total_seconds()
                         / span.where(span > 0)).round(0)
    return s


def _median_h(s: pd.Series):
    s = s.dropna()
    return _rnd(s.median(), 2) if len(s) else None


def _stats(sub: pd.DataFrame, gps_target: float = GPS_COMPLIANCE_TARGET) -> dict:
    """Every Phase 1 lane metric for one set of trips (the lane, or one carrier).

    `sub` carries baseline_hours (per trip, by trip_scope) and
    fence_origin_hours. Valid trip = arrived with a positive transit.
    """
    v = sub[sub["ata_dt"].notna() & sub["transit_hours"].notna()]
    t = v["transit_hours"]
    idx = (v["transit_hours"] / v["yardstick_hours"]).dropna()
    graded = v[v["baseline_hours"].notna()]
    late = graded[graded["transit_hours"] > graded["baseline_hours"]]
    det = sub["detention_hours"].dropna()

    has_split = v[v["run_hours"].notna() & v["stop_hours"].notna()]
    ok = has_split[(has_split["run_hours"] + has_split["stop_hours"]
                    - has_split["transit_hours"]).abs() <= DRIVING_TOLERANCE_H]
    moving = ok[ok["distance_km"].notna() & (ok["run_hours"] > 0)]
    split_total = (ok["run_hours"] + ok["stop_hours"]).sum()

    # Halts: only over arrived trips that went through stop extraction — a trip
    # with no GPS has no stops recorded, and counting it as zero would flatter.
    h = v[v["has_stop_data"]]
    nh, hk = h["n_stops"].sum(), h.loc[h["route_km"] > 0, "route_km"].sum()
    nh_km = h.loc[h["route_km"] > 0, "n_stops"].sum()

    return {
        **trip_counts(sub),
        "valid_trips": int(len(v)),
        "median_transit_hours": _median_h(t),
        "p90_transit_hours": _rnd(t.quantile(0.9), 2) if len(t) else None,
        "transit_spread_hours": _rnd(t.quantile(0.9) - t.median(), 2) if len(t) else None,
        "transit_index": _rnd(idx.median(), 3) if len(idx) else None,
        "transit_index_spread": _rnd(idx.quantile(0.9) - idx.median(), 3) if len(idx) else None,
        # graded = valid trips whose feed has a baseline; on-time/late use it
        "graded_trips": int(len(graded)),
        "on_time_pct": (_rnd(100 * (graded["transit_hours"] <= graded["baseline_hours"]).mean(), 1)
                        if len(graded) else None),
        "late_trips": int(len(late)),
        "avg_delay_when_late_hours": (_rnd((late["transit_hours"] - late["baseline_hours"]).mean(), 2)
                                      if len(late) else None),
        "median_dest_detention_hours": _median_h(det),
        "dest_detention_breach_pct": (_rnd(100 * (det > DETENTION_BREACH_H).mean(), 1)
                                      if len(det) else None),
        "dest_detention_n": int(len(det)),
        "median_plant_hours": _median_h(sub["plant_vivo_hours"]),
        "plant_n": int(sub["plant_vivo_hours"].notna().sum()),
        "median_origin_fence_hours": _median_h(sub["fence_origin_hours"]),
        "origin_fence_n": int(sub["fence_origin_hours"].notna().sum()),
        "driving_hours_per_trip": _rnd(ok["run_hours"].mean(), 2) if len(ok) else None,
        "stoppage_hours_per_trip": _rnd(ok["stop_hours"].mean(), 2) if len(ok) else None,
        "stop_ratio_pct": _rnd(100 * ok["stop_hours"].sum() / split_total, 1) if split_total else None,
        "running_speed_kmph": (_rnd(moving["distance_km"].sum() / moving["run_hours"].sum(), 1)
                               if len(moving) else None),
        "driving_trips": int(len(ok)),
        "driving_excluded": int(len(has_split) - len(ok)),
        "halt_trips": int(len(h)),
        "stops_per_trip": _rnd(nh / len(h), 2) if len(h) else None,
        "stops_per_100km": _rnd(100 * nh_km / hk, 2) if hk else None,
        "avg_halt_minutes": _rnd(h["stop_min"].sum() / nh, 1) if nh else None,
        "halt_hours_per_trip": _rnd(h["stop_min"].sum() / 60 / len(h), 2) if len(h) else None,
        "unusual_halts": int(h["unusual_n"].sum()),
        "unusual_per_100_trips": _rnd(100 * h["unusual_n"].sum() / len(h), 1) if len(h) else None,
        "unusual_hours_per_trip": _rnd(h["unusual_min"].sum() / 60 / len(h), 2) if len(h) else None,
        "avg_km": _rnd(v["distance_km"].mean(), 1) if len(v) else None,
        "gps_uptime": _rnd(sub["gps_uptime"].mean(), 1) if sub["gps_uptime"].notna().any() else None,
        "gps_compliance_pct": gps_compliance(sub["gps_uptime"], gps_target),
        "gps_trips_measured": int(sub["gps_uptime"].notna().sum()),
    }


def _collapse(seq) -> tuple:
    out = []
    for x in seq:
        if not out or out[-1] != x:
            out.append(x)
    return tuple(out)


def build_variants(routes: pd.DataFrame, win: pd.DataFrame, origin_pt, dest_pt) -> dict:
    """Group a lane's complete line-haul traces into route variants and score them.

    routes: i_trip_no, d_km, j_landmarks, first_pt, last_pt (JSON strings).
    win: trip_id, transporter, ata_dt, transit_hours, yardstick_hours.
    Score (lower is better), each term relative to the best variant:
      0.50 * median transit index / min  +  0.25 * median km / min
      + 0.25 * (P90 / P50 of the transit index)          -- predictability
    Transit index (transit / the trip's feed yardstick) keeps LOCAL and ZONAL
    trips on one scale, as the carrier ranking does.
    """
    import json
    empty = {"complete_trips": 0, "incomplete_trips": 0, "no_landmark_trips": 0,
             "variants": [], "assignment": {}}
    # Arrived trips only. A trip closed without arriving still has a trace that
    # can end near the destination; on SANAND 21 of 47 "complete" traces were
    # such trips, and they skewed which places count as common and split the 26
    # real journeys into groups too small to score.
    arrived = win.loc[win["ata_dt"].notna() & win["transit_hours"].notna(), "trip_id"]
    if not routes.empty:
        routes = routes[routes["i_trip_no"].isin(arrived)]
    if routes.empty or origin_pt is None or dest_pt is None:
        return {**empty, "incomplete_trips": int(len(routes))}

    span = float(_dist_m(pd.Series([origin_pt[0]]), pd.Series([origin_pt[1]]), dest_pt).iloc[0])
    tol = max(COMPLETE_TOL_M, COMPLETE_TOL_SHARE * span)
    first = routes["first_pt"].map(json.loads)
    last = routes["last_pt"].map(json.loads)
    near_o = _dist_m(pd.Series([p[0] for p in first], index=routes.index),
                     pd.Series([p[1] for p in first], index=routes.index), origin_pt) <= tol
    near_d = _dist_m(pd.Series([p[0] for p in last], index=routes.index),
                     pd.Series([p[1] for p in last], index=routes.index), dest_pt) <= tol
    complete = routes[near_o & near_d]

    seqs = {}
    for r in complete.itertuples():
        km = float(r.d_km or 0)
        seqs[r.i_trip_no] = [m[0] for m in json.loads(r.j_landmarks or "[]")
                             if km and ENROUTE_FROM * km <= m[1] <= ENROUTE_TO * km]
    freq = pd.Series([x for s in seqs.values() for x in set(s)]).value_counts()
    common = set(freq[freq >= COMMON_PLACE_SHARE * max(len(seqs), 1)].index)
    sigs = {t: _collapse(x for x in s if x in common) for t, s in seqs.items()}

    # greedy merge, biggest signature first: each joins the first variant it
    # shares >= MERGE_JACCARD of its places with
    groups = []
    for sig, n in pd.Series(list(sigs.values())).value_counts().items():
        if not sig:
            continue
        s = set(sig)
        g = next((g for g in groups if len(s & g["set"]) / len(s | g["set"]) >= MERGE_JACCARD), None)
        if g:
            g["sigs"].add(sig)
        else:
            groups.append({"set": s, "sig": sig, "sigs": {sig}})
    # Landmarks shown for a group: its founding signature, thinned to the most
    # travelled places in road order. Groups that would SHOW the same line are
    # one route to the reader, so they merge (DHENKANAL had two "different"
    # variants differing only in places the 8-name summary drops).
    shown = {}
    for g in groups:
        names = list(g["sig"])
        if len(names) > LANDMARK_CAP:
            keep = set(freq.reindex(names).nlargest(LANDMARK_CAP).index)
            names = [n for n in names if n in keep]
        key = tuple(names)
        if key in shown:
            shown[key]["sigs"] |= g["sigs"]
        else:
            shown[key] = {**g, "names": names}
    groups = list(shown.values())
    assignment = {t: i for t, sig in sigs.items() if sig
                  for i, g in enumerate(groups) if sig in g["sigs"]}

    trips = win.set_index("trip_id")
    km = complete.set_index("i_trip_no")["d_km"].astype(float)
    variants = []
    for i, g in enumerate(groups):
        ids = [t for t, v in assignment.items() if v == i]
        sub = trips.loc[trips.index.intersection(ids)]
        sub = sub[sub["ata_dt"].notna() & sub["transit_hours"].notna()]
        if len(sub) < VARIANT_MIN_TRIPS:
            continue
        idx = (sub["transit_hours"] / sub["yardstick_hours"]).dropna()
        t = sub["transit_hours"]
        medoid = int((t - t.median()).abs().idxmin())
        names = g["names"]
        variants.append({
            **trip_counts(sub), "trip_ids": sub.index.tolist(), "medoid_trip": medoid,
            "median_transit_hours": _rnd(t.median(), 2),
            "median_km": _rnd(km.reindex(sub.index).median(), 1),
            "median_index": float(idx.median()) if len(idx) else None,
            "reliability": float(idx.quantile(0.9) / idx.median()) if len(idx) and idx.median() else None,
            "landmarks": names,
        })
    if variants:
        # speed term on the transit index; on raw hours if no feed has a yardstick
        speed = "median_index" if all(v["median_index"] for v in variants) else "median_transit_hours"
        best_speed = min((v[speed] for v in variants if v[speed]), default=1) or 1
        best_km = min((v["median_km"] for v in variants if v["median_km"]), default=1) or 1
        total = sum(v["trips"] for v in variants)
        for v in variants:
            v["share_pct"] = _rnd(100 * v["trips"] / total, 1)
            v["score"] = _rnd(ROUTE_W_SPEED * (v[speed] or np.inf) / best_speed
                              + ROUTE_W_KM * (v["median_km"] or np.inf) / best_km
                              + ROUTE_W_RELIABILITY * (v["reliability"] or np.inf), 3)
            v["reliability"] = _rnd(v["reliability"], 2)
            v["median_index"] = _rnd(v["median_index"], 3)
        variants.sort(key=lambda v: v["score"])
        fastest = min(variants, key=lambda v: v["median_transit_hours"] or np.inf)
        shortest = min(variants, key=lambda v: v["median_km"] or np.inf)
        for n, v in enumerate(variants):
            v["id"] = chr(ord("A") + n)
            v["best"], v["fastest"], v["shortest"] = n == 0, v is fastest, v is shortest
    keep_ids = {t: v["id"] for v in variants for t in v.pop("trip_ids")}
    return {"complete_trips": int(len(complete)),
            "incomplete_trips": int(len(routes) - len(complete)),
            "no_landmark_trips": int(sum(1 for s in sigs.values() if not s)),
            "variants": variants, "assignment": keep_ids}


def _route_sections(conn, built: dict, win: pd.DataFrame, lane: dict) -> dict:
    """Variants + one-line landmark summary + polylines + carrier route choice."""
    import json
    variants = built["variants"]
    medoids = [v["medoid_trip"] for v in variants[:VARIANT_SHOWN]]
    lines = {r["i_trip_no"]: json.loads(r["j_polyline"]) for r in _chunked(
        conn, "SELECT i_trip_no, j_polyline FROM tta_trip_route WHERE i_trip_no IN ({ph})", medoids)} \
        if medoids else {}
    for v in variants:
        v["polyline"] = lines.get(v["medoid_trip"])
        hrs_txt = (f"~{int(v['median_transit_hours'])} h {round(v['median_transit_hours'] % 1 * 60)} m"
                   if v["median_transit_hours"] is not None else "")
        v["summary"] = (" → ".join([lane["origin"], *v["landmarks"], lane["destination"]])
                        + f" · {v['median_km'] or '?'} km · {hrs_txt} (typical) · {v['trips']} trips")

    # carrier route choice over the trips that landed in a scored variant
    a = pd.Series(built["assignment"], name="variant")
    by_carrier = []
    if len(a) and variants:
        best = variants[0]
        t = win.set_index("trip_id").join(a, how="inner")
        t = t[t["ata_dt"].notna() & t["transit_hours"].notna()]
        for name, g in t.dropna(subset=["transporter"]).groupby("transporter"):
            shares = (100 * g["variant"].value_counts(normalize=True)).round(1)
            by_carrier.append({
                "name": name, **trip_counts(g),
                "shares": {k: float(v) for k, v in shares.items()},
                "dominant": shares.idxmax(),
                "best_route_pct": float(shares.get(best["id"], 0.0)),
                # carrier's own median transit vs the best route's median
                "time_lost_hours": _rnd(g["transit_hours"].median() - best["median_transit_hours"], 2),
            })
        by_carrier.sort(key=lambda r: -r["trips"])
    return {k: built[k] for k in ("complete_trips", "incomplete_trips", "no_landmark_trips")} | {
        "variants": variants, "by_carrier": by_carrier,
        "rules": {"enroute": [ENROUTE_FROM, ENROUTE_TO], "common_share": COMMON_PLACE_SHARE,
                  "merge_jaccard": MERGE_JACCARD, "min_trips": VARIANT_MIN_TRIPS,
                  "weights": {"speed": ROUTE_W_SPEED, "km": ROUTE_W_KM, "reliability": ROUTE_W_RELIABILITY}}}


TOP_TRANSPORTERS = 5         # "top" = the carriers moving most of the lane's freight
PAR_HOURS, PAR_SHARE = 1.0, 0.05   # a gap under max(1 h, 5% of the lane average) is "on par"


def _fmt_h(h: float) -> str:
    h = abs(h)
    return f"{int(h)} h {round(h % 1 * 60)} m" if h >= 1 else f"{round(h * 60)} min"


def transporter_diagnosis(win: pd.DataFrame, ranking: list[dict], by_carrier_routes: list[dict]) -> dict:
    """Top transporters with a plain-language reason for how they differ from the lane.

    On arrived trips that have GPS stop data, every trip's transit splits exactly
    into time halted (GPS stops of 10 min+) + time moving (the rest), so a
    carrier's AVERAGE gap to the lane splits exactly too:
        transit gap = halting gap + moving gap
    Averages, not medians, for that reason: medians do not add up.
    """
    v = win[win["ata_dt"].notna() & win["transit_hours"].notna() & win["has_stop_data"]].copy()
    v["halt_hours"] = v["stop_min"] / 60.0
    v["moving_hours"] = v["transit_hours"] - v["halt_hours"]
    lane = v[["transit_hours", "halt_hours", "moving_hours", "route_km"]].mean()
    rank = {r["name"]: r for r in ranking}
    routes = {r["name"]: r for r in by_carrier_routes}
    total = max(len(win), 1)
    par = max(PAR_HOURS, PAR_SHARE * (lane["transit_hours"] if pd.notna(lane["transit_hours"]) else 0))

    rows = []
    for name, g in v.groupby("transporter"):
        if len(g) < RANK_MIN_TRIPS:
            continue
        m = g[["transit_hours", "halt_hours", "moving_hours", "route_km"]].mean()
        gap, halt_gap, move_gap = (m - lane)[["transit_hours", "halt_hours", "moving_hours"]]
        r, rt = rank.get(name, {}), routes.get(name, {})
        reasons = []
        if abs(gap) < par:
            headline = "On par with the lane"
            # on par overall can hide two big opposite differences (e.g. halts far
            # less but crawls when moving) — worth saying, it is a different carrier
            if abs(halt_gap) >= par and abs(move_gap) >= par:
                reasons.append(f"halts {_fmt_h(halt_gap)} {'more' if halt_gap > 0 else 'less'} but spends "
                               f"{_fmt_h(move_gap)} {'longer' if move_gap > 0 else 'less'} on the move")
        else:
            headline = f"{_fmt_h(gap)} {'slower' if gap > 0 else 'faster'} than the lane on average"
            main = "halting" if abs(halt_gap) >= abs(move_gap) else "moving"
            reasons.append(f"{'more' if (halt_gap if main == 'halting' else move_gap) > 0 else 'less'} time "
                           f"{'halted en route' if main == 'halting' else 'on the move'} "
                           f"({_fmt_h(halt_gap if main == 'halting' else move_gap)})")
        if rt and rt.get("best_route_pct") is not None and rt["best_route_pct"] < 50:
            reasons.append(f"uses the best route on only {rt['best_route_pct']:.0f}% of trips")
        lane_det, c_det = win["detention_hours"].median(), win.loc[win["transporter"] == name, "detention_hours"].median()
        if pd.notna(lane_det) and pd.notna(c_det) and c_det - lane_det >= 2:
            reasons.append(f"waits {_fmt_h(c_det - lane_det)} longer to unload")
        if (r.get("unusual_index") or 0) > 1.5:
            reasons.append(f"{r['unusual_index']:.1f}× the lane's rate of unusual halts")
        rows.append({
            "name": name, "trips": int((win["transporter"] == name).sum()),
            "share_pct": _rnd(100 * (win["transporter"] == name).sum() / total, 1),
            "measured_trips": int(len(g)),
            "avg_transit_hours": _rnd(m["transit_hours"], 2),
            "gap_hours": _rnd(gap, 2), "halting_gap_hours": _rnd(halt_gap, 2), "moving_gap_hours": _rnd(move_gap, 2),
            "km_gap": _rnd(m["route_km"] - lane["route_km"], 0) if pd.notna(lane["route_km"]) else None,
            "on_time_pct": r.get("on_time_pct"), "grade": r.get("grade"), "rank": r.get("rank"),
            "best_route_pct": rt.get("best_route_pct"),
            "headline": headline, "reasons": reasons,
        })
    rows.sort(key=lambda x: -x["trips"])
    return {"lane_avg_transit_hours": _rnd(lane["transit_hours"], 2),
            "lane_avg_halt_hours": _rnd(lane["halt_hours"], 2),
            "lane_avg_moving_hours": _rnd(lane["moving_hours"], 2),
            "measured_trips": int(len(v)), "par_hours": _rnd(par, 2),
            "top": rows[:TOP_TRANSPORTERS], "all": rows}


DRIVER_FACTORS = [   # (column, plain name used in "more <name> goes with ...")
    ("halt_hours", "time halted en route"),
    ("moving_hours", "time on the move"),
    ("route_km", "distance driven"),
    ("night_dispatch", "night dispatch (20:00–05:59)"),
    ("plant_hours", "time inside the loading plant"),
    ("unusual_n", "unusual halts on the trip"),
]
DRIVER_MIN_TRIPS = 20


def _spearman(a: pd.Series, b: pd.Series) -> float:
    """Spearman rho = Pearson on average ranks. pandas' method="spearman" needs
    scipy, which the production image does not ship (ModuleNotFoundError on the
    VM, 2026-10-22); same result for pairwise-complete input."""
    return float(a.rank().corr(b.rank()))


def delay_drivers(win: pd.DataFrame) -> list[dict]:
    """Which trip factors move with transit time on this lane (Spearman rank
    correlation: -1..+1, robust to outliers). Correlation, not proof of cause."""
    v = win[win["ata_dt"].notna() & win["transit_hours"].notna()].copy()
    stops_ok = v["has_stop_data"]
    v["halt_hours"] = (v["stop_min"] / 60.0).where(stops_ok)
    v["moving_hours"] = (v["transit_hours"] - v["halt_hours"]).where(stops_ok)
    v["unusual_n"] = v["unusual_n"].where(stops_ok)
    v["night_dispatch"] = v["dept_dt"].dt.hour.isin([20, 21, 22, 23, 0, 1, 2, 3, 4, 5]).astype(float)
    v["plant_hours"] = v["plant_vivo_hours"]
    out = []
    for col, label in DRIVER_FACTORS:
        x = v[[col, "transit_hours"]].dropna()
        if len(x) < DRIVER_MIN_TRIPS or x[col].nunique() < 2:
            continue
        rho = _spearman(x[col], x["transit_hours"])
        strength = ("strong" if abs(rho) >= 0.5 else "moderate" if abs(rho) >= 0.3
                    else "weak" if abs(rho) >= 0.1 else "no")
        direction = "longer" if rho > 0 else "shorter"
        out.append({"factor": col, "label": label[:1].upper() + label[1:], "rho": _rnd(rho, 2),
                    **trip_counts(x), "strength": strength,
                    "reading": (f"No real link between {label} and transit time" if strength == "no"
                                else f"More {label} goes with {direction} transit ({strength} link)")})
    out.sort(key=lambda d: -abs(d["rho"] or 0))
    return out


PROMISE_PCTLS = (0.50, 0.75, 0.85, 0.90)
DISPATCH_MIN_TRIPS = 5       # an hour needs this many arrived trips to be compared


def _promise_hours(h: float) -> float:
    """Round a percentile UP to a promise a carrier can be held to: whole hours
    for 6 h+ journeys, half hours below that."""
    import math
    step = 1.0 if h >= 6 else 0.5
    return math.ceil(h / step) * step


def _planning_sections(lane: pd.DataFrame, win: pd.DataFrame, start: pd.Timestamp) -> dict:
    """Phase 4: promised transit per feed, detention hours over free time per
    carrier (cost is rate x hours, the rate entered on the page), dispatch hour,
    weekly trend."""
    valid = lane[lane["ata_dt"].notna() & lane["transit_hours"].notna()]
    hist = valid[(valid["dept_dt"] >= start - pd.Timedelta(days=settings.ROUTE_STD_DAYS))
                 & (valid["dept_dt"] < start)]
    v = win[win["ata_dt"].notna() & win["transit_hours"].notna()]

    promise = []
    for scope, h in hist.groupby("trip_scope"):
        graded = v[v["trip_scope"] == scope]["transit_hours"]
        levels = [{"pctl": p, "hours": _rnd(h["transit_hours"].quantile(p), 2),
                   "hit_pct": _rnd(100 * (graded <= h["transit_hours"].quantile(p)).mean(), 1)
                   if len(graded) else None} for p in PROMISE_PCTLS]
        p85 = float(h["transit_hours"].quantile(0.85))
        suggested = _promise_hours(p85)
        promise.append({"scope": scope, "history_trips": int(len(h)), "window_trips": int(len(graded)),
                        "levels": levels, "suggested_hours": suggested,
                        "suggested_hit_pct": _rnd(100 * (graded <= suggested).mean(), 1) if len(graded) else None,
                        "confidence": ("high" if len(h) >= settings.ROUTE_STD_MIN_TRIPS
                                       else "low" if len(h) >= settings.ROUTE_STD_LOW_CONF_TRIPS else "none")})

    det = win[win["detention_hours"].notna()]
    over = (det["detention_hours"] - DETENTION_BREACH_H).clip(lower=0)
    cost = (det.assign(_over=over).dropna(subset=["transporter"]).groupby("transporter")
               .agg(trips=("trip_id", "nunique"), deliveries=("trip_id", "size"), detained_trips=("_over", lambda s: int((s > 0).sum())),
                    chargeable_hours=("_over", "sum")).reset_index()
               .sort_values("chargeable_hours", ascending=False))

    by_hour = []
    for hr, g in v.groupby(v["dept_dt"].dt.hour):
        if len(g) < DISPATCH_MIN_TRIPS:
            continue
        graded = g[g["baseline_hours"].notna()]
        idx = (g["transit_hours"] / g["yardstick_hours"]).dropna()
        by_hour.append({"hour": int(hr), **trip_counts(g),
                        "median_transit_hours": _rnd(g["transit_hours"].median(), 2),
                        "median_index": _rnd(idx.median(), 3) if len(idx) else None,
                        "on_time_pct": _rnd(100 * (graded["transit_hours"] <= graded["baseline_hours"]).mean(), 1)
                        if len(graded) else None,
                        "median_dest_detention_hours": _rnd(g["detention_hours"].median(), 2)
                        if g["detention_hours"].notna().any() else None})
    ranked = [h for h in by_hour if h["median_index"] is not None]
    best_hour = min(ranked, key=lambda h: h["median_index"])["hour"] if ranked else None

    # Every week of the window, empty ones included: a week with no trips is a
    # data gap (sync off, lost trails), and dropping it would draw a line
    # straight across the gap as if nothing happened.
    weeks = pd.period_range(start, win["dept_dt"].max() if win["dept_dt"].notna().any() else start,
                            freq="W-SUN")

    def weekly(frame: pd.DataFrame) -> list[dict]:
        out = []
        groups = dict(list(frame.groupby(frame["dept_dt"].dt.to_period("W-SUN"))))
        for wk in weeks:
            g = groups.get(wk)
            if g is None:
                out.append({"week": wk.start_time.strftime("%Y-%m-%d"), "trips": 0,
                            "median_transit_hours": None, "on_time_pct": None,
                            "median_dest_detention_hours": None, "unusual_per_100_trips": None})
                continue
            gv = g[g["ata_dt"].notna() & g["transit_hours"].notna()]
            graded = gv[gv["baseline_hours"].notna()]
            h = gv[gv["has_stop_data"]]
            out.append({"week": wk.start_time.strftime("%Y-%m-%d"), **trip_counts(g),
                        "median_transit_hours": _rnd(gv["transit_hours"].median(), 2) if len(gv) else None,
                        "on_time_pct": _rnd(100 * (graded["transit_hours"] <= graded["baseline_hours"]).mean(), 1)
                        if len(graded) else None,
                        "median_dest_detention_hours": _rnd(g["detention_hours"].median(), 2)
                        if g["detention_hours"].notna().any() else None,
                        "unusual_per_100_trips": _rnd(100 * h["unusual_n"].sum() / len(h), 1) if len(h) else None})
        return out

    d = win.dropna(subset=["dept_dt"])
    return {
        "promise": promise,
        "detention_free_hours": DETENTION_BREACH_H,
        "detention_by_carrier": [{"name": r.transporter, "trips": int(r.trips),
                                  "detained_trips": int(r.detained_trips),
                                  "chargeable_hours": _rnd(r.chargeable_hours, 1)} for r in cost.itertuples()],
        "detention_chargeable_hours": _rnd(float(over.sum()), 1),
        "dispatch_by_hour": by_hour, "best_dispatch_hour": best_hour,
        "dispatch_min_trips": DISPATCH_MIN_TRIPS,
        "weekly": weekly(d),
        "weekly_by_carrier": {c: weekly(g) for c, g in d.dropna(subset=["transporter"]).groupby("transporter")},
    }


def _detail_sections(win: pd.DataFrame) -> dict:
    """The legacy Route Detail sections, rebuilt on the TTA frame: departure
    time pattern, top drivers, recent trips. On time = vs the feed baseline."""
    v = win[win["ata_dt"].notna() & win["transit_hours"].notna()]
    on_time = (v["transit_hours"] <= v["baseline_hours"]).where(v["baseline_hours"].notna())

    d = win.dropna(subset=["dept_dt"])
    # HeatmapGrid wants MySQL DAYOFWEEK (1 = Sunday); pandas dayofweek is 0 = Monday
    pattern = (d.assign(hour_of_day=d["dept_dt"].dt.hour,
                        day_of_week=(d["dept_dt"].dt.dayofweek + 1) % 7 + 1)
                .groupby(["day_of_week", "hour_of_day"])
                .agg(trip_count=("trip_id", "nunique"), deliveries=("trip_id", "size"), median_transit_hours=("transit_hours", "median"))
                .reset_index())

    drivers = []
    for name, g in v.dropna(subset=["driver_name"]).groupby("driver_name"):
        ot = on_time.loc[g.index].dropna()
        drivers.append({"driver_name": name, **trip_counts(g),
                        "transporter": g["transporter"].mode().iat[0] if g["transporter"].notna().any() else None,
                        "median_transit_hours": _rnd(g["transit_hours"].median(), 2),
                        "on_time_pct": _rnd(100 * ot.mean(), 1) if len(ot) else None})
    drivers.sort(key=lambda r: -r["trips"])

    recent = win.sort_values("dept_dt", ascending=False).head(20)
    return {
        "time_patterns": [{k: (_rnd(r[k], 2) if k == "median_transit_hours" else int(r[k]))
                           for k in ("day_of_week", "hour_of_day", "trip_count", "median_transit_hours")}
                          for _, r in pattern.iterrows()],
        "top_drivers": drivers[:10],
        "recent_trips": [{
            "trip_id": int(r.trip_id), "dept": r.dept_dt.strftime("%Y-%m-%d %H:%M") if pd.notna(r.dept_dt) else None,
            "transporter": r.transporter, "vehicle": r.vehicle_no, "driver": r.driver_name,
            "scope": r.trip_scope, "status": r.trip_status,
            "transit_hours": _rnd(r.transit_hours, 2) if pd.notna(r.ata_dt) else None,
            # arrived but transit unknown (0 = force-closed) is not "not arrived"
            "arrived": bool(pd.notna(r.ata_dt)),
            "on_time": (None if pd.isna(r.ata_dt) or pd.isna(r.transit_hours) or pd.isna(r.baseline_hours)
                        else bool(r.transit_hours <= r.baseline_hours)),
            "dest_detention_hours": _rnd(r.detention_hours, 2),
        } for r in recent.itertuples()],
    }


def _halt_sections(halts: pd.DataFrame, win: pd.DataFrame, origin_pt, dest_pt) -> dict:
    """Halt mix, hour-of-day profile (lane and per carrier, minutes per trip)
    and the unusual-halt fact list."""
    base = {"origin_point": origin_pt, "destination_point": dest_pt,
            "unusual_threshold_min": None, "mix": [], "by_hour": [], "by_hour_carrier": {},
            "unusual": [], "unusual_total": 0, "unusual_recurring": 0,
            "facility_radius_m": None}
    if halts.empty:
        return base
    halt_trips = win[win["ata_dt"].notna() & win["has_stop_data"]]
    trips_by_carrier = halt_trips.groupby("transporter").size()

    mix = halts.groupby("halt_type")["d_duration_min"].agg(["size", "sum"])
    total = mix["sum"].sum()
    hours = halts.groupby("i_hour")["d_duration_min"].sum().reindex(range(24), fill_value=0)
    by_carrier = halts.groupby(["transporter", "i_hour"])["d_duration_min"].sum().unstack(fill_value=0)
    by_carrier = by_carrier.reindex(columns=range(24), fill_value=0)

    u = halts[halts["unusual"]].sort_values("d_duration_min", ascending=False)
    return {
        **base,
        "unusual_threshold_min": halts.attrs.get("unusual_threshold_min"),
        "facility_radius_m": halts.attrs.get("facility_radius_m"),
        "unusual_recurring": int(u["recurring"].sum()),
        "mix": [{"type": t, "halts": int(r["size"]), "minutes": _rnd(r["sum"], 0),
                 "share_pct": _rnd(100 * r["sum"] / total, 1) if total else None}
                for t, r in mix.sort_values("sum", ascending=False).iterrows()],
        "by_hour": [{"hour": h, "minutes_per_trip": _rnd(m / max(len(halt_trips), 1), 1)}
                    for h, m in hours.items()],
        "by_hour_carrier": {c: [_rnd(m / trips_by_carrier.get(c, 1), 1) for m in row]
                            for c, row in by_carrier.iterrows() if trips_by_carrier.get(c)},
        "unusual_total": int(len(u)),
        "unusual": [{
            "trip_id": int(r.i_trip_no), "vehicle": r.s_asset_id, "transporter": r.transporter,
            "start": r.dt_start.strftime("%Y-%m-%d %H:%M"), "end": r.dt_end.strftime("%Y-%m-%d %H:%M"),
            "minutes": _rnd(r.d_duration_min, 0), "halt_type": r.halt_type,
            "near": r.s_wpnt, "near_km": _rnd(r.i_wpnt_mt / 1000, 1) if pd.notna(r.i_wpnt_mt) else None,
            "lat": _rnd(r.d_lat, 5), "lng": _rnd(r.d_long, 5),
            "progress_pct": None if pd.isna(r.progress_pct) else int(r.progress_pct),
            "other_trips_here": int(r.reuse_trips) - 1,
            "recurring": bool(r.recurring),
        } for r in u.head(UNUSUAL_LIST_CAP).itertuples()],
    }


def _rank(win: pd.DataFrame, gps_target: float = GPS_COMPLIANCE_TARGET) -> list[dict]:
    """Carriers on the lane, scored like the network scorecard but on lane axes."""
    from backend.app.services.transporter_insights import composite_score
    rows = [{"name": name, **_stats(g, gps_target)}
            for name, g in win.dropna(subset=["transporter"]).groupby("transporter")]
    if not rows:
        return []
    g = pd.DataFrame(rows)
    g["all_trips"] = g["trips"]
    g["trips"] = g["valid_trips"]            # the qualification gate counts valid trips
    g = composite_score(g, RANK_WEIGHTS, RANK_MIN_TRIPS)
    g["trips"] = g.pop("all_trips")
    g["share_pct"] = (100 * g["trips"] / max(len(win), 1)).round(1)
    # ranked carriers first by rank, then the unranked by volume
    g = g.assign(_r=g["rank"].fillna(np.inf)).sort_values(["_r", "trips"], ascending=[True, False])
    g = g.drop(columns="_r")
    return g.astype(object).where(pd.notna(g), None).to_dict("records")


LEDGER_COLUMNS = [   # (key, label, upstream source) — what a reader checks against TMS
    ("trip_id", "Trip no.", "tta_trips.i_trip_no"),
    ("transporter", "Transporter", "tta_trips.s_trans_name (case/spacing variants merged)"),
    ("vehicle", "Vehicle", "tta_trips.s_asset_id"),
    ("driver", "Driver", "tta_trips.s_driver_name"),
    ("feed", "Feed", "tta_trips.s_trip_scope"),
    ("booked", "Vehicle in (gate-in)", "tta_trips.dt_booking"),
    ("dispatched", "Dispatched", "tta_trips.dt_trip_start"),
    ("arrived", "Arrived", "tta_trips.dt_trip_ata"),
    ("released", "Released at destination", "tta_trip_metrics.dt_ata_out"),
    ("close_reason", "Close reason", "tta_trips.s_close_reason"),
    ("transit_hours", "Transit (h)", "tta_trip_metrics.i_transit_time_min / 60"),
    ("clock_hours", "Arrived − dispatched (h)", "dt_trip_ata − dt_trip_start, recomputed to cross-check Transit"),
    ("baseline_hours", "Usual journey time (h)", "time 85 of 100 trips of this feed beat in the 90 days before the period (from i_transit_time_min)"),
    ("on_time", "On time vs baseline", "Transit ≤ lane baseline"),
    ("late_by_hours", "Late by (h)", "Transit − lane baseline, when late"),
    ("plant_hours", "Plant time (h)", "tta_trip_metrics.i_plant_vivo_min / 60"),
    ("origin_detention_hours", "Held after gate-out (h)", "tta_trip_fence_metrics.i_origin_detention_min / 60"),
    ("dest_detention_hours", "Destination detention (h)", "tta_trip_metrics.i_detention_min / 60"),
    ("provider_moving_hours", "Moving, TMS (h)", "tta_trip_metrics.i_moving_time_min / 60"),
    ("provider_stopped_hours", "Stopped, TMS (h)", "tta_trip_metrics.i_stoppage_time_min / 60"),
    ("route_halts", "Route halts", "gps_stop_events between dispatch and arrival, 10 min+"),
    ("route_halt_hours", "Route halt time (h)", "sum of those halts' d_duration_min / 60"),
    ("unusual_halts", "Unusual halts", "route halts meeting the unusual-halt rule"),
    ("provider_km", "Distance, TMS (km)", "tta_trip_metrics.d_distance_travelled_km"),
    ("gps_km", "Distance, GPS trail (km)", "tta_trip_route.d_km (dispatch → arrival)"),
    ("route", "Route", "route variant id from the GPS trail"),
    ("gps_uptime", "GPS uptime (%)", "tta_trip_metrics.d_uptime_pct"),
]


def trip_ledger(win: pd.DataFrame, assignment: dict, lane: dict, window: dict) -> dict:
    """One row per trip in the window with every input the lane KPIs use, named
    by its upstream column, so any figure on the page can be checked against TMS."""
    ts = lambda x: x.strftime("%Y-%m-%d %H:%M") if pd.notna(x) else None  # noqa: E731
    h = lambda x: _rnd(x, 2) if pd.notna(x) else None  # noqa: E731
    rows = []
    for r in win.sort_values("dept_dt").itertuples():
        arrived = pd.notna(r.ata_dt) and pd.notna(r.transit_hours)
        on_time = (bool(r.transit_hours <= r.baseline_hours)
                   if arrived and pd.notna(r.baseline_hours) else None)
        rows.append({
            "trip_id": int(r.trip_id), "transporter": r.transporter, "vehicle": r.vehicle_no,
            "driver": r.driver_name, "feed": r.trip_scope, "booked": ts(r.booking_dt),
            "dispatched": ts(r.dept_dt), "arrived": ts(r.ata_dt), "released": ts(r.ata_out_dt),
            "close_reason": r.trip_closed_reason, "transit_hours": h(r.transit_hours),
            "clock_hours": h((r.ata_dt - r.dept_dt).total_seconds() / 3600) if pd.notna(r.ata_dt) and pd.notna(r.dept_dt) else None,
            "baseline_hours": h(r.baseline_hours), "on_time": on_time,
            "late_by_hours": h(r.transit_hours - r.baseline_hours) if on_time is False else None,
            "plant_hours": h(r.plant_vivo_hours), "origin_detention_hours": h(r.fence_origin_hours),
            "dest_detention_hours": h(r.detention_hours),
            "provider_moving_hours": h(r.run_hours), "provider_stopped_hours": h(r.stop_hours),
            "route_halts": int(r.n_stops) if r.has_stop_data else None,
            "route_halt_hours": h(r.stop_min / 60) if r.has_stop_data else None,
            "unusual_halts": int(r.unusual_n) if r.has_stop_data else None,
            "provider_km": h(r.distance_km), "gps_km": h(r.route_km),
            "route": assignment.get(r.trip_id), "gps_uptime": h(r.gps_uptime),
        })
    return {"lane": lane,
            "window": {"date_from": window["date_from"].strftime("%Y-%m-%d"),
                       "date_to": (window["date_to"] - pd.Timedelta(seconds=1)).strftime("%Y-%m-%d")},
            "columns": [{"key": k, "label": lbl, "source": src} for k, lbl, src in LEDGER_COLUMNS],
            "rows": rows}


def lane_analysis(conn, df: pd.DataFrame, origin: str, destination: str,
                  date_from=None, date_to=None, include_ledger: bool = False,
                  cnr_id: int | None = None, gps_target: float = GPS_COMPLIANCE_TARGET) -> dict | None:
    """Phase 1 lane payload: baselines, overview, transporter ranking,
    delay & detention, driving pattern.

    `df` must already be consignor-scoped (apply_filters with cnr_id) but NOT
    date-filtered: the baseline needs the history before the window. `cnr_id`
    is that same scope, for the reads that leave `df` (other trucks' stops).
    Window default: the lane's last DEFAULT_WINDOW_DAYS of departures.
    """
    lane = lane_trips(df, origin, destination)
    if lane.empty:
        return None
    last = lane["dept_dt"].max()
    start = pd.Timestamp(date_from) if date_from else last.normalize() - pd.Timedelta(days=DEFAULT_WINDOW_DAYS)
    end = (pd.Timestamp(date_to) + pd.Timedelta(days=1)) if date_to else last + pd.Timedelta(seconds=1)

    # One frozen baseline per feed: a lane mixing ZONAL and LOCAL runs would
    # otherwise blend two different journeys into one yardstick (KPI 8 / B2).
    baselines = {s: lane_baseline(lane[lane["trip_scope"] == s], start)
                 for s in sorted(lane["trip_scope"].dropna().unique())}

    win = lane[(lane["dept_dt"] >= start) & (lane["dept_dt"] < end)].copy()
    win["baseline_hours"] = win["trip_scope"].map(
        {s: b["baseline_hours"] for s, b in baselines.items()}).astype(float)
    # Ranking yardstick: the frozen baseline, or — for a feed with no baseline
    # yet — that feed's median transit in the window, so carriers on different
    # feeds stay comparable. Only the rank uses it; on-time needs a real baseline.
    win_median = (win[win["ata_dt"].notna()].groupby("trip_scope")["transit_hours"].median())
    win["yardstick_hours"] = win["baseline_hours"].fillna(win["trip_scope"].map(win_median))
    fence = _fence_origin_minutes(conn, win["trip_id"]) if len(win) else {}
    win["fence_origin_hours"] = win["trip_id"].map(fence).astype(float) / 60.0

    # `win` is one row per DELIVERY (load_df). GPS facts — halts, the route
    # trace, silences — describe the physical journey, so they are worked out
    # on ONE row per trip (its last delivery to arrive in this lane) and hung on
    # that row only. A trip with two drops in one town (119 of 288 multi-drop
    # zonal trips, 4-18 Oct) would otherwise have every halt counted twice.
    gps_win = one_per_trip(win)
    is_rep = win.index.isin(gps_win.index)

    # Halts (Phase 2): per-trip totals so _stats can sum them per carrier.
    stops, extracted, routes = (_load_halts(conn, gps_win) if len(gps_win)
                                else (pd.DataFrame(), set(), pd.DataFrame()))
    # Lane endpoints from ARRIVED trips' traces only: a trip closed without
    # arriving ends wherever it was, and on SANAND those pulled the median
    # "destination" far enough off that no real journey reached it.
    arrived_routes = (routes[routes["i_trip_no"].isin(
        gps_win.loc[gps_win["ata_dt"].notna(), "trip_id"])] if len(routes) else routes)
    origin_pt = _endpoint(arrived_routes["first_pt"]) if len(arrived_routes) else None
    dest_pt = _endpoint(arrived_routes["last_pt"]) if len(arrived_routes) else None
    halts = classify_halts(stops, gps_win, origin_pt, dest_pt)
    if len(halts):
        per_trip = halts.assign(_u_min=halts["d_duration_min"].where(halts["unusual"], 0.0)).groupby(
            "i_trip_no").agg(n_stops=("d_duration_min", "size"), stop_min=("d_duration_min", "sum"),
                             unusual_n=("unusual", "sum"), unusual_min=("_u_min", "sum"))
    else:
        per_trip = pd.DataFrame(columns=["n_stops", "stop_min", "unusual_n", "unusual_min"])
    for c in per_trip.columns:
        win[c] = win["trip_id"].map(per_trip[c]).fillna(0).astype(float).where(is_rep, 0.0)
    # Halt rates (_stats) only read rows with has_stop_data: the representative.
    win["has_stop_data"] = win["trip_id"].isin(extracted) & is_rep
    win["route_km"] = (win["trip_id"].map(routes.set_index("i_trip_no")["d_km"]).astype(float).where(is_rep)
                       if len(routes) else np.nan)

    ranking = _rank(win, gps_target)
    ranked = [r for r in ranking if r.get("rank") is not None]
    v = win[win["ata_dt"].notna() & win["detention_hours"].notna()]
    by_hour = v.groupby(v["ata_dt"].dt.hour)["detention_hours"].agg(["median", "count"])
    overview = {**_stats(win, gps_target), "transporters": int(win["transporter"].nunique()),
                "gps_target_pct": gps_target}
    lane_rate = overview["unusual_per_100_trips"]
    for r in ranking:   # > 1 = more unusual halts than the lane's norm
        u = r.get("unusual_per_100_trips")
        r["unusual_index"] = _rnd(u / lane_rate, 2) if u is not None and lane_rate else None

    gps_win = one_per_trip(win)          # same rows as above, now carrying yardstick etc.
    built = build_variants(routes, gps_win, origin_pt, dest_pt)
    lane_names = {"origin": lane["origin"].iloc[0], "destination": lane["destination"].iloc[0]}
    if include_ledger:
        return trip_ledger(win, built["assignment"], lane_names, {"date_from": start, "date_to": end})
    routes_section = _route_sections(conn, built, gps_win, lane_names)

    # Suspicious stops + GPS going dark (route_suspicion has the rule and why).
    # Journey facts: one row per trip, like the halts above.
    from backend.app.services import route_suspicion as rs
    outages = (rs.classify_silences(rs.load_silences(conn, gps_win["trip_id"].tolist()), gps_win)
               if len(gps_win) else pd.DataFrame())
    suspicious = rs.suspicious_stops(conn, halts, gps_win, origin_pt, dest_pt, None, outages, cnr_id=cnr_id)
    gps_dark = rs.gps_dark_section(outages, gps_win, origin_pt, dest_pt)
    diagnosis = transporter_diagnosis(win, ranking, routes_section["by_carrier"])
    sus_by = {r["name"]: r for r in suspicious["by_carrier"]}
    dark_by = {r["name"]: r for r in gps_dark["by_carrier"]}
    for row in diagnosis["all"]:
        s_ = sus_by.get(row["name"])
        if s_ and s_["enough_trips"] and s_["suspicious"] >= 2 and (s_["index"] or 0) >= 2:
            row["reasons"].append(f"{s_['suspicious']} suspicious stops ({s_['index']:.1f}× the lane's rate)")
        d_ = dark_by.get(row["name"])
        if d_ and d_["flag"]:
            row["reasons"].append(f"GPS goes dark on {d_['dark_pct']:.0f}% of trips (lane {gps_dark['lane_dark_pct']:.0f}%)")

    return {
        "lane": {"origin": lane["origin"].iloc[0], "destination": lane["destination"].iloc[0],
                 "scopes": {k: int(n) for k, n in win["trip_scope"].value_counts().items()},
                 "first_trip": lane["dept_dt"].min().strftime("%Y-%m-%d"),
                 "last_trip": last.strftime("%Y-%m-%d")},
        "window": {"date_from": start.strftime("%Y-%m-%d"),
                   "date_to": (end - pd.Timedelta(seconds=1)).strftime("%Y-%m-%d")},
        "baselines": baselines,
        # how many days before the window the baseline reads (ROUTE_STD_DAYS);
        # the page's explainers quote it instead of a hard-coded number
        "baseline_days": settings.ROUTE_STD_DAYS,
        "overview": overview,
        "halts": _halt_sections(halts, gps_win, origin_pt, dest_pt),
        **_detail_sections(win),
        "planning": _planning_sections(lane, win, start),
        "routes": routes_section,
        "transporters": ranking,
        "top_transporters": diagnosis,
        "suspicious_stops": suspicious,
        "gps_dark": gps_dark,
        "delay_drivers": delay_drivers(win),
        "best": ranked[0]["name"] if ranked else None,
        "worst": ranked[-1]["name"] if len(ranked) > 1 else None,
        "rank_min_trips": RANK_MIN_TRIPS,
        "rank_weights": [{"metric": c, "lower_is_better": lb, "weight": w}
                         for c, lb, w in RANK_WEIGHTS],
        "detention_by_arrival_hour": [
            {"hour": int(h), "median_hours": _rnd(r["median"], 2), "trips": int(r["count"])}
            for h, r in by_hour.iterrows()],
        "detention_breach_hours": DETENTION_BREACH_H,
    }


def lane_list(df: pd.DataFrame) -> list[dict]:
    """Every lane in the (scoped, windowed) frame with headline numbers."""
    if df.empty:
        return []
    valid = df["ata_dt"].notna() & df["transit_hours"].notna()
    out = (df.assign(_valid=valid, _t=df["transit_hours"].where(valid))
             .groupby(["origin", "destination"])
             .agg(trips=("trip_id", "nunique"), deliveries=("trip_id", "size"), valid_trips=("_valid", "sum"),
                  median_transit_hours=("_t", "median"), avg_km=("distance_km", "mean"),
                  median_dest_detention_hours=("detention_hours", "median"),
                  transporters=("transporter", "nunique"), last_trip=("dept_dt", "max"))
             .reset_index())
    out["valid_trips"] = out["valid_trips"].astype(int)
    out["last_trip"] = out["last_trip"].dt.strftime("%Y-%m-%d")
    for c in ("median_transit_hours", "avg_km", "median_dest_detention_hours"):
        out[c] = out[c].round(2)
    return out.astype(object).where(pd.notna(out), None).to_dict("records")
