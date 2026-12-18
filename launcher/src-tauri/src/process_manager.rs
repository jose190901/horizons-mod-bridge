//! Gerenciamento dos processos filhos:
//!
//! * **Minecraft em Rust** (binario em `target/` ou configurado).
//! * **Host Java** (`java -jar bridge/host/horizons-host.jar ...`).
//!
//! ## Modelo de concorrencia (importante)
//!
//! * Cada processo filho vive em um `Mutex<HashMap<String, ManagedProcess>>`
//!   dentro de `AppState`, registrado no Tauri via `app.manage(Arc<AppState>)`.
//! * As funcoes publicas recebem `&Arc<AppState>`: a thread de leitura clona o
//!   `Arc` (threads `spawn` exigem `'static`).
//! * Ao iniciar, pegamos os pipes de stdout/stderr, movemos o `Child` para o
//!   mapa e disparamos **uma** thread de leitura por pipe. Isso evita deadlock
//!   quando o filho escreve mais que o buffer do pipe.
//! * `stop` remove o processo do mapa, chama `kill()` e `wait()` (reap do
//!   zumbi) e loga o codigo de saida.
//! * **Nunca** seguramos o `MutexGuard` durante espera longa.
//!
//! ## Intervalo de polling
//!
//! O status e consultado com `try_wait` a cada `STATUS_POLL_INTERVAL` =
//! **200 ms**, sempre com `sleep` entre tentativas — nunca em busy-loop.

use std::collections::HashMap;
use std::io::{BufRead, BufReader, Read};
use std::path::{Path, PathBuf};
use std::process::{Child, Command, Stdio};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::Arc;
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};

use crate::inspector::hide_console_window;
use crate::state::{
    log_key_bridge, log_key_java_host, log_key_minecraft, AppState,
    LauncherSettings, ProcessState, ProcessStatus, SharedState,
};

/// Intervalo de polling do status dos filhos.
pub const STATUS_POLL_INTERVAL: Duration = Duration::from_millis(200);

/// Caminho padrao do host Java, relativo a raiz do projeto.
pub const JAVA_HOST_RELATIVE_PATH: &str = "bridge/host/horizons-host.jar";

/// Candidatos de binario do Minecraft em Rust, relativos a raiz do projeto.
pub const MINECRAFT_BINARY_CANDIDATES: [&str; 3] = [
    "target/release/horizons-client.exe",
    "target/debug/horizons-client.exe",
    "rust_mods/target/release/horizons-client.exe",
];

/// Prefixo da linha que o host Java imprime quando a ponte esta pronta.
pub const BRIDGE_READY_PREFIX: &str = "HORIZONS-BRIDGE-READY";

/// Chave do processo do Minecraft em `AppState::processes`.
pub const KEY_MINECRAFT: &str = "minecraft";

/// Chave do processo do host Java em `AppState::processes`.
pub const KEY_JAVA_HOST: &str = "java_host";

/// (chave de processo, stream de log) de cada processo gerenciado.
pub const MANAGED_STREAMS: [(&str, &str); 2] = [
    (KEY_MINECRAFT, "minecraft"),
    (KEY_JAVA_HOST, "java_host"),
];

// ---------------------------------------------------------------------------
// Erros
// ---------------------------------------------------------------------------

#[derive(Debug, Clone)]
pub enum ProcessError {
    /// O processo com esta chave ja esta rodando.
    AlreadyRunning { key: String, pid: Option<u32> },
    /// Nao havia processo para parar.
    NotRunning { key: String },
    /// O executavel nao foi encontrado (mensagem pronta para a UI).
    NotFound { what: String, hint: String },
    /// Falha do SO ao criar o processo.
    Spawn { what: String, message: String },
    /// Falha ao encerrar/aguardar.
    Stop { what: String, message: String },
}

