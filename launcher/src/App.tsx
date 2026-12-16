import { useCallback, useEffect, useState } from 'react';
import * as api from './api';
import { DropZone } from './components/DropZone';
import { ModList } from './components/ModList';
import { ProcessPanel } from './components/ProcessPanel';
import type { AppStatus, ModEntry } from './types';

/** Intervalo de polling do status (barato: um comando Tauri por tick). */
const STATUS_POLL_MS = 1000;

/** Intervalo de atualizacao do log. */
const LOG_POLL_MS = 1500;

export default function App() {
  const [entries, setEntries] = useState<ModEntry[]>([]);
  const [status, setStatus] = useState<AppStatus | null>(null);
  const [logLines, setLogLines] = useState<string[]>([]);
  const [busy, setBusy] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const simulated = !api.isTauri;

  const setErrorOnce = useCallback((message: string) => {
    setError(message);
  }, []);

  // ---------------------------------------------------------------------
  // Polling de status e log
  // ---------------------------------------------------------------------
  useEffect(() => {
    let cancelled = false;

    const pollStatus = async () => {
      try {
        const next = await api.getStatus();
        if (!cancelled) {
          setStatus(next);
        }
      } catch (pollError) {
        if (!cancelled) {
          setErrorOnce(
            pollError instanceof Error ? pollError.message : String(pollError),
          );
        }
      }
    };

    const pollLog = async () => {
      try {
        const lines = await api.readBridgeLog('all');
        if (!cancelled) {
          setLogLines(lines);
        }
      } catch {
        // Log indisponivel nao deve derrubar a UI.
      }
    };

    void pollStatus();
    void pollLog();

    const statusTimer = window.setInterval(() => void pollStatus(), STATUS_POLL_MS);
    const logTimer = window.setInterval(() => void pollLog(), LOG_POLL_MS);

    return () => {
      cancelled = true;
      window.clearInterval(statusTimer);
      window.clearInterval(logTimer);
    };
  }, [setErrorOnce]);

  // ---------------------------------------------------------------------
  // Acoes
  // ---------------------------------------------------------------------
  const runAction = useCallback(
    async (name: string, action: () => Promise<string>) => {
      setBusy(name);
      setError(null);
      try {
        const message = await action();
        setNotice(message);
      } catch (actionError) {
        setError(actionError instanceof Error ? actionError.message : String(actionError));
      } finally {
        setBusy(null);
      }
    },
    [],
  );

  const handleScanned = useCallback((incoming: ModEntry[]) => {
    setEntries((current) => {
      // Substitui entradas de mesmo caminho (re-inspecao).
      const byPath = new Map<string, ModEntry>();
      for (const entry of current) {
        byPath.set(entry.path, entry);
      }
      for (const entry of incoming) {
        byPath.set(entry.path, entry);
      }
      return Array.from(byPath.values()).sort((a, b) =>
        a.file_name.localeCompare(b.file_name),
      );
    });
    setNotice(`${incoming.length} jar(s) inspecionado(s).`);
  }, []);

  const handleClear = useCallback(() => {
    setEntries([]);
    void api.resetMods().catch(() => undefined);
  }, []);

  // Drag-and-drop nativo: com `dragDropEnabled: true`, o SO entrega os
  // caminhos absolutos ao Rust (`WindowEvent::DragDrop`), que inspeciona e
  // emite `drop-jars` para ca. O `File.path` do HTML5 nao existe no WebView2.
  useEffect(() => {
    const offDropped = api.onBackendEvent<ModEntry[]>(api.EVENT_DROP_JARS, (entries) => {
      handleScanned(entries);
    });
    const offIgnored = api.onBackendEvent<string>(api.EVENT_DROP_IGNORED, (message) => {
      setError(message);
    });
    return () => {
      offDropped();
      offIgnored();
    };
  }, [handleScanned]);

  // Impede que o Chromium abra o arquivo quando o drop acontece fora da area.
  useEffect(() => {
    const handler = (event: Event) => {
      event.preventDefault();
    };
    window.addEventListener('dragover', handler);
    window.addEventListener('drop', handler);
    return () => {
      window.removeEventListener('dragover', handler);
      window.removeEventListener('drop', handler);
    };
  }, []);

  return (
    <div className="app">
      <header className="app__header">
        <div>
          <h1 className="app__title">Horizons — Launcher</h1>
          <p className="app__subtitle">
            Roteamento de mods Java para as três trilhas: assets, ponte Java e
            conversão para Rust.
          </p>
        </div>
        <div className="app__meta">
          {simulated ? (
            <span className="badge badge--warn">Modo navegador · dados simulados</span>
          ) : (
            <span className="badge badge--ok">Shell Tauri</span>
          )}
          {status ? (
            <span className="badge">
              contrato de manifest v{status.supported_schema_version}
            </span>
          ) : null}
        </div>
      </header>

      {notice ? (
        <div className="banner banner--info" role="status">
          <span>{notice}</span>
          <button
            type="button"
            className="btn btn--ghost btn--small"
            onClick={() => setNotice(null)}
          >
            Fechar
          </button>
        </div>
      ) : null}

      {error ? (
        <div className="banner banner--error" role="alert">
          <span>{error}</span>
          <button
            type="button"
            className="btn btn--ghost btn--small"
            onClick={() => setError(null)}
          >
            Fechar
          </button>
        </div>
      ) : null}

      <main className="app__main">
        <DropZone
          onScanned={handleScanned}
          onError={setErrorOnce}
          note={
            simulated
              ? 'Modo navegador: a inspeção real exige a shell do Tauri. Arrastar aqui devolve dados simulados.'
              : undefined
          }
        />

        <ModList entries={entries} onClear={handleClear} />

        <ProcessPanel
          status={status}
          logLines={logLines}
          busy={busy}
          simulated={simulated}
          onStartMinecraft={() =>
            void runAction('start_minecraft', () => api.startMinecraft())
          }
          onStopMinecraft={() =>
            void runAction('stop_minecraft', () => api.stopMinecraft())
          }
          onStartJava={() => void runAction('start_java_host', () => api.startJavaHost())}
          onStopJava={() => void runAction('stop_java_host', () => api.stopJavaHost())}
        />

        <footer className="app__footer">
          <span>
            Raiz do projeto:{' '}
            <code>{status?.project_root ?? 'não resolvida'}</code>
          </span>
          <span>
            Jars inspecionados nesta sessão: {status?.mod_count ?? entries.length}
          </span>
        </footer>
      </main>
    </div>
  );
}
