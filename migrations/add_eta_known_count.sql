-- ============================================================
-- driver_summary.eta_known_count — the denominator of eta_success_rate.
--
-- eta_success_rate is SUM(eta_met=1) / COUNT(eta_met): it covers only trips
-- with a KNOWN outcome, while total_trips counts every trip including those
-- that never arrived. Reporting "10 trips · 100% ETA rate" when the rate
-- actually covers 2 of those 10 is misleading, and nothing in the row let a
-- consumer tell the difference. This column closes that gap.
--
-- Fresh installs get it from schema.sql; this ALTER adds it to existing
-- databases. The bootstrap applier tolerates "duplicate column" (1060), so
-- re-running is a no-op. Values are populated by the next summary refresh
-- (scripts/refresh_summaries.py); until then it reads 0.
-- ============================================================

ALTER TABLE driver_summary
    ADD COLUMN eta_known_count INT NULL AFTER eta_met_count;
