"""Operations KPIs: cycle-time split, weekly route performance, SDA compliance by
destination / consignee, turnaround time, unloading at consignee, best vs worst vendors.

All read the shared trip frame (tta_dashboard.load_df) after apply_filters, so the
consignor scope, the one-feed rule and the departure-date window are the same as on
every other page. Words on the page are business terms: "typical" = median,
"9 in 10 within" = 90th percentile.

SDA (standard days allowed) does not exist in the feed. It is derived from the ETA:
the provider sets ETA = departure + whole days on 84% of zonal trips, and per
destination the most common gap matched the customer's SDA on every destination
checked (2026-10-15: Dankuni 2d, Sanand 6d, Medchal 6d, Varanasi 4d, Bidadi 4d,
Berhampur Court 3d). A destination gets an SDA only when enough trips agree.
"""
import numpy as np
import pandas as pd

from backend.app.services.tta_dashboard import apply_filters, load_df, one_per_trip, trip_counts

SDA_LOOKBACK_DAYS = 90
SDA_MIN_TRIPS = 5
SDA_MIN_AGREE = 0.6        # share of a destination's ETAs on the most common whole-day gap
MIN_LANE_TRIPS = 5         # route performance: lanes with this many completed trips in the week
MIN_VENDOR_TRIPS = 5       # best / worst vendors and "best transporter" on a lane
RELIABLE_RATIO = 1.25      # 9-in-10 time / typical time: up to 1.25 = reliable
VARIABLE_RATIO = 1.6       # up to 1.6 = variable, above = unpredictable
MULTI_LEG_NOTE = ("Counted per delivery: a multi-drop trip counts once per drop where its legs are stored "
                  "(trips loaded from 15 Oct 2026 on, or re-pulled); a trip loaded earlier counts its one stored drop.")


def _r(v, d=1):
    return None if v is None or pd.isna(v) else round(float(v), d)


def _typical(s):
    s = pd.Series(s).dropna()
    return _r(s.median(), 2) if len(s) else None


def _nine_in_ten(s):
    s = pd.Series(s).dropna()
    return _r(s.quantile(0.9), 2) if len(s) else None


def _pct(num, den, d=1):
    return _r(100.0 * num / den, d) if den else None


def _completed(df):
    """Arrived with a positive transit time (0 = force-closed, already NaN in load_df)."""
    return df[df["ata_dt"].notna() & df["transit_hours"].notna()]


def _lane(df):
    return (df["origin"].fillna("?").str.strip().str.upper() + " → "
            + df["destination"].fillna("?").str.strip().str.upper())


def frame(conn, f: dict) -> pd.DataFrame:
    return apply_filters(load_df(conn), f)


def deliveries(conn, df: pd.DataFrame) -> pd.DataFrame:
    """One row per delivery — which load_df now returns for every page.

    This used to expand trips into their tta_trip_legs rows here, for the four
    Operations KPIs that counted per delivery before the rest of the app did.
    The shared frame is per delivery since 2026-10-18; expanding it again
    would duplicate every multi-drop delivery. Kept so callers read the same."""
    return df


def _undated(f: dict) -> dict:
    return {**f, "date_from": None, "date_to": None}


# ---------------------------------------------------------------- SDA from ETA
def sda_by_destination(conn, f: dict) -> dict:
    """destination -> {sda_days, agree_pct, trips} from the ETA gaps of the
    SDA_LOOKBACK_DAYS before the window end (or the last departure)."""
    hist = frame(conn, _undated(f))
    if hist.empty:
        return {}
    hist = deliveries(conn, hist)
    end = pd.Timestamp(f["date_to"]) + pd.Timedelta(days=1) if f.get("date_to") else hist["dept_dt"].max()
    hist = hist[(hist["dept_dt"] < end) & (hist["dept_dt"] >= end - pd.Timedelta(days=SDA_LOOKBACK_DAYS))]
    gap = hist["planned_transit_hours"]  # ETA - departure, NaN when ETA <= departure
    h = hist.assign(gap=gap, dest=hist["destination"].str.strip().str.upper()).dropna(subset=["gap", "dest"])
    out = {}
    for dest, g in h.groupby("dest"):
        if len(g) < SDA_MIN_TRIPS:
            continue
        whole = g["gap"][np.isclose(g["gap"] % 24, 0) | np.isclose(g["gap"] % 24, 24)]
        if whole.empty:
            continue
        mode = whole.round().mode().iloc[0]
        agree = float((g["gap"].round() == mode).mean())
        if agree >= SDA_MIN_AGREE:
            out[dest] = {"sda_days": int(round(mode / 24)), "agree_pct": _r(100 * agree), **trip_counts(g)}
    return out


