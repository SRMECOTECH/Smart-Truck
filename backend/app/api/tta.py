"""
TTA Trip + GPS API endpoints.

Workflow:
    1. POST /api/v1/tta/schema            -> Create TTA tables (idempotent)
    2. POST /api/v1/tta/upload            -> Upload a TTA export file (json/txt) and ingest
    4. GET  /api/v1/tta/progress          -> Poll ingestion progress
    5. GET  /api/v1/tta/status            -> Row counts for TTA tables
    6. GET  /api/v1/tta/trips             -> Paginated trips (with GPS ping counts)
    7. GET  /api/v1/tta/trips/{trip_no}   -> Trip detail + metrics + GPS summary
    8. GET  /api/v1/tta/trips/{trip_no}/gps -> GPS points (optionally decimated)
"""

import logging
import os
from datetime import datetime
from pathlib import Path

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile
from pydantic import BaseModel

from backend.app.core.config import settings
from backend.app.core.database import get_db
from backend.app.core.consignor import (
    ConsignorScope,
    consignor_scope,
    base_clause,
    enforce_tta_trip_scope,
)
from backend.app.services.tta_ingestion import (
    get_tta_progress,
    ingest_tta_file,
    run_tta_schema,
)

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/tta", tags=["TTA Trips & GPS"])

TTA_TABLES = ["consignors", "tta_trips", "tta_trip_metrics", "tta_trip_gps"]


@router.post("/schema")
def create_tta_schema(conn=Depends(get_db)):
    """Create TTA tables (idempotent — safe to call multiple times)."""
    return run_tta_schema(conn)


@router.post("/upload")
async def upload_tta_file(file: UploadFile = File(...), conn=Depends(get_db)):
    """Upload a TTA export (sectioned text or JSON) and ingest it."""
    if not file.filename:
        raise HTTPException(400, "No file provided")

    upload_dir = Path(settings.UPLOAD_DIR) / "tta"
    upload_dir.mkdir(parents=True, exist_ok=True)
    stored_name = f"{datetime.now():%Y%m%d_%H%M%S}_{os.path.basename(file.filename)}"
    dest = upload_dir / stored_name

    content = await file.read()
    dest.write_bytes(content)

    # Track in the existing file_uploads table (existing upload procedure)
    ext = (os.path.splitext(file.filename)[1].lstrip(".") or "json")[:10]
    with conn.cursor() as cur:
        cur.execute(
            """INSERT INTO file_uploads
               (original_filename, stored_filename, file_type, file_size_bytes,
                upload_type, status, processing_started_at)
               VALUES (%s, %s, %s, %s, 'tta_json', 'processing', NOW())""",
            (file.filename, str(dest), ext, len(content)),
        )
        upload_id = cur.lastrowid
    conn.commit()

    try:
        result = ingest_tta_file(conn, str(dest))
        from backend.app.services.tta_dashboard import invalidate_cache
        invalidate_cache()
        with conn.cursor() as cur:
            cur.execute(
                """UPDATE file_uploads
                   SET status='completed', total_records=%s, records_processed=%s,
                       records_failed=%s, processing_completed_at=NOW()
                   WHERE id=%s""",
                (
                    result.get("gps_inserted", 0) + result.get("gps_skipped", 0),
                    result.get("gps_inserted", 0),
                    len(result.get("errors", [])),
                    upload_id,
                ),
            )
        conn.commit()
        result["upload_id"] = upload_id
        return result
    except Exception as e:
        with conn.cursor() as cur:
            cur.execute(
                "UPDATE file_uploads SET status='failed', error_summary=JSON_OBJECT('error', %s) WHERE id=%s",
                (str(e)[:500], upload_id),
            )
        conn.commit()
        raise HTTPException(422, f"Ingestion failed: {e}")


@router.get("/progress")
def tta_progress():
    """Poll ingestion progress."""
    return get_tta_progress()


