"""Consignor directory + analytics.

Backs the multi-consignor selector, validates route-based scoping, and serves
the Consignors analytics module (overview + per-consignor drill-down).
"""
from fastapi import APIRouter, Depends, HTTPException

from backend.app.core.database import get_db
from backend.app.core.consignor import ConsignorScope, consignor_scope
from backend.app.core.sql import TRIP_SCOPE_NOTE, date_frags, trip_scope_param, trips_from
from backend.app.services import partner_insights as svc

router = APIRouter(prefix="/consignors", tags=["Consignors"])

_WINDOW_NOTE = "Optional date_from/date_to (YYYY-MM-DD) keep trips departing in that window. "


@router.get("", description=(
    "All consignors with trip counts (drives the consignor switcher); consignors with no "
    "trips in scope/window show 0. " + _WINDOW_NOTE + TRIP_SCOPE_NOTE))
def list_consignors(date_from: str = "", date_to: str = "",
                    trip_scope: str = Depends(trip_scope_param), conn=Depends(get_db)):
    # window goes in the ON clause so every consignor stays listed
    frags = date_frags("t.trip_start", date_from, date_to)
    on = "".join(f" AND {c}" for c, _ in frags)
    with conn.cursor() as cur:
        cur.execute(
            f"""
            SELECT c.i_cnr_id  AS id,
                   c.s_cnr_name AS name,
                   COUNT(DISTINCT t.trip_key) AS trip_count, COUNT(t.id) AS delivery_count
            FROM consignors c
            LEFT JOIN {trips_from(trip_scope)} t ON t.cnr_id = c.i_cnr_id{on}
            GROUP BY c.i_cnr_id, c.s_cnr_name
            ORDER BY trip_count DESC, name
            """,
            [x for _, p in frags for x in p],
        )
        rows = cur.fetchall()
    return {"data": rows, "total": len(rows)}


@router.get("/overview", description=(
    "Per-consignor KPI table for the Consignors analytics page. " + _WINDOW_NOTE + TRIP_SCOPE_NOTE))
def consignors_overview(date_from: str = "", date_to: str = "",
                        trip_scope: str = Depends(trip_scope_param),
                        scope: ConsignorScope = Depends(consignor_scope), conn=Depends(get_db)):
    return svc.list_consignors(conn, scope, date_from, date_to, trip_scope)


@router.get("/{consignor_id}/detail", description=(
    "One consignor's full profile: KPIs, top consignees/routes/vehicles/drivers, delivery "
    "split, monthly trend and recent trips; window and scope apply to every part. "
    + _WINDOW_NOTE + TRIP_SCOPE_NOTE))
def consignor_detail(consignor_id: int, date_from: str = "", date_to: str = "",
                     trip_scope: str = Depends(trip_scope_param),
                     scope: ConsignorScope = Depends(consignor_scope), conn=Depends(get_db)):
    return svc.consignor_detail(conn, consignor_id, scope, date_from, date_to, trip_scope)


@router.get("/{consignor_id}")
def get_consignor(consignor_id: int, conn=Depends(get_db)):
    """Single consignor (used to validate a route-supplied consignor id)."""
    with conn.cursor() as cur:
        cur.execute(
            "SELECT i_cnr_id AS id, s_cnr_name AS name FROM consignors WHERE i_cnr_id = %s",
            (consignor_id,),
        )
        row = cur.fetchone()
    if not row:
        raise HTTPException(404, f"Consignor {consignor_id} not found")
    return row
