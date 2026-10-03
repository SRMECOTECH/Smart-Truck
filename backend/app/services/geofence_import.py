"""
Authoring, importing and deriving geofences.

THREE WAYS A FENCE GETS INTO THE MASTER
---------------------------------------
1. imported  a GeoJSON FeatureCollection or a CSV of the boundaries that are
             already defined upstream. This is the primary path -- the fences
             exist in the real world already; we are not inventing them.
2. authored  typed or corrected by hand through the API.
3. derived   the fallback for nodes nobody has drawn yet: buffer the
             GPS-learned centroid in gps_facility_anchors into a circle. Never
             overwrites an authored or imported fence, and always marked
             s_source='derived' so a fence you can trust is distinguishable
             from a fence we guessed.

TWO AXIS ORDERS, AND THEY ARE NOT THE SAME
------------------------------------------
GeoJSON positions are [longitude, latitude] -- that is the RFC 7946 spec, not
a convention we can choose. Our WKT for SRID 4326 is "lat lng". So every
GeoJSON ring is swapped on the way in, in _ring_from_geojson, and that is the
only place it happens. Getting this wrong puts an Indian plant in the Indian
Ocean, silently.

WHY THE CENTROID IS COMPUTED IN PYTHON
--------------------------------------
ST_Centroid is not implemented for geographic spatial reference systems on
MySQL 8 (ERROR 3618), so the centroid we store for cheap prefiltering and for
the validate endpoint is computed here from the ring.
"""

import json
import logging

from backend.app.services.geofence import (
    CIRCLE_TO_POLYGON_SQL, normalise_node, wkt_point, wkt_polygon,
)
# Reused rather than re-implemented -- there are already three copies of
# haversine in this codebase and a fourth helps nobody.
from backend.app.services.tta_hotspots import _haversine_m

logger = logging.getLogger(__name__)

VALID_ROLES = ("origin", "destination", "both")
VALID_SOURCES = ("authored", "imported", "derived")

# Derived-fence guards, matching the anchor trust gate already used by
# tta_hotspot_clusters.py (i_trips >= 2, spread <= ANCHOR_MAX_SPREAD_M).
DERIVE_MIN_TRIPS = 2
DERIVE_MAX_SPREAD_M = 15000
# A GPS-learned centroid is only as tight as the pings behind it. Floor the
# radius so a facility with a suspiciously small spread does not get a fence
# the trucks never enter; cap it so one bad anchor cannot swallow a city.
DERIVE_MIN_RADIUS_M = 300
DERIVE_MAX_RADIUS_M = 8000
# A destination anchor that lands on top of the origin does not get a derived
# fence. refresh_facility_anchors learns a destination from the median of each
# trip's LAST ping, and when the trails are truncated -- which they are, since
# GPS is purged after 10 days -- that median collapses back onto the origin.
# Measured here: RUDRAPUR (27 trips of support) learned a position 1.6 km from
# the Jamshedpur plant and HYDERABAD 1.4 km, for lanes a thousand kilometres
# long. Trip count does not catch this; distance does.
#
# This deliberately also catches the delivery points that really ARE at the
# plant (ISWP-JAMSHEDPUR, JSR WORKS). That is not a false positive worth
# fixing: a guessed circle is at its most misleading exactly where origin and
# destination overlap, so those nodes need an authored boundary too. Everything
# this rejects lands in `skipped_detail`, which is the queue of nodes to import
# a real fence for -- derive is the untrusted fallback, not the source of truth.
DERIVE_MIN_ORIGIN_SEPARATION_M = 3000


# ======================================================================
# Geometry plumbing
# ======================================================================

