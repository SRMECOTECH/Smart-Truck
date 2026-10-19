from fastapi import APIRouter, Depends
from typing import List
from backend.app.core.database import get_db
from backend.app.core.consignor import (ConsignorScope, consignor_scope, base_clause,
                                        summary_clause)
from backend.app.core.sql import (TRIP_SCOPE_NOTE, and_where, date_frags, trip_scope_param,
                                  trips_from)
from backend.app.services.data_migration import summary_source
from backend.app.core.cache import cache_get_or_set, make_key
from backend.app.schemas.dashboard import FleetSummary, DailyTrend, AlertOut

router = APIRouter(prefix="/dashboard", tags=["Dashboard"])

# Dashboard aggregates run over the whole (huge) trips table; the same 7-day
# default window is requested on every page load, so results are cached for a
# few minutes and refresh on their own as the TTL lapses. See core/cache.py.
DASH_TTL = 600  # seconds (10 min)


@router.get("/summary", response_model=FleetSummary, description=(
    "Fleet-wide totals (trips, drivers, vehicles, distance, avg speed, ETA rate); optional "
    "date_from/date_to (YYYY-MM-DD) window on departure. " + TRIP_SCOPE_NOTE))
def get_fleet_summary(date_from: str = "", date_to: str = "",
                      trip_scope: str = Depends(trip_scope_param),
                      scope: ConsignorScope = Depends(consignor_scope), conn=Depends(get_db)):
    """Fleet-wide totals (trips, drivers, vehicles, distance, avg speed, ETA rate).

    Optional `date_from`/`date_to` (YYYY-MM-DD) restrict to trips departing in that
    window; omitted → all-time. Cached per (range, consignor).
    """
    where, params = and_where(base_clause(scope, "cnr_id"),
                              *date_frags("trip_start", date_from, date_to))

    def produce():
        with conn.cursor() as cur:
            cur.execute(f"""
                SELECT
                    COUNT(DISTINCT trip_key) AS total_trips, COUNT(*) AS total_deliveries,
                    COUNT(DISTINCT driver_id) AS total_drivers,
                    COUNT(DISTINCT vehicle_id) AS total_vehicles,
                    ROUND(SUM(trip_km), 2) AS total_distance_km,
                    ROUND(AVG(avg_speed_kmph), 2) AS avg_speed_kmph,
                    ROUND(SUM(CASE WHEN eta_met = 1 THEN 1 ELSE 0 END) / NULLIF(COUNT(eta_met), 0) * 100, 2) AS eta_success_rate
                FROM {trips_from(trip_scope)} t
                {where}
            """, params)
            return cur.fetchone()

    row = cache_get_or_set(
        make_key("dashboard:summary", date_from, date_to, scope.summary_id, trip_scope),
        produce, DASH_TTL)
    return FleetSummary(**row)


@router.get("/daily-trend", response_model=List[DailyTrend], description=(
    "Daily fleet stats live from trips: the date_from/date_to span ascending, else the most "
    "recent `days` days. " + TRIP_SCOPE_NOTE))
def get_daily_trend(days: int = 30, date_from: str = "", date_to: str = "",
                    trip_scope: str = Depends(trip_scope_param),
                    scope: ConsignorScope = Depends(consignor_scope), conn=Depends(get_db)):
    """Daily fleet stats. With `date_from`/`date_to` → that span in ascending order;
    otherwise the most recent `days` days.

    Computed live from `trips` (same rows as /summary) rather than
    `daily_fleet_stats`, which counts arrived trips only — the chart must add
    up to the Total Trips tile. ETA rate uses trips with a known outcome."""
    where, params = and_where(base_clause(scope, "cnr_id"),
                              ("trip_start IS NOT NULL", []),
                              *date_frags("trip_start", date_from, date_to))
    sql = f"""
        SELECT DATE(trip_start) AS stat_date, COUNT(DISTINCT trip_key) AS total_trips, COUNT(*) AS total_deliveries,
               ROUND(SUM(trip_km), 2) AS total_distance_km,
               ROUND(AVG(avg_speed_kmph), 2) AS avg_speed,
               ROUND(SUM(CASE WHEN eta_met = 1 THEN 1 ELSE 0 END) / NULLIF(COUNT(eta_met), 0) * 100, 2) AS eta_success_rate,
               COUNT(DISTINCT driver_id) AS active_drivers,
               COUNT(DISTINCT vehicle_id) AS active_vehicles
        FROM {trips_from(trip_scope)} t
        {where}
        GROUP BY DATE(trip_start)"""

    def produce():
        with conn.cursor() as cur:
            if date_from or date_to:
                cur.execute(sql + " ORDER BY stat_date", params)
                return cur.fetchall()
            cur.execute(sql + " ORDER BY stat_date DESC LIMIT %s", params + [days])
            return list(reversed(cur.fetchall()))

    rows = cache_get_or_set(
        make_key("dashboard:daily-trend", days, date_from, date_to, scope.summary_id, trip_scope),
        produce, DASH_TTL)
    return [DailyTrend(**r) for r in rows]


