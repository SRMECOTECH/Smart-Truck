# Smart-Truck — Future Models That Add Business Value

> High-value models we can add **using the same trip data we already collect** (plus a few that need one extra field). Each entry states the business problem, the data we have vs need, the approach, and the value. Ordered by **value-per-effort** so it doubles as a build sequence.

Legend for data readiness:
- 🟢 **Ready** — all inputs already in our data
- 🟡 **Mostly ready** — needs a summary refresh or light derivation
- 🔴 **Needs new data** — requires a field/feed we don't reliably capture yet

---

## Phase 0 — Truth & Data Hygiene (build first, cheap, pure SQL)

### F0.1 — Three-Stage Delay Decomposition 🟢
- **Problem:** a late arrival is one number; we can't tell if the loss was at origin, in transit, or at unload.
- **Data:** `dt_booking, trip_start, trip_eta, ata_in, trip_end`.
- **Approach:** split total delay into origin-hold / transit / closeout shares per lane. Descriptive.
- **Value:** sends each fix to the right owner (yard team vs driver vs receiver) instead of blaming drivers.

### F0.2 — ETA Optimism-Bias Detector 🟢
- **Problem:** promised ETAs are systematically too optimistic on some lanes, eroding trust.
- **Data:** `trip_start, trip_eta, ata_in, route`.
- **Approach:** per-lane bias = actual transit − promised transit; flag lanes with chronic optimism. Regression/diagnostic.
- **Value:** fixes the *promise*, feeds a smarter ETA buffer, cuts penalty events.

### F0.3 — Data-Integrity & Backdating Radar 🟡
- **Problem:** timestamps entered late/before the event silently corrupt every metric (e.g. 5AM placeholder defaults).
- **Data:** `dt_created, dt_modified, trip_start, ata_in, trip_end`.
- **Approach:** rule + z-score checks on entry latency and round-number timestamps. Anomaly.
- **Value:** protects the accuracy of all other models — the credibility foundation.

### F0.4 — Invoice-Delay / Cash-Leakage Tracker 🟢
- **Problem:** invoices raised days after delivery slow down cash collection.
- **Data:** `trip_end, invoice_no, dt_created, customer`.
- **Approach:** invoice lag distribution per client/branch; % raised >48h. Descriptive.
- **Value:** tightens order-to-cash — direct working-capital impact.

---

## Phase 1 — The Morning Control Tower (the demo that sells the platform)

### F1.1 — In-Transit Stuck-Trip Detector 🟢
- **Problem:** trips silently stall — elapsed far exceeds promised, no arrival, no alert.
- **Data:** `trip_start, trip_eta, trip_status`, current time.
- **Approach:** live elapsed-vs-promised ratio threshold + anomaly score. Real-time.
- **Value:** proactive rescue — a phone call converts a complaint into a save.

### F1.2 — Revenue-at-Risk Nowcast 🟡
- **Problem:** leadership can't see how much shipment value is threatened *right now*.
- **Data:** SLA breach probability (existing model) × shipment value proxy (lane/client).
- **Approach:** expected-loss aggregation over the live risk feed. Risk/forecasting.
- **Value:** one money number that aligns the floor to protect the highest-value shipments first.

### F1.3 — Transporter Reliability League Table 🟢
- **Problem:** carriers are picked on price with no objective, multi-factor score.
- **Data:** `i_trans_id`, on-time, cancellation, completion, data-quality per carrier.
- **Approach:** weighted composite with volume smoothing; ranked. Ranking/risk.
- **Value:** shift volume to reliable carriers; leverage in rate negotiations.

### F1.4 — Network Health Index (0–100 daily) 🟡
- **Problem:** no single trusted pulse of operational health for the CEO.
- **Data:** on-time %, stuck rate, cancellations, idle assets, integrity flags.
- **Approach:** normalise + weight components into one score with driver attribution. Composite KPI.
- **Value:** a shared daily number that focuses the whole org on the biggest detractor.

