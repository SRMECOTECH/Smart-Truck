"""Checks for the issues raised by the downstream Deep Analytics audit
(2026-10-01) that were fixed without breaking existing responses."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _common import api, check, done, one  # noqa: E402

W = dict(consignor_id=540, date_from="2026-09-01", date_to="2026-09-30")
SEP = "dt_trip_start >= '2026-09-01' AND dt_trip_start < '2026-10-01' AND i_cnr_id = 540"


def walk(path, sort_by, scope):
    ids, p = [], 1
    while True:
        r = api(path, page=p, limit=100, sort_by=sort_by, sort_order="desc", **scope)
        ids += [x[KEY[path]] for x in r["data"]]
        if p >= r["total_pages"]:
            return r["total"], ids
        p += 1


KEY = {"/drivers": "driver_id", "/vehicles": "vehicle_id", "/routes": "id"}

# 5. paging: every row exactly once when walking all pages
for path, sort_by in (("/drivers", "total_trips"), ("/vehicles", "total_trips"), ("/routes", "trip_count")):
    for scope in ({}, {"consignor_id": 540}):
        total, ids = walk(path, sort_by, scope)
        check(f"5 {path} {scope or 'all'}: distinct ids walked = total", len(set(ids)), total)
        check(f"5 {path} {scope or 'all'}: rows walked = total", len(ids), total)

# 6.1 otd_known_trips on /tta/dashboard/group: pooling it reproduces the overall OTD
rows = api("/tta/dashboard/group", by="consignee", **W)["rows"]
known = sum(r["otd_known_trips"] or 0 for r in rows)
pooled = sum((r["otd_pct"] or 0) * (r["otd_known_trips"] or 0) for r in rows) / known
check("6.1 group consignee: sum otd_known_trips = trips with a delivery status",
      known, one(f"SELECT COUNT(*) FROM tta_trips t JOIN tta_trip_metrics m ON m.i_trip_no = t.i_trip_no "
                 f"WHERE {SEP.replace('dt_', 't.dt_').replace('i_cnr', 't.i_cnr')} "
                 f"AND m.s_delivery_status IS NOT NULL AND t.s_cne_name IS NOT NULL"))
check("6.1 pooled OTD from group rows = overall OTD", round(pooled, 1),
      api("/tta/dashboard/kpis", **W)["current"]["otd_pct"], tol=0.1)

# 6.2 lane dependency: totals, and lane_limit returns every single-carrier lane
ov = api("/transporters/analytics/overview", **W)
check("6.2 lane_dependency default cap unchanged", len(ov["lane_dependency"]), 15)
big = api("/transporters/analytics/overview", lane_limit=1000, **W)
check("6.2 lane_dependency_total = rows returned with lane_limit=1000",
      ov["lane_dependency_total"], len(big["lane_dependency"]))
check("6.2 single_carrier_lanes = rows with carriers == 1",
      ov["single_carrier_lanes"], sum(r["carriers"] == 1 for r in big["lane_dependency"]))

# 6.3 /transporters sort: default order unchanged (by trips), sort_by honoured
d = api("/transporters", **W)["data"]
check("6.3 default order is trips desc", [r["trips"] for r in d] == sorted((r["trips"] for r in d), reverse=True), True)
s = api("/transporters", sort_by="name", sort_order="asc", **W)["data"]
check("6.3 sort_by=name asc", [r["name"] for r in s] == sorted(r["name"] for r in s), True)
s = api("/transporters", sort_by="score", sort_order="desc", **W)["data"]
sc = [r["score"] for r in s if r["score"] is not None]
check("6.3 sort_by=score desc, unscored last", sc == sorted(sc, reverse=True) and
      all(r["score"] is None for r in s[len(sc):]), True)

# 6.4 heatmap truncation is reported
h = api("/tta/analytics/heatmap", consignor_id=540)
check("6.4 heatmap total_cells = rows in gps_grid_agg", h["total_cells"],
      one("SELECT COUNT(*) FROM gps_grid_agg WHERE cnr_id = 540 AND mode = 'all'"))
check("6.4 heatmap truncated flag", h["truncated"], h["total_cells"] > h["cell_count"])

# 6.6 funnel gate-out is auditable from /records (pulled per day, under the 5,000 cap)
gate = booked = 0
for day in range(1, 31):
    dd = f"2026-09-{day:02d}"
    rr = api("/tta/dashboard/records", limit=5000, consignor_id=540, date_from=dd, date_to=dd)["rows"]
    gate += sum(r["ata_out_dt"] is not None for r in rr)
    booked += sum(r["booking_dt"] is not None for r in rr)
st = {x["stage"]: x["count"] for x in api("/tta/dashboard/funnel", **W)["stages"]}
check("6.6 funnel 'Unloaded (gate-out)' = records with ata_out_dt", st["Unloaded (gate-out)"], gate)
check("6.6 funnel 'Booked' = records with booking_dt", st["Booked"], booked)

done()
