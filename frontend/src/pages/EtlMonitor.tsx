import { useState } from 'react';
import {
  Activity, Play, Square, OctagonX, Pause, PlayCircle, Power, RotateCcw, RefreshCw,
  CheckCircle, AlertCircle, ShieldCheck,
} from 'lucide-react';
import PageContainer from '../components/layout/PageContainer';
import ProgressBar from '../components/ui/ProgressBar';
import { usePolling } from '../hooks/usePolling';
import { formatNumber } from '../lib/formatters';
import {
  getEtlOverview, getEtlRuns, getCheckDays, getMissing, feedAction, stopFeed, saveFeedSettings,
  replayRun, reconcileNow, retryMissing,
  type Feed, type FeedOverview, type EtlOverview, type EtlRun, type CheckDay, type MissingRecord,
} from '../services/etlMonitor';

const FEED_LABEL: Record<Feed, string> = { zonal: 'Zonal (long-haul)', local: 'Local (in-plant)' };

const TONE: Record<string, string> = {
  ok: 'bg-emerald-900/40 text-emerald-400', match: 'bg-emerald-900/40 text-emerald-400',
  running: 'bg-blue-900/40 text-blue-300', idle: 'bg-gray-800 text-gray-300',
  partial: 'bg-amber-900/30 text-amber-300', mismatch: 'bg-amber-900/30 text-amber-300',
  paused: 'bg-amber-900/30 text-amber-300', stopped: 'bg-gray-800 text-gray-300',
  error: 'bg-red-900/30 text-red-400', disabled: 'bg-gray-800 text-gray-500',
  'not configured': 'bg-red-900/30 text-red-400',
};

const Badge = ({ s }: { s: string }) => (
  <span className={`px-2 py-0.5 rounded-full text-xs font-medium whitespace-nowrap ${TONE[s] || 'bg-gray-800 text-gray-300'}`}>{s}</span>
);

function fmt(s?: string | null) {
  if (!s) return '—';
  const d = new Date(s);
  return isNaN(d.getTime()) ? s : d.toLocaleString([], { day: '2-digit', month: 'short', hour: '2-digit', minute: '2-digit' });
}

function age(min: number | null) {
  if (min == null) return 'no data yet';
  if (min < 90) return `${min} min old`;
  if (min < 48 * 60) return `${Math.round(min / 60)} h old`;
  return `${Math.round(min / 1440)} days old`;
}

function feedState(f: FeedOverview) {
  if (!f.ready) return 'not configured';
  if (f.running) return 'running';
  if (!f.enabled) return 'disabled';
  if (f.paused) return 'paused';
  return 'idle';
}

/** "eTrans 53 → stored 53 · missing 0" for a run row; null = not reconciled. */
function reconLine(r: EtlRun | null) {
  if (!r || r.i_upstream_records == null) return null;
  return { up: r.i_upstream_records, stored: r.i_stored_records ?? 0, missing: r.i_missing_records ?? 0 };
}

function Btn({ onClick, disabled, icon: Icon, label, tone = 'gray', title }: {
  onClick: () => void; disabled?: boolean; icon: typeof Play; label: string; tone?: 'gray' | 'blue' | 'red' | 'amber'; title?: string;
}) {
  const tones = {
    gray: 'bg-gray-800 text-gray-200 hover:bg-gray-700', blue: 'bg-blue-600 text-white hover:bg-blue-500',
    red: 'bg-red-900/60 text-red-200 hover:bg-red-800', amber: 'bg-amber-900/50 text-amber-200 hover:bg-amber-800/70',
  };
  return (
    <button onClick={onClick} disabled={disabled} title={title}
      className={`flex items-center gap-1.5 px-3 py-1.5 text-xs rounded-lg disabled:opacity-40 disabled:cursor-not-allowed ${tones[tone]}`}>
      <Icon className="w-3.5 h-3.5" /> {label}
    </button>
  );
}

