"""
TTA Trip + GPS Ingestion Service
--------------------------------
Parses the TTA export format and stores it into the reorganised
TTA tables (consignors, tta_trips, tta_trip_metrics, tta_trip_gps).

Supported input shapes (dynamic — all can repeat in one file):
  1. Text blocks:
        Vehicle : NL01AK9363
        Trip TTA Data:
        { ...tta record... }
        Trip-Gps Data:
        [ {...ping...}, ... ]
  2. Compact section headers (newer export layout):
        TRIP:
        { ...tta record... }
        TRIP-GPS:
        [ {...ping...}, ... ]
  3. Pure JSON: {"trip": {...}, "gps": [...]}  or a list of such objects,
     or a bare TTA record / list of TTA records (gps optional).

Called from:
  1. API: POST /api/v1/tta/upload  (file upload)
  3. CLI: python -m backend.app.services.tta_ingestion <file>
"""

import json
import logging
import re
import threading
from datetime import datetime
from pathlib import Path

from config.settings import settings
from backend.app.services.trip_metrics import eta_outcome, journey_metrics

logger = logging.getLogger(__name__)

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent.parent
GPS_BATCH_SIZE = 2000

# ============================================
# PROGRESS TRACKER (same pattern as data_migration)
# ============================================

_progress = {
    "running": False,
    "phase": "idle",
    "total_rows": 0,
    "processed_rows": 0,
    "inserted": 0,
    "skipped": 0,
    "percent": 0,
    "started_at": None,
    "elapsed_seconds": 0,
    "error": None,
    "trips": 0,
    "gps_points": 0,
}
_progress_lock = threading.Lock()


def get_tta_progress() -> dict:
    with _progress_lock:
        p = dict(_progress)
        if p["started_at"] and p["running"]:
            p["elapsed_seconds"] = round((datetime.now() - p["started_at"]).total_seconds(), 1)
        if isinstance(p["started_at"], datetime):
            p["started_at"] = p["started_at"].isoformat()
        return p


def _update(**kwargs):
    with _progress_lock:
        _progress.update(kwargs)
        if _progress["total_rows"] > 0:
            _progress["percent"] = round(
                _progress["processed_rows"] / _progress["total_rows"] * 100, 1
            )


# ============================================
# VALUE NORMALIZERS
# ============================================

_NA = {"", "na", "n/a", "null", "none", "nan", "-"}

_DATE_FORMATS = (
    "%d-%m-%Y %H:%M:%S",   # 13-07-2026 00:23:00
    "%d-%b-%Y %H:%M:%S",   # 14-Jul-2026 05:58:50
    "%d/%m/%Y %H:%M:%S",   # 13/07/2026 00:25:17  (GPS pings)
    "%d-%m-%Y %H:%M",
    "%d-%b-%Y %H:%M",
    "%d/%m/%Y %H:%M",
    "%Y-%m-%d %H:%M:%S",
    "%Y-%m-%dT%H:%M:%S",
    "%d-%m-%Y",
    "%d-%b-%Y",
    "%d/%m/%Y",
    "%Y-%m-%d",
)


def clean(val):
    """None-out NA-ish values; strip strings."""
    if val is None:
        return None
    if isinstance(val, str):
        s = val.strip()
        return None if s.lower() in _NA else s
    return val


_last_fmt = _DATE_FORMATS[0]


def parse_dt(val):
    global _last_fmt
    v = clean(val)
    if v is None or not isinstance(v, str):
        return v if isinstance(v, datetime) else None
    # A GPS trail is thousands of stamps in one format (the 3rd in the list):
    # trying the last format that worked first skips two raised ValueErrors
    # per ping — 30% of backfill CPU on 2026-10-19.
    for fmt in (_last_fmt, *_DATE_FORMATS):
        try:
            dt = datetime.strptime(v, fmt)
            _last_fmt = fmt
            return dt
        except ValueError:
            continue
    logger.warning("Unparseable datetime: %r", val)
    return None


def parse_int(val):
    v = clean(val)
    if v is None:
        return None
    try:
        return int(float(v))
    except (ValueError, TypeError):
        return None


def parse_float(val):
    v = clean(val)
    if v is None:
        return None
    try:
        return float(str(v).replace(",", "").replace("%", "").strip())
    except (ValueError, TypeError):
        return None


# The local feed glues a code into its dimension strings, padded:
#   'SIDHU TRAILOR SERVICE ( 0000015806 ) '  ->  name + transporter code
#   'CRM BARA ( C036 ) '                     ->  name + destination code
# Zonal stores the bare name, so the code MUST be split off at ingest. Stored
# raw, 'CRM BARA ( C036 )' would sit beside zonal's 'CRM BARA' and silently
# fork one lane into two across every lane KPI.
# [^()] rather than [^)] so a name containing its own parentheses is kept whole.
_CODE_RE = re.compile(r"^(.*?)\s*\(\s*([^()]+?)\s*\)\s*$")


def split_code(val):
    """'CRM BARA ( C036 ) ' -> ('CRM BARA', 'C036') ; 'PLAIN' -> ('PLAIN', None) ;
    '( 0000012345 )' -> ('0000012345', '0000012345')."""
    v = clean(val)
    if v is None:
        return None, None
    m = _CODE_RE.match(str(v))
    if not m:
        return str(v), None
    name = m.group(1).strip() or None
    code = m.group(2).strip() or None
    # A value that is ONLY a parenthesised code ('( 0000012345 )') would
    # otherwise store a NULL dimension name, merging every such row into one
    # bucket. Keep the code as the name so distinct values stay distinct.
    return (name or code), code


