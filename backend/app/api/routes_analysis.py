from fastapi import APIRouter, Depends, Query
from typing import Optional
from backend.app.core.database import get_db
from backend.app.core.consignor import ConsignorScope, consignor_scope, base_clause, summary_clause
from backend.app.core.sql import ZONAL_ONLY_NOTE, date_frags, zonal_trip_scope
from backend.app.services.data_migration import all_trip_counts, summary_source
from backend.app.services import route_insights
from backend.app.services.tta_dashboard import apply_filters, load_df
from fastapi import HTTPException
import math

router = APIRouter(prefix="/routes", tags=["Routes"])

LANE_SORTS = {"trips", "valid_trips", "median_transit_hours", "avg_km",
              "median_dest_detention_hours", "transporters", "last_trip"}


def _lane_frame(conn, scope: ConsignorScope, trip_scope: str):
    """TTA trip frame, consignor-scoped by id first (the tenant boundary)."""
    f = {"cnr_id": scope.id if scope.active else None,
         "trip_scopes": [trip_scope.upper()] if trip_scope else None}
    return apply_filters(load_df(conn), f)


@router.get("/lanes", description=(
    "Origin -> destination lanes over BOTH feeds (TTA trips, ZONAL and LOCAL), with trips, "
    "valid (arrived) trips, median transit, average km, median destination detention and "
    "carrier count. date_from/date_to (YYYY-MM-DD) filter on departure. trip_scope = "
    "ZONAL | LOCAL narrows to one feed. Names match /routes/lane."))
def list_lanes(
    page: int = Query(1, ge=1),
    limit: int = Query(20, ge=1, le=200),
    search: Optional[str] = None,
    sort_by: str = "trips",
    sort_order: str = "desc",
    date_from: str = "",
    date_to: str = "",
    trip_scope: str = "",
    scope: ConsignorScope = Depends(consignor_scope),
    conn=Depends(get_db),
):
    df = _lane_frame(conn, scope, trip_scope)
    df = apply_filters(df, {"date_from": date_from or None, "date_to": date_to or None})
    rows = route_insights.lane_list(df)
    if search:
        s = search.upper()
        rows = [r for r in rows if s in f"{r['origin']} {r['destination']}".upper()]
    key = sort_by if sort_by in LANE_SORTS else "trips"
    present = sorted((r for r in rows if r[key] is not None),
                     key=lambda r: r[key], reverse=sort_order != "asc")
    rows = present + [r for r in rows if r[key] is None]   # unknowns last either way
    total = len(rows)
    return {"data": rows[(page - 1) * limit: page * limit], "total": total, "page": page,
            "limit": limit, "total_pages": math.ceil(total / limit) if limit else 0}


@router.get("/lane", description=(
    "One lane over TTA trips: per-feed baseline transit (P85 of the 90 days BEFORE the "
    "window, frozen; labelled 'Baseline TAT', not a contracted STD), overview, transporter "
    "ranking (best/worst), delay & detention (plant time, fence origin detention, destination "
    "detention, breach rate, by arrival hour) and driving pattern. Window defaults to the "
    "lane's last 30 days of departures."))
def get_lane(origin: str, destination: str, date_from: str = "", date_to: str = "",
             trip_scope: str = "",
             scope: ConsignorScope = Depends(consignor_scope), conn=Depends(get_db)):
    res = route_insights.lane_analysis(conn, _lane_frame(conn, scope, trip_scope),
                                       origin, destination, date_from or None, date_to or None)
    if res is None:
        raise HTTPException(404, "No trips on this lane in scope")
    return res


@router.get("/lane/trips", description=(
    "The trip-level record behind every /routes/lane figure: one row per trip in the "
    "window with each input value and the upstream TMS column it comes from, so any KPI "
    "can be reconciled against the source. Same parameters and consignor scope as /lane."))
def get_lane_trips(origin: str, destination: str, date_from: str = "", date_to: str = "",
                   trip_scope: str = "",
                   scope: ConsignorScope = Depends(consignor_scope), conn=Depends(get_db)):
    res = route_insights.lane_analysis(conn, _lane_frame(conn, scope, trip_scope), origin, destination,
                                       date_from or None, date_to or None, include_ledger=True)
    if res is None:
        raise HTTPException(404, "No trips on this lane in scope")
    return res