def _ring_from_geojson(coords) -> list:
    """Outer ring of a GeoJSON Polygon/MultiPolygon as [(lat, lng), ...].

    GeoJSON positions are [lng, lat] per RFC 7946; our WKT is "lat lng". The
    swap happens here and nowhere else.

    REFUSES what it cannot store instead of quietly keeping the first ring.
    g_boundary is a single POLYGON (schema_geofence.sql), so a hole -- an
    excluded yard inside a works -- and the second part of a MultiPolygon -- a
    split site -- have nowhere to go. Dropping them silently resizes the fence
    with no error anywhere, and every number derived from it still looks
    entirely reasonable. A refused import costs an afternoon; a silently wrong
    boundary costs months of wrong KPIs, and docs/GEOFENCE.md already makes the
    point that the fence, not the formula, sets the value.
    """
    if not coords:
        raise ValueError("empty geometry coordinates")

    # Polygon nests [ring][position][x]; MultiPolygon one level deeper.
    is_multi = (isinstance(coords[0], (list, tuple)) and coords[0]
                and isinstance(coords[0][0], (list, tuple)) and coords[0][0]
                and isinstance(coords[0][0][0], (list, tuple)))

    if is_multi:
        if len(coords) > 1:
            raise ValueError(
                "MultiPolygon has {} parts but g_boundary holds one POLYGON. "
                "Import each part as its own fence.".format(len(coords)))
        rings = coords[0]
    else:
        rings = coords

    if len(rings) > 1:
        raise ValueError(
            "polygon carries {} inner ring(s) (holes) but g_boundary stores an "
            "outer ring only. Re-author the boundary without holes.".format(
                len(rings) - 1))

    return [(float(pos[1]), float(pos[0])) for pos in rings[0]]


def ring_centroid(ring) -> tuple:
    """Area-weighted centroid of a lat/lng ring.

    ST_Centroid raises ERROR 3618 on a geographic SRS, so this is computed
    locally. Falls back to the vertex mean for a degenerate (zero-area) ring
    rather than dividing by zero.
    """
    pts = list(ring)
    if pts[0] != pts[-1]:
        pts.append(pts[0])
    a2 = cx = cy = 0.0
    for (y0, x0), (y1, x1) in zip(pts, pts[1:]):
        cross = x0 * y1 - x1 * y0
        a2 += cross
        cx += (x0 + x1) * cross
        cy += (y0 + y1) * cross
    if abs(a2) < 1e-12:
        n = len(pts) - 1
        return (sum(p[0] for p in pts[:-1]) / n, sum(p[1] for p in pts[:-1]) / n)
    return (cy / (3.0 * a2), cx / (3.0 * a2))


# ======================================================================
# Upsert
# ======================================================================

def _bbox_of(wkt: str) -> tuple:
    """(min_lat, max_lat, min_long, max_long) of a boundary's WKT.

    Feeds the prefilter in geofence.fence_pings. ST_Envelope is not implemented
    for geographic spatial reference systems on MySQL 8, so the extent is taken
    from the WKT the server itself emitted for the geometry it is about to
    store -- written in the same statement, so the box cannot drift from the
    polygon it describes.
    """
    ring = _parse_wkt_ring(wkt)
    lats = [p[0] for p in ring]
    lngs = [p[1] for p in ring]
    return (min(lats), max(lats), min(lngs), max(lngs))


