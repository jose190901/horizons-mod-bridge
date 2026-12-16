# Host Java da ponte Horizons — ESBOCO

> **ESTE HOST NAO CARREGA O MINECRAFT.**
>
> Ele **nao** e o host de integracao real. E um **esboco de transporte**: prova que o
> enquadramento `[u32 LE len][payload][u32 LE crc32]`, a linha READY no stdout, o token de
> sessao e o handshake `Hello`/`HelloAck` funcionam **sem** depender do jogo.
>
> Nao ha `net.minecraft.*`, nao ha Fabric, nao ha NeoForge, nao ha mundo, nao ha tick, nao ha GUI.
>
> **Compilado e testado ao vivo** com o Temurin JDK 21 (`javac -Xlint:all` sem erros) e o
> teste `bridge/tools/smoke_java_rust.py` contra o receptor Rust compilado (handshake +
> Heartbeat bidirecional). Antes o ambiente nao tinha JDK.

---

## 1. Arquivos

| Arquivo | Papel |
|---|---|
| `HorizonsHost.java` | `main(String[])`; bind em `127.0.0.1` porta efemera; linha READY; `accept` de 1 cliente; handshake; laco de leitura; encerramento gracioso |
| `FrameCodec.java` | Enquadramento **`[u32 LE len][payload][u32 LE crc32]`** com `java.util.zip.CRC32`, validacao de tamanho (`MAX_PAYLOAD` = 4 MiB) e `IOException` em frame malformado. Tem `main` de autoteste de byte order |
| `ProtocolStubs.java` | Espelho **manual** do `docs/contracts/bridge_protocol.fbs` em POJOs. **Nao** sao FlatBuffers |

Apenas JDK. Nenhuma dependencia externa. Recursos de JDK 17+ usados: `HexFormat` e
`StringBuilder#append`. Se o alvo for JDK < 17, troque `HexFormat.of().formatHex(bytes)` por um
laco manual de `String.format("%02x", b)`.

## 2. O que este esboco prova (e o que nao prova)

**Prova (por construcao/inspecao, nao por execucao):**

- O bind e **explicito** em `127.0.0.1` (`InetAddress.getByName("127.0.0.1")`), nunca `0.0.0.0`,
  e a porta e efemera (`bind(..., 0, ...)` + `getLocalPort()`).
- A linha READY e impressa **exatamente uma vez** no stdout, no formato combinado.
- Todo log vai para **stderr**; o stdout nao e poluido.
- **Byte order**: `FrameCodec` **nao usa** `DataOutputStream`/`DataInputStream` (que sao
  **big-endian**). Os 4 bytes do tamanho e os 4 do CRC sao montados em **little-endian**, com
  `ByteBuffer.order(LITTLE_ENDIAN)` e com montagem byte a byte no decoder — ver secao 4.
- O CRC e o mesmo de `zlib.crc32`/Rust: `java.util.zip.CRC32` implementa CRC-32/ISO-HDLC.
- Um frame com tamanho declarado acima de 4 MiB e recusado **antes** de alocar o array.
- O token e gerado com `SecureRandom` (32 bytes -> 64 hex) e comparado com
  `MessageDigest.isEqual` (tempo constante).

**NAO prova / nao faz:**

- **Nao carrega o Minecraft.** Integrar de verdade exige um **host de loader** (docmod/entrypoint
  Fabric ou NeoForge, `dev launch`, mods de cliente/servidor, eventos de tick/rede), o que
  exige JDK, Gradle, Minecraft e rede — **impossivel neste ambiente**.
- **Nao serializa FlatBuffers.** Os stubs manuais (`ProtocolStubs`) usam um formato
  **provisorio de texto** (secao 5) que sera **descartado** quando os stubs forem trocados pelos
  gerados pelo `flatc`.
- **Nao tem thread de heartbeat dedicada.** O proprio laco de leitura envia `Heartbeat`
  (Envelope provisorio) a cada `HEARTBEAT_INTERVAL_MS = 1000`, com `Socket.setSoTimeout(READ_POLL_MS = 250)`
  para acordar periodicamente mesmo com o cliente enviando frames; fecha o cliente apos
  `HEARTBEAT_TIMEOUT_MS = 5000` sem nenhum frame. Descarta `Heartbeat` recebido como mensagem
  comum (so loga).
- **Nao tem backpressure, fila de pedidos, nem despacho de mensagens.** O payload apos o
  handshake decodifica o `Envelope` provisorio para log; o despacho real tem TODO.
- **Codigos de saida:** 0 EOF/normal, 3 timeout do `accept`, 4 handshake recusado, 6 `Hello`
  ausente/invalido.

## 3. Compilar e empacotar (quando houver JDK 17+)

```bash
# compilar
javac -d out *.java

# autotestes (nao abrem socket):
java -cp out horizons.bridge.host.FrameCodec
java -cp out horizons.bridge.host.HorizonsHost --help

# empacotar
jar --create --file horizons-host.jar --main-class horizons.bridge.host.HorizonsHost -C out .

# rodar
java -jar horizons-host.jar --loader none --world ./mundo
```

> Executado com o Temurin JDK 21 instalado (`javac -Xlint:all` sem erros; `FrameCodec` e
> `HorizonsHost --help/--selftest` ok). O teste de fumaça ao vivo esta em
> `bridge/tools/smoke_java_rust.py`.

## 4. A armadilha de byte order (o bug mais provavel)

**Java e big-endian por padrao; o protocolo e little-endian.**

`DataOutputStream.writeInt(10)` grava `00 00 00 0A`. O protocolo exige `0A 00 00 00`.
O Rust le com `u32::from_le_bytes`, entao o frame do Java seria interpretado como
`payload_len = 0x0A000000` (167 772 160) -> recusado como `OversizedPayload`, ou pior, lixo.

