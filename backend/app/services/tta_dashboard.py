"""TTA Master Reporting analytics engine.

Ports the TTA_Analysis dashboard computations (KPIs, trends, scorecards,
lanes, geo, heatmaps, correlation, distributions, box plots, fleet,
outliers, funnel) onto the smart-truck MySQL TTA schema
(tta_trips + tta_trip_metrics).

Data volume is modest, so per request we load the joined trip frame into
pandas (with a short TTL cache) and aggregate there — same trade-off as the
reference implementation, and it keeps every figure's logic in one place.
"""
import logging
import re
import threading
import time

import numpy as np
import pandas as pd

from backend.app.services.tta_geo import ORIGIN, resolve

logger = logging.getLogger(__name__)

DOW_NAMES = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]

NUMERIC_METRICS = [
    "transit_hours", "planned_transit_hours", "detention_hours", "run_hours",
    "stop_hours", "plant_vivo_hours", "delivery_delta_hours", "dispatch_lead_hours",
    "distance_km", "avg_speed_kmph", "speed_violations", "gps_uptime",
]
GROUP_FIELDS = ["transporter", "destination", "vehicle_category", "own_market",
                "consignor", "consignee", "ship_to_site", "device_type", "origin",
                # ZONAL vs LOCAL. Groupable because the whole point of stamping
                # the scope is being able to compare the two feeds — note their
                # valid-trip denominators differ (local arrives on 51.8% of
                # trips vs zonal's 75.8%), so a raw OTD comparison is not
                # like-for-like.
                "trip_scope",
                # driver / vehicle / lane by name, for the chosen feed
                "driver_name", "vehicle_no", "lane"]

# UI/chatbot-friendly aliases -> canonical df column. Lets the Trip Analysis
# board send by=customer / by=ship-to-site without knowing our column names.
GROUP_ALIASES = {
    "customer": "consignee",
    "ship_to": "ship_to_site", "shipto": "ship_to_site",
    "ship-to-site": "ship_to_site", "ship_to_party": "ship_to_site",
    "ship-to": "ship_to_site",
    "driver": "driver_name", "vehicle": "vehicle_no", "route": "lane",
}


def resolve_group_field(by: str) -> str:
    """Map a UI/alias group name to its canonical df column (customer -> consignee)."""
    return GROUP_ALIASES.get((by or "").strip().lower(), by)

SPEED_CAP_KMPH = 110

# ONE ROW PER DELIVERY (decided 2026-10-18: KPIs are counted per delivery, the
# way eTrans lists them). eTrans sends one record per delivery and, over 288
# multi-drop zonal trips on 4-18 Oct, nearly every measure differs between a
# trip's deliveries — consignee, destination, ETA/ATA, status, transit,
# detention, moving/stoppage, distance (cumulative to that drop), violations,
# even departure, plant vivo and GPS uptime. Each row therefore takes every
# measure from its own delivery (tta_trip_legs). What is the same on every
# delivery (vehicle, transporter, origin, driver, own/market, device) comes from
# the trip. A blank on a delivery is a real blank (eTrans sent NA for that
# drop): it is NEVER filled from the trip row, which holds the LAST drop's
# values — that filled trip 30272992's first drop with the second drop's GPS
# uptime and on-time status. Only a trip with no legs at all uses the trip row.
#
# `trip_id` is therefore NOT unique. Count trips with nunique("trip_id"),
# deliveries with len(); per-trip GPS facts (halts, route trace, fence origin
# detention) go on one row per trip — see one_per_trip().
_LOAD_SQL = """
SELECT t.i_trip_no                 AS trip_id,
       l.i_trip_seq                AS leg,
       t.i_cnr_id                  AS cnr_id,
       t.s_trans_name              AS transporter,
       t.s_asset_id                AS vehicle_no,
       t.s_asset_type              AS vehicle_type,
       t.s_cnr_name                AS consignor,
       IF(l.i_trip_no IS NULL, t.s_cne_name, l.s_cne_name)               AS consignee,
       t.s_org_node_name           AS origin,
       IF(l.i_trip_no IS NULL, t.s_dest_node_name, l.s_dest_node_name)   AS destination,
       t.s_driver_name             AS driver_name,
       t.c_trip_status             AS trip_status,
       t.s_trip_scope              AS trip_scope,
       IF(l.i_trip_no IS NULL, t.s_close_reason, l.s_close_reason)       AS trip_closed_reason,
       IF(l.i_trip_no IS NULL, t.dt_booking, l.dt_booking)               AS booking_dt,
       IF(l.i_trip_no IS NULL, t.dt_trip_start, l.dt_trip_start)         AS dept_dt,
       IF(l.i_trip_no IS NULL, t.dt_trip_eta, l.dt_trip_eta)             AS eta_dt,
       IF(l.i_trip_no IS NULL, t.dt_trip_ata, l.dt_trip_ata)  AS ata_dt,
       IF(l.i_trip_no IS NULL, t.dt_trip_end, l.dt_trip_end)             AS closing_dt,
       IF(l.i_trip_no IS NULL, m.dt_ata_out, l.dt_ata_out)    AS ata_out_dt,
       IF(l.i_trip_no IS NULL, m.dt_delivery, l.dt_delivery)             AS delivery_date,
       IF(l.i_trip_no IS NULL, m.s_delivery_status, l.s_delivery_status) AS delivery_status,
       IF(l.i_trip_no IS NULL, m.i_delivery_delta_min, l.i_delivery_delta_min) AS delivery_delta_min,
       IF(l.i_trip_no IS NULL, m.i_transit_time_min, l.i_transit_time_min)     AS transit_min,
       IF(l.i_trip_no IS NULL, m.i_detention_min, l.i_detention_min)           AS detention_min,
       IF(l.i_trip_no IS NULL, m.i_moving_time_min, l.i_moving_time_min)       AS moving_min,
       IF(l.i_trip_no IS NULL, m.i_stoppage_time_min, l.i_stoppage_time_min)   AS stoppage_min,
       IF(l.i_trip_no IS NULL, m.i_plant_vivo_min, l.i_plant_vivo_min)   AS plant_vivo_min,
       IF(l.i_trip_no IS NULL, m.d_distance_travelled_km, l.d_distance_travelled_km) AS distance_km,
       IF(l.i_trip_no IS NULL, m.i_speed_violation, l.i_speed_violation)       AS speed_violations,
       IF(l.i_trip_no IS NULL, m.d_uptime_pct, l.d_uptime_pct)           AS gps_uptime,
       m.s_service_provider        AS own_market,
       m.s_tag                     AS device_type,
       m.s_asset_make              AS asset_make,
       IF(l.i_trip_no IS NULL, m.i_cne_pin, l.i_cne_pin)                 AS pin_code
FROM tta_trips t
LEFT JOIN tta_trip_metrics m ON m.i_trip_no = t.i_trip_no
LEFT JOIN tta_trip_legs l ON l.i_trip_no = t.i_trip_no
"""

