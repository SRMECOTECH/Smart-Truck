"""Geofencing: the axis order, and the debounce that makes a crossing real.

TWO THINGS FAIL SILENTLY HERE, WHICH IS WHY THEY ARE PINNED

1. SRID 4326 axis order. MySQL reads ST_GeomFromText WKT as "lat lng" but reads
   the POINT(x, y) constructor as "lng lat". Both forms are used on purpose --
   WKT for authoring, the constructor for the per-ping hot path -- and if
   either drifts, every ping reads as outside every fence, Origin Detention
   reports 0 for the whole fleet, and NOTHING raises. A wrong answer that looks
   like a real one.

2. Debounce. The literal metric ("first ping outside the fence") is one stray
   GPS fix away from nonsense: on the destination pilot the undebounced version
   had a p90 of 2115 minutes. The state machine that fixes that is pure logic
   over a ping list, so it is tested directly with synthetic trails where the
   right answer is known by construction.

The pure-logic tests need no database. The SQL ones use the `db_available`
fixture from conftest and skip cleanly on a machine without one.
"""

from datetime import datetime, timedelta

import pytest

from backend.app.services import geofence as gf


# A rectangle around part of the Jamshedpur works, in "lat lng" WKT order.
FENCE_WKT = ("POLYGON((22.77 86.19, 22.80 86.19, 22.80 86.24, "
             "22.77 86.24, 22.77 86.19))")
INSIDE_LAT, INSIDE_LNG = 22.783481, 86.214248     # the plant anchor
OUTSIDE_LAT, OUTSIDE_LNG = 22.90, 86.30           # clearly north-east of it


# ----------------------------------------------------------------------
# Axis order -- the silent, total failure mode
# ----------------------------------------------------------------------

def test_wkt_point_is_lat_then_lng():
    """wkt_point writes latitude first, matching ST_GeomFromText for SRID 4326."""
    assert gf.wkt_point(22.78, 86.21) == "POINT(22.78 86.21)"


def test_wkt_polygon_closes_the_ring():
    wkt = gf.wkt_polygon([(22.77, 86.19), (22.80, 86.19), (22.80, 86.24)])
    assert wkt.startswith("POLYGON((22.77 86.19")
    assert wkt.endswith("22.77 86.19))")


def test_ping_point_sql_uses_long_then_lat():
    """The hot-path constructor takes (lng, lat) -- the OPPOSITE of the WKT.

    This looks like a bug every time somebody reads it, so it is asserted here
    with the reason attached. ST_Latitude(ST_SRID(POINT(a, b), 4326)) returns
    `b`, so the latitude column must be the SECOND argument.
    """
    assert gf.PING_POINT_SQL == "ST_SRID(POINT(g.d_long, g.d_lat), 4326)"


def test_axis_order_lat_lng(db_available):
    """A point known to be inside the fence must read as inside.

    If the axis order is ever swapped, this coordinate lands off the coast of
    Somalia and the assertion fails -- which is the entire point of the test.
    """
    from backend.app.core.database import get_connection
    conn = get_connection()
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT ST_Contains(ST_GeomFromText(%s, 4326), "
                "       ST_GeomFromText(%s, 4326)) AS hit",
                (FENCE_WKT, gf.wkt_point(INSIDE_LAT, INSIDE_LNG)))
            assert cur.fetchone()["hit"] == 1, (
                "a coordinate inside the Jamshedpur works read as OUTSIDE the "
                "fence -- SRID 4326 axis order is wrong somewhere")

            cur.execute(
                "SELECT ST_Contains(ST_GeomFromText(%s, 4326), "
                "       ST_GeomFromText(%s, 4326)) AS hit",
                (FENCE_WKT, gf.wkt_point(OUTSIDE_LAT, OUTSIDE_LNG)))
            assert cur.fetchone()["hit"] == 0
    finally:
        conn.close()


