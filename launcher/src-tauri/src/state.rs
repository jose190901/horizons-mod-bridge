//! Estado da aplicacao e tipos trocados com o frontend.
//!
//! Todos os tipos serializaveis usam `snake_case` porque o frontend
//! (`src/types.ts`) fala o contrato oficial em snake_case. Apenas os tipos
//! usados exclusivamente na UI (status/log) usam camelCase, e isso esta
//! documentado em `types.ts`.

use std::collections::HashMap;
use std::sync::atomic::AtomicU64;
use std::sync::{Arc, Mutex};

use serde::{Deserialize, Serialize};

use crate::manifest::{ModManifest, Route, SUPPORTED_SCHEMA_VERSION};

// ---------------------------------------------------------------------------
// Modulos
// ---------------------------------------------------------------------------

/// Estado da inspecao de um jar.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum ModState {
    /// Jar aceito e manifest lido (kind='jar') com sucesso.
    Ready,
    /// Jar identificado, mas a inspecao falhou (o manifest pode estar ausente).
    InspectionFailed,
    /// Manifest lido, mas invalido (versao, campos, etc).
    InvalidManifest,
    /// Manifest de `kind='modpack_index'`: descreve um conjunto de jars, nao
    /// um jar unico; o launcher nao o roteia aqui.
    ModpackIndex,
}

/// Decisao de rota de um jar. Se `manifest` estiver ausente (inspecao
/// falhou), a rota e `manual_review` com a razao do erro.
#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct ModEntry {
    /// Caminho absoluto do `.jar`.
    pub path: String,
    /// Nome do arquivo (`source.file_name` do manifest, ou o nome do arquivo).
    pub file_name: String,
    /// SHA-256 calculado localmente (hex minusculo). Pode faltar se o arquivo
    /// nao pode ser lido.
    pub sha256: Option<String>,
    /// Manifest lido (pode ser `None` se a inspecao falhou, ou `kind='modpack_index'`).
    pub manifest: Option<ModManifest>,
    /// Rota efetiva (ja respeita o limite de confianca de 0.7).
    pub route: Route,
    /// Confianca em [0,1] (0 quando nao ha decisao de rota).
    pub confidence: f64,
    /// Justificativas legiveis (do manifest + erros locais).
    pub reasons: Vec<String>,
    /// Estado da inspecao.
    pub state: ModState,
    /// Mensagem de erro legivel (quando `state != Ready`).
    pub error: Option<String>,
    /// Chaves extras encontradas no JSON (auditoria).
    pub unknown_keys: Vec<String>,
}

impl ModEntry {
    /// Entrada de falha padrao: rota manual, confianca 0.
    pub fn failed(path: String, file_name: String, message: String) -> Self {
        ModEntry {
            path,
            file_name,
            sha256: None,
            manifest: None,
            route: Route::ManualReview,
            confidence: 0.0,
            reasons: vec![message.clone()],
            state: ModState::InspectionFailed,
            error: Some(message),
            unknown_keys: Vec::new(),
        }
    }
}

// ---------------------------------------------------------------------------
// Status dos processos
// ---------------------------------------------------------------------------

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum ProcessState {
    Stopped,
    Running,
    Exited,
}

impl ProcessState {
    pub fn label_pt_br(self) -> &'static str {
        match self {
            ProcessState::Stopped => "Parado",
            ProcessState::Running => "Executando",
            ProcessState::Exited => "Encerrado",
        }
    }
}

/// Snapshot de um processo gerenciado.
#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct ProcessStatus {
    pub state: ProcessState,
    /// PID do processo filho, quando em execucao.
    pub pid: Option<u32>,
    /// Instante em que foi iniciado (ms desde epoch Unix).
    pub started_at_ms: Option<u64>,
    /// Duracao em execucao, em ms.
    pub uptime_ms: Option<u64>,
    /// Codigo de saida, quando o processo terminou.
    pub exit_code: Option<i64>,
}

impl ProcessStatus {
    pub fn stopped() -> Self {
        ProcessStatus {
            state: ProcessState::Stopped,
            pid: None,
            started_at_ms: None,
            uptime_ms: None,
            exit_code: None,
        }
    }
}

/// Status geral da aplicacao (resposta de `get_status`).
#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct AppStatus {
    pub minecraft: ProcessStatus,
    pub java_host: ProcessStatus,
    /// Conexao com o host Java pela ponte (loopback).
    pub bridge: crate::bridge_monitor::BridgeStatus,
    /// Rostos ja inspecionados nesta sessao.
    pub mod_count: usize,
    /// Versao do contrato de manifest que o launcher entende.
    pub supported_schema_version: String,
    /// Raiz do projeto resolvida em tempo de execucao (para debug).
    pub project_root: Option<String>,
    /// Linhas repassadas do stdout do host Java (HORIZONS-BRIDGE-READY, ...).
    pub bridge_lines: Vec<String>,
}

// ---------------------------------------------------------------------------
// Busca de executaveis
// ---------------------------------------------------------------------------

/// Configuracao externa (caminhos opcionais que a UI pode sobrescrever).
#[derive(Debug, Clone, Default, Serialize, Deserialize)]
pub struct LauncherSettings {
    /// Caminho explicito para o binario do Minecraft em Rust.
    pub minecraft_binary: Option<String>,
    /// Caminho explicito para `java`.
    pub java_binary: Option<String>,
    /// Caminho explicito para `bridge/host/horizons-host.jar`.
    pub java_host_jar: Option<String>,
    /// Caminho explicito para `tools/inspector/horizons_inspector.py`.
    pub inspector_script: Option<String>,
    /// Caminho explicito para o interpretador Python.
    pub python_binary: Option<String>,
    /// Argumentos extras repassados ao host Java.
    pub java_host_args: Vec<String>,
}

