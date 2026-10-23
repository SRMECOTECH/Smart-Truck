"""Local trip feed (tripDetailsTtaLocalReport) parsing and adaptation.

The local feed speaks a different dialect from the zonal ttaReport feed:
word-form durations, embedded parenthesised codes, and its own key names.
Every test here pins a difference that would otherwise fail silently —
producing NULL columns or forked dimensions rather than an error.
"""
import logging
from datetime import datetime, timedelta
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

        with patch.object(ls, "_request_retrying", return_value=[]) as req:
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
        with patch.object(ls, "_request_retrying", return_value={"error": "nope"}):
            assert ls.fetch_local_trips(datetime(2026, 8, 28),
                                        datetime(2026, 8, 29)) == []


class TestWatermarkKeys:

    def test_local_and_zonal_watermarks_are_separate(self, db_available):
        """The two feeds must not share a watermark.

        This test writes a real row to app_settings and MUST put it back. A
        watermark is not inert state: the sync computes its fetch window from
        it, so a stale 2026-01-02 left behind here makes the first real local
        run ask the upstream for ~8 months of trips at 529/day, one GPS request
        each. That is the runaway-window shape that exhausted the box on
        2026-08-26 (22,723,069 pings in one run).
        """
        from backend.app.core.database import get_connection
        from backend.app.services.tta_api_sync import (LOCAL_WATERMARK_KEY,
                                                       WATERMARK_KEY,
                                                       get_watermark, set_watermark)
        assert LOCAL_WATERMARK_KEY != WATERMARK_KEY
        conn = get_connection()
        try:
            # Capture the raw stored value so it can be restored byte-for-byte,
            # including the case where the row did not exist at all.
            with conn.cursor() as cur:
                cur.execute("SELECT s_value FROM app_settings WHERE s_key = %s",
                            (LOCAL_WATERMARK_KEY,))
                row = cur.fetchone()
            local_before = row["s_value"] if row else None

            try:
                zonal_before = get_watermark(conn)
                stamp = datetime(2026, 1, 2, 3, 4, 5)
                set_watermark(conn, stamp, key=LOCAL_WATERMARK_KEY)
                assert get_watermark(conn, key=LOCAL_WATERMARK_KEY) == stamp
                assert get_watermark(conn) == zonal_before, "local moved the zonal watermark"
            finally:
                with conn.cursor() as cur:
                    if local_before is None:
                        cur.execute("DELETE FROM app_settings WHERE s_key = %s",
                                    (LOCAL_WATERMARK_KEY,))
                    else:
                        cur.execute(
                            "INSERT INTO app_settings (s_key, s_value) VALUES (%s, %s) "
                            "ON DUPLICATE KEY UPDATE s_value = VALUES(s_value)",
                            (LOCAL_WATERMARK_KEY, local_before))
                conn.commit()
        finally:
            conn.close()


# ======================================================================
# Orchestration — the pieces that make the feed actually run
# ======================================================================

class TestLocalGpsWindow:
    """The GPS window is what decides whether a local trip gets a trail at all."""

    def _trip(self, **kw):
        base = {"booking_date": "2026-08-31 09:00:00", "dept_date": "2026-08-31 10:00:00"}
        base.update(kw)
        return base

    def test_ata_is_preferred_as_the_end(self):
        from backend.app.services.tta_local_sync import local_gps_window
        start, end = local_gps_window(self._trip(ata="2026-08-31 14:30:00",
                                                transit_time="1 Hour"))
        assert start == datetime(2026, 8, 31, 9, 0)
        assert end == datetime(2026, 8, 31, 14, 30), "ata_time must win over declared transit"

    def test_departure_plus_transit_recovers_a_window_without_ata(self):
        """255 of 529 trips arrive with no ata_time; this recovers 209 of them."""
        from backend.app.services.tta_local_sync import local_gps_window
        start, end = local_gps_window(
            self._trip(ata=None, transit_time="2 Hours 30 Minutes"))
        assert end == datetime(2026, 8, 31, 12, 30)

    def test_delivery_date_is_never_the_end(self):
        """It is date-only on 318/529 rows, so using it truncates the trail to
        midnight of the delivery day — before the truck arrived."""
        from backend.app.services.tta_local_sync import local_gps_window
        _, end = local_gps_window(self._trip(ata=None, transit_time=None,
                                             delivery_date="2026-09-01 00:00:00"))
        assert end is None

    def test_no_resolvable_end_is_not_a_failure(self):
        from backend.app.services.tta_local_sync import local_gps_window
        start, end = local_gps_window(self._trip(ata=None, transit_time=None))
        assert start is not None and end is None

    def test_a_backwards_window_is_treated_as_unresolvable(self):
        """An end before the start fetches nothing but would be reported as a
        successful empty trail, hiding a bad stamp behind a plausible result."""
        from backend.app.services.tta_local_sync import local_gps_window
        _, end = local_gps_window(self._trip(ata="2026-08-31 08:00:00"))
        assert end is None