# ---------------------------------------------------------------- 1. cycle-time split
def cycle_split(conn, f: dict, outcome: str = "all") -> dict:
    from backend.app.services.route_insights import _fence_origin_minutes
    df = _completed(frame(conn, f))
    df = df[df["ata_out_dt"].notna()]                      # unloaded = the cycle is closed
    if outcome == "on_time":
        df = df[df["is_on_time"] == 1]
    elif outcome == "late":
        df = df[df["is_on_time"] == 0]
    core = {"booking_to_dispatch": "plant_vivo_hours", "driving": "run_hours",
            "stoppage": "stop_hours", "unloading_wait": "detention_hours"}
    df = df.dropna(subset=list(core.values()))
    fence = _fence_origin_minutes(conn, df["trip_id"].tolist()) if len(df) else {}
    df = df.assign(origin_hold=df["trip_id"].map(fence).astype(float) / 60.0)
    with_fence = int(df["origin_hold"].notna().sum())
    use_origin = len(df) > 0 and with_fence >= 0.8 * len(df)
    if use_origin:
        df = df[df["origin_hold"].notna()]
    cols = {"booking_to_dispatch": "plant_vivo_hours", "origin_hold": "origin_hold",
            "driving": "run_hours", "stoppage": "stop_hours", "unloading_wait": "detention_hours"}
    total = sum(df[c].sum() for k, c in cols.items() if k != "origin_hold" or use_origin)
    stages = []
    for key, c in cols.items():
        if key == "origin_hold" and not use_origin:
            stages.append({"stage": key, "share_pct": None, "typical_hours": None,
                           "note": f"measured on {with_fence} of {len(df)} trips; shown only when 80%+ have it"})
            continue
        stages.append({"stage": key, "share_pct": _pct(df[c].sum(), total),
                       "typical_hours": _typical(df[c])})
    return {**trip_counts(df), "outcome": outcome, "stages": stages,
            "in_transit_share_pct": _pct(df["run_hours"].sum() + df["stop_hours"].sum(), total),
            "notes": ["Parking (park-in to works-in) has no source data and is not included.",
                      "Booking to dispatch is the provider's plant vivo: time from booking to departure."]}


# ---------------------------------------------------------------- 2. weekly route performance
def _predictability(typical, nine):
    if not typical or nine is None:
        return None
    r = nine / typical
    return "reliable" if r <= RELIABLE_RATIO else ("variable" if r <= VARIABLE_RATIO else "unpredictable")


def _best_carrier(g):
    rows = []
    for name, c in g.groupby("transporter"):
        known = c["is_on_time"].dropna()
        if len(c) >= MIN_VENDOR_TRIPS and len(known):
            rows.append((name, _pct(known.sum(), len(known)), c["transit_hours"].median(), len(c)))
    if not rows:
        return None, 0
    rows.sort(key=lambda x: (-x[1], x[2], -x[3]))
    n, otd, typ, trips = rows[0]
    return {"name": n, "on_time_pct": otd, "typical_hours": _r(typ, 2), "trips": trips}, len(rows) - 1


