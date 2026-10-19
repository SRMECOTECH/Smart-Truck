import { useState } from 'react';
import { Activity, Award, Clock, Gauge, MapPin, Route as RouteIcon, Building2, ThumbsDown, Trophy } from 'lucide-react';
import PageContainer from '../components/layout/PageContainer';
import ChartCard from '../components/ui/ChartCard';
import { useApi } from '../hooks/useApi';
import { formatDuration, formatNumber } from '../lib/formatters';
import {
  getCompliance, getCycleSplit, getRoutePerformance, getTat, getUnloading, getVendors,
  type Bucket, type ComplianceRow, type Stage,
} from '../services/ops';

// Words are business terms: "typical" = median, "9 in 10 within" = 90th percentile.
const hrs = (h: number | null | undefined) => {
  if (h == null) return '—';
  if (h < 24) return formatDuration(h * 60);
  const H = Math.round(h), d = Math.floor(H / 24), r = H % 24;  // round once: never "4d 24h"
  return r ? `${d}d ${r}h` : `${d}d`;
};
const pct = (v: number | null | undefined, d = 1) => (v == null ? '—' : `${v.toFixed(d)}%`);
const Loading = () => <div className="py-10 text-center text-sm text-gray-500">Loading…</div>;
const Failed = ({ msg }: { msg: string }) => <div className="py-10 text-center text-sm text-red-400">Could not load: {msg}</div>;
const Empty = ({ text }: { text: string }) => <div className="py-10 text-center text-sm text-gray-500">{text}</div>;

function Toggle<T extends string>({ value, options, onChange }: { value: T; options: [T, string][]; onChange: (v: T) => void }) {
  return (
    <div className="inline-flex rounded-lg border border-gray-700 bg-gray-800/60 p-0.5 text-xs">
      {options.map(([k, label]) => (
        <button key={k} onClick={() => onChange(k)}
          className={`px-3 py-1 rounded-md ${value === k ? 'bg-blue-600 text-white' : 'text-gray-400 hover:text-gray-200'}`}>{label}</button>
      ))}
    </div>
  );
}

function Buckets({ data, colors }: { data: Bucket[]; colors: string[] }) {
  const total = data.reduce((s, b) => s + b.trips, 0);
  if (!total) return <Empty text="No trips with this measure in the selected dates." />;
  return (
    <div>
      <div className="flex h-7 w-full overflow-hidden rounded-md">
        {data.map((b, i) => b.trips > 0 && (
          <div key={b.bucket} title={`${b.bucket}: ${b.trips} trips`} style={{ width: `${(100 * b.trips) / total}%`, background: colors[i] }}
            className="flex items-center justify-center text-[11px] font-medium text-white/90">{(b.share_pct ?? 0) >= 6 ? `${Math.round(b.share_pct ?? 0)}%` : ''}</div>
        ))}
      </div>
      <div className="mt-2 flex flex-wrap gap-x-4 gap-y-1 text-xs text-gray-400">
        {data.map((b, i) => (
          <span key={b.bucket} className="flex items-center gap-1.5"><span className="h-2.5 w-2.5 rounded-sm" style={{ background: colors[i] }} />{b.bucket} <b className="text-gray-200">{formatNumber(b.trips)}</b></span>
        ))}
      </div>
    </div>
  );
}

const BLUES = ['#bfdbfe', '#93c5fd', '#60a5fa', '#3b82f6', '#1d4ed8', '#1e3a8a'];
const STAGE: Record<string, { label: string; color: string }> = {
  booking_to_dispatch: { label: 'Booking to dispatch', color: '#ea580c' },
  origin_hold: { label: 'Held near plant', color: '#475569' },
  driving: { label: 'Driving', color: '#d97706' },
  stoppage: { label: 'Stoppage', color: '#db2777' },
  unloading_wait: { label: 'Unloading wait', color: '#059669' },
};

