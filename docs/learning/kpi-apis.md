# Learning notebook — the KPI APIs, one at a time

Follows [etl-sync.md](etl-sync.md). The ETL fills the tables; this notebook covers how each API turns
those tables into the numbers a customer sees, with a numbers check for each and the place to change it.

Appended to, never overwritten — one section per API.

---

## 1. `GET /api/v1/tta/dashboard/kpis` — the headline cards (2026-10-26)

### The path of a request

1. **Route** `dashboard_kpis` (`backend/app/api/tta_dashboard.py:90`). FastAPI first runs
   `dashboard_filters` (`:22`), which turns the query string into one dict: dates, `||`-separated lists
   (transporters, destinations, …), the feed, and the GPS target (default 90).
   - The feed comes from `resolve_trip_scope` (`backend/app/core/sql.py:57`): empty means ZONAL, and
     asking for both feeds is a 400. There is no "all feeds" total by design.
   - If the caller is scoped to a consignor (`consignor_scope`), that id wins and any consignor picked in
     the filter bar is ignored (`:58-63`).
2. **Service** `kpis` (`backend/app/services/tta_dashboard.py:454`) →
   `apply_filters(load_df(conn), f)` → `_kpi_block` (`:423`).

### `load_df`: one big table in memory

`load_df` (`:183`) runs one SQL query (`_LOAD_SQL`, `:75`) over **every** trip, then does the maths
in pandas. The query joins `tta_trips` (trip facts: vehicle, transporter, driver, origin) to
`tta_trip_legs` (delivery facts: dates, status, transit, detention, km, uptime). So:

- **One row = one delivery**, decided 2026-10-18 to match how eTrans lists them. A 3-drop trip is 3 rows.
- Every delivery measure comes from its own leg. A blank on a leg stays blank; it is never filled from
  the trip row (the comment at `:59-74` explains the trip that made this rule necessary).
- The result is cached for 60 s (`_CACHE_TTL_S`, `:121`). After that, the old frame is still served while
  one background thread rebuilds it (`load_df` `:190-195`). **A number on screen can be up to ~1–2
  minutes behind the database.** Keep that in mind when you compare the screen with a fresh SQL query.

Then `_load_df_locked` (`:218`) derives the columns the cards use:

| Column | Rule | Line |
|---|---|---|
| `transit_hours` | eTrans transit minutes ÷ 60; **0 or less → blank** (force-closed, never ran) | `:237-238` |
| `detention_hours` | detention minutes ÷ 60; **0 with no gate-out → blank** ("not released yet", not "no wait") | `:239-242` |
| `plant_vivo_hours` | plant time minutes ÷ 60, no exclusions | `:245` |
| `delivery_delta_hours` | early (negative) / late (positive) minutes ÷ 60 | `:246` |
| `dispatch_lead_hours` | departure − booking; negative → blank | `:251,254` |
| `avg_speed_kmph` | **distance ÷ moving hours**, kept only if 1 < speed ≤ 110 | `:274-278` |
| `is_on_time` | status contains "on time" → 1; contains "delay" → 0; no status → early/late sign; nothing → blank | `:280-286` |
| `transporter` | case variants folded onto the most-used spelling | `:268-271` |

### `apply_filters`

`apply_filters` (`:345`): consignor id, then **departure date of the delivery** (`dept_dt`, `date_to`
inclusive), then the list filters. Transporter and consignee match ignoring case.

### `_kpi_block`: the cards

All of them are plain pandas over the filtered rows. `mean()` skips blanks, so a blank never counts as 0.

| Card | Formula | Counted per |
|---|---|---|
| `trips` | distinct trip numbers | trip |
| `deliveries` | rows | delivery |
| `otd_pct` | 100 × mean(`is_on_time`), blanks left out | delivery |
| `avg_transit_hours`, `median_transit_hours` | mean / median of `transit_hours` | delivery |
| `avg_delay_when_late_hours` | mean `delivery_delta_hours` of the late rows | delivery |
| `avg_detention_hours` | mean `detention_hours` | delivery |
| `avg_plant_vivo_hours`, `avg_dispatch_lead_hours` | means | delivery |
| `total_km` | **sum** of `distance_km` | delivery (see problem 1) |
| `avg_km_per_trip` | mean `distance_km` — despite the name, per delivery | delivery |
| `speed_violations` | **sum** of violations; blank if no row has the field | delivery (see problem 1) |
| `avg_gps_uptime` | mean uptime % | delivery |
| `gps_compliance_pct` | 100 × share of rows with uptime ≥ target (90) | delivery |
| `avg_speed_kmph` | mean of the per-row speed | delivery |
| `market_share_pct` | share of rows whose service provider is "Market" | delivery |

