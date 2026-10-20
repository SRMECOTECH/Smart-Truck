-- Per-trip GPS facts, derived at ingest so no KPI needs raw pings (2026-10-20).
--
-- Raw pings (tta_trip_gps) are kept GPS_RETENTION_DAYS (30) for single-trip deep
-- dives, then archived and purged. Before this, the network rollups, waypoint
-- stats, facility anchors and driver pattern/alerts re-scanned ALL pings every
-- 6 h; with 35M pings one scan timed out after an hour, and any purge would
-- have silently shrunk those all-time figures. Every row here is keyed by trip:
-- re-deriving a trip deletes and rewrites its rows, so nothing double counts.
USE smart_truck;

-- Grain: trip x waypoint x state x hour-of-day x weekday. '' = no waypoint/state.
-- gap minutes = time since the trip's previous ping, capped (tta_network.GAP_CAP_MIN),
-- attributed to this ping's waypoint and moving flag — the rollups' own rule.
CREATE TABLE IF NOT EXISTS gps_trip_waypoint_hour (
    i_trip_no       BIGINT       NOT NULL,
    s_wpnt          VARCHAR(255) NOT NULL DEFAULT '',
    s_state         VARCHAR(20)  NOT NULL DEFAULT '',
    i_hour          TINYINT      NOT NULL,           -- HOUR(dt_message)
    i_dow           TINYINT      NOT NULL,           -- WEEKDAY(dt_message), 0 = Monday
    cnr_id          INT,
    s_asset_id      VARCHAR(50),
    i_pings         INT          NOT NULL,
    i_moving_pings  INT          NOT NULL,
    i_stopped_pings INT          NOT NULL,           -- is_moving = 0 (a NULL flag is neither)
    d_moving_min    DECIMAL(12,2) NOT NULL,
    d_stopped_min   DECIMAL(12,2) NOT NULL,
    i_dist_m        BIGINT       NOT NULL,           -- SUM(i_dist)
    i_speed_sum     BIGINT       NOT NULL,           -- SUM(i_speed) over moving pings with speed > 0
    i_speed_n       INT          NOT NULL,
    i_max_speed     INT,
    i_spd_0         INT NOT NULL, i_spd_1_20 INT NOT NULL, i_spd_21_40 INT NOT NULL,
    i_spd_41_60     INT NOT NULL, i_spd_61_80 INT NOT NULL, i_spd_80p INT NOT NULL,
    d_lat_sum       DOUBLE, d_lng_sum DOUBLE, i_latlng_n INT NOT NULL,
    dt_first        DATETIME, dt_last DATETIME,
    PRIMARY KEY (i_trip_no, s_wpnt, s_state, i_hour, i_dow),
    KEY idx_gtwh_wpnt (s_wpnt),
    KEY idx_gtwh_cnr (cnr_id)
);

-- Per trip per calendar day: driver "days tracked" and the weekday pattern.
CREATE TABLE IF NOT EXISTS gps_trip_day (
    i_trip_no      BIGINT NOT NULL,
    d_date         DATE   NOT NULL,
    i_pings        INT    NOT NULL,
    i_moving_pings INT    NOT NULL,
    i_dist_m       BIGINT NOT NULL,
    i_speed_sum    BIGINT NOT NULL,
    i_speed_n      INT    NOT NULL,
    PRIMARY KEY (i_trip_no, d_date)
);

-- Density grid (2-decimal cells, ~1 km): mode 'all' and 'stops'.
CREATE TABLE IF NOT EXISTS gps_trip_grid (
    i_trip_no BIGINT NOT NULL,
    s_mode    VARCHAR(5) NOT NULL,
    d_lat     DECIMAL(6,2) NOT NULL,
    d_lng     DECIMAL(6,2) NOT NULL,
    cnr_id    INT,
    i_weight  INT NOT NULL,
    PRIMARY KEY (i_trip_no, s_mode, d_lat, d_lng),
    KEY idx_gtg_cnr (cnr_id)
);

-- One row per trip that had GPS. Its existence = "facts derived"; the purge
-- guard requires it before a trip's pings may be deleted.
CREATE TABLE IF NOT EXISTS gps_trip_summary (
    i_trip_no      BIGINT PRIMARY KEY,
    cnr_id         INT,
    s_asset_id     VARCHAR(50),
    i_pings        INT NOT NULL,
    i_moving_pings INT NOT NULL,
    dt_first       DATETIME, dt_last DATETIME,
    d_first_lat    DOUBLE, d_first_lng DOUBLE,
    d_last_lat     DOUBLE, d_last_lng DOUBLE,
    i_max_speed    INT,
    d_avg_moving_speed DECIMAL(6,1),
    i_max_cdist    BIGINT,
    dt_derived     TIMESTAMP DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP
);

-- Driver safety alerts per trip (driver_insights.trip_alerts), saved at ingest.
CREATE TABLE IF NOT EXISTS gps_trip_alerts (
    id           BIGINT AUTO_INCREMENT PRIMARY KEY,
    i_trip_no    BIGINT NOT NULL,
    s_type       VARCHAR(30) NOT NULL,
    s_severity   VARCHAR(10) NOT NULL,
    s_title      VARCHAR(255),
    s_message    VARCHAR(500),
    dt_at        DATETIME,
    j_meta       JSON,
    KEY idx_gta_trip (i_trip_no)
);
