"""Operations KPIs API (/api/v1/ops/*). Same filters as /tta/dashboard: consignor_id,
trip_scope (one feed), date_from/date_to on the departure date. See services/ops_kpis.py."""
from fastapi import APIRouter, Depends, Query

from backend.app.api.tta_dashboard import dashboard_filters
from backend.app.core.database import get_db
from backend.app.services import ops_kpis as svc

router = APIRouter(prefix="/ops", tags=["Operations KPIs"])
FILTERS = " Filters: consignor_id, trip_scope (ZONAL default or LOCAL), date_from/date_to on the departure date."


@router.get("/cycle-split", description=(
    "Share of the trip cycle by stage over closed (unloaded) trips: booking to dispatch (plant vivo), "
    "held near the origin after gate-out (geofence; shown when 80%+ of trips have it), driving, "
    "stoppage, unloading wait. outcome = all | on_time | late." + FILTERS))
def cycle_split(outcome: str = Query("all", pattern="^(all|on_time|late)$"),
                f: dict = Depends(dashboard_filters), conn=Depends(get_db)):
    return svc.cycle_split(conn, f, outcome)


@router.get("/route-performance", description=(
    "Lanes with 5+ completed trips in the 7 days ending date_to (or the last departure), compared "
    "with the 7 days before: trips, per day, share, on-time %, typical and 9-in-10 transit, "
    "predictability and the best transporter (5+ trips)." + FILTERS))
def route_performance(f: dict = Depends(dashboard_filters), conn=Depends(get_db)):
    return svc.route_performance(conn, f)


@router.get("/compliance", description=(
    "Completed trips against SDA (standard days allowed) by destination or consignee, worst first. "
    "SDA is derived from the ETA: the most common whole-day ETA-minus-departure per destination over "
    "the 90 days before the window end (5+ trips, 60%+ agreeing); destinations without one show no SDA."
    + FILTERS))
def compliance(by: str = Query("destination", pattern="^(destination|consignee)$"),
               f: dict = Depends(dashboard_filters), conn=Depends(get_db)):
    return svc.compliance(conn, f, by)


@router.get("/sda", description="The derived SDA per destination (days, agreement %, trips)." + FILTERS)
def sda(f: dict = Depends(dashboard_filters), conn=Depends(get_db)):
    return svc.sda_by_destination(conn, f)


@router.get("/tat", description=(
    "Turnaround: plant time (booking to dispatch) against target_hours, full cycle (booking to release "
    "at the consignee), buckets, and a table by group_by = transporter | route | destination | customer "
    "| works | vehicle_type." + FILTERS))
def tat(group_by: str = Query("transporter", pattern="^(transporter|route|destination|customer|works|vehicle_type)$"),
        target_hours: float = Query(12, gt=0, le=240),
        f: dict = Depends(dashboard_filters), conn=Depends(get_db)):
    return svc.tat(conn, f, group_by, target_hours)


@router.get("/unloading", description=(
    "Unloading wait at the consignee (arrival to release) against limit_hours: share within, buckets, "
    "and the consignees with the most trips over the limit." + FILTERS))
def unloading(limit_hours: float = Query(6, gt=0, le=240),
              f: dict = Depends(dashboard_filters), conn=Depends(get_db)):
    return svc.unloading(conn, f, limit_hours)


@router.get("/vendors", description=(
    "Best and worst 5 transporters by on-time %, vendors with min_trips+ trips. by = route | customer; "
    "key = one lane ('ORIGIN → DESTINATION') or consignee, empty for all; options lists the choices." + FILTERS))
def vendors(by: str = Query("route", pattern="^(route|customer)$"), key: str = "",
            min_trips: int = Query(svc.MIN_VENDOR_TRIPS, ge=1, le=100),
            f: dict = Depends(dashboard_filters), conn=Depends(get_db)):
    return svc.vendors(conn, f, by, key or None, min_trips)


@router.get("/fleet-mix", description=(
    "Hired (market) vs owned vehicles: trips and share of each, vehicles and transporters "
    "behind each, how each kind performs (on time, typical and 9-in-10 transit, unloading wait, "
    "plant time, GPS uptime, speed violations), a like-for-like comparison inside transporters "
    "that run both kinds on the same lanes, the split per transporter and per lane, and the "
    "weekly hired share. field_reported = false when the feed does not carry the mark (LOCAL)."
    + FILTERS))
def fleet_mix(f: dict = Depends(dashboard_filters), conn=Depends(get_db)):
    return svc.fleet_mix(conn, f)
