-- ============================================================
-- tta_trips.s_trip_scope — which upstream feed a trip came from.
--
-- 'ZONAL' = /vehicle/track/ttaReport          (closed trips, windowed)
-- 'LOCAL' = /vehicle/track/tripDetailsTtaLocalReport
--
-- Provenance, not a business rule: the two endpoints are disjoint by
-- construction, so the value is decided once at ingest and never recomputed.
--
-- NOT NULL DEFAULT 'ZONAL' is deliberate — it marks every pre-existing row as
-- the migration runs, so there is no separate backfill step to forget. A NULL
-- scope would make a trip vanish from every scope-filtered KPI without turning
-- up in either bucket.
--
-- Note this is NOT c_trip_type. That column is upstream passthrough (mapped
-- straight from a feed key of the same name in tta_ingestion.map_trip_row);
-- writing an app-derived value there would leave it provider-owned for some
-- rows and app-owned for others.
--
-- The remaining columns are local-feed fields with no existing home. The rest
-- of the local payload already maps onto tta_trip_metrics: transit_time,
-- plant_vivo, delivery_date, material_desc and consignee_pin all have columns.
--
-- i_ext_geo_id is eTrans's OWN destination-fence id (observed 669..1224). It
-- does NOT reference geofences.i_fence_id, which is a local AUTO_INCREMENT —
-- 0 of 8 sampled values matched. Hence 'ext', and hence no foreign key.
--
-- Each ALTER is a separate statement on purpose: the bootstrap applier splits
-- on ';' and its errno tolerance (1060 duplicate column, 1061 duplicate key)
-- is per-statement. One combined ALTER would abort entirely if any single
-- column already existed. Fresh installs get these columns from schema_tta.sql.
-- ============================================================

ALTER TABLE tta_trips
    ADD COLUMN s_trip_scope      VARCHAR(10)  NOT NULL DEFAULT 'ZONAL' AFTER s_trip_type_desc;

ALTER TABLE tta_trips
    ADD COLUMN s_load_plant      VARCHAR(255) NULL AFTER s_org_node_name;

ALTER TABLE tta_trips
    ADD COLUMN s_load_plant_code VARCHAR(20)  NULL AFTER s_load_plant;

ALTER TABLE tta_trips
    ADD COLUMN s_dest_node_code  VARCHAR(20)  NULL AFTER s_dest_node_name;

ALTER TABLE tta_trips
    ADD COLUMN s_cne_code        VARCHAR(50)  NULL AFTER s_cne_name;

ALTER TABLE tta_trips
    ADD COLUMN i_ext_geo_id      INT          NULL AFTER s_final_dest;

CREATE INDEX idx_tta_trips_scope ON tta_trips (s_trip_scope, dt_trip_start);

ALTER TABLE tta_trip_metrics
    ADD COLUMN s_ship_to_address VARCHAR(500) NULL AFTER i_cne_pin;
