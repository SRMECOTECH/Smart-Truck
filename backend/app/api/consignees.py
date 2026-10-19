"""Consignee (receiver) analytics — trips.customer_id -> customers.cne_name.

Replaces the old ML-forecaster-backed "Clients" module with analytics derived
directly from real trip data. Honours the active consignor scope.
"""
from fastapi import APIRouter, Depends

from backend.app.core.database import get_db
from backend.app.core.consignor import ConsignorScope, consignor_scope
from backend.app.core.sql import TRIP_SCOPE_NOTE, trip_scope_param
from backend.app.services import partner_insights as svc

router = APIRouter(prefix="/consignees", tags=["Consignees"])


@router.get("", description=(
    "All consignees with headline KPIs (trips, distance, OTD%, speed). All-time by default; "
    "with date_from/date_to (YYYY-MM-DD) only trips departing in that window. " + TRIP_SCOPE_NOTE))
def list_consignees(search: str = "", date_from: str = "", date_to: str = "",
                    trip_scope: str = Depends(trip_scope_param),
                    scope: ConsignorScope = Depends(consignor_scope), conn=Depends(get_db)):
    return svc.list_consignees(conn, scope, search, date_from, date_to, trip_scope)


@router.get("/{name:path}", description=(
    "One consignee's full profile: KPIs, top routes/vehicles/drivers, delivery split, monthly "
    "trend and recent trips. All-time by default; with date_from/date_to (YYYY-MM-DD) only "
    "trips departing in that window. " + TRIP_SCOPE_NOTE))
def consignee_detail(name: str, date_from: str = "", date_to: str = "",
                     trip_scope: str = Depends(trip_scope_param),
                     scope: ConsignorScope = Depends(consignor_scope), conn=Depends(get_db)):
    return svc.consignee_detail(conn, name, scope, date_from, date_to, trip_scope)