class TestLocalBlockBuilding:

    def test_a_trip_with_no_window_still_yields_its_row(self):
        """The trip must be ingested even when it can have no trail."""
        from backend.app.services import tta_local_sync as ls
        block, failed = ls._build_local_block_safe(
            {"vehicle_no": "JH05DQ5286", "trip_no": 1, "booking_date": None})
        assert failed is None, "an unresolvable window is not a GPS failure"
        assert block["gps"] == []
        assert block["trip"]["trip_no"] == 1

    def test_a_gps_failure_flags_the_trip_but_keeps_the_row(self, monkeypatch):
        """GPS is never silently dropped: the caller holds the watermark so the
        window is retried, and the trip row still lands meanwhile."""
        from backend.app.services import tta_local_sync as ls

        def boom(*a, **kw):
            raise RuntimeError("upstream down")
        monkeypatch.setattr(ls, "_fetch_gps_resilient", boom)

        block, failed = ls._build_local_block_safe({
            "vehicle_no": "JH05DQ5286", "trip_no": 42,
            "booking_date": "2026-08-31 09:00:00", "ata": "2026-08-31 11:00:00"})
        assert failed == 42
        assert block["gps"] == []
        assert block["trip"]["trip_no"] == 42


class TestBoundedFetch:

    def test_the_local_module_never_uses_the_unbounded_path(self):
        """Neither pipeline may fetch a whole window at once.

        fetch_blocks materialised every ping before returning — the shape that
        exhausted the box on 2026-08-26 with 22,723,069 pings, and kept the
        zonal sync switched off for days afterwards. It has been REMOVED rather
        than deprecated, so this asserts it cannot come back by accident in
        either module.

        Checked against the AST rather than the source text: the module
        docstring names fetch_blocks in order to explain why it is not used,
        and a substring grep cannot tell an explanation from a call.
        """
        import ast
        import inspect
        from backend.app.services import tta_local_sync as ls

        from backend.app.services import tta_api_sync as zs

        for mod in (ls, zs):
            tree = ast.parse(inspect.getsource(mod))
            referenced = {
                n.id for n in ast.walk(tree) if isinstance(n, ast.Name)
            } | {
                n.attr for n in ast.walk(tree) if isinstance(n, ast.Attribute)
            } | {
                alias.name for n in ast.walk(tree)
                if isinstance(n, ast.ImportFrom) for alias in n.names
            } | {
                n.name for n in ast.walk(tree) if isinstance(n, ast.FunctionDef)
            }
            assert "fetch_blocks" not in referenced, (
                f"{mod.__name__} must not define, call or import fetch_blocks — "
                "use the iter_*_block_batches generator, which ingests each "
                "batch and lets it go")

    def test_batches_are_bounded_by_batch_size(self, monkeypatch):
        from backend.app.services import tta_local_sync as ls

        trips = [{"trip_no": i, "vehicle_no": "V1"} for i in range(7)]
        monkeypatch.setattr(ls, "_collect_local_trips", lambda *a, **kw: trips)
        monkeypatch.setattr(ls, "_build_local_batch",
                            lambda chunk: ([{"vehicle": "V1", "trip": t, "gps": []}
                                            for t in chunk], []))
        sizes = [len(blocks) for blocks, _ in
                 ls.iter_local_block_batches(datetime(2026, 8, 31),
                                             datetime(2026, 9, 1), batch_size=3)]
        assert sizes == [3, 3, 1], "the window must arrive in bounded batches"


