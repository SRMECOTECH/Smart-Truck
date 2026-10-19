"""
Geofence crossing detection and the per-trip metrics derived from it.

WHAT THIS ANSWERS
-----------------
The TTA feed stamps a timeline but knows no geography: `dt_trip_start` says the
truck was released from the plant, but not that it actually *left*. Between
gate-out and the moment the truck clears the origin's geofenced area (plant +
yards, sometimes the whole city) sits a window nobody has been able to measure.
That window is Origin Detention:

    Origin Detention = (first confirmed exit from the origin fence,
                        at/after dt_trip_start) - dt_trip_start

The same detector run against the destination fence yields the symmetric set:
arrival lag, true detention, post-release dwell, and -- with both ends -- the
line-haul time that is finally clean of facility time at either end.

Note what already exists, so nothing here duplicates it:
    tta_trip_metrics.i_plant_vivo_min == dt_booking -> dt_trip_start
    tta_trip_metrics.i_detention_min  == dt_trip_ata -> dt_ata_out (DESTINATION)
Origin Detention starts exactly where plant VIVO stops.

WHY DEBOUNCE IS NOT OPTIONAL
----------------------------
The literal reading ("first ping outside") is not safe. Measured on the 62
trips that still have pings, taking the first ping beyond a 500 m destination
fence gave a median of 1 minute and a p90 of 2115 minutes: one stray fix near
the boundary, and the trip reports a day and a half of nothing. So a crossing
is only real once it is sustained in time OR decisive in distance -- see
_detect_visits.

WHY THE RESULTS ARE PERSISTED, NOT COMPUTED ON READ
---------------------------------------------------
tta_trip_gps is purged after GPS_RETENTION_DAYS (10). 5,820 of 5,882 trips
have already lost their pings. A metric derived from pings has exactly one
chance to be computed, during the sync that fetched them. Everything here
writes to tta_trip_fence_metrics, and db_maintenance's purge guard refuses to
delete pings for a trip that has no row there yet.

SRID 4326 AXIS ORDER
--------------------
On MySQL 8, ST_GeomFromText WKT is "lat lng" but the POINT(x,y) constructor is
"lng lat" -- they disagree, and getting it wrong makes every ping read as
outside the fence with no error anywhere. _wkt_point() is the single chokepoint
for building point geometry; nothing should use POINT() with SRID 4326.
Guarded by test_geofence.py::test_axis_order_lat_lng.
"""

import logging
import math

logger = logging.getLogger(__name__)

# --- Debounce tunables -------------------------------------------------
# Deliberately mirrors the vocabulary already used by tta_hotspots.py /
# tta_analysis.py so the GPS services stay readable side by side.

# A stay inside must last this long before it counts as an arrival. There is no
# distance counterpart: ST_Distance returns 0 for every point inside a polygon,
# so "how deep inside" is not available and entry is confirmed on time alone.
ENTRY_CONFIRM_MIN = 5.0

# A departure is confirmed by EITHER of these, not both. Requiring both would
# leave a decisive short departure (truck 3 km away in 4 minutes) unconfirmed,
# which is the opposite of the jitter we are trying to reject.
EXIT_CONFIRM_MIN = 15.0     # sustained outside this long, or...
EXIT_HYSTERESIS_M = 250.0   # ...this far past the boundary. Well beyond GPS error.

# Silence is not evidence. Elapsed time between consecutive pings is capped
# before it counts toward a confirm window -- the same gap attribution
# tta_analysis._gps_stats and tta_network use (GAP_CAP_MIN = 15).
MAX_PING_GAP_MIN = 15.0

# How far a fence stay may sit from dt_trip_ata and still be read as "the stay
# during which this trip arrived". A route that brushes past its destination
# early, or a fence drawn in the wrong place, produces a stay that has nothing
# to do with the arrival -- and calling that an arrival yields numbers like the
# 17,574-minute arrival lag this guard was written for. Outside the window we
# report nothing and mark the trip 'partial', because a missing number is
# recoverable and a fabricated one is not.
DEST_ARRIVAL_WINDOW_MIN = 2880.0   # 48 h

STATUS_OK = "ok"
STATUS_PARTIAL = "partial"
STATUS_NO_FENCE = "no_fence"
STATUS_NO_GPS = "no_gps"
# Not a measurement -- a refusal to overwrite one. Emitted when a re-derivation
# could not measure but the trip already holds results that can never be
# recomputed, because its pings are past retention.
STATUS_KEPT = "kept"


# ======================================================================
# Geometry helpers -- the ONLY place point WKT is built
# ======================================================================

def wkt_point(lat, lng) -> str:
    """WKT for a lat/lng in the order SRID 4326 actually expects.

    MySQL reads ST_GeomFromText WKT as "lat lng" for SRID 4326 but reads the
    POINT(x, y) *constructor* as "lng lat". Verified on this server:
    ST_Latitude(ST_SRID(POINT(22.78, 86.21), 4326)) returns 86.21. Every point
    in this module goes through here so the two can never be mixed up.
    """
    return "POINT({} {})".format(float(lat), float(lng))


