# Carbon Footprint — Trip and Transporter — Design

**Date:** 2026-08-27
**Status:** Awaiting review
**Surface:** `/trips/:id`, `/transporters`, `/transporters/:name`, fleet tile on `/analytics`
**Feasibility:** [KPI_FEASIBILITY.md § KPI 4](../../KPI_FEASIBILITY.md#kpi-4--carbon-footprint--trip-and-transporter)

---

## 1. Goal

Report estimated CO₂e per trip and per transporter, derived from distance and
vehicle type, with every assumption visible and editable on screen.

Two audiences, decided up front:

| Now | Later |
|---|---|
| Internal dashboard — where the carbon is, which lanes and carriers carry it | External ESG / Scope 3 Category 4 reporting |
| A modelled estimate is acceptable if the model is legible | Needs measured fuel or payload; **blocked today** |

The schema is designed so the second arrives without a rewrite. It is not built
now, because the branches that would serve it have zero rows to test against.

---

## 2. Scope

**In scope**

- Two reference tables: an emission-class master and an `s_asset_type → class` map.
- One service computing CO₂e on read, plus a method stamp on every result.
- Three read endpoints (trip, transporter, fleet) behind the existing filter dependency.
- A carbon tab on the existing config panel — every assumption editable.
- CO₂e on the transporter list and detail pages, and in trip comparison.

**Out of scope**

- Tonne-km, load factor, or empty-running metrics — no payload data exists ([§4.1](#41--no-payload-anywhere)).
- Any carbon target, budget, or reduction-tracking feature.
- Annual or projected figures — the corpus is 29 days ([§4.5](#45--a-29-day-window)).
- Transporter name normalisation. Pre-existing and product-wide; noted, not fixed here.

---

## 3. The governing assumption

> **CO₂e = distance × a per-class factor. Nothing is measured.**

No fuel consumption, no payload weight, no engine data exists in this corpus. Every
number this feature produces is an activity-based estimate: distance travelled,
multiplied by a published emission factor for a vehicle class inferred from a free-text
label.

That is a legitimate and standard methodology — it is how GLEC default factors are
meant to be used when primary data is unavailable. It is **not** a measurement, and the
UI must never let it read as one.

Everything in §4 follows from this single assumption.

---

## 4. What the data cannot do

Measured 2026-08-27 against local `smart_truck`, 4,457 valid trips. Full evidence in
[KPI 4](../../KPI_FEASIBILITY.md#kpi-4--carbon-footprint--trip-and-transporter).

### 4.1 — No payload, anywhere

`d_inv_qty` is populated on all 4,457 rows and **every value is 0.00**. `s_material_desc`
is 100% NULL. `load_weight_kg` and `fuel_consumed` are 0 of 5,882. `c_trip_type` (laden
vs empty) is 100% NULL.

**So gCO₂e per tonne-km — the ISO 14083 / GLEC metric an auditor asks for — is impossible.**
Do not publish one. A fabricated denominator is worse than an absent metric.

### 4.2 — Intensity restates vehicle mix, not efficiency

Per-transporter intensity across all 47 carriers spans **705 to 893 g/km** — which are
exactly the `RIGID_HEAVY` and `ARTIC` class factors. With no payload and no measured
fuel, a carrier's intensity is a distance-weighted average of its own class factors and
nothing else.

**The metric has no behavioural content.** It shows fleet composition. It must be labelled
as such and must never be presented as an efficiency ranking — ranking carriers on it
ranks them by how many trailers they own.

### 4.3 — Vehicle type has no tonnage

`s_asset_type` has 42 values, but `TRAILER` and `HEAVY VEHICLE` alone cover **81.1% of
km**. No GVW, no axle count, no capacity column anywhere. `TRAILER` spans roughly 25 t to
49 t units.

One thing does work: **zero assets carry more than one `s_asset_type`**, so an
`asset_type → class` map cannot drift under a vehicle.

### 4.4 — Idle is a guess worth a fifth of the total

No ignition on/off flag exists, so an idling engine and a parked one are
indistinguishable. All we have is 118,930 stopped hours (26.7 h per trip).

| `idle_fraction_of_stoppage` | Idle CO₂e | Share of total |
|---|---|---|
| 1.00 — what the current cost model assumes | 477.3 t | 22.6% |
| **0.20 — proposed default** | **95.5 t** | **5.5%** |

### 4.5 — A 29-day window

Valid trips span 2026-07-13 → 2026-08-11. Every total carries its window. No annualisation.

### 4.6 — What does work

Distance is trustworthy: present on 99.9% of valid trips, 1,964,040 km total, implied
fleet speed **35.5 kmph**, only 26 trips (0.6%) above 60 kmph and none over 3,000 km.

---

## 5. Data model

Two reference tables. Both small enough to maintain by hand.

```sql
CREATE TABLE emission_class (
    s_class_code       VARCHAR(16) PRIMARY KEY,
    s_label            VARCHAR(64)  NOT NULL,
    d_g_co2e_per_km    DECIMAL(8,2) NOT NULL,
    d_g_co2e_per_idle_h DECIMAL(8,2) NOT NULL,
    s_gvw_band         VARCHAR(32),          -- documentation only; not used in maths
    s_source           VARCHAR(128) NOT NULL,-- provenance, shown in the UI
    dt_modified        TIMESTAMP DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE asset_type_class_map (
    s_asset_type       VARCHAR(100) PRIMARY KEY,
    s_class_code       VARCHAR(16)  NOT NULL,
    dt_modified        TIMESTAMP DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
    CONSTRAINT fk_atcm_class FOREIGN KEY (s_class_code)
        REFERENCES emission_class(s_class_code)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
```

**Not tenant-scoped.** Emission factors are physics, not consignor policy — unlike
`lane_std` in [KPI 1](../../KPI_FEASIBILITY.md#kpi-1--destination-level-tat-against-the-std),
where an unscoped norm would leak one consignor's commercial terms into another's view. A
diesel litre emits the same everywhere. The *queries* are still consignor-scoped; the
*factors* are global.

### 5.1 — Seed values

Derived from the existing cost model's 4.0 kmpl at 2.68 kg CO₂/L, so carbon and rupees
start in agreement rather than drifting from day one.

| `s_class_code` | Raw `s_asset_type` | Trips | g/km | g/idle-h |
|---|---|---|---|---|
| `ARTIC` | `TRAILER` | 2,534 | 893 | 4,020 |
| `RIGID_HEAVY` | `HEAVY VEHICLE` | 1,428 | 705 | 4,020 |
| `CODED` | 35 model-coded values | 259 | 838 | 4,020 |
| `UNKNOWN` | NULL / unmapped | 114 | 838 | 4,020 |
| `RIGID_MED` | `TRUCK` | 49 | 536 | 3,200 |
| `LCV` | `LIGHT VEHICLE`, `TATA 407` | 42 | 335 | 2,144 |
| `TIPPER` | `HYVA`, `DUMPER` | 31 | 705 | 4,020 |

`g/km = 1000 ÷ kmpl × 2.68`. The derived values land inside the commonly cited GLEC/DEFRA
ranges for the same classes (articulated HGV ≈ 800–950 g/km, LCV ≈ 250–350 g/km). That
agreement is the only external validation available without measured fuel, and it is worth
recording because it is the one check that would have caught a unit error.

> **Unverified against source.** Those comparison ranges, and the 2.68 / 3.29 kg CO₂e per
> litre factors in [§6.4](#64--emission-factor-basis), are from general reference rather
> than from a document held in this project. Confirm them against the current published
> DEFRA / GLEC tables — and record the edition and year in `s_source` — before any figure
> leaves the building. Everything else in this spec was measured against `smart_truck`.

An `s_asset_type` absent from the map resolves to `UNKNOWN` and is **flagged in the
response**, never silently defaulted. A new vehicle type appearing in the feed must be
visible, not absorbed.

---

## 6. Computation

### 6.1 — The formula

```
class_code      = asset_type_class_map[s_asset_type]  ?? 'UNKNOWN'
driving_co2e_kg = d_distance_travelled_km × g_co2e_per_km(class) / 1000
idle_co2e_kg    = (i_stoppage_time_min / 60) × idle_fraction × g_co2e_per_idle_h(class) / 1000
total_co2e_kg   = driving_co2e_kg + idle_co2e_kg
```

### 6.2 — Computed on read, never stored

The factors are user-editable. A stored `co2e_kg` would go stale the instant someone
edits the config, and would need invalidation logic that nobody will remember to run.

Contrast `i_pings_in_window` in
[KPI 3](../../KPI_FEASIBILITY.md#b1--gps-received-cannot-be-measured-correctly-on-existing-trips),
which *must* be denormalised because its input — raw GPS pings — is purged after 10 days.

> **The rule: denormalise when the input is perishable, not when the output is expensive.**

Distance and asset type are both durable columns on `tta_trips` / `tta_trip_metrics`.
Recomputing costs one join against a 42-row table.

### 6.3 — The method stamp

Every computed row carries how it was derived, from day one:

```
co2_method = 'measured_fuel'   -- tier 1: fuel_consumed present.  0 rows today
           | 'payload_tkm'     -- tier 2: load_weight_kg present. 0 rows today
           | 'class_distance'  -- tier 3: all 4,457 rows today
```

Tiers 1 and 2 are **not implemented** — only the column and the resolver's fallback order
are. Building untestable branches now is how they end up broken on the day they are
finally needed. What this buys is that adding them later touches one service, not the API
contract or the UI.

### 6.4 — Emission factor basis

| Basis | kg CO₂e / L | Use |
|---|---|---|
| **Tank-to-wheel** (combustion only) | **2.68** | Internal dashboards — the default |
| Well-to-wheel (adds upstream refining and transport) | 3.29 | Scope 3 Category 4 reporting |

Configurable, and stamped on every result. A number computed TTW and read as WTW
understates by 23%.

---

## 7. What each surface reports

### 7.1 — Trip

Driving kg, idle kg as a **separate line**, total, and the class plus factor that produced
them. A trip's carbon should be fully re-derivable from what is on screen.

### 7.2 — Transporter

Distance is strongly bimodal — p50 22.3 km, p90 1,606.2 km — so the fleet is half in-plant
shuttling and half cross-country haulage:

| Haul band | Trips | Driving CO₂e | Share |
|---|---|---|---|
| Shuttle < 50 km | 2,227 (50%) | 19.4 t | **1.2%** |
| Regional 50–500 km | 742 | 190.3 t | 11.6% |
| Long-haul > 500 km | 1,202 (27%) | 1,426.6 t | **87.2%** |

**Half the trips produce 1.2% of the carbon.** A league table on total CO₂e ranks carriers
by how much long-haul they won, not by anything they control.

So the transporter view reports three things and never a bare total:

1. **Total CO₂e** — the inventory number
2. **Intensity (g/km)** — labelled *fleet composition*, with §4.2's limitation on its face
3. **Split by haul band** — so like is compared with like

Grouped on `s_trans_name`, matching the existing API
([transporters.py:52](../../../backend/app/api/transporters.py#L52)). This correctly merges
VIRK CARGO MOVERS' three `i_trans_id` values, but splits carriers appearing under two
spellings — SAIZAR reports 247.7 t and 73.6 t as separate rows instead of one carrier at
~321 t. Carbon must group the way the rest of the product groups, or the carbon page lists
different carriers than the transporter page. Caveat goes on the UI; the fix is a separate
piece of work.

### 7.3 — Fleet

One tile: total CO₂e for the active filter window, with the window stated on it.

### 7.4 — Exclusions

The 282 zero-km trips and 4 NULL-distance trips earn zero driving CO₂e but non-zero idle
CO₂e. They are **excluded from every intensity denominator** — a per-km rate over zero km
is undefined — while remaining in absolute totals. Dropping them from the numerator
instead would understate the fleet.

---

## 8. Honesty rails

Non-negotiable, and the reason this section exists as its own heading:

1. **Label it "Estimated CO₂e"**, never "Carbon Footprint" unqualified. Same discipline as
   the hotspots subsystem's "anomalous stopping, not theft" disclaimer
   ([hotspots.py:41](../../../backend/app/api/hotspots.py#L41)).
2. **Every figure ships with its factor, source and method.** A number without provenance
   is not auditable, and this one will eventually be audited.
3. **Idle is always a separate line.** It rests on an unverifiable assumption worth up to
   22.6% of the total ([§4.4](#44--idle-is-a-guess-worth-a-fifth-of-the-total)).
4. **Intensity carries its limitation on the tile, not in a tooltip.** Someone will
   otherwise make a procurement decision on a number that only describes fleet mix.
5. **No tonne-km until real weights exist.**
6. **Unmapped asset types are surfaced**, not absorbed into a default.

---

## 9. Placement & build steps

| # | File | Change |
|---|---|---|
| 1 | `migrations/schema_carbon.sql` | Both tables plus seed rows from §5.1 |
| 2 | `backend/app/services/carbon.py` | Factor resolver, SQL fragments, method stamp, haul-band split |
| 3 | `backend/app/api/carbon.py` | Trip / transporter / fleet endpoints behind `dashboard_filters`, so consignor scope and date window carry over unchanged |
| 4 | [tta_config.py:14](../../../backend/app/services/tta_config.py#L14) | `DEFAULT_CARBON` — factor basis, `idle_fraction_of_stoppage`, per-class overrides |
| 5 | [CostConfigPanel.tsx](../../../frontend/src/components/tta/CostConfigPanel.tsx) | Carbon tab; every assumption editable and sourced |
| 6 | [TransporterList.tsx](../../../frontend/src/pages/TransporterList.tsx), [TransporterDetail.tsx](../../../frontend/src/pages/TransporterDetail.tsx) | CO₂e column and card, haul-band split, §8 caveats |
| 7 | [TripCompare.tsx:52](../../../frontend/src/components/compare/TripCompare.tsx#L52) | Carbon group beside the existing Cost group |
| 8 | [drilldown_catalog.py](../../../backend/app/services/drilldown_catalog.py) | Register the drill so a carbon tile opens its contributing trips |

---

## 10. Testing

| What | How |
|---|---|
| Factor resolution | Each of the 42 `s_asset_type` values maps to its expected class; an unseen value resolves to `UNKNOWN` **and sets the flag** |
| Formula | Fixed trip fixtures — known km and stoppage produce known kg, including the zero-km and NULL-distance cases |
| Idle fraction | Changing the config changes idle kg proportionally and leaves driving kg untouched |
| Exclusions | Zero-km trips appear in totals but not in any intensity denominator |
| Rollup | Per-transporter totals sum to the fleet total; band splits sum to the transporter total |
| Regression | Fleet total reproduces **1,636.3 t driving / 95.5 t idle** on the current corpus at the seed factors and `idle_fraction = 0.20` |
| Scoping | A consignor-scoped request never returns another consignor's trips — same contract as the rest of the API |

The regression figure is the valuable one: it pins the whole chain — mapping, factors,
formula and rollup — to a single number verifiable by one SQL query.

---

## 11. Open questions

1. **Is a vehicle master with GVW coming?** It replaces §5.1's seven-class approximation
   with real tonnage bands and upgrades every factor from an assumption to a specification.
2. **Can payload weight be captured per trip?** The largest single unlock — the difference
   between an inventory number and a metric that can actually compare carriers
   ([§4.1](#41--no-payload-anywhere), [§4.2](#42--intensity-restates-vehicle-mix-not-efficiency)).
3. **Tank-to-wheel or well-to-wheel by default?** TTW for internal use, WTW if the number
   will ever reach a customer's Scope 3 report.
4. **Should the idle-fraction correction also apply to the existing rupee cost model?**
   It is the same assumption. Fixing it in one place and not the other leaves the two
   disagreeing, but correcting it changes cost figures users have already seen.
