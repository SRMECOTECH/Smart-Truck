import { Fragment, useEffect, useMemo, useRef } from 'react';
import L from 'leaflet';
import 'leaflet/dist/leaflet.css';
import { X, Download, MapPin } from 'lucide-react';
import { addBaseTiles } from '../../lib/mapTiles';
import { useApi } from '../../hooks/useApi';
import { getEvidence } from '../../services/routes';
import Spinner from '../ui/Spinner';

/**
 * Proof for one flagged event: what the system stored about it, plus every raw
 * GPS point the truck's device sent around that time, on a map and in a table,
 * downloadable — so an operations person can check it against GPS and trip data
 * themselves before acting on it.
 */
export interface EvidenceMark { lat: number; lng: number; label: string; color?: string }
export interface EvidenceRequest {
  title: string;
  why: string;                       // what makes this event flagged, in plain words
  facts: { label: string; value: string | number | null | undefined }[];
  tripId: number;
  from: string;                      // 'YYYY-MM-DD HH:MM[:SS]'
  to: string;
  marks: EvidenceMark[];
}

interface Ping { time: string; lat: number; lng: number; speed_kmph: number | null; moving: boolean | null;
                 status: string | null; nearest_place: string | null; nearest_place_m: number | null }
interface Evidence {
  trip: Record<string, string | number | null>;
  window: { from: string; to: string };
  retained: boolean; total_points?: number; note: string | null; pings: Ping[]; source: string;
}

const gmaps = (lat: number, lng: number) => `https://www.google.com/maps/search/?api=1&query=${lat},${lng}`;

