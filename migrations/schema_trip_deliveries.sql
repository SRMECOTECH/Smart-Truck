-- Legacy `trips` becomes ONE ROW PER DELIVERY (eTrans record), decided 2026-10-18.
--
-- eTrans sends one record per delivery and a multi-drop trip's records differ in
-- destination, consignee, ETA/arrival, transit and distance. `trips` kept one row
-- per trip number (the last drop), so the main Dashboard, Drivers, Vehicles,
-- Consignees/Consignors and the Trip list lost every other drop. Drop 1 keeps
-- dispatch_entry_no = the trip number (existing links still resolve); drop n is
-- '<trip_no>-<n>'. Counting rule everywhere: COUNT(*) = deliveries,
-- COUNT(DISTINCT trip_key) = trips.
USE smart_truck;

ALTER TABLE trips ADD COLUMN trip_no BIGINT NULL AFTER dispatch_entry_no;
-- The trip a row belongs to: the eTrans trip number, or for a row with none
-- (CSV-imported history) the row's own dispatch entry — one row per trip there.
ALTER TABLE trips ADD COLUMN trip_key VARCHAR(64)
    AS (COALESCE(CAST(trip_no AS CHAR), dispatch_entry_no)) STORED AFTER trip_no;
ALTER TABLE trips ADD INDEX idx_trips_trip_key (trip_key);

-- (A one-off UPDATE here set trip_no on legacy rows written before the column
-- existed; applied 2026-10-19 and removed — ingestion sets trip_no, and the
-- per-boot CAST join scanned all of `trips`.)

-- Summaries count both: total_trips = distinct trips, total_deliveries = rows.
ALTER TABLE driver_summary ADD COLUMN total_deliveries INT NULL AFTER total_trips;
ALTER TABLE vehicle_summary ADD COLUMN total_deliveries INT NULL AFTER total_trips;
ALTER TABLE daily_fleet_stats ADD COLUMN total_deliveries INT NULL AFTER total_trips;
ALTER TABLE route_summary ADD COLUMN delivery_count INT NULL AFTER trip_count;
