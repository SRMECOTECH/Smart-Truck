"""Local trip feed (tripDetailsTtaLocalReport) parsing and adaptation.

The local feed speaks a different dialect from the zonal ttaReport feed:
word-form durations, embedded parenthesised codes, and its own key names.
Every test here pins a difference that would otherwise fail silently —
producing NULL columns or forked dimensions rather than an error.
"""
import logging
from datetime import datetime
from unittest.mock import patch

import pytest

from backend.app.services.tta_ingestion import (
    map_metrics_row,
    map_trip_row,
    parse_duration_min,
    split_code,
)
from backend.app.services.tta_local_adapter import normalize_local_trip


class TestWordDurations:
    """The local feed's duration format. Seconds are truncated, not rounded."""

    @pytest.mark.parametrize("raw,expected", [
        (" 4 Hours 24 Minutes 34 Seconds", 264),
        (" 15 Hours 59 Minutes 22 Seconds", 959),
        (" 1 Hour 54 Minutes 51 Seconds", 114),      # singular "Hour"
        ("  10 Minutes 42 Seconds", 10),             # no hours component
        ("1 Day 2 Hours 30 Minutes 59 Seconds", 1590),
        ("45 Seconds", 0),                           # sub-minute is 0, not None
    ])
    def test_word_form_parses(self, raw, expected):
        assert parse_duration_min(raw) == expected

    @pytest.mark.parametrize("raw,expected", [
        ("1 Days 05:36", 1776),
        ("14:29", 869),
    ])
    def test_colon_form_still_parses(self, raw, expected):
        """Zonal regression: colon form must win when both could match."""
        assert parse_duration_min(raw) == expected

    @pytest.mark.parametrize("raw", ["", "   ", "NA", "N/A", None])
    def test_blank_and_na_are_none(self, raw):
        assert parse_duration_min(raw) is None

    def test_unparseable_logs_a_warning(self, caplog):
        """A non-empty value we cannot read must be visible in logs, not silent.
        This is what makes a future upstream format change discoverable."""
        with caplog.at_level(logging.WARNING):
            assert parse_duration_min("about four hours") is None
        assert "Unparseable duration" in caplog.text

    def test_na_does_not_warn(self, caplog):
        """'NA' is a known sentinel, not a parse failure — it must stay quiet."""
        with caplog.at_level(logging.WARNING):
            parse_duration_min("NA")
        assert "Unparseable duration" not in caplog.text


class TestSplitCode:
    """Local dimension strings carry their code inline: 'Name ( CODE )'."""

    @pytest.mark.parametrize("raw,name,code", [
        ("SIDHU TRAILOR SERVICE ( 0000015806 ) ", "SIDHU TRAILOR SERVICE", "0000015806"),
        ("CRM Complex Bara ( 0000604628 ) ", "CRM Complex Bara", "0000604628"),
        ("CRM BARA ( C036 ) ", "CRM BARA", "C036"),
        ("Hot Strip Mill ( 067 ) ", "Hot Strip Mill", "067"),
        ("LD3&TSCR Plant ( 062 ) ", "LD3&TSCR Plant", "062"),
    ])
    def test_splits_name_and_code(self, raw, name, code):
        assert split_code(raw) == (name, code)

    def test_no_code_returns_name_only(self):
        """Zonal-style plain values must survive untouched."""
        assert split_code("TATA STEEL-JSR") == ("TATA STEEL-JSR", None)

    def test_name_containing_parentheses(self):
        """The trailing group is the code; earlier parentheses belong to the name."""
        assert split_code("ACME (India) Pvt Ltd ( 0000012345 )") == (
            "ACME (India) Pvt Ltd", "0000012345")

    @pytest.mark.parametrize("raw", [None, "", "   ", "NA"])
    def test_blank_is_none_pair(self, raw):
        assert split_code(raw) == (None, None)

    def test_bare_code_keeps_the_code_as_the_name(self):
        """A value that is only a code must not null the dimension name —
        distinct codes merging under one NULL bucket is the same silent
        corruption a forked lane is, inverted."""
        assert split_code("( 0000012345 )") == ("0000012345", "0000012345")

    def test_destination_name_matches_zonal_form(self):
        """The whole point: the split name must equal what zonal stores, or the
        same physical lane appears twice in every lane KPI."""
        assert split_code("CRM BARA ( C036 ) ")[0] == "CRM BARA"


