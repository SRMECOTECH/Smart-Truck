# Making Smart-Truck Truly NexGen — Data & Feature Wishlist

*Written in plain language, 2026-07-16. Two parts: (A) what extra data to ask
for in the feed, and (B) what features that data unlocks. Items marked ✅ are
already live today.*

---

## What we already have working (so we don't re-plan it)

- ✅ TTA trip + trip-wise GPS storage (consignor FK, raw + parsed metrics, raw_json safety net)
- ✅ Per-trip GPS analysis report: lifecycle windows (booking→dept→ata→ata_out→closing),
  stops with business classification, speed intelligence, driving score, waypoint
  journey, cost model
- ✅ On-demand weather impact (Open-Meteo at the trip's own path + times, cached)
- ✅ Real India map (dark tiles) with glowing stop hot-zones; Ctrl+scroll zoom so
  the page never zooms by accident
- ✅ Fleet-wide GPS Network page: India density heatmap (all movement / stop
  hot-zones), waypoint dwell leaders, waypoint×hour jam heatmap, state-wise activity
- ✅ Trip comparison (2–4 trips head-to-head with best-value highlighting)
- ✅ Scale plumbing for ~3,000 trips/day: nightly backup with rotation +
  GPS retention purge (archive to compressed files first, then delete)

---

## Part A — Data to ask for (each line = one ask to the data team / device vendor)

### A1. High value, probably easy to get

| Ask | Why it matters (in one line) |
|---|---|
| **Ignition on/off flag** per ping | Separates "engine idling" (fuel burning) from "parked" — makes the idle-fuel cost REAL instead of estimated |
| **Driver ID on the trip** (license no / employee code, not just name+mobile) | Unlocks true driver scorecards, fatigue tracking and driver-vs-driver comparison — today two "RAJESH KUMAR"s merge into one |
| **Odometer reading** at trip start/end | Cross-checks GPS distance; catches GPS drift and device tampering |
| **Fuel data** (tank level sensor, or even just refuel bills per trip) | The #1 CEO metric — actual ₹/km instead of a model; catches fuel theft when tank drops while parked |
| **Load weight / tonnage per trip** | Cost per tonne-km, and explains why a loaded climb is slow (not the driver's fault) |
| **Planned route / lane polyline** (or at least planned distance) | Route-deviation alerts: "vehicle left the corridor near Barhi at 02:10" |
| **Geofence events from the plant** (gate-in, weighbridge, gate-out timestamps) | Splits the 37-hour "pre-dispatch" window into queue vs loading vs paperwork — that's where this sample trip lost the most time |

### A2. Worth asking, medium effort

| Ask | Why |
|---|---|
| **Harsh-event flags from the device** (accelerometer: harsh brake/accel/turn) | Our speed-delta proxy works, but the device's accelerometer is the truth |
| **Battery / device-health fields** (external power cut, GPS signal quality) | Tamper detection: driver unplugging the tracker shows up instantly |
| **Toll-crossing data** (FASTag transactions) | Free ground-truth waypoints + actual toll cost per trip |
| **Trip freight / billing amount** | Revenue per trip → margin per trip → margin per lane, the ultimate lane ranking |
| **Consignee gate timestamps** (like the plant's) | Splits detention into queue vs unloading vs paperwork at the destination too |

### A3. The moon-shots (ask once, smile if we get them)

- **Live streaming feed** (webhook/MQTT instead of daily files) → real-time tracking wall, live ETA, instant alerts
- **Driver app check-ins** (rest declared, issue photos) → context for every long stop
- **Tyre-pressure / CAN-bus data** → predictive maintenance

---

## Part B — Features these unlock (ranked by wow-per-effort)

### B1. Build next (works with data we ALREADY have)

1. **Detention league table** — rank consignees/plants by average detention hours
   (we already compute per-trip detention; just aggregate). The single most
   actionable money number: "BMW Ventures holds our trucks 14 h on average."
2. **Lane intelligence page** — for each origin→destination lane: avg transit,
   best/worst trip, night-driving share, weather-loss minutes, cost. Uses the
   comparison engine across all trips on a lane.
3. **Vehicle utilization calendar** — GitHub-style calendar per vehicle: green =
   revenue-moving day, amber = idle day, red = no data. Fleet under-utilization
   jumps out instantly.
4. **Alert engine on ingest** — when a new trip file loads: overspeed > X,
   detention > Y h, night-driving > Z %, GPS-vs-declared distance gap → rows in
   the existing `alerts` table + a bell in the UI.
5. **ETA model on our own data** — once ~2–4 weeks of trips accumulate
   (3,000/day = plenty), train XGBoost on lane × hour × day features. The
   ml_service scaffolding already exists in this repo.
6. **Stop-purpose learning** — cluster stop locations across trips (DBSCAN, like
   nextGen-FMS geofences): auto-discover dhabas, fuel stops, yards; name them once,
   every future trip inherits the label.
7. **Weekly auto-report** — one-click PDF/HTML: fleet KPIs, worst lanes, top
   detention offenders, driver league. (LLM narrative layer plugs in here — the
   analysis JSON is already structured for it.)

### B2. Needs A1 data

- **True fuel economics** (needs fuel + ignition): real ₹/km per lane/vehicle/driver, theft alerts
- **Plant time-split** (needs gate events): queue vs loading vs paperwork — turns the 37-h pre-dispatch black box into three fixable numbers
- **Route-deviation alerts** (needs planned route): live corridor policing
- **Driver scorecards that stick** (needs driver ID): monthly driver ranking with driving-score trend

### B3. Needs live feed (the real "nexGen" end-state)

- Live tracking wall (all vehicles on the India map, moving)
- Predictive ETA push notifications to consignees
- Geofence-triggered automation (auto gate-pass on approach)
- Anomaly stream: route deviation / long unexplained stop / device offline → phone alert within minutes

---

## Database notes at 3,000 trips/day (already in place, for the record)

- ~3,000 trips × ~1,000 pings ≈ **3M GPS rows/day ≈ 90M/month**. Plan:
  - `tta_trip_gps` keeps only the **retention window** (default 180 days, `.env: GPS_RETENTION_DAYS`);
    older pings are archived to `backups/archive/*.jsonl.gz` then deleted in batches — trips/metrics stay forever (small).
  - Nightly `python -m backend.app.services.db_maintenance daily` (Task Scheduler) = backup + purge.
  - When fleet-wide queries slow down (~50M+ rows), add a nightly **pre-aggregated
    summary** (per waypoint/day and per 0.02° cell/day) and point the Network page at it —
    the service layer (`tta_network.py`) was written so only the SQL source changes.
  - If volume 10×es, the same schema ports to partitioned MySQL or a lakehouse table;
    the ping natural key (trip, device, timestamp) already matches that world.
