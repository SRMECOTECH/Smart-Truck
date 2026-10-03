import { backendApi } from './api';

/**
 * Client for the drill-down API (`backend/app/api/drilldown.py`).
 *
 * The server ships each KPI's columns, row-link template and sort order, so
 * nothing here hardcodes a metric. Adding a KPI to the backend catalog makes it
 * drillable in the UI with no change to this file — that is the whole point of
 * the catalog, and what lets other dashboards reuse these drill-downs.
 */

export type DrillRowType = 'trip' | 'entity' | 'event' | 'aggregate';
export type DrillMode = 'exceptions' | 'all';
export type DrillOrder = 'asc' | 'desc';
export type DrillColumnType =
  | 'string' | 'number' | 'hours' | 'km' | 'percent' | 'datetime' | 'bool' | 'int';

export interface DrillApiColumn {
  key: string;
  label: string;
  align: 'left' | 'right';
  type: DrillColumnType;
}

export interface DrillKpiSpec {
  key: string;
  title: string;
  surface: string;
  source: 'tta' | 'fleet';
  row_type: DrillRowType;
  served: 'api' | 'client';
  default_mode: DrillMode;
  exception_label: string | null;
  all_label: string | null;
  sort: string | null;
  order: DrillOrder;
  filters: string[];
  columns: DrillApiColumn[];
  row_link: string | null;
  scoped_available: boolean;
  definition: string | null;
}

export interface DrillResponse {
  kpi_key: string;
  title: string;
  mode: DrillMode;
  row_type: DrillRowType;
  /** The set the KPI was computed over — reconciles with the tile. */
  total: number;
  /** Rows after the exception mask (=== total when mode is 'all'). */
  matched: number;
  returned: number;
  limit: number;
  offset: number;
  sort: string | null;
  order: DrillOrder;
  columns: DrillApiColumn[];
  row_link: string | null;
  exception_label: string | null;
  rows: Record<string, any>[];
  /** Set when the result is deliberately empty or truncated — show it. */
  note: string | null;
}

export interface DrillQueryOpts {
  mode?: DrillMode;
  limit?: number;
  offset?: number;
  sort?: string;
  order?: DrillOrder;
  subjectType?: string;
  subjectId?: string | number;
}

/** Server-side cap; mirrors MAX_LIMIT in services/drilldown.py. */
export const DRILL_MAX_ROWS = 5000;

function toParams(filters: Record<string, string> = {}, o: DrillQueryOpts = {}) {
  const p: Record<string, string> = { ...filters };
  if (o.mode) p.mode = o.mode;
  if (o.limit != null) p.limit = String(o.limit);
  if (o.offset != null) p.offset = String(o.offset);
  if (o.sort) p.sort = o.sort;
  if (o.order) p.order = o.order;
  if (o.subjectType && o.subjectId != null && o.subjectId !== '') {
    p.subject_type = o.subjectType;
    p.subject_id = String(o.subjectId);
  }
  return p;
}

export const getDrillCatalog = (surface?: string, source?: string) =>
  backendApi.get<{ kpis: DrillKpiSpec[] }>('/drilldown/catalog', {
    params: { ...(surface ? { surface } : {}), ...(source ? { source } : {}) },
  });

export const getDrill = (kpiKey: string, filters?: Record<string, string>, opts?: DrillQueryOpts) =>
  backendApi.get<DrillResponse>(`/drilldown/${kpiKey}`, { params: toParams(filters, opts) });

/**
 * Download the *whole* matched set as CSV, not just the page on screen.
 *
 * Goes through axios rather than a plain link so the consignor-scoping
 * interceptor in `api.ts` applies — a bare <a href> would drop the tenant and
 * silently export another consignor's rows.
 */
export async function downloadDrillCsv(
  kpiKey: string, filters?: Record<string, string>, opts?: DrillQueryOpts, filename?: string,
) {
  const res = await backendApi.get(`/drilldown/${kpiKey}`, {
    params: toParams(filters, { ...opts, limit: DRILL_MAX_ROWS, offset: 0, mode: opts?.mode }),
    responseType: 'blob',
  });
  const url = URL.createObjectURL(new Blob([res.data], { type: 'text/csv;charset=utf-8;' }));
  const a = document.createElement('a');
  a.href = url;
  a.download = filename || `${kpiKey.replace('.', '-')}.csv`;
  a.click();
  URL.revokeObjectURL(url);
}
