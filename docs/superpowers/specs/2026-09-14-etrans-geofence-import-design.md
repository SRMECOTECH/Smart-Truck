# eTrans geofence master: import, normalise, index

**Date:** 2026-09-14
**Status:** Proposed. Nothing built yet.
**Builds on:** [ADR 2026-09-05 geofence model](../decisions/2026-09-05-geofence-model.md) phases 1b, 2 and 3. This spec is what those phases look like once the source is eTrans instead of hand-authored GeoJSON.

## 1. What eTrans sends

Two tables, seen in their DB.

Site master, one row per fence:

```
i_site_id     int       eTrans fence id
i_entity_id   int       eTrans entity (consignor / transporter namespace; 540 = TATA STEEL-JSR)
s_site_name   varchar   free text, often with a 10-digit code suffix: "BMW INDUSTRIES LTD_0000600272"
s_type        varchar   HOME SITE | CLIENT SITE | OTHER SITE | LOAD SITE | ROUTE SITE | ORIGIN SITE | TAL_SITE ...
i_max_speed   int       speed limit inside the fence, km/h (confirmed). 60 on every row seen
i_tolerance   int       0 on every row seen. Ignored for now (eTrans, 2026-09-14)
c_is_active   char(1)   Y / N
dt_created, s_created_by, dt_modified, s_modified_by
```

Site points, one row per vertex:

```
i_site_id, i_seq, i_lat, i_long, c_is_active, dt_created, s_created_by, dt_modified, s_modified_by
```

Things about this shape that matter for the import:

- **The ring is stored open.** Site 1443 has 11 vertices and vertex 11 is not vertex 1. We close it.
- **Vertex order is `i_seq` and nothing else.** Swap two vertices of a concave ring and the polygon is still valid but a probe point flips inside/outside (ADR guardrails). There is no second source to check order against.
- **`c_is_active` is on vertices too.** Unknown whether `N` means "this vertex was deleted" or "this is an old version of the vertex". The two need opposite handling.
- **`i_lat` / `i_long` are decimals with 8 places** despite the `i_` prefix. They must never go through float on the way in: DECIMAL(10,8) / DECIMAL(11,8), same as `geofences` today.
- **Names repeat across ids and entities.** `TATA STEEL JAMSHEDPUR` is sites 1443 (entity 19928, OTHER SITE), 5447 (entity 2790, CLIENT SITE) and 5524 (entity 31031, spelled `TATA STEEL, JAMSHEDPUR`). `TWS-JAMSHEDPUR` is 4270, 7043, 7168. Under entity 540 the `get_geofence_list` MCP tool also returns a separate `JAMSHEDPUR` HOME SITE, id 1652. The name is not an identity. `i_site_id` is.
- **`s_type` is an open vocabulary.** The screenshot shows three values; the first page of `get_geofence_list` (63 rows) shows seven. Hard-coding a list will drop sites.
- **The `dt_*` columns in the screenshot show only `mm:ss.f`.** That is Excel formatting. Get the real values and the timezone from eTrans before trusting them for change detection.
- **The site list endpoint has no vertices.** `get_geofence_list` returns `site_id, site_name, type` only (`eTrans-Chatbot-Dev/back-end/tests/intent/fixtures/mcp/get_geofence_list.json`). Vertices need either a DB export or an endpoint that does not exist yet.

## 2. How it lands in our model

### 2.1 Staging, verbatim

```sql
CREATE TABLE etrans_site_raw (
    i_site_id     INT PRIMARY KEY,
    i_entity_id   INT NOT NULL,
    s_site_name   VARCHAR(255) NOT NULL,
    s_type        VARCHAR(32)  NOT NULL,
    i_max_speed   INT NULL,
    i_tolerance   INT NULL,
    c_is_active   CHAR(1) NOT NULL,
    dt_created    DATETIME NULL,
    dt_modified   DATETIME NULL,
    s_row_hash    CHAR(64) NOT NULL,     -- sha256 of the row + its active vertices, in i_seq order
    dt_fetched    TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    INDEX idx_esr_entity (i_entity_id),
    INDEX idx_esr_type (s_type)
);

CREATE TABLE etrans_site_point_raw (
    i_site_id   INT NOT NULL,
    i_seq       INT NOT NULL,
    d_lat       DECIMAL(10,8) NOT NULL,
    d_long      DECIMAL(11,8) NOT NULL,
    c_is_active CHAR(1) NOT NULL,
    dt_modified DATETIME NULL,
    PRIMARY KEY (i_site_id, i_seq)
);
```

