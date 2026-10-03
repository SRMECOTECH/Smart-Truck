import { useEffect, useRef } from 'react';
import L from 'leaflet';
import 'leaflet/dist/leaflet.css';
import type { RouteVariant } from '../../types/route';

/** Variant colours, shared with the tables so a row and its line match. */
export const VARIANT_COLORS = ['#22c55e', '#3b82f6', '#f59e0b', '#a855f7', '#ec4899', '#06b6d4'];

/**
 * Route variants on one lane: each variant drawn as its medoid trip's real
 * line-haul track (a trip that drove it, not a synthetic line). The best route
 * is drawn thickest and on top; `highlight` thickens one variant.
 */
export default function RouteMap({ variants, origin, destination, highlight, height = 440 }: {
  variants: RouteVariant[];
  origin: [number, number] | null;
  destination: [number, number] | null;
  highlight?: string | null;
  height?: number;
}) {
  const ref = useRef<HTMLDivElement>(null);
  const mapRef = useRef<L.Map | null>(null);
  const layerRef = useRef<L.LayerGroup | null>(null);
  const fittedFor = useRef<RouteVariant[] | null>(null);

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
    const bounds: L.LatLngExpression[] = [];
    // draw back-to-front so the best (index 0) ends on top
    [...variants].map((v, i) => ({ v, i })).reverse().forEach(({ v, i }) => {
      if (!v.polyline?.length) return;
      const on = highlight ? highlight === v.id : v.best;
      L.polyline(v.polyline, { color: VARIANT_COLORS[i % VARIANT_COLORS.length],
        weight: on ? 6 : 3, opacity: highlight && !on ? 0.35 : 0.9 })
        .bindTooltip(`Route ${v.id}: ${v.trips} trips · ${v.median_km ?? '?'} km`, { sticky: true })
        .addTo(layer);
      bounds.push(...v.polyline);
    });
    const end = (p: [number, number] | null, label: string) => {
      if (!p) return;
      L.circleMarker(p, { radius: 7, color: '#fff', weight: 2, fillColor: '#111827', fillOpacity: 1 })
        .bindTooltip(label, { permanent: true, direction: 'top' }).addTo(layer);
      bounds.push(p);
    };
    end(origin, 'Origin');
    end(destination, 'Destination');
    if (bounds.length && fittedFor.current !== variants) {
      map.fitBounds(L.latLngBounds(bounds), { padding: [30, 30] });
      fittedFor.current = variants;
    }
  }, [variants, origin, destination, highlight]);

  return <div ref={ref} style={{ height }} className="rounded-lg overflow-hidden border border-gray-800" />;
}
