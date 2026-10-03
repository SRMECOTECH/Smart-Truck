# Council transcript — geofence schema split

**Date:** 2026-09-05
**Question:** should the single `geofences` table be split into (1) metadata + purpose + mode and (2) the actual geometry points?
**Protocol:** four independent adversarial agents, one claim each, instructed to REFUTE and to default to REFUTED / INSUFFICIENT EVIDENCE. All four returned **REFUTED**.

Verbatim agent output follows. Measurements were taken against local MySQL 8.0.45 on the live `smart_truck` database; agents were instructed not to modify any row.

---

## Claim 1 — "Splitting geometry into a vertices table would break or badly degrade the ping-classification hot path"

**VERDICT: REFUTED**

- **The polygon is never the bottleneck; the bbox prefilter is.** Measured on trip 29207225 / fence 112 (JAIPUR), 3,997 pings, MySQL 8.0.45: stored `g_boundary` + bbox = **0.435 s**; stored `g_boundary` with the bbox removed = **3.264 s**; a vertices child table reassembled once per query + the same bbox = **0.415 s** (0 inside-flag disagreements across all 3,997 pings). Reassembly is a materialised derived table, proven by the no-bbox pair (3.289 s vertices vs 3.264 s stored — +0.8%, not the +8 s that per-row rebuild would cost). The claimed degradation does not exist.

- **Q1 — the test is pure set-based SQL, one pass, no Python geometry.** `backend/app/services/geofence.py:239-256`: a single `SELECT … ST_Contains(f.g_boundary, {pt}) … ST_Distance({pt}, f.g_boundary) … WHERE g.i_trip_no = %s ORDER BY g.dt_message`, with `{pt}` = `PING_POINT_SQL` at `geofence.py:145`. `detect_visits` (`geofence.py:264`) then runs in Python over already-fetched rows. Called at most twice per trip (`geofence.py:598-606`, one scan per *distinct* fence), so a vertices design needs ≤2 reassemblies per trip — isolated cost **0.002 s** for a 33-point ring (vs 0.001 s to read the stored polygon).

- **Q3 — the SPATIAL INDEX is dead weight for this workload.** `SHOW INDEX` confirms `idx_fence_boundary` exists (Index_type SPATIAL, Sub_part 32), but `EXPLAIN` on all three spatial call sites (`geofence.py:239`, `geofence_import.py:508`, `geofence_import.py:530`) resolves `geofences` as **`type: const, key: PRIMARY`** — the index is never consulted. It *is* usable, but only for the shape no code writes (`WHERE ST_Contains(g_boundary, POINT)` → `key: idx_fence_boundary`). Confirmed on this server: `POLYGON NULL … SPATIAL INDEX` → **ERROR 1252 "All parts of a SPATIAL index must be NOT NULL"**. So the `NOT NULL` justification at `schema_geofence.sql:68-73` rests on an index the hot path never uses.

- **Q4 — the compiled-artifact design already exists in this schema and would make the objection moot.** All **65 of 65** fences are `s_fence_kind='circle'`: the authoring truth is `d_centre_lat/long + i_radius_m` (`schema_geofence.sql:97-99`) and `g_boundary` is the ST_Buffer output compiled at write time (`geofence.py:130`, `geofence_import.py:196-229`). A vertex child table is the identical pattern for polygon fences — detector unchanged, hot path untouched, zero rows to reassemble at read. There are currently **zero** polygon-kind fences, so nothing in production would even be normalised on day one.

- **Real hazard the claim missed: `GROUP_CONCAT` truncates silently.** `@@group_concat_max_len = 1024`, and **all 65** current rings serialise to 1201-1225 chars — every one would be cut. Demonstrated on a 200-vertex ring: warning 1260 "Row 40 was cut by GROUP_CONCAT()", then `ST_GeomFromText` → **ERROR 3037 "Invalid GIS data"**. Raising it to 1 MB fixes it (`ST_IsValid` = 1). If reassembly is ever done at read time it must set the session var; the compiled-artifact design (Q4) avoids the question.

- **Secondary: fixed-scale DECIMAL vertices do not round-trip ST_Buffer.** Buffer emits 15 decimal digits (`22.803252118585664`); `DECIMAL(10,8)/(11,8)` — the precision the bbox columns already use — rounds to `22.80325212` (~1 mm). Harmless for a 300 m fence (38 of 65 fences), but means a vertices table is not a byte-exact substitute for a buffered circle.