class TestLocalSyncGuards:

    def test_refuses_to_run_when_not_configured(self, monkeypatch):
        from backend.app.services import tta_local_sync as ls
        monkeypatch.setattr(type(ls.settings), "TMS_LOCAL_SYNC_READY",
                            property(lambda self: False))
        assert ls.run_local_sync()["status"] == "not_configured"

    def test_skips_when_another_sync_holds_the_shared_lock(self, monkeypatch, db_available):
        """Local and zonal share _sync_lock on purpose — same GPS worker pool,
        same upstream — so they serialise instead of competing."""
        from backend.app.services import tta_local_sync as ls
        monkeypatch.setattr(type(ls.settings), "TMS_LOCAL_SYNC_READY",
                            property(lambda self: True))
        # test-only lock name: a real backfill holding the production lock
        # must not decide this test
        monkeypatch.setattr(ls._sync_lock, "NAME", "smart_truck_tms_sync_test")
        ls._sync_lock.acquire()
        try:
            assert ls.run_local_sync()["status"] == "already_running"
        finally:
            ls._sync_lock.release()


class TestRunRowScope:

    def test_run_rows_carry_the_feed_they_came_from(self, db_available):
        """Both feeds write to tta_sync_runs; without the column the ETL screen
        cannot tell a local run from a zonal one."""
        from backend.app.core.database import get_connection
        from backend.app.services.tta_api_sync import _bootstrap_runs, get_recent_runs
        conn = get_connection()
        try:
            _bootstrap_runs(conn)
            with conn.cursor() as cur:
                cur.execute("SHOW COLUMNS FROM tta_sync_runs LIKE 's_trip_scope'")
                col = cur.fetchone()
            assert col is not None, "tta_sync_runs.s_trip_scope missing"
            assert col["Default"] == "ZONAL", (
                "pre-existing rows must default to ZONAL, not to the new feed")
            for r in get_recent_runs(conn, limit=5, trip_scope="LOCAL"):
                assert r["s_trip_scope"] == "LOCAL"
        finally:
            conn.close()


class TestScopeFilterPlumbing:
    """A scope nobody can filter on is a column, not a feature."""

    def test_trip_scopes_is_advertised_to_drilldown_clients(self):
        from backend.app.services.drilldown_catalog import TTA_FILTERS
        assert "trip_scopes" in TTA_FILTERS

    def test_apply_filters_narrows_by_scope(self):
        import pandas as pd
        from backend.app.services.tta_dashboard import apply_filters
        df = pd.DataFrame({"trip_scope": ["ZONAL", "LOCAL", "ZONAL"],
                           "dept_dt": pd.to_datetime(["2026-08-31"] * 3)})
        assert len(apply_filters(df, {"trip_scopes": ["LOCAL"]})) == 1
        assert len(apply_filters(df, {"trip_scopes": ["ZONAL"]})) == 2
        assert len(apply_filters(df, {})) == 3, "no filter must not narrow"

    def test_scope_is_groupable_and_exported(self):
        from backend.app.services.tta_dashboard import GROUP_FIELDS, RECORD_COLS
        assert "trip_scope" in GROUP_FIELDS
        assert "trip_scope" in RECORD_COLS

    def test_dashboard_filters_accepts_the_param(self):
        import inspect
        from backend.app.api.tta_dashboard import dashboard_filters
        assert "trip_scopes" in inspect.signature(dashboard_filters).parameters


# ======================================================================
# Sync window cap — what makes re-enabling a long-idle schedule safe
# ======================================================================

