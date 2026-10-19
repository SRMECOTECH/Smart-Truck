// Run: node --experimental-strip-types scripts/globalFilter.check.ts
import assert from 'node:assert/strict';
import { withGlobalFilter } from '../src/lib/globalFilter.ts';

const F = { dateFrom: '2026-09-01', dateTo: '2026-09-30', tripScope: 'LOCAL' };
const NONE = { dateFrom: '', dateTo: '', tripScope: '' };

// fills unset params on a data GET
assert.deepEqual(withGlobalFilter('get', '/drivers', { page: 1 }, F),
  { page: 1, date_from: '2026-09-01', date_to: '2026-09-30', trip_scope: 'LOCAL' });
// a page's own value wins; '' / null count as unset
assert.deepEqual(withGlobalFilter('get', '/dashboard/summary', { date_from: '2026-08-01', date_to: '' }, F),
  { date_from: '2026-08-01', date_to: '2026-09-30', trip_scope: 'LOCAL' });
// the analytics multi-select scope wins over the header scope
assert.deepEqual(withGlobalFilter('get', '/tta/dashboard/kpis', { trip_scopes: 'ZONAL' }, F),
  { trip_scopes: 'ZONAL', date_from: '2026-09-01', date_to: '2026-09-30' });
// never on writes or admin/ETL reads
const body = { date_from: undefined };
assert.equal(withGlobalFilter('post', '/tta/sync/backfill', body, F), body);
assert.equal(withGlobalFilter('get', '/tta/sync/runs', undefined, F), undefined);
assert.equal(withGlobalFilter('get', '/migrate/status', undefined, F), undefined);
// no filter picked: params unchanged
assert.deepEqual(withGlobalFilter('get', '/drivers', { page: 2 }, NONE), { page: 2 });
console.log('globalFilter: all checks passed');