_DUR_RE = re.compile(
    r"(?:(\d+)\s*Days?\s*)?(\d{1,3}):(\d{2})(?::(\d{2}))?", re.IGNORECASE
)

# The local feed (tripDetailsTtaLocalReport) writes durations as words rather
# than colons: ' 4 Hours 24 Minutes 34 Seconds'. Units are singular or plural
# and any component may be absent (' 10 Minutes 42 Seconds' has no hours).
_DUR_WORD_RE = re.compile(r"(\d+)\s*(Day|Hour|Minute|Second)s?\b", re.IGNORECASE)
_UNIT_MINUTES = {"day": 1440, "hour": 60, "minute": 1, "second": 0}


def _parse_duration_words(text: str):
    """' 1 Hour 54 Minutes 51 Seconds' -> 114. None when no unit is present.

    Seconds contribute 0: the column contract is whole minutes, and the colon
    parser already captures an optional seconds group without using it.
    """
    parts = _DUR_WORD_RE.findall(text)
    if not parts:
        return None
    return sum(int(n) * _UNIT_MINUTES[u.lower()] for n, u in parts)


def parse_duration_min(val):
    """'1 Days 05:36' -> 1776 ; '14:29' -> 869 ;
    ' 4 Hours 24 Minutes 34 Seconds' -> 264 ; None-safe.

    Colon form is tried first: '1 Days 05:36' contains the word 'Days' and
    would otherwise parse as 1440 by the word rule, losing the 05:36.
    """
    v = clean(val)
    if v is None:
        return None
    m = _DUR_RE.search(str(v))
    if m:
        days = int(m.group(1) or 0)
        hours, minutes = int(m.group(2)), int(m.group(3))
        return days * 1440 + hours * 60 + minutes
    words = _parse_duration_words(str(v))
    if words is not None:
        return words
    # Non-empty but unreadable. clean() has already nulled NA/N-A/blank, so
    # reaching here means the upstream format changed — say so out loud.
    logger.warning("Unparseable duration: %r", val)
    return None


def parse_delivery_delta_min(val):
    """'Before By 1 Days 18:24' -> -2544 ; 'Delayed By 02:10' -> +130."""
    v = clean(val)
    if v is None:
        return None
    minutes = parse_duration_min(v)
    if minutes is None:
        return None
    low = str(v).lower()
    if "before" in low or "early" in low:
        return -minutes
    return minutes


_STATUS_SPEED_RE = re.compile(r"moving\s+(\d+)", re.IGNORECASE)


def parse_status(status):
    """'Moving 51 km/h' -> (1, 51) ; 'Stopped' -> (0, None)."""
    s = clean(status)
    if s is None:
        return 0, None
    m = _STATUS_SPEED_RE.search(s)
    if m:
        return 1, int(m.group(1))
    return (1, None) if s.lower().startswith("moving") else (0, None)


# ============================================
# FILE PARSER (dynamic)
# ============================================

def _decode_json_at(text: str, idx: int):
    return json.JSONDecoder().raw_decode(text, idx)


def parse_tta_text(raw: str) -> list[dict]:
    """
    Parse a TTA export into [{"vehicle", "trip", "gps"}].
    Handles both the sectioned text format and pure JSON payloads.
    """
    raw = raw.lstrip("﻿")
    stripped = raw.strip()

    # --- Pure JSON payloads (the whole file is a single JSON value) ---
    # Only take this path when the entire file parses as JSON. Exports that
    # start with a bare trip object but then carry a "TRIP-GPS:" section (and
    # therefore trailing non-JSON data) fall through to the sectioned scanner.
    if stripped.startswith(("{", "[")):
        try:
            data = json.loads(stripped)
        except json.JSONDecodeError:
            data = None
        if data is not None:
            records = data if isinstance(data, list) else [data]
            blocks = []
            for rec in records:
                if not isinstance(rec, dict):
                    continue
                trip = rec.get("trip") or rec.get("tta") or rec.get("trip_tta_data") or rec
                gps = rec.get("gps") or rec.get("trip_gps_data") or rec.get("gps_data") or []
                if trip.get("trip_no") is None and trip.get("i_trip_no") is None:
                    continue
                blocks.append({
                    "vehicle": clean(rec.get("vehicle") or trip.get("vehicle_no")),
                    "trip": trip,
                    "gps": gps if isinstance(gps, list) else [],
                })
            return blocks

    # --- Sectioned / mixed text format ---
    # Rather than depend on section headers (which vary: "Trip TTA Data:",
    # "TRIP:", or sometimes absent entirely before a leading object), scan the
    # raw text for JSON containers directly. A `{` starts a trip record; an `[`
    # appearing before the next trip record is that trip's GPS array. Any
    # "Vehicle : <id>" seen before a trip object is attached to it.
    blocks = []
    vehicle_re = re.compile(r"Vehicle\s*:\s*(\S+)", re.IGNORECASE)

    pos, n = 0, len(raw)
    while pos < n:
        obj_start = raw.find("{", pos)
        if obj_start == -1:
            break

        vm_all = vehicle_re.findall(raw, pos, obj_start)
        vehicle = vm_all[-1] if vm_all else None

        trip, trip_end = _decode_json_at(raw, obj_start)
        if not isinstance(trip, dict):
            pos = trip_end
            continue

        # A GPS array belongs to this trip only if it appears before the next
        # trip object. (The `[` of the array precedes the `{` of its own pings.)
        gps = []
        next_obj = raw.find("{", trip_end)
        next_arr = raw.find("[", trip_end)
        if next_arr != -1 and (next_obj == -1 or next_arr < next_obj):
            decoded, gps_end = _decode_json_at(raw, next_arr)
            if isinstance(decoded, list):
                gps = decoded
                trip_end = gps_end

        blocks.append({
            "vehicle": vehicle or clean(trip.get("vehicle_no")),
            "trip": trip,
            "gps": gps,
        })
        pos = trip_end

    if not blocks:
        raise ValueError("No 'Trip TTA Data' blocks or JSON records found in file")
    return blocks


