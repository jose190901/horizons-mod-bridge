//! Comandos expostos ao frontend via `#[tauri::command]`.
//!
//! Todos retornam `Result<T, String>` (o Tauri serializa o erro como string
//! rejeitada).
//!
//! ## Threading
//!
//! Os comandos sao SINCRONOS e, no Tauri v2, comandos sincronos rodam na
//! thread principal. Por isso `scan_jars` faz IO bloqueante (hashing do jar e
//! a inspecao Python, que pode levar segundos).
//!
//! TODO(fase-2): se a UI travar com jars grandes, mudar apenas a assinatura de
//! `scan_jars` para `async fn` movendo o trabalho para
//! `tauri::async_runtime::spawn_blocking(...)`. Isso exige o runtime async que
//! o Tauri ja traz (nao adicionamos tokio explicitamente).

use std::path::PathBuf;
use std::sync::Arc;

use tauri::State;

use crate::bridge_monitor::BridgeStatus;
use crate::inspector;
use crate::manifest::Route;
use crate::process_manager::{self, KEY_JAVA_HOST, KEY_MINECRAFT};
use crate::scanner;
use crate::state::{log_key_bridge, AppState, AppStatus, ModEntry, ModState, SharedState};

/// Chave de log do inspetor.
pub const LOG_INSPECTOR: &str = "inspector";

/// Resolve a raiz do projeto (usa `HORIZONS_PROJECT_ROOT`, o diretorio do
/// executavel e o cwd — ver `inspector::resolve_project_root`).
fn project_root_from(state: &AppState) -> Option<PathBuf> {
    let from_exe = std::env::current_exe()
        .ok()
        .and_then(|p| p.parent().map(|d| d.to_path_buf()));
    let resolved = inspector::resolve_project_root(from_exe.as_deref());
    let mut slot = match state.project_root.lock() {
        Ok(g) => g,
        Err(p) => p.into_inner(),
    };
    if let Some(root) = resolved {
        *slot = Some(root.clone());
        Some(root)
    } else {
        slot.clone()
    }
}

/// `scan_jars(paths)` — inspeciona a lista de jars e devolve as entradas.
///
/// Aceita tambem diretorios: cada `.jar` de primeiro nivel e incluido.
/// A inspecao e SEQUENCIAL (um inspetor por jar) para nao saturar a maquina;
/// cada jar demora o tempo do Python.
#[tauri::command]
pub fn scan_jars(
    paths: Vec<String>,
    state: State<'_, SharedState>,
) -> Result<Vec<ModEntry>, String> {
    let shared: SharedState = state.inner().clone();
    Ok(scan_jar_paths(shared.as_ref(), paths))
}

/// `pick_jars()` — abre o dialogo nativo de arquivos (Windows) para escolher
/// um ou mais `.jar` e devolve os caminhos absolutos.
///
/// No WebView2 o `File` do `<input type=file>` nao traz `path`, entao o
/// frontend nao consegue chamar `scan_jars` com o caminho real; o dialogo
/// nativo resolve isso. Retorna lista vazia quando o usuario cancela.
///
/// A API `GetOpenFileNameW` (comdlg32) roda em uma thread propria: ela abre
/// um modal e bomba mensagens ate o usuario escolher.
#[tauri::command]
pub async fn pick_jars() -> Result<Vec<String>, String> {
    let picked = tauri::async_runtime::spawn_blocking(open_jar_dialog)
        .await
        .map_err(|err| format!("falha ao abrir o seletor de arquivos: {}", err))?;
    picked
}

#[cfg(target_os = "windows")]
fn open_jar_dialog() -> Result<Vec<String>, String> {
    open_jar_dialog_windows()
}

#[cfg(not(target_os = "windows"))]
fn open_jar_dialog() -> Result<Vec<String>, String> {
    Ok(Vec::new())
}

