//! Invocacao do inspetor Python (`tools/inspector/horizons_inspector.py`).
//!
//! ## Contrato de invocacao (conferido contra o script real)
//!
//! ```text
//! <python> tools/inspector/horizons_inspector.py <target> --out <manifest.json> [--profile fast|full] [--quiet]
//! ```
//!
//! * `<target>` e **posicional**: um `.jar` ou um diretorio (modpack). Nao ha
//!   flag `--jar`.
//! * `--out` e **obrigatorio**. Quando `target` e um diretorio, `--out` e um
//!   diretorio e o inspetor grava um indice (`kind = "modpack_index"`) — nesse
//!   caso o launcher nem chama o inspetor assim: ele enumera os jars e chama
//!   um por um, para cada jar gerar um manifest de `kind = "jar"`.
//! * Codigos de saida: `0` = inspecao concluida (avisos NAO geram codigo
//!   diferente de zero); `1` = falha real (caminho inexistente, nao-zip, I/O);
//!   `2` = erro de uso dos argumentos (argparse).
//! * O manifest e lido do arquivo `--out` (o stdout traz apenas um resumo
//!   legivel). Usamos `--quiet` no stdout? Nao: o stdout e capturado e serve
//!   de diagnostico; `--out` continua sendo a fonte de verdade.
//!
//! ## Descoberta do caminho
//!
//! A raiz do projeto e resolvida por `resolve_project_root`, que tenta em
//! ordem:
//!
//! 1. `HORIZONS_PROJECT_ROOT` (variavel de ambiente, util em dev).
//! 2. O diretorio do executavel e seus ancestrais (busca
//!    `docs/contracts/mod_manifest.schema.json`). Em `cargo tauri dev`,
//!    `exe_dir` e `launcher/src-tauri/target/debug`.
//! 3. O diretorio de trabalho atual e seus ancestrais.
//!
//! O primeiro ancestral que contem o marcador do projeto vence; isso evita
//! cair no repositorio errado.

use std::io::Read;
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};
use std::time::{Duration, Instant};

use crate::manifest::{self, ManifestKind, ModManifest, Route};
use crate::state::{LauncherSettings, ModEntry, ModState};

/// Caminho do inspetor relativo a raiz do projeto.
pub const INSPECTOR_RELATIVE_PATH: &str = "tools/inspector/horizons_inspector.py";

/// Marcador usado para validar a raiz do projeto.
pub const PROJECT_ROOT_MARKER: &str = "docs/contracts/mod_manifest.schema.json";

/// Teto para a inspecao de um jar (o inspetor full pode ser lento em jars
/// grandes; este limite evita travar a UI para sempre).
pub const INSPECTOR_TIMEOUT: Duration = Duration::from_secs(300);

#[derive(Debug, Clone)]
pub enum InspectorError {
    /// Nenhum interpretador Python encontrado.
    PythonNotFound { tried: Vec<String> },
    /// O script do inspetor nao existe no caminho resolvido.
    ScriptNotFound { expected: String },
    /// O jar nao existe / nao e um arquivo.
    JarNotFound { path: String },
    /// Falha ao criar processo filho.
    Spawn(String),
    /// Processo terminou com codigo != 0.
    Failed { code: Option<i32>, stderr: String },
    /// Processo terminou com 0, mas nao produziu manifest.
    NoManifest { stdout: String, stderr: String },
    /// Manifest produzido, mas invalido.
    InvalidManifest(String),
    /// Estourou `INSPECTOR_TIMEOUT`.
    Timeout,
}

impl std::fmt::Display for InspectorError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        match self {
            InspectorError::PythonNotFound { tried } => write!(
                f,
                "interpretador Python nao encontrado (tentados: {})",
                if tried.is_empty() {
                    "nenhum".to_string()
                } else {
                    tried.join(", ")
                }
            ),
            InspectorError::ScriptNotFound { expected } => {
                write!(f, "script do inspetor nao encontrado em '{}'", expected)
            }
            InspectorError::JarNotFound { path } => {
                write!(f, "jar nao encontrado: '{}'", path)
            }
            InspectorError::Spawn(e) => write!(f, "falha ao iniciar o inspetor: {}", e),
            InspectorError::Failed { code, stderr } => write!(
                f,
                "inspetor terminou com codigo {}: {}",
                code.map(|c| c.to_string())
                    .unwrap_or_else(|| "desconhecido".to_string()),
                stderr.trim()
            ),
            InspectorError::NoManifest { stdout, stderr } => write!(
                f,
                "inspetor terminou sem produzir manifest (stdout: {} bytes, stderr: {})",
                stdout.len(),
                stderr.trim()
            ),
            InspectorError::InvalidManifest(e) => write!(f, "manifest invalido: {}", e),
            InspectorError::Timeout => write!(
                f,
                "inspecao excedeu {}s",
                INSPECTOR_TIMEOUT.as_secs()
            ),
        }
    }
}

