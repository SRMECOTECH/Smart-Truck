"""Per-trip GPS facts, derived once while a trip's pings are present.

Every GPS KPI — network rollups, waypoint stats, facility anchors, the driver
driving pattern and safety alerts — reads these tables instead of tta_trip_gps.
Raw pings then only serve single-trip deep dives and can be archived and purged
after GPS_RETENTION_DAYS without changing any all-time figure (2026-10-20: with
35M pings the old 6-hourly full re-scan timed out after an hour).

Re-deriving a trip deletes and rewrites its rows, so a re-ingest never double
counts. A trip whose pings are already gone is skipped, never blanked — the same
rule fence metrics and stop extraction follow.
"""
import json
import logging

from backend.app.services.tta_network import GAP_CAP_MIN

logger = logging.getLogger(__name__)

FACT_TABLES = ("gps_trip_waypoint_hour", "gps_trip_day", "gps_trip_grid",
               "gps_trip_summary", "gps_trip_alerts")

# One ordered pass per trip: gap minutes since the trip's previous ping (capped),
# attributed to this ping — tta_network / tta_waypoints' own rule.
_PINGS = """
    SELECT gp.i_trip_no, tt.i_cnr_id AS cnr_id, gp.s_asset_id, gp.dt_message,
           COALESCE(gp.s_wpnt1, '') AS wpnt, COALESCE(gp.s_wpnt1_st_abbr, '') AS st,
           gp.is_moving, COALESCE(gp.i_speed, 0) AS spd,
           COALESCE(gp.i_status_speed_kmph, gp.i_speed) AS sspd, COALESCE(gp.i_dist, 0) AS dist,
           gp.i_cdist, gp.d_lat, gp.d_long,
           LEAST(COALESCE(TIMESTAMPDIFF(SECOND,
                LAG(gp.dt_message) OVER (PARTITION BY gp.i_trip_no ORDER BY gp.dt_message),
                gp.dt_message), 0) / 60.0, {cap}) AS gap_min,
           ROW_NUMBER() OVER (PARTITION BY gp.i_trip_no ORDER BY gp.dt_message) AS rn_first,
           ROW_NUMBER() OVER (PARTITION BY gp.i_trip_no ORDER BY gp.dt_message DESC) AS rn_last
    FROM tta_trip_gps gp JOIN tta_trips tt ON tt.i_trip_no = gp.i_trip_no
    WHERE gp.i_trip_no IN ({ph})"""
_TMP = "_gps_fact_pings"

_MOVING_SPEED = "CASE WHEN p.is_moving = 1 AND p.spd > 0 THEN {} END"


def _insert_sql() -> list[str]:
    # The chunk's pings are read ONCE into a temp table; each fact reads that.
    # Re-running the window per fact table took 2.2 s/trip on 2026-10-20.
    src = f"{_TMP} p"
    ms = _MOVING_SPEED
    return [
        f"""INSERT INTO gps_trip_waypoint_hour
            (i_trip_no, s_wpnt, s_state, i_hour, i_dow, cnr_id, s_asset_id, i_pings, i_moving_pings,
             i_stopped_pings, d_moving_min, d_stopped_min, i_dist_m, i_speed_sum, i_speed_n, i_max_speed,
             i_spd_0, i_spd_1_20, i_spd_21_40, i_spd_41_60, i_spd_61_80, i_spd_80p,
             d_lat_sum, d_lng_sum, i_latlng_n, dt_first, dt_last)
            SELECT p.i_trip_no, p.wpnt, p.st, HOUR(p.dt_message), WEEKDAY(p.dt_message),
                   MAX(p.cnr_id), MAX(p.s_asset_id), COUNT(*), SUM(p.is_moving = 1), SUM(p.is_moving = 0),
                   ROUND(SUM(CASE WHEN p.is_moving = 1 THEN p.gap_min ELSE 0 END), 2),
                   ROUND(SUM(CASE WHEN p.is_moving = 0 THEN p.gap_min ELSE 0 END), 2),
                   SUM(p.dist), COALESCE(SUM({ms.format('p.spd')}), 0), COUNT({ms.format('1')}),
                   MAX(p.spd),
                   SUM(p.spd = 0), SUM(p.spd BETWEEN 1 AND 20), SUM(p.spd BETWEEN 21 AND 40),
                   SUM(p.spd BETWEEN 41 AND 60), SUM(p.spd BETWEEN 61 AND 80),
                   SUM(NOT (p.spd BETWEEN 0 AND 80)),
                   SUM(p.d_lat), SUM(p.d_long), COUNT(p.d_lat),
                   MIN(p.dt_message), MAX(p.dt_message)
            FROM {src}
            GROUP BY p.i_trip_no, p.wpnt, p.st, HOUR(p.dt_message), WEEKDAY(p.dt_message)""",
        f"""INSERT INTO gps_trip_day
            (i_trip_no, d_date, i_pings, i_moving_pings, i_dist_m, i_speed_sum, i_speed_n)
            SELECT p.i_trip_no, DATE(p.dt_message), COUNT(*), SUM(p.is_moving = 1), SUM(p.dist),
                   COALESCE(SUM({ms.format('p.spd')}), 0), COUNT({ms.format('1')})
            FROM {src} GROUP BY p.i_trip_no, DATE(p.dt_message)""",
        f"""INSERT INTO gps_trip_grid (i_trip_no, s_mode, d_lat, d_lng, cnr_id, i_weight)
            SELECT p.i_trip_no, 'all', ROUND(p.d_lat, 2), ROUND(p.d_long, 2), MAX(p.cnr_id), COUNT(*)
            FROM {src} WHERE p.d_lat IS NOT NULL
            GROUP BY p.i_trip_no, ROUND(p.d_lat, 2), ROUND(p.d_long, 2)""",
        f"""INSERT INTO gps_trip_grid (i_trip_no, s_mode, d_lat, d_lng, cnr_id, i_weight)
            SELECT p.i_trip_no, 'stops', ROUND(p.d_lat, 2), ROUND(p.d_long, 2), MAX(p.cnr_id), COUNT(*)
            FROM {src} WHERE p.d_lat IS NOT NULL AND p.is_moving = 0
            GROUP BY p.i_trip_no, ROUND(p.d_lat, 2), ROUND(p.d_long, 2)""",
        f"""INSERT INTO gps_trip_summary
            (i_trip_no, cnr_id, s_asset_id, i_pings, i_moving_pings, dt_first, dt_last,
             d_first_lat, d_first_lng, d_last_lat, d_last_lng, i_max_speed, d_avg_moving_speed,
             i_max_cdist)
            SELECT p.i_trip_no, MAX(p.cnr_id), MAX(p.s_asset_id), COUNT(*), SUM(p.is_moving = 1),
                   MIN(p.dt_message), MAX(p.dt_message),
                   MAX(CASE WHEN p.rn_first = 1 THEN p.d_lat END),
                   MAX(CASE WHEN p.rn_first = 1 THEN p.d_long END),
                   MAX(CASE WHEN p.rn_last = 1 THEN p.d_lat END),
                   MAX(CASE WHEN p.rn_last = 1 THEN p.d_long END),
                   MAX(p.sspd), ROUND(AVG(CASE WHEN p.is_moving = 1 THEN p.sspd END), 1), MAX(p.i_cdist)
            FROM {src} GROUP BY p.i_trip_no""",
    ]


