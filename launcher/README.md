# Horizons — Launcher

Interface desktop (Tauri v2 + React + TypeScript) para:

1. **Inspecionar e rotear mods Java** (`.jar`) nas três trilhas do projeto —
   *Apenas Assets/Dados*, *Compatível via Ponte*, *Convertível para Rust* — com
   um quarto estado, *Revisão Manual*, para casos ambíguos.
2. **Gerenciar processos**: o cliente Minecraft em Rust e o host Java da
   ponte (`java -jar bridge/host/horizons-host.jar`).
3. **Monitorar a ponte Java ↔ Rust** (TCP loopback, framing + CRC32). A
   decodificação FlatBuffers **ainda não existe** — ver “Limitações”.

Contratos respeitados (fonte da verdade):

- `docs/contracts/mod_manifest.schema.json` → `src/types.ts` (frontend) e
  `src-tauri/src/manifest.rs` (backend)
- `docs/contracts/bridge_transport.md` + `docs/contracts/bridge_protocol.fbs`
  → `src-tauri/src/bridge_monitor.rs`

> Framing conforme `bridge_transport.md` (seção 4), confirmado byte a byte:
> `[u32 LE payload_len][payload][u32 LE crc32(payload)]`, overhead de **8**
> bytes (não 12), `payload_len` máximo **4 194 304**, CRC-32/**ISO-HDLC**
> (`0xEDB88320`, igual a `java.util.zip.CRC32`/`zlib.crc32`), e `payload_len`
> **0 é válido** no enquadramento (quem rejeita é a camada FlatBuffers).
> O exemplo de 18 bytes do contrato (`crc32(b"HZ HB 0001") == 0xDE801219`)
> está replicado como teste em `bridge_monitor.rs`.
>
> Essa nota substitui uma suposição anterior: quando este launcher começou,
> `bridge_transport.md` não existia e o framing tinha sido derivado só do
> cabeçalho do `.fbs`. O documento apareceu durante o trabalho e revelou duas
> divergências — payload vazio (eu rejeitava, o contrato aceita) e
> `read_timeout` (eu usava 10 s, o contrato fixa 5 s) — ambas corrigidas.
> Rode `python launcher\tools\verify_bridge_contract.py` para reconferir.

---

## Pré-requisitos

| Ferramenta | Versão | Como instalar |
| ---------- | ------ | ------------- |
| Rust (rustup) | 1.77+ | https://rustup.rs — no Windows, instale também o **Visual Studio Build Tools** com “Desktop development with C++” (toolchain MSVC) |
| Node.js | 18+ (LTS ou 20/22) | https://nodejs.org |
| Tauri CLI | v2 | `cargo install tauri-cli --version "^2" --locked` (ou use `npm run tauri` via `@tauri-apps/cli`) |
| JDK | 17+ (Temurin) | necessário só para o **host Java**; `java -version` precisa funcionar no PATH |
| Python | 3.10+ | necessário só para o **inspetor** (`tools/inspector/horizons_inspector.py`) e para o fallback de hash/zip |

No Windows, o Tauri v2 usa **WebView2**, já presente no Windows 10/11.

## Como rodar

```powershell
cd launcher
npm install
npm run tauri dev      # ou: cargo tauri dev
```

Build de produção:

```powershell
cd launcher
npm run tauri build    # gera o instalador NSIS em src-tauri/target/release/bundle
```

Para rodar **apenas o frontend** no navegador (útil para mexer na UI):

```powershell
cd launcher
npm install
npm run dev            # http://127.0.0.1:1420
```

No navegador a UI **funciona com dados simulados** (`src/api.ts` detecta a
ausência de `window.__TAURI_INTERNALS__`). Nada de processo real é iniciado.

## Estrutura

```
launcher/
├── index.html
├── package.json
├── tsconfig.json / tsconfig.node.json
├── vite.config.ts
├── README.md
├── tools/                      # verificacoes estaticas (Python, sem rede)
│   ├── run_all_checks.py
│   ├── verify_static.py
│   ├── verify_extra.py
│   ├── verify_cargo.py
│   └── verify_fixtures.py
└── src/                        # React + TypeScript
    ├── main.tsx                # bootstrap
    ├── App.tsx                 # layout + polling de status/log
    ├── api.ts                  # invoke do Tauri + mocks p/ navegador
    ├── types.ts                # espelho EXATO do mod_manifest.schema.json
    ├── styles.css
    └── components/
        ├── DropZone.tsx        # drag-and-drop de .jar
        ├── ModList.tsx         # painel de compatibilidade (4 rotas)
        └── ProcessPanel.tsx    # processos + log

launcher/src-tauri/             # backend Rust
    ├── Cargo.toml
    ├── build.rs
    ├── tauri.conf.json
    ├── capabilities/default.json
    ├── icons/                  # placeholders (ver icons/README.md)
    └── src/
        ├── main.rs             # entry
        ├── lib.rs              # builder Tauri v2 + RunEvent::Exit
        ├── commands.rs         # #[tauri::command]
        ├── manifest.rs         # serde do contrato + allOf/anyOf em validate()
        ├── inspector.rs        # invoca o inspetor Python
        ├── process_manager.rs  # start/stop/monitor
        ├── bridge_monitor.rs   # framing TCP + CRC32 (sem FlatBuffers)
        ├── scanner.rs          # SHA-256 e leitura de ZIP (fallback)
        └── state.rs            # ModEntry, AppStatus, AppState
```

> **O schema é um alvo em movimento.** Durante a escrita deste launcher,
> `docs/contracts/mod_manifest.schema.json` foi alterado por outro agente da
> equipe (ganhou `kind`, `modpack`, `allOf`/`anyOf`/`patternProperties`, e
> `api_usage` deixou de existir). O código segue a versão lida por último.
> **Antes de compilar, rode `python launcher\tools\run_all_checks.py`**: os
> scripts comparam structs Rust e interfaces TS com o schema e apontam
> divergências.

## Comandos Tauri disponíveis

| Comando | Assinatura | Descrição |
| ------- | ---------- | --------- |
| `scan_jars` | `(paths: string[]) -> ModEntry[]` | inspeciona cada `.jar` (aceita diretórios) |
| `get_status` | `() -> AppStatus` | snapshot de processos, ponte e mods |
| `start_minecraft` | `() -> string` | inicia o cliente Rust; se não existir, lança o Minecraft Java instalado (Forge 1.20.1 > Fabric > vanilla) |
| `stop_minecraft` | `() -> string` | encerra o cliente (kill) |
| `start_java_host` | `() -> string` | inicia `java -jar …horizons-host.jar` |
| `stop_java_host` | `() -> string` | encerra o host Java |
| `read_bridge_log` | `(stream?) -> string[]` | log de `minecraft`/`java_host`/`bridge`/`inspector`/`all` |
| `reset_mods` | `() -> void` | limpa a lista em memória |
| `list_bridge_lines` | `() -> string[]` | linhas `HORIZONS-BRIDGE-READY` vistas |

Todos retornam `Result<T, String>`; o erro é exibido em português na UI.

## Variáveis de ambiente

O launcher descobre a raiz do projeto sozinho (procura
`docs/contracts/mod_manifest.schema.json` subindo a partir do executável e do
cwd). Se quiser fixar ou apontar caminhos:

| Variável | Efeito |
| -------- | ------ |
| `HORIZONS_PROJECT_ROOT` | raiz do projeto |
| `HORIZONS_MINECRAFT_BIN` | binário do cliente Rust |
| `HORIZONS_MINECRAFT_DIR` | pasta `.minecraft` (padrão `%APPDATA%\.minecraft`) |
| `HORIZONS_MINECRAFT_VERSION` | id da versão/perfil a lançar (ex.: `1.20.1-forge-47.4.29`) |
| `HORIZONS_MINECRAFT_PLAYER` | nome do jogador no modo offline (padrão `Player`) |
| `HORIZONS_MINECRAFT_MEMORY_MB` | memória máxima da JVM em MB |
| `HORIZONS_JAVA` | interpreter `java` |
| `HORIZONS_JAVA_HOST_JAR` | jar do host da ponte |
| `HORIZONS_INSPECTOR` | script Python do inspetor |
| `HORIZONS_PYTHON` | interpretador Python |

Assumido para o inspetor (conferido contra `tools/inspector/horizons_inspector.py`):

```
<python> tools/inspector/horizons_inspector.py <arquivo.jar> --out <manifest.json> --quiet
```

O alvo é posicional; `--out` é obrigatório. O launcher chama um jar por vez
(nunca o modo diretório, que geraria um `kind="modpack_index"`).

## Decisões de projeto (e o que assumimos)

- **Sem runtime assíncrono extra.** O backend usa `std::process::Command` e
  threads `std::thread`. O monitoramento de processos usa `try_wait` com
  **sleep de 200 ms** (`STATUS_POLL_INTERVAL`) — nunca busy-loop. Os comandos
  Tauri são síncronos.
- **Zero dependências além de Tauri.** `serde`, `serde_json`, `sha2`, `zip`.
  Os plugins `tauri-plugin-dialog` e `tauri-plugin-fs` **não** foram incluídos
  (não são necessários para os requisitos atuais). Consequência: no Tauri, o
  `File` do drag-and-drop não expõe o caminho real no Windows; a área de drop
  usa `(file as any).path` quando disponível e, caso contrário, o nome do
  arquivo. Ligar o plugin-dialog é a próxima iteração natural.
- **Crate standalone.** `launcher/src-tauri` não declara `[workspace]`, então
  não é afetado se a raiz ganhar um `Cargo.toml`. Para virar membro, adicione
  `members = ["launcher/src-tauri"]` na raiz.
- **Ícones** são placeholders gerados com Pillow; regenere com
  `cargo tauri icon` (ver `src-tauri/icons/README.md`).
- **CRC32** usa a variante IEEE (`0xEDB88320`), equivalente a
  `java.util.zip.CRC32`. Se o host Java usar outra variante, desligue a
  verificação com `BridgeOptions { verify_crc32: false }` enquanto o
  contrato não for corrigido.

## Limitações conhecidas (leia antes de usar)

1. **Compilação e testes (feitos no toolchain instalado).** `cargo check` e
   `cargo test --lib` passam (**30 testes**); `npm install`, `npx tsc --noEmit`
   e `npx vite build` passam. O build completo do instalador Tauri (`cargo tauri build`)
   não foi executado. Corrigidos erros reais de compilação: `ModState` sem
   `PartialEq/Eq`, `inspect` fora de escopo em `inspector.rs`, `InspectOutcome` sem
   `Debug`, e `audit_unknown_keys` permitindo só 6 dos 12 campos do schema em
   `manifest.rs`.
2. **A decodificação FlatBuffers não existe.** `bridge_monitor.rs` implementa
   transporte (TCP loopback), framing e CRC32 conforme o contrato, e entrega o
   payload cru. Os pontos de extensão estão marcados com `TODO(flatc)` (em
   `read_frame`) e `BridgeSession::handshake_todo()`. Nenhuma mensagem do
   protocolo (`Hello`, `Heartbeat`, `Envelope.body`) é interpretada.
3. **O inspetor Python já existe** (`tools/inspector/horizons_inspector.py`) e
   é chamado assim:
   `<python> horizons_inspector.py <jar-ou-dir> --out <manifest.json> --quiet`.
   O alvo é **posicional** (não existe `--jar`); `--out` é obrigatório; código
   de saída `0` = inspeção concluída, `1` = falha real, `2` = erro de uso. Se o
   inspetor não puder ser executado (sem Python, etc.), o `scan_jars` cai no
   fallback local (`scanner.rs`): calcula SHA-256, lê o ZIP e aplica uma
   heurística simples. Isso **não** é a roteadora oficial.
   *Verificado de verdade:* os 5 jars de teste em
   `tools/inspector/tests/fixtures/` foram inspecionados com o script real, o
   resultado passou no validador canônico (`tools/validate_manifest.py`) e no
   mapeamento serde do launcher (`tools/verify_real_manifests.py`) — 110
   objetos, nenhum campo perdido. O modo diretório (`kind="modpack_index"`)
   também confere.
4. **O host Java e o cliente Rust também não existem ainda** no repositório.
   Os botões de processo vão falhar com mensagem clara (“arquivo esperado: …”)
   até esses artefatos serem gerados.
5. Versões de crates: as entradas do `Cargo.toml` foram escolhidas por serem
   linhas estáveis conhecidas (`tauri 2`, `serde 1`, `serde_json 1`,
   `sha2 0.10`, `zip 0.6`), mas **não foram resolvidas** — sem rede não é
   possível confirmar que cada versão existe no crates.io com exatamente os
   recursos usados. Se o `cargo` reclamar, ajuste apenas a versão no
   `Cargo.toml`; a API usada no código é a mais antiga/estável de cada crate.

## Verificação feita (resumo)

Scripts reutilizáveis em `launcher/tools/` (rode com qualquer Python 3.11+):

```powershell
python launcher\tools\run_all_checks.py   # roda os quatro abaixo e resume PASS/FAIL
```

| Script | Cobre |
| ------ | ----- |
| `verify_static.py` | JSON de todos os configs, balanceamento de `{}()[]` nos `.rs`, `mod` declarados em `lib.rs`, campos serde vs. schema, tipos TS vs. schema, enums, wiring dos comandos Tauri, ausência de decodificação FlatBuffers |
| `verify_extra.py` | referências entre módulos Rust, CRC32 vs. `zlib` (referência `java.util.zip.CRC32`), imports Rust não usados, imports TS resolvíveis |
| `verify_cargo.py` | `Cargo.toml` parseado como TOML, ícones referenciados existem, `build.rs` presente |
| `verify_fixtures.py` | fixtures JSON dos testes Rust validadas contra o schema real |
| `verify_bridge_contract.py` | framing/CRC contra `docs/contracts/bridge_transport.md` (inclui o frame de 18 bytes documentado) |
| `verify_real_manifests.py` | manifests reais do inspetor contra as structs serde do launcher (precisa de um diretório de manifests; ver abaixo) |

Estado no momento da entrega: **173 checks em `verify_static.py`, 0 falhas; os
outros quatro scripts passam**.

### O que foi executado de verdade

- Sim: os quatro scripts acima (Python 3.12.14), `node` para validar
  `package.json` e a sintaxe de `vite.config.ts`, Pillow para revalidar os
  ícones (formato, dimensões, 7 tamanhos no `.ico`).
- **Não**: `cargo build`, `cargo check`, `cargo test` — `cargo`/`rustc` não
  existem neste ambiente e não há rede para instalá-los.
- **Não**: `npx tsc --noEmit` — não há `node_modules`, não há `tsc` global e o
  registry do npm está inacessível (verificado: conexão recusada). `node
  --check` não se aplica porque nenhum `.js` foi gerado (tudo é `.ts`/`.tsx`).

O que isso significa: a correspondência de contratos, o balanceamento sintático
e o wiring estão verificados; a **compilação real** (e portanto type checking
Rust/TS rigoroso) segue pendente. Espere corrigir detalhes no primeiro
`cargo check` / `npm run typecheck`.

Fim-a-fim que **foi** executado (inspetor real → validador canônico → structs do
launcher):

```powershell
$tmp = Join-Path $env:TEMP "hz_manifests"; New-Item -ItemType Directory -Force $tmp
Get-ChildItem tools\inspector\tests\fixtures\*.jar | ForEach-Object {
    python tools\inspector\horizons_inspector.py $_.FullName --out (Join-Path $tmp ($_.BaseName + ".json")) --quiet
    python tools\validate_manifest.py (Join-Path $tmp ($_.BaseName + ".json"))
}
python launcher\tools\verify_real_manifests.py $tmp
```
