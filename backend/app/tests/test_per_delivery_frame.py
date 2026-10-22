"""The shared analytics frame is one row per delivery (decided 2026-10-18).

eTrans sends one record per delivery and a multi-drop trip's deliveries differ
in nearly every measure, so load_df must give each delivery its own row with
its own values, while trip counts stay distinct trip numbers.
"""
import pandas as pd
import pytest

from backend.app.services import tta_dashboard as tta


def _legs(conn):
    with conn.cursor() as cur:
        cur.execute("""SELECT l.i_trip_no, l.i_trip_seq, l.s_dest_node_name, l.i_transit_time_min,
                              l.d_distance_travelled_km, l.dt_trip_ata
                       FROM tta_trip_legs l JOIN (SELECT i_trip_no FROM tta_trip_legs
                            GROUP BY i_trip_no HAVING COUNT(*) > 1 LIMIT 1) m USING (i_trip_no)""")
        return cur.fetchall()


@pytest.fixture(scope="module")
def frame_and_legs(db_available):
    from backend.app.core.database import get_connection
    conn = get_connection()
    try:
        tta.invalidate_cache()
        return tta.load_df(conn), _legs(conn)
    finally:
        conn.close()


def test_a_multi_drop_trip_has_one_row_per_delivery_with_its_own_values(frame_and_legs):
    df, legs = frame_and_legs
    if not legs:
        pytest.skip("no multi-drop trip stored")
    rows = df[df["trip_id"] == legs[0]["i_trip_no"]].sort_values("leg")
    assert rows["leg"].tolist() == sorted(r["i_trip_seq"] for r in legs)
    by_seq = {r["i_trip_seq"]: r for r in legs}
    for r in rows.itertuples():
        leg = by_seq[r.leg]
        assert r.destination == leg["s_dest_node_name"]
        if leg["i_transit_time_min"]:
            assert r.transit_hours == pytest.approx(leg["i_transit_time_min"] / 60.0)
        if leg["d_distance_travelled_km"] is not None:
            assert r.distance_km == pytest.approx(float(leg["d_distance_travelled_km"]))


def test_rows_are_unique_per_trip_and_delivery(frame_and_legs):
    df, _ = frame_and_legs
    assert not df.duplicated(["trip_id", "leg"]).any()


def test_kpi_block_counts_trips_and_deliveries_separately(frame_and_legs):
    df, _ = frame_and_legs
    k = tta._kpi_block(df)
    assert k["trips"] == df["trip_id"].nunique()
    assert k["deliveries"] == len(df)


def test_one_per_trip_keeps_the_last_delivery_to_arrive():
    t = pd.Timestamp("2026-10-06")
    df = pd.DataFrame([
        {"trip_id": 7, "leg": 1, "ata_dt": t + pd.Timedelta(hours=40)},   # arrived LAST, though seq 1
        {"trip_id": 7, "leg": 2, "ata_dt": t + pd.Timedelta(hours=23)},
        {"trip_id": 8, "leg": 1, "ata_dt": pd.NaT},
        {"trip_id": 8, "leg": 2, "ata_dt": pd.NaT},                        # none arrived: highest seq
    ])
    got = tta.one_per_trip(df).set_index("trip_id")["leg"].to_dict()
    assert got == {7: 1, 8: 2}


def test_trip_counts_works_on_columns_and_on_a_trip_index():
    df = pd.DataFrame({"trip_id": [1, 1, 2]})
    assert tta.trip_counts(df) == {"trips": 2, "deliveries": 3}
    assert tta.trip_counts(df.set_index("trip_id")) == {"trips": 2, "deliveries": 3}
