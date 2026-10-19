"""
Geofence master API.

    GET    /api/v1/geofences                  -> list fences
    POST   /api/v1/geofences                  -> author/replace one
    GET    /api/v1/geofences/{id}             -> one fence, with its boundary
    DELETE /api/v1/geofences/{id}             -> DEACTIVATE (never deletes)
    POST   /api/v1/geofences/import           -> GeoJSON FeatureCollection or CSV rows
    POST   /api/v1/geofences/derive           -> fill gaps from GPS-learned anchors
    GET    /api/v1/geofences/{id}/validate    -> evidence the boundary is right
    POST   /api/v1/geofences/recompute        -> re-derive trip metrics for trips
                                                 that still have pings

WHY VALIDATE MATTERS MORE THAN IT LOOKS
---------------------------------------
A fence in the wrong place does not fail. It returns a confident wrong number:
every ping reads "outside", Origin Detention reports 0 across the fleet, and
nothing raises anywhere. The validate endpoint is the only thing standing
between a mis-drawn boundary and a dashboard full of plausible zeroes, so it
should be run on every fence before any KPI built on it is published.

DELETE DEACTIVATES
------------------
tta_trip_fence_visits references fences by id without a foreign key, precisely
so that correcting a boundary does not erase the crossing history that
justified the correction. Deleting the row would leave those visits pointing at
nothing, so DELETE sets b_active = 0 and the id stays resolvable.

SCOPING
-------
A fence is either shared (i_cnr_id = 0) or a single consignor's, following the
summary-table convention in backend/app/core/consignor.py. A scoped caller sees
its own fences plus the shared ones, since a shared fence is the fallback its
own trips will actually be measured against; it can only WRITE its own.
"""

import logging

from fastapi import APIRouter, Body, Depends, HTTPException, Query

from backend.app.core.consignor import ConsignorScope, consignor_scope
from backend.app.core.database import get_db
from backend.app.schemas.geofence import DeriveIn, FenceIn, ImportIn

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/geofences", tags=["Geofences"])

VALIDATE_NOTE = (
    "A fence in the wrong place returns zeroes, not errors. Check "
    "trips_any_inside against trips_with_pings, and check that "
    "waypoints_inside reads like this facility, before trusting any KPI "
    "derived from it."
)


def _writable_cnr(scope: ConsignorScope, requested: int) -> int:
    """A scoped caller may only write its own fences."""
    if not scope.active:
        return int(requested or 0)
    if requested not in (0, scope.id):
        raise HTTPException(403, f"consignor {scope.id} cannot write fences for {requested}")
    return scope.id


# ----------------------------------------------------------------------
# Reads
# ----------------------------------------------------------------------

@router.get("")
def list_fences(
    role: str | None = Query(None, pattern="^(origin|destination|both)$"),
    source: str | None = Query(None, pattern="^(authored|imported|derived)$"),
    include_inactive: bool = False,
    q: str | None = Query(None, description="node name substring"),
    limit: int = Query(200, ge=1, le=1000),
    scope: ConsignorScope = Depends(consignor_scope),
    conn=Depends(get_db),
):
    # Unscoped means EVERY fence, the way core/consignor.base_clause does it.
    # Binding 0 here collapsed the predicate to `(i_cnr_id = 0 OR i_cnr_id = 0)`,
    # so an admin saw only shared fences -- hiding exactly the per-tenant rows
    # this listing exists to audit.
    where, args = [], []
    if scope.active:
        where.append("(i_cnr_id = %s OR i_cnr_id = 0)")
        args.append(scope.id)
    if not include_inactive:
        where.append("b_active = 1")
    if role:
        where.append("s_role = %s")
        args.append(role)
    if source:
        where.append("s_source = %s")
        args.append(source)
    if q:
        where.append("s_node_key LIKE %s")
        args.append(f"%{q.strip().upper()}%")

    clause = " AND ".join(where) if where else "1 = 1"
    scope_clause, scope_args = (("(i_cnr_id = %s OR i_cnr_id = 0)", [scope.id])
                                if scope.active else ("1 = 1", []))
    with conn.cursor() as cur:
        cur.execute(
            """SELECT i_fence_id, i_cnr_id, s_node_name, s_role, s_fence_kind, s_source,
                      d_centre_lat, d_centre_long, i_radius_m, b_active, s_notes,
                      dt_modified
               FROM geofences
               WHERE {}
               ORDER BY s_role, s_node_key
               LIMIT %s""".format(clause),
            args + [limit],
        )
        rows = cur.fetchall()
        cur.execute(
            """SELECT s_source, COUNT(*) AS n FROM geofences
               WHERE {} AND b_active = 1
               GROUP BY s_source""".format(scope_clause),
            scope_args,
        )
        by_source = {r["s_source"]: r["n"] for r in cur.fetchall()}

    return {"fences": rows, "count": len(rows), "active_by_source": by_source,
            "note": VALIDATE_NOTE}


