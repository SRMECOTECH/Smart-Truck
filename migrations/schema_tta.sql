-- ============================================
-- Smart-Truck: TTA Trip + GPS Schema (Phase 1)
-- Target: MySQL 8.0 (Local Development)
--
-- Stores trips coming from the TTA feed (same shape as the
-- smart-truck trip table: i_trip_no, i_cnr_id, s_cnr_name, ...)
-- plus trip-wise GPS pings, organised for the GPS analyses
-- (stops, speed profile, trip reconstruction, behaviour, corridor).
-- ============================================

USE smart_truck;

-- ============================================
-- CONSIGNORS (FK mapping target: i_cnr_id + s_cnr_name)
-- ============================================

CREATE TABLE IF NOT EXISTS consignors (
    i_cnr_id INT PRIMARY KEY,
    s_cnr_name VARCHAR(255) NOT NULL,
    dt_created TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    dt_modified TIMESTAMP DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,

    INDEX idx_consignors_name (s_cnr_name)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- ============================================
-- TTA TRIPS (core trip record — raw feed column names)
-- ============================================

CREATE TABLE IF NOT EXISTS tta_trips (
    i_trip_no BIGINT PRIMARY KEY,

    -- Consignor (kept both: id for FK joins, name denormalized)
    i_cnr_id INT,
    s_cnr_name VARCHAR(255),

    -- Asset / device
    s_asset_id VARCHAR(50),
    s_device_id VARCHAR(50),
    s_asset_type VARCHAR(100),

    -- Trip typing
    c_trip_type VARCHAR(20),
    s_trip_type_desc VARCHAR(100),
    -- Which upstream feed this trip came from: 'ZONAL' | 'LOCAL'. See
    -- migrations/add_trip_scope.sql for why this is not c_trip_type.
    s_trip_scope VARCHAR(10) NOT NULL DEFAULT 'ZONAL',

    -- Origin / destination
    i_org_node_no INT,
    s_org_node_name VARCHAR(255),
    s_load_plant VARCHAR(255),          -- local feed: 'Hot Strip Mill'
    s_load_plant_code VARCHAR(20),      -- local feed: '067'
    i_dest_node_no INT,
    s_dest_node_name VARCHAR(255),
    s_dest_node_code VARCHAR(20),       -- local feed: 'C036'
    s_final_dest VARCHAR(255),
    i_ext_geo_id INT,                   -- eTrans's fence id, not geofences.i_fence_id

    -- Timeline
    dt_booking DATETIME,
    dt_trip_start DATETIME,
    dt_trip_eta DATETIME,
    dt_trip_ata DATETIME,
    dt_trip_end DATETIME,

    -- Transporter / consignee
    i_trans_id VARCHAR(50),
    s_trans_name VARCHAR(255),
    s_cne_name VARCHAR(255),
    s_cne_code VARCHAR(50),             -- local feed: '0000604628'

    -- Status / closure
    c_trip_status VARCHAR(30),
    s_close_reason VARCHAR(255),

    -- Documents / references
    s_invoice VARCHAR(100),
    s_card_id VARCHAR(50),
    s_shipment_id VARCHAR(100),
    s_event_code VARCHAR(50),
    s_gate_entry_no VARCHAR(100),

    -- Driver
    s_driver_name VARCHAR(255),
    s_driver_mobile_no VARCHAR(20),

    -- Route
    i_route_id INT,

    -- Denormalized GPS ping count (maintained at ingest). Avoids a correlated
    -- COUNT(*) over the billion-row tta_trip_gps on every trips-list read.
    i_gps_ping_count INT NOT NULL DEFAULT 0,

    -- Audit
    s_created_by VARCHAR(100),
    dt_created DATETIME DEFAULT CURRENT_TIMESTAMP,
    s_modified_by VARCHAR(100),
    dt_modified DATETIME DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,

    FOREIGN KEY (i_cnr_id) REFERENCES consignors(i_cnr_id) ON DELETE SET NULL,

    INDEX idx_tta_trips_scope (s_trip_scope, dt_trip_start),
    INDEX idx_tta_trips_asset (s_asset_id, dt_trip_start),
    INDEX idx_tta_trips_device (s_device_id),
    INDEX idx_tta_trips_cnr (i_cnr_id),
    INDEX idx_tta_trips_start (dt_trip_start),
    INDEX idx_tta_trips_status (c_trip_status),
    INDEX idx_tta_trips_route (s_org_node_name, s_dest_node_name)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- ============================================
-- TTA TRIP METRICS (provider-computed analytics + everything
-- else the feed sends that isn't a core trip column; raw_json
-- keeps the full original record so no field is ever lost)
-- ============================================

CREATE TABLE IF NOT EXISTS tta_trip_metrics (
    i_trip_no BIGINT PRIMARY KEY,

    i_sl_no INT,
    s_tag VARCHAR(20),
    s_store_entry_no VARCHAR(100),

    -- Arrival / delivery
    dt_ata_out DATETIME,
    dt_delivery DATETIME,
    s_delivery_status VARCHAR(50),
    s_delivery_dur VARCHAR(100),
    i_delivery_delta_min INT,          -- signed: negative = early, positive = late

    -- Provider-computed durations (raw string + parsed minutes)
    s_transit_time VARCHAR(50),
    i_transit_time_min INT,
    s_detention VARCHAR(50),
    i_detention_min INT,
    s_total_moving_time VARCHAR(50),
    i_moving_time_min INT,
    s_total_stoppage_time VARCHAR(50),
    i_stoppage_time_min INT,
    s_plant_vivo VARCHAR(50),
    i_plant_vivo_min INT,

    -- Distance / violations / uptime
    d_distance_travelled_km DECIMAL(10,2),
    i_speed_violation INT,
    d_uptime_pct DECIMAL(6,2),

    -- Commercial / misc
    s_service_provider VARCHAR(100),
    s_supplier_name VARCHAR(255),
    s_cne_contact_no VARCHAR(30),
    i_cne_pin INT,
    s_ship_to_address VARCHAR(500),
    d_inv_qty DECIMAL(14,2),
    s_material_desc VARCHAR(500),
    s_asset_make VARCHAR(100),
    s_asset_model VARCHAR(100),
    s_close_remarks VARCHAR(500),
    s_fo_no VARCHAR(100),
    i_trip_seq INT,
    s_tta_ex_nd VARCHAR(100),
    s_det_ex_nd VARCHAR(100),

    -- Full original TTA record (dynamic: new feed keys are never lost)
    raw_json JSON,

    dt_created TIMESTAMP DEFAULT CURRENT_TIMESTAMP,

    FOREIGN KEY (i_trip_no) REFERENCES tta_trips(i_trip_no) ON DELETE CASCADE,

    INDEX idx_tta_metrics_delivery_status (s_delivery_status)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- ============================================
-- APP SETTINGS (UI-editable configuration, e.g. the cost model)
-- ============================================

CREATE TABLE IF NOT EXISTS app_settings (
    s_key VARCHAR(64) PRIMARY KEY,
    s_value JSON NOT NULL,
    dt_modified TIMESTAMP DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- ============================================
-- WAYPOINT REGISTRY (auto-discovered from GPS)
-- Every new waypoint seen in the feed is stored here, and its
-- behaviour pattern accumulates in tta_waypoint_stats — reusable
-- by route analysis, driver analysis, ETA models, etc.
-- ============================================

CREATE TABLE IF NOT EXISTS tta_waypoints (
    id INT AUTO_INCREMENT PRIMARY KEY,
    s_wpnt VARCHAR(255) NOT NULL,
    s_state VARCHAR(10),
    d_lat DECIMAL(10,8),               -- representative position (avg of pings seen here)
    d_long DECIMAL(11,8),
    first_seen DATETIME,
    last_seen DATETIME,
    dt_created TIMESTAMP DEFAULT CURRENT_TIMESTAMP,

    UNIQUE KEY uq_waypoint_name (s_wpnt),
    INDEX idx_waypoints_state (s_state)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS tta_waypoint_stats (
    waypoint_id INT PRIMARY KEY,

    total_trips INT DEFAULT 0,
    total_vehicles INT DEFAULT 0,
    total_pings INT DEFAULT 0,
    stopped_pings INT DEFAULT 0,

    -- gap-attributed time (capped 15 min) accumulated at this waypoint
    moving_min DECIMAL(12,1) DEFAULT 0,
    stopped_min DECIMAL(12,1) DEFAULT 0,

    -- stop-event pattern (standstills >= 5 min)
    stop_events INT DEFAULT 0,
    avg_stop_min DECIMAL(10,1),
    longest_stop_min DECIMAL(10,1),

    -- behavioural profiles for pattern reuse (route/driver analysis)
    hour_profile JSON,                 -- [24] stopped minutes by hour of day
    dow_profile JSON,                  -- [7]  stopped minutes by day of week (0=Mon)

    last_refreshed TIMESTAMP DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,

    FOREIGN KEY (waypoint_id) REFERENCES tta_waypoints(id) ON DELETE CASCADE,
    INDEX idx_wpstats_stopped (stopped_min DESC)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- ============================================
-- TTA TRIP GPS (trip-wise pings — raw r_* feed columns
-- + derived motion fields for analysis)
-- ============================================

CREATE TABLE IF NOT EXISTS tta_trip_gps (
    id BIGINT AUTO_INCREMENT PRIMARY KEY,
    i_trip_no BIGINT NOT NULL,

    -- Identity
    s_asset_id VARCHAR(50),
    s_device_id VARCHAR(50),
    i_entity_id INT,
    s_entity_name VARCHAR(255),

    -- Fix
    dt_message DATETIME NOT NULL,
    d_lat DECIMAL(10,8) NOT NULL,
    d_long DECIMAL(11,8) NOT NULL,
    i_speed SMALLINT DEFAULT 0,        -- raw r_speed

    -- Waypoint context (nearest node behind / ahead)
    s_wpnt1 VARCHAR(255),
    i_wpnt1_mt INT,                    -- metres to wpnt1
    s_wpnt1_st_abbr VARCHAR(10),
    s_wpnt2 VARCHAR(255),
    i_wpnt2_mt INT,                    -- metres to wpnt2
    s_wpnt2_st_abbr VARCHAR(10),

    -- Distance
    s_uom CHAR(2),                     -- 'K' = km context, distances in metres
    i_dist INT DEFAULT 0,              -- per-ping segment distance (m)
    i_cdist BIGINT DEFAULT 0,          -- cumulative trip distance (m)

    -- Status (raw + derived for fast analysis queries)
    s_status VARCHAR(50),              -- e.g. 'Stopped' / 'Moving 51 km/h'
    is_moving TINYINT(1) DEFAULT 0,
    i_status_speed_kmph SMALLINT,      -- speed parsed out of s_status

    dt_created TIMESTAMP DEFAULT CURRENT_TIMESTAMP,

    FOREIGN KEY (i_trip_no) REFERENCES tta_trips(i_trip_no) ON DELETE CASCADE,

    UNIQUE KEY uq_gps_ping (i_trip_no, s_device_id, dt_message),
    INDEX idx_gps_trip_time (i_trip_no, dt_message),
    INDEX idx_gps_asset_time (s_asset_id, dt_message),
    INDEX idx_gps_moving (i_trip_no, is_moving),
    INDEX idx_gps_time (dt_message)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- ============================================
-- NETWORK-ANALYTICS AGGREGATES (pre-computed rollups of tta_trip_gps)
--
-- The /tta/analytics/* pages otherwise scan the whole tta_trip_gps (billions of
-- rows) on every request. These tables are rebuilt on a schedule
-- (refresh_network_aggregates) so those endpoints read tiny pre-aggregated rows
-- instead. Convention (matches the *_summary tables): cnr_id = 0 is the
-- "all consignors" rollup row; cnr_id > 0 is that consignor's slice.
-- ============================================

-- Dwell leaders: one row per (consignor, waypoint).
CREATE TABLE IF NOT EXISTS gps_waypoint_agg (
    cnr_id        INT NOT NULL,
    waypoint      VARCHAR(255) NOT NULL,
    state         VARCHAR(10),
    trips         INT     DEFAULT 0,
    vehicles      INT     DEFAULT 0,
    pings         BIGINT  DEFAULT 0,
    stopped_hours DECIMAL(12,1) DEFAULT 0,
    moving_hours  DECIMAL(12,1) DEFAULT 0,
    dt_refreshed  TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (cnr_id, waypoint),
    INDEX idx_wpagg_stopped (cnr_id, stopped_hours)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- Headline KPIs for the waypoint page: one row per consignor (+ rollup).
CREATE TABLE IF NOT EXISTS gps_network_kpi (
    cnr_id       INT NOT NULL PRIMARY KEY,
    waypoints    INT    DEFAULT 0,
    states       INT    DEFAULT 0,
    trips        INT    DEFAULT 0,
    vehicles     INT    DEFAULT 0,
    pings        BIGINT DEFAULT 0,
    dt_refreshed TIMESTAMP DEFAULT CURRENT_TIMESTAMP
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- India density grid (0.01-deg cells) for the heatmap. mode: 'all' | 'stops'.
CREATE TABLE IF NOT EXISTS gps_grid_agg (
    cnr_id INT NOT NULL,
    mode   VARCHAR(8) NOT NULL,
    lat    DECIMAL(6,2) NOT NULL,
    lng    DECIMAL(6,2) NOT NULL,
    weight BIGINT DEFAULT 0,
    PRIMARY KEY (cnr_id, mode, lat, lng)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- Stopped-minutes per waypoint per hour-of-day.
CREATE TABLE IF NOT EXISTS gps_waypoint_hour_agg (
    cnr_id      INT NOT NULL,
    waypoint    VARCHAR(255) NOT NULL,
    hour        TINYINT NOT NULL,
    stopped_min INT DEFAULT 0,
    PRIMARY KEY (cnr_id, waypoint, hour)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- State-wise distribution.
CREATE TABLE IF NOT EXISTS gps_state_agg (
    cnr_id        INT NOT NULL,
    state         VARCHAR(10) NOT NULL,
    trips         INT     DEFAULT 0,
    vehicles      INT     DEFAULT 0,
    pings         BIGINT  DEFAULT 0,
    moving_hours  DECIMAL(12,1) DEFAULT 0,
    stopped_hours DECIMAL(12,1) DEFAULT 0,
    PRIMARY KEY (cnr_id, state)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