@router.get("/status")
def tta_status(scope: ConsignorScope = Depends(consignor_scope), conn=Depends(get_db)):
    """Row counts for TTA tables (scoped to one consignor when a consignor id is given)."""
    counts = {}
    # When scoped, count only this consignor's rows. tta_trips carries i_cnr_id;
    # metrics/gps reach it by joining tta_trips on i_trip_no.
    scoped_sql = {
        "consignors": "SELECT COUNT(*) AS cnt FROM consignors WHERE i_cnr_id = %s",
        "tta_trips": "SELECT COUNT(*) AS cnt FROM tta_trips WHERE i_cnr_id = %s",
        "tta_trip_metrics": ("SELECT COUNT(*) AS cnt FROM tta_trip_metrics m "
                             "JOIN tta_trips t ON t.i_trip_no = m.i_trip_no WHERE t.i_cnr_id = %s"),
        "tta_trip_gps": ("SELECT COUNT(*) AS cnt FROM tta_trip_gps g "
                         "JOIN tta_trips t ON t.i_trip_no = g.i_trip_no WHERE t.i_cnr_id = %s"),
    }
    with conn.cursor() as cur:
        for table in TTA_TABLES:
            try:
                if scope.active:
                    cur.execute(scoped_sql[table], (scope.id,))
                else:
                    cur.execute(f"SELECT COUNT(*) AS cnt FROM {table}")
                counts[table] = cur.fetchone()["cnt"]
            except Exception:
                counts[table] = -1
    return counts


