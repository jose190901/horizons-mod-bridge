# bridge/ — Ponte IPC Java &lt;-&gt; Rust (Horizons)

> **ESTADO: ESBOCO COMPILADO E TESTADO AO VIVO.** Os dois lados compilam com o toolchain
> instalado (`tools/setup-toolchain.ps1`): receptor Rust (`cargo`/`rustc` 1.100.1, MSVC) e
> host Java (Temurin JDK 21). O `flatc` existe, mas os stubs manuais ainda **nao** foram
> trocados por FlatBuffers gerados (formato provisorio de texto em uso).
>
> O que **foi** verificado: o enquadramento, o CRC-32 e o handshake por modelos em Python
> (`bridge/tools/verify_*.py`); o crate `bridge/receiver` via `cargo test` (29 testes); o
> `javac -Xlint:all` sem erros; e o **teste de fumaca ao vivo** `bridge/tools/smoke_java_rust.py`
> (host Java <-> receptor Rust por socket real: handshake + Heartbeat bidirecional +
> encerramento limpo). Ver secao "Verificacao".

Contrato de mensagens (autoridade, **nao alterado**): [`docs/contracts/bridge_protocol.fbs`](../docs/contracts/bridge_protocol.fbs).
Transporte (fixado por esta ponte): [`docs/contracts/bridge_transport.md`](../docs/contracts/bridge_transport.md).

## Layout

```
bridge/
├── host/                       # HOST Java (headless) — side "host-java"
│   ├── HorizonsHost.java       #   main: bind 127.0.0.1:0, linha READY, accept, handshake, loop
│   ├── FrameCodec.java         #   framing [u32 LE len][payload][u32 LE crc32] + autoteste
│   ├── ProtocolStubs.java      #   POJOs espelhando o .fbs (stand-ins do flatc --java)
│   └── README.md               #   NAO carrega Minecraft; como compilar; armadilha de byte order
├── receiver/                   # RECEPTOR Rust — side "launcher-rust"
│   ├── Cargo.toml              #   ZERO dependencias (CRC-32 inline)
│   └── src/
│       ├── main.rs             #   connect, Hello/HelloAck, loop de mensagens (log de tipo + liveness)
│       ├── framing.rs          #   len+CRC32 (tabela 0xEDB88320, const fn) + testes
│       ├── proto.rs            #   enums/structs espelhando o .fbs + texto provisorio (Hello e Envelope)
│       └── error.rs            #   BridgeError + recuperabilidade
└── tools/                      # verificacao em Python (os unicos scripts executaveis aqui)
    ├── verify_framing.py           # CRC-32 canonico, roundtrips, bordas, cross-check vs zlib
    ├── verify_rust_tables.py       # analise estatica do framing.rs + reproducao do algoritmo
    ├── verify_java_sources.py      # analise estatica do Java + prova de byte order
    └── verify_handshake_simulation.py  # handshake Java<->Rust simulado nos dois sentidos
```

## Protocolo de transporte, em uma tela

- **Loopback TCP**, bind **explicito** em `127.0.0.1`, porta **efemera** (`porta = 0`).
- O host imprime **uma** linha no stdout:
  `HORIZONS-BRIDGE-READY {"port":N,"token":"<64 hex>"}`. Todo log vai para stderr.
