import { useState } from 'react';
import { AlertTriangle, BookOpen, HelpCircle, Zap, Cpu, Shield, Eye, Clock, Gauge } from 'lucide-react';
import PageContainer from '../../components/layout/PageContainer';
import ModelPageHeader from '../../components/ml/ModelPageHeader';
import InfoCard from '../../components/ml/InfoCard';
import FeaturePills from '../../components/ml/FeaturePills';
import ResultCard from '../../components/ml/ResultCard';
import Badge from '../../components/ui/Badge';
import { scanAnomalies } from '../../services/ml';
import { formatDuration } from '../../lib/formatters';

const SEV_STYLES: Record<string, string> = {
  critical: 'bg-red-500/20 text-red-400 border-red-500/30',
  high: 'bg-orange-500/20 text-orange-400 border-orange-500/30',
  medium: 'bg-amber-500/20 text-amber-400 border-amber-500/30',
  low: 'bg-emerald-500/20 text-emerald-400 border-emerald-500/30',
};

const FEATURES = [
  // The six columns in ml_service/app/models/anomaly_detector.py ANOMALY_FEATURE_COLS.
  { name: 'trip_duration_minutes', description: 'Trip duration in minutes', importance: 'high' as const },
  { name: 'eta_delay_minutes', description: 'ETA delay in minutes (missing = 0)', importance: 'high' as const },
  { name: 'duration_ratio', description: 'Duration ÷ lane average duration (1.0 if no lane average)', importance: 'high' as const },
  { name: 'delay_ratio', description: 'Delay ÷ lane average duration', importance: 'medium' as const },
  { name: 'hour_deviation', description: "Start hour's distance from midnight (0-12)", importance: 'medium' as const },
  { name: 'is_night_trip', description: 'Starts 22:00-05:59', importance: 'low' as const },
];

