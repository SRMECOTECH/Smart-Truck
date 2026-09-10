-- ============================================================
-- GEOFENCE PURPOSES + BOUNDARY VERSIONING  (phase 1a)
--
-- ADR: docs/superpowers/decisions/2026-09-05-geofence-model.md
-- Council evidence: docs/superpowers/councils/2026-09-05-geofence-schema-council.md
--
-- WHY
-- ---
-- `geofences.s_role` does two jobs and neither well.
--
--   1. It is part of the fence's identity:
--        UNIQUE KEY uq_fence (i_cnr_id, s_node_key, s_role)   schema_geofence.sql:120
--      so one physical place with N purposes becomes N rows, each with its own
--      independently-maintained polygon. JAMSHEDPUR is ALREADY in that state --
--      fence 114 'destination' r=300m and fence 115 'origin' r=1790m, centres
--      ~1.1 km apart, both derived, both active, silently disagreeing about
--      where the same plant is.
--
--   2. It is VARCHAR(12), so the vocabulary is physically capped. 'LOADING
--      PLANT' is 13 characters and raises error 1406 under STRICT_TRANS_TABLES.
--
-- Purpose is a property of the PLACE. It is not the same thing as the role a
-- fence played on a given trip -- the schema already models that separately, on
-- tta_trip_fence_visits.s_role (schema_geofence.sql:143), computed at derive
-- time by geofence.py:644. This migration gives purpose its own home so the two
-- stop being conflated.
--
--
-- WHAT THIS MIGRATION DELIBERATELY DOES NOT DO
-- --------------------------------------------
-- It does NOT drop s_role, and it does NOT change uq_fence. Both stay exactly
-- as they are, so resolve_fence() and every existing metric keep working
-- unchanged. This file is purely additive and safe to apply at boot.
--
-- Swapping uq_fence to (i_cnr_id, s_node_key) is phase 1b, and it is a separate
-- file on purpose: it collides on JAMSHEDPUR, and merging those two rows means
-- destination-side trips get measured against a 1790 m boundary instead of
-- 300 m. That is a metric change requiring a business decision, and it must not
-- ride along inside a schema migration. See the ADR, "Phase 1b requires a
-- decision, not a migration".
--
--
-- NO SEMICOLONS INSIDE STRING LITERALS
-- ------------------------------------
-- bootstrap._split_statements is a plain sql.split(';') (bootstrap.py:62).
-- A semicolon inside a quoted string splits the statement in half and the
-- boot fails with a 1064. Every migration in this directory observes that
-- constraint. Use a full stop.
--
--
-- IDEMPOTENCE
-- -----------
-- Applied at boot on every start (bootstrap.py), so every statement must be
-- safe to run repeatedly. CREATE TABLE IF NOT EXISTS and INSERT IGNORE cover
-- the tables and the backfill. The ALTER for i_boundary_version cannot use
-- IF NOT EXISTS on MySQL 8.0, so it goes through information_schema + a
-- prepared statement -- the same shape used by add_trip_closed_at.sql.
-- ============================================================


-- ============================================
-- 1. PURPOSE VOCABULARY
--
-- A lookup table rather than an ENUM: adding a purpose must not be a DDL
-- change, and an ENUM would put the vocabulary back inside a column definition,
-- which is the mistake being corrected here.
--
-- s_purpose is UPPER_SNAKE and its own primary key -- readable in a query
-- result without a join, and stable across environments in a way an
-- AUTO_INCREMENT id is not.
--
-- b_trip_resolvable marks the purposes that can currently be matched to a trip.
-- The feed carries only s_org_node_name and s_dest_node_name, so ORIGIN and
-- DESTINATION are the only two a trip can resolve against today. LOADING_PLANT
-- can be authored and displayed, but nothing will match it until a trip column
-- exists to match on -- the flag says so out loud rather than letting someone
-- author fences that silently never fire.
-- ============================================