# ----------------------------------------------------------------------
# Load + feature engineering (mirrors the TTA_Analysis ETL derivations)
# ----------------------------------------------------------------------

_CACHE: dict = {"df": None, "ts": 0.0, "gen": 0}
_CACHE_TTL_S = 60
# One rebuild at a time: a page that fires several requests at once used to
# rebuild the whole frame in every request thread when the cache expired.
_LOAD_LOCK = threading.Lock()


def trip_counts(df: pd.DataFrame) -> dict:
    """{"trips": distinct trip numbers, "deliveries": rows} for a slice of the
    per-delivery frame. eTrans lists deliveries (191 records = 181 trips on
    16-17 Oct), so every count carries both and neither is mislabelled.
    Works on a frame indexed by trip_id too."""
    ids = df["trip_id"] if "trip_id" in df.columns else df.index.to_series()
    return {"trips": int(ids.nunique()), "deliveries": int(len(df))}


def one_per_trip(df: pd.DataFrame) -> pd.DataFrame:
    """One row per trip out of the per-delivery frame: its last delivery to
    arrive (by arrival, then trip_seq), i.e. where the physical journey ended.

    For facts about the JOURNEY, not a delivery — GPS halts, the route trace,
    fence origin detention, silences. Attaching those to every delivery would
    count a two-drop trip's halts twice.
    """
    if df.empty:
        return df
    keys = [c for c in ("trip_id", "ata_dt", "leg") if c in df.columns]
    return (df.sort_values(keys, na_position="first", kind="stable")
              .drop_duplicates("trip_id", keep="last"))


def invalidate_cache():
    _CACHE["df"] = None
    _CACHE["ts"] = 0.0
    _CACHE["gen"] += 1  # a background rebuild already running must not store pre-write data


def _vehicle_category(vt) -> str:
    s = str(vt or "").upper().strip()
    if not s or s == "NONE":
        return "UNSPECIFIED"
    if "TRAILER" in s:
        return "TRAILER"
    if any(k in s for k in ("LCV", "PICKUP", "PICK UP", "407", "ACE", "LIGHT", "MINI")):
        return "LIGHT VEHICLE"
    if any(k in s for k in ("TRUCK", "HYVA", "TIPPER", "TANKER", "HEAVY", "LPT",
                            "10 W", "12 W", "14 W", "16 W", "6 W", "TAURUS")):
        return "HEAVY VEHICLE"
    return "SPEC/OTHER"


def _own_market(v) -> object:
    s = str(v or "").strip()
    if not s or s.lower() == "none":
        return None
    low = s.lower()
    if "own" in low:
        return "Own"
    if "market" in low:
        return "Market"
    return s.title()


def load_df(conn) -> pd.DataFrame:
    """Joined trips+metrics frame with all derived analytics columns.

    Stale-while-refresh: once built, an expired frame is still served while ONE
    background thread rebuilds it, so no request waits on the ~10-25 s rebuild.
    Only the first load and a load after invalidate_cache() (an upload) wait.
    """
    df = _CACHE["df"]
    if df is not None:
        if time.time() - _CACHE["ts"] >= _CACHE_TTL_S and _LOAD_LOCK.acquire(blocking=False):
            threading.Thread(target=_refresh_in_background, args=(_CACHE["gen"],),
                             daemon=True, name="load_df-refresh").start()
        return df
    with _LOAD_LOCK:  # re-checked inside: the first waiter's rebuild serves the rest
        return _load_df_locked(conn)


def _refresh_in_background(gen: int) -> None:
    """Rebuild on its own connection (the request's closes when it ends).
    Runs holding _LOAD_LOCK, acquired by load_df."""
    try:
        from backend.app.core.database import get_connection
        conn = get_connection()
        try:
            df = _load_df_locked(conn, store=False)
        finally:
            conn.close()
        if _CACHE["gen"] == gen:
            _CACHE["df"], _CACHE["ts"] = df, time.time()
    except Exception:
        logger.exception("Background rebuild of the analytics frame failed; serving the previous one")
    finally:
        _LOAD_LOCK.release()


