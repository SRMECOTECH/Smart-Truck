"""Per departure day, per feed: eTrans trip/delivery count vs the app's. Read-only.

The app count is deliveries (tta_trip_legs) whose own departure falls on that
day, and the distinct trip numbers among them. eTrans is asked for the same day
the way the sync asks. The Trips page tiles (/tta/trips) and the dashboard
cards (/tta/dashboard/kpis) for a one-day filter must show the same counts.

Usage: python scripts/kpi_checks/check_daily_counts.py [--from 2026-10-15] [--to 2026-10-25] [--scope ZONAL|LOCAL]
Exit code 1 if any day differs.
"""
import argparse
import sys
from datetime import date, datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from config.database import get_connection  # noqa: E402
from backend.app.services.tta_api_sync import _collect_trips, leg_key  # noqa: E402
from backend.app.services.tta_local_sync import _collect_local_trips  # noqa: E402
from backend.app.services.tta_sync_config import effective_entity_ids, get_sync_config  # noqa: E402
from backend.app.services import tta_dashboard  # noqa: E402
from backend.app.api.tta import list_tta_trips  # noqa: E402
from backend.app.core.consignor import ConsignorScope  # noqa: E402


def screen_counts(conn, scope: str, day: date) -> tuple:
    """(trips, deliveries) as the Trips page and the dashboard show them."""
    t = list_tta_trips(page=1, page_size=1, search="", status="", date_from=str(day),
                       date_to=str(day), trip_scope=scope, scope=ConsignorScope(), conn=conn)
    k = tta_dashboard.kpis(conn, {"date_from": str(day), "date_to": str(day), "trip_scopes": [scope],
                                  "trip_scope": scope, "gps_target": 90.0})["current"]
    return (t["kpis"]["total_trips"], t["total"]), (k.get("trips", 0), k.get("deliveries", 0))


def etrans_legs(conn, scope: str, day: date) -> set:
    start = datetime.combine(day, datetime.min.time())
    if scope == "ZONAL":
        recs = _collect_trips(start, start, effective_entity_ids(get_sync_config(conn)))
    else:
        recs = _collect_local_trips(start, start + timedelta(days=1))
    return {k for k in (leg_key(r) for r in recs) if k}


def app_legs(conn, scope: str, day: date) -> set:
    with conn.cursor() as cur:
        cur.execute("""SELECT l.i_trip_no, l.i_trip_seq FROM tta_trip_legs l
                       JOIN tta_trips t ON t.i_trip_no = l.i_trip_no
                       WHERE t.s_trip_scope = %s AND l.dt_trip_start >= %s
                         AND l.dt_trip_start < %s + INTERVAL 1 DAY""", (scope, day, day))
        return {(int(r["i_trip_no"]), int(r["i_trip_seq"])) for r in cur.fetchall()}


def first_day(conn, scope: str) -> date:
    with conn.cursor() as cur:
        cur.execute("SELECT MIN(l.dt_trip_start) d FROM tta_trip_legs l JOIN tta_trips t "
                    "USING (i_trip_no) WHERE t.s_trip_scope = %s", (scope,))
        return cur.fetchone()["d"].date()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--from", dest="frm")
    ap.add_argument("--to", default=str(date.today() - timedelta(days=1)))
    ap.add_argument("--scope", choices=["ZONAL", "LOCAL"])
    a = ap.parse_args()
    conn = get_connection()
    bad = 0
    for scope in ([a.scope] if a.scope else ["ZONAL", "LOCAL"]):
        d = date.fromisoformat(a.frm) if a.frm else first_day(conn, scope)
        last = date.fromisoformat(a.to)
        print(f"\n{scope}\n{'day':12}{'eTrans trips':>13}{'app trips':>10}{'eTrans dlv':>11}{'app dlv':>8}  result")
        while d <= last:
            e, s = etrans_legs(conn, scope, d), app_legs(conn, scope, d)
            et, at = {k[0] for k in e}, {k[0] for k in s}
            trips_page, dash = screen_counts(conn, scope, d)
            want = (len(et), len(e))
            ok = e == s and trips_page == want and dash == want
            bad += not ok
            note = "match" if ok else (f"MISSING {sorted(e - s)[:8]}  EXTRA {sorted(s - e)[:8]}  "
                                       f"Trips page {trips_page}  dashboard {dash}")
            print(f"{d!s:12}{len(et):>13}{len(at):>10}{len(e):>11}{len(s):>8}  {note}")
            d += timedelta(days=1)
    print("\nALL DAYS MATCH" if not bad else f"\n{bad} day(s) differ")
    sys.exit(1 if bad else 0)


if __name__ == "__main__":
    main()
