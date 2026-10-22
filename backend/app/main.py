import time
import logging
from contextlib import asynccontextmanager

import pymysql
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from config.logging_config import setup_logging
from config.settings import settings
from backend.app.api import dashboard, drivers, trips, routes_analysis, vehicles, migrate, locations, tta, tta_dashboard, consignors, consignees, transporters, tta_sync, hotspots, drilldown, geofences, ops, health

# --- Logging ---
setup_logging(service_name="backend")
logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    """On startup: auto-create the database + all tables (idempotent) so a
    fresh, empty MySQL server is ready for JSON uploads with no manual setup."""
    try:
        from backend.app.core.bootstrap import bootstrap_database
        result = bootstrap_database()
        logger.info("Startup bootstrap: %s", result.get("status"))
    except Exception:
        # Don't crash the app — log loudly so the DB problem is visible.
        logger.exception("Startup database bootstrap FAILED — check DB is reachable")

    # Start the scheduled TMS API sync from the DB-persisted, screen-editable
    # config (falls back to the .env seed on first boot).
    if settings.TMS_SYNC_READY:
        try:
            from config.database import db_session
            from backend.app.core.scheduler import apply_config
            from backend.app.services.tta_sync_config import get_sync_config
            with db_session() as conn:
                cfg = get_sync_config(conn)
            apply_config(bool(cfg.get("enabled")), int(cfg.get("interval_minutes", 60)))
        except Exception:
            logger.exception("TMS sync scheduler failed to start")
    else:
        logger.info("TMS sync not configured (TMS_SYNC_READY=False) — scheduler idle")

    # The local feed schedules independently of the zonal one (separate
    # watermark, separate run rows), so it must be applied even when the zonal
    # sync is unconfigured or switched off.
    try:
        from backend.app.core.scheduler import apply_local_config
        apply_local_config()
    except Exception:
        logger.exception("LOCAL trip sync scheduler failed to start")

    yield

    # Shutdown
    try:
        from backend.app.core.scheduler import stop_scheduler
        stop_scheduler()
    except Exception:
        logger.exception("TMS sync scheduler failed to stop cleanly")


_PROD = settings.ENV == "production"
app = FastAPI(
    title="Smart-Truck API",
    description="Fleet management platform - Backend API",
    version="1.0.0",
    # The API is public with no login (go-live 2026-10): don't publish its map.
    docs_url=None if _PROD else "/docs",
    redoc_url=None if _PROD else "/redoc",
    openapi_url=None if _PROD else "/openapi.json",
    lifespan=lifespan,
)

# Production: the UI and API share one origin via nginx, so no CORS is needed.
# Dev (Vite on another port) sets CORS_ORIGINS, or "*". No credentials: there
# are no cookies to send, and "*" with credentials is unsafe.
if settings.CORS_ORIGINS:
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.CORS_ORIGINS,
        allow_credentials=False,
        allow_methods=["*"],
        allow_headers=["*"],
    )


# --- Database-availability handler: 503 instead of a bare 500 ---
# When the analytics store is unreachable or not yet initialized (empty/unmigrated
# host), every data endpoint would otherwise surface a pymysql error as a bare 500
# — indistinguishable from a real code bug. Map ONLY those infrastructure
# conditions to 503 + a short reason; genuine query bugs (bad SQL, unknown column)
# still return 500 so they stay visible.
#
# MySQL error codes that mean "store unavailable / not initialized":
_STORE_UNAVAILABLE_CODES = {
    2002, 2003, 2005, 2006, 2013,  # can't connect / lost connection / server gone away
    1045,                          # access denied for user
    1049,                          # unknown database
    1146,                          # base table or view doesn't exist (not migrated)
}


def _mysql_errno(exc: Exception):
    args = getattr(exc, "args", None)
    return args[0] if args else None