# ============================================
# TTA RECORD -> tta_trips COLUMN MAP
# ============================================

def map_trip_row(t: dict) -> dict:
    """Map a raw TTA record onto tta_trips columns (raw feed names supported too)."""
    def g(*keys):
        for k in keys:
            if k in t and clean(t[k]) is not None:
                return t[k]
        return None

    return {
        "i_trip_no": parse_int(g("trip_no", "i_trip_no")),
        "i_cnr_id": parse_int(g("cnr_id", "i_cnr_id")),
        "s_cnr_name": clean(g("consignor", "s_cnr_name")),
        "s_asset_id": clean(g("vehicle_no", "s_asset_id")),
        "s_device_id": clean(g("device_id", "s_device_id")),
        "s_asset_type": clean(g("asset_type", "s_asset_type")),
        "c_trip_type": clean(g("c_trip_type")),
        "s_trip_type_desc": clean(g("trip_type", "s_trip_type_desc")),
        # Which feed this came from. Defaults to ZONAL so the long-standing
        # ttaReport path needs no change and no record can arrive unstamped.
        "s_trip_scope": clean(g("s_trip_scope")) or "ZONAL",
        "i_org_node_no": parse_int(g("i_org_node_no")),
        "s_org_node_name": clean(g("origin", "s_org_node_name")),
        "s_load_plant": clean(g("load_plant", "s_load_plant")),
        "s_load_plant_code": clean(g("load_plant_code", "s_load_plant_code")),
        "i_dest_node_no": parse_int(g("i_dest_node_no")),
        "s_dest_node_name": clean(g("destination", "s_dest_node_name")),
        "s_dest_node_code": clean(g("dest_node_code", "s_dest_node_code")),
        "s_final_dest": clean(g("final_desc", "s_final_dest")),
        # eTrans's own destination-fence id. 0 means "no fence" (228/529 in the
        # reference day), and clean() does not null a numeric 0, so it is
        # normalised here. Not a FK to geofences — see add_trip_scope.sql.
        "i_ext_geo_id": (parse_int(g("geo_id", "i_ext_geo_id")) or None),
        "dt_booking": parse_dt(g("booking_date", "dt_booking")),
        "dt_trip_start": parse_dt(g("dept_date", "dt_trip_start")),
        "dt_trip_eta": parse_dt(g("eta", "dt_trip_eta")),
        "dt_trip_ata": parse_dt(g("ata", "dt_trip_ata")),
        "dt_trip_end": parse_dt(g("trip_closing_dt", "dt_trip_end")),
        "i_trans_id": clean(g("trans_code", "i_trans_id")),
        "s_trans_name": clean(g("transporter", "s_trans_name")),
        "s_cne_name": clean(g("consignee", "s_cne_name")),
        "s_cne_code": clean(g("cne_code", "s_cne_code")),
        "c_trip_status": clean(g("trip_status", "c_trip_status")),
        "s_close_reason": clean(g("trip_closed_reason", "s_close_reason")),
        "s_invoice": clean(g("invoice_no", "s_invoice")),
        "s_card_id": clean(g("card_no", "s_card_id")),
        "s_shipment_id": clean(g("lr_no", "s_shipment_id")),
        "s_event_code": clean(g("event_code", "s_event_code")),
        "s_gate_entry_no": clean(g("gate_entry_no", "s_gate_entry_no")),
        "s_driver_name": clean(g("driver_name", "s_driver_name")),
        "s_driver_mobile_no": clean(g("driver_no", "s_driver_mobile_no")),
        "i_route_id": parse_int(g("route_id", "i_route_id")),
        "s_created_by": clean(g("s_created_by")),
        "s_modified_by": clean(g("s_modified_by")),
    }


