"""Transporter (carrier) analytics — the drill-down behind /transporters.

The TTA analytics engine already loads a fully derived trip frame
(`tta_dashboard.load_df`: transit / detention / OTD / GPS uptime / violations /
own-market / vehicle category / calendar keys), so this module aggregates that
same frame rather than re-deriving anything in SQL. Two levels:

    list_transporters()   -> one scored row per carrier + fleet benchmark
    overview_analytics()  -> cross-carrier comparison (trends, spread, mix,
                             movers, concentration, lane dependency)
    transporter_detail()  -> one carrier's full profile (trend, lanes, fleet,
                             drivers, mix, spread, rhythm, risk, insights)

Everything honours the shared dashboard filters (date window + consignor scope)
built by `backend/app/api/tta_dashboard.dashboard_filters`.
"""
import numpy as np
import pandas as pd
from fastapi import HTTPException

from backend.app.services import tta_dashboard as tta
from backend.app.services.tta_dashboard import (
    DOW_NAMES,
    _otd,
    _rnd,
    apply_filters,
    clean_records,
    trip_counts,
    load_df,
)

# Composite scorecard: (column, lower_is_better, weight).
# Ranks are percentile ranks across carriers, so the score is robust to the
# wildly different units (hours vs % vs counts) and to outliers.
SCORE_WEIGHTS = [
    ("otd_pct", False, 0.40),
    ("schedule_variance_hours", True, 0.15),
    ("avg_detention_hours", True, 0.15),
    ("violations_per_trip", True, 0.15),
    ("avg_gps_uptime", False, 0.15),
]

GRADES = [(80, "A"), (65, "B"), (50, "C"), (35, "D")]

# A carrier needs this many trips before its score is treated as meaningful.
DEFAULT_MIN_TRIPS = 3


def _grade(score) -> str:
    # unqualified carriers carry NaN, not None — pd.isna covers both
    if score is None or pd.isna(score):
        return "—"
    for cutoff, letter in GRADES:
        if score >= cutoff:
            return letter
    return "E"


def _dt_str(v):
    return None if pd.isna(v) else pd.Timestamp(v).strftime("%Y-%m-%d")


# ----------------------------------------------------------------------
# Scorecard (all carriers)
# ----------------------------------------------------------------------

def composite_score(g: pd.DataFrame, weights, min_trips: int) -> pd.DataFrame:
    """Add score / grade / qualified / rank to a one-row-per-carrier frame.

    `weights` is [(column, lower_is_better, weight)]. Shared by the network
    scorecard and the per-lane ranking (route_insights), which ranks on
    different columns but must score the same way.
    """
    qual = g["trips"] >= min_trips
    g["score"] = np.nan
    if qual.sum():
        q = g.loc[qual]
        num = pd.Series(0.0, index=q.index)
        den = pd.Series(0.0, index=q.index)
        measured = pd.Series(False, index=q.index)
        for col, lower_better, w in weights:
            vals = q[col]
            if vals.notna().sum() < 2:
                continue  # nothing to rank against — leave the axis out
            pct = vals.rank(pct=True, ascending=not lower_better)
            pct = pct.fillna(0.5)  # a carrier missing the metric sits mid-pack
            num += pct * w
            den += w
            measured |= vals.notna()
        # a carrier with no measured axis at all would score exactly 50 from
        # the mid-pack fill alone — that is not a score, leave it unscored
        score = (100 * num / den.replace(0, np.nan)).round(1).where(measured)
        g.loc[qual, "score"] = score
    g["grade"] = g["score"].map(_grade)
    g["qualified"] = qual

    g = g.sort_values(["score", "trips"], ascending=[False, False])
    g["rank"] = np.where(g["score"].notna(), g["score"].rank(ascending=False, method="min"), np.nan)
    return g