def wkt_polygon(ring) -> str:
    """WKT for a closed lat/lng ring: [(lat, lng), ...].

    Closes the ring if the caller did not. Same axis rule as wkt_point.
    """
    pts = [(float(a), float(b)) for a, b in ring]
    if len(pts) < 3:
        raise ValueError("a polygon ring needs at least 3 distinct points")
    if pts[0] != pts[-1]:
        pts.append(pts[0])
    body = ", ".join("{} {}".format(a, b) for a, b in pts)
    return "POLYGON(({}))".format(body)


# SQL that turns a centre + radius into the stored boundary.
#
# ST_Buffer is implemented for a POINT on a geographic SRS (distance in metres)
# but NOT for a POLYGON -- ST_Buffer(polygon) and ST_Centroid(polygon) both
# raise ERROR 3618. So a circle is buffered from its centre at write time and
# stored as a polygon like any other fence, which is what lets the detector
# keep one geometry column and one code path.
CIRCLE_TO_POLYGON_SQL = "ST_Buffer(ST_GeomFromText(%s, 4326), %s)"

# The per-ping point, and the ONE place the fast form is written.
#
# Yes, the argument order looks wrong next to wkt_point above, and yes that is
# the whole footgun: for SRID 4326 the POINT() constructor is (lng, lat) while
# ST_GeomFromText WKT is "lat lng". Both are correct, in their own form.
#
# This form is used here rather than the WKT one because it is the hot path.
# Building CONCAT('POINT(', lat, ' ', lng, ')') and re-parsing it once per ping
# dominated the detector: ~2000 pings per trip, ~3000 trips a day. The
# constructor skips the string round-trip entirely.
#
# test_geofence.py::test_ping_point_sql_matches_wkt asserts the two forms agree
# ping-for-ping against a real fence, so this can never silently drift.
PING_POINT_SQL = "ST_SRID(POINT(g.d_long, g.d_lat), 4326)"

# Metres reported for a ping the bounding-box prefilter proved is nowhere near
# the fence. Any value comfortably above EXIT_HYSTERESIS_M does the job -- the
# distance is only ever compared against that threshold, never reported.
FAR_SENTINEL_M = 1_000_000.0

# Degrees per metre of latitude. Longitude shrinks by cos(lat), so the
# longitude pad is divided by it -- padding both axes by the latitude figure
# would UNDER-pad longitude and let a ping that is genuinely within the
# hysteresis distance be written off as far away.
_DEG_PER_M_LAT = 1.0 / 111_320.0


def normalise_node(name) -> str:
    """The match key between a fence and a trip's node name.

    Feed names arrive uppercase, but authored and imported fences are typed by
    humans. Stored as geofences.s_node_key so the lookup index stays usable.
    """
    return (name or "").strip().upper()


def _minutes(a, b):
    """Signed whole minutes from a to b, or None if either end is missing."""
    if a is None or b is None:
        return None
    return int(round((b - a).total_seconds() / 60.0))


# ======================================================================
# Fence resolution
# ======================================================================

def resolve_fence(conn, node_name, role: str, cnr_id: int = 0):
    """The active fence for one node in one role, or None.

    A consignor's own fence wins over the shared (i_cnr_id = 0) one, following
    the summary-table convention in backend/app/core/consignor.py. A fence
    authored as 'both' serves either role, which is what a plant that is also a
    delivery point needs -- and 128 trips in this data are JAMSHEDPUR to
    JAMSHEDPUR, so that case is real, not hypothetical.
    """
    key = normalise_node(node_name)
    if not key or role not in ("origin", "destination"):
        return None
    with conn.cursor() as cur:
        cur.execute(
            """SELECT i_fence_id, s_node_name, s_node_key, s_role, s_fence_kind,
                      s_source, i_cnr_id, i_radius_m
               FROM geofences
               WHERE s_node_key = %s
                 AND b_active = 1
                 AND s_role IN (%s, 'both')
                 AND i_cnr_id IN (%s, 0)
               ORDER BY i_cnr_id DESC, (s_role = 'both') ASC
               LIMIT 1""",
            (key, role, int(cnr_id or 0)),
        )
        return cur.fetchone()


# ======================================================================
# Stage 1 -- flag every ping inside/outside, set-based in SQL
# ======================================================================