@router.get("/top-drivers", description=(
    "Top drivers by trip count, live from trips (optionally in a date window); the "
    "placeholder driver 'Unknown' is excluded. " + TRIP_SCOPE_NOTE))
def get_top_drivers(limit: int = 10, date_from: str = "", date_to: str = "",
                    trip_scope: str = Depends(trip_scope_param),
                    scope: ConsignorScope = Depends(consignor_scope), conn=Depends(get_db)):
    """Top drivers by trip count, live from `trips` (optionally in a date window).

    Always live: the old all-time `driver_summary` path counted arrived trips
    only, so "Trips" meant something different on the All preset. The
    placeholder driver 'Unknown' (every nameless trip) is not a driver and is
    excluded from the ranking."""
    def produce():
        with conn.cursor() as cur:
            where, params = and_where(
                base_clause(scope, "cnr_id", "t"),
                ("t.driver_id IS NOT NULL", []),
                ("d.name <> %s", ["Unknown"]),
                *date_frags("t.trip_start", date_from, date_to),
            )
            cur.execute(f"""
                SELECT t.driver_id, d.name AS driver_name, d.mobile1 AS driver_mobile,
                       COUNT(DISTINCT trip_key) AS total_trips, COUNT(*) AS total_deliveries,
                       ROUND(SUM(CASE WHEN t.eta_met = 1 THEN 1 ELSE 0 END) / NULLIF(COUNT(t.eta_met), 0) * 100, 2) AS eta_success_rate,
                       ROUND(AVG(t.avg_speed_kmph), 2) AS avg_speed_kmph,
                       ROUND(SUM(t.trip_km), 2) AS total_distance_km
                FROM {trips_from(trip_scope)} t
                JOIN drivers d ON d.id = t.driver_id
                {where}
                GROUP BY t.driver_id, d.name, d.mobile1
                ORDER BY total_trips DESC, t.driver_id
                LIMIT %s
            """, params + [limit])
            return cur.fetchall()

    return cache_get_or_set(
        make_key("dashboard:top-drivers", limit, date_from, date_to, scope.summary_id, trip_scope),
        produce, DASH_TTL)


@router.get("/route-heatmap", description=(
    "Busiest origin→destination pairs: live from trips with a date_from/date_to window, else "
    "the all-time route summary (built live for a non-ZONAL scope). " + TRIP_SCOPE_NOTE))
def get_route_heatmap(limit: int = 20, date_from: str = "", date_to: str = "",
                      trip_scope: str = Depends(trip_scope_param),
                      scope: ConsignorScope = Depends(consignor_scope), conn=Depends(get_db)):
    """Busiest origin→destination pairs. With a date range → recomputed live from
    `trips` joined to locations; otherwise the all-time `route_summary` fast path."""
    def produce():
        with conn.cursor() as cur:
            if date_from or date_to:
                where, params = and_where(
                    base_clause(scope, "cnr_id", "t"),
                    ("t.origin_id IS NOT NULL", []),
                    ("t.destination_id IS NOT NULL", []),
                    *date_frags("t.trip_start", date_from, date_to),
                )
                cur.execute(f"""
                    SELECT o.name AS origin, dst.name AS destination,
                           CONCAT(o.name, ' → ', dst.name) AS route_name,
                           COUNT(DISTINCT trip_key) AS trip_count, COUNT(*) AS delivery_count,
                           ROUND(AVG(t.trip_duration_minutes), 2) AS avg_duration_min,
                           ROUND(SUM(CASE WHEN t.eta_met = 1 THEN 1 ELSE 0 END) / NULLIF(COUNT(t.eta_met), 0) * 100, 2) AS eta_success_rate,
                           ROUND(AVG(t.trip_km), 2) AS avg_distance_km
                    FROM {trips_from(trip_scope)} t
                    JOIN locations o ON o.id = t.origin_id
                    JOIN locations dst ON dst.id = t.destination_id
                    {where}
                    GROUP BY o.name, dst.name
                    ORDER BY trip_count DESC, o.name, dst.name
                    LIMIT %s
                """, params + [limit])
                return cur.fetchall()
            clause, cparams = summary_clause(scope)
            src, sparams = summary_source("route_summary", scope, trip_scope=trip_scope)
            cur.execute(f"""
                SELECT origin, destination, route_name, trip_count, delivery_count,
                       avg_duration_min, eta_success_rate, avg_distance_km
                FROM {src}
                WHERE {clause}
                ORDER BY trip_count DESC, origin, destination
                LIMIT %s
            """, sparams + cparams + [limit])
            return cur.fetchall()

    return cache_get_or_set(
        make_key("dashboard:route-heatmap", limit, date_from, date_to, scope.summary_id, trip_scope),
        produce, DASH_TTL)