@router.get("/kpis")
def fence_kpis_ep(date_from: str = "", date_to: str = "", trip_scope: str = "",
                  scope: ConsignorScope = Depends(consignor_scope), conn=Depends(get_db)):
    """The geofence KPI block, with the coverage that qualifies every value.

    Deliberately NOT folded into the analytics board: these metrics exist only
    for trips whose node has an authored fence and whose GPS survived the
    retention window. Presented next to the fleet-wide tiles they would read as
    fleet facts. Each value is drillable as `fence.<key>`.
    """
    from backend.app.services.geofence import fence_kpis

    from backend.app.core.sql import resolve_trip_scope
    one_scope = resolve_trip_scope(trip_scope)   # ZONAL default, one feed only
    res = fence_kpis(conn, cnr_id=scope.id if scope.active else None,
                     date_from=date_from, date_to=date_to, trip_scope=one_scope)
    res["drill_prefix"] = "fence."
    return res


@router.get("/{fence_id}")
def get_fence(fence_id: int, scope: ConsignorScope = Depends(consignor_scope),
              conn=Depends(get_db)):
    with conn.cursor() as cur:
        cur.execute(
            """SELECT i_fence_id, i_cnr_id, s_node_name, s_node_key, s_role, s_fence_kind,
                      s_source, d_centre_lat, d_centre_long, i_radius_m,
                      d_min_lat, d_max_lat, d_min_long, d_max_long,
                      b_active, s_notes, dt_created, dt_modified,
                      ST_AsText(g_boundary) AS boundary_wkt,
                      ST_NumPoints(ST_ExteriorRing(g_boundary)) AS boundary_points
               FROM geofences WHERE i_fence_id = %s""",
            (fence_id,),
        )
        row = cur.fetchone()
    if not row:
        raise HTTPException(404, f"geofence {fence_id} not found")
    if scope.active and row["i_cnr_id"] not in (0, scope.id):
        raise HTTPException(404, f"geofence {fence_id} not found")
    # The WKT is "lat lng", the same order it was authored in. Say so, because
    # a consumer that assumes GeoJSON order will plot it in the wrong ocean.
    row["boundary_axis_order"] = "lat lng"
    return row


@router.get("/{fence_id}/validate")
def validate_fence_ep(
    fence_id: int,
    limit_trips: int = Query(200, ge=1, le=2000),
    scope: ConsignorScope = Depends(consignor_scope),
    conn=Depends(get_db),
):
    """Evidence that this boundary is drawn where the trucks actually go."""
    from backend.app.services.geofence_import import validate_fence

    get_fence(fence_id, scope, conn)      # reuse the 404 + scope check
    res = validate_fence(conn, fence_id, limit_trips=limit_trips)
    if not res:
        raise HTTPException(404, f"geofence {fence_id} not found")
    return res


# ----------------------------------------------------------------------
# Writes
# ----------------------------------------------------------------------

@router.post("")
def upsert_fence_ep(body: FenceIn, scope: ConsignorScope = Depends(consignor_scope),
                    conn=Depends(get_db)):
    from backend.app.services.geofence_import import upsert_fence

    try:
        res = upsert_fence(
            conn, body.node_name, body.role,
            ring=[(a, b) for a, b in body.ring] if body.ring else None,
            centre=((body.centre_lat, body.centre_long)
                    if body.centre_lat is not None else None),
            radius_m=body.radius_m,
            cnr_id=_writable_cnr(scope, body.cnr_id),
            node_no=body.node_no, source="authored", notes=body.notes,
        )
    except ValueError as e:
        raise HTTPException(400, str(e))
    conn.commit()
    res["next"] = f"GET /api/v1/geofences/{res['i_fence_id']}/validate"
    return res


@router.post("/import")
def import_fences_ep(body: ImportIn, scope: ConsignorScope = Depends(consignor_scope),
                     conn=Depends(get_db)):
    """Import boundaries that are already defined upstream.

    GeoJSON positions are [lng, lat] and are swapped on the way in. CSV `wkt`
    is taken as-is and must already be "lat lng" -- the same order the database
    stores and the GET endpoint returns.
    """
    from backend.app.services.geofence_import import import_geojson, import_rows

    cnr_id = _writable_cnr(scope, body.cnr_id)
    # A per-item cnr_id is an admin bulk-load feature. Honouring it for a
    # scoped caller would walk straight past the check above.
    allow_item_cnr = not scope.active
    try:
        if body.geojson:
            return import_geojson(conn, body.geojson, cnr_id=cnr_id,
                                  default_role=body.default_role,
                                  allow_item_cnr=allow_item_cnr)
        return import_rows(conn, body.rows, cnr_id=cnr_id,
                           allow_item_cnr=allow_item_cnr)
    except ValueError as e:
        raise HTTPException(400, str(e))


@router.post("/derive")
def derive_fences_ep(body: DeriveIn = Body(default=DeriveIn()),
                     scope: ConsignorScope = Depends(consignor_scope),
                     conn=Depends(get_db)):
    """Fill the gaps with circles buffered from GPS-learned anchors.

    A fallback, not a source of truth: the anchors are medians of first/last
    pings, and truncated trails can collapse a destination onto the origin.
    Anything this refuses is reported in `skipped_detail` -- that list is the
    queue of nodes that need a real boundary imported.
    """
    from backend.app.services.geofence_import import derive_from_anchors

    try:
        res = derive_from_anchors(conn, cnr_id=_writable_cnr(scope, body.cnr_id),
                                  roles=tuple(body.roles))
    except ValueError as e:
        raise HTTPException(400, str(e))
    res["note"] = ("Derived fences are marked s_source='derived' and are never "
                   "preferred over an authored one. Validate each before use.")
    return res