def map_metrics_row(t: dict, trip_no: int) -> dict:
    def g(*keys):
        for k in keys:
            if k in t and clean(t[k]) is not None:
                return t[k]
        return None

    return {
        "i_trip_no": trip_no,
        "i_sl_no": parse_int(g("sl_no")),
        "s_tag": clean(g("tag")),
        "s_store_entry_no": clean(g("store_entry_no")),
        "dt_ata_out": parse_dt(g("ata_out")),
        "dt_delivery": parse_dt(g("delivery_date")),
        "s_delivery_status": clean(g("delivery_status")),
        "s_delivery_dur": clean(g("delivery_dur")),
        "i_delivery_delta_min": parse_delivery_delta_min(g("delivery_dur")),
        "s_transit_time": clean(g("transit_time")),
        "i_transit_time_min": parse_duration_min(g("transit_time")),
        "s_detention": clean(g("detention")),
        "i_detention_min": parse_duration_min(g("detention")),
        "s_total_moving_time": clean(g("total_moving_time")),
        "i_moving_time_min": parse_duration_min(g("total_moving_time")),
        "s_total_stoppage_time": clean(g("total_stoppage_time")),
        "i_stoppage_time_min": parse_duration_min(g("total_stoppage_time")),
        "s_plant_vivo": clean(g("plant_vivo")),
        "i_plant_vivo_min": parse_duration_min(g("plant_vivo")),
        "d_distance_travelled_km": parse_float(g("distance_travelled")),
        "i_speed_violation": parse_int(g("speed_voilation", "speed_violation")),
        "d_uptime_pct": parse_float(g("up_time_per")),
        "s_service_provider": clean(g("service_provider")),
        "s_supplier_name": clean(g("supplier_name")),
        "s_cne_contact_no": clean(g("consignee_contact_no")),
        "i_cne_pin": parse_int(g("cne_pin", "consignee_pin")),
        "s_ship_to_address": clean(g("ship_to_address")),
        "d_inv_qty": parse_float(g("inv_qty")),
        "s_material_desc": clean(g("material_desc")),
        "s_asset_make": clean(g("asset_make")),
        "s_asset_model": clean(g("asset_model")),
        "s_close_remarks": clean(g("close_remarks")),
        "s_fo_no": clean(g("fo_no")),
        "i_trip_seq": parse_int(g("trip_seq")),
        "s_tta_ex_nd": clean(g("tta_ex_nd")),
        "s_det_ex_nd": clean(g("det_ex_nd")),
        "raw_json": json.dumps(t, ensure_ascii=False, default=str),
    }


def map_gps_row(p: dict, trip_no: int) -> dict | None:
    lat = parse_float(p.get("r_lat"))
    lng = parse_float(p.get("r_long"))
    ts = parse_dt(p.get("r_message_dt"))
    if lat is None or lng is None or ts is None:
        return None
    is_moving, status_speed = parse_status(p.get("r_status"))
    return {
        "i_trip_no": trip_no,
        "s_asset_id": clean(p.get("r_asset_id")),
        "s_device_id": clean(p.get("r_device_id")),
        "i_entity_id": parse_int(p.get("r_entity_id")),
        "s_entity_name": clean(p.get("r_entity_name")),
        "dt_message": ts,
        "d_lat": lat,
        "d_long": lng,
        "i_speed": parse_int(p.get("r_speed")) or 0,
        "s_wpnt1": clean(p.get("r_wpnt1")),
        "i_wpnt1_mt": parse_int(p.get("r_wpnt1_mt")),
        "s_wpnt1_st_abbr": clean(p.get("r_wpnt1_st_abbr")),
        "s_wpnt2": clean(p.get("r_wpnt2")),
        "i_wpnt2_mt": parse_int(p.get("r_wpnt2_mt")),
        "s_wpnt2_st_abbr": clean(p.get("r_wpnt2_st_abbr")),
        "s_uom": clean(p.get("r_uom")),
        "i_dist": parse_int(p.get("r_dist")) or 0,
        "i_cdist": parse_int(p.get("r_cdist")) or 0,
        "s_status": clean(p.get("r_status")),
        "is_moving": is_moving,
        "i_status_speed_kmph": status_speed,
    }


# ============================================
# LEGACY TABLE SYNC
# (a TTA trip is treated exactly like the Excel/CSV path:
#  dimension upserts + computed analytics into `trips`)
# ============================================

UNKNOWN_DRIVER = "Unknown"


def _lookup_or_insert(cur, select_sql, select_params, insert_sql, insert_params):
    cur.execute(select_sql, select_params)
    row = cur.fetchone()
    if row:
        return row["id"]
    cur.execute(insert_sql, insert_params)
    return cur.lastrowid