**The deltas** (`kpis` `:458-475`): the same block for the window of equal length just before
(18–24 Oct is compared with 11–17 Oct), and `delta_pct = 100 × (now − before) ÷ before`.

### The numbers check

`scripts/kpi_checks/prove_dashboard_kpis.py <from> <to> <ZONAL|LOCAL>` calls the real `kpis()` and
recomputes every card in plain SQL on `tta_trip_legs`. Run on 2026-10-26:

| Card | App | SQL |
|---|---|---|
| trips / deliveries | 886 / 982 | 886 / 982 |
| OTD % | 85.1 | 85.1 |
| avg transit h | 68.4 | 68.4 |
| avg detention h | 12.0 | 12.0 |
| avg plant vivo h | 20.5 | 20.5 |
| total km | 525,752 | 525,752 |
| avg GPS uptime / compliance % | 96.0 / 90.8 | 96.0 / 90.8 |
| speed violations | 171,184 | 171,184 |
| avg speed km/h | 36.9 | 36.9 |

ZONAL, 18–24 Oct. All 12 match. LOCAL for the same week also matches: 3,421 trips, transit 8.3 h, plant
7.5 h, and blank for OTD, km, uptime, violations and speed, because the local feed doesn't send those
fields. The SQL in the script is what you can hand a customer as the definition.

**Trip 30328267 in this frame:**

| Leg | Status | on time | transit h | detention h | plant h | km | moving h | speed |
|---|---|---|---|---|---|---|---|---|
| 1 Dankuni | On Time Delivery | 1 | 20.32 | 3.52 | 18.93 | 296.32 | 8.02 | 36.96 |
| 2 Calcutta (GRN) | — | blank | blank (was 0) | blank (0, no gate-out) | 18.93 | blank | 0 | blank |
| 3 Calcutta | On Time Delivery | 1 | 20.32 | 3.52 | 2.43 | 296.32 | 8.02 | 36.96 |

Leg 2 drops out of OTD, transit, detention and speed, but its plant time does count, and its violations
count as 0.

### Problems found

