"""Each provider row of a multi-drop trip lands as its own tta_trip_legs row."""
from backend.app.services import tta_ingestion as ti


class FakeCursor:
    def __init__(self):
        self.calls = []

    def execute(self, sql, args=None):
        self.calls.append((sql, args))


def _row(seq, consignee, ata):
    return {"trip_no": "30158779", "trip_seq": str(seq), "consignee": consignee, "destination": "BANGALORE CITY",
            "ata": ata, "transit_time": "2 Days 21:42", "detention": "14:56", "distance_travelled": "886.67",
            "delivery_status": "On Time", "dept_date": "04-10-2026 08:00:00", "transporter": "X"}


def test_every_leg_is_upserted_with_its_own_seq_and_consignee():
    cur = FakeCursor()
    for seq, cne, ata in ((2, "TATA STEEL LIMITED", "06-10-2026 23:08:29"), (1, "TT STEEL SERVICE", "07-10-2026 16:42:29")):
        raw = _row(seq, cne, ata)
        t = ti.map_trip_row(raw)
        ti._upsert_leg(cur, t, ti.map_metrics_row(raw, t["i_trip_no"]))
    assert len(cur.calls) == 2
    for sql, args in cur.calls:
        assert sql.startswith("INSERT INTO tta_trip_legs") and "ON DUPLICATE KEY UPDATE" in sql
    cols = [c.strip() for c in cur.calls[0][0].split("(", 1)[1].split(")", 1)[0].split(",")]
    rows = [dict(zip(cols, a)) for _, a in cur.calls]
    assert [(r["i_trip_seq"], r["s_cne_name"]) for r in rows] == [(2, "TATA STEEL LIMITED"), (1, "TT STEEL SERVICE")]
    assert all(r["i_trip_no"] == 30158779 for r in rows)


def test_leg_failure_never_breaks_the_trip():
    class Boom(FakeCursor):
        def execute(self, sql, args=None):
            raise RuntimeError("table missing")
    raw = _row(1, "A", "06-10-2026 23:08:29")
    t = ti.map_trip_row(raw)
    ti._upsert_leg(Boom(), t, ti.map_metrics_row(raw, t["i_trip_no"]))   # logs, does not raise
