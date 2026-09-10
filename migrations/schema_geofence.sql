-- ============================================================
-- GEOFENCE MASTER + FENCE-CROSSING DERIVED METRICS
--
-- WHY THIS EXISTS
-- ---------------
-- The TTA feed carries origin and destination as NAMES ONLY. There is not a
-- single coordinate in the 56-key payload. So "did the truck leave the origin"
-- has never been answerable, and the one metric that needed it
-- (tta_plant_delay.py) guesses with a hardcoded 25 km radius around a
-- per-trip GPS anchor.
--
-- The stamps we do get describe a timeline but not a geography:
--   dt_booking     vehicle entry into the plant  (gate-in)
--   dt_trip_start  vehicle exit from the plant   (gate-out)
--   dt_trip_ata    arrival at destination
--   dt_ata_out     release from destination
-- After gate-out the truck has still not left the origin's geofenced area
-- (plant + yards, sometimes the whole city). That window is Origin Detention,
-- and it is invisible without a fence.
--
-- Note what already exists so nothing here duplicates it:
--   tta_trip_metrics.i_plant_vivo_min == dt_booking -> dt_trip_start   (gate-in to gate-out)
--   tta_trip_metrics.i_detention_min  == dt_trip_ata -> dt_ata_out     (DESTINATION detention)
-- Origin Detention starts exactly where plant VIVO stops. They are adjacent,
-- never overlapping, and the destination detention above is a different metric
-- at the other end of the trip.
--
--
-- SRID 4326 AXIS ORDER — READ THIS BEFORE TOUCHING ANY QUERY
-- ----------------------------------------------------------
-- On MySQL 8 with SRID 4326 the two ways of making a point DISAGREE:
--
--   ST_GeomFromText('POINT(22.78 86.21)', 4326)   -> lat 22.78, lng 86.21   (correct)
--   POINT(22.78, 86.21)                           -> lng 22.78, lat 86.21   (WRONG)
--
-- Verified on this server: ST_Latitude(ST_SRID(POINT(22.78,86.21),4326)) = 86.21.
-- The failure mode is silent and total: every ping reads "outside the fence"
-- and every KPI reports zero, with no error anywhere.
--
-- The two orders that actually WORK together are therefore:
--   ST_GeomFromText('POLYGON((lat lng, ...))', 4326)   the stored boundary
--   ST_SRID(POINT(lng, lat), 4326)                     a ping, the fast form
--
-- Both are used on purpose. Authoring goes through ST_GeomFromText because WKT
-- is what humans and GeoJSON hand us. The per-ping hot path uses the POINT
-- constructor because building and re-parsing a WKT string for every one of
-- ~2000 pings per trip is the single most expensive thing in the detector.
--
-- Both forms are centralised in backend/app/services/geofence.py
-- (wkt_point / wkt_polygon / PING_POINT_SQL) and nowhere else, and
-- test_geofence.py asserts the two agree ping-for-ping on real data. If you
-- write a new spatial query, use one of those -- do not hand-roll a point.
--
--
-- WHAT IS AND IS NOT IMPLEMENTED FOR GEOGRAPHIC SRS (MySQL 8.0.45, measured)
-- --------------------------------------------------------------------------
--   ST_Contains(polygon, point)   works
--   ST_Distance(point, polygon)   works, returns METRES  <- the hysteresis check
--   ST_Buffer(point, metres)      works, returns a POLYGON <- how a circle is stored
--   ST_Buffer(polygon, ...)       ERROR 3618 not implemented
--   ST_Centroid(polygon)          ERROR 3618 not implemented -> computed in Python
-- ============================================================


-- ============================================
-- 1. THE FENCE MASTER
--
-- g_boundary is NOT NULL because MySQL refuses a SPATIAL INDEX on a nullable
-- column (ERROR 1252, "All parts of a SPATIAL index must be NOT NULL"). That
-- constraint turns out to be the right design anyway: a circle fence is
-- materialised into its polygon at write time via ST_Buffer, so the detector
-- has ONE geometry column and ONE code path. d_centre_lat/long + i_radius_m
-- survive only as provenance, so a circle can be re-buffered at a new radius.
--
-- i_cnr_id follows the existing summary-table convention (config/settings.py
-- CONSIGNOR_ROLLUP_ID): 0 = shared across all consignors, >0 = that consignor's
-- own fence. NOT NULL because MySQL treats NULLs as distinct in a UNIQUE key,
-- which would silently allow duplicate shared fences.
--
-- s_node_key is UPPER(TRIM(s_node_name)), stored rather than computed so the
-- lookup index is usable. The feed's node names are already uppercase, but
-- imported/authored fences are typed by humans.
-- ============================================

