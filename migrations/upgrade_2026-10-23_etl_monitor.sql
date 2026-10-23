-- Database changes for the 2026-10-23 release (ETL reconciliation + monitor).
--
-- The backend applies all of this itself on start (AUTO_MIGRATE=1 runs
-- schema_etl_monitor.sql; the tta_sync_runs columns are added by
-- tta_api_sync._bootstrap_runs). This file is the same change for a
-- DBA to review or run by hand. Safe to run more than once.
--
-- Run against the app database (no USE line on purpose: name the DB yourself):
--   mysql -u root -p smart_truck < upgrade_2026-10-23_etl_monitor.sql
--
-- Additive only: two new tables, four new NULL columns. Rollback to the
-- previous image needs no DB change (old code ignores them).

-- 1. Records eTrans returned that did not reach tta_trip_legs, with the reason.
CREATE TABLE IF NOT EXISTS etl_missing_records (
    id              BIGINT AUTO_INCREMENT PRIMARY KEY,
    s_trip_scope    VARCHAR(10)  NOT NULL,
    s_key           VARCHAR(80)  NOT NULL,
    i_trip_no       BIGINT       NULL,
    i_trip_seq      INT          NULL,
    dt_departure    DATETIME     NULL,
    s_reason        VARCHAR(60)  NOT NULL,
    s_error         TEXT         NULL,
    j_record        JSON         NULL,
    i_attempts      INT          NOT NULL DEFAULT 1,
    dt_first_seen   DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP,
    dt_last_seen    DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP,
    dt_resolved     DATETIME     NULL,
    s_resolution    VARCHAR(40)  NULL,
    UNIQUE KEY uq_etl_missing (s_trip_scope, s_key),
    KEY idx_etl_missing_open (dt_resolved, s_trip_scope),
    KEY idx_etl_missing_trip (i_trip_no, i_trip_seq)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- 2. One row per feed x departure day: eTrans counted against the app.
CREATE TABLE IF NOT EXISTS etl_reconciliation (
    s_trip_scope        VARCHAR(10) NOT NULL,
    d_day               DATE        NOT NULL,
    i_upstream_records  INT         NOT NULL DEFAULT 0,
    i_upstream_legs     INT         NOT NULL DEFAULT 0,
    i_upstream_trips    INT         NOT NULL DEFAULT 0,
    i_app_legs          INT         NOT NULL DEFAULT 0,
    i_missing           INT         NOT NULL DEFAULT 0,
    i_extra             INT         NOT NULL DEFAULT 0,
    i_replayed          INT         NOT NULL DEFAULT 0,
    s_status            VARCHAR(20) NOT NULL,
    s_error             TEXT        NULL,
    j_missing           JSON        NULL,
    j_extra             JSON        NULL,
    dt_checked          DATETIME    NOT NULL,
    PRIMARY KEY (s_trip_scope, d_day)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- 3. Per-run reconciliation counts on tta_sync_runs. MySQL 8 has no
--    ADD COLUMN IF NOT EXISTS, so each is added only when missing.
DROP PROCEDURE IF EXISTS st_add_column;
DELIMITER //
CREATE PROCEDURE st_add_column(IN tbl VARCHAR(64), IN col VARCHAR(64), IN ddl VARCHAR(255))
BEGIN
    IF EXISTS (SELECT 1 FROM information_schema.TABLES
               WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = tbl)
       AND NOT EXISTS (SELECT 1 FROM information_schema.COLUMNS
                       WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = tbl AND COLUMN_NAME = col) THEN
        SET @sql = CONCAT('ALTER TABLE `', tbl, '` ADD COLUMN ', ddl);
        PREPARE stmt FROM @sql;
        EXECUTE stmt;
        DEALLOCATE PREPARE stmt;
    END IF;
END //
DELIMITER ;

CALL st_add_column('tta_sync_runs', 'i_upstream_records', 'i_upstream_records INT NULL');
CALL st_add_column('tta_sync_runs', 'i_stored_records',   'i_stored_records INT NULL');
CALL st_add_column('tta_sync_runs', 'i_missing_records',  'i_missing_records INT NULL');
CALL st_add_column('tta_sync_runs', 'j_detail',           'j_detail JSON NULL');
DROP PROCEDURE st_add_column;