impl std::error::Error for InspectorError {}

/// Resultado bruto de uma inspecao bem-sucedida.
#[derive(Debug, Clone)]
pub struct InspectOutcome {
    pub manifest: ModManifest,
    pub unknown_keys: Vec<String>,
    /// stdout/stderr capturados (para diagnostico na UI).
    pub stdout: String,
    pub stderr: String,
}

// ---------------------------------------------------------------------------
// Resolucao de raiz e executaveis
// ---------------------------------------------------------------------------

/// Sobe a partir de `start` procurando o marcador do projeto.
fn find_root_upwards(start: &Path) -> Option<PathBuf> {
    let mut current = Some(start);
    while let Some(dir) = current {
        if dir.join(PROJECT_ROOT_MARKER).is_file() {
            return Some(dir.to_path_buf());
        }
        current = dir.parent();
    }
    None
}

/// Resolve a raiz do projeto conforme a ordem documentada no topo do modulo.
pub fn resolve_project_root(exe_dir: Option<&Path>) -> Option<PathBuf> {
    if let Ok(raw) = std::env::var("HORIZONS_PROJECT_ROOT") {
        let trimmed = raw.trim();
        if !trimmed.is_empty() {
            let candidate = PathBuf::from(trimmed);
            if candidate.join(PROJECT_ROOT_MARKER).is_file() {
                return Some(candidate);
            }
        }
    }

    if let Some(exe) = exe_dir {
        if let Some(root) = find_root_upwards(exe) {
            return Some(root);
        }
    }

    if let Ok(cwd) = std::env::current_dir() {
        if let Some(root) = find_root_upwards(&cwd) {
            return Some(root);
        }
    }

    None
}

/// Caminho do `python`.
///
/// Ordem: `settings.python_binary` > `HORIZONS_PYTHON` > `python` > `python3`.
/// No Windows, `python.exe` do WindowsApps e um launcher que abre a Store
/// quando o Python real nao esta instalado. Como `resolve_python` checa o
/// caminho configurado com `is_file`, um `HORIZONS_PYTHON` errado gera erro
/// claro (`PythonNotFound` com a lista de candidatos tentados).
pub fn resolve_python(settings: &LauncherSettings) -> Result<String, InspectorError> {
    let mut tried: Vec<String> = Vec::new();

    // `py` (Windows launcher) e checado primeiro no Windows porque e o nome
    // que sobrevive ao alias da Store; no Linux/macOS fica na lista geral.
    let candidates: [&str; 3] = if cfg!(windows) {
        ["py", "python", "python3"]
    } else {
        ["python3", "python", "py"]
    };

    if let Some(explicit) = settings.python_binary.clone() {
        if Path::new(&explicit).is_file() {
            return Ok(explicit);
        }
        tried.push(format!("{} (configurado)", explicit));
    }

    for candidate in candidates {
        if command_exists(candidate) {
            return Ok(candidate.to_string());
        }
        tried.push(candidate.to_string());
    }

    Err(InspectorError::PythonNotFound { tried })
}

/// Verifica se o executavel pode ser iniciado.
///
/// O processo e executado sem argumentos e consideramos "existe" qualquer
/// encerramento normal (codigo 0 ou nao): a intencao e detectar
/// `NotFound`/`PermissionDenied`, nao validar a versao. Nao usamos
/// `--version` porque ela nao e universal (`java -version`, `dir /?`, ...).
///
/// Nota: um executavel que espere entrada no stdin encerra imediatamente
/// porque `stdin` e `Stdio::null()`.
pub fn command_exists(name: &str) -> bool {
    let mut cmd = Command::new(name);
    cmd.stdin(Stdio::null())
        .stdout(Stdio::null())
        .stderr(Stdio::null());
    hide_console_window(&mut cmd);
    match cmd.output() {
        // `output()` nao falha quando o processo roda e sai com codigo != 0;
        // falha apenas se o binario nao puder ser iniciado.
        Ok(_output) => true,
        Err(_e) => false,
    }
}

/// No Windows, evita que cada processo filho abra um console.
#[cfg(windows)]
pub fn hide_console_window(cmd: &mut Command) {
    use std::os::windows::process::CommandExt;
    /// `CREATE_NO_WINDOW`
    const CREATE_NO_WINDOW: u32 = 0x0800_0000;
    cmd.creation_flags(CREATE_NO_WINDOW);
}