# ── Drill-down lists ──────────────────────────────────────────────────────────
# Back the clickable KPI counts on the Dashboard. Each returns the actual entities
# behind a count, scoped to the same date window + consignor, so "N active drivers"
# opens the exact N drivers. Rows link to their detail pages on the frontend.

@router.get("/active-drivers", description=(
    "Drivers with at least one trip in the date_from/date_to window (Active Drivers "
    "drill-down). " + TRIP_SCOPE_NOTE))
def get_active_drivers(date_from: str = "", date_to: str = "", limit: int = 200,
                       trip_scope: str = Depends(trip_scope_param),
                       scope: ConsignorScope = Depends(consignor_scope), conn=Depends(get_db)):
    """Drivers with ≥1 trip in the window — backs the 'Active Drivers' KPI
    drill-down. Each row → /drivers/:driver_id."""
    where, params = and_where(
        base_clause(scope, "cnr_id", "t"),
        ("t.driver_id IS NOT NULL", []),
        *date_frags("t.trip_start", date_from, date_to),
    )

    def produce():
        with conn.cursor() as cur:
            cur.execute(f"""
                SELECT t.driver_id, d.name AS driver_name, d.mobile1 AS driver_mobile,
                       COUNT(DISTINCT trip_key) AS total_trips, COUNT(*) AS total_deliveries,
                       ROUND(SUM(CASE WHEN t.eta_met = 1 THEN 1 ELSE 0 END) / NULLIF(COUNT(t.eta_met), 0) * 100, 2) AS eta_success_rate,
                       ROUND(SUM(t.trip_km), 2) AS total_distance_km
                FROM {trips_from(trip_scope)} t JOIN drivers d ON d.id = t.driver_id
                {where}
                GROUP BY t.driver_id, d.name, d.mobile1
                ORDER BY total_trips DESC, t.driver_id
                LIMIT %s
            """, params + [limit])
            return cur.fetchall()

    return cache_get_or_set(
        make_key("dashboard:active-drivers", date_from, date_to, limit, scope.summary_id, trip_scope),
        produce, DASH_TTL)


@router.get("/active-vehicles", description=(
    "Vehicles with at least one trip in the date_from/date_to window (Vehicles drill-down). "
    + TRIP_SCOPE_NOTE))
def get_active_vehicles(date_from: str = "", date_to: str = "", limit: int = 200,
                        trip_scope: str = Depends(trip_scope_param),
                        scope: ConsignorScope = Depends(consignor_scope), conn=Depends(get_db)):
    """Vehicles with ≥1 trip in the window — backs the 'Vehicles' KPI drill-down.
    Each row → /vehicles/:vehicle_id."""
    where, params = and_where(
        base_clause(scope, "cnr_id", "t"),
        ("t.vehicle_id IS NOT NULL", []),
        *date_frags("t.trip_start", date_from, date_to),
    )

    def produce():
        with conn.cursor() as cur:
            cur.execute(f"""
                SELECT t.vehicle_id, v.asset_id, v.asset_type,
                       COUNT(DISTINCT trip_key) AS total_trips, COUNT(*) AS total_deliveries,
                       ROUND(SUM(t.trip_km), 2) AS total_distance_km,
                       ROUND(AVG(t.avg_speed_kmph), 2) AS avg_speed_kmph
                FROM {trips_from(trip_scope)} t JOIN vehicles v ON v.id = t.vehicle_id
                {where}
                GROUP BY t.vehicle_id, v.asset_id, v.asset_type
                ORDER BY total_trips DESC, t.vehicle_id
                LIMIT %s
            """, params + [limit])
            return cur.fetchall()

    return cache_get_or_set(
        make_key("dashboard:active-vehicles", date_from, date_to, limit, scope.summary_id, trip_scope),
        produce, DASH_TTL)