class TestWindowCap:
    """The window is (watermark - lookback) .. now, so an idle feed asks for
    everything it missed in one tick. Memory is bounded by the batched fetch;
    wall clock is not. Measured 2026-08-31: the zonal watermark sat at
    2026-08-01, so switching the schedule on would have attempted 30.6 days --
    ~92,000 trips at one GPS request each -- holding the shared sync lock
    throughout.
    """

    def test_a_short_window_is_left_alone(self):
        from backend.app.services.tta_api_sync import cap_window
        start = datetime(2026, 8, 31, 6, 0)
        end = datetime(2026, 8, 31, 9, 0)
        got, capped = cap_window(start, end)
        assert got == end and capped is False

    def test_a_long_window_is_clamped_to_the_ceiling(self, monkeypatch):
        from backend.app.services import tta_api_sync as zs
        monkeypatch.setattr(type(zs.settings), "TMS_SYNC_MAX_WINDOW_HOURS", 24)
        start = datetime(2026, 8, 1, 0, 0)
        end = datetime(2026, 8, 31, 0, 0)
        got, capped = zs.cap_window(start, end)
        assert capped is True
        assert got == datetime(2026, 8, 2, 0, 0), "the cap must be measured from the start"

    def test_the_end_moves_not_the_start(self, monkeypatch):
        """Clamping the START would silently skip the backlog. Clamping the END
        makes the feed walk forward one bounded step per run, because the
        watermark is set to whatever end was actually covered."""
        from backend.app.services import tta_api_sync as zs
        monkeypatch.setattr(type(zs.settings), "TMS_SYNC_MAX_WINDOW_HOURS", 6)
        start = datetime(2026, 8, 1, 0, 0)
        end, _ = zs.cap_window(start, datetime(2026, 8, 10, 0, 0))
        assert end == datetime(2026, 8, 1, 6, 0)
        # Next run resumes from the covered end, so nothing between is dropped.
        end2, _ = zs.cap_window(end, datetime(2026, 8, 10, 0, 0))
        assert end2 == datetime(2026, 8, 1, 12, 0)

    def test_a_backlog_is_eventually_consumed(self, monkeypatch):
        """The cap must converge, not stall — otherwise it is an outage."""
        from backend.app.services import tta_api_sync as zs
        monkeypatch.setattr(type(zs.settings), "TMS_SYNC_MAX_WINDOW_HOURS", 24)
        cursor = datetime(2026, 8, 1)
        target = datetime(2026, 8, 31)
        runs = 0
        while cursor < target and runs < 100:
            cursor, _ = zs.cap_window(cursor, target)
            runs += 1
        assert cursor == target, "the feed never caught up"
        assert runs == 30, f"expected 30 bounded runs to clear 30 days, got {runs}"

    def test_zero_disables_the_cap(self, monkeypatch):
        from backend.app.services import tta_api_sync as zs
        monkeypatch.setattr(type(zs.settings), "TMS_SYNC_MAX_WINDOW_HOURS", 0)
        start, end = datetime(2026, 8, 1), datetime(2026, 12, 1)
        got, capped = zs.cap_window(start, end)
        assert got == end and capped is False

    def test_both_pipelines_use_the_same_cap(self):
        """One ceiling, one implementation — the local feed needs it most
        (~529 trips/day), so it must not drift to its own copy."""
        import ast
        import inspect
        from backend.app.services import tta_local_sync as ls
        tree = ast.parse(inspect.getsource(ls))
        called = {n.func.id for n in ast.walk(tree)
                  if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)}
        assert "cap_window" in called, "run_local_sync must cap its window too"
        defined = {n.name for n in ast.walk(tree) if isinstance(n, ast.FunctionDef)}
        assert "cap_window" not in defined, "local must reuse the shared cap, not redefine it"


# ======================================================================
# Regressions from the 2026-09-02 production-readiness review
# ======================================================================

class TestCapWindowAnchor:
    """The cap must measure from the WATERMARK, not from window_start.

    window_start is already `watermark - lookback`, so capping from there
    advances the watermark by (cap - lookback) instead of cap. Measured with a
    24h cap: lookback 120min advanced 22h, 1440min advanced 0h (frozen
    forever), 1500min went BACKWARDS 1h per run — and every run still reported
    "ok". `lookback_minutes` is operator-editable from the ETL screen and
    validated only as 0..100000, so this was reachable in production.
    """

    def test_lookback_equal_to_the_cap_still_advances(self, monkeypatch):
        from backend.app.services import tta_api_sync as zs
        monkeypatch.setattr(type(zs.settings), "TMS_SYNC_MAX_WINDOW_HOURS", 24)
        wm = datetime(2026, 8, 1)
        start = wm - timedelta(minutes=1440)          # lookback == cap
        end, capped = zs.cap_window(start, datetime(2026, 9, 2), anchor=wm)
        assert capped is True
        assert end == wm + timedelta(hours=24), "the watermark must move a full cap"

    def test_lookback_larger_than_the_cap_does_not_rewind(self, monkeypatch):
        from backend.app.services import tta_api_sync as zs
        monkeypatch.setattr(type(zs.settings), "TMS_SYNC_MAX_WINDOW_HOURS", 24)
        wm = datetime(2026, 8, 1)
        start = wm - timedelta(minutes=1500)          # lookback > cap
        end, _ = zs.cap_window(start, datetime(2026, 9, 2), anchor=wm)
        assert end > wm, "the watermark went backwards"

    def test_anchor_defaults_to_window_start(self, monkeypatch):
        """Callers without a watermark (first ever run) keep the old behaviour."""
        from backend.app.services import tta_api_sync as zs
        monkeypatch.setattr(type(zs.settings), "TMS_SYNC_MAX_WINDOW_HOURS", 6)
        start = datetime(2026, 8, 1)
        end, _ = zs.cap_window(start, datetime(2026, 8, 10))
        assert end == start + timedelta(hours=6)