impl std::fmt::Display for ProcessError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        match self {
            ProcessError::AlreadyRunning { key, pid } => write!(
                f,
                "'{}' ja esta em execucao{}",
                key,
                pid.map(|p| format!(" (pid {})", p)).unwrap_or_default()
            ),
            ProcessError::NotRunning { key } => write!(f, "'{}' nao esta em execucao", key),
            ProcessError::NotFound { what, hint } => {
                write!(f, "{} nao encontrado. {}", what, hint)
            }
            ProcessError::Spawn { what, message } => {
                write!(f, "falha ao iniciar {}: {}", what, message)
            }
            ProcessError::Stop { what, message } => {
                write!(f, "falha ao encerrar {}: {}", what, message)
            }
        }
    }
}

impl std::error::Error for ProcessError {}

// ---------------------------------------------------------------------------
// Processo gerenciado
// ---------------------------------------------------------------------------

/// Um filho gerenciado. Mantido DENTRO do `Mutex<HashMap<..>>`.
pub struct ManagedProcess {
    pub key: String,
    pub child: Child,
    pub pid: Option<u32>,
    pub started_at_ms: u64,
    pub started_instant: Instant,
    pub exit_code: Option<i64>,
    /// Sinaliza a thread de log para encerrar (nao e usada para matar).
    pub stop_signal: Arc<AtomicBool>,
    /// Log stream em `AppState::logs`.
    pub log_stream: String,
}

/// Informacao de status coletada sem manter o lock.
pub struct CollectedStatus {
    pub status: ProcessStatus,
    /// Processo terminou e ainda esta no mapa.
    pub finished: bool,
}

impl ManagedProcess {
    /// Consulta `try_wait`. Nao bloqueia. NAO chame em loop sem `sleep`.
    pub fn collect(&mut self) -> Result<CollectedStatus, ProcessError> {
        match self.child.try_wait() {
            Ok(Some(exit)) => {
                self.exit_code = exit.code().map(|c| c as i64);
                Ok(CollectedStatus {
                    status: ProcessStatus {
                        state: ProcessState::Exited,
                        pid: None,
                        started_at_ms: Some(self.started_at_ms),
                        uptime_ms: Some(elapsed_ms(self.started_instant)),
                        exit_code: self.exit_code,
                    },
                    finished: true,
                })
            }
            Ok(None) => Ok(CollectedStatus {
                status: ProcessStatus {
                    state: ProcessState::Running,
                    pid: self.pid,
                    started_at_ms: Some(self.started_at_ms),
                    uptime_ms: Some(elapsed_ms(self.started_instant)),
                    exit_code: None,
                },
                finished: false,
            }),
            Err(e) => Err(ProcessError::Stop {
                what: self.key.clone(),
                message: e.to_string(),
            }),
        }
    }

    /// Encerra o processo. Idempotente.
    pub fn terminate(&mut self) -> Result<Option<i64>, ProcessError> {
        self.stop_signal.store(true, Ordering::SeqCst);
        // Se ja saiu, so coletamos o codigo.
        if let Ok(Some(exit)) = self.child.try_wait() {
            let code = exit.code().map(|c| c as i64);
            self.exit_code = code;
            return Ok(code);
        }
        self.child.kill().map_err(|e| ProcessError::Stop {
            what: self.key.clone(),
            message: format!("falha ao matar o processo: {}", e),
        })?;
        // `wait` reapeia o zumbi. Um erro aqui nao deve impedir o fluxo.
        match self.child.wait() {
            Ok(exit) => {
                let code = exit.code().map(|c| c as i64);
                self.exit_code = code;
                Ok(code)
            }
            Err(e) => Err(ProcessError::Stop {
                what: self.key.clone(),
                message: format!("falha ao aguardar o encerramento: {}", e),
            }),
        }
    }
}

fn elapsed_ms(instant: Instant) -> u64 {
    instant.elapsed().as_millis() as u64
}

fn now_ms() -> u64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_millis() as u64)
        .unwrap_or(0)
}

