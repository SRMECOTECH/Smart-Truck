import { useState } from 'react';
import { useParams, useNavigate, useSearchParams } from 'react-router-dom';
import { ArrowLeft, Clock, Target, Hash, AlertTriangle, Truck, Gauge, Trophy, ThumbsDown, Satellite } from 'lucide-react';
import { Bar, BarChart, CartesianGrid, Legend, Line, LineChart, ResponsiveContainer, Tooltip, XAxis, YAxis } from 'recharts';
import PageContainer from '../components/layout/PageContainer';
import KPICard from '../components/ui/KPICard';
import Badge from '../components/ui/Badge';
import HeatmapGrid from '../components/charts/HeatmapGrid';
import ChartCard from '../components/ui/ChartCard';
import Spinner from '../components/ui/Spinner';
import HaltMap, { esc } from '../components/routes/HaltMap';
import RouteMap, { VARIANT_COLORS } from '../components/routes/RouteMap';
import LaneLedger, { type LedgerView } from '../components/routes/LaneLedger';
import EvidenceDrawer, { shiftTime, type EvidenceRequest } from '../components/routes/EvidenceDrawer';
import { useApi } from '../hooks/useApi';
import { useKpiDrill } from '../hooks/useKpiDrill';
import { getLane } from '../services/routes';
import { formatNumber, formatPercent, formatDuration, formatDistance, formatSpeed, rateKpiColor, rateTextClass } from '../lib/formatters';
import type { GpsDarkEvent, LaneAnalysis, LaneStats, SuspiciousStop, UnusualHalt } from '../types/route';

type Tab = 'overview' | 'transporters' | 'delay' | 'stops' | 'halts' | 'suspicious' | 'planning' | 'trends';
const TABS: { key: Tab; label: string }[] = [
  { key: 'overview', label: 'Overview' },
  { key: 'transporters', label: 'Transporters' },
  { key: 'delay', label: 'Delay & Detention' },
  { key: 'stops', label: 'Stops & Driving' },
  { key: 'halts', label: 'Long halts' },
  { key: 'suspicious', label: 'Suspicious stops' },
  { key: 'planning', label: 'Planning' },
  { key: 'trends', label: 'Trends' },
];

const METRIC_LABEL: Record<string, string> = {
  transit_index: 'speed', on_time_pct: 'on time', transit_index_spread: 'steadiness (how much worse a bad trip is)',
  median_dest_detention_hours: 'waiting time to unload', gps_uptime: 'GPS working',
  unusual_per_100_trips: 'unusual halts',
};
// "Check the numbers" views over the trip record (/routes/lane/trips). Each lists
// the exact rows and upstream fields a KPI is built from.
// ---- proof requests: what the system stored + the raw GPS window around it ----
const proofSuspicious = (x: SuspiciousStop): EvidenceRequest => ({
  title: `suspicious stop · ${x.vehicle} · ${x.start}`,
  why: `Stopped ${Math.round(x.minutes)} min at a spot where ${x.trips_passing} trips drive past but only ${x.stop_vehicles} vehicle(s) have ever stopped, ${x.nearest_utility_km ?? '?'} km from the nearest named fuel/food/parking point (${x.nearest_utility ?? '—'}).`
    + (x.gps_dark_nearby ? ' The GPS also went dark nearby on this trip.' : '')
    + (x.met_vehicles.length ? ` Another truck was there at the same time: ${x.met_vehicles.map(m => `${m.vehicle}${m.convoy ? ` (convoy, ${m.together}× together)` : ''}`).join(', ')}.` : ''),
  facts: [
    { label: 'Stop started', value: x.start }, { label: 'Stop ended', value: x.end },
    { label: 'Stopped for', value: `${Math.round(x.minutes)} min` }, { label: 'Into the trip', value: x.progress_pct != null ? `${x.progress_pct}%` : null },
    { label: 'GPS points in the stop', value: x.gps_points }, { label: 'Points within', value: x.spread_m != null ? `${x.spread_m} m of each other` : null },
    { label: 'Longest silence inside', value: x.longest_silence_min != null ? `${x.longest_silence_min} min` : null },
    { label: 'Feed’s nearest place', value: x.feed_place ? `${x.feed_place} (${x.feed_place_m ?? '?'} m)` : null },
    { label: 'Trips driving past', value: x.trips_passing }, { label: 'Vehicles ever stopped here', value: x.stop_vehicles },
    ...x.met_vehicles.map(m => ({ label: `Other truck ${m.vehicle}`, value: `trip ${m.trip_id}, stopped ${m.start} → ${m.end}` })),
  ],
  tripId: x.trip_id, from: shiftTime(x.start, -30), to: shiftTime(x.end ?? x.start, 30),
  marks: [{ lat: x.lat, lng: x.lng, label: 'Suspicious stop', color: '#ef4444' },
          ...x.met_vehicles.map(m => ({ lat: m.lat, lng: m.lng, label: `Other truck ${m.vehicle}`, color: '#f59e0b' }))],
});
const proofLongHalt = (u: UnusualHalt): EvidenceRequest => ({
  title: `long halt · ${u.vehicle} · ${u.start}`,
  why: `Stopped ${Math.round(u.minutes)} min on the way, not at a known place — long for this route.`,
  facts: [{ label: 'Stop started', value: u.start }, { label: 'Stop ended', value: u.end },
          { label: 'Stopped for', value: `${Math.round(u.minutes)} min` }, { label: 'Type', value: u.halt_type },
          { label: 'Nearest named place', value: u.near ? `${u.near} (${u.near_km ?? '?'} km)` : null },
          { label: 'Into the trip', value: u.progress_pct != null ? `${u.progress_pct}%` : null },
          { label: 'Other trips stopped here', value: u.other_trips_here }],
  tripId: u.trip_id, from: shiftTime(u.start, -30), to: shiftTime(u.end, 30),
  marks: [{ lat: u.lat, lng: u.lng, label: 'Long halt', color: '#f59e0b' }],
});
const DARK_LABEL: Record<string, string> = {
  moving_blackout: 'Vanished while moving', parked_outage: 'Silent too long while parked' };