@router.get("/trips")
def list_tta_trips(
    page: int = 1,
    page_size: int = 25,
    search: str = "",
    status: str = "",
    date_from: str = "",
    date_to: str = "",
    trip_scope: str = "",
    scope: ConsignorScope = Depends(consignor_scope),
    conn=Depends(get_db),
):
    """Paginated trips with GPS ping counts, filters and headline KPIs.
    One feed at a time: trip_scope=ZONAL (default) or LOCAL.
    date_from/date_to (YYYY-MM-DD, end day inclusive) filter on trip start."""
    from backend.app.core.sql import date_frags
    from backend.app.core.sql import resolve_trip_scope
    one_scope = resolve_trip_scope(trip_scope)   # ZONAL default, one feed only
    page = max(page, 1)
    page_size = min(max(page_size, 1), 200)
    offset = (page - 1) * page_size

    from backend.app.core.sql import TTA_DELIVERY_JOIN
    cnr_clause, cnr_params = base_clause(scope, "i_cnr_id", alias="t")

    def where_for():
        """Filters per DELIVERY: each eTrans record matched on its own departure
        and destination. The trip tiles count the trips behind these rows."""
        d = "m"
        clauses, params = [], []
        if cnr_clause:
            clauses.append(cnr_clause)
            params += cnr_params
        if search:
            clauses.append(f"""(CAST(t.i_trip_no AS CHAR) LIKE %s OR t.s_asset_id LIKE %s
                       OR t.s_cnr_name LIKE %s OR t.s_org_node_name LIKE %s
                       OR {d}.s_dest_node_name LIKE %s OR t.s_driver_name LIKE %s)""")
            params += [f"%{search}%"] * 6
        if status:
            clauses.append("t.c_trip_status = %s")
            params.append(status)
        clauses.append("t.s_trip_scope = %s")
        params.append(one_scope)
        for c, p_ in date_frags(f"{d}.dt_trip_start", date_from, date_to):
            clauses.append(c)
            params += p_
        return ("WHERE " + " AND ".join(clauses)) if clauses else "", params

    dwhere, dparams = where_for()
    delivery_from = f"FROM tta_trips t {TTA_DELIVERY_JOIN}"

    with conn.cursor() as cur:
        # The list is one row per DELIVERY, as eTrans lists them.
        cur.execute(f"SELECT COUNT(*) AS total FROM tta_trips t {TTA_DELIVERY_JOIN} {dwhere}", dparams)
        total = cur.fetchone()["total"]

        # Trip tiles: about the trip (status, GPS) — counted once per trip, over
        # the trips that have a delivery in the filter. Selecting trips by the
        # header's departure instead (one delivery's, the last stored) dropped
        # trips whose drops left on two days from one of those days, so the
        # tile was 1-2 short of eTrans on 16-19 Oct.
        cur.execute(
            f"""SELECT COUNT(*) AS total_trips,
                       SUM(LOWER(t.c_trip_status) LIKE '%%close%%') AS closed_trips,
                       SUM(LOWER(COALESCE(t.c_trip_status, '')) NOT LIKE '%%close%%') AS active_trips,
                       ROUND(100 * SUM(t.i_gps_ping_count > 0) / NULLIF(COUNT(*), 0), 0) AS gps_coverage_pct
                FROM tta_trips t
                WHERE t.i_trip_no IN (SELECT t.i_trip_no {delivery_from} {dwhere})""",
            dparams,
        )
        kpis = cur.fetchone()
        # Delivery tiles: per eTrans record (decided 2026-10-18).
        cur.execute(
            f"""SELECT COUNT(*) AS total_deliveries,
                       -- eTrans's status first, early/late sign only when it sent
                       -- none: the dashboard's rule (tta_dashboard.is_on_time).
                       -- Sign-only scored 'Delay Delivery' at delta 0 as on time.
                       ROUND(100 * AVG(CASE
                           WHEN LOWER(m.s_delivery_status) LIKE '%%on time%%' THEN 1
                           WHEN LOWER(m.s_delivery_status) LIKE '%%delay%%' THEN 0
                           WHEN m.i_delivery_delta_min IS NOT NULL THEN m.i_delivery_delta_min <= 0
                       END), 1) AS ontime_pct,
                       ROUND(AVG(CASE WHEN m.dt_trip_ata IS NULL AND m.i_transit_time_min = 0 THEN NULL ELSE m.i_transit_time_min END), 0) AS avg_transit_min,
                       ROUND(SUM(m.d_distance_travelled_km), 1) AS total_distance_km,
                       ROUND(AVG(CASE WHEN m.dt_ata_out IS NULL AND m.i_detention_min = 0 THEN NULL ELSE m.i_detention_min END), 0) AS avg_detention_min
                {delivery_from}
                {dwhere}""",
            dparams,
        )
        kpis.update(cur.fetchone())

        # Status dropdown: restrict to the scoped consignor's own statuses so it
        # never reveals labels that only exist in another consignor's data.
        status_where = "WHERE t.c_trip_status IS NOT NULL"
        status_params = []
        if cnr_clause:
            status_where += f" AND {cnr_clause}"
            status_params += cnr_params
        cur.execute(f"SELECT DISTINCT t.c_trip_status FROM tta_trips t {status_where}", status_params)
        statuses = [r["c_trip_status"] for r in cur.fetchall()]

        cur.execute(
            f"""SELECT t.i_trip_no, m.i_trip_seq, t.i_cnr_id, t.s_cnr_name, t.s_asset_id, t.s_device_id,
                       t.s_asset_type, t.s_org_node_name, m.s_dest_node_name,
                       m.dt_trip_start, m.dt_trip_eta, m.dt_trip_ata, m.dt_trip_end,
                       t.c_trip_status, t.s_close_reason, t.s_driver_name, t.s_driver_mobile_no,
                       t.s_trans_name,
                       m.d_distance_travelled_km, m.s_delivery_status, m.i_speed_violation,
                       m.i_transit_time_min, m.i_moving_time_min, m.i_stoppage_time_min,
                       -- pings loaded for the trip (set at ingest; kept after the
                       -- GPS_RETENTION_DAYS purge, which only drops the raw trail)
                       t.i_gps_ping_count AS gps_points
                {delivery_from}
                {dwhere}
                ORDER BY m.dt_trip_start DESC, t.i_trip_no, m.i_trip_seq
                LIMIT %s OFFSET %s""",
            dparams + [page_size, offset],
        )
        rows = cur.fetchall()

    return {"items": rows, "total": total, "page": page, "page_size": page_size,
            "kpis": kpis, "statuses": statuses}