def test_ping_point_sql_matches_wkt(db_available):
    """The two point forms must agree, or the fast path is quietly lying.

    Runs both against the same fence over real ping coordinates. This is the
    test that would catch someone "fixing" the argument order in
    PING_POINT_SQL to match wkt_point.
    """
    from backend.app.core.database import get_connection
    conn = get_connection()
    try:
        with conn.cursor() as cur:
            # Sample AROUND the works, not the first N rows of the table. An
            # arbitrary sample is overwhelmingly line-haul pings hundreds of km
            # away, where both forms agree on "outside" and the comparison
            # proves nothing -- which is exactly what the `inside > 0`
            # assertion below caught the first time this test was written.
            near = ("d_lat BETWEEN 22.70 AND 22.90 "
                    "AND d_long BETWEEN 86.10 AND 86.35")
            cur.execute("SELECT COUNT(*) AS c FROM tta_trip_gps WHERE " + near)
            if not cur.fetchone()["c"]:
                pytest.skip("no GPS pings near the works -- nothing to compare on")

            cur.execute(
                """SELECT SUM(
                       ST_Contains(ST_GeomFromText(%s, 4326), {pt})
                       <> ST_Contains(ST_GeomFromText(%s, 4326),
                             ST_GeomFromText(CONCAT('POINT(', g.d_lat, ' ', g.d_long, ')'), 4326))
                   ) AS mismatches,
                   COUNT(*) AS n,
                   SUM(ST_Contains(ST_GeomFromText(%s, 4326), {pt})) AS inside
                   FROM (SELECT d_lat, d_long FROM tta_trip_gps
                         WHERE {near} LIMIT 20000) g
                """.format(pt=gf.PING_POINT_SQL, near=near),
                (FENCE_WKT, FENCE_WKT, FENCE_WKT))
            row = cur.fetchone()
            assert row["mismatches"] == 0, (
                "the POINT() and ST_GeomFromText forms disagreed on "
                f"{row['mismatches']} of {row['n']} pings")
            # A sample that lands entirely outside would pass the comparison
            # while proving nothing, so require the fence to actually catch
            # something.
            assert row["inside"] > 0, (
                "no sampled ping fell inside the works fence -- the comparison "
                "above proved nothing")
    finally:
        conn.close()


# ----------------------------------------------------------------------
# Debounce -- synthetic trails where the answer is known
# ----------------------------------------------------------------------

T0 = datetime(2026, 8, 1, 6, 0, 0)


def _trail(spec, step_min=1):
    """Build a ping list from (inside, count) pairs, one ping per `step_min`.

    dist_m is 0 inside and a metre short of the hysteresis outside, so time is
    the only thing that can confirm an exit. Tests that want the distance rule
    set it explicitly.
    """
    rows, t = [], T0
    for inside, count in spec:
        for _ in range(count):
            rows.append({"dt_message": t, "inside": 1 if inside else 0,
                         "dist_m": 0.0 if inside else gf.EXIT_HYSTERESIS_M - 1})
            t += timedelta(minutes=step_min)
    return rows


def test_single_stray_ping_does_not_end_a_visit():
    """One bad fix at the boundary is jitter, not a departure.

    This is the failure the whole state machine exists for: undebounced, the
    trip's origin exit would be stamped at that stray ping.
    """
    rows = _trail([(True, 30), (False, 1), (True, 30)])
    visits = gf.detect_visits(rows)
    assert len(visits) == 1
    assert visits[0]["b_exit_open"] == 1     # never actually left
    assert visits[0]["dt_exit"] is None


def test_sustained_departure_is_confirmed_and_stamped_at_first_outside_ping():
    """Confirmation decides IF the crossing was real, never WHEN it happened."""
    rows = _trail([(True, 20), (False, 40)])
    visits = gf.detect_visits(rows)
    assert len(visits) == 1
    v = visits[0]
    assert v["dt_exit"] == T0 + timedelta(minutes=20), (
        "the exit must be stamped at the first ping observed outside, not at "
        "the moment the departure was confirmed")
    assert v["b_exit_open"] == 0
    assert v["i_dwell_min"] == 20


