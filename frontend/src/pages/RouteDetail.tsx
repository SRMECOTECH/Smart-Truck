import { useState } from 'react';
import { useParams, useNavigate, useSearchParams } from 'react-router-dom';
import { ArrowLeft, Clock, Target, Hash, AlertTriangle, Truck, Gauge, Trophy, ThumbsDown } from 'lucide-react';
import { Bar, BarChart, CartesianGrid, Legend, Line, LineChart, ResponsiveContainer, Tooltip, XAxis, YAxis } from 'recharts';
import PageContainer from '../components/layout/PageContainer';
import KPICard from '../components/ui/KPICard';
import Badge from '../components/ui/Badge';
import HeatmapGrid from '../components/charts/HeatmapGrid';
import ChartCard from '../components/ui/ChartCard';
import Spinner from '../components/ui/Spinner';
import HaltMap from '../components/routes/HaltMap';
import RouteMap, { VARIANT_COLORS } from '../components/routes/RouteMap';
import { useApi } from '../hooks/useApi';
import { useKpiDrill } from '../hooks/useKpiDrill';
import { getLane } from '../services/routes';
import { formatNumber, formatPercent, formatDuration, formatDistance, formatSpeed, rateKpiColor, rateTextClass } from '../lib/formatters';
import type { LaneAnalysis, LaneStats } from '../types/route';

type Tab = 'overview' | 'transporters' | 'delay' | 'stops' | 'halts' | 'planning' | 'trends';
const TABS: { key: Tab; label: string }[] = [
  { key: 'overview', label: 'Overview' },
  { key: 'transporters', label: 'Transporters' },
  { key: 'delay', label: 'Delay & Detention' },
  { key: 'stops', label: 'Stops & Driving' },
  { key: 'halts', label: 'Unusual Halts' },
  { key: 'planning', label: 'Planning' },
  { key: 'trends', label: 'Trends' },
];

const METRIC_LABEL: Record<string, string> = {
  transit_index: 'transit index', on_time_pct: 'on time', transit_index_spread: 'consistency',
  median_dest_detention_hours: 'destination detention', gps_uptime: 'GPS uptime',
  unusual_per_100_trips: 'unusual halts',
};
const HALT_COLORS = ['#ef4444', '#f59e0b', '#8b5cf6', '#3b82f6', '#06b6d4', '#10b981', '#6b7280'];
const hrs = (h: number | null | undefined) => formatDuration(h == null ? null : h * 60);
const idx = (v: number | null | undefined) => (v == null ? '—' : `${v.toFixed(2)}×`);
const input = 'px-2 py-1 bg-gray-800 border border-gray-700 rounded-lg text-xs text-white focus:outline-none focus:border-blue-500/50';

// Lane-vs-transporter comparison rows. `n` names the coverage count shown beside
// a metric whose source is partial (plant time ~51%, fence detention ~1%).
const COMPARE: { label: string; get: (s: LaneStats) => string; n?: (s: LaneStats) => number }[] = [
  { label: 'Arrived trips', get: s => formatNumber(s.valid_trips) },
  { label: 'Median transit', get: s => hrs(s.median_transit_hours) },
  { label: 'P90 transit', get: s => hrs(s.p90_transit_hours) },
  { label: 'On time vs baseline', get: s => formatPercent(s.on_time_pct), n: s => s.graded_trips },
  { label: 'Avg delay when late', get: s => hrs(s.avg_delay_when_late_hours), n: s => s.late_trips },
  { label: 'Plant time (gate-in → gate-out)', get: s => hrs(s.median_plant_hours), n: s => s.plant_n },
  { label: 'Origin detention (gate-out → fence exit)', get: s => hrs(s.median_origin_fence_hours), n: s => s.origin_fence_n },
  { label: 'Destination detention', get: s => hrs(s.median_dest_detention_hours), n: s => s.dest_detention_n },
  { label: 'Detention breach rate', get: s => formatPercent(s.dest_detention_breach_pct), n: s => s.dest_detention_n },
  { label: 'Driving per trip', get: s => hrs(s.driving_hours_per_trip), n: s => s.driving_trips },
  { label: 'Stopped per trip', get: s => hrs(s.stoppage_hours_per_trip), n: s => s.driving_trips },
  { label: 'Stop ratio', get: s => formatPercent(s.stop_ratio_pct), n: s => s.driving_trips },
  { label: 'Running speed', get: s => formatSpeed(s.running_speed_kmph), n: s => s.driving_trips },
  { label: 'Route halts per trip', get: s => s.stops_per_trip?.toFixed(1) ?? '—', n: s => s.halt_trips },
  { label: 'Unusual halts per 100 trips', get: s => s.unusual_per_100_trips?.toFixed(1) ?? '—', n: s => s.halt_trips },
  { label: 'Avg distance', get: s => formatDistance(s.avg_km) },
];