def _load_df_locked(conn, store: bool = True) -> pd.DataFrame:
    now = time.time()
    if store and _CACHE["df"] is not None and now - _CACHE["ts"] < _CACHE_TTL_S:
        return _CACHE["df"]

    # the app's pymysql connection uses DictCursor, which pd.read_sql
    # mishandles — fetch dict rows and build the frame directly
    with conn.cursor() as cur:
        cur.execute(_LOAD_SQL)
        rows = cur.fetchall()
        colnames = [d[0] for d in cur.description]
    df = pd.DataFrame(rows, columns=colnames) if rows else pd.DataFrame(columns=colnames)

    date_cols = ["booking_dt", "dept_dt", "eta_dt", "ata_dt", "closing_dt",
                 "ata_out_dt", "delivery_date"]
    for c in date_cols:
        df[c] = pd.to_datetime(df[c], errors="coerce")

    # durations: provider minutes -> hours (transit 0 => force-closed, NULL it)
    df["transit_hours"] = pd.to_numeric(df["transit_min"], errors="coerce") / 60.0
    df.loc[df["transit_hours"] <= 0, "transit_hours"] = np.nan
    df["detention_hours"] = pd.to_numeric(df["detention_min"], errors="coerce") / 60.0
    # the feed sends "00:00" until a truck is released: with no gate-out that
    # 0 means "not yet", not a zero wait (same rule as the Trips list KPIs)
    df.loc[df["ata_out_dt"].isna() & (df["detention_hours"] == 0), "detention_hours"] = np.nan
    df["run_hours"] = pd.to_numeric(df["moving_min"], errors="coerce") / 60.0
    df["stop_hours"] = pd.to_numeric(df["stoppage_min"], errors="coerce") / 60.0
    df["plant_vivo_hours"] = pd.to_numeric(df["plant_vivo_min"], errors="coerce") / 60.0
    df["delivery_delta_hours"] = pd.to_numeric(df["delivery_delta_min"], errors="coerce") / 60.0

    # planned transit / dispatch lead
    df["planned_transit_hours"] = (df["eta_dt"] - df["dept_dt"]).dt.total_seconds() / 3600.0
    df.loc[df["planned_transit_hours"] <= 0, "planned_transit_hours"] = np.nan
    df["dispatch_lead_hours"] = (df["dept_dt"] - df["booking_dt"]).dt.total_seconds() / 3600.0
    # per-trip schedule variance, only where both transit and plan exist
    df["sched_var_hours"] = df["transit_hours"] - df["planned_transit_hours"]
    df.loc[df["dispatch_lead_hours"] < 0, "dispatch_lead_hours"] = np.nan

    # numeric coercion
    df["distance_km"] = pd.to_numeric(df["distance_km"], errors="coerce")
    # LOCAL trips carry no violation telemetry: unknown stays NaN (not 0 alerts),
    # sums use min_count=1 so a slice with no telemetry is null, not 0
    _sv = pd.to_numeric(df["speed_violations"], errors="coerce")
    df["has_violation_data"] = _sv.notna()
    df["speed_violations"] = _sv

    # the feed spells some carriers in two cases ('Utility Transport Company' /
    # 'UTILITY TRANSPORT COMPANY'); fold case/whitespace variants onto the most
    # used spelling. Punctuation variants ('M/s ...', 'Pvt.' vs 'Pvt') need a
    # business-owned alias map, not a guess here.
    _k = df["transporter"].str.strip().str.upper()
    if _k.notna().any():
        _canon = df.groupby(_k)["transporter"].agg(lambda s: s.value_counts().index[0])
        df["transporter"] = _k.map(_canon).where(df["transporter"].notna())
    df["gps_uptime"] = pd.to_numeric(df["gps_uptime"], errors="coerce")

    # avg speed = distance / moving hours, kept only in a sane band
    with np.errstate(divide="ignore", invalid="ignore"):
        spd = df["distance_km"] / df["run_hours"]
    spd[(spd <= 1) | (spd > SPEED_CAP_KMPH)] = np.nan
    df["avg_speed_kmph"] = spd

    # on-time flag from delivery status (fallback: delivery delta sign)
    status = df["delivery_status"].astype(str).str.lower()
    df["is_on_time"] = np.where(
        status.str.contains("on time"), 1.0,
        np.where(status.str.contains("delay"), 0.0, np.nan))
    no_status = df["is_on_time"].isna() & df["delivery_delta_hours"].notna()
    df.loc[no_status, "is_on_time"] = (df.loc[no_status, "delivery_delta_hours"] <= 0).astype(float)

    # categorical derivations
    # s_trip_scope is NOT NULL DEFAULT 'ZONAL' in the schema, so this only
    # matters for a frame assembled some other way (tests, a future join).
    # Defaulting to ZONAL rather than leaving NaN keeps an unstamped row inside
    # the denominator instead of silently vanishing from every scope filter.
    df["trip_scope"] = df["trip_scope"].fillna("ZONAL")
    df["vehicle_category"] = df["vehicle_type"].map(_vehicle_category)
    df["own_market"] = df["own_market"].map(_own_market)
    df["lane"] = df["origin"].fillna("?") + " → " + df["destination"].fillna("?")

    # Ship-to site = a customer's specific delivery location. The TTA feed has no
    # native ship-to-party code, so we key it on consignee + destination
    # ("<customer> @ <city>"). Requires a consignee — a site without a customer
    # isn't meaningful, so it stays null when consignee is missing.
    df["ship_to_site"] = df["consignee"].fillna("?") + " @ " + df["destination"].fillna("?")
    df.loc[df["consignee"].isna(), "ship_to_site"] = np.nan

    # calendar keys
    d = df["dept_dt"]
    df["dept_date"] = d.dt.strftime("%Y-%m-%d")
    df["dept_hour"] = d.dt.hour
    df["dept_dow"] = d.dt.dayofweek  # 0=Mon
    df["dept_month"] = d.dt.strftime("%Y-%m")
    iso = d.dt.isocalendar()
    df["dept_week"] = iso["year"].astype("string") + "-W" + iso["week"].astype("string").str.zfill(2)
    for c in ("dept_date", "dept_month", "dept_week"):
        df.loc[d.isna(), c] = np.nan

    # offline geocoding of destinations (exact city, then pin-prefix centroid)
    # One point per destination, geocoded with its most common consignee pin:
    # the pin varies trip to trip, and keying on (destination, pin) split one
    # destination into several map bubbles (CRM BARA landed partly in Raigarh).
    # Trips with no destination name still fall back to their own pin.
    pins = df.dropna(subset=["destination", "pin_code"])
    top_pin = pins.groupby("destination")["pin_code"].agg(lambda s: s.value_counts().index[0])
    key = df["destination"].where(df["destination"].notna(), "\0pin:" + df["pin_code"].astype(str))
    uniq = df.assign(geo_key=key)[["geo_key", "destination", "pin_code"]].drop_duplicates("geo_key")
    coords = {r.geo_key: resolve(r.destination, top_pin.get(r.destination, r.pin_code)
                            if pd.notna(r.destination) else r.pin_code)
              for r in uniq.itertuples()}
    latlon = key.map(lambda k: coords.get(k, (None, None)))
    df["dest_lat"] = [p[0] for p in latlon]
    df["dest_lon"] = [p[1] for p in latlon]

    df = df.drop(columns=["transit_min", "detention_min", "moving_min",
                          "stoppage_min", "plant_vivo_min", "delivery_delta_min"])

    if store:
        _CACHE["df"] = df
        _CACHE["ts"] = now
    return df