class TestBoundedHold:
    """An unconditional hold plus a capped window is a permanent stall.

    Before the cap, holding meant the next window merely grew. With the cap it
    is PINNED, so one trip whose GPS can never be fetched freezes the feed
    forever while every run reports "partial". At ~529 local trips/day that is
    close to inevitable.
    """

    def test_no_failures_means_no_hold(self, db_available):
        from backend.app.core.database import get_connection
        from backend.app.services.tta_api_sync import should_hold
        conn = get_connection()
        try:
            hold, attempts, gave_up = should_hold(conn, "__test_wm__",
                                                  datetime(2026, 9, 1), [])
            assert (hold, attempts, gave_up) == (False, 0, False)
        finally:
            conn.close()

    def test_the_hold_is_bounded_and_then_gives_up(self, db_available):
        from backend.app.core.database import get_connection
        from backend.app.services import tta_api_sync as zs
        conn = get_connection()
        key = "__test_wm_bounded__"
        try:
            window = datetime(2026, 9, 1)
            seen = []
            for _ in range(zs.MAX_HOLD_RUNS + 1):
                hold, attempts, gave_up = zs.should_hold(conn, key, window, [123])
                seen.append((hold, gave_up))
                if gave_up:
                    break
            assert seen[0][0] is True, "a first failure should be retried"
            assert seen[-1][1] is True, "the hold must eventually give up"
            assert len(seen) <= zs.MAX_HOLD_RUNS, "gave up later than MAX_HOLD_RUNS"
        finally:
            zs._clear_hold(conn, key)
            conn.close()

    def test_a_new_window_resets_the_counter(self, db_available):
        """A different window is a different problem, not a continuation."""
        from backend.app.core.database import get_connection
        from backend.app.services import tta_api_sync as zs
        conn = get_connection()
        key = "__test_wm_reset__"
        try:
            zs.should_hold(conn, key, datetime(2026, 9, 1), [1])
            hold, attempts, gave_up = zs.should_hold(conn, key, datetime(2026, 9, 2), [1])
            assert attempts == 1 and hold is True and gave_up is False
        finally:
            zs._clear_hold(conn, key)
            conn.close()


