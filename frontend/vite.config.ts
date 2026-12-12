import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { defineConfig, loadEnv } from 'vite'
import react from '@vitejs/plugin-react'
import tailwindcss from '@tailwindcss/vite'

// Vite config for the MonopolyBench frontend.
const currentDir = path.dirname(fileURLToPath(import.meta.url))
const repoRoot = path.resolve(currentDir, '..')
const contractsPath = path.resolve(repoRoot, 'contracts', 'ts')
const contractsDataPath = path.resolve(repoRoot, 'contracts', 'data')
const srcPath = path.resolve(currentDir, 'src')

export default defineConfig(({ mode }) => ({
  plugins: [react(), tailwindcss()],
  // An explicit default lets Vite discard the unused route imports up front.
  define: { 'import.meta.env.VITE_MB_MODE': JSON.stringify(loadEnv(mode, currentDir).VITE_MB_MODE ?? 'local') },
  resolve: {
    alias: {
      '@': srcPath,
      '@contracts': contractsPath,
      '@contracts-data': contractsDataPath,
    },
  },
  server: {
    fs: {
      allow: [repoRoot],
    },
  },
}))