def fence_pings(conn, trip_no: int, fence_id: int) -> list:
    """Every ping of a trip, flagged against one fence, in time order.

    ST_Contains gives inside/outside and ST_Distance gives METRES to the
    boundary on a geographic SRS (0 for points inside). One pass, so the
    sequential logic downstream never touches the database again.

    The bounding box carried on the fence is a pure cost optimisation, and the
    reason it pays is that the detector has to classify EVERY ping, not find a
    few candidates -- so a spatial index has nothing to narrow. On a Jamshedpur
    to Patna run almost every ping is hundreds of kilometres from either fence,
    and a BETWEEN on two DECIMAL columns answers for it without the spatial
    call. Correctness is unaffected: a ping outside the box cannot be inside
    the polygon, and a ping outside the box padded by the hysteresis distance
    is provably further than that from the polygon.

    A fence with no bounding box yet (NULL) falls through to evaluating every
    ping, so an un-backfilled row degrades in speed and never in accuracy.
    """
    with conn.cursor() as cur:
        cur.execute(
            "SELECT d_centre_lat, d_min_lat, d_max_lat FROM geofences WHERE i_fence_id = %s",
            (fence_id,))
        row = cur.fetchone() or {}

        # The latitude the LONGITUDE pad is computed at. cos() shrinks as |lat|
        # grows, so the pad has to widen there -- take the most extreme latitude
        # of the box, never its centre and never a default of 0.
        #
        # d_centre_lat is circle provenance and is NULL for every authored
        # POLYGON (schema_geofence.sql). The previous `else 0.0` therefore padded
        # longitude at the equator for exactly those fences -- cos(0) = 1 against
        # cos(22.78) = 0.922 at Jamshedpur, an 8% UNDER-pad. A ping genuinely
        # within EXIT_HYSTERESIS_M then fell outside the padded box, was handed
        # FAR_SENTINEL_M, and detect_visits compared that sentinel against
        # EXIT_HYSTERESIS_M and CONFIRMED A DEPARTURE THAT NEVER HAPPENED.
        #
        # Over-padding costs a few more ST_Distance calls and changes no answer.
        # Under-padding fabricates exits. So when in doubt, pad wider.
        lats = [abs(float(row[c])) for c in ("d_min_lat", "d_max_lat", "d_centre_lat")
                if row.get(c) is not None]
        lat0 = max(lats) if lats else 0.0

        pad_lat = EXIT_HYSTERESIS_M * _DEG_PER_M_LAT
        pad_long = pad_lat / max(math.cos(math.radians(lat0)), 0.1)

        cur.execute(
            """SELECT g.dt_message,
                      CASE WHEN f.d_min_lat IS NULL
                                OR (g.d_lat  BETWEEN f.d_min_lat  AND f.d_max_lat
                                AND g.d_long BETWEEN f.d_min_long AND f.d_max_long)
                           THEN ST_Contains(f.g_boundary, {pt})
                           ELSE 0 END AS inside,
                      CASE WHEN f.d_min_lat IS NULL
                                OR (g.d_lat  BETWEEN f.d_min_lat  - %s AND f.d_max_lat  + %s
                                AND g.d_long BETWEEN f.d_min_long - %s AND f.d_max_long + %s)
                           THEN ST_Distance({pt}, f.g_boundary)
                           ELSE %s END AS dist_m
               FROM tta_trip_gps g
               JOIN geofences f ON f.i_fence_id = %s
               WHERE g.i_trip_no = %s
               ORDER BY g.dt_message""".format(pt=PING_POINT_SQL),
            (pad_lat, pad_lat, pad_long, pad_long, FAR_SENTINEL_M, fence_id, trip_no),
        )
        return cur.fetchall()


# ======================================================================
# Stage 2 -- debounced run-length scan
# ======================================================================

def detect_visits(rows) -> list:
    """Confirmed stays inside the fence, in order.

    A two-state machine over the ping trail. Crossing the boundary opens a
    *candidate*; the candidate only commits once it is corroborated:

        leaving   outside for EXIT_CONFIRM_MIN of gap-capped time, OR
                  EXIT_HYSTERESIS_M past the boundary
        entering  inside for ENTRY_CONFIRM_MIN of gap-capped time

    A candidate that reverses before committing was jitter and is discarded, so
    a lone bad fix at the boundary neither ends a visit nor starts one.

    Timestamps follow the plain reading of the metric: the exit is stamped at
    the FIRST ping observed outside, not at the moment the exit was confirmed.
    Confirmation decides *whether* the crossing was real, never *when* it was.

    Visits open at either end are flagged rather than dropped -- b_entry_open
    means the truck was already inside when the trail began, b_exit_open means
    it had not left when the trail ended. Their dwell is a lower bound, not a
    measurement, and callers must not average them as if complete.
    """
    if not rows:
        return []

    visits = []
    cur_visit = None    # the open visit, while inside
    cand = None         # pending candidate: {kind, ts, elapsed, max_dist}
    prev_ts = None

    def _open(ts, entry_open=False):
        return {"dt_entry": ts, "dt_exit": None, "i_pings": 0,
                "b_entry_open": 1 if entry_open else 0, "b_exit_open": 0}

    if bool(rows[0]["inside"]):
        # Already inside at the first ping: the real entry predates the trail,
        # so this entry timestamp is a lower bound, not a measurement.
        cur_visit = _open(rows[0]["dt_message"], entry_open=True)

    for r in rows:
        ts = r["dt_message"]
        inside = bool(r["inside"])
        dist = float(r["dist_m"] or 0.0)

        gap = 0.0
        if prev_ts is not None:
            gap = min((ts - prev_ts).total_seconds() / 60.0, MAX_PING_GAP_MIN)
        prev_ts = ts

        if cur_visit is not None:
            cur_visit["i_pings"] += 1

        if cur_visit is not None and not inside:
            # Inside -> outside. Open or extend the departure candidate.
            if cand is None or cand["kind"] != "exit":
                cand = {"kind": "exit", "ts": ts, "elapsed": 0.0, "max_dist": dist}
            else:
                cand["elapsed"] += gap
                cand["max_dist"] = max(cand["max_dist"], dist)
            if cand["elapsed"] >= EXIT_CONFIRM_MIN or cand["max_dist"] >= EXIT_HYSTERESIS_M:
                cur_visit["dt_exit"] = cand["ts"]
                visits.append(cur_visit)
                cur_visit = None
                cand = None

        elif cur_visit is not None and inside:
            # Back inside before the departure committed -- boundary jitter.
            cand = None

        elif cur_visit is None and inside:
            # Outside -> inside. Open or extend the arrival candidate.
            if cand is None or cand["kind"] != "entry":
                cand = {"kind": "entry", "ts": ts, "elapsed": 0.0, "max_dist": 0.0}
            else:
                cand["elapsed"] += gap
            if cand["elapsed"] >= ENTRY_CONFIRM_MIN:
                cur_visit = _open(cand["ts"])
                cur_visit["i_pings"] = 1
                cand = None

        else:
            # Outside and staying outside -- any pending arrival was jitter.
            cand = None

    if cur_visit is not None:
        # The trail ended with the truck still inside, or with a departure that
        # never corroborated. Either way we did not observe it leave.
        cur_visit["b_exit_open"] = 1
        visits.append(cur_visit)

    for seq, v in enumerate(visits, start=1):
        v["i_visit_seq"] = seq
        v["i_dwell_min"] = _minutes(v["dt_entry"], v["dt_exit"])
    return visits


