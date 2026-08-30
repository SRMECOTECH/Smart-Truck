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

    # --- Data lifecycle (scale: ~3000 trips/day) ---
    # GPS pings for trips that ENDED more than this many days ago are
    # archived to compressed files and deleted from MySQL.
    GPS_RETENTION_DAYS: int = int(os.getenv("GPS_RETENTION_DAYS", "180"))
    BACKUP_DIR: str = os.getenv("BACKUP_DIR", str(PROJECT_ROOT / "backups"))
    BACKUP_KEEP: int = int(os.getenv("BACKUP_KEEP", "14"))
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
    # Ships DISABLED. The local feed runs ~529 closed trips/day against the
    # zonal feed's 5,882 total, and GPS is one request per trip — enable only
    # after a supervised backfill has shown the memory profile is sane.
    TMS_LOCAL_SYNC_ENABLED: bool = os.getenv("TMS_LOCAL_SYNC_ENABLED", "0") == "1"
    TMS_LOCAL_SYNC_INTERVAL_MINUTES: int = int(
        os.getenv("TMS_LOCAL_SYNC_INTERVAL_MINUTES", "60"))
    TMS_LOCAL_SYNC_LOOKBACK_MINUTES: int = int(
        os.getenv("TMS_LOCAL_SYNC_LOOKBACK_MINUTES", "180"))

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
