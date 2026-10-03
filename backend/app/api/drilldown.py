"""Drill-down API — the rows behind any KPI.

Two routes serve every drillable KPI in the product:

    GET /api/v1/drilldown/catalog       what is drillable, and how to render it
    GET /api/v1/drilldown/{kpi_key}     the rows behind one KPI

The catalog is the point: a client reads it once and can then offer a
drill-down for every KPI without hardcoding a single metric name, because each
entry ships its own columns, row-link template and filter whitelist. That is
what lets a second dashboard reuse these drill-downs — see docs/DRILLDOWN_API.md.

Filtering, tenancy and the date-window contract are all inherited rather than
reinvented: `dashboard_filters` is the same dependency the TTA KPI endpoints
use, so a drill is always computed over exactly the set its KPI was.
"""
import csv
import io
import logging

from fastapi import APIRouter, Depends, HTTPException, Query, Response

from backend.app.api.tta_dashboard import dashboard_filters
from backend.app.core.cache import cache_get_or_set, make_key
from backend.app.core.consignor import ConsignorScope, consignor_scope
from backend.app.core.database import get_db
from backend.app.schemas.drilldown import DrillCatalog, DrillResponse
from backend.app.services import drilldown as svc
from backend.app.services import drilldown_catalog as cat

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/drilldown", tags=["Drill-down"])

DRILL_TTL = 120  # seconds; long enough to absorb repeat clicks, short enough to stay live

# Waypoint-registry style KPIs have no consignor dimension, so a scoped caller
# must get an explicit "not available" rather than a silent empty table.
_SCOPED_UNAVAILABLE = ("This KPI is computed from a fleet-wide table that carries no "
                       "consignor dimension, so it cannot be shown for a single "
                       "consignor. Remove the consignor scope to view it.")


@router.get("/catalog", response_model=DrillCatalog)
def drill_catalog(surface: str = "", source: str = ""):
    """Every drillable KPI, with the columns, row-link and filters it supports.

    Optionally narrow by `surface` (analytics | fleet | trip | network) or
    `source` (tta | fleet). Read this once and render any drill-down generically.
    """
    return {"kpis": cat.catalog_payload(surface, source)}


