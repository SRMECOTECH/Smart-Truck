"""Transporter (carrier) analytics — scored league table + per-carrier profile.

Shares the TTA dashboard filter dependency (date window, dimension filters and
the active consignor scope), so the same URL params work here as on /analytics.
"""
from fastapi import APIRouter, Depends, Query

from backend.app.api.tta_dashboard import dashboard_filters
from backend.app.core.database import get_db
from backend.app.services import transporter_insights as svc

router = APIRouter(prefix="/transporters", tags=["Transporters"])


@router.get("")
def list_transporters(search: str = "", min_trips: int = svc.DEFAULT_MIN_TRIPS,
                      sort_by: str | None = None,
                      sort_order: str = Query("desc", pattern="^(asc|desc)$"),
                      f: dict = Depends(dashboard_filters), conn=Depends(get_db)):
    """Every carrier with KPIs, composite score, grade and rank, plus the
    fleet-wide benchmark medians used to judge them."""
    return svc.list_transporters(conn, f, search, min_trips, sort_by, sort_order)


# NOTE: must stay above the /{name:path} route below, which would otherwise
# swallow "analytics" / "compare" as a transporter name.
@router.get("/compare")
def compare_transporters(
    names: str = Query("", description="||-separated carrier names (2–4)"),
    granularity: str = Query("M", pattern="^[DWM]$"),
    min_trips: int = svc.DEFAULT_MIN_TRIPS,
    f: dict = Depends(dashboard_filters), conn=Depends(get_db),
):
    """Head-to-head benchmark of 2–4 hand-picked carriers: KPIs, insights,
    trends on a shared period grid, transit/detention spread, fleet & outcome
    mix, and the lanes they both actually run.

    Names are ||-separated (not comma) because carrier names contain commas.
    """
    return svc.compare_transporters(
        conn, [n for n in names.split("||") if n.strip()], f, min_trips, granularity)


@router.get("/analytics/overview")
def transporter_analytics(top: int = 8, granularity: str = Query("M", pattern="^[DWM]$"),
                          min_trips: int = svc.DEFAULT_MIN_TRIPS,
                          lane_limit: int = Query(15, ge=1, le=1000),
                          f: dict = Depends(dashboard_filters), conn=Depends(get_db)):
    """Cross-carrier comparison: volume/OTD/transit trends for the top carriers,
    OTD consistency heatmap, transit + detention spread, fleet/outcome mix,
    period-over-period movers and single-carrier lane exposure."""
    return svc.overview_analytics(conn, f, min(max(top, 2), 20), granularity, min_trips, lane_limit)


@router.get("/{name:path}")
def transporter_detail(name: str, min_trips: int = svc.DEFAULT_MIN_TRIPS,
                       f: dict = Depends(dashboard_filters), conn=Depends(get_db)):
    """One carrier's full profile: KPIs vs fleet median, auto-generated
    insights, monthly trend, lanes, vehicles, drivers, fleet/delivery mix,
    transit spread, departure rhythm, worst delays and recent trips."""
    return svc.transporter_detail(conn, name, f, min_trips)