def test_distance_confirms_a_departure_that_time_alone_would_not():
    """A truck 3 km away after 4 minutes has left, whatever the clock says."""
    rows = _trail([(True, 20), (False, 4)])
    for r in rows[20:]:
        r["dist_m"] = 3000.0
    visits = gf.detect_visits(rows)
    assert visits[0]["dt_exit"] == T0 + timedelta(minutes=20)
    assert visits[0]["b_exit_open"] == 0


def test_brief_entry_is_not_an_arrival():
    """Clipping the corner of a fence in passing is not a visit."""
    rows = _trail([(False, 30), (True, 2), (False, 30)])
    assert gf.detect_visits(rows) == []


def test_re_entry_produces_a_second_visit():
    rows = _trail([(True, 20), (False, 40), (True, 20), (False, 40)])
    visits = gf.detect_visits(rows)
    assert [v["i_visit_seq"] for v in visits] == [1, 2]
    assert all(v["dt_exit"] is not None for v in visits)


def test_already_inside_at_the_first_ping_is_flagged_open():
    """A truncated trail gives a lower bound on dwell, not a measurement."""
    visits = gf.detect_visits(_trail([(True, 20), (False, 40)]))
    assert visits[0]["b_entry_open"] == 1


def test_empty_trail_yields_no_visits():
    assert gf.detect_visits([]) == []


# ----------------------------------------------------------------------
# Origin Detention -- the metric itself
# ----------------------------------------------------------------------

def _visit(entry, exit_, seq=1, entry_open=0, exit_open=0):
    return {"dt_entry": entry, "dt_exit": exit_, "i_visit_seq": seq,
            "i_dwell_min": gf._minutes(entry, exit_), "i_pings": 10,
            "b_entry_open": entry_open, "b_exit_open": exit_open}


def test_origin_detention_is_exit_minus_gate_out():
    start = T0 + timedelta(minutes=10)
    out = gf._origin_side([_visit(T0, start + timedelta(minutes=45))], start)
    assert out["i_origin_detention_min"] == 45
    assert out["dt_origin_exit"] == start + timedelta(minutes=45)


def test_origin_detention_is_zero_when_already_outside_at_gate_out():
    """A real measurement, not a fallback: the truck left immediately."""
    start = T0 + timedelta(hours=5)
    out = gf._origin_side([_visit(T0, T0 + timedelta(minutes=30))], start)
    assert out["i_origin_detention_min"] == 0


def test_origin_detention_is_null_when_the_truck_never_left():
    """Unknown must stay NULL. trip_metrics.py makes the same distinction:
    AVG() skips NULL but is poisoned by a fabricated zero."""
    start = T0 + timedelta(minutes=10)
    out = gf._origin_side([_visit(T0, None, exit_open=1)], start)
    assert out["i_origin_detention_min"] is None
    assert out["dt_origin_exit"] is None


def test_never_seeing_the_truck_inside_is_not_a_zero():
    """An empty visit list is the ABSENCE of an observation, not an observation
    of being outside.

    This is the shape a fence in the wrong place produces on every trip it
    touches: no ping ever falls inside, so no visit is ever confirmed. Reading
    that as "the truck left immediately" put a measured 0 on 709 live trips and
    dragged origin_detention_avg_min down 23%. Contrast with
    test_origin_detention_is_zero_when_already_outside_at_gate_out, which passes
    a real visit and must keep returning 0.
    """
    start = T0 + timedelta(hours=5)
    out = gf._origin_side([], start)
    assert out["i_origin_detention_min"] is None
    assert out["dt_origin_exit"] is None
    assert out["i_start_drift_min"] is None


def test_origin_detention_is_never_negative():
    start = T0 + timedelta(hours=2)
    visits = [_visit(T0, T0 + timedelta(minutes=30)),
              _visit(start + timedelta(minutes=5), start + timedelta(minutes=20), seq=2)]
    out = gf._origin_side(visits, start)
    assert out["i_origin_detention_min"] == 20