const proofDark = (e: GpsDarkEvent): EvidenceRequest => ({
  title: `GPS went dark · ${e.vehicle} · ${e.from}`,
  why: e.kind === 'moving_blackout'
    ? `The device sent nothing for ${Math.round(e.minutes)} min and the truck reappeared ${e.jump_km} km away — it drove about ${e.implied_kmph ?? '?'} km/h without reporting.`
    : `The truck was parked and the device sent nothing for ${Math.round(e.minutes)} min, longer than twice its own normal check-in (${e.device_interval_min ?? 'unknown'} min).`,
  facts: [{ label: 'What happened', value: DARK_LABEL[e.kind] ?? e.kind },
          { label: 'Where', value: e.where === 'En route' ? 'On the road' : `${e.where} (${e.end_km ?? '?'} km away)` },
          { label: 'Counted against the transporter', value: e.counted ? 'yes' : 'no — parked at the plant/destination end' },
          { label: 'Last GPS point before', value: e.from }, { label: 'First GPS point after', value: e.to },
          { label: 'Silent for', value: `${Math.round(e.minutes)} min` }, { label: 'Distance between them', value: `${e.jump_km} km` },
          { label: 'Moving when it went silent', value: e.moving_before ? 'yes' : 'no' },
          { label: 'GPS device', value: e.device },
          { label: 'Device’s normal parked check-in', value: e.device_interval_min != null ? `every ${e.device_interval_min} min` : 'unknown' }],
  tripId: e.trip_id, from: shiftTime(e.from, -20), to: shiftTime(e.to, 20),
  marks: [{ lat: e.lat, lng: e.lng, label: 'Last point before', color: '#ef4444' },
          ...(e.jump_km > 0.05 ? [{ lat: e.lat_to, lng: e.lng_to, label: 'First point after', color: '#22c55e' }] : [])],
});
const PROMISE_LABEL: Record<number, string> = { 50: 'half of trips meet', 75: '3 in 4 trips meet', 85: '85 in 100 trips meet', 90: '9 in 10 trips meet' };
const BASE_COLS = ['trip_id', 'transporter', 'vehicle', 'feed'];
const LEDGER_VIEWS: Record<string, LedgerView> = {
  trips: { title: 'Trips that reached', explain: 'Every trip dispatched in the period. "Trips that reached" counts the rows with an arrival time.',
           columns: [...BASE_COLS, 'dispatched', 'arrived', 'close_reason'] },
  transit: { title: 'Journey time', explain: 'Trips that reached. Journey time is the TMS transit minutes; the next column recomputes arrival − dispatch so you can see they match.',
             columns: [...BASE_COLS, 'dispatched', 'arrived', 'transit_hours', 'clock_hours', 'route', 'gps_km'],
             filter: r => r.transit_hours !== null },
  ontime: { title: 'Trips on time', explain: 'Trips that reached, with the usual journey time for their feed and whether they beat it.',
            columns: [...BASE_COLS, 'dispatched', 'arrived', 'transit_hours', 'baseline_hours', 'on_time', 'late_by_hours'],
            filter: r => r.on_time !== null },
  late: { title: 'How late, when late', explain: 'Only the trips that took longer than the usual journey time, and by how much.',
          columns: [...BASE_COLS, 'dispatched', 'arrived', 'transit_hours', 'baseline_hours', 'late_by_hours', 'route_halt_hours', 'unusual_halts'],
          filter: r => r.on_time === false },
  carriers: { title: 'Top transporters', explain: 'Trips that reached and have GPS stop data. Journey time = route halt time + time moving, trip by trip; carrier averages are taken over these rows.',
              columns: [...BASE_COLS, 'dispatched', 'transit_hours', 'route_halts', 'route_halt_hours', 'unusual_halts', 'route', 'gps_km', 'on_time'],
              filter: r => r.transit_hours !== null && r.route_halts !== null },
  detention: { title: 'Detention', explain: 'Plant time (gate-in → dispatch), time held after dispatch near the plant, and time waiting at the destination (arrival → release).',
               columns: [...BASE_COLS, 'booked', 'dispatched', 'plant_hours', 'origin_detention_hours', 'arrived', 'released', 'dest_detention_hours'] },
  halts: { title: 'Halts', explain: 'Route halts are GPS standstills of 10 min or more between dispatch and arrival.',
           columns: [...BASE_COLS, 'dispatched', 'arrived', 'route_halts', 'route_halt_hours', 'unusual_halts', 'provider_moving_hours', 'provider_stopped_hours'],
           filter: r => r.route_halts !== null },
};
const HALT_COLORS =['#ef4444', '#f59e0b', '#8b5cf6', '#3b82f6', '#06b6d4', '#10b981', '#6b7280'];
const hrs = (h: number | null | undefined) => formatDuration(h == null ? null : h * 60);
const idx = (v: number | null | undefined) => (v == null ? '—' : `${v.toFixed(1)}× route avg`);
const vsUsual = (v: number | null | undefined) => (v == null ? '—' : `${Math.round(v * 100)}% of usual`);
const longer = (v: number | null | undefined) => (v == null ? '—' : `${v.toFixed(1)}× longer`);
const input = 'px-2 py-1 bg-gray-800 border border-gray-700 rounded-lg text-xs text-white focus:outline-none focus:border-blue-500/50';