# ======================================================================
# Stage 3 -- turn visits into the per-trip metrics
# ======================================================================

def _origin_side(visits, dt_trip_start):
    """Origin Detention and the gate-out stamp drift.

    Two distinct questions, deliberately kept apart:

      i_origin_detention_min  how long after gate-out the truck was still
                              inside the fence. The metric that was asked for.
      i_start_drift_min       dt_trip_start minus the confirmed exit nearest
                              to it. POSITIVE means the truck had already left
                              before the stamp was written (a late stamp);
                              negative means the stamp came first and its
                              magnitude is the detention. A data-quality
                              reading, and the thing to check before Origin
                              Detention is published as a target -- at
                              dt_trip_start the median truck in this data is
                              already 4,157 m from the origin anchor.
    """
    out = {"dt_origin_exit": None, "i_origin_detention_min": None,
           "i_origin_reentries": 0, "i_start_drift_min": None}
    if dt_trip_start is None:
        return out

    confirmed = [v for v in visits if v["dt_exit"] is not None]
    out["i_origin_reentries"] = max(len(visits) - 1, 0)

    if confirmed:
        nearest = min(confirmed, key=lambda v: abs((v["dt_exit"] - dt_trip_start).total_seconds()))
        out["i_start_drift_min"] = _minutes(nearest["dt_exit"], dt_trip_start)

    after = [v for v in confirmed if v["dt_exit"] >= dt_trip_start]
    if after:
        exit_ts = min(v["dt_exit"] for v in after)
        out["dt_origin_exit"] = exit_ts
        out["i_origin_detention_min"] = max(0, _minutes(dt_trip_start, exit_ts))
        return out

    # No confirmed exit at or after gate-out. THREE different situations reach
    # here, and only one of them is a zero:
    #
    #   seen inside, confirmed-left before gate-out  -> 0. Verifiably outside
    #                                                   when it was released.
    #   seen inside, still inside at the last ping   -> NULL. Never observed
    #                                                   leaving.
    #   NEVER SEEN INSIDE AT ALL                     -> NULL. No observation.
    #
    # That third case is the one this guard exists for. An empty visit list is
    # not an observation of being outside; it is the absence of any observation,
    # and it is exactly what a fence drawn in the wrong place produces for every
    # trip it touches -- 41 of the 65 live fences have never yielded a single
    # visit. Without this check the branch below read "no stay covers gate-out,
    # and nothing is still inside" and concluded the truck left immediately,
    # turning "we never saw this truck near the fence" into a measured 0 on 709
    # trips and pulling the published origin-detention average down 23%
    # (75.6 min against 98.4 over the trips that actually have evidence).
    #
    # AVG() skips NULL but is poisoned by a fabricated zero -- the same reason
    # trip_metrics.py and null_derived_metrics_without_arrival.sql draw this
    # line. It is also why derive_trip seeds every metric NULL at :568; this is
    # the same rule applied one level down, where the seed was being overwritten.
    if not visits:
        return out

    still_inside = any(v["b_exit_open"] for v in visits)
    if not still_inside:
        out["dt_origin_exit"] = dt_trip_start
        out["i_origin_detention_min"] = 0
    return out


def _gap_to(visit, ts) -> float:
    """Minutes between a visit's interval and a timestamp. 0 if it contains it."""
    entry, exit_ = visit["dt_entry"], visit["dt_exit"]
    if entry is not None and ts < entry:
        return (entry - ts).total_seconds() / 60.0
    if exit_ is not None and ts > exit_:
        return (ts - exit_).total_seconds() / 60.0
    return 0.0


def _arrival_visit(visits, dt_trip_ata):
    """Which fence stay is the arrival, out of everything the trail contains.

    Taking the first stay is wrong and the last is only usually right. A lane
    can pass within the destination fence hours before it arrives, and a fence
    in the wrong place can manufacture a stay at any point in the trip. So the
    arrival is the stay that actually lines up with the declared arrival:

      1. the stay that CONTAINS dt_trip_ata -- the truck was inside when it was
         marked arrived, which is the ordinary case
      2. failing that, the nearest stay within DEST_ARRIVAL_WINDOW_MIN
      3. with no arrival stamp at all, the last stay in the trail, since a trip
         ends at its destination

    Returns None when nothing qualifies. That is a real answer -- it means the
    trail and the stamps disagree about where this truck was, and the honest
    report is 'we do not know', not a number.
    """
    if not visits:
        return None
    if dt_trip_ata is None:
        return visits[-1]
    for v in visits:
        e, x = v["dt_entry"], v["dt_exit"]
        if e is not None and e <= dt_trip_ata and (x is None or x >= dt_trip_ata):
            return v
    near = [v for v in visits
            if v["dt_entry"] is not None and _gap_to(v, dt_trip_ata) <= DEST_ARRIVAL_WINDOW_MIN]
    return min(near, key=lambda v: _gap_to(v, dt_trip_ata)) if near else None


