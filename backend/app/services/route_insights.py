"""Route Analysis: lane-level (origin -> destination) insights over the TTA frame.

Every function takes the frame from tta_dashboard.load_df, already narrowed by
apply_filters (consignor scope first), so tenant scoping lives in one place.
"""
import numpy as np
import pandas as pd

from backend.app.services.tta_dashboard import _rnd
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
               d_lat, d_long, s_wpnt, i_wpnt_mt
        FROM gps_stop_events WHERE i_trip_no IN ({ph})""", ids))
    extracted = {r["i_trip_no"] for r in _chunked(
        conn, "SELECT i_trip_no FROM gps_stop_extract_log WHERE i_trip_no IN ({ph})", ids)}
    routes = pd.DataFrame(_chunked(conn, """
        SELECT i_trip_no, d_km,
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


def _stats(sub: pd.DataFrame) -> dict:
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
        "trips": int(len(sub)),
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


def _rank(win: pd.DataFrame) -> list[dict]:
    """Carriers on the lane, scored like the network scorecard but on lane axes."""
    from backend.app.services.transporter_insights import composite_score
    rows = [{"name": name, **_stats(g)}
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


def lane_analysis(conn, df: pd.DataFrame, origin: str, destination: str,
                  date_from=None, date_to=None) -> dict | None:
    """Phase 1 lane payload: baselines, overview, transporter ranking,
    delay & detention, driving pattern.

    `df` must already be consignor-scoped (apply_filters with cnr_id) but NOT
    date-filtered: the baseline needs the history before the window.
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

    # Halts (Phase 2): per-trip totals so _stats can sum them per carrier.
    stops, extracted, routes = (_load_halts(conn, win) if len(win)
                                else (pd.DataFrame(), set(), pd.DataFrame()))
    origin_pt = _endpoint(routes["first_pt"]) if len(routes) else None
    dest_pt = _endpoint(routes["last_pt"]) if len(routes) else None
    halts = classify_halts(stops, win, origin_pt, dest_pt)
    if len(halts):
        per_trip = halts.assign(_u_min=halts["d_duration_min"].where(halts["unusual"], 0.0)).groupby(
            "i_trip_no").agg(n_stops=("d_duration_min", "size"), stop_min=("d_duration_min", "sum"),
                             unusual_n=("unusual", "sum"), unusual_min=("_u_min", "sum"))
    else:
        per_trip = pd.DataFrame(columns=["n_stops", "stop_min", "unusual_n", "unusual_min"])
    for c in per_trip.columns:
        win[c] = win["trip_id"].map(per_trip[c]).fillna(0).astype(float)
    win["has_stop_data"] = win["trip_id"].isin(extracted)
    win["route_km"] = (win["trip_id"].map(routes.set_index("i_trip_no")["d_km"]).astype(float)
                       if len(routes) else np.nan)

    ranking = _rank(win)
    ranked = [r for r in ranking if r.get("rank") is not None]
    v = win[win["ata_dt"].notna() & win["detention_hours"].notna()]
    by_hour = v.groupby(v["ata_dt"].dt.hour)["detention_hours"].agg(["median", "count"])
    overview = {**_stats(win), "transporters": int(win["transporter"].nunique())}
    lane_rate = overview["unusual_per_100_trips"]
    for r in ranking:   # > 1 = more unusual halts than the lane's norm
        u = r.get("unusual_per_100_trips")
        r["unusual_index"] = _rnd(u / lane_rate, 2) if u is not None and lane_rate else None

    return {
        "lane": {"origin": lane["origin"].iloc[0], "destination": lane["destination"].iloc[0],
                 "scopes": {k: int(n) for k, n in win["trip_scope"].value_counts().items()},
                 "first_trip": lane["dept_dt"].min().strftime("%Y-%m-%d"),
                 "last_trip": last.strftime("%Y-%m-%d")},
        "window": {"date_from": start.strftime("%Y-%m-%d"),
                   "date_to": (end - pd.Timedelta(seconds=1)).strftime("%Y-%m-%d")},
        "baselines": baselines,
        "overview": overview,
        "halts": _halt_sections(halts, win, origin_pt, dest_pt),
        "transporters": ranking,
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
             .agg(trips=("trip_id", "count"), valid_trips=("_valid", "sum"),
                  median_transit_hours=("_t", "median"), avg_km=("distance_km", "mean"),
                  median_dest_detention_hours=("detention_hours", "median"),
                  transporters=("transporter", "nunique"), last_trip=("dept_dt", "max"))
             .reset_index())
    out["valid_trips"] = out["valid_trips"].astype(int)
    out["last_trip"] = out["last_trip"].dt.strftime("%Y-%m-%d")
    for c in ("median_transit_hours", "avg_km", "median_dest_detention_hours"):
        out[c] = out[c].round(2)
    return out.astype(object).where(pd.notna(out), None).to_dict("records")
