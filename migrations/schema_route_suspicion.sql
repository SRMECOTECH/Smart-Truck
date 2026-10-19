-- ============================================
-- Smart-Truck: suspicious-stop (pilferage lead) inputs
--
-- Two durable tables derived from data we already keep, so the suspicious-stop
-- rule can be judged against ALL traffic, not one lane's trips.
-- See docs/KPI_FEASIBILITY.md KPI 8 "Suspicious stops" for the rule and the
-- measurements behind it.
--
-- No USE statement: the connection already selects settings.DB_NAME.
-- ============================================

-- Every ping silence of 30 min or more on a trip, recorded raw and classified
-- at read time. Most are a parked device's check-in interval (measured: 62%
-- are exactly 55-65 min, a second family at 90 min), so the raw record keeps
-- what is needed to tell those from a real outage: where it started and ended,
-- whether the truck was moving, and the device.
CREATE TABLE IF NOT EXISTS gps_silence_events (
    id BIGINT AUTO_INCREMENT PRIMARY KEY,
    i_trip_no    BIGINT NOT NULL,
    cnr_id       INT,
    s_asset_id   VARCHAR(50),
    s_device_id  VARCHAR(50),
    s_trans_name VARCHAR(255),

    dt_from   DATETIME NOT NULL,          -- last ping before the silence
    dt_to     DATETIME NOT NULL,          -- first ping after it
    d_minutes DECIMAL(10,1) NOT NULL,

    d_lat_from DECIMAL(10,8) NOT NULL,
    d_lng_from DECIMAL(11,8) NOT NULL,
    d_lat_to   DECIMAL(10,8) NOT NULL,
    d_lng_to   DECIMAL(11,8) NOT NULL,
    d_jump_km  DECIMAL(9,2) NOT NULL,     -- straight-line distance across the silence
    b_moving_before TINYINT(1) NOT NULL,  -- last ping said moving (is_moving or speed > 0)

    dt_created TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    UNIQUE KEY uq_silence (i_trip_no, dt_from),
    INDEX idx_silence_trip (i_trip_no),
    INDEX idx_silence_device (s_device_id)
);

-- Per ~275 m cell (0.0025 deg grid): how many trips' line-haul trails pass
-- through it and which vehicles have stopped in it. Rebuilt in full from
-- tta_trip_route + gps_stop_events (both durable), so a rebuild is safe.
-- s_stop_vehicles keeps at most 3 vehicle ids: the rule only needs to know
-- whether a 3x3 neighbourhood has more than 2 distinct stopping vehicles.
CREATE TABLE IF NOT EXISTS gps_place_grid (
    i_lat_idx INT NOT NULL,
    i_lng_idx INT NOT NULL,
    i_trips_passing   INT NOT NULL DEFAULT 0,
    i_stops           INT NOT NULL DEFAULT 0,
    i_stop_vehicles   INT NOT NULL DEFAULT 0,
    s_stop_vehicles   VARCHAR(255),
    dt_built TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (i_lat_idx, i_lng_idx)
);

-- The suspicious-stop convoy check looks up one vehicle's stops in a time
-- range; without this it scanned all of gps_stop_events per candidate stop and
-- pushed a lane page past the 30 s request timeout.
ALTER TABLE gps_stop_events ADD INDEX idx_stop_asset_time (s_asset_id, dt_start);
