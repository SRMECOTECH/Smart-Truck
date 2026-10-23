from fastapi import APIRouter, Depends, Query
from typing import Optional
from backend.app.core.database import get_db
from backend.app.core.consignor import ConsignorScope, consignor_scope, base_clause, summary_clause
from backend.app.core.sql import TRIP_SCOPE_NOTE, date_frags, trip_scope_param, trips_from
from backend.app.services.data_migration import all_trip_counts, summary_source
from backend.app.services import route_insights
from backend.app.services.tta_dashboard import apply_filters, load_df
from fastapi import HTTPException
import math

router = APIRouter(prefix="/routes", tags=["Routes"])

LANE_SORTS = {"trips", "valid_trips", "median_transit_hours", "avg_km",
              "median_dest_detention_hours", "transporters", "last_trip"}


def _lane_frame(conn, scope: ConsignorScope, trip_scope: str):
    """TTA trip frame, consignor-scoped by id first (the tenant boundary).
    One feed at a time: trip_scope ZONAL (default) or LOCAL; anything else -> 400."""
    f = {"cnr_id": scope.id if scope.active else None,
         "trip_scopes": [trip_scope_param(trip_scope)]}
    return apply_filters(load_df(conn), f)


@router.get("/lanes", description=(
    "Origin -> destination lanes over TTA trips of one feed, with trips, valid (arrived) "
    "trips, median transit, average km, median destination detention and carrier count. "
    "date_from/date_to (YYYY-MM-DD) filter on departure. " + TRIP_SCOPE_NOTE +
    " Names match /routes/lane."))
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
    f"lane's last {route_insights.DEFAULT_WINDOW_DAYS} days of departures. " + TRIP_SCOPE_NOTE))
def get_lane(origin: str, destination: str, date_from: str = "", date_to: str = "",
             trip_scope: str = "", gps_target: float = Query(90.0, gt=0, le=100),
             scope: ConsignorScope = Depends(consignor_scope), conn=Depends(get_db)):
    res = route_insights.lane_analysis(conn, _lane_frame(conn, scope, trip_scope),
                                       origin, destination, date_from or None, date_to or None,
                                       cnr_id=scope.id if scope.active else None, gps_target=gps_target)
    if res is None:
        raise HTTPException(404, "No trips on this lane in scope")
    return res


# Most raw GPS points one proof returns. Long halts and GPS-dark gaps run for
# days, so the WINDOW is not capped (a 12 h cap answered 400 to exactly those,
# 2026-10-22); a longer event is thinned evenly, first and last point kept.
EVIDENCE_MAX_POINTS = 1000


def _thin(points: list, limit: int = EVIDENCE_MAX_POINTS) -> list:
    """`limit` evenly spaced points, first and last included. (A fixed stride
    kept only ~half the cap just above it: 1001 points -> 501.)"""
    n = len(points)
    if n <= limit:
        return points
    if limit < 2:
        return points[-1:]
    return [points[round(i * (n - 1) / (limit - 1))] for i in range(limit)]


@router.get("/evidence", description=(
    "Proof for a flagged event: the trip's own record and every raw GPS point the "
    "tracking device sent between `from` and `to` (YYYY-MM-DD HH:MM[:SS]), straight from "
    "tta_trip_gps — time, position, speed, moving flag, device status and the feed's "
    "nearest named place. Any window length; more than 1000 points are thinned evenly "
    "(`total_points` = how many there were). Raw points are kept GPS_RETENTION_DAYS; after that `retained` "
    "is false and only the stored event record is left. 404 if the trip is outside the "
    "consignor scope."))