def _dest_side(visits, dt_trip_ata, dt_ata_out, after=None):
    """Arrival lag, true detention, and post-release dwell at the consignee.

    The declared i_detention_min starts at dt_trip_ata, so it cannot see the
    queue before the arrival was stamped. On the pilot the release side was
    accurate to a few minutes while the entry side hid the time -- which is why
    i_dest_arrival_lag_min is the interesting number here, not the dwell.

    `after` drops stays that predate the origin departure, so the outbound leg
    of a trip whose origin and destination are the same node is never mistaken
    for an arrival.
    """
    out = {"dt_dest_entry": None, "dt_dest_exit": None,
           "i_dest_arrival_lag_min": None, "i_dest_dwell_min": None,
           "i_post_release_min": None}

    if after is not None:
        visits = [v for v in visits
                  if v["dt_entry"] is not None and v["dt_entry"] > after]
    visit = _arrival_visit(visits, dt_trip_ata)
    if visit is None:
        return out

    # An entry we never saw begin is a lower bound, not an arrival time --
    # reporting it as one would understate every lag on a truncated trail.
    if not visit["b_entry_open"]:
        out["dt_dest_entry"] = visit["dt_entry"]
    out["dt_dest_exit"] = visit["dt_exit"]

    out["i_dest_arrival_lag_min"] = _minutes(out["dt_dest_entry"], dt_trip_ata)
    out["i_dest_dwell_min"] = _minutes(out["dt_dest_entry"], out["dt_dest_exit"])
    out["i_post_release_min"] = _minutes(dt_ata_out, out["dt_dest_exit"])
    return out


def _load_trip(conn, trip_no: int):
    with conn.cursor() as cur:
        cur.execute(
            """SELECT t.i_trip_no, t.i_cnr_id, t.s_org_node_name, t.s_dest_node_name,
                      t.dt_booking, t.dt_trip_start, t.dt_trip_ata, t.dt_trip_end,
                      m.dt_ata_out
               FROM tta_trips t
               LEFT JOIN tta_trip_metrics m ON m.i_trip_no = t.i_trip_no
               WHERE t.i_trip_no = %s""",
            (trip_no,),
        )
        return cur.fetchone()


def _persist(conn, trip_no: int, metrics: dict, visits_by_fence: dict):
    """Write the trip's visits and metrics. Replaces THIS PASS's derivation only."""
    # The fences this pass actually rescanned. derive_trip seeds a key for every
    # fence it scanned, including ones that produced no visits, so an empty list
    # here still correctly clears that fence's stale rows.
    fence_ids = sorted({fid for fid, _role in visits_by_fence})

    versions = {}
    if fence_ids:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT i_fence_id, i_boundary_version FROM geofences "
                "WHERE i_fence_id IN ({})".format(",".join(["%s"] * len(fence_ids))),
                fence_ids)
            versions = {r["i_fence_id"]: r["i_boundary_version"] for r in cur.fetchall()}

    with conn.cursor() as cur:
        # SCOPE THE DELETE TO THE FENCES THIS PASS RESCANNED.
        #
        # This used to be an unconditional DELETE ... WHERE i_trip_no = %s. With
        # exactly two always-resolved fences that was harmless. It stops being
        # harmless the moment the candidate set varies: a later pass that
        # resolves fewer fences would wipe the visits of the ones it did not
        # look at, and tta_trip_gps is purged after GPS_RETENTION_DAYS so they
        # can never be rebuilt. It also broke the promise documented at
        # schema_geofence.sql:133-137 -- no FK, so crossing history survives a
        # re-author -- by deleting the very history that justified the edit.
        if fence_ids:
            cur.execute(
                "DELETE FROM tta_trip_fence_visits "
                "WHERE i_trip_no = %s AND i_fence_id IN ({})".format(
                    ",".join(["%s"] * len(fence_ids))),
                [trip_no, *fence_ids])

        for (fence_id, role), visits in visits_by_fence.items():
            for v in visits:
                cur.execute(
                    """INSERT INTO tta_trip_fence_visits
                       (i_trip_no, i_fence_id, s_role, i_visit_seq, dt_entry, dt_exit,
                        i_dwell_min, i_pings, b_entry_open, b_exit_open, i_boundary_version)
                       VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)""",
                    (trip_no, fence_id, role, v["i_visit_seq"], v["dt_entry"], v["dt_exit"],
                     v["i_dwell_min"], v["i_pings"], v["b_entry_open"], v["b_exit_open"],
                     versions.get(fence_id)),
                )

        # The metrics row has ONE version column, so it can only carry one number
        # honestly. Stamp it when every fence this pass used is at the same
        # version -- the usual case, and always true when only one resolved.
        # When they disagree, a stamp would make v_fence_metrics_stale report a
        # false 'drifted' against whichever fence it did not describe, so leave
        # it NULL. The view reads NULL as 'unknown' and documents that as absence
        # of evidence rather than a fault, which is exactly what it is.
        seen = set(versions.values())
        metrics_version = seen.pop() if len(seen) == 1 else None

        cols = ["i_trip_no", "s_status", "i_origin_fence_id", "i_dest_fence_id",
                "dt_origin_exit", "i_origin_detention_min", "i_origin_reentries",
                "i_start_drift_min", "dt_dest_entry", "dt_dest_exit",
                "i_dest_arrival_lag_min", "i_dest_dwell_min", "i_post_release_min",
                "i_line_haul_min", "i_pings_used", "i_boundary_version"]
        row_vals = dict(metrics, i_boundary_version=metrics_version)
        vals = [trip_no] + [row_vals.get(c) for c in cols[1:]]
        updates = ", ".join("{} = VALUES({})".format(c, c) for c in cols[1:])
        cur.execute(
            "INSERT INTO tta_trip_fence_metrics ({}) VALUES ({}) "
            "ON DUPLICATE KEY UPDATE {}".format(
                ", ".join(cols), ", ".join(["%s"] * len(cols)), updates),
            vals,
        )