@router.get("", description=(
    "Origin -> destination lanes with trip, duration, ETA and distance KPIs. All-time by "
    "default (stored summary); with date_from/date_to (YYYY-MM-DD) computed live over trips "
    "departing in that window. `trip_count` counts trips with ETA data, `all_trips` every "
    "trip. " + ZONAL_ONLY_NOTE))
def list_routes(
    page: int = Query(1, ge=1),
    limit: int = Query(20, ge=1, le=100),
    search: Optional[str] = None,
    sort_by: str = "trip_count",
    sort_order: str = "desc",
    date_from: str = "",
    date_to: str = "",
    _zonal=Depends(zonal_trip_scope),
    scope: ConsignorScope = Depends(consignor_scope),
    conn=Depends(get_db),
):
    offset = (page - 1) * limit
    allowed_sorts = {"trip_count", "avg_duration_min", "eta_success_rate", "avg_distance_km"}
    if sort_by not in allowed_sorts:
        sort_by = "trip_count"
    if sort_order not in ("asc", "desc"):
        sort_order = "desc"

    cnr_clause, params = summary_clause(scope)
    conditions = [cnr_clause]
    if search:
        conditions.append("route_name LIKE %s")
        params = params + [f"%{search}%"]
    where = "WHERE " + " AND ".join(conditions)
    src, src_p = summary_source("route_summary", scope, date_from, date_to)
    params = src_p + params

    with conn.cursor() as cur:
        cur.execute(f"SELECT COUNT(*) AS cnt FROM {src} {where}", params)
        total = cur.fetchone()["cnt"]

        cur.execute(
            f"""
            SELECT id, origin, destination, route_name, trip_count,
                   avg_duration_min, eta_success_rate, avg_distance_km
            FROM {src}
            {where}
            ORDER BY {sort_by} {sort_order}, id  -- unique tie-break keeps paging stable
            LIMIT %s OFFSET %s
            """,
            params + [limit, offset],
        )
        rows = cur.fetchall()

    counts = all_trip_counts(conn, scope, "route", [(r["origin"], r["destination"]) for r in rows],
                             date_from, date_to)
    for r in rows:
        r["all_trips"] = counts.get((r["origin"], r["destination"]), 0)

    return {
        "data": rows,
        "total": total,
        "page": page,
        "limit": limit,
        "total_pages": math.ceil(total / limit) if limit else 0,
    }


@router.get("/detail", description=(
    "One lane: summary, departure time patterns, top drivers and recent trips. All-time by "
    "default; with date_from/date_to (YYYY-MM-DD) every part is computed over trips departing "
    "in that window. summary.trip_count counts trips with ETA data, summary.all_trips every "
    "trip. " + ZONAL_ONLY_NOTE))
