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
  speed_violations: number | null;
  violations_per_trip: number | null;
  avg_gps_uptime: number | null;
  gps_compliance_pct: number | null;
  gps_trips_measured: number;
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
    'violations_per_trip' | 'avg_gps_uptime' | 'score' | 'grade' | 'rank'>[];
  insights: Insight[];
  monthly: { month: string; trips: number; otd_pct: number | null; avg_transit_hours: number | null; avg_detention_hours: number | null; total_km: number | null; speed_violations: number | null }[];
  lanes: LaneRow[];
  vehicles: { vehicle_no: string; vehicle_type: string | null; trips: number; otd_pct: number | null; total_km: number | null; avg_speed_kmph: number | null; speed_violations: number | null; violations_per_trip: number | null; avg_gps_uptime: number | null }[];
  drivers: { name: string; trips: number; otd_pct: number | null; avg_speed_kmph: number | null; speed_violations: number | null; violations_per_trip: number | null; total_km: number | null }[];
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

/** One point per period, plus one numeric column per carrier name. */
export type PeriodPoint = { period: string } & Record<string, number | string | null>;

export interface StackedMix {
  categories: string[];
  rows: ({ name: string } & Record<string, number | string>)[];
}

export interface BoxGroup {
  group: string; count: number; min: number; max: number;
  q1: number; median: number; q3: number;
  whisker_lo: number; whisker_hi: number; mean: number; outliers: number[];
}

export interface MoverRow {
  name: string; trips: number; prev_trips: number | null;
  otd_pct: number | null; prev_otd_pct: number | null;
  otd_delta: number | null; trips_delta: number | null;
}

export interface LaneDependencyRow {
  lane: string; trips: number; carriers: number;
  otd_pct: number | null; avg_transit_hours: number | null;
  top_carrier: string; top_share_pct: number | null;
}

export interface TransporterAnalytics {
  granularity: string;
  top_names: string[];
  trend_trips: PeriodPoint[];
  trend_otd: PeriodPoint[];
  trend_transit: PeriodPoint[];
  heatmap_otd: { rows: string[]; cols: string[]; values: (number | null)[][] };
  boxplot_transit: BoxGroup[];
  boxplot_detention: BoxGroup[];
  mix_own_market: StackedMix;
  mix_category: StackedMix;
  mix_delivery: StackedMix;
  movers: MoverRow[];
  lane_dependency: LaneDependencyRow[];
}

export const getTransporterAnalytics = (
  f: TransporterFilters = {}, minTrips?: number, granularity = 'M', top = 8,
) =>
  backendApi.get<TransporterAnalytics>('/transporters/analytics/overview',
    { params: { ...f, min_trips: minTrips, granularity, top } });

export const listTransporters = (f: TransporterFilters = {}, minTrips?: number, search = '') =>
  backendApi.get<{ data: TransporterRow[]; total: number; fleet: FleetBenchmark; min_trips: number }>(
    '/transporters', { params: { ...f, search, min_trips: minTrips } });

export const getTransporter = (name: string, f: TransporterFilters = {}, minTrips?: number) =>
  backendApi.get<TransporterDetail>(`/transporters/${encodeURIComponent(name)}`,
    { params: { ...f, min_trips: minTrips } });

// ---------------------------------------------------------------------------
// Head-to-head carrier comparison (Compare & benchmark → Transporters tab)
// ---------------------------------------------------------------------------

/** One carrier's numbers on one shared lane. */
export interface LaneCell {
  trips: number;
  otd_pct: number | null;
  avg_transit_hours: number | null;
  avg_detention_hours: number | null;
}

export interface SharedLaneRow {
  lane: string;
  /** how many of the picked carriers run this lane (always ≥ 2) */
  carriers: number;
  trips: number;
  avg_distance_km: number | null;
  /** positional against `names` — null where that carrier never ran the lane */
  cells: (LaneCell | null)[];
}

export interface CarrierCompare {
  name: string;
  trips: number;
  /** empty object when the carrier has no trips in the window */
  kpis: Partial<TransporterRow>;
  insights: Insight[];
  monthly: TransporterDetail['monthly'];
  lanes: LaneRow[];
  transit_spread: Spread;
  detention_spread: Spread;
  delivery: MixRow[];
  own_market: MixRow[];
  vehicle_category: MixRow[];
}

export interface TransporterComparison {
  names: string[];
  /** picked carriers with zero trips in the window — surfaced, not hidden */
  missing: string[];
  granularity: string;
  min_trips: number;
  fleet: FleetBenchmark;
  carriers: CarrierCompare[];
  box_transit: BoxGroup[];
  box_detention: BoxGroup[];
  trend_trips: PeriodPoint[];
  trend_otd: PeriodPoint[];
  trend_transit: PeriodPoint[];
  shared_lanes: SharedLaneRow[];
}

/** Carrier names are ||-joined, not comma-joined — they contain commas. */
export const compareTransporters = (
  names: string[], f: TransporterFilters = {}, minTrips?: number, granularity = 'M',
) =>
  backendApi.get<TransporterComparison>('/transporters/compare', {
    params: { ...f, names: names.join('||'), min_trips: minTrips, granularity },
    timeout: 120000,
  });
