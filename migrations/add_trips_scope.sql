-- ============================================================
-- trips.trip_scope — which feed a mirrored trip came from (ZONAL | LOCAL).
--
-- Until now only ZONAL trips were mirrored into `trips` (tta_ingestion), because
-- the table had no way to tell the two feeds apart and 500+ local intra-plant
-- hops a day would have blended into every KPI built on it. With this column
-- local trips are mirrored too, and every reader filters by scope through
-- backend.app.core.sql.trips_from() — ZONAL unless the caller asks otherwise,
-- so existing numbers do not move.
--
-- NOT NULL DEFAULT 'ZONAL' marks every pre-existing row as the migration runs
-- (they are all zonal), so there is no separate backfill of this column.
-- Separate statements: the bootstrap applier tolerates "already exists" errors
-- per statement.
-- ============================================================

ALTER TABLE trips
    ADD COLUMN trip_scope VARCHAR(10) NOT NULL DEFAULT 'ZONAL' AFTER cnr_id;

CREATE INDEX idx_trips_scope_start ON trips (trip_scope, trip_start);
