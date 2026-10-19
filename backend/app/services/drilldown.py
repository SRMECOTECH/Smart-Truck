"""Drill-down executors — turn a catalog spec into rows.

One public entry point, `run()`, hides the fact that two very different engines
answer drill-downs:

  * `source="tta"`   -> the cached pandas frame in `tta_dashboard` (analytics)
  * `source="fleet"` -> raw SQL over the legacy `trips` table (main Dashboard)

Both return the same `{total, matched, returned, rows}` shape so the API layer
and every client stay engine-agnostic.

Tenancy is never decided here: the caller passes an already-resolved
`ConsignorScope`, and both paths apply it — the TTA path through `f["cnr_id"]`
(see tta_dashboard.apply_filters) and the fleet path through `base_clause`.
"""
import logging

from backend.app.core.consignor import ConsignorScope, base_clause
from backend.app.core.sql import TTA_DELIVERY_JOIN, and_where, date_frags, trips_from
from backend.app.services import tta_dashboard as tta

logger = logging.getLogger(__name__)

MAX_LIMIT = 5000
DEFAULT_LIMIT = 100

# ----------------------------------------------------------------------
# Fleet (raw SQL) — mirrors the queries the /dashboard drill endpoints use
# ----------------------------------------------------------------------

# `{trips}` is filled with core.sql.trips_from(scope) at query time: the fleet
# drills read the same trip population as the page they open from.
_FLEET_TRIP_SELECT = """
    SELECT t.id, t.dispatch_entry_no, t.trip_start, t.trip_status,
           t.eta_met, t.trip_km, t.avg_speed_kmph,
           t.trip_duration_minutes, t.eta_delay_minutes,
           d.name  AS driver_name, v.asset_id AS vehicle,
           o.name  AS origin,      dst.name   AS destination
    FROM {trips} t
    LEFT JOIN drivers   d   ON d.id   = t.driver_id
    LEFT JOIN vehicles  v   ON v.id   = t.vehicle_id
    LEFT JOIN locations o   ON o.id   = t.origin_id
    LEFT JOIN locations dst ON dst.id = t.destination_id
"""

_FLEET_COUNT_FROM = """
    FROM {trips} t
    LEFT JOIN drivers   d   ON d.id   = t.driver_id
    LEFT JOIN vehicles  v   ON v.id   = t.vehicle_id
    LEFT JOIN locations o   ON o.id   = t.origin_id
    LEFT JOIN locations dst ON dst.id = t.destination_id
"""

# Output alias -> qualified column. Doubles as the ORDER BY whitelist: a sort key
# absent from this map is dropped, never interpolated.
_FLEET_TRIP_SORT = {
    "trip_start": "t.trip_start", "trip_km": "t.trip_km",
    "avg_speed_kmph": "t.avg_speed_kmph", "eta_met": "t.eta_met",
    "dispatch_entry_no": "t.dispatch_entry_no", "trip_status": "t.trip_status",
    "driver_name": "d.name", "vehicle": "v.asset_id", "destination": "dst.name",
    "origin": "o.name", "trip_duration_minutes": "t.trip_duration_minutes",
    "eta_delay_minutes": "t.eta_delay_minutes",
}

_FLEET_ENTITY = {
    "driver": {
        "sql": """
            SELECT t.driver_id, d.name AS driver_name, d.mobile1 AS driver_mobile,
                   COUNT(DISTINCT trip_key) AS total_trips, COUNT(*) AS total_deliveries,
                   ROUND(SUM(CASE WHEN t.eta_met = 1 THEN 1 ELSE 0 END)
                         / NULLIF(COUNT(t.eta_met), 0) * 100, 2) AS eta_success_rate,
                   ROUND(SUM(t.trip_km), 2) AS total_distance_km
            FROM {trips} t JOIN drivers d ON d.id = t.driver_id
            LEFT JOIN locations o ON o.id = t.origin_id
            LEFT JOIN locations dst ON dst.id = t.destination_id
        """,
        "group": "GROUP BY t.driver_id, d.name, d.mobile1",
        "id_col": "t.driver_id",
        "guard": ("t.driver_id IS NOT NULL", []),
        "sort": {"total_trips": "total_trips", "eta_success_rate": "eta_success_rate",
                 "total_distance_km": "total_distance_km", "driver_name": "d.name"},
    },
    "vehicle": {
        "sql": """
            SELECT t.vehicle_id, v.asset_id, v.asset_type,
                   COUNT(DISTINCT trip_key) AS total_trips, COUNT(*) AS total_deliveries,
                   ROUND(SUM(t.trip_km), 2) AS total_distance_km,
                   ROUND(AVG(t.avg_speed_kmph), 2) AS avg_speed_kmph
            FROM {trips} t JOIN vehicles v ON v.id = t.vehicle_id
            LEFT JOIN locations o ON o.id = t.origin_id
            LEFT JOIN locations dst ON dst.id = t.destination_id
        """,
        "group": "GROUP BY t.vehicle_id, v.asset_id, v.asset_type",
        "id_col": "t.vehicle_id",
        "guard": ("t.vehicle_id IS NOT NULL", []),
        "sort": {"total_trips": "total_trips", "total_distance_km": "total_distance_km",
                 "avg_speed_kmph": "avg_speed_kmph", "asset_id": "v.asset_id"},
    },
}

