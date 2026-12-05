"""Check /tta/dashboard/funnel, /geo, /outliers, /fleet with numbers.
Usage: python scripts/kpi_checks/prove_dashboard_misc.py 2026-10-18 2026-10-24 ZONAL"""
import sys
sys.path.insert(0, ".")
from config.database import get_connection
from backend.app.services import tta_dashboard as svc

d1, d2, scope = (sys.argv[1:4] + ["2026-10-18", "2026-10-24", "ZONAL"][len(sys.argv) - 1:])[:3]
conn = get_connection()
f = {"date_from": d1, "date_to": d2, "trip_scopes": [scope], "trip_scope": scope, "gps_target": 90.0}
df = svc.apply_filters(svc.load_df(conn), f)
print(f"{scope} {d1}..{d2}: {df.trip_id.nunique()} trips, {len(df)} deliveries\n")

print("FUNNEL (deliveries with each timestamp)")
for s in svc.funnel(conn, f):
    print(f"  {s['stage']:28}{s['count']:6}  {100 * s['count'] / len(df):5.1f}%")
both = df.ata_dt.isna() & df.ata_out_dt.notna()
print(f"  gate-out but no arrival: {int(both.sum())}")

g = svc.geo_points(conn, f)
print(f"\nGEO mapped {g['mapped_pct']}% of deliveries; origin pinned at {g['origin']['name']}")
print("  unmapped (deliveries):", g["unmapped"][:5])
via_pin = df[df.dest_lat.notna() & ~df.destination.map(lambda d: svc.resolve.__module__ and
                                                        __import__('backend.app.services.tta_geo', fromlist=['x'])._norm(d)
                                                        in __import__('backend.app.services.tta_geo', fromlist=['x']).CITY_COORDS)]
print(f"  placed by pin-code region, not city: {len(via_pin)} deliveries, e.g. {via_pin.destination.value_counts().head(3).to_dict()}")

rows = svc.outliers(conn, f)
print(f"\nOUTLIERS: {len(rows)} flagged (|z| >= 3, >= 8 deliveries per destination)")
if rows:
    r = rows[0]
    lane = df[(df.trip_scope == scope) & (df.destination == r["destination"])].transit_hours.dropna()
    z = (r["transit_hours"] - lane.mean()) / lane.std()
    print(f"  top: trip {r['trip_id']} leg {r['leg']} to {r['destination']}: {r['transit_hours']} h "
          f"vs mean {lane.mean():.1f} h, sd {lane.std():.1f} h over {len(lane)} deliveries -> z {z:.2f} (app {r['z_score']})")
    assert abs(z - r["z_score"]) < 0.01

fl = svc.fleet(conn, f)
v = fl["top_violating_vehicles"][0]
with conn.cursor() as cur:
    cur.execute("""SELECT SUM(v) once FROM (SELECT MAX(l.i_speed_violation) v FROM tta_trip_legs l
                   JOIN tta_trips t USING(i_trip_no) WHERE t.s_trip_scope=%s AND t.s_asset_id=%s
                   AND l.dt_trip_start >= %s AND l.dt_trip_start < DATE_ADD(%s, INTERVAL 1 DAY)
                   GROUP BY l.i_trip_no) x""", (scope, v["vehicle_no"], d1, d2))
    once = cur.fetchone()["once"]
print(f"\nFLEET top violator {v['vehicle_no']}: {v['violations']} shown over {v['trips']} trips / "
      f"{v['deliveries']} deliveries; counting each trip once: {once}")
print("  low-GPS vehicles (<80% avg, >=2 readings):", len(fl["low_gps_vehicles"]))
