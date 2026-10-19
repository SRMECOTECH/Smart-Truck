"""trip_scope + date window on /dashboard/*, /trips, /consignors, /consignees.

For every endpoint: default == ZONAL, ALL == ZONAL (true until local trips are
loaded), ALL and LOCAL headline numbers vs independent SQL on `trips`, Aug/Sep
windows vs SQL, and trip_scope=bogus -> 400. Read-only."""
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _common import API, api, check, done, one, sql  # noqa: E402

WINDOWS = {"Aug": ("2026-08-01", "2026-08-31"), "Sep": ("2026-09-01", "2026-09-30")}
WIN = "t.trip_start >= %s AND t.trip_start < DATE_ADD(%s, INTERVAL 1 DAY)"
BASE = ("t.eta_data_status = 'available' AND t.trip_duration_minutes IS NOT NULL "
        "AND t.trip_duration_minutes > 0")
SCOPED = {"ALL": "1=1", "LOCAL": "t.trip_scope = 'LOCAL'"}
BIG = 1_000_000

# wait for --reload to pick up the new params
for _ in range(60):
    with urllib.request.urlopen(f"{API}/openapi.json", timeout=60) as r:
        spec = json.loads(r.read())
    if all(any(p["name"] == "trip_scope" for p in spec["paths"][f"/api/v1{p}"]["get"].get("parameters", []))
           for p in ("/dashboard/summary", "/dashboard/alerts/recent", "/trips/stats",
                     "/consignors", "/consignors/overview")):
        break
    time.sleep(5)

CNR = one("SELECT cnr_id FROM trips GROUP BY cnr_id ORDER BY COUNT(*) DESC LIMIT 1")
CNE = one("""SELECT c.cne_name FROM trips t JOIN customers c ON c.id = t.customer_id
             WHERE c.cne_name <> '' GROUP BY c.cne_name ORDER BY COUNT(*) DESC LIMIT 1""")

CNE_Q = urllib.parse.quote(CNE)

ENDPOINTS = [
    ("/dashboard/summary", {}), ("/dashboard/daily-trend", {}), ("/dashboard/top-drivers", {}),
    ("/dashboard/route-heatmap", {}), ("/dashboard/active-drivers", {}),
    ("/dashboard/active-vehicles", {}), ("/dashboard/recent-trips", {}),
    ("/dashboard/alerts/recent", {}), ("/trips", {}), ("/trips/stats", {}),
    ("/consignors", {}), ("/consignors/overview", {}), (f"/consignors/{CNR}/detail", {}),
    ("/consignees", {}), (f"/consignees/{CNE_Q}", {}),
]


def status(path, **kw):
    try:
        api(path, **kw)
        return 200
    except urllib.error.HTTPError as e:
        return e.code


# ---- default == ZONAL, ALL == ZONAL, LOCAL answers, bogus -> 400
for path, kw in ENDPOINTS:
    z = api(path, trip_scope="ZONAL", **kw)
    check(f"{path}: default == ZONAL", api(path, **kw) == z, True)
    check(f"{path}: ALL == ZONAL (no local trips yet)", api(path, trip_scope="ALL", **kw) == z, True)
    check(f"{path}: LOCAL answers 200", status(path, trip_scope="LOCAL", **kw), 200)
    check(f"{path}: bogus -> 400", status(path, trip_scope="bogus", **kw), 400)


def n(where="1=1", args=(), join=""):
    return one(f"SELECT COUNT(*) FROM trips t {join} WHERE {where}", args)


# ---- ALL / LOCAL headline numbers vs SQL (all-time) and Aug/Sep windows vs SQL
cases = [(ts, {}, SCOPED[ts], ()) for ts in ("ALL", "LOCAL")]
cases += [("ZONAL", {"date_from": d0, "date_to": d1}, f"t.trip_scope = 'ZONAL' AND {WIN}", (d0, d1))
          for d0, d1 in WINDOWS.values()]