def test_start_drift_sign_says_which_came_first():
    """Positive = the gate-out stamp was written AFTER the truck had gone."""
    start = T0 + timedelta(hours=2)
    late = gf._origin_side([_visit(T0, T0 + timedelta(minutes=30))], start)
    assert late["i_start_drift_min"] == 90        # truck left 90 min before the stamp

    early = gf._origin_side([_visit(T0, start + timedelta(minutes=45))], start)
    assert early["i_start_drift_min"] == -45      # stamp came first


# ----------------------------------------------------------------------
# Destination side -- picking the stay that is actually the arrival
# ----------------------------------------------------------------------

def test_arrival_visit_is_the_one_containing_the_ata():
    ata = T0 + timedelta(hours=10)
    passing = _visit(T0, T0 + timedelta(minutes=20))
    real = _visit(ata - timedelta(hours=3), ata + timedelta(hours=2), seq=2)
    assert gf._arrival_visit([passing, real], ata) is real


def test_a_stay_far_from_the_ata_is_not_an_arrival():
    """The 17,574-minute arrival lag this guard was written for.

    A fence in the wrong place manufactured a stay 100 minutes after gate-out
    on a lane 1,400 km long. Reporting nothing is recoverable; reporting that
    as an arrival lag is not.
    """
    ata = T0 + timedelta(days=12)
    stray = _visit(T0, T0 + timedelta(minutes=40))
    assert gf._arrival_visit([stray], ata) is None

    out = gf._dest_side([stray], ata, None)
    assert out["i_dest_arrival_lag_min"] is None
    assert out["dt_dest_entry"] is None


def test_arrival_lag_is_positive_when_the_truck_beat_the_stamp():
    ata = T0 + timedelta(hours=10)
    v = _visit(ata - timedelta(hours=4), ata + timedelta(hours=1))
    out = gf._dest_side([v], ata, None)
    assert out["i_dest_arrival_lag_min"] == 240
    assert out["i_dest_dwell_min"] == 300


def test_same_fence_trip_ignores_the_outbound_stay():
    """JAMSHEDPUR -> JAMSHEDPUR: 128 trips here do this, so it is not academic."""
    departed = T0 + timedelta(minutes=30)
    ata = T0 + timedelta(hours=9)
    outbound = _visit(T0, departed)
    arrival = _visit(ata - timedelta(hours=1), ata + timedelta(hours=1), seq=2)
    out = gf._dest_side([outbound, arrival], ata, None, after=departed)
    assert out["dt_dest_entry"] == ata - timedelta(hours=1)


def test_open_entry_never_becomes_an_arrival_time():
    """A stay we did not see begin would understate every lag built on it."""
    ata = T0 + timedelta(hours=2)
    v = _visit(T0, ata + timedelta(hours=1), entry_open=1)
    out = gf._dest_side([v], ata, None)
    assert out["dt_dest_entry"] is None
    assert out["i_dest_arrival_lag_min"] is None


# ----------------------------------------------------------------------
# The stored data must keep zero and NULL apart
# ----------------------------------------------------------------------

def test_unmeasurable_trips_store_null_not_zero(db_available):
    """A trip we could not measure must not report a detention of zero.

    Zero means "measured, the truck left immediately". NULL means "we do not
    know". AVG() skips NULL but is poisoned by a fabricated zero, which is the
    same failure null_derived_metrics_without_arrival.sql was written to undo.

    The bug this caught: derive_trip seeded its metrics by running the origin
    calculation over an EMPTY visit list, which reads as "no stay covers
    gate-out and nothing is still inside" and concludes the truck left at once
    -- so every trip with no fence, and every trip with no surviving pings,
    stored a confident 0.
    """
    from backend.app.core.database import get_connection
    conn = get_connection()
    try:
        with conn.cursor() as cur:
            cur.execute(
                """SELECT COUNT(*) AS c FROM tta_trip_fence_metrics
                   WHERE s_status IN ('no_fence', 'no_gps')
                     AND (i_origin_detention_min IS NOT NULL
                          OR dt_origin_exit IS NOT NULL
                          OR i_dest_dwell_min IS NOT NULL
                          OR i_line_haul_min IS NOT NULL)""")
            bad = cur.fetchone()["c"]
        assert bad == 0, (
            f"{bad} unmeasurable trip(s) carry a fabricated metric instead of NULL")
    finally:
        conn.close()


