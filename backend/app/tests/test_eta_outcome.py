"""ETA compliance must reflect a real arrival, never an administrative closure.

Regression guard for the partner report "eta_met = 1 on trips that never
departed": eta_met was computed from `trip_end`, which falls back to the
closing stamp when no arrival was recorded. An admin closure ("NEW TRIP FOUND",
"TRIP CLOSE BY GRN") lands minutes after booking, comfortably inside a
long-haul ETA, so void trips were stored as on-time deliveries.
"""
import pathlib
import re
from datetime import datetime, timedelta

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.app.api import trips, tta_dashboard
from backend.app.services.trip_metrics import eta_outcome

ETA = datetime(2026, 8, 21, 12, 0, 0)


# ----------------------------------------------------------------------
# The rule itself
# ----------------------------------------------------------------------

def test_no_arrival_means_unknown_not_on_time():
    """The reported bug: a trip that never arrived scored as delivered."""
    assert eta_outcome(None, ETA) == (None, None)


def test_no_arrival_is_not_reported_as_late_either():
    """NULL, not 0 — an unknown outcome must not count against the carrier."""
    eta_met, _ = eta_outcome(None, ETA)
    assert eta_met is None, "unknown outcome must be NULL, not 0 (= late)"


def test_arrival_before_eta_is_on_time():
    assert eta_outcome(ETA - timedelta(hours=2), ETA) == (1, 0.0)


def test_arrival_exactly_on_eta_is_on_time():
    assert eta_outcome(ETA, ETA) == (1, 0.0)


def test_late_arrival_records_the_delay():
    assert eta_outcome(ETA + timedelta(minutes=90), ETA) == (0, 90.0)


def test_missing_eta_leaves_the_outcome_unknown():
    assert eta_outcome(ETA, None) == (None, None)


# ----------------------------------------------------------------------
# Rate denominators
# ----------------------------------------------------------------------

# `SUM(eta_met = 1) / COUNT(*)` counts unknown-outcome trips as late. The rate
# must divide by COUNT(eta_met), which skips NULLs — matching the TTA
# dashboard, whose _otd() drops NaN before averaging.
_BAD_DENOMINATOR = re.compile(r"eta_met.*?/\s*(?:NULLIF\()?COUNT\(\*\)")

_LIVE_TREES = ["backend/app", "ml_service", "scripts", "migrations"]


def _live_sources():
    """Every shipped .py that can build an OTD rate — tests excluded, since
    this module quotes the anti-pattern in order to describe it."""
    root = pathlib.Path(__file__).resolve().parents[3]
    here = pathlib.Path(__file__).parent
    for tree in _LIVE_TREES:
        for f in sorted((root / tree).rglob("*.py")):
            if here not in f.parents:
                yield f


def test_no_otd_rate_divides_by_total_trips():
    offenders = [
        f"{f.name}:{i}: {ln.strip()}"
        for f in _live_sources()
        for i, ln in enumerate(f.read_text(encoding="utf-8").split("\n"), 1)
        if not ln.strip().startswith(("#", "--")) and _BAD_DENOMINATOR.search(ln)
    ]
    assert not offenders, (
        "OTD rate divided by COUNT(*), which counts trips with no recorded "
        "arrival as late. Use COUNT(eta_met):\n  " + "\n  ".join(offenders)
    )


# ----------------------------------------------------------------------
# Outcome context on the API (needs the local analytics DB)
# ----------------------------------------------------------------------

@pytest.fixture(scope="module")
def client(db_available):
    app = FastAPI()
    app.include_router(trips.router, prefix="/api/v1")
    app.include_router(tta_dashboard.router, prefix="/api/v1")
    return TestClient(app)


def test_trip_list_exposes_outcome_context(client):
    """eta_met alone can't distinguish 'delivered on time' from 'closed
    without running' — consumers need the reason too."""
    rows = client.get("/api/v1/trips", params={"limit": 1}).json()["data"]
    if not rows:
        pytest.skip("no trips in the local analytics DB")
    assert "delivery_status" in rows[0]
    assert "trip_closed_reason" in rows[0]


def test_tta_records_expose_the_close_reason(client):
    r = client.get("/api/v1/tta/dashboard/records", params={"limit": 1}).json()
    if not r["rows"]:
        pytest.skip("no TTA records in the local analytics DB")
    assert "trip_closed_reason" in r["rows"][0]


def test_eta_at_or_before_dispatch_is_unknown():
    # the feed sometimes copies dt_trip_start into dt_trip_eta
    assert eta_outcome(ETA + timedelta(seconds=10), ETA, ETA) == (None, None)
    assert eta_outcome(ETA, ETA, ETA + timedelta(hours=1)) == (None, None)
    assert eta_outcome(ETA, ETA, ETA - timedelta(hours=1)) == (1, 0.0)
