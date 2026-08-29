"""Local trip feed (tripDetailsTtaLocalReport) parsing and adaptation.

The local feed speaks a different dialect from the zonal ttaReport feed:
word-form durations, embedded parenthesised codes, and its own key names.
Every test here pins a difference that would otherwise fail silently —
producing NULL columns or forked dimensions rather than an error.
"""
import logging

import pytest

from backend.app.services.tta_ingestion import parse_duration_min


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
