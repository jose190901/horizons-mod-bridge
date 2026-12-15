/**
 * Interfaces TypeScript que espelham `docs/contracts/mod_manifest.schema.json`
 * EXATAMENTE (nomes em snake_case, mesmos enums, mesma opcionalidade).
 *
 * Regra: se o schema muda, este arquivo muda junto.
 * `launcher/tools/verify_static.py` compara os dois e falha se divergirem.
 *
 * Observacao: o schema usa `allOf`/`anyOf`/`if` para tornar campos
 * condicionalmente obrigatorios, por isso quase tudo aqui e opcional (`?`).
 *
 * Os tipos marcados com `// backend` NAO fazem parte do contrato do inspetor —
 * sao os tipos que o backend Rust (Tauri) devolve para a UI.
 */

// ---------------------------------------------------------------------------
// Enums do contrato
// ---------------------------------------------------------------------------

/** `kind` — discrimina a forma do documento. Default no schema: `"jar"`. */
export type ManifestKind = 'jar' | 'modpack_index';

/** `target_decision.route` (e `modpack.entries[].route`) */
export type Route = 'assets_only' | 'bridge' | 'rust_port' | 'manual_review';

/** `mod.loaders[].loader` */
export type LoaderKind = 'fabric' | 'forge' | 'neoforge' | 'quilt' | 'unknown';

/** `mod.environment` — note o literal `"*"`. */
export type Environment = 'client' | 'server' | '*' | 'unknown';

/** `mod.dependencies[].kind` */
export type DependencyKind =
  | 'required'
  | 'optional'
  | 'bundled'
  | 'discouraged'
  | 'incompatible'
  | 'unknown';

/** `content.mixins.targets[].injection_types[]` */
export type InjectionType =
  | 'inject'
  | 'redirect'
  | 'modify_arg'
  | 'modify_variable'
  | 'overwrite'
  | 'accessor'
  | 'invoker'
  | 'unknown';

/** `content.mixins.targets[].risk` */
export type RiskLevel = 'low' | 'medium' | 'high';

// ---------------------------------------------------------------------------
// Estruturas do contrato
// ---------------------------------------------------------------------------

export interface Producer {
  tool?: string;
  version?: string;
  profile?: string;
}

export interface Source {
  file_name?: string;
  sha256?: string;
  size_bytes?: number;
  entry_count?: number;
}

export interface ModpackEntry {
  manifest_id?: string;
  sha256?: string;
  /** Caminho RELATIVO ao diretorio do modpack (nunca absoluto). */
  local_path?: string;
  route?: Route;
}

export interface ModpackIndex {
  name?: string;
  jar_count?: number;
  entries?: ModpackEntry[];
}

export interface Entrypoint {
  kind?: string;
  class?: string;
}

export interface LoaderInfo {
  loader?: LoaderKind;
  metadata_file?: string;
  loader_version_range?: string;
  entrypoints?: Entrypoint[];
}

export interface Dependency {
  mod_id?: string;
  version_range?: string;
  kind?: DependencyKind;
}

export interface NestedJar {
  path?: string;
  sha256?: string;
}

export interface ModInfo {
  id?: string;
  name?: string;
  /** Opcional: jars antigos usam `${file.jarVersion}`. */
  version?: string;
  description?: string;
  authors?: string[];
  license?: string;
  homepage?: string;
  loaders?: LoaderInfo[];
  minecraft_version_range?: string;
  environment?: Environment;
  dependencies?: Dependency[];
  nested_jars?: NestedJar[];
}

export interface DecisionSignals {
  has_classes?: boolean;
  class_count?: number;
  mixin_count?: number;
  redirects_rendering?: boolean;
  uses_native_code?: boolean;
  uses_reflection_or_asm?: boolean;
  only_recipes_and_textures?: boolean;
}

export interface TargetDecision {
  route: Route;
  /** [0,1] — abaixo de 0.7 a UI deve exibir revisao manual. */
  confidence: number;
  reasons: string[];
  signals?: DecisionSignals;
}

export interface AssetContent {
  textures?: string[];
  models?: string[];
  sounds?: string[];
  lang?: string[];
  blockstates?: string[];
  other?: string[];
  counts?: Record<string, number>;
  /** `patternProperties`: categorias adicionais descobertas. */
  [category: string]: string[] | Record<string, number> | undefined;
}

export interface DataContent {
  recipes?: string[];
  tags?: string[];
  loot_tables?: string[];
  advancements?: string[];
  other?: string[];
  counts?: Record<string, number>;
  /** `patternProperties`: categorias adicionais descobertas. */
  [category: string]: string[] | Record<string, number> | undefined;
}

