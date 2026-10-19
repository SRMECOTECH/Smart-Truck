"""Shared helper for the KPI proof scripts.

Each check_*.py compares what the live API returns with an independent SQL
recomputation from the raw tables, prints one line per KPI and exits 1 if any
check fails. Read-only: never writes to the database.

    python scripts/kpi_checks/run_all.py          # every area
    python scripts/kpi_checks/check_01_dashboard.py
    KPI_API=http://host:8090 python ...           # another backend
"""
import json
import math
import os
import sys
import time
import urllib.parse
import urllib.request

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..")))
from config.database import get_connection  # noqa: E402

# lane names contain "→"; a cp1252 console would crash on print
sys.stdout.reconfigure(errors="backslashreplace")
API = os.getenv("KPI_API", "http://127.0.0.1:8090").rstrip("/")
_conn = None
_results = []


def api(path: str, **params):
    """GET /api/v1<path> and return parsed JSON. None-valued params are dropped."""
    q = urllib.parse.urlencode({k: v for k, v in params.items() if v is not None}, doseq=True)
    url = f"{API}/api/v1{path}" + (f"?{q}" if q else "")
    for attempt in range(4):  # the dev server drops connections while a sync runs
        try:
            with urllib.request.urlopen(url, timeout=600) as r:
                return json.loads(r.read())
        except (ConnectionResetError, ConnectionAbortedError) as e:
            if attempt == 3:
                raise
            print(f"retry {url}: {e}")
            time.sleep(5)


def sql(query: str, args=()):
    """Run a read-only query; returns the list of row dicts."""
    global _conn
    if _conn is None:
        _conn = get_connection()
    with _conn.cursor() as cur:
        cur.execute(query, args)
        return cur.fetchall()


def one(query: str, args=()):
    """First column of the first row."""
    rows = sql(query, args)
    return next(iter(rows[0].values())) if rows else None


def _num(v):
    if v is None or isinstance(v, bool):
        return v
    try:
        return float(v)
    except (TypeError, ValueError):
        return v


def check(name: str, api_value, sql_value, tol: float = 0.0):
    """Record API vs independent SQL. Numbers match within `tol` (absolute);
    anything else must be equal. None only matches None."""
    a, s = _num(api_value), _num(sql_value)
    if isinstance(a, float) and isinstance(s, float):
        ok = (math.isnan(a) and math.isnan(s)) or abs(a - s) <= tol + 1e-9
    else:
        ok = a == s
    _results.append(ok)
    print(f"{'MATCH   ' if ok else 'MISMATCH'} | {name} | API={api_value} | SQL={sql_value}"
          + (f" | tol={tol}" if tol else ""))
    return ok


def done():
    bad = _results.count(False)
    print(f"-- {len(_results) - bad}/{len(_results)} matched")
    sys.exit(1 if bad else 0)
