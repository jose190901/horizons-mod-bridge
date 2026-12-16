//! Biblioteca do launcher Horizons (logica testavel).
//!
//! O binario (`main.rs`) apenas monta o Tauri e delega os comandos para ca.
//! Separar assim permite `cargo test --lib` sem inicializar a GUI.

pub mod bridge_monitor;
pub mod commands;
pub mod inspector;
pub mod manifest;
pub mod process_manager;
pub mod scanner;
pub mod state;

use std::sync::Arc;

// `Manager` fornece `Builder::manage` e `AppHandle::state` (trait, nao tipo):
// a importacao e OBRIGATORIA apesar de o nome nao aparecer como tipo.
use tauri::{Emitter, Manager, RunEvent, WindowEvent};

use crate::state::AppState;

/// Evento emitido pelo backend para o frontend quando jars sao soltos na
/// janela (drag-and-drop nativo). Payload: `Vec<ModEntry>` como JSON.
pub const EVENT_DROP_JARS: &str = "drop-jars";
/// Evento com um unico `String` (motivo quando nada aproveitavel foi solto).
pub const EVENT_DROP_IGNORED: &str = "drop-jars-ignored";

/// Handler de `WindowEvent::DragDrop`.
///
/// Com `dragDropEnabled: true` (padrao), o WebView2 nao entrega o caminho real
/// em `File.path` no HTML5 `drop`; o Tauri intercepta o arrasto do SO e
/// repassa os caminhos absolutos aqui. Rodamos a mesma inspecao de
/// `scan_jars` e emitimos o resultado para a UI.
///
/// A inspecao (hash + Python por jar) e bloqueante, entao roda numa thread
/// propria para o handler retornar na hora e nao travar a thread de UI/eventos
/// enquanto o inspetor processa jars grandes; o `Arc<AppState>` e clone barato.
fn on_window_event(window: &tauri::Window, event: &WindowEvent) {
    // `DragDropEvent` e `#[non_exhaustive]`: casar so `Drop` com `if let`.
    if let WindowEvent::DragDrop(tauri::DragDropEvent::Drop { paths, .. }) = event {
        let shared: Arc<AppState> = Arc::clone(window.state::<Arc<AppState>>().inner());
        let app = window.app_handle().clone();
        let paths = paths.clone();
        std::thread::spawn(move || {
            let dropped = commands::dropped_jar_paths(&paths);
            if dropped.is_empty() {
                shared.push_log(
                    "inspector",
                    format!("[drop] {} caminho(s) ignorado(s): nenhum .jar", paths.len()),
                );
                let _ = app.emit(EVENT_DROP_IGNORED, "Nenhum arquivo .jar solto na janela.");
                return;
            }
            let entries = commands::scan_jar_paths(shared.as_ref(), dropped);
            if let Err(err) = app.emit(EVENT_DROP_JARS, &entries) {
                shared.push_log(
                    "inspector",
                    format!("[drop] falha ao emitir evento: {}", err),
                );
            }
        });
    }
}

/// Handler de `RunEvent::Exit`: encerra os filhos para nao deixar processos
/// orfaos (notadamente o host Java).
///
/// `RunEvent` NAO e `#[non_exhaustive]`, mas usamos `if let` em vez de `match`
/// para continuar compilando mesmo se a enum ganhar variantes no futuro.
fn on_run_event(app: &tauri::AppHandle, event: RunEvent) {
    if let RunEvent::Exit = event {
        // `app.state::<T>()` retorna `State<'_, T>`; o `Arc` interno e barato
        // de copiar e libera o handle antes de qualquer join.
        let state_handle = app.state::<Arc<AppState>>();
        let shared: Arc<AppState> = Arc::clone(state_handle.inner());
        let stopped = process_manager::stop_all(shared.as_ref());
        if !stopped.is_empty() {
            shared.push_log(
                "processo",
                format!("Encerrando no exit: {:?}", stopped),
            );
        }
    }
}

/// Constroi e executa a aplicacao Tauri.
pub fn run() {
    let shared: Arc<AppState> = Arc::new(AppState::new());

    let builder = tauri::Builder::default()
        .manage(Arc::clone(&shared))
        .invoke_handler(tauri::generate_handler![
            commands::scan_jars,
            commands::get_status,
            commands::start_minecraft,
            commands::stop_minecraft,
            commands::start_java_host,
            commands::stop_java_host,
            commands::read_bridge_log,
            commands::reset_mods,
            commands::list_bridge_lines,
        ])
        .setup({
            let shared = Arc::clone(&shared);
            move |_app| {
                // Resolve a raiz do projeto uma vez, no boot.
                let exe_dir = std::env::current_exe()
                    .ok()
                    .and_then(|p| p.parent().map(|d| d.to_path_buf()));
                let root = inspector::resolve_project_root(exe_dir.as_deref());
                match root {
                    Some(ref path) => shared.push_log(
                        "inspector",
                        format!("Raiz do projeto resolvida: {}", path.display()),
                    ),
                    None => shared.push_log(
                        "inspector",
                        "Raiz do projeto NAO resolvida. Defina HORIZONS_PROJECT_ROOT.".to_string(),
                    ),
                }
                if let Ok(mut slot) = shared.project_root.lock() {
                    *slot = root;
                }
                Ok(())
            }
        })
        .on_window_event(on_window_event);

    builder
        .build(tauri::generate_context!())
        .expect("falha ao iniciar o launcher Horizons")
        .run(on_run_event);
}
