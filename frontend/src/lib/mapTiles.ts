import L from 'leaflet';

/**
 * The one basemap every Leaflet map in the app uses.
 *
 * CARTO's dark_all tiles now need an API key: without one every tile is a
 * grey "API KEY REQUIRED" placeholder (checked 2026-10-03). So the URL is
 * configurable, and the default is OpenStreetMap darkened with a CSS filter to
 * match the UI.
 *
 *   VITE_MAP_TILE_URL          e.g. a keyed CARTO or MapTiler dark style URL
 *   VITE_MAP_TILE_ATTRIBUTION  the provider's required attribution
 *
 * A configured provider is assumed to be dark already, so the filter is off.
 * OSM's public tile servers are for light use only (tile usage policy); set a
 * proper provider before heavy production traffic.
 */
const CUSTOM_URL = import.meta.env.VITE_MAP_TILE_URL as string;
const CUSTOM_ATTR = import.meta.env.VITE_MAP_TILE_ATTRIBUTION as string;

const OSM_URL = 'https://tile.openstreetmap.org/{z}/{x}/{y}.png';
const OSM_ATTR = '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors';

export function addBaseTiles(map: L.Map): L.TileLayer {
  return L.tileLayer(CUSTOM_URL || OSM_URL, {
    maxZoom: 19,
    attribution: CUSTOM_URL ? CUSTOM_ATTR : OSM_ATTR,
    className: CUSTOM_URL ? '' : 'map-tiles-dark',
  }).addTo(map);
}