// ---------------------------------------------------------------------------
// Construcao de comandos (puro: facil de testar/revisar)
// ---------------------------------------------------------------------------

/// Monta o `Command` do host Java.
///
/// Formato: `java -jar <jar> [args extras]`. O host Java faz o bind sozinho em
/// `127.0.0.1` com porta efemera (`porta = 0`), gera o token de sessao e
/// imprime `HORIZONS-BRIDGE-READY {"port":N,"token":"..."}` no stdout quando
/// pronto (ver `bridge/host/HorizonsHost.java` e `bridge_transport.md`).
/// O launcher nao passa `--port`/`--token`: o host nao aceita essas flags.
pub fn build_java_host_command(
    java_binary: &str,
    host_jar: &Path,
    extra_args: &[String],
) -> Command {
    let mut cmd = Command::new(java_binary);
    cmd.arg("-jar").arg(host_jar);
    for arg in extra_args {
        cmd.arg(arg);
    }
    hide_console_window(&mut cmd);
    cmd
}

/// Resolve o binario do Minecraft em Rust.
pub fn resolve_minecraft_binary(
    project_root: Option<&Path>,
    explicit: Option<&str>,
) -> Result<PathBuf, ProcessError> {
    if let Some(path) = explicit {
        let p = PathBuf::from(path);
        if p.is_file() {
            return Ok(p);
        }
        return Err(ProcessError::NotFound {
            what: format!("binario do Minecraft em '{}'", p.display()),
            hint: "Ajuste HORIZONS_MINECRAFT_BIN ou gere o cliente com 'cargo build'."
                .to_string(),
        });
    }
    if let Some(root) = project_root {
        for candidate in MINECRAFT_BINARY_CANDIDATES {
            let p = root.join(candidate);
            if p.is_file() {
                return Ok(p);
            }
        }
        let expected: Vec<String> = MINECRAFT_BINARY_CANDIDATES
            .iter()
            .map(|c| root.join(c).display().to_string())
            .collect();
        return Err(ProcessError::NotFound {
            what: "binario do Minecraft em Rust".to_string(),
            hint: format!(
                "Este projeto ainda nao inclui um cliente Minecraft em Rust (nao ha \
                 crate binario `horizons-client`). Use o Minecraft Java 1.20.1 + \
                 Horizons Host + Ponte, ou defina HORIZONS_MINECRAFT_BIN apontando \
                 para um cliente compilado. Caminhos procurados: {}.",
                expected.join(", ")
            ),
        });
    }
    Err(ProcessError::NotFound {
        what: "binario do Minecraft em Rust".to_string(),
        hint: "A raiz do projeto nao foi resolvida; defina HORIZONS_PROJECT_ROOT ou \
               HORIZONS_MINECRAFT_BIN."
            .to_string(),
    })
}

/// Resolve o `java` do PATH (ou configurado) e o jar do host.
///
/// Mensagem de erro clara quando `java` nao esta no PATH.
pub fn resolve_java(
    settings_java: Option<&str>,
    project_root: Option<&Path>,
    settings_jar: Option<&str>,
) -> Result<(String, PathBuf), ProcessError> {
    let java_binary = if let Some(explicit) = settings_java {
        if crate::inspector::command_exists(explicit) {
            explicit.to_string()
        } else {
            return Err(ProcessError::NotFound {
                what: format!("executavel Java em '{}'", explicit),
                hint: "Verifique HORIZONS_JAVA ou instale um JDK 17+ (Eclipse Temurin \
                       recomendado) e adicione o bin/ ao PATH."
                    .to_string(),
            });
        }
    } else if crate::inspector::command_exists("java") {
        "java".to_string()
    } else {
        return Err(ProcessError::NotFound {
            what: "executavel 'java'".to_string(),
            hint: "O Java nao foi encontrado no PATH. Instale um JDK 17 ou superior \
                   (Eclipse Temurin) e garanta que 'java -version' funcione no terminal; \
                   o host da ponte nao roda sem ele."
                .to_string(),
        });
    };

    let host_jar = if let Some(explicit) = settings_jar {
        PathBuf::from(explicit)
    } else if let Some(root) = project_root {
        root.join(JAVA_HOST_RELATIVE_PATH)
    } else {
        return Err(ProcessError::NotFound {
            what: "host Java da ponte".to_string(),
            hint: "A raiz do projeto nao foi resolvida; defina HORIZONS_PROJECT_ROOT ou \
                   HORIZONS_JAVA_HOST_JAR."
                .to_string(),
        });
    };

    if !host_jar.is_file() {
        return Err(ProcessError::NotFound {
            what: "host Java da ponte".to_string(),
            hint: format!(
                "Arquivo esperado: {}. Compile o host Java (bridge/host) antes de iniciar.",
                host_jar.display()
            ),
        });
    }

    Ok((java_binary, host_jar))
}

