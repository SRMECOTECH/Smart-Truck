"""
Compare what eTrans returns for a date range with what the ETL stored.

Read-only: it calls the eTrans trip API (the same fetch_trips the sync uses)
and reads tta_trips / tta_trip_legs. Nothing is written.

eTrans returns one record per DELIVERY, so a multi-drop trip comes back as
several records sharing trip_no with trip_seq 1, 2, ... The app keeps one
tta_trips row per trip_no and one tta_trip_legs row per (trip_no, trip_seq).
So "records" are compared with legs and "distinct trip_no" with trips.

Values are normalised with the ingestion's own clean()/parse_dt() before
comparing, so 'NA' vs NULL and '17-10-2026 16:26:15' vs a DATETIME are not
reported as differences.

Both feeds filter on DEPARTURE date/time and return closed trips only, so
--from/--to select trips by departure, exactly as the Postman call does.

Usage:
  python scripts/compare_etrans.py --from 2026-10-16 --to 2026-10-17
  python scripts/compare_etrans.py --from 2026-10-16 --to 2026-10-17 --entity 540 --csv diff.csv
  python scripts/compare_etrans.py --scope LOCAL --from 2026-10-17 --to 2026-10-17
  python scripts/compare_etrans.py --from 2026-10-16 --to 2026-10-18 --kpis   # + headline KPIs

--kpis works the headline KPIs out from the eTrans records directly (one per
delivery, the way eTrans lists them) and compares them with the app's live
/api/v1/tta/dashboard/kpis for the same departure window and feed. Only the
value parsers are shared with the app (duration text -> minutes etc.); the
field comparison above is what proves those parsers right.
"""

import argparse
import csv
import sys
from collections import Counter
from datetime import datetime
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

from datetime import timedelta

from backend.app.core.database import get_connection
from backend.app.services.tta_api_sync import fetch_trips, leg_key
from config.settings import settings
from backend.app.services.tta_ingestion import (clean, parse_delivery_delta_min, parse_dt,
                                                parse_duration_min, parse_float, pick_header_legs)
from backend.app.services.tta_local_sync import _collect_local_trips

# eTrans field -> tta_trips column. The same on every delivery of a trip.
TRIP_FIELDS = {
    "vehicle_no": "s_asset_id",
    "device_id": "s_device_id",
    "transporter": "s_trans_name",
    "trans_code": "i_trans_id",
    "origin": "s_org_node_name",
    "driver_name": "s_driver_name",
    "dept_date": "dt_trip_start",
}
# Header fields that can differ per delivery: the expected header value comes
# from the delivery TRIP_HEADER_BOOKING / TRIP_HEADER_CLOSE select.
RULE_FIELDS = {
    "booking_date": ("dt_booking", "booking"),
    "trip_closing_dt": ("dt_trip_end", "close"),
    "trip_closed_reason": ("s_close_reason", "close"),
}
# eTrans field -> tta_trip_legs column. These differ per delivery.
LEG_FIELDS = {
    "consignee": "s_cne_name",
    "destination": "s_dest_node_name",
    "invoice_no": "s_invoice",
    "store_entry_no": "s_store_entry_no",
    "booking_date": "dt_booking",
    "eta": "dt_trip_eta",
    "ata": "dt_trip_ata",
    "trip_closing_dt": "dt_trip_end",
    "trip_closed_reason": "s_close_reason",
    "delivery_date": "dt_delivery",
    "delivery_status": "s_delivery_status",
}
DATE_COLS = {"dt_booking", "dt_trip_start", "dt_trip_end", "dt_trip_eta",
             "dt_trip_ata", "dt_delivery"}


