"""
Fleet-wide GPS network analytics (across ALL trips).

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
"""

GAP_CAP_MIN = 15

_GAP_CTE = f"""
    WITH g AS (
        SELECT s_wpnt1, s_wpnt1_st_abbr, is_moving, i_trip_no, s_asset_id,
               dt_message, d_lat, d_long,
               LEAST(COALESCE(TIMESTAMPDIFF(SECOND,
                    LAG(dt_message) OVER (PARTITION BY i_trip_no ORDER BY dt_message),
                    dt_message), 0) / 60.0, {GAP_CAP_MIN}) AS gap_min
        FROM tta_trip_gps
    )
"""


def fleet_waypoints(conn, limit: int = 25) -> dict:
    """Dwell leaders: waypoints ranked by total stopped hours across the fleet."""
    with conn.cursor() as cur:
        cur.execute(_GAP_CTE + """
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
        """, (limit,))
        leaders = cur.fetchall()

        cur.execute("""
            SELECT COUNT(DISTINCT s_wpnt1) AS waypoints,
                   COUNT(DISTINCT s_wpnt1_st_abbr) AS states,
                   COUNT(DISTINCT i_trip_no) AS trips,
                   COUNT(DISTINCT s_asset_id) AS vehicles,
                   COUNT(*) AS pings
            FROM tta_trip_gps
        """)
        kpis = cur.fetchone()
    return {"kpis": kpis, "leaders": leaders}


def density_heatmap(conn, mode: str = "all", max_cells: int = 20000) -> dict:
    """0.02-degree (~2 km) density grid for the India heat layer.
    mode: 'all' = every ping, 'stops' = stopped pings only (hot zones)."""
    where = "WHERE is_moving = 0" if mode == "stops" else ""
    with conn.cursor() as cur:
        cur.execute(f"""
            SELECT ROUND(d_lat, 2) AS lat, ROUND(d_long, 2) AS lng,
                   COUNT(*) AS weight
            FROM tta_trip_gps
            {where}
            GROUP BY ROUND(d_lat, 2), ROUND(d_long, 2)
            ORDER BY weight DESC
            LIMIT %s
        """, (max_cells,))
        cells = cur.fetchall()
    max_w = max((c["weight"] for c in cells), default=1)
    return {
        "mode": mode,
        "cells": [[float(c["lat"]), float(c["lng"]), round(c["weight"] / max_w, 4)] for c in cells],
        "max_weight": max_w,
        "cell_count": len(cells),
    }


def waypoint_hour_heatmap(conn, top_n: int = 12) -> dict:
    """For the top-N dwell waypoints: stopped minutes per hour of day —
    shows WHEN each hot location jams up."""
    with conn.cursor() as cur:
        cur.execute(_GAP_CTE + """
            SELECT s_wpnt1 AS waypoint
            FROM g
            WHERE s_wpnt1 IS NOT NULL AND is_moving = 0
            GROUP BY s_wpnt1
            ORDER BY SUM(gap_min) DESC
            LIMIT %s
        """, (top_n,))
        top = [r["waypoint"] for r in cur.fetchall()]
        if not top:
            return {"waypoints": [], "matrix": []}

        placeholders = ",".join(["%s"] * len(top))
        cur.execute(_GAP_CTE + f"""
            SELECT s_wpnt1 AS waypoint, HOUR(dt_message) AS hour,
                   ROUND(SUM(CASE WHEN is_moving = 0 THEN gap_min ELSE 0 END), 0) AS stopped_min
            FROM g
            WHERE s_wpnt1 IN ({placeholders})
            GROUP BY s_wpnt1, HOUR(dt_message)
        """, top)
        rows = cur.fetchall()

    by_wp = {w: [0] * 24 for w in top}
    for r in rows:
        by_wp[r["waypoint"]][int(r["hour"])] = int(r["stopped_min"])
    return {
        "waypoints": top,
        "matrix": [{"waypoint": w, "hours": by_wp[w], "total_min": sum(by_wp[w])} for w in top],
    }


def state_distribution(conn) -> list[dict]:
    with conn.cursor() as cur:
        cur.execute(_GAP_CTE + """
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
        """)
        return cur.fetchall()