// ---------------------------------------------------------------------------
// Acesso ao mapa de processos
// ---------------------------------------------------------------------------

/// Tira o lock tratando envenenamento sem `panic`.
pub fn lock_processes(
    state: &AppState,
) -> std::sync::MutexGuard<'_, HashMap<String, ManagedProcess>> {
    match state.processes.lock() {
        Ok(guard) => guard,
        Err(poisoned) => poisoned.into_inner(),
    }
}

/// Resultado de um `start`.
pub struct StartedProcess {
    pub pid: Option<u32>,
    pub log_stream: String,
}

/// Inicia o host Java e registra o processo.
///
/// `spawn` e chamado FORA do lock do mapa de processos.
pub fn start_java_host(
    state: &Arc<AppState>,
    java_binary: &str,
    host_jar: &Path,
    extra_args: &[String],
) -> Result<StartedProcess, ProcessError> {
    ensure_not_running(state, KEY_JAVA_HOST)?;

    let mut cmd = build_java_host_command(java_binary, host_jar, extra_args);
    cmd.stdin(Stdio::null())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped());

    let mut child = cmd.spawn().map_err(|e| ProcessError::Spawn {
        what: "host Java da ponte".to_string(),
        message: e.to_string(),
    })?;

    let pid = child.id();
    let log_stream = log_key_java_host();
    state.push_log(
        &log_stream,
        format!(
            "[processo] host Java iniciado (pid {}), jar={}",
            pid,
            host_jar.display()
        ),
    );

    let stop_signal = Arc::new(AtomicBool::new(false));

    if let Some(stdout) = child.stdout.take() {
        spawn_reader(
            Arc::clone(state),
            log_stream.clone(),
            stdout,
            ReaderTarget::BridgeAware,
        );
    }
    if let Some(stderr) = child.stderr.take() {
        spawn_reader(
            Arc::clone(state),
            log_stream.clone(),
            stderr,
            ReaderTarget::LogOnly,
        );
    }

    {
        let mut processes = lock_processes(state);
        processes.insert(
            KEY_JAVA_HOST.to_string(),
            ManagedProcess {
                key: KEY_JAVA_HOST.to_string(),
                child,
                pid: Some(pid),
                started_at_ms: now_ms(),
                started_instant: Instant::now(),
                exit_code: None,
                stop_signal,
                log_stream: log_stream.clone(),
            },
        );
    }

    Ok(StartedProcess {
        pid: Some(pid),
        log_stream,
    })
}