@router.delete("/{fence_id}")
def deactivate_fence_ep(fence_id: int, scope: ConsignorScope = Depends(consignor_scope),
                        conn=Depends(get_db)):
    """Deactivate, never delete -- crossing history references this id."""
    fence = get_fence(fence_id, scope, conn)
    if scope.active and fence["i_cnr_id"] != scope.id:
        raise HTTPException(403, "cannot deactivate a shared fence from a consignor scope")
    with conn.cursor() as cur:
        cur.execute("UPDATE geofences SET b_active = 0 WHERE i_fence_id = %s", (fence_id,))
    conn.commit()
    return {"i_fence_id": fence_id, "b_active": 0,
            "note": "deactivated; existing tta_trip_fence_visits rows are kept"}


@router.post("/recompute")
def recompute_ep(
    limit: int = Query(500, ge=1, le=5000),
    force: bool = Query(False, description="also recompute trips that already "
                                           "have metrics (after a fence correction)"),
    scope: ConsignorScope = Depends(consignor_scope),
    conn=Depends(get_db),
):
    """Re-derive fence metrics for trips whose pings are still present.

    By default this processes only trips that have NO metrics row yet -- the
    exact set the purge guard is holding back, and the set db_maintenance's
    warning tells operators to run this for. Without that filter the query
    returned the same lowest trip numbers on every call, so a backlog larger
    than `limit` could never drain no matter how many times it was run and
    `trips_blocked_from_purge` would never fall. Mirrors
    scripts/backfill_fence_metrics._pending_trips.

    `force` recomputes trips that already have metrics, which is what a fence
    correction needs.

    Only trips that still have GPS can be recomputed at all. Pings are purged
    after GPS_RETENTION_DAYS, so this repairs recent work but never recovers
    history -- which is why the metrics are derived during the sync.
    """
    from backend.app.services.geofence import derive_fence_metrics

    where, args = [], []
    if scope.active:
        where.append("t.i_cnr_id = %s")
        args.append(scope.id)
    if not force:
        where.append("""NOT EXISTS (SELECT 1 FROM tta_trip_fence_metrics fm
                                    WHERE fm.i_trip_no = g.i_trip_no)""")
    clause = (" AND " + " AND ".join(where)) if where else ""

    # Ordering is what makes repeated calls DRAIN rather than loop.
    #
    # Without the pending filter (force=true) an ascending trip-number order
    # returns the identical lowest-N rows on every call, so trips past the
    # first page never receive a corrected boundary and `remaining` never
    # falls -- the exact non-draining bug the default path was fixed for.
    # Oldest-derived-first fixes it: dt_computed updates on write, so a
    # recomputed trip moves to the back of the queue.
    with conn.cursor() as cur:
        cur.execute(
            """SELECT DISTINCT g.i_trip_no, fm.dt_computed
               FROM tta_trip_gps g
               JOIN tta_trips t ON t.i_trip_no = g.i_trip_no
               LEFT JOIN tta_trip_fence_metrics fm ON fm.i_trip_no = g.i_trip_no
               WHERE 1 = 1 {}
               ORDER BY fm.dt_computed IS NULL DESC, fm.dt_computed ASC, g.i_trip_no
               LIMIT %s""".format(clause),
            args + [limit],
        )
        trip_nos = [r["i_trip_no"] for r in cur.fetchall()]
        cur.execute(
            """SELECT COUNT(DISTINCT g.i_trip_no) AS c
               FROM tta_trip_gps g
               JOIN tta_trips t ON t.i_trip_no = g.i_trip_no
               WHERE 1 = 1 {}""".format(clause),
            args,
        )
        remaining = cur.fetchone()["c"]

    if not trip_nos:
        return {"processed": 0, "by_status": {}, "remaining": 0,
                "note": ("nothing pending -- every trip with surviving pings already "
                         "has metrics. Pass force=true to recompute after a fence "
                         "correction.") if not force else
                        "no trips with surviving GPS pings in this scope"}
    res = derive_fence_metrics(conn, trip_nos)
    if force:
        # On the force path every eligible trip stays eligible, so `remaining`
        # is a queue depth, not a countdown. Report progress as a pass instead
        # of implying the number will reach zero.
        res["remaining"] = max(remaining - len(trip_nos), 0)
        res["note"] = ("force=true recomputes oldest-derived first, so repeated calls "
                       "walk the whole set. Trips whose pings were purged keep their "
                       "existing metrics (status 'kept') rather than being nulled.")
    else:
        res["remaining"] = max(remaining - res["processed"], 0)
        res["note"] = ("Only trips with surviving pings can be recomputed; purged trips are "
                       "permanently unrecoverable. Call again while `remaining` is above 0.")
    return res
