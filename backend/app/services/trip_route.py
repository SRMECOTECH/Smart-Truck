"""Per-trip route trace: the road a trip drove, kept after its pings are purged.

`summarize_route` is pure (pings in, row out) so the sync path and the archive
backfill (scripts/backfill_trip_routes.py) produce identical rows.
"""
import json
import logging
from math import radians, sin, cos, asin, sqrt

from shapely.geometry import LineString

logger = logging.getLogger(__name__)

# A named place counts as "passed" only when the truck came this close to it.
# s_wpnt1 is the nearest node behind the truck and is never null, so the
# distance, not the name, says whether the place is on the road.
ROUTE_PASS_M = 2000
# Douglas-Peucker tolerance. ~100 m keeps the road shape at map zoom while a
# 2,000-ping trail drops to a few hundred points.
SIMPLIFY_M = 100.0
# Distance guards (see summarize_route). 50 m clears parked-truck jitter; a
# loaded truck never sustains 150 km/h, so a faster step is a bad fix.
MIN_STEP_KM = 0.05
MAX_KMPH = 150.0
MAX_STEP_NO_TIME_KM = 5.0   # two fixes with the same timestamp
MAX_REJECTS = 5


def _hav_km(a, b) -> float:
    lat1, lng1, lat2, lng2 = map(radians, (a[0], a[1], b[0], b[1]))
    h = sin((lat2 - lat1) / 2) ** 2 + cos(lat1) * cos(lat2) * sin((lng2 - lng1) / 2) ** 2
    return 2 * asin(sqrt(h)) * 6371.0088


def _simplify(pts: list, tol_m: float) -> list:
    """Douglas-Peucker (shapely) in metres: project to a local equirectangular
    plane so the tolerance is metres, not degrees, then project back. Error of
    the flat projection is far below the tolerance at road-trip scale."""
    if len(pts) < 3:
        return pts
    k = cos(radians(pts[0][0]))
    xy = LineString([(lng * 111_320 * k, lat * 110_540) for lat, lng in pts])
    out = xy.simplify(tol_m, preserve_topology=False)
    return [(y / 110_540, x / (111_320 * k)) for x, y in out.coords]


def line_haul(pings: list[dict], trip: dict) -> list[dict]:
    """Keep the pings between dispatch and arrival — the route itself.

    A trail also holds pre-dispatch plant time and the previous trip's tail
    (median 50% of pings on the worst-matching trips) plus post-arrival
    moves. Left in, they added up to 3.6x the provider's distance and put
    places the truck visited before dispatch into the landmark sequence.
    Not yet arrived: up to dt_trip_end, else everything after dispatch.
    """
    start = trip.get("dt_trip_start")
    end = trip.get("dt_trip_ata") or trip.get("dt_trip_end")
    return [p for p in pings
            if (start is None or p["dt_message"] >= start)
            and (end is None or p["dt_message"] <= end)]


def summarize_route(pings: list[dict]) -> dict | None:
    """pings: ordered by time, keys d_lat, d_long, s_wpnt1, i_wpnt1_mt and
    (optional) dt_message. Values may be strings (archive rows are
    json.dumps(default=str)). Callers pass line_haul(pings, trip).

    Distance is summed between *accepted* points only. Summing every step
    over-counted 10% of trips by >1.5x against the provider (one by 397x):
    a parked truck's fixes jitter a few metres for hours, and single bad fixes
    jump kilometres away and back. So a step must clear MIN_STEP_KM (jitter)
    and stay under MAX_KMPH (jumps; the jumped-to fix is dropped from the path
    too). If MAX_REJECTS fixes in a row are rejected, the anchor itself was the
    bad fix, so the current fix replaces it.
    """
    pts, marks, km = [], [], 0.0
    anchor, last_ts, rejects = None, None, 0
    for p in pings:
        try:
            pt = (float(p["d_lat"]), float(p["d_long"]))
        except (TypeError, ValueError, KeyError):
            continue
        if not pt[0] and not pt[1]:  # (0,0) = no fix
            continue
        ts = p.get("dt_message")
        if anchor is not None:
            step = _hav_km(anchor, pt)
            # Time since the last GOOD fix, not since the anchor: a truck parked
            # 5 h keeps a 5 h-old anchor, and a 300 km jump over 5 h looks like
            # a plausible 60 km/h.
            if not (ts and last_ts):
                jump = False                      # no timestamps: cannot judge speed
            else:
                hours = (ts - last_ts).total_seconds() / 3600
                jump = step > MAX_STEP_NO_TIME_KM if hours <= 0 else step / hours > MAX_KMPH
            if jump and rejects < MAX_REJECTS:
                rejects += 1
                continue
            rejects = 0
            if jump:  # anchor itself was the outlier: restart from here
                anchor = pt
            elif step >= MIN_STEP_KM:
                km += step
                anchor = pt
        else:
            anchor = pt
        last_ts = ts
        pts.append(pt)
        name, mt = p.get("s_wpnt1"), p.get("i_wpnt1_mt")
        if name and mt is not None and float(mt) <= ROUTE_PASS_M:
            if not marks or marks[-1][0] != name:
                marks.append([name, round(km, 1)])
    if len(pts) < 2:
        return None
    line = _simplify(pts, SIMPLIFY_M)
    return {
        "s_landmarks": " > ".join(m[0] for m in marks),
        "j_landmarks": json.dumps(marks),
        "j_polyline": json.dumps([[round(a, 5), round(b, 5)] for a, b in line]),
        "i_raw_pings": len(pts),
        "i_points": len(line),
        "d_km": round(km, 1),
    }


