"""
Driver insights derived from trip-wise GPS.
-------------------------------------------
A driver's driving pattern and safety alerts come from the per-trip GPS facts
(gps_trip_waypoint_hour / gps_trip_day / gps_trip_summary / gps_trip_alerts),
derived once at ingest by gps_trip_facts — never from raw pings, which are
purged after GPS_RETENTION_DAYS. trip_alerts() is the per-trip rule set.

Join path:  drivers → trips (driver_id) → trips.trip_no == gps_trip_*.i_trip_no

Window presets (anchored to the driver's most recent trip so a preset always
lands on data regardless of the server clock):
    all | 7d | 15d | 30d | 90d | last3 | last5 | last10
"""

import json
from datetime import timedelta

# Safety thresholds (heavy-vehicle oriented).
# GPS pings on this feed average ~2.4 min apart, so "harsh" accel/brake is only
# trustworthy across genuinely adjacent fixes — hence the tight gap window; and
# a single isolated over-limit ping is ignored unless it is outright critical.
OVERSPEED_KPH = 60          # speed above this = overspeed candidate
CRITICAL_KPH = 80           # a single ping this fast is always flagged
OVERSPEED_MIN_MIN = 0.5     # else the run must be sustained at least this long
HARSH_DELTA_KPH = 15        # |Δspeed| between adjacent pings = harsh accel/brake
HARSH_MAX_GAP_S = 20        # ... only when the two fixes are truly consecutive
LONG_STOP_MIN = 120         # a stop this long is flagged
LONG_STOP_CRIT_MIN = 300    # ... and this long is a warning-level detention
NIGHT_HOURS = {22, 23, 0, 1, 2, 3, 4}

SEVERITY_RANK = {"critical": 0, "warning": 1, "info": 2}
SPEED_BUCKETS = ("Stopped (0)", "Slow (1-20)", "Medium (21-40)",
                 "Fast (41-60)", "Very Fast (61-80)", "Over 80")
DAY_NAMES = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")


# ---------------------------------------------------------------------------
# Trip-set resolution for a window preset
# ---------------------------------------------------------------------------

def resolve_trip_nos(cur, driver_id: int, window: str, cnr_id: int | None = None,
                     trip_scope: str = "ZONAL", date_from: str = "", date_to: str = "") -> list[int]:
    """Trip numbers (i_trip_no) for the driver, filtered by the window preset.

    When cnr_id is given, only that consignor's trips are considered. trip_scope
    and date_from/date_to (departure, day-inclusive) narrow the trips first; the
    preset then applies within them.
    """
    from backend.app.core.sql import date_frags, trips_from
    cnr_filter = " AND cnr_id = %s" if cnr_id is not None else ""
    params = [driver_id] + ([cnr_id] if cnr_id is not None else [])
    for c, p in date_frags("trip_start", date_from, date_to):
        cnr_filter += f" AND {c}"
        params += p
    cur.execute(
        f"""
        SELECT trip_no, MIN(trip_start) AS trip_start
        FROM {trips_from(trip_scope)} trips
        WHERE driver_id = %s AND trip_no IS NOT NULL{cnr_filter}
        GROUP BY trip_no
        ORDER BY trip_start DESC
        """,
        params,
    )
    trips = cur.fetchall()
    if not trips:
        return []

    window = (window or "all").lower()
    if window.startswith("last"):
        n = int(window[4:] or 0)
        sel = trips[:n] if n > 0 else trips
    elif window.endswith("d") and window[:-1].isdigit():
        days = int(window[:-1])
        anchor = max((t["trip_start"] for t in trips if t["trip_start"]), default=None)
        if anchor is None:
            sel = trips
        else:
            cutoff = anchor - timedelta(days=days)
            sel = [t for t in trips if t["trip_start"] and t["trip_start"] >= cutoff]
    else:
        sel = trips

    # one entry per TRIP: `trips` is one row per delivery, but GPS is per trip
    return [int(t["trip_no"]) for t in sel]


def _in_clause(trip_nos: list[int]) -> str:
    return ",".join(str(int(n)) for n in trip_nos)


# ---------------------------------------------------------------------------
# Driving pattern
# ---------------------------------------------------------------------------