/// Inicia o binario do Minecraft em Rust.
pub fn start_minecraft(
    state: &Arc<AppState>,
    binary: &Path,
    extra_args: &[String],
) -> Result<StartedProcess, ProcessError> {
    ensure_not_running(state, KEY_MINECRAFT)?;

    let mut cmd = Command::new(binary);
    for arg in extra_args {
        cmd.arg(arg);
    }
    if let Some(parent) = binary.parent() {
        // Permite que o binario encontre assets/libs ao lado dele.
        cmd.current_dir(parent);
    }
    cmd.stdin(Stdio::null())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped());
    hide_console_window(&mut cmd);

    let mut child = cmd.spawn().map_err(|e| ProcessError::Spawn {
        what: format!("'{}'", binary.display()),
        message: e.to_string(),
    })?;

    let pid = child.id();
    let log_stream = log_key_minecraft();
    state.push_log(
        &log_stream,
        format!(
            "[processo] Minecraft iniciado (pid {}), binario={}",
            pid,
            binary.display()
        ),
    );

    let stop_signal = Arc::new(AtomicBool::new(false));
    if let Some(stdout) = child.stdout.take() {
        spawn_reader(
            Arc::clone(state),
            log_stream.clone(),
            stdout,
            ReaderTarget::LogOnly,
        );
    }
    if let Some(stderr) = child.stderr.take() {
        spawn_reader(
            Arc::clone(state),
            log_stream.clone(),
            stderr,
            ReaderTarget::LogOnly,
        );
    }

    {
        let mut processes = lock_processes(state);
        processes.insert(
            KEY_MINECRAFT.to_string(),
            ManagedProcess {
                key: KEY_MINECRAFT.to_string(),
                child,
                pid: Some(pid),
                started_at_ms: now_ms(),
                started_instant: Instant::now(),
                exit_code: None,
                stop_signal,
                log_stream: log_stream.clone(),
            },
        );
    }

    Ok(StartedProcess {
        pid: Some(pid),
        log_stream,
    })
}

/// Inicia o Minecraft Java 1.20.1 (vanilla ou Fabric/Forge) com um plano ja
/// montado por `java_minecraft::build_launch_plan`.
///
/// O processo e registrado em `KEY_MINECRAFT` exatamente como o cliente Rust,
/// entao "Parar", status/PID/uptime e logs funcionam igual.
pub fn start_java_minecraft(
    state: &Arc<AppState>,
    java_binary: &Path,
    plan: &crate::java_minecraft::LaunchPlan,
) -> Result<StartedProcess, ProcessError> {
    ensure_not_running(state, KEY_MINECRAFT)?;

    let mut cmd = Command::new(java_binary);
    for arg in plan.command_args() {
        cmd.arg(arg);
    }
    cmd.current_dir(&plan.game_dir)
        .stdin(Stdio::null())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped());
    hide_console_window(&mut cmd);

    let mut child = cmd.spawn().map_err(|e| ProcessError::Spawn {
        what: format!("Minecraft Java (via '{}')", java_binary.display()),
        message: e.to_string(),
    })?;

    let pid = child.id();
    let log_stream = log_key_minecraft();
    state.push_log(
        &log_stream,
        format!(
            "[processo] Minecraft Java iniciado (pid {}), versao={}, java={}, \
             {} jar(s) no classpath",
            pid,
            plan.version_id,
            java_binary.display(),
            plan.classpath.len()
        ),
    );
    state.push_log(
        &log_stream,
        format!(
            "[processo] main={} gameDir={} natives={}",
            plan.main_class,
            plan.game_dir.display(),
            plan.natives_dir.display()
        ),
    );

    let stop_signal = Arc::new(AtomicBool::new(false));
    if let Some(stdout) = child.stdout.take() {
        spawn_reader(
            Arc::clone(state),
            log_stream.clone(),
            stdout,
            ReaderTarget::LogOnly,
        );
    }
    if let Some(stderr) = child.stderr.take() {
        spawn_reader(
            Arc::clone(state),
            log_stream.clone(),
            stderr,
            ReaderTarget::LogOnly,
        );
    }

    {
        let mut processes = lock_processes(state);
        processes.insert(
            KEY_MINECRAFT.to_string(),
            ManagedProcess {
                key: KEY_MINECRAFT.to_string(),
                child,
                pid: Some(pid),
                started_at_ms: now_ms(),
                started_instant: Instant::now(),
                exit_code: None,
                stop_signal,
                log_stream: log_stream.clone(),
            },
        );
    }

    Ok(StartedProcess {
        pid: Some(pid),
        log_stream,
    })
}