@router.get("/trips/{trip_no}")
def get_tta_trip(trip_no: int, scope: ConsignorScope = Depends(consignor_scope), conn=Depends(get_db)):
    """Full trip record + metrics + GPS summary.
    Also resolves LEGACY trip ids (old trips.id) so pre-merge links keep working."""
    with conn.cursor() as cur:
        cur.execute("SELECT * FROM tta_trips WHERE i_trip_no = %s", (trip_no,))
        trip = cur.fetchone()
        if not trip:
            # legacy id? trips.id -> trips.trip_no == tta i_trip_no (any drop)
            cur.execute("SELECT trip_no FROM trips WHERE id = %s", (trip_no,))
            legacy = cur.fetchone()
            if legacy and legacy["trip_no"]:
                trip_no = int(legacy["trip_no"])
                cur.execute("SELECT * FROM tta_trips WHERE i_trip_no = %s", (trip_no,))
                trip = cur.fetchone()
        if not trip:
            raise HTTPException(404, f"Trip {trip_no} not found")
        # Out-of-scope trips are indistinguishable from missing ones (no leak).
        if not scope.allows(trip["i_cnr_id"]):
            raise HTTPException(404, f"Trip {trip_no} not found")

        cur.execute("SELECT * FROM tta_trip_metrics WHERE i_trip_no = %s", (trip_no,))
        metrics = cur.fetchone()
        if metrics:
            metrics.pop("raw_json", None)

        # From the per-trip GPS facts (saved at ingest), so it survives the
        # GPS_RETENTION_DAYS purge of the raw pings.
        cur.execute(
            """SELECT i_pings AS total_pings, i_moving_pings AS moving_pings,
                      dt_first AS first_ping, dt_last AS last_ping,
                      i_max_cdist AS max_cdist_m, i_max_speed AS max_speed_kmph,
                      d_avg_moving_speed AS avg_moving_speed_kmph
               FROM gps_trip_summary WHERE i_trip_no = %s""",
            (trip_no,),
        )
        gps_summary = cur.fetchone() or {
            "total_pings": 0, "moving_pings": None, "first_ping": None, "last_ping": None,
            "max_cdist_m": None, "max_speed_kmph": None, "avg_moving_speed_kmph": None}

    return {"trip": trip, "metrics": metrics, "gps_summary": gps_summary}


@router.get("/trips/{trip_no}/analysis")
def get_tta_trip_analysis(trip_no: int, scope: ConsignorScope = Depends(consignor_scope), conn=Depends(get_db)):
    """Full GPS analysis bundle: lifecycle phases, stops, speed,
    driving pattern, waypoints, progress, cost."""
    enforce_tta_trip_scope(conn, scope, trip_no)
    from backend.app.services.tta_analysis import build_trip_analysis
    result = build_trip_analysis(conn, trip_no)
    if result is None:
        raise HTTPException(404, f"Trip {trip_no} not found")
    return result


@router.get("/trips/{trip_no}/plant-delay")
def get_tta_plant_delay(
    trip_no: int,
    insights: bool = True,
    radius_km: float = 25.0,
    benchmark_min: float = 240.0,
    refresh: bool = False,
    scope: ConsignorScope = Depends(consignor_scope),
    conn=Depends(get_db),
):
    """GPS-reconstructed in-plant / pre-dispatch delay for a trip.

    Rebuilds the origin-region dwell purely from the ping trail (independent
    of the provider's dispatch stamp), ranks the stations by stopped time,
    names the bottleneck and attributes the delay reason. With
    ``insights=true`` (default) it also returns an LLM narrative (Azure
    OpenAI, with a rule-based fallback when no key is configured).

    Results are cached in tta_plant_delay_cache: once a real LLM insight is
    stored it is served back (``cached: true``) without re-calling the LLM.
    Pass ``refresh=true`` to force a fresh analysis + LLM call and overwrite.
    """
    enforce_tta_trip_scope(conn, scope, trip_no)
    from backend.app.services.tta_plant_delay import build_plant_delay
    from backend.app.services import tta_plant_delay_cache as cache

    # 1. Serve from cache when the stored row is complete for what was asked.
    if not refresh:
        hit = cache.get_cached(conn, trip_no, radius_km, benchmark_min)
        if hit and (not insights or hit["insight"]):
            result = dict(hit["analysis"])
            result["cached"] = True
            if insights:
                ins = dict(hit["insight"])
                ins["cached"] = True
                result["insights"] = ins
            return result

    # 2. Compute fresh (LLM call only happens here).
    analysis = build_plant_delay(conn, trip_no, radius_km=radius_km,
                                 benchmark_min=benchmark_min)
    if analysis is None:
        raise HTTPException(404, f"Trip {trip_no} not found")

    insight = None
    if insights:
        from backend.app.services.llm_insights import generate_insight
        insight = generate_insight(analysis)

    # 3. Persist (analysis always; insight only when it's a real LLM answer).
    cache.store(conn, trip_no, radius_km, benchmark_min,
                {k: v for k, v in analysis.items() if k != "insights"}, insight)

    if insights:
        analysis["insights"] = insight
    analysis["cached"] = False
    return analysis


