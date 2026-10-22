import { useState, useEffect } from 'react';
import {
  Cloud, Play, Save, History, CheckCircle, XCircle, Clock, ShieldCheck, RefreshCw,
  FileText, AlertCircle,
} from 'lucide-react';
import PageContainer from '../components/layout/PageContainer';
import ProgressBar from '../components/ui/ProgressBar';
import { usePolling } from '../hooks/usePolling';
import { useApi } from '../hooks/useApi';
import { formatNumber } from '../lib/formatters';
import {
  getSyncStatus, getSyncSettings, updateSyncSettings, runSyncNow, startBackfill, getSyncRuns,
  getSyncLogs, getDataHealth, type SyncSettings, type SyncStatus, type SyncRun, type EtlLog,
  type EtlLogEvent, type DataHealth, type FeedHealth,
} from '../services/etlSync';

const KIND_STYLE: Record<string, string> = {
  run: 'bg-blue-900/40 text-blue-300',
  auth: 'bg-purple-900/40 text-purple-300',
  trips: 'bg-emerald-900/40 text-emerald-300',
  gps: 'bg-cyan-900/40 text-cyan-300',
};

function runSummary(e: EtlLogEvent): string {
  if (e.status === 'started')
    return `window ${(e.window_start || '').slice(11, 16)}–${(e.window_end || '').slice(11, 16)}`;
  return `fetched ${e.trips_fetched ?? 0} · passed ${e.trips_passed ?? 0} · failed ${e.trips_failed ?? 0}`
    + ` · GPS for ${e.trips_with_gps ?? 0}/${e.trips_fetched ?? 0} trips (${e.gps_records ?? 0} pts`
    + `${e.gps_deferred ? `, ${e.gps_deferred} deferred` : ''})`;
}

function LogRow({ e }: { e: EtlLogEvent }) {
  const [open, setOpen] = useState(false);
  // Same rule as the backend "errors only" filter (etl_log.read_events).
  const isErr = !!e.error || (e.status != null && !['200', 'ok', 'started', 'partial'].includes(String(e.status)));
  const hasDetail = e.payload != null || e.params != null || e.error != null;
  const isRun = e.kind === 'run';
  return (
    <>
      <tr className={`border-b border-gray-800/50 ${hasDetail ? 'cursor-pointer hover:bg-gray-800/30' : ''}`}
        onClick={() => hasDetail && setOpen(o => !o)}>
        <td className="py-1.5 pr-3 text-gray-400 whitespace-nowrap font-mono text-xs">{(e.ts || '').slice(11, 19)}</td>
        <td className="py-1.5 pr-3"><span className={`px-1.5 py-0.5 rounded text-[10px] font-medium ${KIND_STYLE[e.kind] || 'bg-gray-800 text-gray-300'}`}>{e.kind}{e.detail ? `:${e.detail}` : ''}</span></td>
        <td className="py-1.5 pr-3 text-gray-400 font-mono text-xs">{e.method || ''}</td>
        <td className={`py-1.5 pr-3 text-xs ${isRun ? 'text-gray-300' : 'text-gray-400 truncate max-w-[280px]'}`}>{isRun ? runSummary(e) : (e.url || '')}</td>
        <td className="py-1.5 pr-3 text-right">
          <span className={`text-xs font-medium ${isErr ? 'text-red-400' : 'text-emerald-400'}`}>{e.status ?? '—'}</span>
        </td>
        <td className="py-1.5 pr-3 text-right text-gray-500 text-xs whitespace-nowrap">{e.elapsed_ms != null ? `${e.elapsed_ms}ms` : ''}</td>
      </tr>
      {open && hasDetail && (
        <tr className="bg-gray-950/60">
          <td colSpan={6} className="px-3 py-2">
            {e.error && <div className="text-red-400 text-xs mb-1"><AlertCircle className="w-3 h-3 inline mr-1" />{e.error}</div>}
            {e.payload != null && <pre className="text-[11px] text-gray-400 overflow-x-auto">payload: {JSON.stringify(e.payload)}</pre>}
            {e.params != null && <pre className="text-[11px] text-gray-400 overflow-x-auto">params: {JSON.stringify(e.params)}</pre>}
          </td>
        </tr>
      )}
    </>
  );
}

