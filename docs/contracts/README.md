# docs/contracts/ — Contratos Compartilhados

Esta pasta contém **os únicos dois arquivos de contrato** deste projeto. Ela é compartilhada pelos três chats de desenvolvimento.

## Os dois arquivos canônicos

| Arquivo | Autoridade | Consumidores | Papel |
|---|---|---|---|
| [`mod_manifest.schema.json`](mod_manifest.schema.json) | **Chat 1** (Inspetor de JAR) | Chat 2, Chat 3, Launcher | Formato do `mod_manifest.json` produzido pelo inspetor. |
| [`bridge_protocol.fbs`](bridge_protocol.fbs) | **Chat 2** (Ponte) | Launcher (Chat 1), Chat 3 | Contrato de mensagens IPC Java ⇄ Rust. |
| [`bridge_transport.md`](bridge_transport.md) | Chat 2 | Launcher, Chat 3 | Framing/transporte do protocolo acima (complementa o `.fbs`, não o altera). |

> `bridge_transport.md` é **complementar**, não um terceiro contrato concorrente: ele fixa o enquadramento de bytes que o `.fbs` referencia nos comentários de cabeçalho.

## Regras de edição (valem para os 3 chats)

1. **Só estes arquivos são compartilhados.** Não crie contratos paralelos em outras pastas (`docs/`, `launcher/`, `tools/`…). Quem precisar de um contrato novo, estende um destes dois.
2. **Mudança incompatível ⇒ incrementa a major** em `schema_version` (schema) e em `ProtocolVersion.major` (protocolo). Mudança aditiva/compatível incrementa a minor. Registre **toda** mudança no [`CHANGELOG.md`](CHANGELOG.md).
3. **Ao mudar um contrato, atualize os consumidores no mesmo momento.** Um contrato alterado sem o consumidor correspondente quebra silenciosamente o outro chat.
4. **Nada de segredos, caminhos absolutos da máquina ou URLs locais** dentro dos contratos.
5. O schema é **`additionalProperties: false`** em quase todos os níveis: campos novos precisam ser declarados explicitamente, senão o manifest é rejeitado pelo validador.

## Como validar (executável, sem dependências)

O validador roda em Python puro (sem `jsonschema`):

```powershell
# prova que o próprio validador está correto (20 casos)
python tools/validate_manifest.py --selftest

# valida um manifest real contra o contrato
python tools/validate_manifest.py docs/contracts/mod_manifest.json
```

O inspetor (`tools/inspector/`) gera manifests nesse formato; rode o validador antes de entregar qualquer manifest ao Chat 2 ou ao Chat 3.

## Estado atual (honesto)

- ✅ Ambos os contratos estão escritos e o schema tem validador + selftest passando (20/20).
- ⚠️ O `.fbs` **ainda não foi compilado**: `flatc` não está instalado neste ambiente e não há rede. A geração de código (`flatc --rust --java`) é o primeiro passo assim que a ferramenta existir.
- ⚠️ O CRC-32 usado no framing foi conferido contra `zlib.crc32` (vetor `0xCBF43926` para `"123456789"`), mas as implementações Java/Rust **não foram compiladas**.
