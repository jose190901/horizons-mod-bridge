/**
 * Camada de acesso ao backend.
 *
 * Em Tauri (`window.__TAURI_INTERNALS__` presente) chama `invoke` do
 * `@tauri-apps/api/core`. Em um navegador comum a API nao existe, entao a UI
 * continua funcionando com DADOS SIMULADOS e uma flag `isTauri === false`.
 */

import { invoke as tauriInvoke } from '@tauri-apps/api/core';
import { listen as tauriListen } from '@tauri-apps/api/event';
import type { AppStatus, ModEntry, Route } from './types';
import { CONFIDENCE_THRESHOLD } from './types';

/** `true` quando rodando dentro da shell Tauri. */
export function isTauriRuntime(): boolean {
  const w = window as unknown as { __TAURI_INTERNALS__?: unknown };
  return typeof w !== 'undefined' && w.__TAURI_INTERNALS__ !== undefined;
}

export const isTauri = isTauriRuntime();

type InvokeArgs = Record<string, unknown> | undefined;

/**
 * Wrapper de `invoke` que nunca rejeita so por falta do runtime.
 * Em modo navegador o erro e explicito ("indisponivel no navegador").
 */
export async function call<T>(command: string, args?: InvokeArgs): Promise<T> {
  if (!isTauri) {
    const simulated = browserMock(command, args);
    if (simulated !== undefined) {
      return simulated as T;
    }
    throw new Error(
      `Backend indisponível no navegador (comando "${command}"). Abra pela shell do Tauri.`,
    );
  }
  return tauriInvoke<T>(command, args);
}

// ---------------------------------------------------------------------------
// Comandos
// ---------------------------------------------------------------------------

export function scanJars(paths: string[]): Promise<ModEntry[]> {
  return call<ModEntry[]>('scan_jars', { paths });
}

/**
 * Abre o dialogo de arquivos nativo para escolher `.jar` (multiplos).
 * Devolve os caminhos absolutos escolhidos (vazio se o usuario cancelar).
 */
export function pickJars(): Promise<string[]> {
  return call<string[]>('pick_jars', undefined);
}

export function getStatus(): Promise<AppStatus> {
  return call<AppStatus>('get_status', undefined);
}

export function startMinecraft(): Promise<string> {
  return call<string>('start_minecraft', undefined);
}

export function stopMinecraft(): Promise<string> {
  return call<string>('stop_minecraft', undefined);
}

export function startJavaHost(): Promise<string> {
  return call<string>('start_java_host', undefined);
}

export function stopJavaHost(): Promise<string> {
  return call<string>('stop_java_host', undefined);
}

export function readBridgeLog(stream?: string): Promise<string[]> {
  return call<string[]>('read_bridge_log', { stream });
}

export function resetMods(): Promise<void> {
  return call<void>('reset_mods', undefined);
}

export function listBridgeLines(): Promise<string[]> {
  return call<string[]>('list_bridge_lines', undefined);
}

// ---------------------------------------------------------------------------
// Eventos nativos (drag-and-drop do SO)
// ---------------------------------------------------------------------------

/** Nome do evento emitido pelo backend com `ModEntry[]` de um drop. */
export const EVENT_DROP_JARS = 'drop-jars';
/** Nome do evento emitido pelo backend quando o drop nao tinha `.jar`. */
export const EVENT_DROP_IGNORED = 'drop-jars-ignored';

/**
 * Registra um listener para um evento emitido pelo backend.
 *
 * Fora do Tauri (modo navegador) devolve um `unlisten` no-op: nao ha eventos
 * nativos. O `listen` do Tauri e assincrono, entao retornamos uma funcao que
 * cancela mesmo que a promessa ainda nao tenha resolvido.
 */
export function onBackendEvent<T>(
  event: string,
  handler: (payload: T) => void,
): () => void {
  if (!isTauri) {
    return () => undefined;
  }
  let unlisten: (() => void) | null = null;
  let cancelled = false;
  void tauriListen<T>(event, (e) => handler(e.payload)).then((fn) => {
    if (cancelled) {
      fn();
    } else {
      unlisten = fn;
    }
  });
  return () => {
    cancelled = true;
    unlisten?.();
    unlisten = null;
  };
}

// ---------------------------------------------------------------------------
// Modo navegador: dados simulados
// ---------------------------------------------------------------------------

/** Log simulado compartilhado entre chamadas para a UI parecer viva. */
const mockLog: string[] = [
  '[java_host] [processo] host Java iniciado (pid 12345), jar=bridge/host/horizons-host.jar',
  '[bridge] HORIZONS-BRIDGE-READY {"port":51234,"token":"simulado"}',
  '[bridge] aguardando decodificacao FlatBuffers (flatc nao gerado)',
];

