"""Multi-drop trip header: which delivery the booking / closing / reason come from.

eTrans sends one record per delivery and they can differ (2026-10-18, 16-17 Oct:
trip 30272992 booked 21:48 and 22:20, closed 07:47 'TRIP CLOSE BY GRN' and
07:53 'DESTINATION REACHED'). The header used to be whichever came last.
"""
from datetime import datetime

from backend.app.services.tta_ingestion import pick_header_legs

LEG1 = {"i_trip_seq": 1, "dt_booking": datetime(2026, 10, 15, 21, 48, 21),
        "dt_trip_end": datetime(2026, 10, 16, 7, 47, 37), "s_close_reason": "TRIP CLOSE BY GRN"}
LEG2 = {"i_trip_seq": 2, "dt_booking": datetime(2026, 10, 15, 22, 20, 40),
        "dt_trip_end": datetime(2026, 10, 16, 7, 53, 19), "s_close_reason": "DESTINATION REACHED"}


def test_default_is_earliest_booking_and_latest_close():
    b, c = pick_header_legs([LEG2, LEG1], "earliest", "latest")
    assert b is LEG1 and c is LEG2


def test_close_reason_follows_the_chosen_close():
    _, c = pick_header_legs([LEG1, LEG2], "earliest", "first")
    assert c["s_close_reason"] == "TRIP CLOSE BY GRN"


def test_first_and_last_order_by_trip_seq_not_arrival_order():
    b, c = pick_header_legs([LEG2, LEG1], "last", "first")
    assert b is LEG2 and c is LEG1


def test_earliest_booking_need_not_be_seq_1():
    late_first = dict(LEG1, dt_booking=datetime(2026, 10, 15, 23, 0))
    b, _ = pick_header_legs([late_first, LEG2], "earliest", "latest")
    assert b is LEG2


def test_missing_timestamps_are_ignored_then_fall_back_to_last():
    no_end = dict(LEG2, dt_trip_end=None)
    _, c = pick_header_legs([LEG1, no_end], "earliest", "latest")
    assert c is LEG1
    _, c = pick_header_legs([dict(LEG1, dt_trip_end=None), no_end], "earliest", "latest")
    assert c["i_trip_seq"] == 2


def test_unknown_rule_falls_back_to_default_instead_of_failing():
    b, c = pick_header_legs([LEG1, LEG2], "oldest", "newest")
    assert b is LEG1 and c is LEG2