def route_performance(conn, f: dict) -> dict:
    full = _completed(frame(conn, _undated(f)))
    if full.empty:
        return {"lanes": [], "week": None}
    end = (pd.Timestamp(f["date_to"]) if f.get("date_to") else full["dept_dt"].max()).normalize() + pd.Timedelta(days=1)
    this = full[(full["dept_dt"] >= end - pd.Timedelta(days=7)) & (full["dept_dt"] < end)]
    prev = full[(full["dept_dt"] >= end - pd.Timedelta(days=14)) & (full["dept_dt"] < end - pd.Timedelta(days=7))]
    this, prev = this.assign(lane=_lane(this)), prev.assign(lane=_lane(prev))
    pcount = prev.groupby("lane").size()
    potd = prev.groupby("lane")["is_on_time"].mean() * 100
    lanes = []
    for lane, g in this.groupby("lane"):
        if len(g) < MIN_LANE_TRIPS:
            continue
        known = g["is_on_time"].dropna()
        otd = _pct(known.sum(), len(known))
        typ, nine = _typical(g["transit_hours"]), _nine_in_ten(g["transit_hours"])
        best, others = _best_carrier(g)
        pn = int(pcount.get(lane, 0))
        lanes.append({
            "lane": lane, "origin": g["origin"].iloc[0], "destination": g["destination"].iloc[0],
            **trip_counts(g), "per_day": _r(len(g) / 7), "share_pct": _pct(len(g), len(this)),
            "trips_prev_week": pn, "trips_change_pct": _pct(len(g) - pn, pn) if pn else None,
            "on_time_pct": otd, "on_time_trips": int(len(known)),
            "on_time_change_pts": _r(otd - potd[lane]) if otd is not None and lane in potd and pd.notna(potd[lane]) else None,
            "typical_hours": typ, "nine_in_ten_hours": nine,
            "spread_hours": _r(nine - typ, 1) if typ is not None and nine is not None else None,
            "predictability": _predictability(typ, nine),
            "best_transporter": best, "other_ranked_transporters": others,
        })
    lanes.sort(key=lambda x: -x["trips"])
    return {"week": {"from": (end - pd.Timedelta(days=7)).strftime("%Y-%m-%d"),
                     "to": (end - pd.Timedelta(days=1)).strftime("%Y-%m-%d")},
            "trips_this_week": int(len(this)), "trips_prev_week": int(len(prev)), "lanes": lanes,
            "rules": {"min_lane_trips": MIN_LANE_TRIPS, "min_transporter_trips": MIN_VENDOR_TRIPS,
                      "reliable_up_to": RELIABLE_RATIO, "variable_up_to": VARIABLE_RATIO}}


# ---------------------------------------------------------------- 3/4. SDA compliance
def compliance(conn, f: dict, by: str = "destination") -> dict:
    col = {"destination": "destination", "consignee": "consignee"}[by]
    sda = sda_by_destination(conn, f)
    df = _completed(deliveries(conn, frame(conn, f)))
    df = df.assign(dest=df["destination"].str.strip().str.upper(),
                   key=df[col].fillna("").str.strip())
    df = df[df["key"] != ""]
    df["sda_hours"] = df["dest"].map(lambda d: sda[d]["sda_days"] * 24 if d in sda else np.nan)
    df["used"] = df["transit_hours"] / df["sda_hours"]
    rows = []
    for key, g in df.groupby("key"):
        s = g.dropna(subset=["sda_hours"])
        sdas = sorted(set((s["sda_hours"] / 24).astype(int)))
        used = s["used"].median() if len(s) else np.nan
        rows.append({
            by: key, **trip_counts(g), "trips_with_sda": int(len(s)),
            "sda_days": sdas[0] if len(sdas) == 1 else None, "sda_varies": len(sdas) > 1,
            "typical_transit_hours": _typical(g["transit_hours"]),
            "sda_used_pct": _r(100 * used) if pd.notna(used) else None,
            "over_sda": bool(used > 1) if pd.notna(used) else None,
            "trips_within_sda_pct": _pct((s["used"] <= 1).sum(), len(s)),
            "typical_km": _typical(g["distance_km"]) if by == "destination" else None,
            "typical_unloading_wait_hours": _typical(g["detention_hours"]) if by == "consignee" else None,
        })
    rated = [r for r in rows if r["sda_used_pct"] is not None]
    rows.sort(key=lambda r: (r["sda_used_pct"] is None, -(r["sda_used_pct"] or 0)))
    return {"by": by, "counted": "deliveries", "groups": len(rows), "groups_with_sda": len(rated),
            "groups_within_sda": sum(1 for r in rated if not r["over_sda"]),
            "trips_to_groups_over_sda": sum(r["trips_with_sda"] for r in rated if r["over_sda"]),
            "rows": rows,
            "rules": {"sda": "from the ETA: most common whole-day ETA-minus-departure per destination",
                      "lookback_days": SDA_LOOKBACK_DAYS, "min_trips": SDA_MIN_TRIPS,
                      "min_agree_pct": int(100 * SDA_MIN_AGREE)},
            "notes": [MULTI_LEG_NOTE]}