function CycleSplitCard() {
  const [outcome, setOutcome] = useState<'all' | 'on_time' | 'late'>('all');
  const { data, loading, error } = useApi(() => getCycleSplit(outcome), [outcome]);
  const shown = (data?.stages ?? []).filter(s => s.share_pct != null);
  const missing = (data?.stages ?? []).filter(s => s.share_pct == null);
  return (
    <ChartCard title="Cycle-time split" icon={Activity}
      explain={`Share of the trip cycle by stage, over closed trips (unloaded at the consignee)${data ? ` · ${formatNumber(data.trips)} trips` : ''}.`}
      actions={<Toggle value={outcome} onChange={setOutcome} options={[['all', 'All trips'], ['on_time', 'On time'], ['late', 'Late']]} />}>
      {loading ? <Loading /> : error ? <Failed msg={error} /> : !data?.trips ? <Empty text="No closed trips with every stage measured in the selected dates." /> : (
        <>
          <div className="flex w-full overflow-hidden rounded-lg">
            {shown.map((s: Stage) => (
              <div key={s.stage} style={{ width: `${Math.max(s.share_pct ?? 0, 7)}%`, background: STAGE[s.stage].color }}
                className="min-w-0 px-2 py-3 text-center text-white">
                <div className="truncate text-xs font-medium">{STAGE[s.stage].label}</div>
                <div className="text-xl font-bold">{pct(s.share_pct)}</div>
                <div className="truncate text-[11px] text-white/80">typical {hrs(s.typical_hours)}</div>
              </div>
            ))}
          </div>
          <p className="mt-3 text-xs text-gray-400">In transit (driving + stoppage): <b className="text-gray-200">{pct(data.in_transit_share_pct)}</b> of the cycle.</p>
          {missing.map(s => <p key={s.stage} className="text-xs text-gray-500">{STAGE[s.stage].label}: not shown — {s.note}.</p>)}
          {data.notes.map(n => <p key={n} className="text-xs text-gray-500">{n}</p>)}
        </>
      )}
    </ChartCard>
  );
}

const PRED: Record<string, string> = {
  reliable: 'bg-emerald-900/40 text-emerald-300', variable: 'bg-amber-900/40 text-amber-300', unpredictable: 'bg-red-900/40 text-red-300',
};
const delta = (v: number | null, unit: string, good: 'up' | 'down') => {
  if (v == null) return <span className="text-gray-600">—</span>;
  const up = v > 0, ok = (up && good === 'up') || (!up && good === 'down');
  return <span className={v === 0 ? 'text-gray-400' : ok ? 'text-emerald-400' : 'text-red-400'}>{up ? '▲' : v < 0 ? '▼' : ''} {Math.abs(v).toFixed(1)}{unit}</span>;
};

function RoutePerformanceCard() {
  const { data, loading, error } = useApi(() => getRoutePerformance(), []);
  const r = data?.rules;
  return (
    <ChartCard title="Route performance (completed trips)" icon={RouteIcon}
      explain={data?.week ? `Week ${data.week.from} to ${data.week.to} (ending on the 'to' date, or the last departure) vs the 7 days before · lanes with ${r?.min_lane_trips ?? 5}+ completed trips · best transporter ranked among those with ${r?.min_transporter_trips ?? 5}+ trips on the lane.` : undefined}>
      {loading ? <Loading /> : error ? <Failed msg={error} /> : !data?.lanes.length ? <Empty text="No lane had enough completed trips in the week." /> : (
        <div className="overflow-x-auto">
          <table className="w-full min-w-[980px] text-sm">
            <thead><tr className="border-b border-gray-800 text-xs text-gray-400">
              {['Lane', 'Trips', 'Per day', 'vs last week', 'Share', 'On time', 'vs last week', 'Typical time', '9 in 10 within', 'Predictability', 'Best transporter'].map((c, i) =>
                <th key={i} className={`px-3 py-2 ${i === 0 || i === 10 ? 'text-left' : 'text-right'}`}>{c}</th>)}
            </tr></thead>
            <tbody>{data.lanes.map(l => (
              <tr key={l.lane} className="border-b border-gray-800/50">
                <td className="px-3 py-2"><div className="font-medium text-gray-200">{l.destination}</div><div className="text-xs text-gray-500">from {l.origin}</div></td>
                <td className="px-3 py-2 text-right font-semibold text-gray-200">{l.trips}</td>
                <td className="px-3 py-2 text-right text-gray-300">{l.per_day?.toFixed(1)}</td>
                <td className="px-3 py-2 text-right text-xs">{delta(l.trips_change_pct, '%', 'up')}</td>
                <td className="px-3 py-2 text-right text-gray-300">{pct(l.share_pct)}</td>
                <td className="px-3 py-2 text-right font-semibold text-gray-200">{pct(l.on_time_pct)}</td>
                <td className="px-3 py-2 text-right text-xs">{delta(l.on_time_change_pts, ' pts', 'up')}</td>
                <td className="px-3 py-2 text-right text-gray-300">{hrs(l.typical_hours)}</td>
                <td className="px-3 py-2 text-right text-gray-300">{hrs(l.nine_in_ten_hours)}</td>
                <td className="px-3 py-2 text-right">{l.predictability
                  ? <span className={`rounded-full px-2 py-0.5 text-xs ${PRED[l.predictability]}`} title="Gap between the typical time and the time 9 in 10 trips finish within">{l.predictability} +{hrs(l.spread_hours)}</span> : '—'}</td>
                <td className="px-3 py-2 text-xs">{l.best_transporter
                  ? <><div className="text-gray-200">{l.best_transporter.name}{l.other_ranked_transporters ? <span className="ml-1 text-gray-500">+{l.other_ranked_transporters}</span> : null}</div>
                      <div className="text-gray-500">{pct(l.best_transporter.on_time_pct)} on time · typical {hrs(l.best_transporter.typical_hours)} · {l.best_transporter.trips} trips</div></>
                  : <span className="text-gray-600">none with 5+ trips</span>}</td>
              </tr>))}</tbody>
          </table>
        </div>
      )}
    </ChartCard>
  );
}

