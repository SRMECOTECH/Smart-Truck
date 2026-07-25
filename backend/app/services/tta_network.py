"""
Fleet-wide GPS network analytics (across ALL trips, or one consignor's trips).

Powers the "Network Analytics" page:
  - Waypoint intelligence: where the fleet actually spends its time
    (dwell leaders, visits, per-waypoint stopped hours)
  - India density heatmap: 0.02-degree grid of ping density / stop density
  - Waypoint x hour heatmap: WHEN each hot waypoint jams up
  - State-wise distribution

All queries use gap-attribution (LAG window function, capped at 15 min)
so "stopped hours" mean real wall-clock standstill, not ping counts.
Designed to stay fast at ~3000 trips/day; when volume grows these move
to nightly pre-aggregated summary tables (see docs/NEXTGEN_FEATURES.md).

Consignor scoping: `tta_trip_gps` carries no consignor column, so a `cnr_id`
argument filters the source by JOINing `tta_trips` on `i_trip_no` and matching
`i_cnr_id`. When `cnr_id is None` the source is the whole fleet (rollup). The
GPS table is always aliased `gp` and its columns are always qualified so the
scoped (with-join) and unscoped SQL differ only by the appended JOIN clause —
`i_trip_no` would otherwise be ambiguous against `tta_trips.i_trip_no`.
"""

GAP_CAP_MIN = 15


def _scoped_source(cnr_id: int | None) -> tuple[str, list]:
    """`FROM`-clause body for the GPS source, optionally consignor-filtered.

    Returns (sql, params). The table is aliased `gp`; when scoped a JOIN to
    `tta_trips` restricts to one consignor's trips.
    """
    if cnr_id is None:
        return "tta_trip_gps gp", []
    return ("tta_trip_gps gp JOIN tta_trips tt ON tt.i_trip_no = gp.i_trip_no "
            "AND tt.i_cnr_id = %s"), [cnr_id]


def _gap_cte(cnr_id: int | None) -> tuple[str, list]:
    """The `WITH g AS (...)` gap-attribution CTE, optionally consignor-scoped.

    Returns (cte_sql, params). Downstream queries then read `FROM g`.
    """
    source, params = _scoped_source(cnr_id)
    cte = f"""
    WITH g AS (
        SELECT gp.s_wpnt1, gp.s_wpnt1_st_abbr, gp.is_moving, gp.i_trip_no, gp.s_asset_id,
               gp.dt_message, gp.d_lat, gp.d_long,
               LEAST(COALESCE(TIMESTAMPDIFF(SECOND,
                    LAG(gp.dt_message) OVER (PARTITION BY gp.i_trip_no ORDER BY gp.dt_message),
                    gp.dt_message), 0) / 60.0, {GAP_CAP_MIN}) AS gap_min
        FROM {source}
    )
    """
    return cte, params


def fleet_waypoints(conn, limit: int = 25, cnr_id: int | None = None) -> dict:
    """Dwell leaders: waypoints ranked by total stopped hours across the fleet
    (or one consignor's trips when `cnr_id` is given)."""
    cte, cte_p = _gap_cte(cnr_id)
    source, src_p = _scoped_source(cnr_id)
    with conn.cursor() as cur:
        cur.execute(cte + """
            SELECT s_wpnt1 AS waypoint,
                   MAX(s_wpnt1_st_abbr) AS state,
                   COUNT(DISTINCT i_trip_no) AS trips,
                   COUNT(DISTINCT s_asset_id) AS vehicles,
                   COUNT(*) AS pings,
                   ROUND(SUM(CASE WHEN is_moving = 0 THEN gap_min ELSE 0 END) / 60, 1) AS stopped_hours,
                   ROUND(SUM(CASE WHEN is_moving = 1 THEN gap_min ELSE 0 END) / 60, 1) AS moving_hours
            FROM g
            WHERE s_wpnt1 IS NOT NULL
            GROUP BY s_wpnt1
            ORDER BY stopped_hours DESC
            LIMIT %s
        """, cte_p + [limit])
        leaders = cur.fetchall()

        cur.execute(f"""
            SELECT COUNT(DISTINCT gp.s_wpnt1) AS waypoints,
                   COUNT(DISTINCT gp.s_wpnt1_st_abbr) AS states,
                   COUNT(DISTINCT gp.i_trip_no) AS trips,
                   COUNT(DISTINCT gp.s_asset_id) AS vehicles,
                   COUNT(*) AS pings
            FROM {source}
        """, src_p)
        kpis = cur.fetchone()
    return {"kpis": kpis, "leaders": leaders}