- Token: 32 bytes de `SecureRandom`, verificado no `Hello` com comparação de tempo constante.
- Frame: `[u32 LE payload_len][payload][u32 LE crc32(payload)]`.
  - `payload_len` **exclui** prefixo e CRC. Máximo **4 MiB** (4 194 304).
  - CRC-32/**ISO-HDLC** = `java.util.zip.CRC32` = `zlib.crc32` = Python (`0xEDB88320` refletido).
    Valor de checagem: `crc32("123456789") == 0xCBF43926`.
  - Overhead fixo: **8 bytes** por frame (**não** 12).
- Handshake: `Hello` (primeira mensagem) -> `HelloAck{ok}` ou `HelloAck{ok=false}` + fechamento.
- Timeout padrão de pedido: **5 000 ms**. Heartbeat: a cada **1 000 ms**; timeout **5 000 ms**.

## Byte order: a armadilha central

Java é **big-endian** por padrão (`DataOutputStream.writeInt`). O protocolo é **little-endian**.
Este projeto resolve o problema nos dois lados:

| Lado | Como | Onde |
|---|---|---|
| Java (encode) | `ByteBuffer.allocate(...).order(ByteOrder.LITTLE_ENDIAN)` + `putInt` | `host/FrameCodec.java` |
| Java (decode) | montagem manual `(b[0]&0xFF) \| (b[1]&0xFF)<<8 \| ...` | `host/FrameCodec.java` |
| Rust | `u32::to_le_bytes` / `u32::from_le_bytes` (explícito, não `_ne_`) | `receiver/src/framing.rs` |

`FrameCodec` **não importa** `DataInputStream`/`DataOutputStream` — verificado por
`tools/verify_java_sources.py`.

## Verificacao

```powershell
$py = "C:\Users\marci\.dsh\dsh-runtimes\dsh-primary-runtime\dependencies\python\python.exe"
& $py bridge\tools\verify_framing.py
& $py bridge\tools\verify_rust_tables.py
& $py bridge\tools\verify_java_sources.py
& $py bridge\tools\verify_handshake_simulation.py
```

Todos os quatro saem com código **0** e imprimem `RESULTADO: N passaram, 0 falharam`
(contagem registrada em `docs/contracts/bridge_transport.md`, seção 10).

### Receptor Rust (compilado)

Com `cargo`/`rustc` 1.100.1 (stable MSVC) em `%USERPROFILE%\.cargo\bin`:

```powershell
$env:Path = "$env:USERPROFILE\.cargo\bin;" + $env:Path
Set-Location bridge\receiver
cargo build
cargo test    # 29 passaram, 0 falharam
```

O receptor compila com **0 erros** (restam apenas warnings `dead_code` de código de
enquadramento/protocolo ainda não chamado). O laço pós-handshake decodifica o `Envelope`
no formato **provisório de texto** `E|<TYPE>|<major>.<minor>|<campos...>` (ver
`receiver/src/proto.rs`) e registra o tipo do `MessageBody`; payload de outro formato é
tratado como opaco (não fatal). A liveness observa `heartbeat_timeout_ms` (5000 ms) e marca
o host como `unresponsive`; uma thread própria envia `Heartbeat` ao host a cada 1000 ms.
`framing.rs` lê em laço com progresso parcial, retomando timeout com bytes já consumidos
(`SO_RCVTIMEO`) sem desalinhar o stream.

### Host Java (compilado)

```powershell
$jdk = "C:\Program Files\Eclipse Adoptium\jdk-21.0.13.10002-hotspot\bin"
& "$jdk\javac.exe" -encoding UTF-8 -Xlint:all -d out (Get-ChildItem bridge\host\*.java | ForEach-Object FullName)
& "$jdk\java.exe" -cp out horizons.bridge.host.FrameCodec   # autoteste de byte order
```

O host aceita o `Envelope` provisório pós-handshake, envia `Heartbeat` a cada 1000 ms
(`READ_POLL_MS = 250` no `Socket`, para acordar mesmo com tráfego do cliente) e encerra com
código 0 no EOF do cliente, 3 se o `accept` expirar, 4 se o handshake for recusado e 6 se
faltar/for inválido o `Hello`. Os nomes de tipo usam PascalCase do `.fbs` (`Heartbeat`); o
decodificador também aceita o nome do enum Java (`HEARTBEAT`).

### Teste de fumaça ao vivo

```powershell
$py = "C:\Users\marci\.dsh\dsh-runtimes\dsh-primary-runtime\dependencies\python\python.exe"
& $py bridge\tools\smoke_java_rust.py --java "$jdk\java.exe" --classes <dir-das-classes> --seconds 6
```

Sobe o host, conecta o binário Rust, valida handshake nos dois lados, `Heartbeat`
receptor→host e host→receptor, e saída limpa. Resultado esperado: `RESULTADO: PASS`.

## O que falta para integrar de verdade

1. `flatc --cpp --java --rust docs/contracts/bridge_protocol.fbs` e apagar os stubs manuais
   (`ProtocolStubs.java`, `proto.rs` provisório).
2. Um **host de loader** (mod Fabric/NeoForge) — o `HorizonsHost.main` sozinho **não carrega
   Minecraft**; ele prova apenas o transporte. Ver `host/README.md`, seção "TODO".
3. Filas/backpressure e despacho por `MessageBody` (o Rust já decodifica e loga o tipo; há
   TODOs no `receiver/src/main.rs` e no `host/HorizonsHost.java`).
