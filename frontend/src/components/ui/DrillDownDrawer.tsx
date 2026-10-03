import { useEffect, useMemo, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { X, ExternalLink, Download, Search } from 'lucide-react';
import Spinner from './Spinner';
import DataTable from './DataTable';
import Pagination from './Pagination';
import type { DrillColumn, DrillConfig, DrillRow } from '../../context/DrillDownContext';
import {
  getDrill, downloadDrillCsv,
  type DrillApiColumn, type DrillMode, type DrillOrder, type DrillResponse,
} from '../../services/drilldown';
import { downloadCsv } from '../../lib/csv';
import { formatDateTime, formatDistance, formatNumber, formatPercent } from '../../lib/formatters';

const PAGE_SIZE = 100;

interface Props {
  cfg: DrillConfig;
  onClose: () => void;
}

/** Format a cell from the column `type` the API declares, so the drawer renders
 *  hours/km/% correctly without the caller writing a renderer per KPI. */
function renderApiCell(col: DrillApiColumn, v: unknown) {
  if (v == null || v === '') return '—';
  switch (col.type) {
    case 'datetime': return formatDateTime(String(v));
    case 'hours': return `${Number(v).toFixed(1)} h`;
    case 'km': return formatDistance(Number(v));
    case 'percent': return formatPercent(Number(v));
    case 'number': return Number(v).toFixed(1);
    case 'int': return formatNumber(Number(v));
    case 'bool': return v ? '✓' : '✗';
    default: return String(v);
  }
}

/** Fill a row-link template like `/trips/{trip_id}` from a row. */
function buildLink(template: string | null | undefined, row: DrillRow): string | null {
  if (!template) return null;
  let missing = false;
  const url = template.replace(/\{(\w+)\}/g, (_, k) => {
    const v = row?.[k];
    if (v == null || v === '') { missing = true; return ''; }
    return encodeURIComponent(String(v));
  });
  return missing ? null : url;
}

/**
 * Left-anchored drill-down drawer — the rows behind a KPI.
 *
 * Two ways in:
 *  - `cfg.query`  → the drill-down API drives everything (columns, sorting,
 *    paging and the exceptions/all toggle are all server-side).
 *  - `cfg.rows` / `cfg.load` → caller supplies rows; sorting, paging and search
 *    run locally.
 */
export default function DrillDownDrawer({ cfg, onClose }: Props) {
  const navigate = useNavigate();
  const isApi = !!cfg.query;

  const [resp, setResp] = useState<DrillResponse | null>(null);
  // Only rows that had to be *fetched* live in state; `cfg.rows` is derived
  // below, so handing the drawer rows it already has never triggers a re-render.
  const [loadedRows, setLoadedRows] = useState<DrillRow[] | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const [page, setPage] = useState(1);
  const [mode, setMode] = useState<DrillMode>('exceptions');
  const [sort, setSort] = useState<string | undefined>();
  const [order, setOrder] = useState<DrillOrder | undefined>();
  const [search, setSearch] = useState('');

  // Close on Escape.
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => { if (e.key === 'Escape') onClose(); };
    document.addEventListener('keydown', onKey);
    return () => document.removeEventListener('keydown', onKey);
  }, [onClose]);

  // Serialise the filters so the effect re-runs on a real change, not on every
  // parent render handing us a fresh object literal.
  const paramsKey = JSON.stringify(cfg.query?.params ?? {});

  // ── Server-driven path ────────────────────────────────────────────
  useEffect(() => {
    if (!cfg.query) return;
    let cancelled = false;
    setLoading(true);
    setError(null);
    getDrill(cfg.query.kpiKey, cfg.query.params, {
      mode, limit: PAGE_SIZE, offset: (page - 1) * PAGE_SIZE, sort, order,
      subjectType: cfg.query.subjectType, subjectId: cfg.query.subjectId,
    })
      .then(r => { if (!cancelled) setResp(r.data); })
      .catch(e => {
        if (!cancelled) setError(e?.response?.data?.detail || e?.message || 'Failed to load');
      })
      .finally(() => { if (!cancelled) setLoading(false); });
    return () => { cancelled = true; };
  }, [cfg.query?.kpiKey, cfg.query?.subjectType, cfg.query?.subjectId, paramsKey, mode, page, sort, order]);

  // ── Caller-supplied path ──────────────────────────────────────────
  // Runs only when the caller needs rows fetched; `cfg.rows` is handled by the
  // derivation below rather than by copying it into state.
  useEffect(() => {
    if (cfg.query || cfg.rows || !cfg.load) return;
    let cancelled = false;
    setLoading(true);
    setError(null);
    cfg.load()
      .then(r => { if (!cancelled) setLoadedRows(r); })
      .catch(e => {
        if (!cancelled) setError(e?.response?.data?.detail || e?.message || 'Failed to load');
      })
      .finally(() => { if (!cancelled) setLoading(false); });
    return () => { cancelled = true; };
  }, [cfg]);

  const localRows: DrillRow[] | null = cfg.rows ?? loadedRows ?? (cfg.load ? null : []);

  // ── Normalise both paths onto one shape ───────────────────────────
  const columns: DrillColumn[] = useMemo(() => {
    if (isApi) {
      return (resp?.columns ?? []).map(c => ({
        key: c.key,
        label: c.label,
        align: c.align,
        render: (row: DrillRow) => renderApiCell(c, row[c.key]),
      }));
    }
    return cfg.columns ?? [];
  }, [isApi, resp, cfg.columns]);

  const baseRows = isApi ? (resp?.rows ?? []) : (localRows ?? []);

  // Search filters the rows currently in hand. On the API path that is this
  // page, not the whole result — the placeholder says so rather than implying
  // it searched everything.
  const searched = useMemo(() => {
    const q = search.trim().toLowerCase();
    if (!q) return baseRows;
    const keys = columns.map(c => c.key);
    return baseRows.filter(r => keys.some(k => String(r[k] ?? '').toLowerCase().includes(q)));
  }, [baseRows, search, columns]);

  // Local sort + page only on the caller-supplied path; the API already did both.
  const localSorted = useMemo(() => {
    if (isApi || !sort) return searched;
    const dir = order === 'asc' ? 1 : -1;
    return [...searched].sort((a, b) => {
      const x = a[sort], y = b[sort];
      if (x == null && y == null) return 0;
      if (x == null) return 1;           // nulls last in both directions
      if (y == null) return -1;
      if (typeof x === 'number' && typeof y === 'number') return (x - y) * dir;
      return String(x).localeCompare(String(y)) * dir;
    });
  }, [isApi, searched, sort, order]);

  const totalPages = isApi
    ? Math.max(1, Math.ceil((resp?.matched ?? 0) / PAGE_SIZE))
    : Math.max(1, Math.ceil(localSorted.length / PAGE_SIZE));
  const rows = isApi ? localSorted : localSorted.slice((page - 1) * PAGE_SIZE, page * PAGE_SIZE);

  const title = cfg.title ?? resp?.title ?? 'Details';
  const rowLinkFor = (row: DrillRow) =>
    cfg.rowLink ? cfg.rowLink(row) : buildLink(resp?.row_link, row);

  const onSort = (col: string) => {
    const nextOrder: DrillOrder = sort === col && order === 'desc' ? 'asc' : 'desc';
    setSort(col);
    setOrder(nextOrder);
    setPage(1);
  };

  const go = (row: DrillRow) => {
    const to = rowLinkFor(row);
    if (to) { onClose(); navigate(to); }
  };

  const exportCsv = () => {
    if (isApi && cfg.query) {
      // Export the whole matched set, not just the page on screen.
      downloadDrillCsv(cfg.query.kpiKey, cfg.query.params,
        { mode, sort, order, subjectType: cfg.query.subjectType, subjectId: cfg.query.subjectId },
        `${cfg.exportName || cfg.query.kpiKey.replace('.', '-')}.csv`);
      return;
    }
    downloadCsv(localSorted, `${cfg.exportName || 'drill-down'}.csv`);
  };

  // A KPI whose rows the server withholds (e.g. a fleet-wide table with no
  // consignor dimension) explains itself rather than showing a blank grid.
  const emptyMessage = resp?.note || cfg.empty || 'No items to show.';
  const hasToggle = isApi && !!resp?.exception_label && (resp?.matched ?? 0) !== (resp?.total ?? 0);
  const canExport = rows.length > 0;

  return (
    <div className="fixed inset-0 z-[2000]">
      {/* backdrop */}
      <div className="absolute inset-0 bg-black/50 backdrop-blur-sm animate-fade-in" onClick={onClose} />
      {/* left panel — wider than a plain list because these tables are sortable and paged */}
      <div className="absolute left-0 top-0 h-full w-full sm:w-3/5 max-w-4xl bg-gray-900 border-r border-gray-800 shadow-2xl flex flex-col animate-slide-in-left">
        <div className="flex items-start justify-between gap-3 px-5 py-4 border-b border-gray-800 shrink-0">
          <div className="min-w-0">
            <h2 className="text-base font-semibold text-white truncate">{title}</h2>
            {(cfg.subtitle || resp?.exception_label) && (
              <p className="text-xs text-gray-500 mt-0.5">{cfg.subtitle ?? resp?.exception_label}</p>
            )}
            {!loading && (resp || localRows) && (
              <p className="text-[11px] text-gray-500 mt-0.5">
                {isApi
                  ? <>{formatNumber(resp?.matched ?? 0)} of {formatNumber(resp?.total ?? 0)} rows</>
                  : <>{formatNumber(localSorted.length)} rows</>}
              </p>
            )}
          </div>
          <div className="flex items-center gap-1 shrink-0">
            {canExport && (
              <button onClick={exportCsv} title="Export CSV"
                className="flex items-center gap-1.5 px-2.5 py-1.5 rounded-lg text-xs text-gray-400 hover:text-gray-100 hover:bg-gray-800 transition-colors">
                <Download className="w-3.5 h-3.5" /> Export CSV
              </button>
            )}
            <button onClick={onClose} aria-label="Close"
              className="p-1.5 rounded-lg text-gray-400 hover:text-gray-100 hover:bg-gray-800 transition-colors">
              <X className="w-5 h-5" />
            </button>
          </div>
        </div>

        {/* controls */}
        {!error && (
          <div className="flex items-center gap-2 px-5 py-2.5 border-b border-gray-800/70 shrink-0">
            <div className="relative flex-1 min-w-0">
              <Search className="absolute left-2.5 top-1/2 -translate-y-1/2 w-3.5 h-3.5 text-gray-500" />
              <input
                value={search}
                onChange={e => { setSearch(e.target.value); if (!isApi) setPage(1); }}
                placeholder={isApi ? 'Filter rows on this page…' : 'Filter rows…'}
                className="w-full bg-gray-950 border border-gray-800 rounded-lg pl-8 pr-3 py-1.5 text-xs text-gray-200 placeholder-gray-600 focus:outline-none focus:border-gray-700"
              />
            </div>
            {hasToggle && (
              <div className="flex rounded-lg border border-gray-800 overflow-hidden text-[11px] shrink-0">
                {(['exceptions', 'all'] as DrillMode[]).map(m => (
                  <button key={m}
                    onClick={() => { setMode(m); setPage(1); }}
                    className={`px-2.5 py-1.5 transition-colors ${mode === m
                      ? 'bg-gray-800 text-gray-100' : 'text-gray-500 hover:text-gray-300'}`}>
                    {m === 'exceptions' ? 'Exceptions' : 'All rows'}
                  </button>
                ))}
              </div>
            )}
          </div>
        )}

        <div className="flex-1 overflow-auto">
          {loading ? (
            <div className="p-8"><Spinner /></div>
          ) : error ? (
            <p className="p-6 text-sm text-red-400">{error}</p>
          ) : (
            <DataTable
              columns={columns.map(c => ({
                key: c.key,
                label: c.label,
                sortable: true,
                className: c.align === 'right' ? 'text-right tabular-nums' : '',
                render: (row: DrillRow) => (
                  <span className="flex items-center gap-1.5">
                    {c.render ? c.render(row) : (row[c.key] ?? '—')}
                    {c.key === columns[0].key && rowLinkFor(row) && (
                      <ExternalLink className="w-3 h-3 text-gray-600 shrink-0" />
                    )}
                  </span>
                ),
              }))}
              data={rows}
              sortBy={sort}
              sortOrder={order}
              onSort={onSort}
              onRowClick={go}
              emptyMessage={emptyMessage}
            />
          )}
        </div>

        {!loading && !error && totalPages > 1 && (
          <div className="px-5 py-2 border-t border-gray-800 shrink-0">
            <Pagination page={page} totalPages={totalPages} onPageChange={setPage} />
          </div>
        )}
        {resp?.note && !loading && rows.length > 0 && (
          <p className="px-5 py-2 text-[11px] text-amber-400/80 border-t border-gray-800 shrink-0">{resp.note}</p>
        )}
      </div>
    </div>
  );
}