#[cfg(target_os = "windows")]
fn open_jar_dialog_windows() -> Result<Vec<String>, String> {
    use windows_sys::Win32::Foundation::HWND;
    use windows_sys::Win32::UI::Controls::Dialogs::{
        CommDlgExtendedError, GetOpenFileNameW, OFN_ALLOWMULTISELECT, OFN_EXPLORER,
        OFN_FILEMUSTEXIST, OFN_HIDEREADONLY, OFN_NOCHANGEDIR, OFN_PATHMUSTEXIST, OPENFILENAMEW,
    };

    // Filtro: "Mods (.jar)\0*.jar\0Todos os arquivos\0*.*\0\0".
    const FILTER: &[u16] = &[
        b'M' as u16, b'o' as u16, b'd' as u16, b's' as u16, b' ' as u16, b'(' as u16,
        b'.' as u16, b'j' as u16, b'a' as u16, b'r' as u16, b')' as u16, 0,
        b'*' as u16, b'.' as u16, b'j' as u16, b'a' as u16, b'r' as u16, 0,
        b'T' as u16, b'o' as u16, b'd' as u16, b'o' as u16, b's' as u16, b' ' as u16,
        b'o' as u16, b's' as u16, b' ' as u16, b'a' as u16, b'r' as u16, b'q' as u16,
        b'u' as u16, b'i' as u16, b'v' as u16, b'o' as u16, b's' as u16, 0,
        b'*' as u16, b'.' as u16, b'*' as u16, 0,
        0,
    ];
    let title: Vec<u16> = "Selecionar mods .jar"
        .encode_utf16()
        .chain(std::iter::once(0))
        .collect();
    let ext: Vec<u16> = "jar".encode_utf16().chain(std::iter::once(0)).collect();

    // 32 KiB: caminho por arquivo e' curto, mas varios jars selecionados de
    // uma vez cabem com folga (o limite do GetOpenFileNameW e' ~64 KiB).
    let mut buffer = vec![0u16; 32 * 1024];
    let mut ofn: OPENFILENAMEW = unsafe { std::mem::zeroed() };
    ofn.lStructSize = std::mem::size_of::<OPENFILENAMEW>() as u32;
    ofn.hwndOwner = std::ptr::null_mut() as HWND;
    ofn.lpstrFilter = FILTER.as_ptr();
    ofn.lpstrFile = buffer.as_mut_ptr();
    ofn.nMaxFile = buffer.len() as u32;
    ofn.lpstrTitle = title.as_ptr();
    ofn.nFilterIndex = 1;
    ofn.lpstrDefExt = ext.as_ptr();
    ofn.Flags = OFN_EXPLORER
        | OFN_ALLOWMULTISELECT
        | OFN_FILEMUSTEXIST
        | OFN_PATHMUSTEXIST
        | OFN_NOCHANGEDIR
        | OFN_HIDEREADONLY;

    let ok = unsafe { GetOpenFileNameW(&mut ofn) };
    if ok == 0 {
        let err = unsafe { CommDlgExtendedError() };
        if err == 0 {
            // Usuario cancelou.
            return Ok(Vec::new());
        }
        return Err(format!(
            "o dialogo de arquivos falhou (codigo 0x{:X})",
            err
        ));
    }
    Ok(parse_open_file_names(&buffer))
}

#[cfg(test)]
mod pick_tests {
    // O parser e' puro e independe do Windows: testamos em qualquer alvo.
    fn widen(s: &str) -> Vec<u16> {
        s.encode_utf16().collect()
    }

    #[test]
    fn single_file_buffer_is_returned_as_is() {
        let mut buf = widen("C:\\mods\\jei.jar");
        buf.extend([0u16, 0u16]);
        assert_eq!(
            super::parse_open_file_names(&buf),
            vec!["C:\\mods\\jei.jar".to_string()]
        );
    }

    #[test]
    fn multi_file_buffer_joins_directory_and_names() {
        let mut buf = widen("C:\\mods");
        buf.push(0);
        buf.extend(widen("jei.jar"));
        buf.push(0);
        buf.extend(widen("sodium.jar"));
        buf.push(0);
        buf.push(0);
        assert_eq!(
            super::parse_open_file_names(&buf),
            vec![
                "C:\\mods\\jei.jar".to_string(),
                "C:\\mods\\sodium.jar".to_string()
            ]
        );
    }

    #[test]
    fn empty_buffer_returns_no_files() {
        assert!(super::parse_open_file_names(&[0u16, 0u16]).is_empty());
    }
}