def upsert_fence(conn, node_name, role, *, ring=None, centre=None, radius_m=None,
                 cnr_id=0, node_no=None, source="authored", notes=None,
                 overwrite_derived_only=False) -> dict:
    """Create or replace one fence. Supply either `ring` or `centre` + `radius_m`.

    `overwrite_derived_only` is what makes the derive pass safe to re-run: it
    refuses to touch a fence somebody authored or imported, so a nightly
    re-derivation can never quietly undo a human correction.
    """
    role = (role or "").strip().lower()
    if role not in VALID_ROLES:
        raise ValueError("role must be one of {}, got {!r}".format(VALID_ROLES, role))
    if source not in VALID_SOURCES:
        raise ValueError("source must be one of {}, got {!r}".format(VALID_SOURCES, source))

    key = normalise_node(node_name)
    if not key:
        raise ValueError("node_name is required")
    cnr_id = int(cnr_id or 0)

    with conn.cursor() as cur:
        cur.execute(
            """SELECT i_fence_id, s_source FROM geofences
               WHERE i_cnr_id = %s AND s_node_key = %s AND s_role = %s""",
            (cnr_id, key, role),
        )
        existing = cur.fetchone()

    if existing and overwrite_derived_only and existing["s_source"] != "derived":
        return {"node_name": node_name, "role": role, "action": "kept",
                "i_fence_id": existing["i_fence_id"],
                "reason": "existing fence is {}, not derived".format(existing["s_source"])}

    if ring:
        geom_sql, geom_args = "ST_GeomFromText(%s, 4326)", [wkt_polygon(ring)]
        kind = "polygon"
        c_lat, c_lng = ring_centroid(ring)
        radius = None
    elif centre and radius_m:
        c_lat, c_lng = float(centre[0]), float(centre[1])
        radius = int(radius_m)
        if radius <= 0:
            raise ValueError("radius_m must be positive")
        geom_sql, geom_args = CIRCLE_TO_POLYGON_SQL, [wkt_point(c_lat, c_lng), radius]
        kind = "circle"
    else:
        raise ValueError("supply either a polygon ring or a centre plus radius_m")

    with conn.cursor() as cur:
        # VALIDATE BEFORE WRITING, not after.
        #
        # A self-intersecting ring is accepted by the column but makes
        # ST_Contains meaningless, so it has to be rejected. Checking it after
        # the INSERT meant the bulk importers -- which catch the error, carry
        # on, and commit at the end -- left the invalid fence live and active
        # while reporting it as failed. A fence that is simultaneously
        # "failed" and answering ST_Contains is the exact silent-wrong-number
        # failure this module exists to prevent.
        #
        # The same SELECT also returns the WKT the server will store, which is
        # what the bounding box is computed from: for a circle the vertices are
        # whatever ST_Buffer decides, so deriving the box from centre and radius
        # would be an independent approximation that could disagree with the
        # polygon the detector actually tests against.
        cur.execute(
            "SELECT ST_IsValid({0}) AS ok, ST_AsText({0}) AS wkt".format(geom_sql),
            geom_args + geom_args)
        checked = cur.fetchone()
        if not checked["ok"]:
            raise ValueError(
                "boundary for {!r} ({}) is not a valid polygon -- "
                "check for self-intersecting or out-of-order vertices".format(node_name, role))
        bbox = _bbox_of(checked["wkt"])

        if existing:
            cur.execute(
                """UPDATE geofences
                   SET s_node_name = %s, i_node_no = %s, s_fence_kind = %s,
                       g_boundary = {}, d_centre_lat = %s, d_centre_long = %s,
                       i_radius_m = %s, s_source = %s, s_notes = %s, b_active = 1,
                       d_min_lat = %s, d_max_lat = %s, d_min_long = %s, d_max_long = %s
                   WHERE i_fence_id = %s""".format(geom_sql),
                [node_name, node_no, kind] + geom_args
                + [c_lat, c_lng, radius, source, notes] + list(bbox)
                + [existing["i_fence_id"]],
            )
            fence_id, action = existing["i_fence_id"], "updated"
        else:
            cur.execute(
                """INSERT INTO geofences
                   (i_cnr_id, s_node_name, s_node_key, i_node_no, s_role,
                    s_fence_kind, g_boundary, d_centre_lat, d_centre_long,
                    i_radius_m, s_source, s_notes,
                    d_min_lat, d_max_lat, d_min_long, d_max_long)
                   VALUES (%s, %s, %s, %s, %s, %s, {}, %s, %s, %s, %s, %s,
                           %s, %s, %s, %s)""".format(geom_sql),
                [cnr_id, node_name, key, node_no, role, kind] + geom_args
                + [c_lat, c_lng, radius, source, notes] + list(bbox),
            )
            fence_id, action = cur.lastrowid, "created"

    return {"node_name": node_name, "role": role, "action": action,
            "i_fence_id": fence_id, "kind": kind,
            "centre": [round(c_lat, 6), round(c_lng, 6)], "radius_m": radius}


# ======================================================================
# Import formats
# ======================================================================

def _item_cnr(requested, approved, allow_item_cnr: bool) -> int:
    """Resolve a per-item cnr_id against what the caller was actually allowed.

    The API authorises ONE consignor id for the whole request
    (geofences._writable_cnr). Letting an individual feature or CSV row carry
    its own `cnr_id` walked straight past that check: a scoped consignor could
    post `body.cnr_id = 0`, pass authorisation, and then write a fence owned by
    somebody else -- silently changing every Origin Detention number that
    tenant sees.

    So a per-item override is honoured only when the caller is unscoped
    (`allow_item_cnr`, set from `not scope.active`), which is the admin bulk
    load it was meant for. A scoped caller asking for another tenant gets a
    per-item error rather than a silent write.
    """
    if requested is None:
        return approved
    requested = int(requested or 0)
    if requested == approved:
        return approved
    if allow_item_cnr:
        return requested
    raise ValueError(
        "cnr_id {} is not writable from this scope (authorised: {})".format(
            requested, approved))