def derive_trip_facts(conn, trip_nos) -> dict:
    """(Re)derive every fact table for `trip_nos` that still have pings."""
    from backend.app.services.driver_insights import trip_alerts

    ids = sorted({int(t) for t in trip_nos if t is not None})
    if not ids:
        return {"trips": 0, "alerts": 0}
    done = n_alerts = 0
    for i in range(0, len(ids), 100):
        chunk = ids[i:i + 100]
        ph = ",".join(["%s"] * len(chunk))
        with conn.cursor() as cur:
            cur.execute(f"SELECT DISTINCT i_trip_no FROM tta_trip_gps WHERE i_trip_no IN ({ph})", chunk)
            have = sorted(r["i_trip_no"] for r in cur.fetchall())
            if not have:
                continue
            hph = ",".join(["%s"] * len(have))
            cur.execute(f"DROP TEMPORARY TABLE IF EXISTS {_TMP}")
            cur.execute(f"CREATE TEMPORARY TABLE {_TMP} AS " + _PINGS.format(cap=GAP_CAP_MIN, ph=hph), have)
            for t in FACT_TABLES:
                cur.execute(f"DELETE FROM {t} WHERE i_trip_no IN ({hph})", have)
            for sql in _insert_sql():
                cur.execute(sql)
            cur.execute(f"""SELECT i_trip_no, dt_message, spd AS i_speed, is_moving, dist AS i_dist,
                                   NULLIF(wpnt, '') AS s_wpnt1
                            FROM {_TMP} ORDER BY i_trip_no, dt_message""")
            by_trip: dict = {}
            for p in cur.fetchall():
                by_trip.setdefault(p["i_trip_no"], []).append(p)
            cur.execute(f"DROP TEMPORARY TABLE {_TMP}")
            rows = [(a["trip_no"], a["alert_type"], a["severity"], a["title"][:255], a["message"][:500],
                     a["at"], json.dumps(a["metadata"], default=str))
                    for trip_no, ps in by_trip.items() for a in trip_alerts(trip_no, ps)]
            if rows:
                cur.executemany("""INSERT INTO gps_trip_alerts
                                   (i_trip_no, s_type, s_severity, s_title, s_message, dt_at, j_meta)
                                   VALUES (%s,%s,%s,%s,%s,%s,%s)""", rows)
        conn.commit()
        done += len(have)
        n_alerts += len(rows)
    return {"trips": done, "alerts": n_alerts}


def pending_fact_trips(conn, limit: int = 2000) -> list[int]:
    """Trips with pings but no facts yet (a failed batch, or pre-existing pings)."""
    with conn.cursor() as cur:
        cur.execute("""SELECT t.i_trip_no FROM tta_trips t
                       LEFT JOIN gps_trip_summary s ON s.i_trip_no = t.i_trip_no
                       WHERE s.i_trip_no IS NULL
                         AND EXISTS (SELECT 1 FROM tta_trip_gps g WHERE g.i_trip_no = t.i_trip_no)
                       ORDER BY t.dt_trip_start DESC LIMIT %s""", (limit,))
        return [r["i_trip_no"] for r in cur.fetchall()]
