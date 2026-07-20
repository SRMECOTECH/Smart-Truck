import { useState } from 'react';
import { Map as MapIcon, MapPin, HelpCircle } from 'lucide-react';
import PageContainer from '../../components/layout/PageContainer';
import Spinner from '../../components/ui/Spinner';
import ChartCard from '../../components/ui/ChartCard';
import DataTable from '../../components/ui/DataTable';
import GeoFlowMap, { type GeoPoint } from '../../components/tta/dashboard/GeoFlowMap';
import { useApi } from '../../hooks/useApi';
import { useTTAFilters } from '../../components/tta/dashboard/FilterContext';
import { getDashGeo } from '../../services/ttaDashboard';

const COLOR_METRICS = [
  { key: 'otd_pct' as const, label: 'OTD %' },
  { key: 'avg_transit_hours' as const, label: 'Avg transit' },
  { key: 'avg_distance_km' as const, label: 'Avg distance' },
];

export default function GeoMap() {
  const { params, paramsKey } = useTTAFilters();
  const [showArcs, setShowArcs] = useState(true);
  const [showBubbles, setShowBubbles] = useState(true);
  const [showHeat, setShowHeat] = useState(false);
  const [colorMetric, setColorMetric] = useState<'otd_pct' | 'avg_transit_hours' | 'avg_distance_km'>('otd_pct');

  const { data, loading } = useApi(() => getDashGeo(params), [paramsKey]);
  const points: GeoPoint[] = data?.points ?? [];

  return (
    <PageContainer title="🗺️ Geo Intelligence Map">
      <div className="bg-gray-900 rounded-xl border border-gray-800 p-5 mb-6">
        <div className="flex items-center justify-between flex-wrap gap-3 mb-4">
          <div>
            <h2 className="text-base font-semibold text-white flex items-center gap-2">
              <MapIcon className="w-[18px] h-[18px] text-cyan-400" /> Outbound Flow Network
            </h2>
            <p className="text-xs text-gray-500 mt-1">
              Plant → destination flows, offline-geocoded (exact city or pin-prefix centroid).
              {data && ` ${data.mapped_pct}% of trips drawable.`}
            </p>
          </div>
          <div className="flex items-center gap-2 flex-wrap">
            {[
              { label: 'Flow arcs', v: showArcs, set: setShowArcs },
              { label: 'Volume bubbles', v: showBubbles, set: setShowBubbles },
              { label: 'Density heat', v: showHeat, set: setShowHeat },
            ].map(t => (
              <button key={t.label} onClick={() => t.set(x => !x)}
                className={`px-3 py-1.5 rounded-lg text-xs font-medium border transition-colors ${
                  t.v ? 'bg-blue-600/20 border-blue-600 text-blue-300' : 'bg-gray-800 border-gray-700 text-gray-500'}`}>
                {t.label}
              </button>
            ))}
            <select value={colorMetric} onChange={e => setColorMetric(e.target.value as any)}
              className="bg-gray-800 border border-gray-700 rounded-lg px-2 py-1.5 text-xs text-gray-300 outline-none">
              {COLOR_METRICS.map(m => <option key={m.key} value={m.key}>Colour: {m.label}</option>)}
            </select>
          </div>
        </div>
        {loading ? <Spinner /> : data && (
          <GeoFlowMap origin={data.origin} points={points} colorMetric={colorMetric}
            showArcs={showArcs} showBubbles={showBubbles} showHeat={showHeat} />
        )}
      </div>

      <div className="grid lg:grid-cols-3 gap-6">
        <ChartCard title="📍 Destination Detail" icon={MapPin} iconColor="text-blue-400" className="lg:col-span-2"
          explain="Every mapped destination with volume and service metrics.">
          <div className="max-h-[380px] overflow-y-auto">
            <DataTable columns={[
              { key: 'destination', label: 'Destination', render: (r: GeoPoint) => <span className="text-gray-200">{r.destination}</span> },
              { key: 'trips', label: 'Trips' },
              {
                key: 'otd_pct', label: 'OTD %',
                render: (r: GeoPoint) => r.otd_pct != null
                  ? <span className={r.otd_pct >= 95 ? 'text-emerald-400' : r.otd_pct >= 80 ? 'text-amber-400' : 'text-red-400'}>{r.otd_pct}%</span> : '—',
              },
              { key: 'avg_transit_hours', label: 'Transit (h)' },
              { key: 'avg_distance_km', label: 'Avg km' },
              { key: 'total_km', label: 'Total km' },
            ]} data={points} />
          </div>
        </ChartCard>
        <ChartCard title="❓ Not Geolocated" icon={HelpCircle} iconColor="text-amber-400"
          explain="Destinations the offline geocoder couldn't place — add them to the city dictionary to close the gap.">
          <div className="max-h-[380px] overflow-y-auto">
            <DataTable columns={[
              { key: 'destination', label: 'Destination' },
              { key: 'trips', label: 'Trips' },
            ]} data={data?.unmapped ?? []} emptyMessage="Everything is mapped 🎉" />
          </div>
        </ChartCard>
      </div>
    </PageContainer>
  );
}
