"""
Waypoint Registry — persistent, pattern-storing waypoint intelligence.

Every waypoint that ever appears in the GPS feed is auto-discovered and
stored in `tta_waypoints`; its behaviour pattern (dwell, stop events,
hour-of-day / day-of-week profiles) accumulates in `tta_waypoint_stats`.

Because the pattern is STORED (not recomputed per page view), any other
analysis — route scoring, driver scoring, ETA models, detention league —
can simply JOIN these tables.

refresh_waypoints(conn) is an idempotent full rebuild from the per-trip GPS
facts (gps_trip_waypoint_hour, written at ingest by gps_trip_facts) and the
stop events extracted per trip (gps_stop_events). It never reads raw pings,
which are purged after GPS_RETENTION_DAYS, so the stored pattern keeps the
whole history.
"""

import json
import logging

logger = logging.getLogger(__name__)


def refresh_waypoints(conn, force: bool = False) -> dict:
    """Discover new waypoints + rebuild their accumulated pattern stats.

    `force` is kept for callers; there is no shrink guard any more because the
    facts outlive the pings (the guard existed only because this re-scanned raw
    pings that retention deletes).
    Stop events per waypoint are the ones the per-trip extraction found
    (tta_hotspots, >= its minimum standstill) — the same events Hotspots and
    Route Analysis use, replacing this module's own 5-minute standstill scan.
    """
    f = "gps_trip_waypoint_hour"
    with conn.cursor() as cur:
        # 1. discover / update the dimension (new waypoints auto-register)
        cur.execute(f"""
            INSERT INTO tta_waypoints (s_wpnt, s_state, d_lat, d_long, first_seen, last_seen)
            SELECT s_wpnt, MAX(NULLIF(s_state, '')),
                   SUM(d_lat_sum) / NULLIF(SUM(i_latlng_n), 0),
                   SUM(d_lng_sum) / NULLIF(SUM(i_latlng_n), 0),
                   MIN(dt_first), MAX(dt_last)
            FROM {f} WHERE s_wpnt <> ''
            GROUP BY s_wpnt
            ON DUPLICATE KEY UPDATE
                s_state = VALUES(s_state),
                d_lat = VALUES(d_lat), d_long = VALUES(d_long),
                first_seen = LEAST(first_seen, VALUES(first_seen)),
                last_seen = GREATEST(last_seen, VALUES(last_seen))
        """)
        discovered = cur.rowcount

        cur.execute("SELECT id, s_wpnt FROM tta_waypoints")
        # Keyed lower-case: the feed spells one place several ways (RAMGARH /
        # Ramgarh) and the case-insensitive GROUP BYs below return whichever
        # spelling they meet first, so an exact-case lookup silently skipped
        # the waypoint (RAMGARH froze at 3 pings vs 23,779 in gps_waypoint_agg).
        # ponytail: lower() ~ utf8mb4_0900_ai_ci for ASCII names; accents would need unidecode.
        wp_ids = {r["s_wpnt"].lower(): r["id"] for r in cur.fetchall()}

        # 2. time / ping aggregates
        cur.execute(f"""
            SELECT s_wpnt AS wpnt, COUNT(DISTINCT i_trip_no) AS trips,
                   COUNT(DISTINCT s_asset_id) AS vehicles, SUM(i_pings) AS pings,
                   SUM(i_stopped_pings) AS stopped_pings,
                   ROUND(SUM(d_moving_min), 1) AS moving_min, ROUND(SUM(d_stopped_min), 1) AS stopped_min
            FROM {f} WHERE s_wpnt <> '' GROUP BY s_wpnt
        """)
        aggregates = {r["wpnt"]: r for r in cur.fetchall()}

        # 3./4. hour-of-day and day-of-week profiles (stopped minutes)
        hour_prof: dict[str, list] = {}
        dow_prof: dict[str, list] = {}
        for col, prof, n in (("i_hour", hour_prof, 24), ("i_dow", dow_prof, 7)):
            cur.execute(f"""
                SELECT s_wpnt AS wpnt, {col} AS k, ROUND(SUM(d_stopped_min), 0) AS m
                FROM {f} WHERE s_wpnt <> '' GROUP BY s_wpnt, {col}
            """)
            for r in cur.fetchall():
                prof.setdefault(r["wpnt"].lower(), [0] * n)[int(r["k"])] = float(r["m"])

        # 5. stop events (extracted per trip at ingest)
        cur.execute("""
            SELECT LOWER(s_wpnt) AS wpnt, COUNT(*) AS n, ROUND(AVG(d_duration_min), 1) AS avg_min,
                   ROUND(MAX(d_duration_min), 1) AS max_min
            FROM gps_stop_events WHERE s_wpnt IS NOT NULL GROUP BY LOWER(s_wpnt)
        """)
        stop_events = {r["wpnt"]: r for r in cur.fetchall()}

    # 6. write stats
    written = 0
    with conn.cursor() as cur:
        for wpnt, agg in aggregates.items():
            wpnt = wpnt.lower()
            wid = wp_ids.get(wpnt)
            if wid is None:
                continue
            ev = stop_events.get(wpnt) or {}
            cur.execute(
                """INSERT INTO tta_waypoint_stats
                   (waypoint_id, total_trips, total_vehicles, total_pings, stopped_pings,
                    moving_min, stopped_min, stop_events, avg_stop_min, longest_stop_min,
                    hour_profile, dow_profile)
                   VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
                   ON DUPLICATE KEY UPDATE
                    total_trips=VALUES(total_trips), total_vehicles=VALUES(total_vehicles),
                    total_pings=VALUES(total_pings), stopped_pings=VALUES(stopped_pings),
                    moving_min=VALUES(moving_min), stopped_min=VALUES(stopped_min),
                    stop_events=VALUES(stop_events), avg_stop_min=VALUES(avg_stop_min),
                    longest_stop_min=VALUES(longest_stop_min),
                    hour_profile=VALUES(hour_profile), dow_profile=VALUES(dow_profile)""",
                (wid, agg["trips"], agg["vehicles"], agg["pings"], agg["stopped_pings"],
                 agg["moving_min"], agg["stopped_min"],
                 int(ev.get("n") or 0), ev.get("avg_min"), ev.get("max_min"),
                 json.dumps(hour_prof.get(wpnt, [0] * 24)),
                 json.dumps(dow_prof.get(wpnt, [0] * 7))),
            )
            written += 1
    conn.commit()
    logger.info("Waypoint registry refreshed: %d waypoints", written)
    return {"status": "ok", "waypoints": written, "rows_touched_in_dim": discovered}