# subject_type -> the fleet column that scopes to one entity.
_FLEET_SUBJECT = {"driver": "t.driver_id", "vehicle": "t.vehicle_id"}
# subject_type -> the TTA filter it maps onto, so one API param works on both
# stacks even though the TTA frame keys entities by name rather than id.
_TTA_SUBJECT = {
    "transporter": "transporters", "vehicle": "vehicles", "driver": "drivers",
    "consignee": "consignees", "destination": "destinations", "consignor": "consignors",
}


def _stringify(rows: list[dict]) -> list[dict]:
    """JSON-safe rows: dates/Decimals to str, MySQL tinyint(1) to bool."""
    for r in rows:
        for k, v in list(r.items()):
            if hasattr(v, "isoformat"):
                r[k] = str(v)
            elif k == "eta_met" and v is not None:
                r[k] = bool(v)
    return rows


def _fleet_where(spec, scope: ConsignorScope, date_from: str, date_to: str,
                 subject_type: str, subject_id, apply_mask: bool, guard=None):
    frags = [base_clause(scope, "cnr_id", "t")]
    if guard:
        frags.append(guard)
    frags.extend(date_frags("t.trip_start", date_from, date_to))
    # Entity-detail KPIs come from the `*_summary` tables, which are built from a
    # filtered subset of `trips`; apply the same filter or the counts diverge.
    if spec.sql_base:
        frags.append(spec.sql_base)
    if subject_id not in (None, ""):
        col = _FLEET_SUBJECT.get(subject_type or "")
        if col:
            frags.append((f"{col} = %s", [subject_id]))
        elif subject_type == "route":
            # RouteDetail is keyed by origin/destination *names*, passed as
            # "ORIGIN||DESTINATION" to match the app's own route URLs.
            origin, _, dest = str(subject_id).partition("||")
            if origin and dest:
                frags.append(("o.name = %s AND dst.name = %s", [origin, dest]))
    # The denominator always applies: COUNT(t.eta_met) ignores NULLs, so an ETA
    # rate is a share of trips *with* an outcome. Counting the rest would make
    # the drawer disagree with the tile.
    if spec.sql_denominator:
        frags.append(spec.sql_denominator)
    if apply_mask and spec.sql_mask:
        frags.append(spec.sql_mask)
    return and_where(*frags)


def _fleet_scope(f: dict) -> str:
    """The one feed a drill reads (dashboard_filters resolved it; ZONAL default)."""
    return f.get("trip_scope") or "ZONAL"


def _fleet_run(conn, spec, scope, date_from, date_to, subject_type, subject_id,
               mode, limit, offset, sort, order, trip_scope: str = "ZONAL") -> dict:
    asc = "ASC" if (order or spec.order) == "asc" else "DESC"
    src = trips_from(trip_scope)
    count_from = _FLEET_COUNT_FROM.replace("{trips}", src)
    trip_select = _FLEET_TRIP_SELECT.replace("{trips}", src)
    entity = _FLEET_ENTITY.get(spec.group_by or "") if spec.row_type == "entity" else None
    guard = entity["guard"] if entity else None

    def count(apply_mask: bool, distinct_col: str | None = None) -> int:
        where, params = _fleet_where(spec, scope, date_from, date_to,
                                     subject_type, subject_id, apply_mask, guard)
        what = f"COUNT(DISTINCT {distinct_col})" if distinct_col else "COUNT(*)"
        # Same JOIN chain as the row query: a route subject filters on
        # o.name/dst.name, and those aliases must exist here too.
        with conn.cursor() as cur:
            cur.execute(f"SELECT {what} AS c {count_from} {where}", params)
            return int(cur.fetchone()["c"])

    if entity:
        total = matched = count(False, entity["id_col"])
        sort_expr = entity["sort"].get(sort or spec.sort or "", "total_trips")
        where, params = _fleet_where(spec, scope, date_from, date_to,
                                     subject_type, subject_id, False, guard)
        with conn.cursor() as cur:
            # unique tie-break: tied sort values otherwise shuffle between pages
            cur.execute(f"{entity['sql'].replace('{trips}', src)} {where} {entity['group']} "
                        f"ORDER BY {sort_expr} {asc}, {entity['id_col']} LIMIT %s OFFSET %s",
                        params + [limit, offset])
            rows = _stringify(cur.fetchall())
        return {"total": total, "matched": matched, "returned": len(rows), "rows": rows}

    # Rows are deliveries; a trip-count KPI counts distinct trips over them.
    total = count(False, spec.sql_count_distinct)
    use_mask = mode != "all" and spec.sql_mask is not None
    matched = count(True, spec.sql_count_distinct) if use_mask else total
    sort_expr = _FLEET_TRIP_SORT.get(sort or spec.sort or "", "t.trip_start")
    where, params = _fleet_where(spec, scope, date_from, date_to,
                                 subject_type, subject_id, use_mask)
    with conn.cursor() as cur:
        cur.execute(f"{trip_select} {where} ORDER BY {sort_expr} {asc}, t.id "
                    f"LIMIT %s OFFSET %s", params + [limit, offset])
        rows = _stringify(cur.fetchall())
    keep = tta._drill_columns(spec, set(rows[0]) if rows else set())
    if keep:
        rows = [{k: r.get(k) for k in keep} for r in rows]
    return {"total": total, "matched": matched, "returned": len(rows), "rows": rows}