@router.get("/trips/{trip_no}/weather")
def get_tta_trip_weather(trip_no: int, scope: ConsignorScope = Depends(consignor_scope), conn=Depends(get_db)):
    """On-demand weather impact: hourly historical weather along the trip's
    own GPS path + timestamps, correlated against slow windows."""
    enforce_tta_trip_scope(conn, scope, trip_no)
    from backend.app.services.tta_weather import weather_impact_for_trip
    try:
        return weather_impact_for_trip(conn, trip_no)
    except ValueError as e:
        raise HTTPException(404, str(e))


@router.get("/compare")
def compare_trips(trips: str, scope: ConsignorScope = Depends(consignor_scope), conn=Depends(get_db)):
    """Side-by-side comparison bundle for 2-4 trips (?trips=1,2,3)."""
    from backend.app.services.tta_analysis import build_trip_analysis
    try:
        trip_nos = [int(t) for t in trips.split(",") if t.strip()][:4]
    except ValueError:
        raise HTTPException(400, "trips must be comma-separated trip numbers")
    if len(trip_nos) < 2:
        raise HTTPException(400, "need at least 2 trip numbers to compare")

    out = []
    for no in trip_nos:
        # Every compared trip must belong to the scoped consignor.
        enforce_tta_trip_scope(conn, scope, no)
        a = build_trip_analysis(conn, no)
        if a is None:
            raise HTTPException(404, f"Trip {no} not found")
        out.append({
            "overview": a["overview"],
            "phases": [{k: p[k] for k in ("key", "label", "duration_min", "share_pct")}
                       | {"gps_distance_km": p["gps"]["distance_km"],
                          "gps_utilization_pct": p["gps"]["utilization_pct"]}
                       for p in a["phases"]],
            "speed": {"kpis": a["speed"]["kpis"], "zones": a["speed"]["zones"],
                      "histogram": a["speed"]["histogram"]},
            "stops_kpis": a["stops"]["kpis"],
            "stop_categories": a["stops"].get("categories", []),
            "driving": {"score": a["driving"].get("score"), "kpis": a["driving"].get("kpis", {}),
                        "daily": a["driving"].get("daily", [])},
            "cost": {k: v for k, v in a["cost"].items() if k != "params"},
            # Downsampled cumulative-distance / speed track for time-aligned
            # overlays (elapsed pacing on the same lane).
            "progress": a["progress"].get("series", []),
        })
    return {"trips": out}


# ----------------------------------------------------------------------
# Configuration (UI-editable cost model)
# ----------------------------------------------------------------------

class CostConfigBody(BaseModel):
    fuel_price_per_liter: float
    fuel_efficiency_kmpl: float
    driver_wage_per_hour: float
    idle_fuel_consumption_lph: float


@router.get("/config/cost")
def get_cost_config_ep(conn=Depends(get_db)):
    """Current journey cost model parameters."""
    from backend.app.services.tta_config import get_cost_config
    return get_cost_config(conn)


@router.post("/config/cost")
def save_cost_config_ep(body: CostConfigBody, conn=Depends(get_db)):
    """Save cost model parameters (used by trip analysis + comparison)."""
    from backend.app.services.tta_config import save_cost_config
    try:
        return save_cost_config(conn, body.model_dump())
    except ValueError as e:
        raise HTTPException(422, str(e))


# ----------------------------------------------------------------------
# Waypoint registry (persistent pattern store)
# ----------------------------------------------------------------------

# The waypoint registry (tta_waypoints / tta_waypoint_stats) is a FLEET-WIDE
# pattern store built by aggregating every consignor's GPS; it has no consignor
# dimension. There is no way to return a single consignor's slice of it without a
# schema change, so when a consignor is scoped we return an explicit empty result
# rather than leak cross-consignor patterns. (Follow-up: add a cnr_id dimension to
# the registry and rebuild per-consignor to support scoped access here.)
_WAYPOINT_REGISTRY_SCOPED_NOTE = (
    "The waypoint registry is a fleet-wide aggregate and is not partitioned by "
    "consignor yet, so it is unavailable when scoped to a single consignor. "
    "Use /tta/analytics/* for consignor-scoped waypoint analytics."
)