export default function AnomalyScanner() {
  const [days, setDays] = useState(7);
  const [loading, setLoading] = useState(false);
  const [result, setResult] = useState<any>(null);
  const [error, setError] = useState('');

  const handleScan = async () => {
    setLoading(true); setResult(null); setError('');
    try {
      const res = await scanAnomalies(days);
      if (res.data?.error) setError(res.data.error); else setResult(res.data);
    } catch (err: any) {
      setError(err?.response?.data?.detail || err.message || 'Scan failed');
    }
    setLoading(false);
  };

  return (
    <PageContainer title="">
      <ModelPageHeader
        title="Anomaly Scanner"
        subtitle="Batch-scan recent trips for unusual duration, delay and start time compared with their lane. Auto-creates alerts for operations review."
        icon={AlertTriangle} iconColor="text-amber-400"
        gradientFrom="from-amber-600/20" gradientTo="to-orange-600/20" accentBorder="border-amber-500/30"
      />

      <div className="grid grid-cols-1 lg:grid-cols-3 gap-6">
        <div className="lg:col-span-2 space-y-5">
          <div className="grid grid-cols-1 md:grid-cols-2 gap-4 animate-fade-in-up stagger-1">
            <InfoCard title="How It Works" icon={BookOpen} iconColor="text-amber-400" defaultOpen={true}>
              <p className="mt-2">The anomaly scanner uses <strong className="text-gray-300">Isolation Forest</strong> to identify trips that deviate significantly from normal patterns:</p>
              <ol className="list-decimal list-inside space-y-1 mt-2">
                <li>Scans Zonal trips started in the selected window that have a duration and ETA data and no anomaly alert yet</li>
                <li>Compares each trip against route-specific averages</li>
                <li>Assigns an anomaly score (0-1, higher = more unusual)</li>
                <li>Creates alerts for anomalous trips, categorized by severity</li>
              </ol>
            </InfoCard>
            <InfoCard title="What Gets Flagged" icon={HelpCircle} iconColor="text-red-400">
              <p className="mt-2">There are no fixed rules. The model scores each trip on six values and flags the ones it finds most unusual (it was trained to treat about 5% of trips as outliers):</p>
              <ul className="space-y-2 mt-2">
                <li className="flex gap-2"><Zap className="w-3.5 h-3.5 text-red-400 shrink-0 mt-0.5" /><span><strong className="text-gray-300">Trip duration</strong> (minutes)</span></li>
                <li className="flex gap-2"><Zap className="w-3.5 h-3.5 text-red-400 shrink-0 mt-0.5" /><span><strong className="text-gray-300">ETA delay</strong> (minutes; missing counts as 0)</span></li>
                <li className="flex gap-2"><Zap className="w-3.5 h-3.5 text-orange-400 shrink-0 mt-0.5" /><span><strong className="text-gray-300">Duration ÷ lane average</strong> (1.0 when the lane has no average)</span></li>
                <li className="flex gap-2"><Zap className="w-3.5 h-3.5 text-orange-400 shrink-0 mt-0.5" /><span><strong className="text-gray-300">Delay ÷ lane average duration</strong></span></li>
                <li className="flex gap-2"><Zap className="w-3.5 h-3.5 text-amber-400 shrink-0 mt-0.5" /><span><strong className="text-gray-300">Start hour's distance from midnight</strong> (0-12)</span></li>
                <li className="flex gap-2"><Zap className="w-3.5 h-3.5 text-amber-400 shrink-0 mt-0.5" /><span><strong className="text-gray-300">Night start</strong> (22:00-05:59)</span></li>
              </ul>
              <p className="mt-2 text-[13px] text-gray-500">Severity: score 0.85+ high, 0.70+ medium, below that low.</p>
            </InfoCard>
          </div>

          {/* Scan Controls */}
          <div className="bg-gray-900 rounded-xl border border-gray-800 p-5 animate-fade-in-up stagger-2">
            <h2 className="text-base font-semibold text-white mb-4 flex items-center gap-2">
              <Eye className="w-4 h-4 text-amber-400" /> Run Anomaly Scan
            </h2>
            <div className="flex items-end gap-4 mb-2">
              <div className="flex-1">
                <label className="block text-xs font-medium text-gray-400 mb-1.5">Scan Window</label>
                <div className="flex items-center gap-3">
                  <input type="range" min={1} max={90} value={days} onChange={e => setDays(Number(e.target.value))}
                    className="flex-1 h-2 bg-gray-800 rounded-lg appearance-none cursor-pointer accent-amber-500" />
                  <span className="text-sm font-bold text-amber-400 w-16 text-right">{days} days</span>
                </div>
              </div>
              <button onClick={handleScan} disabled={loading}
                className="px-6 py-2.5 bg-amber-600 hover:bg-amber-500 text-white rounded-xl font-semibold text-sm transition-all flex items-center gap-2 disabled:opacity-50 shadow-lg shadow-amber-600/20">
                {loading ? <><div className="w-4 h-4 border-2 border-white/30 border-t-white rounded-full animate-spin" /> Scanning...</>
                  : <><Shield className="w-4 h-4" /> Scan Trips</>}
              </button>
            </div>
          </div>

          {error && <div className="bg-red-900/30 border border-red-800/50 rounded-xl p-4 animate-scale-in"><p className="text-sm text-red-400">{error}</p></div>}

          {result && (
            <ResultCard title="Scan Results" gradient="from-amber-900/30 to-orange-900/30" border="border-amber-700/30">
              {/* Summary KPIs */}
              <div className="grid grid-cols-3 gap-4 mb-4">
                <div className="bg-gray-900/60 rounded-lg p-4 border border-gray-800 text-center">
                  <p className="text-xs text-gray-500 mb-1">Trips Scanned</p>
                  <p className="text-2xl font-bold text-white animate-count-up">{result.trips_scanned || 0}</p>
                </div>
                <div className="bg-gray-900/60 rounded-lg p-4 border border-gray-800 text-center">
                  <p className="text-xs text-gray-500 mb-1">Anomalies Found</p>
                  <p className={`text-2xl font-bold animate-count-up ${(result.anomalies_found || 0) > 0 ? 'text-amber-400' : 'text-emerald-400'}`}>
                    {result.anomalies_found || 0}
                  </p>
                </div>
                <div className="bg-gray-900/60 rounded-lg p-4 border border-gray-800 text-center">
                  <p className="text-xs text-gray-500 mb-1">Alerts Created</p>
                  <p className="text-2xl font-bold text-red-400 animate-count-up">{result.alerts_created || 0}</p>
                </div>
              </div>

              {/* Severity Breakdown */}
              {result.severity_breakdown && Object.keys(result.severity_breakdown).length > 0 && (
                <div className="bg-gray-900/60 rounded-lg p-4 border border-gray-800 mb-4">
                  <p className="text-xs text-gray-500 uppercase tracking-wider mb-3">Severity Breakdown</p>
                  <div className="flex gap-3">
                    {Object.entries(result.severity_breakdown).map(([sev, count]) => (
                      <div key={sev} className={`flex-1 text-center px-3 py-2 rounded-lg border ${SEV_STYLES[sev] || SEV_STYLES.medium}`}>
                        <p className="text-lg font-bold">{String(count)}</p>
                        <p className="text-[10px] uppercase tracking-wider capitalize">{sev}</p>
                      </div>
                    ))}
                  </div>
                </div>
              )}

              {/* Top Anomalies */}
              {result.top_anomalies && result.top_anomalies.length > 0 && (
                <div className="bg-gray-900/60 rounded-lg border border-gray-800 overflow-hidden">
                  <p className="text-xs text-gray-500 uppercase tracking-wider px-4 py-3 border-b border-gray-800">Top Anomalies</p>
                  <div className="divide-y divide-gray-800/50">
                    {result.top_anomalies.slice(0, 10).map((a: any, i: number) => (
                      <div key={i} className={`px-4 py-3 animate-fade-in stagger-${Math.min(i + 1, 9)}`}>
                        <div className="flex items-start justify-between mb-1">
                          <div>
                            <span className="text-sm font-medium text-white">{a.dispatch_entry_no ? `Trip ${a.dispatch_entry_no}` : `Trip id ${a.trip_id} (internal)`}</span>
                            <span className="text-xs text-gray-500 ml-2">{a.driver_name}</span>
                          </div>
                          <Badge label={`Score: ${(a.anomaly_score * 100).toFixed(0)}%`}
                            variant={a.anomaly_score >= 0.85 ? 'danger' : a.anomaly_score >= 0.7 ? 'warning' : 'info'} />
                        </div>
                        <p className="text-xs text-gray-400">{a.route}</p>
                        <div className="flex gap-4 mt-1 text-[11px] text-gray-500">
                          <span className="flex items-center gap-1"><Clock className="w-3 h-3" />{formatDuration(a.duration_min)}</span>
                          <span className="flex items-center gap-1"><Gauge className="w-3 h-3" />Route avg: {formatDuration(a.route_avg_min)}</span>
                        </div>
                      </div>
                    ))}
                  </div>
                </div>
              )}

              {result.anomalies_found === 0 && (
                <div className="text-center py-6">
                  <Shield className="w-12 h-12 text-emerald-400 mx-auto mb-2 animate-float" />
                  <p className="text-emerald-400 font-semibold">All Clear!</p>
                  <p className="text-xs text-gray-500 mt-1">No anomalies detected in the last {days} days</p>
                </div>
              )}
            </ResultCard>
          )}
        </div>

        <div className="space-y-5">
          <div className="animate-fade-in-up stagger-3 bg-gray-900 rounded-xl border border-gray-800 p-5">
            <FeaturePills features={FEATURES} />
          </div>
          <div className="animate-fade-in-up stagger-4 bg-gray-900 rounded-xl border border-gray-800 p-5">
            <h3 className="text-sm font-semibold text-white mb-3 flex items-center gap-2"><Cpu className="w-4 h-4 text-purple-400" /> Developer Info</h3>
            <div className="space-y-2 text-[13px] text-gray-500">
              <div className="flex justify-between"><span>Algorithm</span><span className="text-gray-300">Isolation Forest</span></div>
              <div className="flex justify-between"><span>Type</span><span className="text-gray-300">Unsupervised</span></div>
              <div className="flex justify-between"><span>Mode</span><span className="text-gray-300">Batch scan</span></div>
              <div className="flex justify-between"><span>Endpoint</span><span className="text-gray-300 font-mono">POST /ml/scan/anomalies</span></div>
              <div className="flex justify-between"><span>Side Effect</span><span className="text-gray-300">Creates alerts in DB</span></div>
            </div>
          </div>
        </div>
      </div>
    </PageContainer>
  );
}