function fmtDt(s?: string | null) {
  if (!s) return '—';
  const d = new Date(s);
  return isNaN(d.getTime()) ? s : d.toLocaleString();
}

function Stat({ label, value, tone = 'text-gray-200' }: { label: string; value: React.ReactNode; tone?: string }) {
  return (
    <div>
      <span className="text-gray-500 block text-xs">{label}</span>
      <span className={`${tone} text-sm font-medium`}>{value}</span>
    </div>
  );
}

const HEALTH_TONE: Record<string, string> = {
  ok: 'bg-emerald-900/40 text-emerald-400 border-emerald-800',
  stale: 'bg-amber-900/30 text-amber-300 border-amber-800',
  failing: 'bg-red-900/30 text-red-400 border-red-800',
  off: 'bg-gray-800 text-gray-400 border-gray-700',
};

function age(min: number | null) {
  if (min == null) return 'no data yet';
  if (min < 90) return `${min} min old`;
  if (min < 48 * 60) return `${Math.round(min / 60)} h old`;
  return `${Math.round(min / 1440)} days old`;
}

function FeedLine({ name, f }: { name: string; f: FeedHealth }) {
  return (
    <div className="flex items-start gap-3 text-sm">
      <span className={`px-2 py-0.5 rounded-full text-xs border ${HEALTH_TONE[f.state]}`}>{f.state}</span>
      <div className="min-w-0">
        <span className="text-gray-200 font-medium">{name}</span>
        {f.enabled ? (
          <span className="text-gray-400"> · data {age(f.data_age_minutes)} · every {f.interval_minutes} min
            {f.consecutive_failed_runs > 0 && <span className="text-red-400"> · {f.consecutive_failed_runs} failed runs in a row</span>}
            {!!f.last_run?.gps_deferred && <span> · {f.last_run.gps_deferred} GPS fetches deferred</span>}
          </span>
        ) : <span className="text-gray-500"> · schedule off</span>}
        {f.last_run?.error && f.state !== 'ok' && (
          <div className="text-xs text-red-400/90 truncate" title={f.last_run.error}>{f.last_run.error}</div>
        )}
      </div>
    </div>
  );
}

/** Go-live status page (/api/v1/health/data): is the ETL keeping the dashboards current? */
function DataHealthCard() {
  const h = usePolling<DataHealth>(() => getDataHealth(), 30000, true);
  if (!h) return null;
  const failed = h.schema?.failed || [];
  return (
    <div className={`rounded-xl border p-4 mb-5 ${HEALTH_TONE[h.status]}`}>
      <div className="flex items-center justify-between mb-3">
        <div className="flex items-center gap-2">
          {h.status === 'ok' ? <CheckCircle className="w-5 h-5" /> : <AlertCircle className="w-5 h-5" />}
          <h2 className="text-base font-semibold text-white">Data health: {h.status}</h2>
        </div>
        <span className="text-xs text-gray-400">checked {fmtDt(h.checked_at)}</span>
      </div>
      <div className="space-y-2">
        <FeedLine name="Zonal" f={h.feeds.zonal} />
        <FeedLine name="Local" f={h.feeds.local} />
      </div>
      <div className="mt-3 flex flex-wrap gap-x-6 gap-y-1 text-xs text-gray-400">
        <span>Trips waiting for GPS KPIs (2 days): <b className={h.trips_missing_gps_kpis_2d ? 'text-amber-300' : 'text-gray-200'}>{formatNumber(h.trips_missing_gps_kpis_2d)}</b></span>
        <span>Last GPS purge: <b className="text-gray-200">{h.last_gps_purge ? `${fmtDt(h.last_gps_purge.at)}${h.last_gps_purge.error ? ' (error)' : ''}` : 'not yet'}</b></span>
        <span>Last backup: <b className="text-gray-200">{h.last_backup ? `${fmtDt(h.last_backup.at)}${h.last_backup.error ? ' (error)' : ''}` : 'not yet'}</b></span>
        <span>Schema: <b className={failed.length ? 'text-red-400' : 'text-gray-200'}>{h.schema?.status || 'unknown'}</b></span>
      </div>
      {failed.length > 0 && (
        <div className="mt-2 text-xs text-red-400">
          {failed.map(f => <div key={f.file} className="truncate" title={f.error}>{f.file}: {f.error}</div>)}
        </div>
      )}
    </div>
  );
}

