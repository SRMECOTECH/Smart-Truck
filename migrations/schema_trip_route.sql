-- ============================================
-- Smart-Truck: per-trip route trace (Route Analysis)
--
-- The road a trip actually drove, kept after tta_trip_gps is purged.
-- Pings live GPS_RETENTION_DAYS; route variants and the best-route map need
-- every historical trip's path, so it is reduced here at sync time
-- (trip_route.build_trip_routes) and survives the purge, like gps_stop_events.
-- db_maintenance's purge guard refuses to delete a trip's pings until this row
-- exists.
--
-- No USE statement: the connection already selects settings.DB_NAME.
-- ============================================

CREATE TABLE IF NOT EXISTS tta_trip_route (
    i_trip_no BIGINT PRIMARY KEY,
    cnr_id    INT,

    -- Ordered named places the truck passed within ROUTE_PASS_M of
    -- (s_wpnt1, consecutive repeats collapsed), joined with ' > '. Full per-trip
    -- sequence; the lane-level "seen on >= 30% of trips" filter is applied when
    -- variants are built, because it depends on the other trips in the window.
    s_landmarks TEXT,
    -- Same sequence as JSON [[name, cumulative_km], ...] for road-order display.
    j_landmarks JSON,

    -- Douglas-Peucker-simplified track as JSON [[lat, lng], ...].
    j_polyline JSON,
    i_raw_pings INT NOT NULL,
    i_points    INT NOT NULL,
    d_km        DECIMAL(9,1),          -- haversine length of the raw trail

    dt_built TIMESTAMP DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,

    INDEX idx_route_cnr (cnr_id)
);