/// Interpreta o buffer do `GetOpenFileNameW` com `OFN_EXPLORER` +
/// `OFN_ALLOWMULTISELECT`.
///
/// - Um arquivo: `"C:\dir\a.jar\0\0"` -> `["C:\dir\a.jar"]`.
/// - Vários: `"C:\dir\0a.jar\0b.jar\0\0"` -> `["C:\dir\a.jar", "C:\dir\b.jar"]`.
fn parse_open_file_names(buffer: &[u16]) -> Vec<String> {
    impl_parse(buffer)
}

#[cfg(any(target_os = "windows", test))]
fn impl_parse(buffer: &[u16]) -> Vec<String> {
    let end = buffer.iter().position(|&c| c == 0).unwrap_or(buffer.len());
    let first = String::from_utf16_lossy(&buffer[..end]);
    let rest = &buffer[end.min(buffer.len())..];
    // Ha mais itens depois do primeiro NUL? Entao `first` e' o diretorio.
    let mut names: Vec<String> = Vec::new();
    let mut start = 0usize;
    for (i, &c) in rest.iter().enumerate() {
        if c == 0 {
            if i > start {
                names.push(String::from_utf16_lossy(&rest[start..i]));
            }
            start = i + 1;
        }
    }
    if names.is_empty() {
        if first.is_empty() {
            Vec::new()
        } else {
            vec![first]
        }
    } else {
        let dir = std::path::Path::new(&first);
        names
            .into_iter()
            .map(|name| dir.join(name).to_string_lossy().into_owned())
            .collect()
    }
}

/// Logica de `scan_jars` sem o wrapper de comando.
///
/// Usada tambem pelo handler nativo de drag-and-drop (`lib.rs`), onde os
/// caminhos chegam do SO (o `File` do WebView nao expoe o caminho real).
pub fn scan_jar_paths(shared: &AppState, paths: Vec<String>) -> Vec<ModEntry> {
    let root = project_root_from(shared);

    let settings = {
        let guard = match shared.settings.lock() {
            Ok(g) => g,
            Err(p) => p.into_inner(),
        };
        guard.clone()
    };

    let mut jar_paths: Vec<PathBuf> = Vec::new();
    for raw in paths {
        let path = PathBuf::from(&raw);
        if path.is_dir() {
            if let Ok(entries) = std::fs::read_dir(&path) {
                for entry in entries.flatten() {
                    let candidate = entry.path();
                    if candidate
                        .extension()
                        .map(|e| e.eq_ignore_ascii_case("jar"))
                        .unwrap_or(false)
                    {
                        jar_paths.push(candidate);
                    }
                }
            }
        } else {
            jar_paths.push(path);
        }
    }
    jar_paths.sort();
    jar_paths.dedup();

    let mut entries: Vec<ModEntry> = Vec::with_capacity(jar_paths.len());
    for jar in jar_paths {
        let mut entry = inspector::inspect_jar_to_entry(&jar, root.as_deref(), &settings);

        // Completa o sha256 local mesmo quando o inspetor falhou (a UI usa isso
        // como chave de identidade) e registra motivo da falha no log.
        if entry.sha256.is_none() {
            if let Ok(hash) = scanner::sha256_file(&jar) {
                entry.sha256 = Some(hash);
            }
        }

        if entry.state != ModState::Ready {
            // Fallback: heuristicamente le o ZIP em processo para nao deixar a
            // UI vazia quando o Python esta ausente.
            if let Ok(summary) = scanner::summarize_jar(&jar) {
                let decision = scanner::heuristic_route(&summary);
                if entry.manifest.is_none() {
                    entry.reasons = decision.reasons;
                    entry.confidence = decision.confidence;
                    entry.route = route_from_str(decision.route);
                    entry.state = ModState::InspectionFailed;
                }
                shared.push_log(
                    LOG_INSPECTOR,
                    format!(
                        "[fallback] {}: {} classes, loaders {:?}, rota heuristica {} ({:.0}%)",
                        jar.display(),
                        summary.class_count,
                        scanner::loaders_summary(&summary),
                        decision.route,
                        decision.confidence * 100.0
                    ),
                );
            }
            shared.push_log(
                LOG_INSPECTOR,
                format!(
                    "[inspetor] {}: {}",
                    jar.display(),
                    entry
                        .error
                        .clone()
                        .unwrap_or_else(|| "falha desconhecida".to_string())
                ),
            );
        } else {
            shared.push_log(
                LOG_INSPECTOR,
                format!(
                    "[inspetor] {}: rota={} confianca={:.0}%",
                    jar.display(),
                    entry.route.label_pt_br(),
                    entry.confidence * 100.0
                ),
            );
        }

        entries.push(entry);
    }

    {
        let mut mods = match shared.mods.lock() {
            Ok(g) => g,
            Err(p) => p.into_inner(),
        };
        mods.extend(entries.iter().cloned());
    }

    entries
}