def _scorecard(df: pd.DataFrame, min_trips: int = DEFAULT_MIN_TRIPS,
               gps_target: float = tta.GPS_COMPLIANCE_TARGET) -> pd.DataFrame:
    """One row per transporter with KPIs, composite score, grade and rank."""
    sub = df.dropna(subset=["transporter"])
    if sub.empty:
        return pd.DataFrame()

    g = sub.groupby("transporter").agg(
        trips=("trip_id", "nunique"), deliveries=("trip_id", "size"),
        otd_pct=("is_on_time", _otd),
        avg_transit_hours=("transit_hours", "mean"),
        median_transit_hours=("transit_hours", "median"),
        avg_planned_transit_hours=("planned_transit_hours", "mean"),
        _sched_var=("sched_var_hours", "mean"),
        avg_detention_hours=("detention_hours", "mean"),
        avg_plant_vivo_hours=("plant_vivo_hours", "mean"),
        avg_dispatch_lead_hours=("dispatch_lead_hours", "mean"),
        avg_distance_km=("distance_km", "mean"),
        total_km=("distance_km", lambda s: s.sum(min_count=1)),  # no distance -> null, not 0 km
        avg_speed_kmph=("avg_speed_kmph", "mean"),
        speed_violations=("speed_violations", lambda s: s.sum(min_count=1)),
        avg_gps_uptime=("gps_uptime", "mean"),
        gps_compliance_pct=("gps_uptime", lambda s: tta.gps_compliance(s, gps_target)),
        gps_trips_measured=("gps_uptime", "count"),
        vehicles=("vehicle_no", "nunique"),
        drivers=("driver_name", "nunique"),
        destinations=("destination", "nunique"),
        consignors=("consignor", "nunique"),
        first_trip=("dept_dt", "min"),
        last_trip=("dept_dt", "max"),
        active_days=("dept_date", "nunique"),
    ).reset_index().rename(columns={"transporter": "name"})

    # average slip on the trips that actually ran late
    late = sub[sub["is_on_time"] == 0].groupby("transporter")["delivery_delta_hours"].mean()
    g["avg_delay_when_late_hours"] = g["name"].map(late)

    # market-fleet reliance: share of this carrier's trips run on market trucks
    # (among trips that record own/market; LOCAL trips don't, and are not "own")
    market = sub.assign(_m=(sub["own_market"] == "Market").astype(float)
                        .where(sub["own_market"].notna())) \
                .groupby("transporter")["_m"].mean() * 100
    g["market_pct"] = g["name"].map(market)

    # per trip that reports violation telemetry, not per trip overall
    viol_trips = sub.groupby("transporter")["has_violation_data"].sum()
    g["violations_per_trip"] = (g["speed_violations"]
                                / g["name"].map(viol_trips).replace(0, np.nan)).round(1)
    g["share_pct"] = (100 * g["trips"] / len(sub)).round(1)
    # mean of each trip's own (transit - plan): subtracting two averages taken
    # over different trips (plan exists where transit doesn't) is not a variance
    g["schedule_variance_hours"] = g["_sched_var"].round(1)
    g = g.drop(columns="_sched_var")
    g["trips_per_vehicle"] = (g["trips"] / g["vehicles"].replace(0, np.nan)).round(1)
    g["market_pct"] = g["market_pct"].round(1)
    for c in ("avg_transit_hours", "median_transit_hours", "avg_planned_transit_hours",
              "avg_detention_hours", "avg_plant_vivo_hours", "avg_dispatch_lead_hours",
              "avg_distance_km", "avg_speed_kmph", "avg_gps_uptime",
              "avg_delay_when_late_hours"):
        g[c] = g[c].round(1)
    g["total_km"] = g["total_km"].round(0)

    g = composite_score(g, SCORE_WEIGHTS, min_trips)

    for c in ("first_trip", "last_trip"):
        g[c] = g[c].map(_dt_str)
    return g.sort_values("trips", ascending=False)


def _fleet_benchmark(score_df: pd.DataFrame, df: pd.DataFrame) -> dict:
    """Median-carrier reference line every profile is compared against."""
    if score_df.empty:
        return {}
    q = score_df[score_df["qualified"]]
    ref = q if not q.empty else score_df
    med = lambda c: _rnd(ref[c].median(skipna=True), 1)  # noqa: E731
    return {
        "transporters": int(len(score_df)),
        "qualified": int(len(q)),
        **trip_counts(df),
        "otd_pct": _otd(df["is_on_time"]),
        "median_otd_pct": med("otd_pct"),
        "median_transit_hours": med("avg_transit_hours"),
        "median_schedule_variance_hours": med("schedule_variance_hours"),
        "median_detention_hours": med("avg_detention_hours"),
        "median_dispatch_lead_hours": med("avg_dispatch_lead_hours"),
        "median_violations_per_trip": med("violations_per_trip"),
        "median_gps_uptime": med("avg_gps_uptime"),
        "median_speed_kmph": med("avg_speed_kmph"),
        "total_km": _rnd(df["distance_km"].sum(min_count=1), 0),  # no distance -> null, not 0 km
        # concentration: how much freight the biggest carriers hold
        "top3_share_pct": _rnd(score_df["share_pct"].nlargest(3).sum(), 1),
        "hhi": _rnd(((score_df["share_pct"] / 100) ** 2).sum() * 10000, 0),
    }


def list_transporters(conn, f: dict, search: str = "",
                      min_trips: int = DEFAULT_MIN_TRIPS,
                      sort_by: str | None = None, sort_order: str = "desc") -> dict:
    """Scored league table of every carrier in the filtered window."""
    df = apply_filters(load_df(conn), f)
    score_df = _scorecard(df, min_trips, f.get("gps_target") or tta.GPS_COMPLIANCE_TARGET)
    if score_df.empty:
        return {"data": [], "total": 0, "fleet": {}, "min_trips": min_trips}

    fleet = _fleet_benchmark(score_df, df)
    if search:
        score_df = score_df[score_df["name"].str.contains(search, case=False, na=False)]
    # optional; any returned column, unknowns last, name breaks ties.
    # Without sort_by the order is unchanged (by trips).
    if sort_by and sort_by in score_df.columns and sort_by != "qualified":
        score_df = score_df.sort_values([sort_by, "name"], ascending=[sort_order == "asc", True],
                                        na_position="last", kind="stable")
    rows = clean_records(score_df.drop(columns=["qualified"]))
    return {"data": rows, "total": len(rows), "fleet": fleet, "min_trips": min_trips}


