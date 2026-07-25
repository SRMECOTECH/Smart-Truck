import { useMemo, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import {
  Handshake, Search, Truck, Target, Trophy, ThumbsDown, Download, Grid2X2, PieChart,
} from 'lucide-react';
import PageContainer from '../components/layout/PageContainer';
import DateRangeFilter from '../components/ui/DateRangeFilter';
import ChartCard from '../components/ui/ChartCard';
import DataTable from '../components/ui/DataTable';
import KPICard from '../components/ui/KPICard';
import ProgressBar from '../components/ui/ProgressBar';
import HBarChart from '../components/charts/HBarChart';
import ScatterBubbleChart from '../components/charts/ScatterBubbleChart';
import TreemapChart from '../components/charts/TreemapChart';
import GradePill, { otdClass } from '../components/transporters/GradePill';
import { useApi } from '../hooks/useApi';
import { useDateRange } from '../hooks/useDateRange';
import { useMinTrips } from '../hooks/useMinTrips';
import { listTransporters, type TransporterRow } from '../services/transporters';
import { formatNumber, formatPercent, formatDistance, formatDate } from '../lib/formatters';
import { downloadCsv } from '../lib/csv';

const hrs = (v: number | null) => (v == null ? '—' : `${v.toFixed(1)} h`);

export default function TransporterList() {
  const navigate = useNavigate();
  const { from, to, preset, setPreset, setCustom } = useDateRange();
  const [search, setSearch] = useState('');
  const { minTrips, setMinTrips } = useMinTrips();
  const [sortBy, setSortBy] = useState('trips');
  const [sortOrder, setSortOrder] = useState<'asc' | 'desc'>('desc');

  // minTrips drives scoring qualification server-side, so it is part of the request
  const { data, loading } = useApi(
    () => listTransporters({ date_from: from, date_to: to }, minTrips),
    [from, to, minTrips]);

  const all = data?.data ?? [];
  const fleet = data?.fleet;

  const rows = useMemo(() => {
    const f = all.filter(t => t.name.toLowerCase().includes(search.toLowerCase()));
    return [...f].sort((a: any, b: any) => {
      const av = a[sortBy] ?? -Infinity, bv = b[sortBy] ?? -Infinity;
      if (typeof av === 'string') return sortOrder === 'asc' ? av.localeCompare(bv) : bv.localeCompare(av);
      return sortOrder === 'asc' ? av - bv : bv - av;
    });
  }, [all, search, sortBy, sortOrder]);

  const onSort = (c: string) => {
    if (sortBy === c) setSortOrder(o => (o === 'asc' ? 'desc' : 'asc'));
    else { setSortBy(c); setSortOrder('desc'); }
  };

  const qualified = useMemo(
    () => all.filter(t => t.trips >= minTrips && t.score != null), [all, minTrips]);
  const best = useMemo(
    () => [...qualified].sort((a, b) => (b.score ?? 0) - (a.score ?? 0)).slice(0, 10), [qualified]);
  const worst = useMemo(
    () => [...qualified].sort((a, b) => (a.score ?? 0) - (b.score ?? 0)).slice(0, 10), [qualified]);

  const bubbles = qualified
    .filter(t => t.avg_transit_hours != null && t.otd_pct != null)
    .map(t => ({
      name: t.name, x: t.avg_transit_hours as number, y: t.otd_pct as number,
      z: t.trips, c: t.avg_detention_hours ?? undefined,
    }));

  const treemap = all.slice(0, 30).map(t => ({
    name: t.name, size: t.trips, color_value: t.otd_pct,
  }));

  const open = (name: string) => navigate(`/transporters/${encodeURIComponent(name)}`);

  return (
    <PageContainer title="Transporters">
      <DateRangeFilter from={from} to={to} preset={preset} onPreset={setPreset} onCustom={setCustom}
        note={fleet ? `${formatNumber(fleet.trips)} trips · ${formatNumber(fleet.transporters)} carriers` : undefined} />

      {/* Fleet-level context: how much freight, how well it moves, how concentrated */}
      <div className="grid grid-cols-2 lg:grid-cols-5 gap-4 mb-6">
        <KPICard label="Carriers" value={formatNumber(fleet?.transporters ?? all.length)} icon={Handshake} color="blue" />
        <KPICard label="Trips" value={formatNumber(fleet?.trips ?? 0)} icon={Truck} color="purple" />
        <KPICard label="Fleet On-Time" value={formatPercent(fleet?.otd_pct)} icon={Target}
          color={(fleet?.otd_pct ?? 0) >= 90 ? 'green' : (fleet?.otd_pct ?? 0) >= 80 ? 'amber' : 'red'} />
        <KPICard label="Distance" value={formatDistance(fleet?.total_km)} icon={Truck} color="cyan" />
        <KPICard label="Top-3 Share" value={formatPercent(fleet?.top3_share_pct)} icon={PieChart}
          color={(fleet?.top3_share_pct ?? 0) >= 70 ? 'amber' : 'green'} />
      </div>

      <div className="flex items-center gap-4 flex-wrap mb-6">
        <label className="flex items-center gap-2 text-xs text-gray-400">
          Minimum trips to rank
          <input type="range" min={1} max={50} step={1} value={minTrips}
            onChange={e => setMinTrips(Number(e.target.value))} className="accent-blue-600" />
          <span className="text-blue-400 font-semibold w-6">{minTrips}</span>
        </label>
        <button onClick={() => downloadCsv(rows, 'transporters.csv')}
          className="flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs text-gray-300 border border-gray-700 bg-gray-800 hover:text-white">
          <Download className="w-3.5 h-3.5" /> Export CSV
        </button>
        <div className="relative ml-auto">
          <Search className="w-4 h-4 text-gray-500 absolute left-3 top-1/2 -translate-y-1/2" />
          <input value={search} onChange={e => setSearch(e.target.value)} placeholder="Search transporter…"
            className="pl-10 pr-3 py-2 bg-gray-800 border border-gray-700 rounded-lg text-sm text-gray-200 focus:outline-none focus:border-blue-500 w-64" />
        </div>
      </div>

      <ChartCard title="🏆 Carrier Scorecard" icon={Trophy} iconColor="text-amber-400"
        explain={`One row per transporter over the selected window. Grade is a weighted percentile score — on-time 40%, schedule adherence, detention, speed alerts and GPS uptime 15% each. "Vs plan" positive = consistently behind its own promised ETA. Click a row for the full profile.`}>
        <div className="max-h-[520px] overflow-y-auto">
          <DataTable<TransporterRow>
            loading={loading} sortBy={sortBy} sortOrder={sortOrder} onSort={onSort}
            onRowClick={r => open(r.name)}
            emptyMessage={search ? `No transporters matching "${search}"` : 'No transporter data in this window.'}
            columns={[
              {
                key: 'grade', label: 'Grade', sortable: true,
                render: r => <GradePill grade={r.grade} />,
              },
              {
                key: 'name', label: 'Transporter', sortable: true,
                render: r => (
                  <span className="flex items-center gap-2">
                    <Handshake className="w-4 h-4 text-blue-400 shrink-0" />
                    <span className="text-white font-medium truncate max-w-[240px]">{r.name}</span>
                  </span>),
              },
              {
                key: 'score', label: 'Score', sortable: true,
                render: r => (r.score == null
                  ? <span className="text-gray-600 text-xs">too few trips</span>
                  : <div className="w-24"><ProgressBar percent={r.score}
                      color={r.score >= 65 ? 'bg-emerald-500' : r.score >= 50 ? 'bg-amber-500' : 'bg-red-500'} />
                    </div>),
              },
              { key: 'trips', label: 'Trips', sortable: true },
              {
                key: 'share_pct', label: 'Share', sortable: true,
                render: r => <div className="w-16"><ProgressBar percent={r.share_pct ?? 0} /></div>,
              },
              {
                key: 'otd_pct', label: 'On-Time %', sortable: true,
                render: r => <span className={otdClass(r.otd_pct)}>{formatPercent(r.otd_pct)}</span>,
              },
              { key: 'avg_transit_hours', label: 'Transit', sortable: true, render: r => hrs(r.avg_transit_hours) },
              {
                key: 'schedule_variance_hours', label: 'Vs plan', sortable: true,
                render: r => (r.schedule_variance_hours == null ? '—'
                  : <span className={r.schedule_variance_hours > 0 ? 'text-red-400' : 'text-emerald-400'}>
                      {r.schedule_variance_hours > 0 ? '+' : ''}{r.schedule_variance_hours} h
                    </span>),
              },
              { key: 'avg_detention_hours', label: 'Detention', sortable: true, render: r => hrs(r.avg_detention_hours) },
              { key: 'violations_per_trip', label: 'Alerts/trip', sortable: true },
              { key: 'avg_gps_uptime', label: 'GPS %', sortable: true, render: r => formatPercent(r.avg_gps_uptime) },
              { key: 'total_km', label: 'Distance', sortable: true, render: r => formatDistance(r.total_km) },
              { key: 'vehicles', label: 'Vehicles', sortable: true },
              { key: 'destinations', label: 'Dests', sortable: true },
              { key: 'last_trip', label: 'Last Trip', sortable: true, render: r => formatDate(r.last_trip) },
            ]}
            data={rows}
          />
        </div>
      </ChartCard>

      <div className="grid lg:grid-cols-2 gap-6 mt-6">
        <ChartCard title="Best Overall Score" icon={Trophy} iconColor="text-emerald-400"
          explain={`Top 10 carriers with ≥ ${minTrips} trips — the partners that have earned more volume.`}>
          {best.length ? <HBarChart data={best} nameKey="name" valueKey="score" valueLabel="Score"
            colorByKey="otd_pct" colorLo={50} colorHi={100} />
            : <p className="text-gray-500 text-sm py-6">No carrier clears the minimum-trips bar yet.</p>}
        </ChartCard>
        <ChartCard title="Needs Attention" icon={ThumbsDown} iconColor="text-red-400"
          explain="Lowest scores first. Check lane difficulty on the profile before penalising — some hold only the hardest routes.">
          {worst.length ? <HBarChart data={worst} nameKey="name" valueKey="score" valueLabel="Score" color="#ef4444" />
            : <p className="text-gray-500 text-sm py-6">Nothing to flag in this window.</p>}
        </ChartCard>
      </div>

      <ChartCard title="Volume vs Reliability" icon={Target} iconColor="text-orange-400" className="mt-6"
        explain="Bubble = carrier; size = trips, colour = detention (green→red). Danger zone is big bubbles bottom-right — a lot of freight riding on slow, unreliable partners. Top-left deserves more volume.">
        {bubbles.length ? (
          <ScatterBubbleChart data={bubbles} xLabel="Avg transit (h)" yLabel="On-time %"
            zLabel="Trips" cLabel="Avg detention (h)" invertColor yDomain={[0, 100]} height={380} />
        ) : <p className="text-gray-500 text-sm py-6">Not enough scored carriers to plot.</p>}
      </ChartCard>

      <ChartCard title="Freight Concentration" icon={Grid2X2} iconColor="text-purple-400" className="mt-6"
        explain={`Tile area = trips, colour = on-time % (red→green). ${
          fleet?.hhi != null
            ? `HHI ${formatNumber(fleet.hhi)} — ${fleet.hhi >= 2500 ? 'highly concentrated: losing one carrier hurts' : fleet.hhi >= 1500 ? 'moderately concentrated' : 'well spread across carriers'}.`
            : ''}`}>
        {treemap.length ? <TreemapChart data={treemap} colorLabel="OTD %" height={400} />
          : <p className="text-gray-500 text-sm py-6">No carriers in this window.</p>}
      </ChartCard>
    </PageContainer>
  );
}
