import { defineConfig, loadEnv } from 'vite'
import react from '@vitejs/plugin-react'
import tailwindcss from '@tailwindcss/vite'
import path from 'node:path'

// Read FRONTEND_PORT from the project-root .env (one level up). Keeps the
// frontend port a single-source-of-truth alongside API_PORT / ML_SERVICE_PORT.
export default defineConfig(({ mode }) => {
  const rootEnv = loadEnv(mode, path.resolve(__dirname, '..'), '')
  const port = Number(rootEnv.FRONTEND_PORT || process.env.FRONTEND_PORT || 5175)
  return {
    plugins: [react(), tailwindcss()],
    server: { port, strictPort: true },
  }
})
