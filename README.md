# Horizons Mod Bridge

Contratos e ferramentas para inspecionar, rotear e portar mods de Minecraft Java.

> **Estado: trabalho em andamento.** Este repositório contém os contratos e as ferramentas
> de apoio, mais o esqueleto da ponte Java ⇄ Rust e do launcher (Tauri) — não é um launcher
> funcional nem um Minecraft em Rust. O toolchain instalado por `tools/setup-toolchain.ps1`
> (Rust 1.100.1, Temurin JDK 21, Node 24, flatc) compila e testa o que existe: receptor
> Rust (29 testes), host Java (`javac` sem erros + teste de fumaça ao vivo com Heartbeat
> bidirecional), launcher Rust (30 testes) e TypeScript (`tsc --noEmit` + `vite build`).
> `flatc` ainda não gerou código; os stubs são manuais e o formato de mensagens é provisório.

## O que existe hoje

| Item | Descrição | Verificado? |
|---|---|---|
| [`docs/contracts/mod_manifest.schema.json`](docs/contracts/mod_manifest.schema.json) | Contrato do `mod_manifest.json` que descreve um mod analisado. | ✅ validador com 27 casos |
| [`docs/contracts/bridge_protocol.fbs`](docs/contracts/bridge_protocol.fbs) | Contrato de mensagens IPC Java ⇄ Rust (FlatBuffers). | ⚠️ checado estaticamente, **não** compilado com `flatc` (stubs manuais provisórios) |
| [`docs/contracts/bridge_transport.md`](docs/contracts/bridge_transport.md) | Framing/transporte do protocolo acima. | ✅ CRC-32 conferido contra `zlib` + teste de fumaça ao vivo |
| [`tools/validate_manifest.py`](tools/validate_manifest.py) | Validador JSON Schema (stdlib pura, sem `jsonschema`). | ✅ 27/27 |
| [`tools/verify_fbs.py`](tools/verify_fbs.py) | Checador estático do `.fbs` (substitui parcialmente `flatc`). | ✅ |
| [`tools/inspector/`](tools/inspector/) | Inspetor estático de `.jar` (Fabric/Forge/NeoForge) que gera o manifest. | ✅ testes com jars sintéticos |

## Por que dois arquivos de contrato

Três frentes de trabalho dependem de um acordo comum:

1. **Inspetor de `.jar`** — lê metadata e bytecode e produz o manifest.
2. **Ponte Java ⇄ Rust** — mantém o jogo Java rodando e expõe estado a um cliente Rust.
3. **Conversor Rust** — traduz lógica de gameplay para o Minecraft em Rust.

Os chats 2 e 3 consomem o **mesmo** manifest, e o launcher monitora o **mesmo**
protocolo. Editar um contrato sem atualizar o consumidor quebra o outro lado em
silêncio — por isso as regras de edição estão em
[`docs/contracts/README.md`](docs/contracts/README.md) e o histórico em
[`docs/contracts/CHANGELOG.md`](docs/contracts/CHANGELOG.md).

## O roteamento

Cada mod analisado recebe um veredito em `target_decision.route`:

- **`assets_only`** — só texturas/dados; empacotamento direto, sem Java.
- **`bridge`** — depende de lógica Java; mantém a ponte viva.
- **`rust_port`** — usa apenas APIs server-side, sem mixins/render; dá para portar.
- **`manual_review`** — sinais contraditórios; exige decisão humana.

## Uso

```powershell
# valida o contrato
python tools/validate_manifest.py --selftest

# checa o .fbs sem flatc
python tools/verify_fbs.py

# inspeciona um jar (ou um diretório de modpack)
python tools/inspector/horizons_inspector.py caminho/para/mod.jar --out manifest.json

# valida o manifest gerado
python tools/validate_manifest.py manifest.json

# testes do inspetor
python -m unittest discover -s tools/inspector/tests -v
```

Requer **Python 3.11+** (usa `tomllib` da stdlib). Nenhuma dependência externa.

## Quando o toolchain existir

```bash
cargo install flatc                    # ou pacote do sistema
flatc --rust --java docs/contracts/bridge_protocol.fbs
cargo check                            # valida o receptor Rust
javac -d out bridge/host/*.java        # valida o host Java
```

## Licença

MIT — veja [LICENSE](LICENSE).
