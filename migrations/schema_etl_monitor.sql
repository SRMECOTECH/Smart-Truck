-- ETL reconciliation: every record eTrans returns is either stored or listed
-- here with the reason (2026-10-23). Before this, a record with no trip number,
-- a scope conflict or a failed leg upsert was dropped with a log line at most.
USE smart_truck;

-- One row per upstream record that did not reach tta_trip_legs. s_key is
-- "<trip_no>-<seq>", or "nokey:<hash>" for a record eTrans sent without a
-- usable trip number. Resolved (dt_resolved set) once the leg is stored.
CREATE TABLE IF NOT EXISTS etl_missing_records (
    id              BIGINT AUTO_INCREMENT PRIMARY KEY,
    s_trip_scope    VARCHAR(10)  NOT NULL,
    s_key           VARCHAR(80)  NOT NULL,
    i_trip_no       BIGINT       NULL,
    i_trip_seq      INT          NULL,
    dt_departure    DATETIME     NULL,
    s_reason        VARCHAR(60)  NOT NULL,
    s_error         TEXT         NULL,
    j_record        JSON         NULL,          -- the record as received, for one-click replay
    i_attempts      INT          NOT NULL DEFAULT 1,
    dt_first_seen   DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP,
    dt_last_seen    DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP,
    dt_resolved     DATETIME     NULL,
    s_resolution    VARCHAR(40)  NULL,
    UNIQUE KEY uq_etl_missing (s_trip_scope, s_key),
    KEY idx_etl_missing_open (dt_resolved, s_trip_scope),
    KEY idx_etl_missing_trip (i_trip_no, i_trip_seq)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- One row per feed x departure day: eTrans counted against the app.
-- legs = deliveries (trip_no, seq); missing = in eTrans, not stored;
-- extra = stored for that departure day, no longer in eTrans.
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
    s_status            VARCHAR(20) NOT NULL,          -- match | mismatch | error
    s_error             TEXT        NULL,
    j_missing           JSON        NULL,
    j_extra             JSON        NULL,
    dt_checked          DATETIME    NOT NULL,
    PRIMARY KEY (s_trip_scope, d_day)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
