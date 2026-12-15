# bridge/ — Ponte IPC Java &lt;-&gt; Rust (Horizons)

> **ESTADO: ESBOCO NAO COMPILADO.** `flatc`, `javac`, `cargo` e `rustc` **nao estao instalados**
> neste ambiente e nao ha rede. Nada deste diretorio foi compilado, executado ou conectado a um
> socket real.
>
> O que **foi** verificado: o enquadramento, o CRC-32 e o handshake, por modelos em Python
> (`bridge/tools/*.py`), todos executados com sucesso. Ver secao "Verificacao".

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
│       ├── main.rs             #   connect, Hello/HelloAck, loop de mensagens
│       ├── framing.rs          #   len+CRC32 (tabela 0xEDB88320, const fn) + testes
│       ├── proto.rs            #   enums/structs espelhando o .fbs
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

## O que falta para integrar de verdade (bloqueado por toolchain)

1. `flatc --cpp --java --rust docs/contracts/bridge_protocol.fbs` e apagar os stubs manuais.
2. `javac -d out *.java` em `bridge/host/`; `cargo test` em `bridge/receiver/`.
3. Um **host de loader** (mod Fabric/NeoForge) — o `HorizonsHost.main` sozinho **não carrega
   Minecraft**; ele prova apenas o transporte. Ver `host/README.md`, seção "TODO".
4. Implementar heartbeat, filas/backpressure e despacho por `MessageBody` (há TODOs no
   `receiver/src/main.rs` e no `host/HorizonsHost.java`).
5. Teste de fumaça Java &lt;-&gt; Rust com socket real.