/// Extrai os caminhos de um `Drop` nativo, descartando o que nao interessa.
///
/// O SO entrega caminhos absolutos reais; aqui so filtramos por extensao
/// (ou diretorio, cujos jars de primeiro nivel sao enumerados em seguida).
pub fn dropped_jar_paths(paths: &[PathBuf]) -> Vec<String> {
    paths
        .iter()
        .filter(|p| {
            p.is_dir()
                || p.extension()
                    .map(|e| e.eq_ignore_ascii_case("jar"))
                    .unwrap_or(false)
        })
        .map(|p| p.display().to_string())
        .collect()
}

/// Converte a string da heuristica para `Route`.
pub fn route_from_str(raw: &str) -> Route {
    match raw {
        "assets_only" => Route::AssetsOnly,
        "bridge" => Route::Bridge,
        "rust_port" => Route::RustPort,
        _ => Route::ManualReview,
    }
}

/// `get_status()` — snapshot consolidado para a UI.
#[tauri::command]
pub fn get_status(state: State<'_, SharedState>) -> Result<AppStatus, String> {
    let shared: SharedState = state.inner().clone();
    let root = project_root_from(shared.as_ref());

    let minecraft = process_manager::status_of(&shared, KEY_MINECRAFT);
    let java_host = process_manager::status_of(&shared, KEY_JAVA_HOST);

    let bridge = {
        // Se ainda nao ha sessao, deriva um status util do que ja sabemos.
        let current = match shared.bridge.lock() {
            Ok(g) => g.clone(),
            Err(p) => p.into_inner().clone(),
        };
        if current.port.is_some() || current.connected {
            current
        } else {
            let ready_lines = process_manager::read_bridge_lines(&shared);
            let port = ready_lines
                .iter()
                .rev()
                .find_map(|line| process_manager::parse_bridge_ready_port(line));
            match port {
                Some(p) => BridgeStatus::waiting_for_flatbuffers(p),
                None => BridgeStatus::disconnected(),
            }
        }
    };

    let mod_count = match shared.mods.lock() {
        Ok(g) => g.len(),
        Err(p) => p.into_inner().len(),
    };

    let bridge_lines = process_manager::read_bridge_lines(&shared);

    Ok(AppStatus {
        minecraft,
        java_host,
        bridge,
        mod_count,
        supported_schema_version: crate::state::supported_schema_version(),
        project_root: root.map(|p| p.display().to_string()),
        bridge_lines,
    })
}

/// `start_minecraft()` — inicia o cliente Rust se existir; caso contrario,
/// sobe o Minecraft Java (1.20.1 Forge/Fabric instalado no `.minecraft` do usuario).
///
/// Ordem:
/// 1. `HORIZONS_MINECRAFT_BIN` / binario `horizons-client.exe` encontrado;
/// 2. Minecraft Java (`HORIZONS_MINECRAFT_DIR` > `%APPDATA%\.minecraft`),
///    versao `HORIZONS_MINECRAFT_VERSION` > perfil Forge 1.20.1 > Fabric
///    > `1.20.1`.
/// Se nenhum dos dois existir, devolve a mensagem do Java (o caminho real).
#[tauri::command]
pub fn start_minecraft(
    state: State<'_, SharedState>,
) -> Result<String, String> {
    let shared: SharedState = state.inner().clone();
    let root = project_root_from(shared.as_ref());
    let settings = {
        let guard = match shared.settings.lock() {
            Ok(g) => g,
            Err(p) => p.into_inner(),
        };
        guard.clone()
    };

    if let Ok(binary) = process_manager::resolve_minecraft_binary(
        root.as_deref(),
        settings.minecraft_binary.as_deref(),
    ) {
        let started = process_manager::start_minecraft(&shared, &binary, &[])
            .map_err(|e| e.to_string())?;
        return Ok(format!(
            "Minecraft (Rust) iniciado (pid {}).",
            started
                .pid
                .map(|p| p.to_string())
                .unwrap_or_else(|| "desconhecido".to_string())
        ));
    }

    start_java_minecraft_flow(&shared, &settings)
}