#[cfg(not(windows))]
pub fn hide_console_window(_cmd: &mut Command) {}

/// Resolve o caminho do script do inspetor.
pub fn resolve_inspector_script(
    project_root: Option<&Path>,
    settings: &LauncherSettings,
) -> Result<PathBuf, InspectorError> {
    if let Some(explicit) = settings.inspector_script.as_deref() {
        let p = PathBuf::from(explicit);
        if p.is_file() {
            return Ok(p);
        }
    }
    if let Some(root) = project_root {
        let p = root.join(INSPECTOR_RELATIVE_PATH);
        if p.is_file() {
            return Ok(p);
        }
        return Err(InspectorError::ScriptNotFound {
            expected: p.display().to_string(),
        });
    }
    Err(InspectorError::ScriptNotFound {
        expected: format!("<raiz-do-projeto>/{}", INSPECTOR_RELATIVE_PATH),
    })
}

// ---------------------------------------------------------------------------
// Execucao
// ---------------------------------------------------------------------------

/// Espera o filho terminar, emitindo `InspectorError::Timeout` se exceder o
/// limite. Le stdout/stderr de threads dedicadas ANTES de esperar, porque
/// pipes cheios (manifest grande no stdout) bloqueariam o filho.
fn wait_with_timeout(
    mut child: std::process::Child,
    timeout: Duration,
) -> Result<std::process::Output, InspectorError> {
    // Threads de leitura: sem elas, um filho que escreve > 64 KiB em stderr
    // trava para sempre enquanto `try_wait` nunca retorna `Some`.
    let mut stdout_pipe = child.stdout.take();
    let mut stderr_pipe = child.stderr.take();
    let stdout_thread = std::thread::spawn(move || {
        let mut buf = Vec::new();
        if let Some(pipe) = stdout_pipe.as_mut() {
            let _ = pipe.read_to_end(&mut buf);
        }
        buf
    });
    let stderr_thread = std::thread::spawn(move || {
        let mut buf = Vec::new();
        if let Some(pipe) = stderr_pipe.as_mut() {
            let _ = pipe.read_to_end(&mut buf);
        }
        buf
    });

    let started = Instant::now();
    let exit_status = loop {
        match child.try_wait() {
            Ok(Some(status)) => break status,
            Ok(None) => {
                if started.elapsed() >= timeout {
                    let _ = child.kill();
                    let _ = child.wait();
                    return Err(InspectorError::Timeout);
                }
                // Intervalo de polling; ver README ("verificacao").
                std::thread::sleep(Duration::from_millis(50));
            }
            Err(e) => {
                let _ = child.kill();
                let _ = child.wait();
                return Err(InspectorError::Spawn(format!(
                    "falha ao consultar o processo do inspetor: {}",
                    e
                )));
            }
        }
    };

    let stdout = stdout_thread.join().unwrap_or_default();
    let stderr = stderr_thread.join().unwrap_or_default();

    Ok(std::process::Output {
        status: exit_status,
        stdout,
        stderr,
    })
}

/// Executa o inspetor para um jar e devolve o manifest validado.
pub fn inspect_jar(
    jar_path: &Path,
    project_root: Option<&Path>,
    settings: &LauncherSettings,
) -> Result<InspectOutcome, InspectorError> {
    if !jar_path.is_file() {
        return Err(InspectorError::JarNotFound {
            path: jar_path.display().to_string(),
        });
    }

    let python = resolve_python(settings)?;
    let script = resolve_inspector_script(project_root, settings)?;
    let out_path = std::env::temp_dir().join(format!(
        "horizons-manifest-{}-{}.json",
        std::process::id(),
        sanitize_for_filename(&jar_path.file_name().map(|n| n.to_string_lossy().to_string()).unwrap_or_else(|| "jar".to_string()))
    ));

    let mut cmd = Command::new(&python);
    cmd
        // `<target>` e POSICIONAL (nao existe `--jar`).
        .arg(&script)
        .arg(jar_path)
        .arg("--out")
        .arg(&out_path)
        // `--quiet` porque o stdout so tem resumo legivel; o manifest vem do
        // arquivo. Sem `--quiet` o resumo ainda seria util, mas polui o log.
        .arg("--quiet")
        .stdin(Stdio::null())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped());
    hide_console_window(&mut cmd);

    let child = cmd.spawn().map_err(|e| InspectorError::Spawn(format!(
        "nao foi possivel executar '{}': {}",
        python, e
    )))?;

    let output = wait_with_timeout(child, INSPECTOR_TIMEOUT)?;
    let stdout = String::from_utf8_lossy(&output.stdout).to_string();
    let stderr = String::from_utf8_lossy(&output.stderr).to_string();

    // Codigos do inspetor: 0 = ok (avisos nao mudam o codigo), 1 = falha real,
    // 2 = erro de uso do argparse (o stderr traz a mensagem).
    if !output.status.success() {
        let _ = std::fs::remove_file(&out_path);
        return Err(InspectorError::Failed {
            code: output.status.code(),
            stderr,
        });
    }

    // O manifest vem SEMPRE do arquivo `--out`; o stdout do inspetor e apenas
    // um resumo legivel, nao JSON.
    let raw = if out_path.is_file() {
        std::fs::read_to_string(&out_path).map_err(|e| {
            InspectorError::InvalidManifest(format!(
                "nao foi possivel ler '{}': {}",
                out_path.display(),
                e
            ))
        })
    } else {
        Err(InspectorError::NoManifest {
            stdout: stdout.clone(),
            stderr: stderr.clone(),
        })
    };
    let _ = std::fs::remove_file(&out_path);
    let raw = raw?;

    if raw.trim().is_empty() {
        return Err(InspectorError::NoManifest { stdout, stderr });
    }

    let (manifest, unknown_keys) = manifest::parse_manifest_lenient(&raw)
        .map_err(|e| InspectorError::InvalidManifest(e.to_string()))?;

    Ok(InspectOutcome {
        manifest,
        unknown_keys,
        stdout,
        stderr,
    })
}