# ----------------------------------------------------------------------
# TTA trips list (raw SQL) — the Trips board's own KPI block
# ----------------------------------------------------------------------
# The Trips page computes its headline KPIs in SQL over `tta_trips`, filtered by
# its own free-text `search` and `status` controls — a different filter model
# from the analytics filter bar, and a slightly different set of definitions.
# Drilling it through the pandas engine would quietly answer a different
# question, so it gets its own executor and reconciles exactly.

_TTA_SQL_SELECT = """
    SELECT t.i_trip_no, t.dt_trip_start, t.s_trans_name, t.s_asset_id,
           t.s_dest_node_name, t.s_driver_name, t.c_trip_status, t.i_gps_ping_count,
           m.i_transit_time_min, m.i_detention_min, m.d_distance_travelled_km,
           m.i_delivery_delta_min
    FROM tta_trips t
    LEFT JOIN tta_trip_metrics m ON m.i_trip_no = t.i_trip_no
"""

# Delivery-grain rows (spec.sql_grain == "delivery"): the same columns, but
# departure / destination / measures are the delivery's own (alias m).
_TTA_SQL_SELECT_DELIVERY = """
    SELECT t.i_trip_no, m.i_trip_seq AS leg, m.dt_trip_start, t.s_trans_name, t.s_asset_id,
           m.s_dest_node_name, t.s_driver_name, t.c_trip_status, t.i_gps_ping_count,
           m.i_transit_time_min, m.i_detention_min, m.d_distance_travelled_km,
           m.i_delivery_delta_min
    FROM tta_trips t
""" + TTA_DELIVERY_JOIN

_TTA_SQL_SORT = {
    "i_trip_no": "t.i_trip_no", "dt_trip_start": "t.dt_trip_start",
    "s_trans_name": "t.s_trans_name", "s_asset_id": "t.s_asset_id",
    "s_dest_node_name": "t.s_dest_node_name", "s_driver_name": "t.s_driver_name",
    "c_trip_status": "t.c_trip_status", "i_gps_ping_count": "t.i_gps_ping_count",
    "i_transit_time_min": "m.i_transit_time_min", "i_detention_min": "m.i_detention_min",
    "d_distance_travelled_km": "m.d_distance_travelled_km",
    "i_delivery_delta_min": "m.i_delivery_delta_min",
}

_TTA_SEARCH_SQL = """(CAST(t.i_trip_no AS CHAR) LIKE %s OR t.s_asset_id LIKE %s
                   OR t.s_cnr_name LIKE %s OR t.s_org_node_name LIKE %s
                   OR t.s_dest_node_name LIKE %s OR t.s_driver_name LIKE %s)"""


def _tta_sql_where(spec, scope, f, apply_mask: bool):
    """Mirrors the WHERE the Trips board builds (api/tta.py:list_tta_trips), so
    the drill counts exactly the trips — or deliveries — its KPI counted."""
    d = "m" if spec.sql_grain == "delivery" else "t"
    frags = [base_clause(scope, "i_cnr_id", "t")]
    search = (f.get("search") or "").strip()
    if search:
        frags.append((_TTA_SEARCH_SQL.replace("t.s_dest_node_name", f"{d}.s_dest_node_name"),
                      [f"%{search}%"] * 6))
    status = f.get("status")
    if status:
        frags.append(("t.c_trip_status = %s", [status]))
    # same window and feed as the board's KPI strip
    frags.append(("t.s_trip_scope = %s", [f.get("trip_scope") or "ZONAL"]))
    frags.extend(date_frags(f"{d}.dt_trip_start", f.get("date_from") or "", f.get("date_to") or ""))
    if spec.sql_denominator:
        frags.append(spec.sql_denominator)
    if apply_mask and spec.sql_mask:
        frags.append(spec.sql_mask)
    return and_where(*frags)


