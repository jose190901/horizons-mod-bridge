import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';

/**
 * Configuracao do Vite para o launcher Tauri v2.
 *
 * - `server.port` fixo em 1420: o `devUrl` de `tauri.conf.json` aponta para
 *   http://localhost:1420.
 * - `strictPort` evita que o Vite mude de porta silenciosamente (o que
 *   quebraria o `tauri dev`).
 * - O Vite ignora `src-tauri/` no watcher para nao recarregar a cada build.
 */
export default defineConfig({
  plugins: [react()],
  clearScreen: false,
  server: {
    port: 1420,
    strictPort: true,
    host: '127.0.0.1',
    watch: {
      ignored: ['**/src-tauri/**'],
    },
  },
  envPrefix: ['VITE_', 'TAURI_'],
  build: {
    target: 'chrome105',
    sourcemap: true,
  },
});
