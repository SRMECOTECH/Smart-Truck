"""Link 1 of the proof chain: provider (TMS API) -> our database.

For sample days of each feed, fetch the trips from the provider's report API
(read-only), run them through the app's own mappers (map_trip_row /
map_metrics_row / normalize_local_trip / map_gps_row) and compare with what is
stored, column by column. Then check that the zonal `trips` mirror and its
derived ETA outcome agree with the stored TTA rows.

A difference is classified, not just counted:
  * filled upstream since sync — we stored NULL (or the feed's "00:00" / 0
    duration placeholder) and the provider now has a value: the event happened
    after our pull. Stale, a re-sync fixes it.
  * re-closed upstream — the provider's closing stamp for the trip moved: the
    whole record is a later revision.
  * real mismatch — both sides have a value and they differ. Only these fail.
Trips the provider returns that we never stored are reported with their
closing stamps, to show whether they closed after our pull.
"""
import os
import sys
from datetime import datetime, timedelta
from decimal import Decimal

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _common import check, done, sql  # noqa: E402
from config.settings import settings  # noqa: E402
from backend.app.services.tta_api_sync import _build_block_safe, _collect_trips  # noqa: E402
from backend.app.services.tta_local_sync import _build_local_block_safe, _collect_local_trips  # noqa: E402
from backend.app.services.tta_ingestion import map_gps_row, map_metrics_row, map_trip_row  # noqa: E402
from backend.app.services.trip_metrics import eta_outcome  # noqa: E402

# (label, feed, start day): one early and one late day per feed
SAMPLES = [("Zonal 2026-08-05", "ZONAL", datetime(2026, 8, 5)),
           ("Zonal 2026-09-25", "ZONAL", datetime(2026, 9, 25)),
           ("Local 2026-08-31", "LOCAL", datetime(2026, 8, 31)),
           ("Local 2026-09-10", "LOCAL", datetime(2026, 9, 10))]
# i_sl_no is the row's position in the report response, not trip data
SKIP = {"raw_json", "dt_created", "dt_modified", "s_created_by", "s_modified_by",
        "i_gps_ping_count", "i_sl_no"}
# the feed's "not yet" value for a duration: "00:00" / 0 until the event happens
SENTINEL_COLS = {"s_detention", "i_detention_min", "s_transit_time", "i_transit_time_min",
                 "s_plant_vivo", "i_plant_vivo_min", "s_stoppage_time", "i_stoppage_time_min"}
GPS_TRIPS_PER_SAMPLE = 2


def norm(v):
    if isinstance(v, Decimal):
        v = float(v)
    if isinstance(v, float):
        return round(v, 2)
    if isinstance(v, datetime):
        return v.replace(microsecond=0)
    if isinstance(v, str):
        return v.strip()
    return v


def fetch(feed, day):
    if feed == "ZONAL":
        # the zonal report's toDate is an inclusive DAY: ask for one day only
        return _collect_trips(day, day, settings.TMS_ENTITY_ID_LIST)
    return _collect_local_trips(day, day + timedelta(days=1))


last_pull = {r["s_trip_scope"]: r["t"] for r in sql(
    "SELECT s_trip_scope, MAX(finished_at) t FROM tta_sync_runs WHERE status IN ('ok','partial') "
    "GROUP BY s_trip_scope")}
print(f"last successful pulls: {last_pull}")