# ---------------------------------------------------------------- 5. turnaround time
TAT_GROUPS = {"transporter": "transporter", "route": "lane", "destination": "destination",
              "customer": "consignee", "works": "origin", "vehicle_type": "vehicle_type"}


def _buckets(s, edges, labels):
    c = pd.cut(s.dropna(), bins=edges, labels=labels, right=True, include_lowest=True)
    vc = c.value_counts()
    n = int(s.notna().sum())
    return [{"bucket": l, "trips": int(vc.get(l, 0)), "share_pct": _pct(vc.get(l, 0), n)} for l in labels]


def tat(conn, f: dict, group_by: str = "transporter", target_hours: float = 12) -> dict:
    df = frame(conn, f)
    df = df.assign(lane=_lane(df),
                   full_cycle_hours=(df["ata_out_dt"] - df["booking_dt"]).dt.total_seconds() / 3600.0)
    df.loc[df["full_cycle_hours"] <= 0, "full_cycle_hours"] = np.nan
    plant = df["plant_vivo_hours"]
    within = plant.dropna() <= target_hours
    col = TAT_GROUPS[group_by]
    rows = []
    for key, g in df.dropna(subset=[col]).groupby(col):
        p = g["plant_vivo_hours"].dropna()
        known = g["is_on_time"].dropna()
        rows.append({"name": key, **trip_counts(g),
                     "plant_typical_hours": _typical(p), "plant_nine_in_ten_hours": _nine_in_ten(p),
                     "within_target_pct": _pct((p <= target_hours).sum(), len(p)),
                     "full_cycle_typical_hours": _typical(g["full_cycle_hours"]),
                     "full_cycle_nine_in_ten_hours": _nine_in_ten(g["full_cycle_hours"]),
                     "late_pct": _pct((known == 0).sum(), len(known)),
                     "unloading_wait_typical_hours": _typical(g["detention_hours"])})
    rows.sort(key=lambda r: (r["plant_typical_hours"] is None, -(r["plant_typical_hours"] or 0)))
    return {
        "group_by": group_by, "target_hours": target_hours, **trip_counts(df),
        "plant": {"trips": int(plant.notna().sum()), "typical_hours": _typical(plant),
                  "nine_in_ten_hours": _nine_in_ten(plant),
                  "within_target_pct": _pct(within.sum(), len(within)), "held_longer": int((~within).sum()),
                  "buckets": _buckets(plant, [0, 6, 12, 24, 48, np.inf], ["≤6h", "6-12h", "12-24h", "1-2 days", ">2 days"])},
        "full_cycle": {"trips": int(df["full_cycle_hours"].notna().sum()),
                       "typical_hours": _typical(df["full_cycle_hours"]),
                       "nine_in_ten_hours": _nine_in_ten(df["full_cycle_hours"]),
                       "buckets": _buckets(df["full_cycle_hours"] / 24, [0, 2, 4, 7, 14, np.inf],
                                           ["≤2 days", "2-4 days", "4-7 days", "7-14 days", ">14 days"])},
        "rows": rows,
        "notes": ["Plant time = the provider's plant vivo, which equals booking to departure on every trip that has it.",
                  "Full cycle = booking to release at the consignee (gate-out after unloading).",
                  "Parking (park-in to works-in) has no source data and is not included.", MULTI_LEG_NOTE]}


# ---------------------------------------------------------------- 6. unloading at consignee
def unloading(conn, f: dict, limit_hours: float = 6) -> dict:
    df = deliveries(conn, frame(conn, f))
    a = df[df["ata_dt"].notna() & df["detention_hours"].notna()]
    w = a["detention_hours"]
    over = a[w > limit_hours]
    top = []
    for name, g in a.dropna(subset=["consignee"]).groupby("consignee"):
        n_over = int((g["detention_hours"] > limit_hours).sum())
        if n_over:
            top.append({"consignee": name, "over_limit": n_over, "arrivals": int(len(g)),
                        "typical_wait_hours": _typical(g["detention_hours"])})
    top.sort(key=lambda r: (-r["over_limit"], -r["arrivals"]))
    return {"limit_hours": limit_hours, "counted": "deliveries", "arrivals": int(len(a)),
            "within_limit": int((w <= limit_hours).sum()), "over_limit": int(len(over)),
            "within_limit_pct": _pct((w <= limit_hours).sum(), len(a)), "typical_wait_hours": _typical(w),
            "buckets": _buckets(w, [0, 2, 4, 6, 8, 12, np.inf], ["<2h", "2-4h", "4-6h", "6-8h", "8-12h", "12h+"]),
            "top_consignees_over_limit": top[:10],
            "notes": ["Wait = arrival at the consignee to release (gate-out). A 0 with no release time is unknown, not a zero wait.",
                      MULTI_LEG_NOTE]}