/// Falha com `AlreadyRunning` se houver processo vivo com esta chave.
fn ensure_not_running(state: &AppState, key: &str) -> Result<(), ProcessError> {
    let mut processes = lock_processes(state);
    if let Some(existing) = processes.get_mut(key) {
        let status = existing.collect()?;
        if status.status.state == ProcessState::Running {
            return Err(ProcessError::AlreadyRunning {
                key: key.to_string(),
                pid: status.status.pid,
            });
        }
        // Encerrou sozinho: remove o registro morto para permitir reinicio.
        processes.remove(key);
    }
    Ok(())
}

/// Para um processo: remove do mapa, mata, espera, loga.
pub fn stop_process(state: &AppState, key: &str) -> Result<Option<i64>, ProcessError> {
    // Removemos do mapa ANTES de matar, para que um `start` concorrente nao
    // encontre um processo meio-morto.
    let mut managed = {
        let mut processes = lock_processes(state);
        match processes.remove(key) {
            Some(p) => p,
            None => return Err(ProcessError::NotRunning { key: key.to_string() }),
        }
    };

    let stream = managed.log_stream.clone();
    let code = managed.terminate()?;
    state.push_log(
        &stream,
        format!(
            "[processo] '{}' encerrado (codigo de saida: {})",
            key,
            code.map(|c| c.to_string())
                .unwrap_or_else(|| "sem codigo (sinal)".to_string())
        ),
    );
    drop(managed);
    Ok(code)
}

/// Le o status de um processo sem manter o lock por muito tempo.
///
/// Se o processo terminou sozinho, o registro e removido e o status vira
/// `Stopped` (o log conserva o codigo de saida).
pub fn status_of(state: &AppState, key: &str) -> ProcessStatus {
    let mut finished_code: Option<Option<i64>> = None;
    let mut stale = false;

    let status = {
        let mut processes = lock_processes(state);
        match processes.get_mut(key) {
            Some(managed) => match managed.collect() {
                Ok(collected) => {
                    if collected.finished {
                        finished_code = Some(collected.status.exit_code);
                    }
                    collected.status
                }
                Err(_) => {
                    stale = true;
                    ProcessStatus::stopped()
                }
            },
            None => ProcessStatus::stopped(),
        }
    };

    if stale {
        let mut processes = lock_processes(state);
        processes.remove(key);
        return ProcessStatus::stopped();
    }

    if let Some(code) = finished_code {
        state.push_log(
            &stream_for_key(key),
            format!(
                "[processo] '{}' terminou sozinho (codigo de saida: {})",
                key,
                code.map(|c| c.to_string())
                    .unwrap_or_else(|| "desconhecido".to_string())
            ),
        );
        let mut processes = lock_processes(state);
        processes.remove(key);
    }

    status
}

/// Stream de log associado a cada chave de processo.
pub fn stream_for_key(key: &str) -> String {
    match key {
        KEY_JAVA_HOST => log_key_java_host(),
        KEY_MINECRAFT => log_key_minecraft(),
        other => other.to_string(),
    }
}

/// Encerra todos os processos (usado no `RunEvent::Exit`).
pub fn stop_all(state: &AppState) -> Vec<String> {
    let keys: Vec<String> = {
        let processes = lock_processes(state);
        processes.keys().cloned().collect()
    };
    let mut stopped = Vec::new();
    for key in keys {
        if stop_process(state, &key).is_ok() {
            stopped.push(key);
        }
    }
    stopped
}

// ---------------------------------------------------------------------------
// Thread de leitura de pipes
// ---------------------------------------------------------------------------

