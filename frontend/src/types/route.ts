export interface RouteSummaryRow {
  id: number;
  origin: string;
  destination: string;
  route_name: string;
  trip_count: number;
  avg_duration_min: number;
  eta_success_rate: number | null;
  avg_distance_km: number;
}

export interface RouteTimePattern {
  hour_of_day: number;
  day_of_week: number;
  avg_duration: number;
  trip_count: number;
  eta_success_rate: number | null;
}

export interface RouteTopDriver {
  driver_id: number;
  driver_name: string;
  trip_count: number;
  avg_duration: number;
  eta_rate: number | null;
}

export interface RouteDetail {
  summary: RouteSummaryRow;
  time_patterns: RouteTimePattern[];
  top_drivers: RouteTopDriver[];
  recent_trips: Array<{
    id: number;
    dispatch_entry_no: string;
    driver_name: string;
    asset_id: string;
    trip_start: string;
    trip_duration_minutes: number;
    eta_met: boolean | null;
    avg_speed_kmph: number;
  }>;
}

// ── Lane analysis over TTA trips (GET /routes/lanes, /routes/lane) ──────────
export interface LaneRow {
  origin: string;
  destination: string;
  trips: number;
  valid_trips: number;
  median_transit_hours: number | null;
  avg_km: number | null;
  median_dest_detention_hours: number | null;
  transporters: number;
  last_trip: string;
}

export interface LaneBaseline {
  baseline_hours: number | null;
  p50_hours: number | null;
  trips: number;
  confidence: 'high' | 'low' | 'none';
  grade_from: string | null;
  baseline_from?: string;
  percentile?: number;
}

export interface LaneStats {
  trips: number;
  valid_trips: number;
  median_transit_hours: number | null;
  p90_transit_hours: number | null;
  transit_spread_hours: number | null;
  transit_index: number | null;
  transit_index_spread: number | null;
  graded_trips: number;
  on_time_pct: number | null;
  late_trips: number;
  avg_delay_when_late_hours: number | null;
  median_dest_detention_hours: number | null;
  dest_detention_breach_pct: number | null;
  dest_detention_n: number;
  median_plant_hours: number | null;
  plant_n: number;
  median_origin_fence_hours: number | null;
  origin_fence_n: number;
  driving_hours_per_trip: number | null;
  stoppage_hours_per_trip: number | null;
  stop_ratio_pct: number | null;
  running_speed_kmph: number | null;
  driving_trips: number;
  driving_excluded: number;
  halt_trips: number;
  stops_per_trip: number | null;
  stops_per_100km: number | null;
  avg_halt_minutes: number | null;
  halt_hours_per_trip: number | null;
  unusual_halts: number;
  unusual_per_100_trips: number | null;
  unusual_hours_per_trip: number | null;
  avg_km: number | null;
  gps_uptime: number | null;
  gps_compliance_pct: number | null;
  gps_trips_measured: number;
  gps_target_pct?: number;  // overview only: the compliance target used
}

export interface LaneTransporter extends LaneStats {
  name: string;
  score: number | null;
  grade: string;
  rank: number | null;
  qualified: boolean;
  share_pct: number;
  unusual_index: number | null;
}

export interface UnusualHalt {
  trip_id: number;
  vehicle: string | null;
  transporter: string | null;
  start: string;
  end: string;
  minutes: number;
  halt_type: string;
  near: string | null;
  near_km: number | null;
  lat: number;
  lng: number;
  progress_pct: number | null;
  other_trips_here: number;
  recurring: boolean;
}

export interface LaneHalts {
  origin_point: [number, number] | null;
  destination_point: [number, number] | null;
  unusual_threshold_min: number | null;
  facility_radius_m: number | null;
  mix: { type: string; halts: number; minutes: number; share_pct: number | null }[];
  by_hour: { hour: number; minutes_per_trip: number }[];
  by_hour_carrier: Record<string, number[]>;
  unusual: UnusualHalt[];
  unusual_total: number;
  unusual_recurring: number;
}

export interface RouteVariant {
  id: string;
  trips: number;
  share_pct: number;
  medoid_trip: number;
  median_transit_hours: number | null;
  median_km: number | null;
  median_index: number | null;
  reliability: number | null;
  score: number;
  best: boolean;
  fastest: boolean;
  shortest: boolean;
  landmarks: string[];
  summary: string;
  polyline: [number, number][] | null;
}

export interface LaneRoutes {
  complete_trips: number;
  incomplete_trips: number;
  no_landmark_trips: number;
  variants: RouteVariant[];
  by_carrier: { name: string; trips: number; shares: Record<string, number>; dominant: string;
                best_route_pct: number; time_lost_hours: number | null }[];
  rules: { enroute: [number, number]; common_share: number; merge_jaccard: number; min_trips: number;
           weights: { speed: number; km: number; reliability: number } };
}

export interface GpsDarkEvent {
  trip_id: number; vehicle: string | null; transporter: string | null; device: string | null;
  kind: 'moving_blackout' | 'parked_outage' | string;
  from: string; to: string; minutes: number; jump_km: number; implied_kmph: number | null;
  lat: number; lng: number; lat_to: number; lng_to: number;
  moving_before: boolean; device_interval_min: number | null;
  where: string; end_km: number | null; counted: boolean;
}

