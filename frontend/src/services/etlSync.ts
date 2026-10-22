import { backendApi } from './api';

export interface SyncSettings {
  enabled: boolean;
  interval_minutes: number;
  lookback_minutes: number;
  entity_ids: number[];
  ready?: boolean;
  next_scheduled_run?: string | null;
}

export interface LastRun {
  status?: string;
  trigger?: string;
  window_start?: string;
  window_end?: string;
  blocks_fetched?: number;
  trips_upserted?: number;
  gps_inserted?: number;
  gps_skipped?: number;
  error?: string;
  finished_at?: string;
  elapsed_seconds?: number;
}

export interface BackfillState {
  status: string;
  total_chunks?: number;
  chunks_done?: number;
  percent?: number;
  trips_upserted?: number;
  gps_inserted?: number;
  gps_skipped?: number;
  from_date?: string;
  to_date?: string;
  errors?: string[];
  error?: string;
  elapsed_seconds?: number;
}

export interface SyncStatus {
  running: boolean;
  enabled: boolean;
  ready: boolean;
  interval_minutes: number;
  lookback_minutes: number;
  entity_ids: number[];
  watermark: string | null;
  next_scheduled_run?: string | null;
  auth: { authenticated: boolean; access_expired?: boolean; has_refresh_token: boolean; access_expires_at: string | null };
  last_run: LastRun;
  backfill: BackfillState;
}

export interface SyncRun {
  id: number;
  trigger_type: string;
  status: string;
  window_start: string | null;
  window_end: string | null;
  blocks_fetched: number;
  trips_upserted: number;   // records into tta_trips
  gps_inserted: number;     // records into tta_trip_gps
  gps_skipped: number;
  gps_failed: number;       // trips whose GPS was deferred for retry
  error: string | null;
  started_at: string | null;
  finished_at: string | null;
  elapsed_seconds: number | null;
  created_at: string | null;
}

export interface EtlLogEvent {
  ts: string;
  kind: string;               // auth | trips | gps | run
  method?: string | null;
  url?: string | null;
  payload?: any;
  params?: any;
  status?: number | string | null;
  elapsed_ms?: number | null;
  error?: string | null;
  detail?: string;
  [k: string]: any;
}

export interface EtlLog {
  date: string;
  file: string;
  total: number;
  events: EtlLogEvent[];
}

export const getSyncStatus = () => backendApi.get<SyncStatus>('/tta/sync/status');
export const getSyncRuns = (limit = 10) =>
  backendApi.get<{ runs: SyncRun[] }>('/tta/sync/runs', { params: { limit } });
export const getSyncLogs = (limit = 200, kind = '', errors_only = false) =>
  backendApi.get<EtlLog>('/tta/sync/logs', { params: { limit, kind, errors_only } });
export const getSyncSettings = () => backendApi.get<SyncSettings>('/tta/sync/settings');
export const updateSyncSettings = (body: Partial<SyncSettings>) =>
  backendApi.put('/tta/sync/settings', body);
export const runSyncNow = () => backendApi.post('/tta/sync/run');
export const startBackfill = (from_date: string, to_date: string, chunk_days: number) =>
  backendApi.post('/tta/sync/backfill', { from_date, to_date, chunk_days });
export const getBackfillStatus = () => backendApi.get<BackfillState>('/tta/sync/backfill/status');

// GET /api/v1/health/data — the go-live status page (public, no business data).
export interface FeedHealth {
  enabled: boolean;
  state: 'ok' | 'stale' | 'failing' | 'off';
  interval_minutes: number;
  data_age_minutes: number | null;
  watermark: string | null;
  last_run: { status?: string | null; finished_at?: string | null; error?: string | null; gps_deferred?: number | null };
  consecutive_failed_runs: number;
}

export interface DataHealth {
  status: 'ok' | 'stale' | 'failing';
  checked_at: string;
  feeds: { zonal: FeedHealth; local: FeedHealth };
  trips_missing_gps_kpis_2d: number;
  last_gps_purge: Record<string, any> | null;
  last_backup: Record<string, any> | null;
  schema: { status?: string; failed?: { file: string; error: string }[] } & Record<string, any>;
}

export const getDataHealth = () => backendApi.get<DataHealth>('/health/data');
