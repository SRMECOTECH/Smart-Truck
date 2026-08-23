-- ============================================================
-- Give the administrative trip closure a column of its own.
--
-- `trips.trip_end` used to mean "the arrival, or failing that the moment the
-- record was closed". That conflation is what let duration, speed and eta_met
-- describe journeys that never happened. trip_end now means the arrival and
-- nothing else, so the closure needs somewhere to live — otherwise every
-- CSV-loaded deployment would simply discard it (there is no tta_trips row to
-- recover it from).
--
-- Fresh installs get this column from schema.sql; this ALTER adds it to
-- existing databases. The bootstrap applier tolerates "duplicate column"
-- (1060), so re-running is a no-op.
--
-- Applied at boot BEFORE any request is served, so the API never selects a
-- column that does not exist yet. Backfilling the existing closing stamps out
-- of trip_end is a separate, manual step:
--     migrations/null_derived_metrics_without_arrival.sql
-- ============================================================

ALTER TABLE trips
    ADD COLUMN trip_closed_at DATETIME NULL AFTER ata_out;