impl LauncherSettings {
    /// Le sobrescritas de variaveis de ambiente. Nao ha arquivo de config
    /// ainda; isso mantem a fase 1 sem I/O de configuracao.
    pub fn from_env() -> Self {
        let env = |k: &str| std::env::var(k).ok().filter(|v| !v.trim().is_empty());
        LauncherSettings {
            minecraft_binary: env("HORIZONS_MINECRAFT_BIN"),
            java_binary: env("HORIZONS_JAVA"),
            java_host_jar: env("HORIZONS_JAVA_HOST_JAR"),
            inspector_script: env("HORIZONS_INSPECTOR"),
            python_binary: env("HORIZONS_PYTHON"),
            java_host_args: Vec::new(),
        }
    }
}

// ---------------------------------------------------------------------------
// Estado gerenciado pelo Tauri
// ---------------------------------------------------------------------------

/// Estado compartilhado registrado com `app.manage(...)`.
///
/// Tudo e `Mutex`-protegido e **nunca** mantemos um `MutexGuard` enquanto
/// executamos um processo filho (isso evita deadlock com comandos concorrentes).
///
/// O Tauri guarda o `Arc<AppState>` via `app.manage(shared)`. As threads
/// internas clonam o `Arc` em vez de emprestar `&AppState`, porque
/// `std::thread::spawn` exige `'static`.
pub struct AppState {
    /// Jars ja inspecionados, por caminho absoluto.
    pub mods: Mutex<Vec<ModEntry>>,
    /// Processos filhos.
    pub processes: Mutex<HashMap<String, crate::process_manager::ManagedProcess>>,
    /// Logs de processo (stdout+stderr), por stream.
    pub logs: Mutex<HashMap<String, Vec<String>>>,
    /// Configuracao resolvida.
    pub settings: Mutex<LauncherSettings>,
    /// Raiz do projeto, resolvida uma vez no setup.
    pub project_root: Mutex<Option<std::path::PathBuf>>,
    /// Linhas do host Java que se parecem com `HORIZONS-BRIDGE-READY`.
    pub bridge_lines: Mutex<Vec<String>>,
    /// Estado da ponte.
    pub bridge: Mutex<crate::bridge_monitor::BridgeStatus>,
    /// Contador de requests (para latencia / correlacao futura).
    pub request_seq: AtomicU64,
}

impl AppState {
    pub fn new() -> Self {
        let mut logs = HashMap::new();
        logs.insert(log_key_minecraft(), Vec::new());
        logs.insert(log_key_java_host(), Vec::new());
        logs.insert(log_key_bridge(), Vec::new());
        AppState {
            mods: Mutex::new(Vec::new()),
            processes: Mutex::new(HashMap::new()),
            logs: Mutex::new(logs),
            settings: Mutex::new(LauncherSettings::from_env()),
            project_root: Mutex::new(None),
            bridge_lines: Mutex::new(Vec::new()),
            bridge: Mutex::new(crate::bridge_monitor::BridgeStatus::disconnected()),
            request_seq: AtomicU64::new(1),
        }
    }

    /// Numero maximo de linhas de log por stream (evita crescimento ilimitado).
    pub const MAX_LOG_LINES: usize = 2000;

    /// Acrescenta uma linha a um stream de log, truncando o inicio se passar
    /// do limite. Nunca entra em pânico por lock envenenado.
    pub fn push_log(&self, stream: &str, line: String) {
        push_log_line(&self.logs, stream, line);
    }

    /// Le as linhas de log de um stream (copia).
    pub fn read_log(&self, stream: &str) -> Vec<String> {
        let logs = lock_logs(&self.logs);
        logs.get(stream).cloned().unwrap_or_default()
    }
}

impl Default for AppState {
    fn default() -> Self {
        Self::new()
    }
}

/// Chave de processo: Minecraft em Rust.
pub fn log_key_minecraft() -> String {
    "minecraft".to_string()
}

/// Chave de processo: host Java.
pub fn log_key_java_host() -> String {
    "java_host".to_string()
}

/// Chave de processo: marcador da ponte.
pub fn log_key_bridge() -> String {
    "bridge".to_string()
}

/// Versao do contrato exposta ao frontend.
pub fn supported_schema_version() -> String {
    SUPPORTED_SCHEMA_VERSION.to_string()
}

/// Tipo compartilhado entre threads monitoras e o estado da aplicacao.
pub type SharedState = Arc<AppState>;

/// Tira o lock de logs sem `panic` em caso de envenenamento.
fn lock_logs(
    logs: &Mutex<HashMap<String, Vec<String>>>,
) -> std::sync::MutexGuard<'_, HashMap<String, Vec<String>>> {
    match logs.lock() {
        Ok(guard) => guard,
        Err(poisoned) => poisoned.into_inner(),
    }
}

/// Escreve uma linha em um stream de log (livre de funcao e reutilizavel por
/// threads, que recebem o `Arc<Mutex<...>>` clonado).
pub fn push_log_line(logs: &Mutex<HashMap<String, Vec<String>>>, stream: &str, line: String) {
    let mut guard = lock_logs(logs);
    let buffer = guard.entry(stream.to_string()).or_default();
    buffer.push(line);
    if buffer.len() > AppState::MAX_LOG_LINES {
        let excess = buffer.len() - AppState::MAX_LOG_LINES;
        buffer.drain(0..excess);
    }
}