@router.get("/waypoints")
def waypoints_list(search: str = "", sort: str = "stopped_min",
                   page: int = 1, page_size: int = 25,
                   scope: ConsignorScope = Depends(consignor_scope), conn=Depends(get_db)):
    """Registry of every waypoint ever seen in GPS data, with its stored
    behaviour pattern (dwell, stop events, profiles)."""
    if scope.active:
        return {"items": [], "total": 0, "page": page, "page_size": page_size,
                "scoped_unavailable": True, "note": _WAYPOINT_REGISTRY_SCOPED_NOTE}
    from backend.app.services.tta_waypoints import list_waypoints
    return list_waypoints(conn, search, sort, page, page_size)


@router.get("/waypoints/{waypoint_id}")
def waypoints_detail(waypoint_id: int, scope: ConsignorScope = Depends(consignor_scope), conn=Depends(get_db)):
    """Every stored detail for one waypoint: pattern profiles + per-trip visits."""
    if scope.active:
        raise HTTPException(404, _WAYPOINT_REGISTRY_SCOPED_NOTE)
    from backend.app.services.tta_waypoints import waypoint_detail
    d = waypoint_detail(conn, waypoint_id)
    if d is None:
        raise HTTPException(404, f"Waypoint {waypoint_id} not found")
    return d


@router.post("/waypoints/refresh")
def waypoints_refresh(force: bool = False, conn=Depends(get_db)):
    """Rebuild the waypoint registry from GPS data. Runs under the shared
    waypoint lock so it never overlaps the scheduled rebuild. force=true is the
    manual override for the shrink guard (replaces stats whose pings are gone)."""
    from backend.app.services.tta_api_sync import run_waypoint_refresh
    return run_waypoint_refresh(conn, force=force)


# ----------------------------------------------------------------------
# Fleet-wide network analytics
# ----------------------------------------------------------------------

@router.get("/analytics/waypoints")
def analytics_waypoints(limit: int = 25, scope: ConsignorScope = Depends(consignor_scope), conn=Depends(get_db)):
    from backend.app.services.tta_network import fleet_waypoints
    return fleet_waypoints(conn, limit, cnr_id=scope.id)


@router.get("/analytics/heatmap", description=(
    "GPS density grid from the pre-built rollup. It has no date dimension, so the "
    "figures are for the rollup's build period, whatever window the page shows."))
def analytics_heatmap(mode: str = "all", scope: ConsignorScope = Depends(consignor_scope), conn=Depends(get_db)):
    from backend.app.services.tta_network import density_heatmap
    if mode not in ("all", "stops"):
        raise HTTPException(400, "mode must be 'all' or 'stops'")
    return density_heatmap(conn, mode, cnr_id=scope.id)


@router.get("/analytics/waypoint-hours", description=(
    "Top dwell waypoints x hour of day from the pre-built rollup. It has no date "
    "dimension, so the figures are for the rollup's build period."))
def analytics_waypoint_hours(top_n: int = 12, scope: ConsignorScope = Depends(consignor_scope), conn=Depends(get_db)):
    from backend.app.services.tta_network import waypoint_hour_heatmap
    return waypoint_hour_heatmap(conn, min(max(top_n, 3), 30), cnr_id=scope.id)


@router.get("/analytics/states")
def analytics_states(scope: ConsignorScope = Depends(consignor_scope), conn=Depends(get_db)):
    from backend.app.services.tta_network import state_distribution
    return {"states": state_distribution(conn, cnr_id=scope.id)}


@router.post("/analytics/refresh")
def analytics_refresh():
    """Rebuild the Network-Analytics aggregate tables from the per-trip GPS facts
    (never raw pings). Also runs on the scheduled waypoint-refresh cadence — call
    this to force an immediate rebuild. Runs on a dedicated long-timeout
    connection, not the request connection."""
    from backend.app.core.database import get_connection
    from backend.app.services.tta_network import refresh_network_aggregates
    conn = get_connection(read_timeout=3600, write_timeout=3600)
    try:
        return {"network_aggregates": refresh_network_aggregates(conn)}
    finally:
        conn.close()


