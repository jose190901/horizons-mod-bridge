import { useEffect, useRef } from 'react';
import type { AppStatus, ProcessStatus } from '../types';

interface Props {
  status: AppStatus | null;
  logLines: string[];
  busy: string | null;
  onStartMinecraft: () => void;
  onStopMinecraft: () => void;
  onStartJava: () => void;
  onStopJava: () => void;
  /** `true` = modo navegador (dados simulados). */
  simulated: boolean;
}

function formatUptime(ms?: number | null): string {
  if (ms === undefined || ms === null || ms < 0) {
    return '—';
  }
  const totalSeconds = Math.floor(ms / 1000);
  const hours = Math.floor(totalSeconds / 3600);
  const minutes = Math.floor((totalSeconds % 3600) / 60);
  const seconds = totalSeconds % 60;
  const pad = (value: number) => String(value).padStart(2, '0');
  return hours > 0
    ? `${hours}:${pad(minutes)}:${pad(seconds)}`
    : `${pad(minutes)}:${pad(seconds)}`;
}

function stateLabel(status: ProcessStatus | undefined): string {
  if (!status) {
    return 'Desconhecido';
  }
  switch (status.state) {
    case 'running':
      return 'Executando';
    case 'exited':
      return 'Encerrado';
    case 'stopped':
      return 'Parado';
    default:
      return 'Desconhecido';
  }
}

function stateClass(status: ProcessStatus | undefined): string {
  if (!status) {
    return 'dot--off';
  }
  return status.state === 'running' ? 'dot--on' : 'dot--off';
}

export function ProcessPanel({
  status,
  logLines,
  busy,
  onStartMinecraft,
  onStopMinecraft,
  onStartJava,
  onStopJava,
  simulated,
}: Props) {
  const logRef = useRef<HTMLDivElement | null>(null);

  // Auto-scroll para o fim do log quando chegarem linhas novas.
  useEffect(() => {
    const node = logRef.current;
    if (node) {
      node.scrollTop = node.scrollHeight;
    }
  }, [logLines.length]);

  const minecraft = status?.minecraft;
  const javaHost = status?.java_host;
  const minecraftRunning = minecraft?.state === 'running';
  const javaRunning = javaHost?.state === 'running';

  return (
    <section className="panel">
      <header className="panel__header">
        <h2 className="panel__title">Processos</h2>
        {simulated ? (
          <span className="badge badge--warn">Dados simulados (navegador)</span>
        ) : null}
      </header>

      <div className="process-grid">
        {/* Minecraft (cliente Rust ou Java instalado) */}
        <article className="process-card">
          <div className="process-card__head">
            <span className={`dot ${stateClass(minecraft)}`} aria-hidden="true" />
            <h3>Minecraft (Java)</h3>
          </div>
          <dl className="kv">
            <dt>Estado</dt>
            <dd>{stateLabel(minecraft)}</dd>
            <dt>PID</dt>
            <dd>{minecraft?.pid ?? '—'}</dd>
            <dt>Uptime</dt>
            <dd>{formatUptime(minecraft?.uptime_ms)}</dd>
          </dl>
          <div className="process-card__actions">
            <button
              type="button"
              className="btn btn--primary"
              disabled={busy !== null || minecraftRunning}
              onClick={onStartMinecraft}
            >
              {busy === 'start_minecraft' ? 'Iniciando…' : 'Iniciar Minecraft'}
            </button>
            <button
              type="button"
              className="btn btn--danger"
              disabled={busy !== null || !minecraftRunning}
              onClick={onStopMinecraft}
            >
              {busy === 'stop_minecraft' ? 'Parando…' : 'Parar'}
            </button>
          </div>
        </article>

        {/* Host Java */}
        <article className="process-card">
          <div className="process-card__head">
            <span className={`dot ${stateClass(javaHost)}`} aria-hidden="true" />
            <h3>Host Java (Ponte)</h3>
          </div>
          <dl className="kv">
            <dt>Estado</dt>
            <dd>{stateLabel(javaHost)}</dd>
            <dt>PID</dt>
            <dd>{javaHost?.pid ?? '—'}</dd>
            <dt>Uptime</dt>
            <dd>{formatUptime(javaHost?.uptime_ms)}</dd>
            <dt>Ponte (TCP)</dt>
            <dd>
              {status?.bridge.connected ? 'Conectada' : 'Desconectada'}
              {status?.bridge.port ? ` · porta ${status.bridge.port}` : ''}
            </dd>
          </dl>
          {status?.bridge.detail ? (
            <p className="process-card__note">{status.bridge.detail}</p>
          ) : null}
          <div className="process-card__actions">
            <button
              type="button"
              className="btn btn--primary"
              disabled={busy !== null || javaRunning}
              onClick={onStartJava}
            >
              {busy === 'start_java_host' ? 'Iniciando…' : 'Iniciar Host Java'}
            </button>
            <button
              type="button"
              className="btn btn--danger"
              disabled={busy !== null || !javaRunning}
              onClick={onStopJava}
            >
              {busy === 'stop_java_host' ? 'Parando…' : 'Parar'}
            </button>
          </div>
        </article>
      </div>

      <div className="log">
        <div className="log__head">
          <span>Log</span>
          <span className="log__count">{logLines.length} linhas</span>
        </div>
        <div className="log__body" ref={logRef} role="log" aria-live="polite">
          {logLines.length === 0 ? (
            <p className="log__empty">Nenhuma linha de log ainda.</p>
          ) : (
            logLines.map((line, index) => (
              <div key={`log-${index}`} className="log__line">
                {line}
              </div>
            ))
          )}
        </div>
      </div>

      {status?.bridge_lines && status.bridge_lines.length > 0 ? (
        <details className="mod-card__details">
          <summary>Linhas HORIZONS-BRIDGE-READY ({status.bridge_lines.length})</summary>
          <pre className="log__pre">{status.bridge_lines.join('\n')}</pre>
        </details>
      ) : null}
    </section>
  );
}