Raw rows are stored exactly as received, before any cleaning. When a KPI moves, this is how we answer "did eTrans change the fence, or did we?" `s_row_hash` is the change detector: unchanged hash means skip the site entirely, so a nightly full pull costs almost nothing.

### 2.2 Compiled fences

Importing eTrans forces ADR phase 1b. `uq_fence (i_cnr_id, s_node_key, s_role)` cannot hold eTrans data: the same name legitimately exists under several ids. Identity for an eTrans fence becomes the external id.

Columns added to `geofences`:

```sql
s_ext_source      VARCHAR(16) NULL,    -- 'etrans'
i_ext_site_id     INT NULL,
i_ext_entity_id   INT NULL,
s_ext_type        VARCHAR(32) NULL,    -- raw s_type, kept for audit
i_tolerance_raw   INT NULL,            -- stored, NOT applied (see 3.6)
i_max_speed_kmph  INT NULL,
s_shape_hash      CHAR(64) NULL,       -- hash of the normalised ring
UNIQUE KEY uq_ext_version (s_ext_source, i_ext_site_id, i_boundary_version)
```

A changed eTrans boundary becomes a new `i_fence_id` with the version bumped, and the old row goes to `b_active = 0`. That is the ADR's append-only rule: 497 metric rows have no surviving GPS and must stay attributed to the boundary that produced them.

**Decided 2026-09-14: no site is ignored, and eTrans site types are used as they are.** So `etrans_site_type_map` is not needed. The eTrans `s_type` values become rows in `geofence_purpose_types` verbatim (`HOME SITE`, `CLIENT SITE`, `LOAD SITE`, ...), and each site gets its own type as its purpose. A type we have not seen before is inserted into `geofence_purpose_types` during the import and reported, so a new eTrans type can never make a site disappear. The existing `ORIGIN` / `DESTINATION` purposes stay for our own fences. Which eTrans type answers "this trip's origin" is decided by trip matching (section 5), not by the type name.

Scope follows the same rule as the rest of the app: **`i_entity_id = 0` is a global fence for every consignor and transporter** (confirmed by eTrans) and maps to `i_cnr_id = 0`. Any other entity id is kept in `i_ext_entity_id`. When it is a consignor it also becomes `i_cnr_id`. eTrans entity ids also cover transporters, and our fence scoping is consignor-only today, so a transporter-owned site is imported but visible only unscoped until transporter scoping exists.

`geofence_shape` (ADR phase 2) holds the normalised vertices of each version: `(i_fence_id, i_ring_seq, i_point_seq, d_lat, d_long)`, primary key on the first three. `g_boundary` stays as the compiled POLYGON, because `/validate` and the MySQL cross-check use it.

### 2.3 The H3 index

```sql
CREATE TABLE geofence_cells (
    i_cell      BIGINT UNSIGNED NOT NULL,   -- H3 index as integer
    i_fence_id  INT NOT NULL,
    b_interior  TINYINT(1) NOT NULL,        -- 1 = cell wholly inside, no geometry needed
    PRIMARY KEY (i_cell, i_fence_id),
    INDEX idx_cells_fence (i_fence_id)
);
```

BIGINT, not the `CHAR(15)` suggested in `KPI_FEASIBILITY.md`: an H3 index is a 64-bit integer, so it is 8 bytes against 15, and integer compares beat string compares. Convert with `h3.str_to_int` / `h3.int_to_str` at the edges. Hex is only for display.

The table is a durable copy of the index. At runtime the evaluator loads it into a dict at start, and reloads a fence when its version changes. The database is never in the per-ping path.

## 3. The transform, per site

In order. Any failure puts the site in quarantine with a reason. The previous good version stays live.