# response_model stays None because this route can also return a CSV Response,
# but the JSON shape is still declared so external consumers get the real
# contract in OpenAPI rather than an untyped blob.
@router.get(
    "/{kpi_key}",
    response_model=None,
    responses={
        200: {
            "model": DrillResponse,
            "content": {"application/json": {}, "text/csv": {}},
            "description": "The rows behind this KPI (CSV when format=csv).",
        },
        400: {"description": "Ambiguous key, bad sort column, or a client-served KPI."},
        404: {"description": "Unknown KPI key — see GET /drilldown/catalog."},
    },
)
def drill(
    kpi_key: str,
    mode: str = Query("exceptions", pattern="^(exceptions|all)$"),
    limit: int = Query(svc.DEFAULT_LIMIT, ge=1, le=svc.MAX_LIMIT),
    offset: int = Query(0, ge=0),
    sort: str = "",
    order: str = Query("", pattern="^(asc|desc)?$"),
    subject_type: str = "",
    subject_id: str = "",
    # The Trips board filters by free text + lifecycle status rather than the
    # analytics filter bar; its specs advertise these in `filters`.
    search: str = "",
    status: str = "",
    format: str = Query("json", pattern="^(json|csv)$"),
    f: dict = Depends(dashboard_filters),
    scope: ConsignorScope = Depends(consignor_scope),
    conn=Depends(get_db),
):
    """Rows behind one KPI.

    `kpi_key` is the canonical `surface.field` key from the catalog
    (`analytics.otd_pct`), or a bare field name when unambiguous (`otd_pct`).

    - `mode=exceptions` (default) returns only the rows that hurt the KPI —
      late trips, longest detentions, worst GPS coverage — worst first.
      `mode=all` returns the KPI's whole denominator.
    - `total` is always the unmasked denominator, so `matched / total` is the
      KPI's failing share and the caller can reconcile against the tile.
    - `subject_type` / `subject_id` scope to one entity (driver, vehicle,
      transporter, consignee, destination) for entity-detail pages.
    - `format=csv` returns the same rows as a download.
    """
    spec = cat.resolve_key(kpi_key)
    if spec is None:
        options = cat.ambiguous(kpi_key)
        if options:
            raise HTTPException(400, f"'{kpi_key}' is ambiguous — use one of {options}")
        raise HTTPException(404, f"Unknown KPI '{kpi_key}'. See GET /api/v1/drilldown/catalog")

    if spec.served != "api":
        raise HTTPException(
            400, f"'{spec.key}' is served from data the caller already holds "
                 f"(row_type={spec.row_type}); it has no API row source.")

    # Whitelist the sort key against this KPI's own columns — never interpolate
    # a client string into ORDER BY.
    if sort and sort not in {c["key"] for c in spec.columns}:
        raise HTTPException(400, f"sort must be one of {[c['key'] for c in spec.columns]}")

    # Event drills describe one trip's (or waypoint's) own records, so they are
    # meaningless without a subject. Say so plainly instead of 500-ing.
    if spec.row_type == "event" and subject_id in (None, ""):
        want = spec.subject or "trip"
        raise HTTPException(
            400, f"'{spec.key}' needs a subject — add "
                 f"?subject_type={want}&subject_id=<{want}_id>")

    if scope.active and not spec.scoped_available:
        payload = _envelope(spec, mode, sort, order,
                            {"total": 0, "matched": 0, "returned": 0, "rows": []},
                            limit, offset, note=_SCOPED_UNAVAILABLE)
        return payload if format == "json" else _csv(spec, payload)

    f = {**f, "search": search, "status": status}
    key = make_key("drilldown", spec.key, mode, limit, offset, sort, order,
                   subject_type, subject_id, scope.summary_id,
                   *(f"{k}={v}" for k, v in sorted(f.items())))
    try:
        result = cache_get_or_set(
            key,
            lambda: svc.run(conn, spec, scope, f, mode=mode, limit=limit, offset=offset,
                            sort=sort or None, order=order or None,
                            subject_type=subject_type, subject_id=subject_id or None),
            DRILL_TTL,
        )
    except ValueError as e:
        # Every event dataset int()s subject_id. The route validates only that
        # it is non-empty, so `?subject_id=abc` reached a bare int() and came
        # back as a 500 with a traceback for a plainly malformed request.
        raise HTTPException(422, f"invalid subject_id {subject_id!r}: {e}")

    note = None
    if result["matched"] > svc.MAX_LIMIT and offset + limit >= svc.MAX_LIMIT:
        note = (f"Showing the top {svc.MAX_LIMIT} rows by {sort or spec.sort}. "
                f"Narrow the filters to see the rest.")

    payload = _envelope(spec, mode, sort, order, result, limit, offset, note=note)
    return payload if format == "json" else _csv(spec, payload)


def _envelope(spec, mode, sort, order, result, limit, offset, note=None) -> dict:
    """Assemble the public response. Shape is the contract — see schemas/drilldown.py."""
    # A KPI with no failing subset is always in "all" mode, whatever the caller
    # asked for. Resolve that first: the label must follow the mode we actually
    # served, or every such KPI answers with `exception_label: null` and the
    # client has no heading to show.
    effective_mode = mode if spec.has_exceptions else "all"
    return {
        "kpi_key": spec.key,
        "title": spec.title,
        "mode": effective_mode,
        "row_type": spec.row_type,
        "total": result["total"],
        "matched": result["matched"],
        "returned": result["returned"],
        "limit": limit,
        "offset": offset,
        "sort": sort or spec.sort,
        "order": order or spec.order,
        "columns": list(spec.columns),
        "row_link": spec.row_link,
        "exception_label": spec.exception_label if effective_mode == "exceptions" else spec.all_label,
        "rows": result["rows"],
        "note": note,
    }


def _csv(spec, payload: dict) -> Response:
    """Same rows, as a download — for consumers with no CSV helper of their own.
    Uses the catalog's labels as headers so the file reads like the table."""
    buf = io.StringIO()
    cols = payload["columns"]
    w = csv.writer(buf, lineterminator="\n")
    w.writerow([c["label"] for c in cols])
    for row in payload["rows"]:
        w.writerow(["" if row.get(c["key"]) is None else row[c["key"]] for c in cols])
    filename = f"{spec.key.replace('.', '-')}-{payload['mode']}.csv"
    return Response(
        content=buf.getvalue(),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )
