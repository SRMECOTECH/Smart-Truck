"""
Screen-editable ETL sync configuration, persisted in MySQL (app_settings).

The live schedule (enabled / interval / lookback) is stored here so it can be
changed from the ETL screen at runtime without touching .env or restarting.
The .env TMS_SYNC_* values act only as the initial seed/defaults.

Entity ids: sourced from .env (TMS_ENTITY_IDS) for now. This store also
accepts an optional `entity_ids` override so they can be persisted in the DB
later — when empty, the .env list is used.
"""

import logging

from config.settings import settings
from backend.app.services.tta_config import get_setting, save_setting

logger = logging.getLogger(__name__)

CONFIG_KEY = "tta_sync_config"


def _defaults() -> dict:
    """Seed values from .env — used until a row is saved from the screen."""
    return {
        "enabled": settings.TMS_SYNC_ENABLED,
        "interval_minutes": settings.TMS_SYNC_INTERVAL_MINUTES,
        "lookback_minutes": settings.TMS_SYNC_LOOKBACK_MINUTES,
        "entity_ids": [],   # empty => fall back to .env TMS_ENTITY_IDS
        "paused": False,    # schedule held from the ETL Monitor; resume restarts it
    }


# The LOCAL feed, same idea: .env seeds it, the ETL Monitor changes it at
# runtime. Before 2026-10-23 it was .env-only and needed a restart to switch.
LOCAL_CONFIG_KEY = "tta_local_sync_config"


def _local_defaults() -> dict:
    return {
        "enabled": settings.TMS_LOCAL_SYNC_ENABLED,
        "interval_minutes": settings.TMS_LOCAL_SYNC_INTERVAL_MINUTES,
        "lookback_minutes": settings.TMS_LOCAL_SYNC_LOOKBACK_MINUTES,
        "paused": False,
    }


def get_local_config(conn) -> dict:
    return get_setting(conn, LOCAL_CONFIG_KEY, _local_defaults())


def save_local_config(conn, cfg: dict) -> dict:
    out = dict(get_setting(conn, LOCAL_CONFIG_KEY, _local_defaults()))
    _apply_common(out, cfg)
    save_setting(conn, LOCAL_CONFIG_KEY, out)
    logger.info("LOCAL sync config saved: %s", out)
    return out


def _apply_common(out: dict, cfg: dict) -> None:
    """enabled / paused / interval / lookback, validated (shared by both feeds)."""
    for flag in ("enabled", "paused"):
        if flag in cfg:
            out[flag] = bool(cfg[flag])
    if "interval_minutes" in cfg:
        try:
            iv = int(cfg["interval_minutes"])
        except (TypeError, ValueError):
            raise ValueError("interval_minutes must be an integer")
        if not (1 <= iv <= 10080):  # 1 min .. 1 week
            raise ValueError("interval_minutes must be between 1 and 10080")
        out["interval_minutes"] = iv
    if "lookback_minutes" in cfg:
        try:
            lb = int(cfg["lookback_minutes"])
        except (TypeError, ValueError):
            raise ValueError("lookback_minutes must be an integer")
        if not (0 <= lb <= 100000):
            raise ValueError("lookback_minutes must be >= 0")
        out["lookback_minutes"] = lb


def get_sync_config(conn) -> dict:
    """Effective config: DB row merged over .env-derived defaults."""
    return get_setting(conn, CONFIG_KEY, _defaults())


def save_sync_config(conn, cfg: dict) -> dict:
    """Validate + persist the screen-edited config. Returns the stored value."""
    defaults = _defaults()
    stored = get_setting(conn, CONFIG_KEY, defaults)

    out = dict(stored)
    _apply_common(out, cfg)

    if "entity_ids" in cfg and cfg["entity_ids"] is not None:
        ids = cfg["entity_ids"]
        if isinstance(ids, str):
            ids = [p.strip() for p in ids.split(",")]
        cleaned = []
        for i in ids:
            try:
                cleaned.append(int(i))
            except (TypeError, ValueError):
                raise ValueError(f"entity id '{i}' is not an integer")
        out["entity_ids"] = cleaned

    save_setting(conn, CONFIG_KEY, out)
    logger.info("ETL sync config saved: %s", out)
    return out


def effective_entity_ids(cfg: dict) -> list[int]:
    """Entity ids to pull: DB override if set, else .env TMS_ENTITY_IDS."""
    ids = cfg.get("entity_ids") or []
    return ids if ids else settings.TMS_ENTITY_ID_LIST