1. **Skip if unchanged.** Same `s_row_hash` as the last import: nothing to do.
2. **Types.** Decimals stay decimals. `c_is_active` Y/N becomes TINYINT. Datetimes are parsed in the timezone eTrans confirms. Names are trimmed and whitespace collapsed, and kept as the display name. The 10-digit suffix is split out into its own column as a possible consignee code (see 5).
3. **Build the ring.** Take active vertices ordered by `i_seq`. Reject if fewer than 3 distinct points. Drop consecutive duplicates. Close the ring. Flag, don't reject, a gap in `i_seq`; it may be a deleted vertex.
   The ADR says "don't auto-close a ring from a child table", because a missing closing vertex can mean a deleted one. That rule stands for our own tables. For eTrans, open rings are the source's convention, so closing is correct. The protection against a silently deleted vertex moves to step 7.
4. **Sanity.** Latitude inside [-90, 90] and longitude inside [-180, 180]. Every vertex inside a generous India box. A latitude around 86 with a longitude around 22 means the axes are swapped: reject it, don't swap it back silently. Area between 100 m² and 5,000 km².
5. **Validity.** `shapely.is_valid`, then MySQL `ST_IsValid` on the same WKT. Both must pass. A self-intersecting ring is **rejected, not repaired**: `make_valid` turns a bowtie into a MultiPolygon, which is a different fence with no error. In the council test a bowtie gave 3,847 wrong containment answers.
6. **Tolerance.** `i_tolerance` is stored and not used. eTrans said to leave it for now.
7. **Diff against the live version.** Compare shape hash, symmetric-difference area as a percentage, and containment over that fence's last 10 days of pings. Small change: activate the new version. Change above a threshold (start at 10% area or 5% of pings flipping): hold it for review. One deleted vertex can halve a fence, and this diff is the only thing that notices.
8. **Densify.** Insert vertices so no edge is longer than 2 km. MySQL treats edges as geodesics and H3/shapely treat them as straight lines in lat/lng. On a 40 km east-west edge they disagree by up to 12 m. On a 2 km edge it is about 3 cm. Plant fences are unaffected; city fences are not.
9. **Compile H3.** At **res 11 only**: `h3shape_to_cells_experimental(poly, 11, contain="overlap")` for the cover, `contain="full"` for the interior. Boundary cells are cover minus interior. Then `compact_cells` each set. Write `geofence_cells`.
10. **Activate.** Write `geofences`, `geofence_shape` and `geofence_purposes` for the new version and deactivate the old one, all in one transaction.

A site that is `c_is_active = N`, or missing from a full snapshot, is deactivated and never deleted.

## 4. Evaluating a ping

```
cell = latlng_to_cell(lat, lng, 11)
for c in [cell, parent(cell, 10), ..., parent(cell, 0)]:   # compacted sets hold mixed resolutions
    for fence, interior in index.get(c, ()):
        inside = interior or prepared[fence].contains(Point(lng, lat))
```

This replaces the per-fence SQL in `geofence.fence_pings()`. `detect_visits()` and its debounce stay as they are. The exit hysteresis still needs metres to the boundary: use shapely distance in a per-fence local equirectangular projection, which is accurate to well under a metre at plant scale. Only compute it for pings in or near a boundary cell.

**Measured** on site 1443 against 300,000 real pings near Jamshedpur. This is the worst case, because almost every ping is near the fence:

| Method | Pings/s | Disagreements vs exact |
|---|---|---|
| shapely prepared contains, every ping | 31,888 | reference |
| H3 res 10 + refine boundary cells | 278,603 (5.5% refined) | 0 |
| H3 res 11 + refine boundary cells | 435,315 (0.4% refined) | 0 |
| H3 res 11 cell only, no refine | n/a | 132 (0.044%) |
| MySQL geographic `ST_Contains` vs planar, 3,000 sample | n/a | 0 |

**Council test of H3, adversarial.** Seven shapes (a 6 m triangle, a 3 m sliver, a comb with 3 m slots, a U, vertices 1 cm apart, edges on cell boundaries, a 36 km city), about 600k points each, most within 40 m of an edge: 0 cover omissions, 0 false interior cells. At scale, 3,000 mixed-size fences are 5.47M flat res-11 entries (about 0.8 GB), or **505k after compaction**. The parent walk over 7 levels runs at 78k pings/s. Target load today is about 5 pings/s, and the ADR's long-range target is 3,000.

