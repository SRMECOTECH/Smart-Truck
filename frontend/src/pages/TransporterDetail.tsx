import { useParams, useNavigate } from 'react-router-dom';
import {
  ResponsiveContainer, ComposedChart, Bar, Line, XAxis, YAxis, CartesianGrid, Tooltip,
} from 'recharts';
import {
  ArrowLeft, Handshake, Target, MapPin, Truck, Users, Clock, Gauge, Satellite,
  AlertTriangle, Route as RouteIcon, Lightbulb, BarChart3, CalendarClock, Scale,
  ChevronRight, TrendingUp, Boxes,
} from 'lucide-react';
import PageContainer from '../components/layout/PageContainer';
import Spinner from '../components/ui/Spinner';
import ChartCard from '../components/ui/ChartCard';
import KPICard from '../components/ui/KPICard';
import MiniKPI from '../components/ui/MiniKPI';
import Badge from '../components/ui/Badge';
import DonutChart from '../components/charts/DonutChart';
import HistogramChart from '../components/charts/HistogramChart';
import MatrixHeatmap from '../components/charts/MatrixHeatmap';
import GradePill, { otdClass } from '../components/transporters/GradePill';
import { useApi } from '../hooks/useApi';
import { useDateRange } from '../hooks/useDateRange';
import { useDateKpiDrill } from '../hooks/useKpiDrill';
import { useMinTrips } from '../hooks/useMinTrips';
import DateRangeFilter from '../components/ui/DateRangeFilter';
import { getTransporter, type MixRow } from '../services/transporters';
import { CHART_COLORS } from '../lib/colors';
import { formatNumber, formatPercent, formatDistance, formatDate, formatDateTime, formatSpeed } from '../lib/formatters';

const TOOLTIP = { backgroundColor: CHART_COLORS.tooltipBg, border: '1px solid #374151', borderRadius: 8, color: '#f3f4f6' };
const DELIVERY_COLORS: Record<string, string> = {
  'On Time Delivery': '#10b981', 'Early Delivery': '#22c55e',
  'Delayed Delivery': '#ef4444', 'Late Delivery': '#ef4444', Unknown: '#6b7280',
};
const TONE = {
  good: { dot: 'bg-emerald-400', text: 'text-emerald-300' },
  bad: { dot: 'bg-red-400', text: 'text-red-300' },
  info: { dot: 'bg-blue-400', text: 'text-gray-300' },
};

const hrs = (v: number | null | undefined) => (v == null ? '—' : `${v.toFixed(1)} h`);

