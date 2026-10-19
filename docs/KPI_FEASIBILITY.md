# KPI Feasibility Register

A running list of every proposed KPI, assessed against **the data that actually
exists** in `smart_truck` — not against what the schema implies it might hold.

One entry per KPI, each carrying the same three things:

| Field | Meaning |
|---|---|
| **Feasibility** | Can it be built, and under what conditions |
| **Blockers** | What stops it, or what must be supplied first |
| **Formula** | The exact computation, once the blockers clear |

Every claim here was verified by querying the live database. Figures are stamped
with the date they were measured — re-check before relying on them, the dataset
grows. The verification queries are in [Appendix A](#appendix-a--verified-data-facts).

**Status legend**

| | Meaning |
|---|---|
| ✅ **Feasible** | Buildable today from existing data |
| ⚠️ **Conditional** | Buildable, but a caveat materially changes what it means |
| ⛔ **Blocked** | Requires data or a decision that does not exist yet |
| ❓ **Unassessed** | Not yet analysed |

---

## Register

| # | KPI | Menu | Status | Gate |
|---|---|---|---|---|
| 1 | [Destination-level TAT against the STD](#kpi-1--destination-level-tat-against-the-std) | Route | ⛔ **Blocked** | No STD exists; and TAT carries **24.3% plant time** — [B6](#b6--tat-includes-plant-time-vivo-is-243-of-it) |
| 2 | [Emerging halt point / potential theft identification](#kpi-2--emerging-halt-point--potential-theft-identification) | Hotspots | ⚠️ **Conditional** | Engine already built; **GPS evidence is being purged unextracted** — see [B1](#b1--the-extraction-pipeline-stopped-28-days-ago-p0-active-data-loss) |
| 3 | [Overall GPS performance — transporter, lane, region](#kpi-3--overall-gps-performance--transporter--lane--region) | GPS Network | ⚠️ **Split** | Tiles ship today on a proxy; **the correct in-window definition needs an ingest change first** |
| 4 | [Carbon footprint — trip and transporter](#kpi-4--carbon-footprint--trip-and-transporter) | Trips / Transporters | ⚠️ **Split** | Absolute CO₂e ships today as a modelled inventory; **the per-carrier efficiency half is blocked — no payload weight exists** — [B1](#b1--no-payload-weight-exists-anywhere-blocking-the-standard-metric) / [B3](#b3--intensity-gkm-restates-vehicle-mix-not-efficiency-the-finding-that-reframes-the-kpi) |
| 5 | [Number of customers served](#kpi-5--number-of-customers-served) | Consignees | ⚠️ **Conditional** | Small build, but **"one customer" is undefined** — the answer moves the number ~2× |
| 6 | [Transporter reliability matrix — volume vs reliability](#kpi-6--transporter-reliability-matrix--volume-vs-reliability) | Transporters | ⚠️ **Conditional** | Chart and score already exist; **the reliability axis is mis-specified** — [B1](#b1--the-reliability-axis-is-40-otd-and-otd-partly-measures-lane-length) / [B2](#b2--otd-ignores-completion-entirely-the-finding-that-matters-most) |
| 7 | [Origin detention and the geofence metric family](#kpi-7--origin-detention-and-the-geofence-metric-family) | Trips / Routes / Transporters | ⚠️ **Conditional** | Built and shipping; **forward-only, and every value is only as good as the fence** — [B1](#b1--no-boundary-exists-in-the-feed-and-a-wrong-one-fails-silently) / [B2](#b2--forward-only-5820-of-5882-trips-have-already-lost-their-pings) |
| 8 | [Route Analysis foundations: lane baseline and route trace](#kpi-8--route-analysis-foundations-lane-baseline-and-per-trip-route-trace) | Route | ✅ **Built** (Phase 0) | Baseline is frozen P85, not an STD; split LOCAL/ZONAL per lane — B1/B2 |
| 9 | [Operations page: cycle split, route performance, SDA compliance, TAT, unloading, vendors](#kpi-9--operations-page-cycle-split-route-performance-sda-compliance-tat-unloading-vendors) | Operations | ⚠️ **Built, partial** | Parking / TP dwell have no source; SDA derived from ETA, not a master; zonal only; multi-drop legs lost — B1–B4 |
| 10 | [Hired vs owned vehicles](#kpi-10--hired-vs-owned-vehicles) | Operations API | ✅ **Built** (API only) | ZONAL only (LOCAL feed has no mark); only one company runs owned trucks, under two spellings — B1–B2 |

> **P0 — read [KPI 2 / B1](#b1--the-extraction-pipeline-stopped-28-days-ago-p0-active-data-loss) first.** Stop-event extraction last ran
> 2026-07-30. Since then 4,258 trips' GPS trails have been purged before extraction and
> are gone permanently. **62 trips are still recoverable** on a 10-day clock. This is a
> product bug, not a KPI blocker, and it is destroying the input KPI 2 depends on.

---

## Shared definitions

### The valid-trip filter

> **A trip counts only if `s_close_reason LIKE 'DESTINATION REACHED%'`.**

Established by the customer 2026-08-27. Anything else is an administrative or void record —
a duplicate, a re-book, a manual closure — for a vehicle that never ran the journey. Those
trips legitimately have no GPS pings and no arrival, so counting them as failures measures
the booking process, not the operation.

**Every KPI in this document uses this filter.** Figures measured before 2026-08-27 that did
not apply it are marked as superseded where they appear.

Close-reason distribution *(measured 2026-08-27)*:

| Close reason | Trips | Dark % | Arrived | Valid? |
|---|---|---|---|---|
| `DESTINATION REACHED` | 4,436 | 0.2% | 4,436 | ✅ |
| `DESTINATION REACHED BY PIN` | 16 | 31.3% | 16 | ✅ |
| `DESTINATION REACHED INPUT BY jsrinland` | 3 | 0.0% | 3 | ✅ |
| `DESTINATION REACHED INPUT BY CSD` | 2 | 50.0% | 2 | ✅ |
| `NEW TRIP FOUND` | 779 | 15.5% | **0** | ❌ |
| `NEW TRIP FOUND AT TRANSPORT PARK` | 368 | 0.3% | **0** | ❌ |
| `TRIP CLOSE BY GRN` | 199 | 0.5% | **0** | ❌ |
| `MAIN TRIP CLOSE` | 32 | 96.9% | **0** | ❌ |
| `NON GPS INPUT BY TSLTRIP` | 32 | 96.9% | **0** | ❌ |
| `NON GPS INPUT BY CSD` | 13 | **100.0%** | **0** | ❌ |
| `DEVICE UNMAPPING INPUT BY TSLTRIP` | 1 | 0.0% | **0** | ❌ |
| `MULTIPLE UPLOAD` | 1 | 0.0% | **0** | ❌ |

**Valid: 4,457 of 5,882 (75.8%).** Note the prefix match, not equality — the three
`DESTINATION REACHED …` variants all have a real arrival stamp; they were just closed by PIN or
by consignor/consignee input rather than by geofence.

> **Closure method says nothing about GPS health** *(customer clarification, 2026-08-27 — an
> earlier draft of this document inferred the opposite and was wrong).*
>
> | Close reason | Trips | Avg pings | Avg uptime |
> |---|---|---|---|
> | `DESTINATION REACHED` | 4,436 | 2,625 | 96.7% |
> | `DESTINATION REACHED BY PIN` | 16 | 869 | 83.7% |
> | `DESTINATION REACHED INPUT BY jsrinland` | 3 | **5,952** | 68.8% |
> | `DESTINATION REACHED INPUT BY CSD` | 2 | 739 | 50.1% |
>
> The manually-closed `jsrinland` trips carry the **highest** average ping count in the entire
> corpus — nearly 6,000 each. A trip can be tracked perfectly and still be closed by hand.
> Never infer tracking failure from the closure mechanism; measure the pings.

**Useful equivalence, verified with zero disagreements across all 5,882 rows:**

```sql
s_close_reason LIKE 'DESTINATION REACHED%'   ≡   dt_trip_ata IS NOT NULL
-- 4,457 both ways, 0 rows where they differ
```

So any query already filtering on a non-NULL arrival is *already* applying this filter. That is
why [KPI 1](#kpi-1--destination-level-tat-against-the-std)'s population was correct before the
rule was stated — it filtered on `ata_in IS NOT NULL`. Use whichever reads more clearly; prefer
the close-reason form where the intent is "valid trip" and the ATA form where the intent is
"we have an arrival time".

### "GPS received" — the journey window

> **A trip has GPS if pings exist between `dt_trip_start` and `dt_ata_out`.**

Established by the customer 2026-08-27. Pings outside that window do not count: a device
reporting while the vehicle sat in the yard before dispatch, or after it left the consignee, says
nothing about whether the journey was tracked.

This is **not** what `i_gps_ping_count` measures. That column is a whole-trip counter maintained
at ingest, blind to the window. Measured on the 52 trips that still have raw pings *and* an
`ata_out`:

| | Pings | Share |
|---|---|---|
| Inside `[dt_trip_start, dt_ata_out]` | 408,305 | 93.3% |
| Before `dt_trip_start` | 23,603 | 5.4% |
| After `dt_ata_out` | 5,565 | 1.3% |
| **Outside the window** | **29,168** | **6.7%** |

So `i_gps_ping_count` overstates coverage by ~7% of pings, and in principle a trip whose only
pings arrived pre-dispatch would count as tracked. In that 52-trip sample **no** trip had pings
without having at least one in-window, so the *binary* has held so far — but the sample is 1.2%
of the corpus and it does not validate the *count*.

**Window availability:** `dt_ata_out` is present on **4,077 of 4,457 valid trips (91.5%)**, and
is always after `dt_trip_start` (0 malformed). The remaining **380** need a fallback — use
`dt_trip_ata` (arrival in) as the window end and flag the row.

**Consequence:** the correct definition needs raw pings, which are purged. It is computable for
**62 trips (1.4%)** today. Making it durable requires denormalizing an in-window count at
ingest — see [KPI 3 / B1](#b1--gps-received-cannot-be-measured-correctly-on-existing-trips).

---

### Which table holds trip data

**Authoritative: `tta_trips` + `tta_trip_metrics`.** Both hold 5,882 rows — the raw TTA feed,
one row per trip, split into core columns and provider-computed metrics.

There is also a legacy **`trips`** table with the same 5,882 rows, written by
`_sync_legacy_trip` ([tta_ingestion.py:427](../backend/app/services/tta_ingestion.py#L427)) to
serve the older API surface (Routes, Drivers, Vehicles pages). It is accurate for what it
carries — **0 timestamp mismatches** against the source across all 5,882 rows — but it is
**lossy**:

> `trips` has 48 columns and **not one** of them carries a provider-calculated metric. No
> detention, no moving time, no stoppage, no plant VIVO, no uptime, no speed violations.

**Use `tta_trips` + `tta_trip_metrics` for any new KPI.** Reach for `trips` only when extending
a page already built on it, and know what you cannot see from there.

### Field inventory — feed vs KPI usage

The feed sends **56 keys** per trip, all captured (`raw_json` preserves the original record, so
nothing is lost even when unmapped). Nine are **provider-calculated** metrics — journey
decomposition we get for free and mostly do not use:

| Provider-calculated field | Populated *(of 4,457 valid)* | Avg | Used by a KPI here? |
|---|---|---|---|
| `i_transit_time_min` | 4,456 (100%) | 69.01 h | Only to *validate* KPI 1's formula |
| `i_detention_min` | 4,457 (100%) | **13.70 h** | ❌ **No** |
| `i_moving_time_min` | 4,457 (100%) | 22.21 h | ❌ **No** |
| `i_stoppage_time_min` | 4,457 (100%) | 43.96 h | ❌ **No** |
| **`i_plant_vivo_min`** | **2,284 (51.2%)** | **16.76 h** | ❌ **No** — see below |
| `i_delivery_delta_min` | 4,392 (98.5%) | — | Referenced, not used |
| `d_distance_travelled_km` | 4,453 (99.9%) | — | Lightly (KPI 1 fallback tier) |
| `i_speed_violation` | 4,457 (100%) | 61.5% are zero | ❌ **No** |
| `d_uptime_pct` | 4,387 (98.4%) | 96.66% | ✅ KPI 3 |

**These are already used elsewhere in the product** — `tta_dashboard.py` loads all of them and
publishes `avg_plant_vivo_hours`; `tta_analysis.py` and `drilldown.py` use detention. The gap is
between the feed and *these KPIs*, not between the feed and the app.

#### Plant VIVO is 24.3% of TAT

The one that matters most, because it changes what KPI 1 measures:

| | Hours |
|---|---|
| Avg TAT (`ata − start`) | **69.01** |
| Avg provider transit time | **69.01** — *identical, so transit includes plant time* |
| Avg plant VIVO | **16.76** |
| Avg detention | 13.70 |
| **VIVO as a share of TAT** | **24.3%** |

A quarter of what KPI 1 calls "transit" is the vehicle sitting inside a plant. See
[KPI 1 / B6](#b6--tat-includes-plant-time-vivo-is-243-of-it).

**Availability caveat:** VIVO parses to a value on 51.2% of valid trips. The gap is **not** a
parsing bug — the provider sends the literal string `'NA'` on 3,220 rows. One genuine parser
miss exists (`'1 Days'` with no `HH:MM`, 1 row, returns NULL where it should be 1,440 min) at
[tta_ingestion.py:152](../backend/app/services/tta_ingestion.py#L152).

#### The provider's decomposition does not reconcile

`moving + stoppage` should equal `transit`. It does so within 5 minutes on only **3,346 of 4,456
trips (75%)**, with a mean shortfall of **107 minutes**. Roughly 1.8 h per trip is unaccounted
for in the provider's own breakdown.

Do not present these components as a stacked total without stating the residual — a chart whose
segments do not sum to the whole is the kind of thing a customer notices first.

#### Effectively unusable feed fields

| Field | State |
|---|---|
| `tta_ex_nd`, `det_ex_nd` | 100% NULL after parsing — sent, never populated |
| `final_desc` | 100% NULL |
| `close_remarks` | 100% NULL |
| `route_id` | Sent on only **386 of 5,882 (6.6%)**; ingest writes `0` for the rest, which is why `i_route_id = 0` covers 93% of trips |

---

## KPI 1 — Destination-level TAT against the STD

**Menu:** Route (`/routes` list + `/routes/:origin/:destination` detail)
**Assessed:** 2026-08-26

### Feasibility

**The actual-TAT half is fully feasible.** The measurement is clean and the
formula is confirmed by the data rather than assumed: the provider's
`i_transit_time_min` equals wall-clock `(ata − start)` within 5 minutes on
**4,456 of 4,456** trips where both are present.

**The against-the-STD half is blocked.** There is no standard transit time
anywhere in the product — no column, no table, no config key, and nothing in the
source feed.

Build effort once an STD source exists: **~1 day** for the API and UI (steps 3–6
below). The schema and STD-loading work depends on which option is chosen.

### Blockers

#### B1 — No STD exists *(blocking)*

Searched the full schema, the ORM, all services and the raw feed:

- The only `std` in the repository is `pandas.std()` — standard deviation — in
  [tta_dashboard.py:476](../backend/app/services/tta_dashboard.py#L476).
- The TTA feed carries **56 keys** (read from `raw_json`, present on all 5,882
  rows). None is a standard or norm transit time.
- `tta_ex_nd` and `det_ex_nd` — the two feed keys whose names suggest a TAT norm
  — are mapped at [tta_ingestion.py:371](../backend/app/services/tta_ingestion.py#L371)
  but the provider sends **0 values in 5,882 rows**.

#### B2 — `dt_trip_eta` cannot substitute for an STD *(blocking the obvious shortcut)*

It is a day-granular placeholder, not a lane standard:

| Evidence | Value |
|---|---|
| ETAs that are an exact whole-day multiple of `dt_trip_start` | **5,577 / 5,882 (94.8%)** |
| ETAs that are a flat **+24 h** | **2,770 (47%)** |
| Mean *within-destination* SD of planned TAT (76 lanes, n≥10) | **11.69 h** |
| Lanes where planned TAT is near-constant | 24 of 76 |

**JAMSHEDPUR → CRM BARA** is a 7.6 km lane with a **5.18 h** median actual TAT
and a flat **24.00 h** ETA on all 403 trips (SD 0.0).

Measuring against it yields 89.7% on-time (3,999 / 4,457) — and the provider's
`s_delivery_status` is *exactly* `ata <= eta` (3,999 "On Time" all ata≤eta; 458
"Delay" all ata>eta, zero crossover). It is a tautology on a padded clock, and it
is already what `otd_pct` reports.

#### B3 — A self-derived STD grades every destination at ~85% *(design trap)*

Running the KPI with a P85 baseline STD returns:

| Destination | Trips | STD (h) | p50 actual | Avg actual | Adherence |
|---|---|---|---|---|---|
| GAMHARIA-SANFAB | 75 | 9.82 | 6.70 | 9.95 | 84.0% |
| CRM BARA | 401 | 7.02 | 5.18 | 5.67 | 84.8% |
| ADITYAPUR | 122 | 11.00 | 6.25 | 7.96 | 84.4% |
| JAMSHEDPUR | 231 | 6.72 | 0.92 | 2.98 | 84.8% |
| TCIL-JAMSHEDPUR | 141 | 7.48 | 4.97 | 5.64 | 84.4% |

Every destination lands at 84–85%. This is arithmetic, not operations: if STD is
the 85th percentile of a window, 85% of that window sits below it **by
construction**. The KPI cannot rank destinations — which is the whole point of
putting it in the Route menu.

**Mitigation:** the STD must be **frozen** from one window and applied to a
*later* one. Compute once, store with `effective_from`, grade subsequent trips
against the stored value. Never recompute the STD from the window being graded.
With only ~30 days of history (2026-07-13 → 2026-08-11) there is not yet enough
data to split cleanly into a baseline window and a measurement window.

#### B4 — Thin denominators *(largely REFUTED 2026-08-27 — the denominator was wrong, not the data)*

> **Superseded.** The original version of this blocker measured `measurable_pct` against *all*
> trips to a destination. Once the [valid-trip filter](#the-valid-trip-filter) is applied the
> alarm mostly disappears — the missing trips were void records, not tracking failures.

| Destination | All trips | **Valid** trips | Measurable | % of all *(as first reported)* | **% of valid** *(correct)* |
|---|---|---|---|---|---|
| JCAPCPL_JSR Works | 272 | **16** | 14 | 5.1% ⛔ | **87.5%** ✅ |
| SANAND | 72 | 18 | 18 | 25.0% ⛔ | **100%** ✅ |
| RANJANGAON | 51 | 24 | 24 | 47.1% ⛔ | **100%** ✅ |
| SANSWADI | 53 | 25 | 25 | 47.2% ⛔ | **100%** ✅ |
| DHENKANAL | 116 | 71 | 71 | 61.2% ⛔ | **100%** ✅ |
| RUDRAPUR | 120 | 74 | 74 | 61.7% ⛔ | **100%** ✅ |
| **JSR WORKS PLANTTRY** | 243 | 167 | 87 | 35.8% | **52.1%** ⚠️ |

JCAPCPL_JSR Works looked like the worst case in the corpus at 5.1%. In fact 256 of its 272
records are void; of the 16 real trips, 14 are measurable. It is one of the *better* lanes.

**What survives:** `measurable_pct` is still a required field — but its denominator is **valid
trips**, never all trips. Computed correctly, most destinations sit at 100% and only
**JSR WORKS PLANTTRY** shows a real gap (80 valid trips with no usable TAT), which is worth
investigating on its own.

**The general lesson, which applies to every KPI here:** a ratio whose denominator silently
includes void records measures the booking process, not the operation.

#### B5 — Do not build on `route_summary` *(implementation constraint)*

The Route menu has a split data path. In
[routes_analysis.py](../backend/app/api/routes_analysis.py) the KPI cards and the
list read **`route_summary`**, while time-patterns, top-drivers and recent-trips
query **`trips`** live. They disagree:

| | `route_summary` | live `trips` |
|---|---|---|
| Lanes | 100 | 161 |
| Trips | 1,430 | 4,457 arrived |
| Last refreshed | 2026-08-23 | — |

Compute the new KPI from the live path, or it inherits a stale denominator and a
summary-refresh dependency. *(The 200 rows in `route_summary` are 100 lanes ×
`cnr_id=0` rollup + `cnr_id=540` slice — that duplication is by design, not a
bug.)*

#### B6 — TAT includes plant time; VIVO is 24.3% of it *(raised 2026-08-27)*

The formula below measures `ata − trip_start`. The provider's own `i_transit_time_min` is
identical to it (69.01 h average, both), so **"transit time" here is door-to-door wall clock,
not road time**. Inside it:

| Component | Avg hours | Share of TAT |
|---|---|---|
| Plant VIVO (vehicle in / vehicle out) | **16.76** | **24.3%** |
| Detention | 13.70 | 19.9% |

**Why this matters before an STD is agreed:** if the customer's standard is a *road transit*
norm, comparing it against a TAT that carries 16.76 h of average plant time is comparing two
different quantities, and every lane will breach for reasons the transporter does not control.
If the standard is door-to-door, TAT is the right measure — but a breach still cannot be
diagnosed without the split, because "late" could mean a slow road or a blocked plant.

**Either way the KPI needs the decomposition**, which forces a second change:

> **KPI 1 must move off the legacy `trips` table.** It was scoped against `trips` + `locations`
> because the Route menu reads that path — and that table
> [carries none of the provider-calculated metrics](#which-table-holds-trip-data). Plant VIVO,
> detention, moving and stoppage are invisible from there. Re-scope onto
> `tta_trips` + `tta_trip_metrics`.

**Proposed additions to the formula:**

```
tat_actual_h     = (ata − trip_start) / 60          -- unchanged, door-to-door
plant_time_h     = i_plant_vivo_min / 60            -- NULL on 49% of trips
road_tat_h       = tat_actual_h − plant_time_h      -- only where VIVO is known
```

Report `adherence_pct` against whichever the STD is defined on, and show the split alongside it
so a breach is diagnosable. Where VIVO is `'NA'`, show `road_tat_h` as unavailable rather than
assuming zero plant time — assuming zero would flatter the plant and blame the road.

**Add to the [open question](#open-question):** is the customer's STD door-to-door, or road
transit only? This is now as blocking as the existence of the STD itself.

### Options for the STD

| Option | Verdict |
|---|---|
| **A. Contracted STD master**, imported from the customer | **Recommended.** The only version with commercial meaning. |
| **B. Frozen baseline STD** from a fixed historical window | Honest fallback. Must be labelled "vs Baseline TAT", never "vs STD". Needs more history than exists today (B3). |
| **C. Use `dt_trip_eta` as STD** | **Rejected** — see B2. |

Recommendation: build the pipeline for **A**, seed with **B**, and stamp every
row with its `std_source` so a baseline is never mistaken for a contract.

Coverage if a baseline requires n≥30: **36 destinations**, covering **3,648 of
4,457 (81.8%)** of measurable trips. The remaining 115 destinations need a
fallback tier or an explicit "no STD" state.

### Formula

**Per trip — actual TAT:**

```sql
tat_actual_h = TIMESTAMPDIFF(MINUTE, t.trip_start, t.ata_in) / 60.0
-- qualified: trip_start IS NOT NULL
--        AND ata_in     IS NOT NULL
--        AND tat_actual_h > 0          -- excludes 152 non-positive rows
```

**Per trip — STD resolution** (frozen, effective-dated, first match wins):

```
std_h = COALESCE(
    contracted_std     (cnr_id, destination, asof := t.trip_start),
    frozen_baseline_std(cnr_id, destination, asof := t.trip_start),
    NULL )      -- NULL → excluded from adherence, shown as "no STD", never a pass
```

**Per trip — variance:**

```
tat_variance_h   = tat_actual_h - std_h                    -- signed; + = over STD
tat_variance_pct = (tat_actual_h - std_h) / std_h * 100
within_std       = tat_actual_h <= std_h * (1 + grace_pct/100)
```

**Per destination — rollup:**

```
adherence_pct  = 100.0 * SUM(within_std) / COUNT(measurable)
avg_variance_h = AVG(tat_variance_h)
p85_actual_h   = PERCENTILE(tat_actual_h, 0.85)
slip_h         = p85_actual_h - std_h        -- the number that drives renegotiation
measurable_pct = COUNT(measurable) / COUNT(all trips to this destination)
```

**Baseline STD (Option B), computed once and frozen:**

```
baseline_std_h(destination) = P85( tat_actual_h )   over a fixed prior window, n >= 30
```

P85 rather than mean: the mean is hostage to the long tail — GAMHARIA-SANFAB has
a p50 of 6.70 h and a max of **241.25 h**. P85 encodes "should normally make it",
which is what a carrier will sign. Round to whole days if the output must read as
a commercial commitment.

Fallback tiers for thin destinations:

1. n ≥ 10 → P85, flagged `low_confidence`
2. n < 10 → `std_h = distance_km / fitted_kmph + fixed_handling_h`, fitted on the
   36 dense destinations (`d_distance_travelled_km` is populated),
   `std_source = 'distance_model'`
3. otherwise → NULL, excluded, surfaced as "no STD"

**Card face:** `adherence_pct`, subtitle `avg_variance_h` signed
(`+2.4 h over STD`), footer `n of N measurable`.

### Placement & build steps

| # | File | Change |
|---|---|---|
| 1 | `migrations/schema_lane_std.sql` | New `lane_std` table, keyed `(cnr_id, origin, destination, effective_from)`; columns `std_hours`, `grace_pct`, `std_source ENUM('contracted','baseline','distance_model')`, `sample_n`, `effective_to`. `cnr_id` is mandatory — it is the authoritative tenant scope, and unscoped STDs would leak one consignor's norms into another's view. |
| 2 | `backend/app/services/lane_std.py` | CSV import for contracted STDs; one-shot baseline freeze job; resolver used by the API |
| 3 | [routes_analysis.py:10](../backend/app/api/routes_analysis.py#L10), [:60](../backend/app/api/routes_analysis.py#L60) | Join `lane_std`; return `std_hours`, `adherence_pct`, `avg_variance_h`, `measurable_pct`, `std_source`. Compute from `trips` live — see B5. Add `avg_variance_h` to `allowed_sorts`. |
| 4 | [types/route.ts](../frontend/src/types/route.ts) | Extend `RouteSummaryRow` and `RouteDetail.summary` |
| 5 | [RouteList.tsx:21-33](../frontend/src/pages/RouteList.tsx#L21-L33) | Two sortable columns: `STD`, `TAT vs STD` |
| 6 | [RouteDetail.tsx:40](../frontend/src/pages/RouteDetail.tsx#L40) | Fifth KPI card; register the drill in [drilldown_catalog.py](../backend/app/services/drilldown_catalog.py) so clicking lists the breaching trips |

The card would sit beside the existing **ETA Rate** card, which reads
`eta_success_rate` — the padded-24h tautology from B2 (100.00% on CRM BARA). This
KPI effectively replaces a card that currently means nothing.

### Open question

**Does the customer have contracted STDs per destination?**

- **Yes** → Option A. Send the file; ~1 day of work and this is a strong KPI.
- **No** → Option B, labelled "vs Baseline TAT", and it needs more history before
  the comparison window is meaningful (B3).

---

## KPI 2 — Emerging halt point / potential theft identification

**Menu:** Hotspots (`/tta-hotspots`)
**Assessed:** 2026-08-27

### Feasibility

**Most of this is already built.** A pilferage-hotspot subsystem exists end to end:
coordinate-level stop extraction ([tta_hotspots.py](../backend/app/services/tta_hotspots.py)),
DBSCAN clustering with a 5-term suspicion score
([tta_hotspot_clusters.py](../backend/app/services/tta_hotspot_clusters.py)),
facility-anchor masking, an investigator label queue, an API
([hotspots.py](../backend/app/api/hotspots.py)), a map UI
([TTAHotspots.tsx](../frontend/src/pages/TTAHotspots.tsx)) and MCP tools.

It works. The current top-ranked cluster scores 89.46: 19 stops, 16 vehicles, **8 different
carriers**, 37.9 min median dwell, **8.3 km from the nearest named node**. That is a textbook
pilferage signature and the queue already surfaces it.

**What is missing is precisely the word "emerging."** The score has five terms —
`carriers`, `vehicles`, `isolation`, `dwell`, `night`
([tta_hotspot_clusters.py:414-422](../backend/app/services/tta_hotspot_clusters.py#L414-L422)).
None of them is novelty. `dt_first_seen` / `dt_last_seen` are stored on every cluster but are
never read by the scorer or by any filter.

Adding emergence is **~2 days** of work: a sixth score term, a durable place-history table and
a queue filter. The weights already live in `app_settings` and are tunable without a deploy.

**But it cannot be built on the current corpus** (B1), and the "theft" half can never be
*confirmed*, only ranked (B3).

### Blockers


> **Amendment — the containment is the wrong way round *(2026-08-28, while building [KPI 7](#kpi-7--origin-detention-and-the-geofence-metric-family))*.**
>
> The two components listed above as being *inside* TAT are in fact *outside* it.
> Measured as exact identities on the live DB, not as averages:
>
> | Provider column | Equals | Rows matching |
> |---|---|---|
> | `i_plant_vivo_min` | `dt_booking → dt_trip_start` | 2,661 / 2,661 |
> | `i_transit_time_min` | `dt_trip_start → dt_trip_ata` | 4,456 / 5,881 |
> | `i_detention_min` | `dt_trip_ata → dt_ata_out` | 4,077 / 4,077 |
>
> Plant VIVO **ends** at `dt_trip_start`, exactly where TAT begins. Detention
> **starts** at `dt_trip_ata`, exactly where TAT ends. They are the windows on
> either side of TAT — the four-window model in
> [`docs/learning/tta-gps-pipeline.md`](learning/tta-gps-pipeline.md) L43–48 says
> the same thing. So `road_tat_h = tat_actual_h − plant_time_h` subtracts time
> that was never in the total, and a "share of TAT" for either component is a
> category error whatever the denominator.
>
> (The averages above also do not reproduce: on B6's own population — 4,457
> trips with `s_close_reason LIKE 'DESTINATION REACHED%'` — `ata − trip_start`
> measures **40.89 h**, not 69.01 h, though VIVO at 16.63 h is close to the
> 16.76 h quoted. Not chased further, since the containment point does not
> depend on it.)
>
> **The conclusion survives; the mechanism changes.** TAT really is contaminated
> by facility time, and really does need decomposing — but by the time spent at
> each facility *between* the two stamps, which no provider column exposed. That
> is what the geofence metrics measure, and the split is exact:
>
> ```
> declared transit − true line-haul  ==  origin detention + destination arrival lag
> ```
>
> Verified on every trip where all four are known (19/19, 2026-08-28): both
> sides average 187 min. Pinned by
> `test_geofence.py::test_line_haul_decomposition_is_exact`.
>
> *Status:* the diagnosis B6 asked for now exists, on the ~1% of trips that have
> a fence and surviving GPS. The open question it raises — **is the customer's
> STD door-to-door or road transit?** — is unchanged and still blocking.


#### B1 — The extraction pipeline stopped 28 days ago *(P0, active data loss)*

This is the finding that matters most in this document.

| Fact | Value |
|---|---|
| Stop extraction last ran | **2026-07-30 08:43** (first run 2026-07-29 — it has run **once**) |
| Clusters last rebuilt | 2026-07-30 08:45 |
| `GPS_RETENTION_DAYS` | **10** ([settings.py:91](../config/settings.py#L91)) |
| Trips still needing extraction | **4,320** |
| …of which still recoverable (pings alive) | **62** |
| …of which **permanently lost** | **4,258** |
| Stop events whose source pings still exist | **0 of 15,192** |
| Trips claiming `i_gps_ping_count > 0` with zero pings stored | **5,606** |

The two windows no longer overlap at all:

```
stop events : 2026-07-10 ────────── 2026-07-30
GPS pings   :                              2026-08-01 ────────── 2026-08-24
```

Pings land, sit for 10 days, and are purged by `run_gps_purge`. Extraction was supposed to
convert them into durable `gps_stop_events` rows first — that is the entire stated purpose of
that table ("*it is DURABLE EVIDENCE… these rows survive that*",
[schema_hotspots.sql](../migrations/schema_hotspots.sql)). It has not run since 2026-07-30, so
a month of GPS trails has evaporated unextracted.

**Immediate action, on a clock:** run `scripts/backfill_stop_events.py` to capture the 62
recoverable trips before their 10-day window closes (latest ping 2026-08-24 → purges from
approximately 2026-09-03 under `GPS_RETENTION_MODE='trip_end'`). Then schedule extraction to
run *ahead of* the purge, and make the purge refuse to delete pings for any trip absent from
`gps_stop_extract_log`. The retention window and the extraction cadence are currently
independent, which is the root cause.

#### B2 — No novelty term exists *(the actual KPI gap)*

The score cannot express "this place is new." Consequences:

- A halt point that appeared last week and one that has been used for a year score
  identically, given the same carriers / dwell / isolation / night profile.
- Sorting by `dt_first_seen` is not a substitute — see B5.

This is the part that is genuinely new work, and it is the smallest of the blockers.

#### B3 — "Theft" can never be confirmed, only ranked *(permanent, by data availability)*

There is no loss signal anywhere in the corpus to corroborate a suspicious halt:

| Signal | Availability |
|---|---|
| `trips.load_weight_kg` | **0 of 5,882** |
| `trips.fuel_consumed` | **0 of 5,882** |
| `tta_trip_metrics.s_close_remarks` | **0 of 5,882** |
| `tta_trip_metrics.d_inv_qty` | 5,882 of 5,882 — but this is the **ordered** quantity |

No delivered-vs-invoiced shortage, no weighbridge delta, no seal or door event, no fuel-level
drop. So a halt can be flagged as *anomalous*, never as *theft*.

The existing code is already honest about exactly this — every API response carries a
`disclaimer` field reading "*Anomalous stopping, not theft*"
([hotspots.py:41](../backend/app/api/hotspots.py#L41)) and the map popup says "*Investigation
lead, not evidence of theft*". **The new KPI must inherit that framing.** Naming a dashboard
tile "Theft Cases" over this data would misrepresent what the number is, and the first
wrongly-accused driver ends that credibility permanently.

The unlock, if the customer wants real theft detection, is in
[NEXTGEN_FEATURES.md](NEXTGEN_FEATURES.md): delivered quantity vs invoiced, weighbridge
readings at both ends, or a fuel-tank sensor. Any one of those turns a ranked lead into a
confirmable case.

#### B4 — No ground truth, so precision is unmeasurable

`gps_hotspot_labels` holds **2 rows** — one `investigating` (authored by `claude`), one
`known_facility` (by `analyst`). With 279 clusters in the rollup scope and 2 verdicts, there
is no way to state a false-positive rate for the existing score, let alone for a new novelty
term. Any accuracy claim made today would be invented.

Investigator labels are the training signal for tuning the weights. The queue needs to be
worked before the scoring can be trusted.

#### B5 — The window is too short for "emerging" to mean anything *(same trap as KPI 1 / B3)*

Emergence is a comparison between a baseline window and a recent window. The effective
stop-event corpus spans **2026-07-10 → 2026-07-30 — 20 days**, and the clusters' latest
`dt_first_seen` is 2026-07-23.

| "New" definition | Clusters matching (of 279) |
|---|---|
| First seen in the last 7 days of the corpus | **1** |
| First seen in the last 14 days | **97 (35%)** |

Neither is a signal. With a 20-day corpus, either almost nothing is new or a third of
everything is — the threshold is doing all the work, not the data. This resolves itself once
B1 is fixed and extraction runs continuously; it needs roughly 60–90 days of extracted history
before the baseline window is stable.

#### Not a blocker — cross-rebuild identity is already solved

DBSCAN renumbers cluster ids on every rebuild, which would normally make "is this place new?"
unanswerable. But `s_place_key` (centroid rounded to ~110 m) is **unique across all 279
clusters — 279 distinct keys, zero collisions**, and `gps_hotspot_labels` already keys verdicts
on coordinates for exactly this reason. Emergence state can key off `s_place_key` safely.

Masking is also working: of 15,192 stop events, 4,014 are attributed to an origin, 3,703 to a
destination and 2,579 to a named node, leaving **4,896 (32%) unclassified** — the genuinely
unexplained stops that feed the queue.

### Formula

Emergence is measured **per place**, keyed on `s_place_key`, over two windows:

```
baseline_window = [T − B − R, T − R)      B = 60d  (needs B1 fixed; see B5)
recent_window   = [T − R,      T    ]      R = 14d
```

**Exposure-normalised stop rate.** Raw counts are not comparable across windows — a place looks
"emerging" simply because more trucks started running that corridor. `exposure` = **valid**
trips (see [the valid-trip filter](#the-valid-trip-filter)) whose GPS trail passed within
`CORRIDOR_M` of the centroid in that window. Void records must not inflate the denominator —
they never ran, so they were never exposed to the place:

```
rate_recent = n_recent / max(exposure_recent, 1)
rate_base   = n_base   / max(exposure_base,   1)
```

**Novelty term**, as a Poisson surprise rather than a ratio — low counts make raw ratios
explode, and cluster support starts at just 4 stops:

```
expected_recent = rate_base * exposure_recent
novelty         = 1 − P(X ≥ n_recent | Poisson(expected_recent))     -- 0..1, high = unexpected
```

**Brand-new places** have `rate_base = 0`, so `expected_recent = 0` and `novelty → 1`. Gate them
on support so a single stray standstill does not enter the queue:

```
is_brand_new = (n_base == 0) AND (n_recent >= MIN_STOPS_NEW)          -- MIN_STOPS_NEW >= 4
```

**Qualifier — a new corridor is not a new halt point.** With a single origin and a growing
destination list, any newly-served lane manufactures "new" halt points along its whole length.
Require the corridor to have prior history:

```
require exposure_base >= MIN_CORRIDOR_TRIPS
else classify as 'new_corridor', not 'emerging_halt'
```

**Blend into the existing score** as a sixth term, alongside the five in
[`_score`](../backend/app/services/tta_hotspot_clusters.py#L398). Weights already load from
`app_settings`, so this is tunable without a deploy:

```
terms["novelty"] = novelty
score = 100 * Σ weights[k] * terms[k]      for k in (carriers, vehicles, isolation, dwell, night, novelty)
```

**Queue filter** for the "Emerging" view:

```
is_emerging = exposure_base >= MIN_CORRIDOR_TRIPS
              AND n_recent   >= MIN_STOPS_NEW
              AND (is_brand_new OR novelty >= NOVELTY_THRESHOLD)
```

**Headline KPI:**

```
emerging_halt_points = COUNT(clusters WHERE is_emerging)                    -- in recent_window
                     , split by (brand_new | escalating)
                     , ranked by d_score DESC
```

### Design decision — place identity: proximity, indexed by H3

**Decided 2026-08-27.** Question raised: geohash or H3 for the place key?
**Answer: neither, as the identity.** Use proximity for identity, H3 only as the index.

`s_place_key` today is `f"{lat:.3f},{lng:.3f}"`
([tta_hotspot_clusters.py:497](../backend/app/services/tta_hotspot_clusters.py#L497)) — a
~111 m × 103 m rectangle. That is already a fixed grid, just a hand-rolled one. Measured
against the 279 rollup clusters:

| | |
|---|---|
| Median distance from centroid to a cell edge | **15.8 m** |
| Clusters within 5 m of an edge | 53 (19%) |
| Clusters within 10 m of an edge | 109 (39%) |
| **Median cluster radius** | **150 m** (p90 383 m, max 1,274 m) |
| Clusters whose radius exceeds half a cell | 221 of 279 (**79%**) |
| Cluster pairs within 300 m of each other | **0** |

Two conclusions:

1. **Places are larger than cells.** Median cluster radius 150 m against a ~110 m cell — a
   cell cannot contain a typical halt point. The cell labels the centroid; it does not bound
   the place.
2. **Centroids sit on the lines.** Half are within 16 m of an edge. A routine 20 m drift
   between rebuilds flips the key for ~39% of places, and a flipped key reads as *brand new* —
   manufacturing exactly the false positive this KPI exists to avoid.

Switching grid systems does not fix this; every fixed grid has boundaries. But **zero cluster
pairs sit within 300 m of each other**, so proximity matching at `LABEL_MATCH_M` is unambiguous
on this corpus. `gps_hotspot_labels` already keys verdicts on coordinates for the same reason
("*a label attached to a cluster id would detach itself weekly*").

**Implementation** — the same two-step `_Grid.near()` already uses, where the grid narrows and
haversine decides:

```python
cell       = h3.latlng_to_cell(lat, lng, 10)     # ~130 m hexagons
candidates = h3.grid_disk(cell, 2)               # ~400 m, wider than the 300 m match radius
match      = nearest(place_history, candidates, lat, lng, within_m=LABEL_MATCH_M)
place_id   = match.place_id if match else new_place_id()
```

**H3 over geohash**, for the index: cells are near-uniform globally (a 0.001° cell varies
108 m → 96 m across this corpus's 13.08°N–30.06°N span); all six neighbours are equidistant so
`grid_disk` is a true radius; and res 10 (~114–132 m across) matches the current cell size,
where geohash jumps 153 m (p7) → 38 × 19 m (p8) with nothing between.

**Limitations:** new C-extension dependency; hexagons do not nest exactly, so coarse rollups
are approximate (geohash's one genuine advantage); 12 pentagons exist at icosahedron vertices
(all ocean, irrelevant here); H3 v4 renamed the whole v3 API — pin the version; MySQL 8.0 has
no native H3 type, so store `CHAR(15)` and index it. And proximity matching needs a tie-break
once two history rows fall within 300 m of one candidate — take the nearest, log the runner-up.

**Untested:** the database holds exactly one cluster rebuild, so cross-rebuild identity has
never actually run. The first real test is the second rebuild, after B1 is fixed.

### Cold start — what to ship before the baseline exists

**Decided 2026-08-27.** Question raised: what happens if this goes live with no history?

Run the novelty rules against an empty baseline and `stops_before = 0` for *every* place, so
every place is flagged `BRAND NEW` — including the yard that has been in use for five years.
The logic is not wrong; on day 1 "new to the system" and "new in the world" are
indistinguishable, and no threshold fixes that.

**The KPI has two halves and only one needs history.**

| Half | Signals | History needed |
|---|---|---|
| **Suspicion** (built, running) | carriers, vehicles, isolation, dwell, night | **None** — single snapshot |
| **Novelty** (proposed) | `stops_before` vs `stops_now` | 60–90 days |

A spot 8 km from anywhere where 8 carriers each sit 40 minutes is suspicious *the first time it
is ever seen*. Geometry and carrier diversity carry that on their own. So day 1 is not empty —
it is the existing queue, ranked by score, without a `NEW` badge.

**Middle tier — compare against the fleet, not against the past.** "Does this place get more
stops than it used to?" needs history. "Does this place get more stops than comparable places?"
does not, because the fleet-wide rate exists as soon as any data does:

```
fleet_rate = total_stops_everywhere / total_trucks_passing_everywhere
this_rate  = stops_here / trucks_passing_here
sticky     = this_rate > fleet_rate * K
```

**Use the shrinkage already in this codebase.** `_score` handles thin evidence by pulling a
cluster's night share toward the fleet baseline
([tta_hotspot_clusters.py:399-402](../backend/app/services/tta_hotspot_clusters.py#L399-L402)),
with `NIGHT_PRIOR_K = 5`. The same shape removes the cold-start special case entirely:

```
expected = (K * fleet_rate + stops_before) / (K + trucks_before)
```

With no history `expected` collapses to the fleet rate (the place is judged against its peers);
with months of history the place's own record dominates. One formula throughout — no "have we
started yet" branch.

#### The coverage-gap trap *(specific to this deployment — read before the first run)*

More dangerous than the cold start. The baseline has a **hole**: 2026-07-30 → extraction
restart, purged under B1. A place that was busy all through August has zero *recorded* stops
there, and the arithmetic cannot distinguish "nothing happened" from "we were not looking."

**Every place active during the hole will flag `BRAND NEW` on the first run** — roughly a month
of false theft leads, delivered on day one of the feature.

```
COVERAGE_GAP = (2026-07-31, extraction_restart_date)
if baseline_window overlaps COVERAGE_GAP:
    skip novelty scoring          # rank by suspicion only, no NEW badge
```

Simplest safe version: do not let the baseline window begin before the restart date. The July
data is lost as a baseline, but it is only 20 days and already stale — a cheap trade against
inventing a month of novelty.

#### Rollout

| Stage | When | Ships |
|---|---|---|
| 1 | Now, after B1 | Existing queue ranked by suspicion. No novelty, no `NEW` badge. |
| 2 | Week 2–3 | Fleet-relative stickiness. Sharper ranking, still no `NEW` badge. |
| 3 | Month 3 | True novelty, baseline starting **after** the coverage gap. |

Shipping stage 3 on day 1 spends the queue's credibility on 279 false alerts. Once an
investigator learns the badge is noise they stop reading it, and that trust does not come back.

### Placement & build steps

Stage numbers refer to the [rollout](#rollout) above.

| # | Stage | File | Change |
|---|---|---|---|
| 0 | **1** | `scripts/backfill_stop_events.py` | **Run now** — capture the 62 recoverable trips (B1) |
| 1 | **1** | `backend/app/services/db_maintenance.py` | Make `run_gps_purge` skip trips absent from `gps_stop_extract_log`; schedule extraction ahead of the purge. Root cause of B1. |
| 2 | **1** | `config/settings.py` | `EXTRACTION_RESTART_DATE` — the coverage-gap boundary. Every window calculation below reads it; nothing may look back past it. |
| 3 | **2** | `migrations/schema_place_history.sql` | New `gps_place_history` — `(place_id, s_place_key, h3_r10, cnr_id, d_lat, d_long, window_start, i_stops, i_trips, i_exposure, dt_first_seen, dt_computed)`, append-only. Makes "first seen" durable across cluster rebuilds **and** ping purges, the same argument `gps_stop_events` already makes. |
| 4 | **2** | `backend/app/services/tta_hotspot_clusters.py` | Resolve `place_id` by proximity, indexed by H3 — see [Design decision](#design-decision--place-identity-proximity-indexed-by-h3). Requires the `h3` dependency. |
| 5 | **2** | [tta_hotspot_clusters.py:433](../backend/app/services/tta_hotspot_clusters.py#L433) | Compute per-window stop/exposure counts in `_build_scope`; write `gps_place_history`; compute the fleet-relative `sticky` term |
| 6 | **2** | [tta_hotspot_clusters.py:398](../backend/app/services/tta_hotspot_clusters.py#L398) | Sixth score term, shrunk toward the fleet rate so it degrades safely with no history; add its weight to `DEFAULT_WEIGHTS` |
| 7 | **3** | `backend/app/services/tta_hotspot_clusters.py` | Enable true novelty: **guard on the coverage gap** — if the baseline window overlaps it, skip novelty and emit no `NEW` badge |
| 8 | **3** | `migrations/` (alter `gps_stop_clusters`) | Persist `b_is_emerging`, `d_novelty`, `i_stops_recent`, `i_stops_base` for the read path |
| 9 | **3** | [hotspots.py](../backend/app/api/hotspots.py) | `?emerging=true` filter; carry `novelty` in `s_components`; keep the existing `disclaimer` (B3) |
| 10 | **3** | [TTAHotspots.tsx](../frontend/src/pages/TTAHotspots.tsx) | "Emerging" tab + `NEW` badge; show baseline coverage ("*based on 34 of 60 days*") so a thin baseline is visible, not implied |

**Naming:** ship this as **"Emerging Halt Points"**, not "Theft Cases" — see B3.

### Open questions

1. **Why did extraction stop after one run on 2026-07-30?** Was it ever scheduled, or run by
   hand? This determines whether the fix is a cron entry or a bug. *(B1)*
2. **Can the customer supply delivered quantity or weighbridge readings?** That is the
   difference between a ranked lead and a confirmable theft case. *(B3)*
3. **Who works the investigator queue?** Without labels the weights cannot be tuned. *(B4)*

---

## KPI 3 — Overall GPS performance / transporter / lane / region

**Menu:** GPS Network (`/tta-network`)
**Assessed:** 2026-08-27
**Design already exists:** [2026-08-24-gps-performance-tab-design.md](superpowers/specs/2026-08-24-gps-performance-tab-design.md)
(501 lines, status *awaiting review*, 12 open questions)

This entry does **not** restate the design. It validates the design's assumptions against live
data and records what changes as a result.

### Feasibility

**The design is sound and most of it ships today.** The metrics split cleanly by one criterion:
*does this metric survive the GPS ping purge?*

All figures below apply the [valid-trip filter](#the-valid-trip-filter) — **population 4,457**,
not 5,882.

> **Caveat on the tile figures below.** They use `i_gps_ping_count > 0`, which is a *proxy* —
> the correct definition is pings inside `[dt_trip_start, dt_ata_out]` and is not computable on
> this corpus (B1). The proxy overstates coverage by ~7% of pings. Treat these as an upper bound
> on tracking health.

| Metric | Status | Measured 2026-08-27 *(valid trips, proxy)* |
|---|---|---|
| Tracked trips % | ⚠️ | **99.64%** (4,441 / 4,457) — upper bound |
| GPS not received (dark) | ⚠️ | **16 trips** — lower bound |
| Degraded trips | ✅ | **96 trips** |
| Silent vehicles | ✅ | **2 vehicles** |
| Avg uptime % | ✅ | **96.66%** over 4,387 of 4,457 (**98.4%** coverage) |
| Transporter scorecard (the above, grouped) | ⚠️ | Works, but the grouping key is broken — see B3 |
| **Late GPS start % / avg start lag** | ⛔ | **Not computable historically** — see B1 |
| Region attribution via learned map (Option A) | ⛔ | 31 of 161 destinations reachable — see B4 |
| Region attribution via pincode (Option B) | ✅ | `i_cne_pin` **97.7% valid** — see B4 |

Four of the five headline tiles read from `i_gps_ping_count` and `d_uptime_pct`, both of which
are durable — the counter is denormalized at ingest and the uptime is provider-supplied. They
survive the purge. Everything that needs a raw ping timestamp does not.

#### Effect of the valid-trip filter *(this KPI changes more than any other)*

> Figures first reported on 2026-08-27 without the filter are **superseded**.

| Tile | Unfiltered *(superseded)* | **Valid trips only** |
|---|---|---|
| Population | 5,882 | **4,457** |
| Tracked % | 96.36% | **99.64%** |
| **GPS not received** | **214** | **16** |
| Degraded | 96 | **96** (unchanged) |
| Avg uptime | 96.66% | **96.66%** (unchanged) |
| Uptime NULL | 1,495 (25.4%) | **70 (1.6%)** |
| **Silent vehicles** | **25** | **2** |

**93% of the "dark trips" were void records.** The headline exception list goes from 214 to
**16** — a number small enough to investigate individually, which is what an exception list is
for. Silent vehicles drops from 25 to 2, and those 2 are a genuine hardware lead rather than a
statistic.

The unchanged rows are informative too: every degraded trip was already a valid trip, so that
tile was never contaminated. And the uptime-coverage worry largely evaporates — the 25% of
trips missing an uptime value were overwhelmingly void records, leaving **98.4%** coverage on
the population that matters.

### Blockers

#### B1 — "GPS received" cannot be measured correctly on existing trips

Both halves of the customer's ask land here:

- **"any placed GPS data not received"** — correctly means *no pings between `dt_trip_start` and
  `dt_ata_out`* (see [the journey window](#gps-received--the-journey-window)). Needs raw pings.
- **"GPS on time at transporter level"** — needs `MIN(dt_message)` per trip. Needs raw pings.

The spec anticipated the denormalization (§7.1, `dt_first_ping` / `dt_last_ping`) and flagged the
backfill as expensive (R2). The backfill is not expensive — it is **impossible for 99% of trips**:

| | |
|---|---|
| Trips claiming pings (`i_gps_ping_count > 0`) | 5,668 |
| Trips with pings still stored | **62** |
| **Backfill impossible** | **5,606** |

Same root cause as [KPI 2 / B1](#b1--the-extraction-pipeline-stopped-28-days-ago-p0-active-data-loss):
`GPS_RETENTION_DAYS = 10`, and nothing captured the derived facts before the purge ran.

**The fix is one ingest-time change, and it must land before anything else.** Three columns on
`tta_trips`, maintained where `i_gps_ping_count` already is
([tta_ingestion.py:668](../backend/app/services/tta_ingestion.py#L668)):

```sql
ALTER TABLE tta_trips
  ADD COLUMN i_pings_in_window INT      NULL,   -- pings in [dt_trip_start, dt_ata_out]
  ADD COLUMN dt_first_ping     DATETIME NULL,   -- first ping in window  -> start lag
  ADD COLUMN dt_last_ping      DATETIME NULL;   -- last ping in window   -> tail coverage
```

Three integers per trip make the correct definition **durable through the purge**, which is what
`i_gps_ping_count` should have been and is not. Everything else in this KPI then works
regardless of retention.

**Consequence for now:** ship the tiles on `i_gps_ping_count` as a documented proxy, labelled as
such, and ship the scorecard **without** the on-time columns. Both become correct for trips
ingested after the change. July and August are unrecoverable either way.

#### B2 — `d_uptime_pct` contradicts `i_gps_ping_count` *(answers spec Q2, refutes its assumption)*

The spec assumed uptime is "journey tracking %, NULL on dark trips, excluded from the average."
Two of those three are wrong.

| Check *(valid trips)* | Result |
|---|---|
| Dark trips (0 pings) | **16** |
| …carrying a non-NULL uptime | **12 (75% of them)** |
| …reporting **exactly 100.00%** uptime | **6** |
| Trips anywhere with `d_uptime_pct = 0` | **0** |
| NULL uptime | 70 (1.6%) |

A trip with zero pings reporting 100% uptime is a direct contradiction — all are
`c_trip_status = 'Close'` and all pass the valid-trip filter (7 `DESTINATION REACHED`, 4
`BY PIN`, 1 `INPUT BY CSD`), so these are completed real journeys, not in-flight or void
records. Either the ping counter or the provider's uptime is wrong, and nothing in the data
says which.

**The valid-trip filter made this blocker sharper, not weaker.** Unfiltered it was 12 of 214
dark trips (6%) and easy to dismiss as noise. Filtered, it is **12 of the 16 remaining dark
trips — 75% of the entire exception list contradicts itself.** The exception list is the
deliverable here, and three quarters of it is unreliable.

The `BY PIN` cases hint at the mechanism: arrival was confirmed by PIN entry, which is what you
do *when GPS is not working*. But then uptime should read low, not 100%.

**Consequences:**

1. The "Degraded" tile stays, but define it as **provider-reported uptime below threshold**, not
   as tracking coverage. Word the tooltip accordingly.
2. Ship the **reconciliation exception list** — trips where `i_gps_ping_count = 0` and
   `d_uptime_pct > 0` — as a first-class part of this tab, not a footnote. Twelve rows today,
   and it is the cheapest possible check on whether the feed and the counter are drifting apart.
3. Resolve the 12 with the provider before publishing a "GPS not received" figure of 16. Twelve
   of those sixteen are disputed by the provider's own field.
4. Spec Q2 is now **answered by data, not assumption** — update the spec.

*(The avg-uptime denominator caveat from the first draft is withdrawn — coverage is 98.4% on
valid trips, not 74.6%.)*

#### B3 — `s_trans_name` is not a safe grouping key for an accountability table

The scorecard groups on `s_trans_name` (spec §5.2). The same company appears more than once:

| Grouped name | Valid trips | Dark % | *(unfiltered, superseded)* |
|---|---|---|---|
| `MANORATH SERVICES PRIVATE LTD.` | 104 | **4.8%** | *121 trips, 12.4%* |
| `M/s Manorath Services Private Ltd.` | 107 | **0.9%** | *421 trips, 25.7%* |

One transporter, two rows, two different verdicts. On a table whose stated purpose is "an
accountability list rather than a directory", that is a correctness bug — the number is split
and the company appears twice in a worst-first sort.

**The valid-trip filter also reordered the entire scorecard.** Unfiltered, the `M/s` spelling
led the table at 25.7% dark across 421 trips and read as a damning accountability finding. It
has **107 valid trips at 0.9% dark** — 314 of its records were void. The other spelling is now
the worse of the two. Any conclusion drawn from the unfiltered scorecard was wrong.

That the two spellings show different valid-trip profiles (104 vs 107 trips, 4.8% vs 0.9% dark,
and very different void rates) leaves open whether they are genuinely one company or two
entities with similar names. Confirm before merging them — the fix below assumes one.

**`i_trans_id` is not the fix — it is worse.** 78 distinct ids against 49 distinct names, and
`i_trans_id IS NULL` spans **12 different transporter names across 83 trips**. Also present:
`NITIN ENTERPRISES NITIN ENTERPRISES` (name duplicated in the source field).

**Fix:** group on a normalised name — uppercase, strip `M/s`, punctuation and whitespace. That
collapses 49 → 46. Store the normalised key alongside the display name so the UI still shows
something readable. This is a prerequisite for the scorecard, not a nice-to-have.

#### B4 — Region attribution: the spec's recommendation must be inverted

Spec §6 recommends **Option A** (learn destination→state from the last ping of tracked trips),
with **Option B** (pincode prefix) as fallback. The data says the opposite.

| | |
|---|---|
| Destinations total | 161 |
| Destinations reachable by Option A (have a live-ping trip) | **31 (19%)** |
| `i_cne_pin` valid 6-digit (Option B input) | **5,749 / 5,882 (97.7%)** |
| `i_cne_pin` = 0 | 133 |

Option A needs the last ping's `s_wpnt1_st_abbr`, and pings survive for only 62 trips covering
31 destinations. The learned map would leave 81% of destinations in `UNK` — and spec R4 already
warns that `UNK` is "possibly the worst region we have."

**Revised recommendation: Option B first, Option A as the enrichment tier** once ping retention
is fixed and coverage rebuilds. Order the fallback chain pincode → learned → `UNK`. Keep the
`UNK` bucket visible either way.

The one surviving asset is `gps_state_agg` — 23 states, 3,186 trips, 2.8M pings, built when more
pings existed and durable since. It is useful for state-level *activity*, but it carries no
destination dimension, so it cannot seed the learned map.

### Answers to the spec's open questions

Four of the twelve are now settled by measurement rather than assumption:

| Q | Spec assumption | Measured verdict |
|---|---|---|
| **Q2** — does `d_uptime_pct` mean what we think? | journey tracking %, NULL on dark trips | ❌ **Refuted.** 12 dark trips carry uptime, 6 at 100%. No trip ever reports 0. 25.4% NULL. See B2. |
| **Q6** — is `i_cne_pin` populated? | unverified | ✅ **Yes** — 97.7% valid 6-digit, 133 zeros. Option B is viable and should lead. |
| **Q7** — degraded threshold `< 50` | assumed 50% | ⚠️ Only **101 trips** fall in the 0–50 band at all, and 3,601 sit at exactly 100. The distribution is bimodal, so any threshold between 50 and 90 selects nearly the same rows. 50 is fine — the choice barely matters. |
| **Q8** — transporter × region cross-tab? | assumed separate | ⚠️ Reconsider. With B3's name collision and B4's attribution gap, "fine nationally, dark in one state" is the finding most at risk of being missed. Cheap to add a slice now. |

Q1, Q3, Q4, Q5, Q9–Q12 remain business decisions and still need the customer.

### The plan — four dimensions over one aggregate

The customer asked for GPS performance **overall, by transporter, by lane, and by region**.
Lane is new since the spec (§5 covers overall / transporter / region only).

#### One metric set, four cuts

Every dimension answers the same five questions. Only the `GROUP BY` changes:

| Metric | Definition *(all over valid trips)* |
|---|---|
| Tracked % | `i_pings_in_window > 0` ÷ trips |
| GPS not received | `COUNT(*) WHERE i_pings_in_window = 0` |
| Degraded % | `i_pings_in_window > 0 AND d_uptime_pct < 50` ÷ tracked |
| Late GPS start % | `dt_first_ping > dt_trip_start + LATE_START_MIN` ÷ tracked |
| Avg start lag | `AVG(dt_first_ping − dt_trip_start)`, clamped at 0 |

| Cut | Group by | Cardinality |
|---|---|---|
| **Overall** | — | 1 |
| **Transporter** | normalised transporter name (B3) | 46 |
| **Lane** | `s_dest_node_name` — single origin, so lane ≡ destination | 161 |
| **Region** | state, **derived from lane** (below) | ~23 |

#### Region derives from lane — do not store it separately

The spec stores a `state` slice alongside `transporter` (§7.2). With lane now in scope that is
redundant, and worse, it creates two places where a trip's region is decided.

Instead: keep a small `lane_region` map (`destination → state`, ~161 rows, populated per
[B4](#b4--region-attribution-the-specs-recommendation-must-be-inverted)'s pincode → learned →
`UNK` chain), and derive region at read time by joining lane rows to it.

Three things fall out of that:

1. **Region always equals the sum of its lanes.** Impossible for the two views to disagree,
   because there is only one set of stored numbers.
2. **Attribution lives in one table.** Improving the map fixes every historical region figure at
   once — no aggregate rebuild.
3. **Lane comes free**, which is the dimension just requested.

Cost is a join over ~161 rows per period. Negligible.

Revised `gps_health_agg` key: `(cnr_id, period, transporter, lane)` with `''` meaning "all",
storing the three slices `(transporter, '')`, `('', lane)`, `('', '')`. Same foldable-quantities
rule as the spec — every column a count or a sum, never a ratio, never a median.

#### Where each cut goes in the UI

| Section | Content |
|---|---|
| **Overall** | Five KPI tiles + weekly dark-rate trend |
| **Transporter** | Scorecard, worst-first, drills to that transporter's dark trips |
| **Lane** | Same columns grouped by destination; reuses [KPI 1](#kpi-1--destination-level-tat-against-the-std)'s destination dimension, so a lane can be read for TAT and GPS side by side |
| **Region** | Highlights strip (fires only on genuine outliers, per the customer's "if any") + full state table, both derived from the lane rows |

### Build order

| # | Step | Gate |
|---|---|---|
| 1 | `i_pings_in_window`, `dt_first_ping`, `dt_last_ping` on `tta_trips`, maintained at ingest | **Do first** — B1; without it nothing below is correct going forward |
| 2 | Fix the GPS purge so it cannot outrun extraction | KPI 2 / B1, same root cause |
| 3 | `lane_region` map table + pincode→learned→UNK resolver | B4 |
| 4 | Normalised transporter key | B3 |
| 5 | `gps_health_agg` keyed `(cnr_id, period, transporter, lane)`, into `refresh_network_aggregates()` | — |
| 6 | Three read endpoints per spec §8, plus a lane endpoint | — |
| 7 | Drill-down `gps` domain per spec §9, masks updated to `i_pings_in_window` | — |
| 8 | Frontend per spec §10, plus the lane section | — |

Steps 1 and 2 are worth doing even if this KPI is deferred — they stop ongoing data loss.

#### Amendments to the existing spec

| # | Amendment | Origin |
|---|---|---|
| 1 | "GPS received" means in-window pings, not `i_gps_ping_count > 0`. Add the three ingest columns. | B1 |
| 2 | Ship without Late-start % and Avg start lag until step 1 has accrued history. | B1 |
| 3 | Reword "Degraded" as provider-reported uptime; ship the ping/uptime reconciliation list as a first-class section — 12 of the 16 dark trips contradict themselves. | B2 |
| 4 | Group on a **normalised** transporter name, not `s_trans_name` or `i_trans_id`. | B3 |
| 5 | Region chain becomes **pincode → learned → UNK**. | B4 |
| 6 | Replace the `state` slice with a `lane` slice; derive region via `lane_region`. | new ask |
| 7 | Never infer GPS health from closure method. | customer clarification |

Also note spec **R3** — it flags that a derived-metrics migration from 2026-08-22 is still
unrun. That is still true, and this tab adds two more bootstrap entries on top of it.

### Open question

**Q1 from the spec is still the one that matters most:** is "placement" really the trip record?
Every "GPS not received" number here counts valid `tta_trips` rows with `i_gps_ping_count = 0` —
**16 trips**. If the source system can place a vehicle without creating a trip row, that 16 is
the wrong number and the section understates the failure the customer asked about.

The valid-trip filter raises the stakes on this. At 214 the figure had slack in it; at **16** it
is small enough that a single missing placement category would change it by a large percentage.
And 12 of those 16 are already disputed by B2 — so the honest current answer to "how many
placed trips got no GPS?" is **somewhere between 4 and 16**, pending Q1 and the provider
reconciliation.

---

## KPI 4 — Carbon footprint — trip and transporter

**Menu:** Trips (`/trips/:id`) + Transporters (`/transporters`, `/transporters/:name`)
**Assessed:** 2026-08-27
**Design:** [2026-08-27-carbon-footprint-design.md](superpowers/specs/2026-08-27-carbon-footprint-design.md)

### Feasibility

**Nothing exists.** `carbon`, `co2` and `emission` return **zero matches** across the
repository. This has never been built.

**But the KPI splits cleanly in two, and only one half is blocked.**

| Half | Question it answers | Status |
|---|---|---|
| **Absolute CO₂e** — per trip, per transporter, fleet | "How much carbon did we emit?" | ✅ **Ships today** |
| **Carbon efficiency** — per-carrier intensity | "Which transporter is greener?" | ⛔ **Blocked** — B1, B3 |

The absolute half works because the one input that matters is present and trustworthy:
`d_distance_travelled_km` is populated on **4,453 of 4,457 valid trips (99.9%)**, totalling
**1,964,040 km**, and it survives a sanity check — implied fleet speed is **35.5 kmph**, with
only **26 trips (0.6%)** above 60 kmph.

**Modelled output, computed end to end** *(measured 2026-08-27, [formula](#formula) below,
`idle_fraction = 0.20`)*:

| | tonnes CO₂e |
|---|---|
| Driving | **1,636.3** |
| Idling | **95.5** |
| **Total, 29-day window** | **1,731.8** |

**Roughly 70% of the machinery already exists.** [`_build_cost_section`](../backend/app/services/tta_analysis.py#L531)
already computes per-trip fuel litres for the journey cost model, and
[`tta_config.py`](../backend/app/services/tta_config.py#L14) already stores its parameters as
UI-editable rows in `app_settings`. This KPI reuses that pattern rather than inventing one.

Build effort: **~2 days** for the schema, service, API and two UI surfaces.

### Blockers

#### B1 — No payload weight exists anywhere *(blocking the standard metric)*

The metric an auditor or a customer's Scope 3 team will ask for is **gCO₂e per tonne-km**
(ISO 14083 / GLEC). Every input to it is missing:

| Field | State *(valid trips)* |
|---|---|
| `d_inv_qty` | Present on **4,457 of 4,457** — and **every value is 0.00** |
| `s_material_desc` | **100% NULL** |
| `trips.load_weight_kg` | **0 of 5,882** |
| `trips.fuel_consumed` | **0 of 5,882** |
| `c_trip_type` (laden / empty) | **100% NULL**; `s_trip_type_desc` is only `'INVOICE TRIP'` or NULL |

`d_inv_qty` is the trap here. It is populated on every row, so a query that checks
`IS NOT NULL` will pass — but the column holds nothing but zeros. This is the same shape as
[KPI 1 / B1](#b1--no-std-exists-blocking)'s `tta_ex_nd`: a field that is *sent* but never
*filled*.

**Consequence:** no tonne-km, ever, on this data. Do not publish one — a fabricated
denominator is worse than an absent metric.

#### B2 — Vehicle type carries no tonnage *(constrains the factor table)*

`s_asset_type` is the only vehicle descriptor available, and it is a class label, not a
specification:

| | |
|---|---|
| Distinct values | **42** |
| `TRAILER` + `HEAVY VEHICLE` | **3,962 trips — 81.1% of km** |
| NULL | **114 trips (3.2% of km)** |
| Values carrying a parseable model code (`NNNN`) | **111 trips (2.5%)** |
| `s_asset_make` / `s_asset_model` populated | **52 / 72 of 4,457 (1.2% / 1.6%)** |
| `trailer_type` on `vehicles` | **100% NULL** |

There is no GVW column, no axle count and no capacity anywhere. `TRAILER` covers everything
from a 25 t to a 49 t articulated unit.

**Not a blocker — the mapping is at least stable.** Verified: **zero assets carry more than one
`s_asset_type`**, so an `asset_type → class` map cannot drift under a vehicle.

The `NML-BB-4023-2020-40-SW` style codes do encode tonnage in Indian truck-model convention
(`4023` = 40 t GVW, `5530` = 55 t), but at 111 trips they are not worth a parser yet. Record
the convention and revisit if the customer supplies a vehicle master.

#### B3 — Intensity (g/km) restates vehicle mix, not efficiency *(the finding that reframes the KPI)*

This is the one that changes what may be shipped.

Computed per-transporter intensity across all 47 carriers:

| | g CO₂e / km |
|---|---|
| Minimum | **705** |
| Maximum | **893** |
| Mean | 825 |

**Those bounds are exactly the `RIGID_HEAVY` (705) and `ARTIC` (893) class factors.** They must
be: with no payload and no measured fuel, a carrier's intensity is a distance-weighted average
of the factors of the classes it runs, and nothing else. The metric has **no** behavioural
content — not driving style, not routing, not load utilisation.

**Consequence:** a per-carrier g/km number may be shown as a *fleet-composition* indicator and
must never be labelled efficiency, "greenest carrier", or anything a procurement decision could
rest on. Ranking carriers on it ranks them by how many trailers they own.

This is the carbon analogue of [KPI 1 / B3](#b3--a-self-derived-std-grades-every-destination-at-85-design-trap):
a number that looks like a ranking but is arithmetic restating its own inputs.

#### B4 — Idle emissions are unverifiable and move the total by a fifth

There is no ignition on/off flag in the corpus — `NEXTGEN_FEATURES.md` already lists it as a
missing signal. So an engine idling at a dhaba and one parked overnight are indistinguishable,
and stoppage time is all we have: **118,930 stopped hours** across 4,457 valid trips (26.7 h
average per trip).

What that assumption is worth:

| `idle_fraction_of_stoppage` | Idle CO₂e | Share of total |
|---|---|---|
| **1.00** — the current cost model's implicit assumption | **477.3 t** | **22.6%** |
| **0.20** — proposed default | **95.5 t** | **5.5%** |

The existing cost model charges 1.5 L/h across *all* stopped hours, i.e. fraction 1.00. That is
almost certainly wrong — it assumes engines run through every rest — and it is currently
inflating the rupee figures on the trip analysis page by the same proportion.

**Consequence:** idle CO₂e ships as a **separate, labelled line**, never folded into the
headline, with the fraction exposed as an editable parameter. Fixing the fraction also changes
existing cost figures; that is a deliberate correction, not a side effect, and should be called
out when it ships.

#### B5 — Transporter names split real carriers *(inherited, affects the rollup)*

The transporter API keys on **name** ([transporters.py:52](../backend/app/api/transporters.py#L52)),
not `i_trans_id`. On valid trips: **47 distinct names against 76 distinct `i_trans_id` values.**

Grouping by name is right more often than not — it correctly merges the 3 ids belonging to
VIRK CARGO MOVERS. But it splits carriers that appear under two spellings:

| Carrier | Rows it produces | Trips |
|---|---|---|
| SAIZAR | `SAIZAR Enterprise Pvt. Ltd.` / `SAIZAR ENTERPRISES PVT. LTD` | 238 / 51 |
| Western Carriers | `WESTERN CARRIERS (INDIA) LIMITED` / `M/s Western Carriers (India) Ltd. .` | 58 / 53 |
| Manorath | `M/s Manorath Services Private Ltd.` / `MANORATH SERVICES PRIVATE LTD.` | 107 / 104 |

Split SAIZAR reports **247.7 t** and **73.6 t** instead of one carrier at ~321 t — a
third of its footprint filed under a second name.

**This is pre-existing and product-wide, not carbon's to fix.** Appendix A already records
49 names normalising to 46. Carbon must group the same way the rest of the product does, or the
carbon page will list different carriers than the transporter page. Note the caveat on the UI
and raise the normalisation separately.

#### B6 — 282 trips travelled zero kilometres

| | Trips |
|---|---|
| `d_distance_travelled_km = 0` | **282** |
| …of which had GPS pings | 266 |
| …of which report moving time > 0 | **61** |
| `d_distance_travelled_km IS NULL` | 4 |

Sixty-one trips claim moving time against zero distance, which is self-contradictory. All 282
pass the valid-trip filter, so they are real closed journeys.

**Consequence:** they earn zero driving CO₂e but non-zero idle CO₂e, and they must be excluded
from every intensity denominator — a per-km rate over zero km is undefined, and silently
dropping them from the numerator instead would understate the fleet.

#### B7 — A 29-day window cannot be annualised

Valid trips span **2026-07-13 → 2026-08-11**. The 1,731.8 t figure is 29 days of activity for
one consignor scope. Multiplying by 12.6 to reach an annual number would assume a flat seasonal
profile that nothing in the data supports.

**Consequence:** label every total with its window. No annual projection until at least a full
year of history exists.

#### Not a blocker — distance quality is good

Worth recording because the whole KPI rests on it:

| Check | Result |
|---|---|
| Implied fleet speed (`Σ km ÷ Σ moving h`) | **35.5 kmph** — plausible for Indian highways |
| Trips implying > 60 kmph | **26 (0.6%)** |
| Trips implying > 90 kmph | 11 |
| Trips over 3,000 km | **0** |

#### Not a blocker — but it dictates the transporter view

Distance is strongly bimodal: **p50 = 22.3 km, p75 = 754.8 km, p90 = 1,606.2 km.** Half the
fleet does in-plant shuttling and half does cross-country haulage.

| Haul band | Trips | km | Driving CO₂e | Share of emissions |
|---|---|---|---|---|
| Shuttle < 50 km | 2,227 (50%) | 23,694 | **19.4 t** | **1.2%** |
| Regional 50–500 km | 742 | 236,867 | 190.3 t | 11.6% |
| Long-haul > 500 km | 1,202 (27%) | 1,703,478 | **1,426.6 t** | **87.2%** |
| Zero km | 282 | 0 | 0 | 0% |

**Half the trips produce 1.2% of the carbon.** A transporter league table on total CO₂e ranks
carriers by how much long-haul they win, not by anything they control — so the rollup must
segment by haul band, not present one undifferentiated total.

### Formula

**Per trip** — direct activity × factor, no fuel intermediate:

```
class_code       = asset_type_class_map[ s_asset_type ]        -- 'UNKNOWN' if unmapped
driving_co2e_kg  = d_distance_travelled_km × g_co2e_per_km(class_code) / 1000
idle_co2e_kg     = (i_stoppage_time_min / 60)
                   × idle_fraction_of_stoppage                 -- default 0.20 (B4)
                   × g_co2e_per_idle_h(class_code) / 1000
total_co2e_kg    = driving_co2e_kg + idle_co2e_kg
co2_method       = 'class_distance'                            -- tier stamp, see below
```

**Seed factors**, derived from the existing cost model's 4.0 kmpl at 2.68 kg CO₂/L so that
carbon and cost start in agreement:

| `class_code` | Raw `s_asset_type` | Trips | g/km | g/idle-h |
|---|---|---|---|---|
| `ARTIC` | `TRAILER` | 2,534 | 893 | 4,020 |
| `RIGID_HEAVY` | `HEAVY VEHICLE` | 1,428 | 705 | 4,020 |
| `CODED` | 35 model-coded values | 259 | 838 | 4,020 |
| `UNKNOWN` | NULL | 114 | 838 | 4,020 |
| `RIGID_MED` | `TRUCK` | 49 | 536 | 3,200 |
| `LCV` | `LIGHT VEHICLE`, `TATA 407` | 42 | 335 | 2,144 |
| `TIPPER` | `HYVA`, `DUMPER` | 31 | 705 | 4,020 |

`g/km = 1000 ÷ kmpl × 2.68`. The derived values land inside the commonly cited GLEC/DEFRA ranges
for the same classes (articulated HGV ≈ 800–950 g/km, LCV ≈ 250–350 g/km), which is the only
external validation available without measured fuel.

> **Not measured here.** Those comparison ranges and the litre factors below are from general
> reference, not from a source document held in this project — the only figures in this entry
> that were not read out of `smart_truck`. Confirm them against the current published
> DEFRA / GLEC tables, and record the edition, before publishing any number externally.

**Emission factor**, configurable, stamped on every result:

| Basis | kg CO₂e / L diesel | Use |
|---|---|---|
| Tank-to-wheel (combustion only) | **2.68** | Internal dashboards — the default |
| Well-to-wheel (adds upstream refining and transport) | **3.29** | Scope 3 Category 4 reporting |

**Per transporter — rollup**, grouped on `s_trans_name` to match the existing API (B5):

```
total_co2e_t    = SUM(total_co2e_kg) / 1000                    -- the inventory number
intensity_g_km  = SUM(driving_co2e_kg) × 1000 / SUM(km)        -- km > 0 only (B6)
                                                               -- LABEL: fleet mix, NOT efficiency (B3)
by_haul_band    = the above, split shuttle / regional / long-haul
```

**Method tier**, written on every row from day one so the blocked halves can slot in later
without an API or UI change:

```
co2_method = 'measured_fuel'    if fuel_consumed  present     -- tier 1, 0 rows today (B1)
           | 'payload_tkm'      if load_weight_kg present     -- tier 2, 0 rows today (B1)
           | 'class_distance'                                 -- tier 3, all 4,457 rows today
```

### Placement & build steps

| # | File | Change |
|---|---|---|
| 1 | `migrations/schema_carbon.sql` | `emission_class` (7 rows) + `asset_type_class_map` (42 rows), seeded from the table above |
| 2 | `backend/app/services/carbon.py` | Factor resolver, SQL fragments, `co2_method` stamp. Computed **on read** — the factors are user-editable, so a stored `co2e_kg` goes stale the moment someone edits the config. Contrast `i_pings_in_window` in [KPI 3 / B1](#b1--gps-received-cannot-be-measured-correctly-on-existing-trips), which must be stored because its *input* is purged. Denormalise perishable inputs, not expensive outputs. |
| 3 | `backend/app/api/carbon.py` | Trip / transporter / fleet endpoints behind `dashboard_filters`, so the consignor scope and date window carry over unchanged |
| 4 | [tta_config.py:14](../backend/app/services/tta_config.py#L14) | `DEFAULT_CARBON` — emission factor basis, `idle_fraction_of_stoppage`, per-class factor overrides |
| 5 | [CostConfigPanel.tsx](../frontend/src/components/tta/CostConfigPanel.tsx) | Carbon tab; every assumption editable and sourced |
| 6 | [TransporterList.tsx](../frontend/src/pages/TransporterList.tsx) / [TransporterDetail.tsx](../frontend/src/pages/TransporterDetail.tsx) | CO₂e column and card, split by haul band (B3, B5 caveats on the face) |
| 7 | [TripCompare.tsx:52](../frontend/src/components/compare/TripCompare.tsx#L52) | Carbon group beside the existing Cost group |
| 8 | [drilldown_catalog.py](../backend/app/services/drilldown_catalog.py) | Register the drill so a carbon tile opens its contributing trips |

**Naming:** ship this as **"Estimated CO₂e"**, never "Carbon Footprint" unqualified — the number
is modelled from distance and vehicle class, not measured. Same discipline as
[KPI 2 / B3](#b3--theft-can-never-be-confirmed-only-ranked-permanent-by-data-availability)'s
"anomalous stopping, not theft".

### Open questions

1. **Is a vehicle master with GVW available?** The customer has indicated one may be created.
   It replaces B2's seven-class approximation with real tonnage bands and upgrades every factor
   from an assumption to a specification.
2. **Can payload weight be captured per trip?** The single largest unlock — it is the difference
   between an inventory number and a metric that can compare carriers (B1, B3).
3. **Tank-to-wheel or well-to-wheel?** Decides the default emission factor. TTW for internal
   dashboards, WTW if the number will ever reach a customer's Scope 3 report.
4. **Should the idle fraction correction be applied to the existing rupee cost model too?**
   It is the same assumption, and fixing it in one place but not the other leaves them
   disagreeing (B4).

---

## KPI 5 — Number of customers served

**Menu:** Consignees (`/consignees`)
**Assessed:** 2026-08-27

### Feasibility

**Nothing like it exists today.** No `unique_customers`, no `customers_served`, no
`COUNT(DISTINCT … cne …)` anywhere in the codebase. The Dashboard does not reference customers
at all.

But the dimension underneath is fully built: a `/consignees` endpoint listing every customer
with per-customer KPIs ([consignees.py](../backend/app/api/consignees.py)), ConsigneeList and
ConsigneeDetail pages, a `customers` table (251 rows) and `customer_summary` (132 rows).
`customer_summary` even carries `unique_routes`, `unique_drivers`, `unique_vehicles` — counts
*per customer*, but never a count *of* customers.

**This is a missing tile, not a missing capability.** Half a day of work once B1 is answered.

**The number today: 222 customers served** (distinct `s_cne_name` over valid trips).

### Blockers

#### B1 — "One customer" is undefined, and the answer moves the number ~2× *(blocking)*

**27 distinct names contain "TATA".** The top of the customer list:

| Name | Trips |
|---|---|
| `TATA STEEL LIMITED` | 258 |
| `TATA STEEL PROCESSING &` | 180 |
| `Tata Steel Ltd Tinplate Divsion` | 141 *(typo in source)* |
| `TATA STEEL LTD.` | 120 |
| `TATA STEEL DOWNSTREAM PRODUCTS LIMI` | 117 |

If a customer is a **legal entity**, Tata Steel is one. If it is a **ship-to site**, it is
twenty-plus. There is no third reading, and the headline number roughly doubles or halves on the
answer. This is a business decision — record it before writing the query.

Simple normalisation does **not** resolve it: uppercase + strip punctuation takes 222 → 218,
catching only `Tata Steel Ltd` / `Tata Steel Ltd.` and `NARESH STEEL INDUSTRIES PVT LTD` /
`PVT. LTD`. The entity-vs-site question is untouched.

#### B2 — Distinct counts do not fold *(design constraint, not a defect)*

| Period | Customers | Trips |
|---|---|---|
| 2026-07 | 159 | 1,627 |
| 2026-08 | 198 | 2,830 |
| **Sum of the two** | **357** | 4,457 |
| **Actual distinct** | **222** | 4,457 |

Most customers appear in both months, so periods cannot be summed — nor can transporters, lanes
or regions. This rules out the pre-aggregated rollup pattern used by `gps_health_agg` and the
`*_summary` tables, which store foldable counts and sums precisely so slices combine.

**Consequence:** compute live per requested window against `tta_trips`. That is cheap here — it
is a `COUNT(DISTINCT …)` over thousands of rows, never over pings. The same constraint the GPS
spec hit with medians and silent vehicles (§5.1, §5.2).

#### B3 — Names are truncated at 35 characters in the feed *(permanent, source-side)*

`s_cne_name` and `s_trans_name` both max out at exactly **35 characters**, and **30 distinct
customer names sit at that ceiling**, cut mid-word:

```
TATA STEEL DOWNSTREAM PRODUCTS LIMI
NEW GENERATION MANUFACTURING PRIVAT
POSHS METAL INDUSTRIES PRIVATE LIMI
SHREE VENKATESHWARA ELECTROCAST PRI
```

Two different entities sharing a 35-character prefix are **indistinguishable in this data**, and
no downstream normalisation can recover the difference. Same truncation behind
`SUPER SONIC LOGISTICS PRIVATE LIMIT` in [KPI 3 / B3](#b3--s_trans_name-is-not-a-safe-grouping-key-for-an-accountability-table).

If B1 resolves to "legal entity", this caps how well any de-duplication can work. Ask the
provider whether the untruncated name is available.

#### B4 — Do not build on `customer_summary`

132 rows against **247** distinct customers live, last refreshed **2026-08-22**. Same staleness
pattern as `route_summary` ([KPI 1 / B5](#b5--do-not-build-on-route_summary)). Compute from
`tta_trips`.

### Formula

All over [valid trips](#the-valid-trip-filter) — "served" means a completed delivery, not a
booking:

```sql
customer_key = <per B1: normalised name, or a mapped parent entity>

customers_served(window) =
    COUNT(DISTINCT customer_key)
    WHERE s_close_reason LIKE 'DESTINATION REACHED%'
      AND dt_trip_start BETWEEN :from AND :to
```

**A bare count is a weak tile.** The useful version is a small activity panel, all from the same
scan:

```
served          = distinct customers with >=1 valid trip in the window
new             = served in window, never served before it
repeat          = served in window and before it
lapsed          = served in the previous window, absent from this one
booked_not_served = distinct customers with trips in the window but NONE valid
```

`booked_not_served` is the one worth surfacing: **25 customers appear in the corpus and have
never received a completed delivery** (247 seen − 222 served), and 162 customers carry at least
one void trip. That gap says more than the headline count.

### Placement & build steps

| # | File | Change |
|---|---|---|
| 1 | — | **Answer B1** — entity or ship-to site. Blocks everything below. |
| 2 | `backend/app/services/partner_insights.py` | `customer_activity(conn, scope, date_from, date_to)` returning the five figures above |
| 3 | [consignees.py](../backend/app/api/consignees.py) | `GET /consignees/activity` with `date_from` / `date_to`, honouring `ConsignorScope` |
| 4 | [drilldown_catalog.py](../backend/app/services/drilldown_catalog.py) | `customers.served`, `customers.new`, `customers.booked_not_served` — rows are customers, so `row_type="aggregate"` linking to `/consignees/{name}` |
| 5 | [ConsigneeList.tsx](../frontend/src/pages/ConsigneeList.tsx) | KPI strip above the existing table |
| 6 | [Dashboard.tsx](../frontend/src/pages/Dashboard.tsx) | Optional single "Customers served" tile |

If B1 resolves to "parent entity", add step 1b: a `customer_parent` mapping table
(`raw_name → parent`), hand-curated, ~250 rows. Keyed on the raw name so the truncation in B3 is
handled once, explicitly, rather than guessed at by a regex in every query.

### Open questions

1. **Entity or ship-to site?** (B1) — blocking; moves the number ~2×.
2. **Can the provider send untruncated names?** (B3) — caps de-duplication quality either way.
3. **Does "served" mean delivered, or dispatched?** This document assumes delivered (valid-trip
   filter). Dispatched would give 247 and count customers whose loads never arrived.

---

## KPI 6 — Transporter reliability matrix / volume vs reliability

**Menu:** Transporters (`/transporters`)
**Assessed:** 2026-08-28

### Feasibility

**Both halves already exist — and the reliability half is measuring the wrong thing.**

A composite carrier score is live in
[transporter_insights.py:33](../backend/app/services/transporter_insights.py#L33):

```python
SCORE_WEIGHTS = [
    ("otd_pct",                 False, 0.40),   # <- 40%
    ("schedule_variance_hours", True,  0.15),
    ("avg_detention_hours",     True,  0.15),
    ("violations_per_trip",     True,  0.15),
    ("avg_gps_uptime",          False, 0.15),
]
GRADES = [(80,"A"), (65,"B"), (50,"C"), (35,"D")]
DEFAULT_MIN_TRIPS = 3
```

And a bubble scatter is already on the page
([TransporterList.tsx:434](../frontend/src/pages/TransporterList.tsx#L434)) — but its axes are
**avg transit (x) vs on-time % (y)**, with volume encoded as *bubble size*.

The request is **volume on an axis**, not as area. That is a real improvement: bubble area is
hard to compare by eye, and "a lot of freight riding on unreliable partners" is precisely a
read-off-the-x-axis question. The existing chart's own tooltip already describes that quadrant
logic — it just cannot deliver it, because volume is the size channel.

**So this is a re-axis plus a fixed reliability metric, not a new feature.** Roughly a day, once
B1/B2 are decided.

### Blockers

#### B1 — The reliability axis is 40% OTD, and OTD partly measures lane length

`otd_pct` rests on `dt_trip_ata <= dt_trip_eta`, and `dt_trip_eta` is the flat whole-day
placeholder documented in [KPI 1 / B2](#b2--dt_trip_eta-cannot-substitute-for-an-std) — 94.8% of
ETAs are exact multiples of 24 h, 47% are a flat +24 h.

Consequence: a carrier running short lanes clears a 24 h bar automatically.

| Carrier | Avg TAT | OTD % |
|---|---|---|
| `MANORATH SERVICES PRIVATE LTD` | 2.7 h | **99.5%** |
| `VIRK EENTERPRISES` | 6.0 h | 99.1% |
| `HIND TRANSPORT` | 4.9 h | 92.5% |
| `INLAND TEEVRA PRIVATE LIMITED` | 116.6 h | 83.2% |
| `BMW INDUSTRIES LTD` | 72.9 h | **55.8%** |

Across the 32 carriers with ≥30 valid trips:

```
corr(avg_TAT, OTD%) = -0.353
short-haul carriers (<12 h avg TAT):  n=14, mean OTD 91.9%
long-haul  carriers (>48 h avg TAT):  n=14, mean OTD 84.4%
```

**Be precise about the strength of this:** r = −0.353 is a moderate bias, not a total artefact —
it explains roughly 12% of the variance in OTD, so real performance differences exist underneath
it. But a 7.5-point structural gap between short- and long-haul carriers sits inside a metric
carrying 40% of the composite score, on a chart whose stated purpose is deciding who gets more
freight. Long-haul carriers are penalised for their lane mix.

**Fix:** score OTD against a lane-normalised expectation rather than the raw ETA — the same
baseline machinery [KPI 1](#kpi-1--destination-level-tat-against-the-std) needs. Until an STD
exists, use the per-lane P85 baseline and compare each carrier's trips to the baseline *of the
lanes it actually ran*.

#### B2 — OTD ignores completion entirely *(the finding that matters most)*

OTD is computed over completed trips only. A booking that was voided and re-issued never
appears. So a carrier that fails to complete half its assigned loads is invisible to the metric.

| Carrier | All trips | Completed | **Void %** | OTD % |
|---|---|---|---|---|
| `MANORATH SERVICES PRIVATE LTD` | 542 | 211 | **61.1%** | **99.5%** |
| `HIND TRANSPORT` | 296 | 146 | **50.7%** | 92.5% |
| `WESTERN CARRIERS (INDIA) LIMITED` | 95 | 58 | 38.9% | — |
| `SAIZAR ENTERPRISES PVT LTD` | 81 | 51 | 37.0% | — |
| `KABRA TRANSPORT PVT LTD` | 345 | 257 | 25.5% | 91.1% |

**Manorath is the best-rated carrier in the fleet on OTD (99.5%) and fails to complete 61% of
its bookings.** On the current scorecard it grades A.

The two measures are effectively independent:

```
corr(void%, OTD%) = -0.135     (29 carriers with >=50 trips)
```

That is close to zero. **They are not two views of reliability — they are two different
questions**, and the live scorecard answers only one of them. Whatever goes on the reliability
axis must be a deliberate choice, and completion rate has a stronger claim than OTD: a load that
never moved is a worse failure than one that arrived late.

Caveat worth checking before accusing anyone: a high void rate may reflect how that carrier's
bookings are *raised* (re-books, `NEW TRIP FOUND` duplicates) rather than how they *perform*.
Confirm the operational meaning with the customer before publishing a carrier-facing number.

#### B3 — The carrier key is still unreliable

Same root cause as [KPI 3 / B3](#b3--s_trans_name-is-not-a-safe-grouping-key-for-an-accountability-table)
and [KPI 5 / B3](#b3--names-are-truncated-at-35-characters-in-the-feed-permanent-source-side).
Normalising (upper, strip `M/s`/punctuation) takes 49 raw names to **45**, which merges the two
Manorath spellings — but it does not catch:

| Variant pair | Why normalisation misses it |
|---|---|
| `SAIZAR ENTERPRISE PVT LTD` vs `SAIZAR ENTERPRISES PVT LTD` | singular/plural |
| `SUPER SONIC LOGISTICS PRIVATE LIMIT` | truncated at the 35-char feed ceiling |
| `NITIN ENTERPRISES NITIN ENTERPRISES` | name duplicated in source |

On a matrix, an un-merged carrier appears as two smaller bubbles in different quadrants —
exactly the error that hides a big unreliable partner.

#### B4 — `DEFAULT_MIN_TRIPS = 3` is far too low for a matrix

A 3-trip carrier can plot at 0% or 100% reliability and will sit at the extremes of the y-axis
with no statistical basis. Volume distribution over 45 normalised carriers:

| Valid trips | Carriers |
|---|---|
| ≥100 | **17** |
| 30–99 | 15 |
| 10–29 | 7 |
| 3–9 | 5 |
| <3 | 1 |

**32 carriers have ≥30 trips** — a healthy matrix. Plot those; render the rest as a muted
"insufficient volume" strip rather than dropping them silently.

### Formula

```
volume(carrier)      = COUNT(*) over valid trips in the window     -- x-axis
reliability(carrier) = composite below, 0-100                      -- y-axis
bubble size          = share of total freight, or CO2e (KPI 4), or spend
```

**Proposed reliability composite** — percentile-ranked across carriers, as the existing code
already does (robust to mixed units and outliers):

| Term | Weight | Why |
|---|---|---|
| Completion rate (`1 − void%`) | **0.35** | The failure OTD cannot see (B2) |
| Lane-normalised on-time % | **0.30** | OTD with the lane-mix bias removed (B1) |
| Avg detention (lower better) | 0.15 | Already in the live score |
| GPS uptime | 0.10 | Already in the live score |
| Violations per trip (lower better) | 0.10 | Already in the live score |

This keeps the existing structure and changes what the two dominant terms mean. Weights belong
in `app_settings` alongside the hotspot weights, so they are tunable without a deploy.

**Quadrants**, split at the fleet median volume and a reliability threshold:

| Quadrant | Reading | Action |
|---|---|---|
| High volume, low reliability | **The risk** — most freight on the weakest partners | Fix or re-tender |
| High volume, high reliability | The backbone | Protect |
| Low volume, high reliability | Proven, under-used | Grow |
| Low volume, low reliability | Tail | Exit |

### Placement & build steps

| # | File | Change |
|---|---|---|
| 1 | — | **Decide the reliability definition** (B1, B2). Blocks the rest. |
| 2 | `backend/app/services/transporter_insights.py` | Add `completion_rate` and `lane_normalised_otd` to `_scorecard`; revise `SCORE_WEIGHTS`; move weights to `app_settings` |
| 3 | same | Raise `DEFAULT_MIN_TRIPS` to 30 for matrix use; keep 3 for the list view, flagged |
| 4 | same | Apply the normalised carrier key from KPI 3 / B3, plus an explicit alias map for the pairs normalisation misses (B3) |
| 5 | [TransporterList.tsx:434](../frontend/src/pages/TransporterList.tsx#L434) | Re-axis the existing `ScatterBubbleChart`: **x = volume, y = reliability**, size = freight share; draw quadrant guides at the medians |
| 6 | [drilldown_catalog.py](../backend/app/services/drilldown_catalog.py) | `transporter.low_reliability_high_volume` — drills to that quadrant's carriers |

The existing chart is not replaced; its transit-vs-OTD view stays useful for diagnosing *why* a
carrier sits where it does.

### Open questions

1. **What does "reliable" mean to the business** — completing the load, or arriving on time?
   B2 shows these disagree almost entirely (r = −0.135). This is the whole KPI. *(B1, B2)*
2. **Is a high void rate the carrier's fault?** It may be a booking artefact. Determines whether
   completion rate can carry 35% of a carrier-facing score. *(B2)*
3. **Should the matrix be volume-weighted by freight value rather than trip count?** Trip count
   treats a 7 km CRM Bara run and a 1,900 km Chennai haul as equal units of volume.

---

## Appendix A — verified data facts

Measured **2026-08-26** against local `smart_truck`. Re-verify before reuse.

### Dataset

| Fact | Value |
|---|---|
| `tta_trips` rows | 5,882 |
| Date span (`dt_trip_start`) | 2026-07-13 → 2026-08-11 (~30 days) |
| Consignors | 1 (`cnr_id` 540) |
| Origins | **1** — JAMSHEDPUR (5,867 of 5,882; 15 NULL) |
| Destinations / lanes | 161 |
| Trips with `dt_trip_start` **and** `dt_trip_ata` | 4,457 (75.8%) |
| Non-positive TAT (exclude) | 152 (3.4% of arrived) |
| ATA before start / TAT > 15 days | 0 / 0 |

### Field availability

| Field | State |
|---|---|
| `i_transit_time_min` vs `(ata − start)` | Matches within 5 min on **4,456 / 4,456** |
| `s_final_dest` | **100% NULL** — no sub-destination grain available |
| `s_tta_ex_nd`, `s_det_ex_nd` | **100% NULL** (0 of 5,882) |
| `i_route_id` | Unusable as a route dimension — 12 distinct values; value `0` covers 5,496 trips (93%) across 157 destinations. No route master table. |
| `dt_trip_eta` | 100% populated, but 94.8% are whole-day multiples of start — see B2 |

### Destination volume distribution (arrived trips)

| Band | Destinations | Trips |
|---|---|---|
| n ≥ 30 | 36 | 3,648 (81.8%) |
| n 10–29 | 34 | — |
| n 5–9 | 22 | — |
| n < 5 | 66 | — |

### Reproduction queries

```sql
-- B2: share of ETAs that are an exact whole-day multiple of trip start
SELECT SUM(MOD(TIMESTAMPDIFF(MINUTE, dt_trip_start, dt_trip_eta), 1440) = 0) AS day_multiple,
       COUNT(*) AS total
FROM tta_trips
WHERE dt_trip_eta IS NOT NULL AND dt_trip_start IS NOT NULL;
-- 2026-08-26: 5577 / 5882

-- B2: delivery_status is exactly (ata <= eta)
SELECT m.s_delivery_status,
       SUM(t.dt_trip_ata <= t.dt_trip_eta) AS ata_le_eta,
       SUM(t.dt_trip_ata >  t.dt_trip_eta) AS ata_gt_eta
FROM tta_trips t JOIN tta_trip_metrics m ON m.i_trip_no = t.i_trip_no
WHERE t.dt_trip_ata IS NOT NULL AND t.dt_trip_eta IS NOT NULL
GROUP BY 1;
-- 2026-08-26: On Time 3999/0, Delay 0/458

-- Feed key inventory (confirms no STD field is sent)
SELECT JSON_KEYS(raw_json) FROM tta_trip_metrics WHERE raw_json IS NOT NULL LIMIT 1;

-- B4: measurable denominator per destination
SELECT ld.name AS destination, COUNT(*) AS all_trips,
       SUM(t.ata_in IS NOT NULL AND t.trip_start IS NOT NULL
           AND TIMESTAMPDIFF(MINUTE, t.trip_start, t.ata_in) > 0) AS measurable
FROM trips t JOIN locations ld ON t.destination_id = ld.id
GROUP BY ld.name HAVING all_trips >= 30 ORDER BY measurable / all_trips ASC;

-- B5: route_summary staleness
SELECT COUNT(DISTINCT CONCAT(origin,'|',destination)) AS lanes,
       SUM(CASE WHEN cnr_id = 0 THEN trip_count END)  AS trips,
       MAX(last_refreshed)                            AS refreshed
FROM route_summary;
-- 2026-08-26: 100 lanes, 1430 trips, refreshed 2026-08-23
```

### GPS / hotspot pipeline *(measured 2026-08-27)*

| Fact | Value |
|---|---|
| `tta_trip_gps` pings / distinct trips | 544,588 / **62** |
| Ping window | 2026-08-01 → 2026-08-24 |
| `gps_stop_events` | 15,192 |
| Stop-event window | 2026-07-10 → 2026-07-30 (**20 days**) |
| Stop events whose source pings still exist | **0** |
| `gps_stop_extract_log` | 1,348 trips; first run 2026-07-29, **last run 2026-07-30** |
| `gps_stop_clusters` | 558 total, 279 in the `cnr_id=0` rollup; last built 2026-07-30 |
| Smallest cluster support | 4 stops (DBSCAN `min_samples` floor) |
| `s_place_key` uniqueness | **279 keys across 279 clusters — no collisions** |
| `gps_hotspot_labels` | **2 rows** |
| `GPS_RETENTION_DAYS` | 10 |
| Trips needing extraction / recoverable / lost | 4,320 / **62** / **4,258** |

Stop-event masking classes: `unclassified` 4,896 (32%), `origin` 4,014, `destination` 3,703,
`named_node` 2,579.

Theft-corroborating signals: `load_weight_kg` 0/5,882 · `fuel_consumed` 0/5,882 ·
`s_close_remarks` 0/5,882 · `d_inv_qty` 5,882/5,882 (ordered qty only).

```sql
-- B1: the pipeline break, in one query
SELECT (SELECT MAX(dt_extracted) FROM gps_stop_extract_log)            AS last_extraction,
       (SELECT MIN(dt_message)   FROM tta_trip_gps)                    AS oldest_live_ping,
       (SELECT COUNT(*) FROM gps_stop_events e
         WHERE EXISTS (SELECT 1 FROM tta_trip_gps g
                        WHERE g.i_trip_no = e.i_trip_no))              AS stops_with_live_pings,
       (SELECT COUNT(*) FROM tta_trips t
         WHERE t.i_gps_ping_count > 0
           AND NOT EXISTS (SELECT 1 FROM gps_stop_extract_log l
                            WHERE l.i_trip_no = t.i_trip_no))          AS unextracted_trips;
-- 2026-08-27: 2026-07-30 08:43 | 2026-08-01 | 0 | 4320

-- B1: how many of those are still recoverable before the next purge
SELECT COUNT(*) AS recoverable FROM tta_trips t
WHERE EXISTS     (SELECT 1 FROM tta_trip_gps g        WHERE g.i_trip_no = t.i_trip_no)
  AND NOT EXISTS (SELECT 1 FROM gps_stop_extract_log l WHERE l.i_trip_no = t.i_trip_no);
-- 2026-08-27: 62

-- B5: how many clusters read as "new" under each threshold
SELECT SUM(dt_first_seen >= (SELECT DATE_SUB(MAX(dt_start), INTERVAL  7 DAY) FROM gps_stop_events)) AS new_7d,
       SUM(dt_first_seen >= (SELECT DATE_SUB(MAX(dt_start), INTERVAL 14 DAY) FROM gps_stop_events)) AS new_14d,
       COUNT(*) AS total
FROM gps_stop_clusters WHERE cnr_id = 0;
-- 2026-08-27: 1 | 97 | 279
```

### Transporter reliability *(measured 2026-08-28, normalised carrier key)*

| Fact | Value |
|---|---|
| Carriers after normalisation | **45** (from 49 raw names) |
| Carriers with ≥100 / 30–99 / 10–29 / 3–9 / <3 valid trips | 17 / 15 / 7 / 5 / 1 |
| OTD spread, carriers ≥30 trips | min **55.8%** · max 100% · mean 88.5% · **SD 10.77** |
| **corr(avg TAT, OTD%)** | **−0.353** (32 carriers) — long-haul penalised |
| Mean OTD, short-haul (<12 h avg TAT) | **91.9%** (n=14) |
| Mean OTD, long-haul (>48 h avg TAT) | **84.4%** (n=14) |
| **corr(void%, OTD%)** | **−0.135** (29 carriers ≥50 trips) — effectively independent |
| Worst void rate | `MANORATH SERVICES PRIVATE LTD` — **61.1%** void, **99.5%** OTD |

```sql
-- The two reliability axes, side by side
SELECT UPPER(REPLACE(REPLACE(TRIM(s_trans_name),'M/s ',''),'.','')) AS carrier,
       COUNT(*)                                                     AS all_trips,
       SUM(s_close_reason LIKE 'DESTINATION REACHED%')              AS completed,
       ROUND(100.0*SUM(s_close_reason NOT LIKE 'DESTINATION REACHED%')/COUNT(*),1) AS void_pct,
       ROUND(100.0*SUM(CASE WHEN s_close_reason LIKE 'DESTINATION REACHED%'
                             AND dt_trip_ata <= dt_trip_eta THEN 1 END)
             / NULLIF(SUM(s_close_reason LIKE 'DESTINATION REACHED%'),0), 1) AS otd_pct
FROM tta_trips GROUP BY 1 HAVING all_trips >= 50 ORDER BY void_pct DESC;
-- 2026-08-28: Manorath 542 | 211 | 61.1 | 99.5
```

### Customer dimension *(measured 2026-08-27)*

| Fact | Value |
|---|---|
| `s_cne_name` fill | 4,457 / 4,457 valid trips (100%) |
| **Distinct customers served** (valid trips) | **222** |
| Distinct after normalising (upper, strip punctuation) | 218 |
| Distinct across **all** trips | 247 |
| **Booked but never served** | **25** |
| Customers with ≥1 void trip | 162 |
| Distinct by month | 2026-07: **159** · 2026-08: **198** *(sum 357 ≠ 222 — does not fold)* |
| Names containing "TATA" | **27 distinct** |
| **Name length ceiling** (`s_cne_name`, `s_trans_name`) | **35 chars**; 30 distinct customer names at the ceiling |
| Top customer share | `CRM Complex Bara` — 402 trips (9.0%) |
| `customers` / `customer_summary` tables | 251 / **132** rows; summary refreshed 2026-08-22 (stale) |

```sql
-- Distinct counts do not fold: monthly vs total
SELECT DATE_FORMAT(dt_trip_start,'%Y-%m') AS month,
       COUNT(DISTINCT s_cne_name) AS customers
FROM tta_trips WHERE s_close_reason LIKE 'DESTINATION REACHED%'
GROUP BY 1 WITH ROLLUP;
-- 2026-08-27: 159 | 198 | total 222  (not 357)

-- The 35-character truncation
SELECT MAX(CHAR_LENGTH(s_cne_name)) AS max_len,
       COUNT(DISTINCT CASE WHEN CHAR_LENGTH(s_cne_name)=35 THEN s_cne_name END) AS at_ceiling
FROM tta_trips;
-- 2026-08-27: 35 | 30
```

### GPS performance fields *(measured 2026-08-27, valid trips only)*

| Fact | Valid trips | *(all trips, superseded)* |
|---|---|---|
| Population | **4,457** | *5,882* |
| Tracked (`i_gps_ping_count > 0`) | 4,441 (**99.64%**) | *5,668 (96.36%)* |
| Dark (`i_gps_ping_count = 0`) | **16** | *214* |
| Degraded (tracked, uptime < 50) | **96** | *96* |
| Silent vehicles (every trip dark) | **2** | *25* |
| `d_uptime_pct` present | 4,387 (**98.4%**); NULL 70 | *4,387 (74.6%); NULL 1,495* |
| **Dark trips carrying non-NULL uptime** | **12 of 16** (6 at exactly 100.00%) | *12 of 214* |

Fields unaffected by the filter:

| Fact | Value |
|---|---|
| Uptime distribution (all rows) | =100: 3,601 · 90–100: 441 · 50–90: 244 · 0–50: 101 · **=0: none** |
| `s_trans_name` distinct / normalised / `i_trans_id` distinct | 49 / **46** / 78 |
| `i_trans_id IS NULL` | spans 12 transporter names, 83 trips |
| `i_cne_pin` valid 6-digit / zero | **5,749 (97.7%)** / 133 |
| Destinations / reachable by learned state map | 161 / **31 (19%)** |
| `gps_state_agg` | 23 states, 3,186 trips, 2.8M pings (durable, pre-purge) |

```sql
-- The valid-trip filter, and its equivalence to a non-NULL arrival
SELECT SUM(s_close_reason LIKE 'DESTINATION REACHED%')                        AS valid,
       SUM(dt_trip_ata IS NOT NULL)                                           AS has_ata,
       SUM((s_close_reason LIKE 'DESTINATION REACHED%') <> (dt_trip_ata IS NOT NULL))
                                                                              AS disagreements
FROM tta_trips;
-- 2026-08-27: 4457 | 4457 | 0

-- B2: the contradiction — zero pings, non-NULL uptime
SELECT t.i_trip_no, t.s_trans_name, t.i_gps_ping_count, m.d_uptime_pct, t.c_trip_status
FROM tta_trips t JOIN tta_trip_metrics m ON m.i_trip_no = t.i_trip_no
WHERE t.i_gps_ping_count = 0 AND m.d_uptime_pct IS NOT NULL
  AND t.s_close_reason LIKE 'DESTINATION REACHED%'
ORDER BY m.d_uptime_pct DESC;
-- 2026-08-27: 12 rows of 16 dark trips, top 6 at 100.00

-- B3: one transporter, two rows
SELECT COUNT(DISTINCT s_trans_name) AS names,
       COUNT(DISTINCT i_trans_id)   AS ids,
       COUNT(DISTINCT UPPER(REPLACE(REPLACE(REPLACE(s_trans_name,'M/s ',''),'.',''),' ',''))) AS normalised
FROM tta_trips;
-- 2026-08-27: 49 | 78 | 46

-- B1: why late-start cannot be backfilled
SELECT (SELECT COUNT(*) FROM tta_trips WHERE i_gps_ping_count > 0) AS claiming_pings,
       (SELECT COUNT(DISTINCT i_trip_no) FROM tta_trip_gps)        AS have_live_pings;
-- 2026-08-27: 5668 | 62
```

### Carbon inputs *(measured 2026-08-27, valid trips)*

| Fact | Value |
|---|---|
| `carbon` / `co2` / `emission` matches in the repository | **0** |
| `d_distance_travelled_km` present / positive / zero / NULL | 4,453 / 4,171 / **282** / 4 |
| Total distance | **1,964,040 km** |
| Distance p10 / p25 / p50 / p75 / p90 | 1.51 / 6.12 / **22.32** / 754.75 / 1,606.18 km |
| Implied fleet speed (Σ km ÷ Σ moving h) | **35.5 kmph** |
| Trips implying >60 / >90 kmph | 26 / 11 |
| `s_asset_type` distinct / NULL / assets with >1 type | 42 / 114 / **0** |
| `TRAILER` + `HEAVY VEHICLE` share of km | **81.1%** |
| `s_asset_make` / `s_asset_model` populated | 52 / 72 of 4,457 |
| `d_inv_qty` present / **positive** | 4,457 / **0** — all zeros |
| `s_material_desc` populated | **0** |
| `c_trip_type` populated | **0**; `s_trip_type_desc` = `'INVOICE TRIP'` (2,055) or NULL (2,402) |
| Total stoppage hours | **118,930** (26.7 h per trip) |
| `s_trans_name` distinct / `i_trans_id` distinct | **47 / 76** |
| Transporters with n ≥ 30 | 33, covering 4,267 trips (95.7%) |
| Modelled driving / idle / total CO₂e | **1,636.3 t / 95.5 t / 1,731.8 t** |
| Same, at flat 4.0 kmpl (cost-model equivalent) | 1,315.9 t driving — class differentiation adds **+24.3%** |
| Per-transporter intensity min / max | **705 / 893 g/km** — identical to the class-factor bounds |

```sql
-- B1: d_inv_qty is populated on every row and holds nothing but zeros
SELECT SUM(m.d_inv_qty IS NOT NULL) AS present, SUM(m.d_inv_qty > 0) AS positive,
       MAX(m.d_inv_qty) AS max_q, SUM(m.s_material_desc IS NOT NULL) AS material
FROM tta_trips t JOIN tta_trip_metrics m ON m.i_trip_no = t.i_trip_no
WHERE t.s_close_reason LIKE 'DESTINATION REACHED%';
-- 2026-08-27: 4457 | 0 | 0.00 | 0

-- B2: the asset_type map is stable — no asset ever changes type
SELECT COUNT(*) AS assets_with_multiple_types FROM (
  SELECT s_asset_id FROM tta_trips
  WHERE s_close_reason LIKE 'DESTINATION REACHED%' AND s_asset_id IS NOT NULL
  GROUP BY s_asset_id HAVING COUNT(DISTINCT s_asset_type) > 1) x;
-- 2026-08-27: 0

-- B3: per-carrier intensity spans exactly the class-factor bounds
SELECT ROUND(MIN(g)) AS min_g_km, ROUND(MAX(g)) AS max_g_km, COUNT(*) AS carriers FROM (
  SELECT SUM(m.d_distance_travelled_km *
             CASE t.s_asset_type WHEN 'TRAILER' THEN 893 WHEN 'HEAVY VEHICLE' THEN 705
                                 WHEN 'TRUCK' THEN 536 WHEN 'LIGHT VEHICLE' THEN 335
                                 ELSE 838 END)
       / NULLIF(SUM(m.d_distance_travelled_km), 0) AS g
  FROM tta_trips t JOIN tta_trip_metrics m ON m.i_trip_no = t.i_trip_no
  WHERE t.s_close_reason LIKE 'DESTINATION REACHED%'
  GROUP BY t.s_trans_name HAVING SUM(m.d_distance_travelled_km) > 0) x;
-- 2026-08-27: 705 | 893 | 47   (= the RIGID_HEAVY and ARTIC factors exactly)

-- B4: what the idle fraction is worth
SELECT ROUND(SUM(m.i_stoppage_time_min)/60) AS stopped_h,
       ROUND(SUM(m.i_stoppage_time_min)/60 * 1.00 * 4020 / 1e6, 1) AS idle_t_at_1_00,
       ROUND(SUM(m.i_stoppage_time_min)/60 * 0.20 * 4020 / 1e6, 1) AS idle_t_at_0_20
FROM tta_trips t JOIN tta_trip_metrics m ON m.i_trip_no = t.i_trip_no
WHERE t.s_close_reason LIKE 'DESTINATION REACHED%';
-- 2026-08-27: 118930 | 477.3 | 95.5

-- B6: zero-km trips that nonetheless report moving time
SELECT COUNT(*) AS zero_km, SUM(m.i_moving_time_min > 0) AS moving_gt_zero,
       SUM(t.i_gps_ping_count > 0) AS had_pings
FROM tta_trips t JOIN tta_trip_metrics m ON m.i_trip_no = t.i_trip_no
WHERE t.s_close_reason LIKE 'DESTINATION REACHED%' AND m.d_distance_travelled_km = 0;
-- 2026-08-27: 282 | 61 | 266

-- Distance sanity: implied fleet speed
SELECT ROUND(SUM(m.d_distance_travelled_km) / (SUM(m.i_moving_time_min)/60), 1) AS fleet_kmph
FROM tta_trips t JOIN tta_trip_metrics m ON m.i_trip_no = t.i_trip_no
WHERE t.s_close_reason LIKE 'DESTINATION REACHED%' AND m.i_moving_time_min > 0;
-- 2026-08-27: 35.5
```

---

## KPI 7 — Origin detention and the geofence metric family

**Asked for:** the time between the vehicle's exit from the plant
(`dt_trip_start`) and the first GPS ping outside the origin's geofence.

### Feasibility

⚠️ **Conditional — built and shipping, on a population of ~1% of trips today.**

The metric is computable for every trip that has pings, and the whole
origin/destination family comes with it for the same machinery. Two things
qualify every number it produces, both structural rather than fixable: the
boundary has to be drawn correctly, and it can never be backfilled.

Three findings reshaped the design (measured 2026-08-28):

1. **The metric that sounded like it already existed is a different metric.**
   `tta_trip_metrics.i_detention_min` equals
   `TIMESTAMPDIFF(MINUTE, dt_trip_ata, dt_ata_out)` on **4,077 of 4,077** rows —
   it is *destination* detention. `i_plant_vivo_min` equals
   `TIMESTAMPDIFF(MINUTE, dt_booking, dt_trip_start)` on **2,661 of 2,661**
   non-null rows — gate-in to gate-out. Origin detention starts exactly where
   plant VIVO stops. Nothing measured that window before.

2. **The literal definition is not safe.** Taking "the first ping outside" at
   face value, against 500 m destination circles, gave a median arrival lag of
   1 minute and a **p90 of 2,115 minutes** — a single stray fix near the
   boundary. A crossing has to be corroborated before it counts.

3. **The value is set by the fence, not by the formula.** First ping after
   `dt_trip_start` beyond radius R of the Jamshedpur anchor, over the 62 trips
   that still have pings:

   | R | computable | median | p90 | max |
   |---|---|---|---|---|
   | 500 m | 62/62 | 1 min | 24 | 1,294 |
   | 2 km | 62/62 | 2 min | 30 | 1,294 |
   | 5 km | 62/62 | 45 min | 1,033 | 7,804 |
   | 25 km | 61/62 | 1,295 min | 4,047 | 15,085 |

   Three orders of magnitude, same formula. Which is the argument for an
   authored boundary rather than a tuned radius.

### Blockers

#### B1 — No boundary exists in the feed, and a wrong one fails silently

The TTA payload has **56 keys and not one coordinate**. Origin and destination
are name strings. So the boundaries have to come from somewhere else, and the
fallback we can build ourselves is not trustworthy: `gps_facility_anchors`
learns a destination from the median of each trip's *last* ping, and because
pings are purged, truncated trails collapse that median back onto the origin.
Measured: **RUDRAPUR** (27 trips of support) learned a position **1.6 km** from
the Jamshedpur plant; **HYDERABAD** 1.4 km; **BIDADI** 0.1 km. Trip count does
not catch this — distance does, and `derive_from_anchors` now refuses those.

The failure mode is the problem, not the error rate: a fence in the wrong place
raises nothing. Every ping reads "outside", origin detention reports 0
fleet-wide, and the dashboard looks fine. `GET /api/v1/geofences/{id}/validate`
exists specifically to make that visible — it reports what share of a node's
pings fall inside, how many trips ever enter, and which named waypoints land
inside. Run it before publishing any KPI built on a fence.

*Status:* mitigated, not resolved. Import real boundaries
(`POST /api/v1/geofences/import`, GeoJSON or CSV); derived circles are marked
`s_source='derived'` and should be treated as placeholders.

#### B2 — Forward-only: 5,820 of 5,882 trips have already lost their pings

`GPS_RETENTION_DAYS = 10`. **62 trips** still have GPS; 4,258 are permanently
unrecoverable (the same purge behind the KPI 2 P0). A ping-derived metric has
exactly one chance to be computed, so derivation now runs **inside the sync**
(`tta_api_sync.run_sync`), not on a separate cadence, and the purge **refuses**
to delete pings for a trip with no `tta_trip_fence_metrics` row.

The guard keys on the *existence* of that row, not on a non-null value:
derivation writes a row for every trip it processes including the ones it cannot
answer (`no_fence`, `no_gps`). Requiring a value instead would let a trip whose
node has no fence block its own pings forever and fill the disk — trading a
data-loss bug for an outage. `maintenance status` reports
`trips_blocked_from_purge`; it should stay at 0.

*Status:* stops further loss. Cannot undo what is gone.

#### B3 — `dt_trip_start` may not be a physical gate crossing

At `dt_trip_start` the median truck is **4,157 m** from the origin anchor and
only **7 of 62** are within 2 km. Either the anchor is not the gate or the stamp
lags reality. `i_start_drift_min` measures this directly — signed minutes
between `dt_trip_start` and the nearest confirmed crossing, positive meaning the
stamp was written after the truck had already gone. **Read the drift before
publishing origin detention as an operational target.**

*Status:* measured, not resolved. It is a property of the source data.

### Formula

```
Origin Detention  = first CONFIRMED exit from the origin fence at/after dt_trip_start
                    - dt_trip_start
                    -- 0 when the truck was already outside at gate-out (a real
                    --   measurement: it left immediately)
                    -- NULL when it was never observed leaving (unknown, and NULL
                    --   is what AVG() must skip; a fabricated 0 poisons it)

Arrival lag       = dt_trip_ata - confirmed destination fence entry
True detention    = destination fence exit - destination fence entry
Post-release      = destination fence exit - dt_ata_out
True line-haul    = destination fence entry - origin fence exit
Stamp drift       = dt_trip_start - nearest confirmed origin crossing (signed)
```

A crossing is confirmed when it is sustained (15 min outside / 5 min inside, on
gap-capped time) **or** decisive (250 m past the boundary). Either alone, not
both: requiring both would leave a truck that is 3 km away after 4 minutes
"still inside".

### What it unlocks

**True line-haul time supplies the decomposition
[B6 of KPI 1](#b6--tat-includes-plant-time-vivo-is-243-of-it) asks for — though
not the one B6 describes.** B6 names plant VIVO and detention as the components
inside TAT; they are the windows on either side of it (see the amendment under
B6). The facility time genuinely *inside* `dt_trip_start → dt_trip_ata` is
origin detention plus destination arrival lag, and nothing exposed it before.
The split is exact by construction:

```
declared transit − true line-haul  ==  origin detention + destination arrival lag
```

Both sides average 187 min across all 19 trips where the four values are known
(2026-08-28). Measured on real trips:

| Trip | Lane | True line-haul | Declared transit | Facility time removed |
|---|---|---|---|---|
| 29168028 | INDORE | 8,417 min | 11,153 min | **2,736 min (45.6 h)** |
| 29203702 | JAIPUR | 7,429 min | 9,596 min | **2,167 min (36.1 h)** |
| 29207185 | PALWAL | 10,400 min | 10,453 min | 53 min |

Also shipping: origin detention rate, origin re-entry rate, destination arrival
lag, true vs declared destination detention, and gate-out stamp drift — all
drillable as `fence.*`.

Second-order, not yet done: `tta_hotspot_clusters.FACILITY_MASK_M = 3000` and
`NODE_MASK_M = 400` can be replaced by real fences so stops at facilities stop
scoring as pilferage hotspots, and `tta_analysis._classify_stop` can call
"Loading / At plant" from fence truth rather than timestamp-window inference.

### Placement & build steps

Shipped 2026-08-28:

- `migrations/schema_geofence.sql` — `geofences`, `tta_trip_fence_visits`,
  `tta_trip_fence_metrics`; registered in `bootstrap.py`
- `backend/app/services/geofence.py` — crossing detection, metrics, KPI block
- `backend/app/services/geofence_import.py` — import / derive / validate
- `backend/app/api/geofences.py` — CRUD, import, derive, validate, KPIs, recompute
- `tta_api_sync.run_sync` — derives metrics per batch, while the pings exist
- `db_maintenance` — the purge guard and `trips_blocked_from_purge`
- `tta_plant_delay` — prefers the authored fence over its 25 km radius guess
- `drilldown_catalog` / `drilldown` — the `fence.*` surface
- `scripts/backfill_fence_metrics.py`, `backend/app/tests/test_geofence.py`

Remaining: import real boundaries for the origin and the 161 destinations, then
re-run `scripts/backfill_fence_metrics.py --all`. Until then coverage is 1.05%
and every tile says so.

> **Why these tiles are not on the Analytics board.** The population is
> different. A fence metric exists only where a fence is authored and the pings
> survived, so next to the fleet-wide tiles these would read as fleet facts.
> They live at `GET /api/v1/geofences/kpis` with `coverage_pct` attached to
> every value.

---

## KPI 8 — Route Analysis foundations: lane baseline and per-trip route trace

**Asked for:** for an origin → destination lane, the best route on a map with a
one-line landmark summary, transporter ranking, delay and detention, stoppage
pattern and unusual halts (plan: Route Analysis phases 0–4). This entry covers
the two inputs every one of those needs: a yardstick for "delayed", and the road
each trip actually drove.

### Feasibility

✅ **Built (Phase 0, 2026-10-03).** Lane baseline in
[route_insights.py](../backend/app/services/route_insights.py); route trace in
`tta_trip_route` ([trip_route.py](../backend/app/services/trip_route.py)), built in
the sync batch and replayable from the purge archive
(`scripts/catchup_trip_derivations.py --archive`).

Coverage after the catch-up *(measured 2026-10-03)*: stop events **168,956 on
21,353 trips** (2026-07-10 → 2026-10-01, was 15,192 before the restart); route
rows **22,690**, 22,392 with a path. Every trip that still has pings has a
fence, stop-log and route row, so the purge guard holds nothing back.

### Blockers

#### B1 — The baseline is not an STD *(design constraint, inherited from KPI 1)*

No contracted STD exists (KPI 1, Option A open). The baseline is KPI 1's
Option B, and inherits B3: it is **frozen** — P85 of transit over the 90 days
*before* the graded window, never the window itself. Labelled "vs Baseline
TAT". Tiers: n ≥ 30 high confidence, 10–29 low, < 10 none.

#### B2 — Mixed feeds on one lane

The busiest lanes are short LOCAL runs (JAMSHEDPUR → TRYL-BARA: p50 1.07 h,
1,496 valid trips in the window measured 2026-10-02). A lane carrying both ZONAL
and LOCAL trips must be split by `trip_scope` before a baseline means anything.
Phase 1 does this.

#### B3 — 511 trips' trails are unrecoverable

511 ZONAL trips dated 2026-08-10/11 claim pings (`i_gps_ping_count` 4–17,683)
but have none live, none in `backups/archive/gps_20260826_135413.jsonl.gz`, and
none in the 2026-08-23 mysqldump (8 of 522 found, one ping each). No route, no
stops. Forward-only, like KPI 7 / B2.

#### B4 — Raw trails over-count distance *(resolved 2026-10-03)*

Summing every ping step against `d_distance_travelled_km` *(4,628 trips,
measured 2026-10-03)*: median ratio 1.03, but **10% over 1.5×** and a max of
**397×**. Three causes: parked jitter, single bad fixes jumping km away and
back, and pings outside the trip — on the 130 worst trips a **median 50% of
pings predate `dt_trip_start`**. *Resolution:* the trace keeps only
`[dt_trip_start, dt_trip_ata]` (else `dt_trip_end`), counts a step only if ≥ 50 m
and ≤ 150 km/h from the last good fix. Worst-130 median ratio 1.37 → **0.98**;
random 470: 1.00.

### Formula

```
transit_h(trip)   = (dt_trip_ata - dt_trip_start) / 3600       -- valid trips only
baseline_h(lane)  = P85( transit_h )  over dept in [grade_from - 90d, grade_from)
confidence        = high n>=30 | low n>=10 | none
landmarks(trip)   = ordered s_wpnt1 with i_wpnt1_mt <= 2000 m, consecutive repeats
                    collapsed, line-haul pings only
route_km(trip)    = sum of accepted steps (>= 50 m, <= 150 km/h) in line haul
polyline(trip)    = Douglas-Peucker (shapely) at 100 m in a local metric plane
```

### Placement & build steps

| # | File | Change |
|---|---|---|
| 1 | [route_insights.py](../backend/app/services/route_insights.py) | `lane_trips`, `lane_baseline` ✅ |
| 2 | [trip_route.py](../backend/app/services/trip_route.py), `migrations/schema_trip_route.sql` | Route trace ✅ |
| 3 | [tta_api_sync.py](../backend/app/services/tta_api_sync.py) | Stops + routes per sync batch; catch-up in `run_waypoint_refresh` ✅ |
| 4 | [db_maintenance.py](../backend/app/services/db_maintenance.py) | Purge guard requires fence + stop log + route ✅ |
| 5 | `GET /routes/lane`, `/routes/lanes`, [RouteDetail.tsx](../frontend/src/pages/RouteDetail.tsx) | Phase 1 ✅ (2026-10-03): Overview / Transporters / Delay & Detention |

#### Phase 1 decisions *(2026-10-03)*

- **Rank speed on a ratio, not hours.** `transit_index = transit / the trip's own feed
  baseline` (or that feed's window median when it has no baseline). On raw hours a 3 h LOCAL
  city run out-ranked every ZONAL haul on the same lane while being late against its own 2 h
  baseline (caught by `test_lane_ranks_carriers_and_grades_each_feed_against_its_own_baseline`).
- **Plant time and origin detention are shown side by side, never substituted.** They are
  back-to-back windows (KPI 7): gate-in → gate-out, then gate-out → fence exit.
- **Default window: the lane's last 14 days.** At 30 days the busiest LOCAL lanes had no
  history before the window (the feed starts late August), so nothing could be graded.
- **The LOCAL feed reports no detention, moving/stop split, distance or GPS uptime.** On
  LOCAL-only lanes those rows are empty and the page says so, rather than showing zeros.
- First real finding, JAMSHEDPUR → GAMHARIA (16–30 Sep): trucks arriving at 20:00–22:00 wait a
  median **14–19 h** to unload, against 1–7 h for daytime arrivals.

#### Phase 2 — halts and unusual halts *(2026-10-03)*

Route halts = `gps_stop_events` that start between `dt_trip_start` and `dt_trip_ata`, typed
with the trip page's `_classify_stop`. **Unusual** = all of:

1. **not at a known place**: > 400 m from the nearest named node (`i_wpnt_mt`) and outside the
   facility radius of the lane's origin/destination point (median first/last point of the
   line-haul route traces). Radius = min(3 km, ¼ of the origin–destination distance);
2. **long**: ≥ max(60 min, P90 of the lane's halts *other than* night rests);
3. **not an ordinary night rest**: a night rest ≤ 10 h is excused only where 3+ lane trips stop.

Why the rule reads this way *(measured 2026-10-03)*:

- **`s_place_class` is unusable for this today:** 167,938 of 178,234 stop events (94%) are
  `unclassified` — the classifier has not run since the archive replay, and its facility anchors
  carry KPI 7 / B1's truncated-trail error. Known-place is decided per lane at query time.
- **Most halts are not route halts.** On CRM BARA 5,853 of 12,040 halts start before dispatch
  and 1,578 after arrival; only the in-haul ones count.
- **Night rests inflate a plain P90.** On long hauls the 6–7 h night rests set the bar so high
  that a 4 h daytime stop on an empty road never registers — hence P90 over non-night halts.
- **The taxonomy's "Night rest" has no ceiling** (any 6 h+ night start), so a 38 h halt was
  being excused as sleep; capped at 10 h.
- **Short city lanes legitimately have ~no unusual halts:** on CRM BARA 1,898 of 2,212 route
  halts sit within 500 m of an endpoint — the waiting happens inside the plants.
- **Long hauls are dominated by multi-day waits at staging points.** JAMSHEDPUR → RUDRAPUR,
  Aug–Sep: 190 unusual halts on 96 trips, 124 of them at spots 3+ lane trips use (median 9 h),
  52 over 12 h. These are labelled *recurring* rather than hidden.

Ranking gains its 10% unusual-halts axis (`unusual_per_100_trips`, lower is better); per-carrier
`unusual_index` = carrier rate ÷ lane rate, flagged above 1.5.

#### Phase 3 — best route and route choice *(2026-10-03)*

- **Signature** = ordered `s_wpnt1` names the line haul passed within 2 km, kept only between 10%
  and 90% of the trip's own km and only if seen on ≥ 20% of the lane's complete traces; ≥ 60%
  shared places merge; variants that would *display* the same 8-name line merge.
- **Only arrived trips with complete traces** (start/end within max(5 km, 10% of span) of the lane
  endpoints, which are themselves taken from arrived trips only). Variants need 5+ trips.
- **Score** (lower is better) = 0.50 × median transit index ÷ best + 0.25 × median km ÷ best +
  0.25 × P90/P50 of the index. Map line = the variant's medoid trip's own track.
- **Route choice per carrier**: share on each variant, share on the best, and time lost = the
  carrier's median transit − the best variant's median.

Measured on the way *(2026-10-03)*:

- **Plant gates split lanes.** Using every landmark, RUDRAPUR had 17 variants, GAMHARIA 50 and
  CRM BARA 84, differing mainly by the dispatch gate. The en-route cut fixes the long hauls.
- **Never-arrived trips poison both endpoint and signature.** On SANAND 21 of 47 "complete"
  traces were trips closed without arriving; they skewed the common-place set and pulled the
  median destination point away until no real journey reached it.
- JAMSHEDPUR → DHENKANAL (Aug–Sep): **A** via Baharagora / Baripada, 130 trips, 455 km, median
  50 h 23 m; **B** via Karanjia / Anandpur, 42 trips, 392 km (shortest) but 66 h 20 m. SUPER SONIC
  runs 61% of its trips on B and loses 16 h 49 m against A.
- City lanes still fragment into street-level variants (GAMHARIA: 8 scored); their transit is
  mostly in-plant waiting, so the page says route choice explains little there.

#### Phase 4 — planning and trends *(2026-10-03)*

- **Promised transit time** per feed = P85 of transit over the 90 days before the window, rounded
  up (whole hours from 6 h, half hours below), shown with P50/P75/P90 and the share of window
  trips each level would have met. Still a baseline, not a contracted STD (KPI 1 option A open).
- **Detention cost** = Σ max(0, destination detention − 4 h free) per carrier × a rate per
  truck-hour **typed on the page**. No rate exists in the data, so none is assumed.
- **Best dispatch hour** = the departure hour (≥ 5 arrived trips) with the lowest median transit
  index; shown with median transit and on-time per hour.
- **Weekly trend** for the lane and each carrier. Empty weeks are kept as zero-trip weeks so a
  data gap breaks the line instead of being bridged.

Measured *(2026-10-03)*:

- JAMSHEDPUR → DHENKANAL: history P85 = 56.6 h, but only **59.6%** of Aug–Sep trips met it — the
  lane got slower (week of 21 Sep: 160 trips, median 56 h). A promise set from history would
  have been broken 4 times in 10.
- JAMSHEDPUR → GAMHARIA: departures 00:00–04:00 run **88–100%** on time vs 0–58% for 05:00–09:00.
- Weeks of 10 Aug, 17 Aug, 31 Aug and 7 Sep have **zero** trips on DHENKANAL — the 2026-08-10/11
  trail loss (B3) and the sync pause, now visible as gaps in the trend.

The legacy Route Detail sections are back on TTA data: departure heatmap, top drivers, recent
trips (linking to `/tta/:tripNo`), and drill-downs through the `analytics.*` catalog narrowed by
`origins`/`destinations` (added to `dashboard_filters`). "On time vs baseline" deliberately has
no drill: `analytics.otd_pct` grades against the placeholder ETA and would not reconcile.

Maps: CARTO `dark_all` now returns an "API KEY REQUIRED" placeholder for every tile. All six
Leaflet maps go through `frontend/src/lib/mapTiles.ts`: `VITE_MAP_TILE_URL` /
`VITE_MAP_TILE_ATTRIBUTION`, default OpenStreetMap darkened with CSS (light-use only under OSM's
tile policy — configure a provider for production traffic).

#### Top transporters, delay drivers, checkable numbers *(2026-10-04)*

- **Top transporters on the route** = the 5 carriers with most trips (5+ with GPS stop data), each
  with a plain-language reason. On arrived trips with GPS stops, transit = time halted (stops ≥ 10
  min) + time moving, exactly, so a carrier's **average** gap to the lane splits exactly into a
  halting gap + a moving gap (averages, because medians do not add). Extra reasons: best-route use
  < 50%, unloading wait ≥ 2 h over the lane, unusual halts > 1.5× the lane, suspicious stops ≥ 2×
  the lane (2+), GPS dark ≥ 2× the lane.
- **What goes with slow trips** = Spearman rank correlation of transit with each trip factor (≥ 20
  trips). Measured *(2026-10-04)*: time halted is the strongest factor on every lane checked —
  ρ = 0.57 DHENKANAL, 0.49 RUDRAPUR, 0.74 GAMHARIA; distance, route and dispatch hour are weak.
  On DHENKANAL, Utility Transport is +42.8 h vs the lane, +48.0 h of it halting; on RUDRAPUR,
  Western Carriers +20.2 h, +41.2 h halting. Labelled correlation, not cause.
- **Check the numbers** — `GET /routes/lane/trips` returns one row per trip with every input and
  its upstream column (`tta_trips.*`, `tta_trip_metrics.*`, `gps_stop_events`, `tta_trip_route`),
  and the page's per-KPI drawers export it as CSV. Cross-check built in: TMS transit minutes vs
  arrival − dispatch matched on **178 of 178** DHENKANAL trips.

#### Suspicious stops (pilferage leads) and GPS going dark *(2026-10-04)*

Each assumption was measured, then handed to an independent agent told to refute it.

| Assumption | Verdict | What the data showed |
|---|---|---|
| "GPS went down" = any ping silence | **Refuted** | 97.8% of 20,475 silences ≥ 30 min are parked; 62% are exactly 55–65 min (device check-in), a 2nd family at exactly 90 min; 11% of devices never check in |
| A place where GPS keeps going dark is suspicious; 3+ carriers = dead zone | **Refuted** | Moving blackouts: 262 events, only 2 cells with 3+; recurring places are gates and yards; CJ DARCL is half of all events (dark on 18% of trips vs 0–7%) — a fleet/device pattern |
| Few vehicles stopping at a spot = suspicious | **Partly refuted** | Only meaningful where many pass: candidate spots median 64 passing trips vs 601 for other long stops. Not home bases (1.9% repeat), not night sleep (25% vs 26% base) |
| "No dhaba/pump" needs OpenStreetMap | **Refuted** | OSM had zero fuel/food within 2 km of two known highway dhabas and nothing at 5 of 8 isolated stops. The feed's 419 amenity-named places, by true distance, work; `i_wpnt_mt` must not be used for it (the 65% "isolated" figure came from it; true figure 18.5%, 34.3% beyond 50 km) |

**Suspicious stop** = a route halt that passes **all** of: 30 min – 4 h · not a night stay (2 h+
starting 20:00–05:59) · 10–90% into the trip (by time) and > 20 km from either lane end · ≥ 30
trips drive past (busiest cell of the ~750 m 3×3 neighbourhood) · ≤ 2 vehicles ever stopped there
(all traffic, `gps_place_grid`) · not the same vehicle on 2+ trips · no feed-named
fuel/food/parking/toll/weighbridge within 2 km. The page shows the funnel of how many halts each
check removed. Always labelled a lead, never theft (KPI 2 / B3).

**Strongest lead** = a suspicious stop with a second signal: another vehicle stood within ~500 m
overlapping by 15 min+ **and only once on the trip**, or the same trip's GPS went dark within 30 km.

Tuned on the first real run *(2026-10-04)*, each change for a measured reason:

- **6 h → 4 h cap, and night stays removed.** With a 6 h cap, RUDRAPUR and SANAND survivors were
  dominated by 5–6 h stops starting 20:00–01:00 at ~85% of the trip — drivers sleeping (the
  taxonomy only calls ≥ 6 h a night rest). After the change every survivor is a daytime stop.
- **Meeting vs convoy.** The first "two trucks at the same lonely spot" hit on DHENKANAL was two
  SIDHU trucks — which co-stopped **37 times** on that trip; SUPER SONIC with a SAIZAR truck
  21 times. That is driving in convoy, not a handover, so `together ≥ 2` is labelled convoy and
  shown, but does not raise priority.
- **Carrier rates need trips.** SIDHU showed a 18.4× index from 4 trips; carriers under 5 trips are
  listed, never flagged.

Result on Aug–Sep windows: DHENKANAL 25 suspicious stops (14 per 100 trips), RUDRAPUR 39, SANAND
25; one strongest lead each (UNION ROADWAYS 44 min with a GPS blackout on RUDRAPUR; TEJAS CARGO
94 min with a blackout on SANAND). City lanes (GAMHARIA) have none — every halt is within 20 km
of an end. Silence backfill verified complete (2026-10-04): 135,429 silences on 8,260 trips; 0 of 300 live and 0 of 400 archive trips without rows had a gap of 30 min or more.

**GPS dark** per carrier/vehicle, not per place: moving blackout = reappears > 5 km away at
≥ 10 km/h implied after ≥ 30 min silence; parked outage = parked silence > 2× that device's own
check-in interval (180 min if unknown); devices that never check in are labelled and not judged.

New durable tables (`migrations/schema_route_suspicion.sql`): `gps_silence_events` (every ≥ 30 min
ping gap, recorded during stop extraction and replayed from the archive) and `gps_place_grid`
(~275 m cells: trips passing, vehicles stopping; full rebuild from `tta_trip_route` +
`gps_stop_events` in the scheduled catch-up). Council scripts: `scratchpad/council/` (not in repo).

Not done, by evidence: place-level "GPS black spot" flags (not supported at this volume);
OSM as a utility source (coverage too sparse to prove absence).

---

## KPI 9 — Operations page: cycle split, route performance, SDA compliance, TAT, unloading, vendors

Requested 2026-10-15 from seven screenshots of another product (eTrans-style widgets). Built as a new
**Operations** page (`frontend/src/pages/Operations.tsx`) with its own API (`/api/v1/ops/*`,
`backend/app/api/ops.py`, `backend/app/services/ops_kpis.py`). Business wording: "typical" = median,
"9 in 10 within" = 90th percentile. All values read the shared trip frame, so consignor, one-feed and
departure-date rules match every other page.

| Widget | Status | Notes |
|---|---|---|
| Cycle-time split | ✅ minus parking | Stages: booking→dispatch (plant vivo), driving, stoppage, unloading wait; "held near plant" (fence) shown only when 80%+ of trips have it (773 of 3,399 all-time) |
| Route performance (weekly) | ✅ minus detours | Lanes with 5+ completed trips; predictability = 9-in-10 time ÷ typical (≤1.25 reliable, ≤1.6 variable) |
| Destination / consignee compliance | ⚠️ SDA derived | SDA = most common whole-day ETA gap per destination (90 days, 5+ trips, 60%+ agreeing) — B2 |
| Turnaround time | ⚠️ minus parking | Plant time = plant vivo (= booking→departure, B3); full cycle = booking→release at consignee |
| Unloading at consignee | ✅ | Arrival→release; 0 with no release = unknown |
| Best vs worst vendors | ✅ | On-time %; 5+ trips to be ranked (user decision) |

### Blockers

- **B1 — No parking / yard data.** Park-in → works-in (TP dwell) needs the eTrans park report; no field in
  the 56 zonal / 43 local feed keys; `s_gate_entry_no` 0% filled. User: "leave it for now".
- **B2 — SDA is derived, not mastered.** 4,866 of 5,788 zonal ETAs since 1 Aug are departure + whole days; the
  per-destination mode matched the customer's SDA for every checkable destination (Dankuni 2d, Sanand 6d,
  Medchal 6d, Varanasi 4d, Bidadi 4d, Berhampur Court 3d). +24 h (2,029 trips) cannot be told apart from a
  real 1-day SDA. No standard km exists, so no detour column.
- **B3 — "Works in" is not proven.** Plant vivo equals booking→departure on every trip that has it.
- **B4 — Multi-drop legs.** One leg per trip number is stored (10% of zonal trips have 2–3 legs), so
  destination, consignee and unloading figures cover that leg only.
  **Fixed forward 2026-10-15:** `tta_trip_legs` (PK trip_no + trip_seq, `migrations/schema_trip_legs.sql`)
  stores every leg as ingestion receives it (`tta_ingestion._upsert_leg`). Compliance, unloading, the
  SDA derivation and vendor on-time count per delivery (`ops_kpis.deliveries`); cycle split, TAT and
  route performance stay per truck trip. Trips loaded before 15 Oct keep their one stored leg until
  re-pulled (zonal bounded backfill); the table starts empty.

Verified 2026-10-15 against raw SQL (zonal, departures 1–30 Sep): 28 checks — unloading, TAT, vendors,
route performance, SDA, compliance rows (Sanand, Bangalore City, Chandauli Majh, one consignee) and every
cycle-split share match; one vendor-count difference is the app's deliberate case-folding of carrier names.

---

## KPI 10 — Hired vs owned vehicles

**Asked for:** 2026-10-15, "a KPI for hired vs owned vehicles, exposed through the API".
**Built:** `GET /api/v1/ops/fleet-mix` (`backend/app/api/ops.py`, `services/ops_kpis.fleet_mix`,
`tests/test_ops_kpis.py`). Same filters as every Operations KPI: `consignor_id`, `trip_scope`
(ZONAL default | LOCAL), `date_from`/`date_to` on the departure date. API only; no page.

### Feasibility

✅ for the zonal feed. The provider marks each trip's vehicle `Own` or `Market`
(`tta_trip_metrics.s_service_provider`, mapped to `own_market` in `load_df`). Measured 2026-10-15 on
the live DB: filled on **7,922 of 7,922** zonal trips (363 Own, 7,559 Market, 1 July–30 Sep), filled on
**0 of 30,508** local trips, and **no vehicle is ever marked both** (0 of 3,326) — so it is a property of
the vehicle, not of the trip.

### Blockers

- **B1 — LOCAL feed carries no mark.** `field_reported = false` and every value is null on LOCAL; the
  response says so instead of showing 0% hired.
- **B2 — The owned fleet is one company under two spellings.** `SAIZAR Enterprise Pvt. Ltd.`
  (180 owned + 217 hired, Aug–Sep) and `SAIZAR ENTERPRISES PVT. LTD` (101 owned, 0 hired) are the only
  rows with owned trips. `load_df` folds case and whitespace variants but not punctuation/plural ones
  (needs the business-owned alias list, see KPI 3 / B3), so the API reports **"2 transporters"** with
  owned vehicles and runs the like-for-like on the first spelling only (116 owned vs 137 hired trips on
  24 shared lanes). Stated in the response `notes`. Until the alias list exists, read the two SAIZAR rows
  as one company.
- **B3 — Confounded headline.** The fleet-wide owned-vs-hired performance rows compare SAIZAR's own
  trucks (long lanes: typical transit 84.6 h) with everyone else's hired trucks (32.8 h). That is a
  lane-mix difference, not a fleet-type effect; the `like_for_like` block is the comparison to use.

### Formula

```
kind(trip)        = Owned if s_service_provider = 'Own', Hired if 'Market', else unknown
share_pct(kind)   = trips(kind) / trips with a mark × 100
performance(kind) = over completed trips (arrived, transit > 0): on_time_pct (provider delivery status),
                    typical / 9-in-10 transit, typical unloading wait, typical plant time, GPS uptime,
                    speed violations per trip (trips that report telemetry only)
like_for_like     = per transporter with ≥ 5 trips of each kind: the same performance set over the lanes
                    where it ran both kinds
by_transporter    = owned / hired trips, hired %, distinct vehicles of each kind
by_lane           = owned / hired trips and, where both ran, on-time % and typical transit per kind
weekly            = hired % by departure week (Mon–Sun)
```

### Verified 2026-10-15 (zonal, departures 1 Aug–30 Sep, raw SQL vs API)

| Figure | SQL | API |
|---|---|---|
| Hired trips / vehicles / transporters | 5,507 / 2,715 / 49 | 5,507 / 2,715 / 49 |
| Owned trips / vehicles / transporters | 281 / 199 / 2 | 281 / 199 / 2 |
| On time, hired / owned (app rule: provider status, delta fallback — fallback used on 0 trips) | 87.7% / 96.5% | 87.7% / 96.5% |
| SAIZAR (first spelling) like-for-like, owned vs hired on 24 shared lanes | — | 96.8% vs 93.8% on time; typical transit 98.6 h vs 98.8 h; unloading 8.3 h vs 6.7 h |

First reading: on the same lanes SAIZAR's own trucks arrive on time a little more often and travel at
the same speed, but wait 1.6 h longer to unload. Two months, one company — a pattern to watch, not a
conclusion.

---

## Maintaining this file

- One `## KPI n — <name>` section per KPI, with the same four subsections:
  **Feasibility**, **Blockers**, **Formula**, **Placement & build steps**.
- Add a row to the [Register](#register) table for every new entry.
- Blockers are numbered `Bn` within their KPI so they can be cited from code
  review, tickets and other entries.
- Never record a figure that was not measured. Stamp the date on every number and
  add its query to [Appendix A](#appendix-a--verified-data-facts).
- When a blocker clears, update the status in the Register and leave the blocker
  in place with a note on how it was resolved — the reasoning is the value.
