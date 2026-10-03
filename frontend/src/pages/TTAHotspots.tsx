import { useState, useMemo } from 'react';
import {
  ShieldAlert, MapPin, Users, Clock, RefreshCw, Download, AlertTriangle,
  Truck, Moon, Crosshair, ExternalLink,
} from 'lucide-react';
import PageContainer from '../components/layout/PageContainer';
import Spinner from '../components/ui/Spinner';
import DataTable from '../components/ui/DataTable';
import KPICard from '../components/ui/KPICard';
import Badge from '../components/ui/Badge';
import ChartCard from '../components/ui/ChartCard';
import DonutChart from '../components/charts/DonutChart';
import HotspotMap from '../components/tta/HotspotMap';
import { useApi } from '../hooks/useApi';
import { useKpiDrill } from '../hooks/useKpiDrill';
import { formatNumber, formatDateTime } from '../lib/formatters';
import {
  getHotspots, getHotspotDetail, getHotspotStatus, refreshHotspots,
  extractStopEvents, labelHotspot,
  type Hotspot, type HotspotDetailResponse, type HotspotMember,
} from '../services/hotspots';

const LABEL_OPTIONS = [
  { value: 'investigating', label: 'Investigating', variant: 'warning' as const },
  { value: 'known_facility', label: 'Known facility', variant: 'neutral' as const },
  { value: 'rest_stop', label: 'Rest stop', variant: 'neutral' as const },
  { value: 'cleared', label: 'Cleared', variant: 'success' as const },
  { value: 'confirmed', label: 'Confirmed', variant: 'danger' as const },
];

const labelVariant = (status?: string) =>
  LABEL_OPTIONS.find(o => o.value === status)?.variant ?? 'neutral';

const satelliteUrl = (lat: number, lng: number) =>
  `https://www.google.com/maps/@${lat},${lng},350m/data=!3m1!1e3`;