function ComplianceCard({ by }: { by: 'destination' | 'consignee' }) {
  const { data, loading, error } = useApi(() => getCompliance(by), [by]);
  const [all, setAll] = useState(false);
  const rows = (data?.rows ?? []).filter(r => r.sda_used_pct != null);
  const list = all ? rows : rows.slice(0, 10);
  const name = (r: ComplianceRow) => (by === 'destination' ? r.destination : r.consignee);
  return (
    <ChartCard title={by === 'destination' ? 'Destination-wise compliance' : 'Consignee compliance'} icon={by === 'destination' ? MapPin : Building2}
      explain="Completed deliveries against SDA (standard days allowed), worst first. SDA is taken from the ETA: the most common whole-day gap between departure and ETA for the destination over the last 90 days (5+ trips, 60%+ agreeing).">
      {loading ? <Loading /> : error ? <Failed msg={error} /> : !data ? null : (
        <>
          <div className="mb-4 flex flex-wrap gap-x-10 gap-y-2 text-sm text-gray-400">
            <span><b className="text-2xl text-white">{data.groups_within_sda}</b> of {data.groups_with_sda} {by === 'destination' ? 'destinations' : 'consignees'} within SDA (typical delivery)</span>
            <span><b className="text-2xl text-red-400">{formatNumber(data.trips_to_groups_over_sda)}</b> deliveries to {by === 'destination' ? 'destinations' : 'consignees'} over SDA</span>
            <span><b className="text-2xl text-gray-300">{data.groups - data.groups_with_sda}</b> without a clear SDA</span>
          </div>
          {!rows.length ? <Empty text="No trips with an SDA in the selected dates." /> : (
            <div className="overflow-x-auto">
              <table className="w-full min-w-[860px] text-sm">
                <thead><tr className="border-b border-gray-800 text-xs text-gray-400">
                  {[by === 'destination' ? 'Destination' : 'Consignee', 'Deliveries', 'SDA', 'Typical transit', 'SDA used (typical delivery)', 'Within SDA',
                    by === 'destination' ? 'Typical distance' : 'Typical unloading wait'].map((c, i) =>
                    <th key={c} className={`px-3 py-2 ${i === 0 || i === 4 ? 'text-left' : 'text-right'}`}>{c}</th>)}
                </tr></thead>
                <tbody>{list.map(r => {
                  const u = r.sda_used_pct ?? 0;
                  return (
                    <tr key={name(r)} className="border-b border-gray-800/50">
                      <td className="px-3 py-2 font-medium text-gray-200">{name(r)}</td>
                      <td className="px-3 py-2 text-right text-gray-200">{r.trips}</td>
                      <td className="px-3 py-2 text-right text-gray-300">{r.sda_varies ? 'varies' : r.sda_days != null ? `${r.sda_days}d` : '—'}</td>
                      <td className="px-3 py-2 text-right text-gray-300">{hrs(r.typical_transit_hours)}</td>
                      <td className="px-3 py-2"><div className="flex items-center gap-2">
                        <div className="relative h-2 w-32 rounded-full bg-gray-800"><div className={`h-2 rounded-full ${r.over_sda ? 'bg-red-500' : 'bg-emerald-500'}`} style={{ width: `${Math.min(u, 150) / 1.5}%` }} />
                          <div className="absolute top-[-3px] h-3.5 w-px bg-gray-400" style={{ left: `${100 / 1.5}%` }} /></div>
                        <span className={`text-xs ${r.over_sda ? 'text-red-300' : 'text-emerald-300'}`}>{pct(u)} · {r.over_sda ? 'over SDA' : 'within'}</span></div></td>
                      <td className="px-3 py-2 text-right text-gray-300">{pct(r.trips_within_sda_pct, 0)} <span className="text-xs text-gray-500">of {r.trips_with_sda}</span></td>
                      <td className="px-3 py-2 text-right text-gray-300">{by === 'destination'
                        ? (r.typical_km != null ? `${Math.round(r.typical_km)} km` : '—') : hrs(r.typical_unloading_wait_hours)}</td>
                    </tr>);
                })}</tbody>
              </table>
            </div>
          )}
          {rows.length > 10 && <button onClick={() => setAll(!all)} className="mt-3 text-sm text-blue-400 hover:text-blue-300">{all ? 'Show worst 10' : `Show all ${rows.length}`}</button>}
          {data.notes.map(n => <p key={n} className="mt-2 text-xs text-gray-500">{n}</p>)}
        </>
      )}
    </ChartCard>
  );
}

