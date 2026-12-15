// build.rs — script de build do Tauri v2.
//
// O macro `tauri_build::build()` le o `tauri.conf.json`, embute os assets do
// frontend (`frontendDist`) no binario e gera o contexto `tauri::Context`
// usado por `tauri::generate_context!()` em `src/main.rs`.
//
// IMPORTANTE (Windows + Tauri v2): o script tambem gera o arquivo de
// recursos e faz o embedding do manifesto de aplicacao. Nada aqui pode
// depender de rede.

fn main() {
    tauri_build::build()
}