The ADR rejected H3 for covering because hexagons don't nest exactly. That objection is real, but only if you build the cover at a coarse resolution: coarse `full` plus a parent walk put 71 to 517 outside pings inside. Building at res 11 and compacting avoids it, and uncompacting returns the identical set. That is why step 9 says res 11 only. The ADR's S2 choice can be dropped: `s2sphere` is not installed, `h3` 4.4.1 is, and the measured result is exact.

**Pin `h3==4.4.1` and `shapely==2.1.2` in `backend/requirements.txt`** (neither is listed today; both are only installed locally). The `overlap`/`full` modes exist only in `h3shape_to_cells_experimental`, which carries no API stability promise. The stable `h3shape_to_cells` is centre-containment only. Keep the council scripts as regression tests so an upgrade that changes the covering fails CI.

## 5. Matching a trip to its fence

The index answers "which fences is this ping in". The metric also needs "which fence is this trip's origin/destination". Today that is a name match (`resolve_fence`), and names are the weakest key in this data. Proposed order, first hit wins:

1. `tta_trips.i_ext_geo_id = geofences.i_ext_site_id`. Covers 4,011 of 8,152 local trips if it holds. **Unverified**: the ids share a range (669–1224 vs site ids 710–7421) but not one of our 8 geo_ids appears in the 63 sites we can see.
2. `tta_trips.s_cne_code` = the site name's 10-digit suffix. Every local trip has a code in that format. **Unverified**: 0 of the 9 suffixed sites on the first fixture page match our 64 codes, which is a tiny sample.
3. Name match, as today.
4. Derived fence, as today, marked untrusted.

Record which rule matched on `tta_trip_fence_metrics`, so KPIs can be filtered to id-matched trips.

## 6. What the checks found

Three claims went to adversarial agents. Two survived with conditions, one was refuted.

- **H3 as the index: holds**, under the conditions in section 3 steps 5, 8 and 9 and section 4 (res 11 compacted, validate on ingest, densify long edges, pin the version).
- **geo_id is eTrans site id: not settled.** Plausible, since another feed's `plant_id: 4499` is site 4499 in the master. One query on eTrans settles it: `SELECT i_site_id, i_entity_id, s_site_name, s_type FROM <site table> WHERE i_site_id IN (669,672,673,761,762,1220,1221,1224)`. The names should read CRM BARA, BMW-GAMHARIA, BEEKAY STEEL-JSR, ISWP-JAMSHEDPUR, BMW-MANIFIT-JAMSHPUR, ADITYAPUR, TCIL-JAMSHEDPUR, TGS-GAMHARIA.
- **eTrans site 1443 is a better Jamshedpur origin fence than our derived fence 115: refuted.** It is a real works outline, with 396 named waypoints inside, all plant places (HSM GATE, SLAG GATE WEIGH BRIDGE, LD-3 bays). Fence 115 mixes in town (Golmuri Chowk, Tibet Market). But the two score about the same: 290 vs 317 of 386 trips have a ping inside, and 50.7% vs 46.0% of pings fall inside. 1443 also leaves out TRANSPORT PARK JSR and its gate, 334–401 m beyond its south-east edge, where 5,312 pings sit just outside one edge. Under either fence about a third of trips are already outside at their first ping after `dt_trip_start`, which is a timestamp or loading-location problem that no polygon fixes.

The last point changes the plan. **An eTrans polygon is not correct because it came from eTrans.** Every imported fence still goes through `/validate` before a KPI is built on it. And for origin detention, "the plant" may have to mean the works plus the transport park, which is a business decision.

## 7. Speed violation inside a fence

New requirement (eTrans, 2026-09-14): `i_max_speed` is the speed limit inside the fence. A vehicle going faster than it while inside raises a speed violation alert.

What we have to build on:

- Every ping carries `tta_trip_gps.i_speed` (raw `r_speed`, km/h) and `i_status_speed_kmph` (parsed from the status text). Check the two agree before choosing one.
- `tta_trip_metrics.i_speed_violation` already exists, but it is the provider's own count against no particular fence. It stays as it is.
- `tta_analysis.py` flags pings above a flat `OVERSPEED_KPH = 60`, and `driver_insights.py` only counts a run sustained for `OVERSPEED_MIN_MIN = 0.5` minutes. That sustained-run rule is the one to reuse, with the fence's limit in place of 60.