def build_driving_pattern(conn, driver_id: int, window: str, cnr_id: int | None = None,
                          trip_scope: str = "ZONAL", date_from: str = "", date_to: str = "") -> dict:
    with conn.cursor() as cur:
        trip_nos = resolve_trip_nos(cur, driver_id, window, cnr_id, trip_scope, date_from, date_to)
        empty = {"hourly_pattern": [], "speed_distribution": [], "daily_pattern": [],
                 "stats": None, "trip_count": 0, "window": window}
        if not trip_nos:
            return empty
        ins = _in_clause(trip_nos)

        # Trips with derived GPS facts. With none, the pattern is unknown, not all-zero.
        cur.execute(f"SELECT COUNT(*) AS n FROM gps_trip_summary WHERE i_trip_no IN ({ins})")
        gps_trips = int(cur.fetchone()["n"] or 0)
        if not gps_trips:
            return empty

        # --- Hour-of-day: distance share + speed profile ---
        cur.execute(f"""
            SELECT i_hour AS hour_of_day,
                   ROUND(SUM(i_speed_sum) / NULLIF(SUM(i_speed_n), 0), 1) AS avg_speed,
                   MAX(i_max_speed) AS max_speed, SUM(i_dist_m) AS dist_m,
                   SUM(i_moving_pings) AS moving_pings, SUM(i_pings) AS data_points
            FROM gps_trip_waypoint_hour WHERE i_trip_no IN ({ins})
            GROUP BY i_hour
        """)
        by_hour = {r["hour_of_day"]: r for r in cur.fetchall()}
        total_dist = sum((r["dist_m"] or 0) for r in by_hour.values()) or 1
        hourly_pattern = []
        for h in range(24):
            r = by_hour.get(h)
            dist_m = (r["dist_m"] or 0) if r else 0
            pts = (r["data_points"] or 0) if r else 0
            moving = (r["moving_pings"] or 0) if r else 0
            hourly_pattern.append({
                "hour_of_day": h,
                "avg_speed": float(r["avg_speed"]) if r and r["avg_speed"] is not None else 0.0,
                "max_speed": int(r["max_speed"]) if r and r["max_speed"] is not None else 0,
                "dist_km": round(float(dist_m) / 1000, 1),
                "distance_share_pct": round(float(dist_m) / float(total_dist) * 100, 1),
                "moving_pct": round(moving / pts * 100, 1) if pts else 0.0,
                "data_points": int(pts),
            })

        # --- Speed distribution buckets ---
        cur.execute(f"""
            SELECT SUM(i_spd_0) a, SUM(i_spd_1_20) b, SUM(i_spd_21_40) c,
                   SUM(i_spd_41_60) d, SUM(i_spd_61_80) e, SUM(i_spd_80p) f
            FROM gps_trip_waypoint_hour WHERE i_trip_no IN ({ins})
        """)
        b = cur.fetchone()
        speed_distribution = [{"speed_range": label, "count": int(b[k])}
                              for k, label in zip("abcdef", SPEED_BUCKETS) if b[k]]

        # --- Day-of-week (DAYOFWEEK numbering: 1 = Sunday) ---
        cur.execute(f"""
            SELECT i_dow, ROUND(SUM(i_speed_sum) / NULLIF(SUM(i_speed_n), 0), 1) AS avg_speed,
                   ROUND(SUM(i_dist_m) / 1000, 1) AS dist_km, SUM(i_pings) AS data_points
            FROM gps_trip_waypoint_hour WHERE i_trip_no IN ({ins})
            GROUP BY i_dow
        """)
        daily_pattern = sorted(
            ({"day_num": (r["i_dow"] + 1) % 7 + 1, "day_name": DAY_NAMES[r["i_dow"]],
              "avg_speed": r["avg_speed"], "dist_km": r["dist_km"], "data_points": int(r["data_points"])}
             for r in cur.fetchall()), key=lambda d: d["day_num"])

        # --- Overall stats ---
        cur.execute(f"""
            SELECT SUM(i_pings) AS total_points,
                   ROUND(SUM(i_speed_sum) / NULLIF(SUM(i_speed_n), 0), 1) AS overall_avg_speed,
                   MAX(i_max_speed) AS top_speed,
                   ROUND(SUM(i_dist_m) / 1000, 1) AS total_distance_tracked,
                   ROUND(SUM(i_moving_pings) / SUM(i_pings) * 100, 1) AS moving_pct
            FROM gps_trip_waypoint_hour WHERE i_trip_no IN ({ins})
        """)
        stats = cur.fetchone()
        cur.execute(f"SELECT COUNT(DISTINCT d_date) AS d FROM gps_trip_day WHERE i_trip_no IN ({ins})")
        stats = {**stats, "total_days": int(cur.fetchone()["d"] or 0)}

    return {
        "hourly_pattern": hourly_pattern,
        "speed_distribution": speed_distribution,
        "daily_pattern": daily_pattern,
        "stats": stats,
        "trip_count": gps_trips,
        "window": window,
    }