Scale context, since the schema comments overstate it: 2,427,557 pings over 3,551 trips = **mean 684 pings/trip** (max 28,435), against the "~2000 pings per trip, ~3000 trips a day" in `geofence.py:139-141` / `schema_geofence.sql:47` — recent days show 489-639 trips.

---

## Claim 2 — "The existing single-table design already supports everything a two-table split would buy"

**VERDICT: REFUTED — but narrowly, and the split is not the fix**

Live DB confirms the premise: 65 fences, all `s_source='derived'`, all `s_fence_kind='circle'`, all 33-vertex `ST_Buffer` polygons, all `i_cnr_id=0`, zero interior rings, `i_node_no` populated 0/65, zero rows with `s_role='both'`. No polygon has ever been authored, so every expressiveness argument is currently hypothetical. Two measured counterexamples still break the universal claim.

- **MULTIPOLYGON is genuinely impossible today.** `g_boundary POLYGON NOT NULL SRID 4326` (`migrations/schema_geofence.sql:95`) — measured: inserting a MULTIPOLYGON fails with MySQL 1416. Worse, the importer advertises it (`geofence_import.py:294` accepts `"MultiPolygon"`) then keeps only the first polygon (`geofence_import.py:84-88`). Reproduced: 2 yards in, 1 yard out, no error, no warning. A plant with two disjoint yards silently loses one. The split would close this; the current single table cannot.

- **'LOADING PLANT' does not physically fit.** `s_role VARCHAR(12)` (`schema_geofence.sql:92`) — measured error 1406 under `STRICT_TRANS_TABLES` for any 13-char value; `CAST('LOADING PLANT' AS CHAR(12))` = `'LOADING PLAN'`. The vocabulary is hard-gated in four more places: `geofence_import.py:43`, `backend/app/schemas/geofence.py:13`, `backend/app/api/geofences.py:71`, and `resolve_fence`'s early return `role not in ("origin","destination")` at `geofence.py:189`. Split would close it — but note the deeper blocker: trips carry only `s_org_node_name`/`s_dest_node_name`, so a LOADING PLANT purpose has no trip column to resolve against. **The split gives you the word, not the metric.**

- **Neither gap requires two tables.** Both close with one ALTER over 65 rows: `MODIFY g_boundary MULTIPOLYGON NOT NULL SRID 4326` + `MODIFY s_role VARCHAR(32)`. Verified on this server: a MULTIPOLYGON column takes a SPATIAL INDEX, and `ST_Contains`/`ST_Distance`/`ST_NumGeometries` all work on it.

- **Holes already work — the claim is right here.** Measured: a POLYGON with an interior ring stores fine, `ST_NumInteriorRings=1`, `ST_IsValid=1`, and `ST_Contains` correctly returns 0 inside the hole. The donut failure is pure authoring code: `wkt_polygon` hardcodes `POLYGON(({}))` (`geofence.py:~118`), `_ring_from_geojson` drops `coords[1]` (`geofence_import.py:86-88`), `_parse_wkt_ring` crashes on multi-ring WKT (`geofence_import.py:354`, reproduced: `ValueError: could not convert string to float: '86.10)'`). No schema change of any shape needed.

- **Versioning is not bought by the split as proposed.** `upsert_fence` UPDATEs `g_boundary` in place (`geofence_import.py:207-217`); no history table exists (measured: only `geofences`, `tta_trip_fence_visits`, `tta_trip_fence_metrics` among 40 tables). The proposal has no valid_from/valid_to, so metadata+points would DELETE and re-INSERT points and lose exactly the same history. Currently 3,870 metrics rows are already unreproducible once pings purge.

- **Per-vertex provenance is unrecordable regardless of table shape.** No user, auth, or audit table exists (measured: 0 of 40), and `ConsignorScope` comes from a query param, not an identity (`backend/app/core/consignor.py:86-93`). There is no actor to attribute a moved vertex to. Multi-purpose sites also already have a mechanism — `s_role='both'`, with `resolve_fence` preferring the exact role over it (`geofence.py:184-201`) — it is simply unexercised: 0 rows use it, and JAMSHEDPUR sits as two derived rows with disagreeing geometry (300 m destination vs 1790 m origin, centres ~1.1 km apart).

---

## Claim 3 — "The real limitation is the purpose vocabulary, not geometry storage"

**VERDICT: REFUTED**

