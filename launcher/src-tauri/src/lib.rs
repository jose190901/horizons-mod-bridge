//! Biblioteca do launcher Horizons (logica testavel).
//!
//! O binario (`main.rs`) apenas monta o Tauri e delega os comandos para ca.
//! Separar assim permite `cargo test --lib` sem inicializar a GUI.

pub mod bridge_monitor;
pub mod commands;
pub mod inspector;
pub mod java_minecraft;
pub mod manifest;
pub mod process_manager;
pub mod scanner;
pub mod state;

use std::sync::Arc;

// `Manager` fornece `Builder::manage` e `AppHandle::state` (trait, nao tipo):
// a importacao e OBRIGATORIA apesar de o nome nao aparecer como tipo.
use tauri::{Emitter, EventTarget, Listener, Manager, RunEvent, WindowEvent};

use crate::state::AppState;

/// Evento emitido pelo backend para o frontend quando jars sao soltos na
/// janela (drag-and-drop nativo). Payload: `Vec<ModEntry>` como JSON.
pub const EVENT_DROP_JARS: &str = "drop-jars";
/// Evento com um unico `String` (motivo quando nada aproveitavel foi solto).
pub const EVENT_DROP_IGNORED: &str = "drop-jars-ignored";

/// Janela alvo dos eventos de drop (label de `tauri.conf.json`).
pub const MAIN_WINDOW_LABEL: &str = "main";

/// Publica `event` para o JS do WebView **e** para um listener JSON no lado
/// Rust.
///
/// `app_handle.emit(...)` (sem alvo) so entrega a listeners globais, enquanto
/// o `listen()` do JS registra eventos com alvo de janela; usar
/// `app_handle.emit_to(EventTarget::AnyLabel { label }, ...)` alcanca os dois.
/// O listener Rust e o fallback: mesmo que o JS nao receba, o resultado do
/// drop e gravado no log persistido (`%LOCALAPPDATA%\local.horizons.launcher`).
fn publish_drop_event(app: &tauri::AppHandle, event: &str, payload: &str) {
    if let Err(err) = app.emit_to(
        EventTarget::AnyLabel {
            label: MAIN_WINDOW_LABEL.to_string(),
        },
        event,
        payload.to_string(),
    ) {
        let state = app.state::<Arc<AppState>>();
        state.push_log(
            "inspector",
            format!("[drop] falha ao emitir '{}': {}", event, err),
        );
    }
}

/// Registra, no setup do app, os listeners Rust que registram cada evento de
/// drop no log persistido (diagnostico: aparece no arquivo mesmo sem o
/// DevTools do WebView).
fn register_drop_event_diagnostics(app: &tauri::AppHandle) {
    let handle_jars = app.clone();
    app.listen_any(EVENT_DROP_JARS, move |event| {
        let state = handle_jars.state::<Arc<AppState>>();
        let payload = event.payload();
        let count = payload
            .trim_start()
            .strip_prefix('[')
            .map(|rest| rest.matches("\"file_name\"").count())
            .unwrap_or(0);
        state.push_log(
            "inspector",
            format!(
                "[drop] evento '{}' entregue ao listener Rust ({} entrada(s))",
                EVENT_DROP_JARS, count
            ),
        );
    });
    let handle_ignored = app.clone();
    app.listen_any(EVENT_DROP_IGNORED, move |event| {
        let state = handle_ignored.state::<Arc<AppState>>();
        state.push_log(
            "inspector",
            format!(
                "[drop] evento '{}' entregue: {}",
                EVENT_DROP_IGNORED,
                event.payload()
            ),
        );
    });
}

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
///
/// Todo evento de arrasto vira linha no log persistido (`[drop] ...`) para
/// diagnostico: se o usuario soltar jars e nada aparecer, da para distinguir
/// "o OLE nunca chamou o nosso IDropTarget" de "chegou mas falhou".
fn on_window_event(window: &tauri::Window, event: &WindowEvent) {
    let label = window.label().to_string();
    // `DragDropEvent` e `#[non_exhaustive]`: casamos as variantes com `match`.
    let WindowEvent::DragDrop(drag_event) = event else {
        return;
    };
    let shared: Arc<AppState> = Arc::clone(window.state::<Arc<AppState>>().inner());
    match drag_event {
        tauri::DragDropEvent::Enter { paths, position } => {
            shared.push_log(
                "inspector",
                format!(
                    "[drop] Enter (janela '{}') em ({}, {}): {} caminho(s): {:?}",
                    label,
                    position.x,
                    position.y,
                    paths.len(),
                    paths
                ),
            );
        }
        tauri::DragDropEvent::Leave => {
            shared.push_log(
                "inspector",
                format!("[drop] Leave (janela '{}')", label),
            );
        }
        tauri::DragDropEvent::Over { position } => {
            // Over dispara continuamente (a cada pixel movido): nao loga
            // para nao inundar o arquivo. Basta saber que o Enter chegou.
            let _ = position;
        }
        tauri::DragDropEvent::Drop { paths, position } => {
            let app = window.app_handle().clone();
            let paths = paths.clone();
            shared.push_log(
                "inspector",
                format!(
                    "[drop] Drop (janela '{}') em ({}, {}): {} caminho(s)",
                    label,
                    position.x,
                    position.y,
                    paths.len()
                ),
            );
            std::thread::spawn(move || {
                let dropped = commands::dropped_jar_paths(&paths);
                shared.push_log(
                    "inspector",
                    format!(
                        "[drop] {} caminho(s) solto(s) na janela; {} .jar valido(s)",
                        paths.len(),
                        dropped.len()
                    ),
                );
                if dropped.is_empty() {
                    shared.push_log(
                        "inspector",
                        format!("[drop] {} caminho(s) ignorado(s): nenhum .jar", paths.len()),
                    );
                    publish_drop_event(
                        &app,
                        EVENT_DROP_IGNORED,
                        "Nenhum arquivo .jar solto na janela.",
                    );
                    return;
                }
                shared.push_log(
                    "inspector",
                    format!("[drop] iniciando inspecao de {:?}", dropped),
                );
                let entries = commands::scan_jar_paths(shared.as_ref(), dropped);
                shared.push_log(
                    "inspector",
                    format!("[drop] inspecao concluida: {} entrada(s)", entries.len()),
                );
                match serde_json::to_string(&entries) {
                    Ok(json) => publish_drop_event(&app, EVENT_DROP_JARS, &json),
                    Err(err) => shared.push_log(
                        "inspector",
                        format!("[drop] falha ao serializar resultado: {}", err),
                    ),
                }
            });
        }
        _ => {}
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
            commands::pick_jars,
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
                register_drop_event_diagnostics(_app.handle());
                shared.push_log(
                    "inspector",
                    "[drop] listener nativo de drag-drop registrado pela janela".to_string(),
                );
                Ok(())
            }
        })
        .on_window_event(on_window_event);

    builder
        .build(tauri::generate_context!())
        .expect("falha ao iniciar o launcher Horizons")
        .run(on_run_event);
}