def test_origin_detention_is_never_negative_in_stored_data(db_available):
    """The clock starts at gate-out, so the answer cannot precede it."""
    from backend.app.core.database import get_connection
    conn = get_connection()
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT COUNT(*) AS c FROM tta_trip_fence_metrics "
                        "WHERE i_origin_detention_min < 0")
            assert cur.fetchone()["c"] == 0
    finally:
        conn.close()


def test_negative_line_haul_is_reported_as_unknown(db_available):
    """Origin exit after destination entry means the fences disagree.

    Almost always a destination boundary in the wrong place, catching the truck
    before it ever left the origin. A negative journey is not a measurement.
    """
    from backend.app.core.database import get_connection
    conn = get_connection()
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT COUNT(*) AS c FROM tta_trip_fence_metrics "
                        "WHERE i_line_haul_min < 0")
            assert cur.fetchone()["c"] == 0
    finally:
        conn.close()


def test_line_haul_decomposition_is_exact(db_available):
    """Declared transit minus true line-haul IS the facility time at both ends.

    True line-haul runs origin-fence-exit to destination-fence-entry; declared
    transit runs dt_trip_start to dt_trip_ata. The difference is therefore
    exactly (origin fence exit - dt_trip_start) + (dt_trip_ata - dest fence
    entry) -- origin detention plus arrival lag. An identity, not a
    correlation, and the reason this decomposition can be trusted where the
    provider's own columns cannot: i_plant_vivo_min and i_detention_min sit
    OUTSIDE the transit window (they end at dt_trip_start and start at
    dt_trip_ata respectively), so neither can account for time inside it.

    Rounding is the only slack, and it has an exact bound. The provider's
    transit is truncated (TIMESTAMPDIFF floors: T-1 < transit <= T); each fence
    term is round()ed independently (error within +-0.5, three terms +-1.5). So
    transit - (line_haul + origin_det + arrival_lag) lies in (-2.5, 1.5], i.e.
    an integer in [-2, 1]. The old "abs <= 1" bound only held on ZONAL, whose
    stamps sit on whole minutes; LOCAL stamps carry seconds and hit -2
    legitimately (trip 769497: 176.95 min true, 176 truncated, terms
    8.53/63.88/104.53 all round up to 178). Anything outside [-2, 1] is a
    definition drift, not rounding.
    """
    from backend.app.core.database import get_connection
    conn = get_connection()
    try:
        with conn.cursor() as cur:
            cur.execute(
                """SELECT COUNT(*) AS n,
                          SUM((m.i_transit_time_min - f.i_line_haul_min)
                              - (f.i_origin_detention_min + f.i_dest_arrival_lag_min)
                              NOT BETWEEN -2 AND 1) AS drifted
                   FROM tta_trip_fence_metrics f
                   JOIN tta_trip_metrics m ON m.i_trip_no = f.i_trip_no
                   WHERE f.i_line_haul_min IS NOT NULL
                     AND f.i_origin_detention_min IS NOT NULL
                     AND f.i_dest_arrival_lag_min IS NOT NULL
                     AND m.i_transit_time_min > 0""")
            row = cur.fetchone()
        if not row["n"]:
            pytest.skip("no trip has all four values -- import fences and backfill first")
        assert int(row["drifted"] or 0) == 0, (
            f"{row['drifted']} of {row['n']} trips break the identity "
            "declared_transit - line_haul == origin_detention + arrival_lag")
    finally:
        conn.close()