# ----------------------------------------------------------------------
# Cross-carrier comparison (the analytics behind the overview page)
# ----------------------------------------------------------------------

PERIOD_KEYS = {"D": "dept_date", "W": "dept_week", "M": "dept_month"}


def _period_records(pivot: pd.DataFrame, names: list[str],
                    fill_zero: bool = False) -> list[dict]:
    """Wide pivot (period index x carrier columns) -> recharts-ready records."""
    if pivot is None or pivot.empty:
        return []
    pivot = pivot.reindex(columns=names).sort_index().round(1)
    out = []
    for idx, row in pivot.iterrows():
        rec: dict = {"period": str(idx)}
        for c in names:
            v = row.get(c)
            rec[c] = (0 if fill_zero else None) if pd.isna(v) else float(v)
        out.append(rec)
    return out


def _stack(df: pd.DataFrame, col: str, names: list[str]) -> dict:
    """Carrier x category trip counts, for a stacked bar."""
    sub = df[df["transporter"].isin(names)].dropna(subset=[col])
    if sub.empty:
        return {"categories": [], "rows": []}
    ct = pd.crosstab(sub["transporter"], sub[col]).reindex(names).fillna(0).astype(int)
    rows = [{"name": str(idx), **{str(c): int(v) for c, v in row.items()}}
            for idx, row in ct.iterrows()]
    return {"categories": [str(c) for c in ct.columns], "rows": rows}


def _movers(df: pd.DataFrame, prev_df: pd.DataFrame, min_trips: int) -> list[dict]:
    """Who improved and who slipped versus the previous equal-length window."""
    if df.empty:
        return []

    def agg(d):
        s = d.dropna(subset=["transporter"])
        if s.empty:
            return pd.DataFrame(columns=["trips", "otd_pct"])
        return s.groupby("transporter").agg(
            trips=("trip_id", "nunique"), deliveries=("trip_id", "size"), otd_pct=("is_on_time", _otd))

    cur, prev = agg(df), agg(prev_df)
    if cur.empty:
        return []
    joined = cur.join(prev, how="left", rsuffix="_prev")
    joined = joined[joined["trips"] >= min_trips]
    if joined.empty:
        return []
    joined = joined.reset_index().rename(columns={
        "transporter": "name", "trips_prev": "prev_trips", "otd_pct_prev": "prev_otd_pct"})
    joined["otd_delta"] = (joined["otd_pct"] - joined["prev_otd_pct"]).round(1)
    joined["trips_delta"] = joined["trips"] - joined["prev_trips"]
    # only carriers that existed in both windows can be said to have moved
    joined = joined[joined["otd_delta"].notna()]
    return clean_records(joined.sort_values("otd_delta", ascending=False))


def _lane_dependency(df: pd.DataFrame, limit: int = 15) -> tuple[list[dict], int, int]:
    """Lanes ranked by single-carrier exposure — where one carrier walking away
    would strand the freight. Returns (top `limit` rows, all lanes, single-carrier lanes)."""
    sub = df.dropna(subset=["destination", "transporter"]).copy()
    if sub.empty:
        return [], 0, 0
    sub["lane"] = sub["origin"].fillna("?") + " → " + sub["destination"].fillna("?")
    g = sub.groupby("lane").agg(
        trips=("trip_id", "nunique"), deliveries=("trip_id", "size"),
        carriers=("transporter", "nunique"),
        otd_pct=("is_on_time", _otd),
        avg_transit_hours=("transit_hours", "mean"),
    ).reset_index()
    # dominant carrier and how much of the lane it holds
    top = (sub.groupby(["lane", "transporter"]).size().rename("n").reset_index()
           .sort_values("n", ascending=False).drop_duplicates("lane"))
    g = g.merge(top, on="lane", how="left").rename(columns={"transporter": "top_carrier"})
    g["top_share_pct"] = (100 * g["n"] / g["trips"]).round(1)
    g["avg_transit_hours"] = g["avg_transit_hours"].round(1)
    g = g.drop(columns=["n"])
    # single-carrier lanes first, then by volume — that is the risk ordering
    g = g.sort_values(["carriers", "trips"], ascending=[True, False])
    return clean_records(g.head(limit)), len(g), int((g["carriers"] == 1).sum())


