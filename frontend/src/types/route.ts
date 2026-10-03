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
  avg_km: number | null;
  gps_uptime: number | null;
}

export interface LaneTransporter extends LaneStats {
  name: string;
  score: number | null;
  grade: string;
  rank: number | null;
  qualified: boolean;
  share_pct: number;
}

export interface LaneAnalysis {
  lane: { origin: string; destination: string; scopes: Record<string, number>; first_trip: string; last_trip: string };
  window: { date_from: string; date_to: string };
  baselines: Record<string, LaneBaseline>;
  overview: LaneStats & { transporters: number };
  transporters: LaneTransporter[];
  best: string | null;
  worst: string | null;
  rank_min_trips: number;
  rank_weights: { metric: string; lower_is_better: boolean; weight: number }[];
  detention_by_arrival_hour: { hour: number; median_hours: number | null; trips: number }[];
  detention_breach_hours: number;
}