def _has_measurements(conn, trip_no: int) -> bool:
    """True when this trip already carries fence evidence worth keeping.

    A CONFIRMED VISIT COUNTS, even when no origin/destination metric was ever
    derived from it. This guard exists to stop an unmeasurable pass overwriting
    a measurement that can never be recomputed, and it used to ask only about
    the three origin/dest columns below. Any trip whose evidence is a stay in
    some other fence -- a parking area, a loading bay, a weighbridge -- answered
    False, fell through to _persist, and had those visits deleted. The metrics
    columns are the narrowest possible reading of "did we learn anything".
    """
    with conn.cursor() as cur:
        cur.execute(
            """SELECT EXISTS (
                   SELECT 1 FROM tta_trip_fence_metrics
                   WHERE i_trip_no = %s
                     AND (i_origin_detention_min IS NOT NULL
                          OR dt_dest_entry IS NOT NULL
                          OR i_line_haul_min IS NOT NULL))
                OR EXISTS (
                   SELECT 1 FROM tta_trip_fence_visits WHERE i_trip_no = %s) AS has_any""",
            (trip_no, trip_no),
        )
        return bool(cur.fetchone()["has_any"])


def derive_trip(conn, trip_no: int) -> dict:
    """Compute and persist the fence metrics for one trip.

    Always writes a row, even when the answer is "cannot compute". The purge
    guard in db_maintenance keys off the presence of that row, so it asks
    whether the trip has been *considered*, never whether it has a value --
    otherwise a trip whose node has no fence would block its own pings from
    ever being purged and the disk would fill.
    """
    trip = _load_trip(conn, trip_no)
    if trip is None:
        return {"i_trip_no": trip_no, "s_status": "unknown_trip"}

    cnr_id = trip.get("i_cnr_id") or 0
    o_fence = resolve_fence(conn, trip.get("s_org_node_name"), "origin", cnr_id)
    d_fence = resolve_fence(conn, trip.get("s_dest_node_name"), "destination", cnr_id)

    # Seed everything NULL, explicitly. Running _origin_side over an empty
    # visit list would read "no stay covers gate-out, and nothing is still
    # inside" and conclude the truck left immediately -- storing a detention of
    # 0 for a trip that has no fence or no pings. Zero means "measured, it left
    # at once"; unmeasurable has to stay NULL.
    metrics = {
        "s_status": STATUS_NO_FENCE,
        "i_origin_fence_id": o_fence["i_fence_id"] if o_fence else None,
        "i_dest_fence_id": d_fence["i_fence_id"] if d_fence else None,
        "i_pings_used": 0,
        "dt_origin_exit": None, "i_origin_detention_min": None,
        "i_origin_reentries": 0, "i_start_drift_min": None,
        "dt_dest_entry": None, "dt_dest_exit": None,
        "i_dest_arrival_lag_min": None, "i_dest_dwell_min": None,
        "i_post_release_min": None, "i_line_haul_min": None,
    }

    # NEVER DOWNGRADE A MEASUREMENT THAT CANNOT BE RECOMPUTED.
    #
    # Re-deriving is routine -- a backfill over an old range, or a fence being
    # corrected -- but by then the trip's pings are usually gone (retention is
    # 10 days). Overwriting a good, permanently-unrecomputable result with
    # 'no_gps'/'no_fence' NULLs, and deleting its visit rows, would be exactly
    # the data loss this module exists to prevent, and it would also break
    # DELETE /geofences/{id}'s promise that crossing history is kept.
    #
    # So an unmeasurable outcome only ever WRITES over nothing. It never
    # replaces something.
    if not o_fence and not d_fence:
        if _has_measurements(conn, trip_no):
            return {"i_trip_no": trip_no, "s_status": STATUS_KEPT,
                    "note": "existing metrics preserved; this pass could not measure"}
        _persist(conn, trip_no, metrics, {})
        return {"i_trip_no": trip_no, **metrics}

    # One scan per DISTINCT fence. A trip whose origin and destination resolve
    # to the same fence (JAMSHEDPUR -> JAMSHEDPUR) must not be scanned twice:
    # the visit table is unique on (trip, fence, seq), and the two roles are
    # read back out of the one visit list below.
    scans = {}
    for fence, role in ((o_fence, "origin"), (d_fence, "destination")):
        if fence and fence["i_fence_id"] not in scans:
            rows = fence_pings(conn, trip_no, fence["i_fence_id"])
            scans[fence["i_fence_id"]] = {"rows": rows, "visits": detect_visits(rows)}

    if not any(s["rows"] for s in scans.values()):
        # Same rule: no pings this pass does not mean the earlier answer was wrong.
        if _has_measurements(conn, trip_no):
            return {"i_trip_no": trip_no, "s_status": STATUS_KEPT,
                    "note": "pings are gone; existing metrics preserved"}
        metrics["s_status"] = STATUS_NO_GPS
        _persist(conn, trip_no, metrics, {})
        return {"i_trip_no": trip_no, **metrics}

    metrics["i_pings_used"] = max(len(s["rows"]) for s in scans.values())

    o_visits = scans[o_fence["i_fence_id"]]["visits"] if o_fence else []
    d_visits = scans[d_fence["i_fence_id"]]["visits"] if d_fence else []

    metrics.update(_origin_side(o_visits, trip.get("dt_trip_start")))

    # Same-fence trip (JAMSHEDPUR -> JAMSHEDPUR, 128 of them here): the arrival
    # is whatever happens AFTER the truck left on the outbound leg, so the
    # origin's own stays are never mistaken for it.
    same_fence = bool(o_fence and d_fence and o_fence["i_fence_id"] == d_fence["i_fence_id"])
    after = metrics.get("dt_origin_exit") if same_fence else None
    metrics.update(_dest_side(d_visits, trip.get("dt_trip_ata"),
                              trip.get("dt_ata_out"), after=after))
    # Line-haul runs origin-exit -> destination-entry. A negative value means
    # the two fences disagree about the order of the journey -- almost always a
    # destination boundary in the wrong place, catching the truck before it
    # left the origin. Report nothing rather than a negative journey.
    line_haul = _minutes(metrics.get("dt_origin_exit"), metrics.get("dt_dest_entry"))
    metrics["i_line_haul_min"] = line_haul if (line_haul is None or line_haul >= 0) else None

    resolved_origin = (not o_fence) or metrics["i_origin_detention_min"] is not None
    resolved_dest = (not d_fence) or metrics["dt_dest_entry"] is not None
    metrics["s_status"] = STATUS_OK if (resolved_origin and resolved_dest) else STATUS_PARTIAL

    visits_by_fence = {}
    if o_fence:
        role = "both" if (d_fence and d_fence["i_fence_id"] == o_fence["i_fence_id"]) else "origin"
        visits_by_fence[(o_fence["i_fence_id"], role)] = scans[o_fence["i_fence_id"]]["visits"]
    if d_fence and (not o_fence or d_fence["i_fence_id"] != o_fence["i_fence_id"]):
        visits_by_fence[(d_fence["i_fence_id"], "destination")] = scans[d_fence["i_fence_id"]]["visits"]

    _persist(conn, trip_no, metrics, visits_by_fence)
    return {"i_trip_no": trip_no, **metrics}


