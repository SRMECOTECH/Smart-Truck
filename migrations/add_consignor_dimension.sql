-- ============================================================
-- Multi-consignor support: add a cnr_id dimension to the
-- pre-aggregated summary tables.
--
-- cnr_id = 0  -> "all consignors" rollup row (backward-compatible default,
--                what unscoped requests read).
-- cnr_id > 0  -> per-consignor aggregate (matches consignors.i_cnr_id).
--
-- The refresh job (data_migration.refresh_all_summaries) repopulates both the
-- rollup and per-consignor rows. This migration only reshapes the tables.
--
-- Idempotency: adding the column errors if it already exists; the Python
-- applier (apply_consignor_dimension) guards each ALTER, so re-running is safe.
-- ============================================================

ALTER TABLE driver_summary
    ADD COLUMN cnr_id INT NOT NULL DEFAULT 0,
    DROP PRIMARY KEY,
    ADD PRIMARY KEY (driver_id, cnr_id);

ALTER TABLE vehicle_summary
    ADD COLUMN cnr_id INT NOT NULL DEFAULT 0,
    DROP PRIMARY KEY,
    ADD PRIMARY KEY (vehicle_id, cnr_id);

ALTER TABLE route_summary
    ADD COLUMN cnr_id INT NOT NULL DEFAULT 0,
    DROP INDEX uq_route,
    ADD UNIQUE KEY uq_route (origin, destination, cnr_id);

ALTER TABLE daily_fleet_stats
    ADD COLUMN cnr_id INT NOT NULL DEFAULT 0,
    DROP PRIMARY KEY,
    ADD PRIMARY KEY (stat_date, cnr_id);
