"""Local trip feed (tripDetailsTtaLocalReport) parsing and adaptation.

The local feed speaks a different dialect from the zonal ttaReport feed:
word-form durations, embedded parenthesised codes, and its own key names.
Every test here pins a difference that would otherwise fail silently —
producing NULL columns or forked dimensions rather than an error.
"""
import logging

import pytest

from backend.app.services.tta_ingestion import (
    map_metrics_row,
    map_trip_row,
    parse_duration_min,
    split_code,
)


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
