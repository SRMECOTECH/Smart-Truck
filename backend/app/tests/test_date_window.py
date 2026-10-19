"""Date-window semantics: every endpoint must bound `date_to` the same way.

Regression guard for the partner report "/trips returns fewer trips than the
KPIs for the same window": /trips compared `trip_start <= date_to`, which for a
plain YYYY-MM-DD resolves to midnight and silently drops the whole final day,
while every aggregate uses `< date_to + 1 day`. Both always filtered trip_start
— only the end bound differed.
"""
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.app.api import dashboard, trips
from backend.app.core.sql import date_frags


# ----------------------------------------------------------------------
# Pure helper
# ----------------------------------------------------------------------

def test_date_to_is_inclusive_of_the_whole_final_day():
    """`date_to` names a day, not a midnight instant."""
    frags = date_frags("trip_start", "", "2026-08-21")
    clause, params = frags[0]
    assert clause == "trip_start < DATE_ADD(%s, INTERVAL 1 DAY)"
    assert params == ["2026-08-21"]


def test_date_from_is_inclusive_from_midnight():
    frags = date_frags("trip_start", "2026-08-20", "")
    assert frags[0] == ("trip_start >= %s", ["2026-08-20"])


def test_empty_bounds_drop_out():
    assert date_frags("trip_start", "", "") == []


def test_alias_is_carried_through():
    clause, _ = date_frags("t.trip_start", "2026-08-20", "")[0]
    assert clause == "t.trip_start >= %s"


# ----------------------------------------------------------------------
# Endpoint reconciliation (needs the local analytics DB)
# ----------------------------------------------------------------------

@pytest.fixture(scope="module")
def client(db_available):
    # Minimal app: routers only, so the test does not start the sync scheduler
    # or run the DB bootstrap that main.py's lifespan performs.
    app = FastAPI()
    app.include_router(dashboard.router, prefix="/api/v1")
    app.include_router(trips.router, prefix="/api/v1")
    return TestClient(app)


@pytest.fixture(scope="module")
def window(client):
    """A window ending on the newest day that has trips, so the final-day
    boundary is actually exercised."""
    r = client.get("/api/v1/trips", params={"limit": 1})
    if r.status_code != 200 or not r.json()["data"]:
        pytest.skip("no trips in the local analytics DB")
    newest = r.json()["data"][0]["trip_start"][:10]
    return {"date_from": "1970-01-01", "date_to": newest}


def test_trip_list_total_reconciles_with_fleet_summary(client, window):
    """The list and the KPI must count the same rows over the same window. The
    list is one row per delivery (eTrans record), so it matches Deliveries."""
    listed = client.get("/api/v1/trips", params={**window, "limit": 1}).json()["total"]
    summary = client.get("/api/v1/dashboard/summary", params=window).json()
    assert listed == summary["total_deliveries"]
    assert summary["total_trips"] <= summary["total_deliveries"]


def test_final_day_trips_are_listed(client, window):
    """Trips that started on `date_to` itself must appear in the list."""
    rows = client.get(
        "/api/v1/trips", params={**window, "limit": 100, "page": 1}
    ).json()["data"]
    assert any(r["trip_start"][:10] == window["date_to"] for r in rows), (
        f"no trip starting on {window['date_to']} was returned — "
        "the final day of the window was dropped"
    )