def _tta_sql_run(conn, spec, scope, f, mode, limit, offset, sort, order) -> dict:
    asc = "ASC" if (order or spec.order) == "asc" else "DESC"

    delivery = spec.sql_grain == "delivery"
    from_sql = (f"FROM tta_trips t {TTA_DELIVERY_JOIN}" if delivery else
                "FROM tta_trips t LEFT JOIN tta_trip_metrics m ON m.i_trip_no = t.i_trip_no")

    def count(apply_mask: bool) -> int:
        where, params = _tta_sql_where(spec, scope, f, apply_mask)
        with conn.cursor() as cur:
            cur.execute(f"SELECT COUNT(*) AS c {from_sql} {where}", params)
            return int(cur.fetchone()["c"])

    total = count(False)
    use_mask = mode != "all" and spec.sql_mask is not None
    matched = count(True) if use_mask else total
    sort_expr = _TTA_SQL_SORT.get(sort or spec.sort or "", "t.dt_trip_start")
    if delivery:
        sort_expr = sort_expr.replace("t.dt_trip_start", "m.dt_trip_start").replace(
            "t.s_dest_node_name", "m.s_dest_node_name")
    where, params = _tta_sql_where(spec, scope, f, use_mask)
    select = _TTA_SQL_SELECT_DELIVERY if delivery else _TTA_SQL_SELECT
    tiebreak = "t.i_trip_no, m.i_trip_seq" if delivery else "t.i_trip_no"
    with conn.cursor() as cur:
        cur.execute(f"{select} {where} ORDER BY {sort_expr} {asc}, {tiebreak} "
                    f"LIMIT %s OFFSET %s", params + [limit, offset])
        rows = _stringify(cur.fetchall())
    keep = tta._drill_columns(spec, set(rows[0]) if rows else set())
    if keep:
        rows = [{k: r.get(k) for k in keep} for r in rows]
    return {"total": total, "matched": matched, "returned": len(rows), "rows": rows}


# ----------------------------------------------------------------------
# Waypoint registry
# ----------------------------------------------------------------------
# Every KPI on the Waypoint Analysis board summarises the registry itself, so a
# drill lists waypoints rather than trips (`row_type: aggregate`).
#
# The registry is a FLEET-WIDE pattern store with no consignor dimension — see
# _WAYPOINT_REGISTRY_SCOPED_NOTE in api/tta.py. The API layer refuses these
# drills under a consignor scope via `scoped_available`, so this executor is
# only ever reached unscoped.

_REGISTRY_SELECT = """
    SELECT w.id, w.s_wpnt, w.s_state, w.first_seen, w.last_seen,
           s.total_trips, s.total_vehicles, s.total_pings,
           s.stopped_min, s.stop_events, s.avg_stop_min, s.longest_stop_min
    FROM tta_waypoints w
    LEFT JOIN tta_waypoint_stats s ON s.waypoint_id = w.id
"""

_REGISTRY_SORT = {
    "s_wpnt": "w.s_wpnt", "s_state": "w.s_state", "last_seen": "w.last_seen",
    "total_trips": "s.total_trips", "total_vehicles": "s.total_vehicles",
    "total_pings": "s.total_pings", "stopped_min": "s.stopped_min",
    "stop_events": "s.stop_events", "avg_stop_min": "s.avg_stop_min",
    "longest_stop_min": "s.longest_stop_min",
}


def _registry_run(conn, spec, f, mode, limit, offset, sort, order) -> dict:
    asc = "ASC" if (order or spec.order) == "asc" else "DESC"
    frags = []
    search = (f.get("search") or "").strip()
    if search:
        frags.append(("(w.s_wpnt LIKE %s OR w.s_state LIKE %s)", [f"%{search}%"] * 2))
    if spec.sql_denominator:
        frags.append(spec.sql_denominator)
    base_where, base_params = and_where(*frags)

    masked = list(frags)
    if mode != "all" and spec.sql_mask:
        masked.append(spec.sql_mask)
    where, params = and_where(*masked)

    def count(w, p) -> int:
        with conn.cursor() as cur:
            cur.execute(f"""SELECT COUNT(*) AS c FROM tta_waypoints w
                            LEFT JOIN tta_waypoint_stats s ON s.waypoint_id = w.id {w}""", p)
            return int(cur.fetchone()["c"])

    total = count(base_where, base_params)
    matched = count(where, params) if where != base_where else total
    sort_expr = _REGISTRY_SORT.get(sort or spec.sort or "", "s.stopped_min")
    with conn.cursor() as cur:
        cur.execute(f"{_REGISTRY_SELECT} {where} ORDER BY {sort_expr} {asc}, w.id "
                    f"LIMIT %s OFFSET %s", params + [limit, offset])
        rows = _stringify(cur.fetchall())
    keep = tta._drill_columns(spec, set(rows[0]) if rows else set())
    if keep:
        rows = [{k: r.get(k) for k in keep} for r in rows]
    return {"total": total, "matched": matched, "returned": len(rows), "rows": rows}