export default function RouteDetail() {
  const { origin, destination } = useParams<{ origin: string; destination: string }>();
  const navigate = useNavigate();
  const o = decodeURIComponent(origin || '');
  const d = decodeURIComponent(destination || '');

  // ?tab= deep-links a tab (shareable, and lets a headless check open it)
  const [params, setParams] = useSearchParams();
  const tab = (TABS.some(t => t.key === params.get('tab')) ? params.get('tab') : 'overview') as Tab;
  const setTab = (t: Tab) => setParams(p => { p.set('tab', t); return p; }, { replace: true });
  const [from, setFrom] = useState(params.get('from') ?? '');   // ?from=&to= share a window
  const [to, setTo] = useState(params.get('to') ?? '');
  const [scope, setScope] = useState('');
  const [carrier, setCarrier] = useState('');
  const [haltSel, setHaltSel] = useState<number | null>(null);
  const [routeSel, setRouteSel] = useState<string | null>(null);
  // Detention rate per truck-hour, typed by the user. No rate exists in the
  // data, so nothing is assumed; remembered in this browser only.
  const [rate, setRate] = useState(() => { try { return localStorage.getItem('routeDetentionRate') ?? ''; } catch { return ''; } });

  const { data, loading, error } = useApi<LaneAnalysis>(
    () => getLane({ origin: o, destination: d, date_from: from, date_to: to, trip_scope: scope }),
    [o, d, from, to, scope]
  );
  // Drills reuse the TTA analytics catalog, narrowed to this lane and the window
  // the backend actually used, so the drawer lists exactly the trips counted here.
  const drill = useKpiDrill(data ? {
    origins: data.lane.origin, destinations: data.lane.destination,
    date_from: data.window.date_from, date_to: data.window.date_to,
    ...(scope ? { trip_scopes: scope } : {}),
  } : undefined);

  if (loading && !data) return <Spinner />;
  if (error || !data) return <p className="text-gray-500">{error || 'Route not found'}</p>;

  const ov = data.overview;
  const sel = data.transporters.find(t => t.name === carrier);
  const localOnly = Object.keys(data.lane.scopes).length === 1 && data.lane.scopes.LOCAL != null;

  return (
    <PageContainer title="">
      <button onClick={() => navigate('/routes')} className="flex items-center gap-2 text-gray-400 hover:text-white mb-4 text-sm">
        <ArrowLeft className="w-4 h-4" /> Back to Routes
      </button>
      <h1 className="text-2xl font-bold text-white mb-1">{data.lane.origin} → {data.lane.destination}</h1>
      <p className="text-xs text-gray-500 mb-4">
        Data from {data.lane.first_trip} to {data.lane.last_trip} ·{' '}
        {Object.entries(data.lane.scopes).map(([k, n]) => `${k} ${formatNumber(n)}`).join(' · ') || 'no trips in window'}
      </p>

      {/* Filters: window (defaults to the backend's), feed, highlighted carrier */}
      <div className="bg-gray-900 border border-gray-800 rounded-xl px-4 py-3 mb-4 flex items-center gap-3 flex-wrap text-xs text-gray-400">
        <span>From</span>
        <input type="date" className={input} value={from || data.window.date_from} onChange={e => setFrom(e.target.value)} />
        <span>to</span>
        <input type="date" className={input} value={to || data.window.date_to} onChange={e => setTo(e.target.value)} />
        <select className={input} value={scope} onChange={e => setScope(e.target.value)}>
          <option value="">Both feeds</option>
          <option value="ZONAL">ZONAL</option>
          <option value="LOCAL">LOCAL</option>
        </select>
        <select className={input} value={carrier} onChange={e => setCarrier(e.target.value)}>
          <option value="">All transporters</option>
          {data.transporters.map(t => <option key={t.name} value={t.name}>{t.name}</option>)}
        </select>
        {loading && <span className="text-blue-400">updating…</span>}
      </div>

      <div className="flex gap-1 mb-5">
        {TABS.map(t => (
          <button key={t.key} onClick={() => setTab(t.key)}
            className={`px-4 py-1.5 rounded-lg text-xs font-medium transition-colors ${tab === t.key
              ? 'bg-blue-600/20 text-blue-400 border border-blue-500/30' : 'text-gray-500 hover:text-gray-300'}`}>
            {t.label}
          </button>
        ))}
      </div>

      {tab === 'overview' && (
        <>
          <div className="grid grid-cols-2 lg:grid-cols-4 gap-4 mb-6">
            <KPICard label="Arrived Trips" value={`${formatNumber(ov.valid_trips)} / ${formatNumber(ov.trips)}`} icon={Hash} color="blue"
              info={{ what: 'Trips that reached the destination, out of all trips that departed in the window.' }}
              drillLabel="List the trips on this lane" onDrill={() => drill('analytics.trips')} />
            <KPICard label="Median Transit" value={hrs(ov.median_transit_hours)} icon={Clock} color="purple"
              info={{ what: 'Typical dispatch-to-arrival time on this lane.', formula: 'median(dt_trip_ata − dt_trip_start), arrived trips' }}
              drillLabel="See the slowest trips" onDrill={() => drill('analytics.median_transit_hours')} />
            <KPICard label="On Time vs Baseline" value={formatPercent(ov.on_time_pct)} icon={Target} color={rateKpiColor(ov.on_time_pct)}
              info={{ what: 'Share of arrived trips at or under the lane baseline for their feed. The baseline is the P85 of the 90 days before this window, so this window cannot move its own yardstick. Not a contracted STD.',
                      formula: 'count(transit ≤ baseline) / graded trips' }} />
            <KPICard label="Avg Delay When Late" value={hrs(ov.avg_delay_when_late_hours)} icon={AlertTriangle} color="amber"
              info={{ what: 'How far over the baseline late trips ran, on average.', formula: 'avg(transit − baseline | transit > baseline)' }} />
          </div>

          {(() => {
            const r = data.routes;
            const best = r.variants[0];
            return (
              <div className="mb-6">
                <ChartCard title="Best route"
                  explain={`Trips grouped by the named places they passed en route (between ${r.rules.enroute[0] * 100}% and ${r.rules.enroute[1] * 100}% of the trip, so the plant gate doesn't count). Score = ${r.rules.weights.speed * 100}% speed + ${r.rules.weights.km * 100}% distance + ${r.rules.weights.reliability * 100}% predictability (P90 ÷ P50), each relative to the best route; lower is better. Routes need ${r.rules.min_trips}+ arrived trips. Based on ${formatNumber(r.complete_trips)} complete GPS trails${r.incomplete_trips ? `; ${formatNumber(r.incomplete_trips)} partial trails left out` : ''}.`}>
                  {best ? (
                    <>
                      <p className="text-sm text-emerald-300 bg-emerald-950/40 border border-emerald-900/50 rounded-lg px-4 py-3 mb-4 leading-relaxed">
                        <span className="font-semibold">Route {best.id}:</span> {best.summary}
                      </p>
                      <RouteMap variants={r.variants} origin={data.halts.origin_point} destination={data.halts.destination_point} highlight={routeSel} />
                      <div className="overflow-x-auto mt-4">
                        <table className="w-full text-sm">
                          <thead><tr className="border-b border-gray-800 text-xs text-gray-400">
                            {['Route', 'Via', 'Trips', 'Share', 'Median transit', 'Median km', 'Predictability', 'Score'].map(c =>
                              <th key={c} className={`px-3 py-2 ${['Route', 'Via'].includes(c) ? 'text-left' : 'text-right'}`}>{c}</th>)}
                          </tr></thead>
                          <tbody>
                            {r.variants.map((v, i) => (
                              <tr key={v.id} onClick={() => setRouteSel(routeSel === v.id ? null : v.id)}
                                className={`border-b border-gray-800/50 cursor-pointer ${routeSel === v.id ? 'bg-blue-900/30' : 'hover:bg-gray-800/50'}`}>
                                <td className="px-3 py-2 whitespace-nowrap">
                                  <span className="inline-block w-3 h-3 rounded-full mr-2 align-middle" style={{ background: VARIANT_COLORS[i % VARIANT_COLORS.length] }} />
                                  <span className="text-gray-200 font-medium">{v.id}</span>
                                  {[v.best && 'best', v.fastest && 'fastest', v.shortest && 'shortest'].filter(Boolean).map(f =>
                                    <span key={f as string} className="ml-1.5 text-[10px] uppercase tracking-wide text-emerald-400">{f}</span>)}
                                </td>
                                <td className="px-3 py-2 text-gray-400 text-xs">{v.landmarks.join(' → ') || '—'}</td>
                                <td className="px-3 py-2 text-right text-gray-300">{formatNumber(v.trips)}</td>
                                <td className="px-3 py-2 text-right text-gray-400">{formatPercent(v.share_pct)}</td>
                                <td className="px-3 py-2 text-right text-gray-300">{hrs(v.median_transit_hours)}</td>
                                <td className="px-3 py-2 text-right text-gray-300">{formatDistance(v.median_km)}</td>
                                <td className="px-3 py-2 text-right text-gray-300">{idx(v.reliability)}</td>
                                <td className="px-3 py-2 text-right text-white font-medium">{v.score.toFixed(2)}</td>
                              </tr>
                            ))}
                          </tbody>
                        </table>
                      </div>
                      {localOnly && <p className="text-xs text-gray-500 mt-3">On short city lanes transit time is mostly waiting inside the plants, so the route choice explains little of it.</p>}
                    </>
                  ) : (
                    <p className="text-sm text-gray-500 py-6 text-center">
                      Not enough complete GPS trails in this window to compare routes ({formatNumber(r.complete_trips)} complete; each route needs {r.rules.min_trips}+ arrived trips). Try a wider date range.
                    </p>
                  )}
                </ChartCard>
              </div>
            );
          })()}

          <ChartCard title="Baseline TAT per feed" explain="P85 of arrived-trip transit over the 90 days before the window. Each feed is graded against its own baseline.">
            <div className="flex gap-4 flex-wrap">
              {Object.entries(data.baselines).map(([k, b]) => (
                <div key={k} className="bg-gray-800/60 rounded-lg px-4 py-3 min-w-56">
                  <p className="text-xs text-gray-400">{k}</p>
                  <p className="text-xl font-semibold text-white">{b.baseline_hours == null ? 'No baseline' : hrs(b.baseline_hours)}</p>
                  <p className="text-xs text-gray-500">
                    {b.confidence === 'none' ? `only ${b.trips} trips before ${b.grade_from}; needs 10`
                      : `${b.confidence} confidence · ${formatNumber(b.trips)} trips · ${b.baseline_from} → ${b.grade_from}`}
                  </p>
                </div>
              ))}
            </div>
          </ChartCard>

          <div className="mt-6">
            <ChartCard title={sel ? `Lane vs ${sel.name}` : 'Lane summary'}
              explain={localOnly ? 'The LOCAL feed does not report detention, moving/stopped time, distance or GPS uptime, so those rows stay empty on LOCAL-only lanes.'
                : 'Pick a transporter above to compare it with the lane. n = trips the metric is measured on.'}>
              <table className="w-full text-sm">
                <thead><tr className="border-b border-gray-800 text-xs text-gray-400">
                  <th className="px-3 py-2 text-left">Metric</th>
                  <th className="px-3 py-2 text-right">Lane</th>
                  {sel && <th className="px-3 py-2 text-right">{sel.name}</th>}
                </tr></thead>
                <tbody>
                  {COMPARE.map(row => (
                    <tr key={row.label} className="border-b border-gray-800/50">
                      <td className="px-3 py-2 text-gray-300">{row.label}</td>
                      <td className="px-3 py-2 text-right text-gray-200">{row.get(ov)}{row.n && <span className="text-gray-600 text-xs"> n={row.n(ov)}</span>}</td>
                      {sel && <td className="px-3 py-2 text-right text-gray-200">{row.get(sel)}{row.n && <span className="text-gray-600 text-xs"> n={row.n(sel)}</span>}</td>}
                    </tr>
                  ))}
                </tbody>
              </table>
            </ChartCard>
          </div>

          {data.time_patterns.length > 0 && (
            <div className="mt-6">
              <ChartCard title="Departure pattern" explain="Trips departing in each hour of each weekday, in the window.">
                <HeatmapGrid data={data.time_patterns} valueKey="trip_count" label="Trips by departure hour & day" />
              </ChartCard>
            </div>
          )}

          <div className="grid grid-cols-1 lg:grid-cols-2 gap-6 mt-6">
            <ChartCard title="Top drivers on this lane" explain="By arrived trips in the window. On time = vs the feed baseline.">
              <table className="w-full text-sm">
                <thead><tr className="border-b border-gray-800 text-xs text-gray-400">
                  {['#', 'Driver', 'Transporter', 'Trips', 'Median transit', 'On time'].map(c =>
                    <th key={c} className={`px-3 py-2 ${['#', 'Driver', 'Transporter'].includes(c) ? 'text-left' : 'text-right'}`}>{c}</th>)}
                </tr></thead>
                <tbody>
                  {data.top_drivers.map((r, i) => (
                    <tr key={r.driver_name} className="border-b border-gray-800/50">
                      <td className="px-3 py-2 text-gray-500">{i + 1}</td>
                      <td className="px-3 py-2 text-gray-200">{r.driver_name}</td>
                      <td className="px-3 py-2 text-gray-400 text-xs">{r.transporter ?? '—'}</td>
                      <td className="px-3 py-2 text-right text-gray-300">{formatNumber(r.trips)}</td>
                      <td className="px-3 py-2 text-right text-gray-300">{hrs(r.median_transit_hours)}</td>
                      <td className="px-3 py-2 text-right"><span className={rateTextClass(r.on_time_pct)}>{formatPercent(r.on_time_pct)}</span></td>
                    </tr>
                  ))}
                  {data.top_drivers.length === 0 && (
                    <tr><td colSpan={6} className="px-3 py-6 text-center text-gray-500">No driver names reported for this lane</td></tr>
                  )}
                </tbody>
              </table>
            </ChartCard>

            <ChartCard title="Recent trips" explain="Latest 20 departures in the window. Click a row for the trip.">
              <table className="w-full text-sm">
                <thead><tr className="border-b border-gray-800 text-xs text-gray-400">
                  {['Trip', 'Departed', 'Transporter', 'Vehicle', 'Transit', 'On time'].map(c =>
                    <th key={c} className={`px-3 py-2 ${['Transit', 'On time'].includes(c) ? 'text-right' : 'text-left'}`}>{c}</th>)}
                </tr></thead>
                <tbody>
                  {data.recent_trips.map(t => (
                    <tr key={t.trip_id} onClick={() => navigate(`/tta/${t.trip_id}`)}
                      className="border-b border-gray-800/50 hover:bg-gray-800/50 cursor-pointer transition-colors">
                      <td className="px-3 py-2 text-gray-300">{t.trip_id}</td>
                      <td className="px-3 py-2 text-gray-400">{t.dept}</td>
                      <td className="px-3 py-2 text-gray-300 text-xs">{t.transporter ?? '—'}</td>
                      <td className="px-3 py-2 text-gray-400">{t.vehicle ?? '—'}</td>
                      <td className="px-3 py-2 text-right text-gray-300">{t.transit_hours == null ? 'not arrived' : hrs(t.transit_hours)}</td>
                      <td className="px-3 py-2 text-right">
                        <Badge label={t.on_time == null ? '—' : t.on_time ? 'Yes' : 'Late'}
                          variant={t.on_time == null ? 'neutral' : t.on_time ? 'success' : 'danger'} />
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </ChartCard>
          </div>
        </>
      )}

      {tab === 'transporters' && (
        <>
          <div className="grid grid-cols-1 md:grid-cols-2 gap-4 mb-6">
            <KPICard label="Best on this lane" value={data.best || '—'} icon={Trophy} color="green" />
            <KPICard label="Worst on this lane" value={data.worst || '—'} icon={ThumbsDown} color="red" />
          </div>
          <ChartCard title="Transporter ranking" icon={Truck}
            explain={`Score 0–100 from percentile ranks among this lane's carriers: ${data.rank_weights.map(w => `${METRIC_LABEL[w.metric] ?? w.metric} ${Math.round(w.weight * 100)}%`).join(', ')}. Transit index = transit ÷ the trip's own feed baseline, so LOCAL and ZONAL carriers compare fairly. Ranked from ${data.rank_min_trips} arrived trips.`}>
            <div className="overflow-x-auto">
              <table className="w-full text-sm">
                <thead><tr className="border-b border-gray-800 text-xs text-gray-400">
                  {['#', 'Grade', 'Transporter', 'Trips', 'Share', 'Median transit', 'Transit index', 'On time', 'Spread (P90−P50)', 'Dest. detention', 'Unusual / 100', 'GPS uptime', 'Score'].map(h =>
                    <th key={h} className={`px-3 py-2 ${h === 'Transporter' ? 'text-left' : 'text-right'}`}>{h}</th>)}
                </tr></thead>
                <tbody>
                  {data.transporters.map(t => (
                    <tr key={t.name} onClick={() => setCarrier(t.name === carrier ? '' : t.name)}
                      className={`border-b border-gray-800/50 cursor-pointer transition-colors ${t.name === carrier ? 'bg-blue-900/30' : 'hover:bg-gray-800/50'}`}>
                      <td className="px-3 py-2 text-right text-gray-500">{t.rank ?? '—'}</td>
                      <td className="px-3 py-2 text-right text-gray-300">{t.grade}</td>
                      <td className="px-3 py-2 text-gray-200">{t.name}{!t.qualified && <span className="text-gray-600 text-xs"> (too few trips)</span>}</td>
                      <td className="px-3 py-2 text-right text-gray-300">{formatNumber(t.trips)}</td>
                      <td className="px-3 py-2 text-right text-gray-400">{formatPercent(t.share_pct)}</td>
                      <td className="px-3 py-2 text-right text-gray-300">{hrs(t.median_transit_hours)}</td>
                      <td className="px-3 py-2 text-right text-gray-300">{idx(t.transit_index)}</td>
                      <td className="px-3 py-2 text-right"><span className={rateTextClass(t.on_time_pct)}>{formatPercent(t.on_time_pct)}</span></td>
                      <td className="px-3 py-2 text-right text-gray-300">{hrs(t.transit_spread_hours)}</td>
                      <td className="px-3 py-2 text-right text-gray-300">{hrs(t.median_dest_detention_hours)}</td>
                      <td className="px-3 py-2 text-right text-gray-300">{t.unusual_per_100_trips?.toFixed(1) ?? '—'}</td>
                      <td className="px-3 py-2 text-right text-gray-300">{formatPercent(t.gps_uptime)}</td>
                      <td className="px-3 py-2 text-right text-white font-medium">{t.score ?? '—'}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </ChartCard>

          {data.routes.variants.length > 0 && (
            <div className="mt-6">
              <ChartCard title="Route choice by transporter"
                explain={`Share of each carrier's trips on each route. "Best route" = share on route ${data.routes.variants[0].id}. Time lost = the carrier's median transit minus route ${data.routes.variants[0].id}'s median (negative = faster).`}>
                <div className="overflow-x-auto">
                  <table className="w-full text-sm">
                    <thead><tr className="border-b border-gray-800 text-xs text-gray-400">
                      <th className="px-3 py-2 text-left">Transporter</th>
                      <th className="px-3 py-2 text-right">Trips</th>
                      <th className="px-3 py-2 text-left">Route mix</th>
                      <th className="px-3 py-2 text-right">On best route</th>
                      <th className="px-3 py-2 text-right">Time lost</th>
                    </tr></thead>
                    <tbody>
                      {data.routes.by_carrier.map(c => (
                        <tr key={c.name} onClick={() => setCarrier(c.name === carrier ? '' : c.name)}
                          className={`border-b border-gray-800/50 cursor-pointer ${c.name === carrier ? 'bg-blue-900/30' : 'hover:bg-gray-800/50'}`}>
                          <td className="px-3 py-2 text-gray-200">{c.name}</td>
                          <td className="px-3 py-2 text-right text-gray-300">{formatNumber(c.trips)}</td>
                          <td className="px-3 py-2 min-w-48">
                            <div className="flex h-3 rounded overflow-hidden bg-gray-800" title={Object.entries(c.shares).map(([k, v]) => `${k}: ${v}%`).join(' · ')}>
                              {data.routes.variants.map((v, i) => c.shares[v.id] ? (
                                <div key={v.id} style={{ width: `${c.shares[v.id]}%`, background: VARIANT_COLORS[i % VARIANT_COLORS.length] }} />
                              ) : null)}
                            </div>
                          </td>
                          <td className="px-3 py-2 text-right"><span className={rateTextClass(c.best_route_pct, 80, 50)}>{formatPercent(c.best_route_pct)}</span></td>
                          <td className={`px-3 py-2 text-right ${(c.time_lost_hours ?? 0) > 0 ? 'text-amber-400' : 'text-emerald-400'}`}>
                            {c.time_lost_hours == null ? '—' : `${c.time_lost_hours > 0 ? '+' : c.time_lost_hours < 0 ? '−' : ''}${hrs(Math.abs(c.time_lost_hours))}`}
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              </ChartCard>
            </div>
          )}
        </>
      )}

      {tab === 'delay' && (
        <div className="grid grid-cols-1 lg:grid-cols-2 gap-6">
          <ChartCard title="Turnaround split by transporter" icon={Gauge}
            actions={<button onClick={() => drill('analytics.avg_plant_vivo_hours')} className="text-xs text-blue-400 hover:text-blue-300 whitespace-nowrap">List plant-time trips</button>}
            explain="Median hours at each stage: plant (gate-in → gate-out), transit (dispatch → arrival), destination detention (arrival → release). Ranked carriers only.">
            <ResponsiveContainer width="100%" height={Math.max(220, 28 * data.transporters.filter(t => t.qualified).length)}>
              <BarChart layout="vertical" margin={{ left: 20 }}
                data={data.transporters.filter(t => t.qualified).map(t => ({
                  name: t.name, plant: t.median_plant_hours ?? 0, transit: t.median_transit_hours ?? 0,
                  detention: t.median_dest_detention_hours ?? 0 }))}>
                <CartesianGrid strokeDasharray="3 3" stroke="#1f2937" />
                <XAxis type="number" stroke="#6b7280" fontSize={11} unit=" h" />
                <YAxis type="category" dataKey="name" stroke="#6b7280" fontSize={10} width={150} />
                <Tooltip contentStyle={{ background: '#111827', border: '1px solid #374151' }} formatter={(v?: number) => `${(v ?? 0).toFixed(1)} h`} />
                <Legend />
                <Bar isAnimationActive={false} dataKey="plant" stackId="a" name="Plant" fill="#8b5cf6" />
                <Bar isAnimationActive={false} dataKey="transit" stackId="a" name="Transit" fill="#3b82f6" />
                <Bar isAnimationActive={false} dataKey="detention" stackId="a" name="Dest. detention" fill="#f59e0b" />
              </BarChart>
            </ResponsiveContainer>
          </ChartCard>

          <ChartCard title="Destination detention by arrival hour" icon={Clock}
            actions={<button onClick={() => drill('analytics.avg_detention_hours')} className="text-xs text-blue-400 hover:text-blue-300 whitespace-nowrap">List detained trips</button>}
            explain={data.detention_by_arrival_hour.length ? 'Median detention for trucks arriving in each hour — shows when the unloading queue builds.'
              : 'No detention reported for this lane in the window (the LOCAL feed does not report it).'}>
            <ResponsiveContainer width="100%" height={260}>
              <BarChart data={data.detention_by_arrival_hour}>
                <CartesianGrid strokeDasharray="3 3" stroke="#1f2937" />
                <XAxis dataKey="hour" stroke="#6b7280" fontSize={11} />
                <YAxis stroke="#6b7280" fontSize={11} unit=" h" />
                <Tooltip contentStyle={{ background: '#111827', border: '1px solid #374151' }}
                  formatter={(v?: number, _n?: unknown, p?: any) => [`${(v ?? 0).toFixed(1)} h (${p?.payload?.trips} trips)`, 'Median']} />
                <Bar isAnimationActive={false} dataKey="median_hours" fill="#f59e0b" />
              </BarChart>
            </ResponsiveContainer>
          </ChartCard>

          <ChartCard title="Delay & detention by transporter" className="lg:col-span-2"
            explain={`Late = transit over the trip's feed baseline. Breach = destination detention over ${data.detention_breach_hours} h.`}>
            <div className="overflow-x-auto">
              <table className="w-full text-sm">
                <thead><tr className="border-b border-gray-800 text-xs text-gray-400">
                  {['Transporter', 'Arrived', 'On time', 'Late trips', 'Avg delay when late', 'Plant time', 'Origin detention', 'Dest. detention', 'Breach rate'].map(h =>
                    <th key={h} className={`px-3 py-2 ${h === 'Transporter' ? 'text-left' : 'text-right'}`}>{h}</th>)}
                </tr></thead>
                <tbody>
                  {data.transporters.map(t => (
                    <tr key={t.name} className={`border-b border-gray-800/50 ${t.name === carrier ? 'bg-blue-900/30' : ''}`}>
                      <td className="px-3 py-2 text-gray-200">{t.name}</td>
                      <td className="px-3 py-2 text-right text-gray-300">{formatNumber(t.valid_trips)}</td>
                      <td className="px-3 py-2 text-right"><span className={rateTextClass(t.on_time_pct)}>{formatPercent(t.on_time_pct)}</span></td>
                      <td className="px-3 py-2 text-right text-gray-300">{formatNumber(t.late_trips)}</td>
                      <td className="px-3 py-2 text-right text-gray-300">{hrs(t.avg_delay_when_late_hours)}</td>
                      <td className="px-3 py-2 text-right text-gray-300">{hrs(t.median_plant_hours)}</td>
                      <td className="px-3 py-2 text-right text-gray-300">{hrs(t.median_origin_fence_hours)}</td>
                      <td className="px-3 py-2 text-right text-gray-300">{hrs(t.median_dest_detention_hours)}</td>
                      <td className="px-3 py-2 text-right text-gray-300">{formatPercent(t.dest_detention_breach_pct)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </ChartCard>
        </div>
      )}

      {tab === 'stops' && (() => {
        const s = sel ?? ov;
        const carrierHours = sel ? data.halts.by_hour_carrier[sel.name] : null;
        const hourData = data.halts.by_hour.map(h => ({
          hour: h.hour, lane: h.minutes_per_trip, ...(carrierHours ? { carrier: carrierHours[h.hour] } : {}) }));
        return (
          <div className="grid grid-cols-1 lg:grid-cols-2 gap-6">
            <div className="lg:col-span-2 grid grid-cols-2 lg:grid-cols-4 gap-4">
              <KPICard label={`Halts per trip${sel ? ` · ${sel.name}` : ''}`} value={s.stops_per_trip?.toFixed(1) ?? '—'} icon={Hash} color="blue"
                info={{ what: 'Standstills of 10 min or more between dispatch and arrival, per arrived trip that has GPS.', formula: 'route halts / trips with stop data' }} />
              <KPICard label="Halts per 100 km" value={s.stops_per_100km?.toFixed(1) ?? '—'} icon={Gauge} color="purple"
                info={{ what: 'Route halts per 100 km of the trip\'s own GPS line-haul distance.' }} />
              <KPICard label="Average halt" value={formatDuration(s.avg_halt_minutes)} icon={Clock} color="amber" />
              <KPICard label="Halted per trip" value={hrs(s.halt_hours_per_trip)} icon={AlertTriangle} color="cyan"
                info={{ what: 'Total route-halt time per trip, from GPS stop events (not the provider\'s stoppage minutes).' }} />
            </div>

            <ChartCard title="Halt mix" explain="Share of route-halt minutes by type — the same taxonomy as the trip page (night rest = 6 h+ starting 20:00–05:59).">
              <ResponsiveContainer width="100%" height={260}>
                <BarChart layout="vertical" data={data.halts.mix} margin={{ left: 20 }}>
                  <CartesianGrid strokeDasharray="3 3" stroke="#1f2937" />
                  <XAxis type="number" stroke="#6b7280" fontSize={11} unit="%" />
                  <YAxis type="category" dataKey="type" stroke="#6b7280" fontSize={11} width={120} />
                  <Tooltip contentStyle={{ background: '#111827', border: '1px solid #374151' }}
                    formatter={(v?: number, _n?: unknown, p?: any) => [`${v ?? 0}% · ${p?.payload?.halts} halts`, 'Share of minutes']} />
                  <Bar isAnimationActive={false} dataKey="share_pct" fill="#8b5cf6" />
                </BarChart>
              </ResponsiveContainer>
            </ChartCard>

            <ChartCard title="When trucks halt" explain={`Halt minutes per trip by hour the halt began${sel ? ` — lane vs ${sel.name}` : ' (pick a transporter above to compare)'}.`}>
              <ResponsiveContainer width="100%" height={260}>
                <BarChart data={hourData}>
                  <CartesianGrid strokeDasharray="3 3" stroke="#1f2937" />
                  <XAxis dataKey="hour" stroke="#6b7280" fontSize={11} />
                  <YAxis stroke="#6b7280" fontSize={11} unit=" m" />
                  <Tooltip contentStyle={{ background: '#111827', border: '1px solid #374151' }} />
                  <Legend />
                  <Bar isAnimationActive={false} dataKey="lane" name="Lane" fill="#3b82f6" />
                  {carrierHours && <Bar isAnimationActive={false} dataKey="carrier" name={sel!.name} fill="#f59e0b" />}
                </BarChart>
              </ResponsiveContainer>
            </ChartCard>

            <ChartCard title="Driving pattern by transporter" className="lg:col-span-2"
              explain={localOnly ? 'The LOCAL feed does not report moving/stopped time; halts above come from GPS stop events instead.'
                : `Provider moving/stopped minutes, only on trips where they add up to the transit time (±30 min); ${ov.driving_excluded} trips excluded.`}>
              <div className="overflow-x-auto">
                <table className="w-full text-sm">
                  <thead><tr className="border-b border-gray-800 text-xs text-gray-400">
                    {['Transporter', 'Driving / trip', 'Stopped / trip', 'Stop ratio', 'Running speed', 'Halts / trip', 'Halts / 100 km', 'Avg halt'].map(h =>
                      <th key={h} className={`px-3 py-2 ${h === 'Transporter' ? 'text-left' : 'text-right'}`}>{h}</th>)}
                  </tr></thead>
                  <tbody>
                    {[{ ...ov, name: 'Lane' }, ...data.transporters].map(t => (
                      <tr key={t.name} className={`border-b border-gray-800/50 ${t.name === 'Lane' ? 'font-medium' : ''} ${t.name === carrier ? 'bg-blue-900/30' : ''}`}>
                        <td className="px-3 py-2 text-gray-200">{t.name}</td>
                        <td className="px-3 py-2 text-right text-gray-300">{hrs(t.driving_hours_per_trip)}</td>
                        <td className="px-3 py-2 text-right text-gray-300">{hrs(t.stoppage_hours_per_trip)}</td>
                        <td className="px-3 py-2 text-right text-gray-300">{formatPercent(t.stop_ratio_pct)}</td>
                        <td className="px-3 py-2 text-right text-gray-300">{formatSpeed(t.running_speed_kmph)}</td>
                        <td className="px-3 py-2 text-right text-gray-300">{t.stops_per_trip?.toFixed(1) ?? '—'}</td>
                        <td className="px-3 py-2 text-right text-gray-300">{t.stops_per_100km?.toFixed(1) ?? '—'}</td>
                        <td className="px-3 py-2 text-right text-gray-300">{formatDuration(t.avg_halt_minutes)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </ChartCard>
          </div>
        );
      })()}

      {tab === 'halts' && (() => {
        const h = data.halts;
        const list = carrier ? h.unusual.filter(u => u.transporter === carrier) : h.unusual;
        return (
          <div className="grid grid-cols-1 gap-6">
            <div className="grid grid-cols-2 lg:grid-cols-4 gap-4">
              <KPICard label="Unusual halts" value={formatNumber(h.unusual_total)} icon={AlertTriangle} color="red" />
              <KPICard label="Per 100 trips" value={ov.unusual_per_100_trips?.toFixed(1) ?? '—'} icon={Hash} color="amber" />
              <KPICard label="Hours per trip" value={hrs(ov.unusual_hours_per_trip)} icon={Clock} color="purple" />
              <KPICard label="At recurring spots" value={h.unusual_total ? `${Math.round(100 * h.unusual_recurring / h.unusual_total)}%` : '—'} icon={Truck} color="cyan"
                info={{ what: 'Unusual halts at a place three or more lane trips also stop (a staging point or yard) — long there, but a different story from a lone stop on an empty road.' }} />
            </div>

            <ChartCard title={`Where${carrier ? ` · ${carrier}` : ''}`}
              explain={`Unusual = between dispatch and arrival, not within 400 m of a named place or ${h.facility_radius_m ?? 3000} m of the origin/destination, at least ${formatDuration(h.unusual_threshold_min)} (P90 of this lane's non-night halts, minimum 1 h), and not a night rest at a spot other lane trips use. Red = lone spot, amber = recurring spot. Click a pin or row.`}>
              {h.unusual_total === 0
                ? <p className="text-sm text-gray-500 py-8 text-center">No unusual halts in this window. On short city lanes most halts fall inside the plants themselves.</p>
                : <HaltMap halts={list} origin={h.origin_point} destination={h.destination_point} selected={haltSel} onSelect={setHaltSel} />}
            </ChartCard>

            {h.unusual_total > 0 && (
              <ChartCard title="Unusual halts — facts" explain={`Longest first${h.unusual.length < h.unusual_total ? `; showing ${h.unusual.length} of ${h.unusual_total}` : ''}.`}>
                <div className="overflow-x-auto max-h-120 overflow-y-auto">
                  <table className="w-full text-sm">
                    <thead className="sticky top-0 bg-gray-900"><tr className="border-b border-gray-800 text-xs text-gray-400">
                      {['Transporter', 'Vehicle', 'Trip', 'Start', 'Duration', 'Type', 'Nearest place', 'Into trip', 'Other trips here'].map(c =>
                        <th key={c} className={`px-3 py-2 ${['Duration', 'Into trip', 'Other trips here'].includes(c) ? 'text-right' : 'text-left'}`}>{c}</th>)}
                    </tr></thead>
                    <tbody>
                      {list.map((u, i) => (
                        <tr key={`${u.trip_id}-${u.start}`} onClick={() => setHaltSel(i)}
                          className={`border-b border-gray-800/50 cursor-pointer ${i === haltSel ? 'bg-blue-900/30' : 'hover:bg-gray-800/50'}`}>
                          <td className="px-3 py-2 text-gray-200">{u.transporter}</td>
                          <td className="px-3 py-2 text-gray-300">{u.vehicle}</td>
                          <td className="px-3 py-2 text-gray-400">{u.trip_id}</td>
                          <td className="px-3 py-2 text-gray-400">{u.start}</td>
                          <td className="px-3 py-2 text-right text-gray-200">{formatDuration(u.minutes)}</td>
                          <td className="px-3 py-2 text-gray-300">{u.halt_type}</td>
                          <td className="px-3 py-2 text-gray-300">{u.near_km != null ? `${u.near_km} km from ` : ''}{u.near ?? '—'}</td>
                          <td className="px-3 py-2 text-right text-gray-300">{u.progress_pct != null ? `${u.progress_pct}%` : '—'}</td>
                          <td className="px-3 py-2 text-right"><span style={{ color: u.recurring ? HALT_COLORS[1] : HALT_COLORS[0] }}>{u.other_trips_here}</span></td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              </ChartCard>
            )}

            <ChartCard title="Unusual halts by transporter" explain="Index = the carrier's rate ÷ the lane rate; above 1.5 is flagged.">
              <table className="w-full text-sm">
                <thead><tr className="border-b border-gray-800 text-xs text-gray-400">
                  {['Transporter', 'Trips with GPS', 'Unusual halts', 'Per 100 trips', 'Hours per trip', 'Index'].map(c =>
                    <th key={c} className={`px-3 py-2 ${c === 'Transporter' ? 'text-left' : 'text-right'}`}>{c}</th>)}
                </tr></thead>
                <tbody>
                  {[...data.transporters].sort((a, b) => (b.unusual_per_100_trips ?? -1) - (a.unusual_per_100_trips ?? -1)).map(t => (
                    <tr key={t.name} onClick={() => setCarrier(t.name === carrier ? '' : t.name)}
                      className={`border-b border-gray-800/50 cursor-pointer ${t.name === carrier ? 'bg-blue-900/30' : 'hover:bg-gray-800/50'}`}>
                      <td className="px-3 py-2 text-gray-200">{t.name}</td>
                      <td className="px-3 py-2 text-right text-gray-300">{formatNumber(t.halt_trips)}</td>
                      <td className="px-3 py-2 text-right text-gray-300">{formatNumber(t.unusual_halts)}</td>
                      <td className="px-3 py-2 text-right text-gray-300">{t.unusual_per_100_trips?.toFixed(1) ?? '—'}</td>
                      <td className="px-3 py-2 text-right text-gray-300">{hrs(t.unusual_hours_per_trip)}</td>
                      <td className={`px-3 py-2 text-right ${(t.unusual_index ?? 0) > 1.5 ? 'text-red-400 font-medium' : 'text-gray-300'}`}>{idx(t.unusual_index)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </ChartCard>
          </div>
        );
      })()}

      {tab === 'planning' && (() => {
        const p = data.planning;
        const r = parseFloat(rate);
        const money = (h: number | null) => (h == null || !(r > 0) ? '—'
          : `₹${Math.round(h * r).toLocaleString('en-IN')}`);
        return (
          <div className="grid grid-cols-1 gap-6">
            <ChartCard title="Promised transit time" icon={Target}
              explain={`What to commit to on this lane, per feed, from the 90 days before the window. Each level shows the share of this window's trips that would have met it. Suggested = P85 rounded up (whole hours from 6 h, half hours below). A baseline, not a contracted STD.`}>
              <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
                {p.promise.map(x => (
                  <div key={x.scope} className="bg-gray-800/60 rounded-lg px-4 py-3">
                    <p className="text-xs text-gray-400">{x.scope} · {formatNumber(x.history_trips)} trips of history · {x.confidence} confidence</p>
                    <p className="text-2xl font-semibold text-white mt-1">{hrs(x.suggested_hours)}
                      <span className="text-sm font-normal text-gray-400"> suggested · met by {formatPercent(x.suggested_hit_pct)} of {formatNumber(x.window_trips)} trips in the window</span></p>
                    <table className="w-full text-xs mt-3">
                      <thead><tr className="text-gray-500"><th className="text-left py-1">Level</th><th className="text-right">Hours</th><th className="text-right">Met in window</th></tr></thead>
                      <tbody>
                        {x.levels.map(l => (
                          <tr key={l.pctl} className="border-t border-gray-700/50">
                            <td className="py-1 text-gray-300">P{Math.round(l.pctl * 100)}</td>
                            <td className="text-right text-gray-200">{hrs(l.hours)}</td>
                            <td className="text-right"><span className={rateTextClass(l.hit_pct, 85, 70)}>{formatPercent(l.hit_pct)}</span></td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                ))}
                {p.promise.length === 0 && <p className="text-sm text-gray-500">No history before this window to base a promise on.</p>}
              </div>
            </ChartCard>

            <ChartCard title="Best dispatch hour" icon={Clock}
              explain={`Arrived trips by the hour they left. Hours with fewer than ${p.dispatch_min_trips} trips are left out. Best = lowest median transit index (transit ÷ the feed baseline).`}
              actions={p.best_dispatch_hour != null ? <span className="text-sm text-emerald-400 whitespace-nowrap">Best: {String(p.best_dispatch_hour).padStart(2, '0')}:00</span> : undefined}>
              <ResponsiveContainer width="100%" height={260}>
                <BarChart data={p.dispatch_by_hour}>
                  <CartesianGrid strokeDasharray="3 3" stroke="#1f2937" />
                  <XAxis dataKey="hour" stroke="#6b7280" fontSize={11} />
                  <YAxis yAxisId="t" stroke="#6b7280" fontSize={11} unit=" h" />
                  <YAxis yAxisId="o" orientation="right" stroke="#6b7280" fontSize={11} unit="%" domain={[0, 100]} />
                  <Tooltip contentStyle={{ background: '#111827', border: '1px solid #374151' }} />
                  <Legend />
                  <Bar isAnimationActive={false} yAxisId="t" dataKey="median_transit_hours" name="Median transit (h)" fill="#3b82f6" />
                  <Bar isAnimationActive={false} yAxisId="o" dataKey="on_time_pct" name="On time (%)" fill="#22c55e" />
                </BarChart>
              </ResponsiveContainer>
            </ChartCard>

            <ChartCard title="Detention cost"
              explain={`Destination detention over the ${p.detention_free_hours} h free allowance, per transporter. Enter your rate per truck-hour to see the cost (remembered in this browser only).`}
              actions={
                <label className="flex items-center gap-2 text-xs text-gray-400 whitespace-nowrap">₹ per hour
                  <input type="number" min={0} className={`${input} w-24`} value={rate} placeholder="rate"
                    onChange={e => { setRate(e.target.value); try { localStorage.setItem('routeDetentionRate', e.target.value); } catch { /* private mode */ } }} />
                </label>}>
              {p.detention_by_carrier.length === 0
                ? <p className="text-sm text-gray-500 py-4">No destination detention reported in this window{localOnly ? ' (the LOCAL feed does not report it)' : ''}.</p>
                : (
                  <table className="w-full text-sm">
                    <thead><tr className="border-b border-gray-800 text-xs text-gray-400">
                      {['Transporter', 'Trips', 'Detained beyond free time', 'Chargeable hours', 'Cost'].map(c =>
                        <th key={c} className={`px-3 py-2 ${c === 'Transporter' ? 'text-left' : 'text-right'}`}>{c}</th>)}
                    </tr></thead>
                    <tbody>
                      <tr className="border-b border-gray-800/50 font-medium">
                        <td className="px-3 py-2 text-gray-200">Lane</td><td /><td />
                        <td className="px-3 py-2 text-right text-gray-200">{p.detention_chargeable_hours?.toFixed(1) ?? '—'}</td>
                        <td className="px-3 py-2 text-right text-white">{money(p.detention_chargeable_hours)}</td>
                      </tr>
                      {p.detention_by_carrier.map(c => (
                        <tr key={c.name} className={`border-b border-gray-800/50 ${c.name === carrier ? 'bg-blue-900/30' : ''}`}>
                          <td className="px-3 py-2 text-gray-200">{c.name}</td>
                          <td className="px-3 py-2 text-right text-gray-300">{formatNumber(c.trips)}</td>
                          <td className="px-3 py-2 text-right text-gray-300">{formatNumber(c.detained_trips)}</td>
                          <td className="px-3 py-2 text-right text-gray-300">{c.chargeable_hours?.toFixed(1) ?? '—'}</td>
                          <td className="px-3 py-2 text-right text-gray-200">{money(c.chargeable_hours)}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                )}
            </ChartCard>
          </div>
        );
      })()}

      {tab === 'trends' && (() => {
        const lane = data.planning.weekly;
        const mine = sel ? data.planning.weekly_by_carrier[sel.name] ?? [] : [];
        const byWeek = lane.map(w => {
          const c = mine.find(m => m.week === w.week);
          return { ...w, ...(c ? { c_median: c.median_transit_hours, c_ontime: c.on_time_pct,
                                   c_det: c.median_dest_detention_hours, c_unusual: c.unusual_per_100_trips } : {}) };
        });
        const chart = (title: string, laneKey: string, carrierKey: string, unit: string) => (
          <ChartCard title={title}>
            <ResponsiveContainer width="100%" height={220}>
              <LineChart data={byWeek}>
                <CartesianGrid strokeDasharray="3 3" stroke="#1f2937" />
                <XAxis dataKey="week" stroke="#6b7280" fontSize={10} />
                <YAxis stroke="#6b7280" fontSize={11} unit={unit} />
                <Tooltip contentStyle={{ background: '#111827', border: '1px solid #374151' }} />
                <Legend />
                <Line isAnimationActive={false} dataKey={laneKey} name="Lane" stroke="#3b82f6" strokeWidth={2} />
                {sel && <Line isAnimationActive={false} dataKey={carrierKey} name={sel.name} stroke="#f59e0b" strokeWidth={2} />}
              </LineChart>
            </ResponsiveContainer>
          </ChartCard>
        );
        return (
          <div className="grid grid-cols-1 lg:grid-cols-2 gap-6">
            <p className="lg:col-span-2 text-xs text-gray-500">
              Week by week (weeks start Monday) in the window{sel ? `, lane vs ${sel.name}` : '. Pick a transporter above to compare'}. Weeks at the window's edges can be partial, and a week with no trips (a data gap) shows as a break in the lines — check the trip counts.
            </p>
            {chart('Median transit', 'median_transit_hours', 'c_median', ' h')}
            {chart('On time vs baseline', 'on_time_pct', 'c_ontime', '%')}
            {chart('Median destination detention', 'median_dest_detention_hours', 'c_det', ' h')}
            {chart('Unusual halts per 100 trips', 'unusual_per_100_trips', 'c_unusual', '')}
            <ChartCard title="Trips per week" className="lg:col-span-2">
              <ResponsiveContainer width="100%" height={180}>
                <BarChart data={lane}>
                  <CartesianGrid strokeDasharray="3 3" stroke="#1f2937" />
                  <XAxis dataKey="week" stroke="#6b7280" fontSize={10} />
                  <YAxis stroke="#6b7280" fontSize={11} />
                  <Tooltip contentStyle={{ background: '#111827', border: '1px solid #374151' }} />
                  <Bar isAnimationActive={false} dataKey="trips" name="Trips" fill="#8b5cf6" />
                </BarChart>
              </ResponsiveContainer>
            </ChartCard>
          </div>
        );
      })()}
    </PageContainer>
  );
}