function FeedCard({ feed, f, busy, act }: {
  feed: Feed; f: FeedOverview; busy: boolean; act: (label: string, p: Promise<{ data: { status: string } }>) => Promise<boolean>;
}) {
  const [interval, setInterval_] = useState<string>('');
  const state = feedState(f);
  const lr = f.last_run;
  const rc = reconLine(lr);
  const p = f.progress;
  const pct = p?.records_total ? Math.round(((p.records_done ?? 0) / p.records_total) * 100) : undefined;
  return (
    <div className="bg-gray-900 rounded-xl border border-gray-800 p-5 flex flex-col gap-4">
      <div className="flex items-center justify-between">
        <h2 className="text-base font-semibold text-white">{FEED_LABEL[feed]}</h2>
        <Badge s={state} />
      </div>

      {f.running && p ? (
        <div className="rounded-lg bg-blue-950/30 border border-blue-900/40 p-3 text-sm">
          <div className="text-blue-200">{p.kind} · {p.phase}{p.stop_requested ? ` · ${p.stop_requested} requested` : ''}</div>
          {pct !== undefined && <div className="mt-2"><ProgressBar percent={pct} /></div>}
          <div className="text-xs text-gray-400 mt-1">started {fmt(p.started_at)}{p.window_start ? ` · window ${fmt(p.window_start)} → ${fmt(p.window_end)}` : ''}</div>
        </div>
      ) : null}

      <dl className="grid grid-cols-2 gap-x-4 gap-y-1.5 text-sm">
        <dt className="text-gray-500">Data</dt><dd className="text-gray-200">{age(f.data_age_minutes)}</dd>
        <dt className="text-gray-500">Next run</dt><dd className="text-gray-200">{f.enabled && !f.paused ? fmt(f.next_run) : '—'}</dd>
        <dt className="text-gray-500">Every</dt><dd className="text-gray-200">{f.interval_minutes} min</dd>
        <dt className="text-gray-500">Last run</dt>
        <dd className="text-gray-200 flex items-center gap-2">{lr ? <><Badge s={lr.status} /> {fmt(lr.finished_at || lr.started_at)}</> : '—'}</dd>
        <dt className="text-gray-500">Last run vs eTrans</dt>
        <dd className={rc && rc.missing ? 'text-amber-300' : 'text-gray-200'}>
          {rc ? `eTrans ${formatNumber(rc.up)} → stored ${formatNumber(rc.stored)} · missing ${rc.missing}` : 'not reconciled'}
        </dd>
        <dt className="text-gray-500">Daily check ({f.check.days} days)</dt>
        <dd className={f.check.mismatched || f.check.errors ? 'text-amber-300' : 'text-gray-200'}>
          {f.check.days ? `${f.check.matched} match · ${f.check.mismatched} mismatch · ${f.check.errors} error` : 'not run yet'}
        </dd>
        <dt className="text-gray-500">Records not stored</dt>
        <dd className={f.missing_open ? 'text-amber-300 font-medium' : 'text-gray-200'}>{f.missing_open}</dd>
      </dl>
      {lr?.error && lr.status !== 'ok' && <p className="text-xs text-red-400/90 truncate" title={lr.error}>{lr.error}</p>}

      <div className="flex flex-wrap gap-2">
        <Btn icon={Play} label="Run now" tone="blue" disabled={busy || !f.ready || !f.enabled}
          onClick={() => act(`${FEED_LABEL[feed]}: run`, feedAction(feed, 'run'))} />
        <Btn icon={Square} label="Stop" disabled={!f.running}
          title="Finish the current batch, then stop. The next run redoes the window."
          onClick={() => act(`${FEED_LABEL[feed]}: stop`, stopFeed(feed, false))} />
        <Btn icon={OctagonX} label="Force stop" tone="red" disabled={!f.running}
          title="Abandon the current batch at the next eTrans call (within a minute)."
          onClick={() => { if (window.confirm('Force stop: abandon the batch being fetched now?')) act(`${FEED_LABEL[feed]}: force stop`, stopFeed(feed, true)); }} />
        {f.paused
          ? <Btn icon={PlayCircle} label="Resume" tone="amber" disabled={!f.enabled}
              onClick={() => act(`${FEED_LABEL[feed]}: resume`, feedAction(feed, 'resume'))} />
          : <Btn icon={Pause} label="Pause" disabled={!f.enabled}
              title="Hold the schedule; a running load stops after its batch."
              onClick={() => act(`${FEED_LABEL[feed]}: pause`, feedAction(feed, 'pause'))} />}
        {f.enabled
          ? <Btn icon={Power} label="Disable" tone="red"
              onClick={() => { if (window.confirm(`Disable the ${FEED_LABEL[feed]} feed? It stops loading until enabled.`)) act(`${FEED_LABEL[feed]}: disable`, feedAction(feed, 'disable')); }} />
          : <Btn icon={Power} label="Enable" tone="blue" disabled={!f.ready}
              onClick={() => act(`${FEED_LABEL[feed]}: enable`, feedAction(feed, 'enable'))} />}
      </div>
      <div className="flex items-center gap-2 text-xs text-gray-400">
        Run every
        <input type="number" min={1} max={10080} placeholder={String(f.interval_minutes)} value={interval}
          onChange={e => setInterval_(e.target.value)}
          className="w-20 bg-gray-950 border border-gray-700 rounded px-2 py-1 text-gray-200" />
        min
        <button disabled={!interval} onClick={() => { act(`${FEED_LABEL[feed]}: interval`, saveFeedSettings(feed, { interval_minutes: Number(interval) }))
            .then(ok => { if (ok) setInterval_(''); }); }}
          className="px-2 py-1 rounded bg-gray-800 text-gray-200 hover:bg-gray-700 disabled:opacity-40">Save</button>
      </div>
    </div>
  );
}