def _sync_legacy_trip(cur, trip_row: dict, metrics_row: dict) -> dict:
    """Mirror one TTA trip into drivers/vehicles/locations/customers/trips.

    Returns the set of legacy entities this trip touches (driver/vehicle/route/
    customer/date) — INCLUDING the trip's prior values when it already existed —
    so the caller can incrementally refresh exactly those summary rows without
    losing data on a re-sync that moves the trip.
    """
    # --- Dimensions ---
    driver_name = trip_row["s_driver_name"] or UNKNOWN_DRIVER
    mobile = trip_row["s_driver_mobile_no"]
    if mobile is None:
        driver_id = _lookup_or_insert(
            cur,
            "SELECT id FROM drivers WHERE name=%s AND mobile1 IS NULL", (driver_name,),
            "INSERT INTO drivers (name, mobile1) VALUES (%s, %s)", (driver_name, None),
        )
    else:
        driver_id = _lookup_or_insert(
            cur,
            "SELECT id FROM drivers WHERE name=%s AND mobile1=%s", (driver_name, mobile),
            "INSERT INTO drivers (name, mobile1) VALUES (%s, %s)", (driver_name, mobile),
        )

    vehicle_id = None
    if trip_row["s_asset_id"]:
        vehicle_id = _lookup_or_insert(
            cur,
            "SELECT id FROM vehicles WHERE asset_id=%s", (trip_row["s_asset_id"],),
            "INSERT INTO vehicles (asset_id, asset_type) VALUES (%s, %s)",
            (trip_row["s_asset_id"], trip_row["s_asset_type"]),
        )

    def _location_id(name):
        if not name:
            return None
        return _lookup_or_insert(
            cur,
            "SELECT id FROM locations WHERE name=%s", (name,),
            "INSERT INTO locations (name) VALUES (%s)", (name,),
        )

    origin_id = _location_id(trip_row["s_org_node_name"])
    dest_id = _location_id(trip_row["s_dest_node_name"])

    customer_id = None
    if trip_row["s_cne_name"]:
        customer_id = _lookup_or_insert(
            cur,
            "SELECT id FROM customers WHERE cust_login_id=%s", (trip_row["s_cne_name"],),
            "INSERT INTO customers (cne_name, cust_login_id) VALUES (%s, %s)",
            (trip_row["s_cne_name"], trip_row["s_cne_name"]),
        )

    # --- Computed analytics (same rules as the CSV migration) ---
    trip_start = trip_row["dt_trip_start"]
    trip_eta = trip_row["dt_trip_eta"]
    ata_in = trip_row["dt_trip_ata"]
    # trip_end IS the actual arrival, per this schema's documented mapping.
    # It used to fall back to dt_trip_end (the administrative closing stamp),
    # which made every journey metric below describe a trip that never ran.
    # The closing stamp is not lost: it stays on tta_trips.dt_trip_end, and
    # its reason on trips.trip_close_remark.
    trip_end = ata_in
    eta_data_status = "available" if ata_in is not None else "eta_data_unavailable"

    trip_km = metrics_row.get("d_distance_travelled_km")

    # Both derived from the actual arrival only — see trip_metrics. The same
    # no-arrival condition already sets eta_data_status='eta_data_unavailable'.
    duration, avg_speed = journey_metrics(trip_start, ata_in, trip_km)
    eta_met, eta_delay = eta_outcome(ata_in, trip_eta, trip_start)

    # One legacy row per DELIVERY (eTrans record). Drop 1 keeps the bare trip
    # number as its dispatch entry, so every existing link still resolves;
    # drop n is "<trip_no>-<n>". trip_no ties a trip's drops together.
    seq = metrics_row.get("i_trip_seq") or 1
    row = {
        "dispatch_entry_no": (str(trip_row["i_trip_no"]) if seq == 1
                              else f"{trip_row['i_trip_no']}-{seq}"),
        "trip_no": trip_row["i_trip_no"],
        "driver_id": driver_id,
        "vehicle_id": vehicle_id,
        "origin_id": origin_id,
        "destination_id": dest_id,
        "customer_id": customer_id,
        "trip_start": trip_start,
        "trip_end": trip_end,
        # The administrative closure, kept whole and separate from the arrival.
        "trip_closed_at": trip_row["dt_trip_end"],
        "trip_eta": trip_eta,
        "ata_in": ata_in,
        "ata_out": metrics_row.get("dt_ata_out"),
        "trip_km": trip_km,
        "total_dist": trip_km,
        "trip_duration_minutes": duration,
        "eta_met": eta_met,
        "eta_delay_minutes": eta_delay,
        "avg_speed_kmph": avg_speed,
        "eta_data_status": eta_data_status,
        "trip_status": trip_row["c_trip_status"],
        "trip_close_remark": trip_row["s_close_reason"],
        "material_desc": metrics_row.get("s_material_desc"),
        "invoice_no": trip_row["s_invoice"],
        "ref_no": trip_row["s_shipment_id"],
        "trip_seq": metrics_row.get("i_trip_seq"),
        "device_id": trip_row["s_device_id"],
        "cnr_id": trip_row["i_cnr_id"],
        "trip_scope": trip_row.get("s_trip_scope") or "ZONAL",
        "created_by": trip_row["s_created_by"],
    }
    # Capture prior FKs BEFORE the upsert, so a re-sync that MOVES this trip
    # (different driver/vehicle/route/date) also refreshes the entity it left.
    cur.execute(
        "SELECT driver_id, vehicle_id, origin_id, destination_id, customer_id, "
        "DATE(trip_start) AS d FROM trips WHERE dispatch_entry_no=%s",
        (row["dispatch_entry_no"],),
    )
    prev = cur.fetchone()

    _upsert(cur, "trips", row, key="dispatch_entry_no")

    affected = {
        "driver_ids": {driver_id},
        "vehicle_ids": {vehicle_id},
        "customer_ids": {customer_id},
        "routes": {(origin_id, dest_id)},
        "dates": {trip_start.date() if trip_start else None},
    }
    if prev:
        affected["driver_ids"].add(prev["driver_id"])
        affected["vehicle_ids"].add(prev["vehicle_id"])
        affected["customer_ids"].add(prev["customer_id"])
        affected["routes"].add((prev["origin_id"], prev["destination_id"]))
        affected["dates"].add(prev["d"])
    return affected


# ============================================
# DB WRITERS
# ============================================

def run_tta_schema(conn) -> dict:
    """Apply migrations/schema_tta.sql (idempotent)."""
    sql_path = PROJECT_ROOT / "migrations" / "schema_tta.sql"
    sql = sql_path.read_text(encoding="utf-8")
    sql = "\n".join(ln for ln in sql.splitlines() if not ln.strip().startswith("--"))
    statements = [s.strip() for s in sql.split(";") if s.strip()]
    created = 0
    with conn.cursor() as cur:
        for stmt in statements:
            cur.execute(stmt)
            created += 1
    conn.commit()
    return {"status": "ok", "statements_executed": created}


def _upsert(cur, table: str, row: dict, key: str):
    cols = list(row.keys())
    placeholders = ", ".join(["%s"] * len(cols))
    updates = ", ".join(f"{c}=VALUES({c})" for c in cols if c != key)
    sql = (
        f"INSERT INTO {table} ({', '.join(cols)}) VALUES ({placeholders}) "
        f"ON DUPLICATE KEY UPDATE {updates}"
    )
    cur.execute(sql, [row[c] for c in cols])