export interface ClassPackage {
  package?: string;
  class_count?: number;
  class_names?: string[];
}

export interface ClassContent {
  total?: number;
  packages?: ClassPackage[];
  entry_points?: string[];
}

export interface MixinConfig {
  file?: string;
  package?: string;
  min_version?: string;
  compatibility_level?: string;
  mixins?: string[];
  client?: string[];
  server?: string[];
}

export interface MixinTarget {
  target_class?: string;
  mixins?: string[];
  injection_types?: InjectionType[];
  risk?: RiskLevel;
}

export interface MixinContent {
  configs?: MixinConfig[];
  targets?: MixinTarget[];
  injection_count?: number;
}

export interface NativeLibrary {
  path?: string;
  platform?: string;
}

export interface NativeContent {
  libraries?: NativeLibrary[];
}

export interface Content {
  assets?: AssetContent;
  data?: DataContent;
  classes?: ClassContent;
  mixins?: MixinContent;
  native?: NativeContent;
  other?: string[];
}

export interface Warning {
  code?: string;
  message?: string;
  location?: string;
}

/**
 * Raiz do manifest — um arquivo por `.jar` inspecionado (`kind: "jar"`) ou um
 * indice agregado (`kind: "modpack_index"`).
 */
export interface ModManifest {
  schema_version: string;
  manifest_id: string;
  generated_at: string;
  kind?: ManifestKind;
  modpack?: ModpackIndex;
  producer?: Producer;
  source?: Source;
  /** Campo JSON literalmente `mod`. */
  mod?: ModInfo;
  target_decision?: TargetDecision;
  content?: Content;
  warnings?: Warning[];
}

// ---------------------------------------------------------------------------
// Tipos do backend (nao fazem parte do contrato do inspetor)
// ---------------------------------------------------------------------------

/** backend: estado da inspecao de um jar. */
export type ModState = 'ready' | 'inspection_failed' | 'invalid_manifest' | 'modpack_index';

/** backend: `ModEntry` de `state.rs`. */
export interface ModEntry {
  path: string;
  file_name: string;
  sha256?: string | null;
  manifest?: ModManifest | null;
  route: Route;
  confidence: number;
  reasons: string[];
  state: ModState;
  error?: string | null;
  unknown_keys: string[];
}

/** backend: `ProcessState` de `state.rs`. */
export type ProcessState = 'stopped' | 'running' | 'exited';

/** backend: `ProcessStatus` de `state.rs`. */
export interface ProcessStatus {
  state: ProcessState;
  pid?: number | null;
  started_at_ms?: number | null;
  uptime_ms?: number | null;
  exit_code?: number | null;
}

/** `HostState` do `bridge_protocol.fbs`, mais `unknown` (sem decodificacao). */
export type HostState =
  | 'unknown'
  | 'starting'
  | 'loading_world'
  | 'running'
  | 'paused'
  | 'stopping'
  | 'crashed'
  | 'stopped';

/** backend: `BridgeStatus` de `bridge_monitor.rs`. */
export interface BridgeStatus {
  connected: boolean;
  port?: number | null;
  frames_received: number;
  frames_rejected: number;
  last_error?: string | null;
  last_frame_at_ms?: number | null;
  host_state: HostState;
  detail: string;
}

/** backend: `AppStatus` de `state.rs`. */
export interface AppStatus {
  minecraft: ProcessStatus;
  java_host: ProcessStatus;
  bridge: BridgeStatus;
  mod_count: number;
  supported_schema_version: string;
  project_root?: string | null;
  bridge_lines: string[];
}

// ---------------------------------------------------------------------------
// Rotulos (pt-BR) — fonte unica para a UI
// ---------------------------------------------------------------------------

export const ROUTE_LABELS: Record<Route, string> = {
  assets_only: 'Apenas Assets/Dados',
  bridge: 'Compatível via Ponte',
  rust_port: 'Convertível para Rust',
  manual_review: 'Revisão Manual',
};

/** Rotulos de estado da inspecao. */
export const MOD_STATE_LABELS: Record<ModState, string> = {
  ready: 'Pronto',
  inspection_failed: 'Inspeção falhou',
  invalid_manifest: 'Manifest inválido',
  modpack_index: 'Índice de modpack',
};

/** Limite de confianca do contrato: abaixo disso o launcher exibe revisao manual. */
export const CONFIDENCE_THRESHOLD = 0.7;