class TestMapperNewColumns:

    def test_scope_defaults_to_zonal(self):
        """A zonal record carries no scope key; it must still be stamped."""
        row = map_trip_row({"trip_no": 29000001})
        assert row["s_trip_scope"] == "ZONAL"

    def test_scope_is_taken_when_supplied(self):
        row = map_trip_row({"trip_no": 767942, "s_trip_scope": "LOCAL"})
        assert row["s_trip_scope"] == "LOCAL"

    def test_new_dimension_columns_map(self):
        row = map_trip_row({
            "trip_no": 767942,
            "load_plant": "Hot Strip Mill", "load_plant_code": "067",
            "dest_node_code": "C036", "cne_code": "0000604628",
            "geo_id": 669,
        })
        assert row["s_load_plant"] == "Hot Strip Mill"
        assert row["s_load_plant_code"] == "067"
        assert row["s_dest_node_code"] == "C036"
        assert row["s_cne_code"] == "0000604628"
        assert row["i_ext_geo_id"] == 669

    def test_geo_id_zero_is_null(self):
        """0 is the feed's 'no fence' sentinel (228/529 rows) — not fence 0."""
        assert map_trip_row({"trip_no": 1, "geo_id": 0})["i_ext_geo_id"] is None

    def test_metrics_ship_to_address_and_pin(self):
        m = map_metrics_row({"consignee_pin": 831009,
                             "ship_to_address": "CRM Complex Bara, Bara Road"}, 767942)
        assert m["i_cne_pin"] == 831009
        assert m["s_ship_to_address"] == "CRM Complex Bara, Bara Road"

    def test_metrics_still_reads_zonal_cne_pin(self):
        assert map_metrics_row({"cne_pin": 832108}, 1)["i_cne_pin"] == 832108


# Verbatim row from tripDetailsTtaLocalReport, 2026-08-28 window.
LOCAL_ROW = {
    "trip_no": 767942, "vehicle_no": "JH05DG1903", "vehicle_type": "TRAILER",
    "consigner_name": "TATA STEEL-JSR", "origin": "JAMSHEDPUR",
    "load_plant": "Hot Strip Mill ( 067 ) ",
    "dt_booking": "28-Aug-2026 18:37:00", "dt_trip_start": "28-Aug-2026 18:37:00",
    "plant_vivo": "   ", "transporter": "SIDHU TRAILOR SERVICE ( 0000015806 ) ",
    "consignee": "CRM Complex Bara ( 0000604628 ) ",
    "destination": "CRM BARA ( C036 ) ", "eta_time": "29-Aug-2026 18:37:00",
    "ata_time": "NA", "transit_time": " 4 Hours 24 Minutes 34 Seconds",
    "close_reason": "TRIP CLOSED BY NEXT UPLOAD", "device_id": "0867440062083753",
    "driver_name": "N/A", "driver_mobile_no": "N/A",
    "delivery_date": "28-Aug-2026 18:37:00", "card_no": "JH05DG1903",
    "invoice_no": "1215419880", "material_desc": None,
    "ship_to_address": "CRM Complex Bara, Bara Road- Agrico,JAMSHEDPUR",
    "consignee_pin": 831009, "geo_id": 669,
}


