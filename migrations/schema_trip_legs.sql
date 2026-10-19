-- One row per delivery leg. A multi-drop zonal trip comes from the TMS report as
-- one row per leg (trip_seq 1..n), each with its own consignee, destination, ETA,
-- arrival, release, transit, detention and distance. tta_trips / tta_trip_metrics
-- are keyed on the trip number alone and keep only the last row the report sent,
-- so the other legs were lost (~10% of zonal trips, KPI_FEASIBILITY KPI 9 B4).
-- Additive: nothing reads this table unless it asks for deliveries.
USE smart_truck;

CREATE TABLE IF NOT EXISTS tta_trip_legs (
    i_trip_no              BIGINT       NOT NULL,
    i_trip_seq             INT          NOT NULL,     -- provider trip_seq, 1 when the feed sends none
    s_trip_scope           VARCHAR(10)  NOT NULL DEFAULT 'ZONAL',
    s_store_entry_no       VARCHAR(100),
    s_shipment_id          VARCHAR(100),              -- LR number
    s_invoice              VARCHAR(255),
    s_cne_name             VARCHAR(255),
    s_dest_node_name       VARCHAR(255),
    i_cne_pin              INT,
    dt_trip_eta            DATETIME,
    dt_trip_ata            DATETIME,
    dt_trip_end            DATETIME,
    dt_ata_out             DATETIME,
    dt_delivery            DATETIME,
    s_delivery_status      VARCHAR(64),
    i_delivery_delta_min   INT,
    i_transit_time_min     INT,
    i_detention_min        INT,
    i_moving_time_min      INT,
    i_stoppage_time_min    INT,
    i_speed_violation      INT,
    d_distance_travelled_km DECIMAL(12,2),
    dt_modified            TIMESTAMP    DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
    PRIMARY KEY (i_trip_no, i_trip_seq),
    KEY idx_legs_cne (s_cne_name),
    KEY idx_legs_dest (s_dest_node_name)
);

-- Per-delivery booking time and close reason. eTrans sends these per delivery
-- too (measured 2026-10-18: 4 of 11 multi-drop trips differ in booking time,
-- 2 in closing time, 1 in close reason). The trip header is derived from the
-- legs by TRIP_HEADER_BOOKING / TRIP_HEADER_CLOSE (config/settings.py).
ALTER TABLE tta_trip_legs ADD COLUMN dt_booking DATETIME NULL AFTER i_cne_pin;
ALTER TABLE tta_trip_legs ADD COLUMN s_close_reason VARCHAR(255) NULL AFTER dt_trip_end;

-- KPIs are counted per delivery (decided 2026-10-18), and eTrans sends these per
-- delivery as well: over 4-18 Oct, of 288 multi-drop zonal trips the departure
-- differed on 42, plant vivo on 58 and GPS uptime on 51.
ALTER TABLE tta_trip_legs ADD COLUMN dt_trip_start DATETIME NULL AFTER dt_booking;
ALTER TABLE tta_trip_legs ADD COLUMN i_plant_vivo_min INT NULL AFTER i_stoppage_time_min;
ALTER TABLE tta_trip_legs ADD COLUMN d_uptime_pct DECIMAL(6,2) NULL AFTER d_distance_travelled_km;

-- One-off fill for legs stored before the columns above existed. Exact only for
-- a SINGLE-delivery trip, whose one leg IS the trip record; a multi-drop trip's
-- legs stay NULL until re-pulled (the trip row holds only its last drop, and
-- copying that onto earlier drops is the error the per-delivery frame avoids).
-- Idempotent: touches only NULLs.
UPDATE tta_trip_legs l
JOIN (SELECT i_trip_no FROM tta_trip_legs GROUP BY i_trip_no HAVING COUNT(*) = 1) one USING (i_trip_no)
JOIN tta_trips t ON t.i_trip_no = l.i_trip_no
LEFT JOIN tta_trip_metrics m ON m.i_trip_no = l.i_trip_no
SET l.dt_booking       = COALESCE(l.dt_booking, t.dt_booking),
    l.dt_trip_start    = COALESCE(l.dt_trip_start, t.dt_trip_start),
    l.s_close_reason   = COALESCE(l.s_close_reason, t.s_close_reason),
    l.i_plant_vivo_min = COALESCE(l.i_plant_vivo_min, m.i_plant_vivo_min),
    l.d_uptime_pct     = COALESCE(l.d_uptime_pct, m.d_uptime_pct)
WHERE l.dt_trip_start IS NULL OR l.dt_booking IS NULL OR l.s_close_reason IS NULL
   OR l.i_plant_vivo_min IS NULL OR l.d_uptime_pct IS NULL;