# ----------------------------------------------------------------------
# GPS network aggregates
# ----------------------------------------------------------------------
# The Network board's KPIs come from gps_waypoint_agg / gps_network_kpi, which
# DO carry a cnr_id dimension (rollup 0 when unscoped) — unlike the waypoint
# registry above. So these drills stay consignor-safe.

_NETWORK_SORT = {
    "waypoint": "waypoint", "state": "state", "trips": "trips",
    "vehicles": "vehicles", "pings": "pings", "stopped_hours": "stopped_hours",
    "moving_hours": "moving_hours",
}


def _network_run(conn, spec, scope, mode, limit, offset, sort, order) -> dict:
    cid = scope.summary_id
    asc = "ASC" if (order or spec.order) == "asc" else "DESC"
    sort_expr = _NETWORK_SORT.get(sort or spec.sort or "", "stopped_hours")

    if spec.group_by == "state":
        # "States covered" counts states, so its rows are states.
        with conn.cursor() as cur:
            cur.execute("SELECT COUNT(DISTINCT state) AS c FROM gps_waypoint_agg "
                        "WHERE cnr_id = %s AND state IS NOT NULL", (cid,))
            total = int(cur.fetchone()["c"])
            # trips/vehicles are DISTINCT counts: summing them across a state's
            # waypoints counts one trip once per waypoint it passed (JH read
            # 34,524 trips vs 1,649). Take them from the per-state rollup.
            # pings/hours too: waypoint rows carry one MAX(state) each, so their
            # sums drift from the State-wise table (OR 283,356 vs 283,071 pings).
            cur.execute(f"""SELECT w.state, COUNT(*) AS waypoints, MAX(s.trips) AS trips,
                                   MAX(s.vehicles) AS vehicles, MAX(s.pings) AS pings,
                                   MAX(s.stopped_hours) AS stopped_hours
                            FROM gps_waypoint_agg w
                            LEFT JOIN gps_state_agg s ON s.cnr_id = w.cnr_id AND s.state = w.state
                            WHERE w.cnr_id = %s AND w.state IS NOT NULL
                            GROUP BY w.state
                            ORDER BY {'stopped_hours' if sort_expr not in ('trips','pings','vehicles') else sort_expr} {asc}, w.state
                            LIMIT %s OFFSET %s""", (cid, limit, offset))
            rows = _stringify(cur.fetchall())
        return {"total": total, "matched": total, "returned": len(rows), "rows": rows}

    where = "WHERE cnr_id = %s"
    params: list = [cid]
    if mode != "all" and spec.sql_mask:
        where += f" AND {spec.sql_mask[0]}"
        params += spec.sql_mask[1]
    with conn.cursor() as cur:
        cur.execute("SELECT COUNT(*) AS c FROM gps_waypoint_agg WHERE cnr_id = %s", (cid,))
        total = int(cur.fetchone()["c"])
        cur.execute(f"SELECT COUNT(*) AS c FROM gps_waypoint_agg {where}", params)
        matched = int(cur.fetchone()["c"])
        cur.execute(f"""SELECT waypoint, state, trips, vehicles, pings,
                               stopped_hours, moving_hours
                        FROM gps_waypoint_agg {where}
                        ORDER BY {sort_expr} {asc}, waypoint LIMIT %s OFFSET %s""",
                    params + [limit, offset])
        rows = _stringify(cur.fetchall())
    keep = tta._drill_columns(spec, set(rows[0]) if rows else set())
    if keep:
        rows = [{k: r.get(k) for k in keep} for r in rows]
    return {"total": total, "matched": matched, "returned": len(rows), "rows": rows}


# ----------------------------------------------------------------------
# Hotspot clusters
# ----------------------------------------------------------------------
# The investigation queue hides low-support and amenity-adjacent clusters by
# default (see api/hotspots.py) — a drill must hide them too, or the drawer
# shows more clusters than the tile counted.

_HOTSPOT_SORT = {
    "s_place_key": "s_place_key", "d_score": "d_score", "i_stops": "i_stops",
    "i_trips": "i_trips", "i_vehicles": "i_vehicles", "i_carriers": "i_carriers",
    "d_median_dwell_min": "d_median_dwell_min", "s_nearest_node": "s_nearest_node",
    "dt_last_seen": "dt_last_seen",
}