def overview_analytics(conn, f: dict, top: int = 8,
                       granularity: str = "M",
                       min_trips: int = DEFAULT_MIN_TRIPS,
                       lane_limit: int = 15) -> dict:
    """Everything the transporter overview compares *across* carriers."""
    df = apply_filters(load_df(conn), f)
    key = PERIOD_KEYS.get(granularity, "dept_month")
    empty = {"granularity": granularity, "top_names": [], "trend_trips": [],
             "trend_otd": [], "trend_transit": [], "heatmap_otd": {"rows": [], "cols": [], "values": []},
             "boxplot_transit": [], "boxplot_detention": [], "mix_own_market": {"categories": [], "rows": []},
             "mix_category": {"categories": [], "rows": []}, "mix_delivery": {"categories": [], "rows": []},
             "movers": [], "lane_dependency": [],
             "lane_dependency_total": 0, "single_carrier_lanes": 0}
    if df.empty:
        return empty

    names = df["transporter"].value_counts().head(top).index.tolist()
    sub = df[df["transporter"].isin(names)].dropna(subset=[key])

    trend_trips = trend_otd = trend_transit = []
    if not sub.empty:
        trend_trips = _period_records(
            pd.crosstab(sub[key], sub["transporter"]), names, fill_zero=True)
        trend_otd = _period_records(
            sub.pivot_table(index=key, columns="transporter", values="is_on_time",
                            aggfunc="mean") * 100, names)
        trend_transit = _period_records(
            sub.pivot_table(index=key, columns="transporter", values="transit_hours",
                            aggfunc="mean"), names)

    # previous equal-length window, for the movers table
    prev_df = df.iloc[0:0]
    if df["dept_dt"].notna().any():
        start, end = df["dept_dt"].min(), df["dept_dt"].max()
        span = max(end - start, pd.Timedelta(days=1))
        full = apply_filters(load_df(conn), {**f, "date_from": None, "date_to": None})
        prev_df = full[(full["dept_dt"] >= start - span) & (full["dept_dt"] < start)]

    lanes, lanes_total, single_lanes = _lane_dependency(df, lane_limit)
    return {
        "granularity": granularity,
        "top_names": names,
        "trend_trips": trend_trips,
        "trend_otd": trend_otd,
        "trend_transit": trend_transit,
        "heatmap_otd": tta.heatmap_pivot(conn, f, "transporter", "dept_month", "otd_pct", top),
        "boxplot_transit": tta.boxplot(conn, f, "transporter", "transit_hours", top),
        "boxplot_detention": tta.boxplot(conn, f, "transporter", "detention_hours", top),
        "mix_own_market": _stack(df, "own_market", names),
        "mix_category": _stack(df, "vehicle_category", names),
        "mix_delivery": _stack(df, "delivery_status", names),
        "movers": _movers(df, prev_df, min_trips),
        # lane_dependency is capped at lane_limit rows; the two counts say how
        # many lanes (and single-carrier lanes) exist in all
        "lane_dependency": lanes,
        "lane_dependency_total": lanes_total,
        "single_carrier_lanes": single_lanes,
    }


# ----------------------------------------------------------------------
# One carrier's profile
# ----------------------------------------------------------------------

def _mix(sub: pd.DataFrame, col: str) -> list[dict]:
    """Trip split across a categorical dimension, with OTD per slice."""
    # keep trips without a value as 'Unknown' (as the partner pages do), so the
    # split covers all of the carrier's trips rather than only the known ones
    s = sub.assign(**{col: sub[col].fillna("Unknown")})
    if s.empty:
        return []
    g = s.groupby(col).agg(
        trips=("trip_id", "nunique"), deliveries=("trip_id", "size"),
        otd_pct=("is_on_time", _otd),
    ).reset_index().rename(columns={col: "name"})
    return clean_records(g.sort_values("trips", ascending=False))


def _monthly(sub: pd.DataFrame) -> list[dict]:
    s = sub.dropna(subset=["dept_month"])
    if s.empty:
        return []
    g = s.groupby("dept_month").agg(
        trips=("trip_id", "nunique"), deliveries=("trip_id", "size"),
        otd_pct=("is_on_time", _otd),
        avg_transit_hours=("transit_hours", "mean"),
        avg_detention_hours=("detention_hours", "mean"),
        total_km=("distance_km", lambda s: s.sum(min_count=1)),  # no distance -> null, not 0 km
        speed_violations=("speed_violations", lambda s: s.sum(min_count=1)),
    ).reset_index().rename(columns={"dept_month": "month"}).sort_values("month")
    return clean_records(g)