/** Shift a 'YYYY-MM-DD HH:MM[:SS]' time by minutes, same format back. */
export function shiftTime(t: string, minutes: number): string {
  const d = new Date(t.replace(' ', 'T'));
  d.setMinutes(d.getMinutes() + minutes);
  const p = (n: number) => String(n).padStart(2, '0');
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}:${p(d.getSeconds())}`;
}

function PingMap({ pings, marks }: { pings: Ping[]; marks: EvidenceMark[] }) {
  const ref = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!ref.current) return;
    // SVG, not canvas: a few dozen points, and canvas threw clearRect after unmount
    const map = L.map(ref.current, { scrollWheelZoom: false,
      zoomAnimation: false, fadeAnimation: false, markerZoomAnimation: false }).setView([22.8, 85.5], 6);
    addBaseTiles(map);
    const pts: L.LatLngExpression[] = [];
    if (pings.length > 1) L.polyline(pings.map(p => [p.lat, p.lng] as [number, number]), { color: '#3b82f6', weight: 2, opacity: 0.6 }).addTo(map);
    pings.forEach(p => {
      L.circleMarker([p.lat, p.lng], { radius: 3, color: p.moving ? '#22c55e' : '#9ca3af', weight: 1, fillOpacity: 0.9 })
        .bindTooltip(`${p.time} · ${p.speed_kmph ?? '?'} km/h · ${p.status ?? ''}`).addTo(map);
      pts.push([p.lat, p.lng]);
    });
    marks.forEach(m => {
      L.circleMarker([m.lat, m.lng], { radius: 9, color: '#fff', weight: 2, fillColor: m.color ?? '#ef4444', fillOpacity: 0.9 })
        .bindTooltip(m.label, { permanent: true, direction: 'top' }).addTo(map);
      pts.push([m.lat, m.lng]);
    });
    if (pts.length) map.fitBounds(L.latLngBounds(pts), { padding: [30, 30], maxZoom: 16 });
    return () => { map.remove(); };
  }, [pings, marks]);
  return <div ref={ref} style={{ height: 320 }} className="rounded-lg overflow-hidden border border-gray-800" />;
}

export default function EvidenceDrawer({ req, onClose }: { req: EvidenceRequest; onClose: () => void }) {
  const { data, loading, error } = useApi<Evidence>(
    () => getEvidence({ trip_id: req.tripId, from: req.from, to: req.to }), [req.tripId, req.from, req.to]);
  const tripFacts = useMemo(() => data ? [
    ['Trip', data.trip.trip_id], ['Transporter', data.trip.transporter], ['Vehicle', data.trip.vehicle],
    ['GPS device', data.trip.device], ['Driver', data.trip.driver],
    ['From → to', `${data.trip.origin} → ${data.trip.destination}`], ['Dispatched', data.trip.dispatched],
    ['Arrived', data.trip.arrived ?? 'not arrived'],
  ] : [], [data]);

  const download = () => {
    const esc = (v: unknown) => `"${String(v ?? '').replace(/"/g, '""')}"`;
    const lines = [
      `${esc(req.title)}`, `${esc('Why flagged')},${esc(req.why)}`,
      ...req.facts.map(f => `${esc(f.label)},${esc(f.value)}`),
      ...tripFacts.map(([k, v]) => `${esc(k)},${esc(v)}`),
      ...req.marks.map(m => `${esc(m.label)},${esc(`${m.lat}, ${m.lng}`)}`),
      `${esc('GPS points')},${esc(data?.retained ? `${data.pings.length} raw points from tta_trip_gps${data.note ? ` (${data.note})` : ''}` : data?.note)}`,
      '',
      ['Time', 'Latitude', 'Longitude', 'Speed (km/h)', 'Moving', 'Device status', 'Nearest named place', 'Metres to it'].map(esc).join(','),
      ...(data?.pings ?? []).map(p => [p.time, p.lat, p.lng, p.speed_kmph, p.moving == null ? '' : p.moving ? 'yes' : 'no',
                                     p.status, p.nearest_place, p.nearest_place_m].map(esc).join(',')),
    ];
    const url = URL.createObjectURL(new Blob([lines.join('\n')], { type: 'text/csv;charset=utf-8' }));
    Object.assign(document.createElement('a'), { href: url, download: `proof-trip-${req.tripId}.csv` }).click();
    URL.revokeObjectURL(url);
  };

  return (
    <div className="fixed inset-0 z-[2000] flex justify-end bg-black/50" onClick={onClose}>
      <div className="w-full max-w-5xl h-full bg-gray-950 border-l border-gray-800 flex flex-col" onClick={e => e.stopPropagation()}>
        <div className="px-5 py-4 border-b border-gray-800 flex items-start justify-between gap-4">
          <div>
            <h2 className="text-lg font-semibold text-white">Proof · {req.title}</h2>
            <p className="text-xs text-gray-400 mt-1 max-w-3xl">{req.why}</p>
          </div>
          <div className="flex items-center gap-2">
            <button onClick={download} disabled={!data}
              className="flex items-center gap-1.5 px-3 py-1.5 text-xs rounded-lg bg-gray-800 text-gray-200 hover:bg-gray-700 disabled:opacity-40">
              <Download className="w-3.5 h-3.5" /> CSV
            </button>
            <button onClick={onClose} aria-label="Close" className="text-gray-400 hover:text-white"><X className="w-5 h-5" /></button>
          </div>
        </div>
        <div className="flex-1 overflow-auto p-5 space-y-5">
          <div className="grid grid-cols-1 md:grid-cols-2 gap-5">
            <div>
              <p className="text-xs uppercase tracking-wide text-gray-500 mb-2">What the system recorded</p>
              <dl className="grid grid-cols-2 gap-x-4 gap-y-1 text-sm">
                {req.facts.map(f => (<Fragment key={f.label}><dt className="text-gray-500">{f.label}</dt>
                  <dd className="text-gray-200">{f.value ?? '—'}</dd></Fragment>))}
              </dl>
              <div className="mt-3 space-y-1">
                {req.marks.map(m => (
                  <a key={m.label} href={gmaps(m.lat, m.lng)} target="_blank" rel="noreferrer"
                    className="flex items-center gap-1.5 text-xs text-blue-400 hover:text-blue-300">
                    <MapPin className="w-3.5 h-3.5" /> {m.label}: {m.lat}, {m.lng} — open in Google Maps
                  </a>
                ))}
              </div>
            </div>
            <div>
              <p className="text-xs uppercase tracking-wide text-gray-500 mb-2">The trip, from TMS</p>
              <dl className="grid grid-cols-2 gap-x-4 gap-y-1 text-sm">
                {tripFacts.map(([k, v]) => (<Fragment key={String(k)}><dt className="text-gray-500">{k}</dt>
                  <dd className="text-gray-200">{v ?? '—'}</dd></Fragment>))}
              </dl>
            </div>
          </div>

          {loading ? <Spinner /> : error ? <p className="text-sm text-red-400">{error}</p> : data && (
            <>
              <div>
                <p className="text-xs uppercase tracking-wide text-gray-500 mb-2">
                  Raw GPS points from the truck's device · {data.window.from} to {data.window.to}
                  {data.retained ? ` · ${data.pings.length < (data.total_points ?? 0) ? `${data.pings.length} of ${data.total_points}` : data.pings.length} points · green = moving, grey = standing still` : ''}
                </p>
                {data.note && <p className="text-sm text-amber-300 bg-amber-950/30 border border-amber-900/40 rounded-lg px-3 py-2 mb-3">{data.note}</p>}
                {data.retained && data.pings.length === 0 && <p className="text-sm text-amber-300 mb-3">No GPS point was received in this window — the device was silent.</p>}
                <PingMap pings={data.pings} marks={req.marks} />
              </div>
              {data.pings.length > 0 && (
                <table className="w-full text-xs">
                  <thead className="sticky top-0 bg-gray-900"><tr className="text-gray-400 border-b border-gray-800">
                    {['Time', 'Latitude', 'Longitude', 'Speed', 'Moving', 'Device status', 'Nearest named place'].map(c =>
                      <th key={c} className="px-3 py-2 text-left font-medium">{c}</th>)}
                  </tr></thead>
                  <tbody>
                    {data.pings.map(p => (
                      <tr key={p.time} className="border-b border-gray-800/50">
                        <td className="px-3 py-1 text-gray-300 whitespace-nowrap">{p.time}</td>
                        <td className="px-3 py-1 text-gray-400">{p.lat}</td>
                        <td className="px-3 py-1 text-gray-400">{p.lng}</td>
                        <td className="px-3 py-1 text-gray-300">{p.speed_kmph ?? '—'} km/h</td>
                        <td className={`px-3 py-1 ${p.moving ? 'text-emerald-400' : 'text-gray-500'}`}>{p.moving == null ? '—' : p.moving ? 'yes' : 'no'}</td>
                        <td className="px-3 py-1 text-gray-400">{p.status ?? '—'}</td>
                        <td className="px-3 py-1 text-gray-400">{p.nearest_place ? `${p.nearest_place} (${p.nearest_place_m ?? '?'} m)` : '—'}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              )}
              <p className="text-[11px] text-gray-600">Source: {data.source}</p>
            </>
          )}
        </div>
      </div>
    </div>
  );
}