# ---------------------------------------------------------------- 7. best vs worst vendors
def vendors(conn, f: dict, by: str = "route", key: str | None = None, min_trips: int = MIN_VENDOR_TRIPS) -> dict:
    df = deliveries(conn, frame(conn, f))
    df = df[df["is_on_time"].notna()].assign(lane=_lane(df))
    col = "lane" if by == "route" else "consignee"
    options = [{"key": k, **trip_counts(g), "vendors": int(g["transporter"].nunique())}
               for k, g in df.dropna(subset=[col]).groupby(col)]
    options.sort(key=lambda o: -o["trips"])
    if key:
        df = df[df[col] == key]
    rows = [{"transporter": t, **trip_counts(g), "on_time_pct": _pct(g["is_on_time"].sum(), len(g))}
            for t, g in df.dropna(subset=["transporter"]).groupby("transporter")]
    ranked = [r for r in rows if r["trips"] >= min_trips]
    best = sorted(ranked, key=lambda r: (-r["on_time_pct"], -r["trips"]))[:5]
    names = {r["transporter"] for r in best}  # with few ranked vendors, never list one as both
    worst = [r for r in sorted(ranked, key=lambda r: (r["on_time_pct"], -r["trips"])) if r["transporter"] not in names][:5]
    return {"by": by, "key": key, "counted": "deliveries", **trip_counts(df), "vendors": len(rows), "ranked": len(ranked),
            "too_few_trips": len(rows) - len(ranked), "min_trips": min_trips,
            "best": best, "worst": worst, "options": options[:200],
            "notes": ["On time = the provider's delivery status (or, without one, delivery delta ≤ 0) over trips that have it.",
                      "A vendor on several lanes is counted once: trips are summed and the percentage recomputed."]}


# ---------------------------------------------------------------------------
# Hired vs owned vehicles
# ---------------------------------------------------------------------------
# The provider marks each zonal trip's vehicle as "Own" (the transporter's own
# truck) or "Market" (hired in). Measured 2026-10-15: filled on 7,922 of 7,922
# zonal trips (363 own, 7,559 market), on 0 local trips, and no vehicle is ever
# both. Only 2 transporters run owned trucks and only one runs both kinds, so a
# plain owned-vs-hired comparison mostly compares that transporter with the
# rest; the like-for-like block compares the two kinds inside one transporter
# on the lanes it runs both on.
FLEET_LABEL = {"Own": "Owned", "Market": "Hired"}
MIN_FLEET_TRIPS = MIN_VENDOR_TRIPS     # a transporter needs this many of each kind to be compared


def _fleet_stats(g: pd.DataFrame) -> dict:
    done = _completed(g)
    ot = done["is_on_time"].dropna()
    viol = g[g["has_violation_data"]] if "has_violation_data" in g else g.iloc[0:0]
    return {
        **trip_counts(g), "completed": int(len(done)),
        "vehicles": int(g["vehicle_no"].nunique()), "transporters": int(g["transporter"].nunique()),
        "on_time_pct": _pct(ot.sum(), len(ot)),
        "typical_transit_hours": _typical(done["transit_hours"]),
        "nine_in_ten_transit_hours": _nine_in_ten(done["transit_hours"]),
        "typical_unloading_hours": _typical(g["detention_hours"]),
        "typical_plant_hours": _typical(g["plant_vivo_hours"]),
        "gps_uptime_pct": _typical(g["gps_uptime"]),
        "speed_violations_per_trip": _r(viol["speed_violations"].mean(), 2) if len(viol) else None,
    }