def _lanes(sub: pd.DataFrame, limit: int = 12) -> list[dict]:
    s = sub.dropna(subset=["destination"])
    if s.empty:
        return []
    g = s.groupby(["origin", "destination"]).agg(
        trips=("trip_id", "nunique"), deliveries=("trip_id", "size"),
        otd_pct=("is_on_time", _otd),
        avg_transit_hours=("transit_hours", "mean"),
        avg_planned_transit_hours=("planned_transit_hours", "mean"),
        _sched_var=("sched_var_hours", "mean"),
        avg_distance_km=("distance_km", "mean"),
        avg_detention_hours=("detention_hours", "mean"),
    ).reset_index()
    # mean of each trip's own (transit - plan): subtracting two averages taken
    # over different trips (plan exists where transit doesn't) is not a variance
    g["schedule_variance_hours"] = g["_sched_var"].round(1)
    g = g.drop(columns="_sched_var")
    g["lane"] = g["origin"].fillna("?") + " → " + g["destination"].fillna("?")
    for c in ("avg_transit_hours", "avg_planned_transit_hours",
              "avg_distance_km", "avg_detention_hours"):
        g[c] = g[c].round(1)
    return clean_records(g.sort_values("trips", ascending=False).head(limit))


def _vehicles(sub: pd.DataFrame, limit: int = 12) -> list[dict]:
    s = sub.dropna(subset=["vehicle_no"])
    if s.empty:
        return []
    g = s.groupby("vehicle_no").agg(
        trips=("trip_id", "nunique"), deliveries=("trip_id", "size"),
        otd_pct=("is_on_time", _otd),
        total_km=("distance_km", lambda s: s.sum(min_count=1)),  # no distance -> null, not 0 km
        avg_speed_kmph=("avg_speed_kmph", "mean"),
        speed_violations=("speed_violations", lambda s: s.sum(min_count=1)),
        _viol_n=("has_violation_data", "sum"),
        avg_gps_uptime=("gps_uptime", "mean"),
        vehicle_type=("vehicle_type", "first"),
    ).reset_index()
    # per trip that reports violation telemetry (LOCAL trips carry none)
    g["violations_per_trip"] = (g["speed_violations"] / g["_viol_n"].replace(0, np.nan)).round(1)
    g = g.drop(columns="_viol_n")
    for c in ("total_km", "avg_speed_kmph", "avg_gps_uptime"):
        g[c] = g[c].round(1)
    return clean_records(g.sort_values("trips", ascending=False).head(limit))


def _drivers(sub: pd.DataFrame, limit: int = 12) -> list[dict]:
    s = sub.dropna(subset=["driver_name"])
    s = s[s["driver_name"].astype(str).str.strip() != ""]
    if s.empty:
        return []
    g = s.groupby("driver_name").agg(
        trips=("trip_id", "nunique"), deliveries=("trip_id", "size"),
        otd_pct=("is_on_time", _otd),
        avg_speed_kmph=("avg_speed_kmph", "mean"),
        speed_violations=("speed_violations", lambda s: s.sum(min_count=1)),
        _viol_n=("has_violation_data", "sum"),
        total_km=("distance_km", lambda s: s.sum(min_count=1)),  # no distance -> null, not 0 km
    ).reset_index().rename(columns={"driver_name": "name"})
    # per trip that reports violation telemetry (LOCAL trips carry none)
    g["violations_per_trip"] = (g["speed_violations"] / g["_viol_n"].replace(0, np.nan)).round(1)
    g = g.drop(columns="_viol_n")
    return clean_records(g.sort_values("trips", ascending=False).head(limit))


def _spread(sub: pd.DataFrame, metric: str = "transit_hours") -> dict:
    """Histogram + quartile stats for one metric — how predictable the carrier is."""
    s = sub[metric].dropna().astype(float)
    if len(s) < 2:
        return {"stats": {}, "histogram": []}
    q1, med, q3 = s.quantile(0.25), s.quantile(0.5), s.quantile(0.75)
    iqr = q3 - q1
    lo = float(s[s >= q1 - 1.5 * iqr].min())
    hi = float(s[s <= q3 + 1.5 * iqr].max())
    counts, edges = np.histogram(s, bins=min(30, max(int(len(s) ** 0.5) + 1, 5)))
    return {
        "stats": {
            "count": int(len(s)), "mean": _rnd(s.mean(), 2), "median": _rnd(med, 2),
            "std": _rnd(s.std(), 2), "cv_pct": _rnd(100 * s.std() / s.mean(), 1) if s.mean() else None,
            "q1": _rnd(q1, 2), "q3": _rnd(q3, 2), "iqr": _rnd(iqr, 2),
            "whisker_lo": _rnd(lo, 2), "whisker_hi": _rnd(hi, 2),
            "min": _rnd(s.min(), 2), "max": _rnd(s.max(), 2),
            "p90": _rnd(s.quantile(0.90), 2),
        },
        "histogram": [{"bin_start": _rnd(edges[i], 2), "bin_end": _rnd(edges[i + 1], 2),
                       "mid": _rnd((edges[i] + edges[i + 1]) / 2, 2), "count": int(c)}
                      for i, c in enumerate(counts)],
    }


