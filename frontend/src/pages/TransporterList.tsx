import { useMemo, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import {
  Handshake, Search, Truck, Target, Trophy, ThumbsDown, Download, Grid2X2, PieChart,
  TrendingUp, Activity, Box, Layers, Radar as RadarIcon, ArrowUpDown, Flame,
  AlertTriangle, Satellite, Route as RouteIcon, ShieldAlert, GitCompareArrows,
} from 'lucide-react';
import PageContainer from '../components/layout/PageContainer';
import DateRangeFilter from '../components/ui/DateRangeFilter';
import ChartCard from '../components/ui/ChartCard';
import DataTable from '../components/ui/DataTable';
import KPICard from '../components/ui/KPICard';
import ProgressBar from '../components/ui/ProgressBar';
import MultiSelect from '../components/ui/MultiSelect';
import Spinner from '../components/ui/Spinner';
import BarChart from '../components/charts/BarChart';
import HBarChart from '../components/charts/HBarChart';
import DualAxisChart from '../components/charts/DualAxisChart';
import ScatterBubbleChart from '../components/charts/ScatterBubbleChart';
import TreemapChart from '../components/charts/TreemapChart';
import BoxPlotChart from '../components/charts/BoxPlotChart';
import MatrixHeatmap from '../components/charts/MatrixHeatmap';
import RadarCompareChart from '../components/charts/RadarCompareChart';
import GradePill, { otdClass } from '../components/transporters/GradePill';
import { useApi } from '../hooks/useApi';
import { useDateRange } from '../hooks/useDateRange';
import { useDateKpiDrill } from '../hooks/useKpiDrill';
import { useMinTrips } from '../hooks/useMinTrips';
import {
  listTransporters, getTransporterAnalytics,
  type TransporterRow, type StackedMix,
} from '../services/transporters';
import { formatNumber, formatPercent, formatDistance, formatDate } from '../lib/formatters';
import { downloadCsv } from '../lib/csv';

const hrs = (v: number | null) => (v == null ? '—' : `${v.toFixed(1)} h`);

// distinct hues for per-carrier series across the trend + mix charts
const SERIES_COLORS = ['#3b82f6', '#10b981', '#f59e0b', '#ef4444', '#8b5cf6',
  '#06b6d4', '#f472b6', '#84cc16'];
const MIX_COLORS = ['#3b82f6', '#10b981', '#f59e0b', '#ef4444', '#8b5cf6', '#06b6d4'];

type Granularity = 'D' | 'W' | 'M';

export default function TransporterList() {
  const navigate = useNavigate();
  const { from, to, preset, setPreset, setCustom } = useDateRange();
  // The fleet KPI block is computed over this date window, so drills carry it.
  const drill = useDateKpiDrill(from, to);
  const { minTrips, setMinTrips } = useMinTrips();
  const [search, setSearch] = useState('');
  const [granularity, setGranularity] = useState<Granularity>('M');
  const [picks, setPicks] = useState<string[]>([]);
  const [sortBy, setSortBy] = useState('trips');
  const [sortOrder, setSortOrder] = useState<'asc' | 'desc'>('desc');

  // minTrips drives scoring qualification server-side, so it is part of the request
  const { data, loading } = useApi(
    () => listTransporters({ date_from: from, date_to: to }, minTrips),
    [from, to, minTrips]);
  const { data: an, loading: anLoading } = useApi(
    () => getTransporterAnalytics({ date_from: from, date_to: to }, minTrips, granularity),
    [from, to, minTrips, granularity]);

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

  const qualified = useMemo(() => all.filter(t => t.score != null), [all]);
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

  // ABC / Pareto: how few carriers carry most of the freight
  const pareto = useMemo(() => {
    const sorted = [...all].sort((a, b) => b.trips - a.trips).slice(0, 15);
    const total = all.reduce((s, t) => s + t.trips, 0) || 1;
    let cum = 0;
    return sorted.map(t => {
      cum += t.trips;
      return { name: t.name, trips: t.trips, cum_pct: Math.round((1000 * cum) / total) / 10 };
    });
  }, [all]);

  const alertRanking = useMemo(
    () => [...all].filter(t => t.violations_per_trip != null)
      .sort((a, b) => (b.violations_per_trip ?? 0) - (a.violations_per_trip ?? 0)).slice(0, 10),
    [all]);
  const gpsRanking = useMemo(
    () => [...all].filter(t => t.avg_gps_uptime != null)
      .sort((a, b) => (a.avg_gps_uptime ?? 0) - (b.avg_gps_uptime ?? 0)).slice(0, 10),
    [all]);

  // radar: normalise each axis across qualifying carriers, invert cost metrics
  const radarPool = qualified.length ? qualified : all;
  const selected = picks.length >= 2 ? picks.slice(0, 4) : radarPool.slice(0, 3).map(r => r.name);
  const radarData = useMemo(() => {
    if (!radarPool.length) return [];
    const axes: { axis: string; key: keyof TransporterRow; invert: boolean }[] = [
      { axis: 'OTD %', key: 'otd_pct', invert: false },
      { axis: 'Transit', key: 'avg_transit_hours', invert: true },
      { axis: 'Detention', key: 'avg_detention_hours', invert: true },
      { axis: 'Alerts', key: 'violations_per_trip', invert: true },
      { axis: 'GPS uptime', key: 'avg_gps_uptime', invert: false },
      { axis: 'Vs plan', key: 'schedule_variance_hours', invert: true },
    ];
    return axes.map(({ axis, key, invert }) => {
      const vals = radarPool.map(r => r[key] as number).filter(v => v != null && isFinite(v));
      const lo = Math.min(...vals), hi = Math.max(...vals);
      const row: Record<string, any> = { axis };
      for (const name of selected) {
        const v = radarPool.find(x => x.name === name)?.[key] as number | null;
        if (v == null || hi === lo) { row[name] = 50; continue; }
        const norm = (100 * (v - lo)) / (hi - lo);
        row[name] = Math.round(invert ? 100 - norm : norm);
      }
      return row;
    });
  }, [radarPool, selected]);

  const carrierSeries = (an?.top_names ?? []).map((n, i) => ({
    key: n, label: n, color: SERIES_COLORS[i % SERIES_COLORS.length],
  }));
  const mixSeries = (mix: StackedMix | undefined) =>
    (mix?.categories ?? []).map((c, i) => ({ key: c, label: c, color: MIX_COLORS[i % MIX_COLORS.length] }));

  const open = (name: string) => navigate(`/transporters/${encodeURIComponent(name)}`);

  return (
    <PageContainer title="Transporters">
      <DateRangeFilter from={from} to={to} preset={preset} onPreset={setPreset} onCustom={setCustom}
        note={fleet ? `${formatNumber(fleet.trips)} trips · ${formatNumber(fleet.transporters)} carriers` : undefined} />

      {/* Fleet-level context: how much freight, how well it moves, how concentrated */}
      <div className="grid grid-cols-2 lg:grid-cols-5 gap-4 mb-6">
        <KPICard label="Carriers" value={formatNumber(fleet?.transporters ?? all.length)} icon={Handshake} color="blue"
          drillLabel="List the carriers" onDrill={() => drill('analytics.transporters')} />
        <KPICard label="Trips" value={formatNumber(fleet?.trips ?? 0)} icon={Truck} color="purple"
          drillLabel="List the trips" onDrill={() => drill('analytics.trips')} />
        <KPICard label="Fleet On-Time" value={formatPercent(fleet?.otd_pct)} icon={Target}
          color={(fleet?.otd_pct ?? 0) >= 90 ? 'green' : (fleet?.otd_pct ?? 0) >= 80 ? 'amber' : 'red'}
          drillLabel="See the trips that missed ETA" onDrill={() => drill('analytics.otd_pct')} />
        <KPICard label="Distance" value={formatDistance(fleet?.total_km)} icon={Truck} color="cyan"
          drillLabel="See the longest hauls" onDrill={() => drill('analytics.total_km')} />
        {/* Concentration is a property of the carrier mix, so it drills to the
            ranked carrier table rather than to trips. */}
        <KPICard label="Top-3 Share" value={formatPercent(fleet?.top3_share_pct)} icon={PieChart}
          color={(fleet?.top3_share_pct ?? 0) >= 70 ? 'amber' : 'green'}
          drillLabel="See carriers ranked by volume" onDrill={() => drill('analytics.transporters')} />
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

      {/* ---------------------------------------------------------------- */}
      <Section title="Scorecard" icon={Trophy} />

      <ChartCard title="🏆 Carrier Scorecard" icon={Trophy} iconColor="text-amber-400"
        explain={`One row per transporter over the selected window. Grade is a weighted percentile score — on-time 40%, schedule adherence, detention, speed alerts and GPS uptime 15% each. "Vs plan" positive = consistently behind its own promised ETA. Click a row for the full profile.`}>
        <div className="max-h-[520px] overflow-y-auto">
          <DataTable<TransporterRow>
            loading={loading} sortBy={sortBy} sortOrder={sortOrder} onSort={onSort}
            onRowClick={r => open(r.name)}
            emptyMessage={search ? `No transporters matching "${search}"` : 'No transporter data in this window.'}
            columns={[
              { key: 'grade', label: 'Grade', sortable: true, render: r => <GradePill grade={r.grade} /> },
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
              { key: 'gps_compliance_pct', label: 'GPS compliance', sortable: true, render: r => (
                  <span title={`${r.gps_trips_measured} trips with a GPS uptime reading; compliant = uptime 90%+`}>{formatPercent(r.gps_compliance_pct)}</span>) },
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

      {/* ---------------------------------------------------------------- */}
      <Section title="Trends over time" icon={TrendingUp}
        actions={
          <div className="flex items-center gap-1">
            {(['D', 'W', 'M'] as Granularity[]).map(g => (
              <button key={g} onClick={() => setGranularity(g)}
                className={`px-2.5 py-1 rounded-lg text-xs font-medium transition-colors ${
                  granularity === g ? 'bg-blue-600 text-white'
                    : 'bg-gray-800 text-gray-400 hover:text-gray-200 border border-gray-700'}`}>
                {g === 'D' ? 'Daily' : g === 'W' ? 'Weekly' : 'Monthly'}
              </button>
            ))}
          </div>
        } />

      {anLoading ? <Spinner /> : (
        <>
          <ChartCard title="Volume Split Over Time" icon={Layers} iconColor="text-blue-400"
            explain="Stacked trips per period for the top carriers. Watch for a bar where one colour quietly takes over — that is allocation drifting without a decision being made.">
            {an?.trend_trips.length ? (
              <BarChart data={an.trend_trips} xKey="period" series={carrierSeries}
                stacked showLegend height={320} />
            ) : <Empty />}
          </ChartCard>

          <div className="grid lg:grid-cols-2 gap-6 mt-6">
            <ChartCard title="On-Time Trend by Carrier" icon={Target} iconColor="text-emerald-400"
              explain="One line per carrier. A line sliding down while its volume holds steady is the earliest warning you get.">
              {an?.trend_otd.length ? (
                <DualAxisChart data={an.trend_otd} xKey="period" height={320}
                  series={carrierSeries.map(s => ({ ...s, type: 'line' as const, axis: 'left' as const }))} />
              ) : <Empty />}
            </ChartCard>
            <ChartCard title="Transit Time Trend" icon={Activity} iconColor="text-amber-400"
              explain="Average hours door-to-door per carrier. Rising lines across every carrier point at your lanes or loading, not at the partners.">
              {an?.trend_transit.length ? (
                <DualAxisChart data={an.trend_transit} xKey="period" height={320}
                  series={carrierSeries.map(s => ({ ...s, type: 'line' as const, axis: 'left' as const }))} />
              ) : <Empty />}
            </ChartCard>
          </div>

          <ChartCard title="On-Time Consistency" icon={Flame} iconColor="text-orange-400" className="mt-6"
            explain="Carrier × month on-time %, green = good. Read across a row: a consistent row is a partner you can plan around, a patchy row is a gamble even if its average looks fine.">
            {an?.heatmap_otd.rows.length ? (
              <MatrixHeatmap rows={an.heatmap_otd.rows} cols={an.heatmap_otd.cols}
                values={an.heatmap_otd.values} scheme="rdylgn" cellW={72} labelW={220}
                valueFormatter={v => `${v.toFixed(0)}%`} />
            ) : <Empty />}
          </ChartCard>

          {/* ---------------------------------------------------------------- */}
          <Section title="Consistency & spread" icon={Box} />

          <div className="grid lg:grid-cols-2 gap-6">
            <ChartCard title="Transit-Time Spread" icon={Box} iconColor="text-cyan-400"
              explain="Box = middle half of trips, line = median, dots = outliers. A short box is a predictable partner; a long one forces buffer stock downstream even when the average looks fine.">
              <BoxPlotChart groups={an?.boxplot_transit ?? []} unit="h" />
            </ChartCard>
            <ChartCard title="Detention Spread" icon={Box} iconColor="text-red-400"
              explain="Hours lost at the plant before the wheels turn. If every carrier has a fat box here, the bottleneck is your loading bay, not the carriers.">
              <BoxPlotChart groups={an?.boxplot_detention ?? []} unit="h" />
            </ChartCard>
          </div>

          {/* ---------------------------------------------------------------- */}
          <Section title="Fleet & outcome mix" icon={Layers} />

          <div className="grid lg:grid-cols-2 gap-6">
            <ChartCard title="Own vs Market Trucks" icon={Truck} iconColor="text-purple-400"
              explain="Market (hired) trucks mean less control over vehicle quality and tracking. A carrier that is all-market is really a broker.">
              {an?.mix_own_market.rows.length ? (
                <BarChart data={an.mix_own_market.rows} xKey="name" series={mixSeries(an.mix_own_market)}
                  stacked showLegend angledLabels height={340} />
              ) : <Empty />}
            </ChartCard>
            <ChartCard title="Vehicle Categories" icon={Truck} iconColor="text-cyan-400"
              explain="What each carrier actually deploys on your freight — the fit between your load profile and their fleet.">
              {an?.mix_category.rows.length ? (
                <BarChart data={an.mix_category.rows} xKey="name" series={mixSeries(an.mix_category)}
                  stacked showLegend angledLabels height={340} />
              ) : <Empty />}
            </ChartCard>
          </div>

          <ChartCard title="Delivery Outcomes by Carrier" icon={Target} iconColor="text-emerald-400" className="mt-6"
            explain="How the provider classified each delivery, per carrier. The red band is the part of the bar that costs you money.">
            {an?.mix_delivery.rows.length ? (
              <BarChart data={an.mix_delivery.rows} xKey="name" series={mixSeries(an.mix_delivery)}
                stacked showLegend angledLabels height={340} />
            ) : <Empty />}
          </ChartCard>

          {/* ---------------------------------------------------------------- */}
          <Section title="Movement & risk" icon={ShieldAlert} />

          <ChartCard title="Improving vs Slipping" icon={ArrowUpDown} iconColor="text-blue-400"
            explain="Change in on-time % against the previous window of the same length. Green bars have earned a conversation about more volume; red bars have earned a different one.">
            {an?.movers.length ? (
              <HBarChart data={an.movers} nameKey="name" valueKey="otd_delta" valueLabel="OTD change (pp)"
                colorByKey="otd_delta" colorLo={-20} colorHi={20} />
            ) : (
              <p className="text-gray-500 text-sm py-6">
                No comparable previous window — widen the date range to see period-over-period movement.
              </p>
            )}
          </ChartCard>

          <ChartCard title="Freight Concentration (Pareto)" icon={PieChart} iconColor="text-amber-400" className="mt-6"
            explain={`Bars = trips per carrier, line = cumulative share. Where the line crosses 80% tells you how many carriers you genuinely depend on.${
              fleet?.hhi != null
                ? ` HHI ${formatNumber(fleet.hhi)} — ${fleet.hhi >= 2500 ? 'highly concentrated: losing one carrier hurts' : fleet.hhi >= 1500 ? 'moderately concentrated' : 'well spread across carriers'}.`
                : ''}`}>
            {pareto.length ? (
              <DualAxisChart data={pareto} xKey="name" height={340} rightDomain={[0, 100]}
                refLineRight={{ y: 80, label: '80%' }}
                series={[
                  { key: 'trips', label: 'Trips', color: '#3b82f6', type: 'bar', axis: 'left' },
                  { key: 'cum_pct', label: 'Cumulative %', color: '#f59e0b', type: 'line', axis: 'right' },
                ]} />
            ) : <Empty />}
          </ChartCard>

          <ChartCard title="Single-Carrier Lanes" icon={RouteIcon} iconColor="text-red-400" className="mt-6"
            explain="Lanes ordered by how few carriers serve them. A one-carrier lane with real volume is a single point of failure — worth qualifying a second partner before you need one.">
            {an?.lane_dependency.length ? (
              <DataTable
                columns={[
                  { key: 'lane', label: 'Lane', render: (r: any) => <span className="text-gray-200">{r.lane}</span> },
                  {
                    key: 'carriers', label: 'Carriers',
                    render: (r: any) => (
                      <span className={r.carriers === 1 ? 'text-red-400 font-semibold' : 'text-gray-300'}>
                        {r.carriers}{r.carriers === 1 ? ' ⚠' : ''}
                      </span>),
                  },
                  { key: 'trips', label: 'Trips' },
                  { key: 'top_carrier', label: 'Dominant carrier', render: (r: any) => <span className="text-gray-300">{r.top_carrier}</span> },
                  { key: 'top_share_pct', label: 'Their share', render: (r: any) => formatPercent(r.top_share_pct) },
                  { key: 'otd_pct', label: 'On-Time', render: (r: any) => <span className={otdClass(r.otd_pct)}>{formatPercent(r.otd_pct)}</span> },
                  { key: 'avg_transit_hours', label: 'Transit', render: (r: any) => hrs(r.avg_transit_hours) },
                ]}
                data={an.lane_dependency} />
            ) : <Empty />}
          </ChartCard>

          <div className="grid lg:grid-cols-2 gap-6 mt-6">
            <ChartCard title="Speed Alerts per Trip" icon={AlertTriangle} iconColor="text-red-400"
              explain="Worst first. Speeding is the one metric here that is purely the carrier's to fix — share this list with them by name.">
              {alertRanking.length ? (
                <HBarChart data={alertRanking} nameKey="name" valueKey="violations_per_trip"
                  valueLabel="Alerts / trip" colorByKey="violations_per_trip" colorInvert />
              ) : <Empty />}
            </ChartCard>
            <ChartCard title="GPS Uptime" icon={Satellite} iconColor="text-amber-400"
              explain="Lowest first. Low uptime means you cannot actually see the freight — every other number on this page is measured through that blind spot.">
              {gpsRanking.length ? (
                <HBarChart data={gpsRanking} nameKey="name" valueKey="avg_gps_uptime"
                  valueLabel="GPS %" colorByKey="avg_gps_uptime" colorLo={50} colorHi={100} />
              ) : <Empty />}
            </ChartCard>
          </div>

          {/* ---------------------------------------------------------------- */}
          <Section title="Comparison" icon={RadarIcon} />

          <ChartCard title="Risk Map" icon={Target} iconColor="text-orange-400"
            explain="Bubble = carrier; size = trips, colour = detention (green→red). Danger zone is big bubbles bottom-right — a lot of freight riding on slow, unreliable partners. Top-left deserves more volume.">
            {bubbles.length ? (
              <ScatterBubbleChart data={bubbles} xLabel="Avg transit (h)" yLabel="On-time %"
                zLabel="Trips" cLabel="Avg detention (h)" invertColor yDomain={[0, 100]} height={380} />
            ) : <p className="text-gray-500 text-sm py-6">Not enough scored carriers to plot.</p>}
          </ChartCard>

          <ChartCard title="🎯 Head-to-head Radar" icon={RadarIcon} iconColor="text-purple-400" className="mt-6"
            explain="Six axes normalised 0–100 across carriers; time, detention, alerts and schedule slip are inverted so bigger is always better. A lopsided shape is the weakness to raise at contract review."
            actions={
              <div className="flex items-center gap-2">
                <MultiSelect label="Compare (2–4)" options={radarPool.map(r => r.name)}
                  selected={picks} onChange={v => setPicks(v.slice(0, 4))} />
                {/* Same carriers, full benchmark: KPI table, shared lanes, spread, trends. */}
                <button onClick={() => navigate(
                  `/tta-compare?tab=transporters&carriers=${encodeURIComponent(selected.join('||'))}`)}
                  disabled={selected.length < 2}
                  title="Open the full head-to-head benchmark for these carriers"
                  className="flex items-center gap-1.5 px-3 py-1.5 rounded-lg border border-blue-700 bg-blue-600/10 text-blue-300 text-xs font-medium hover:bg-blue-600/20 disabled:opacity-40">
                  <GitCompareArrows className="w-3.5 h-3.5" /> Full comparison
                </button>
              </div>
            }>
            {radarData.length && selected.length >= 2
              ? <RadarCompareChart data={radarData} entities={selected} />
              : <p className="text-gray-500 text-sm py-8">Not enough carriers to compare — lower the minimum-trips slider.</p>}
          </ChartCard>

          <ChartCard title="Freight Share Treemap" icon={Grid2X2} iconColor="text-purple-400" className="mt-6"
            explain="Tile area = trips, colour = on-time % (red→green). A large red tile is the single most valuable thing to fix on this page.">
            {treemap.length ? <TreemapChart data={treemap} colorLabel="OTD %" height={400} />
              : <Empty />}
          </ChartCard>
        </>
      )}
    </PageContainer>
  );
}

/** Section divider so a long analytical page stays scannable. */
function Section({ title, icon: Icon, actions }: { title: string; icon: any; actions?: React.ReactNode }) {
  return (
    <div className="flex items-center gap-3 mt-10 mb-4">
      <Icon className="w-4 h-4 text-gray-500" />
      <h2 className="text-xs font-semibold uppercase tracking-wider text-gray-400">{title}</h2>
      <div className="flex-1 h-px bg-gray-800" />
      {actions}
    </div>
  );
}

function Empty() {
  return <div className="h-[240px] flex items-center justify-center text-sm text-gray-500">No data in this window</div>;
}
