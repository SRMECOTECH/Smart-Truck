import { backendApi } from './api';

/** Shared date window for the transporter section (same params as /analytics). */
export interface TransporterFilters {
  date_from?: string;
  date_to?: string;
}

export interface TransporterRow {
  name: string;
  trips: number;
  otd_pct: number | null;
  avg_transit_hours: number | null;
  median_transit_hours: number | null;
  avg_planned_transit_hours: number | null;
  schedule_variance_hours: number | null;
  avg_detention_hours: number | null;
  avg_plant_vivo_hours: number | null;
  avg_dispatch_lead_hours: number | null;
  avg_distance_km: number | null;
  total_km: number | null;
  avg_speed_kmph: number | null;
  speed_violations: number;
  violations_per_trip: number | null;
  avg_gps_uptime: number | null;
  avg_delay_when_late_hours: number | null;
  market_pct: number | null;
  vehicles: number;
  drivers: number;
  destinations: number;
  consignors: number;
  trips_per_vehicle: number | null;
  share_pct: number | null;
  active_days: number;
  first_trip: string | null;
  last_trip: string | null;
  score: number | null;
  grade: string;
  rank: number | null;
}

export interface FleetBenchmark {
  transporters: number;
  qualified: number;
  trips: number;
  otd_pct: number | null;
  median_otd_pct: number | null;
  median_transit_hours: number | null;
  median_schedule_variance_hours: number | null;
  median_detention_hours: number | null;
  median_dispatch_lead_hours: number | null;
  median_violations_per_trip: number | null;
  median_gps_uptime: number | null;
  median_speed_kmph: number | null;
  total_km: number | null;
  top3_share_pct: number | null;
  hhi: number | null;
}

export interface Insight { tone: 'good' | 'bad' | 'info'; text: string }

export interface MixRow { name: string; trips: number; otd_pct: number | null }

export interface LaneRow {
  lane: string; origin: string; destination: string; trips: number;
  otd_pct: number | null; avg_transit_hours: number | null;
  avg_planned_transit_hours: number | null; schedule_variance_hours: number | null;
  avg_distance_km: number | null; avg_detention_hours: number | null;
}

export interface SpreadStats {
  count: number; mean: number | null; median: number | null; std: number | null;
  cv_pct: number | null; q1: number | null; q3: number | null; iqr: number | null;
  whisker_lo: number | null; whisker_hi: number | null;
  min: number | null; max: number | null; p90: number | null;
}

export interface Spread {
  stats: Partial<SpreadStats>;
  histogram: { bin_start: number; bin_end: number; mid: number; count: number }[];
}

export interface TransporterDetail {
  transporter: string;
  kpis: TransporterRow;
  fleet: FleetBenchmark;
  peers: Pick<TransporterRow,
    'name' | 'trips' | 'otd_pct' | 'avg_transit_hours' | 'avg_detention_hours' |
    'violations_per_trip' | 'avg_gps_uptime' | 'score' | 'grade'>[];
  insights: Insight[];
  monthly: { month: string; trips: number; otd_pct: number | null; avg_transit_hours: number | null; avg_detention_hours: number | null; total_km: number | null; speed_violations: number }[];
  lanes: LaneRow[];
  vehicles: { vehicle_no: string; vehicle_type: string | null; trips: number; otd_pct: number | null; total_km: number | null; avg_speed_kmph: number | null; speed_violations: number; violations_per_trip: number | null; avg_gps_uptime: number | null }[];
  drivers: { name: string; trips: number; otd_pct: number | null; avg_speed_kmph: number | null; speed_violations: number; violations_per_trip: number | null; total_km: number | null }[];
  delivery: MixRow[];
  own_market: MixRow[];
  vehicle_category: MixRow[];
  consignor_mix: MixRow[];
  device_type: MixRow[];
  transit_spread: Spread;
  detention_spread: Spread;
  rhythm: { rows: string[]; cols: number[]; values: number[][] };
  risk_trips: any[];
  recent_trips: any[];
}

export const listTransporters = (f: TransporterFilters = {}, minTrips?: number, search = '') =>
  backendApi.get<{ data: TransporterRow[]; total: number; fleet: FleetBenchmark; min_trips: number }>(
    '/transporters', { params: { ...f, search, min_trips: minTrips } });

export const getTransporter = (name: string, f: TransporterFilters = {}, minTrips?: number) =>
  backendApi.get<TransporterDetail>(`/transporters/${encodeURIComponent(name)}`,
    { params: { ...f, min_trips: minTrips } });