def density_heatmap(conn, mode: str = "all", max_cells: int = 20000, cnr_id: int | None = None) -> dict:
    """0.02-degree (~2 km) density grid for the India heat layer.
    mode: 'all' = every ping, 'stops' = stopped pings only (hot zones)."""
    source, src_p = _scoped_source(cnr_id)
    where = "WHERE gp.is_moving = 0" if mode == "stops" else ""
    with conn.cursor() as cur:
        cur.execute(f"""
            SELECT ROUND(gp.d_lat, 2) AS lat, ROUND(gp.d_long, 2) AS lng,
                   COUNT(*) AS weight
            FROM {source}
            {where}
            GROUP BY ROUND(gp.d_lat, 2), ROUND(gp.d_long, 2)
            ORDER BY weight DESC
            LIMIT %s
        """, src_p + [max_cells])
        cells = cur.fetchall()
    max_w = max((c["weight"] for c in cells), default=1)
    return {
        "mode": mode,
        "cells": [[float(c["lat"]), float(c["lng"]), round(c["weight"] / max_w, 4)] for c in cells],
        "max_weight": max_w,
        "cell_count": len(cells),
    }


def waypoint_hour_heatmap(conn, top_n: int = 12, cnr_id: int | None = None) -> dict:
    """For the top-N dwell waypoints: stopped minutes per hour of day —
    shows WHEN each hot location jams up."""
    cte, cte_p = _gap_cte(cnr_id)
    with conn.cursor() as cur:
        cur.execute(cte + """
            SELECT s_wpnt1 AS waypoint
            FROM g
            WHERE s_wpnt1 IS NOT NULL AND is_moving = 0
            GROUP BY s_wpnt1
            ORDER BY SUM(gap_min) DESC
            LIMIT %s
        """, cte_p + [top_n])
        top = [r["waypoint"] for r in cur.fetchall()]
        if not top:
            return {"waypoints": [], "matrix": []}

        placeholders = ",".join(["%s"] * len(top))
        cur.execute(cte + f"""
            SELECT s_wpnt1 AS waypoint, HOUR(dt_message) AS hour,
                   ROUND(SUM(CASE WHEN is_moving = 0 THEN gap_min ELSE 0 END), 0) AS stopped_min
            FROM g
            WHERE s_wpnt1 IN ({placeholders})
            GROUP BY s_wpnt1, HOUR(dt_message)
        """, cte_p + top)
        rows = cur.fetchall()

    by_wp = {w: [0] * 24 for w in top}
    for r in rows:
        by_wp[r["waypoint"]][int(r["hour"])] = int(r["stopped_min"])
    return {
        "waypoints": top,
        "matrix": [{"waypoint": w, "hours": by_wp[w], "total_min": sum(by_wp[w])} for w in top],
    }


def state_distribution(conn, cnr_id: int | None = None) -> list[dict]:
    cte, cte_p = _gap_cte(cnr_id)
    with conn.cursor() as cur:
        cur.execute(cte + """
            SELECT s_wpnt1_st_abbr AS state,
                   COUNT(DISTINCT i_trip_no) AS trips,
                   COUNT(DISTINCT s_asset_id) AS vehicles,
                   COUNT(*) AS pings,
                   ROUND(SUM(CASE WHEN is_moving = 1 THEN gap_min ELSE 0 END) / 60, 1) AS moving_hours,
                   ROUND(SUM(CASE WHEN is_moving = 0 THEN gap_min ELSE 0 END) / 60, 1) AS stopped_hours
            FROM g
            WHERE s_wpnt1_st_abbr IS NOT NULL
            GROUP BY s_wpnt1_st_abbr
            ORDER BY pings DESC
        """, cte_p)
        return cur.fetchall()