export interface SuspiciousStop {
  trip_id: number;
  vehicle: string | null;
  transporter: string | null;
  start: string;
  minutes: number;
  hour: number;
  lat: number;
  lng: number;
  progress_pct: number | null;
  trips_passing: number;
  stop_vehicles: number;
  nearest_utility: string | null;
  nearest_utility_kind: string | null;
  nearest_utility_km: number | null;
  gps_dark_nearby: boolean;
  end: string | null;
  gps_points: number | null;
  spread_m: number | null;
  longest_silence_min: number | null;
  feed_place: string | null;
  feed_place_m: number | null;
  met_vehicles: { vehicle: string; transporter: string | null; together: number; convoy: boolean;
                  trip_id: number; start: string; end: string; lat: number; lng: number }[];
  met_once: boolean;
  convoy: boolean;
  priority: 'high' | 'review';
}

export interface TopTransporter {
  name: string;
  trips: number;
  share_pct: number;
  measured_trips: number;
  avg_transit_hours: number | null;
  gap_hours: number | null;
  halting_gap_hours: number | null;
  moving_gap_hours: number | null;
  km_gap: number | null;
  on_time_pct: number | null;
  grade: string | null;
  rank: number | null;
  best_route_pct: number | null;
  headline: string;
  reasons: string[];
}

export interface WeeklyPoint {
  week: string;
  trips: number;
  median_transit_hours: number | null;
  on_time_pct: number | null;
  median_dest_detention_hours: number | null;
  unusual_per_100_trips: number | null;
}

export interface LanePlanning {
  promise: { scope: string; history_trips: number; window_trips: number; confidence: 'high' | 'low' | 'none';
             levels: { pctl: number; hours: number | null; hit_pct: number | null }[];
             suggested_hours: number; suggested_hit_pct: number | null }[];
  detention_free_hours: number;
  detention_by_carrier: { name: string; trips: number; detained_trips: number; chargeable_hours: number | null }[];
  detention_chargeable_hours: number | null;
  dispatch_by_hour: { hour: number; trips: number; median_transit_hours: number | null; median_index: number | null;
                      on_time_pct: number | null; median_dest_detention_hours: number | null }[];
  best_dispatch_hour: number | null;
  dispatch_min_trips: number;
  weekly: WeeklyPoint[];
  weekly_by_carrier: Record<string, WeeklyPoint[]>;
}

export interface LaneAnalysis {
  lane: { origin: string; destination: string; scopes: Record<string, number>; first_trip: string; last_trip: string };
  window: { date_from: string; date_to: string };
  baselines: Record<string, LaneBaseline>;
  baseline_days?: number;   // ROUTE_STD_DAYS: days before the window the baseline reads
  overview: LaneStats & { transporters: number };
  halts: LaneHalts;
  routes: LaneRoutes;
  planning: LanePlanning;
  top_transporters: {
    lane_avg_transit_hours: number | null; lane_avg_halt_hours: number | null; lane_avg_moving_hours: number | null;
    measured_trips: number; par_hours: number | null;
    top: TopTransporter[]; all: TopTransporter[];
  };
  delay_drivers: { factor: string; label: string; rho: number | null; trips: number; strength: string; reading: string }[];
  suspicious_stops: {
    rules: { min_minutes: number; max_minutes: number; night_stay_min: number; min_carrier_trips: number;
             route_from: number; route_to: number; end_clear_km: number;
             max_stop_vehicles: number; min_trips_passing: number; utility_clear_m: number };
    checked: number;
    funnel: { step: string; remaining: number }[];
    stops: SuspiciousStop[];
    lane_per_100_trips?: number | null;
    by_carrier: { name: string; trips: number; suspicious: number; per_100_trips: number | null; vehicles: number;
                  index: number | null; enough_trips: boolean }[];
    disclaimer?: string;
  };
  gps_dark: {
    rules: { moving_jump_km: number; moving_min_kmph: number; fallback_minutes: number; flag_ratio: number };
    trips: number; dark_trips: number; lane_dark_pct: number | null; no_check_in_devices: number;
    by_carrier: { name: string; trips: number; dark_trips: number; dark_pct: number | null;
                  moving_blackouts: number; parked_outages: number; parked_at_ends: number; flag: boolean }[];
    by_vehicle: { s_asset_id: string; transporter: string; dark_trips: number }[];
    events: GpsDarkEvent[];
  };
  time_patterns: { day_of_week: number; hour_of_day: number; trip_count: number; median_transit_hours: number | null }[];
  top_drivers: { driver_name: string; trips: number; transporter: string | null;
                 median_transit_hours: number | null; on_time_pct: number | null }[];
  recent_trips: { trip_id: number; dept: string | null; transporter: string | null; vehicle: string | null;
                  driver: string | null; scope: string; status: string | null; transit_hours: number | null;
                  on_time: boolean | null; dest_detention_hours: number | null; arrived?: boolean }[];
  transporters: LaneTransporter[];
  best: string | null;
  worst: string | null;
  rank_min_trips: number;
  rank_weights: { metric: string; lower_is_better: boolean; weight: number }[];
  detention_by_arrival_hour: { hour: number; median_hours: number | null; trips: number }[];
  detention_breach_hours: number;
}