CREATE TABLE IF NOT EXISTS geofence_purpose_types (
    s_purpose         VARCHAR(32) PRIMARY KEY,
    s_label           VARCHAR(64)  NOT NULL,
    s_description     VARCHAR(255) NULL,
    b_trip_resolvable TINYINT(1)   NOT NULL DEFAULT 0,
    i_sort            SMALLINT     NOT NULL DEFAULT 100,
    dt_created        TIMESTAMP NULL DEFAULT CURRENT_TIMESTAMP
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

INSERT IGNORE INTO geofence_purpose_types
    (s_purpose, s_label, s_description, b_trip_resolvable, i_sort)
VALUES
    ('ORIGIN',        'Origin',        'Trip starts here. Origin detention is measured from its exit.', 1, 10),
    ('DESTINATION',   'Destination',   'Trip ends here. Arrival lag and dwell are measured against it.', 1, 20),
    ('LOADING_PLANT', 'Loading Plant', 'Material is loaded here. Not yet trip-resolvable: the feed has no column for it.', 0, 30),
    ('WAREHOUSE',     'Warehouse',     'Storage / transhipment point.',                                   0, 40),
    ('WEIGHBRIDGE',   'Weighbridge',   'Weighing station. A short expected dwell.',                        0, 50),
    ('PARKING',       'Parking / Yard','Authorised rest or staging area. Dwell here is not detention.',    0, 60),
    ('CHECKPOINT',    'Checkpoint',    'Toll, border or inspection point.',                                0, 70);


-- ============================================
-- 2. FENCE -> PURPOSE  (many-to-many)
--
-- The table that lets one place carry several purposes without cloning its
-- geometry. Composite PK, so a duplicate assignment is a no-op rather than a
-- second row.
--
-- No FK to geofences, matching the deliberate choice at schema_geofence.sql:133
-- -- fences are deactivated (b_active = 0), never deleted, so a CASCADE would
-- erase assignment history that a re-author was supposed to preserve. The
-- FK to geofence_purpose_types IS present: the vocabulary is a closed set and a
-- typo there should fail loudly at write time, not silently never match.
-- ============================================

CREATE TABLE IF NOT EXISTS geofence_purposes (
    i_fence_id  INT         NOT NULL,
    s_purpose   VARCHAR(32) NOT NULL,

    -- Which purpose wins when a trip could match this fence more than one way.
    -- Lower is stronger. Only meaningful between trip-resolvable purposes.
    i_priority  SMALLINT    NOT NULL DEFAULT 100,

    s_source    VARCHAR(24) NOT NULL DEFAULT 'migrated',  -- 'authored'|'imported'|'derived'|'migrated'
    dt_created  TIMESTAMP NULL DEFAULT CURRENT_TIMESTAMP,

    PRIMARY KEY (i_fence_id, s_purpose),
    INDEX idx_gfp_purpose (s_purpose, i_fence_id),

    CONSTRAINT fk_gfp_purpose FOREIGN KEY (s_purpose)
        REFERENCES geofence_purpose_types (s_purpose) ON DELETE RESTRICT
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;


-- Backfill from the existing s_role. 'both' becomes two rows, which is the
-- whole point of the new shape. INSERT IGNORE so re-running at boot is a no-op
-- and so a hand-edited assignment is never clobbered by the migration.
INSERT IGNORE INTO geofence_purposes (i_fence_id, s_purpose, s_source)
SELECT i_fence_id, 'ORIGIN', 'migrated'
FROM geofences WHERE LOWER(s_role) IN ('origin', 'both');

INSERT IGNORE INTO geofence_purposes (i_fence_id, s_purpose, s_source)
SELECT i_fence_id, 'DESTINATION', 'migrated'
FROM geofences WHERE LOWER(s_role) IN ('destination', 'both');


-- ============================================
-- 3. BOUNDARY VERSION
--
-- A monotonic counter bumped on every geometry write, stamped onto the derived
-- rows that were computed against it.
--
-- Without it there is no way to know a derived metric is stale: dt_modified is
-- only ever SELECTed for display (api/geofences.py:106, :150) and never
-- compared to tta_trip_fence_metrics.dt_computed. A join over the live data
-- found 59 metric rows whose fence was modified AFTER the metric was computed,
-- in a fence population created inside a single hour. Nothing reported it.
--
-- This matters more than usual here because the evidence is perishable:
-- tta_trip_gps is purged after GPS_RETENTION_DAYS, 494 metric rows already have
-- no surviving pings, and those can never be recomputed. Knowing WHICH numbers
-- are stale is the only remaining option once recomputation is impossible.
--
-- Defaults to 1 for existing rows, which is honest: it asserts nothing about
-- what those rows were computed against, it just starts the clock. Derived rows
-- written before this migration carry NULL and read as "unknown version",
-- distinct from "version 1".
-- ============================================

SET @sql := (
    SELECT IF(COUNT(*) = 0,
        'ALTER TABLE geofences ADD COLUMN i_boundary_version INT NOT NULL DEFAULT 1',
        'DO 0')
    FROM information_schema.COLUMNS
    WHERE TABLE_SCHEMA = DATABASE()
      AND TABLE_NAME   = 'geofences'
      AND COLUMN_NAME  = 'i_boundary_version'
);
PREPARE stmt FROM @sql; EXECUTE stmt; DEALLOCATE PREPARE stmt;


-- The version each derived row was computed against. NULL = written before
-- versioning existed. A row whose stamp differs from its fence's current
-- version was computed against a boundary that no longer exists.
SET @sql := (
    SELECT IF(COUNT(*) = 0,
        'ALTER TABLE tta_trip_fence_metrics ADD COLUMN i_boundary_version INT NULL',
        'DO 0')
    FROM information_schema.COLUMNS
    WHERE TABLE_SCHEMA = DATABASE()
      AND TABLE_NAME   = 'tta_trip_fence_metrics'
      AND COLUMN_NAME  = 'i_boundary_version'
);
PREPARE stmt FROM @sql; EXECUTE stmt; DEALLOCATE PREPARE stmt;

SET @sql := (
    SELECT IF(COUNT(*) = 0,
        'ALTER TABLE tta_trip_fence_visits ADD COLUMN i_boundary_version INT NULL',
        'DO 0')
    FROM information_schema.COLUMNS
    WHERE TABLE_SCHEMA = DATABASE()
      AND TABLE_NAME   = 'tta_trip_fence_visits'
      AND COLUMN_NAME  = 'i_boundary_version'
);
PREPARE stmt FROM @sql; EXECUTE stmt; DEALLOCATE PREPARE stmt;


-- ============================================
-- 4. STALENESS VIEW
--
-- The detector that did not exist. One row per (trip, fence) pair whose derived
-- number may not match the boundary that is authored today.
--
-- s_reason separates two very different situations, because merging them makes
-- the view useless:
--
--   'drifted'  the stamped version does not match the fence's current version.
--              Unambiguous: this number was computed against a boundary that has
--              since been replaced. Expected to be 0.
--
--   'unknown'  no stamp at all -- the row predates versioning. It is not
--              evidence of drift, only absence of evidence. Every row written
--              before this migration is in this state and will stay there until
--              it is recomputed. Do not treat the count as a fault.
--
-- The timestamp comparison is kept as a SECOND signal because it is the only
-- one that works on unstamped rows: dt_modified > dt_computed means the fence
-- was edited after the metric was derived, whatever the version columns say.
-- Measured on the live data at migration time: 59 rows.
--
-- b_recomputable says whether the fix is still available. Pings are purged
-- after GPS_RETENTION_DAYS, so a stale row with no surviving trail can never be
-- corrected -- it can only be labelled. That column is the difference between a
-- backlog and a permanent loss.
--
-- A view rather than a scheduled job because it must be free to consult.
-- ============================================

CREATE OR REPLACE VIEW v_fence_metrics_stale AS
SELECT m.i_trip_no,
       f.i_fence_id,
       f.s_node_name,
       CASE WHEN m.i_boundary_version IS NULL           THEN 'unknown'
            WHEN m.i_boundary_version <> f.i_boundary_version THEN 'drifted'
            ELSE 'edited_after_compute' END            AS s_reason,
       m.i_boundary_version                            AS computed_against,
       f.i_boundary_version                            AS current_version,
       m.dt_computed,
       f.dt_modified,
       (f.dt_modified > m.dt_computed)                 AS b_edited_after_compute,
       EXISTS (SELECT 1 FROM tta_trip_gps g WHERE g.i_trip_no = m.i_trip_no) AS b_recomputable
FROM tta_trip_fence_metrics m
JOIN geofences f
  ON f.i_fence_id IN (m.i_origin_fence_id, m.i_dest_fence_id)
WHERE m.i_boundary_version IS NULL
   OR m.i_boundary_version <> f.i_boundary_version
   OR f.dt_modified > m.dt_computed;