The vocabulary half is real, but "fixing the vocabulary is what actually unblocks the need" is false, and "geometry restructuring is incidental" is contradicted by live data.

- **A third purpose is invisible to every consumer, no matter what string you store.** `geofence.py:189` hard-returns `None` unless the caller asks for exactly `"origin"` or `"destination"`, and the query at `geofence.py:198` only matches `s_role IN (%s, 'both')`. The scan loop is a literal 2-tuple: `for fence, role in ((o_fence, "origin"), (d_fence, "destination"))` — `geofence.py:603`. Fence validation maps only two roles onto trip columns (`geofence_import.py:481-483`). A `LOADING PLANT` row would sit in the table doing nothing.

- **The metric schema is a hardcoded two-slot world.** `schema_geofence.sql:201-202` gives exactly `i_origin_fence_id` / `i_dest_fence_id`, and every derived column is named per side (`dt_origin_exit`, `dt_dest_entry`, `i_line_haul_min` = origin-exit → dest-entry, lines 204-224). A third purpose has nowhere to write a result, no status value, no KPI.

- **'LOADING PLANT' does not fit, and fails loudly.** `s_role VARCHAR(12)` (`schema_geofence.sql:92`); the string is 13 chars. Measured on the live server (`sql_mode` includes `STRICT_TRANS_TABLES`): `INSERT` → `(1406, "Data too long for column 's_role'")`. Also pinned in `backend/app/schemas/geofence.py:13` (`Literal`), `backend/app/api/geofences.py:71` (regex), `geofence_import.py:43` (`VALID_ROLES`), `geofence_import.py:141` (forced lowercase, so `ORIGIN`/`DESTINATION` are normalised away).

- **`uq_fence` welds role into the geometry row's identity — this is the refutation of "geometry is incidental."** `schema_geofence.sql:120` keys on `(i_cnr_id, s_node_key, s_role)`, and `g_boundary POLYGON NOT NULL` lives in that same row (line 95). Live data proves the consequence: **JAMSHEDPUR already has two rows with two different geometries** — fence 114 `destination`, r=300 m, centre 22.7736/86.2168; fence 115 `origin`, r=1790 m, centre 22.7835/86.2142. N purposes for one site means N independently-maintained polygons that can silently diverge.

- **Purpose and trip-role are genuinely different things, and the code already knows it.** `tta_trip_fence_visits.s_role` is documented as "role this fence played on THIS trip" (`schema_geofence.sql:143`) and is *computed at derive time* — `geofence.py:644` assigns `"both"` only when the origin and destination fences resolve to the same id. That value is never stored on the fence. So `geofences.s_role` is not a purpose label at all; it is a match-eligibility filter.

- **Repurposing `s_role` in place causes a silent metric regression, not an error.** `tta_plant_delay.py:180` resolves the origin fence by role. Relabel Jamshedpur's origin fence as a purpose and `resolve_fence` returns `None`, the module falls back to the 25 km radius guess, and the only trace is the prose in `tta_plant_delay.py:342-345`. Numbers change; nothing fails.

---

## Claim 4 — "A vertices table as source of truth with `g_boundary` as a compiled artifact is safe and adds no correctness risk"

**VERDICT: REFUTED**

The compile step itself is fine — `upsert_fence` is the sole writer of `g_boundary` (`geofence_import.py:210`, `:223`) and it gates on `ST_IsValid` before writing (`:181-201`). What is not fine is "no new correctness risk": making vertices rows creates an ordering/cardinality error class the current design cannot have.