def fleet_mix(conn, f: dict) -> dict:
    """Hired (market) vs owned vehicles: share of trips, who runs which, how each
    performs, a like-for-like comparison inside mixed transporters, and the
    weekly hired share."""
    df = frame(conn, f)
    known = df[df["own_market"].isin(FLEET_LABEL)]
    reported = bool(len(known))
    out = {
        "field_reported": reported, **trip_counts(df), "unknown_trips": int(len(df) - len(known)),
        "owned": None, "hired": None, "performance": [], "like_for_like": [],
        "by_transporter": [], "by_lane": [], "weekly": [],
        "notes": [
            "Owned / hired is the provider's service-provider mark on the vehicle (\"Own\" / \"Market\").",
            "On time = the provider's delivery status over completed trips that have it.",
            "A transporter is compared like for like only with 5+ trips of each kind, on lanes where it ran both.",
            "Transporter names that differ only in spelling or punctuation (e.g. 'SAIZAR Enterprise Pvt. Ltd.' and "
            "'SAIZAR ENTERPRISES PVT. LTD') are counted separately, as on every other page, until an alias list exists.",
        ],
    }
    if not reported:
        out["notes"].insert(0, "The provider does not report owned / hired on this feed, so the KPI has no value here.")
        return out

    by_kind = {FLEET_LABEL[k]: _fleet_stats(g) for k, g in known.groupby("own_market")}
    for name in ("Owned", "Hired"):
        s = by_kind.get(name) or _fleet_stats(known.iloc[0:0])
        s["share_pct"] = _pct(s["trips"], len(known))
        out[name.lower()] = {k: s[k] for k in ("trips", "share_pct", "vehicles", "transporters")}
        out["performance"].append({"fleet": name, **s})

    known = known.assign(lane=_lane(known), kind=known["own_market"].map(FLEET_LABEL))

    # like for like: one transporter, both kinds, lanes where it ran both
    for t, g in known.dropna(subset=["transporter"]).groupby("transporter"):
        counts = g["kind"].value_counts()
        if counts.get("Owned", 0) < MIN_FLEET_TRIPS or counts.get("Hired", 0) < MIN_FLEET_TRIPS:
            continue
        both = g.groupby("lane")["kind"].nunique()
        shared = g[g["lane"].isin(both[both == 2].index)]
        out["like_for_like"].append({
            "transporter": t, "shared_lanes": int(both.eq(2).sum()),
            "fleets": [{"fleet": k, **_fleet_stats(s)} for k, s in shared.groupby("kind")],
        })

    rows = []
    for t, g in known.dropna(subset=["transporter"]).groupby("transporter"):
        c = g["kind"].value_counts()
        rows.append({"transporter": t, **trip_counts(g),
                     "owned_trips": int(c.get("Owned", 0)), "hired_trips": int(c.get("Hired", 0)),
                     "hired_pct": _pct(c.get("Hired", 0), len(g)),
                     "owned_vehicles": int(g.loc[g["kind"] == "Owned", "vehicle_no"].nunique()),
                     "hired_vehicles": int(g.loc[g["kind"] == "Hired", "vehicle_no"].nunique())})
    out["by_transporter"] = sorted(rows, key=lambda r: -r["trips"])

    lanes = []
    for lane, g in known.groupby("lane"):
        c = g["kind"].value_counts()
        row = {"lane": lane, **trip_counts(g), "owned_trips": int(c.get("Owned", 0)),
               "hired_trips": int(c.get("Hired", 0)), "hired_pct": _pct(c.get("Hired", 0), len(g))}
        for k, s in g.groupby("kind"):
            d = _completed(s)
            ot = d["is_on_time"].dropna()
            row[f"{k.lower()}_on_time_pct"] = _pct(ot.sum(), len(ot))
            row[f"{k.lower()}_typical_transit_hours"] = _typical(d["transit_hours"])
        lanes.append(row)
    out["by_lane"] = sorted(lanes, key=lambda r: -r["trips"])[:200]

    wk = known.dropna(subset=["dept_dt"])
    for w, g in wk.groupby(wk["dept_dt"].dt.to_period("W-SUN")):
        c = g["kind"].value_counts()
        out["weekly"].append({"week": w.start_time.strftime("%Y-%m-%d"), **trip_counts(g),
                              "owned_trips": int(c.get("Owned", 0)), "hired_trips": int(c.get("Hired", 0)),
                              "hired_pct": _pct(c.get("Hired", 0), len(g))})
    return out