# ----------------------------------------------------------------------
# Data lifecycle (backup / retention purge)
# ----------------------------------------------------------------------

@router.get("/maintenance/status")
def maintenance_status_ep(conn=Depends(get_db)):
    from backend.app.services.db_maintenance import maintenance_status
    return maintenance_status(conn)


@router.post("/maintenance/backup")
def maintenance_backup():
    from backend.app.services.db_maintenance import run_backup
    try:
        return run_backup()
    except Exception as e:
        raise HTTPException(500, f"Backup failed: {e}")


@router.post("/maintenance/purge")
def maintenance_purge(dry_run: bool = True, retention_days: int | None = None,
                      mode: str | None = None, conn=Depends(get_db)):
    """Archive + delete GPS pings outside the retention window.

    Defaults to dry_run=true — call with dry_run=false to actually purge.
    `mode` overrides GPS_RETENTION_MODE for this call: trip_end (default, purges
    a whole trip at a time so surviving trips keep a complete trail) or ping.

    NOTE: this frees pages inside the tablespace but does NOT shrink the file on
    disk. Follow with POST /maintenance/reclaim to return space to the OS.
    """
    from backend.app.services.db_maintenance import run_gps_purge
    try:
        return run_gps_purge(conn, retention_days, dry_run, mode)
    except ValueError as e:
        raise HTTPException(422, str(e))


@router.post("/maintenance/reclaim")
def maintenance_reclaim(dry_run: bool = True, force: bool = False,
                        conn=Depends(get_db)):
    """Shrink tta_trip_gps on disk by rebuilding it (OPTIMIZE TABLE).

    On demand only — never scheduled. A purge frees pages for InnoDB's own reuse
    but never returns bytes to the filesystem; only this does. The rebuild writes
    a full second copy first, so it refuses when free disk < the table size
    unless force=true. Defaults to dry_run=true, which reports the sizes and the
    pre-flight verdict without touching anything.
    """
    from backend.app.services.db_maintenance import run_gps_reclaim
    try:
        return run_gps_reclaim(conn, force=force, dry_run=dry_run)
    except Exception as e:
        raise HTTPException(500, f"Reclaim failed: {e}")


@router.get("/trips/{trip_no}/gps")
def get_tta_trip_gps(trip_no: int, max_points: int = 2000,
                     scope: ConsignorScope = Depends(consignor_scope), conn=Depends(get_db)):
    """GPS points for a trip, evenly decimated to max_points if needed."""
    enforce_tta_trip_scope(conn, scope, trip_no)
    max_points = min(max(max_points, 10), 20000)
    with conn.cursor() as cur:
        cur.execute(
            "SELECT COUNT(*) AS cnt FROM tta_trip_gps WHERE i_trip_no = %s", (trip_no,)
        )
        total = cur.fetchone()["cnt"]
        if total == 0:
            # Distinguish "never had GPS" from "trail purged after
            # GPS_RETENTION_DAYS" — the trip's GPS KPIs are kept either way.
            cur.execute("SELECT i_gps_ping_count AS n FROM tta_trips WHERE i_trip_no = %s", (trip_no,))
            had = int((cur.fetchone() or {}).get("n") or 0)
            return {"trip_no": trip_no, "total": 0, "returned": 0, "points": [],
                    "retained": had == 0,
                    "note": (f"GPS trail older than {settings.GPS_RETENTION_DAYS} days is not retained "
                             f"({had:,} pings were loaded; this trip's GPS KPIs are kept)."
                             if had else None)}

        step = max(total // max_points, 1)
        cur.execute(
            """SELECT * FROM (
                   SELECT g.*, ROW_NUMBER() OVER (ORDER BY dt_message) AS rn
                   FROM tta_trip_gps g WHERE i_trip_no = %s
               ) x
               WHERE (rn - 1) %% %s = 0 OR rn = %s
               ORDER BY dt_message""",
            (trip_no, step, total),
        )
        points = cur.fetchall()
        for p in points:
            p.pop("rn", None)
            p["d_lat"] = float(p["d_lat"])
            p["d_long"] = float(p["d_long"])

    return {"trip_no": trip_no, "total": total, "returned": len(points), "points": points}