# ----------------------------------------------------------------------
# Regressions from the 2026-08-28 review
# ----------------------------------------------------------------------

def test_per_item_cnr_id_cannot_escape_the_caller_scope():
    """A per-feature cnr_id must not walk past the request's authorisation.

    The API authorises ONE consignor id for the whole request. Honouring an
    individual feature's own `cnr_id` let a scoped consignor post
    `body.cnr_id = 0`, pass that check, and then write a fence owned by
    somebody else -- silently changing every Origin Detention number that
    tenant sees.
    """
    from backend.app.services.geofence_import import _item_cnr

    # Scoped caller (allow_item_cnr=False), approved for consignor 7.
    assert _item_cnr(None, 7, False) == 7        # no override -> approved id
    assert _item_cnr(7, 7, False) == 7           # override matching approval is fine
    with pytest.raises(ValueError, match="not writable from this scope"):
        _item_cnr(12, 7, False)                  # another tenant -> refused

    # Unscoped admin bulk load may place fences per consignor.
    assert _item_cnr(12, 0, True) == 12


def test_empty_roles_is_rejected_before_it_reaches_sql(db_available):
    """`IN ()` is a syntax error, not a bad request, unless we catch it first."""
    from backend.app.core.database import get_connection
    from backend.app.services.geofence_import import derive_from_anchors

    conn = get_connection()
    try:
        with pytest.raises(ValueError, match="at least one"):
            derive_from_anchors(conn, roles=())
    finally:
        conn.close()


def test_invalid_boundary_is_never_persisted(db_available):
    """A rejected fence must not be live.

    Validating after the INSERT meant the bulk importers -- which catch the
    error, continue, and commit at the end -- left an invalid boundary active
    while reporting it as failed. A fence that is both "failed" and answering
    ST_Contains is the silent-wrong-number failure this module exists to stop.
    """
    from backend.app.core.database import get_connection
    from backend.app.services.geofence_import import import_rows

    node = "__TEST_INVALID_FENCE__"
    conn = get_connection()
    try:
        # A bow-tie: the ring crosses itself, so ST_IsValid is false.
        bowtie = "POLYGON((22.77 86.19, 22.80 86.24, 22.80 86.19, 22.77 86.24, 22.77 86.19))"
        res = import_rows(conn, [{"node_name": node, "role": "destination", "wkt": bowtie}])
        assert res["failed"] == 1, "a self-intersecting ring should be rejected"

        with conn.cursor() as cur:
            cur.execute("SELECT COUNT(*) AS c FROM geofences WHERE s_node_key = %s", (node,))
            assert cur.fetchone()["c"] == 0, (
                "the rejected fence was persisted anyway -- it is live and "
                "answering ST_Contains while the API reported it as failed")
    finally:
        with conn.cursor() as cur:
            cur.execute("DELETE FROM geofences WHERE s_node_key = %s", (node,))
        conn.commit()
        conn.close()