- **Vertex order is a silent wrong answer that `ST_IsValid` provably cannot catch.** Measured with a concave 5-vertex ring: intended order → `valid=1, area=13,645,030 m²`; two mid-ring vertices swapped → `valid=1, area=13,644,155 m²` (0.006% apart, so an area check will not catch it either) — but a probe point flips `ST_Contains 0 → 1`. Today an ordered ring can only arrive as one atomic WKT string; a child table makes `ORDER BY seq` the thing that decides the shape. *Mitigation: `UNIQUE(fence_id, seq)` NOT NULL, and the recompile must diff the new polygon against the old (`ST_SymDifference` area, or containment over that fence's recent pings) and refuse an unrequested shape change.*

- **Deleting one vertex halves the fence with no error at all.** Square = `18,192,206 m²`; drop one child row = `9,094,277 m²`, still `ST_IsValid=1`. MySQL *does* reject an unclosed ring (`ERROR 3037`, verified for 3- and 4-point open rings) — but `wkt_polygon` auto-closes (`geofence.py:112-118`, mirrored at `geofence_import.py:99`), converting that hard error into a silent reshape. *Mitigation: enforce a minimum vertex count; require the caller to send the whole ring; do not auto-close a ring that came out of a child table.*

- **Nothing can tell you the compiled artifact is stale, and 59 rows already are.** `geofences.dt_modified` is only ever SELECTed for display (`api/geofences.py:106`, `:150`) — never compared to `tta_trip_fence_metrics.dt_computed`. A join found **59 metric rows whose cited fence was modified after the metric was computed**, in a population where all 65 fences were created inside one hour. There are **zero triggers** in the schema. *Mitigation: a monotonic `i_boundary_version` on `geofences`, stamped onto every metrics/visit row, plus a health check counting rows whose stamped version ≠ current.*

- **A re-author is unrepairable for any trip past retention.** `POST /geofences/recompute?force=true` is the only repair and only touches trips that still have pings; **494 metric rows have zero surviving GPS** and can never be recomputed. Nothing calls recompute on upsert — `upsert_fence` just returns a `"next": .../validate` hint. *Mitigation: fences must be append-only versions; a corrected boundary becomes a new `i_fence_id` and old metrics stay honestly attributed to the boundary that produced them.*

- **The "no FK so history survives a re-author" promise (`schema_geofence.sql:133-137`) is already broken by `_persist`.** `geofence.py:505` does an unconditional `DELETE FROM tta_trip_fence_visits WHERE i_trip_no = %s` before re-inserting only the fences resolved in *this* pass. A recompute after a boundary correction — or after the origin fence was deactivated, so `resolve_fence` returns None — permanently erases that fence's crossing history for the trip. The `STATUS_KEPT` guard (`geofence.py:580-612`) only fires when the pass measured *nothing*. *Mitigation: scope the delete to `(i_trip_no, i_fence_id)` actually rescanned.*

- **Winding is a non-issue; circles are the awkward case.** Measured on 8.0.45: CW and CCW rings give identical `ST_Area` and `ST_Contains`, even for a 40°×40° box — MySQL takes the smaller-area interpretation, so orientation carries no information. A bowtie is caught (`ST_IsValid=0`) though `ST_IsSimple` misleadingly returns 1 and `ST_Contains` still answers. `ST_Buffer` emits exactly **33 points regardless of radius** (300 m → 25 km), a 32-gon inscribing the true circle by ~0.6% area. All 65 live fences are derived circles. Storing those as 65×33 = 2,145 synthesised vertex rows makes the points table itself a compiled artifact of (centre, radius) — a third derivation stage. *Mitigation: keep circles as centre+radius on the parent; never let a circle's vertices become editable rows.*

- **`g_boundary POLYGON NOT NULL` + `SPATIAL INDEX` leaves no way to stage an edit.** MySQL refuses a spatial index on a nullable column, so a parent row cannot exist before ≥3 vertices do, there is no `b_draft` flag, and `idx_fence_lookup` filters only on `b_active=1`. A point-by-point edit is live to the scheduler-driven sync the entire time it is in progress. *Mitigation: author into a draft version and flip `b_active` atomically.*

Minor: the bbox prefilter is itself a lossy second artifact — stored at `DECIMAL(10,8)`/`(11,8)`, it is already **tighter than its own polygon on 54 of 65 fences**, worst case 0.56 mm. Harmless today (the distance branch is padded by 250 m), but the containment branch at `geofence.py:242-247` is unpadded and its stated invariant "a ping outside the box cannot be inside the polygon" is technically already false.

---

## What the council changed

1. Performance is **not** an argument against splitting. Measured, not assumed.
2. The real defect is `uq_fence (i_cnr_id, s_node_key, s_role)` — role is part of the fence's identity, so one site with N purposes becomes N divergent geometries. JAMSHEDPUR is already in that state.
3. `geofences.s_role` conflates *fence purpose* with *per-trip role*; the code already models the second one separately on `tta_trip_fence_visits`.
4. Vertices-as-source-of-truth is safe **only** with: unique ordered seq, a shape-diff gate on recompile, boundary versioning stamped onto derived rows, and circles kept as centre+radius.
5. Two live bugs surfaced independently of the decision: `_persist`'s unconditional visit DELETE (`geofence.py:505`), and 59 metrics rows already stale against their fence.
