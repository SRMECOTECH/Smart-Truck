-- ============================================================================
--  Smart-Truck :: SQL & Dimensional-Modeling Exercises
--  Companion to learning/LEARNING_GUIDE.md  (Section 4)
-- ============================================================================
--
--  HOW TO RUN
--    mysql -u root -p smart_truck < learning/sql_exercises.sql        # all at once
--    -- or paste one block at a time into MySQL Workbench / DBeaver / `mysql` shell
--    -- (recommended while learning — read the comment, predict the result, then run)
--
--  These queries are READ-ONLY (SELECT). None modify data.
--  Column names are taken from migrations/schema.sql — the real tables.
--
--  Every block has:  the CONCEPT it teaches  ▸  the QUERY  ▸  a "TRY" tweak.
-- ============================================================================

USE smart_truck;


-- ============================================================================
-- PART A · SEE THE STAR SCHEMA
--   Fact table (trips) links to dimension tables (drivers, locations...) by ID.
--   The whole point of dimensional modeling: store each noun ONCE.
-- ============================================================================

-- A1 · How big is each table? (facts are huge; dimensions are small — that's the design)
--   CONCEPT: fact vs dimension = event rows vs deduplicated lookups.
SELECT 'trips'      AS tbl, COUNT(*) AS rows_ FROM trips
UNION ALL SELECT 'drivers',   COUNT(*) FROM drivers
UNION ALL SELECT 'vehicles',  COUNT(*) FROM vehicles
UNION ALL SELECT 'locations', COUNT(*) FROM locations
ORDER BY rows_ DESC;
--   TRY: notice trips >> drivers > vehicles > locations. Why store the driver NAME
--        on every trip row when you can store driver_id and join? (space + updates)


-- A2 · The JOIN that reassembles a readable trip from IDs.
--   CONCEPT: a fact row is skeletal (IDs only); dimensions add human-readable context.
SELECT  t.id,
        d.name              AS driver,
        o.name              AS origin,
        dst.name            AS destination,
        t.trip_start,
        t.trip_duration_minutes,
        t.eta_met
FROM        trips     t
LEFT JOIN   drivers   d   ON d.id  = t.driver_id
LEFT JOIN   locations o   ON o.id  = t.origin_id
LEFT JOIN   locations dst ON dst.id = t.destination_id
WHERE   t.trip_start IS NOT NULL
LIMIT 10;
--   TRY: remove a LEFT (make it JOIN). Rows with NULL driver_id vanish — LEFT JOIN
--        keeps them. Knowing when to use LEFT vs INNER is a core SQL judgment call.


-- ============================================================================
-- PART B · AGGREGATION — turning 7.4M rows into a few insights
--   GROUP BY is the workhorse of analytics. This is what builds summary tables.
-- ============================================================================

-- B1 · Busiest routes (this is essentially how route_summary is BUILT).
--   CONCEPT: GROUP BY + aggregate functions = the core of every dashboard KPI.
SELECT  o.name                          AS origin,
        dst.name                        AS destination,
        COUNT(*)                        AS trip_count,
        ROUND(AVG(t.trip_duration_minutes), 1) AS avg_duration_min,
        ROUND(AVG(t.avg_speed_kmph), 1)        AS avg_speed,
        ROUND(100 * AVG(t.eta_met), 1)         AS eta_success_pct   -- AVG of 0/1 = a rate!
FROM        trips     t
JOIN        locations o   ON o.id  = t.origin_id
JOIN        locations dst ON dst.id = t.destination_id
WHERE   t.trip_duration_minutes IS NOT NULL
GROUP BY    o.name, dst.name
HAVING      trip_count >= 20          -- ignore rare routes (HAVING filters AFTER grouping)
ORDER BY    trip_count DESC
LIMIT 15;
--   CONCEPT SPOTLIGHT: `AVG(eta_met)` where eta_met is 0/1 gives the on-time RATE.
--        Encoding a boolean as 0/1 so AVG() becomes a percentage is a classic trick.
--   TRY: change HAVING to `AVG(t.eta_met) < 0.5` to find chronically-late routes.


-- B2 · WHERE vs HAVING — a distinction people get wrong for years.
--   CONCEPT: WHERE filters ROWS (before grouping). HAVING filters GROUPS (after).
SELECT  d.name AS driver, COUNT(*) AS trips, ROUND(AVG(t.avg_speed_kmph),1) AS avg_speed
FROM        trips   t
JOIN        drivers d ON d.id = t.driver_id
WHERE   t.avg_speed_kmph > 0            -- ROW filter: drop bad/zero-speed rows first
GROUP BY    d.name
HAVING  trips >= 50                     -- GROUP filter: only experienced drivers
ORDER BY    avg_speed DESC
LIMIT 15;
--   TRY: move `trips >= 50` into WHERE — it errors, because `trips` doesn't exist yet
--        at WHERE-time. That error IS the lesson.


-- ============================================================================
-- PART C · COMPARE YOUR QUERY TO THE PRE-COMPUTED SUMMARY
--   The summary tables are B1/B2 frozen to disk. This is "materialization".
-- ============================================================================

-- C1 · Read the pre-aggregated route_summary directly (what the app/ML actually query).
--   CONCEPT: compute-once, read-many. The dashboard reads THIS, not a live 7.4M scan.
SELECT  origin, destination, trip_count, avg_duration_min, avg_speed_kmph, eta_success_rate
FROM    route_summary
ORDER BY trip_count DESC
LIMIT 15;
--   TRY: compare these numbers to your B1 output for the same route. They should match
--        (summaries are B1, pre-run by the ETL). If they DON'T, the summary is stale —
--        that staleness problem is exactly why orchestration tools (Airflow/dbt) exist.


-- C2 · The time-pattern table — same route, sliced by hour & weekday.
--   CONCEPT: a finer-grained summary. This feeds the ETA model's time features.
SELECT  origin, destination, hour_of_day, day_of_week,
        trip_count, avg_duration, eta_success_rate
FROM    route_time_patterns
WHERE   trip_count >= 5
ORDER BY trip_count DESC
LIMIT 20;
--   TRY: pick one busy route and ORDER BY hour_of_day. Do afternoon departures run
--        slower than dawn ones? That variation is why "time of day" is a model feature.


-- ============================================================================
-- PART D · DATA QUALITY — real data is dirty. Learn to find the dirt.
--   Every serious pipeline starts with profiling. You cannot trust what you
--   haven't checked.
-- ============================================================================

-- D1 · Null & sanity audit on the trips fact table.
--   CONCEPT: null-rate profiling tells you which columns you can rely on.
SELECT  COUNT(*)                                            AS total_trips,
        SUM(trip_start IS NULL)                             AS null_start,
        SUM(trip_duration_minutes IS NULL)                 AS null_duration,
        SUM(trip_duration_minutes < 0)                     AS negative_duration,   -- impossible!
        SUM(trip_duration_minutes > 20000)                 AS absurd_duration,     -- > ~14 days
        SUM(eta_data_status <> 'available')                AS eta_unavailable
FROM    trips;
--   TRY: any negative_duration rows? A trip that "ends before it starts" means a bad
--        timestamp upstream. Deciding whether to drop, cap, or flag these IS data
--        engineering. (The GPS engine's GAP_CAP_MIN is the same idea, applied to gaps.)


-- D2 · Distribution check — are speeds physically plausible?
--   CONCEPT: bucketing (a histogram in SQL) reveals outliers a single AVG() hides.
SELECT  CASE
          WHEN avg_speed_kmph = 0            THEN '0 (stationary/bad)'
          WHEN avg_speed_kmph < 20           THEN '1-19'
          WHEN avg_speed_kmph < 40           THEN '20-39'
          WHEN avg_speed_kmph < 60           THEN '40-59'
          WHEN avg_speed_kmph < 80           THEN '60-79'
          ELSE '80+ (suspicious for trucks)'
        END                                  AS speed_band,
        COUNT(*)                             AS trips
FROM    trips
WHERE   avg_speed_kmph IS NOT NULL
GROUP BY speed_band
ORDER BY MIN(avg_speed_kmph);
--   TRY: an 80+ km/h AVG over a whole truck trip is physically odd — likely a bad
--        distance or duration. This is how you catch feature bugs BEFORE they poison a model.


-- ============================================================================
-- PART E · CHALLENGE QUERIES (write these yourself)
-- ============================================================================
--
--  E1. Find the driver with the best eta_success_rate among drivers with >= 100 trips.
--      (Use driver_summary — it already has eta_success_rate. One SELECT, ORDER BY, LIMIT.)
--
--  E2. For ONE busy route, does departure hour correlate with ETA success?
--      (route_time_patterns, WHERE origin/destination fixed, ORDER BY hour_of_day.)
--
--  E3. CONFOUNDER CHECK (ties to notebook Section 5):
--      Rank drivers by eta_success_rate. Now JOIN to see how many DISTINCT routes each
--      runs. Do the "best" drivers just happen to run short/easy routes? Controlling for
--      route is the difference between a fair score and an unfair one.
--
--  E4. Rebuild route_summary yourself from `trips` (your B1 query) and diff a few routes
--      against the stored table. If they differ, the summary is stale — write down what
--      job SHOULD refresh it and how often. That's you thinking like a data engineer.
--
--  Stuck? The exact aggregation logic lives in the ETL (README "PASS 3") and the feature
--  fetchers in ml_service/app/features/feature_engineering.py.
-- ============================================================================