# The board's "Hotspots in queue" tile counts EVERY cluster, while the queue it
# shows hides low-support and amenity-adjacent ones. Rather than pick a side, the
# drill reports total = all clusters (matching the tile) and matched = the
# visible queue, so the drawer reads "205 of 279" and the gap explains itself.
_HOTSPOT_VISIBLE = ("b_low_support = 0 AND (s_amenity_hint IS NULL OR s_amenity_hint = '')", [])


def _hotspot_run(conn, spec, scope, mode, limit, offset, sort, order) -> dict:
    cid = scope.summary_id
    asc = "ASC" if (order or spec.order) == "asc" else "DESC"
    sort_expr = _HOTSPOT_SORT.get(sort or spec.sort or "", "d_score")
    where = "WHERE cnr_id = %s"
    params: list = [cid]
    if mode != "all":
        where += f" AND {_HOTSPOT_VISIBLE[0]}"
    with conn.cursor() as cur:
        cur.execute("SELECT COUNT(*) AS c FROM gps_stop_clusters WHERE cnr_id = %s", (cid,))
        total = int(cur.fetchone()["c"])
        cur.execute(f"SELECT COUNT(*) AS c FROM gps_stop_clusters {where}", params)
        matched = int(cur.fetchone()["c"])
        cur.execute(f"""SELECT id, s_place_key, d_score, i_stops, i_trips, i_vehicles,
                               i_carriers, d_median_dwell_min, s_nearest_node, dt_last_seen
                        FROM gps_stop_clusters {where}
                        ORDER BY {sort_expr} {asc}, id LIMIT %s OFFSET %s""",
                    params + [limit, offset])
        rows = _stringify(cur.fetchall())
    keep = tta._drill_columns(spec, set(rows[0]) if rows else set())
    if keep:
        rows = [{k: r.get(k) for k in keep} for r in rows]
    return {"total": total, "matched": matched, "returned": len(rows), "rows": rows}


# ----------------------------------------------------------------------
# Per-trip and per-waypoint events  (row_type: "event")
# ----------------------------------------------------------------------
# A single trip's KPIs summarise that trip's own GPS trail, so they drill to the
# trail rather than to a list of trips. The rows come from the *same* service
# calls the detail pages render, so a drill can never disagree with the page.
#
# Everything here needs a subject: `?subject_type=trip&subject_id=<i_trip_no>`
# (or `waypoint`). Tenancy is enforced per record — the GPS/analysis tables carry
# no consignor column of their own, so the trip's owner is resolved and a
# mismatch 404s rather than leaking another consignor's trail.

_GPS_SQL = """
    SELECT dt_message, s_status, i_speed, i_status_speed_kmph, is_moving,
           s_wpnt1, s_wpnt1_st_abbr, i_cdist
    FROM tta_trip_gps WHERE i_trip_no = %s ORDER BY dt_message
"""


def _load_gps(conn, trip_no: int) -> list[dict]:
    """The trail as display rows. `hour` and `cum_km` are derived here so specs
    can filter on them declaratively."""
    with conn.cursor() as cur:
        cur.execute(_GPS_SQL, (trip_no,))
        rows = cur.fetchall()
    out = []
    for r in rows:
        ts = r["dt_message"]
        spd = r["i_status_speed_kmph"] if r["i_status_speed_kmph"] is not None else (r["i_speed"] or 0)
        out.append({
            "dt_message": str(ts) if ts else None,
            "s_status": r["s_status"],
            "i_speed": int(spd or 0),
            "is_moving": bool(r["is_moving"]),
            "s_wpnt1": r["s_wpnt1"],
            "state": r["s_wpnt1_st_abbr"],
            "cum_km": round((r["i_cdist"] or 0) / 1000, 1),
            "hour": ts.hour if ts else None,
        })
    return out


def _cost_rows(cost: dict) -> list[dict]:
    """The cost KPIs are a breakdown, so the rows are its components."""
    if not cost:
        return []
    p = cost.get("params") or {}
    price = p.get("fuel_price_per_liter") or 0
    moving_fuel = cost.get("moving_fuel_liters") or 0
    return [
        {"item": "Fuel — moving", "amount": round(moving_fuel * price),
         "basis": f"{moving_fuel} L at Rs {price}/L"},
        {"item": "Fuel — idling", "amount": cost.get("idle_waste_inr"),
         "basis": "engine-on standstill estimate"},
        {"item": "Driver", "amount": cost.get("driver_cost_inr"),
         "basis": "time-based driver cost"},
        {"item": "Total", "amount": cost.get("total_cost_inr"),
         "basis": f"Rs {cost.get('cost_per_km')} per km"},
    ]


