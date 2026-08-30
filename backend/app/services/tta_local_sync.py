"""Local trip sync — the second eTrans feed.

Mirrors tta_api_sync's shape (fetch trips, fetch each trip's GPS, ingest in
bounded batches, advance a watermark) but against
/vehicle/track/tripDetailsTtaLocalReport, which differs in three ways:

  * one flat report for the whole account, not one POST per entity;
  * a fromDate/toDate window carrying a time, not a bare date;
  * ~529 closed trips a day, roughly two orders of magnitude more than the
    zonal feed — so this module never uses the unbounded fetch_blocks().
"""
import logging
from datetime import datetime

from config.settings import settings
from backend.app.services.tta_api_sync import _request, _url

logger = logging.getLogger(__name__)

# Phase one ingests closed trips only. Open trips would break the invariant
# that every row in tta_trips is a finished journey — see the design spec §11.
CLOSED = "C"
OPEN = "O"


def fetch_local_trips(from_dt: datetime, to_dt: datetime,
                      status: str = CLOSED) -> list[dict]:
    """POST the local trip report for one window -> list of trip records."""
    fmt = settings.TMS_LOCAL_TRIP_DATE_FORMAT
    payload = {
        "fromDate": from_dt.strftime(fmt),
        "toDate": to_dt.strftime(fmt),
        "tripStatus": status,
    }
    data = _request("POST", _url(settings.TMS_LOCAL_TRIP_ENDPOINT),
                    kind="trips_local", json=payload)
    return data if isinstance(data, list) else []
