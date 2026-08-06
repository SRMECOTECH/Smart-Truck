-- ============================================
-- Smart-Truck: Pilferage Hotspot Discovery — Phase 1 schema
--
-- Derived, coordinate-level stop evidence extracted from tta_trip_gps.
--
-- WHY THIS TABLE EXISTS (and is not just a query):
--   The existing waypoint registry (tta_waypoints) collapses every standstill
--   to a *named node* from the provider's feed. A pilferage point is by
--   definition NOT in that ontology — it is an unnamed coordinate. So we keep
--   the block's median lat/long instead of its nearest name.
--
--   It is also DURABLE EVIDENCE. db_maintenance.run_gps_purge archives and
--   deletes raw pings past the retention window; these rows survive that, so
--   a hotspot's history outlives the pings it was derived from. That is why
--   extraction is strictly append-only (see tta_hotspots.py) and this table is
--   never truncated-and-rebuilt the way tta_waypoints is.
--
-- No USE statement: the connection already selects settings.DB_NAME, so this
-- file applies to whichever database the caller is connected to.
--
-- Phase 2 (clustering) appends gps_stop_clusters / _members / _labels here.
-- ============================================

-- ============================================
-- STOP EVENTS — one row per confirmed standstill
-- ============================================

CREATE TABLE IF NOT EXISTS gps_stop_events (
    id BIGINT AUTO_INCREMENT PRIMARY KEY,

    -- Trip / tenancy / actors. Carrier + vehicle are denormalized off tta_trips
    -- (same convention as tta_trips.s_cnr_name) so clustering never re-joins,
    -- and so the evidence keeps the actor it was recorded against.
    i_trip_no    BIGINT NOT NULL,
    cnr_id       INT,                    -- consignor dimension from day one
    s_asset_id   VARCHAR(50),            -- vehicle
    i_trans_id   VARCHAR(50),            -- carrier id
    s_trans_name VARCHAR(255),           -- carrier name

    -- When
    dt_start       DATETIME NOT NULL,
    dt_end         DATETIME NOT NULL,
    d_duration_min DECIMAL(10,1) NOT NULL,
    -- Hour-of-day of dt_start, stored so night-share aggregates never need a
    -- HOUR() function scan over millions of rows. Feed-local time, NOT UTC.
    i_hour         TINYINT NOT NULL,

    -- Where — MEDIAN of the block's pings, not the mean: one bad fix should
    -- not drag the centroid off the facility.
    d_lat     DECIMAL(10,8) NOT NULL,
    d_long    DECIMAL(11,8) NOT NULL,
    i_spread_m INT,                      -- furthest block ping from the centroid

    -- Quality / provenance of the block this was derived from
    i_ping_count  INT NOT NULL,
    d_max_gap_min DECIMAL(6,1),          -- largest inter-ping silence inside the block

    -- Nearest named node at the time of the stop. NOTE: the feed's s_wpnt1 is
    -- the nearest node *behind* the vehicle, so it is effectively never null —
    -- i_wpnt_mt (metres to it) is the isolation signal, not the name's absence.
    -- Measured on this corpus: 63% of stops sit >2 km from their nearest node.
    s_wpnt    VARCHAR(255),
    i_wpnt_mt INT,

    -- Filled by Phase 2 masking. Recorded, never deleted: an investigator has
    -- to be able to see what was filtered out and why.
    s_place_class VARCHAR(24) NOT NULL DEFAULT 'unclassified',

    dt_created TIMESTAMP DEFAULT CURRENT_TIMESTAMP,

    -- A trip cannot have two stops starting at the same instant. Makes
    -- re-extraction idempotent.
    UNIQUE KEY uq_stop_event (i_trip_no, dt_start),

    INDEX idx_stop_trip (i_trip_no),
    INDEX idx_stop_geo (d_lat, d_long),
    INDEX idx_stop_cnr_dur (cnr_id, d_duration_min),
    INDEX idx_stop_class (s_place_class),
    INDEX idx_stop_hour (i_hour),

    -- Matches tta_trip_metrics / tta_trip_gps. Purge deletes pings, not trips,
    -- so this does not endanger the evidence; only deleting the trip itself
    -- (which would invalidate the evidence anyway) cascades.
    FOREIGN KEY (i_trip_no) REFERENCES tta_trips(i_trip_no) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- ============================================
-- EXTRACTION LOG — per-trip watermark
--
-- Deliberately has NO foreign key and is NOT a mirror of gps_stop_events:
-- a trip with zero qualifying stops must still be recorded as processed,
-- otherwise it is re-scanned on every run forever.
--
-- i_ping_count is the count AT EXTRACTION TIME. A trip is re-extracted only
-- when its current count is strictly GREATER (new pings arrived for a trip
-- still being synced). A count that SHRANK means pings were purged and
-- reconciled away — re-extracting then would destroy evidence, so it is
-- skipped. See tta_hotspots._pending_trips.
-- ============================================

CREATE TABLE IF NOT EXISTS gps_stop_extract_log (
    i_trip_no     BIGINT PRIMARY KEY,
    i_ping_count  INT NOT NULL,
    i_stops_found INT NOT NULL DEFAULT 0,
    dt_extracted  TIMESTAMP DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- ============================================
-- PHASE 2
-- ============================================

-- ============================================
-- FACILITY ANCHORS — where plants and consignees actually are
--
-- tta_trips carries origin/destination as NAMES only (s_org_node_name /
-- s_dest_node_name), with no coordinates anywhere in the feed. So we learn the
-- position empirically: a trip's first ping is at its origin, its last ping is
-- at its destination. Median those across every trip using the name and you
-- have the facility, to within a truck-park.
--
-- Rebuilt from scratch each run (unlike stop events, this is a pure
-- re-derivation with no evidentiary value of its own).
-- ============================================

CREATE TABLE IF NOT EXISTS gps_facility_anchors (
    s_node_name VARCHAR(255) NOT NULL,
    s_role      VARCHAR(12)  NOT NULL,   -- 'origin' | 'destination'
    d_lat       DECIMAL(10,8) NOT NULL,
    d_long      DECIMAL(11,8) NOT NULL,
    i_trips     INT DEFAULT 0,           -- support behind the anchor
    i_spread_m  INT,                     -- median deviation, large = unreliable anchor
    dt_refreshed TIMESTAMP DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,

    PRIMARY KEY (s_node_name, s_role),
    INDEX idx_anchor_geo (d_lat, d_long)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- ============================================
-- STOP CLUSTERS — DBSCAN output, one row per discovered place
--
-- cnr_id follows the gps_*_agg convention: 0 = all-consignor rollup,
-- >0 = that consignor's slice. Written at build time so the read path never
-- re-aggregates and scoping is a plain WHERE.
--
-- Cluster ids are NOT stable across rebuilds (DBSCAN renumbers). Anything that
-- must survive a rebuild keys off s_place_key / coordinates instead — see
-- gps_hotspot_labels.
-- ============================================

CREATE TABLE IF NOT EXISTS gps_stop_clusters (
    id     BIGINT AUTO_INCREMENT PRIMARY KEY,
    cnr_id INT NOT NULL,

    -- Rounded centroid (~110 m). Human-readable handle for a place across
    -- rebuilds; NOT a unique key — two clusters can round into one cell.
    s_place_key VARCHAR(32) NOT NULL,

    d_lat    DECIMAL(10,8) NOT NULL,
    d_long   DECIMAL(11,8) NOT NULL,
    i_radius_m INT,                      -- furthest member from the centroid

    -- Support
    i_stops    INT NOT NULL,
    i_trips    INT NOT NULL,
    i_vehicles INT NOT NULL,
    i_carriers INT NOT NULL,

    -- Pattern
    d_median_dwell_min DECIMAL(10,1),
    d_night_share      DECIMAL(5,4),     -- raw observed
    d_night_share_adj  DECIMAL(5,4),     -- shrunk toward the fleet baseline
    i_median_isolation_m INT,            -- median distance to nearest named node
    s_nearest_node     VARCHAR(255),
    i_nearest_node_m   INT,

    -- Score
    d_score      DECIMAL(6,2) NOT NULL,
    s_components JSON,                   -- per-term contributions, for "why is this ranked here"
    b_low_support TINYINT(1) NOT NULL DEFAULT 0,
    -- Set when the nearest node's NAME says this is a fuel stop, dhaba, toll,
    -- parking or weighbridge. Hidden from the default queue, never deleted.
    s_amenity_hint VARCHAR(32),

    dt_first_seen DATETIME,
    dt_last_seen  DATETIME,
    dt_refreshed  TIMESTAMP DEFAULT CURRENT_TIMESTAMP,

    INDEX idx_cluster_scope_score (cnr_id, d_score DESC),
    INDEX idx_cluster_geo (d_lat, d_long),
    INDEX idx_cluster_place (s_place_key)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS gps_stop_cluster_members (
    cluster_id    BIGINT NOT NULL,
    stop_event_id BIGINT NOT NULL,

    PRIMARY KEY (cluster_id, stop_event_id),
    INDEX idx_member_stop (stop_event_id),

    FOREIGN KEY (cluster_id) REFERENCES gps_stop_clusters(id) ON DELETE CASCADE,
    FOREIGN KEY (stop_event_id) REFERENCES gps_stop_events(id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- ============================================
-- INVESTIGATOR LABELS — the thing that makes this a queue, not a report
--
-- Keyed on a COORDINATE, not a cluster_id, and deliberately so: clusters are
-- renumbered on every rebuild, so a label attached to a cluster id would
-- detach itself weekly. A verdict is about a place; it outlives the run that
-- surfaced it. Clusters are matched to labels by proximity at refresh time.
--
-- Append-only in spirit: a changed verdict is a new row, so the history of who
-- decided what, and when, survives. A disputed finding with no audit trail is
-- worse than no finding.
-- ============================================

CREATE TABLE IF NOT EXISTS gps_hotspot_labels (
    id     BIGINT AUTO_INCREMENT PRIMARY KEY,
    d_lat  DECIMAL(10,8) NOT NULL,
    d_long DECIMAL(11,8) NOT NULL,

    -- 'investigating' | 'known_facility' | 'rest_stop' | 'cleared' | 'confirmed'
    s_status VARCHAR(24) NOT NULL,
    s_note   VARCHAR(1000),
    s_labelled_by VARCHAR(100),

    dt_created TIMESTAMP DEFAULT CURRENT_TIMESTAMP,

    INDEX idx_label_geo (d_lat, d_long),
    INDEX idx_label_created (dt_created)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