def _event_bundle(conn, subject_type: str, subject_id) -> dict:
    """Load every dataset a trip's (or waypoint's) event drills can draw on.

    Loaded lazily per key: a GPS drill never pays for the analysis pass, and the
    analysis pass is shared by the ten specs derived from it.
    """
    cache: dict = {}

    def analysis():
        if "a" not in cache:
            from backend.app.services.tta_analysis import build_trip_analysis
            cache["a"] = build_trip_analysis(conn, int(subject_id)) or {}
        return cache["a"]

    def loaders_trip():
        return {
            "gps": lambda: _load_gps(conn, int(subject_id)),
            "stops": lambda: (analysis().get("stops") or {}).get("events") or [],
            "stop_reasons": lambda: (analysis().get("stops") or {}).get("categories") or [],
            "overspeed": lambda: (analysis().get("speed") or {}).get("overspeed_segments") or [],
            "visits": lambda: (analysis().get("waypoints") or {}).get("visits") or [],
            "crossings": lambda: (analysis().get("waypoints") or {}).get("state_crossings") or [],
            "cost": lambda: _cost_rows(analysis().get("cost") or {}),
            "stations": lambda: _plant_stations(conn, int(subject_id)),
        }

    def loaders_waypoint():
        def visits():
            from backend.app.services.tta_waypoints import waypoint_detail
            d = waypoint_detail(conn, int(subject_id)) or {}
            rows = d.get("visits") or []
            for v in rows:
                v["first_ping"] = str(v["first_ping"]) if v.get("first_ping") else None
                v["last_ping"] = str(v["last_ping"]) if v.get("last_ping") else None
            return rows
        return {"wp_visits": visits}

    return loaders_waypoint() if subject_type == "waypoint" else loaders_trip()


def _plant_stations(conn, trip_no: int) -> list[dict]:
    from backend.app.services.tta_plant_delay import build_plant_delay
    return ((build_plant_delay(conn, trip_no) or {}).get("stations")) or []


def _event_run(conn, spec, scope: ConsignorScope, mode, limit, offset,
               sort, order, subject_type, subject_id) -> dict:
    if subject_id in (None, ""):
        raise ValueError(f"{spec.key} needs subject_type/subject_id "
                         f"(e.g. ?subject_type={spec.subject or 'trip'}&subject_id=…)")

    subject = spec.subject or "trip"
    if subject == "trip":
        # Per-record tenancy: 404 rather than leak another consignor's trail.
        from backend.app.core.consignor import enforce_tta_trip_scope
        enforce_tta_trip_scope(conn, scope, int(subject_id))

    loaders = _event_bundle(conn, subject, subject_id)
    loader = loaders.get(spec.dataset)
    if loader is None:
        return {"total": 0, "matched": 0, "returned": 0, "rows": []}
    rows = loader()

    total = len(rows)
    sub = rows
    if mode != "all" and spec.event_filter is not None:
        sub = spec.event_filter(rows)
    matched = len(sub)

    sort_col = sort or spec.sort
    if sort_col and sub and sort_col in sub[0]:
        asc = (order or spec.order) == "asc"
        sub = sorted(sub, key=lambda r: (r.get(sort_col) is None, r.get(sort_col)),
                     reverse=not asc)

    page = sub[offset:offset + limit]
    keep = tta._drill_columns(spec, set(page[0]) if page else set())
    if keep:
        page = [{k: r.get(k) for k in keep} for r in page]
    return {"total": total, "matched": matched, "returned": len(page), "rows": page}


# ----------------------------------------------------------------------
# Dispatcher
# ----------------------------------------------------------------------

# ----------------------------------------------------------------------
# Geofence metrics
# ----------------------------------------------------------------------
# Its own population, deliberately: `total` is the trips geofence derivation
# RESOLVED, not every trip in the window. A fence metric exists only where a
# fence is authored and the pings survived retention, so counting unmeasurable
# trips in the denominator would report a fleet-wide zero for a metric that was
# simply never computed.

_FENCE_SORT = {
    "i_trip_no": "fm.i_trip_no", "dt_trip_start": "t.dt_trip_start",
    "s_trans_name": "t.s_trans_name", "s_org_node_name": "t.s_org_node_name",
    "s_dest_node_name": "t.s_dest_node_name", "s_asset_id": "t.s_asset_id",
    "i_origin_detention_min": "fm.i_origin_detention_min",
    "i_origin_reentries": "fm.i_origin_reentries",
    "i_dest_arrival_lag_min": "fm.i_dest_arrival_lag_min",
    "i_dest_dwell_min": "fm.i_dest_dwell_min",
    "i_line_haul_min": "fm.i_line_haul_min",
    "i_start_drift_min": "fm.i_start_drift_min",
    "i_detention_min": "m.i_detention_min",
    "i_transit_time_min": "m.i_transit_time_min",
}

_FENCE_FROM = """FROM tta_trip_fence_metrics fm
                 JOIN tta_trips t ON t.i_trip_no = fm.i_trip_no
                 LEFT JOIN tta_trip_metrics m ON m.i_trip_no = fm.i_trip_no"""