# ---------------------------------------------------------------------------
# Safety alerts derived from GPS
# ---------------------------------------------------------------------------

def _mk(alert_type, severity, title, message, trip_no, at, meta=None):
    return {"alert_type": alert_type, "severity": severity, "title": title,
            "message": message, "trip_no": trip_no,
            "at": at.isoformat() if at else None, "metadata": meta or {}}


def trip_alerts(trip_no, ps: list[dict]) -> list[dict]:
    """Safety alerts for ONE trip from its time-ordered pings (dt_message,
    i_speed, is_moving, s_wpnt1). Run at ingest by gps_trip_facts and saved to
    gps_trip_alerts; pings are purged later, the alerts stay."""
    alerts: list[dict] = []
    # --- Overspeed runs ---
    run = []
    def flush_over(run):
        if not run:
            return
        peak = max(x["i_speed"] for x in run)
        dur = (run[-1]["dt_message"] - run[0]["dt_message"]).total_seconds() / 60
        # Ignore momentary single-ping blips unless outright critical.
        if peak < CRITICAL_KPH and dur < OVERSPEED_MIN_MIN:
            return
        sev = "critical" if peak >= CRITICAL_KPH else "warning"
        alerts.append(_mk(
            "overspeed", sev, f"Overspeeding · peak {peak} km/h",
            f"Sustained {round(dur,1)} min above {OVERSPEED_KPH} km/h near {run[0]['s_wpnt1'] or 'route'}.",
            trip_no, run[0]["dt_message"],
            {"peak_kph": peak, "minutes": round(dur, 1), "near": run[0]["s_wpnt1"]}))
    for p in ps:
        if p["i_speed"] > OVERSPEED_KPH:
            run.append(p)
        else:
            flush_over(run); run = []
    flush_over(run)

    # --- Harsh accel / brake + long stops (single pass over adjacent pings) ---
    stop_start = None
    harsh_accel = harsh_brake = 0
    harsh_samples = []
    prev = None
    for p in ps:
        # long stop tracking
        if not p["is_moving"]:
            if stop_start is None:
                stop_start = p
        else:
            if stop_start is not None:
                dur = (prev["dt_message"] - stop_start["dt_message"]).total_seconds() / 60 if prev else 0
                if dur >= LONG_STOP_MIN:
                    sev = "warning" if dur >= LONG_STOP_CRIT_MIN else "info"
                    alerts.append(_mk(
                        "long_stop", sev, f"Long stop · {round(dur/60,1)} h",
                        f"Stationary {round(dur/60,1)} h near {stop_start['s_wpnt1'] or 'route'}.",
                        trip_no, stop_start["dt_message"],
                        {"minutes": round(dur), "near": stop_start["s_wpnt1"]}))
                stop_start = None
        # harsh events
        if prev is not None and prev["is_moving"] and p["is_moving"]:
            gap = (p["dt_message"] - prev["dt_message"]).total_seconds()
            d = p["i_speed"] - prev["i_speed"]
            if 0 < gap <= HARSH_MAX_GAP_S and abs(d) >= HARSH_DELTA_KPH:
                if d < 0:
                    harsh_brake += 1
                else:
                    harsh_accel += 1
                harsh_samples.append({"at": p["dt_message"], "delta": d,
                                      "near": p["s_wpnt1"], "kind": "brake" if d < 0 else "accel"})
        prev = p
    # trailing open stop
    if stop_start is not None and prev is not None:
        dur = (prev["dt_message"] - stop_start["dt_message"]).total_seconds() / 60
        if dur >= LONG_STOP_MIN:
            sev = "warning" if dur >= LONG_STOP_CRIT_MIN else "info"
            alerts.append(_mk(
                "long_stop", sev, f"Long stop · {round(dur/60,1)} h",
                f"Stationary {round(dur/60,1)} h near {stop_start['s_wpnt1'] or 'route'}.",
                trip_no, stop_start["dt_message"],
                {"minutes": round(dur), "near": stop_start["s_wpnt1"]}))

    if harsh_brake + harsh_accel > 0:
        worst = max(harsh_samples, key=lambda x: abs(x["delta"]))
        alerts.append(_mk(
            "harsh_driving", "warning" if harsh_brake + harsh_accel >= 20 else "info",
            f"Harsh driving · {harsh_brake} brakes / {harsh_accel} accels",
            f"{harsh_brake + harsh_accel} sudden speed changes (worst {abs(worst['delta'])} km/h near {worst['near'] or 'route'}).",
            trip_no, worst["at"],
            {"harsh_brake": harsh_brake, "harsh_accel": harsh_accel}))

    # --- Night driving ---
    night_moving = [p for p in ps if p["is_moving"] and p["dt_message"].hour in NIGHT_HOURS]
    if len(night_moving) >= 20:
        alerts.append(_mk(
            "night_driving", "info", f"Night driving · {len(night_moving)} pings",
            f"Vehicle moving during 22:00–05:00 window on trip {trip_no}.",
            trip_no, night_moving[0]["dt_message"],
            {"pings": len(night_moving)}))
    return alerts