def test_one_failed_trip_does_not_discard_the_batch(db_available):
    """A savepoint per trip, not a bare rollback on a 50-trip commit window.

    `conn.rollback()` threw away every trip derived since the last commit while
    `processed` had already counted them -- and those trips are not in a later
    sync window, so their metrics died with the next purge.
    """
    from backend.app.core.database import get_connection
    from backend.app.services import geofence as gf

    conn = get_connection()
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT DISTINCT i_trip_no FROM tta_trip_gps ORDER BY i_trip_no LIMIT 3")
            trips = [r["i_trip_no"] for r in cur.fetchall()]
        if len(trips) < 3:
            pytest.skip("need 3 trips with pings")

        good, bad = trips[0], trips[1]
        with conn.cursor() as cur:
            cur.execute("DELETE FROM tta_trip_fence_metrics WHERE i_trip_no IN (%s, %s)",
                        (good, bad))
        conn.commit()

        real = gf.derive_trip
        def flaky(c, trip_no):
            if trip_no == bad:
                raise RuntimeError("simulated failure")
            return real(c, trip_no)
        gf.derive_trip = flaky
        try:
            # commit_every high enough that both trips share one window.
            res = gf.derive_fence_metrics(conn, [good, bad], commit_every=100)
        finally:
            gf.derive_trip = real

        assert res["failed"] == 1
        assert res["processed"] == 1
        with conn.cursor() as cur:
            cur.execute("SELECT COUNT(*) AS c FROM tta_trip_fence_metrics WHERE i_trip_no = %s",
                        (good,))
            assert cur.fetchone()["c"] == 1, (
                "the healthy trip's metrics were rolled back along with the failed one")
            cur.execute("SELECT COUNT(*) AS c FROM tta_trip_fence_metrics WHERE i_trip_no = %s",
                        (bad,))
            assert cur.fetchone()["c"] == 0
    finally:
        try:
            gf.derive_fence_metrics(conn, trips[:3])
        except Exception:
            pass
        conn.close()


# ======================================================================
# Geometry that cannot be stored must be REFUSED, not quietly trimmed
#
# g_boundary is a single POLYGON. A hole (an excluded yard inside a works) and
# the second part of a MultiPolygon (a split site) have nowhere to go. The
# import used to keep the first ring and drop the rest in silence, which
# resizes the fence with no error and leaves every derived number looking
# entirely plausible -- the exact failure docs/GEOFENCE.md warns about when it
# says the fence, not the formula, sets the value.
# ======================================================================

from backend.app.services import geofence_import as gi   # noqa: E402


def test_single_ring_polygon_still_imports():
    """The ordinary case keeps working, and still swaps [lng, lat] -> (lat, lng)."""
    ring = gi._ring_from_geojson([[[86.19, 22.77], [86.19, 22.80], [86.24, 22.80]]])
    assert ring == [(22.77, 86.19), (22.80, 86.19), (22.80, 86.24)]


def test_multipolygon_with_one_part_still_imports():
    ring = gi._ring_from_geojson([[[[86.19, 22.77], [86.19, 22.80], [86.24, 22.80]]]])
    assert ring == [(22.77, 86.19), (22.80, 86.19), (22.80, 86.24)]


def test_multipolygon_with_two_parts_is_refused():
    """A split site must become two fences, not silently become its first half."""
    two_parts = [
        [[[86.19, 22.77], [86.19, 22.80], [86.24, 22.80]]],
        [[[86.30, 22.90], [86.30, 22.95], [86.35, 22.95]]],
    ]
    with pytest.raises(ValueError, match="2 parts"):
        gi._ring_from_geojson(two_parts)


def test_polygon_with_a_hole_is_refused():
    """Dropping the hole ENLARGES the fence, so the truck reads as inside the
    excluded area. Nothing downstream could tell."""
    with_hole = [
        [[86.19, 22.77], [86.19, 22.80], [86.24, 22.80], [86.19, 22.77]],
        [[86.20, 22.78], [86.20, 22.79], [86.21, 22.79], [86.20, 22.78]],
    ]
    with pytest.raises(ValueError, match="inner ring"):
        gi._ring_from_geojson(with_hole)


def test_wkt_with_two_rings_is_refused():
    """Without the guard, index('))') clips at the first ring and float() dies
    later on a coordinate carrying a stray bracket -- a confusing crash where a
    plain refusal belongs."""
    wkt = ("POLYGON((22.77 86.19, 22.80 86.19, 22.80 86.24, 22.77 86.19),"
           "(22.78 86.20, 22.79 86.20, 22.79 86.21, 22.78 86.20))")
    with pytest.raises(ValueError, match="more than one ring"):
        gi._parse_wkt_ring(wkt)