_UPSERT = """INSERT INTO tta_trip_route
    (i_trip_no, cnr_id, s_landmarks, j_landmarks, j_polyline, i_raw_pings, i_points, d_km)
    VALUES (%s,%s,%s,%s,%s,%s,%s,%s)
    ON DUPLICATE KEY UPDATE
        s_landmarks=VALUES(s_landmarks), j_landmarks=VALUES(j_landmarks),
        j_polyline=VALUES(j_polyline), i_raw_pings=VALUES(i_raw_pings),
        i_points=VALUES(i_points), d_km=VALUES(d_km),
        -- explicit: ON UPDATE skips a row whose values did not change, which
        -- would leave it "stale" to pending_route_trips(built_before=...) forever
        dt_built=CURRENT_TIMESTAMP"""


# No usable line-haul pings. Still written: the purge guard needs a row, and on
# a rebuild it must REPLACE an older, wrong path (e.g. one built before trails
# were trimmed to dispatch -> arrival), not leave it standing.
EMPTY_ROUTE = {"s_landmarks": "", "j_landmarks": "[]", "j_polyline": "[]",
               "i_raw_pings": 0, "i_points": 0, "d_km": None}


def save_route(cur, trip_no: int, cnr_id, row: dict) -> None:
    cur.execute(_UPSERT, (trip_no, cnr_id, row["s_landmarks"], row["j_landmarks"],
                          row["j_polyline"], row["i_raw_pings"], row["i_points"], row["d_km"]))


def build_trip_routes(conn, trip_nos) -> dict:
    """Build/refresh the route row for each trip from its live pings.

    A trip with no usable pings still gets a row (empty route) so the purge
    guard can release it — same reasoning as fence metrics' 'no_gps' status:
    requiring a non-empty route would hold a GPS-less trip's pings forever.
    """
    built = 0
    for trip_no in trip_nos:
        with conn.cursor() as cur:
            cur.execute("""SELECT i_cnr_id, dt_trip_start, dt_trip_ata, dt_trip_end
                           FROM tta_trips WHERE i_trip_no=%s""", (trip_no,))
            t = cur.fetchone()
            if not t:
                continue
            cur.execute("""SELECT dt_message, d_lat, d_long, s_wpnt1, i_wpnt1_mt FROM tta_trip_gps
                           WHERE i_trip_no=%s ORDER BY dt_message""", (trip_no,))
            pings = cur.fetchall()
            if not pings:
                # Purged after GPS_RETENTION_DAYS (or never had GPS): keep any
                # route already built rather than blank it — the rule fence
                # metrics and stop extraction follow. Only a trip with no row
                # yet gets the empty route the purge guard needs.
                cur.execute("SELECT 1 FROM tta_trip_route WHERE i_trip_no=%s", (trip_no,))
                if cur.fetchone():
                    continue
            row = summarize_route(line_haul(pings, t)) or EMPTY_ROUTE
            save_route(cur, trip_no, t["i_cnr_id"], row)
        conn.commit()
        built += 1
    return {"trips_built": built}


def pending_route_trips(conn, limit: int = 500, built_before=None) -> list[int]:
    """Trips that still have pings but no route row — the catch-up set.
    `built_before` also returns rows built before that time (a rebuild after
    the route logic changed)."""
    stale, args = "", []
    if built_before is not None:
        stale, args = " OR r.dt_built < %s", [built_before]
    with conn.cursor() as cur:
        cur.execute(f"""SELECT t.i_trip_no FROM tta_trips t
                        LEFT JOIN tta_trip_route r ON r.i_trip_no = t.i_trip_no
                        WHERE t.i_gps_ping_count > 0
                          AND (r.i_trip_no IS NULL{stale})
                          AND EXISTS (SELECT 1 FROM tta_trip_gps g WHERE g.i_trip_no = t.i_trip_no)
                        ORDER BY t.i_trip_no LIMIT %s""", args + [limit])
        return [r["i_trip_no"] for r in cur.fetchall()]
