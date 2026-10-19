import { useMemo } from 'react';
import { X, Download } from 'lucide-react';
import { useApi } from '../../hooks/useApi';
import { getLaneTrips } from '../../services/routes';
import Spinner from '../ui/Spinner';

/**
 * "Check the numbers": the trips behind a lane KPI, each column labelled with
 * the upstream TMS field it comes from (hover a header), so any figure can be
 * reconciled against the source. CSV download keeps the source names.
 */
export interface LedgerRow { [key: string]: string | number | boolean | null }
interface LedgerColumn { key: string; label: string; source: string }
interface Ledger { columns: LedgerColumn[]; rows: LedgerRow[]; window: { date_from: string; date_to: string } }

export interface LedgerView {
  title: string;
  /** how the KPI is built from these rows, in plain words */
  explain: string;
  columns: string[];
  filter?: (r: LedgerRow) => boolean;
}

const cell = (v: LedgerRow[string]) => v === null || v === undefined ? '—' : v === true ? 'Yes' : v === false ? 'No' : String(v);

export default function LaneLedger({ params, view, onClose }: {
  params: { origin: string; destination: string; date_from: string; date_to: string; trip_scope?: string };
  view: LedgerView;
  onClose: () => void;
}) {
  const { data, loading, error } = useApi<Ledger>(() => getLaneTrips(params), [JSON.stringify(params)]);
  const cols = useMemo(() => (data?.columns ?? []).filter(c => view.columns.includes(c.key))
    .sort((a, b) => view.columns.indexOf(a.key) - view.columns.indexOf(b.key)), [data, view]);
  const rows = useMemo(() => (data?.rows ?? []).filter(view.filter ?? (() => true)), [data, view]);

  const download = () => {
    const esc = (s: string) => `"${s.replace(/"/g, '""')}"`;
    const head = cols.map(c => esc(`${c.label} [${c.source}]`)).join(',');
    const body = rows.map(r => cols.map(c => esc(cell(r[c.key]))).join(',')).join('\n');
    const url = URL.createObjectURL(new Blob([`${head}\n${body}`], { type: 'text/csv;charset=utf-8' }));
    const a = Object.assign(document.createElement('a'), {
      href: url, download: `${params.origin}-${params.destination}-${view.title}.csv`.replace(/[^\w.-]+/g, '_') });
    a.click();
    URL.revokeObjectURL(url);
  };

  return (
    <div className="fixed inset-0 z-[2000] flex justify-end bg-black/50" onClick={onClose}>
      <div className="w-full max-w-5xl h-full bg-gray-950 border-l border-gray-800 flex flex-col" onClick={e => e.stopPropagation()}>
        <div className="px-5 py-4 border-b border-gray-800 flex items-start justify-between gap-4">
          <div>
            <h2 className="text-lg font-semibold text-white">Check the numbers · {view.title}</h2>
            <p className="text-xs text-gray-400 mt-1 max-w-3xl">{view.explain}</p>
            <p className="text-xs text-gray-500 mt-1">
              {params.origin} → {params.destination} · {data?.window.date_from ?? params.date_from} to {data?.window.date_to ?? params.date_to}
              {' '}· {rows.length} trips · hover a column title to see which TMS field it comes from
            </p>
          </div>
          <div className="flex items-center gap-2">
            <button onClick={download} disabled={!rows.length}
              className="flex items-center gap-1.5 px-3 py-1.5 text-xs rounded-lg bg-gray-800 text-gray-200 hover:bg-gray-700 disabled:opacity-40">
              <Download className="w-3.5 h-3.5" /> CSV
            </button>
            <button onClick={onClose} aria-label="Close" className="text-gray-400 hover:text-white"><X className="w-5 h-5" /></button>
          </div>
        </div>
        <div className="flex-1 overflow-auto">
          {loading ? <Spinner /> : error ? <p className="p-5 text-sm text-red-400">{error}</p> : (
            <table className="w-full text-xs">
              <thead className="sticky top-0 bg-gray-900"><tr className="text-gray-400 border-b border-gray-800">
                {cols.map(c => <th key={c.key} title={c.source} className="px-3 py-2 text-left font-medium whitespace-nowrap cursor-help">{c.label}</th>)}
              </tr></thead>
              <tbody>
                {rows.map(r => (
                  <tr key={String(r.trip_id)} className="border-b border-gray-800/50 hover:bg-gray-900">
                    {cols.map(c => <td key={c.key} className="px-3 py-1.5 text-gray-300 whitespace-nowrap">{cell(r[c.key])}</td>)}
                  </tr>
                ))}
              </tbody>
            </table>
          )}
        </div>
      </div>
    </div>
  );
}
