# ADR — Geofence data model and the path to high-volume evaluation

**Date:** 2026-09-05
**Status:** Accepted (phase 1), Planned (phases 2–3)
**Supersedes:** the single-table `geofences` design in `migrations/schema_geofence.sql`
**Evidence:** [council transcript](../councils/2026-09-05-geofence-schema-council.md) — four adversarial agents, all four claims REFUTED

---

## Context

The single `geofences` table carries identity, purpose, mode and geometry in one row. Two questions forced a review:

1. Should metadata and geometry be separate tables?
2. Can the design deliver accurate in/out dwell for **thousands of fences at 3,000 GPS pings/sec**, with nested fences and correct edge handling?

### Measured starting point

Current throughput, bbox prefilter on, MySQL 8.0.45, 2,000 pings:

| Fences | Time | Pings/sec |
|---|---|---|
| 1 | 5.672 s | 353 |
| 5 | 10.878 s | 184 |
| 20 | 18.380 s | 109 |
| **65** | **95.687 s** | **21** |

Target: 3,000 pings/sec × 1,000 fences = **3,000,000** point-in-fence tests/sec. Best observed: **~2,176**. The gap is roughly **1,400×**.

Current production load is ~500–640 trips/day × 684 pings ≈ **5 pings/sec**. The target is ~600× today's volume. Nothing is blocked on it now; the point of this ADR is that the schema should not have to be rewritten when it is.

### What the council established

- **Performance is not an argument against splitting.** Reassembling a polygon from a vertex child table measured **0.415 s** against **0.435 s** for the stored polygon over 3,997 pings, with zero disagreements. The bbox prefilter is the load-bearing optimisation, not the geometry column. `EXPLAIN` shows the SPATIAL INDEX is **never used** by the hot path (`type: const, key: PRIMARY`).
- **The real defect is `uq_fence (i_cnr_id, s_node_key, s_role)`** (`schema_geofence.sql:120`). Role is part of the fence's identity, so one site with N purposes becomes N independently maintained geometries. **JAMSHEDPUR is already in that state**: fence 114 `destination` r=300 m and fence 115 `origin` r=1790 m, centres ~1.1 km apart.
- **`geofences.s_role` conflates two different concepts.** Fence *purpose* is a property of the place. Per-trip *role* is computed at derive time and already stored separately on `tta_trip_fence_visits.s_role` (`schema_geofence.sql:143`, `geofence.py:644`).
- **A vertices table as source of truth introduces a new silent-error class.** Swapping two vertices of a concave ring: `ST_IsValid=1`, area differs 0.006%, but a probe point flips inside↔outside. Deleting one vertex halves the fence, still valid.
- **`LOADING PLANT` is 13 characters and `s_role` is `VARCHAR(12)`** — error 1406 under `STRICT_TRANS_TABLES`. The vocabulary is additionally pinned in five code locations.
- **A third purpose is invisible downstream regardless of storage.** `tta_trip_fence_metrics` has exactly two slots — `i_origin_fence_id` / `i_dest_fence_id` (`schema_geofence.sql:201-202`) — and `geofence.py:603` iterates a literal 2-tuple.

---

## Decision

### The model

```
geofences          identity + mode + compiled geometry.  One row per PLACE.
                   UNIQUE (i_cnr_id, s_node_key)          -- role removed
                   i_boundary_version  monotonic, stamped onto derived rows

geofence_purposes  (i_fence_id, s_purpose)   ORIGIN | DESTINATION | LOADING_PLANT | ...
                   PRIMARY KEY (i_fence_id, s_purpose)

geofence_shape     authoring source of truth.
                   polygons -> ordered vertices; circles -> centre + radius on the parent
                   (phase 2)

geofence_cells     (cell_id, i_fence_id, b_interior)      -- THE evaluation index
                   compiled from geofence_shape, never hand-edited
                   (phase 3)
```

`g_boundary` remains, as a **compiled artifact** — the exact-refinement geometry. It is never the source of truth once `geofence_shape` exists.

### The evaluation architecture (phase 3)

The industry-standard pattern, used by Google (S2), Uber (S2 for service regions and geofencing, H3 for dispatch), and shipped as a documented function pair in Azure Data Explorer:

1. **Cell covering, precomputed offline.** Cover each fence with hierarchical cells, split into **interior** (wholly inside) and **boundary** (straddling the edge).
2. **Reverse index in memory:** `cell_id -> [fence_ids]`. A ping becomes a cell id, then one hash lookup. Thousands of fences cost the same as one, because the fence list is never iterated.
3. **Exact refinement only for boundary-cell hits.** In-process, not in the database.
4. **Stateful stream keyed by (vehicle, fence)** for enter/exit/dwell.

A ping in an interior cell is inside **with zero geometry maths**. On a typical plant fence that answers the large majority of pings by hash lookup, which is what converts 3,000,000 tests/sec into 3,000 lookups/sec.

**Nested fences come free.** S2/H3 cell ids are hierarchical — a parent cell's id prefixes its children's. A yard inside a plant inside a city resolves in one lookup, already ordered by containment depth. This is the specific reason to prefer a hierarchical cell scheme over an R-tree.

**Index choice: S2 for covering, H3 for proximity.** `S2RegionCoverer` yields the interior/boundary split directly and square cells tile a polygon with less waste; hexagons cannot nest exactly. H3 stays the right tool for k-ring/proximity work (see the KPI 2 place-identity decision in `KPI_FEASIBILITY.md`). Using both for different jobs is what Uber does.

### Guardrails (non-negotiable, from the council)