/// Versao de `inspect_jar` que nunca retorna erro: falha vira `ModEntry` em
/// `manual_review`, para a UI continuar util.
pub fn inspect_jar_to_entry(
    jar_path: &Path,
    project_root: Option<&Path>,
    settings: &LauncherSettings,
) -> ModEntry {
    let display_path = jar_path.display().to_string();
    let file_name = jar_path
        .file_name()
        .map(|n| n.to_string_lossy().to_string())
        .unwrap_or_else(|| display_path.clone());

    match inspect_jar(jar_path, project_root, settings) {
        Ok(outcome) => {
            let manifest = outcome.manifest;
            if manifest.effective_kind() != ManifestKind::Jar {
                // Um indice de modpack nao descreve um jar unico.
                return ModEntry {
                    path: display_path,
                    file_name,
                    sha256: manifest.source.as_ref().and_then(|s| s.sha256.clone()),
                    route: Route::ManualReview,
                    confidence: 0.0,
                    reasons: vec![
                        "Manifest de indice de modpack (kind='modpack_index'); \
                         abra os jars do pacote individualmente."
                            .to_string(),
                    ],
                    manifest: Some(manifest),
                    state: ModState::ModpackIndex,
                    error: None,
                    unknown_keys: outcome.unknown_keys,
                };
            }
            let decision = manifest.target_decision.as_ref();
            ModEntry {
                path: display_path,
                file_name,
                sha256: manifest.source.as_ref().and_then(|s| s.sha256.clone()),
                route: manifest.route().unwrap_or(Route::ManualReview),
                confidence: decision.map(|d| d.confidence).unwrap_or(0.0),
                reasons: decision.map(|d| d.reasons.clone()).unwrap_or_default(),
                manifest: Some(manifest),
                state: ModState::Ready,
                error: None,
                unknown_keys: outcome.unknown_keys,
            }
        }
        Err(err) => ModEntry::failed(display_path, file_name, err.to_string()),
    }
}

/// Remove caracteres invalidos para nome de arquivo temporario.
fn sanitize_for_filename(raw: &str) -> String {
    raw.chars()
        .map(|c| {
            if c.is_ascii_alphanumeric() || c == '.' || c == '-' || c == '_' {
                c
            } else {
                '_'
            }
        })
        .collect()
}

/// Le um arquivo inteiro em memoria (usado pelo carregamento de manifest
/// avulso na UI, caso o inspetor nao esteja disponivel).
pub fn read_file_lossy(path: &Path) -> std::io::Result<String> {
    let mut buf = String::new();
    let mut file = std::fs::File::open(path)?;
    file.read_to_string(&mut buf)?;
    Ok(buf)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn sanitizes_temp_names() {
        assert_eq!(sanitize_for_filename("mod a/b?.jar"), "mod_a_b_.jar");
        assert_eq!(sanitize_for_filename("simple.jar"), "simple.jar");
    }

    #[test]
    fn missing_jar_is_reported() {
        let settings = LauncherSettings::default();
        let err = inspect_jar(Path::new("definitely-not-here.jar"), None, &settings)
            .expect_err("deveria falhar");
        assert!(matches!(err, InspectorError::JarNotFound { .. }));
    }
}
