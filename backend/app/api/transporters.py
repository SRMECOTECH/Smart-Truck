"""Transporter (carrier) analytics — scored league table + per-carrier profile.

Shares the TTA dashboard filter dependency (date window, dimension filters and
the active consignor scope), so the same URL params work here as on /analytics.
"""
from fastapi import APIRouter, Depends

from backend.app.api.tta_dashboard import dashboard_filters
from backend.app.core.database import get_db
from backend.app.services import transporter_insights as svc

router = APIRouter(prefix="/transporters", tags=["Transporters"])


@router.get("")
def list_transporters(search: str = "", min_trips: int = svc.DEFAULT_MIN_TRIPS,
                      f: dict = Depends(dashboard_filters), conn=Depends(get_db)):
    """Every carrier with KPIs, composite score, grade and rank, plus the
    fleet-wide benchmark medians used to judge them."""
    return svc.list_transporters(conn, f, search, min_trips)


@router.get("/{name:path}")
def transporter_detail(name: str, min_trips: int = svc.DEFAULT_MIN_TRIPS,
                       f: dict = Depends(dashboard_filters), conn=Depends(get_db)):
    """One carrier's full profile: KPIs vs fleet median, auto-generated
    insights, monthly trend, lanes, vehicles, drivers, fleet/delivery mix,
    transit spread, departure rhythm, worst delays and recent trips."""
    return svc.transporter_detail(conn, name, f, min_trips)