def test_single_ring_wkt_still_parses():
    ring = gi._parse_wkt_ring("POLYGON((22.77 86.19, 22.80 86.19, 22.77 86.19))")
    assert ring == [(22.77, 86.19), (22.80, 86.19), (22.77, 86.19)]


# ======================================================================
# _persist must not delete evidence it did not look at
#
# Pings are purged after GPS_RETENTION_DAYS, so a visit destroyed by a later
# pass can never be rebuilt. Both tests run inside a transaction and roll back.
# ======================================================================

def _a_trip_no(conn):
    with conn.cursor() as cur:
        cur.execute("SELECT i_trip_no FROM tta_trips LIMIT 1")
        row = cur.fetchone()
    return row["i_trip_no"] if row else None


def _insert_visit(conn, trip_no, fence_id, role="origin"):
    with conn.cursor() as cur:
        cur.execute(
            """INSERT INTO tta_trip_fence_visits
               (i_trip_no, i_fence_id, s_role, i_visit_seq, dt_entry, dt_exit,
                i_dwell_min, i_pings, b_entry_open, b_exit_open)
               VALUES (%s, %s, %s, 1, '2026-01-01 00:00:00', '2026-01-01 01:00:00',
                       60, 10, 0, 0)""",
            (trip_no, fence_id, role),
        )


def test_rederiving_one_fence_keeps_another_fences_visits(db_available):
    """The regression that matters: a pass resolving FEWER fences than an
    earlier one used to wipe the ones it never scanned."""
    from backend.app.core.database import get_connection
    conn = get_connection()
    try:
        trip_no = _a_trip_no(conn)
        if trip_no is None:
            pytest.skip("no trips in the local DB")

        # Synthetic fence ids: i_fence_id is deliberately not a foreign key.
        scanned, untouched = 900001, 900002
        with conn.cursor() as cur:
            cur.execute("DELETE FROM tta_trip_fence_visits WHERE i_trip_no = %s",
                        (trip_no,))
        _insert_visit(conn, trip_no, scanned)
        _insert_visit(conn, trip_no, untouched)

        # A pass that rescanned ONLY `scanned`, and found nothing there.
        # The two counters are NOT NULL, and _persist writes an explicit NULL
        # for any key the caller omits -- derive_trip always seeds every key.
        gf._persist(conn, trip_no,
                    {"s_status": "partial", "i_origin_reentries": 0, "i_pings_used": 0},
                    {(scanned, "origin"): []})

        with conn.cursor() as cur:
            cur.execute(
                "SELECT i_fence_id FROM tta_trip_fence_visits WHERE i_trip_no = %s",
                (trip_no,))
            left = {r["i_fence_id"] for r in cur.fetchall()}

        assert untouched in left, "a fence this pass never scanned lost its visits"
        assert scanned not in left, "the rescanned fence's stale rows should be gone"
    finally:
        conn.rollback()
        conn.close()


def test_a_visit_alone_counts_as_a_measurement(db_available):
    """A trip whose only evidence is a stay in a parking/loading/weighbridge
    fence must not read as 'nothing measured' -- that sends it straight into
    _persist, which deletes the visit."""
    from backend.app.core.database import get_connection
    conn = get_connection()
    try:
        with conn.cursor() as cur:
            cur.execute(
                """SELECT t.i_trip_no FROM tta_trips t
                   LEFT JOIN tta_trip_fence_metrics m ON m.i_trip_no = t.i_trip_no
                   LEFT JOIN tta_trip_fence_visits v ON v.i_trip_no = t.i_trip_no
                   WHERE m.i_trip_no IS NULL AND v.i_trip_no IS NULL LIMIT 1""")
            row = cur.fetchone()
        if row is None:
            pytest.skip("no trip without existing fence rows")
        trip_no = row["i_trip_no"]

        assert gf._has_measurements(conn, trip_no) is False
        _insert_visit(conn, trip_no, 900003, role="parking")
        assert gf._has_measurements(conn, trip_no) is True
    finally:
        conn.rollback()
        conn.close()
