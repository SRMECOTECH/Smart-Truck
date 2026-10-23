"""Data-freshness status page (go-live 2026-10: alerts are "status page only").

GET /api/v1/health/data — no business data, safe to leave public — answers
"is the ETL keeping the dashboards current?" for a person or a monitor:

    status: ok | stale | failing
      failing — schema migration failed, or a feed's last 2+ runs errored
      stale   — an enabled feed's data is older than 3 x its interval
                (default zonal 60 min, local 15 min in production)
      ok      — otherwise

plus per feed: watermark age, last run (status, when, error), consecutive
failed runs, GPS fetches deferred in the last run; trips whose GPS KPIs are
still missing; last GPS purge and backup; migration state.
"""
import json
from datetime import datetime

from fastapi import APIRouter, Depends

from backend.app.core.bootstrap import BOOTSTRAP_STATE
from backend.app.core.database import get_db
from config.settings import settings

router = APIRouter(prefix="/health", tags=["Health"])

STALE_FACTOR = 3


def _setting(cur, key):
    cur.execute("SELECT s_value FROM app_settings WHERE s_key=%s", (key,))
    row = cur.fetchone()
    if not row or not row.get("s_value"):
        return None
    v = row["s_value"]
    return json.loads(v) if isinstance(v, str) else v


def _feed(cur, scope: str, wm_key: str, enabled: bool, interval_min: int, now: datetime,
          paused: bool = False) -> dict:
    wm = (_setting(cur, wm_key) or {}).get("last_synced")
    wm_dt = datetime.fromisoformat(wm) if wm else None
    age_min = round((now - wm_dt).total_seconds() / 60) if wm_dt else None
    cur.execute("""SELECT status, finished_at, error, gps_failed FROM tta_sync_runs
                   WHERE s_trip_scope=%s AND trigger_type <> 'backfill'
                   ORDER BY id DESC LIMIT 10""", (scope,))
    runs = cur.fetchall()
    failing = 0
    for r in runs:
        if r["status"] != "error":
            break
        failing += 1
    last = runs[0] if runs else {}
    state = "off"
    if enabled and paused:
        state = "paused"      # held from the ETL Monitor: not stale, not failing
    elif enabled:
        if failing >= 2:
            state = "failing"
        elif age_min is None or age_min > STALE_FACTOR * interval_min:
            state = "stale"
        else:
            state = "ok"
    return {"enabled": enabled, "state": state, "interval_minutes": interval_min,
            "data_age_minutes": age_min, "watermark": wm,
            "last_run": {"status": last.get("status"), "finished_at": last.get("finished_at"),
                         "error": last.get("error"), "gps_deferred": last.get("gps_failed")},
            "consecutive_failed_runs": failing}


@router.get("/data")
def data_health(conn=Depends(get_db)):
    from backend.app.services.tta_api_sync import LOCAL_WATERMARK_KEY, WATERMARK_KEY
    from backend.app.services.tta_sync_config import get_local_config, get_sync_config
    now = datetime.now()
    cfg = get_sync_config(conn)
    lcfg = get_local_config(conn)
    with conn.cursor() as cur:
        zonal = _feed(cur, "ZONAL", WATERMARK_KEY, bool(cfg.get("enabled")) and settings.TMS_SYNC_READY,
                      int(cfg.get("interval_minutes") or settings.TMS_SYNC_INTERVAL_MINUTES), now,
                      paused=bool(cfg.get("paused")))
        local = _feed(cur, "LOCAL", LOCAL_WATERMARK_KEY,
                      bool(lcfg.get("enabled")) and settings.TMS_LOCAL_SYNC_READY,
                      int(lcfg.get("interval_minutes") or settings.TMS_LOCAL_SYNC_INTERVAL_MINUTES), now,
                      paused=bool(lcfg.get("paused")))
        # Trips loaded in the last 2 days whose GPS KPIs were not derived yet
        # (a failed batch; the 6-hourly catch-up should bring this to 0).
        cur.execute("""SELECT COUNT(*) AS n FROM tta_trips t
                       LEFT JOIN gps_trip_summary s ON s.i_trip_no = t.i_trip_no
                       WHERE s.i_trip_no IS NULL AND t.i_gps_ping_count > 0
                         AND t.dt_created >= NOW() - INTERVAL 2 DAY""")
        missing_facts = int(cur.fetchone()["n"])
        purge = _setting(cur, "maint_last_purge")
        backup = _setting(cur, "maint_last_backup")
        reconcile = _setting(cur, "maint_last_reconcile")
        # Records eTrans returned that are not stored (etl_missing_records).
        try:
            cur.execute("SELECT s_trip_scope, COUNT(*) AS n FROM etl_missing_records "
                        "WHERE dt_resolved IS NULL GROUP BY s_trip_scope")
            missing_open = {r["s_trip_scope"]: int(r["n"]) for r in cur.fetchall()}
        except Exception:  # noqa: BLE001 — table not created yet (schema partial)
            missing_open = None

    states = {zonal["state"], local["state"]}
    schema_ok = BOOTSTRAP_STATE.get("status") in ("ok", "disabled")
    status = ("failing" if (not schema_ok or "failing" in states)
              else "stale" if "stale" in states else "ok")
    return {"status": status, "checked_at": now.isoformat(timespec="seconds"),
            "feeds": {"zonal": zonal, "local": local},
            "trips_missing_gps_kpis_2d": missing_facts,
            "last_gps_purge": purge, "last_backup": backup,
            "last_reconcile": reconcile, "missing_records_open": missing_open,
            "schema": BOOTSTRAP_STATE}