/** FastAPI's detail: a string, or a list of validation errors (a 422). */
function errText(e: { response?: { data?: { detail?: unknown } }; message?: string }) {
  const d = e?.response?.data?.detail;
  if (typeof d === 'string') return d;
  if (Array.isArray(d)) return d.map((x: { msg?: string }) => x?.msg ?? JSON.stringify(x)).join('; ');
  return e?.message ?? 'request failed';
}

export default function EtlMonitor() {
  // Bumped after every action, so the page shows its effect at once instead of
  // at the next poll (a second click otherwise read "already running").
  const [tick, setTick] = useState(0);
  const ov = usePolling<EtlOverview>(() => getEtlOverview(), 4000, true, tick);
  const runs = usePolling<{ runs: EtlRun[] }>(() => getEtlRuns(40), 6000, true, tick)?.runs ?? [];
  const checks = usePolling<{ days: CheckDay[] }>(() => getCheckDays(31), 15000, true, tick)?.days ?? [];
  const missing = usePolling<{ records: MissingRecord[] }>(() => getMissing('open'), 10000, true, tick)?.records ?? [];
  const [msg, setMsg] = useState<{ ok: boolean; text: string } | null>(null);
  const busy = !!ov?.busy;

  const act = (label: string, p: Promise<{ data: { status: string; [k: string]: unknown } }>) => {
    setMsg({ ok: true, text: `${label}…` });
    return p.then(r => {
      const s = r.data.status;
      const ok = !['already_running', 'not_running', 'not_configured', 'error'].includes(s);
      setMsg({ ok, text: `${label}: ${s.replace(/_/g, ' ')}` });
      return ok;
    }).catch(e => { setMsg({ ok: false, text: `${label}: ${errText(e)}` }); return false; })
      .finally(() => { setTick(t => t + 1); setTimeout(() => setTick(t => t + 1), 1500); });
  };

  return (
    <PageContainer title="ETL Monitor">
      <p className="text-sm text-gray-400 -mt-2 mb-4 max-w-4xl">
        Every record eTrans returns is either stored or listed below with the reason. Each run is
        counted against eTrans, and every night the last {ov?.reconcile_days ?? 30} departure days of
        each feed are re-counted and anything missing is loaded again.
      </p>

      {msg && (
        <div className={`mb-4 rounded-lg px-3 py-2 text-sm flex items-center gap-2 ${msg.ok ? 'bg-gray-900 text-gray-200 border border-gray-800' : 'bg-red-950/40 text-red-300 border border-red-900/50'}`}>
          {msg.ok ? <CheckCircle className="w-4 h-4 text-emerald-400" /> : <AlertCircle className="w-4 h-4" />} {msg.text}
        </div>
      )}

      {ov && ov.active?.kind && !['ZONAL', 'LOCAL'].includes(ov.active.feed || '') && (
        <div className="mb-4 rounded-lg bg-blue-950/30 border border-blue-900/40 px-3 py-2 text-sm text-blue-200 flex items-center gap-2">
          <RefreshCw className="w-4 h-4 animate-spin" /> {ov.active.kind} running (both feeds) · {ov.active.phase}
          <button onClick={() => act('Stop', stopFeed('zonal', false))} className="ml-auto text-xs underline">Stop</button>
        </div>
      )}

      <div className="grid grid-cols-1 lg:grid-cols-2 gap-5 mb-6">
        {ov ? (['zonal', 'local'] as Feed[]).map(f => <FeedCard key={f} feed={f} f={ov.feeds[f]} busy={busy} act={act} />)
          : <div className="text-gray-500 text-sm">Loading…</div>}
      </div>

      {/* ---- Daily check against eTrans ---- */}
      <section className="bg-gray-900 rounded-xl border border-gray-800 p-5 mb-6">
        <div className="flex items-center justify-between mb-3 gap-3 flex-wrap">
          <div className="flex items-center gap-2">
            <ShieldCheck className="w-5 h-5 text-emerald-400" />
            <h2 className="text-base font-semibold text-white">Daily check against eTrans</h2>
          </div>
          <div className="flex gap-2">
            <Btn icon={RefreshCw} label={`Check last ${ov?.reconcile_days ?? 30} days now`} disabled={busy}
              onClick={() => act('Check against eTrans', reconcileNow({ scope: 'ALL' }))} />
          </div>
        </div>
        <p className="text-xs text-gray-500 mb-3">Per departure day: records eTrans returns (closed trips, one per delivery) against deliveries stored. Missing ones are re-loaded during the check; "extra" are stored deliveries eTrans no longer returns.</p>
        <div className="overflow-x-auto">
          <table className="w-full text-sm">
            <thead><tr className="text-left text-xs text-gray-500 border-b border-gray-800">
              <th className="py-2 pr-3">Departure day</th><th className="pr-3">Feed</th>
              <th className="pr-3 text-right">eTrans records</th><th className="pr-3 text-right">Trips</th>
              <th className="pr-3 text-right">Stored</th><th className="pr-3 text-right">Missing</th>
              <th className="pr-3 text-right">Extra</th><th className="pr-3 text-right">Re-loaded</th>
              <th className="pr-3">Result</th><th className="pr-3">Checked</th><th></th>
            </tr></thead>
            <tbody>
              {checks.length === 0 && <tr><td colSpan={11} className="py-4 text-gray-500">No check has run yet. It runs nightly; use "Check now" to run it.</td></tr>}
              {checks.map(c => (
                <tr key={`${c.s_trip_scope}-${c.d_day}`} className="border-b border-gray-800/50">
                  <td className="py-1.5 pr-3 text-gray-300 whitespace-nowrap">{c.d_day}</td>
                  <td className="pr-3 text-gray-400">{c.s_trip_scope}</td>
                  <td className="pr-3 text-right text-gray-200">{formatNumber(c.i_upstream_records)}</td>
                  <td className="pr-3 text-right text-gray-400">{formatNumber(c.i_upstream_trips)}</td>
                  <td className="pr-3 text-right text-gray-200">{formatNumber(c.i_app_legs)}</td>
                  <td className={`pr-3 text-right ${c.i_missing ? 'text-amber-300 font-medium' : 'text-gray-400'}`}
                    title={(c.j_missing || []).join(', ')}>{c.i_missing}</td>
                  <td className={`pr-3 text-right ${c.i_extra ? 'text-amber-300' : 'text-gray-400'}`}
                    title={(c.j_extra || []).join(', ')}>{c.i_extra}</td>
                  <td className="pr-3 text-right text-gray-400">{c.i_replayed}</td>
                  <td className="pr-3"><span title={c.s_error || ''}><Badge s={c.s_status} /></span></td>
                  <td className="pr-3 text-gray-500 text-xs whitespace-nowrap">{fmt(c.dt_checked)}</td>
                  <td className="text-right">
                    <button disabled={busy} onClick={() => act(`Re-check ${c.s_trip_scope} ${c.d_day}`,
                      reconcileNow({ scope: c.s_trip_scope as 'ZONAL' | 'LOCAL', day: c.d_day }))}
                      className="text-xs text-blue-400 hover:text-blue-300 disabled:opacity-40">Re-check</button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </section>

      {/* ---- Records not stored ---- */}
      <section className="bg-gray-900 rounded-xl border border-gray-800 p-5 mb-6">
        <div className="flex items-center justify-between mb-3 gap-3 flex-wrap">
          <div className="flex items-center gap-2">
            <AlertCircle className={`w-5 h-5 ${missing.length ? 'text-amber-300' : 'text-gray-500'}`} />
            <h2 className="text-base font-semibold text-white">Records not stored ({missing.length})</h2>
          </div>
          <Btn icon={RotateCcw} label="Retry all" disabled={busy || !missing.length}
            onClick={() => act('Retry all missing', retryMissing({}))} />
        </div>
        <div className="overflow-x-auto">
          <table className="w-full text-sm">
            <thead><tr className="text-left text-xs text-gray-500 border-b border-gray-800">
              <th className="py-2 pr-3">Feed</th><th className="pr-3">Trip · delivery</th><th className="pr-3">Departure</th>
              <th className="pr-3">Reason</th><th className="pr-3">Error</th><th className="pr-3 text-right">Seen</th>
              <th className="pr-3">Last seen</th><th></th>
            </tr></thead>
            <tbody>
              {missing.length === 0 && <tr><td colSpan={8} className="py-4 text-gray-500">None on the list. Runs and the daily check add any record eTrans returned that was not stored.</td></tr>}
              {missing.map(m => (
                <tr key={m.id} className="border-b border-gray-800/50">
                  <td className="py-1.5 pr-3 text-gray-400">{m.s_trip_scope}</td>
                  <td className="pr-3 text-gray-200 font-mono text-xs">{m.i_trip_no != null ? `${m.i_trip_no} · ${m.i_trip_seq}` : '(no trip no.)'}</td>
                  <td className="pr-3 text-gray-400 text-xs whitespace-nowrap">{fmt(m.dt_departure)}</td>
                  <td className="pr-3 text-amber-300">{m.s_reason}</td>
                  <td className="pr-3 text-gray-400 text-xs max-w-[320px] truncate" title={m.s_error || ''}>{m.s_error || '—'}</td>
                  <td className="pr-3 text-right text-gray-400">{m.i_attempts}</td>
                  <td className="pr-3 text-gray-500 text-xs whitespace-nowrap">{fmt(m.dt_last_seen)}</td>
                  <td className="text-right">
                    {m.i_trip_no != null && (
                      <button disabled={busy} onClick={() => act(`Retry ${m.i_trip_no}`, retryMissing({ ids: [m.id] }))}
                        className="text-xs text-blue-400 hover:text-blue-300 disabled:opacity-40">Retry</button>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </section>

      {/* ---- Runs ---- */}
      <section className="bg-gray-900 rounded-xl border border-gray-800 p-5">
        <div className="flex items-center gap-2 mb-3">
          <Activity className="w-5 h-5 text-blue-400" />
          <h2 className="text-base font-semibold text-white">Runs (both feeds)</h2>
        </div>
        <div className="overflow-x-auto">
          <table className="w-full text-sm">
            <thead><tr className="text-left text-xs text-gray-500 border-b border-gray-800">
              <th className="py-2 pr-3">Started</th><th className="pr-3">Feed</th><th className="pr-3">Trigger</th>
              <th className="pr-3">Status</th><th className="pr-3">Window</th>
              <th className="pr-3 text-right">eTrans → stored</th><th className="pr-3 text-right">Missing</th>
              <th className="pr-3 text-right">GPS pts</th><th className="pr-3 text-right">Time</th>
              <th className="pr-3">Error</th><th></th>
            </tr></thead>
            <tbody>
              {runs.map(r => {
                const rc = reconLine(r);
                return (
                  <tr key={r.id} className="border-b border-gray-800/50">
                    <td className="py-1.5 pr-3 text-gray-400 text-xs whitespace-nowrap">{fmt(r.started_at)}</td>
                    <td className="pr-3 text-gray-400">{r.s_trip_scope}</td>
                    <td className="pr-3 text-gray-400">{r.trigger_type}</td>
                    <td className="pr-3"><Badge s={r.status} /></td>
                    <td className="pr-3 text-gray-500 text-xs whitespace-nowrap">{r.window_start ? `${fmt(r.window_start)} → ${fmt(r.window_end)}` : '—'}</td>
                    <td className="pr-3 text-right text-gray-200">{rc ? `${formatNumber(rc.up)} → ${formatNumber(rc.stored)}` : '—'}</td>
                    <td className={`pr-3 text-right ${rc?.missing ? 'text-amber-300 font-medium' : 'text-gray-400'}`}>{rc ? rc.missing : '—'}</td>
                    <td className="pr-3 text-right text-gray-400">{formatNumber(r.gps_inserted)}</td>
                    <td className="pr-3 text-right text-gray-500 text-xs">{r.elapsed_seconds != null ? `${r.elapsed_seconds}s` : ''}</td>
                    <td className="pr-3 text-xs text-red-400/90 max-w-[260px] truncate" title={r.error || ''}>{r.error || ''}</td>
                    <td className="text-right">
                      {['error', 'partial', 'stopped'].includes(r.status) && r.window_start && (
                        <button disabled={busy} onClick={() => act(`Replay run ${r.id}`, replayRun(r.id))}
                          title="Load this run's window again (safe to repeat)"
                          className="text-xs text-blue-400 hover:text-blue-300 disabled:opacity-40">Replay</button>
                      )}
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      </section>
    </PageContainer>
  );
}