const TAT_TABS: [string, string][] = [['transporter', 'Transporter'], ['route', 'Route'], ['destination', 'Destination'], ['customer', 'Customer'], ['works', 'Origin plant'], ['vehicle_type', 'Vehicle type']];

function TatCard() {
  const [group, setGroup] = useState('transporter');
  const [target, setTarget] = useState(12);
  const { data, loading, error } = useApi(() => getTat(group, target), [group, target]);
  const tile = (label: string, value: string, sub: string, warn = false) => (
    <div className="rounded-lg border border-gray-800 bg-gray-950/40 p-4">
      <p className="text-xs text-gray-400">{label}</p>
      <p className={`mt-1 text-2xl font-bold ${warn ? 'text-red-400' : 'text-white'}`}>{value}</p>
      <p className="mt-1 text-xs text-gray-500">{sub}</p>
    </div>);
  return (
    <ChartCard title="Turnaround time (TAT)" icon={Clock}
      explain="Plant time is booking to dispatch (the provider's plant vivo); full cycle is booking to release at the consignee. Typical = the middle trip; 9 in 10 within = 90% of trips finish within it."
      actions={<label className="flex items-center gap-2 text-xs text-gray-400">Plant-time target
        <select value={target} onChange={e => setTarget(Number(e.target.value))} className="rounded-md border border-gray-700 bg-gray-800 px-2 py-1 text-gray-200">
          {[6, 8, 12, 18, 24].map(h => <option key={h} value={h}>{h}h</option>)}</select></label>}>
      <div className="mb-4"><Toggle value={group} onChange={setGroup} options={TAT_TABS} /></div>
      {loading ? <Loading /> : error ? <Failed msg={error} /> : !data ? null : (
        <>
          <div className="grid grid-cols-1 gap-3 md:grid-cols-3">
            {tile('Plant time (booking to dispatch)', hrs(data.plant.typical_hours), `typical · 9 in 10 within ${hrs(data.plant.nine_in_ten_hours)} · ${formatNumber(data.plant.trips)} trips`)}
            {tile(`Within ${target}h plant-time target`, pct(data.plant.within_target_pct), `${formatNumber(data.plant.held_longer)} trips held longer`, (data.plant.within_target_pct ?? 100) < 50)}
            {tile('Full cycle (booking to unloaded)', hrs(data.full_cycle.typical_hours), `typical · 9 in 10 within ${hrs(data.full_cycle.nine_in_ten_hours)} · ${formatNumber(data.full_cycle.trips)} of ${formatNumber(data.trips)} unloaded`)}
          </div>
          <div className="mt-5 grid grid-cols-1 gap-6 lg:grid-cols-2">
            <div><p className="mb-2 text-xs text-gray-400">Plant time · {formatNumber(data.plant.trips)} trips</p><Buckets data={data.plant.buckets} colors={BLUES} /></div>
            <div><p className="mb-2 text-xs text-gray-400">Full cycle · {formatNumber(data.full_cycle.trips)} trips</p><Buckets data={data.full_cycle.buckets} colors={BLUES} /></div>
          </div>
          <div className="mt-5 max-h-[420px] overflow-auto">
            <table className="w-full min-w-[900px] text-sm">
              <thead className="sticky top-0 bg-gray-900"><tr className="border-b border-gray-800 text-xs text-gray-400">
                {[TAT_TABS.find(t => t[0] === group)?.[1] ?? '', 'Trips', 'Plant time (typical)', '9 in 10 within', `Within ${target}h`, 'Full cycle (typical)', '9 in 10 within', 'Late', 'Unloading wait'].map((c, i) =>
                  <th key={i} className={`px-3 py-2 ${i === 0 ? 'text-left' : 'text-right'}`}>{c}</th>)}
              </tr></thead>
              <tbody>{data.rows.map(r => (
                <tr key={r.name} className="border-b border-gray-800/50">
                  <td className="px-3 py-2 text-gray-200">{r.name}</td>
                  <td className="px-3 py-2 text-right text-gray-200">{formatNumber(r.trips)}</td>
                  <td className="px-3 py-2 text-right text-gray-300">{hrs(r.plant_typical_hours)}</td>
                  <td className="px-3 py-2 text-right text-gray-300">{hrs(r.plant_nine_in_ten_hours)}</td>
                  <td className={`px-3 py-2 text-right ${(r.within_target_pct ?? 100) < 50 ? 'text-red-300' : 'text-gray-300'}`}>{pct(r.within_target_pct, 0)}</td>
                  <td className="px-3 py-2 text-right text-gray-300">{hrs(r.full_cycle_typical_hours)}</td>
                  <td className="px-3 py-2 text-right text-gray-300">{hrs(r.full_cycle_nine_in_ten_hours)}</td>
                  <td className="px-3 py-2 text-right text-gray-300">{pct(r.late_pct, 0)}</td>
                  <td className="px-3 py-2 text-right text-gray-300">{hrs(r.unloading_wait_typical_hours)}</td>
                </tr>))}</tbody>
            </table>
          </div>
          {data.notes.map(n => <p key={n} className="mt-2 text-xs text-gray-500">{n}</p>)}
        </>
      )}
    </ChartCard>
  );
}