CREATE TABLE IF NOT EXISTS geofences (
    i_fence_id    INT AUTO_INCREMENT PRIMARY KEY,

    i_cnr_id      INT NOT NULL DEFAULT 0,       -- 0 = shared across consignors
    s_node_name   VARCHAR(255) NOT NULL,        -- as authored, for display
    s_node_key    VARCHAR(255) NOT NULL,        -- UPPER(TRIM(s_node_name)), the match key
    i_node_no     INT NULL,                     -- i_org_node_no / i_dest_node_no when the feed sends one
    s_role        VARCHAR(12) NOT NULL,         -- 'origin' | 'destination' | 'both'

    s_fence_kind  VARCHAR(16) NOT NULL,         -- 'polygon' | 'circle'  (provenance only)
    g_boundary    POLYGON NOT NULL SRID 4326,   -- always populated, always lat-lng WKT

    d_centre_lat  DECIMAL(10,8) NULL,           -- circle provenance, so it can be re-buffered
    d_centre_long DECIMAL(11,8) NULL,
    i_radius_m    INT NULL,

    -- Bounding box of g_boundary, maintained at write time.
    -- ST_Envelope/ST_Centroid are not implemented for geographic SRS, and more
    -- to the point a spatial index cannot help here: the detector classifies
    -- EVERY ping of a trip, so there is no candidate set to narrow. What the
    -- box buys is skipping the spatial call altogether -- on a line-haul the
    -- overwhelming majority of pings are nowhere near the fence, and a plain
    -- BETWEEN on two DECIMALs answers for them.
    d_min_lat     DECIMAL(10,8) NULL,
    d_max_lat     DECIMAL(10,8) NULL,
    d_min_long    DECIMAL(11,8) NULL,
    d_max_long    DECIMAL(11,8) NULL,

    s_source      VARCHAR(24) NOT NULL,         -- 'authored' | 'imported' | 'derived'
    b_active      TINYINT(1) NOT NULL DEFAULT 1,
    s_notes       VARCHAR(500) NULL,

    dt_created    TIMESTAMP NULL DEFAULT CURRENT_TIMESTAMP,
    dt_modified   TIMESTAMP NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,

    UNIQUE KEY uq_fence (i_cnr_id, s_node_key, s_role),
    INDEX idx_fence_lookup (s_node_key, s_role, b_active),
    SPATIAL INDEX idx_fence_boundary (g_boundary)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;


-- ============================================
-- 2. FENCE VISITS — one row per confirmed stay inside a fence
--
-- Debounced, not raw. A single stray ping across the boundary is GPS jitter,
-- not a departure: the naive "first ping outside" produced a p90 of 2115
-- minutes on the destination pilot. See geofence.py for the confirm windows.
--
-- i_fence_id is deliberately NOT a foreign key. Fences get re-authored as
-- someone corrects a boundary, and a CASCADE would erase the crossing history
-- that justified the correction. The API deactivates (b_active = 0) instead of
-- deleting, so the id stays resolvable.
-- ============================================

CREATE TABLE IF NOT EXISTS tta_trip_fence_visits (
    id           BIGINT AUTO_INCREMENT PRIMARY KEY,
    i_trip_no    BIGINT NOT NULL,
    i_fence_id   INT NOT NULL,
    s_role       VARCHAR(12) NOT NULL,          -- role this fence played on THIS trip

    i_visit_seq  SMALLINT NOT NULL,             -- 1 = first stay, >1 = a re-entry

    -- Set to the first ping of the stay. When the trail began with the truck
    -- ALREADY inside, this is a lower bound and b_entry_open is 1 -- the flag
    -- is the signal, not a NULL here.
    dt_entry     DATETIME NULL,
    dt_exit      DATETIME NULL,                 -- NULL when still inside at the last ping
    i_dwell_min  INT NULL,
    i_pings      INT NOT NULL DEFAULT 0,

    -- Open-ended flags. A visit with b_entry_open is a lower bound on dwell,
    -- not a measurement, and must never be averaged as if it were complete.
    b_entry_open TINYINT(1) NOT NULL DEFAULT 0,
    b_exit_open  TINYINT(1) NOT NULL DEFAULT 0,

    dt_created   TIMESTAMP NULL DEFAULT CURRENT_TIMESTAMP,

    UNIQUE KEY uq_visit (i_trip_no, i_fence_id, i_visit_seq),
    INDEX idx_visit_trip (i_trip_no),
    INDEX idx_visit_fence (i_fence_id, s_role),
    CONSTRAINT fk_visit_trip FOREIGN KEY (i_trip_no)
        REFERENCES tta_trips (i_trip_no) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;


-- ============================================
-- 3. PER-TRIP DERIVED METRICS (1:1 with tta_trips)
--
-- Its own table rather than more columns on tta_trips, mirroring the split the
-- schema already uses:
--   tta_trips         the raw feed shape
--   tta_trip_metrics  the provider's own numbers
--   this              numbers WE derived from the ping trail
--
-- THE DURABILITY POINT: tta_trip_gps is purged after GPS_RETENTION_DAYS (10).
-- 5,820 of 5,882 trips have already lost their pings, 4,258 of them
-- permanently. Anything not computed before the purge is gone forever, so
-- these values are materialised during the sync, never computed on read.
--
-- A ROW IS WRITTEN FOR EVERY PROCESSED TRIP, INCLUDING THE ONES WE COULD NOT
-- ANSWER (s_status = 'no_fence' | 'no_gps'). The purge guard in
-- db_maintenance.py keys off the presence of this row, so it asks "has this
-- trip been considered", never "does this trip have a value". Without that, a
-- trip whose node has no fence would block its own pings from ever being
-- purged and the disk would fill.
-- ============================================

CREATE TABLE IF NOT EXISTS tta_trip_fence_metrics (
    i_trip_no  BIGINT PRIMARY KEY,

    -- 'ok'       both ends resolved
    -- 'partial'  a fence matched but the trail never confirmed a crossing
    -- 'no_fence' neither node has an active fence
    -- 'no_gps'   no pings survive for this trip
    s_status   VARCHAR(16) NOT NULL,

    i_origin_fence_id INT NULL,
    i_dest_fence_id   INT NULL,

    -- ORIGIN SIDE
    dt_origin_exit         DATETIME NULL,   -- first CONFIRMED exit at/after dt_trip_start
    i_origin_detention_min INT NULL,        -- dt_origin_exit - dt_trip_start
    i_origin_reentries     SMALLINT NOT NULL DEFAULT 0,
    -- dt_trip_start minus the confirmed crossing nearest to it, in minutes.
    -- POSITIVE = the truck had ALREADY LEFT when the stamp was written (a late
    -- stamp). NEGATIVE = the stamp came first, and its magnitude is the origin
    -- detention. Matches geofence._origin_side; an earlier version of this
    -- comment stated the opposite sign, which would invert any data-quality
    -- report built on it.
    i_start_drift_min      INT NULL,

    -- DESTINATION SIDE
    dt_dest_entry          DATETIME NULL,
    dt_dest_exit           DATETIME NULL,
    i_dest_arrival_lag_min INT NULL,        -- dt_trip_ata - dt_dest_entry
    i_dest_dwell_min       INT NULL,        -- true detention: fence entry -> fence exit
    i_post_release_min     INT NULL,        -- dt_dest_exit - dt_ata_out

    -- BOTH FENCES
    i_line_haul_min        INT NULL,        -- dt_dest_entry - dt_origin_exit

    i_pings_used INT NOT NULL DEFAULT 0,
    dt_computed  TIMESTAMP NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,

    INDEX idx_fm_status (s_status),
    INDEX idx_fm_origin_det (i_origin_detention_min),
    CONSTRAINT fk_fm_trip FOREIGN KEY (i_trip_no)
        REFERENCES tta_trips (i_trip_no) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