def import_geojson(conn, payload, *, cnr_id=0, default_role="destination",
                   source="imported", allow_item_cnr=False) -> dict:
    """Import a GeoJSON FeatureCollection (or a single Feature).

    Each feature's properties supply the node identity:
        node_name (required; also accepted as `name`)
        role      'origin' | 'destination' | 'both'  (default: default_role)
        node_no   optional numeric node id from the upstream master

    Positions are [lng, lat] per RFC 7946 and are swapped on the way in.
    """
    if isinstance(payload, (str, bytes)):
        payload = json.loads(payload)
    feats = payload.get("features") if payload.get("type") == "FeatureCollection" else [payload]
    if not feats:
        raise ValueError("no features in payload")

    results, errors = [], []
    for i, feat in enumerate(feats):
        props = feat.get("properties") or {}
        name = props.get("node_name") or props.get("name")
        geom = feat.get("geometry") or {}
        try:
            if not name:
                raise ValueError("feature has no node_name/name property")
            if geom.get("type") not in ("Polygon", "MultiPolygon"):
                raise ValueError("geometry must be Polygon or MultiPolygon, got {!r}"
                                 .format(geom.get("type")))
            results.append(upsert_fence(
                conn, name, props.get("role") or default_role,
                ring=_ring_from_geojson(geom.get("coordinates")),
                cnr_id=_item_cnr(props.get("cnr_id"), cnr_id, allow_item_cnr),
                node_no=props.get("node_no"),
                source=source, notes=props.get("notes"),
            ))
        except Exception as e:
            errors.append({"index": i, "node_name": name, "error": str(e)})
    conn.commit()
    return {"imported": len(results), "failed": len(errors),
            "fences": results, "errors": errors}


def import_rows(conn, rows, *, cnr_id=0, source="imported",
                allow_item_cnr=False) -> dict:
    """Import plain dict rows (a parsed CSV).

    Columns: node_name, role, and EITHER wkt OR centre_lat + centre_long +
    radius_m. `wkt` must already be in "lat lng" order -- it goes straight to
    ST_GeomFromText with no swap, unlike GeoJSON.
    """
    results, errors = [], []
    for i, row in enumerate(rows):
        name = (row.get("node_name") or row.get("name") or "").strip()
        try:
            if not name:
                raise ValueError("node_name is required")
            wkt = (row.get("wkt") or "").strip()
            if wkt:
                ring = _parse_wkt_ring(wkt)
                res = upsert_fence(conn, name, row.get("role") or "destination",
                                   ring=ring,
                                   cnr_id=_item_cnr(row.get("cnr_id"), cnr_id, allow_item_cnr),
                                   node_no=row.get("node_no"), source=source,
                                   notes=row.get("notes"))
            else:
                res = upsert_fence(conn, name, row.get("role") or "destination",
                                   centre=(row["centre_lat"], row["centre_long"]),
                                   radius_m=row["radius_m"],
                                   cnr_id=_item_cnr(row.get("cnr_id"), cnr_id,
                                                    allow_item_cnr),
                                   node_no=row.get("node_no"), source=source,
                                   notes=row.get("notes"))
            results.append(res)
        except Exception as e:
            errors.append({"index": i, "node_name": name, "error": str(e)})
    conn.commit()
    return {"imported": len(results), "failed": len(errors),
            "fences": results, "errors": errors}


def _parse_wkt_ring(wkt: str) -> list:
    """Outer ring out of a POLYGON WKT string, kept in its given lat-lng order."""
    body = wkt.strip()
    if not body.upper().startswith("POLYGON"):
        raise ValueError("wkt must be a POLYGON, got {!r}".format(body[:24]))
    inner = body[body.index("((") + 2: body.index("))")]
    # A single-ring polygon has no parentheses left inside. A multi-ring one
    # does, and without this guard index("))") clips at the first ring and
    # float() later dies on a coordinate with a stray bracket -- a confusing
    # crash where a plain refusal belongs.
    if "(" in inner or ")" in inner:
        raise ValueError(
            "wkt carries more than one ring but g_boundary stores an outer "
            "ring only. Re-author the boundary without holes.")
    ring = []
    for pair in inner.split(","):
        a, b = pair.split()
        ring.append((float(a), float(b)))
    return ring