export default function TransporterDetail() {
  const { name } = useParams<{ name: string }>();
  const navigate = useNavigate();
  const decoded = decodeURIComponent(name || '');
  const { from, to, preset, setPreset, setCustom } = useDateRange();
  const { minTrips } = useMinTrips();  // same qualification bar as the league table
  const { data, loading, error } = useApi(
    () => getTransporter(decoded, { date_from: from, date_to: to }, minTrips),
    [decoded, from, to, minTrips]);

  // Scoped to this carrier over the same window the scorecard was computed for.
  const drill = useDateKpiDrill(from, to, { type: 'transporter', id: decoded });

  const k = data?.kpis;
  const fleet = data?.fleet;

  // carrier vs median-carrier, one row per KPI (each pair scaled to its own max)
  const benchmark = k && fleet ? [
    { label: 'On-time %', mine: k.otd_pct, median: fleet.median_otd_pct, unit: '%', lowerBetter: false },
    { label: 'Avg transit', mine: k.avg_transit_hours, median: fleet.median_transit_hours, unit: ' h', lowerBetter: true },
    { label: 'Detention', mine: k.avg_detention_hours, median: fleet.median_detention_hours, unit: ' h', lowerBetter: true },
    { label: 'Dispatch lead', mine: k.avg_dispatch_lead_hours, median: fleet.median_dispatch_lead_hours, unit: ' h', lowerBetter: true },
    { label: 'Alerts / trip', mine: k.violations_per_trip, median: fleet.median_violations_per_trip, unit: '', lowerBetter: true },
    { label: 'GPS uptime', mine: k.avg_gps_uptime, median: fleet.median_gps_uptime, unit: '%', lowerBetter: false },
  ] : [];

  const mixData = (rows: MixRow[] | undefined, colors?: Record<string, string>) =>
    (rows ?? []).map(r => ({ name: r.name, value: r.trips, color: colors?.[r.name] }));

  return (
    <PageContainer title="">
      <button onClick={() => navigate('/transporters')} className="flex items-center gap-2 text-gray-400 hover:text-white mb-4 text-sm">
        <ArrowLeft className="w-4 h-4" /> Back to Transporters
      </button>

      <DateRangeFilter from={from} to={to} preset={preset} onPreset={setPreset} onCustom={setCustom} />

      {loading ? <Spinner /> : error || !data || !k ? (
        <p className="text-gray-500">{error || 'Transporter not found'}</p>
      ) : (
        <>
          {/* Identity */}
          <div className="flex items-center gap-4 mb-6 flex-wrap">
            <div className="w-14 h-14 rounded-xl bg-gradient-to-br from-blue-600 to-cyan-500 flex items-center justify-center shrink-0">
              <Handshake className="w-7 h-7 text-white" />
            </div>
            <div className="min-w-0">
              <p className="text-[11px] uppercase tracking-wide text-gray-500">Transporter</p>
              <h1 className="text-2xl font-bold text-white leading-tight">{data.transporter}</h1>
              <p className="text-xs text-gray-500 mt-0.5">
                {k.first_trip ? `${formatDate(k.first_trip)} → ${formatDate(k.last_trip)} · ${k.active_days} active days` : 'No trips'}
              </p>
            </div>
            <div className="flex items-center gap-3 ml-auto">
              <GradePill grade={k.grade} size="lg" />
              <div className="text-right">
                <p className="text-[11px] text-gray-500">Fleet rank</p>
                <p className="text-sm text-gray-200 font-semibold">
                  {k.rank != null ? `#${k.rank} of ${fleet?.qualified ?? '—'}` : 'Unranked'}
                </p>
              </div>
            </div>
          </div>

          {/* Headline KPIs */}
          <div className="grid grid-cols-2 lg:grid-cols-4 gap-4 mb-4">
            <KPICard label="Trips" value={formatNumber(k.trips)} icon={MapPin} color="blue"
              drillLabel="List this carrier's trips" onDrill={() => drill('analytics.trips')} />
            <KPICard label="On-Time %" value={formatPercent(k.otd_pct)} icon={Target}
              color={(k.otd_pct ?? 0) >= 90 ? 'green' : (k.otd_pct ?? 0) >= 80 ? 'amber' : 'red'}
              drillLabel="See the trips that missed ETA" onDrill={() => drill('analytics.otd_pct')} />
            {/* The composite score is a weighted blend of the metrics below it;
                its most useful evidence is the OTD component that dominates it. */}
            <KPICard label="Composite Score" value={k.score != null ? k.score.toFixed(1) : '—'} icon={Scale}
              color={(k.score ?? 0) >= 65 ? 'green' : (k.score ?? 0) >= 50 ? 'amber' : 'red'}
              drillLabel="See the trips driving this score" onDrill={() => drill('analytics.otd_pct')} />
            <KPICard label="Distance" value={formatDistance(k.total_km)} icon={Truck} color="purple"
              drillLabel="See the longest hauls" onDrill={() => drill('analytics.total_km')} />
          </div>
          <div className="grid grid-cols-2 lg:grid-cols-4 xl:grid-cols-8 gap-3 mb-6">
            <MiniKPI icon={Clock} label="Avg transit" value={hrs(k.avg_transit_hours)}
              drillLabel="See the slowest journeys" onDrill={() => drill('analytics.avg_transit_hours')} />
            <MiniKPI icon={CalendarClock} label="Vs plan"
              value={k.schedule_variance_hours == null ? null : `${k.schedule_variance_hours > 0 ? '+' : ''}${k.schedule_variance_hours} h`}
              tone={k.schedule_variance_hours == null ? undefined : k.schedule_variance_hours > 0 ? 'bad' : 'good'}
              drillLabel="Compare actual against planned transit"
              onDrill={() => drill('analytics.avg_transit_hours')} />
            <MiniKPI icon={Clock} label="Detention" value={hrs(k.avg_detention_hours)}
              drillLabel="See the longest detentions" onDrill={() => drill('analytics.avg_detention_hours')} />
            <MiniKPI icon={TrendingUp} label="Dispatch lead" value={hrs(k.avg_dispatch_lead_hours)}
              drillLabel="See the longest lead times" onDrill={() => drill('analytics.avg_dispatch_lead_hours')} />
            <MiniKPI icon={Satellite} label="GPS uptime" value={formatPercent(k.avg_gps_uptime)}
              drillLabel="See the worst tracking coverage" onDrill={() => drill('analytics.avg_gps_uptime')} />
            <MiniKPI icon={AlertTriangle} label="Alerts / trip" value={k.violations_per_trip?.toString() ?? null}
              drillLabel="See the trips with violations" onDrill={() => drill('analytics.avg_violations_per_trip')} />
            <MiniKPI icon={Truck} label="Vehicles" value={formatNumber(k.vehicles)}
              drillLabel="List the vehicles" onDrill={() => drill('analytics.vehicles')} />
            <MiniKPI icon={Users} label="Drivers" value={formatNumber(k.drivers)}
              drillLabel="List the drivers" onDrill={() => drill('group.drivers')} />
          </div>

          {/* Assessment + benchmark */}
          <div className="grid lg:grid-cols-2 gap-6 mb-6">
            <ChartCard title="💡 Assessment" icon={Lightbulb} iconColor="text-amber-400"
              explain="Auto-generated from this window's numbers, each line benchmarked against the median carrier. Green = an argument for more volume, red = the point to raise at the next contract review.">
              {data.insights.length ? (
                <ul className="space-y-2.5">
                  {data.insights.map((i, idx) => (
                    <li key={idx} className="flex items-start gap-2.5 text-sm">
                      <span className={`w-1.5 h-1.5 rounded-full mt-1.5 shrink-0 ${TONE[i.tone].dot}`} />
                      <span className={TONE[i.tone].text}>{i.text}</span>
                    </li>
                  ))}
                </ul>
              ) : <Empty />}
            </ChartCard>

            <ChartCard title="Against the Median Carrier" icon={Scale} iconColor="text-cyan-400"
              explain="Blue = this carrier, grey = the median of every qualifying carrier in the same window. Bars are scaled per row, so only the gap within a row is meaningful.">
              {benchmark.length ? (
                <div className="space-y-3.5">
                  {benchmark.map(b => <BenchmarkRow key={b.label} {...b} />)}
                </div>
              ) : <Empty />}
            </ChartCard>
          </div>

          {/* Trend */}
          <ChartCard title="Monthly Trend" icon={BarChart3} iconColor="text-blue-400" className="mb-6"
            explain="Volume against on-time performance. A rising bar with a falling line means you are giving more freight to a partner that is getting worse.">
            {data.monthly.length ? (
              <ResponsiveContainer width="100%" height={300}>
                <ComposedChart data={data.monthly}>
                  <CartesianGrid strokeDasharray="3 3" stroke={CHART_COLORS.grid} />
                  <XAxis dataKey="month" tick={{ fill: '#9ca3af', fontSize: 11 }} axisLine={false} tickLine={false} />
                  <YAxis yAxisId="l" tick={{ fill: '#9ca3af', fontSize: 11 }} axisLine={false} tickLine={false} />
                  <YAxis yAxisId="r" orientation="right" domain={[0, 100]} tick={{ fill: '#9ca3af', fontSize: 11 }} axisLine={false} tickLine={false} />
                  <Tooltip contentStyle={TOOLTIP} />
                  <Bar yAxisId="l" dataKey="trips" name="Trips" fill="#3b82f6" radius={[4, 4, 0, 0]} />
                  <Line yAxisId="r" type="monotone" dataKey="otd_pct" name="OTD %" stroke="#10b981" strokeWidth={2} dot={{ r: 3 }} />
                  <Line yAxisId="l" type="monotone" dataKey="avg_transit_hours" name="Transit h" stroke="#f59e0b" strokeWidth={2} dot={{ r: 3 }} />
                </ComposedChart>
              </ResponsiveContainer>
            ) : <Empty />}
          </ChartCard>

          {/* Mix */}
          <div className="grid lg:grid-cols-3 gap-6 mb-6">
            <ChartCard title="Delivery Outcomes" icon={Target} iconColor="text-emerald-400"
              explain="How the provider itself classified each delivery.">
              {data.delivery.length ? <DonutChart data={mixData(data.delivery, DELIVERY_COLORS)} height={260} /> : <Empty />}
            </ChartCard>
            <ChartCard title="Own vs Market Trucks" icon={Boxes} iconColor="text-purple-400"
              explain="Market (hired) trucks mean less control over vehicle quality and tracking.">
              {data.own_market.length ? <DonutChart data={mixData(data.own_market)} height={260} /> : <Empty />}
            </ChartCard>
            <ChartCard title="Vehicle Categories" icon={Truck} iconColor="text-cyan-400"
              explain="Fleet mix this carrier actually deploys on your freight.">
              {data.vehicle_category.length ? <DonutChart data={mixData(data.vehicle_category)} height={260} /> : <Empty />}
            </ChartCard>
          </div>

          {/* Lanes */}
          <ChartCard title="Lanes Served" icon={RouteIcon} iconColor="text-blue-400" className="mb-6"
            explain="Where this carrier actually runs. A big positive 'vs plan' on one lane is usually a routing or ETA-setting problem, not a carrier problem.">
            <MiniTable
              head={['Lane', 'Trips', 'On-Time', 'Transit', 'Vs plan', 'Detention', 'Avg km']}
              rows={data.lanes.map(l => ({
                cells: [
                  <span className="text-gray-200">{l.origin} <span className="text-gray-600">→</span> {l.destination}</span>,
                  l.trips,
                  <span className={otdClass(l.otd_pct)}>{formatPercent(l.otd_pct)}</span>,
                  hrs(l.avg_transit_hours),
                  l.schedule_variance_hours == null ? '—'
                    : <span className={l.schedule_variance_hours > 0 ? 'text-red-400' : 'text-emerald-400'}>
                        {l.schedule_variance_hours > 0 ? '+' : ''}{l.schedule_variance_hours} h</span>,
                  hrs(l.avg_detention_hours),
                  formatNumber(l.avg_distance_km),
                ],
              }))} />
          </ChartCard>

          {/* Fleet + drivers */}
          <div className="grid lg:grid-cols-2 gap-6 mb-6">
            <ChartCard title="Vehicles Deployed" icon={Truck} iconColor="text-cyan-400"
              explain="The actual assets behind the service level — repeat offenders on alerts or GPS belong in the carrier review.">
              <MiniTable
                head={['Vehicle', 'Type', 'Trips', 'On-Time', 'Alerts/trip', 'GPS %']}
                rows={data.vehicles.map(v => ({
                  cells: [
                    <span className="text-gray-200 font-mono text-xs">{v.vehicle_no}</span>,
                    <span className="text-gray-500 text-xs">{v.vehicle_type || '—'}</span>,
                    v.trips,
                    <span className={otdClass(v.otd_pct)}>{formatPercent(v.otd_pct)}</span>,
                    <span className={(v.violations_per_trip ?? 0) > 0 ? 'text-amber-400' : 'text-gray-400'}>{v.violations_per_trip ?? '—'}</span>,
                    formatPercent(v.avg_gps_uptime),
                  ],
                }))} />
            </ChartCard>
            <ChartCard title="Drivers" icon={Users} iconColor="text-purple-400"
              explain="Driver behaviour under this carrier's badge. Concentrated alerts usually trace to a handful of names.">
              <MiniTable
                head={['Driver', 'Trips', 'On-Time', 'Speed', 'Alerts/trip']}
                rows={data.drivers.map(d => ({
                  cells: [
                    <span className="text-gray-200">{d.name}</span>,
                    d.trips,
                    <span className={otdClass(d.otd_pct)}>{formatPercent(d.otd_pct)}</span>,
                    formatSpeed(d.avg_speed_kmph),
                    <span className={(d.violations_per_trip ?? 0) > 0 ? 'text-amber-400' : 'text-gray-400'}>{d.violations_per_trip ?? '—'}</span>,
                  ],
                }))} />
            </ChartCard>
          </div>

          {/* Consistency */}
          <div className="grid lg:grid-cols-2 gap-6 mb-6">
            <ChartCard title="Transit-Time Spread" icon={BarChart3} iconColor="text-amber-400"
              explain="A narrow peak is a plannable partner; a long right tail means the promised ETA is a gamble and stock has to be buffered downstream.">
              {data.transit_spread.histogram.length ? (
                <>
                  <HistogramChart bins={data.transit_spread.histogram}
                    mean={data.transit_spread.stats.mean} median={data.transit_spread.stats.median}
                    color="#f59e0b" height={260} />
                  <SpreadStrip stats={data.transit_spread.stats} />
                </>
              ) : <Empty />}
            </ChartCard>
            <ChartCard title="Detention Spread" icon={Clock} iconColor="text-red-400"
              explain="Hours lost at the plant before the wheels turn. A fat tail here is often your loading bay, not the carrier — worth checking before penalising.">
              {data.detention_spread.histogram.length ? (
                <>
                  <HistogramChart bins={data.detention_spread.histogram}
                    mean={data.detention_spread.stats.mean} median={data.detention_spread.stats.median}
                    color="#ef4444" height={260} />
                  <SpreadStrip stats={data.detention_spread.stats} />
                </>
              ) : <Empty />}
            </ChartCard>
          </div>

          {/* Rhythm */}
          <ChartCard title="Departure Rhythm" icon={CalendarClock} iconColor="text-blue-400" className="mb-6"
            explain="Weekday × hour of trip start. Clusters show when this carrier is genuinely available; empty columns are the slots you cannot book them for.">
            <MatrixHeatmap rows={data.rhythm.rows} cols={data.rhythm.cols} values={data.rhythm.values}
              cellW={30} cellH={26} labelW={54} valueFormatter={v => (v ? String(Math.round(v)) : '')} />
          </ChartCard>

          {/* Peers */}
          <ChartCard title="Peer Ranking" icon={Gauge} iconColor="text-emerald-400" className="mb-6"
            explain="Every qualifying carrier by composite score. Your row is highlighted — click any other to open its profile.">
            <div className="max-h-[320px] overflow-y-auto">
              <MiniTable
                head={['#', 'Grade', 'Transporter', 'Score', 'Trips', 'On-Time', 'Transit', 'Alerts/trip']}
                rows={data.peers.map((p) => ({
                  onClick: p.name === data.transporter ? undefined : () => navigate(`/transporters/${encodeURIComponent(p.name)}`),
                  highlight: p.name === data.transporter,
                  cells: [
                    // the scorecard's rank (ties share one; unscored carriers have none) — not the row index
                    <span className="text-gray-500 text-xs">{p.rank ?? '—'}</span>,
                    <GradePill grade={p.grade} />,
                    <span className={p.name === data.transporter ? 'text-blue-300 font-semibold' : 'text-gray-200'}>{p.name}</span>,
                    <span className="text-gray-200 font-medium">{p.score?.toFixed(1) ?? '—'}</span>,
                    p.trips,
                    <span className={otdClass(p.otd_pct)}>{formatPercent(p.otd_pct)}</span>,
                    hrs(p.avg_transit_hours),
                    p.violations_per_trip ?? '—',
                  ],
                }))} />
            </div>
          </ChartCard>

          {/* Risk */}
          <ChartCard title="🚨 Worst Delays" icon={AlertTriangle} iconColor="text-red-400" className="mb-6"
            explain="Trips that landed after the promised time, biggest slip first — the evidence to bring to a carrier review. Click a row to open the trip.">
            <MiniTable
              head={['Trip #', 'Departed', 'Lane', 'Vehicle', 'Late by', 'Transit', 'Planned', 'Detention']}
              emptyMessage="No late deliveries in this window 🎉"
              rows={data.risk_trips.map(t => ({
                onClick: () => navigate(`/trips/${t.trip_id}`),
                cells: [
                  <span className="text-blue-400 font-medium">{t.trip_id}</span>,
                  <span className="text-gray-400">{formatDateTime(t.dept_dt)}</span>,
                  <span className="text-gray-300">{t.origin} <span className="text-gray-600">→</span> {t.destination}</span>,
                  <span className="text-gray-300 font-mono text-xs">{t.vehicle_no || '—'}</span>,
                  <span className="text-red-400 font-semibold">+{Number(t.delivery_delta_hours).toFixed(1)} h</span>,
                  hrs(t.transit_hours),
                  hrs(t.planned_transit_hours),
                  hrs(t.detention_hours),
                ],
              }))} />
          </ChartCard>

          {/* Recent */}
          <ChartCard title="Recent Trips" icon={MapPin} iconColor="text-blue-400"
            explain="Latest 25 trips for this carrier. Click a row to open its GPS analysis.">
            <MiniTable
              head={['Trip #', 'Departed', 'Lane', 'Vehicle', 'Driver', 'On-Time', 'Transit', 'Distance', 'Status']}
              rows={data.recent_trips.map(t => ({
                onClick: () => navigate(`/trips/${t.trip_id}`),
                cells: [
                  <span className="text-blue-400 font-medium">{t.trip_id}</span>,
                  <span className="text-gray-400">{formatDateTime(t.dept_dt)}</span>,
                  <span className="text-gray-300">{t.origin} <span className="text-gray-600">→</span> {t.destination}</span>,
                  <span className="text-gray-300 font-mono text-xs">{t.vehicle_no || '—'}</span>,
                  <span className="text-gray-300">{t.driver_name || '—'}</span>,
                  t.is_on_time == null
                    ? <Badge label="—" variant="neutral" />
                    : <Badge label={t.is_on_time ? 'Yes' : 'No'} variant={t.is_on_time ? 'success' : 'danger'} />,
                  hrs(t.transit_hours),
                  formatDistance(t.distance_km),
                  <span className="text-gray-500 text-xs">{t.delivery_status || t.trip_status || '—'}</span>,
                ],
              }))} />
          </ChartCard>
        </>
      )}
    </PageContainer>
  );
}

