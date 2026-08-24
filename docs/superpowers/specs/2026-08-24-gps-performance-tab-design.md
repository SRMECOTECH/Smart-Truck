# GPS Performance Tab — Design

**Date:** 2026-08-24
**Status:** Awaiting review
**Surface:** `/tta-network` (nav label "GPS Network")

---

## 1. Goal

Answer four questions on one screen:

1. How is GPS performing overall?
2. How does each transporter perform?
3. Are there region-specific problems worth highlighting — *if any*?
4. Which placed trips never sent GPS data at all?

Today the GPS Network page answers none of these. It shows where the fleet
*went* (heatmap, waypoint dwell, state activity). It does not show where the
tracking *failed*.

---

## 2. Scope

**In scope**

- A new "GPS Performance" tab on `/tta-network`, holding three sections:
  overall KPIs, a transporter scorecard, and region highlights.
- One new pre-aggregate table, folded into the existing refresh job.
- Two new denormalized columns on `tta_trips` (first/last ping timestamps).
- Three read endpoints and one new drill-down domain.

**Out of scope**

- Any change to the existing Network Intelligence content. It moves into a
  second tab verbatim.
- Live/real-time tracking health ("is this truck reporting right now"). This
  tab is a historical performance board over a date window.
- Alerting, notification, or transporter-facing exports.

---

## 3. The governing assumption

> **"Placed, GPS data not received" = a `tta_trips` row that exists but has
> `i_gps_ping_count = 0`.**

There is no placement entity anywhere in the schema — no placement table, no
placement timestamp, no indent linkage. The trip record *is* the placement.
Every "not received" figure in this document rests on that equivalence.

If placement is a distinct event in the source system that can occur *without*
a trip row being created, this design measures the wrong denominator and
Section 12 Q1 must be resolved before implementation starts.

---

## 4. Information architecture

`/tta-network` becomes a shell with a two-tab strip:

| Tab | Content |
|---|---|
| **GPS Performance** (default) | New. Sections 5.1 – 5.3 below. |
| **Network Intelligence** | Today's page, moved unchanged: India heatmap, waypoint dwell leaders, waypoint × hour heatmap, state activity, data lifecycle. |

Rationale for tabs over a longer page: the existing content is already five
heavy sections, one of which renders a Leaflet map with up to 20,000 cells.
Appending three more sections above it would make the map load on every visit
for users who came for the compliance numbers.

`TTANetwork.tsx` is currently 199 lines doing five unrelated things. Splitting
it into a shell plus per-section components is a targeted improvement to code
we are already touching, not speculative refactoring.

---

## 5. Metric definitions

**Population.** All trips whose `dt_trip_start` falls inside the selected
window. Trips with a NULL `dt_trip_start` are excluded — a trip that never
departed has no GPS expectation to fail. (See Q3.)

### 5.1 Overall GPS performance — five KPI tiles

| Tile | Definition | Source |
|---|---|---|
| **Tracked trips %** | `SUM(i_gps_ping_count > 0) / COUNT(*) × 100` | `tta_trips` |
| **GPS not received** | `COUNT(*) WHERE i_gps_ping_count = 0` | `tta_trips` |
| **Avg uptime %** | `AVG(d_uptime_pct)` over trips where it is non-NULL | `tta_trip_metrics` |
| **Degraded trips** | `COUNT(*) WHERE i_gps_ping_count > 0 AND d_uptime_pct < 50` | both |
| **Silent vehicles** | `COUNT(DISTINCT s_asset_id)` where *every* trip by that vehicle in the window was dark | `tta_trips` |

