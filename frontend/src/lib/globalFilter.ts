export interface GlobalFilter { dateFrom: string; dateTo: string; tripScope: string }

// Admin/ETL reads never take the header filter: a sync or backfill screen must
// not pick up a date window from it.
const UNFILTERED = /^\/?(tta\/sync|migrate|tta\/maintenance|tta\/config|health|tta\/status|tta\/progress|drilldown\/catalog)/;

/** Request params with the app-wide filter applied. A page's own value wins:
 *  the global one only fills a param the request left unset. GET only. */
export function withGlobalFilter(method: string | undefined, url: string | undefined,
  params: Record<string, unknown> | undefined, f: GlobalFilter): Record<string, unknown> | undefined {
  if ((method ?? 'get').toLowerCase() !== 'get' || UNFILTERED.test(url ?? '')) return params;
  const p: Record<string, unknown> = { ...(params ?? {}) };
  const unset = (k: string) => p[k] === undefined || p[k] === null || p[k] === '';
  if (f.dateFrom && unset('date_from')) p.date_from = f.dateFrom;
  if (f.dateTo && unset('date_to')) p.date_to = f.dateTo;
  // trip_scopes (the analytics multi-select) is a page-level scope choice too
  if (f.tripScope && unset('trip_scope') && unset('trip_scopes')) p.trip_scope = f.tripScope;
  return p;
}
