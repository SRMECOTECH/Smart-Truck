-- Plant-delay analysis + LLM insight cache
-- --------------------------------------------------------------------------
-- Persists the GPS-reconstructed in-plant delay bundle and its gpt-4.1
-- insight so /api/v1/tta/trips/{trip_no}/plant-delay can serve a stored
-- result instead of re-calling the LLM on every request.
--
-- Applied idempotently on each boot by backend/app/core/bootstrap.py, and
-- also lazily ensured by backend/app/services/tta_plant_delay_cache.py — so
-- it self-creates in production without any manual SQL step.
--
-- Cache key = (trip, radius_km, benchmark_min): the two params that change
-- the analysis. s_gps_sig (ping count + last ping ts) invalidates the row
-- automatically if new GPS lands for the trip.

CREATE TABLE IF NOT EXISTS tta_plant_delay_cache (
    i_trip_no        BIGINT       NOT NULL,
    d_radius_km      DECIMAL(6,2) NOT NULL DEFAULT 25.00,
    i_benchmark_min  INT          NOT NULL DEFAULT 240,
    s_gps_sig        VARCHAR(64)  NULL,
    j_analysis       JSON         NOT NULL,
    j_insight        JSON         NULL,
    s_insight_source VARCHAR(30)  NULL,
    s_model          VARCHAR(80)  NULL,
    dt_created       TIMESTAMP    DEFAULT CURRENT_TIMESTAMP,
    dt_updated       TIMESTAMP    DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
    PRIMARY KEY (i_trip_no, d_radius_km, i_benchmark_min)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