def derive_fence_metrics(conn, trip_nos, commit_every: int = 50) -> dict:
    """Derive fence metrics for a batch of trips.

    Called from the sync right after a GPS batch lands, which is the only
    moment the pings are guaranteed to exist. Commits periodically so a long
    run does not hold one transaction open across thousands of trips.
    """
    trip_nos = list(trip_nos)
    counts = {STATUS_OK: 0, STATUS_PARTIAL: 0, STATUS_NO_FENCE: 0,
              STATUS_NO_GPS: 0, STATUS_KEPT: 0}
    processed = 0
    failed = []
    for i, trip_no in enumerate(trip_nos, start=1):
        # A SAVEPOINT per trip, NOT a bare rollback.
        #
        # Connections are opened with autocommit=False and this loop commits
        # every `commit_every` trips, so `conn.rollback()` on a failure threw
        # away every trip derived since the last commit -- up to 49 of them --
        # while `processed` had already counted them. Those trips are not in a
        # later sync window, so by this module's own thesis their metrics were
        # gone as soon as retention took the pings. The savepoint discards only
        # the trip that actually failed.
        with conn.cursor() as cur:
            cur.execute("SAVEPOINT trip_sp")
        try:
            res = derive_trip(conn, trip_no)
        except Exception:
            # One bad trip must not abort the batch -- the rest still need
            # their metrics computed before the purge takes their pings.
            logger.exception("Fence derivation failed for trip %s", trip_no)
            with conn.cursor() as cur:
                cur.execute("ROLLBACK TO SAVEPOINT trip_sp")
            failed.append(trip_no)
            continue
        counts[res["s_status"]] = counts.get(res["s_status"], 0) + 1
        processed += 1
        if i % commit_every == 0:
            conn.commit()
    conn.commit()
    if failed:
        logger.warning("Fence derivation failed for %d trip(s); their pings are held "
                       "by the purge guard until a later run: %s",
                       len(failed), failed[:20])
    logger.info("Fence metrics derived for %d/%d trips: %s",
                processed, len(trip_nos), counts)
    return {"processed": processed, "by_status": counts,
            "failed": len(failed), "failed_trips": failed[:50]}