def get_route_detail(origin: str, destination: str, date_from: str = "", date_to: str = "",
                     _zonal=Depends(zonal_trip_scope),
                     scope: ConsignorScope = Depends(consignor_scope), conn=Depends(get_db)):
    cnr_sum, cnr_sum_p = summary_clause(scope)
    tclause, tparams = base_clause(scope, "cnr_id", alias="t")
    # the date window rides along with the consignor filter on every trips query
    for c, p in date_frags("t.trip_start", date_from, date_to):
        tclause, tparams = (f"{tclause} AND {c}" if tclause else c), tparams + p
    tfilter = f" AND {tclause}" if tclause else ""
    windowed = bool(date_from or date_to)
    src, src_p = summary_source("route_summary", scope, date_from, date_to)
    with conn.cursor() as cur:
        # Route summary (rollup or per-consignor slice; live for a window)
        cur.execute(
            f"SELECT * FROM {src} WHERE origin = %s AND destination = %s AND {cnr_sum}",
            src_p + [origin, destination] + cnr_sum_p,
        )
        summary = cur.fetchone()
        if summary:
            # trip_count counts trips with ETA data; all_trips counts every trip
            summary["all_trips"] = all_trip_counts(
                conn, scope, "route", [(origin, destination)], date_from, date_to
            ).get((origin, destination), 0)

        # Time patterns.
        #   Unscoped -> read the pre-aggregated route_time_patterns table (a
        #     fleet-wide rollup; it has no cnr_id dimension).
        #   Scoped   -> that table would leak every consignor's timing, so
        #     recompute this one route's pattern live from the consignor's own
        #     trips (mirrors refresh_all_summaries' route_time_patterns query).
        if scope.active or windowed:
            cur.execute(
                f"""
                SELECT HOUR(t.trip_start) AS hour_of_day, DAYOFWEEK(t.trip_start) AS day_of_week,
                       ROUND(AVG(t.trip_duration_minutes), 2) AS avg_duration, COUNT(*) AS trip_count,
                       ROUND(SUM(CASE WHEN t.eta_met = 1 THEN 1 ELSE 0 END) / NULLIF(COUNT(t.eta_met), 0) * 100, 2) AS eta_success_rate
                FROM trips t
                JOIN locations lo ON t.origin_id = lo.id
                JOIN locations ld ON t.destination_id = ld.id
                WHERE lo.name = %s AND ld.name = %s
                  AND t.trip_start IS NOT NULL AND t.trip_duration_minutes IS NOT NULL
                  AND t.eta_data_status = 'available'{tfilter}
                GROUP BY HOUR(t.trip_start), DAYOFWEEK(t.trip_start) HAVING COUNT(*) >= 2
                ORDER BY day_of_week, hour_of_day
                """,
                [origin, destination] + tparams,
            )
        else:
            cur.execute(
                """
                SELECT hour_of_day, day_of_week, avg_duration, trip_count, eta_success_rate
                FROM route_time_patterns
                WHERE origin = %s AND destination = %s
                ORDER BY day_of_week, hour_of_day
                """,
                (origin, destination),
            )
        time_patterns = cur.fetchall()

        # Top drivers on this route
        cur.execute(
            f"""
            SELECT d.id AS driver_id, d.name AS driver_name, COUNT(*) AS trip_count,
                   ROUND(AVG(t.trip_duration_minutes), 2) AS avg_duration,
                   ROUND(SUM(CASE WHEN t.eta_met = 1 THEN 1 ELSE 0 END) / NULLIF(COUNT(t.eta_met), 0) * 100, 2) AS eta_rate
            FROM trips t
            JOIN drivers d ON t.driver_id = d.id
            JOIN locations lo ON t.origin_id = lo.id
            JOIN locations ld ON t.destination_id = ld.id
            WHERE lo.name = %s AND ld.name = %s{tfilter}
            GROUP BY d.id, d.name
            ORDER BY trip_count DESC
            LIMIT 10
            """,
            [origin, destination] + tparams,
        )
        top_drivers = cur.fetchall()

        # Recent trips on this route
        cur.execute(
            f"""
            SELECT t.id, t.dispatch_entry_no, d.name AS driver_name, v.asset_id,
                   t.trip_start,
                   t.ata_in AS trip_end,
                   TIMESTAMPDIFF(MINUTE, t.trip_start, t.ata_in) AS trip_duration_minutes,
                   t.eta_met, t.avg_speed_kmph
            FROM trips t
            LEFT JOIN drivers d ON t.driver_id = d.id
            LEFT JOIN vehicles v ON t.vehicle_id = v.id
            JOIN locations lo ON t.origin_id = lo.id
            JOIN locations ld ON t.destination_id = ld.id
            WHERE lo.name = %s AND ld.name = %s{tfilter}
            ORDER BY t.trip_start DESC
            LIMIT 20
            """,
            [origin, destination] + tparams,
        )
        recent_trips = cur.fetchall()

    for t in recent_trips:
        t["trip_start"] = str(t["trip_start"]) if t["trip_start"] else None

    return {
        "summary": summary,
        "time_patterns": time_patterns,
        "top_drivers": top_drivers,
        "recent_trips": recent_trips,
    }