function downloadCsv(filename: string, rows: Record<string, any>[]) {
  if (!rows.length) return;
  const cols = Object.keys(rows[0]);
  const esc = (v: any) => {
    const s = v === null || v === undefined ? '' : String(v);
    return /[",\n]/.test(s) ? `"${s.replace(/"/g, '""')}"` : s;
  };
  const csv = [cols.join(','), ...rows.map(r => cols.map(c => esc(r[c])).join(','))].join('\n');
  const url = URL.createObjectURL(new Blob([csv], { type: 'text/csv;charset=utf-8;' }));
  const a = document.createElement('a');
  a.href = url;
  a.download = filename;
  a.click();
  URL.revokeObjectURL(url);
}

/** 24-bar hour-of-day strip. Night hours (22:00-05:00) are tinted so the
 *  "stops here happen after dark" pattern is readable without a legend. */
function HourStrip({ profile }: { profile: number[] }) {
  const max = Math.max(...profile, 1);
  return (
    <div>
      <div className="flex items-end gap-[3px] h-24">
        {profile.map((n, h) => {
          const night = h < 5 || h >= 22;
          return (
            <div key={h} className="flex-1 flex flex-col justify-end" title={`${h}:00 — ${n} stop(s)`}>
              <div
                className={`rounded-t ${night ? 'bg-indigo-500' : 'bg-blue-600'} ${n ? '' : 'opacity-20'}`}
                style={{ height: `${Math.max((n / max) * 100, n ? 6 : 2)}%` }}
              />
            </div>
          );
        })}
      </div>
      <div className="flex justify-between text-[10px] text-gray-600 mt-1">
        <span>00</span><span>06</span><span>12</span><span>18</span><span>23</span>
      </div>
    </div>
  );
}

export default function TTAHotspots() {
  const [limit, setLimit] = useState(50);
  const [includeLowSupport, setIncludeLowSupport] = useState(false);
  const [includeAmenities, setIncludeAmenities] = useState(false);
  const [selectedId, setSelectedId] = useState<number | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [labelNote, setLabelNote] = useState('');
  const drill = useKpiDrill();

  const { data, loading, refetch } = useApi(
    () => getHotspots(limit, includeLowSupport, includeAmenities),
    [limit, includeLowSupport, includeAmenities],
  );
  const { data: status, refetch: refetchStatus } = useApi(() => getHotspotStatus(), []);
  // Explicit type param: the ternary below unions the fetcher's return type,
  // which would otherwise collapse `detail` to `any`.
  const { data: detail, loading: detailLoading, refetch: refetchDetail } =
    useApi<HotspotDetailResponse | null>(
      () => (selectedId
        ? getHotspotDetail(selectedId)
        : Promise.resolve({ data: null })),
      [selectedId],
    );

  const items = data?.items ?? [];
  const kpis = data?.kpis;

  const run = async (key: string, fn: () => Promise<any>) => {
    setBusy(key);
    try {
      await fn();
      refetch();
      refetchStatus();
      if (selectedId) refetchDetail();
    } finally {
      setBusy(null);
    }
  };

  const submitLabel = async (status: string) => {
    if (!selectedId) return;
    await run('label', () => labelHotspot(selectedId, status, labelNote, 'analyst'));
    setLabelNote('');
  };

  const exportEvidence = () => {
    if (!detail) return;
    const c = detail.cluster;
    downloadCsv(
      `hotspot_${c.s_place_key.replace(/[.,]/g, '_')}.csv`,
      detail.members.map(m => ({
        hotspot_lat: c.d_lat,
        hotspot_lng: c.d_long,
        hotspot_score: c.d_score,
        trip_no: m.i_trip_no,
        vehicle: m.s_asset_id,
        carrier: m.s_trans_name,
        driver: m.s_driver_name,
        route: m.route,
        stop_start: m.dt_start,
        stop_end: m.dt_end,
        duration_min: m.d_duration_min,
        hour: m.i_hour,
        stop_lat: m.d_lat,
        stop_lng: m.d_long,
        nearest_node: m.s_wpnt,
        nearest_node_m: m.i_wpnt_mt,
      })),
    );
  };

  const carrierMix = useMemo(
    () => (detail?.carrier_mix ?? [])
      .slice(0, 8)
      .map(c => ({ name: (c.carrier ?? 'Unknown').slice(0, 24), value: c.stops })),
    [detail],
  );

  const columns = [
    {
      key: 'd_score', label: 'Score',
      render: (r: Hotspot) => (
        <span className="font-semibold text-white">{Number(r.d_score).toFixed(1)}</span>
      ),
    },
    {
      key: 's_place_key', label: 'Location',
      render: (r: Hotspot) => (
        <div>
          <div className="font-mono text-xs text-gray-200">
            {Number(r.d_lat).toFixed(4)}, {Number(r.d_long).toFixed(4)}
          </div>
          <div className="text-[11px] text-gray-500 truncate max-w-[240px]">
            near {r.s_nearest_node ?? '—'} ({formatNumber(r.i_nearest_node_m ?? 0)} m)
          </div>
        </div>
      ),
    },
    { key: 'i_stops', label: 'Stops', render: (r: Hotspot) => formatNumber(r.i_stops) },
    {
      key: 'i_vehicles', label: 'Vehicles',
      render: (r: Hotspot) => <span className="text-cyan-400">{formatNumber(r.i_vehicles)}</span>,
    },
    {
      key: 'i_carriers', label: 'Carriers',
      render: (r: Hotspot) => <span className="text-amber-400 font-medium">{formatNumber(r.i_carriers)}</span>,
    },
    {
      key: 'd_median_dwell_min', label: 'Dwell',
      render: (r: Hotspot) => `${Math.round(Number(r.d_median_dwell_min ?? 0))} min`,
    },
    {
      key: 'd_night_share', label: 'Night',
      render: (r: Hotspot) => `${(Number(r.d_night_share ?? 0) * 100).toFixed(0)}%`,
    },
    {
      key: 'flags', label: '',
      render: (r: Hotspot) => (
        <div className="flex gap-1">
          {r.label && <Badge label={r.label.status.replace('_', ' ')} variant={labelVariant(r.label.status)} />}
          {r.b_low_support ? <Badge label="low support" variant="neutral" /> : null}
          {r.s_amenity_hint && <Badge label={r.s_amenity_hint} variant="info" />}
        </div>
      ),
    },
  ];

  const cluster = detail?.cluster;

  return (
    <PageContainer title="Pilferage Hotspots">
      <p className="text-sm text-gray-500 -mt-4 mb-6">
        Locations that attract repeated unscheduled stops across many vehicles and many carriers.
      </p>

      {/* The honest limit belongs in the product, not only the pitch. */}
      <div className="flex gap-3 items-start bg-amber-950/30 border border-amber-900/60 rounded-xl p-4 mb-6">
        <AlertTriangle className="w-5 h-5 text-amber-400 shrink-0 mt-0.5" />
        <div className="text-sm text-amber-200/90">
          <span className="font-semibold">This is an investigation queue, not an accusation.</span>{' '}
          It finds anomalous <em>stopping</em>, not theft. Motion is derived from the provider&apos;s
          status text, so traffic, breakdowns, driver rest and GPS outages all look like stops.
          Plants, consignees and named nodes are filtered out, but fuel stops and dhabas are only
          partly caught. Every row needs physical verification before it means anything.
        </div>
      </div>

      <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-4 mb-6">
        {/* The tile counts every cluster; the ranked queue hides low-support and
            amenity-adjacent ones. The drawer shows both — "205 of 279". */}
        <KPICard label="Hotspots found" value={formatNumber(kpis?.clusters ?? 0)} icon={ShieldAlert} color="red"
          drillLabel="Open the ranked queue" onDrill={() => drill('hotspots.clusters')} />
        <KPICard label="Stops clustered" value={formatNumber(kpis?.stops ?? 0)} icon={MapPin} color="blue"
          drillLabel="See the clusters by stop volume" onDrill={() => drill('hotspots.stops')} />
        <KPICard label="Top score" value={kpis?.top_score != null ? Number(kpis.top_score).toFixed(1) : '—'} icon={Crosshair} color="amber"
          drillLabel="See the highest-scoring clusters" onDrill={() => drill('hotspots.top_score')} />
        <KPICard
          label="Stop corpus"
          value={formatNumber(status?.corpus?.stops ?? 0)}
          icon={Truck}
          color="cyan"
          drillLabel="See the clusters these stops formed"
          onDrill={() => drill('hotspots.corpus_stops')}
        />
      </div>

      {/* Support disclosure: how much history the ranking rests on. */}
      {status && (
        <div className="text-xs text-gray-500 mb-6 flex flex-wrap gap-x-6 gap-y-1">
          <span>{formatNumber(status.corpus.trips ?? 0)} trips · {formatNumber(status.corpus.vehicles ?? 0)} vehicles · {formatNumber(status.corpus.carriers ?? 0)} carriers</span>
          <span>window {formatDateTime(status.corpus.first_stop)} → {formatDateTime(status.corpus.last_stop)}</span>
          <span>last built {formatDateTime(status.clusters?.last_built)}</span>
          {status.trips_pending > 0 && (
            <span className="text-amber-500">{status.trips_pending} trips pending extraction</span>
          )}
        </div>
      )}

      <div className="flex flex-wrap items-center gap-3 mb-4">
        <label className="flex items-center gap-2 text-sm text-gray-400">
          <input type="checkbox" checked={includeLowSupport}
            onChange={e => setIncludeLowSupport(e.target.checked)} className="accent-blue-500" />
          Show low-support ({kpis?.low_support ?? 0})
        </label>
        <label className="flex items-center gap-2 text-sm text-gray-400">
          <input type="checkbox" checked={includeAmenities}
            onChange={e => setIncludeAmenities(e.target.checked)} className="accent-blue-500" />
          Show fuel stops / dhabas / tolls ({kpis?.amenity_adjacent ?? 0})
        </label>
        <select value={limit} onChange={e => setLimit(Number(e.target.value))}
          className="bg-gray-900 border border-gray-800 rounded-lg px-3 py-1.5 text-sm text-gray-300">
          {[25, 50, 100, 200].map(n => <option key={n} value={n}>Top {n}</option>)}
        </select>

        <div className="ml-auto flex gap-2">
          <button onClick={() => run('extract', () => extractStopEvents(1000))}
            disabled={!!busy}
            className="flex items-center gap-2 px-3 py-1.5 text-sm rounded-lg bg-gray-800 hover:bg-gray-700 text-gray-300 disabled:opacity-50">
            <RefreshCw className={`w-4 h-4 ${busy === 'extract' ? 'animate-spin' : ''}`} />
            Extract new stops
          </button>
          <button onClick={() => run('refresh', () => refreshHotspots(true))}
            disabled={!!busy}
            className="flex items-center gap-2 px-3 py-1.5 text-sm rounded-lg bg-blue-600 hover:bg-blue-500 text-white disabled:opacity-50">
            <RefreshCw className={`w-4 h-4 ${busy === 'refresh' ? 'animate-spin' : ''}`} />
            Rebuild hotspots
          </button>
        </div>
      </div>

      <ChartCard title="Where they are" icon={MapPin} className="mb-6"
        explain="Each circle is a discovered location. Click one to open its evidence pack.">
        {loading ? <Spinner /> : (
          <HotspotMap hotspots={items} selectedId={selectedId} onSelect={setSelectedId} />
        )}
      </ChartCard>

      <ChartCard title="Investigation queue" icon={ShieldAlert} iconColor="text-red-400" className="mb-6"
        explain="Ranked by distinct carriers, distinct vehicles, isolation from any named node, dwell in the 30–60 min band, and night share.">
        <DataTable
          columns={columns}
          data={items}
          loading={loading}
          onRowClick={(r: Hotspot) => setSelectedId(r.id)}
          emptyMessage="No hotspots found. Run 'Rebuild hotspots' if the corpus has changed."
        />
      </ChartCard>

      {selectedId && (
        <div className="bg-gray-900 rounded-xl border border-gray-800 p-5">
          {detailLoading || !cluster ? <Spinner /> : (
            <>
              <div className="flex flex-wrap items-start justify-between gap-3 mb-5">
                <div>
                  <h2 className="text-lg font-semibold text-white flex items-center gap-2">
                    <Crosshair className="w-5 h-5 text-red-400" />
                    {Number(cluster.d_lat).toFixed(5)}, {Number(cluster.d_long).toFixed(5)}
                    <span className="text-sm font-normal text-gray-500">
                      score {Number(cluster.d_score).toFixed(1)}
                    </span>
                  </h2>
                  <p className="text-xs text-gray-500 mt-1">
                    near {cluster.s_nearest_node ?? '—'} ({formatNumber(cluster.i_nearest_node_m ?? 0)} m)
                    · radius {cluster.i_radius_m ?? 0} m
                    · seen {formatDateTime(cluster.dt_first_seen)} → {formatDateTime(cluster.dt_last_seen)}
                  </p>
                </div>
                <div className="flex gap-2">
                  <a href={satelliteUrl(Number(cluster.d_lat), Number(cluster.d_long))}
                    target="_blank" rel="noopener noreferrer"
                    className="flex items-center gap-2 px-3 py-1.5 text-sm rounded-lg bg-gray-800 hover:bg-gray-700 text-gray-300">
                    <ExternalLink className="w-4 h-4" /> Satellite
                  </a>
                  <button onClick={exportEvidence}
                    className="flex items-center gap-2 px-3 py-1.5 text-sm rounded-lg bg-gray-800 hover:bg-gray-700 text-gray-300">
                    <Download className="w-4 h-4" /> Evidence CSV
                  </button>
                </div>
              </div>

              <div className="grid grid-cols-2 lg:grid-cols-5 gap-3 mb-6">
                {[
                  ['Stops', formatNumber(cluster.i_stops), Clock],
                  ['Vehicles', formatNumber(cluster.i_vehicles), Truck],
                  ['Carriers', formatNumber(cluster.i_carriers), Users],
                  ['Median dwell', `${Math.round(Number(cluster.d_median_dwell_min ?? 0))} min`, Clock],
                  ['Night share', `${(Number(cluster.d_night_share ?? 0) * 100).toFixed(0)}%`, Moon],
                ].map(([label, value, Icon]: any) => (
                  <div key={label} className="bg-gray-950/60 rounded-lg border border-gray-800 p-3">
                    <div className="flex items-center gap-1.5 text-xs text-gray-500 mb-1">
                      <Icon className="w-3.5 h-3.5" /> {label}
                    </div>
                    <div className="text-lg font-semibold text-white">{value}</div>
                  </div>
                ))}
              </div>

              {/* Why this rank — every score is explainable from its components. */}
              {cluster.s_components && (
                <div className="mb-6">
                  <h3 className="text-sm font-semibold text-gray-300 mb-2">Why this rank</h3>
                  <div className="flex gap-1 h-7 rounded-lg overflow-hidden border border-gray-800">
                    {([
                      ['carriers', '#f59e0b'], ['vehicles', '#06b6d4'], ['isolation', '#8b5cf6'],
                      ['dwell', '#10b981'], ['night', '#6366f1'],
                    ] as const).map(([k, color]) => {
                      const v = Number((cluster.s_components as any)[k] ?? 0);
                      return v > 0 ? (
                        <div key={k} style={{ width: `${v}%`, background: color }}
                          className="flex items-center justify-center text-[10px] text-white/90 font-medium"
                          title={`${k}: ${v.toFixed(1)} points`}>
                          {v >= 8 ? k : ''}
                        </div>
                      ) : null;
                    })}
                    <div className="flex-1 bg-gray-950" />
                  </div>
                  <p className="text-[11px] text-gray-600 mt-1.5">
                    Contribution of each term to the {Number(cluster.d_score).toFixed(1)} score (out of 100).
                    Night share shrunk to {(Number(cluster.d_night_share_adj ?? 0) * 100).toFixed(0)}% against the fleet baseline.
                  </p>
                </div>
              )}

              <div className="grid grid-cols-1 lg:grid-cols-2 gap-6 mb-6">
                <div>
                  <h3 className="text-sm font-semibold text-gray-300 mb-3">When they stop</h3>
                  <HourStrip profile={detail!.hour_profile} />
                </div>
                <div>
                  <h3 className="text-sm font-semibold text-gray-300 mb-3">Carrier mix</h3>
                  {carrierMix.length ? <DonutChart data={carrierMix} height={200} innerRadius={45} />
                    : <p className="text-sm text-gray-600">No carrier data.</p>}
                </div>
              </div>

              <div className="mb-6">
                <h3 className="text-sm font-semibold text-gray-300 mb-2">Verdict</h3>
                <div className="flex flex-wrap gap-2 items-center">
                  <input value={labelNote} onChange={e => setLabelNote(e.target.value)}
                    placeholder="Note (optional) — what did the check find?"
                    className="flex-1 min-w-[220px] bg-gray-950 border border-gray-800 rounded-lg px-3 py-1.5 text-sm text-gray-200 placeholder-gray-600" />
                  {LABEL_OPTIONS.map(o => (
                    <button key={o.value} onClick={() => submitLabel(o.value)} disabled={!!busy}
                      className="px-3 py-1.5 text-xs rounded-lg bg-gray-800 hover:bg-gray-700 text-gray-300 disabled:opacity-50">
                      {o.label}
                    </button>
                  ))}
                </div>
                {cluster.label && (
                  <p className="text-xs text-gray-500 mt-2">
                    Current: <Badge label={cluster.label.status.replace('_', ' ')} variant={labelVariant(cluster.label.status)} />
                    {cluster.label.note ? ` — ${cluster.label.note}` : ''}
                  </p>
                )}
              </div>

              <h3 className="text-sm font-semibold text-gray-300 mb-2">
                The stops ({detail!.members.length})
              </h3>
              <DataTable
                columns={[
                  { key: 'dt_start', label: 'When', render: (m: HotspotMember) => formatDateTime(m.dt_start) },
                  { key: 'd_duration_min', label: 'Dwell', render: (m: HotspotMember) => `${Math.round(Number(m.d_duration_min))} min` },
                  { key: 's_asset_id', label: 'Vehicle' },
                  { key: 's_trans_name', label: 'Carrier', render: (m: HotspotMember) => <span className="text-amber-400">{m.s_trans_name ?? '—'}</span> },
                  { key: 'route', label: 'Route', render: (m: HotspotMember) => <span className="text-xs text-gray-400">{m.route}</span> },
                  {
                    key: 'i_trip_no', label: 'Trip',
                    render: (m: HotspotMember) => (
                      <a href={`/trips/${m.i_trip_no}/analysis`}
                        className="text-blue-400 hover:underline text-xs">{m.i_trip_no}</a>
                    ),
                  },
                ]}
                data={detail!.members}
                emptyMessage="No member stops."
              />
            </>
          )}
        </div>
      )}
    </PageContainer>
  );
}