def build_driver_alerts(conn, driver_id: int, window: str, limit: int = 80, cnr_id: int | None = None,
                        trip_scope: str = "ZONAL", date_from: str = "", date_to: str = "") -> dict:
    with conn.cursor() as cur:
        trip_nos = resolve_trip_nos(cur, driver_id, window, cnr_id, trip_scope, date_from, date_to)
        if not trip_nos:
            return {"alerts": [], "summary": {"total": 0, "by_type": {}, "by_severity": {},
                    "safety_score": 100}, "timeline": [], "trip_count": 0, "window": window}
        ins = _in_clause(trip_nos)

        cur.execute(f"""
            SELECT i_trip_no, s_type, s_severity, s_title, s_message, dt_at, j_meta
            FROM gps_trip_alerts WHERE i_trip_no IN ({ins})
        """)
        alerts = [_mk(r["s_type"], r["s_severity"], r["s_title"], r["s_message"], r["i_trip_no"],
                      r["dt_at"], json.loads(r["j_meta"]) if isinstance(r["j_meta"], str) else (r["j_meta"] or {}))
                  for r in cur.fetchall()]
        cur.execute(f"SELECT COUNT(*) AS n FROM gps_trip_summary WHERE i_trip_no IN ({ins})")
        gps_trips = int(cur.fetchone()["n"] or 0)

    # sort: severity, then most recent first
    alerts.sort(key=lambda a: (SEVERITY_RANK.get(a["severity"], 9), a["at"] or ""), reverse=False)
    alerts.sort(key=lambda a: a["at"] or "", reverse=True)
    alerts.sort(key=lambda a: SEVERITY_RANK.get(a["severity"], 9))

    by_type: dict[str, int] = {}
    by_sev: dict[str, int] = {}
    for a in alerts:
        by_type[a["alert_type"]] = by_type.get(a["alert_type"], 0) + 1
        by_sev[a["severity"]] = by_sev.get(a["severity"], 0) + 1

    # timeline (alerts per day)
    tl: dict[str, int] = {}
    for a in alerts:
        d = (a["at"] or "")[:10]
        if d:
            tl[d] = tl.get(d, 0) + 1
    timeline = [{"date": d, "count": c} for d, c in sorted(tl.items())]

    penalty = by_sev.get("critical", 0) * 8 + by_sev.get("warning", 0) * 3 + by_sev.get("info", 0) * 1
    safety_score = max(0, 100 - penalty)

    return {
        "alerts": alerts[:limit],
        "summary": {"total": len(alerts), "by_type": by_type, "by_severity": by_sev,
                    "safety_score": safety_score},
        "timeline": timeline,
        # Trips that have GPS: 0 means "no data", not "clean driving".
        "trip_count": gps_trips,
        "window": window,
    }
