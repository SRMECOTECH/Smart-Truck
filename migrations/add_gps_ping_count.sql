-- ============================================================
-- Scale optimization: denormalized GPS ping count on tta_trips.
--
-- Existing databases already have tta_trips (CREATE IF NOT EXISTS is a no-op),
-- so this ALTER adds the column that fresh installs get from schema_tta.sql.
-- The bootstrap applier tolerates "duplicate column" (1060), so re-running is
-- a no-op. The Network-Analytics aggregate tables are created (idempotently)
-- from schema_tta.sql on every boot, so they need no ALTER here.
--
-- Backfill of existing rows is done separately (refresh_gps_ping_counts) rather
-- than in this boot-time migration, so startup stays fast on a large table.
-- ============================================================

ALTER TABLE tta_trips
    ADD COLUMN i_gps_ping_count INT NOT NULL DEFAULT 0;
