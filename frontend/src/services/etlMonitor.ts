import { backendApi } from './api';

// /api/v1/tta/sync/etl/* — admin IPs only (nginx). See backend/app/api/etl_monitor.py.
export type Feed = 'zonal' | 'local';

export interface Recon {
  upstream_records: number; upstream_legs: number; upstream_trips: number;
  stored_records: number; missing_records: number; duplicates?: number;
  missing_by_reason: Record<string, number>;
}

export interface EtlRun {
  id: number; trigger_type: string; status: string; s_trip_scope: string;
  window_start: string | null; window_end: string | null;
  trips_upserted: number; gps_inserted: number; gps_failed: number;
  error: string | null; started_at: string | null; finished_at: string | null;
  elapsed_seconds: number | null;
  i_upstream_records: number | null; i_stored_records: number | null; i_missing_records: number | null;
  j_detail: { recon?: Recon; errors?: string[]; force?: boolean } | null;
}

export interface ActiveRun {
  feed?: string; kind?: string; trigger?: string; started_at?: string; phase?: string;
  records_done?: number; records_total?: number; window_start?: string; window_end?: string;
  stop_requested?: string | null;
}

export interface FeedOverview {
  scope: 'ZONAL' | 'LOCAL'; ready: boolean; enabled: boolean; paused: boolean;
  interval_minutes: number; lookback_minutes: number;
  watermark: string | null; data_age_minutes: number | null; next_run: string | null;
  running: boolean; progress: ActiveRun | null; last_run: EtlRun | null; missing_open: number;
  check: { days: number; matched: number; mismatched: number; errors: number; last_checked: string | null };
}

export interface EtlOverview {
  busy: boolean; active: ActiveRun; reconcile_days: number;
  feeds: Record<Feed, FeedOverview>;
}

export interface CheckDay {
  s_trip_scope: string; d_day: string; i_upstream_records: number; i_upstream_legs: number;
  i_upstream_trips: number; i_app_legs: number; i_missing: number; i_extra: number; i_replayed: number;
  s_status: 'match' | 'mismatch' | 'error'; s_error: string | null;
  j_missing: string[] | null; j_extra: string[] | null; dt_checked: string;
}

export interface MissingRecord {
  id: number; s_trip_scope: string; s_key: string; i_trip_no: number | null; i_trip_seq: number | null;
  dt_departure: string | null; s_reason: string; s_error: string | null; i_attempts: number;
  dt_first_seen: string; dt_last_seen: string; dt_resolved: string | null; s_resolution: string | null;
}

export interface ActionResult { status: string; [k: string]: unknown }

const base = '/tta/sync/etl';
export const getEtlOverview = () => backendApi.get<EtlOverview>(`${base}/overview`);
export const getEtlRuns = (limit = 40) => backendApi.get<{ runs: EtlRun[] }>(`${base}/runs`, { params: { limit } });
export const getCheckDays = (days = 30) => backendApi.get<{ days: CheckDay[] }>(`${base}/reconciliation`, { params: { days } });
export const getMissing = (status = 'open') =>
  backendApi.get<{ records: MissingRecord[] }>(`${base}/missing`, { params: { status } });

export const feedAction = (feed: Feed, action: 'run' | 'pause' | 'resume' | 'enable' | 'disable') =>
  backendApi.post<ActionResult>(`${base}/${feed}/${action}`);
export const stopFeed = (feed: Feed, force: boolean) =>
  backendApi.post<ActionResult>(`${base}/${feed}/stop`, null, { params: { force } });
export const saveFeedSettings = (feed: Feed, body: { interval_minutes?: number; lookback_minutes?: number }) =>
  backendApi.put<ActionResult>(`${base}/${feed}/settings`, body);
export const replayRun = (id: number) => backendApi.post<ActionResult>(`${base}/runs/${id}/replay`);
export const reconcileNow = (body: { scope: 'ZONAL' | 'LOCAL' | 'ALL'; days?: number; day?: string }) =>
  backendApi.post<ActionResult>(`${base}/reconcile`, body);
export const retryMissing = (body: { ids?: number[]; scope?: string }) =>
  backendApi.post<ActionResult>(`${base}/missing/retry`, body);