def _rhythm(sub: pd.DataFrame) -> dict:
    """Weekday x hour departure heatmap — when this carrier actually loads."""
    s = sub.dropna(subset=["dept_dow", "dept_hour"])
    if s.empty:
        return {"rows": DOW_NAMES, "cols": list(range(24)),
                "values": [[0] * 24 for _ in range(7)]}
    pivot = pd.crosstab(s["dept_dow"], s["dept_hour"]).reindex(
        index=range(7), columns=range(24), fill_value=0)
    return {"rows": DOW_NAMES, "cols": list(range(24)),
            "values": pivot.fillna(0).astype(int).values.tolist()}


RISK_COLS = ["trip_id", "leg", "dept_dt", "vehicle_no", "driver_name", "origin", "destination",
             "transit_hours", "planned_transit_hours", "delivery_delta_hours",
             "detention_hours", "distance_km", "delivery_status", "speed_violations"]

RECENT_COLS = ["trip_id", "leg", "dept_dt", "eta_dt", "ata_dt", "vehicle_no", "vehicle_category",
               "driver_name", "origin", "destination", "consignor", "own_market",
               "transit_hours", "detention_hours", "distance_km", "avg_speed_kmph",
               "speed_violations", "gps_uptime", "delivery_status", "trip_status",
               "is_on_time"]


def _risk_trips(sub: pd.DataFrame, limit: int = 15) -> list[dict]:
    """Worst delivery slips — the evidence to bring to a carrier review."""
    s = sub.dropna(subset=["delivery_delta_hours"])
    s = s[s["delivery_delta_hours"] > 0]
    if s.empty:
        return []
    return clean_records(s[RISK_COLS].sort_values("delivery_delta_hours", ascending=False).head(limit))


def _insights(row: dict, fleet: dict, spread: dict) -> list[dict]:
    """Plain-English strengths / watch-outs vs the median carrier.

    Every bullet is a comparison a planner can act on, so the profile reads as
    an assessment rather than a wall of numbers.
    """
    out: list[dict] = []

    def cmp(label, val, ref, lower_better, unit="", tol=0.05):
        if val is None or ref in (None, 0):
            return
        gap = val - ref
        rel = abs(gap) / abs(ref)
        if rel < tol:
            out.append({"tone": "info", "text": f"{label} is in line with the fleet median ({val}{unit} vs {ref}{unit})."})
            return
        better = gap < 0 if lower_better else gap > 0
        arrow = "below" if gap < 0 else "above"
        out.append({
            "tone": "good" if better else "bad",
            # a gap between two percentages is percentage points, not percent
            "text": f"{label} {round(val, 1)}{unit} — {abs(round(gap, 1))}{' pp' if unit == '%' else unit} {arrow} the fleet median "
                    f"({ref}{unit}), {'better' if better else 'worse'} than the typical carrier.",
        })

    cmp("On-time delivery", row.get("otd_pct"), fleet.get("median_otd_pct"), False, "%")
    cmp("Average transit", row.get("avg_transit_hours"), fleet.get("median_transit_hours"), True, " h")
    cmp("Detention at plant", row.get("avg_detention_hours"), fleet.get("median_detention_hours"), True, " h")
    cmp("Speed alerts per trip", row.get("violations_per_trip"), fleet.get("median_violations_per_trip"), True)
    cmp("GPS uptime", row.get("avg_gps_uptime"), fleet.get("median_gps_uptime"), False, "%")

    sv = row.get("schedule_variance_hours")
    if sv is not None:
        out.append({
            "tone": "bad" if sv > 1 else "good" if sv < -1 else "info",
            "text": (f"Runs {abs(round(sv, 1))} h {'behind' if sv > 0 else 'ahead of'} its own promised ETA on average."
                     if abs(sv) >= 0.1 else "Delivers almost exactly to its promised ETA on average."),
        })

    cv = (spread.get("stats") or {}).get("cv_pct")
    if cv is not None:
        out.append({
            "tone": "good" if cv < 25 else "bad" if cv > 50 else "info",
            "text": f"Transit-time variability {cv}% of the mean — "
                    f"{'tight and plannable' if cv < 25 else 'erratic, forces buffer stock downstream' if cv > 50 else 'moderate spread'}.",
        })

    share = row.get("share_pct")
    if share is not None and share >= 25:
        out.append({"tone": "info",
                    "text": f"Carries {share}% of all filtered freight — a concentration risk if service slips."})

    mkt = row.get("market_pct")
    if mkt is not None and mkt >= 50:
        out.append({"tone": "info",
                    "text": f"{round(mkt)}% of its trips run on market (hired) trucks — less control over quality."})

    tpv = row.get("trips_per_vehicle")
    if tpv is not None and tpv >= 1:
        out.append({"tone": "info",
                    "text": f"{row.get('vehicles')} vehicles doing {round(tpv, 1)} trips each over the window."})
    return out


