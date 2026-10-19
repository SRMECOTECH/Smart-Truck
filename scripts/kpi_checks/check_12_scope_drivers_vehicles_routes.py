"""trip_scope + date window on /drivers, /vehicles, /routes and /locations.

For each endpoint: default == trip_scope=ZONAL, ALL == ZONAL today (no local
trips yet), ALL and LOCAL headline numbers vs independent SQL on `trips`, Aug
and Sep windows vs SQL, and trip_scope=bogus -> 400. Read-only.
"""
import json
import os
import sys
import time
import urllib.error
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _common import api, check, done, one  # noqa: E402

WINDOWS = {"Aug": ("2026-08-01", "2026-08-31"), "Sep": ("2026-09-01", "2026-09-30")}
BASE = ("t.eta_data_status = 'available' AND t.trip_duration_minutes IS NOT NULL "
        "AND t.trip_duration_minutes > 0")
WIN = "AND t.trip_start >= %s AND t.trip_start < DATE_ADD(%s, INTERVAL 1 DAY)"
SRC = {"ALL": "trips", "LOCAL": "(SELECT * FROM trips WHERE trip_scope = 'LOCAL')",
       "ZONAL": "(SELECT * FROM trips WHERE trip_scope = 'ZONAL')"}

# wait for the reload: the last file edited exposes trip_scope on route-stats
for _ in range(60):
    try:
        with urllib.request.urlopen(os.getenv("KPI_API", "http://127.0.0.1:8090") + "/openapi.json") as r:
            spec = json.loads(r.read())
        ps = spec["paths"]["/api/v1/locations/route-stats"]["get"].get("parameters", [])
        if any(p["name"] == "trip_scope" for p in ps):
            break
    except Exception:
        pass
    time.sleep(2)


def strip_refresh(d):
    """last_refreshed is the stored row's stamp; a live (non-ZONAL) summary has none."""
    if isinstance(d, dict) and isinstance(d.get("summary"), dict):
        d = dict(d, summary={k: v for k, v in d["summary"].items() if k != "last_refreshed"})
    return d


def scope_basics(name, path, **kw):
    """default == ZONAL, ALL == ZONAL, bogus -> 400. Returns {scope: json}."""
    out = {s: api(path, trip_scope=s, **kw) for s in ("ZONAL", "ALL", "LOCAL")}
    check(f"{name}: default == ZONAL", api(path, **kw) == out["ZONAL"], True)
    check(f"{name}: ALL == ZONAL (no local trips yet)",
          strip_refresh(out["ALL"]) == strip_refresh(out["ZONAL"]), True)
    try:
        api(path, trip_scope="bogus", **kw)
        code = 200
    except urllib.error.HTTPError as e:
        code = e.code
    check(f"{name}: trip_scope=bogus -> 400", code, 400)
    return out


def n(q, *a):
    return int(one(q, a) or 0)


# ---- pick subjects
DID = 271                                                    # driver with GPS in Sep
VID = api("/vehicles", limit=1)["data"][0]["vehicle_id"]
R0 = api("/routes", limit=1)["data"][0]
O, D = R0["origin"], R0["destination"]
LANE = "JOIN locations lo ON lo.id = t.origin_id JOIN locations ld ON ld.id = t.destination_id " \
       "WHERE lo.name = %s AND ld.name = %s"

# ---- list endpoints
for path, key, nm in (("/drivers", "driver_id", "drivers"), ("/vehicles", "vehicle_id", "vehicles")):
    out = scope_basics(path, path)
    join = "JOIN drivers x ON x.id = t.driver_id" if nm == "drivers" else "JOIN vehicles x ON x.id = t.vehicle_id"
    for s in ("ALL", "LOCAL"):
        check(f"{path} {s}: total = SQL", out[s]["total"],
              n(f"SELECT COUNT(DISTINCT t.{key}) FROM {SRC[s]} t {join} WHERE {BASE}"))
        if out[s]["data"]:
            r = out[s]["data"][0]
            check(f"{path} {s}: top all_trips = SQL", r["all_trips"],
                  n(f"SELECT COUNT(*) FROM {SRC[s]} t WHERE t.{key} = %s", r[key]))
    for wn, (d0, d1) in WINDOWS.items():
        r = api(path, date_from=d0, date_to=d1, trip_scope="ALL")
        check(f"{path} {wn} ALL: total = SQL", r["total"],
              n(f"SELECT COUNT(DISTINCT t.{key}) FROM trips t {join} WHERE {BASE} {WIN}", d0, d1))
        top = r["data"][0]
        check(f"{path} {wn} ALL: top all_trips = SQL", top["all_trips"],
              n(f"SELECT COUNT(*) FROM trips t WHERE t.{key} = %s {WIN}", top[key], d0, d1))
        check(f"{path} {wn}: ALL == ZONAL", r == api(path, date_from=d0, date_to=d1), True)