### F1.5 — Idle-Vehicle & Turnaround Detector 🟢
- **Problem:** assets sit unused (depreciating) and turnaround gaps waste capacity.
- **Data:** `asset_id` trip sequence, `trip_end`, next `trip_start`.
- **Approach:** idle-gap and turnaround detection per asset. Descriptive.
- **Value:** redeploy parked capital; add trips without adding trucks.

---

## Phase 2 — Prescription (from "what happened" to "do this now")

### F2.1 — Driver-Swap Uplift Recommender 🟡
- **Problem:** we suspect some drivers are better on some lanes but never quantify the swap.
- **Data:** `driver × route` on-time history (we have this).
- **Approach:** causal matching to estimate uplift — *"B instead of A on Route 27 → −18% late."* Causal/recommendation.
- **Value:** lift service using drivers we already employ, no hiring.

### F2.2 — Departure-Time Shift Advisor 🟡
- **Problem:** dispatch times are habitual, not optimised against known congestion.
- **Data:** lane delay by hour × day (`route_time_patterns`).
- **Approach:** simulate finish time across candidate departures; pick the best. Prescriptive/optimization.
- **Value:** *"delay Route 14 by 25 min to clear the 5–6pm window"* — a zero-cost lever.

### F2.3 — Dynamic ETA-Buffer Recommender 🟢
- **Problem:** flat ETA buffers over-promise on volatile lanes, over-pad on stable ones.
- **Data:** transit-time distribution per lane.
- **Approach:** buffer = the percentile of transit that hits a target service level (e.g. 95%). Prescriptive.
- **Value:** balances winning bids (tight promise) vs penalties (missed promise).

### F2.4 — Asset-to-Trip Assignment Optimizer 🟡
- **Problem:** assignment ignores current truck position → needless deadhead & idle.
- **Data:** asset last destination vs next trip origin.
- **Approach:** min-cost assignment minimising empty km + turnaround. Optimization.
- **Value:** deadhead reduction is direct daily fuel + time savings.

### F2.5 — Shipment Priority & Load Sequencing 🟡
- **Problem:** under tight capacity, low-value shipments block critical ones.
- **Data:** shipment value proxy, `trip_eta`, breach risk (existing model).
- **Approach:** rank by value × urgency × SLA-risk. Ranking/optimization.
- **Value:** protects the critical few when capacity is constrained.

---

## Phase 3 — Advanced Intelligence (the competitive moat)

### F3.1 — Freight-Flow Network Graph + Bottleneck Detector 🟢
- **Problem:** the fleet is managed as a list of trips, never seen as the network it is.
- **Data:** origin/destination nodes, volume, delay.
- **Approach:** build a weighted graph; rank bottleneck corridors (delay × volume) and critical hubs (centrality). Graph/network.
- **Value:** fixing one high-volume bottleneck beats fixing many small lanes.

### F3.2 — Backhaul-Gap / Empty-Return Finder 🟢
- **Problem:** trucks run loaded one way, empty back on imbalanced corridors.
- **Data:** directional volume per node/edge.
- **Approach:** inbound vs outbound imbalance ratio per corridor. Network/optimization.
- **Value:** every filled backhaul converts a cost leg into a revenue leg.

### F3.3 — Client Churn-Risk Predictor 🟢
- **Problem:** accounts quietly wind down (falling volume + rising lateness); we notice at zero.
- **Data:** client booking trend, delay streaks, cancellations.
- **Approach:** churn/survival model on widening inter-booking gaps. Predictive/survival.
- **Value:** saving one large account dwarfs most operational optimisations.

### F3.4 — Delay Attribution (SHAP Explainability) 🟢
- **Problem:** when a trip is late we can't say how much came from driver vs route vs time vs carrier. *(This upgrades the SLA model's rule-based "reasons" into true math.)*
- **Data:** existing SLA/delay model features.
- **Approach:** SHAP contribution per trip and in aggregate. Explainable AI.
- **Value:** directs scarce fix-effort to the real root cause, not the loudest anecdote.