# ============================================
# READS
# ============================================

def list_waypoints(conn, search: str = "", sort: str = "stopped_min",
                   page: int = 1, page_size: int = 25) -> dict:
    sort_cols = {"stopped_min": "s.stopped_min", "stop_events": "s.stop_events",
                 "longest_stop_min": "s.longest_stop_min", "total_trips": "s.total_trips",
                 "total_pings": "s.total_pings", "last_seen": "w.last_seen",
                 "s_wpnt": "w.s_wpnt"}
    order = sort_cols.get(sort, "s.stopped_min")
    page = max(page, 1)
    page_size = min(max(page_size, 1), 200)

    where, params = "", []
    if search:
        where = "WHERE (w.s_wpnt LIKE %s OR w.s_state LIKE %s)"
        params = [f"%{search}%"] * 2

    with conn.cursor() as cur:
        cur.execute(f"SELECT COUNT(*) AS total FROM tta_waypoints w {where}", params)
        total = cur.fetchone()["total"]
        cur.execute(f"""
            SELECT w.id, w.s_wpnt, w.s_state, w.d_lat, w.d_long,
                   w.first_seen, w.last_seen,
                   s.total_trips, s.total_vehicles, s.total_pings, s.stopped_pings,
                   s.moving_min, s.stopped_min, s.stop_events,
                   s.avg_stop_min, s.longest_stop_min
            FROM tta_waypoints w
            LEFT JOIN tta_waypoint_stats s ON s.waypoint_id = w.id
            {where}
            ORDER BY {order} DESC
            LIMIT %s OFFSET %s
        """, params + [page_size, (page - 1) * page_size])
        items = cur.fetchall()

        cur.execute("""
            SELECT COUNT(*) AS waypoints,
                   SUM(s.stopped_min) AS total_stopped_min,
                   SUM(s.stop_events) AS total_stop_events,
                   MAX(s.longest_stop_min) AS longest_stop_min
            FROM tta_waypoints w LEFT JOIN tta_waypoint_stats s ON s.waypoint_id = w.id
        """)
        kpis = cur.fetchone()
        cur.execute("""
            SELECT w.s_wpnt FROM tta_waypoints w
            JOIN tta_waypoint_stats s ON s.waypoint_id = w.id
            ORDER BY s.stopped_min DESC LIMIT 1
        """)
        top = cur.fetchone()
        kpis["worst_waypoint"] = top["s_wpnt"] if top else None

    return {"items": items, "total": total, "page": page, "page_size": page_size, "kpis": kpis}