class TestNormalizeLocalTrip:

    def test_renamed_keys_reach_canonical_names(self):
        n = normalize_local_trip(LOCAL_ROW)
        assert n["consignor"] == "TATA STEEL-JSR"
        assert n["asset_type"] == "TRAILER"
        assert n["eta"] == "29-Aug-2026 18:37:00"
        assert n["trip_closed_reason"] == "TRIP CLOSED BY NEXT UPLOAD"
        assert n["driver_no"] == "N/A"
        assert n["booking_date"] == "28-Aug-2026 18:37:00"
        assert n["dept_date"] == "28-Aug-2026 18:37:00"

    def test_codes_are_split_out(self):
        n = normalize_local_trip(LOCAL_ROW)
        assert n["transporter"] == "SIDHU TRAILOR SERVICE"
        assert n["trans_code"] == "0000015806"
        assert n["destination"] == "CRM BARA"
        assert n["dest_node_code"] == "C036"
        assert n["consignee"] == "CRM Complex Bara"
        assert n["cne_code"] == "0000604628"
        assert n["load_plant"] == "Hot Strip Mill"
        assert n["load_plant_code"] == "067"

    def test_scope_and_injected_fields(self):
        n = normalize_local_trip(LOCAL_ROW, status="C", cnr_id=540)
        assert n["s_trip_scope"] == "LOCAL"
        assert n["cnr_id"] == 540
        assert n["trip_status"] == "Close"

    def test_open_status_maps_to_open(self):
        assert normalize_local_trip(LOCAL_ROW, status="O")["trip_status"] == "Open"

    def test_ata_is_trip_end_not_delivery_date(self):
        """delivery_date is date-only; using it as a close stamp would put the
        trip end before the truck arrived."""
        arrived = {**LOCAL_ROW, "ata_time": "28-Aug-2026 23:01:34"}
        n = normalize_local_trip(arrived)
        assert n["ata"] == "28-Aug-2026 23:01:34"
        assert n["trip_closing_dt"] == "28-Aug-2026 23:01:34"

    def test_na_ata_leaves_both_stamps_unset(self):
        n = normalize_local_trip(LOCAL_ROW)
        assert n["ata"] is None
        assert n["trip_closing_dt"] is None

    def test_delivery_date_is_preserved_but_not_a_stamp(self):
        n = normalize_local_trip(LOCAL_ROW)
        assert n["delivery_date"] == "28-Aug-2026 18:37:00"

    def test_metrics_keys_pass_through_to_the_metrics_mapper(self):
        """transit_time / plant_vivo / material_desc already share their names
        with the zonal feed, so they must survive normalisation unrenamed."""
        m = map_metrics_row(normalize_local_trip(LOCAL_ROW), 767942)
        assert m["i_transit_time_min"] == 264
        assert m["s_ship_to_address"].startswith("CRM Complex Bara")
        assert m["i_cne_pin"] == 831009

    def test_round_trip_through_map_trip_row(self):
        row = map_trip_row(normalize_local_trip(LOCAL_ROW, cnr_id=540))
        assert row["i_trip_no"] == 767942
        assert row["s_trip_scope"] == "LOCAL"
        assert row["s_dest_node_name"] == "CRM BARA"     # not 'CRM BARA ( C036 )'
        assert row["i_trans_id"] == "0000015806"
        assert row["s_asset_id"] == "JH05DG1903"
        assert row["i_cnr_id"] == 540
        assert row["s_driver_name"] is None              # 'N/A' is a sentinel
        assert row["i_ext_geo_id"] == 669
        assert row["c_trip_status"] == "Close"

    def test_original_feed_keys_survive_for_raw_json(self):
        """raw_json is built from this dict, and it must stay a faithful record
        of what the feed sent — the zonal path stores its feed record verbatim,
        so local must not be the one scope you cannot debug from."""
        n = normalize_local_trip(LOCAL_ROW)
        for feed_key in ("vehicle_type", "consigner_name", "dt_booking",
                         "dt_trip_start", "eta_time", "close_reason",
                         "driver_mobile_no", "ata_time"):
            assert feed_key in n, f"{feed_key} was lost from the record"

    def test_caller_dict_is_not_mutated(self):
        """LOCAL_ROW is reused across this whole class; normalising must not
        alter the caller's dict."""
        before = dict(LOCAL_ROW)
        normalize_local_trip(LOCAL_ROW)
        assert LOCAL_ROW == before


class TestFetchLocalTrips:

    def test_posts_the_documented_payload(self):
        from backend.app.services import tta_local_sync as ls

        with patch.object(ls, "_request", return_value=[]) as req:
            ls.fetch_local_trips(datetime(2026, 8, 28), datetime(2026, 8, 29), "C")

        method, url = req.call_args[0][0], req.call_args[0][1]
        payload = req.call_args[1]["json"]
        assert method == "POST"
        assert url.endswith("/vehicle/track/tripDetailsTtaLocalReport")
        assert payload == {"fromDate": "2026-08-28 00:00",
                           "toDate": "2026-08-29 00:00",
                           "tripStatus": "C"}

    def test_non_list_response_is_empty(self):
        """A dict error envelope must not be mistaken for trips."""
        from backend.app.services import tta_local_sync as ls
        with patch.object(ls, "_request", return_value={"error": "nope"}):
            assert ls.fetch_local_trips(datetime(2026, 8, 28),
                                        datetime(2026, 8, 29)) == []


class TestWatermarkKeys:

    def test_local_and_zonal_watermarks_are_separate(self, db_available):
        from backend.app.core.database import get_connection
        from backend.app.services.tta_api_sync import (LOCAL_WATERMARK_KEY,
                                                       WATERMARK_KEY,
                                                       get_watermark, set_watermark)
        assert LOCAL_WATERMARK_KEY != WATERMARK_KEY
        conn = get_connection()
        try:
            zonal_before = get_watermark(conn)
            stamp = datetime(2026, 1, 2, 3, 4, 5)
            set_watermark(conn, stamp, key=LOCAL_WATERMARK_KEY)
            assert get_watermark(conn, key=LOCAL_WATERMARK_KEY) == stamp
            assert get_watermark(conn) == zonal_before, "local moved the zonal watermark"
        finally:
            conn.close()