/// Sobe o Minecraft Java (vanilla/Fabric/Forge) a partir do `.minecraft`.
fn start_java_minecraft_flow(
    shared: &SharedState,
    settings: &crate::state::LauncherSettings,
) -> Result<String, String> {
    use crate::java_minecraft as jm;

    let mc_dir = jm::resolve_minecraft_dir(settings.minecraft_dir.as_deref());
    let explicit_version = settings
        .minecraft_version
        .clone()
        .or_else(|| std::env::var("HORIZONS_MINECRAFT_VERSION").ok().filter(|v| !v.trim().is_empty()));
    let version_id = jm::choose_version_id(&mc_dir, explicit_version.as_deref())
        .map_err(|e| e.to_string())?;
    let opts = jm::LaunchOptions {
        username: std::env::var("HORIZONS_MINECRAFT_PLAYER")
            .ok()
            .filter(|v| !v.trim().is_empty())
            .unwrap_or_else(|| "Player".to_string()),
        max_memory_mb: std::env::var("HORIZONS_MINECRAFT_MEMORY_MB")
            .ok()
            .and_then(|v| v.trim().parse::<u32>().ok()),
        resolution: None,
        ..jm::LaunchOptions::default()
    };
    let opts = jm::LaunchOptions {
        uuid: jm::offline_uuid(&opts.username),
        ..opts
    };
    let plan = jm::build_launch_plan(&mc_dir, &version_id, &opts)
        .map_err(|e| e.to_string())?;
    let java = jm::resolve_java_minecraft(settings.java_binary.as_deref())
        .map_err(|e| e.to_string())?;

    let started = process_manager::start_java_minecraft(shared, &java, &plan)
        .map_err(|e| e.to_string())?;

    Ok(format!(
        "Minecraft {} iniciado (pid {}). A janela do jogo abre em alguns segundos. \
         Modo offline (usuario '{}').",
        plan.version_id,
        started
            .pid
            .map(|p| p.to_string())
            .unwrap_or_else(|| "desconhecido".to_string()),
        opts.username
    ))
}

/// `stop_minecraft()` — encerra o cliente Rust.
#[tauri::command]
pub fn stop_minecraft(state: State<'_, SharedState>) -> Result<String, String> {
    let shared: SharedState = state.inner().clone();
    match process_manager::stop_process(&shared, KEY_MINECRAFT) {
        Ok(code) => Ok(format!(
            "Minecraft encerrado (codigo de saida: {}).",
            code.map(|c| c.to_string())
                .unwrap_or_else(|| "sem codigo".to_string())
        )),
        Err(process_manager::ProcessError::NotRunning { .. }) => {
            Err("O Minecraft nao esta em execucao.".to_string())
        }
        Err(e) => Err(e.to_string()),
    }
}

/// `start_java_host()` — inicia o host Java da ponte.
///
/// Erro claro se `java` nao estiver no PATH (ver `resolve_java`).
#[tauri::command]
pub fn start_java_host(state: State<'_, SharedState>) -> Result<String, String> {
    let shared: SharedState = state.inner().clone();
    let root = project_root_from(shared.as_ref());
    let settings = {
        let guard = match shared.settings.lock() {
            Ok(g) => g,
            Err(p) => p.into_inner(),
        };
        guard.clone()
    };

    let (java_binary, host_jar) = process_manager::resolve_java(
        settings.java_binary.as_deref(),
        root.as_deref(),
        settings.java_host_jar.as_deref(),
    )
    .map_err(|e| e.to_string())?;

    let extra = process_manager::java_host_extra_args(&settings);
    let started = process_manager::start_java_host(&shared, &java_binary, &host_jar, &extra)
        .map_err(|e| e.to_string())?;

    // Limpa linhas antigas de READY para que a proxima descoberta seja da
    // sessao atual.
    match shared.bridge_lines.lock() {
        Ok(mut guard) => guard.clear(),
        Err(p) => p.into_inner().clear(),
    }
    shared.push_log(
        &log_key_bridge(),
        "Aguardando HORIZONS-BRIDGE-READY no stdout do host Java...".to_string(),
    );

    Ok(format!(
        "Host Java iniciado (pid {}). Aguardando HORIZONS-BRIDGE-READY.",
        started
            .pid
            .map(|p| p.to_string())
            .unwrap_or_else(|| "desconhecido".to_string())
    ))
}