let mockMinecraftRunning = false;
let mockJavaRunning = true;

function mockStatus(): AppStatus {
  return {
    minecraft: mockMinecraftRunning
      ? { state: 'running', pid: 4242, started_at_ms: Date.now() - 61_000, uptime_ms: 61_000, exit_code: null }
      : { state: 'stopped', pid: null, started_at_ms: null, uptime_ms: null, exit_code: null },
    java_host: mockJavaRunning
      ? { state: 'running', pid: 12345, started_at_ms: Date.now() - 300_000, uptime_ms: 300_000, exit_code: null }
      : { state: 'stopped', pid: null, started_at_ms: null, uptime_ms: null, exit_code: null },
    bridge: {
      connected: false,
      port: 51234,
      frames_received: 0,
      frames_rejected: 0,
      last_error: null,
      last_frame_at_ms: null,
      host_state: 'unknown',
      detail: 'Modo navegador: dados simulados. A ponte real só funciona dentro do Tauri.',
    },
    mod_count: 3,
    supported_schema_version: '1.0.0',
    project_root: 'C:\\…\\modjavaparahorizons (simulado)',
    bridge_lines: ['HORIZONS-BRIDGE-READY {"port":51234,"token":"simulado"}'],
  };
}

/**
 * Jars simulados com as QUATRO rotas representadas, incluindo um caso de
 * confianca abaixo do limite (0.62 => a UI deve exibir Revisao Manual).
 */
export const MOCK_MODS: ModEntry[] = [
  mockEntry('More Textures.jar', 'assets_only', 0.94, [
    'Nenhuma classe .class encontrada.',
    'Somente assets e data pack.',
  ]),
  mockEntry('AdventureBridge.jar', 'bridge', 0.88, [
    '312 classes com 14 mixins injetando em classes do cliente.',
    'Depende de FabricAPI (networking).',
  ]),
  mockEntry('TinyTweak.jar', 'rust_port', 0.81, [
    'Apenas registros simples (blocks/items); sem mixins.',
    'Pode ser reimplementado com as APIs do cliente Rust.',
  ]),
  mockEntry('Mystery.jar', 'bridge', 0.62, [
    'Detectados mixins e classes sem pacote de origem reconhecido.',
    'Confiança abaixo de 70%: requer Revisão Manual.',
  ]),
];

function mockEntry(
  fileName: string,
  route: Route,
  confidence: number,
  reasons: string[],
): ModEntry {
  const sha = 'a'.repeat(64);
  return {
    path: `C:\\…\\jars\\${fileName}`,
    file_name: fileName,
    sha256: sha,
    manifest: null,
    // O backend aplica o limite de confianca; o mock faz o mesmo.
    route: confidence >= CONFIDENCE_THRESHOLD ? route : 'manual_review',
    confidence,
    reasons,
    state: 'ready',
    error: null,
    unknown_keys: [],
  };
}

/**
 * Responde comandos no modo navegador. Retorna `undefined` para comandos que
 * nao tem simulacao (a UI mostrara erro explicito).
 */
function browserMock(command: string, args: InvokeArgs): unknown {
  switch (command) {
    case 'get_status':
      return mockStatus();
    case 'scan_jars': {
      // Simula a inspecao devolvendo um mock por jar informado.
      const paths = (args?.paths as string[] | undefined) ?? [];
      if (paths.length === 0) {
        return [];
      }
      return paths.map((path, index) => {
        const base = MOCK_MODS[index % MOCK_MODS.length];
        const fileName = path.split(/[\\/]/).pop() || path;
        return { ...base, path, file_name: fileName };
      });
    }
    case 'pick_jars':
      return [];
    case 'start_minecraft':
      mockMinecraftRunning = true;
      mockLog.push('[minecraft] (simulado) Minecraft Java iniciado');
      return 'Simulado: Minecraft iniciado.';
    case 'stop_minecraft':
      mockMinecraftRunning = false;
      mockLog.push('[minecraft] (simulado) Minecraft Java encerrado');
      return 'Simulado: Minecraft encerrado.';
    case 'start_java_host':
      mockJavaRunning = true;
      mockLog.push('[java_host] (simulado) host Java iniciado');
      return 'Simulado: host Java iniciado.';
    case 'stop_java_host':
      mockJavaRunning = false;
      mockLog.push('[java_host] (simulado) host Java encerrado');
      return 'Simulado: host Java encerrado.';
    case 'read_bridge_log':
      return [...mockLog];
    case 'reset_mods':
      return undefined;
    case 'list_bridge_lines':
      return ['HORIZONS-BRIDGE-READY {"port":51234,"token":"simulado"}'];
    default:
      return undefined;
  }
}
