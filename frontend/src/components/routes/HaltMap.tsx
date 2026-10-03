import { useEffect, useRef } from 'react';
import L from 'leaflet';
import 'leaflet/dist/leaflet.css';
import type { UnusualHalt } from '../../types/route';

/**
 * Unusual halts on one lane. Same basemap and animation-off setup as
 * HotspotMap. Amber = a spot other lane trips also use (staging point / yard),
 * red = a lone stop. Radius grows with duration. Origin and destination are
 * the median endpoints of the lane's route traces.
 */
const COLOR = { recurring: '#f59e0b', isolated: '#ef4444' };
// Popup HTML is built from feed text (carrier, vehicle, place names): escape it.
const esc = (v: unknown) => String(v ?? '').replace(/[&<>"']/g, c => (
  { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' } as Record<string, string>)[c]);

export default function HaltMap({ halts, origin, destination, selected, onSelect, height = 420 }: {
  halts: UnusualHalt[];
  origin: [number, number] | null;
  destination: [number, number] | null;
  selected: number | null;
  onSelect: (i: number) => void;
  height?: number;
}) {
  const ref = useRef<HTMLDivElement>(null);
  const mapRef = useRef<L.Map | null>(null);
  const layerRef = useRef<L.LayerGroup | null>(null);
  const fittedFor = useRef<UnusualHalt[] | null>(null);   // re-fit only when the halts change, not on select
  const onSelectRef = useRef(onSelect);
  onSelectRef.current = onSelect;

  useEffect(() => {
    if (!ref.current) return;
    const map = L.map(ref.current, { scrollWheelZoom: false, preferCanvas: true,
      zoomAnimation: false, fadeAnimation: false, markerZoomAnimation: false }).setView([22.8, 82.5], 5);
    L.tileLayer('https://{s}.basemaps.cartocdn.com/dark_all/{z}/{x}/{y}{r}.png', {
      maxZoom: 19, attribution: '&copy; OpenStreetMap &copy; CARTO' }).addTo(map);
    mapRef.current = map;
    layerRef.current = L.layerGroup().addTo(map);
    fittedFor.current = null;   // a new map (remount, StrictMode re-run) has not been fitted yet
    return () => { map.remove(); mapRef.current = null; };
  }, []);

  useEffect(() => {
    const map = mapRef.current, layer = layerRef.current;
    if (!map || !layer) return;
    layer.clearLayers();
    const pts: L.LatLngExpression[] = [];
    const end = (p: [number, number] | null, label: string) => {
      if (!p) return;
      L.circleMarker(p, { radius: 7, color: '#fff', weight: 2, fillColor: '#3b82f6', fillOpacity: 1 })
        .bindTooltip(label, { permanent: true, direction: 'top', className: 'text-xs' }).addTo(layer);
      pts.push(p);
    };
    end(origin, 'Origin');
    end(destination, 'Destination');
    halts.forEach((h, i) => {
      const c = h.recurring ? COLOR.recurring : COLOR.isolated;
      const m = L.circleMarker([h.lat, h.lng], {
        radius: Math.min(16, 4 + Math.sqrt(h.minutes / 30)), color: i === selected ? '#fff' : c,
        weight: i === selected ? 3 : 1, fillColor: c, fillOpacity: 0.7 });
      m.bindPopup(`<b>${esc(h.transporter ?? '—')}</b><br/>${esc(h.vehicle)} · trip ${h.trip_id}<br/>`
        + `${esc(h.start)} → ${esc(h.end)} (${Math.round(h.minutes / 60 * 10) / 10} h, ${esc(h.halt_type)})<br/>`
        + `${h.near_km ?? '?'} km from ${esc(h.near ?? 'nearest node')} · ${h.progress_pct ?? '?'}% into the trip<br/>`
        + `${h.other_trips_here} other lane trips stopped here<br/>`
        + `<a href="https://www.google.com/maps/@${h.lat},${h.lng},800m/data=!3m1!1e3" target="_blank" rel="noreferrer">satellite view</a>`);
      m.on('click', () => onSelectRef.current(i));
      m.addTo(layer);
      pts.push([h.lat, h.lng]);
    });
    if (pts.length && fittedFor.current !== halts) {
      map.fitBounds(L.latLngBounds(pts), { padding: [30, 30], maxZoom: 12 });
      fittedFor.current = halts;
    }
  }, [halts, origin, destination, selected]);

  return <div ref={ref} style={{ height }} className="rounded-lg overflow-hidden border border-gray-800" />;
}