// ----------------------------------------------------------------------


interface BenchProps { label: string; mine: number | null; median: number | null; unit: string; lowerBetter: boolean }
function BenchmarkRow({ label, mine, median, unit, lowerBetter }: BenchProps) {
  const max = Math.max(mine ?? 0, median ?? 0) || 1;
  const better = mine == null || median == null ? null : lowerBetter ? mine < median : mine > median;
  return (
    <div>
      <div className="flex justify-between text-xs mb-1">
        <span className="text-gray-400">{label}</span>
        <span className={better == null ? 'text-gray-500' : better ? 'text-emerald-400' : 'text-red-400'}>
          {mine == null ? '—' : `${mine}${unit}`}
          <span className="text-gray-600"> vs {median == null ? '—' : `${median}${unit}`}</span>
        </span>
      </div>
      <div className="space-y-1">
        <div className="w-full h-2 bg-gray-800 rounded-full overflow-hidden">
          <div className="h-full bg-blue-500 rounded-full transition-all duration-500"
            style={{ width: `${(100 * (mine ?? 0)) / max}%` }} />
        </div>
        <div className="w-full h-1.5 bg-gray-800 rounded-full overflow-hidden">
          <div className="h-full bg-gray-600 rounded-full transition-all duration-500"
            style={{ width: `${(100 * (median ?? 0)) / max}%` }} />
        </div>
      </div>
    </div>
  );
}

