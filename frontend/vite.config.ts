import { defineConfig, loadEnv } from 'vite'
import react from '@vitejs/plugin-react'
import tailwindcss from '@tailwindcss/vite'
import path from 'node:path'

// Ports are a single source of truth in the project-root .env
// (API_PORT / ML_SERVICE_PORT / FRONTEND_PORT). The UI port and the API base
// URLs the frontend talks to are all derived from there, so changing a port in
// one place updates everything — no hard-coded ports drifting out of sync.
export default defineConfig(({ mode }) => {
  const env = loadEnv(mode, path.resolve(__dirname, '..'), '')
  const pick = (k: string, d: string) => env[k] || process.env[k] || d

  const frontendPort = Number(pick('FRONTEND_PORT', '5173'))
  const apiPort = pick('API_PORT', '8000')
  const mlPort = pick('ML_SERVICE_PORT', '8001')

  // Public base path the bundle is served under. Default '/' keeps the
  // origin-root deploy (docker/nginx.conf) byte-for-byte as before. Set it to
  // deploy into a subfolder of another app without colliding on /assets:
  //   BASE_PATH=/analytics/ npm run build      (or: npm run build:analytics)
  // Every emitted URL then becomes /analytics/assets/..., and BASE_URL feeds the
  // react-router basename in src/lib/consignor.ts so deep links still resolve.
  const rawBase = pick('VITE_BASE_PATH', pick('BASE_PATH', '/'))
  const base = rawBase.endsWith('/') ? rawBase : `${rawBase}/`

  // Explicit VITE_API_URL / VITE_ML_URL win; otherwise derive from the ports.
  const apiUrl = env.VITE_API_URL || `http://localhost:${apiPort}/api/v1`
  const mlUrl = env.VITE_ML_URL || env.ML_SERVICE_URL || `http://localhost:${mlPort}`

  return {
    base,
    plugins: [react(), tailwindcss()],
    server: { port: frontendPort, strictPort: true },
    define: {
      'import.meta.env.VITE_API_URL': JSON.stringify(apiUrl),
      'import.meta.env.VITE_ML_URL': JSON.stringify(mlUrl),
      // Map basemap (src/lib/mapTiles.ts). Empty = the built-in default.
      'import.meta.env.VITE_MAP_TILE_URL': JSON.stringify(pick('VITE_MAP_TILE_URL', '')),
      'import.meta.env.VITE_MAP_TILE_ATTRIBUTION': JSON.stringify(pick('VITE_MAP_TILE_ATTRIBUTION', '')),
      // '0' hides the ML pages (src/lib/features.ts) when the ML service isn't deployed.
      'import.meta.env.VITE_ENABLE_ML': JSON.stringify(pick('VITE_ENABLE_ML', '1')),
    },
  }
})
