"""Local trip feed -> canonical TTA vocabulary.

The local report (/vehicle/track/tripDetailsTtaLocalReport) returns the same
kind of record as the zonal ttaReport feed but names seven fields differently
and glues codes into four dimension strings. Rather than a second mapper that
could drift from map_trip_row, this module ADDS aliases from the local's own
key names onto the names map_trip_row and map_metrics_row already understand,
and lets them do the work. Renamed keys are preserved alongside their canonical aliases. The four CODED
fields cannot be -- the split writes back to the feed's own key name -- so the
untouched record is stashed under `_feed_original`, and that is what keeps
raw_json a faithful copy of what the feed sent.

Two things are decided here and nowhere else:

  * `ata_time` is the arrival AND the close stamp. The feed's `delivery_date`
    is date-only (318/529 rows sit at exactly 00:00:00) and reads midnight of
    the delivery day, hours before the truck actually arrived.
  * The parenthesised code is split off every dimension string, so a local
    destination stores as 'CRM BARA' — byte-identical to what the zonal feed
    stores — instead of forking the lane.
"""
from backend.app.services.tta_ingestion import clean, split_code

LOCAL_SCOPE = "LOCAL"
ZONAL_SCOPE = "ZONAL"

# The report is requested with a single-letter status; tta_trips stores the
# same words the zonal feed sends.
_STATUS_WORDS = {"C": "Close", "O": "Open"}

# local feed key -> canonical key that map_trip_row/map_metrics_row read.
# Keys not listed here already match (trip_no, vehicle_no, origin, device_id,
# driver_name, card_no, invoice_no, transit_time, plant_vivo, material_desc,
# delivery_date, ship_to_address, consignee_pin, geo_id).
_RENAMES = {
    "consigner_name": "consignor",
    "vehicle_type": "asset_type",
    "eta_time": "eta",
    "close_reason": "trip_closed_reason",
    "driver_mobile_no": "driver_no",
    "dt_booking": "booking_date",
    "dt_trip_start": "dept_date",
}

# local field -> (canonical name key, canonical code key)
_CODED = {
    "transporter": ("transporter", "trans_code"),
    "consignee": ("consignee", "cne_code"),
    "destination": ("destination", "dest_node_code"),
    "load_plant": ("load_plant", "load_plant_code"),
}


def normalize_local_trip(raw: dict, status: str = "C",
                         cnr_id: int | None = None) -> dict:
    """One tripDetailsTtaLocalReport record -> a dict the canonical mappers read.

    Every key not renamed or split passes through untouched, so map_metrics_row
    still finds transit_time/plant_vivo/etc. and raw_json keeps the original.
    """
    out = dict(raw or {})

    # Copy rather than move: the original key must survive into raw_json,
    # which map_metrics_row builds from this dict. Both names coexisting is
    # harmless — map_trip_row's g() lookups list the canonical name first.
    for local_key, canonical in _RENAMES.items():
        if local_key in raw:
            out[canonical] = raw[local_key]

    # The split OVERWRITES the feed's own key for all four of these
    # (name_key == local_key: "transporter" -> "transporter"), because that is
    # the name map_trip_row reads. So the original "SIDHU TRAILOR SERVICE
    # ( 0000015806 )" was destroyed before map_metrics_row built raw_json from
    # this dict -- raw_json was not the faithful record the docstring claims.
    # Stash the untouched record so it survives serialisation.
    original = dict(raw or {})
    for local_key, (name_key, code_key) in _CODED.items():
        if local_key in raw:
            name, code = split_code(raw.get(local_key))
            out[name_key] = name
            out[code_key] = code
    if original:
        out["_feed_original"] = original

    # ata_time is the arrival and the close stamp. Local has no equivalent of
    # zonal's trip_closing_dt, and delivery_date must never stand in for it.
    ata = clean(raw.get("ata_time"))
    out["ata"] = ata
    out["trip_closing_dt"] = ata

    out["s_trip_scope"] = LOCAL_SCOPE
    out["trip_status"] = _STATUS_WORDS.get((status or "").strip().upper(), status)
    if cnr_id is not None:
        out["cnr_id"] = cnr_id
    return out
