import time
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware

from config.logging_config import setup_logging
from config.settings import settings
from backend.app.api import dashboard, drivers, trips, routes_analysis, vehicles, migrate, locations, tta, tta_dashboard, consignors, consignees, transporters, tta_sync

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

    yield

    # Shutdown
    try:
        from backend.app.core.scheduler import stop_scheduler
        stop_scheduler()
    except Exception:
        logger.exception("TMS sync scheduler failed to stop cleanly")


app = FastAPI(
    title="Smart-Truck API",
    description="Fleet management platform - Backend API",
    version="1.0.0",
    docs_url="/docs",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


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
