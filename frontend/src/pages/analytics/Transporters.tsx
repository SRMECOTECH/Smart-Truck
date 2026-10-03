import { useMemo, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { Trophy, ThumbsUp, ThumbsDown, Radar as RadarIcon, Box, Download, Target } from 'lucide-react';
import PageContainer from '../../components/layout/PageContainer';
import Spinner from '../../components/ui/Spinner';
import ChartCard from '../../components/ui/ChartCard';
import DataTable from '../../components/ui/DataTable';
import ProgressBar from '../../components/ui/ProgressBar';
import HBarChart from '../../components/charts/HBarChart';
import ScatterBubbleChart from '../../components/charts/ScatterBubbleChart';
import RadarCompareChart from '../../components/charts/RadarCompareChart';
import BoxPlotChart from '../../components/charts/BoxPlotChart';
import MultiSelect from '../../components/ui/MultiSelect';
import { useApi } from '../../hooks/useApi';
import { useTTAFilters } from '../../components/tta/dashboard/FilterContext';
import { getDashBoxplot, getDashGroup, type GroupRow } from '../../services/ttaDashboard';
import { downloadCsv } from '../../lib/csv';

export default function Transporters() {
  const navigate = useNavigate();
  const { params, paramsKey } = useTTAFilters();
  const [minTrips, setMinTrips] = useState(20);
  const [picks, setPicks] = useState<string[]>([]);
  const [sortBy, setSortBy] = useState('trips');
  const [sortOrder, setSortOrder] = useState<'asc' | 'desc'>('desc');

  const { data, loading } = useApi(() => getDashGroup('transporter', 1, params), [paramsKey]);
  const { data: box } = useApi(() => getDashBoxplot('transporter', 'transit_hours', 10, params), [paramsKey]);

  const rows = useMemo(() => {
    const r = [...(data?.rows ?? [])];
    r.sort((a: any, b: any) => {
      const av = a[sortBy] ?? -Infinity, bv = b[sortBy] ?? -Infinity;
      return sortOrder === 'asc' ? (av > bv ? 1 : -1) : (av < bv ? 1 : -1);
    });
    return r;
  }, [data, sortBy, sortOrder]);

  const qualified = useMemo(
    () => (data?.rows ?? []).filter(r => r.trips >= minTrips && r.otd_pct != null),
    [data, minTrips]);

  const best = useMemo(() => [...qualified].sort((a, b) => (b.otd_pct ?? 0) - (a.otd_pct ?? 0)).slice(0, 10), [qualified]);
  const worst = useMemo(() => [...qualified].sort((a, b) => (a.otd_pct ?? 0) - (b.otd_pct ?? 0)).slice(0, 10), [qualified]);

  // radar candidates: qualifying carriers, default top 3 by volume
  const radarPool = useMemo(() => (data?.rows ?? []).filter(r => r.trips >= minTrips), [data, minTrips]);
  const selected = picks.length >= 2 ? picks.slice(0, 4)
    : radarPool.slice(0, 3).map(r => r.name);

  const radarData = useMemo(() => {
    if (!radarPool.length) return [];
    const axes: { axis: string; key: keyof GroupRow; invert: boolean }[] = [
      { axis: 'OTD %', key: 'otd_pct', invert: false },
      { axis: 'Transit', key: 'avg_transit_hours', invert: true },
      { axis: 'Detention', key: 'avg_detention_hours', invert: true },
      { axis: 'Violations', key: 'violations_per_trip', invert: true },
      { axis: 'GPS uptime', key: 'avg_gps_uptime', invert: false },
    ];
    return axes.map(({ axis, key, invert }) => {
      const vals = radarPool.map(r => r[key] as number).filter(v => v != null && isFinite(v));
      const lo = Math.min(...vals), hi = Math.max(...vals);
      const row: Record<string, any> = { axis };
      for (const name of selected) {
        const r = radarPool.find(x => x.name === name);
        const v = r?.[key] as number | null;
        if (v == null || hi === lo) { row[name] = 50; continue; }
        const norm = (100 * (v - lo)) / (hi - lo);
        row[name] = Math.round(invert ? 100 - norm : norm);
      }
      return row;
    });
  }, [radarPool, selected]);

  const bubbles = qualified
    .filter(r => r.avg_transit_hours != null && r.otd_pct != null)
    .map(r => ({
      name: r.name, x: r.avg_transit_hours as number, y: r.otd_pct as number,
      z: r.trips, c: r.avg_detention_hours ?? undefined,
    }));

  const fmtH = (v: number | null) => (v != null ? `${v.toFixed(1)} h` : '—');

  return (
    <PageContainer title="🚚 Transporter Scorecard">
      <div className="flex items-center gap-4 flex-wrap mb-6">
        <label className="flex items-center gap-2 text-xs text-gray-400">
          Minimum trips to qualify
          <input type="range" min={5} max={100} step={5} value={minTrips}
            onChange={e => setMinTrips(Number(e.target.value))} className="accent-blue-600" />
          <span className="text-blue-400 font-semibold w-6">{minTrips}</span>
        </label>
        <button onClick={() => downloadCsv(rows, 'transporters.csv')}
          className="flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs text-gray-300 border border-gray-700 bg-gray-800 hover:text-white">
          <Download className="w-3.5 h-3.5" /> Export CSV
        </button>
      </div>

      <ChartCard title="🏆 League Table" icon={Trophy} iconColor="text-amber-400"
        explain='One row per carrier over the filtered window. "Vs plan" positive = consistently behind promised schedule. Click headers to sort, or a row to open the full carrier profile.'>
        {loading ? <Spinner /> : (
          <div className="max-h-[420px] overflow-y-auto">
            <DataTable
              onRowClick={(r: GroupRow) => navigate(`/transporters/${encodeURIComponent(r.name)}`)}
              sortBy={sortBy} sortOrder={sortOrder}
              onSort={(c) => { if (sortBy === c) setSortOrder(o => o === 'asc' ? 'desc' : 'asc'); else { setSortBy(c); setSortOrder('desc'); } }}
              columns={[
                { key: 'name', label: 'Transporter', sortable: true, render: (r: GroupRow) => <span className="text-gray-200 font-medium">{r.name}</span> },
                { key: 'trips', label: 'Trips', sortable: true },
                {
                  key: 'share_pct', label: 'Share', sortable: true,
                  render: (r: GroupRow) => <div className="w-20"><ProgressBar percent={r.share_pct ?? 0} /></div>,
                },
                {
                  key: 'otd_pct', label: 'OTD %', sortable: true,
                  render: (r: GroupRow) => r.otd_pct != null
                    ? <span className={r.otd_pct >= 95 ? 'text-emerald-400 font-semibold' : r.otd_pct >= 80 ? 'text-amber-400' : 'text-red-400 font-semibold'}>{r.otd_pct}%</span> : '—',
                },
                { key: 'avg_transit_hours', label: 'Transit', sortable: true, render: (r: GroupRow) => fmtH(r.avg_transit_hours) },
                {
                  key: 'schedule_variance_hours', label: 'Vs plan', sortable: true,
                  render: (r: GroupRow) => r.schedule_variance_hours != null
                    ? <span className={r.schedule_variance_hours > 0 ? 'text-red-400' : 'text-emerald-400'}>
                        {r.schedule_variance_hours > 0 ? '+' : ''}{r.schedule_variance_hours} h</span> : '—',
                },
                { key: 'avg_detention_hours', label: 'Detention', sortable: true, render: (r: GroupRow) => fmtH(r.avg_detention_hours) },
                { key: 'total_km', label: 'Total km', sortable: true },
                { key: 'violations_per_trip', label: 'Alerts/trip', sortable: true },
                { key: 'avg_gps_uptime', label: 'GPS %', sortable: true },
                { key: 'vehicles', label: 'Vehicles', sortable: true },
                { key: 'destinations', label: 'Dests', sortable: true },
              ]}
              data={rows}
            />
          </div>
        )}
      </ChartCard>

      <div className="grid lg:grid-cols-2 gap-6 mt-6">
        <ChartCard title="Best OTD %" icon={ThumbsUp} iconColor="text-emerald-400"
          explain={`Top 10 among carriers with ≥ ${minTrips} trips — reward this list with more volume.`}>
          <HBarChart data={best} nameKey="name" valueKey="otd_pct" valueLabel="OTD %" color="#22c55e" />
        </ChartCard>
        <ChartCard title="Worst OTD %" icon={ThumbsDown} iconColor="text-red-400"
          explain="Check route difficulty before punishing — these may hold the hardest lanes.">
          <HBarChart data={worst} nameKey="name" valueKey="otd_pct" valueLabel="OTD %" color="#ef4444" />
        </ChartCard>
      </div>

      <ChartCard title="Risk Map" icon={Target} iconColor="text-orange-400" className="mt-6"
        explain="Bubble = carrier; size = trips, colour = detention (green→red). Danger zone = big bubbles bottom-right (lots of freight on slow, unreliable partners); top-left deserves more volume.">
        <ScatterBubbleChart data={bubbles} xLabel="Avg transit (h)" yLabel="OTD %"
          zLabel="Trips" cLabel="Avg detention (h)" invertColor yDomain={[0, 100]} height={380} />
      </ChartCard>

      <ChartCard title="🎯 Head-to-head Radar" icon={RadarIcon} iconColor="text-purple-400" className="mt-6"
        explain="Five axes normalised 0–100 across qualifying carriers; time, detention and violations are inverted so bigger is always better. A lopsided shape is the weakness to raise at contract review."
        actions={
          <MultiSelect label="Compare (2–4)" options={radarPool.map(r => r.name)}
            selected={picks} onChange={v => setPicks(v.slice(0, 4))} />
        }>
        {radarData.length && selected.length >= 2
          ? <RadarCompareChart data={radarData} entities={selected} />
          : <p className="text-gray-500 text-sm py-8">Not enough qualifying carriers to compare — lower the minimum-trips slider.</p>}
      </ChartCard>

      <ChartCard title="Transit Time Spread" icon={Box} iconColor="text-cyan-400" className="mt-6"
        explain="Box plot per carrier (the 10 carriers with the most trips that have a recorded transit time — a carrier with many LOCAL trips lacking transit can be left out). A short box = predictable partner; a tall box with many dots = erratic, forcing buffer stock downstream.">
        <BoxPlotChart groups={box?.groups ?? []} unit="h" />
      </ChartCard>
    </PageContainer>
  );
}