out = scope_basics("/routes", "/routes")
for s in ("ALL", "LOCAL"):
    check(f"/routes {s}: total = SQL", out[s]["total"],
          n(f"SELECT COUNT(*) FROM (SELECT 1 FROM {SRC[s]} t JOIN locations lo ON lo.id = t.origin_id "
            f"JOIN locations ld ON ld.id = t.destination_id WHERE {BASE} GROUP BY lo.name, ld.name) x"))
for wn, (d0, d1) in WINDOWS.items():
    r = api("/routes", date_from=d0, date_to=d1, trip_scope="ALL")
    check(f"/routes {wn} ALL: total = SQL", r["total"],
          n(f"SELECT COUNT(*) FROM (SELECT 1 FROM trips t JOIN locations lo ON lo.id = t.origin_id "
            f"JOIN locations ld ON ld.id = t.destination_id WHERE {BASE} {WIN} GROUP BY lo.name, ld.name) x",
            d0, d1))
    top = r["data"][0]
    check(f"/routes {wn} ALL: top all_trips = SQL", top["all_trips"],
          n(f"SELECT COUNT(*) FROM trips t {LANE} {WIN}", top["origin"], top["destination"], d0, d1))

# ---- driver pages
dp = f"/drivers/{DID}"
out = scope_basics(dp, dp)
for s in ("ALL", "LOCAL"):
    sm = out[s]["summary"]
    check(f"{dp} {s}: summary.all_trips = SQL", sm["all_trips"],
          n(f"SELECT COUNT(*) FROM {SRC[s]} t WHERE t.driver_id = %s", DID))
    check(f"{dp} {s}: summary.total_trips = SQL", sm["total_trips"],
          n(f"SELECT COUNT(*) FROM {SRC[s]} t WHERE t.driver_id = %s AND {BASE}", DID))
    check(f"{dp} {s}: vehicles_used trips = SQL", sum(v["trip_count"] for v in out[s]["vehicles_used"]),
          n(f"SELECT COUNT(*) FROM {SRC[s]} t JOIN vehicles v ON v.id = t.vehicle_id WHERE t.driver_id = %s", DID))
for wn, (d0, d1) in WINDOWS.items():
    r = api(dp, date_from=d0, date_to=d1, trip_scope="ALL")
    check(f"{dp} {wn} ALL: summary.all_trips = SQL", r["summary"]["all_trips"],
          n(f"SELECT COUNT(*) FROM trips t WHERE t.driver_id = %s {WIN}", DID, d0, d1))
    check(f"{dp} {wn} ALL: recent_trips in window",
          all(d0 <= x["trip_start"][:10] <= d1 for x in r["recent_trips"]), True)
    check(f"{dp} {wn}: ALL == ZONAL", strip_refresh(r) == strip_refresh(api(dp, date_from=d0, date_to=d1)), True)

for sub in ("trips", "trend"):
    p = f"{dp}/{sub}"
    out = scope_basics(p, p)
    for s in ("ALL", "LOCAL"):
        got = out[s]["total"] if sub == "trips" else sum(x["trip_count"] for x in out[s])
        extra = "" if sub == "trips" else " AND t.trip_start IS NOT NULL"
        check(f"{p} {s}: trips = SQL", got,
              n(f"SELECT COUNT(*) FROM {SRC[s]} t WHERE t.driver_id = %s{extra}", DID))
    for wn, (d0, d1) in WINDOWS.items():
        r = api(p, date_from=d0, date_to=d1, trip_scope="ALL")
        got = r["total"] if sub == "trips" else sum(x["trip_count"] for x in r)
        check(f"{p} {wn} ALL: trips = SQL", got,
              n(f"SELECT COUNT(*) FROM trips t WHERE t.driver_id = %s {WIN}", DID, d0, d1))

GPS = ("SELECT COUNT(DISTINCT g.i_trip_no) FROM tta_trip_gps g WHERE g.i_trip_no IN "
       "(SELECT CAST(t.dispatch_entry_no AS UNSIGNED) FROM {src} t WHERE t.driver_id = %s "
       "AND t.dispatch_entry_no REGEXP '^[0-9]+$' {w})")
for sub in ("driving-pattern", "alerts"):
    p = f"{dp}/{sub}"
    out = scope_basics(p, p)
    check(f"{p} ALL: trip_count = SQL", out["ALL"]["trip_count"], n(GPS.format(src="trips", w=""), DID))
    check(f"{p} LOCAL: trip_count = SQL", out["LOCAL"]["trip_count"], n(GPS.format(src=SRC["LOCAL"], w=""), DID))
    for wn, (d0, d1) in WINDOWS.items():
        r = api(p, date_from=d0, date_to=d1, trip_scope="ALL")
        check(f"{p} {wn} ALL: trip_count = SQL", r["trip_count"],
              n(GPS.format(src="trips", w=WIN), DID, d0, d1))

