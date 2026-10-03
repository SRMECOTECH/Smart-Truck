"""Route Analysis: lane-level (origin -> destination) insights over the TTA frame.

Every function takes the frame from tta_dashboard.load_df, already narrowed by
apply_filters (consignor scope first), so tenant scoping lives in one place.
"""
import numpy as np
import pandas as pd

from backend.app.services.tta_dashboard import _rnd
from config.settings import settings

# Lane transporter ranking: (column, lower_is_better, weight). Percentile-ranked
# among the lane's carriers by transporter_insights.composite_score. The plan's
# 10% "unusual halts" axis joins in Phase 2; until then the weights renormalise.
# Speed and consistency rank on transit / the trip's own feed yardstick, not
# raw hours: a 3 h LOCAL city run would otherwise "beat" every 9 h ZONAL haul
# on the same lane while being late against its own 2 h baseline.
RANK_WEIGHTS = [
    ("transit_index", True, 0.30),            # median of transit / yardstick
    ("on_time_pct", False, 0.20),             # vs the lane's frozen baseline, not the ETA
    ("transit_index_spread", True, 0.15),     # P90 - P50 of that ratio: consistency
    ("median_dest_detention_hours", True, 0.15),
    ("gps_uptime", False, 0.10),
]
# Default graded window. ponytail: fixed 14 days because history is only ~2
# months (LOCAL feed from late Aug) and a frozen baseline needs the time BEFORE
# the window; 30 days left the busiest LOCAL lanes with no baseline at all.
# Widen once a quarter of history exists.
DEFAULT_WINDOW_DAYS = 14
RANK_MIN_TRIPS = 5          # valid trips in the window before a carrier is ranked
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
        "avg_km": _rnd(v["distance_km"].mean(), 1) if len(v) else None,
        "gps_uptime": _rnd(sub["gps_uptime"].mean(), 1) if sub["gps_uptime"].notna().any() else None,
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

    ranking = _rank(win)
    ranked = [r for r in ranking if r.get("rank") is not None]
    v = win[win["ata_dt"].notna() & win["detention_hours"].notna()]
    by_hour = v.groupby(v["ata_dt"].dt.hour)["detention_hours"].agg(["median", "count"])

    return {
        "lane": {"origin": lane["origin"].iloc[0], "destination": lane["destination"].iloc[0],
                 "scopes": {k: int(n) for k, n in win["trip_scope"].value_counts().items()},
                 "first_trip": lane["dept_dt"].min().strftime("%Y-%m-%d"),
                 "last_trip": last.strftime("%Y-%m-%d")},
        "window": {"date_from": start.strftime("%Y-%m-%d"),
                   "date_to": (end - pd.Timedelta(seconds=1)).strftime("%Y-%m-%d")},
        "baselines": baselines,
        "overview": {**_stats(win), "transporters": int(win["transporter"].nunique())},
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