# ======================================================================
# The KPI block
# ======================================================================

# Free time before origin dwell is called detention. 4 h, matching the
# turnaround benchmark tta_plant_delay.py already uses (DEFAULT_BENCHMARK_MIN)
# so the two screens do not quietly disagree about what "too long" means.
ORIGIN_FREE_TIME_MIN = 240

# The population every fence KPI is computed over: trips derivation actually
# resolved. Trips with no fence or no surviving pings are excluded from the
# DENOMINATOR, not counted as zeroes -- a fleet-wide average that silently
# includes every unmeasurable trip as 0 is the exact failure
# null_derived_metrics_without_arrival.sql was written to undo.
FENCE_BASE_SQL = "fm.s_status IN ('ok', 'partial')"


def fence_kpis(conn, cnr_id=None, date_from: str = "", date_to: str = "",
               trip_scope: str = "") -> dict:
    """Headline geofence KPIs, plus the coverage that qualifies them.

    Coverage is reported alongside every value on purpose. These metrics are
    forward-only: they exist for a trip only if a fence was authored for its
    node AND its pings survived the retention window. Publishing an average
    without saying how many trips are behind it invites reading a 3-trip
    number as a fleet fact.
    """
    # optional trip filters (start-date window, feed) — on the measured trips and
    # on the coverage denominator alike, so coverage_pct stays like-for-like
    from backend.app.core.sql import date_frags
    extra = list(date_frags("t.dt_trip_start", date_from, date_to))
    if trip_scope in ("ZONAL", "LOCAL"):
        extra.append(("t.s_trip_scope = %s", [trip_scope]))
    where, args = [FENCE_BASE_SQL], []
    if cnr_id:
        where.append("t.i_cnr_id = %s")
        args.append(int(cnr_id))
    for c, p in extra:
        where.append(c)
        args += p
    clause = " AND ".join(where)

    with conn.cursor() as cur:
        cur.execute(
            """SELECT
                 COUNT(*)                                            AS trips_measured,
                 COUNT(fm.i_origin_detention_min)                    AS origin_known,
                 ROUND(AVG(fm.i_origin_detention_min), 1)            AS origin_detention_avg_min,
                 SUM(fm.i_origin_detention_min > %s)                 AS origin_over_free_time,
                 SUM(fm.i_origin_reentries > 0)                      AS origin_reentry_trips,
                 COUNT(fm.i_dest_arrival_lag_min)                    AS dest_lag_known,
                 ROUND(AVG(fm.i_dest_arrival_lag_min), 1)            AS dest_arrival_lag_avg_min,
                 ROUND(AVG(fm.i_dest_dwell_min), 1)                  AS dest_dwell_avg_min,
                 ROUND(AVG(fm.i_line_haul_min), 1)                   AS line_haul_avg_min,
                 COUNT(fm.i_line_haul_min)                           AS line_haul_known,
                 ROUND(AVG(fm.i_start_drift_min), 1)                 AS start_drift_avg_min
               FROM tta_trip_fence_metrics fm
               JOIN tta_trips t ON t.i_trip_no = fm.i_trip_no
               WHERE {}""".format(clause),
            [ORIGIN_FREE_TIME_MIN] + args,
        )
        k = cur.fetchone() or {}

        trip_where, trip_args = ["1 = 1"], []
        if cnr_id:
            trip_where.append("t.i_cnr_id = %s")
            trip_args.append(int(cnr_id))
        for c, p in extra:
            trip_where.append(c)
            trip_args += p
        cur.execute(
            "SELECT COUNT(*) AS c FROM tta_trips t WHERE {}".format(" AND ".join(trip_where)),
            trip_args)
        trips_total = cur.fetchone()["c"]

    measured = int(k.get("trips_measured") or 0)
    known = int(k.get("origin_known") or 0)

    def _pct(num, den):
        return round(100.0 * num / den, 2) if den else None

    return {
        "trips_total": trips_total,
        "trips_measured": measured,
        "coverage_pct": _pct(measured, trips_total),
        "free_time_min": ORIGIN_FREE_TIME_MIN,
        "origin_detention_avg_min": k.get("origin_detention_avg_min"),
        "origin_detention_rate_pct": _pct(int(k.get("origin_over_free_time") or 0), known),
        "origin_reentry_rate_pct": _pct(int(k.get("origin_reentry_trips") or 0), measured),
        "dest_arrival_lag_avg_min": k.get("dest_arrival_lag_avg_min"),
        "dest_dwell_avg_min": k.get("dest_dwell_avg_min"),
        "line_haul_avg_min": k.get("line_haul_avg_min"),
        "start_drift_avg_min": k.get("start_drift_avg_min"),
        "denominators": {
            "origin_detention": known,
            "dest_arrival_lag": int(k.get("dest_lag_known") or 0),
            "line_haul": int(k.get("line_haul_known") or 0),
        },
        "note": ("Forward-only. A trip is measurable only if its node has an "
                 "authored fence AND its GPS survived GPS_RETENTION_DAYS. Read "
                 "coverage_pct before reading any average here."),
    }