1. **`total_km` and `speed_violations` count multi-drop trips more than once.** eTrans gives each delivery
   the distance from the origin to that drop (trip 30325186: 1,266 km to Palwal, 1,277 km to Ballabgarh),
   and repeats the trip's violation count on every delivery (162 and 162). Summing deliveries counts the
   long haul again for each drop. For 18–24 Oct zonal: **525,752 km shown vs 451,360 km driven** (+16%), and
   **171,184 violations shown vs 144,164** (+19%). It does reconcile with summing eTrans's own export in
   Excel, which is per delivery too, so a customer who checks it that way will agree with the screen.
   **Decision needed:** show the physical figure (count each trip's largest leg once) or keep the eTrans-sum
   figure and label it. The change is in `_kpi_block` (`:434,443-444`).
2. **Two "average speed" definitions.** This card is distance ÷ *moving* time (36.96 km/h for leg 1). The
   legacy `trips.avg_speed_kmph`, used by the older Dashboard/Drivers/Routes pages, is distance ÷ *whole
   journey* time (14.59 km/h, `trip_metrics.journey_metrics`). Both are right; they answer different
   questions. A customer seeing both needs to be told which one is which.
3. **`avg_km_per_trip` is per delivery.** The name says trip. With problem 1 it also leans towards the
   long hauls of multi-drop trips.
4. **GRN-closed legs count as 0 violations.** eTrans sends `0` for them, not `NA`, so they pull
   `avg_violations_per_trip` down. Small effect.

### Where to change things

| Customer asks | Change | Where |
|---|---|---|
| Count km / violations once per trip | sum per-trip max instead of per-row sum | `_kpi_block` `tta_dashboard.py:434,443` |
| A different on-time rule (e.g. grace of 2 h) | `is_on_time` | `:280-286` |
| Count force-closed trips' transit | remove the `<= 0 → blank` line | `:238` |
| GPS compliance target | already a parameter: `?gps_target=95` | `dashboard_filters` `:46` |
| Filter by arrival date instead of departure | `apply_filters` date lines (and every other page, to stay consistent) | `:351-354` |
| A new card | add a line to `_kpi_block`; if it needs a new column, add it to `_LOAD_SQL` and derive it in `_load_df_locked` | `:75`, `:218`, `:423` |
| Speed band | `SPEED_CAP_KMPH` and the `<= 1` floor | `:57`, `:277` |

After a change: run `prove_dashboard_kpis.py`, update its SQL to the new definition, and re-run
`verify_handbook.py` for the affected cards (the handbook lives in `D:\SANJOY\SmartTruck\kpi_audit3`).

### Check yourself

1. A customer filters 18–24 Oct and sees OTD 85.1%. They count "On Time Delivery" in their eTrans export
   and get a different percentage. Name two reasons it could differ.
2. Why does trip 30328267 add 2 rows to the OTD denominator, not 3?
3. You change `total_km` to count each trip once. What else on the page should change at the same time?

<details><summary>Answers</summary>

1. Rows with no status but an early/late time are counted by sign (`:285-286`); rows with neither are left
   out of the denominator, while the customer probably divides by every row. Also: the screen may be up
   to ~1–2 minutes behind (cache), and the date filter is departure date.
2. Leg 2 has no status and no early/late time, so `is_on_time` is blank and the mean skips it.
3. `avg_km_per_trip` (make it really per trip), `speed_violations` (same repetition), and the timeseries
   and group endpoints, which sum km the same way — or the cards and charts stop agreeing.

</details>

### Not yet checked

`/timeseries`, `/group` and the other dashboard endpoints use the same frame, and probably the same sums
(`_group_summary_df` `:508`). The 7 queries that read `tta_trips.dt_trip_ata` (last-delivery-wins, see
etl-sync Pass 4) are not on this endpoint, which reads the leg's arrival.

---

## 2. `GET /tta/dashboard/timeseries` and `GET /tta/dashboard/group` (2026-10-26)

Both use the same per-delivery frame as `/kpis` (section 1). Only the grouping differs.

### What they do

- **`timeseries`** (`services/tta_dashboard.py:486`, route `api/tta_dashboard.py:96`): groups rows by the
  delivery's departure **day**, **ISO week** or **month** (`granularity=D|W|M`, keys built at `:305-314`).
  Per period: trips (distinct), deliveries (rows), OTD %, average transit, average detention, **summed** km,
  **summed** violations, average dispatch lead.
- **`group`** (`:503` → `_group_summary_df` `:508`, route `:104`): groups by one field — transporter,
  destination, consignee (`customer`), lane, driver, vehicle, … (`GROUP_FIELDS` `:31`, aliases `:44`).
  Rows with a blank group value are dropped first (`:511`). Per group, the same formulas as the KPI
  cards, plus:
  - `otd_known_trips` — how many rows are behind the OTD % (actually deliveries, despite the name);
  - `schedule_variance_hours` — mean of each row's own (transit − planned), where planned = ETA − departure;
  - `violations_per_trip` — summed violations ÷ rows that have the field (per delivery, despite the name);
  - `share_pct` — group deliveries ÷ all deliveries in the filter;
  - `min_trips` drops groups with fewer distinct trips.

### The numbers check

`scripts/kpi_checks/prove_dashboard_groups.py <from> <to> <scope>`. ZONAL 18–24 Oct, run on the afternoon of 2026-10-26:

| Breakdown | Sum of group trips | vs total 907 | Sum of deliveries | vs 1,006 |
|---|---|---|---|---|
| day | 908 | +1 | 1,006 | 0 |
| week | 908 | +1 | 1,006 | 0 |
| transporter | 907 | 0 | 1,006 | 0 |
| destination | 954 | +47 | 1,006 | 0 |
| lane | 954 | +47 | 1,006 | 0 |
| consignee | 989 | +82 | 1,005 | −1 |

Top transporter (Dashmesh National Roadways) recomputed in SQL: trips 84, deliveries 84, OTD 84.6%,
transit 49.54 h, detention 11.70 h, violations/delivery 60.7 — all equal to the app.

The same week showed 886 trips in section 1 and 907 here, a few hours apart. Runs 64–69 loaded trips that
closed late. **A past week keeps growing for up to 12 days** (the recheck range, etl-sync Pass 4).

### Why the sums don't add up, and when that's right

- **Deliveries always add up** (each row is in exactly one group), except blanks: one delivery has no
  consignee, so it's in no consignee group.
- **Trips add up only for fields that are the same on every delivery** — transporter, vehicle, driver,
  origin. A multi-drop trip to Dankuni and Calcutta is one trip *to Dankuni* and one trip *to Calcutta*.
  That is correct per row, but the column can't be totalled. 47 trips in this week touch more than one
  destination.
- **Days and weeks too**, because eTrans can give each delivery its own departure. Trip 30289912: delivery 1
  left Sun 18 Oct 09:23, deliveries 2–3 left 19 Oct. It counts on both days and, since 18 Oct closes ISO
  week 42, in both weeks.
- **A date filter can cut a trip.** Trip 30280810's delivery 1 left 17 Oct, deliveries 2–3 left 18 Oct, so
  "18–24 Oct" includes two of its three deliveries.

What to tell a customer: *deliveries add up across any breakdown; trips add up across transporter, vehicle
and driver, but not across destination, customer, lane or day, because one trip can belong to several.*

### Problems found

1. The same km / violations double count as section 1, now per period and per group (`:496-497`, `:526,528`).
   `violations_per_trip` is per delivery and, with eTrans repeating the trip's count on each delivery,
   overstates multi-drop trips.
2. Three labels say "trip" for a delivery count: `otd_known_trips`, `violations_per_trip`, and section 1's
   `avg_km_per_trip`.
3. `share_pct` divides by every delivery in the filter, including the ones with a blank group value, so
   shares sum to a bit under 100%.

### Where to change things

| Customer asks | Change | Where |
|---|---|---|
| Group by a new field | add the column to `_LOAD_SQL` (`:75`), add its name to `GROUP_FIELDS` (`:31`), optional alias in `GROUP_ALIASES` | `tta_dashboard.py` |
| Trend by arrival or booking date instead of departure | build `ata_date` etc. next to `dept_date` (`:305-314`) and pick it in `timeseries` (`:490`) | `tta_dashboard.py` |
| Weeks starting Sunday, or financial months | the `dept_week` / `dept_month` keys | `:310-312` |
| A trip counted once per day, on its first departure | group on the trip's earliest `dept_dt` instead of each row's | `timeseries` `:490` |
| Another column in the scorecard | one line in the `agg(...)` | `:514-533` |

### Check yourself

1. A customer adds up the "trips" column on the destination scorecard and gets 954, but the KPI card says
   907. What do you tell them?
2. Which breakdowns would still disagree with the card if every trip had one delivery?

<details><summary>Answers</summary>

1. 47 trips delivered to more than one destination; each counts once per destination. Deliveries (1,006) add
   up on both.
2. None for trips. Consignee deliveries would still be 1 short, because of the delivery with no consignee.

</details>

---

## 3. `/funnel`, `/geo`, `/outliers`, `/fleet` (2026-10-26)

Same per-delivery frame again. Check: `scripts/kpi_checks/prove_dashboard_misc.py <from> <to> <scope>`.
Numbers below: ZONAL 18–24 Oct, 910 trips / 1,009 deliveries.

### `/funnel` — `funnel` (`services/tta_dashboard.py:740`)

Counts deliveries that have each timestamp. It is not a real funnel: each stage is counted on its own.

| Stage | Field | Deliveries | % |
|---|---|---|---|
| Booked | `booking_dt` | 1,009 | 100 |
| Departed plant | `dept_dt` | 1,009 | 100 |
| Arrived at destination | `ata_dt` | 741 | 73.4 |
| Unloaded (gate-out) | `ata_out_dt` | 639 | 63.3 |
| Trip closed | `closing_dt` | 1,009 | 100 |
| Delivery status recorded | `delivery_status` | 741 | 73.4 |

Booked, departed and closed are always 100%: the ETL only loads closed trips and the date filter needs a
departure. The useful numbers are the middle two: **26.6% of deliveries never record an arrival** (closed by
GRN, "next upload", "new trip found", …) and 10% more arrive but never record a gate-out.

### `/geo` — `geo_points` (`:551`), geocoder `tta_geo.resolve` (`services/tta_geo.py:133`)

No live geocoding. A destination is placed from a hand-typed city table (`CITY_COORDS`, `tta_geo.py:10`);
if the city isn't there, from the first **two digits** of the consignee pin code (a state-sized region); else
it is listed as unmapped. The coordinates are fixed at load (`_load_df_locked` `:316-330`), one point per
destination using its most common pin.

This week: 100% mapped, but **15 deliveries are placed by pin region only** (Athagarh, Devanhalli,
Chaliyama Rungta), so their bubble can be ~100 km off. The origin is pinned to Jamshedpur (`tta_geo.py:8`);
true today for every trip in both feeds, wrong the day another plant is added. `unmapped[].trips` counts
deliveries.

### `/outliers` — `outliers` (`:690`)

For every delivery with a transit time: group by (feed, destination), compute mean and standard deviation,
z = (transit − mean) ÷ sd. Flag |z| ≥ 3 where the group has ≥ 8 deliveries. Both are URL parameters
(`z`, clamped 1–6; `min_lane_trips`, at least 2).

Proof: 4 flagged. Top: trip 30303732 leg 1 to Jamshedpur, 48.98 h vs mean 4.7 h, sd 8.2 h over 41
deliveries → z = (48.98 − 4.7) ÷ 8.2 = 5.42, same as the app.

Caveat: the outlier is part of its own mean and sd, which pulls them towards it. In a small group a real
outlier can stay under 3.

### `/fleet` — `fleet` (`:712`)

The scorecard from section 2, run four times (vehicle category, own/market, device type, make), plus two
vehicle lists:

- `top_violating_vehicles` — per vehicle, summed violations, top 15;
- `low_gps_vehicles` — average uptime under 80% with at least 2 uptime readings; 6 this week.

**This is where the double count turns into a wrong answer.** Vehicle NL01AK1989 is first with 3,795
violations: one trip, 3 deliveries, and eTrans repeated the trip's 1,265 on each. With each trip counted once,
**the top five is a different set of vehicles**:

| | Shown by the app | Each trip counted once |
|---|---|---|
| 1 | NL01AK1989 3,795 | NL01AJ5331 2,038 |
| 2 | JH22G1453 2,808 | BR27GB1715 1,605 |
| 3 | NL01AE5059 2,375 | NL01AK7974 1,596 |
| 4 | RJ02GC5699 2,284 | NL01AL0803 1,393 |
| 5 | NL01AL1069 2,070 | JH05DY7510 1,386 |

Vehicles that made multi-drop trips are pushed up the list, and so are their transporters. The fix is the
same as in sections 1–2: take each trip's largest leg value for violations and km, then sum.

### Where to change things

| Customer asks | Change | Where |
|---|---|---|
| A destination sits in the wrong place on the map | add it to `CITY_COORDS` | `tta_geo.py:10` |
| A second plant / origin | make `ORIGIN` per trip (from `origin`) instead of one constant | `tta_geo.py:8`, `geo_points` |
| More or fewer outliers | `?z=` and `?min_lane_trips=`; or exclude the row from its own baseline | `outliers` `:697-701` |
| Low-GPS threshold | the `< 80` | `fleet` `:735` |
| A real funnel (each stage a subset of the previous) | count rows that have this stamp **and** all earlier ones | `funnel` `:742-749` |

---

## 4. Daily trip count vs eTrans, both feeds (2026-10-26)

Requirement: on every departure day, in both feeds, the app's trip count equals what the eTrans API returns.

**Check:** `scripts/kpi_checks/check_daily_counts.py [--from] [--to] [--scope]` (read-only). For each day it
asks eTrans the way the sync does and compares the exact set of (trip number, delivery) with the app's
deliveries departing that day — the count every dashboard shows for a one-day filter. Exit code 1 on any
difference.

**Result, 26 Oct 22:47:** zonal 15–26 Oct and local 18–26 Oct match on every day except trips that closed
after the last run asked for their day:

| Gap | Departed | Closed / became visible | Last run asked | Loaded by |
|---|---|---|---|---|
| local 805669, 807153 + 17 of today's | 23, 25, 26 Oct | after 21:07 | 21:06 | 22:44 run |
| zonal 30291634 | 18 Oct | 22:38 (8 days late) | ~22:35 | next run |
| local 806806, 807659 | 25, 26 Oct | after 22:45 | 22:45 | next run |

So the count can differ only by trips closed since the last sync, and never for longer than one sync
interval. No trip was lost, and the app never held a trip eTrans didn't return.

Local "closed by next upload / new trip found / GRN" trips become visible in the API later than departure +
transit suggests (805669 should have ended ~19:13 but wasn't returned at 21:06), so don't use the transit
time to judge when a record should have arrived.

**To show a customer a zero-difference day:** run the check right after a sync. To shrink the window, shorten
the sync interval on the ETL screen (production config: local 15 min, zonal 60 min).

**Nightly reconcile fixed** (`services/etl_reconcile.py`): `reconcile_day` now marks a day `mismatch` when the
app holds deliveries eTrans didn't return (`extra`), not only when some are missing; and `_app_legs` selects by
the delivery's own departure (`l.dt_trip_start`) instead of the trip header's, which is one delivery's departure
and would have flagged trips like 30289912 as extra. Test:
`test_daily_check_fails_on_an_extra_trip_not_only_a_missing_one`.

Seen in passing: truck JH05CZ2620 has a stored trip with a 7-minute GPS window (23 Oct 18:20–18:27) and no
pings, so every recheck fetches it again (`gps_missing`). Harmless, a wasted request per run for 7 days.

---

## 5. `GET /api/v1/tta/trips` — the Trips list (2026-10-26)

### What it does (`list_tta_trips`, `backend/app/api/tta.py:138`)

Plain SQL, no pandas, no cache — so it is always current, unlike the dashboard (up to ~1–2 min behind).

- **Rows: one per delivery**, via `TTA_DELIVERY_JOIN` (`core/sql.py:97`), which puts each leg's own dates,
  destination, status and measures next to the trip. `total` = number of deliveries.
- **Filters** (`where_for`, `:163`): consignor id, search (trip no, vehicle, consignor, origin, the delivery's
  destination, driver), trip status, feed, and the **delivery's** departure date (`date_frags`, `core/sql.py:13`,
  end day inclusive).
- **Trip tiles** (`:195`): total / closed / active trips and GPS coverage % (trips with at least one ping),
  counted once per trip over the trips that have a delivery in the filter.
- **Delivery tiles** (`:207`): deliveries, on-time %, average transit (0 with no arrival left out), total km,
  average detention (0 with no gate-out left out).
- **Rows** (`:229`): newest departure first, `page_size` max 200.

### What was wrong, and fixed today

1. **The trips tile was short of eTrans on 4 days.** It picked trips by the trip header's departure. The header
   holds one delivery's departure (whichever was stored last), so a trip with drops leaving on two days was
   counted on only one of them. Five such zonal trips, e.g. 30289912 (drop 1 on 18 Oct, drops 2–3 on 19 Oct),
   30278930, 30280810. Before → after, ZONAL:

   | Day | eTrans | Tile before | Tile after |
   |---|---|---|---|
   | 16 Oct | 206 | 204 | 206 |
   | 17 Oct | 180 | 179 | 180 |
   | 18 Oct | 217 | 216 | 217 |
   | 19 Oct | 156 | 155 | 156 |

   Now the tile counts the trips behind the delivery rows (`WHERE t.i_trip_no IN (… delivery rows …)`).
2. **On-time % used a different rule from the dashboard.** It used the sign of the early/late minutes only.
   Trip 30281326 is "Delay Delivery" in eTrans with 0 minutes, so the Trips page called it on time (17 Oct: 84.3%)
   and the dashboard late (83.7%). It now uses the dashboard's rule: eTrans's status first, the sign only when
   eTrans sent no status. Both show 83.7%.

**Proof:** `scripts/kpi_checks/check_daily_counts.py` now also checks, per day and feed, that the Trips page tiles
and the dashboard cards show the eTrans trip and delivery counts. After the fix both screens equal the stored
count on every day, both feeds; the only gaps left are trips closed since the last sync.

### Still per delivery / still to note

- `total_distance_km` sums deliveries — the same double count as the dashboard (waiting on your decision).
- The trip detail (`GET /tta/trips/{trip_no}`, `:252`) returns `tta_trip_metrics`, which is the **last delivery's**
  record only. For a multi-drop trip, per-delivery values have to come from the list rows, not the detail.

### Where to change things

| Customer asks | Where |
|---|---|
| Search on another field | the `search` clause in `where_for` (`tta.py:171`) |
| A new tile | add it to the trip-tile query (once per trip) or the delivery-tile query (per delivery) |
| A column in the list | the row `SELECT` (`:229`); if it is per delivery, add it to `TTA_DELIVERY_JOIN` (`core/sql.py:97`) |
| A different on-time rule | change it in BOTH `tta_dashboard._load_df_locked` (`:280-286`) and here, or the screens split again |

### Lesson: one definition, one place

The on-time rule now lives in two places (pandas and SQL) and they had drifted. The daily check catches
drift in counts and OTD; any new KPI that exists on both screens should go into that check too.

### Operational note

The local backend runs `uvicorn --reload`: saving any `.py` file restarts it and **stops a running sync**
(run 77, 22:34, "backend shutting down"). The scheduler starts zonal 2 min and local 5 min after the restart,
so nothing is lost, but edit code on a dev copy, or start with `scripts/start.ps1 -NoReload`, when the
data must stay current.
