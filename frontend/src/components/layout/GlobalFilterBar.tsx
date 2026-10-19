import { CalendarRange, RotateCcw } from 'lucide-react';
import { useGlobalFilter } from '../../context/GlobalFilterContext';

// one feed at a time — the two feeds measure different journeys
const SCOPES = [
  { value: 'ZONAL', label: 'Zonal' },
  { value: 'LOCAL', label: 'Local' },
];

const input =
  'bg-gray-800 border border-gray-700 rounded-lg px-2 py-1 text-xs text-gray-300 outline-none focus:border-blue-600 [color-scheme:dark]';

/** App-wide date range + trip scope. A page's own filter, when set, wins. */
export default function GlobalFilterBar() {
  const { filter, setFilter } = useGlobalFilter();
  const active = filter.dateFrom || filter.dateTo || filter.tripScope !== 'ZONAL';
  return (
    <div className="flex items-center gap-2 flex-wrap bg-gray-900 border border-gray-800 rounded-xl px-4 py-2 mb-4"
      title="Applies to every page. A page's own date or scope filter, when set, takes precedence.">
      <CalendarRange className="w-4 h-4 text-gray-500" />
      <span className="text-xs text-gray-400">All pages:</span>
      <input type="date" aria-label="From date" value={filter.dateFrom} max={filter.dateTo || undefined}
        onChange={e => setFilter({ ...filter, dateFrom: e.target.value })} className={input} />
      <span className="text-gray-600 text-xs">→</span>
      <input type="date" aria-label="To date" value={filter.dateTo} min={filter.dateFrom || undefined}
        onChange={e => setFilter({ ...filter, dateTo: e.target.value })} className={input} />
      <select aria-label="Trip scope" value={filter.tripScope}
        onChange={e => setFilter({ ...filter, tripScope: e.target.value })} className={input}>
        {SCOPES.map(s => <option key={s.value} value={s.value}>{s.label}</option>)}
      </select>
      {active && (
        <button onClick={() => setFilter({ dateFrom: '', dateTo: '', tripScope: 'ZONAL' })}
          className="flex items-center gap-1 px-2.5 py-1 rounded-lg text-xs text-gray-400 hover:text-red-400 border border-gray-700 bg-gray-800">
          <RotateCcw className="w-3 h-3" /> Clear
        </button>
      )}
      {active && <span className="ml-auto text-[11px] text-amber-400">Filtered</span>}
    </div>
  );
}