def waypoint_detail(conn, waypoint_id: int) -> dict | None:
    with conn.cursor() as cur:
        cur.execute("""
            SELECT w.*, s.total_trips, s.total_vehicles, s.total_pings, s.stopped_pings,
                   s.moving_min, s.stopped_min, s.stop_events, s.avg_stop_min,
                   s.longest_stop_min, s.hour_profile, s.dow_profile, s.last_refreshed
            FROM tta_waypoints w
            LEFT JOIN tta_waypoint_stats s ON s.waypoint_id = w.id
            WHERE w.id = %s
        """, (waypoint_id,))
        wp = cur.fetchone()
        if not wp:
            return None
        for k in ("hour_profile", "dow_profile"):
            if wp.get(k):
                try:
                    wp[k] = json.loads(wp[k])
                except Exception:
                    wp[k] = None

        # per-trip visits at this waypoint, from the per-trip GPS facts (indexed
        # on s_wpnt) — the same numbers the raw-ping gap window gave, without
        # scanning pings, and still there after the pings are purged.
        cur.execute("""
            SELECT i_trip_no, MAX(s_asset_id) AS vehicle,
                   MIN(dt_first) AS first_ping, MAX(dt_last) AS last_ping,
                   SUM(i_pings) AS pings,
                   ROUND(SUM(d_stopped_min), 0) AS stopped_min,
                   ROUND(SUM(d_moving_min), 0) AS moving_min
            FROM gps_trip_waypoint_hour
            WHERE s_wpnt = %s
            GROUP BY i_trip_no
            ORDER BY MIN(dt_first) DESC
            LIMIT 50
        """, (wp["s_wpnt"],))
        visits = cur.fetchall()

        # join trip context (route, driver, consignor)
        trip_ctx = {}
        if visits:
            ph = ",".join(["%s"] * len(visits))
            cur.execute(f"""
                SELECT i_trip_no, s_org_node_name, s_dest_node_name, s_driver_name, s_cnr_name
                FROM tta_trips WHERE i_trip_no IN ({ph})
            """, [v["i_trip_no"] for v in visits])
            trip_ctx = {r["i_trip_no"]: r for r in cur.fetchall()}
        for v in visits:
            ctx = trip_ctx.get(v["i_trip_no"], {})
            v["route"] = f"{ctx.get('s_org_node_name', '?')} → {ctx.get('s_dest_node_name', '?')}"
            v["driver"] = ctx.get("s_driver_name")
            v["consignor"] = ctx.get("s_cnr_name")

    return {"waypoint": wp, "visits": visits}
