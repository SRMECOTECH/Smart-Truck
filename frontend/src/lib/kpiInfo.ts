/**
 * Central copy for the KPI "eye" explainers. Each entry says, in plain language,
 * what the metric means and exactly how it is computed. Keeping it here keeps the
 * wording consistent across the Dashboard, the analytics suite and Waypoints.
 */
export interface KpiInfo {
  what: string;
  formula?: string;
  assumptions?: string;
  source?: string;
}

export const KPI_INFO = {
  // ── Main Dashboard ──────────────────────────────────────────────
  totalTrips: {
    what: 'Zonal (long-haul) trips that departed within the selected date range. Local-feed trips are counted on TTA Analytics only.',
    formula: 'COUNT(trips) WHERE trip_start ∈ [from, to]',
  },
  activeDrivers: {
    what: 'Distinct drivers who ran at least one trip in the selected range. Trips with no driver name all share one "Unknown" placeholder, which counts as one driver here, so the real number of drivers is higher.',
    formula: 'COUNT(DISTINCT driver_id)',
  },
  vehicles: {
    what: 'Distinct vehicles that ran at least one trip in the selected range.',
    formula: 'COUNT(DISTINCT vehicle_id)',
  },
  totalDistance: {
    what: 'Total kilometres covered by trips in the range that recorded a distance.',
    formula: 'SUM(trip_km)',
  },
  avgSpeed: {
    what: 'Door-to-door speed: each trip’s km ÷ hours from departure to arrival (loading, waits and halts included), averaged per trip. Not driving speed — TTA Analytics shows km ÷ moving time.',
    formula: 'AVG(trip_km ÷ (ata_in − trip_start) h)',
  },
  etaSuccess: {
    what: 'Share of trips that arrived on or before their promised ETA, among trips with a known outcome (trips that never arrived are left out).',
    formula: 'SUM(eta_met = 1) ÷ COUNT(eta_met) × 100',
  },

  // ── Analytics · Executive Overview ──────────────────────────────
  otd: {
    what: 'On-time delivery — share of deliveries the provider marks on time (falls back to arrival vs ETA). Counted per delivery, as eTrans lists them: a two-drop trip counts twice. Local-feed trips carry no delivery status and are left out.',
    formula: 'on_time_deliveries ÷ deliveries_with_an_outcome × 100',
  },
  avgTransit: {
    what: 'Average provider transit time per delivery, dispatch to the arrival at that drop. Force-closed deliveries reported as 0 are left out. Mixes local and zonal trips unless you filter by trip scope.',
    formula: 'AVG(transit_hours) over deliveries, 0 excluded',
  },
  deliveries: {
    what: 'Deliveries — one per eTrans record. A multi-drop trip has one record per drop, so this matches the row count of the eTrans report for the same departure dates. Averages and percentages on this page are taken over deliveries.',
    formula: 'COUNT(eTrans records)',
  },
  totalTripsDistinct: {
    what: 'Distinct trip numbers. A multi-drop trip counts once here and once per drop under Deliveries.',
    formula: 'COUNT(DISTINCT trip_no)',
  },
  medianTransit: {
    what: 'Median transit time — half of trips are faster, half slower. Robust to outliers.',
    formula: 'MEDIAN(transit_hours), 0 excluded',
  },
  totalKm: {
    what: 'Total distance across all filtered trips.',
    formula: 'SUM(distance_km)',
  },
  transporters: {
    what: 'Distinct transporters (carriers) appearing in the filtered window.',
    formula: 'COUNT(DISTINCT transporter)',
  },
  avgDetention: {
    what: 'Average time trucks sat detained at the destination: gate-out minus arrival there.',
    formula: 'AVG(detention_hours)',
  },
  violationsPerTrip: {
    what: 'Average number of speed-limit violations per trip, over trips that report violation data (local-feed trips don’t).',
    formula: 'SUM(speed_violations) ÷ trips with violation data',
  },
  delayWhenLate: {
    what: 'Among trips that were late, the average size of the delay.',
    formula: 'AVG(ata_dt − eta_dt) for late trips, in hours',
  },
  dispatchLead: {
    what: 'Average lead time from booking to actual dispatch.',
    formula: 'AVG(dept_dt − booking_dt) in hours',
  },
  gpsCompliance: {
    what: 'Share of trips whose GPS tracker was working for at least the target share of the journey (default 90%). Only trips the provider reports an uptime for are counted: it does so once a trip has arrived, and never for the Local feed.',
    formula: 'trips with gps_uptime_pct >= 90 / trips with a gps_uptime_pct x 100',
    source: 'tta_trip_metrics.d_uptime_pct (provider up_time_per)',
  },
  gpsUptime: {
    what: 'Average share of the journey with live GPS coverage (tracking quality).',
    formula: 'AVG(gps_uptime_pct)',
  },
  marketShare: {
    what: 'Share of trips run on market (hired) vehicles rather than own fleet, among trips that record own/market.',
    formula: 'market_trips ÷ trips with own/market recorded × 100',
  },

  // ── Waypoint Analysis ───────────────────────────────────────────
  waypointsRegistered: {
    what: 'Distinct waypoints seen in GPS data up to the last pattern rebuild (not live — see "pattern refreshed" on a waypoint), each with an accumulated behaviour pattern.',
    formula: 'COUNT(DISTINCT waypoint)',
  },
  stopEvents: {
    what: 'Total number of discrete stop events recorded across all waypoints.',
    formula: 'SUM(stop_events)',
  },
  totalStandstill: {
    what: 'Total standstill (stopped) time accumulated across every waypoint.',
    formula: 'SUM(stopped_min)',
  },
  longestStop: {
    what: 'The single longest stop recorded at any waypoint, first to last stopped ping. Not split on GPS silence, so a device outage while parked reads as one long stop.',
    formula: 'MAX(longest_stop_min)',
  },
  worstWaypoint: {
    what: 'The waypoint with the most accumulated standstill time — the biggest time sink.',
    formula: 'waypoint with MAX(stopped_min)',
  },
} satisfies Record<string, KpiInfo>;

export type KpiInfoKey = keyof typeof KPI_INFO;