# ---- vehicle pages
vp = f"/vehicles/{VID}"
out = scope_basics(vp, vp)
for s in ("ALL", "LOCAL"):
    check(f"{vp} {s}: summary.all_trips = SQL", out[s]["summary"]["all_trips"],
          n(f"SELECT COUNT(*) FROM {SRC[s]} t WHERE t.vehicle_id = %s", VID))
    check(f"{vp} {s}: summary.total_trips = SQL", out[s]["summary"]["total_trips"],
          n(f"SELECT COUNT(*) FROM {SRC[s]} t WHERE t.vehicle_id = %s AND {BASE}", VID))
for wn, (d0, d1) in WINDOWS.items():
    r = api(vp, date_from=d0, date_to=d1, trip_scope="ALL")
    check(f"{vp} {wn} ALL: summary.all_trips = SQL", r["summary"]["all_trips"],
          n(f"SELECT COUNT(*) FROM trips t WHERE t.vehicle_id = %s {WIN}", VID, d0, d1))
    check(f"{vp} {wn} ALL: monthly_trend trips = SQL", sum(m["trips"] for m in r["monthly_trend"]),
          n(f"SELECT COUNT(*) FROM trips t WHERE t.vehicle_id = %s AND t.trip_duration_minutes > 0 {WIN}",
            VID, d0, d1))
    check(f"{vp} {wn}: ALL == ZONAL", strip_refresh(r) == strip_refresh(api(vp, date_from=d0, date_to=d1)), True)
p = f"{vp}/trips"
out = scope_basics(p, p)
for s in ("ALL", "LOCAL"):
    check(f"{p} {s}: total = SQL", out[s]["total"],
          n(f"SELECT COUNT(*) FROM {SRC[s]} t WHERE t.vehicle_id = %s", VID))
for wn, (d0, d1) in WINDOWS.items():
    check(f"{p} {wn} ALL: total = SQL", api(p, date_from=d0, date_to=d1, trip_scope="ALL")["total"],
          n(f"SELECT COUNT(*) FROM trips t WHERE t.vehicle_id = %s {WIN}", VID, d0, d1))

# ---- route detail, route-stats
rp = "/routes/detail"
out = scope_basics(rp, rp, origin=O, destination=D)
for s in ("ALL", "LOCAL"):
    sm = out[s]["summary"]
    check(f"{rp} {s}: summary trips = SQL", sm["all_trips"] if sm else 0,
          n(f"SELECT COUNT(*) FROM {SRC[s]} t {LANE}", O, D))
    check(f"{rp} {s}: top_drivers trips = SQL", sum(x["trip_count"] for x in out[s]["top_drivers"][:10]),
          n(f"SELECT COALESCE(SUM(c), 0) FROM (SELECT COUNT(*) c FROM {SRC[s]} t JOIN drivers d ON d.id = t.driver_id "
            f"{LANE} GROUP BY d.id ORDER BY c DESC LIMIT 10) x", O, D))
for wn, (d0, d1) in WINDOWS.items():
    r = api(rp, origin=O, destination=D, date_from=d0, date_to=d1, trip_scope="ALL")
    check(f"{rp} {wn} ALL: summary.all_trips = SQL", (r["summary"] or {}).get("all_trips", 0),
          n(f"SELECT COUNT(*) FROM trips t {LANE} {WIN}", O, D, d0, d1))

lp = "/locations/route-stats"
CL = "AND t.trip_status IN ('C', 'Close')"
for s, res in scope_basics(lp, lp, origin=O, destination=D).items():
    if s != "ZONAL":
        check(f"{lp} {s}: total_trips = SQL", res["total_trips"],
              n(f"SELECT COUNT(*) FROM {SRC[s]} t {LANE} {CL}", O, D))
for wn, (d0, d1) in WINDOWS.items():
    r = api(lp, origin=O, destination=D, date_from=d0, date_to=d1, trip_scope="ALL")
    check(f"{lp} {wn} ALL: total_trips = SQL", r["total_trips"],
          n(f"SELECT COUNT(*) FROM trips t {LANE} {CL} {WIN}", O, D, d0, d1))
    check(f"{lp} {wn} ALL: route_summary.trip_count = SQL", (r["route_summary"] or {}).get("trip_count", 0),
          n(f"SELECT COUNT(*) FROM trips t {LANE} AND {BASE} {WIN}", O, D, d0, d1))

# ---- lanes (TTA feed; default = both feeds, so ALL == default here)
for path, kw in (("/routes/lanes", {}), ("/routes/lane", {"origin": O, "destination": D})):
    base = api(path, **kw)
    check(f"{path}: ALL == default (both feeds)", api(path, trip_scope="ALL", **kw) == base, True)
    try:
        api(path, trip_scope="bogus", **kw)
        code = 200
    except urllib.error.HTTPError as e:
        code = e.code
    check(f"{path}: trip_scope=bogus -> 400", code, 400)
lz = api("/routes/lanes", trip_scope="ZONAL", limit=200)
ll = api("/routes/lanes", trip_scope="LOCAL", limit=200)
la = api("/routes/lanes", limit=200)
check("/routes/lanes: ZONAL + LOCAL lanes >= both-feed lanes", lz["total"] + ll["total"] >= la["total"], True)

done()
