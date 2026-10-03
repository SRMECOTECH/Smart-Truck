-- ============================================================
-- WIDEN s_role TO MATCH THE PURPOSE VOCABULARY
--
-- ADR: docs/superpowers/decisions/2026-09-05-geofence-model.md
--
-- WHY
-- ---
-- s_role is VARCHAR(12) in three tables. geofence_purpose_types.s_purpose --
-- the vocabulary those roles are supposed to draw from -- is VARCHAR(32), and
-- it already contains values that do not fit:
--
--   LOADING_PLANT   13 characters
--   WEIGHBRIDGE     11, fits, but only just
--
-- Under STRICT_TRANS_TABLES a 13-character role raises error 1406 and the
-- INSERT fails. Without strict mode it TRUNCATES, which is worse: a visit row
-- silently recorded against role 'LOADING_PLAN' matches nothing downstream and
-- reads as a typo rather than a data-loss event.
--
-- This is purely a widening. No value changes, no key changes, nothing is
-- dropped. Swapping uq_fence from (i_cnr_id, s_node_key, s_role) to
-- (i_cnr_id, s_node_key) is phase 1b and is deliberately NOT here -- it
-- collides on JAMSHEDPUR (fences 114 and 115) and changes published numbers,
-- which is a business decision and not a migration.
--
-- gps_facility_anchors.s_role is included because derive_from_anchors feeds it
-- straight into upsert_fence, so a value that fits one table and not the other
-- would fail halfway through a derive.
--
--
-- NO SEMICOLONS INSIDE STRING LITERALS
-- ------------------------------------
-- bootstrap._split_statements splits on the semicolon character (bootstrap.py:62)
-- after dropping full-line comments. A semicolon inside a quoted string splits
-- the statement in half and the boot fails with a 1064. There are no string
-- literals in this file at all.
--
--
-- IDEMPOTENCE
-- -----------
-- Applied at boot on every start. ALTER ... MODIFY is naturally repeatable:
-- widening a column that is already VARCHAR(32) is a no-op that succeeds, so
-- no information_schema guard is needed here.
-- ============================================================

ALTER TABLE geofences
    MODIFY s_role VARCHAR(32) NOT NULL;

ALTER TABLE tta_trip_fence_visits
    MODIFY s_role VARCHAR(32) NOT NULL;

ALTER TABLE gps_facility_anchors
    MODIFY s_role VARCHAR(32) NOT NULL;