for ts, w, cond, args in cases:
    tag = f"{ts} {w.get('date_from', 'all-time')[:7]}"

    s = api("/dashboard/summary", trip_scope=ts, **w)
    check(f"{tag} summary.total_trips", s["total_trips"], n(cond, args))
    check(f"{tag} summary.total_drivers", s["total_drivers"],
          one(f"SELECT COUNT(DISTINCT driver_id) FROM trips t WHERE {cond}", args))
    check(f"{tag} summary.total_vehicles", s["total_vehicles"],
          one(f"SELECT COUNT(DISTINCT vehicle_id) FROM trips t WHERE {cond}", args))

    if w:
        dt = api("/dashboard/daily-trend", trip_scope=ts, **w)
        check(f"{tag} daily-trend sum(total_trips)", sum(r["total_trips"] for r in dt),
              n(f"{cond} AND t.trip_start IS NOT NULL", args))
        check(f"{tag} daily-trend days", len(dt),
              one(f"SELECT COUNT(DISTINCT DATE(t.trip_start)) FROM trips t WHERE {cond}", args))

    td = api("/dashboard/top-drivers", trip_scope=ts, **w)
    ref = sql(f"""SELECT t.driver_id, COUNT(*) n FROM trips t JOIN drivers d ON d.id = t.driver_id
                 WHERE {cond} AND d.name <> 'Unknown' GROUP BY t.driver_id
                 ORDER BY n DESC, t.driver_id LIMIT 10""", args)
    check(f"{tag} top-drivers (id, trips)", [(r["driver_id"], r["total_trips"]) for r in td],
          [(r["driver_id"], r["n"]) for r in ref])

    rh = api("/dashboard/route-heatmap", trip_scope=ts, **w)
    lane_cond = cond if w else f"{cond} AND {BASE}"   # all-time path = route_summary rules
    ref = sql(f"""SELECT COUNT(*) n FROM trips t JOIN locations o ON o.id = t.origin_id
                 JOIN locations d ON d.id = t.destination_id WHERE {lane_cond}
                 GROUP BY o.name, d.name ORDER BY n DESC LIMIT 20""", args)
    check(f"{tag} route-heatmap trip_counts", [int(r["trip_count"]) for r in rh], [r["n"] for r in ref])

    ad = api("/dashboard/active-drivers", trip_scope=ts, limit=BIG, **w)
    check(f"{tag} active-drivers rows", len(ad), one(
        f"SELECT COUNT(DISTINCT t.driver_id) FROM trips t JOIN drivers d ON d.id = t.driver_id WHERE {cond}", args))
    av = api("/dashboard/active-vehicles", trip_scope=ts, limit=BIG, **w)
    check(f"{tag} active-vehicles rows", len(av), one(
        f"SELECT COUNT(DISTINCT t.vehicle_id) FROM trips t JOIN vehicles v ON v.id = t.vehicle_id WHERE {cond}", args))
    rt = api("/dashboard/recent-trips", trip_scope=ts, limit=BIG, **w)
    check(f"{tag} recent-trips rows", len(rt), n(cond, args))

    check(f"{tag} /trips total", api("/trips", trip_scope=ts, limit=1, **w)["total"], n(cond, args))
    st = api("/trips/stats", trip_scope=ts, **w)
    check(f"{tag} /trips/stats total_trips", st["total_trips"],
          n(f"{cond} AND t.trip_start IS NOT NULL AND t.ata_in IS NOT NULL", args))

    cl = api("/consignors", trip_scope=ts, **w)
    check(f"{tag} /consignors sum(trip_count)", sum(r["trip_count"] for r in cl["data"]),
          n(cond, args, "JOIN consignors c ON c.i_cnr_id = t.cnr_id"))
    check(f"{tag} /consignors rows (every consignor listed)", cl["total"],
          one("SELECT COUNT(*) FROM consignors"))
    ov = api("/consignors/overview", trip_scope=ts, **w)
    check(f"{tag} /consignors/overview sum(trips)", sum(r["trips"] for r in ov["data"]), n(cond, args))
    cd = api(f"/consignors/{CNR}/detail", trip_scope=ts, **w)
    check(f"{tag} consignor {CNR} detail kpis.trips", cd["kpis"]["trips"], n(f"{cond} AND t.cnr_id = %s", (*args, CNR)))
    check(f"{tag} consignor {CNR} detail sum(monthly.trips)", sum(r["trips"] for r in cd["monthly"]),
          n(f"{cond} AND t.cnr_id = %s AND t.trip_start IS NOT NULL", (*args, CNR)))

    ce = api("/consignees", trip_scope=ts, **w)
    cjoin = "JOIN customers c ON c.id = t.customer_id"
    check(f"{tag} /consignees sum(trips)", sum(r["trips"] for r in ce["data"]),
          n(f"{cond} AND c.cne_name IS NOT NULL AND c.cne_name <> ''", args, cjoin))
    cn = api(f"/consignees/{CNE_Q}", trip_scope=ts, **w)
    check(f"{tag} consignee '{CNE}' kpis.trips", cn["kpis"]["trips"],
          n(f"{cond} AND c.cne_name = %s", (*args, CNE), cjoin))

# ---- alerts: default unchanged vs the pre-change query; ALL/LOCAL/window vs SQL
ids = lambda rows: [r["id"] for r in rows]  # noqa: E731
check("alerts default == pre-change query", ids(api("/dashboard/alerts/recent", limit=50)),
      [r["id"] for r in sql("SELECT id FROM alerts ORDER BY created_at DESC LIMIT 50")])
check("alerts ALL count", len(api("/dashboard/alerts/recent", trip_scope="ALL", limit=BIG)),
      one("SELECT COUNT(*) FROM alerts"))
check("alerts LOCAL count", len(api("/dashboard/alerts/recent", trip_scope="LOCAL", limit=BIG)),
      one("SELECT COUNT(*) FROM alerts a JOIN trips t ON t.id = a.trip_id WHERE t.trip_scope = 'LOCAL'"))
for wn, (d0, d1) in WINDOWS.items():
    check(f"alerts {wn} window count",
          len(api("/dashboard/alerts/recent", date_from=d0, date_to=d1, limit=BIG)),
          one("SELECT COUNT(*) FROM alerts a WHERE a.created_at >= %s "
              "AND a.created_at < DATE_ADD(%s, INTERVAL 1 DAY)", (d0, d1)))

done()