| Guardrail | Reason |
|---|---|
| Circles stay `centre + radius` on the parent; never synthesised into editable vertex rows | `ST_Buffer` emits 33 points regardless of radius; all 65 live fences are circles. Vertex rows would be a third derivation stage. |
| `UNIQUE (fence_id, ring_seq, point_seq)` NOT NULL on `geofence_shape` | Vertex order silently decides the shape and `ST_IsValid` cannot catch a swap. |
| Recompile diffs new vs old (`ST_SymDifference` area, or containment over that fence's recent pings) and refuses an unrequested shape change | Deleting one vertex halves the fence with no error. |
| `i_boundary_version` stamped onto every metrics/visits row | Nothing today detects drift; **59 metric rows already cite a fence modified after they were computed**. |
| Corrected boundary = **new** `i_fence_id`, append-only | **497 metric rows have no surviving GPS** and can never be recomputed. Old metrics must stay attributed to the boundary that produced them. |
| Do not auto-close a ring that came from a child table | `wkt_polygon` auto-close (`geofence.py:112-118`) converts MySQL's hard `ERROR 3037` into a silent reshape. |
| Raise `group_concat_max_len` if a ring is ever reassembled in SQL | Default 1024; all 65 current rings serialise to 1201–1225 chars and would truncate silently into `ERROR 3037`. |

---

## Rejected alternatives

**Keep one table, just widen the columns.** `MODIFY g_boundary MULTIPOLYGON` + `MODIFY s_role VARCHAR(32)` is a two-line ALTER and does close the MULTIPOLYGON and vocabulary gaps. Rejected because it leaves role in the unique key, so the JAMSHEDPUR divergence — the actual defect — persists and multiplies with every new purpose.

**Vertices table as the direct evaluation source.** Rejected: measured safe for performance but adds an ordering error class, and does nothing for the 1,400× throughput gap. It is an authoring convenience, not an index.

**Per-ping spatial SQL, optimised.** Rejected: the ceiling is 21 pings/sec at 65 fences. No index or query rewrite closes a 1,400× gap; the primitive is wrong.

**H3 for fence covering.** Rejected in favour of S2 for this job — hexagons do not nest exactly, so an interior/boundary covering is lossier. H3 retained for proximity work.

---

## Phasing

| Phase | Scope | Risk |
|---|---|---|
| **1a** | `geofence_purposes`, `i_boundary_version`. Purely additive; `s_role` stays authoritative. | None — no behaviour change |
| **1b** | Resolve JAMSHEDPUR, swap `uq_fence` to `(i_cnr_id, s_node_key)`, cut `resolve_fence` over to purposes | **Behaviour change** — see below |
| **2** | `geofence_shape` + guardrails, when real polygons are first authored | Medium |
| **3** | `geofence_cells` + in-memory index + stream state, when volume demands it | Large, but additive to the above |

### Phase 1b requires a decision, not a migration

Dropping role from the unique key collides exactly one pair: **JAMSHEDPUR**. Fence 115 (`origin`, 1790 m) backs **3,296+** metric rows; fence 114 (`destination`, 300 m) is not among the top destination fences in use.

Merging them means JAMSHEDPUR-as-destination trips get measured against a 1790 m boundary instead of 300 m. That is a real metric change and must not ride along inside a schema migration. **Phase 1b is deliberately separate from 1a for this reason.**

Options, to be decided with the business:
1. Author one real JAMSHEDPUR boundary and give it both purposes — correct, and blocked on the boundary import already outstanding.
2. Keep 115, attach both purposes, accept 1790 m for destination — cheap, changes destination-side numbers.
3. Keep both rows by treating them as genuinely different places (`JAMSHEDPUR PLANT` vs `JAMSHEDPUR YARD`) — honest if they really are.

Recommended: **(1)**, folded into the outstanding "import real boundaries" work, since a derived 1790 m circle around the plant anchor already fails validation — 0.64% of pings inside, only 10 of 61 trips ever inside.

---

## Applied — phase 1a

`migrations/schema_geofence_purposes.sql`, registered in `bootstrap.py` after `schema_geofence.sql`. Applied to local `smart_truck` 2026-09-05: 18 statements, re-run is a clean no-op.

- `geofence_purpose_types` — 7 seeded purposes. `b_trip_resolvable` marks the two a trip can currently match on, so `LOADING_PLANT` can be authored and displayed without silently never firing.
- `geofence_purposes` — 65 assignments backfilled from `s_role` (64 DESTINATION, 1 ORIGIN). `s_role` and `uq_fence` untouched.
- `i_boundary_version` on `geofences`, `tta_trip_fence_metrics`, `tta_trip_fence_visits`.
- `v_fence_metrics_stale` — the drift detector that did not exist.

**One convention trap found by applying it:** `bootstrap._split_statements` (`bootstrap.py:62`) is a plain `sql.split(";")`, so a semicolon inside a quoted string splits the statement and the boot dies with a 1064. The first draft had two, in purpose descriptions. Every migration in the directory observes this; it is now stated at the top of the file.

### Corrected figures (measured 2026-09-05, superseding the council's)

The council ran against a snapshot that has since moved, and two of its numbers are now wrong in a way that matters:

| | Council (2026-09-05 am) | **Measured now** |
|---|---|---|
| Trips with surviving pings | 62 | **3,811** |
| Total trips | 5,882 | **10,128** |
| Pings stored | ~2.4 M | **2,567,857** |
| Metrics rows unrecoverable | 494 | **497** |

**The purge has not run.** Oldest ping is **35 days** old against `GPS_RETENTION_DAYS = 10`. So recompute coverage is far better than the council assumed — but it is a window that closes hard the moment maintenance runs. Anything needing a recompute against surviving pings should happen before then.

First read of the new detector:

| Reason | Edited after compute | Recomputable | Rows |
|---|---|---|---|
| `unknown` | no | yes | 6,455 |
| `unknown` | no | **no** | 765 |
| **`unknown`** | **yes** | **yes** | **59** |
| `drifted` | — | — | **0** |

`drifted` is 0, as expected — nothing has been re-authored since versioning existed. The **59** are the council's finding, confirmed: fences edited after their metrics were derived. All 59 are still recomputable **today**.

---

## Independent bugs surfaced

Not caused by this decision, and worth fixing regardless:

- `_persist` runs an unconditional `DELETE FROM tta_trip_fence_visits WHERE i_trip_no = %s` (`geofence.py:505`) before re-inserting only the fences resolved in *this* pass — breaking the documented "no FK so history survives a re-author" promise at `schema_geofence.sql:133-137`. Scope the delete to the `(trip, fence)` pairs actually rescanned.
- The importer accepts GeoJSON `MultiPolygon` (`geofence_import.py:294`) then keeps only the first polygon (`:84-88`). Two yards in, one yard out, no error.
- `_parse_wkt_ring` (`geofence_import.py:354`) crashes on multi-ring WKT.
- 59 metric rows already stale against their fence; no detector exists.