### F3.5 — Cancellation & No-Show Predictor 🟢
- **Problem:** trips that cancel after an asset is committed waste positioning and capacity.
- **Data:** client/lane/carrier cancellation history, booking lead time, `trip_status`.
- **Approach:** classifier on cancellation/no-show outcome. Classification.
- **Value:** reclaim phantom capacity and sell it to real demand.

### F3.6 — Cascading-Delay Propagation Forecaster 🟡
- **Problem:** a truck late on leg 1 quietly dooms its next scheduled trips; nobody models the ripple.
- **Data:** asset/driver trip sequence, `trip_end` vs next `trip_start`.
- **Approach:** propagate expected finish through the schedule chain. Predictive/graph.
- **Value:** breaking one cascade can save several downstream penalties at once.

### F3.7 — Fuel-Cost Estimator 🔴
- **Problem:** no per-trip fuel/cost estimate for pricing and cost control. *(Model code exists — `fuel_predictor.py` — but is untrained.)*
- **Data:** have distance/duration; **need** fuel logs / load weight / vehicle-efficiency data.
- **Approach:** GradientBoosting/RandomForest regression once fuel data is captured. Regression.
- **Value:** cost-per-trip visibility → margin management and smarter pricing.

### F3.8 — Reinforcement-Learning Dispatch Policy 🟡
- **Problem:** greedy per-trip decisions are locally optimal but globally leave on-time & utilisation on the table.
- **Data:** historical trips as a simulator environment.
- **Approach:** offline-trained RL policy maximising long-run (on-time − cost). Reinforcement learning.
- **Value:** global optimisation — the endgame moat vs Amazon Relay / Uber Freight / Samsara.

---

## Summary — Priority vs Data Readiness

| Model | Phase | Readiness | Headline value |
|-------|-------|-----------|----------------|
| Delay Decomposition | 0 | 🟢 | Fix the right owner |
| ETA Optimism Bias | 0 | 🟢 | Honest promises |
| Data-Integrity Radar | 0 | 🟡 | Trustworthy metrics |
| Invoice-Delay Tracker | 0 | 🟢 | Faster cash |
| Stuck-Trip Detector | 1 | 🟢 | Rescue before complaint |
| Revenue-at-Risk Nowcast | 1 | 🟡 | Money-first triage |
| Transporter League Table | 1 | 🟢 | Better carrier mix |
| Network Health Index | 1 | 🟡 | One CEO number |
| Idle/Turnaround Detector | 1 | 🟢 | Redeploy capital |
| Driver-Swap Uplift | 2 | 🟡 | Service, no hiring |
| Departure-Shift Advisor | 2 | 🟡 | Zero-cost time saved |
| Dynamic ETA Buffer | 2 | 🟢 | Win bids, avoid penalties |
| Assignment Optimizer | 2 | 🟡 | Cut deadhead/fuel |
| Priority Sequencing | 2 | 🟡 | Protect critical loads |
| Network Graph + Bottlenecks | 3 | 🟢 | Structural fixes |
| Backhaul-Gap Finder | 3 | 🟢 | Revenue on empty legs |
| Client Churn Predictor | 3 | 🟢 | Save accounts |
| Delay Attribution (SHAP) | 3 | 🟢 | True root cause |
| Cancellation Predictor | 3 | 🟢 | Reclaim capacity |
| Cascade Forecaster | 3 | 🟡 | Stop delay ripples |
| Fuel-Cost Estimator | 3 | 🔴 | Margin visibility (needs fuel data) |
| RL Dispatch Policy | 3 | 🟡 | Long-run optimisation moat |

> **The rule of thumb:** almost everything valuable is already buildable on the data we hold. The only true data gap is **fuel/load capture** (for cost models). Everything else is effort, not new data.