/// O que fazer com uma linha lida.
#[derive(Clone, Copy, PartialEq, Eq)]
pub enum ReaderTarget {
    /// Apenas para o log do processo.
    LogOnly,
    /// Alem do log, linhas `HORIZONS-BRIDGE-READY` vao para
    /// `AppState::bridge_lines` (usadas para descobrir a porta da ponte).
    BridgeAware,
}

/// Drena um pipe linha a linha. `BufReader::read_line` bloqueia (sem
/// busy-loop); quando o filho morre, o pipe fecha e a thread termina.
fn spawn_reader<R: Read + Send + 'static>(
    state: SharedState,
    log_stream: String,
    pipe: R,
    target: ReaderTarget,
) {
    std::thread::spawn(move || {
        let mut reader = BufReader::new(pipe);
        let mut line = String::new();
        loop {
            line.clear();
            match reader.read_line(&mut line) {
                Ok(0) => break,
                Ok(_) => {
                    let trimmed = line.trim_end_matches(['\r', '\n']).to_string();
                    if target == ReaderTarget::BridgeAware
                        && trimmed.starts_with(BRIDGE_READY_PREFIX)
                    {
                        // A linha original (com o token) fica apenas em
                        // bridge_lines; os logs recebem a versao redigida.
                        let masked = mask_bridge_ready_token(&trimmed);
                        match state.bridge_lines.lock() {
                            Ok(mut guard) => guard.push(trimmed),
                            Err(poisoned) => poisoned.into_inner().push(trimmed),
                        }
                        state.push_log(&log_key_bridge(), masked.clone());
                        state.push_log(&log_stream, masked);
                        continue;
                    }
                    state.push_log(&log_stream, trimmed);
                }
                Err(_) => break,
            }
        }
    });
}

/// Le `AppState::bridge_lines` (copia).
pub fn read_bridge_lines(state: &AppState) -> Vec<String> {
    match state.bridge_lines.lock() {
        Ok(guard) => guard.clone(),
        Err(poisoned) => poisoned.into_inner().clone(),
    }
}

/// Redige o token de uma linha `HORIZONS-BRIDGE-READY` para exibicao em log
/// (`e16d3056...1a4b`). Outras linhas voltam inalteradas.
pub fn mask_bridge_ready_token(line: &str) -> String {
    let rest = match line.strip_prefix(BRIDGE_READY_PREFIX) {
        Some(r) => r,
        None => return line.to_string(),
    };
    let json_start = match rest.find('{') {
        Some(i) => i,
        None => return line.to_string(),
    };
    let payload = &rest[json_start..];
    let value: serde_json::Value = match serde_json::from_str(payload) {
        Ok(v) => v,
        Err(_) => return line.to_string(),
    };
    let token = match value.get("token").and_then(|t| t.as_str()) {
        Some(t) if t.len() > 8 => t,
        _ => return line.to_string(),
    };
    let masked = format!("{}...{}", &token[..8], &token[token.len() - 4..]);
    format!("{}{}", &line[..BRIDGE_READY_PREFIX.len() + json_start], payload.replacen(token, &masked, 1))
}

/// Extrai a porta do payload JSON de uma linha `HORIZONS-BRIDGE-READY`.
///
/// Formato: `HORIZONS-BRIDGE-READY {"port":N,"token":"..."}`. Sem
/// dependencia de rede/flatbuffers: e apenas JSON.
pub fn parse_bridge_ready_port(line: &str) -> Option<u16> {
    let rest = line.strip_prefix(BRIDGE_READY_PREFIX)?;
    let json_start = rest.find('{')?;
    let payload = &rest[json_start..];
    let value: serde_json::Value = serde_json::from_str(payload).ok()?;
    let port = value.get("port")?.as_u64()?;
    if port == 0 || port > u16::MAX as u64 {
        return None;
    }
    Some(port as u16)
}

