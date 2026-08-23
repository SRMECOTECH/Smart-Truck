"""A trip that never arrived must carry no journey metrics.

Regression guard for fabricated trip data: `trip_end` fell back to the
administrative closing stamp when no arrival was recorded, so duration (and any
speed derived from it) described a journey that never happened — up to 6.6 days
of invented transit, which then flowed into every lane/driver/vehicle average
and into the duration model's training labels.
"""
import pathlib
import re
from datetime import datetime, timedelta

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.app.api import trips
from backend.app.services.trip_metrics import journey_metrics

START = datetime(2026, 8, 20, 6, 0, 0)


# ----------------------------------------------------------------------
# The rule itself
# ----------------------------------------------------------------------

def test_no_arrival_means_no_duration_and_no_speed():
    """The reported bug: a voided trip carried a full journey time."""
    assert journey_metrics(START, None, 450.0) == (None, None)


def test_no_arrival_is_not_reported_as_a_zero_length_trip():
    """NULL, not 0 — AVG() skips NULL but would average a 0 in."""
    duration, speed = journey_metrics(START, None, 450.0)
    assert duration is None and speed is None


def test_real_arrival_gives_duration_and_speed():
    assert journey_metrics(START, START + timedelta(hours=9), 450.0) == (540.0, 50.0)


def test_speed_needs_distance_but_duration_does_not():
    """Missing trip_km must not suppress a duration we genuinely know."""
    assert journey_metrics(START, START + timedelta(hours=9), None) == (540.0, None)


def test_zero_distance_yields_no_speed():
    assert journey_metrics(START, START + timedelta(hours=9), 0) == (540.0, None)


def test_arrival_before_departure_is_rejected_as_corrupt():
    assert journey_metrics(START, START - timedelta(hours=1), 450.0) == (None, None)


def test_missing_departure_leaves_the_journey_unknown():
    assert journey_metrics(None, START + timedelta(hours=9), 450.0) == (None, None)


# ----------------------------------------------------------------------
# No path may reintroduce the closing-stamp fallback
# ----------------------------------------------------------------------

# The historical forms of the bug, in all three ingestion dialects:
#   trip_end = ata_in if ata_in is not None else trip_end_raw
#   trip_end = ata_in if ata_in is not None else trip_row["dt_trip_end"]
#   df["trip_end_final"] = df["dt_trip_ata_parsed"].fillna(df["dt_trip_end_parsed"])
_CLOSE_STAMP_FALLBACK = re.compile(
    r"else\s+\S*trip_end_raw|else\s+.*dt_trip_end|fillna\([^)]*dt_trip_end"
)

_LIVE_TREES = ["backend/app", "ml_service", "scripts", "migrations"]


def _live_sources():
    """Every shipped .py that could derive a journey — tests excluded, since
    this module quotes the anti-pattern in order to describe it."""
    root = pathlib.Path(__file__).resolve().parents[3]
    here = pathlib.Path(__file__).parent
    for tree in _LIVE_TREES:
        for f in sorted((root / tree).rglob("*.py")):
            if here not in f.parents:
                yield f


def test_arrival_never_falls_back_to_the_closing_stamp():
    offenders = [
        f"{f.name}:{i}: {ln.strip()}"
        for f in _live_sources()
        for i, ln in enumerate(f.read_text(encoding="utf-8").split("\n"), 1)
        if not ln.strip().startswith(("#", "--")) and _CLOSE_STAMP_FALLBACK.search(ln)
    ]
    assert not offenders, (
        "a trip's arrival fell back to the administrative closing stamp, which "
        "invents a journey for trips that never ran:\n  " + "\n  ".join(offenders)
    )


# ----------------------------------------------------------------------
# API invariant (needs the local analytics DB)
# ----------------------------------------------------------------------

@pytest.fixture(scope="module")
def client(db_available):
    app = FastAPI()
    app.include_router(trips.router, prefix="/api/v1")
    return TestClient(app)


def test_listed_trips_never_report_a_journey_without_an_arrival(client):
    rows = client.get("/api/v1/trips", params={"limit": 100}).json()["data"]
    if not rows:
        pytest.skip("no trips in the local analytics DB")
    bad = [r["dispatch_entry_no"] for r in rows
           if r["trip_end"] is None and r["trip_duration_minutes"] is not None]
    assert not bad, f"duration reported for trips with no arrival: {bad}"


# ----------------------------------------------------------------------
# The vectorized bulk loader must agree with the shared scalar rule
# ----------------------------------------------------------------------

def test_fast_migrate_matches_the_shared_rule():
    """fast_migrate computes duration over whole columns for speed, so it cannot
    call journey_metrics per row — and duplicated arithmetic is exactly how the
    four ingestion paths drifted apart. Pin the real function to the real rule."""
    pd = pytest.importorskip("pandas")
    from migrations.fast_migrate import duration_minutes

    start = pd.Timestamp(START)
    cases = [
        (start, start + pd.Timedelta(hours=9)),   # normal arrival
        (start, pd.NaT),                          # never arrived
        (pd.NaT, start + pd.Timedelta(hours=9)),  # no departure
        (start, start - pd.Timedelta(hours=1)),   # arrival before departure
        (start, start),                           # zero-length
    ]
    bulk = duration_minutes(pd.Series([c[0] for c in cases]),
                            pd.Series([c[1] for c in cases]))
    scalar = [journey_metrics(None if pd.isna(s_) else s_,
                              None if pd.isna(e) else e, None)[0]
              for s_, e in cases]

    for i, (got, want) in enumerate(zip(bulk.tolist(), scalar)):
        got = None if pd.isna(got) else round(float(got), 2)
        assert got == want, f"case {i}: bulk loader gave {got}, shared rule gave {want}"