# ----------------------------------------------------------------------
# Filters
# ----------------------------------------------------------------------

def apply_filters(df: pd.DataFrame, f: dict) -> pd.DataFrame:
    # Consignor scope is enforced by id (authoritative) — robust against
    # consignor-name collisions/renames, unlike the name-based `consignors`
    # filter below which serves the dashboard's own filter bar.
    if f.get("cnr_id") is not None:
        df = df[df["cnr_id"] == f["cnr_id"]]
    if f.get("date_from"):
        df = df[df["dept_dt"] >= pd.Timestamp(f["date_from"])]
    if f.get("date_to"):
        df = df[df["dept_dt"] < pd.Timestamp(f["date_to"]) + pd.Timedelta(days=1)]
    for param, col in [("transporters", "transporter"), ("destinations", "destination"),
                       ("origins", "origin"),
                       ("vehicle_categories", "vehicle_category"), ("own_market", "own_market"),
                       ("consignors", "consignor"),
                       # Additional exact-match list filters (partner Trip Analysis UI).
                       ("consignees", "consignee"), ("vehicles", "vehicle_no"),
                       ("drivers", "driver_name"), ("device_types", "device_type"),
                       ("asset_makes", "asset_make"),
                       # Lifecycle filters — let a caller ask for "delayed" or
                       # "closed" trips directly instead of pulling every row and
                       # filtering client-side (backs the drill-down API).
                       ("delivery_status", "delivery_status"),
                       ("trip_status", "trip_status"),
                       # Which feed the trip came from: ZONAL | LOCAL.
                       ("trip_scopes", "trip_scope")]:
        vals = f.get(param)
        if vals:
            if col in ("transporter", "consignee"):
                # transporter names are case-folded at load; consignee names are
                # matched case-insensitively like the Consignee pages (MySQL ci
                # collation), so a drill reconciles with the card it came from
                want = {str(v).strip().upper() for v in vals}
                df = df[df[col].str.strip().str.upper().isin(want)]
            else:
                df = df[df[col].isin(vals)]
    return df


def clean_records(df: pd.DataFrame, digits: int = 2) -> list[dict]:
    df = df.copy()
    for c in df.select_dtypes(include=["float"]).columns:
        df[c] = df[c].round(digits)
    for c in df.columns:
        if pd.api.types.is_datetime64_any_dtype(df[c]):
            df[c] = df[c].dt.strftime("%Y-%m-%d %H:%M")
    df = df.replace([np.inf, -np.inf], np.nan)
    return df.astype(object).where(pd.notna(df), None).to_dict("records")


# GPS compliance: a trip is compliant when the provider's GPS uptime meets the
# target. Only trips that report uptime count (the provider sends it once a trip
# has arrived; the LOCAL feed never does), so no data stays null, never 0%.
GPS_COMPLIANCE_TARGET = 90.0


def gps_compliance(s: pd.Series, target: float = GPS_COMPLIANCE_TARGET):
    s = pd.to_numeric(s, errors="coerce").dropna()
    return _rnd(100 * float((s >= target).mean())) if len(s) else None


def _otd(s: pd.Series):
    s = s.dropna()
    return round(100 * float(s.mean()), 1) if len(s) else None


def _rnd(v, d=1):
    try:
        if v is None or (isinstance(v, float) and np.isnan(v)):
            return None
        return round(float(v), d)
    except (TypeError, ValueError):
        return None


# ----------------------------------------------------------------------
# KPIs
# ----------------------------------------------------------------------