def norm(col, val):
    if col in DATE_COLS:
        if isinstance(val, datetime):
            return val.replace(microsecond=0)
        dt = parse_dt(val)
        return dt.replace(microsecond=0) if dt else None
    val = clean(val)
    return str(val).strip().casefold() if val not in (None, "") else None


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[1])
    ap.add_argument("--from", dest="frm", required=True, help="YYYY-MM-DD")
    ap.add_argument("--to", required=True, help="YYYY-MM-DD (inclusive, as in Postman)")
    ap.add_argument("--entity", type=int, default=540, help="eTrans consignor entity id (ZONAL)")
    ap.add_argument("--scope", choices=["ZONAL", "LOCAL"], default="ZONAL")
    ap.add_argument("--csv", help="write every field difference to this CSV")
    ap.add_argument("--kpis", action="store_true", help="also compare headline KPIs with the app")
    ap.add_argument("--legacy", action="store_true",
                    help="also compare the main Dashboard summary (legacy trips table) with eTrans")
    ap.add_argument("--api", default="http://localhost:8090", help="backend base URL for --kpis/--legacy")
    a = ap.parse_args()

    frm = datetime.strptime(a.frm, "%Y-%m-%d")
    to = datetime.strptime(a.to, "%Y-%m-%d")
    if a.scope == "ZONAL":
        recs = fetch_trips(a.entity, frm, to)
    else:
        # Local takes timestamps; the app's own collector normalises the
        # local field names onto the zonal ones used below.
        recs = _collect_local_trips(frm, to + timedelta(days=1))

    by_leg = {leg_key(r): r for r in recs if leg_key(r)}
    dup_legs = [k for k, n in Counter(leg_key(r) for r in recs).items() if n > 1]
    api_trips = {k[0] for k in by_leg}

    conn = get_connection()
    with conn.cursor() as cur:
        ids = ",".join(str(t) for t in api_trips) or "0"
        cur.execute(f"SELECT * FROM tta_trips WHERE i_trip_no IN ({ids})")
        db_trips = {r["i_trip_no"]: r for r in cur.fetchall()}
        cur.execute(f"SELECT * FROM tta_trip_legs WHERE i_trip_no IN ({ids})")
        db_legs = {(r["i_trip_no"], r["i_trip_seq"]): r for r in cur.fetchall()}
        # Trips the app holds for these departure dates that eTrans did not return.
        cur.execute("""SELECT i_trip_no FROM tta_trips
                       WHERE s_trip_scope = %s AND (%s = 'LOCAL' OR i_cnr_id = %s)
                         AND dt_trip_start >= %s AND dt_trip_start < %s + INTERVAL 1 DAY""",
                    (a.scope, a.scope, a.entity, frm, to))
        db_only = sorted({r["i_trip_no"] for r in cur.fetchall()} - api_trips)

    # The header each trip SHOULD have under the configured rule, computed from
    # the eTrans records with the app's own picker.
    expected_header = {}
    for trip_no in api_trips:
        legs = [{"i_trip_seq": s, "dt_booking": norm("dt_booking", r.get("booking_date")),
                 "dt_trip_end": norm("dt_trip_end", r.get("trip_closing_dt")), "rec": r}
                for (n, s), r in by_leg.items() if n == trip_no]
        b, c = pick_header_legs(legs, settings.TRIP_HEADER_BOOKING, settings.TRIP_HEADER_CLOSE)
        expected_header[trip_no] = {"booking": b["rec"], "close": c["rec"]}

    diffs = []
    for (trip_no, seq), r in sorted(by_leg.items()):
        t, leg = db_trips.get(trip_no), db_legs.get((trip_no, seq))
        if t is not None and seq == min(s for (n, s) in by_leg if n == trip_no):
            for f, col in TRIP_FIELDS.items():
                if norm(col, r.get(f)) != norm(col, t.get(col)):
                    diffs.append((trip_no, seq, "trip", f, r.get(f), t.get(col)))
            for f, (col, which) in RULE_FIELDS.items():
                want = expected_header[trip_no][which].get(f)
                if norm(col, want) != norm(col, t.get(col)):
                    diffs.append((trip_no, "rule", "trip", f, want, t.get(col)))
        if leg is not None:
            for f, col in LEG_FIELDS.items():
                if norm(col, r.get(f)) != norm(col, leg.get(col)):
                    diffs.append((trip_no, seq, "leg", f, r.get(f), leg.get(col)))

    missing_trips = sorted(api_trips - set(db_trips))
    missing_legs = sorted(set(by_leg) - set(db_legs))

    print(f"eTrans {a.scope}" + (f" entity {a.entity}" if a.scope == "ZONAL" else "")
          + f", departures {a.frm} .. {a.to}  (header rule: booking={settings.TRIP_HEADER_BOOKING}, "
          f"close={settings.TRIP_HEADER_CLOSE})")
    print(f"  records (deliveries)   eTrans {len(by_leg):>5}   app legs  {len(set(by_leg) & set(db_legs)):>5}")
    print(f"  distinct trip_no       eTrans {len(api_trips):>5}   app trips {len(set(db_trips)):>5}")
    print(f"  multi-drop trips       {sum(1 for n in Counter(k[0] for k in by_leg).values() if n > 1)}")
    if dup_legs:
        print(f"  DUPLICATE (trip_no, trip_seq) in eTrans: {dup_legs}")
    print(f"  trips missing in app:  {missing_trips or 'none'}")
    print(f"  legs missing in app:   {missing_legs or 'none'}")
    print(f"  app trips (same departure dates) not in eTrans: {db_only or 'none'}")

    by_field = Counter(d[3] for d in diffs)
    print(f"  field differences:     {len(diffs)}"
          + ("" if not diffs else "  (" + ", ".join(f"{k} {v}" for k, v in by_field.most_common()) + ")"))
    for d in diffs[:20]:
        print(f"    trip {d[0]} seq {d[1]} {d[2]}.{d[3]}: eTrans={d[4]!r}  app={d[5]!r}")
    if len(diffs) > 20:
        print(f"    ... {len(diffs) - 20} more (use --csv)")

    if a.csv:
        with open(a.csv, "w", newline="", encoding="utf-8") as fh:
            w = csv.writer(fh)
            w.writerow(["trip_no", "trip_seq", "level", "field", "etrans", "app"])
            w.writerows(diffs)
        print(f"  wrote {a.csv}")

    if a.kpis:
        compare_kpis(list(by_leg.values()), a)
    if a.legacy and a.scope == "ZONAL":
        compare_legacy(list(by_leg.values()), a)