function UnloadingCard() {
  const [limit, setLimit] = useState(6);
  const { data, loading, error } = useApi(() => getUnloading(limit), [limit]);
  return (
    <ChartCard title="Unloading at consignee" icon={Gauge}
      explain={data ? `${formatNumber(data.arrivals)} deliveries with a known wait (arrival to release).` : undefined}
      actions={<label className="flex items-center gap-2 text-xs text-gray-400">Limit
        <select value={limit} onChange={e => setLimit(Number(e.target.value))} className="rounded-md border border-gray-700 bg-gray-800 px-2 py-1 text-gray-200">
          {[2, 4, 6, 8, 12, 24].map(h => <option key={h} value={h}>{h}h</option>)}</select></label>}>
      {loading ? <Loading /> : error ? <Failed msg={error} /> : !data?.arrivals ? <Empty text="No arrivals with a known unloading wait in the selected dates." /> : (
        <>
          <p className="text-3xl font-bold text-white">{pct(data.within_limit_pct, 0)} <span className="text-base font-normal text-gray-400">unloaded within {limit}h</span></p>
          <p className="mb-4 text-xs text-gray-500">{formatNumber(data.within_limit)} of {formatNumber(data.arrivals)} · {formatNumber(data.over_limit)} over the limit · typical wait {hrs(data.typical_wait_hours)}</p>
          <Buckets data={data.buckets} colors={BLUES} />
          {data.top_consignees_over_limit.length > 0 && <>
            <p className="mt-5 mb-2 text-xs text-gray-400">Most trips over {limit}h</p>
            {data.top_consignees_over_limit.slice(0, 5).map(c => (
              <div key={c.consignee} className="flex items-center justify-between border-b border-gray-800/50 py-1.5 text-sm">
                <span className="truncate text-gray-300">{c.consignee}</span>
                <span className="shrink-0 text-xs text-gray-500">typical {hrs(c.typical_wait_hours)} · <b className="text-gray-200">{c.over_limit} of {c.arrivals}</b></span>
              </div>))}
          </>}
          {data.notes.map(n => <p key={n} className="mt-2 text-xs text-gray-500">{n}</p>)}
        </>
      )}
    </ChartCard>
  );
}

