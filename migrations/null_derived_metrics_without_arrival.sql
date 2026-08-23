-- ---------------------------------------------------------------------------
-- Backfill: a trip that never arrived must carry NO derived metrics.
--
-- WHY
--   Every derived column on `trips` was computed from `trip_end`, which fell
--   back to the administrative closing stamp (dt_trip_end) when there was no
--   real arrival (dt_trip_ata / ata_in IS NULL). An administrative closure —
--   "NEW TRIP FOUND", "TRIP CLOSE BY GRN", "NON GPS INPUT BY TSLTRIP" — is a
--   duplicate or void record, not a journey. Deriving from it invented:
--
--     trip_end              the moment a void record was closed, stored as
--                           the moment a truck arrived
--     trip_duration_minutes a journey that never happened (avg 937 min,
--                           max 9 457 min = 6.6 days)
--     avg_speed_kmph        a speed for that non-journey, wherever trip_km
--                           happened to be present
--     eta_met = 1           an on-time delivery for a truck that never ran,
--                           because a closure minutes after booking beats any
--                           long-haul ETA
--
--   The ingestion code is fixed (backend/app/services/tta_ingestion.py,
--   backend/app/services/data_migration.py, migrations/migrate_data.py,
--   migrations/fast_migrate.py) so new rows are correct. This repairs the rows
--   already stored.
--
--   NULL, not 0. `AVG()` and `COUNT(<col>)` both skip NULL, so an unknown trip
--   drops out of every average and every rate. A 0 would be averaged in and
--   would read as "instant trip" / "late delivery".
--
-- THIS SCRIPT IS LOSSLESS
--   Step 1 moves the closing stamp into its own `trip_closed_at` column BEFORE
--   step 3 clears `trip_end`, so the instant survives on every deployment —
--   including CSV-loaded ones with no `tta_trips` rows to fall back on. The
--   reason text was already safe on `trips.trip_close_remark` (served as
--   trip_closed_reason on /trips), and `eta_data_status` already flags these
--   rows as 'eta_data_unavailable'.
--   Re-running is safe: step 1 only fills a trip_closed_at that is still NULL,
--   and step 3 clears columns that are already NULL.
--
-- DEPLOY ORDER
--   1. Deploy the code and start the app. Startup adds the prerequisite
--      columns (AUTO_MIGRATE=1); confirm trips.trip_closed_at exists before
--      continuing.
--   2. Run this script top to bottom (it is one transaction).
--   3. Rebuild the summary tables — driver_summary / route_summary /
--      vehicle_summary / daily_fleet_stats cache the old figures and will NOT
--      self-correct:
--          Docker/production:  POST /api/v1/migrate/refresh-summaries
--          Source checkout:    python scripts/refresh_summaries.py
--      Use the endpoint in a container: the image ships backend/, config/ and
--      migrations/ only — scripts/ is not present.
--   4. Retrain the affected models: eta_predictor and route_optimizer used
--      trip_duration_minutes as a training label and have been learning
--      invented journeys; driver_scorer, driver_recommender, sla_predictor and
--      fatigue_predictor read the corrected rates.
--          POST /ml/train-all      (or /ml/train/<model_name> individually)
--   Running this WITHOUT step 3 leaves the summary tables on the old numbers.
--
-- EXPECTED EFFECT (local dataset, 1 845 trips — verify against your own)
--   trips with no arrival ................................. 410
--   closing stamps preserved into trip_closed_at .......... 398
--   fabricated trip_duration_minutes cleared .............. 398
--   phantom eta_met = 1 cleared ........................... 360
--   reported OTD ................................ 93.28%  ->  94.84%
--   The new OTD matches the TTA dashboard exactly (1 361 "On Time Delivery"
--   / 1 435 trips with a delivery status).
-- ---------------------------------------------------------------------------

-- PREREQUISITE: trips.trip_closed_at must exist. The backend adds it at boot
-- (migrations/add_trip_closed_at.sql, applied by core/bootstrap.py), so after
-- deploying and starting the app it is already there. To add it by hand:
--     ALTER TABLE trips ADD COLUMN trip_closed_at DATETIME NULL AFTER ata_out;
-- Kept out of the transaction below because MySQL commits DDL implicitly,
-- which would silently break the preserve-then-clear atomicity.

START TRANSACTION;

-- 1. PRESERVE FIRST. Move the closing stamp out of trip_end before anything
--    clears it. For rows with no arrival, trip_end holds the closure and
--    nothing else does.
UPDATE trips
   SET trip_closed_at = trip_end
 WHERE ata_in IS NULL
   AND trip_end IS NOT NULL
   AND trip_closed_at IS NULL;

-- 2. Verify the preservation before the destructive step. MUST return 0.
--    If this is non-zero, ROLLBACK — a closing stamp would be lost.
SELECT COUNT(*) AS unpreserved_close_stamps
FROM trips
WHERE ata_in IS NULL
  AND trip_end IS NOT NULL
  AND trip_closed_at IS NULL;

-- 3. Now the repair. Every derived column, one predicate: no arrival, no journey.
UPDATE trips
   SET trip_end              = NULL,
       trip_duration_minutes = NULL,
       avg_speed_kmph        = NULL,
       eta_met               = NULL,
       eta_delay_minutes     = NULL
 WHERE ata_in IS NULL;

-- 4. After: every derived column must be empty for these rows — all five,
--    including eta_delay_minutes, which still feeds AVG(t.eta_delay_minutes)
--    in driver_summary and the fatigue features.
SELECT SUM(trip_end IS NOT NULL)              AS end_left,
       SUM(trip_duration_minutes IS NOT NULL) AS duration_left,
       SUM(avg_speed_kmph IS NOT NULL)        AS speed_left,
       SUM(eta_met IS NOT NULL)               AS eta_met_left,
       SUM(eta_delay_minutes IS NOT NULL)     AS eta_delay_left,
       SUM(trip_closed_at IS NOT NULL)        AS closures_kept
FROM trips
WHERE ata_in IS NULL;

COMMIT;

-- 5. Corrected figures, and the independent TTA figure they should match.
SELECT ROUND(SUM(eta_met = 1) / NULLIF(COUNT(eta_met), 0) * 100, 2) AS otd_after,
       ROUND(AVG(trip_duration_minutes), 1)                         AS avg_duration_after
FROM trips;

SELECT ROUND(SUM(m.s_delivery_status = 'On Time Delivery')
             / NULLIF(COUNT(m.s_delivery_status), 0) * 100, 2)      AS otd_tta_reference
FROM tta_trip_metrics m;