def etrans_kpis(recs: list[dict]) -> dict:
    """Headline KPIs straight from eTrans records — one per delivery."""
    def mean(xs):
        xs = [x for x in xs if x is not None]
        return sum(xs) / len(xs) if xs else None

    def median(xs):
        xs = sorted(x for x in xs if x is not None)
        if not xs:
            return None
        m = len(xs) // 2
        return xs[m] if len(xs) % 2 else (xs[m - 1] + xs[m]) / 2

    transit, det, km, viol, upt, otd = [], [], [], [], [], []
    for r in recs:
        t = parse_duration_min(r.get("transit_time"))
        transit.append(t / 60 if t and t > 0 else None)
        d = parse_duration_min(r.get("detention"))
        released = parse_dt(r.get("ata_out")) is not None
        det.append(None if d is None or (d == 0 and not released) else d / 60)
        km.append(parse_float(r.get("distance_travelled")))
        v = r.get("speed_voilation", r.get("speed_violation"))
        viol.append(None if clean(v) is None else parse_float(v))
        upt.append(parse_float(r.get("up_time_per")))
        st = str(r.get("delivery_status") or "").lower()
        if "on time" in st:
            otd.append(1.0)
        elif "delay" in st:
            otd.append(0.0)
        else:
            dm = parse_delivery_delta_min(r.get("delivery_dur"))
            otd.append(None if dm is None else float(dm <= 0))
    up = lambda k: {str(clean(r.get(k))).strip().upper() for r in recs if clean(r.get(k))}
    known_km = [x for x in km if x is not None]
    known_v = [x for x in viol if x is not None]
    return {
        "deliveries": len(recs),
        "trips": len({leg_key(r)[0] for r in recs}),
        "transporters": len(up("transporter")),
        "vehicles": len(up("vehicle_no")),
        "destinations": len({clean(r.get("destination")) for r in recs if clean(r.get("destination"))}),
        "otd_pct": (round(100 * mean(otd), 1) if mean(otd) is not None else None),
        "avg_transit_hours": mean(transit),
        "median_transit_hours": median(transit),
        "avg_detention_hours": mean(det),
        "total_km": sum(known_km) if known_km else None,
        "avg_km_per_trip": mean(km),
        "speed_violations": int(sum(known_v)) if known_v else None,
        "avg_gps_uptime": mean(upt),
    }