LEG_TRIP_COLS = ("i_trip_no", "s_trip_scope", "s_shipment_id", "s_invoice", "s_cne_name",
                 "s_dest_node_name", "dt_booking", "dt_trip_start", "dt_trip_eta", "dt_trip_ata",
                 "dt_trip_end", "s_close_reason")
LEG_METRIC_COLS = ("s_store_entry_no", "i_cne_pin", "dt_ata_out", "dt_delivery", "s_delivery_status",
                   "i_delivery_delta_min", "i_transit_time_min", "i_detention_min", "i_moving_time_min",
                   "i_stoppage_time_min", "i_plant_vivo_min", "i_speed_violation",
                   "d_distance_travelled_km", "d_uptime_pct")


def _upsert_leg(cur, trip_row: dict, metrics_row: dict) -> None:
    """One tta_trip_legs row per delivery (trip_seq; 1 when the feed sends none).
    A failure here fails the record (ingest_blocks rolls the record back and
    lists it as missing): the KPIs are per delivery, so a trip without its leg
    is a silent gap. It used to be swallowed with a log line (2026-10-23)."""
    row = {c: trip_row.get(c) for c in LEG_TRIP_COLS}
    row.update({c: metrics_row.get(c) for c in LEG_METRIC_COLS})
    row["i_trip_seq"] = metrics_row.get("i_trip_seq") or 1
    _upsert(cur, "tta_trip_legs", row, key="i_trip_no")


HEADER_BOOKING_RULES = ("earliest", "first", "last")
HEADER_CLOSE_RULES = ("latest", "first", "last")


def pick_header_legs(legs: list[dict], booking_rule: str, close_rule: str):
    """(booking_leg, close_leg) for a trip, per the configured rules.

    `legs` are tta_trip_legs rows of ONE trip. first/last order by trip_seq;
    earliest/latest compare the timestamps and ignore legs that lack one,
    falling back to the last delivery if none has it. An unknown rule falls
    back to the default rather than failing ingestion.
    """
    by_seq = sorted(legs, key=lambda r: r["i_trip_seq"])

    def pick(rule, col, extreme):
        if rule == "first":
            return by_seq[0]
        if rule == "last":
            return by_seq[-1]
        dated = [r for r in by_seq if r.get(col) is not None]
        return extreme(dated, key=lambda r: r[col]) if dated else by_seq[-1]

    booking = booking_rule if booking_rule in HEADER_BOOKING_RULES else "earliest"
    close = close_rule if close_rule in HEADER_CLOSE_RULES else "latest"
    return pick(booking, "dt_booking", min), pick(close, "dt_trip_end", max)


def apply_trip_header_rule(cur, trip_no: int) -> bool:
    """Set a multi-drop trip's booking / closing / close reason from its legs.

    Without this the header was whichever delivery the feed sent last.
    Single-delivery trips are left alone (nothing to choose).
    Returns True when the trip had more than one leg.
    """
    cur.execute("SELECT i_trip_seq, dt_booking, dt_trip_end, s_close_reason "
                "FROM tta_trip_legs WHERE i_trip_no = %s", (trip_no,))
    legs = cur.fetchall()
    if len(legs) < 2:
        return False
    b, c = pick_header_legs(legs, settings.TRIP_HEADER_BOOKING, settings.TRIP_HEADER_CLOSE)
    # COALESCE: legs stored before dt_booking / s_close_reason existed carry
    # NULL there; never overwrite a real header value with a missing one.
    cur.execute("UPDATE tta_trips SET dt_booking = COALESCE(%s, dt_booking), "
                "dt_trip_end = COALESCE(%s, dt_trip_end), "
                "s_close_reason = COALESCE(%s, s_close_reason) WHERE i_trip_no = %s",
                (b["dt_booking"], c["dt_trip_end"], c["s_close_reason"], trip_no))
    # The legacy `trips` mirror is one row per delivery, each carrying its own
    # closing stamp and reason, so there is no trip header to set there.
    return True


def _record_key(trip: dict):
    """(trip_no, trip_seq) of one feed record, read the way map_trip_row /
    map_metrics_row read them (parse_int: "2.0" is 2)."""
    raw = trip.get("trip_no") if trip.get("trip_no") is not None else trip.get("i_trip_no")
    no = parse_int(raw)
    if no is None:
        return None
    return no, parse_int(trip.get("trip_seq") or trip.get("i_trip_seq")) or 1


# Lost or broken connection (client-side errors): retrying the window fixes
# these, so they fail the run. Every other database error - including the
# server errors pymysql reports as OperationalError, like 1292 "Incorrect
# datetime value" - is a problem with ONE record: it is rolled back and listed.
_CONNECTION_ERRNOS = {2003, 2006, 2013, 2055}


def _is_connection_error(e: Exception) -> bool:
    import pymysql
    if isinstance(e, pymysql.err.InterfaceError):
        return True
    return isinstance(e, pymysql.err.OperationalError) and bool(e.args) and e.args[0] in _CONNECTION_ERRNOS


