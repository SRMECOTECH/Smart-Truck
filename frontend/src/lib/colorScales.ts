/** Color ramps for heatmaps / metric-encoded charts (dark theme friendly). */

function lerp(a: number, b: number, t: number) { return a + (b - a) * t; }

function rampHex(stops: [number, number, number][], t: number): string {
  const clamped = Math.max(0, Math.min(1, t));
  const seg = clamped * (stops.length - 1);
  const i = Math.min(Math.floor(seg), stops.length - 2);
  const f = seg - i;
  const [r, g, b] = [0, 1, 2].map(k => Math.round(lerp(stops[i][k], stops[i + 1][k], f)));
  return `rgb(${r},${g},${b})`;
}

const RED_YELLOW_GREEN: [number, number, number][] = [
  [249, 65, 68], [249, 199, 79], [144, 190, 109],
];
const BLUES: [number, number, number][] = [
  [23, 37, 84], [29, 78, 216], [96, 165, 250],
];
const VIRIDIS: [number, number, number][] = [
  [68, 1, 84], [33, 145, 140], [253, 231, 37],
];
const RED_BLUE: [number, number, number][] = [
  [239, 68, 68], [31, 41, 55], [59, 130, 246],
];

export type ColorScheme = 'rdylgn' | 'rdylgn_r' | 'blues' | 'viridis' | 'rdbu';

/** t in [0,1] -> css color for the scheme. */
export function scaleColor(t: number, scheme: ColorScheme): string {
  switch (scheme) {
    case 'rdylgn': return rampHex(RED_YELLOW_GREEN, t);
    case 'rdylgn_r': return rampHex(RED_YELLOW_GREEN, 1 - t);
    case 'blues': return rampHex(BLUES, t);
    case 'viridis': return rampHex(VIRIDIS, t);
    case 'rdbu': return rampHex(RED_BLUE, t);
  }
}

/** Red->green ramp for a metric value within [lo, hi] (invert for cost metrics). */
export function metricColor(v: number | null | undefined, lo: number, hi: number, invert = false): string {
  if (v == null || !isFinite(v) || hi === lo) return '#6b7280';
  let t = (v - lo) / (hi - lo);
  if (invert) t = 1 - t;
  return rampHex(RED_YELLOW_GREEN, t);
}
