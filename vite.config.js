import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'

// https://vite.dev/config/
export default defineConfig({
  plugins: [react()],
  server: {
    allowedHosts: ['.tradesmartai.in'],
    // The dev server is tunneled publicly and serves every file under the repo root:
    // keep the backend's data, code, logs (broker tokens) and notes out of it.
    // First four entries are Vite's defaults (this list replaces them).
    fs: {
      deny: ['.env', '.env.*', '*.{crt,pem}', '**/.git/**',
        '**/logs/**', '**/.venv/**', '**/.claude/**', '**/models/**',
        '*.py', '*.db', '*.log', '*.md', '*.txt', '*.xlsx', '*.sh', '.runpids',
        '.scrip_master_cache.json', 'ai_usage.json', 'invest_plans.json', 'package*.json'],
    },
  },
})
