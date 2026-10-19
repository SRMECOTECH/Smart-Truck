import { backendApi } from './api';

// Operations KPIs (/api/v1/ops/*). Date range and feed come from the global filter.
// 120 s: the first call after the shared trip frame expires waits for its rebuild.
const T = { timeout: 120000 };
export interface Stage { stage: string; share_pct: number | null; typical_hours: number | null; note?: string }
export interface CycleSplit { trips: number; outcome: string; stages: Stage[]; in_transit_share_pct: number | null; notes: string[] }
export interface LaneRow {
  lane: string; origin: string; destination: string; trips: number; per_day: number | null; share_pct: number | null;
  trips_prev_week: number; trips_change_pct: number | null; on_time_pct: number | null; on_time_change_pts: number | null;
  typical_hours: number | null; nine_in_ten_hours: number | null; spread_hours: number | null;
  predictability: 'reliable' | 'variable' | 'unpredictable' | null;
  best_transporter: { name: string; on_time_pct: number | null; typical_hours: number | null; trips: number } | null;
  other_ranked_transporters: number;
}
export interface RoutePerf { week: { from: string; to: string } | null; trips_this_week?: number; lanes: LaneRow[]; rules?: Record<string, number> }
export interface ComplianceRow {
  destination?: string; consignee?: string; trips: number; trips_with_sda: number; sda_days: number | null; sda_varies: boolean;
  typical_transit_hours: number | null; sda_used_pct: number | null; over_sda: boolean | null;
  trips_within_sda_pct: number | null; typical_km: number | null; typical_unloading_wait_hours: number | null;
}
export interface Compliance { by: string; groups: number; groups_with_sda: number; groups_within_sda: number; trips_to_groups_over_sda: number; rows: ComplianceRow[]; notes: string[] }
export interface Bucket { bucket: string; trips: number; share_pct: number | null }
export interface TatRow {
  name: string; trips: number; plant_typical_hours: number | null; plant_nine_in_ten_hours: number | null; within_target_pct: number | null;
  full_cycle_typical_hours: number | null; full_cycle_nine_in_ten_hours: number | null; late_pct: number | null; unloading_wait_typical_hours: number | null;
}
export interface Tat {
  group_by: string; target_hours: number; trips: number;
  plant: { trips: number; typical_hours: number | null; nine_in_ten_hours: number | null; within_target_pct: number | null; held_longer: number; buckets: Bucket[] };
  full_cycle: { trips: number; typical_hours: number | null; nine_in_ten_hours: number | null; buckets: Bucket[] };
  rows: TatRow[]; notes: string[];
}
export interface Unloading {
  limit_hours: number; arrivals: number; within_limit: number; over_limit: number; within_limit_pct: number | null;
  typical_wait_hours: number | null; buckets: Bucket[];
  top_consignees_over_limit: { consignee: string; over_limit: number; arrivals: number; typical_wait_hours: number | null }[]; notes: string[];
}
export interface VendorRow { transporter: string; trips: number; on_time_pct: number | null }
export interface Vendors {
  by: string; key: string | null; trips: number; vendors: number; ranked: number; too_few_trips: number; min_trips: number;
  best: VendorRow[]; worst: VendorRow[]; options: { key: string; trips: number; vendors: number }[]; notes: string[];
}

export const getCycleSplit = (outcome: string) => backendApi.get<CycleSplit>('/ops/cycle-split', { params: { outcome }, ...T });
export const getRoutePerformance = () => backendApi.get<RoutePerf>('/ops/route-performance', T);
export const getCompliance = (by: 'destination' | 'consignee') => backendApi.get<Compliance>('/ops/compliance', { params: { by }, ...T });
export const getTat = (group_by: string, target_hours: number) => backendApi.get<Tat>('/ops/tat', { params: { group_by, target_hours }, ...T });
export const getUnloading = (limit_hours: number) => backendApi.get<Unloading>('/ops/unloading', { params: { limit_hours }, ...T });
export const getVendors = (by: string, key: string) => backendApi.get<Vendors>('/ops/vendors', { params: { by, key }, ...T });