export default function EtlSync() {
  const { data: initial } = useApi<SyncSettings>(() => getSyncSettings());
  const status = usePolling<SyncStatus>(() => getSyncStatus(), 4000, true);
  const runsResp = usePolling<{ runs: SyncRun[] }>(() => getSyncRuns(10), 5000, true);
  const runs = runsResp?.runs || [];
  const [logKind, setLogKind] = useState('');
  const [logErrorsOnly, setLogErrorsOnly] = useState(false);
  const logResp = usePolling<EtlLog>(() => getSyncLogs(300, logKind, logErrorsOnly), 4000, true);
  const logEvents = logResp?.events || [];

  // Editable schedule form (seeded once from the server)
  const [form, setForm] = useState<SyncSettings | null>(null);
  useEffect(() => { if (initial && !form) setForm(initial); }, [initial]);

  const [saving, setSaving] = useState(false);
  const [saveMsg, setSaveMsg] = useState<{ ok: boolean; text: string } | null>(null);
  const [running, setRunning] = useState(false);

  // Backfill form
  const [bf, setBf] = useState({ from_date: '', to_date: '', chunk_days: 1 });
  const [bfMsg, setBfMsg] = useState<{ ok: boolean; text: string } | null>(null);

  const ready = status?.ready ?? initial?.ready ?? false;
  const backfill = status?.backfill;
  const bfRunning = backfill?.status === 'running';

  const saveSettings = async () => {
    if (!form) return;
    setSaving(true); setSaveMsg(null);
    try {
      await updateSyncSettings({
        enabled: form.enabled,
        interval_minutes: Number(form.interval_minutes),
        lookback_minutes: Number(form.lookback_minutes),
        entity_ids: form.entity_ids,
      });
      setSaveMsg({ ok: true, text: 'Schedule saved and applied.' });
    } catch (e: any) {
      setSaveMsg({ ok: false, text: e?.response?.data?.detail || e.message || 'Save failed' });
    } finally { setSaving(false); }
  };

  const triggerRun = async () => {
    setRunning(true);
    try { await runSyncNow(); } finally { setTimeout(() => setRunning(false), 1500); }
  };

  const triggerBackfill = async () => {
    setBfMsg(null);
    if (!bf.from_date || !bf.to_date) { setBfMsg({ ok: false, text: 'Pick a from and to date.' }); return; }
    try {
      const res = await startBackfill(bf.from_date, bf.to_date, Number(bf.chunk_days) || 1);
      setBfMsg({ ok: res.data.status === 'started', text: res.data.message || res.data.status });
    } catch (e: any) {
      setBfMsg({ ok: false, text: e?.response?.data?.detail || e.message || 'Backfill failed' });
    }
  };

  const lr = status?.last_run;

  return (
    <PageContainer title="ETL — Scheduled API Sync">
      {!ready && (
        <div className="mb-5 rounded-xl border border-amber-800 bg-amber-900/20 text-amber-300 p-4 text-sm">
          TMS source API is not fully configured. Set <code>TMS_AUTH_URL</code>, <code>TMS_API_BASE_URL</code>,
          <code> TMS_USERNAME</code>, <code>TMS_AUTH_KEY</code> and <code>TMS_ENTITY_IDS</code> in <code>.env</code>.
        </div>
      )}

      <DataHealthCard />

      {/* ---- Live status ---- */}
      <div className="bg-gray-900 rounded-xl border border-gray-800 p-5 mb-5">
        <div className="flex items-center justify-between mb-4">
          <div className="flex items-center gap-2">
            <Cloud className="w-5 h-5 text-blue-400" />
            <h2 className="text-lg font-semibold text-white">Status</h2>
          </div>
          <div className="flex items-center gap-2">
            {status?.running && (
              <span className="flex items-center gap-1.5 text-xs text-blue-400">
                <RefreshCw className="w-3.5 h-3.5 animate-spin" /> running
              </span>
            )}
            <span className={`text-xs px-2 py-1 rounded-full ${status?.enabled ? 'bg-emerald-900/40 text-emerald-400' : 'bg-gray-800 text-gray-400'}`}>
              {status?.enabled ? 'Schedule ON' : 'Schedule OFF'}
            </span>
          </div>
        </div>
        <div className="grid grid-cols-2 md:grid-cols-4 gap-4">
          <Stat label="Next scheduled run" value={fmtDt(status?.next_scheduled_run)} />
          <Stat label="Watermark (last synced)" value={fmtDt(status?.watermark)} />
          <Stat label="Interval" value={`${status?.interval_minutes ?? '—'} min`} />
          <Stat label="Entities" value={(status?.entity_ids || []).join(', ') || '—'} />
          <Stat
            label="Auth"
            value={status?.auth?.authenticated && status.auth.access_expired
              ? <span className="text-amber-400">token expired (renewed on next call)</span>
              : status?.auth?.authenticated
              ? <span className="flex items-center gap-1"><ShieldCheck className="w-3.5 h-3.5 text-emerald-400" /> token valid</span>
              : 'not authenticated'}
            tone="text-gray-300"
          />
          <Stat label="Token expires" value={fmtDt(status?.auth?.access_expires_at)} />
          <Stat label="Lookback overlap" value={`${status?.lookback_minutes ?? '—'} min`} />
          <Stat label="Ready" value={ready ? 'yes' : 'no'} tone={ready ? 'text-emerald-400' : 'text-amber-400'} />
        </div>

        {lr && lr.status && lr.status !== 'never' && (
          <div className="mt-4 pt-4 border-t border-gray-800">
            <div className="flex items-center gap-2 mb-2 text-xs text-gray-500 uppercase tracking-wider">
              <History className="w-3.5 h-3.5" /> Last run ({lr.trigger})
            </div>
            {lr.status === 'error' ? (
              <p className="text-red-400 text-sm">{lr.error}</p>
            ) : (
              <div className="grid grid-cols-2 md:grid-cols-5 gap-4">
                <Stat label="Trips upserted" value={formatNumber(lr.trips_upserted || 0)} tone="text-emerald-400" />
                <Stat label="GPS inserted" value={formatNumber(lr.gps_inserted || 0)} tone="text-emerald-400" />
                <Stat label="GPS dup-skipped" value={formatNumber(lr.gps_skipped || 0)} tone="text-amber-400" />
                <Stat label="Blocks" value={formatNumber(lr.blocks_fetched || 0)} />
                <Stat label="Elapsed" value={`${Math.round(lr.elapsed_seconds || 0)}s`} />
              </div>
            )}
          </div>
        )}

        <div className="mt-4">
          <button onClick={triggerRun} disabled={!ready || running || status?.running}
            className="flex items-center gap-1.5 px-3 py-1.5 bg-blue-600 hover:bg-blue-700 text-white rounded-lg text-xs font-medium disabled:opacity-50">
            <Play className="w-3.5 h-3.5" /> Run sync now
          </button>
        </div>
      </div>

      {/* ---- Recent runs ---- */}
      <div className="bg-gray-900 rounded-xl border border-gray-800 p-5 mb-5">
        <div className="flex items-center gap-2 mb-4">
          <History className="w-5 h-5 text-blue-400" />
          <h2 className="text-lg font-semibold text-white">Last 10 Runs</h2>
          <span className="text-xs text-gray-500">rows upserted per table (a trip re-synced in two runs counts in both); backfills not listed</span>
        </div>
        {runs.length === 0 ? (
          <p className="text-gray-500 text-sm">No runs yet — trigger one with “Run sync now”, or wait for the next scheduled run.</p>
        ) : (
          <div className="overflow-x-auto">
            <table className="w-full text-sm">
              <thead>
                <tr className="text-left text-xs text-gray-500 uppercase tracking-wider border-b border-gray-800">
                  <th className="py-2 pr-4 font-medium">Started</th>
                  <th className="py-2 pr-4 font-medium">Trigger</th>
                  <th className="py-2 pr-4 font-medium">Status</th>
                  <th className="py-2 pr-4 font-medium text-right">tta_trips</th>
                  <th className="py-2 pr-4 font-medium text-right">tta_trip_gps</th>
                  <th className="py-2 pr-4 font-medium text-right">dup-skipped</th>
                  <th className="py-2 pr-4 font-medium text-right">GPS deferred</th>
                  <th className="py-2 pr-4 font-medium text-right">took</th>
                </tr>
              </thead>
              <tbody>
                {runs.map(r => (
                  <tr key={r.id} className="border-b border-gray-800/50 hover:bg-gray-800/30">
                    <td className="py-2 pr-4 text-gray-300 whitespace-nowrap">{fmtDt(r.started_at || r.created_at)}</td>
                    <td className="py-2 pr-4 text-gray-400">{r.trigger_type}</td>
                    <td className="py-2 pr-4">
                      <span className={`px-2 py-0.5 rounded-full text-xs ${
                        r.status === 'ok' ? 'bg-emerald-900/40 text-emerald-400'
                        : r.status === 'partial' ? 'bg-amber-900/40 text-amber-400'
                        : 'bg-red-900/40 text-red-400'}`}
                        title={r.status === 'partial' ? 'Some GPS deferred — window will be retried automatically' : undefined}>
                        {r.status}
                      </span>
                    </td>
                    <td className="py-2 pr-4 text-right text-emerald-400 font-medium">{formatNumber(r.trips_upserted)}</td>
                    <td className="py-2 pr-4 text-right text-emerald-400 font-medium">{formatNumber(r.gps_inserted)}</td>
                    <td className="py-2 pr-4 text-right text-amber-400">{formatNumber(r.gps_skipped)}</td>
                    <td className={`py-2 pr-4 text-right ${r.gps_failed > 0 ? 'text-amber-400 font-medium' : 'text-gray-500'}`}>{formatNumber(r.gps_failed || 0)}</td>
                    <td className="py-2 pr-4 text-right text-gray-400 whitespace-nowrap">{r.elapsed_seconds != null ? `${Math.round(r.elapsed_seconds)}s` : '—'}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </div>

      {/* ---- Schedule config ---- */}
      <div className="bg-gray-900 rounded-xl border border-gray-800 p-5 mb-5">
        <div className="flex items-center gap-2 mb-4">
          <Clock className="w-5 h-5 text-blue-400" />
          <h2 className="text-lg font-semibold text-white">Schedule</h2>
        </div>
        {form && (
          <div className="grid grid-cols-1 md:grid-cols-4 gap-4 items-end">
            <label className="flex items-center gap-2 text-sm text-gray-300">
              <input type="checkbox" checked={form.enabled}
                onChange={e => setForm({ ...form, enabled: e.target.checked })}
                className="w-4 h-4 accent-blue-600" />
              Enable scheduled sync
            </label>
            <div>
              <label className="text-xs text-gray-500 block mb-1">Interval (minutes)</label>
              <input type="number" min={1} value={form.interval_minutes}
                onChange={e => setForm({ ...form, interval_minutes: Number(e.target.value) })}
                className="w-full bg-gray-800 border border-gray-700 rounded-lg px-3 py-1.5 text-sm text-gray-200" />
              <span className="text-[11px] text-gray-600">60 = hourly</span>
            </div>
            <div>
              <label className="text-xs text-gray-500 block mb-1">Lookback overlap (minutes)</label>
              <input type="number" min={0} value={form.lookback_minutes}
                onChange={e => setForm({ ...form, lookback_minutes: Number(e.target.value) })}
                className="w-full bg-gray-800 border border-gray-700 rounded-lg px-3 py-1.5 text-sm text-gray-200" />
            </div>
            <div>
              <label className="text-xs text-gray-500 block mb-1">Entity IDs (comma-separated)</label>
              <input type="text" value={form.entity_ids.join(', ')}
                onChange={e => setForm({ ...form, entity_ids: e.target.value.split(',').map(x => Number(x.trim())).filter(n => !isNaN(n)) })}
                className="w-full bg-gray-800 border border-gray-700 rounded-lg px-3 py-1.5 text-sm text-gray-200"
                placeholder="e.g. 540" />
              <span className="text-[11px] text-gray-600">blank = use .env TMS_ENTITY_IDS</span>
            </div>
          </div>
        )}
        <div className="mt-4 flex items-center gap-3">
          <button onClick={saveSettings} disabled={saving || !form}
            className="flex items-center gap-1.5 px-3 py-1.5 bg-emerald-600 hover:bg-emerald-700 text-white rounded-lg text-xs font-medium disabled:opacity-50">
            <Save className="w-3.5 h-3.5" /> Save & apply
          </button>
          {saveMsg && (
            <span className={`flex items-center gap-1.5 text-xs ${saveMsg.ok ? 'text-emerald-400' : 'text-red-400'}`}>
              {saveMsg.ok ? <CheckCircle className="w-3.5 h-3.5" /> : <XCircle className="w-3.5 h-3.5" />}
              {saveMsg.text}
            </span>
          )}
        </div>
      </div>

      {/* ---- Backfill ---- */}
      <div className="bg-gray-900 rounded-xl border border-gray-800 p-5">
        <div className="flex items-center gap-2 mb-1">
          <History className="w-5 h-5 text-blue-400" />
          <h2 className="text-lg font-semibold text-white">Bounded Backfill</h2>
        </div>
        <p className="text-xs text-gray-500 mb-4">
          Pull a historical date range in day-sized chunks. Safe to re-run — duplicates are skipped.
          Does not affect the live schedule watermark.
        </p>
        <div className="grid grid-cols-1 md:grid-cols-4 gap-4 items-end">
          <div>
            <label className="text-xs text-gray-500 block mb-1">From date</label>
            <input type="date" value={bf.from_date} onChange={e => setBf({ ...bf, from_date: e.target.value })}
              className="w-full bg-gray-800 border border-gray-700 rounded-lg px-3 py-1.5 text-sm text-gray-200" />
          </div>
          <div>
            <label className="text-xs text-gray-500 block mb-1">To date</label>
            <input type="date" value={bf.to_date} onChange={e => setBf({ ...bf, to_date: e.target.value })}
              className="w-full bg-gray-800 border border-gray-700 rounded-lg px-3 py-1.5 text-sm text-gray-200" />
          </div>
          <div>
            <label className="text-xs text-gray-500 block mb-1">Chunk size (days)</label>
            <input type="number" min={1} value={bf.chunk_days} onChange={e => setBf({ ...bf, chunk_days: Number(e.target.value) })}
              className="w-full bg-gray-800 border border-gray-700 rounded-lg px-3 py-1.5 text-sm text-gray-200" />
          </div>
          <button onClick={triggerBackfill} disabled={!ready || bfRunning || status?.running}
            className="flex items-center justify-center gap-1.5 px-3 py-2 bg-blue-600 hover:bg-blue-700 text-white rounded-lg text-xs font-medium disabled:opacity-50">
            <Play className="w-3.5 h-3.5" /> Start backfill
          </button>
        </div>
        {bfMsg && (
          <p className={`mt-3 text-xs ${bfMsg.ok ? 'text-emerald-400' : 'text-red-400'}`}>{bfMsg.text}</p>
        )}
        {backfill && backfill.status !== 'never' && (
          <div className="mt-4 pt-4 border-t border-gray-800">
            <ProgressBar percent={backfill.percent || 0} label={`Backfill (${backfill.chunks_done || 0}/${backfill.total_chunks || 0} chunks)`} color="bg-blue-500" />
            <div className="grid grid-cols-2 md:grid-cols-4 gap-4 mt-3">
              <Stat label="Status" value={backfill.status} tone={backfill.status === 'error' ? 'text-red-400' : 'text-gray-200'} />
              <Stat label="Trips upserted" value={formatNumber(backfill.trips_upserted || 0)} tone="text-emerald-400" />
              <Stat label="GPS inserted" value={formatNumber(backfill.gps_inserted || 0)} tone="text-emerald-400" />
              <Stat label="GPS dup-skipped" value={formatNumber(backfill.gps_skipped || 0)} tone="text-amber-400" />
            </div>
            {backfill.errors && backfill.errors.length > 0 && (
              <p className="text-red-400 text-xs mt-2">{backfill.errors.length} chunk error(s): {backfill.errors[0]}</p>
            )}
          </div>
        )}
      </div>

      {/* ---- ETL event log (today only) ---- */}
      <div className="bg-gray-900 rounded-xl border border-gray-800 p-5 mt-5">
        <div className="flex items-center justify-between mb-1 flex-wrap gap-2">
          <div className="flex items-center gap-2">
            <FileText className="w-5 h-5 text-blue-400" />
            <h2 className="text-lg font-semibold text-white">ETL Log</h2>
            <span className="text-xs text-gray-500">today only · {logResp?.total ?? 0} events</span>
          </div>
          <div className="flex items-center gap-2 text-xs">
            {['', 'run', 'auth', 'trips', 'gps'].map(k => (
              <button key={k || 'all'} onClick={() => setLogKind(k)}
                className={`px-2 py-1 rounded ${logKind === k ? 'bg-blue-600 text-white' : 'bg-gray-800 text-gray-400 hover:text-gray-200'}`}>
                {k || 'all'}
              </button>
            ))}
            <label className="flex items-center gap-1 text-gray-400 ml-1 cursor-pointer">
              <input type="checkbox" checked={logErrorsOnly} onChange={e => setLogErrorsOnly(e.target.checked)} className="accent-red-600" />
              errors only
            </label>
          </div>
        </div>
        <p className="text-[11px] text-gray-600 mb-3">Each external call's payload (secrets masked), time, response status and exception. Click a row for payload detail. {logResp?.file && <span className="font-mono">{logResp.file}</span>}</p>
        {logEvents.length === 0 ? (
          <p className="text-gray-500 text-sm">No events today yet.</p>
        ) : (
          <div className="overflow-x-auto max-h-[420px] overflow-y-auto">
            <table className="w-full text-sm">
              <thead className="sticky top-0 bg-gray-900">
                <tr className="text-left text-xs text-gray-500 uppercase tracking-wider border-b border-gray-800">
                  <th className="py-2 pr-3 font-medium">Time</th>
                  <th className="py-2 pr-3 font-medium">Kind</th>
                  <th className="py-2 pr-3 font-medium">Method</th>
                  <th className="py-2 pr-3 font-medium">URL / summary</th>
                  <th className="py-2 pr-3 font-medium text-right">Status</th>
                  <th className="py-2 pr-3 font-medium text-right">Elapsed</th>
                </tr>
              </thead>
              <tbody>
                {logEvents.map((e, i) => <LogRow key={`${e.ts}-${i}`} e={e} />)}
              </tbody>
            </table>
          </div>
        )}
      </div>
    </PageContainer>
  );
}