function SpreadStrip({ stats }: { stats: Record<string, any> }) {
  const items: [string, string][] = [
    ['Median', hrs(stats.median)],
    ['P90', hrs(stats.p90)],
    ['IQR', hrs(stats.iqr)],
    ['Variability', stats.cv_pct != null ? `${stats.cv_pct}%` : '—'],
  ];
  return (
    <div className="grid grid-cols-4 gap-2 mt-3 pt-3 border-t border-gray-800">
      {items.map(([l, v]) => (
        <div key={l}>
          <p className="text-[10px] text-gray-500">{l}</p>
          <p className="text-sm text-gray-200 font-semibold">{v}</p>
        </div>
      ))}
    </div>
  );
}

function Empty() {
  return <div className="h-[240px] flex items-center justify-center text-sm text-gray-500">No data in this window</div>;
}

interface Row { cells: React.ReactNode[]; onClick?: () => void; highlight?: boolean }
function MiniTable({ head, rows, emptyMessage = 'No data' }: { head: string[]; rows: Row[]; emptyMessage?: string }) {
  if (!rows.length) return <p className="text-sm text-gray-500 py-6 text-center">{emptyMessage}</p>;
  return (
    <div className="overflow-x-auto">
      <table className="w-full text-sm">
        <thead>
          <tr className="border-b border-gray-800">
            {head.map(h => <th key={h} className="px-3 py-2 text-left text-[11px] text-gray-500 uppercase tracking-wide whitespace-nowrap">{h}</th>)}
            <th className="w-6" />
          </tr>
        </thead>
        <tbody>
          {rows.map((r, i) => (
            <tr key={i} onClick={r.onClick}
              className={`border-b border-gray-800/50 transition-colors group ${
                r.highlight ? 'bg-blue-600/10' : ''} ${r.onClick ? 'cursor-pointer hover:bg-gray-800/50' : ''}`}>
              {r.cells.map((c, j) => <td key={j} className="px-3 py-2 text-gray-300 whitespace-nowrap">{c}</td>)}
              <td className="px-1 text-gray-600">{r.onClick && <ChevronRight className="w-3.5 h-3.5 opacity-0 group-hover:opacity-100" />}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