**Como este esboco resolve:**

1. `FrameCodec` **nao importa** `java.io.DataInputStream` nem `java.io.DataOutputStream`.
   (`HorizonsHost` usa streams so para *texto* da linha READY — nunca para o protocolo binario.)
2. **Codificador**: `ByteBuffer.allocate(...).order(ByteOrder.LITTLE_ENDIAN)`, com
   `putInt(len)` / `put(payload)` / `putInt((int) crc.getValue())`.
   Em um `ByteBuffer` com `order(LITTLE_ENDIAN)`, **todos** os `putInt` gravam little-endian.
3. **Decoder**: montagem manual byte a byte, sem depender de nenhum estado de buffer:
   ```java
   int len = (b[0] & 0xFF) | ((b[1] & 0xFF) << 8) | ((b[2] & 0xFF) << 16) | ((b[3] & 0xFF) << 24);
   ```
   O `& 0xFF` e obrigatorio: `byte` em Java e **com sinal**, e `0x80` viraria `-128`.
   O shift de `int` na posicao 24 "assina" naturalmente; por isso a checagem
   `len < 0 || len > MAX_PAYLOAD` cobre tanto valores gigantes quanto `u32 >= 0x80000000`.
4. **CRC**: `CRC32.getValue()` devolve `long` em `[0, 2^32-1]`. O cast `(int)` preserva os
   **32 bits** (o valor numerico pode ficar negativo; os **bytes** sao os mesmos). Comparacao
   feita em `long` sem sinal (`& 0xFFFFFFFFL`). Testado no script Python (ver secao 6).

**Prova**: `bridge/tools/verify_framing.py` inclui um modelo em Python do caminho do Java
(`ByteBuffer` LE) que produz **exatamente** os mesmos bytes do caminho correto, e um modelo do
caminho **errado** (`DataOutputStream`, BE) que **diverge** — os dois conferidos em execucao.
`FrameCodec.main` faz o mesmo check no lado Java, quando houver JDK.

## 5. Formato provisorio do handshake (descartavel)

Enquanto os stubs manuais existirem, `Hello`/`HelloAck` viajam como **texto UTF-8** dentro do
payload enquadrado, e o pos-handshake usa `Envelope` provisorio:

```
Hello    : H|<major>.<minor>|<role>|<session_token>|<minecraft_version>|<loader>
HelloAck : A|<0|1>|<major>.<minor>|<reject_reason>
Envelope : E|<Tipo>|<major>.<minor>|<campo>|<campo>|...
Heartbeat: E|Heartbeat|1.0|<uptimeMs>|<tickCount>|<pendingRequests>
```

Campos de texto usam escape percent: `%` -> `%25`, `|` -> `%7C`. O nome do tipo e o PascalCase
do `.fbs` (`Heartbeat`, `StateChanged`, ...); o decoder Java tambem aceita o nome do enum
(`HEARTBEAT`). O lado Rust (`bridge/receiver/src/proto.rs`) implementa o **mesmo** formato,
escrito casando caracter por caracter; `ProtocolStubs.bodyTypeName` converte os enums Java
para PascalCase (`HEARTBEAT` -> `Heartbeat`).

O lado Rust (`bridge/receiver/src/proto.rs`) implementa o **mesmo** formato, escrito casando
caracter por caracter. Quando o `flatc` existir:

1. `flatc --cpp --java --rust docs/contracts/bridge_protocol.fbs`
2. Apagar `ProtocolStubs.java` e `receiver/src/proto.rs`.
3. Trocar as chamadas `encodeProvisional()`/`decodeProvisional()` por
   `FlatBufferBuilder` / `Envelope.getRootAsEnvelope(...)`.

## 6. Verificacao feita neste ambiente (sem JDK)

- `bridge/tools/verify_framing.py` — CRC-32 canonico (`0xCBF43926`), ida e volta do
  enquadramento (vazio, 1 B, 4 KiB, 4 MiB, 4 MiB+1 recusado, truncado recusado, CRC corrompido
  recusado), modelo do codificador Java LE vs `zlib`, e prova de que o caminho BE **divergiria**.
  **Executado**: ver saida no relatorio do Chat 2.
- `bridge/tools/verify_java_sources.py` — verificacao estatica do codigo-fonte `.java`
  (ausencia de `DataInputStream`/`DataOutputStream` no `FrameCodec`, uso de `ByteOrder.LITTLE_ENDIAN`,
  `& 0xFF` nas montagens manuais, presenca do check canonico do CRC, estrutura de classes).
  **Executado**.

## 7. TODO de integracao real (bloqueado por toolchain)

- [ ] Instalar JDK 17+ e `flatc`; compilar e rodar o autoteste do `FrameCodec`.
- [ ] Criar o **host de loader** real: um mod Fabric/NeoForge que, no evento de inicializacao do
      cliente/servidor, sobe este transporte e liga os dados do jogo aos tipos do protocolo.
- [ ] Substituir o modo standalone (`HorizonsHost.main`) pelo entrypoint do loader; a linha
      READY continua no stdout, mas o processo e lancado pelo Gradle (`runClient`/`runServer`).
- [ ] Implementar `Heartbeat` (thread de I/O dedicada), fila de pedidos limitada (256) e
      backpressure conforme `bridge_transport.md` secao 7.
- [ ] Implementar `StateChanged` a partir dos eventos do jogo (Starting -> LoadingWorld -> Running).
- [ ] Implementar `WorldSnapshot` periodico (tps, player, transform).
- [ ] Teste de fumaca Java <-> Rust de ponta a ponta com o receptor compilado.