/// `stop_java_host()` — encerra o host Java.
#[tauri::command]
pub fn stop_java_host(state: State<'_, SharedState>) -> Result<String, String> {
    let shared: SharedState = state.inner().clone();
    match process_manager::stop_process(&shared, KEY_JAVA_HOST) {
        Ok(code) => {
            let mut bridge = match shared.bridge.lock() {
                Ok(g) => g,
                Err(p) => p.into_inner(),
            };
            *bridge = BridgeStatus::disconnected();
            drop(bridge);
            Ok(format!(
                "Host Java encerrado (codigo de saida: {}).",
                code.map(|c| c.to_string())
                    .unwrap_or_else(|| "sem codigo".to_string())
            ))
        }
        Err(process_manager::ProcessError::NotRunning { .. }) => {
            Err("O host Java nao esta em execucao.".to_string())
        }
        Err(e) => Err(e.to_string()),
    }
}

/// `read_bridge_log()` — linhas de log dos streams gerenciados.
///
/// `stream` opcional: `"minecraft"`, `"java_host"`, `"bridge"`, `"inspector"`
/// ou `"all"` (padrao). Cada linha ja vem prefixada com o stream.
#[tauri::command]
pub fn read_bridge_log(
    stream: Option<String>,
    state: State<'_, SharedState>,
) -> Result<Vec<String>, String> {
    let shared: SharedState = state.inner().clone();
    let requested = stream.unwrap_or_else(|| "all".to_string());
    let streams: Vec<String> = match requested.as_str() {
        "all" => vec![
            "minecraft".to_string(),
            "java_host".to_string(),
            "bridge".to_string(),
            LOG_INSPECTOR.to_string(),
        ],
        other => vec![process_manager::stream_for_key(other)],
    };

    let mut out = Vec::new();
    for name in streams {
        for line in shared.read_log(&name) {
            out.push(format!("[{}] {}", name, line));
        }
    }
    Ok(out)
}

/// `reset_mods()` — limpa a lista de jars inspecionados (util na UI).
#[tauri::command]
pub fn reset_mods(state: State<'_, SharedState>) -> Result<(), String> {
    let shared: SharedState = state.inner().clone();
    let mut mods = match shared.mods.lock() {
        Ok(g) => g,
        Err(p) => p.into_inner(),
    };
    mods.clear();
    Ok(())
}

/// `list_bridge_lines()` — linhas HORIZONS-BRIDGE-READY vistas.
#[tauri::command]
pub fn list_bridge_lines(state: State<'_, SharedState>) -> Result<Vec<String>, String> {
    let shared: SharedState = state.inner().clone();
    Ok(process_manager::read_bridge_lines(&shared))
}

/// Garante que `Arc<AppState>` e o tipo aceito por `State`.
#[allow(dead_code)]
fn _assert_state_alias(shared: &Arc<AppState>) -> SharedState {
    Arc::clone(shared)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn maps_routes() {
        assert_eq!(route_from_str("assets_only"), Route::AssetsOnly);
        assert_eq!(route_from_str("bridge"), Route::Bridge);
        assert_eq!(route_from_str("rust_port"), Route::RustPort);
        assert_eq!(route_from_str("qualquer"), Route::ManualReview);
    }

    #[test]
    fn dropped_paths_keep_absolute_jar_and_drop_other_files() {
        let dir = std::env::temp_dir().join("horizons-drop-test-dir");
        let _ = std::fs::create_dir_all(&dir);
        let jar = dir.join("a.JAR");
        let _ = std::fs::write(&jar, b"not-a-real-jar");
        let txt = dir.join("notes.txt");
        let dropped = dropped_jar_paths(&[jar.clone(), txt.clone(), dir.clone()]);
        assert_eq!(dropped, vec![jar.display().to_string(), dir.display().to_string()]);
        let _ = std::fs::remove_file(&jar);
        let _ = std::fs::remove_file(&txt);
        let _ = std::fs::remove_dir(&dir);
    }
}
