"""
Centralized settings for all Smart-Truck services.
Loads from .env at project root. Every service reads config from here.
"""

import os
from pathlib import Path
from dotenv import load_dotenv

# Load .env from project root (works regardless of which service imports this)
PROJECT_ROOT = Path(__file__).resolve().parent.parent
_env_path = PROJECT_ROOT / ".env"
load_dotenv(_env_path)


class Settings:
    """Single source of truth for all configuration."""

    # --- Database ---
    DB_HOST: str = os.getenv("DB_HOST", "localhost")
    DB_PORT: int = int(os.getenv("DB_PORT", "3306"))
    DB_USER: str = os.getenv("DB_USER", "root")
    DB_PASSWORD: str = os.getenv("DB_PASSWORD", "root")
    DB_NAME: str = os.getenv("DB_NAME", "smart_truck")
    # Auto-create the database + all tables on backend startup (idempotent).
    # Set AUTO_MIGRATE="0" to disable (e.g. in a locked-down production DB).
    AUTO_MIGRATE: bool = os.getenv("AUTO_MIGRATE", "1") != "0"

    @property
    def DB_CONFIG(self) -> dict:
        """PyMySQL-compatible connection kwargs."""
        return {
            "host": self.DB_HOST,
            "port": self.DB_PORT,
            "user": self.DB_USER,
            "password": self.DB_PASSWORD,
            "database": self.DB_NAME,
            "charset": "utf8mb4",
            "connect_timeout": 30,
            "read_timeout": 300,
            "write_timeout": 300,
        }

    @property
    def DATABASE_URL(self) -> str:
        return (
            f"mysql+pymysql://{self.DB_USER}:{self.DB_PASSWORD}"
            f"@{self.DB_HOST}:{self.DB_PORT}/{self.DB_NAME}?charset=utf8mb4"
        )

    # --- API ---
    API_HOST: str = os.getenv("API_HOST", "0.0.0.0")
    # Default matches the documented .env (API_PORT=8000). Override via env to
    # move the backend; the frontend derives its API URL from the same value.
    API_PORT: int = int(os.getenv("API_PORT", "8000"))
    ML_SERVICE_URL: str = os.getenv("ML_SERVICE_URL", "http://localhost:8001")
    ML_SERVICE_PORT: int = int(os.getenv("ML_SERVICE_PORT", "8001"))

    # --- Consignor scoping (multi-tenant by consignor) ---
    # Query param the API reads to scope responses to one consignor.
    CONSIGNOR_QUERY_PARAM: str = os.getenv("CONSIGNOR_QUERY_PARAM", "consignor_id")
    # Route prefix the frontend uses (/<prefix>/<id>/...). Kept here so both
    # tiers share one source of truth; the backend does not route on it.
    CONSIGNOR_ROUTE_PREFIX: str = os.getenv("CONSIGNOR_ROUTE_PREFIX", "consignor")
    # Sentinel cnr_id used in summary tables for the "all consignors" rollup row.
    CONSIGNOR_ROLLUP_ID: int = int(os.getenv("CONSIGNOR_ROLLUP_ID", "0"))
    # Optional default consignor to scope to when none is supplied ("" / "0" = all).
    DEFAULT_CONSIGNOR_ID: str = os.getenv("DEFAULT_CONSIGNOR_ID", "")

    # --- Storage ---
    UPLOAD_DIR: str = os.getenv("UPLOAD_DIR", str(PROJECT_ROOT / "uploads"))
    ML_MODELS_DIR: str = os.getenv("ML_MODELS_DIR", str(PROJECT_ROOT / "ml_models"))

    # --- Data migration ---
    DATA_DIR: str = os.getenv("DATA_DIR", r"D:\Projects\excel_data_for_database_migration")
    TRIP_CSV_FILENAME: str = os.getenv("TRIP_CSV_FILENAME", "trip_data.csv")
    WAYPOINT_FILE_PATTERN: str = os.getenv("WAYPOINT_FILE_PATTERN", "Waypoint_*.xls")

    @property
    def TRIP_CSV_PATH(self) -> Path:
        return Path(self.DATA_DIR) / self.TRIP_CSV_FILENAME

    @property
    def WAYPOINT_DIR(self) -> Path:
        return Path(self.DATA_DIR)

    # --- Deployment ---
    # "production" turns off /docs + /openapi.json. The site is public with no
    # login (accepted risk, go-live 2026-10); nginx restricts writes/admin routes.
    ENV: str = os.getenv("ENV", "development").strip().lower()
    # Browser origins allowed to call the API cross-origin, comma-separated.
    # Production serves the UI and API from ONE origin through nginx, so the
    # default allows none; "*" restores the old open dev behaviour.
    CORS_ORIGINS: list = [o.strip() for o in os.getenv("CORS_ORIGINS", "").split(",") if o.strip()]

    # --- Data lifecycle (scale: ~3000 trips/day) ---
    # GPS pings older than this many days are archived to compressed files and
    # deleted from MySQL. At ~100 MB/day of pings this is the only thing that
    # bounds table growth, so keep it short unless the disk is generous.
    GPS_RETENTION_DAYS: int = int(os.getenv("GPS_RETENTION_DAYS", "30"))
    # How "older than" is measured:
    #   trip_end (default) — age of the parent trip's end. A trip's pings are
    #                        kept as one unit, so a surviving trip always has a
    #                        COMPLETE trail (a long-running trip is never
    #                        half-deleted, which would render as a broken path).
    #   ping             — age of the ping's own dt_message. Reclaims slightly
    #                        more, but truncates the start of long-running trips.
    GPS_RETENTION_MODE: str = os.getenv("GPS_RETENTION_MODE", "trip_end").strip().lower()
    # --- Route Analysis lane baseline (services/route_insights.lane_baseline) ---
    # The feed's ETA is a padded placeholder, so each lane's baseline transit
    # time is this percentile of transit over the DAYS before the graded window
    # (frozen, never the same window — KPI_FEASIBILITY KPI 1 / B3). P85 and the
    # n>=30 / n>=10 low-confidence tiers follow KPI 1's Option B.
    ROUTE_STD_PERCENTILE: float = float(os.getenv("ROUTE_STD_PERCENTILE", "0.85"))
    ROUTE_STD_DAYS: int = int(os.getenv("ROUTE_STD_DAYS", "30"))   # see .env; was 90 until 2026-10-19
    ROUTE_STD_MIN_TRIPS: int = int(os.getenv("ROUTE_STD_MIN_TRIPS", "30"))
    ROUTE_STD_LOW_CONF_TRIPS: int = int(os.getenv("ROUTE_STD_LOW_CONF_TRIPS", "10"))
    BACKUP_DIR: str = os.getenv("BACKUP_DIR", str(PROJECT_ROOT / "backups"))
    BACKUP_KEEP: int = int(os.getenv("BACKUP_KEEP", "14"))
    # Daily maintenance, "HH:MM" in IST (Asia/Kolkata). Keep the purge first:
    # the backup then dumps the trimmed database.
    GPS_PURGE_TIME: str = os.getenv("GPS_PURGE_TIME", "02:30")
    BACKUP_TIME: str = os.getenv("BACKUP_TIME", "03:00")
    # Daily check of each feed against eTrans: departure days back from
    # yesterday, re-ingesting anything missing (etl_reconcile). After the backup.
    RECONCILE_DAYS: int = int(os.getenv("RECONCILE_DAYS", "30"))
    RECONCILE_TIME: str = os.getenv("RECONCILE_TIME", "04:00")
    # Trip-list calls retry on eTrans 429/5xx/timeouts (GPS calls have their own).
    TMS_TRIP_RETRIES: int = int(os.getenv("TMS_TRIP_RETRIES", "4"))
    MYSQL_BIN_DIR: str = os.getenv(
        "MYSQL_BIN_DIR", r"C:\Program Files\MySQL\MySQL Server 8.0\bin"
    )

    # --- TMS source API (scheduled sync) ---
    # Pulls trip + GPS data from the upstream TMS on an interval, as an
    # alternative to CSV/Excel upload. The upstream exposes a JWT auth API
    # (access token valid ~10 min + refresh token); the pipeline logs in,
    # caches the tokens and auto-refreshes before expiry. See
    # backend/app/services/tms_auth.py and tta_api_sync.py.
    #
    # Auth — eTrans /auth/authenticate: POST {username, authKey, accessMode}
    #   -> result.auth (access JWT, ~10 min), result.refreshToken, result.expiration (epoch ms)
    TMS_AUTH_URL: str = os.getenv(
        "TMS_AUTH_URL", "https://v7.etranssolutions.com:9083/auth/authenticate"
    )
    TMS_REFRESH_URL: str = os.getenv("TMS_REFRESH_URL", "")     # token-refresh endpoint (if provided; else re-login)
    TMS_USERNAME: str = os.getenv("TMS_USERNAME", "")
    TMS_AUTH_KEY: str = os.getenv("TMS_AUTH_KEY", "")            # secret — never logged / masked in /config
    TMS_ACCESS_MODE: str = os.getenv("TMS_ACCESS_MODE", "EXT")
    # Refresh the access token this many seconds BEFORE its expiry.
    TMS_TOKEN_SKEW_SECONDS: int = int(os.getenv("TMS_TOKEN_SKEW_SECONDS", "60"))
    # Fallback access-token lifetime (sec) used only when the JWT carries no exp.
    TMS_TOKEN_TTL_SECONDS: int = int(os.getenv("TMS_TOKEN_TTL_SECONDS", "600"))
    # Data — eTrans endpoints (base host, no trailing slash)
    TMS_API_BASE_URL: str = os.getenv("TMS_API_BASE_URL", "")
    # Trip report: POST {base}{TMS_TRIP_ENDPOINT}/{entity_id}, JSON body with a
    # fromDate/toDate window; returns a flat array of TTA trip records.
    TMS_TRIP_ENDPOINT: str = os.getenv("TMS_TRIP_ENDPOINT", "/vehicle/track/ttaReport")
    # GPS pings per trip: GET {base}{TMS_GPS_ENDPOINT}?vehicle=&fromDt=&toDt=
    TMS_GPS_ENDPOINT: str = os.getenv("TMS_GPS_ENDPOINT", "/vehicle/trip-analysis/waypoints")
    # Entity/consignor ids to pull (comma-separated). Path + payload use these.
    TMS_ENTITY_IDS: str = os.getenv("TMS_ENTITY_IDS", "")
    # Trip report request knobs (match the upstream report filters).
    TMS_TRIP_STATUS: str = os.getenv("TMS_TRIP_STATUS", "Close")
    TMS_CLOSED_REASON: str = os.getenv("TMS_CLOSED_REASON", "All")
    # Date/time formats the upstream expects.
    TMS_TRIP_DATE_FORMAT: str = os.getenv("TMS_TRIP_DATE_FORMAT", "%Y/%m/%d")        # fromDate/toDate
    TMS_GPS_DATETIME_FORMAT: str = os.getenv("TMS_GPS_DATETIME_FORMAT", "%d/%m/%Y %H:%M")  # fromDt/toDt
    TMS_API_TIMEOUT: int = int(os.getenv("TMS_API_TIMEOUT", "60"))
    # Per-trip GPS fetch is the bottleneck (one GET per trip). Pull them in
    # parallel with a bounded thread pool. Each trip is retried on transient
    # failure; a trip whose GPS still can't be fetched holds the watermark so
    # the window is retried next run (no GPS is ever silently dropped).
    TMS_GPS_WORKERS: int = int(os.getenv("TMS_GPS_WORKERS", "8"))
    # How many trips' GPS are held in memory at once while fetching. The fetch
    # used to materialise EVERY trip's pings before a single insert — 22,723,069
    # of them on 2026-08-26, which exhausted the box. Batching bounds peak
    # memory to (batch x pings-per-trip) regardless of how wide the window is.
    TMS_GPS_BATCH_SIZE: int = int(os.getenv("TMS_GPS_BATCH_SIZE", "200"))
    TMS_GPS_RETRIES: int = int(os.getenv("TMS_GPS_RETRIES", "3"))
    TMS_GPS_RETRY_BACKOFF: float = float(os.getenv("TMS_GPS_RETRY_BACKOFF", "1.5"))
    # The derived waypoint registry (a full rebuild from all GPS) is refreshed
    # on this cadence instead of after every sync, keeping runs fast. 0 disables
    # the scheduled rebuild (use POST /tta/waypoints/refresh on demand).
    TMS_WAYPOINT_REFRESH_HOURS: float = float(os.getenv("TMS_WAYPOINT_REFRESH_HOURS", "6"))

    # --- Local trips (a second eTrans feed) ---
    # POST {base}{TMS_LOCAL_TRIP_ENDPOINT} with a JSON body
    # {fromDate, toDate, tripStatus} where tripStatus is 'C' (closed) or 'O'
    # (open); returns a flat array. Unlike the zonal ttaReport there is no
    # entity in the path or body — the feed is scoped by the credentials.
    TMS_LOCAL_TRIP_ENDPOINT: str = os.getenv(
        "TMS_LOCAL_TRIP_ENDPOINT", "/vehicle/track/tripDetailsTtaLocalReport")
    # The upstream accepts non-zero-padded dates ('2026-8-28 0:0') but returns
    # an identical result for the padded form, which strftime can produce
    # portably on Windows. Verified 529 == 529 rows on the 2026-08-28 window.
    TMS_LOCAL_TRIP_DATE_FORMAT: str = os.getenv(
        "TMS_LOCAL_TRIP_DATE_FORMAT", "%Y-%m-%d %H:%M")
    # The local feed carries no consignor id; every row observed belongs to
    # entity 540 (TATA STEEL), matching the zonal feed's only consignor.
    TMS_LOCAL_CNR_ID: int = int(os.getenv("TMS_LOCAL_CNR_ID", "540"))
    # ON by default since go-live (2026-10-23): the local feed is in scope and
    # its memory profile is proven (batched GPS, staging 554 trips/day). Set 0
    # to ship it off. This only SEEDS the setting: once saved from the ETL
    # Monitor (or its /tta/sync/etl/local/enable|disable API) the DB value wins.
    TMS_LOCAL_SYNC_ENABLED: bool = os.getenv("TMS_LOCAL_SYNC_ENABLED", "1") == "1"
    TMS_LOCAL_SYNC_INTERVAL_MINUTES: int = int(
        os.getenv("TMS_LOCAL_SYNC_INTERVAL_MINUTES", "60"))
    TMS_LOCAL_SYNC_LOOKBACK_MINUTES: int = int(
        os.getenv("TMS_LOCAL_SYNC_LOOKBACK_MINUTES", "180"))

    @property
    def TMS_LOCAL_SYNC_READY(self) -> bool:
        """True when enough is configured to log in and pull the local feed.

        Deliberately NOT TMS_SYNC_READY: that also requires TMS_ENTITY_IDS,
        which the local report does not use — it is one flat report for the
        whole account, scoped by the credentials rather than by an entity in
        the path. Reusing the zonal check would make the local feed
        un-runnable on an account that only has local trips.
        """
        return bool(
            self.TMS_AUTH_URL and self.TMS_API_BASE_URL
            and self.TMS_USERNAME and self.TMS_AUTH_KEY
            and self.TMS_LOCAL_TRIP_ENDPOINT
        )

    @property
    def TMS_ENTITY_ID_LIST(self) -> list[int]:
        out = []
        for part in self.TMS_ENTITY_IDS.split(","):
            part = part.strip()
            if part:
                try:
                    out.append(int(part))
                except ValueError:
                    pass
        return out
    # Schedule (these are DEFAULTS/seed values — the live schedule is stored in
    # the DB via tta_sync_config and editable from the ETL screen at runtime).
    TMS_SYNC_ENABLED: bool = os.getenv("TMS_SYNC_ENABLED", "0") == "1"
    TMS_SYNC_INTERVAL_MINUTES: int = int(os.getenv("TMS_SYNC_INTERVAL_MINUTES", "60"))
    # Overlap window: each run re-fetches from (watermark - lookback) so no
    # record slips through the gap between runs. DB dedup absorbs the overlap.
    TMS_SYNC_LOOKBACK_MINUTES: int = int(os.getenv("TMS_SYNC_LOOKBACK_MINUTES", "30"))
    # Hard ceiling on how much time ONE run may cover. Applies to both feeds.
    #
    # The window is (watermark - lookback) .. now, so a sync that has been off
    # for a month asks for a month in a single tick. On 2026-08-31 the zonal
    # watermark sat at 2026-08-01: switching the schedule back on would have
    # attempted 30.6 days, roughly 92,000 trips at one GPS request each.
    #
    # Capping moves the window END, never the start, so no window is ever
    # skipped: a backlogged feed advances at most this far per run and walks
    # forward until it catches up. 0 disables the cap.
    TMS_SYNC_MAX_WINDOW_HOURS: int = int(os.getenv("TMS_SYNC_MAX_WINDOW_HOURS", "24"))
    # Late-close recheck. Both eTrans feeds filter on DEPARTURE time and return
    # only CLOSED trips, so a trip appears in the feed only once it closes —
    # which is usually after its departure has left the sync window. Measured
    # 2026-10-18: 81% of zonal records (1,237, 10-14 Oct) close on a later date
    # than they depart, up to 8 days later; 25 of 475 local trips departing
    # 17 Oct 13:00 .. 18 Oct 14:00 were missing after the window was synced.
    # Each run therefore re-asks for departures this far back and ingests only
    # the (trip_no, trip_seq) not already stored. 0 disables.
    # Sized to the longest close seen (departures 9-18 Oct, measured 2026-10-23):
    # zonal up to 268h (2 of 2,424 past 10 days), local up to 168h (7 of 5,572
    # past 96h). Anything later still is caught by the nightly reconcile.
    TMS_SYNC_RECHECK_DAYS: int = int(os.getenv("TMS_SYNC_RECHECK_DAYS", "12"))
    TMS_LOCAL_RECHECK_HOURS: int = int(os.getenv("TMS_LOCAL_RECHECK_HOURS", "168"))
    # Which delivery a multi-drop trip's header takes its values from. eTrans
    # sends one record per delivery and they can differ in booking time, closing
    # time and close reason. Defaults (agreed 2026-10-18, pending confirmation
    # against the eTrans screen):
    #   TRIP_HEADER_BOOKING = earliest | first | last   (first/last = by trip_seq)
    #   TRIP_HEADER_CLOSE   = latest   | first | last   (close reason follows it)
    # Change, then run scripts/apply_trip_header_rule.py to re-derive stored trips.
    TRIP_HEADER_BOOKING: str = os.getenv("TRIP_HEADER_BOOKING", "earliest").strip().lower()
    TRIP_HEADER_CLOSE: str = os.getenv("TRIP_HEADER_CLOSE", "latest").strip().lower()

    @property
    def TMS_SYNC_READY(self) -> bool:
        """True when enough is configured to log in and fetch."""
        return bool(
            self.TMS_AUTH_URL and self.TMS_API_BASE_URL
            and self.TMS_USERNAME and self.TMS_AUTH_KEY
            and self.TMS_ENTITY_ID_LIST
        )

    # --- Logging ---
    LOG_LEVEL: str = os.getenv("LOG_LEVEL", "INFO")
    LOG_FORMAT: str = os.getenv(
        "LOG_FORMAT",
        "%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )

    # --- Misc ---
    OPENAI_API_KEY: str = os.getenv("OPENAI_API_KEY", "")

    # --- Azure OpenAI (LLM insight layer) ---
    # Used by backend/app/services/llm_insights.py to narrate GPS analyses.
    # Leave AZURE_OPENAI_API_KEY empty to fall back to a rule-based narrative.
    AZURE_OPENAI_API_KEY: str = os.getenv("AZURE_OPENAI_API_KEY", "")
    AZURE_OPENAI_ENDPOINT: str = os.getenv("AZURE_OPENAI_ENDPOINT", "")
    AZURE_OPENAI_CHAT_DEPLOYMENT_NAME: str = os.getenv(
        "AZURE_OPENAI_CHAT_DEPLOYMENT_NAME", "gpt-4.1"
    )
    AZURE_OPENAI_EMBEDDING_DEPLOYMENT_NAME: str = os.getenv(
        "AZURE_OPENAI_EMBEDDING_DEPLOYMENT_NAME", "text-embedding-3-small"
    )
    AZURE_OPENAI_VERSION: str = os.getenv("AZURE_OPENAI_VERSION", "2024-12-01-preview")

    @property
    def AZURE_OPENAI_READY(self) -> bool:
        return bool(self.AZURE_OPENAI_API_KEY and self.AZURE_OPENAI_ENDPOINT)

    # --- Subscription / API auth ---
    # Comma-separated list of "key:tier:client_name" entries.
    # Example: ML_API_KEYS="abc123:pro:acme,xyz789:basic:beta_co"
    # Tiers: basic | pro | enterprise (see config/api_keys.py for tier→model map)
    ML_API_KEYS: str = os.getenv("ML_API_KEYS", "")
    # If empty/"0", auth is disabled (useful for local dev). Set to "1" in prod.
    ML_API_AUTH_ENABLED: bool = os.getenv("ML_API_AUTH_ENABLED", "0") == "1"

    @property
    def PROJECT_ROOT(self) -> Path:
        return PROJECT_ROOT


settings = Settings()