def _kpi_block(df: pd.DataFrame, gps_target: float = GPS_COMPLIANCE_TARGET) -> dict:
    if df.empty:
        return {}
    delayed = df.loc[df["is_on_time"] == 0, "delivery_delta_hours"].dropna()
    return {
        # per delivery from here down, as eTrans lists them; trips = distinct trip numbers
        "trips": int(df["trip_id"].nunique()),
        "deliveries": int(len(df)),
        "transporters": int(df["transporter"].nunique()),
        "vehicles": int(df["vehicle_no"].nunique()),
        "destinations": int(df["destination"].nunique()),
        "total_km": _rnd(df["distance_km"].sum(skipna=True, min_count=1), 0),
        "avg_km_per_trip": _rnd(df["distance_km"].mean(skipna=True)),
        "otd_pct": _otd(df["is_on_time"]),
        "avg_transit_hours": _rnd(df["transit_hours"].mean(skipna=True)),
        "median_transit_hours": _rnd(df["transit_hours"].median(skipna=True)),
        "avg_delay_when_late_hours": _rnd(delayed.mean()) if len(delayed) else None,
        "avg_detention_hours": _rnd(df["detention_hours"].mean(skipna=True)),
        "avg_plant_vivo_hours": _rnd(df["plant_vivo_hours"].mean(skipna=True)),
        "avg_dispatch_lead_hours": _rnd(df["dispatch_lead_hours"].mean(skipna=True)),
        "speed_violations": (None if not df["has_violation_data"].any()
                             else int(df["speed_violations"].sum())),
        "avg_violations_per_trip": _rnd(df.loc[df["has_violation_data"], "speed_violations"].mean()),
        "avg_gps_uptime": _rnd(df["gps_uptime"].mean(skipna=True)),
        "gps_compliance_pct": gps_compliance(df["gps_uptime"], gps_target),
        "avg_speed_kmph": _rnd(df["avg_speed_kmph"].mean(skipna=True)),
        # share among trips that record own/market (LOCAL trips don't)
        "market_share_pct": _rnd(100 * (df["own_market"].dropna() == "Market").mean()),
    }


def kpis(conn, f: dict) -> dict:
    df = apply_filters(load_df(conn), f)
    target = f.get("gps_target") or GPS_COMPLIANCE_TARGET
    cur = _kpi_block(df, target)
    prev = {}
    if not df.empty and df["dept_dt"].notna().any():
        if f.get("date_from") and f.get("date_to"):
            # the requested window, not the filtered rows' own span (a carrier
            # active Aug 1-11 must still be compared against Jul 1-31)
            start = pd.Timestamp(f["date_from"])
            span = pd.Timestamp(f["date_to"]) + pd.Timedelta(days=1) - start
        else:
            start, end = df["dept_dt"].min(), df["dept_dt"].max()
            span = max(end - start, pd.Timedelta(days=1))
        full = apply_filters(load_df(conn), {**f, "date_from": None, "date_to": None})
        prev_df = full[(full["dept_dt"] >= start - span) & (full["dept_dt"] < start)]
        prev = _kpi_block(prev_df, target)
    deltas = {}
    for k, v in cur.items():
        pv = prev.get(k)
        if isinstance(v, (int, float)) and isinstance(pv, (int, float)) and pv:
            deltas[k] = round(100 * (v - pv) / abs(pv), 1)
    # context for gps_compliance_pct (not KPIs themselves, so outside the drillable block)
    cur["gps_trips_measured"] = int(df["gps_uptime"].notna().sum()) if "gps_uptime" in df else 0
    cur["gps_target_pct"] = target
    return {"current": cur, "previous": prev, "delta_pct": deltas}


# ----------------------------------------------------------------------
# Time series / grouping / lanes
# ----------------------------------------------------------------------

def timeseries(conn, f: dict, granularity: str = "D") -> list[dict]:
    df = apply_filters(load_df(conn), f)
    if df.empty:
        return []
    key = {"D": "dept_date", "W": "dept_week", "M": "dept_month"}.get(granularity, "dept_date")
    g = df.groupby(key).agg(
        trips=("trip_id", "nunique"), deliveries=("trip_id", "size"),
        otd_pct=("is_on_time", _otd),
        avg_transit_hours=("transit_hours", "mean"),
        avg_detention_hours=("detention_hours", "mean"),
        total_km=("distance_km", lambda s: s.sum(min_count=1)),
        speed_violations=("speed_violations", lambda s: s.sum(min_count=1)),
        avg_dispatch_lead_hours=("dispatch_lead_hours", "mean"),
    ).reset_index().rename(columns={key: "period"}).sort_values("period")
    return clean_records(g)


def group_summary(conn, f: dict, by: str, min_trips: int = 1) -> list[dict]:
    df = apply_filters(load_df(conn), f)
    return _group_summary_df(df, resolve_group_field(by), min_trips)


def _group_summary_df(df: pd.DataFrame, by: str, min_trips: int = 1) -> list[dict]:
    if df.empty or by not in df.columns:
        return []
    sub = df.dropna(subset=[by])
    if sub.empty:
        return []
    g = sub.groupby(by).agg(
        trips=("trip_id", "nunique"), deliveries=("trip_id", "size"),
        otd_pct=("is_on_time", _otd),
        # trips behind otd_pct (count skips unknowns), so callers can pool OTD
        otd_known_trips=("is_on_time", "count"),
        avg_transit_hours=("transit_hours", "mean"),
        median_transit_hours=("transit_hours", "median"),
        avg_planned_transit_hours=("planned_transit_hours", "mean"),
        _sched_var=("sched_var_hours", "mean"),
        avg_detention_hours=("detention_hours", "mean"),
        avg_distance_km=("distance_km", "mean"),
        # null, not 0 km, for a group with no distance (LOCAL trips carry none)
        total_km=("distance_km", lambda s: s.sum(min_count=1)),
        avg_speed_kmph=("avg_speed_kmph", "mean"),
        speed_violations=("speed_violations", lambda s: s.sum(min_count=1)),
        _viol_n=("has_violation_data", "sum"),
        avg_gps_uptime=("gps_uptime", "mean"),
        vehicles=("vehicle_no", "nunique"),
        destinations=("destination", "nunique"),
    ).reset_index()
    g = g[g["trips"] >= min_trips]
    # per trip that reports violation telemetry (LOCAL trips carry none)
    g["violations_per_trip"] = (g["speed_violations"] / g["_viol_n"].replace(0, np.nan)).round(1)
    g = g.drop(columns="_viol_n")
    g["share_pct"] = (100 * g["deliveries"] / len(df)).round(1)
    # mean of each trip's own (transit - plan): subtracting two averages taken
    # over different trips (plan exists where transit doesn't) is not a variance
    g["schedule_variance_hours"] = g["_sched_var"].round(1)
    g = g.drop(columns="_sched_var")
    g = g.rename(columns={by: "name"})
    return clean_records(g.sort_values("trips", ascending=False))