def transporter_detail(conn, name: str, f: dict,
                       min_trips: int = DEFAULT_MIN_TRIPS) -> dict:
    """Full profile for one carrier, benchmarked against the rest of the fleet."""
    df = apply_filters(load_df(conn), f)
    if df.empty:
        raise HTTPException(404, "No trips in the selected window")

    # load_df folds case variants onto one spelling; accept any of them here
    sub = df[df["transporter"].str.strip().str.upper() == name.strip().upper()]
    if sub.empty:
        raise HTTPException(404, f"Transporter '{name}' has no trips in the selected window")
    name = sub["transporter"].iloc[0]

    score_df = _scorecard(df, min_trips, f.get("gps_target") or tta.GPS_COMPLIANCE_TARGET)
    fleet = _fleet_benchmark(score_df, df)
    me = score_df[score_df["name"] == name]
    row = clean_records(me.drop(columns=["qualified"]))[0] if not me.empty else {}

    spread = _spread(sub, "transit_hours")
    detention_spread = _spread(sub, "detention_hours")

    return {
        "transporter": name,
        "kpis": row,
        "fleet": fleet,
        "peers": clean_records(
            score_df[score_df["qualified"]][
                ["name", "trips", "otd_pct", "avg_transit_hours", "avg_detention_hours",
                 "violations_per_trip", "avg_gps_uptime", "score", "grade", "rank"]
            ].sort_values("score", ascending=False)),
        "insights": _insights(row, fleet, spread),
        "monthly": _monthly(sub),
        "lanes": _lanes(sub),
        "vehicles": _vehicles(sub),
        "drivers": _drivers(sub),
        "delivery": _mix(sub, "delivery_status"),
        "own_market": _mix(sub, "own_market"),
        "vehicle_category": _mix(sub, "vehicle_category"),
        "consignor_mix": _mix(sub, "consignor"),
        "device_type": _mix(sub, "device_type"),
        "transit_spread": spread,
        "detention_spread": detention_spread,
        "rhythm": _rhythm(sub),
        "risk_trips": _risk_trips(sub),
        "recent_trips": clean_records(
            sub[RECENT_COLS].sort_values("dept_dt", ascending=False).head(25)),
    }


# ----------------------------------------------------------------------
# Head-to-head comparison of hand-picked carriers
# ----------------------------------------------------------------------

# Four is what the UI can render side by side and read at a glance; it also
# matches the trip comparison on the same page.
MAX_COMPARE = 4


def _box(v: pd.Series, group: str) -> dict | None:
    """Box-and-whisker stats for one carrier.

    Same quartile / 1.5×IQR whisker maths as `tta_dashboard.boxplot`, so a box
    drawn here is directly readable against the ones on /transporters — but for
    hand-picked carriers rather than the top N by volume.
    """
    v = v.dropna().astype(float)
    if len(v) < 2:
        return None
    q1, med, q3 = v.quantile(0.25), v.quantile(0.5), v.quantile(0.75)
    iqr = q3 - q1
    lo = float(v[v >= q1 - 1.5 * iqr].min())
    hi = float(v[v <= q3 + 1.5 * iqr].max())
    fliers = v[(v < lo) | (v > hi)]
    return {
        "group": group, "count": int(len(v)),
        "min": _rnd(v.min(), 2), "max": _rnd(v.max(), 2),
        "q1": _rnd(q1, 2), "median": _rnd(med, 2), "q3": _rnd(q3, 2),
        "whisker_lo": _rnd(lo, 2), "whisker_hi": _rnd(hi, 2),
        "mean": _rnd(v.mean(), 2),
        "outliers": [_rnd(x, 2) for x in fliers.sample(min(len(fliers), 25), random_state=7)],
    }


def _shared_lanes(df: pd.DataFrame, names: list[str], limit: int = 20) -> list[dict]:
    """Lanes that more than one of the picked carriers actually runs.

    This is the only fair head-to-head. Comparing two carriers on overall
    average transit mostly measures who holds the longer routes — same lane,
    different carrier takes the route out of the comparison entirely. `cells` is
    positional against `names` (None where that carrier never ran the lane) so
    the UI can render it as a column-per-carrier table without lookups.
    """
    sub = df[df["transporter"].isin(names)].dropna(subset=["destination"]).copy()
    if sub.empty:
        return []
    sub["lane"] = sub["origin"].fillna("?") + " → " + sub["destination"].fillna("?")

    g = sub.groupby(["lane", "transporter"]).agg(
        trips=("trip_id", "nunique"), deliveries=("trip_id", "size"),
        otd_pct=("is_on_time", _otd),
        avg_transit_hours=("transit_hours", "mean"),
        avg_detention_hours=("detention_hours", "mean"),
        avg_distance_km=("distance_km", "mean"),
    ).reset_index()

    out = []
    # the lane's own average trip distance — a mean of per-carrier means would
    # let a 1-trip carrier weigh as much as a 150-trip one
    lane_km = sub.groupby("lane")["distance_km"].mean()
    for lane, part in g.groupby("lane"):
        if part["transporter"].nunique() < 2:
            continue  # nothing to compare against on this lane
        by = {r["transporter"]: r for r in part.to_dict("records")}
        out.append({
            "lane": str(lane),
            "carriers": int(part["transporter"].nunique()),
            "trips": int(part["trips"].sum()),
            "avg_distance_km": _rnd(lane_km.get(lane), 1),
            "cells": [
                None if n not in by else {
                    "trips": int(by[n]["trips"]),
                    "otd_pct": _rnd(by[n]["otd_pct"], 1),
                    "avg_transit_hours": _rnd(by[n]["avg_transit_hours"], 1),
                    "avg_detention_hours": _rnd(by[n]["avg_detention_hours"], 1),
                }
                for n in names
            ],
        })
    # most-contested lanes first: every carrier present, then by volume
    out.sort(key=lambda r: (-r["carriers"], -r["trips"]))
    return out[:limit]


