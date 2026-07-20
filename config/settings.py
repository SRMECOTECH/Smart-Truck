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