def compare_kpis(recs: list[dict], a) -> None:
    import requests
    want = etrans_kpis(recs)
    r = requests.get(f"{a.api}/api/v1/tta/dashboard/kpis",
                     params={"date_from": a.frm, "date_to": a.to, "trip_scope": a.scope}, timeout=120)
    r.raise_for_status()
    got = r.json()["current"]
    print("  headline KPIs (eTrans computed vs app):")
    bad = 0
    for k, w in want.items():
        g = got.get(k)
        if w is None or g is None:
            ok = w is None and g is None
        elif isinstance(w, int) and not isinstance(w, bool):
            ok = int(g) == w
        else:
            ok = abs(float(g) - round(float(w), 1)) <= 0.051 + (0.5 if k == "total_km" else 0)
        bad += not ok
        print(f"    {'OK ' if ok else 'BAD'} {k:22s} eTrans {w if not isinstance(w, float) else round(w, 2)!s:>10}   app {g!s:>10}")
    print(f"  KPI mismatches: {bad}")


def legacy_expected(recs: list[dict]) -> dict:
    """The main Dashboard summary from eTrans records, re-deriving the legacy
    rules here rather than calling them: journey = departure -> actual arrival;
    ETA met = arrival <= ETA, unknown without both or when ETA <= departure."""
    met, speeds = [], []
    for r in recs:
        dep, ata, eta = parse_dt(r.get("dept_date")), parse_dt(r.get("ata")), parse_dt(r.get("eta"))
        km = parse_float(r.get("distance_travelled"))
        if ata and eta and not (dep and eta <= dep):
            met.append(1 if ata <= eta else 0)
        if dep and ata and ata >= dep:
            mins = (ata - dep).total_seconds() / 60
            if km and km > 0 and mins > 0:
                speeds.append(round(km / (mins / 60), 2))
    kms = [x for x in (parse_float(r.get("distance_travelled")) for r in recs) if x is not None]
    return {
        "total_deliveries": len(recs),
        "total_trips": len({leg_key(r)[0] for r in recs}),
        "total_vehicles": len({clean(r.get("vehicle_no")) for r in recs if clean(r.get("vehicle_no"))}),
        "total_distance_km": round(sum(kms), 2) if kms else None,
        "eta_success_rate": round(100 * sum(met) / len(met), 2) if met else None,
        "avg_speed_kmph": round(sum(speeds) / len(speeds), 2) if speeds else None,
    }


def compare_legacy(recs: list[dict], a) -> None:
    import requests
    want = legacy_expected(recs)
    r = requests.get(f"{a.api}/api/v1/dashboard/summary",
                     params={"date_from": a.frm, "date_to": a.to, "trip_scope": a.scope}, timeout=120)
    r.raise_for_status()
    got = r.json()
    print("  main Dashboard summary (eTrans computed vs app):")
    bad = 0
    for k, w in want.items():
        g = got.get(k)
        ok = (w is None and g is None) or (w is not None and g is not None
                                           and abs(float(g) - float(w)) <= (0.011 if isinstance(w, float) else 0))
        bad += not ok
        print(f"    {'OK ' if ok else 'BAD'} {k:20s} eTrans {w!s:>10}   app {g!s:>10}")
    print(f"  Dashboard mismatches: {bad}")


if __name__ == "__main__":
    main()