# ======================================================================
# Derive from GPS-learned anchors
# ======================================================================

def derive_from_anchors(conn, *, cnr_id=0, roles=("origin", "destination"),
                        only_missing=True) -> dict:
    """Fill the gaps with circles buffered from gps_facility_anchors.

    The anchors are the median of each trip's first ping (origin) or last ping
    (destination) grouped by node name -- see tta_hotspot_clusters.
    refresh_facility_anchors. They are good enough to place a facility to
    within a truck-park, which is good enough for a fallback fence and NOT good
    enough to trust as a boundary. Everything written here is marked
    s_source='derived' for exactly that reason, and the validate endpoint
    exists to tell you which ones are worth replacing by hand.

    Anchors that fail the trust gate (too few trips, or a spread so wide the
    "facility" is really a region) are skipped and reported, never fenced.
    """
    roles = tuple(roles or ())
    if not roles:
        # An empty list would interpolate to `IN ()`, which is a MySQL syntax
        # error surfacing as a bare 500 rather than a bad request.
        raise ValueError("roles must name at least one of 'origin' / 'destination'")

    with conn.cursor() as cur:
        cur.execute(
            """SELECT s_node_name, s_role, d_lat, d_long, i_trips, i_spread_m
               FROM gps_facility_anchors
               WHERE s_role IN ({})""".format(",".join(["%s"] * len(roles))),
            roles,
        )
        anchors = cur.fetchall()

    origins = {normalise_node(a["s_node_name"]): (float(a["d_lat"]), float(a["d_long"]))
               for a in anchors if a["s_role"] == "origin"}

    created, kept, skipped = [], [], []
    for a in anchors:
        trips = a["i_trips"] or 0
        spread = a["i_spread_m"]
        if trips < DERIVE_MIN_TRIPS or spread is None or spread > DERIVE_MAX_SPREAD_M:
            skipped.append({"node_name": a["s_node_name"], "role": a["s_role"],
                            "i_trips": trips, "i_spread_m": spread,
                            "reason": "below the anchor trust gate "
                                      "(>= {} trips, spread <= {} m)".format(
                                          DERIVE_MIN_TRIPS, DERIVE_MAX_SPREAD_M)})
            continue

        key = normalise_node(a["s_node_name"])
        if a["s_role"] == "destination" and key not in origins:
            collapsed = next(
                ((oname, _haversine_m(float(a["d_lat"]), float(a["d_long"]), olat, olng))
                 for oname, (olat, olng) in origins.items()
                 if _haversine_m(float(a["d_lat"]), float(a["d_long"]), olat, olng)
                 < DERIVE_MIN_ORIGIN_SEPARATION_M),
                None)
            if collapsed:
                skipped.append({"node_name": a["s_node_name"], "role": a["s_role"],
                                "i_trips": trips, "i_spread_m": spread,
                                "reason": "learned position is only {:.0f} m from the {} "
                                          "origin -- needs an authored fence".format(
                                              collapsed[1], collapsed[0])})
                continue
        radius = max(DERIVE_MIN_RADIUS_M, min(int(spread), DERIVE_MAX_RADIUS_M))
        try:
            res = upsert_fence(
                conn, a["s_node_name"], a["s_role"],
                centre=(a["d_lat"], a["d_long"]), radius_m=radius,
                cnr_id=cnr_id, source="derived",
                notes="derived from gps_facility_anchors: {} trips, spread {} m".format(
                    trips, spread),
                overwrite_derived_only=only_missing,
            )
        except Exception as e:
            skipped.append({"node_name": a["s_node_name"], "role": a["s_role"],
                            "reason": str(e)})
            continue
        (kept if res["action"] == "kept" else created).append(res)
    conn.commit()
    logger.info("Derived fences: %d written, %d kept (authored), %d skipped",
                len(created), len(kept), len(skipped))
    return {"written": len(created), "kept_authored": len(kept),
            "skipped": len(skipped), "fences": created, "skipped_detail": skipped}


# ======================================================================
# Validation -- how you tell a good fence from a bad one
# ======================================================================