# ----------------------------------------------------------------------
# Geo
# ----------------------------------------------------------------------

def geo_points(conn, f: dict) -> dict:
    df = apply_filters(load_df(conn), f)
    if df.empty:
        return {"origin": ORIGIN, "points": [], "unmapped": [], "mapped_pct": 0}
    mapped = df.dropna(subset=["dest_lat", "dest_lon"])
    pts = []
    if not mapped.empty:
        g = mapped.groupby(["destination", "dest_lat", "dest_lon"]).agg(
            trips=("trip_id", "nunique"), deliveries=("trip_id", "size"),
            otd_pct=("is_on_time", _otd),
            avg_transit_hours=("transit_hours", "mean"),
            avg_distance_km=("distance_km", "mean"),
            total_km=("distance_km", lambda s: s.sum(min_count=1)),
        ).reset_index()
        pts = clean_records(g)
    unmapped = (df[df["dest_lat"].isna()].groupby("destination").size()
                .sort_values(ascending=False))
    return {
        "origin": ORIGIN,
        "points": pts,
        "unmapped": [{"destination": k, "trips": int(v)} for k, v in unmapped.items()],
        "mapped_pct": round(100 * len(mapped) / len(df), 1) if len(df) else 0,
    }


# ----------------------------------------------------------------------
# Heatmaps / correlation
# ----------------------------------------------------------------------

def heatmap_dow_hour(conn, f: dict) -> dict:
    df = apply_filters(load_df(conn), f)
    sub = df.dropna(subset=["dept_dow", "dept_hour"])
    if sub.empty:
        return {"rows": DOW_NAMES, "cols": list(range(24)),
                "values": [[0] * 24 for _ in range(7)]}
    pivot = pd.crosstab(sub["dept_dow"], sub["dept_hour"]).reindex(
        index=range(7), columns=range(24), fill_value=0)
    return {"rows": DOW_NAMES, "cols": list(range(24)),
            "values": pivot.fillna(0).astype(int).values.tolist()}


def heatmap_pivot(conn, f: dict, rows: str, cols: str = "dept_month",
                  metric: str = "otd_pct", top: int = 12) -> dict:
    df = apply_filters(load_df(conn), f)
    if df.empty or rows not in df.columns or cols not in df.columns:
        return {"rows": [], "cols": [], "values": []}
    sub = df.dropna(subset=[rows, cols])
    if sub.empty:
        return {"rows": [], "cols": [], "values": []}
    top_rows = sub[rows].value_counts().head(top).index.tolist()
    sub = sub[sub[rows].isin(top_rows)]
    if metric == "trips":
        pivot = pd.crosstab(sub[rows], sub[cols])
    elif metric == "otd_pct":
        pivot = sub.pivot_table(index=rows, columns=cols, values="is_on_time", aggfunc="mean") * 100
    else:
        if metric not in NUMERIC_METRICS:
            return {"rows": [], "cols": [], "values": []}
        pivot = sub.pivot_table(index=rows, columns=cols, values=metric, aggfunc="mean")
    pivot = pivot.reindex(top_rows).round(1)
    # NaN cells must serialize as JSON null. Cast to object FIRST: on a float64
    # frame `.where(..., None)` silently coerces None back to NaN, which then
    # breaks response encoding (Starlette's JSONResponse uses allow_nan=False),
    # 500-ing any metric whose pivot has gaps. Same idiom as records() (L230).
    vals = pivot.astype(object).where(pd.notna(pivot), None).values.tolist()
    return {"rows": pivot.index.astype(str).tolist(),
            "cols": pivot.columns.astype(str).tolist(), "values": vals}


def correlation(conn, f: dict) -> dict:
    df = apply_filters(load_df(conn), f)
    cols = [c for c in NUMERIC_METRICS if c in df.columns and df[c].notna().sum() > 10]
    if len(cols) < 2:
        return {"labels": [], "values": []}
    cols = [c for c in cols if df[c].notna().sum() > 10]
    corr = df[cols].corr().round(2)
    # Cast to object before None-substitution so NaN correlations (a column with
    # zero variance yields NaN) serialize as null, not a JSON-invalid NaN.
    vals = corr.astype(object).where(pd.notna(corr), None).values.tolist()
    return {"labels": cols, "values": vals}


# ----------------------------------------------------------------------
# Distributions / box plots / outliers
# ----------------------------------------------------------------------

def distribution(conn, f: dict, metric: str, bins: int = 40) -> dict:
    df = apply_filters(load_df(conn), f)
    if metric not in NUMERIC_METRICS or metric not in df.columns:
        return {"stats": {}, "histogram": [], "ecdf": []}
    s = df[metric].dropna().astype(float)
    if not len(s):
        return {"stats": {}, "histogram": [], "ecdf": []}
    stats = {
        "count": int(len(s)), "mean": _rnd(s.mean(), 2), "median": _rnd(s.median(), 2),
        "std": _rnd(s.std(), 2), "min": _rnd(s.min(), 2), "max": _rnd(s.max(), 2),
        "p10": _rnd(s.quantile(0.10), 2), "p90": _rnd(s.quantile(0.90), 2),
        "p95": _rnd(s.quantile(0.95), 2), "skew": _rnd(s.skew(), 2) if len(s) > 2 else None,
    }
    # histogram bins
    counts, edges = np.histogram(s, bins=min(bins, max(int(len(s) ** 0.5) + 1, 5)))
    histogram = [{"bin_start": _rnd(edges[i], 2), "bin_end": _rnd(edges[i + 1], 2),
                  "mid": _rnd((edges[i] + edges[i + 1]) / 2, 2), "count": int(c)}
                 for i, c in enumerate(counts)]
    # ECDF, downsampled to <= 300 points
    sv = np.sort(s.values)
    n = len(sv)
    idx = np.unique(np.linspace(0, n - 1, min(n, 300)).astype(int))
    ecdf = [{"value": _rnd(sv[i], 2), "pct": _rnd(100 * (i + 1) / n)} for i in idx]
    return {"stats": stats, "histogram": histogram, "ecdf": ecdf}