@router.get("/recent-trips", description=(
    "Trips in the date_from/date_to window, newest first (Total Trips drill-down). "
    + TRIP_SCOPE_NOTE))
def get_recent_trips(date_from: str = "", date_to: str = "", limit: int = 200,
                     trip_scope: str = Depends(trip_scope_param),
                     scope: ConsignorScope = Depends(consignor_scope), conn=Depends(get_db)):
    """Trips in the window — backs the 'Total Trips' KPI drill-down. Each row →
    /trips/:trip_no (dispatch entry no.)."""
    where, params = and_where(
        base_clause(scope, "cnr_id", "t"),
        *date_frags("t.trip_start", date_from, date_to),
    )

    def produce():
        with conn.cursor() as cur:
            cur.execute(f"""
                SELECT t.id, t.dispatch_entry_no, t.trip_start, t.trip_status,
                       t.eta_met, t.trip_km, t.avg_speed_kmph,
                       d.name AS driver_name, v.asset_id AS vehicle,
                       o.name AS origin, dst.name AS destination
                FROM {trips_from(trip_scope)} t
                LEFT JOIN drivers d ON d.id = t.driver_id
                LEFT JOIN vehicles v ON v.id = t.vehicle_id
                LEFT JOIN locations o ON o.id = t.origin_id
                LEFT JOIN locations dst ON dst.id = t.destination_id
                {where}
                ORDER BY t.trip_start DESC, t.id DESC
                LIMIT %s
            """, params + [limit])
            rows = cur.fetchall()
        for r in rows:
            r["trip_start"] = str(r["trip_start"]) if r["trip_start"] else None
            r["eta_met"] = bool(r["eta_met"]) if r["eta_met"] is not None else None
        return rows

    return cache_get_or_set(
        make_key("dashboard:recent-trips", date_from, date_to, limit, scope.summary_id, trip_scope),
        produce, DASH_TTL)


@router.get("/alerts/recent", response_model=List[AlertOut], description=(
    "Newest alerts. Optional date_from/date_to (YYYY-MM-DD) window on the alert's created_at. "
    "trip_scope: ZONAL hides alerts raised on LOCAL trips, LOCAL keeps only those, ALL keeps "
    "every alert. " + TRIP_SCOPE_NOTE))
def get_recent_alerts(limit: int = 20, date_from: str = "", date_to: str = "",
                      trip_scope: str = Depends(trip_scope_param),
                      scope: ConsignorScope = Depends(consignor_scope), conn=Depends(get_db)):
    # The alerts table has no consignor column of its own; an alert's owner is
    # the consignor of its trip. When scoped we INNER JOIN trips and filter that
    # consignor, so a scoped caller only ever sees its own trip-linked alerts.
    # The same join on the scoped trips source gives LOCAL; unscoped ZONAL only
    # drops alerts on local trips, so trip-less alerts stay visible as before.
    frags = [base_clause(scope, "cnr_id", alias="t"),
             *date_frags("a.created_at", date_from, date_to)]
    join = ""
    if scope.active or trip_scope == "LOCAL":
        join = f"JOIN {trips_from(trip_scope)} t ON t.id = a.trip_id"
    elif trip_scope == "ZONAL":
        frags.append(("NOT EXISTS (SELECT 1 FROM trips lt WHERE lt.id = a.trip_id "
                      "AND lt.trip_scope = 'LOCAL')", []))
    where, params = and_where(*frags)
    sql = f"""
        SELECT a.id, a.alert_type, a.severity, a.title, a.message, a.trip_id,
               a.driver_id, a.vehicle_id, a.is_acknowledged, a.created_at
        FROM alerts a
        {join}
        {where}
        ORDER BY a.created_at DESC, a.id DESC
        LIMIT %s
    """
    with conn.cursor() as cur:
        cur.execute(sql, params + [limit])
        rows = cur.fetchall()
    results = []
    for r in rows:
        r["created_at"] = str(r["created_at"]) if r["created_at"] else None
        r["is_acknowledged"] = bool(r["is_acknowledged"])
        results.append(AlertOut(**r))
    return results