def compare_transporters(conn, names: list[str], f: dict,
                         min_trips: int = DEFAULT_MIN_TRIPS,
                         granularity: str = "M") -> dict:
    """Benchmark 2–4 hand-picked carriers against each other and the fleet.

    Deliberately one endpoint rather than N calls to `transporter_detail`: that
    would re-run `load_df` (a full read + re-derive of the trip frame) once per
    carrier. Here the frame is loaded once and sliced per name, so comparing
    four carriers costs about what profiling one does.
    """
    names = list(dict.fromkeys(n.strip() for n in names if n and n.strip()))[:MAX_COMPARE]
    if len(names) < 2:
        raise HTTPException(400, "Pick at least 2 transporters to compare")

    df = apply_filters(load_df(conn), f)
    if df.empty:
        raise HTTPException(404, "No trips in the selected window")

    # load_df folds case variants onto one spelling; map picks onto it
    canon = dict(zip(df["transporter"].str.strip().str.upper(), df["transporter"]))
    names = list(dict.fromkeys(canon.get(n.upper(), n) for n in names))
    if len(names) < 2:
        raise HTTPException(400, "Pick at least 2 transporters to compare")

    # Carriers with no trips in the window are reported back rather than
    # silently dropped — an empty column is a finding, not a glitch.
    missing = [n for n in names if df[df["transporter"] == n].empty]
    if len(missing) == len(names):
        raise HTTPException(404, "None of the selected transporters ran in the selected window")

    score_df = _scorecard(df, min_trips, f.get("gps_target") or tta.GPS_COMPLIANCE_TARGET)
    fleet = _fleet_benchmark(score_df, df)
    rows = ({r["name"]: r for r in clean_records(score_df.drop(columns=["qualified"]))}
            if not score_df.empty else {})

    carriers = []
    for n in names:
        sub = df[df["transporter"] == n]
        row = rows.get(n, {})
        transit_spread = _spread(sub, "transit_hours")
        carriers.append({
            "name": n,
            **trip_counts(sub),
            "kpis": row,
            "insights": _insights(row, fleet, transit_spread) if row else [],
            "monthly": _monthly(sub),
            "lanes": _lanes(sub),
            "transit_spread": transit_spread,
            "detention_spread": _spread(sub, "detention_hours"),
            "delivery": _mix(sub, "delivery_status"),
            "own_market": _mix(sub, "own_market"),
            "vehicle_category": _mix(sub, "vehicle_category"),
        })

    # Trends over the same period grid, one column per picked carrier.
    key = PERIOD_KEYS.get(granularity, "dept_month")
    picked = df[df["transporter"].isin(names)].dropna(subset=[key])
    trend_trips: list[dict] = []
    trend_otd: list[dict] = []
    trend_transit: list[dict] = []
    if not picked.empty:
        trend_trips = _period_records(
            pd.crosstab(picked[key], picked["transporter"]), names, fill_zero=True)
        trend_otd = _period_records(
            picked.pivot_table(index=key, columns="transporter", values="is_on_time",
                               aggfunc="mean") * 100, names)
        trend_transit = _period_records(
            picked.pivot_table(index=key, columns="transporter", values="transit_hours",
                               aggfunc="mean"), names)

    def boxes(metric: str) -> list[dict]:
        made = (_box(df.loc[df["transporter"] == n, metric], n) for n in names)
        return [b for b in made if b]

    return {
        "names": names,
        "missing": missing,
        "granularity": granularity,
        "min_trips": min_trips,
        "fleet": fleet,
        "carriers": carriers,
        "box_transit": boxes("transit_hours"),
        "box_detention": boxes("detention_hours"),
        "trend_trips": trend_trips,
        "trend_otd": trend_otd,
        "trend_transit": trend_transit,
        "shared_lanes": _shared_lanes(df, names),
    }