def get_evidence(trip_id: int, from_: str = Query(..., alias="from"), to: str = Query(...),
                 scope: ConsignorScope = Depends(consignor_scope), conn=Depends(get_db)):
    from datetime import datetime
    try:
        t0, t1 = datetime.fromisoformat(from_), datetime.fromisoformat(to)
    except ValueError:
        raise HTTPException(400, "from / to must be YYYY-MM-DD HH:MM[:SS]")
    if t1 < t0:
        t0, t1 = t1, t0
    with conn.cursor() as cur:
        cur.execute("""SELECT t.i_trip_no, t.i_cnr_id, t.s_trans_name, t.s_asset_id, t.s_device_id,
                              t.s_driver_name, t.s_org_node_name, t.s_dest_node_name, t.s_trip_scope,
                              t.dt_trip_start, t.dt_trip_ata, t.s_close_reason
                       FROM tta_trips t WHERE t.i_trip_no = %s""", (trip_id,))
        trip = cur.fetchone()
        if not trip or (scope.active and trip["i_cnr_id"] != scope.id):
            raise HTTPException(404, "Trip not found in scope")
        cur.execute("""SELECT dt_message, d_lat, d_long, i_speed, is_moving, s_status,
                              s_wpnt1, i_wpnt1_mt, s_device_id
                       FROM tta_trip_gps WHERE i_trip_no = %s AND dt_message BETWEEN %s AND %s
                       ORDER BY dt_message""", (trip_id, t0, t1))
        pings = cur.fetchall()
        cur.execute("SELECT COUNT(*) AS n FROM tta_trip_gps WHERE i_trip_no = %s", (trip_id,))
        retained = cur.fetchone()["n"] > 0
    total = len(pings)
    pings = _thin(pings)
    fmt = lambda d: d.strftime("%Y-%m-%d %H:%M:%S") if d else None  # noqa: E731
    return {
        "trip": {"trip_id": trip["i_trip_no"], "transporter": trip["s_trans_name"], "vehicle": trip["s_asset_id"],
                 "device": trip["s_device_id"], "driver": trip["s_driver_name"],
                 "origin": trip["s_org_node_name"], "destination": trip["s_dest_node_name"],
                 "feed": trip["s_trip_scope"], "dispatched": fmt(trip["dt_trip_start"]),
                 "arrived": fmt(trip["dt_trip_ata"]), "close_reason": trip["s_close_reason"]},
        "window": {"from": fmt(t0), "to": fmt(t1)},
        "retained": retained,
        "total_points": total,
        "note": (("The raw GPS points for this trip were cleared after the retention period. "
                  "The stored event record (times, position, distances) is what remains as proof.")
                 if not retained else
                 (f"Long event: showing {len(pings)} of {total} GPS points, evenly spaced "
                  "(first and last included).") if len(pings) < total else None),
        "pings": [{"time": fmt(p["dt_message"]), "lat": float(p["d_lat"]), "lng": float(p["d_long"]),
                   "speed_kmph": p["i_speed"], "moving": bool(p["is_moving"]) if p["is_moving"] is not None else None,
                   "status": p["s_status"], "nearest_place": p["s_wpnt1"], "nearest_place_m": p["i_wpnt1_mt"],
                   "device": p["s_device_id"]} for p in pings],
        "source": "tta_trip_gps (raw device points) and tta_trips",
    }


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
    "trip. " + TRIP_SCOPE_NOTE))
def list_routes(
    page: int = Query(1, ge=1),
    limit: int = Query(20, ge=1, le=100),
    search: Optional[str] = None,
    sort_by: str = "trip_count",
    sort_order: str = "desc",
    date_from: str = "",
    date_to: str = "",
    trip_scope: str = Depends(trip_scope_param),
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
    src, src_p = summary_source("route_summary", scope, date_from, date_to, trip_scope)
    params = src_p + params

    with conn.cursor() as cur:
        cur.execute(f"SELECT COUNT(*) AS cnt FROM {src} {where}", params)
        total = cur.fetchone()["cnt"]

        cur.execute(
            f"""
            SELECT id, origin, destination, route_name, trip_count, delivery_count,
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
                             date_from, date_to, trip_scope)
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
    "trip. " + TRIP_SCOPE_NOTE))
def get_route_detail(origin: str, destination: str, date_from: str = "", date_to: str = "",
                     trip_scope: str = Depends(trip_scope_param),
                     scope: ConsignorScope = Depends(consignor_scope), conn=Depends(get_db)):
    cnr_sum, cnr_sum_p = summary_clause(scope)
    tclause, tparams = base_clause(scope, "cnr_id", alias="t")
    # the date window rides along with the consignor filter on every trips query
    for c, p in date_frags("t.trip_start", date_from, date_to):
        tclause, tparams = (f"{tclause} AND {c}" if tclause else c), tparams + p
    tfilter = f" AND {tclause}" if tclause else ""
    # route_time_patterns is a stored ZONAL all-time rollup; any other scope is live
    windowed = bool(date_from or date_to) or trip_scope != "ZONAL"
    trips_src = trips_from(trip_scope)
    src, src_p = summary_source("route_summary", scope, date_from, date_to, trip_scope)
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
                conn, scope, "route", [(origin, destination)], date_from, date_to, trip_scope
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
                       ROUND(AVG(t.trip_duration_minutes), 2) AS avg_duration, COUNT(DISTINCT trip_key) AS trip_count, COUNT(*) AS delivery_count,
                       ROUND(SUM(CASE WHEN t.eta_met = 1 THEN 1 ELSE 0 END) / NULLIF(COUNT(t.eta_met), 0) * 100, 2) AS eta_success_rate
                FROM {trips_src} t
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
            SELECT d.id AS driver_id, d.name AS driver_name, COUNT(DISTINCT trip_key) AS trip_count, COUNT(*) AS delivery_count,
                   ROUND(AVG(t.trip_duration_minutes), 2) AS avg_duration,
                   ROUND(SUM(CASE WHEN t.eta_met = 1 THEN 1 ELSE 0 END) / NULLIF(COUNT(t.eta_met), 0) * 100, 2) AS eta_rate
            FROM {trips_src} t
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
            FROM {trips_src} t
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