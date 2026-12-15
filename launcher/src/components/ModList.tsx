import type { ModEntry, Route } from '../types';
import { CONFIDENCE_THRESHOLD, MOD_STATE_LABELS, ROUTE_LABELS } from '../types';

interface Props {
  entries: ModEntry[];
  onClear: () => void;
}

/** Ordem de exibicao das quatro rotas. */
const ROUTE_ORDER: Route[] = ['assets_only', 'bridge', 'rust_port', 'manual_review'];

/** Classe CSS de cor por rota (tambem usado no selo). */
export function routeClass(route: Route): string {
  switch (route) {
    case 'assets_only':
      return 'route--assets';
    case 'bridge':
      return 'route--bridge';
    case 'rust_port':
      return 'route--rust';
    case 'manual_review':
      return 'route--manual';
    default:
      return 'route--manual';
  }
}

function formatPercent(confidence: number): string {
  const clamped = Math.max(0, Math.min(1, confidence));
  return `${Math.round(clamped * 100)}%`;
}

export function ModList({ entries, onClear }: Props) {
  const counts = entries.reduce<Record<string, number>>((acc, entry) => {
    acc[entry.route] = (acc[entry.route] ?? 0) + 1;
    return acc;
  }, {});

  if (entries.length === 0) {
    return (
      <section className="panel">
        <h2 className="panel__title">Compatibilidade</h2>
        <p className="empty">Nenhum jar adicionado. Arraste arquivos .jar acima.</p>
      </section>
    );
  }

  return (
    <section className="panel">
      <header className="panel__header">
        <h2 className="panel__title">Compatibilidade</h2>
        <button type="button" className="btn btn--ghost" onClick={onClear}>
          Limpar lista
        </button>
      </header>

      <div className="route-summary">
        {ROUTE_ORDER.map((route) => (
          <div key={route} className={`route-chip ${routeClass(route)}`}>
            <span className="route-chip__count">{counts[route] ?? 0}</span>
            <span className="route-chip__label">{ROUTE_LABELS[route]}</span>
          </div>
        ))}
      </div>

      <ul className="mod-list">
        {entries.map((entry) => (
          <ModCard key={entry.path} entry={entry} />
        ))}
      </ul>
    </section>
  );
}

function ModCard({ entry }: { entry: ModEntry }) {
  const manifest = entry.manifest ?? null;
  const modName = manifest?.mod?.name || manifest?.mod?.id || entry.file_name;
  const modId = manifest?.mod?.id;
  const modVersion = manifest?.mod?.version;
  const loaders = manifest?.mod?.loaders
    ?.map((loader) => loader.loader ?? 'unknown')
    .join(', ');
  const effectiveRoute: Route = entry.route;
  const clipped = entry.confidence < CONFIDENCE_THRESHOLD;
  const warnings = manifest?.warnings ?? [];
  const classesTotal = manifest?.content?.classes?.total;
  const injectionCount = manifest?.content?.mixins?.injection_count;
  const nativeLibs = manifest?.content?.native?.libraries;

  return (
    <li className={`mod-card ${routeClass(effectiveRoute)}`}>
      <div className="mod-card__top">
        <div className="mod-card__names">
          <h3 className="mod-card__name" title={entry.path}>
            {modName}
          </h3>
          <p className="mod-card__file">
            {entry.file_name}
            {modVersion ? ` · v${modVersion}` : ''}
            {loaders ? ` · ${loaders}` : ''}
          </p>
          {modId && modId !== modName ? (
            <p className="mod-card__file">mod id: {modId}</p>
          ) : null}
        </div>
        <div className="mod-card__badges">
          <span className={`route-badge ${routeClass(effectiveRoute)}`}>
            {ROUTE_LABELS[effectiveRoute]}
          </span>
          {entry.state !== 'ready' ? (
            <span className="route-badge route--manual">
              {MOD_STATE_LABELS[entry.state]}
            </span>
          ) : null}
          {clipped && effectiveRoute !== 'manual_review' ? (
            <span className="route-badge route--manual">Confiança baixa</span>
          ) : null}
        </div>
      </div>

      <div className="confidence">
        <div className="confidence__bar">
          <div
            className="confidence__fill"
            style={{ width: formatPercent(entry.confidence) }}
          />
          <div
            className="confidence__threshold"
            style={{ left: formatPercent(CONFIDENCE_THRESHOLD) }}
            title="Limite de 70% do contrato"
          />
        </div>
        <span className="confidence__value">
          confiança: {formatPercent(entry.confidence)}
        </span>
      </div>

      <ul className="reasons">
        {entry.reasons.map((reason, index) => (
          <li key={`${entry.path}-reason-${index}`}>{reason}</li>
        ))}
      </ul>

      {entry.error ? (
        <p className="mod-card__error">Falha na inspeção: {entry.error}</p>
      ) : null}

      {warnings.length > 0 ? (
        <details className="mod-card__details">
          <summary>Avisos da inspeção ({warnings.length})</summary>
          <ul className="reasons">
            {warnings.map((warning, index) => (
              <li key={`${entry.path}-warning-${index}`}>
                <strong>{warning.code ?? 'AVISO'}</strong>: {warning.message ?? ''}
              </li>
            ))}
          </ul>
        </details>
      ) : null}

      {manifest ? (
        <details className="mod-card__details">
          <summary>Detalhes da inspeção</summary>
          <dl className="kv">
            <dt>kind</dt>
            <dd>{manifest.kind ?? 'jar'}</dd>
            <dt>schema_version</dt>
            <dd>{manifest.schema_version}</dd>
            <dt>manifest_id</dt>
            <dd>{manifest.manifest_id}</dd>
            <dt>gerado em</dt>
            <dd>{manifest.generated_at}</dd>
            {manifest.source?.size_bytes !== undefined ? (
              <>
                <dt>tamanho</dt>
                <dd>{(manifest.source.size_bytes / 1024).toFixed(1)} KiB</dd>
              </>
            ) : null}
            <dt>classes</dt>
            <dd>{classesTotal ?? '—'}</dd>
            <dt>mixins (injeções)</dt>
            <dd>{injectionCount ?? '—'}</dd>
            <dt>libs nativas</dt>
            <dd>{nativeLibs ? nativeLibs.length : '—'}</dd>
            {manifest.source?.sha256 ? (
              <>
                <dt>sha256</dt>
                <dd className="kv__mono">{manifest.source.sha256}</dd>
              </>
            ) : null}
          </dl>
        </details>
      ) : null}

      {entry.unknown_keys.length > 0 ? (
        <p className="mod-card__error">
          Chaves desconhecidas no manifest (auditoria): {entry.unknown_keys.join(', ')}
        </p>
      ) : null}
    </li>
  );
}