def boxplot(conn, f: dict, group_by: str, metric: str, top: int = 10) -> list[dict]:
    df = apply_filters(load_df(conn), f)
    if group_by not in GROUP_FIELDS or metric not in NUMERIC_METRICS:
        return []
    sub = df[[group_by, metric]].dropna()
    if sub.empty:
        return []
    top_groups = sub[group_by].value_counts().head(top).index.tolist()
    out = []
    for grp in top_groups:
        v = sub.loc[sub[group_by] == grp, metric].astype(float)
        q1, med, q3 = v.quantile(0.25), v.quantile(0.5), v.quantile(0.75)
        iqr = q3 - q1
        lo = float(v[v >= q1 - 1.5 * iqr].min())
        hi = float(v[v <= q3 + 1.5 * iqr].max())
        fliers = v[(v < lo) | (v > hi)]
        out.append({
            "group": str(grp), "count": int(len(v)),
            "min": _rnd(v.min(), 2), "max": _rnd(v.max(), 2),
            "q1": _rnd(q1, 2), "median": _rnd(med, 2), "q3": _rnd(q3, 2),
            "whisker_lo": _rnd(lo, 2), "whisker_hi": _rnd(hi, 2),
            "mean": _rnd(v.mean(), 2),
            "outliers": [_rnd(x, 2) for x in fliers.sample(min(len(fliers), 25), random_state=7)],
        })
    return out


def outliers(conn, f: dict, z_threshold: float = 3.0, min_lane_trips: int = 8) -> list[dict]:
    df = apply_filters(load_df(conn), f)
    sub = df.dropna(subset=["transit_hours", "destination"]).copy()
    if sub.empty:
        return []
    # baseline per feed + destination: LOCAL short-haul and ZONAL trips to the
    # same destination are different journeys, one mean would mislabel both
    grp = sub.groupby(["trip_scope", "destination"])["transit_hours"]
    counts, mean, std = grp.transform("count"), grp.transform("mean"), grp.transform("std")
    sub["lane_mean_transit"] = mean.round(1)
    sub["z_score"] = ((sub["transit_hours"] - mean) / std.replace(0, np.nan)).round(2)
    flagged = sub[(counts >= min_lane_trips) & (sub["z_score"].abs() >= z_threshold)]
    cols = ["trip_id", "leg", "dept_dt", "transporter", "vehicle_no", "destination", "distance_km",
            "transit_hours", "lane_mean_transit", "z_score", "delivery_status", "driver_name"]
    flagged = flagged[cols].sort_values("z_score", key=lambda s: s.abs(), ascending=False).head(200)
    return clean_records(flagged)


# ----------------------------------------------------------------------
# Fleet / funnel / meta / records
# ----------------------------------------------------------------------

def fleet(conn, f: dict) -> dict:
    df = apply_filters(load_df(conn), f)
    out = {
        "vehicle_category": _group_summary_df(df, "vehicle_category"),
        "own_market": _group_summary_df(df, "own_market"),
        "device_type": _group_summary_df(df, "device_type"),
        "asset_make": _group_summary_df(df.dropna(subset=["asset_make"]), "asset_make"),
        "top_violating_vehicles": [],
        "low_gps_vehicles": [],
    }
    if df.empty:
        return out
    veh = df.dropna(subset=["vehicle_no"]).groupby("vehicle_no").agg(
        trips=("trip_id", "nunique"), deliveries=("trip_id", "size"), violations=("speed_violations", lambda s: s.sum(min_count=1)),
        avg_gps_uptime=("gps_uptime", "mean"),
        total_km=("distance_km", lambda s: s.sum(min_count=1)),
        transporter=("transporter", "first"),
    ).reset_index()
    out["top_violating_vehicles"] = clean_records(
        veh.sort_values("violations", ascending=False).head(15))
    # "at least 2" must count uptime readings, not trips (a vehicle with 29
    # trips but one reading is a single sample)
    readings = veh["vehicle_no"].map(df.groupby("vehicle_no")["gps_uptime"].count())
    low_gps = veh[veh["avg_gps_uptime"].notna() & (veh["avg_gps_uptime"] < 80) & (readings >= 2)]
    out["low_gps_vehicles"] = clean_records(low_gps.sort_values("avg_gps_uptime").head(15))
    return out


def funnel(conn, f: dict) -> list[dict]:
    df = apply_filters(load_df(conn), f)
    stages = [
        ("Booked", int(df["booking_dt"].notna().sum())),
        ("Departed plant", int(df["dept_dt"].notna().sum())),
        ("Arrived at destination", int(df["ata_dt"].notna().sum())),
        ("Unloaded (gate-out)", int(df["ata_out_dt"].notna().sum())),
        ("Trip closed", int(df["closing_dt"].notna().sum())),
        ("Delivery status recorded", int(df["delivery_status"].notna().sum())),
    ]
    return [{"stage": s, "count": c} for s, c in stages]