def ingest_blocks(conn, blocks: list[dict], refresh_waypoint_registry: bool = True) -> dict:
    """Insert parsed blocks into consignors / tta_trips / tta_trip_metrics / tta_trip_gps.

    refresh_waypoint_registry: when True (default, e.g. file uploads) the derived
    waypoint registry is rebuilt inline. The scheduled API sync passes False and
    refreshes the registry on its own lower-frequency cadence, so per-run ingest
    stays fast. Raw trips + GPS are always fully stored either way — the registry
    is derived from tta_trip_gps and can be rebuilt any time without data loss.
    """
    total_gps = sum(len(b["gps"]) for b in blocks)
    _update(running=True, phase="ingesting", total_rows=total_gps or len(blocks),
            processed_rows=0, inserted=0, skipped=0, percent=0,
            started_at=datetime.now(), error=None, trips=0, gps_points=0)

    summary = {"trips_upserted": 0, "consignors_upserted": 0,
               "gps_inserted": 0, "gps_skipped": 0,
               "legacy_trips_synced": 0, "scope_conflicts": 0, "errors": [],
               "failed_keys": {}}   # (trip_no, seq) -> (reason, error): records not stored
    # Entities touched this ingest — drives the incremental summary refresh so we
    # only rebuild what changed, without losing anything.
    affected = {"driver_ids": set(), "vehicle_ids": set(),
                "customer_ids": set(), "routes": set(), "dates": set()}
    try:
        import pymysql
        with conn.cursor() as cur:
            for block in blocks:
                # Each record is its own unit of work: stored whole and
                # committed, or rolled back and reported in `failed_keys` with
                # the reason, so the run's reconciliation lists it as missing.
                # One bad record used to fail the whole batch and, with it,
                # every later run over the same window (2026-10-23). A lost
                # connection is different: it is transient, so it still fails
                # the run and the window is retried.
                key = _record_key(block["trip"])
                touched = {}
                n_cnr = n_legacy = g_ins = g_skip = 0
                try:
                    trip_row = map_trip_row(block["trip"])
                    trip_no = trip_row["i_trip_no"]
                    if trip_no is None:
                        summary["errors"].append("Block skipped: no trip_no")
                        continue
                    key = (trip_no, key[1] if key else 1)

                    # A trip number may not change feed. The zonal and local
                    # sequences are ~28M apart so this should never fire, but
                    # i_trip_no is a bare PK and an upsert would silently destroy
                    # the other feed's row. Skip the record, keep the run going,
                    # and list it as missing so it cannot pass unnoticed.
                    cur.execute("SELECT s_trip_scope FROM tta_trips WHERE i_trip_no = %s",
                                (trip_no,))
                    existing = cur.fetchone()
                    if existing and existing["s_trip_scope"] != trip_row["s_trip_scope"]:
                        msg = (f"Trip {trip_no} skipped: scope conflict "
                               f"({existing['s_trip_scope']} stored, "
                               f"{trip_row['s_trip_scope']} incoming)")
                        logger.error(msg)
                        summary["scope_conflicts"] += 1
                        summary["errors"].append(msg)
                        summary["failed_keys"][key] = ("scope conflict", msg)
                        continue

                    # 1. Consignor (FK target) — both id and name, as required
                    if trip_row["i_cnr_id"] is not None:
                        _upsert(cur, "consignors",
                                {"i_cnr_id": trip_row["i_cnr_id"],
                                 "s_cnr_name": trip_row["s_cnr_name"] or f"CNR-{trip_row['i_cnr_id']}"},
                                key="i_cnr_id")
                        n_cnr = 1

                    # 2. Trip
                    _upsert(cur, "tta_trips", trip_row, key="i_trip_no")

                    # 3. Metrics (everything else + raw json)
                    metrics_row = map_metrics_row(block["trip"], trip_no)
                    _upsert(cur, "tta_trip_metrics", metrics_row, key="i_trip_no")

                    # 3b. The delivery leg. A multi-drop trip arrives as one row per
                    #     leg; the two upserts above keep only the last, this keeps all.
                    _upsert_leg(cur, trip_row, metrics_row)

                    # 4. Legacy sync — the trip shows up in Trips/Routes/Drivers
                    #    exactly like the Excel/CSV migration path
                    try:
                        # ZONAL only. The legacy Family-A schema (trips /
                        # locations / customers / *_summary) has no scope column,
                        # so a mirrored LOCAL trip is unfilterable there: 529
                        # intra-plant hops a day would blend into every legacy KPI
                        # -- the main Dashboard, /trips, the partner pages -- with
                        # no way to separate them. The design spec puts that whole
                        # stack out of scope for exactly this reason.
                        if trip_row.get("s_trip_scope") == "ZONAL":
                            touched = _sync_legacy_trip(cur, trip_row, metrics_row)
                            n_legacy = 1
                    except Exception as e:
                        # A deadlock / lock timeout / lost connection undoes the
                        # whole record's transaction: fail the record, never
                        # carry on and commit half of it.
                        if isinstance(e, pymysql.err.OperationalError):
                            raise
                        summary["errors"].append(f"Legacy sync failed for trip {trip_no}: {e}")
                        logger.exception("Legacy sync failed for trip %s", trip_no)

                    # 4b. Multi-drop header: booking / closing / close reason from
                    #     the configured delivery, not whichever one arrived last.
                    #     After step 4, which writes the last delivery's values
                    #     into the legacy mirror.
                    try:
                        apply_trip_header_rule(cur, trip_no)
                    except Exception as e:
                        if isinstance(e, pymysql.err.OperationalError):
                            raise
                        summary["errors"].append(f"Header rule failed for trip {trip_no}: {e}")
                        logger.exception("Header rule failed for trip %s", trip_no)

                    # 5. GPS pings — batched INSERT IGNORE (re-upload safe)
                    gps_rows = [r for r in (map_gps_row(p, trip_no) for p in block["gps"]) if r]
                    if gps_rows:
                        cols = list(gps_rows[0].keys())
                        sql = (
                            f"INSERT IGNORE INTO tta_trip_gps ({', '.join(cols)}) "
                            f"VALUES ({', '.join(['%s'] * len(cols))})"
                        )
                        for i in range(0, len(gps_rows), GPS_BATCH_SIZE):
                            batch = gps_rows[i:i + GPS_BATCH_SIZE]
                            inserted = cur.executemany(sql, [[r[c] for c in cols] for r in batch])
                            g_ins += inserted or 0
                            g_skip += len(batch) - (inserted or 0)
                            _update(processed_rows=_progress["processed_rows"] + len(batch))
                        # Maintain the denormalized ping count on the trip row so the
                        # trips-list never runs a correlated COUNT over tta_trip_gps.
                        # Authoritative COUNT (not +=) keeps re-uploads / incremental
                        # syncs correct; it's a small per-trip indexed range scan.
                        cur.execute(
                            "UPDATE tta_trips SET i_gps_ping_count = "
                            "(SELECT c FROM (SELECT COUNT(*) AS c FROM tta_trip_gps WHERE i_trip_no = %s) x) "
                            "WHERE i_trip_no = %s",
                            (trip_no, trip_no),
                        )
                    conn.commit()
                except Exception as e:  # noqa: BLE001 — this record only
                    if _is_connection_error(e):
                        raise           # transient: fail the run, the window is retried
                    try:
                        conn.rollback()
                    except Exception:  # noqa: BLE001
                        raise e from None
                    logger.exception("Record %s not stored", key)
                    if key:
                        summary["failed_keys"][key] = ("ingest error", f"{type(e).__name__}: {e}"[:500])
                    summary["errors"].append(f"Trip {key[0] if key else '?'} not stored: {e}")
                    continue
                # Counted only once the record is committed.
                summary["trips_upserted"] += 1
                summary["consignors_upserted"] += n_cnr
                summary["legacy_trips_synced"] += n_legacy
                summary["gps_inserted"] += g_ins
                summary["gps_skipped"] += g_skip
                for k, vals in (touched or {}).items():
                    affected[k].update(v for v in vals if v)
                _update(inserted=summary["gps_inserted"], skipped=summary["gps_skipped"],
                        trips=summary["trips_upserted"], gps_points=summary["gps_inserted"])

        # 6. Waypoint registry: auto-discover new waypoints + accumulate patterns.
        #    Skipped by the scheduled sync (refresh_waypoint_registry=False) — a
        #    full rebuild from all GPS is too slow for the per-run critical path;
        #    it runs on its own cadence instead. Raw GPS is already persisted.
        if refresh_waypoint_registry and (summary["gps_inserted"] > 0 or summary["trips_upserted"] > 0):
            _update(phase="refreshing_waypoints")
            try:
                from backend.app.services.tta_waypoints import refresh_waypoints
                summary["waypoints"] = refresh_waypoints(conn)
            except Exception as e:
                summary["errors"].append(f"Waypoint refresh failed: {e}")
                logger.exception("Waypoint refresh failed")

        # 7. Refresh summary tables so Dashboard/Routes/Drivers reflect the data.
        #    Incremental: rebuild only the entities this ingest touched (each
        #    recomputed in full from all its trips → nothing lost), instead of a
        #    full DELETE+rebuild of every summary table.
        if summary["legacy_trips_synced"] > 0:
            _update(phase="refreshing_summaries")
            try:
                from backend.app.services.data_migration import refresh_summaries_incremental
                summary["summaries"] = refresh_summaries_incremental(conn, affected)
            except Exception as e:
                summary["errors"].append(f"Summary refresh failed: {e}")
                logger.exception("Summary refresh failed")

        _update(running=False, phase="done", percent=100,
                trips=summary["trips_upserted"], gps_points=summary["gps_inserted"])
        return {"status": "ok", **summary}
    except Exception as e:
        try:
            conn.rollback()
        except Exception:  # noqa: BLE001 — a dead connection: keep the real error
            pass
        _update(running=False, phase="error", error=str(e))
        logger.exception("TTA ingestion failed")
        raise


def ingest_tta_file(conn, file_path: str) -> dict:
    """Parse + ingest one TTA export file."""
    _update(running=True, phase="parsing", error=None)
    raw = Path(file_path).read_text(encoding="utf-8-sig", errors="replace")
    blocks = parse_tta_text(raw)
    result = ingest_blocks(conn, blocks)
    # Keys are (trip_no, seq) tuples, which JSON cannot carry: the upload API
    # returned a 500 for any file with one bad record.
    result["records_not_stored"] = [f"{k[0]}-{k[1]}: {reason} {err or ''}".strip()
                                    for k, (reason, err) in result.pop("failed_keys", {}).items()]
    result["file"] = str(file_path)
    result["blocks_found"] = len(blocks)
    return result


# ============================================
# CLI
# ============================================

if __name__ == "__main__":
    import sys
    logging.basicConfig(level=logging.INFO)
    if len(sys.argv) < 2:
        print("Usage: python -m backend.app.services.tta_ingestion <tta-file>")
        sys.exit(1)
    from config.database import db_session
    with db_session() as conn:
        run_tta_schema(conn)
        print(json.dumps(ingest_tta_file(conn, sys.argv[1]), indent=2, default=str))