**Tracked trips %** deliberately reuses the exact formula already at
[`tta.py:201`](../../../backend/app/api/tta.py#L201) so the tile agrees with
"GPS Coverage" on the Trips board rather than quietly disagreeing with it.

**Degraded trips** exists because "not received" is a binary that hides partial
failure. A trip with four pings across 900 km is technically tracked and is
useless. Without this tile the board would report a healthy number for a
broken fleet.

**Silent vehicles** shifts the diagnosis from trip to device. One vehicle dark
across nine trips is a hardware or installation problem; nine vehicles each
dark once is an operational one. The tile separates them.

*Implementation note:* this is a `COUNT(DISTINCT …)` with a HAVING clause, and
distinct counts **do not fold** across pre-aggregated rows — the same
constraint that shaped §5.2. It is therefore the one tile computed live rather
than read from `gps_health_agg`. That is acceptable because the query runs
against `tta_trips` (one row per trip) and never touches `tta_trip_gps` (one
row per ping); it is a scan of thousands, not billions.

Below the tiles: a weekly trend line of dark-trip %, so "is this getting
worse?" is answerable without exporting anything.

### 5.2 Transporter level — scorecard table

Grouped on `s_trans_name`, **sorted worst-first** so the table reads as an
accountability list rather than a directory.

| Column | Definition |
|---|---|
| Transporter | `s_trans_name` |
| Trips | `COUNT(*)` |
| Not received | count + % of that transporter's trips |
| Degraded | count |
| Avg uptime % | `AVG(d_uptime_pct)` |
| Late GPS start % | share of tracked trips whose first ping arrived more than `LATE_START_MIN` after `dt_trip_start` |
| Avg start lag | mean minutes from `dt_trip_start` to first ping |
| Grade | reusing the weighting scheme in [`transporter_insights.py:39`](../../../backend/app/services/transporter_insights.py#L39) |

Each row drills to that transporter's dark trips.

**Why "Late GPS start %" and a mean, not a median.** The original request asked
for "GPS on time at transporter level". The natural statistic is a median
first-ping lag — but **medians do not fold**. Given per-transporter rows in a
pre-aggregate, you cannot combine them into a national median without going
back to the trip level, which defeats the entire aggregate design that
[`tta_network.py:10`](../../../backend/app/services/tta_network.py#L10) exists
to enforce.

So the aggregate stores foldable quantities only:

- `start_lag_sum` + `start_lag_n` → mean folds exactly by summing both.
- `late_start_trips` → a count, folds exactly.

"Late GPS start %" is therefore both the honest on-time metric *and* the
foldable one. The mean is shown alongside it as texture, with the caveat that
it is skewed by outliers in a way the percentage is not.

### 5.3 Region highlights

Grouped on state. Two parts:

**A highlights strip** — renders only states whose dark-trip rate is materially
worse than the national rate:

```
dark_rate(state) >= HIGHLIGHT_MULTIPLE × dark_rate(national)
AND trips(state) >= HIGHLIGHT_MIN_TRIPS
```

Defaults `HIGHLIGHT_MULTIPLE = 1.5`, `HIGHLIGHT_MIN_TRIPS = 20`. The volume
floor stops a state with three trips and one failure from screaming 33%. When
nothing clears both bars the strip renders an explicit "no regional outliers in
this window" line — honoring the "if any" in the request rather than padding
the page with noise.

**A full state table** beneath it: state, trips, tracked, not received (n + %),
degraded, avg uptime %.

---

## 6. Region attribution — the hard part

Tracked trips regionalize for free: their pings carry `s_wpnt1_st_abbr`, already
rolled into `gps_state_agg`.

**Dark trips have no pings, therefore no state.** And dark trips are precisely
what this section is about. Attribution must come from somewhere else.

`tta_geo.resolve()` returns `(lat, lon)` only — there is **no destination→state
mapping anywhere in the codebase**.

### Option A — learned destination→state map (recommended)

Build a lookup during the refresh:

```
s_dest_node_name  →  the modal s_wpnt1_st_abbr among the LAST ping
                     of each tracked trip to that destination
```

Then attribute each dark trip to its destination's learned state; destinations
with no tracked history fall into an explicit `UNK` bucket surfaced in the UI.

Using the **last** ping rather than a majority over all pings matters: a
Jamshedpur→Chennai trip spends most of its pings in transit states, so a naive
majority would attribute the trip to Odisha or Andhra rather than Tamil Nadu.

*For:* self-maintaining, no hand-curated table, accuracy improves as coverage
grows, and it is consistent with the offline-inference philosophy already in
`tta_geo`.
*Against:* a destination with zero tracked trips is unattributable — and a
destination where *every* trip goes dark is exactly the case we most want to
see. This failure mode is self-reinforcing and must be visible, not hidden;
hence the explicit `UNK` bucket rather than silently dropping those rows.

### Option B — static PIN2→state map

Extend `tta_geo` with ~90 entries mapping the first two pincode digits to a
state, mirroring the existing `PIN2_COORDS` structure, and attribute via
`i_cne_pin`.

*For:* deterministic, works for zero-coverage destinations, no cold start.
*Against:* another hand-maintained table; pincode prefixes straddle state
borders; depends on `i_cne_pin` being populated, which is unverified (Q6).

### Recommendation

**Option A, with Option B as the fallback tier when the learned map misses.**
Belt and braces: learned mapping first, pincode second, `UNK` third. The `UNK`
count is displayed, never hidden.

---

## 7. Data model

### 7.1 New columns on `tta_trips`

```sql
-- backend/app/sql/add_gps_ping_window.sql
ALTER TABLE tta_trips
  ADD COLUMN dt_first_ping DATETIME NULL,
  ADD COLUMN dt_last_ping  DATETIME NULL;
```

Registered in `bootstrap.py` alongside the existing `add_gps_ping_count.sql`.

**Why denormalize.** First-ping lag needs `MIN(dt_message) GROUP BY i_trip_no`
over a table documented as heading for billions of rows. Running that inside
every refresh is the one query that takes the page down at scale. The repo
already solved this exact shape for ping *counts*: maintained incrementally at
ingest ([`tta_ingestion.py:668`](../../../backend/app/services/tta_ingestion.py#L668))
with a set-based safety-net rebuild
([`refresh_gps_ping_counts`](../../../backend/app/services/tta_network.py#L144)).
This follows that precedent exactly — same maintenance points, same rebuild
function extended to cover all three columns.

### 7.2 New aggregate `gps_health_agg`

```sql
CREATE TABLE IF NOT EXISTS gps_health_agg (
  cnr_id           INT          NOT NULL,   -- 0 = all-consignors rollup
  period           DATE         NOT NULL,   -- ISO week start
  transporter      VARCHAR(255) NOT NULL,   -- '' = all-transporters fold
  state            VARCHAR(8)   NOT NULL,   -- '' = all-states fold; 'UNK' = unattributed
  trips            INT NOT NULL DEFAULT 0,
  tracked_trips    INT NOT NULL DEFAULT 0,
  dark_trips       INT NOT NULL DEFAULT 0,
  degraded_trips   INT NOT NULL DEFAULT 0,
  late_start_trips INT NOT NULL DEFAULT 0,
  uptime_sum       DECIMAL(14,2) NOT NULL DEFAULT 0,
  uptime_n         INT NOT NULL DEFAULT 0,
  start_lag_sum    BIGINT NOT NULL DEFAULT 0,   -- minutes
  start_lag_n      INT NOT NULL DEFAULT 0,
  PRIMARY KEY (cnr_id, period, transporter, state),
  KEY ix_gps_health_period (cnr_id, period)
);
```

**Every stored quantity is a count or a sum — never a ratio, never a median.**
Ratios are computed at read time from folded components, so a national figure
and a per-transporter figure can never disagree.

**Three slices, not a cross product.** Writing every `(transporter, state)`
combination would produce `transporters × states × weeks × consignors` rows.
Instead only three slices are stored:

- `(transporter, '')` — transporter totals
- `('', state)` — state totals
- `('', '')` — grand total

Cardinality becomes `consignors × weeks × (transporters + states + 1)`. A
transporter × region cross-tab is not in the request; if it is wanted later it
is an added slice, not a redesign. (Q8.)

Populated as step 6 of the existing `refresh_network_aggregates()`, so the
scheduler picks it up with no new job, and it inherits the `cnr_id = 0` folded
rollup convention already used by the five aggregates there.

**Week buckets vs arbitrary date ranges.** `period` is an ISO week start, which
means an arbitrary `date_from`/`date_to` will straddle partial weeks at both
ends. Three options, in increasing cost: snap the requested range outward to
whole weeks and label the result honestly ("w/c 18 Aug – w/c 22 Sep"); store
daily buckets instead, multiplying row count by seven; or serve edge weeks from
a live trip-level query and the interior from the aggregate.

*Proposed:* snap outward to whole weeks, and state the effective range in the
UI. It keeps one code path, and for a compliance board a week boundary is not a
meaningful distortion. Flagged as Q12 — say the word if you need day-exact
ranges and we store daily buckets instead.

---

## 8. API surface

Three GETs on the existing TTA router, alongside the current
`/tta/analytics/*` endpoints:

| Endpoint | Returns |
|---|---|
| `GET /api/v1/tta/analytics/gps-health` | Five headline KPIs + weekly dark-rate trend |
| `GET /api/v1/tta/analytics/gps-health/transporters?limit=` | Scorecard rows, worst-first |
| `GET /api/v1/tta/analytics/gps-health/regions` | State rows + a `highlights[]` array |

All accept `date_from` / `date_to` and honor `ConsignorScope` via the
`cnr_id = 0` convention. All read `gps_health_agg` only — with the same
"fall back to a live scan when the aggregate is empty" behavior the sibling
readers use, so a fresh deploy shows real numbers before the first refresh.

New service module: `backend/app/services/tta_gps_health.py`.

---

## 9. Drill-down catalog

A new `gps` domain in `drilldown_catalog.py`, source `tta_sql` over `tta_trips`
so every row is a real trip linking to `/trips/{i_trip_no}`:

| Key | Mask (the rows that *hurt* the KPI) |
|---|---|
| `gps.tracked_pct` | `i_gps_ping_count = 0` |
| `gps.dark_trips` | `i_gps_ping_count = 0` |
| `gps.avg_uptime` | `d_uptime_pct < 50` |
| `gps.degraded_trips` | `i_gps_ping_count > 0 AND d_uptime_pct < 50` |
| `gps.silent_vehicles` | vehicles dark across all their trips |
| `gps.late_start_pct` | `dt_first_ping > dt_trip_start + LATE_START_MIN` |

`gps.silent_vehicles` is the odd one out: its rows are vehicles, not trips, so
it takes `row_type="aggregate"` with no `row_link` — matching how `_network`
handles waypoint rollups. Every other key in the table yields trip rows linking
to `/trips/{i_trip_no}`.

A new domain rather than reusing the existing `trips.gps_coverage_pct`: that
entry advertises `TRIPS_FILTERS` (`search`, `status`), while this tab filters by
date window. Per the catalog's own rule — same filters in, same denominator out
— they are different populations and must be different keys. (Q9.)

---

## 10. Frontend

| File | Role |
|---|---|
| `pages/TTANetwork.tsx` | becomes the tab shell |
| `components/gps/GpsOverallSection.tsx` | new — KPI tiles + trend |
| `components/gps/GpsTransporterSection.tsx` | new — scorecard |
| `components/gps/GpsRegionSection.tsx` | new — highlights strip + state table |
| `components/gps/NetworkIntelligence.tsx` | today's content, moved |
| `services/gpsHealth.ts` | new — three fetchers |

Existing primitives throughout: `KPICard`, `DataTable`, `BarChart`, `Spinner`,
`useApi`, and `useKpiDrill` for every tile so the `DrillDownDrawer` opens with
catalog-defined columns.

---

## 11. Testing

`backend/app/tests/test_gps_health.py`, mirroring the fixture style of
`test_drilldown.py`:

- Fixture trips at zero / partial / full ping coverage, across two transporters
  and two states.
- Assert every metric in §5 against hand-computed expected values.
- Assert the fold: summing per-transporter rows equals the `('', '')` row.
- Assert consignor scoping — a scoped read never returns another tenant's trips.
- Assert the highlights rule fires above the threshold and stays silent below
  the volume floor.
- Assert an unmapped destination lands in `UNK` rather than being dropped.

---

## 12. Open questions and doubts

These are the points where I made a judgment call that I would rather you
confirm. Numbered so you can answer inline.

### Blocking — wrong answer invalidates the section

**Q1. Is "placement" really the trip record?**
The whole design equates "placed" with "a `tta_trips` row exists". If your
source system can place a vehicle without creating a trip row, every
"not received" figure has the wrong denominator and we are undercounting the
exact failure you asked about. — *Assumed: trip row = placement.*

**Q2. Does `d_uptime_pct` mean what we think it means?**
It is provider-supplied and we never compute or validate it. Is it uptime of
the *device*, of the *data feed*, or of *tracking during the journey*? The
"Degraded" tile and the `< 50` drill masks depend on the answer. Also unknown:
whether a dark trip carries `d_uptime_pct = 0` or NULL — which changes whether
the avg-uptime tile double-counts the dark trips already reported by their own
tile. — *Assumed: journey tracking %, NULL on dark trips, excluded from the
average.*

### Definitional — cheap to change now, expensive later

**Q3. Which trips count?**
Proposed population is trips with a non-NULL `dt_trip_start` inside the window.
Should still-running trips be included? A trip that started an hour ago has had
little chance to fail. Excluding them makes the board lag; including them
depresses today's numbers. — *Assumed: include all started trips regardless of
status.*

**Q4. What is the late-GPS-start threshold?**
`LATE_START_MIN` needs a number. 30 minutes? 60? Two hours? This is an
operational SLA question, not a technical one. — *Assumed: 60 minutes,
configurable.*

**Q5. Can the first ping precede trip start?**
A device already reporting when the trip is opened yields a negative lag.
Clamp to zero, or treat negative as its own signal (data-entry lag on trip
start)? — *Assumed: clamp to zero.*

**Q6. Is `i_cne_pin` reliably populated?**
Option B in §6 depends on it. I have not checked fill rate. If it is mostly
NULL, the fallback tier is decorative and should be dropped from scope.

**Q7. Degraded threshold.**
`d_uptime_pct < 50` is my number, not yours. — *Assumed: 50%.*

### Structural — confirm the shape

**Q8. Do you need transporter × region together?**
"Transporter X is fine nationally but dark in Gujarat" is a genuinely useful
finding, and the three-slice aggregate in §7.2 cannot answer it. Adding the
cross-product slice is straightforward *now* and a migration *later*. The
request listed transporter and region as separate bullets, so I have kept them
separate. — *Assumed: separate.*

**Q9. Should the existing `trips.gps_coverage_pct` drill be retired?**
We will have two catalog keys over the same underlying condition with different
filter sets. Defensible, but it is duplication a reader will trip over.
— *Assumed: keep both, document the distinction.*

**Q10. Date window control.**
The tab needs one. Reuse the shared analytics `FilterContext`, or a simple local
date range like the Dashboard uses? The former gives free consistency with
`/analytics/*`; the latter avoids dragging a heavy filter bar onto a page that
only needs two dates. — *Assumed: local date range.*

**Q11. "Region" = destination state throughout?**
For dark trips, destination state is the only option. For degraded trips we
*could* report the state where GPS actually dropped, which is arguably the more
useful fact — but mixing the two definitions in one table would be dishonest.
— *Assumed: destination state everywhere, consistently.*

**Q12. Do you need day-exact date ranges?**
The aggregate buckets by ISO week (§7.2), so an arbitrary range snaps outward to
whole weeks. If you need "1st to 15th of the month" exactly, we store daily
buckets instead — seven times the rows, still small, but decide now rather than
migrate later. — *Assumed: week buckets, snapped outward, effective range shown
in the UI.*

---

## 13. Risks

**R1 — Refresh cost.** Even with denormalized ping timestamps, building the
learned destination→state map scans tracked trips' last pings. Mitigate by
computing it from `dt_last_ping` joined back to a single indexed ping lookup,
and cache the map between refreshes; it changes slowly.

**R2 — Backfill.** `dt_first_ping` / `dt_last_ping` are NULL for every existing
trip until backfilled. Until then the on-time-start metrics cover only newly
ingested trips. The backfill is a one-time set-based UPDATE over
`tta_trip_gps`, and it is expensive — it must be run deliberately, not on boot.

**R3 — An unrun migration is already pending.** Per project memory, a
derived-metrics migration written 2026-08-22 has not been run yet. Adding
another bootstrap entry to a stack with an outstanding one risks confusion
about which schema state a given environment is in. Worth resolving the
existing one first.

**R4 — Self-reinforcing blind spot.** A destination whose every trip goes dark
can never be attributed by Option A. Surfaced as `UNK` rather than hidden — but
worth remembering that `UNK` is not "unknown and unimportant", it is "possibly
the worst region we have".

---

## 14. Follow-ups deliberately excluded

- Live tracking-health board for running trips.
- Transporter-facing scorecard export or scheduled email.
- Device-level (`s_device_id` / `s_tag`) failure analysis — likely the real root
  cause of silent vehicles, but a separate investigation.
- Alerting when a region or transporter breaches a threshold.
