# CHANGELOG — Contratos Compartilhados

Formato: [Keep a Changelog](https://keepachangelog.com/pt-BR/1.1.0/).
Regra: mudança **incompatível** ⇒ major; **aditiva** ⇒ minor; **correção de redação** ⇒ patch.

---

## [mod_manifest.schema.json] 1.0.0 — 2026-12-15

### Adicionado (versão inicial)
- Contrato completo do `mod_manifest.json` (JSON Schema 2020-12).
- `target_decision.route` com quatro trilhas: `assets_only`, `bridge`, `rust_port`, `manual_review`, mais `confidence`, `reasons[]` e `signals{}`.
- `content` com inventário de `assets`, `data`, `classes`, `mixins`, `native`, `other`.
- `mixins.targets[]` com `target_class`, `injection_types` e `risk` — o dado mais crítico para os Chats 2 e 3.
- `api_usage` (classes do MC referenciadas, eventos, registries, networking/render/worldgen).
- `source.sha256` como chave de cache de integridade.

### Decisões de projeto registradas
- **`version` e `source.file_name`/`sha256` NÃO são obrigatórios.** Muitos jars reais declaram versão como placeholder (`${file.jarVersion}`) ou o manifest pode ser um agregado de modpack. A ausência deve gerar `warnings[]`, não rejeição.
- **Subchaves de `content.assets` e `content.data` são opcionais** e categorias desconhecidas são permitidas via `patternProperties` (ex.: `particle`, `shaders`), para não quebrar mods que usam pastas novas do Minecraft.
- **`additionalProperties: false`** no restante: qualquer campo não declarado é rejeitado.

### Verificação
- `tools/validate_manifest.py --selftest` → **20/20 casos** (aceita manifests válidos, rejeita inválidos).
- CRC-32 do framing conferido contra `zlib.crc32` (vetor `0xCBF43926`).

---

## [bridge_protocol.fbs] 1.0.0 — 2026-12-15

### Adicionado (versão inicial)
- `Envelope` com `union MessageBody` e `file_identifier "HRZN"`.
- `Hello`/`HelloAck` com `ProtocolVersion` e `session_token`.
- Ciclo de vida: `StateChanged` (`HostState`), `Heartbeat`.
- Estado: `WorldSnapshot`, `PlayerInfo`, `Transform`, `Vec3`.
- Entrada: `InputCommand`, `ChatMessage`.
- Comandos: `Command`, `CommandResult` (args em JSON para não acoplar o binário ao schema de cada comando).
- Eventos assíncronos: `GameEvent` com `sequence` monotônica (deteção de perda).
- Erros: `ProtocolError` com `ErrorCode`.

### Verificação (atualizada)
- `flatc` está instalado, mas **nenhuma geração de código executada** ainda: os stubs
  (`bridge/host/ProtocolStubs.java`, `bridge/receiver/src/proto.rs`) são manuais e usam
  formato provisório de texto (handshake `H|`/`A|` e pós-handshake `E|<Tipo>|...`).
- Transporte compilado e testado ao vivo (`bridge/tools/smoke_java_rust.py`): handshake +
  `Heartbeat` bidirecional entre host Java (JDK 21) e receptor Rust.
- O contrato `.fbs` em si não mudou.