Rule, proposed defaults until confirmed:

- A violation is a run of consecutive pings inside the fence with speed above `i_max_speed`, lasting at least 30 seconds. A single ping over the limit is GPS noise until proven otherwise.
- A fence with `i_max_speed` NULL or 0 has no limit.
- A ping inside several fences at once, such as a bay inside a works inside a city, is checked against the lowest limit among them.

Storage, one row per violation:

```sql
CREATE TABLE tta_trip_fence_speed_violations (
    id                 BIGINT AUTO_INCREMENT PRIMARY KEY,
    i_trip_no          BIGINT NOT NULL,
    i_fence_id         INT NOT NULL,
    i_boundary_version INT NULL,
    dt_start           DATETIME NOT NULL,
    dt_end             DATETIME NOT NULL,
    i_limit_kmph       SMALLINT NOT NULL,   -- copied, so a later limit change can't rewrite history
    i_peak_kmph        SMALLINT NOT NULL,
    i_pings            INT NOT NULL,
    UNIQUE KEY uq_fsv (i_trip_no, i_fence_id, dt_start),
    INDEX idx_fsv_fence_time (i_fence_id, dt_start),
    CONSTRAINT fk_fsv_trip FOREIGN KEY (i_trip_no) REFERENCES tta_trips (i_trip_no) ON DELETE CASCADE
);
```

Computed inside the sync, in the same pass as fence visits, for the same reason: pings are purged after `GPS_RETENTION_DAYS`, so there is one chance to compute it. The purge guard already holds pings until that pass has run.

This needs the H3 evaluator (phase B), not today's detector. Today `derive_trip` only checks a trip's resolved origin and destination fences, while speed limits apply in every fence the truck passes through.

## 8. Questions: answered and open

| # | Question | Answer |
|---|---|---|
| 1 | How does the data reach us | Daily sync of sites and corner points through a scheduler. **Open:** what the scheduler reads from (eTrans DB read access, API, or file drop) and whether it is a full copy each day |
| 2 | Is trip `geo_id` = `i_site_id` (the eight ids) | eTrans will confirm |
| 3 | `i_tolerance`, `i_max_speed` | Tolerance: ignore for now. Max speed: km/h limit inside the fence, drives the speed alert (section 7) |
| 4 | `i_entity_id = 0` | Global fence for all consignors and transporters |
| 5 | `c_is_active = N` on a corner point: deleted, or old history | Answered "yes", which doesn't say which. **Open**, and it matters: deleted means drop the point, history means ignore the row but the shape is unchanged |
| 6 | Timezone of `dt_*` | Probably IST, eTrans to confirm. Parked |
| 7 | Site types | Don't ignore any site; use eTrans types as they are (section 2.2) |
| 8 | Which "Tata Steel Jamshedpur" row is the plant (1443, 5447, 5524, 1652) | Business will confirm |
| 9 | Does the transport park count as inside the plant for origin detention | Business will confirm later |
| 10 | Speed alert rule: sustained 30 s or any single ping, and where the alert goes (dashboard, email, eTrans) | **Open** |

## 9. Phasing

| Phase | Scope | Gate to move on |
|---|---|---|
| A | Daily scheduler job, staging tables, transform steps 1–8 and 10, versioned write into `geofences` / `geofence_shape` / purposes, a quarantine report. Includes ADR phase 1b. Evaluation unchanged. | Every imported site passes `/validate` or has a written reason |
| B | Step 9, `geofence_cells`, the in-memory evaluator behind a flag, running in shadow next to `fence_pings` on the same trips | 0 visit disagreements over a week of real trips |
| C | Cut `derive_trip` over to the evaluator. Speed violations (section 7). Trip matching by id (section 5) once question 2 is answered | Line-haul identity test passing; KPIs split by match rule |

Deliberately not in scope: a named-waypoint tier built from `tta_trip_gps.s_wpnt1` / `i_wpnt1_mt`, which eTrans already fills on every ping with the nearest named plant place (HSM GATE, LD-3 BAY-2 PARKING, ...). It is cheaper for in-plant stops and complements this spec rather than competing with it.