/// Aplica a configuracao resolveda nos argumentos extras do host Java.
pub fn java_host_extra_args(settings: &LauncherSettings) -> Vec<String> {
    settings.java_host_args.clone()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn java_command_shape() {
        // O host Java faz bind na porta 0 e gera o token sozinho; o launcher
        // nao deve passar --port/--token (o host rejeita argumentos desconhecidos).
        let cmd = build_java_host_command(
            "java",
            Path::new("bridge/host/horizons-host.jar"),
            &["--loader".to_string(), "none".to_string()],
        );
        let program = cmd.get_program().to_string_lossy().to_string();
        assert_eq!(program, "java");
        let args: Vec<String> = cmd
            .get_args()
            .map(|a| a.to_string_lossy().to_string())
            .collect();
        assert_eq!(
            args,
            vec![
                "-jar".to_string(),
                "bridge/host/horizons-host.jar".to_string(),
                "--loader".to_string(),
                "none".to_string()
            ]
        );
    }

    #[test]
    fn java_command_without_extra_args() {
        let cmd = build_java_host_command(
            "java",
            Path::new("bridge/host/horizons-host.jar"),
            &[],
        );
        let args: Vec<String> = cmd
            .get_args()
            .map(|a| a.to_string_lossy().to_string())
            .collect();
        assert_eq!(args, vec!["-jar", "bridge/host/horizons-host.jar"]);
    }

    #[test]
    fn parses_ready_line() {
        let line = "HORIZONS-BRIDGE-READY {\"port\":52110,\"token\":\"abc\"}";
        assert_eq!(parse_bridge_ready_port(line), Some(52110));
        assert_eq!(parse_bridge_ready_port("HORIZONS-BRIDGE-READY {bad}"), None);
        assert_eq!(parse_bridge_ready_port("outra linha"), None);
        assert_eq!(
            parse_bridge_ready_port("HORIZONS-BRIDGE-READY {\"port\":0}"),
            None
        );
    }

    #[test]
    fn mask_ready_token_hides_secret_but_keeps_port() {
        let line = "HORIZONS-BRIDGE-READY {\"port\":51379,\"token\":\"e16d30566be6cd86fe6d7e7fc899256c034e81404a2dcb150ccaadd506371a4b\"}";
        let masked = mask_bridge_ready_token(line);
        assert!(!masked.contains("e16d30566be6cd86fe6d7e7fc899256c034e81404a2dcb150ccaadd506371a4b"));
        assert_eq!(
            masked,
            "HORIZONS-BRIDGE-READY {\"port\":51379,\"token\":\"e16d3056...1a4b\"}"
        );
        // Porta continua extraivel da linha original (guardada em bridge_lines).
        assert_eq!(parse_bridge_ready_port(line), Some(51379));
        // Linhas que nao sao READY (ou sem token valido) passam intactas.
        assert_eq!(mask_bridge_ready_token("outra linha"), "outra linha");
        let short = "HORIZONS-BRIDGE-READY {\"port\":1,\"token\":\"abc\"}";
        assert_eq!(mask_bridge_ready_token(short), short);
    }

    #[test]
    fn missing_explicit_binary_is_not_found() {
        let err = resolve_minecraft_binary(None, Some("no-such-binary.exe"))
            .expect_err("deveria falhar");
        assert!(matches!(err, ProcessError::NotFound { .. }));
    }

    #[test]
    fn missing_rust_client_hint_explains_no_client_exists_yet() {
        let dir = std::env::temp_dir().join("horizons-test-missing-rust-client");
        let _ = std::fs::create_dir_all(&dir);
        let err = resolve_minecraft_binary(Some(&dir), None).expect_err("deveria falhar");
        let ProcessError::NotFound { hint, .. } = err else {
            panic!("esperava NotFound");
        };
        assert!(hint.contains("HORIZONS_MINECRAFT_BIN"), "hint: {hint}");
        assert!(hint.contains("Horizons Host"), "hint: {hint}");
        assert!(hint.contains("horizons-client"), "hint: {hint}");
        let _ = std::fs::remove_dir_all(&dir);
    }
}