summary = []
for label, feed, day in SAMPLES:
    print(f"== {label}")
    nxt = day + timedelta(days=1)
    prov = {}
    for t in fetch(feed, day):
        tr = map_trip_row(t)
        if tr["i_trip_no"] is None or not tr["dt_trip_start"] or tr["dt_trip_start"].date() != day.date():
            continue
        prov[tr["i_trip_no"]] = (t, tr, map_metrics_row(t, tr["i_trip_no"]))
    db_trips = {r["i_trip_no"]: r for r in sql(
        "SELECT * FROM tta_trips WHERE s_trip_scope = %s AND dt_trip_start >= %s AND dt_trip_start < %s",
        (feed, day, nxt))}
    db_metrics = {r["i_trip_no"]: r for r in sql(
        "SELECT m.* FROM tta_trip_metrics m JOIN tta_trips t ON t.i_trip_no = m.i_trip_no "
        "WHERE t.s_trip_scope = %s AND t.dt_trip_start >= %s AND t.dt_trip_start < %s", (feed, day, nxt))}

    missing, extra = sorted(set(prov) - set(db_trips)), sorted(set(db_trips) - set(prov))
    check(f"{label}: trips stored (found) vs at the provider (expected)", len(db_trips), len(prov))
    check(f"{label}: provider trips missing from our DB", len(missing), 0)
    check(f"{label}: stored trips the provider no longer returns", len(extra), 0)
    if missing:
        closes = sorted(norm(prov[n][1]["dt_trip_end"]) for n in missing if prov[n][1]["dt_trip_end"])
        print(f"   missing e.g. {missing[:5]}; closing stamps {closes[0] if closes else None} .. "
              f"{closes[-1] if closes else None}")

    real, stale, revised, cells = {}, {}, set(), 0
    for no in sorted(set(prov) & set(db_trips)):
        _, tr, mr = prov[no]
        if db_trips[no]["dt_trip_end"] and norm(tr["dt_trip_end"]) != norm(db_trips[no]["dt_trip_end"]):
            revised.add(no)
            continue
        for got, stored in ((tr, db_trips[no]), (mr, db_metrics.get(no, {}))):
            for col, pv in got.items():
                if col in SKIP or col not in stored:
                    continue
                cells += 1
                a, b = norm(pv), norm(stored[col])
                if a == b or (a in (None, "") and b in (None, "")):
                    continue
                not_yet = b in (None, "") or (col in SENTINEL_COLS and b in ("00:00", 0, 0.0))
                (stale if not_yet else real).setdefault(col, []).append((no, b, a))
    n_real, n_stale = sum(map(len, real.values())), sum(map(len, stale.values()))
    check(f"{label}: stored cells equal to provider ({cells} compared; {n_stale} filled upstream "
          f"since sync; {len(revised)} trip(s) re-closed upstream)", n_real, 0)
    for col, rows in sorted(real.items(), key=lambda kv: -len(kv[1]))[:8]:
        print(f"   REAL  {col}: {len(rows)} trip(s), e.g. trip {rows[0][0]} stored={rows[0][1]!r} provider={rows[0][2]!r}")
    for col, rows in sorted(stale.items(), key=lambda kv: -len(kv[1]))[:6]:
        print(f"   FILLED-UPSTREAM {col}: {len(rows)} trip(s), e.g. trip {rows[0][0]} stored={rows[0][1]!r} provider={rows[0][2]!r}")
    if revised:
        print(f"   RE-CLOSED upstream after our pull: {sorted(revised)[:5]}")

    # GPS trail inside the provider's current window (a trip closed after our
    # pull has a longer trail now; a re-closed trip a shorter one)
    held = [no for no in sorted(set(prov) & set(db_trips))
            if sql("SELECT 1 FROM tta_trip_gps WHERE i_trip_no = %s LIMIT 1", (no,))][:GPS_TRIPS_PER_SAMPLE]
    for no in held:
        build = _build_block_safe if feed == "ZONAL" else _build_local_block_safe
        block, _ = build(prov[no][0])
        pings = {r["dt_message"]: r for r in (map_gps_row(p, no) for p in block["gps"]) if r}
        if not pings:
            continue
        # compare over the stretch we pulled: pings after our stored trail ends
        # were sent after the pull (the trip was released later) — filled upstream
        stored_end = sql("SELECT MAX(dt_message) m FROM tta_trip_gps WHERE i_trip_no = %s", (no,))[0]["m"]
        lo, hi = min(pings), min(max(pings), stored_end)
        in_range = {t: r for t, r in pings.items() if lo <= t <= hi}
        stored = {r["dt_message"]: r for r in sql(
            "SELECT dt_message, d_lat, d_long FROM tta_trip_gps WHERE i_trip_no = %s "
            "AND dt_message BETWEEN %s AND %s", (no, lo, hi))}
        moved = sum(1 for t in set(in_range) & set(stored)
                    if (round(float(in_range[t]["d_lat"]), 5), round(float(in_range[t]["d_long"]), 5))
                    != (round(float(stored[t]["d_lat"]), 5), round(float(stored[t]["d_long"]), 5)))
        later = sum(1 for t in pings if t > hi)
        check(f"{label}: trip {no} GPS pings stored = provider, {lo:%m-%d %H:%M}..{hi:%m-%d %H:%M} "
              f"({later} later pings filled upstream)", len(stored), len(in_range))
        check(f"{label}: trip {no} pings with different coordinates", moved, 0)

    # zonal mirror: `trips` row vs the TTA row it was built from
    if feed == "ZONAL":
        bad, placeholder = [], 0
        mirror = {r["dispatch_entry_no"]: r for r in sql(
            "SELECT * FROM trips WHERE trip_scope = 'ZONAL' AND trip_start >= %s AND trip_start < %s",
            (day, nxt))}
        for no, t in db_trips.items():
            m = mirror.get(str(no))
            if m is None:
                bad.append(no)
                continue
            met, _ = eta_outcome(t["dt_trip_ata"], t["dt_trip_eta"], t["dt_trip_start"])
            same = (m["trip_start"], m["trip_eta"], m["ata_in"]) == (t["dt_trip_start"], t["dt_trip_eta"], t["dt_trip_ata"])
            stored_met = None if m["eta_met"] is None else int(m["eta_met"])
            if same and stored_met != met and t["dt_trip_eta"] and t["dt_trip_eta"] <= t["dt_trip_start"]:
                placeholder += 1  # ETA = dispatch placeholder, stored before the rule (backfill A1 pending)
            elif not same or stored_met != met:
                bad.append(no)
        check(f"{label}: `trips` mirror rows that disagree with tta_trips "
              f"(excl. {placeholder} placeholder-ETA rows awaiting backfill A1)", len(bad), 0)
        if bad:
            print(f"   mirror disagreements e.g. {bad[:5]}")
    summary.append((label, len(prov), len(db_trips), len(missing), n_real, n_stale, len(revised)))

print("== summary (sample, provider trips, stored, missing from DB, real diffs, filled-upstream cells, re-closed)")
for s in summary:
    print("  ", s)
done()