// Lane-vs-transporter comparison rows. `n` names the coverage count shown beside
// a metric whose source is partial (plant time ~51%, fence detention ~1%).
const COMPARE: { label: string; get: (s: LaneStats) => string; n?: (s: LaneStats) => number }[] = [
  { label: 'Arrived trips', get: s => formatNumber(s.valid_trips) },
  { label: 'Typical journey time', get: s => hrs(s.median_transit_hours) },
  { label: 'Slow-trip time (1 trip in 10 takes longer)', get: s => hrs(s.p90_transit_hours) },
  { label: 'On time vs baseline', get: s => formatPercent(s.on_time_pct), n: s => s.graded_trips },
  { label: 'Avg delay when late', get: s => hrs(s.avg_delay_when_late_hours), n: s => s.late_trips },
  { label: 'Typical time inside the loading plant', get: s => hrs(s.median_plant_hours), n: s => s.plant_n },
  { label: 'Typical time held near the plant after dispatch', get: s => hrs(s.median_origin_fence_hours), n: s => s.origin_fence_n },
  { label: 'Typical waiting time to unload', get: s => hrs(s.median_dest_detention_hours), n: s => s.dest_detention_n },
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
  const [carrier, setCarrier] = useState('');
  const [haltSel, setHaltSel] = useState<number | null>(null);
  const [susSel, setSusSel] = useState<number | null>(null);
  const [routeSel, setRouteSel] = useState<string | null>(null);
  const [ledger, setLedger] = useState<LedgerView | null>(null);
  const [proof, setProof] = useState<EvidenceRequest | null>(null);
  // Detention rate per truck-hour, typed by the user. No rate exists in the
  // data, so nothing is assumed; remembered in this browser only.
  const [rate, setRate] = useState(() => { try { return localStorage.getItem('routeDetentionRate') ?? ''; } catch { return ''; } });

  const { data, loading, error } = useApi<LaneAnalysis>(
    // the feed (Zonal / Local) comes from the app-wide filter bar
    () => getLane({ origin: o, destination: d, date_from: from, date_to: to }),
    [o, d, from, to]
  );
  // Drills reuse the TTA analytics catalog, narrowed to this lane and the window
  // the backend actually used, so the drawer lists exactly the trips counted here.
  const drill = useKpiDrill(data ? {
    origins: data.lane.origin, destinations: data.lane.destination,
    date_from: data.window.date_from, date_to: data.window.date_to,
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
            <KPICard label="Trips that reached" value={`${formatNumber(ov.valid_trips)} / ${formatNumber(ov.trips)}`} icon={Hash} color="blue"
              info={{ what: 'How many trucks dispatched in this period actually reached the destination. The gap is trips closed without an arrival (cancelled, re-booked, or closed by GRN).',
                      formula: 'trips with an arrival time ÷ all trips dispatched in the period',
                      assumptions: 'A trip counts as reached only when TMS recorded an arrival time.',
                      source: 'tta_trips.dt_trip_start, dt_trip_ata, s_close_reason' }}
              drillLabel="Check the numbers" onDrill={() => setLedger(LEDGER_VIEWS.trips)} />
            <KPICard label="Typical journey time" value={hrs(ov.median_transit_hours)} icon={Clock} color="purple"
              info={{ what: 'How long a normal trip takes from dispatch to arrival on this lane — half the trips are quicker, half slower.',
                      formula: 'line up the journey times of all trips that reached, take the one in the middle',
                      assumptions: 'Uses the TMS transit minutes; these match arrival − dispatch exactly (checked trip by trip).',
                      source: 'tta_trip_metrics.i_transit_time_min' }}
              drillLabel="Check the numbers" onDrill={() => setLedger(LEDGER_VIEWS.transit)} />
            <KPICard label="Trips on time" value={formatPercent(ov.on_time_pct)} icon={Target} color={rateKpiColor(ov.on_time_pct)}
              info={{ what: "Share of trips that arrived within this lane's usual time. A drop means the lane got slower than its own history.",
                      formula: 'trips that arrived within the usual journey time ÷ trips that reached',
                      assumptions: `Usual journey time = the time 85 of every 100 trips managed in the ${data.baseline_days ?? 30} days before this period, per feed. It is the lane's own history, not a contracted standard — no STD exists in the data. The TMS ETA is not used: it is a padded placeholder.`,
                      source: 'tta_trip_metrics.i_transit_time_min (the usual time comes from the same field)' }}
              drillLabel="Check the numbers" onDrill={() => setLedger(LEDGER_VIEWS.ontime)} />
            <KPICard label="How late, when late" value={hrs(ov.avg_delay_when_late_hours)} icon={AlertTriangle} color="amber"
              info={{ what: 'When a trip takes longer than the usual journey time, by how much on average. Many slightly-late trips and a few very-late ones look the same in "Trips on time" — this tells them apart.',
                      formula: 'average of (journey time − usual journey time), over late trips only',
                      assumptions: 'Same usual journey time as "Trips on time".',
                      source: 'tta_trip_metrics.i_transit_time_min' }}
              drillLabel="Check the numbers" onDrill={() => setLedger(LEDGER_VIEWS.late)} />
          </div>

          {(() => {
            const t = data.top_transporters;
            return (
              <div className="mb-6">
                <ChartCard title="Top transporters on this route" icon={Truck}
                  explain={`The carriers moving most of this lane's trips, and why each is faster or slower than the lane. Every trip's journey time splits into time halted (GPS stops of 10 min or more) and time on the move, so a carrier's gap to the lane splits the same way. Lane average: ${hrs(t.lane_avg_transit_hours)} = ${hrs(t.lane_avg_halt_hours)} halted + ${hrs(t.lane_avg_moving_hours)} moving, over ${formatNumber(t.measured_trips)} trips with GPS stop data. Differences under ${hrs(t.par_hours)} count as on par.`}
                  actions={<button onClick={() => setLedger(LEDGER_VIEWS.carriers)} className="text-xs text-blue-400 hover:text-blue-300 whitespace-nowrap">Check the numbers</button>}>
                  {t.top.length === 0
                    ? <p className="text-sm text-gray-500 py-4">No carrier has 5 or more trips with GPS stop data in this period.</p>
                    : (
                      <div className="space-y-2">
                        {t.top.map(c => {
                          const slow = (c.gap_hours ?? 0) > 0 && !c.headline.startsWith('On par');
                          const fast = (c.gap_hours ?? 0) < 0 && !c.headline.startsWith('On par');
                          return (
                            <div key={c.name} onClick={() => setCarrier(c.name === carrier ? '' : c.name)}
                              className={`grid grid-cols-12 gap-3 items-center rounded-lg px-3 py-2.5 cursor-pointer border ${c.name === carrier ? 'border-blue-500/50 bg-blue-900/20' : 'border-gray-800 hover:bg-gray-800/40'}`}>
                              <div className="col-span-12 md:col-span-3">
                                <p className="text-sm text-gray-100 font-medium">{c.name}</p>
                                <p className="text-xs text-gray-500">{formatPercent(c.share_pct)} of trips · {formatNumber(c.trips)} trips{c.grade ? ` · grade ${c.grade}` : ''}</p>
                              </div>
                              <div className="col-span-6 md:col-span-2 text-right">
                                <p className="text-xs text-gray-500">On time</p>
                                <p className={`text-sm ${rateTextClass(c.on_time_pct)}`}>{formatPercent(c.on_time_pct)}</p>
                              </div>
                              <div className="col-span-6 md:col-span-2 text-right">
                                <p className="text-xs text-gray-500">Avg journey</p>
                                <p className="text-sm text-gray-200">{hrs(c.avg_transit_hours)}</p>
                              </div>
                              <div className="col-span-12 md:col-span-5">
                                <p className={`text-sm ${slow ? 'text-amber-400' : fast ? 'text-emerald-400' : 'text-gray-300'}`}>{c.headline}</p>
                                {c.reasons.length > 0 && <p className="text-xs text-gray-400">{c.reasons.join(' · ')}</p>}
                              </div>
                            </div>
                          );
                        })}
                      </div>
                    )}
                </ChartCard>
              </div>
            );
          })()}

          {data.delay_drivers.length > 0 && (
            <div className="mb-6">
              <ChartCard title="What goes with slow trips on this lane"
                explain="Which things tend to go together with slow trips on this route, from this period's trips. The longer the bar, the stronger the link; bars to the right mean 'more of this, slower trip'. It shows what happens together, not proof of cause — use it to decide where to look first.">
                <div className="space-y-2">
                  {data.delay_drivers.map(d => (
                    <div key={d.factor} className="grid grid-cols-12 gap-3 items-center">
                      <p className="col-span-12 md:col-span-3 text-sm text-gray-200">{d.label}</p>
                      <div className="col-span-8 md:col-span-4 h-2.5 bg-gray-800 rounded relative">
                        <div className="absolute top-0 h-2.5 rounded" style={{
                          left: (d.rho ?? 0) >= 0 ? '50%' : `${50 + 50 * (d.rho ?? 0)}%`, width: `${50 * Math.abs(d.rho ?? 0)}%`,
                          background: d.strength === 'strong' ? '#ef4444' : d.strength === 'moderate' ? '#f59e0b' : '#6b7280' }} />
                        <div className="absolute -top-0.5 left-1/2 w-px h-3.5 bg-gray-600" />
                      </div>
                      <p className="col-span-4 md:col-span-1 text-right text-xs text-gray-400 capitalize">{d.strength === 'no' ? 'none' : d.strength}</p>
                      <p className="col-span-12 md:col-span-4 text-xs text-gray-400">{d.reading} · {formatNumber(d.trips)} trips</p>
                    </div>
                  ))}
                </div>
              </ChartCard>
            </div>
          )}

          {(() => {
            const r = data.routes;
            const best = r.variants[0];
            return (
              <div className="mb-6">
                <ChartCard title="Best route"
                  explain={`Trips grouped by the named places they passed en route (between ${r.rules.enroute[0] * 100}% and ${r.rules.enroute[1] * 100}% of the trip, so the plant gate doesn't count). Best route = the one that is quickest, shortest and most dependable together (speed counts ${r.rules.weights.speed * 100}%, distance ${r.rules.weights.km * 100}%, dependability ${r.rules.weights.reliability * 100}%) — the lowest score wins,  Routes need ${r.rules.min_trips}+ arrived trips. Based on ${formatNumber(r.complete_trips)} complete GPS trails${r.incomplete_trips ? `; ${formatNumber(r.incomplete_trips)} partial trails left out` : ''}.`}>
                  {best ? (
                    <>
                      <p className="text-sm text-emerald-300 bg-emerald-950/40 border border-emerald-900/50 rounded-lg px-4 py-3 mb-4 leading-relaxed">
                        <span className="font-semibold">Route {best.id}:</span> {best.summary}
                      </p>
                      <RouteMap variants={r.variants} origin={data.halts.origin_point} destination={data.halts.destination_point} highlight={routeSel} />
                      <div className="overflow-x-auto mt-4">
                        <table className="w-full text-sm">
                          <thead><tr className="border-b border-gray-800 text-xs text-gray-400">
                            {['Route', 'Via', 'Trips', 'Share', 'Typical journey', 'Typical distance', 'Bad trips take', 'Score'].map(c =>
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
                                <td className="px-3 py-2 text-right text-gray-300">{longer(v.reliability)}</td>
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

          <ChartCard title="Usual journey time on this route" explain={`In the ${data.baseline_days ?? 30} days before this period, 85 of every 100 trips arrived within this time. A trip is 'on time' if it beats it. Worked out separately for each feed (ZONAL / LOCAL).`}>
            <div className="flex gap-4 flex-wrap">
              {Object.entries(data.baselines).map(([k, b]) => (
                <div key={k} className="bg-gray-800/60 rounded-lg px-4 py-3 min-w-56">
                  <p className="text-xs text-gray-400">{k}</p>
                  <p className="text-xl font-semibold text-white">{b.baseline_hours == null ? 'No baseline' : hrs(b.baseline_hours)}</p>
                  <p className="text-xs text-gray-500">
                    {b.confidence === 'none' ? `only ${b.trips} trips before ${b.grade_from} — not enough (needs 10)`
                      : `from ${formatNumber(b.trips)} trips, ${b.baseline_from} to ${b.grade_from}${b.confidence === 'low' ? ' — few trips, treat with care' : ''}`}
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
                  {['#', 'Driver', 'Transporter', 'Trips', 'Typical journey', 'On time'].map(c =>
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
                      <td className="px-3 py-2 text-right text-gray-300">{t.transit_hours != null ? hrs(t.transit_hours)
                        : (t.arrived ?? false) ? <span title="Arrived, but the feed sent no usable transit time (0 = force-closed)">—</span> : 'not arrived'}</td>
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
            <KPICard label="Best transporter on this route" value={data.best || '—'} icon={Trophy} color="green"
              info={{ what: 'The carrier with the highest overall score on this route in this period — quick, on time, consistent, short unloading waits, few unusual halts, good GPS.',
                      formula: 'Each measure is ranked among this route\'s carriers (0–100), then weighted: speed 30%, on time 20%, consistency 15%, unloading wait 15%, unusual halts 10%, GPS uptime 10%',
                      assumptions: `Only carriers with ${data.rank_min_trips}+ trips that reached are ranked. A measure missing for a carrier counts as middle of the pack.`,
                      source: 'tta_trip_metrics, gps_stop_events' }}
              drillLabel="Check the numbers" onDrill={() => setLedger(LEDGER_VIEWS.carriers)} />
            <KPICard label="Weakest transporter on this route" value={data.worst || '—'} icon={ThumbsDown} color="red"
              info={{ what: 'The ranked carrier with the lowest overall score. See its row below for which measures pull it down.',
                      formula: 'Same score as "Best transporter"; lowest wins this card',
                      source: 'tta_trip_metrics, gps_stop_events' }}
              drillLabel="Check the numbers" onDrill={() => setLedger(LEDGER_VIEWS.carriers)} />
          </div>
          <ChartCard title="Transporter ranking" icon={Truck}
            explain={`Score 0–100: each carrier is compared with the others on this route on ${data.rank_weights.map(w => `${METRIC_LABEL[w.metric] ?? w.metric} (${Math.round(w.weight * 100)}%)`).join(', ')}. 'Time vs usual' = a carrier's typical trip as a share of this route's usual time (90% = 10% quicker), so city and long-haul trips compare fairly. Ranked from ${data.rank_min_trips} arrived trips.`}>
            <div className="overflow-x-auto">
              <table className="w-full text-sm">
                <thead><tr className="border-b border-gray-800 text-xs text-gray-400">
                  {['#', 'Grade', 'Transporter', 'Trips', 'Share', 'Typical journey', 'Time vs usual', 'On time', 'Extra time on a bad trip', 'Wait to unload', 'Long halts per 100 trips', 'GPS working', 'Score'].map(h =>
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
                      <td className="px-3 py-2 text-right text-gray-300">{vsUsual(t.transit_index)}</td>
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

          <div className="mt-6">
            <ChartCard title="GPS compliance by transporter" icon={Satellite}
              explain={`Trips whose GPS tracker worked for at least ${ov.gps_target_pct ?? 90}% of the journey, out of trips with a GPS uptime reading (the provider reports it once a trip has arrived; never on the Local feed). Lowest first.`}>
              <div className="mb-4 flex flex-wrap gap-x-10 gap-y-1 text-sm text-gray-400">
                <span><b className="text-2xl text-white">{formatPercent(ov.gps_compliance_pct)}</b> of trips on this route compliant</span>
                <span><b className="text-2xl text-gray-300">{formatNumber(ov.gps_trips_measured)}</b> trips with a reading · average uptime {formatPercent(ov.gps_uptime)}</span>
              </div>
              {ov.gps_trips_measured === 0 ? <p className="text-sm text-gray-500 py-6 text-center">No trip on this route has a GPS uptime reading in this window.</p> : (
                <div className="overflow-x-auto">
                  <table className="w-full text-sm">
                    <thead><tr className="border-b border-gray-800 text-xs text-gray-400">
                      {['Transporter', 'Trips', 'Trips with a reading', 'GPS compliance', 'Average uptime'].map(h =>
                        <th key={h} className={`px-3 py-2 ${h === 'Transporter' ? 'text-left' : 'text-right'}`}>{h}</th>)}
                    </tr></thead>
                    <tbody>
                      {[...data.transporters].sort((a, b) => (a.gps_compliance_pct ?? 101) - (b.gps_compliance_pct ?? 101)).map(t => (
                        <tr key={t.name} onClick={() => setCarrier(t.name === carrier ? '' : t.name)}
                          className={`border-b border-gray-800/50 cursor-pointer ${t.name === carrier ? 'bg-blue-900/30' : 'hover:bg-gray-800/50'}`}>
                          <td className="px-3 py-2 text-gray-200">{t.name}</td>
                          <td className="px-3 py-2 text-right text-gray-300">{formatNumber(t.trips)}</td>
                          <td className="px-3 py-2 text-right text-gray-300">{formatNumber(t.gps_trips_measured)}</td>
                          <td className={`px-3 py-2 text-right font-medium ${(t.gps_compliance_pct ?? 100) < 90 ? 'text-red-400' : 'text-gray-200'}`}>{formatPercent(t.gps_compliance_pct)}</td>
                          <td className="px-3 py-2 text-right text-gray-300">{formatPercent(t.gps_uptime)}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
            </ChartCard>
          </div>

          {data.routes.variants.length > 0 && (
            <div className="mt-6">
              <ChartCard title="Route choice by transporter"
                explain={`Share of each carrier's trips on each route. "Best route" = share on route ${data.routes.variants[0].id}. Time lost = how much longer the carrier's typical trip takes than a typical trip on route ${data.routes.variants[0].id} (− means faster).`}>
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
            explain="Typical hours at each stage: inside the loading plant (gate-in → dispatch), on the road (dispatch → arrival), waiting to unload (arrival → release). Ranked carriers only.">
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
            explain={data.detention_by_arrival_hour.length ? 'Typical waiting time to unload for trucks arriving in each hour — shows when the queue builds.'
              : 'No detention reported for this lane in the window (the LOCAL feed does not report it).'}>
            <ResponsiveContainer width="100%" height={260}>
              <BarChart data={data.detention_by_arrival_hour}>
                <CartesianGrid strokeDasharray="3 3" stroke="#1f2937" />
                <XAxis dataKey="hour" stroke="#6b7280" fontSize={11} />
                <YAxis stroke="#6b7280" fontSize={11} unit=" h" />
                <Tooltip contentStyle={{ background: '#111827', border: '1px solid #374151' }}
                  formatter={(v?: number, _n?: unknown, p?: any) => [`${(v ?? 0).toFixed(1)} h (${p?.payload?.trips} trips)`, 'Typical wait']} />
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
              <KPICard label={`Stops per trip${sel ? ` · ${sel.name}` : ''}`} value={s.stops_per_trip?.toFixed(1) ?? '—'} icon={Hash} color="blue"
                info={{ what: 'How many times a truck stands still for 10 minutes or more on the way — breaks, waits, night rests, everything.',
                        formula: 'stops between dispatch and arrival ÷ trips that reached and have GPS',
                        assumptions: 'A stop is 3+ GPS pings within 500 m over 10+ minutes; a GPS silence over 15 min splits a stop rather than extending it.',
                        source: 'gps_stop_events' }}
                drillLabel="Check the numbers" onDrill={() => setLedger(LEDGER_VIEWS.halts)} />
              <KPICard label="Stops per 100 km" value={s.stops_per_100km?.toFixed(1) ?? '—'} icon={Gauge} color="purple"
                info={{ what: 'Stops per 100 km driven — fair across long and short trips.',
                        formula: 'stops ÷ GPS trail distance × 100',
                        source: 'gps_stop_events, tta_trip_route.d_km' }} />
              <KPICard label="Typical stop length" value={formatDuration(s.avg_halt_minutes)} icon={Clock} color="amber"
                info={{ what: 'How long an average stop lasts.', formula: 'total stop minutes ÷ number of stops', source: 'gps_stop_events.d_duration_min' }} />
              <KPICard label="Time standing still per trip" value={hrs(s.halt_hours_per_trip)} icon={AlertTriangle} color="cyan"
                info={{ what: 'Total time a truck spends stopped on the way. On every lane checked this is what separates fast and slow trips.',
                        formula: 'sum of stop durations ÷ trips that reached and have GPS',
                        assumptions: 'From GPS stop events, not the TMS stoppage minutes (those reconcile with transit time on only ~75% of trips).',
                        source: 'gps_stop_events' }}
                drillLabel="Check the numbers" onDrill={() => setLedger(LEDGER_VIEWS.halts)} />
            </div>

            <ChartCard title="Halt mix" explain="Share of halt minutes by type, for GPS stops that began between dispatch and arrival. Types use the trip page's length and start-hour rules (night rest = 6 h+ starting 20:00–05:59), but the stops come from the stored stop events and loading/unloading windows are not applied, so counts can differ from a trip's own page.">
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
              <KPICard label="Long unplanned halts" value={formatNumber(h.unusual_total)} icon={AlertTriangle} color="red"
                info={{ what: 'Stops on the way that are long for this route and not at a known place — the waits that eat the schedule. Not a theft signal (see Suspicious stops).',
                        formula: `stops between dispatch and arrival, at least ${formatDuration(h.unusual_threshold_min)} (longer than 90% of this route's stops that are not night rests, min 1 h), more than 400 m from a named place and more than ${h.facility_radius_m ?? 3000} m from the origin and destination (3 km, cut to a quarter of the origin–destination distance on short routes), excluding night rests of up to 10 h at spots 3+ of this route's trips stop at`,
                        source: 'gps_stop_events, tta_trip_route' }}
                drillLabel="Check the numbers" onDrill={() => setLedger(LEDGER_VIEWS.halts)} />
              <KPICard label="Per 100 trips" value={ov.unusual_per_100_trips?.toFixed(1) ?? '—'} icon={Hash} color="amber"
                info={{ what: 'How often a trip has a long unplanned halt.', formula: 'long unplanned halts ÷ trips with GPS × 100', source: 'gps_stop_events' }} />
              <KPICard label="Hours lost per trip" value={hrs(ov.unusual_hours_per_trip)} icon={Clock} color="purple"
                info={{ what: 'Time a trip loses to long unplanned halts, on average.', formula: 'sum of their durations ÷ trips with GPS', source: 'gps_stop_events' }} />
              <KPICard label="At recurring spots" value={h.unusual_total ? `${Math.round(100 * h.unusual_recurring / h.unusual_total)}%` : '—'} icon={Truck} color="cyan"
                info={{ what: 'Unusual halts at a place three or more lane trips also stop (a staging point or yard) — long there, but a different story from a lone stop on an empty road.' }} />
            </div>

            <ChartCard title={`Where${carrier ? ` · ${carrier}` : ''}`}
              explain={`Unusual = between dispatch and arrival, more than 400 m from a named place and more than ${h.facility_radius_m ?? 3000} m from the origin and destination (3 km, cut to a quarter of the origin–destination distance on short routes), at least ${formatDuration(h.unusual_threshold_min)} (longer than 9 in 10 of this route's stops that are not night rests, and at least 1 h), and not a night rest of up to 10 h at a spot 3+ of this route's trips stop at. Red = lone spot, amber = recurring spot. Click a pin or row.`}>
              {h.unusual_total === 0
                ? <p className="text-sm text-gray-500 py-8 text-center">No unusual halts in this window. On short city lanes most halts fall inside the plants themselves.</p>
                : <HaltMap halts={list} origin={h.origin_point} destination={h.destination_point} selected={haltSel} onSelect={setHaltSel} />}
            </ChartCard>

            {h.unusual_total > 0 && (
              <ChartCard title="Unusual halts — facts" explain={`Longest first${h.unusual.length < h.unusual_total ? `; showing ${h.unusual.length} of ${h.unusual_total}` : ''}.`}>
                <div className="overflow-x-auto max-h-120 overflow-y-auto">
                  <table className="w-full text-sm">
                    <thead className="sticky top-0 bg-gray-900"><tr className="border-b border-gray-800 text-xs text-gray-400">
                      {['Transporter', 'Vehicle', 'Trip', 'Start', 'Duration', 'Type', 'Nearest place', 'Into trip', 'Other trips here', 'Proof'].map(c =>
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
                          <td className="px-3 py-2 text-right"><button onClick={e => { e.stopPropagation(); setProof(proofLongHalt(u)); }}
                            className="text-xs text-blue-400 hover:text-blue-300 whitespace-nowrap">Show proof</button></td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              </ChartCard>
            )}

            <ChartCard title="Long halts by transporter" explain="'× route average' compares the carrier with the whole route: 2× means twice as many long halts per trip as the route overall. Above 1.5× is highlighted.">
              <table className="w-full text-sm">
                <thead><tr className="border-b border-gray-800 text-xs text-gray-400">
                  {['Transporter', 'Trips with GPS', 'Long halts', 'Per 100 trips', 'Hours per trip', 'vs route'].map(c =>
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

      {tab === 'suspicious' && (() => {
        const sp = data.suspicious_stops;
        const gd = data.gps_dark;
        const ru = sp.rules;
        const list = carrier ? sp.stops.filter(x => x.transporter === carrier) : sp.stops;
        const high = list.filter(x => x.priority === 'high').length;
        const carrierRow = carrier ? sp.by_carrier.find(c => c.name === carrier) : undefined;
        const per100 = carrier ? carrierRow?.per_100_trips : sp.lane_per_100_trips;
        const tag = carrier ? ` · ${carrier}` : '';
        const popup = (x: SuspiciousStop) => `<b>${esc(x.transporter ?? '—')}</b><br/>${esc(x.vehicle)} · trip ${x.trip_id}<br/>`
          + `${esc(x.start)} · stopped ${Math.round(x.minutes)} min · ${x.progress_pct ?? '?'}% into the trip<br/>`
          + `${x.trips_passing} trips drive past; ${x.stop_vehicles} vehicle(s) ever stopped here<br/>`
          + `Nearest named fuel/food/parking: ${x.nearest_utility_km ?? '?'} km (${esc(x.nearest_utility ?? '—')})<br/>`
          + (x.gps_dark_nearby ? '<b>GPS also went dark nearby on this trip</b><br/>' : '')
          + x.met_vehicles.map(m => m.convoy
              ? `Travelling together with ${esc(m.vehicle)} (${esc(m.transporter)}) — stopped together ${m.together} times on this trip<br/>`
              : `<b>Met ${esc(m.vehicle)} (${esc(m.transporter)}) here at the same time</b><br/>`).join('');
        return (
          <div className="grid grid-cols-1 gap-6">
            <p className="text-xs text-amber-300/90 bg-amber-950/30 border border-amber-900/40 rounded-lg px-4 py-2">
              {sp.disclaimer ?? 'A lead to investigate, not evidence of theft.'} Ordinary stops — night rests, meal and tea breaks, long waits at busy staging points — are deliberately left out here; they are in "Stops & Driving" and "Long halts".
            </p>
            <div className="grid grid-cols-2 lg:grid-cols-4 gap-4">
              <KPICard label={`Suspicious stops${tag}`} value={formatNumber(list.length)} icon={AlertTriangle} color="red"
                info={{ what: 'Stops on this route that fit a pilferage pattern: a long stop at a lonely spot on a busy road, away from any fuel, food or parking point.',
                        formula: `Route halts that pass every check below: ${ru.min_minutes} min to ${ru.max_minutes / 60} h · not a night stay (${ru.night_stay_min / 60} h+ starting 20:00–05:59) · ${ru.route_from * 100}–${ru.route_to * 100}% into the trip and ${ru.end_clear_km} km+ from either end · ${ru.min_trips_passing}+ trips drive past · at most ${ru.max_stop_vehicles} vehicles ever stopped within ~750 m · not the same truck at its own spot · no named fuel/food/parking/toll/weighbridge within ${ru.utility_clear_m / 1000} km`,
                        assumptions: 'Utilities come from the place names in the GPS feed; a dhaba the feed does not name will be missed (OpenStreetMap was checked and maps almost none on these highways). "Few vehicles stopped here" is judged against all trips in the system, not just this route.',
                        source: 'gps_stop_events, tta_trip_route, tta_waypoints, gps_place_grid' }} />
              <KPICard label={`Per 100 trips${tag}`} value={per100?.toFixed(1) ?? '—'} icon={Hash} color="amber"
                info={{ what: carrier ? `How often a trip by ${carrier} on this route makes a suspicious stop (same as its row below).` : 'How often a trip on this route makes a suspicious stop. Compare carriers below against this.',
                        formula: 'suspicious stops ÷ trips that reached and have GPS stop data × 100',
                        source: 'gps_stop_events, gps_stop_extract_log' }} />
              <KPICard label={`Strongest leads${tag}`} value={formatNumber(high)} icon={Target} color="purple"
                info={{ what: 'Suspicious stops backed by a second signal: another truck stood at the same lonely spot at the same time just once (a possible transfer), or the same trip\'s GPS went dark within 30 km. Look at these first.',
                        formula: `another vehicle's stop within ~500 m overlapping by 15 min+, met only once on the trip; OR a moving blackout (vanished, reappeared ${gd.rules.moving_jump_km} km+ away at ${gd.rules.moving_min_kmph} km/h+); OR a parked outage longer than twice the device's own check-in interval`,
                        assumptions: 'A silence while parked is normally the device checking in every 60–90 min, so it is not counted unless it runs past twice that device\'s usual interval.',
                        source: 'gps_silence_events' }} />
              <KPICard label={`Vehicles involved${tag}`} value={formatNumber(new Set(list.map(x => x.vehicle)).size)} icon={Truck} color="cyan" />
            </div>

            <ChartCard title="How the suspicious stops were found"
              explain="Each check removes ordinary stops. Read top to bottom: what is left at the end is all that is shown on the map.">
              <div className="space-y-1.5">
                {sp.funnel.map((f, i) => {
                  const pct = sp.checked ? 100 * f.remaining / sp.checked : 0;
                  return (
                    <div key={i} className="grid grid-cols-12 gap-3 items-center">
                      <p className="col-span-12 md:col-span-6 text-sm text-gray-300">{f.step}</p>
                      <div className="col-span-9 md:col-span-5 h-2.5 bg-gray-800 rounded">
                        <div className="h-2.5 rounded bg-red-500/70" style={{ width: `${Math.max(pct, f.remaining ? 0.5 : 0)}%` }} />
                      </div>
                      <p className="col-span-3 md:col-span-1 text-right text-sm text-gray-200">{formatNumber(f.remaining)}</p>
                    </div>
                  );
                })}
              </div>
            </ChartCard>

            <ChartCard title={`Where${carrier ? ` · ${carrier}` : ''}`}
              explain="Red = strongest lead (met another truck once at the spot, or GPS went dark nearby). Amber = suspicious stop. Two trucks that stop together again and again are a convoy and stay amber. Click a pin or a row; each pin links to satellite view so you can see what is actually at the spot.">
              {sp.stops.length === 0
                ? <p className="text-sm text-gray-500 py-8 text-center">No stop on this route passed every check in this period.</p>
                : <HaltMap<SuspiciousStop> halts={list} origin={data.halts.origin_point} destination={data.halts.destination_point}
                    selected={susSel} onSelect={setSusSel}
                    colorOf={x => (x.priority === 'high' ? '#ef4444' : '#f59e0b')} popupOf={popup} />}
            </ChartCard>

            {sp.stops.length > 0 && (
              <ChartCard title="Suspicious stops — facts" explain="Strongest leads first. Every column comes straight from the trip's GPS record.">
                <div className="overflow-x-auto max-h-120 overflow-y-auto">
                  <table className="w-full text-sm">
                    <thead className="sticky top-0 bg-gray-900"><tr className="border-b border-gray-800 text-xs text-gray-400">
                      {['Transporter', 'Vehicle', 'Trip', 'Started', 'Stopped for', 'Into trip', 'Trips passing', 'Vehicles ever stopped', 'Nearest fuel/food', 'Another truck there', 'GPS dark nearby', 'Proof'].map(c =>
                        <th key={c} className={`px-3 py-2 ${['Transporter', 'Vehicle', 'Trip', 'Started', 'Nearest fuel/food'].includes(c) ? 'text-left' : 'text-right'}`}>{c}</th>)}
                    </tr></thead>
                    <tbody>
                      {list.map((x, i) => (
                        <tr key={`${x.trip_id}-${x.start}`} onClick={() => setSusSel(i)}
                          className={`border-b border-gray-800/50 cursor-pointer ${i === susSel ? 'bg-blue-900/30' : 'hover:bg-gray-800/50'}`}>
                          <td className="px-3 py-2 text-gray-200">{x.transporter}</td>
                          <td className="px-3 py-2 text-gray-300">{x.vehicle}</td>
                          <td className="px-3 py-2 text-gray-400">{x.trip_id}</td>
                          <td className="px-3 py-2 text-gray-400">{x.start}</td>
                          <td className="px-3 py-2 text-right text-gray-200">{formatDuration(x.minutes)}</td>
                          <td className="px-3 py-2 text-right text-gray-300">{x.progress_pct != null ? `${x.progress_pct}%` : '—'}</td>
                          <td className="px-3 py-2 text-right text-gray-300">{formatNumber(x.trips_passing)}</td>
                          <td className="px-3 py-2 text-right text-gray-300">{x.stop_vehicles}</td>
                          <td className="px-3 py-2 text-gray-400 text-xs">{x.nearest_utility_km != null ? `${x.nearest_utility_km} km · ${x.nearest_utility}` : '—'}</td>
                          <td className="px-3 py-2 text-xs">{x.met_vehicles.length ? x.met_vehicles.map(m => (
                            <div key={m.vehicle} className={m.convoy ? 'text-gray-400' : 'text-red-300'}>
                              {m.vehicle}{m.convoy ? ` · convoy (${m.together}× together)` : ' · met once'}
                            </div>)) : <span className="text-gray-600">—</span>}</td>
                          <td className="px-3 py-2 text-right">{x.gps_dark_nearby ? <Badge label="Yes" variant="danger" /> : <span className="text-gray-600">—</span>}</td>
                          <td className="px-3 py-2 text-right"><button onClick={e => { e.stopPropagation(); setProof(proofSuspicious(x)); }}
                            className="text-xs text-blue-400 hover:text-blue-300 whitespace-nowrap">Show proof</button></td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              </ChartCard>
            )}

            <div className="grid grid-cols-1 lg:grid-cols-2 gap-6">
              <ChartCard title="Suspicious stops by transporter"
                explain={`'× route average' compares the carrier with the whole route: 2× means twice as many suspicious stops per trip. Shown only for carriers with ${ru.min_carrier_trips}+ trips; 2× or more with at least 2 stops is called out on the Overview.`}>
                <table className="w-full text-sm">
                  <thead><tr className="border-b border-gray-800 text-xs text-gray-400">
                    {['Transporter', 'Trips with GPS', 'Suspicious', 'Per 100 trips', 'Vehicles', 'vs route'].map(c =>
                      <th key={c} className={`px-3 py-2 ${c === 'Transporter' ? 'text-left' : 'text-right'}`}>{c}</th>)}
                  </tr></thead>
                  <tbody>
                    {sp.by_carrier.map(c => (
                      <tr key={c.name} onClick={() => setCarrier(c.name === carrier ? '' : c.name)}
                        className={`border-b border-gray-800/50 cursor-pointer ${c.name === carrier ? 'bg-blue-900/30' : 'hover:bg-gray-800/50'}`}>
                        <td className="px-3 py-2 text-gray-200">{c.name}</td>
                        <td className="px-3 py-2 text-right text-gray-300">{formatNumber(c.trips)}</td>
                        <td className="px-3 py-2 text-right text-gray-300">{formatNumber(c.suspicious)}</td>
                        <td className="px-3 py-2 text-right text-gray-300">{c.per_100_trips?.toFixed(1) ?? '—'}</td>
                        <td className="px-3 py-2 text-right text-gray-300">{formatNumber(c.vehicles)}</td>
                        <td className={`px-3 py-2 text-right ${c.enough_trips && (c.index ?? 0) >= 2 && c.suspicious >= 2 ? 'text-red-400 font-medium' : 'text-gray-300'}`}>{c.enough_trips ? idx(c.index) : <span className="text-gray-600" title="too few trips for a rate to mean anything">few trips</span>}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </ChartCard>

              <ChartCard title="GPS going dark, by transporter"
                explain={`Share of each carrier's trips where the GPS went dark: the truck vanished and reappeared ${gd.rules.moving_jump_km} km+ away (moving blackout), or a parked silence ran past twice that device's own check-in interval (${gd.rules.fallback_minutes / 60} h when unknown). Normal parked check-ins are not counted. Parked silences at the plant or destination end (a device switched off in the yard) are listed below but not counted here. Flagged = ${gd.rules.flag_ratio}× the route's rate. Route: ${gd.lane_dark_pct ?? '—'}% of ${formatNumber(gd.trips)} trips.${gd.no_check_in_devices ? ` ${gd.no_check_in_devices} device(s) never send parked check-ins, so their parked silences are not judged.` : ''}`}>
                <table className="w-full text-sm">
                  <thead><tr className="border-b border-gray-800 text-xs text-gray-400">
                    {['Transporter', 'Trips', 'Dark trips', 'Share', 'Moving blackouts', 'Parked outages'].map(c =>
                      <th key={c} className={`px-3 py-2 ${c === 'Transporter' ? 'text-left' : 'text-right'}`}>{c}</th>)}
                  </tr></thead>
                  <tbody>
                    {gd.by_carrier.map(c => (
                      <tr key={c.name} className={`border-b border-gray-800/50 ${c.name === carrier ? 'bg-blue-900/30' : ''}`}>
                        <td className="px-3 py-2 text-gray-200">{c.name}{c.flag && <span className="ml-2 text-[10px] uppercase text-red-400">flag</span>}</td>
                        <td className="px-3 py-2 text-right text-gray-300">{formatNumber(c.trips)}</td>
                        <td className="px-3 py-2 text-right text-gray-300">{formatNumber(c.dark_trips)}</td>
                        <td className={`px-3 py-2 text-right ${c.flag ? 'text-red-400 font-medium' : 'text-gray-300'}`}>{formatPercent(c.dark_pct)}</td>
                        <td className="px-3 py-2 text-right text-gray-300">{formatNumber(c.moving_blackouts)}</td>
                        <td className="px-3 py-2 text-right text-gray-300">{formatNumber(c.parked_outages)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </ChartCard>
            </div>

            <ChartCard title="Every time the GPS went dark on this route"
              explain="Each row is one silence from the truck's GPS device, with the last point it sent before and the first point after. 'Vanished while moving' = it reappeared far away, so it drove without reporting. 'Silent too long while parked' = quiet for longer than twice that device's normal parked check-in. Normal check-ins are not listed. Click Show proof to see the raw GPS points.">
              {gd.events.length === 0
                ? <p className="text-sm text-gray-500 py-4">The GPS did not go dark on any trip in this period.</p>
                : (
                  <div className="overflow-x-auto max-h-120 overflow-y-auto">
                    <table className="w-full text-sm">
                      <thead className="sticky top-0 bg-gray-900"><tr className="border-b border-gray-800 text-xs text-gray-400">
                        {['Transporter', 'Vehicle', 'Trip', 'What happened', 'Where', 'Last point before', 'First point after', 'Silent for', 'Distance', 'Position (before)', 'Proof'].map(c =>
                          <th key={c} className={`px-3 py-2 ${['Silent for', 'Distance'].includes(c) ? 'text-right' : 'text-left'}`}>{c}</th>)}
                      </tr></thead>
                      <tbody>
                        {(carrier ? gd.events.filter(e => e.transporter === carrier) : gd.events).map(e => (
                          <tr key={`${e.trip_id}-${e.from}`} className="border-b border-gray-800/50">
                            <td className="px-3 py-2 text-gray-200">{e.transporter}</td>
                            <td className="px-3 py-2 text-gray-300">{e.vehicle}</td>
                            <td className="px-3 py-2 text-gray-400">{e.trip_id}</td>
                            <td className={`px-3 py-2 ${e.kind === 'moving_blackout' ? 'text-red-300' : 'text-amber-300'}`}>{DARK_LABEL[e.kind] ?? e.kind}</td>
                            <td className={`px-3 py-2 text-xs ${e.counted ? 'text-gray-200' : 'text-gray-500'}`}>{e.where === 'En route' ? 'On the road' : `${e.where} (${e.end_km ?? '?'} km)`}{!e.counted && ' · not counted'}</td>
                            <td className="px-3 py-2 text-gray-400 whitespace-nowrap">{e.from}</td>
                            <td className="px-3 py-2 text-gray-400 whitespace-nowrap">{e.to}</td>
                            <td className="px-3 py-2 text-right text-gray-200">{formatDuration(e.minutes)}</td>
                            <td className="px-3 py-2 text-right text-gray-300">{e.jump_km} km</td>
                            <td className="px-3 py-2 text-xs"><a href={`https://www.google.com/maps/search/?api=1&query=${e.lat},${e.lng}`} target="_blank" rel="noreferrer" className="text-blue-400 hover:text-blue-300">{e.lat}, {e.lng}</a></td>
                            <td className="px-3 py-2 text-right"><button onClick={() => setProof(proofDark(e))}
                              className="text-xs text-blue-400 hover:text-blue-300 whitespace-nowrap">Show proof</button></td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                )}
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
              explain={`What to commit to on this lane, per feed, from the ${data.baseline_days ?? 30} days before the window. Each level shows the share of this window's trips that would have met it. Suggested = the time 85 in 100 trips managed, rounded up (to the hour from 6 h, to the half hour below). Based on past trips, not a contracted standard.`}>
              <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
                {p.promise.map(x => (
                  <div key={x.scope} className="bg-gray-800/60 rounded-lg px-4 py-3">
                    <p className="text-xs text-gray-400">{x.scope} · from {formatNumber(x.history_trips)} past trips{x.confidence === 'low' ? ' — few trips, treat with care' : x.confidence === 'none' ? ' — not enough trips' : ''}</p>
                    <p className="text-2xl font-semibold text-white mt-1">{hrs(x.suggested_hours)}
                      <span className="text-sm font-normal text-gray-400"> suggested · met by {formatPercent(x.suggested_hit_pct)} of {formatNumber(x.window_trips)} trips in the window</span></p>
                    <table className="w-full text-xs mt-3">
                      <thead><tr className="text-gray-500"><th className="text-left py-1">Promise that…</th><th className="text-right">Time</th><th className="text-right">Met in this period</th></tr></thead>
                      <tbody>
                        {x.levels.map(l => (
                          <tr key={l.pctl} className="border-t border-gray-700/50">
                            <td className="py-1 text-gray-300">{PROMISE_LABEL[Math.round(l.pctl * 100)] ?? `${Math.round(l.pctl * 100)} in 100 trips`}</td>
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
              explain={`Arrived trips by the hour they left. Hours with fewer than ${p.dispatch_min_trips} trips are left out. Best = the departure hour whose trips run closest to (or under) the usual journey time.`}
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
      {proof && <EvidenceDrawer req={proof} onClose={() => setProof(null)} />}
      {ledger && (
        <LaneLedger view={ledger} onClose={() => setLedger(null)}
          params={{ origin: data.lane.origin, destination: data.lane.destination,
                    date_from: data.window.date_from, date_to: data.window.date_to }} />
      )}
    </PageContainer>
  );
}