def validate_fence(conn, fence_id: int, limit_trips: int = 200) -> dict:
    """Evidence that a fence is drawn in the right place.

    A wrong polygon does not fail loudly. It returns a confident wrong number:
    every ping reads "outside", Origin Detention reads zero, and nothing
    anywhere raises. So before a fence is trusted, check it against the trips
    that still have pings and against the named places we already know the
    coordinates of.

    Returns, for trips whose origin or destination is this node:
      trips_with_pings   how much evidence there is at all
      trips_any_inside   trips with at least one ping inside. A fence in the
                         wrong place shows a low number here.
      pings_inside_pct   share of this node's trips' pings falling inside
      waypoints_inside   named places from tta_waypoints that land inside --
                         the human-readable proof. For a plant you expect to
                         recognise gates, weighbridges and yards in this list.
    """
    with conn.cursor() as cur:
        cur.execute(
            """SELECT i_fence_id, s_node_name, s_node_key, s_role, s_fence_kind,
                      s_source, i_radius_m, d_centre_lat, d_centre_long, b_active
               FROM geofences WHERE i_fence_id = %s""",
            (fence_id,),
        )
        fence = cur.fetchone()
        if not fence:
            return {}

        role_cols = {"origin": "s_org_node_name", "destination": "s_dest_node_name"}
        cols = ([role_cols[fence["s_role"]]] if fence["s_role"] in role_cols
                else list(role_cols.values()))
        where = " OR ".join("UPPER(TRIM(t.{})) = %s".format(c) for c in cols)
        args = [fence["s_node_key"]] * len(cols)

        # EXISTS against the ping table, not tta_trips.i_gps_ping_count: that
        # counter records how many pings a trip EVER had, and 5,606 trips carry
        # a non-zero count with nothing left behind it. Validating against
        # trips whose pings were purged would report "0% inside" for a
        # perfectly good fence.
        cur.execute(
            """SELECT t.i_trip_no FROM tta_trips t
               WHERE ({}) AND EXISTS (
                   SELECT 1 FROM tta_trip_gps g WHERE g.i_trip_no = t.i_trip_no)
               ORDER BY t.dt_trip_start DESC LIMIT %s""".format(where),
            args + [limit_trips],
        )
        trip_nos = [r["i_trip_no"] for r in cur.fetchall()]

        stats = {"trips_matched": len(trip_nos), "trips_with_pings": 0,
                 "trips_any_inside": 0, "pings_total": 0, "pings_inside": 0}
        if trip_nos:
            ph = ",".join(["%s"] * len(trip_nos))
            cur.execute(
                """SELECT g.i_trip_no,
                          COUNT(*) AS pings,
                          SUM(ST_Contains(f.g_boundary,
                                ST_GeomFromText(CONCAT('POINT(', g.d_lat, ' ', g.d_long, ')'),
                                                4326))) AS inside
                   FROM tta_trip_gps g
                   JOIN geofences f ON f.i_fence_id = %s
                   WHERE g.i_trip_no IN ({})
                   GROUP BY g.i_trip_no""".format(ph),
                [fence_id] + trip_nos,
            )
            for r in cur.fetchall():
                stats["trips_with_pings"] += 1
                stats["pings_total"] += int(r["pings"])
                inside = int(r["inside"] or 0)
                stats["pings_inside"] += inside
                if inside:
                    stats["trips_any_inside"] += 1

        cur.execute(
            """SELECT w.s_wpnt, w.d_lat, w.d_long
               FROM tta_waypoints w
               JOIN geofences f ON f.i_fence_id = %s
               WHERE w.d_lat IS NOT NULL
                 AND ST_Contains(f.g_boundary,
                       ST_GeomFromText(CONCAT('POINT(', w.d_lat, ' ', w.d_long, ')'), 4326))
               ORDER BY w.s_wpnt LIMIT 60""",
            (fence_id,),
        )
        waypoints = cur.fetchall()

    pct = (100.0 * stats["pings_inside"] / stats["pings_total"]) if stats["pings_total"] else None
    return {
        "fence": fence,
        **stats,
        "pings_inside_pct": round(pct, 2) if pct is not None else None,
        "waypoints_inside_count": len(waypoints),
        "waypoints_inside": [w["s_wpnt"] for w in waypoints],
        "note": ("trips_any_inside well below trips_with_pings, or a waypoint list that "
                 "does not look like this facility, means the boundary is in the wrong "
                 "place. No KPI built on this fence is trustworthy until it is."),
    }