class TestTransitTimeIsUntrusted:
    """The feed's duration is unbounded text and it reaches timedelta()."""

    def _trip(self, transit):
        return {"booking_date": "2026-08-31 09:00:00",
                "dept_date": "2026-08-31 10:00:00", "ata": None,
                "transit_time": transit}

    def test_an_absurd_duration_does_not_raise(self):
        """'9999999 Days' raised OverflowError out of local_gps_window, which
        sits OUTSIDE _build_local_block_safe's try — aborting the whole run and
        holding the watermark, so every later run died identically forever."""
        from backend.app.services.tta_local_sync import local_gps_window
        _, end = local_gps_window(self._trip("9999999 Days"))
        assert end is None

    def test_a_merely_huge_duration_is_rejected_not_believed(self):
        from backend.app.services.tta_local_sync import local_gps_window
        _, end = local_gps_window(self._trip("999999 Days"))
        assert end is None, "a GPS window ending in the year 4764 is not a journey"

    def test_a_plausible_duration_still_works(self):
        from backend.app.services.tta_local_sync import local_gps_window
        _, end = local_gps_window(self._trip("2 Hours 30 Minutes"))
        assert end == datetime(2026, 8, 31, 12, 30)

    def test_a_zero_duration_is_a_measurement_not_an_absence(self):
        """`if dept and transit_min:` treated a 0-minute transit as MISSING, so
        "45 Seconds" got no GPS window at all while "2 Minutes" got one.

        With `is not None` the window becomes booking -> departure: the in-plant
        period, which is exactly the trail a sub-minute transit has. Whether a
        window is usable is then decided by the backwards-window guard, not by
        an accident of falsiness.
        """
        from backend.app.services.tta_local_sync import local_gps_window
        start, end = local_gps_window(self._trip("45 Seconds"))
        assert start == datetime(2026, 8, 31, 9, 0)     # booking
        assert end == datetime(2026, 8, 31, 10, 0)      # departure + 0 min

    def test_a_zero_duration_with_no_gap_is_still_unresolvable(self):
        """When departure == booking there is no window, and the backwards
        guard — not the falsiness of 0 — is what says so."""
        from backend.app.services.tta_local_sync import local_gps_window
        _, end = local_gps_window({"booking_date": "2026-08-31 10:00:00",
                                   "dept_date": "2026-08-31 10:00:00",
                                   "ata": None, "transit_time": "45 Seconds"})
        assert end is None


class TestBackfillRangeIsInclusive:

    def test_a_same_day_backfill_is_not_a_silent_no_op(self):
        """The API reports 'Local backfill 1st .. 1st started'; the worker's
        range is half-open, so without the +1 day it ran zero chunks and
        recorded {"status": "ok"} — indistinguishable from 'no data that day'."""
        import inspect
        from backend.app.api import tta_sync
        src = inspect.getsource(tta_sync.trigger_local_backfill)
        assert "timedelta(days=1)" in src, (
            "the inclusive end date must be widened before it reaches the worker")


class TestRunListsAreScopedAndClamped:

    def test_the_zonal_run_list_excludes_local_runs(self):
        """Both feeds write tta_sync_runs and LIMIT is applied in SQL, so an
        unscoped zonal list can return only local rows."""
        import inspect
        from backend.app.api import tta_sync
        src = inspect.getsource(tta_sync.sync_runs)
        assert 'trip_scope="ZONAL"' in src

    def test_the_local_run_list_clamps_its_limit(self):
        """`LIMIT -1` is a MySQL 1064, which is not in _STORE_UNAVAILABLE_CODES
        and so surfaces as a bare 500."""
        import inspect
        from backend.app.api import tta_sync
        src = inspect.getsource(tta_sync.local_sync_runs)
        assert "min(max(limit, 1), 100)" in src


class TestWaypointDrillsAreNotCrossTenant:

    def test_waypoint_event_drills_are_fleet_wide_only(self):
        """_event_run enforces per-record tenancy only for subject='trip', and
        waypoint_detail() has no consignor filter — so a scoped caller would
        have read every tenant's trips at that waypoint."""
        from backend.app.services.drilldown_catalog import CATALOG
        for key in ("waypoint.visits", "waypoint.detained", "waypoint.rolled_through"):
            assert CATALOG[key].scoped_available is False, f"{key} leaks across tenants"


class TestRawJsonFidelity:

    def test_the_original_coded_strings_survive(self):
        """The split writes back to the feed's OWN key for all four coded
        fields, so 'NAME ( CODE )' was destroyed before raw_json was built."""
        from backend.app.services.tta_local_adapter import normalize_local_trip
        raw = {"trip_no": 1, "transporter": "SIDHU TRAILOR SERVICE ( 0000015806 )",
               "destination": "CRM BARA ( C036 )"}
        out = normalize_local_trip(raw)
        assert out["transporter"] == "SIDHU TRAILOR SERVICE"
        assert out["trans_code"] == "0000015806"
        assert out["_feed_original"]["transporter"] == "SIDHU TRAILOR SERVICE ( 0000015806 )"
        assert out["_feed_original"]["destination"] == "CRM BARA ( C036 )"

    def test_the_caller_dict_is_still_not_mutated(self):
        from backend.app.services.tta_local_adapter import normalize_local_trip
        raw = {"trip_no": 1, "transporter": "X ( 9 )"}
        normalize_local_trip(raw)
        assert raw["transporter"] == "X ( 9 )"