@app.exception_handler(pymysql.err.OperationalError)
@app.exception_handler(pymysql.err.InterfaceError)
@app.exception_handler(pymysql.err.ProgrammingError)
async def db_availability_handler(request: Request, exc: Exception):
    errno = _mysql_errno(exc)
    # InterfaceError is always a broken/closed connection -> unavailable.
    unavailable = isinstance(exc, pymysql.err.InterfaceError) or errno in _STORE_UNAVAILABLE_CODES
    if unavailable:
        reason = (
            "analytics store not initialized — database tables are missing (run the migration)"
            if errno == 1146 else
            "analytics store unavailable — the database is unreachable"
        )
        logger.error("STORE UNAVAILABLE (503) on %s %s: [%s] %s",
                     request.method, request.url.path, errno, exc)
        return JSONResponse(status_code=503, content={"detail": reason, "mysql_errno": errno})
    # Any other DB error is a genuine fault — keep it a 500 (with full traceback).
    logger.exception("Unhandled DB error on %s %s", request.method, request.url.path)
    return JSONResponse(status_code=500, content={"detail": "Internal Server Error"})


# --- Request logging middleware ---
@app.middleware("http")
async def log_requests(request: Request, call_next):
    start = time.perf_counter()
    logger.info(">>> %s %s", request.method, request.url.path)
    try:
        response = await call_next(request)
    except Exception:
        logger.exception("!!! %s %s  UNHANDLED EXCEPTION", request.method, request.url.path)
        raise
    elapsed_ms = (time.perf_counter() - start) * 1000
    logger.info(
        "<<< %s %s  %s  %.0fms",
        request.method, request.url.path, response.status_code, elapsed_ms,
    )
    return response


# API routes
app.include_router(dashboard.router, prefix="/api/v1")
app.include_router(drivers.router, prefix="/api/v1")
app.include_router(trips.router, prefix="/api/v1")
app.include_router(routes_analysis.router, prefix="/api/v1")
app.include_router(vehicles.router, prefix="/api/v1")
app.include_router(migrate.router, prefix="/api/v1")
app.include_router(tta.router, prefix="/api/v1")
app.include_router(tta_dashboard.router, prefix="/api/v1")
app.include_router(consignors.router, prefix="/api/v1")
app.include_router(consignees.router, prefix="/api/v1")
app.include_router(transporters.router, prefix="/api/v1")
app.include_router(tta_sync.router, prefix="/api/v1")
app.include_router(hotspots.router, prefix="/api/v1")
app.include_router(drilldown.router, prefix="/api/v1")
app.include_router(geofences.router, prefix="/api/v1")
app.include_router(ops.router, prefix="/api/v1")
app.include_router(health.router, prefix="/api/v1")   # /api/v1/health/data status page
app.include_router(locations.router)

logger.info("Backend API ready  routes=%d", len(app.routes))


@app.get("/health")
def health_check():
    return {"status": "ok", "service": "smart-truck-api"}


@app.get("/api/v1")
def api_root():
    return {
        "message": "Smart-Truck API v1",
        "docs": "/docs",
        "endpoints": {
            "dashboard": "/api/v1/dashboard/summary",
            "drivers": "/api/v1/drivers",
            "trips": "/api/v1/trips",
            "routes": "/api/v1/routes",
            "vehicles": "/api/v1/vehicles",
            "migration": {
                "create_schema": "POST /api/v1/migrate/schema",
                "migrate_trips": "POST /api/v1/migrate/trips",
                "migrate_waypoints": "POST /api/v1/migrate/waypoints",
                "refresh_summaries": "POST /api/v1/migrate/refresh-summaries",
                "check_status": "GET /api/v1/migrate/status",
            },
        },
    }


if __name__ == "__main__":
    # Launch on the configured host/port so the backend port stays adjustable
    # from the root .env: `python -m backend.app.main` (or set API_PORT).
    import uvicorn

    uvicorn.run("backend.app.main:app", host=settings.API_HOST, port=settings.API_PORT, reload=False)