function VendorsCard() {
  const [by, setBy] = useState<'route' | 'customer'>('route');
  const [key, setKey] = useState('');
  const { data, loading, error } = useApi(() => getVendors(by, key), [by, key]);
  const list = (rows: { transporter: string; trips: number; on_time_pct: number | null }[], good: boolean) => (
    rows.length ? rows.map((r, i) => (
      <div key={r.transporter} className="flex items-center gap-3 py-1.5 text-sm">
        <span className="w-4 text-xs text-gray-500">{i + 1}</span>
        <span className="min-w-0 flex-1 truncate text-gray-200">{r.transporter}</span>
        <div className="h-1.5 w-24 rounded-full bg-gray-800"><div className={`h-1.5 rounded-full ${good ? 'bg-emerald-500' : 'bg-red-500'}`} style={{ width: `${r.on_time_pct ?? 0}%` }} /></div>
        <span className={`w-14 text-right font-semibold ${good ? 'text-emerald-400' : 'text-red-400'}`}>{pct(r.on_time_pct, 0)}</span>
        <span className="w-16 text-right text-xs text-gray-500">{r.trips} deliveries</span>
      </div>)) : <p className="py-3 text-xs text-gray-500">None</p>);
  return (
    <ChartCard title="Best vs worst vendors" icon={Award}
      explain={data ? `On-time delivery % · ${formatNumber(data.trips)} deliveries with a result · ${data.ranked} vendors ranked (${data.min_trips}+ trips), ${data.too_few_trips} with too few trips.` : undefined}
      actions={<Toggle value={by} onChange={v => { setBy(v); setKey(''); }} options={[['route', 'By route'], ['customer', 'By customer']]} />}>
      <select value={key} onChange={e => setKey(e.target.value)} className="mb-4 w-full rounded-md border border-gray-700 bg-gray-800 px-3 py-2 text-sm text-gray-200">
        <option value="">{by === 'route' ? 'All routes' : 'All customers'}</option>
        {(data?.options ?? []).map(o => <option key={o.key} value={o.key}>{o.key} · {o.trips} trips · {o.vendors} vendors</option>)}
      </select>
      {loading ? <Loading /> : error ? <Failed msg={error} /> : !data ? null : (
        <div className="grid grid-cols-1 gap-6 md:grid-cols-2">
          <div><p className="mb-1 flex items-center gap-1.5 text-xs font-semibold text-emerald-400"><Trophy className="h-3.5 w-3.5" /> BEST VENDORS</p>{list(data.best, true)}</div>
          <div><p className="mb-1 flex items-center gap-1.5 text-xs font-semibold text-red-400"><ThumbsDown className="h-3.5 w-3.5" /> WORST VENDORS</p>{list(data.worst, false)}</div>
        </div>
      )}
      {data?.notes.map(n => <p key={n} className="mt-2 text-xs text-gray-500">{n}</p>)}
    </ChartCard>
  );
}

export default function Operations() {
  return (
    <PageContainer title="Operations">
      <div className="grid grid-cols-1 gap-6">
        <CycleSplitCard />
        <RoutePerformanceCard />
        <ComplianceCard by="destination" />
        <ComplianceCard by="consignee" />
        <TatCard />
        <div className="grid grid-cols-1 gap-6 lg:grid-cols-2">
          <UnloadingCard />
          <VendorsCard />
        </div>
      </div>
    </PageContainer>
  );
}
