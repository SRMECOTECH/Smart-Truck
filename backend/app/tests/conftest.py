"""Shared fixtures.

The endpoint tests here exercise real SQL against the local analytics DB.
`TestClient` defaults to `raise_server_exceptions=True`, so a connection
failure propagates out of `client.get(...)` as an exception before any status
code exists — an in-test `if r.status_code != 200: skip` can never run. Any
machine without the DB would see hard errors instead of skips, hiding the
pure-function tests that are still meaningful there. So probe the connection
once per session and skip cleanly when it is absent.
"""
import pytest


@pytest.fixture(scope="session")
def db_available():
    """Skip the whole test if the local analytics DB is unreachable."""
    try:
        from backend.app.core.database import get_connection
        conn = get_connection()
    except Exception as exc:  # driver missing, server down, bad credentials
        pytest.skip(f"local analytics DB not reachable: {type(exc).__name__}")
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT 1")
    except Exception as exc:
        pytest.skip(f"local analytics DB not queryable: {type(exc).__name__}")
    finally:
        try:
            conn.close()
        except Exception:
            pass
    return True