def meta(conn, f: dict | None = None) -> dict:
    # Apply the (consignor-)scoped filter before deriving option lists, so a
    # scoped caller never sees another consignor's transporters/destinations/
    # names in the filter dropdowns.
    df = apply_filters(load_df(conn), f) if f else load_df(conn)
    if df.empty:
        return {"rows": 0, "date_min": None, "date_max": None, "transporters": [],
                "destinations": [], "vehicle_categories": [], "consignors": [],
                "own_market": []}
    return {
        "rows": int(len(df)),
        "date_min": str(df["dept_dt"].min().date()) if df["dept_dt"].notna().any() else None,
        "date_max": str(df["dept_dt"].max().date()) if df["dept_dt"].notna().any() else None,
        "transporters": sorted(df["transporter"].dropna().unique().tolist()),
        "destinations": df["destination"].dropna().value_counts().index.tolist(),
        "vehicle_categories": sorted(df["vehicle_category"].dropna().unique().tolist()),
        "consignors": sorted(df["consignor"].dropna().unique().tolist()),
        "own_market": sorted(df["own_market"].dropna().unique().tolist()),
        "trip_scopes": sorted(df["trip_scope"].dropna().unique().tolist()),
    }


RECORD_COLS = [
    "trip_id", "leg", "dept_dt", "transporter", "vehicle_no", "vehicle_category",
    "own_market", "consignor", "consignee", "origin", "destination", "driver_name",
    "eta_dt", "ata_dt", "closing_dt", "delivery_status", "transit_hours",
    "planned_transit_hours", "detention_hours", "distance_km", "avg_speed_kmph",
    "speed_violations", "gps_uptime", "trip_status", "trip_closed_reason",
    "trip_scope",
    # appended (existing columns keep their order): the per-trip stamps behind
    # the funnel's "Booked" and "Unloaded (gate-out)" stages, so they can be audited
    "booking_dt", "ata_out_dt",
]


def records(conn, f: dict, limit: int = 500) -> dict:
    df = apply_filters(load_df(conn), f)
    limit = min(max(limit, 1), 5000)
    total = int(len(df))
    sub = df.sort_values("dept_dt", ascending=False).head(limit)
    return {"total": total, "returned": int(len(sub)),
            "rows": clean_records(sub[RECORD_COLS])}


# ----------------------------------------------------------------------
# Drill-down (rows behind one KPI) — see services/drilldown_catalog.py
# ----------------------------------------------------------------------
# `records()` above stays as-is: it is the Data Explorer's feed and returns all
# 24 RECORD_COLS. A drill returns only the columns its catalog spec declares —
# identity plus the one metric that drives the KPI — so the number the user
# clicked is the column they land on.

_LINK_KEY_RE = re.compile(r"\{(\w+)\}")


def _drill_columns(spec, available) -> list[str]:
    """Declared columns, plus any key the row_link template interpolates.

    An entity drill shows `driver_name` but links on `driver_id`; without this
    the id would be dropped from the payload and every row would be unclickable.
    """
    keys = [c["key"] for c in spec.columns]
    # Rows are deliveries: show the delivery number next to the trip number so
    # a multi-drop trip's two rows are told apart, not mistaken for duplicates.
    if "trip_id" in keys and "leg" not in keys:
        keys.insert(keys.index("trip_id") + 1, "leg")
    keys += _LINK_KEY_RE.findall(spec.row_link or "")
    seen, out = set(), []
    for k in keys:
        if k not in seen and k in available:
            seen.add(k)
            out.append(k)
    return out


def drill(conn, f: dict, spec, mode: str = "exceptions", limit: int = 100,
          offset: int = 0, sort: str | None = None, order: str | None = None) -> dict:
    """Rows behind one KPI, narrowed and ordered by its catalog spec.

    `total` is the set the KPI is computed over *before* the exception mask, so a
    caller can always reconcile the drawer against the tile it opened from:
    `matched / total` is exactly the KPI's failing share.
    """
    df = apply_filters(load_df(conn), f)
    sort_col = sort or spec.sort
    ascending = (order or spec.order) == "asc"

    # Entity KPIs count distinct things, so their "rows" are grouped entities and
    # the KPI's own value is the row count itself.
    if spec.row_type == "entity":
        rows = _group_summary_df(df, spec.group_by, 1)
        if sort_col and rows and sort_col in rows[0]:
            rows.sort(key=lambda r: (r.get(sort_col) is None, r.get(sort_col)),
                      reverse=not ascending)
        total = matched = len(rows)
        page = rows[offset:offset + limit]
        keep = _drill_columns(spec, set(rows[0]) if rows else set())
        page = [{k: r.get(k) for k in keep} for r in page]
        return {"total": total, "matched": matched, "returned": len(page), "rows": page}

    # Narrow to the KPI's own denominator first — `_otd` and every `mean(skipna)`
    # ignore nulls, so "all rows behind this KPI" means the rows it actually
    # averaged, not every filtered trip. Skipping this makes matched/total
    # disagree with the tile (e.g. OTD 94.8% reading as 4.0% late, not 5.2%).
    if spec.denominator is not None and not df.empty:
        df = df[spec.denominator(df)]
    total = int(len(df))

    sub = df
    if mode != "all" and spec.mask is not None and not df.empty:
        sub = df[spec.mask(df)]
    matched = int(len(sub))

    if sort_col and sort_col in sub.columns:
        # na_position last in both directions: a null metric is never the "worst"
        # offender, and surfacing nulls first would bury the rows that matter.
        sub = sub.sort_values(sort_col, ascending=ascending, na_position="last")

    page = sub.iloc[offset:offset + limit]
    keep = _drill_columns(spec, set(sub.columns))
    return {"total": total, "matched": matched, "returned": int(len(page)),
            "rows": clean_records(page[keep]) if keep else []}