def _fence_run(conn, spec, scope, f, mode, limit, offset, sort, order) -> dict:
    where = [spec.sql_base[0]] if spec.sql_base else ["1 = 1"]
    params: list = list(spec.sql_base[1]) if spec.sql_base else []

    # Tenancy lives on the trip, not on the metrics row -- same reason
    # enforce_tta_trip_scope exists for the per-trip TTA endpoints.
    if scope.active:
        where.append("t.i_cnr_id = %s")
        params.append(scope.id)
    # Date window on the departure stamp, matching every other TTA surface.
    if f.get("date_from"):
        where.append("t.dt_trip_start >= %s")
        params.append(f["date_from"])
    if f.get("date_to"):
        where.append("t.dt_trip_start < DATE_ADD(%s, INTERVAL 1 DAY)")
        params.append(f["date_to"])

    denom_sql, denom_args = spec.sql_denominator or ("", [])
    if denom_sql:
        where.append(denom_sql)
        params += list(denom_args)

    base_where = " AND ".join(where)
    base_params = list(params)

    mask_where, mask_params = base_where, list(base_params)
    if mode != "all" and spec.sql_mask:
        mask_where += f" AND {spec.sql_mask[0]}"
        mask_params += list(spec.sql_mask[1])

    asc = "ASC" if (order or spec.order) == "asc" else "DESC"
    sort_expr = _FENCE_SORT.get(sort or spec.sort or "", "fm.i_trip_no")

    with conn.cursor() as cur:
        cur.execute(f"SELECT COUNT(*) AS c {_FENCE_FROM} WHERE {base_where}", base_params)
        total = int(cur.fetchone()["c"])
        cur.execute(f"SELECT COUNT(*) AS c {_FENCE_FROM} WHERE {mask_where}", mask_params)
        matched = int(cur.fetchone()["c"])
        cur.execute(
            f"""SELECT fm.i_trip_no, t.dt_trip_start, t.s_trans_name,
                       t.s_org_node_name, t.s_dest_node_name, t.s_asset_id,
                       fm.s_status, fm.i_origin_detention_min, fm.i_origin_reentries,
                       fm.i_start_drift_min, fm.i_dest_arrival_lag_min,
                       fm.i_dest_dwell_min, fm.i_post_release_min, fm.i_line_haul_min,
                       m.i_detention_min, m.i_transit_time_min
                {_FENCE_FROM}
                WHERE {mask_where}
                ORDER BY {sort_expr} {asc}, fm.i_trip_no
                LIMIT %s OFFSET %s""",
            mask_params + [limit, offset])
        rows = _stringify(cur.fetchall())

    keep = tta._drill_columns(spec, set(rows[0]) if rows else set())
    if keep:
        rows = [{k: r.get(k) for k in keep} for r in rows]
    return {"total": total, "matched": matched, "returned": len(rows), "rows": rows}


def run(conn, spec, scope: ConsignorScope, f: dict, *, mode: str = "exceptions",
        limit: int = DEFAULT_LIMIT, offset: int = 0,
        sort: str | None = None, order: str | None = None,
        subject_type: str = "", subject_id=None) -> dict:
    """Execute one drill-down spec. `f` is the shared filter dict from
    `dashboard_filters` (the TTA path uses all of it; the fleet path uses the
    date window, since the legacy `trips` table has no transporter dimension)."""
    limit = min(max(int(limit), 1), MAX_LIMIT)
    offset = max(int(offset), 0)

    if spec.source == "fleet":
        return _fleet_run(conn, spec, scope, f.get("date_from") or "",
                          f.get("date_to") or "", subject_type, subject_id,
                          mode, limit, offset, sort, order, _fleet_scope(f))

    if spec.source == "tta_sql":
        return _tta_sql_run(conn, spec, scope, f, mode, limit, offset, sort, order)

    if spec.source == "registry":
        return _registry_run(conn, spec, f, mode, limit, offset, sort, order)

    if spec.source == "network":
        return _network_run(conn, spec, scope, mode, limit, offset, sort, order)

    if spec.source == "hotspots":
        return _hotspot_run(conn, spec, scope, mode, limit, offset, sort, order)

    if spec.source == "fence":
        return _fence_run(conn, spec, scope, f, mode, limit, offset, sort, order)

    if spec.source == "events":
        return _event_run(conn, spec, scope, mode, limit, offset, sort, order,
                          subject_type, subject_id)

    if subject_type and subject_id not in (None, ""):
        param = _TTA_SUBJECT.get(subject_type)
        if param:
            # Never widen tenancy: a consignor subject is ignored while scoped,
            # matching how dashboard_filters drops `consignors` under a scope.
            if not (param == "consignors" and scope.active):
                f = {**f, param: [str(subject_id)]}
    return tta.drill(conn, f, spec, mode=mode, limit=limit, offset=offset,
                     sort=sort, order=order)
