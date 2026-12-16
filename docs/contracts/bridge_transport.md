# Transporte da ponte Java <-> Rust (Horizons)

Donos: Chat 2 (Ponte). Consumidores: Launcher (Chat 1) e Conversor Rust (Chat 3).
Contrato de mensagens: [`bridge_protocol.fbs`](./bridge_protocol.fbs) — **autoridade** sobre o
conjunto de mensagens. Este documento **nao redesenha** o `.fbs`; ele fixa apenas **como os
bytes viajam** (socket, enquadramento, handshake, tempos, encerramento).

Idioma: comentarios e documentos em portugues do Brasil.

---

## 0. ESTADO ATUAL — LEIA ANTES DE QUALQUER COISA

> **IMPLEMENTADO SO PARCIALMENTE: transporte compilado e testado ao vivo; mensagens em
> formato provisorio de texto, nao FlatBuffers.**
>
> - `flatc` esta instalado (`tools/setup-toolchain.ps1`), mas **nenhum codigo FlatBuffers foi
>   gerado** ainda.
> - `javac` (Temurin JDK 21) e `cargo`/`rustc` (Rust 1.100.1) estao instalados. O host Java
>   compila com `javac -Xlint:all` sem erros; o receptor Rust passa `cargo test --offline`
>   (29 testes) e `cargo build`.
> - **Verificado ao vivo** (`bridge/tools/smoke_java_rust.py`): socket TCP loopback real,
>   linha READY, handshake `Hello`/`HelloAck` dos dois lados, `Heartbeat` bidirecional
>   (>=2 do receptor decodificados pelo host, >=1 do host decodificado pelo receptor) e
>   encerramento limpo do receptor (saida 0) quando o host morre.
> - Corrigidos durante o teste ao vivo: leitura de frame no Rust com timeout de socket
>   (perda de bytes em leitura parcial), agendamento do `Heartbeat` do host, e nome de tipo
>   do `Envelope` (`HEARTBEAT` vs `Heartbeat`).
> - O que **NAO foi verificado**: qualquer coisa que dependa de carregar o Minecraft (isso
>   exige um host de loader Fabric/NeoForge), entrega garantida em congestao/backpressure e
>   deteccao de host morto pelo lado Java apos timeout de `Heartbeat`.
>
> Comando de geracao de codigo (quando houver `flatc`, com rede/instalacao):
>
> ```bash
> flatc --cpp --java --rust docs/contracts/bridge_protocol.fbs
> ```
>
> Enquanto isso, os POJOs de `bridge/host/ProtocolStubs.java` **substituem temporariamente** o
> que o `flatc --java` geraria. Eles **nao sao compatveis com FlatBuffers** — nenhum byte
> FlatBuffers e produzido ou consumido hoje.

---

## 1. Topologia

```
 +-----------------------------+          TCP 127.0.0.1:<efemera>          +-----------------------+
 |  Host Java (processo filho) | <=====================================> |  Receptor Rust        |
 |  "host-java"                |   framing [len][payload][crc32]          |  "launcher-rust"      |
 +-----------------------------+                                         +-----------------------+
          ^ bind primeiro, imprime linha READY no stdout                          ^ lê a linha READY
          |                                                                      | e conecta
 +--------------------------------------------------------------------------------------------------+
 | Processo pai / Launcher: sobe o host Java, le stdout ate achar a linha READY, repassa porta+token |
 +--------------------------------------------------------------------------------------------------+
```

- **Uniao TCP, loopback apenas**: bind **explicito** em `127.0.0.1` (`InetAddress.getByName("127.0.0.1")`),
  nunca `0.0.0.0`, nunca `::`. Nao usar `InetAddress.getLoopbackAddress()` como "atalho" sem
  conferir: o resultado depende da configuracao de rede da maquina e pode resolver para `::1`
  (IPv6), e o receptor Rust conecta em IPv4. O endereco literal `127.0.0.1` e o contrato.
  Apenas **uma** conexao de cliente e aceita por sessao.
- **Porta efemera**: `port = 0` no bind, e o SO escolhe a porta livre. A porta real e lida
  depois com `ServerSocket.getLocalPort()`. Nada de porta fixa, nada de porta calculada.
- **Uma sessao por processo**: o host aceita 1 cliente, conversa, encerra. Nao ha multiplexacao,
  nao ha reconexao dentro do mesmo processo (relancar o processo e o caminho de recuperacao).

## 2. Linha de PRONTA (READY)

Depois do bind e **antes** de aceitar qualquer conexao, o host Java imprime
**exatamente uma linha** no stdout, terminada por `\n`:

```
HORIZONS-BRIDGE-READY {"port":<N>,"token":"<hex>"}
```

Regras normativas:

1. Prefixo literal `HORIZONS-BRIDGE-READY `, **com** o espaco separador. A linha inteira e
   `HORIZONS-BRIDGE-READY {"port":...` — sem espaco depois do `{`, sem espaco antes do `}`.
2. O restante da linha e **JSON em uma unica linha** (sem quebras). Chaves exatamente `port`
   (inteiro, 1..=65535) e `token` (string hex), nesta ordem.
3. `token` = **32 bytes aleatorios** gerados pelo host (CSPRNG) em **64 caracteres hex
   minusculos** (`[0-9a-f]{64}`): `new SecureRandom().nextBytes(new byte[32])` e `HexFormat.of()`
   (Java 17). O `java.util.Random`/`Math.random` **nao** serve.
4. A linha e `flush()`ada imediatamente (`System.out.flush()`).
5. **Toda** outra saida do host (logs, stack traces, mensagens do loader) vai para o **stderr**.
   O stdout carrega a linha READY e nada mais ate o processo terminar. Se outra escrita
   em stdout for inevitavel, ela deve vir **depois** e nao deve ser confundida com a linha
   READY: o leitor casa apenas a primeira ocorrencia do prefixo no inicio de uma linha.
6. O leitor (launcher/receptor) le linha a linha com limite de tamanho (recomendado 64 KiB)
   e timeout (recomendado 30 s para o boot do Minecraft). Se a linha nao aparecer, mate o
   processo e reporte erro — nao adivinhe a porta.
7. O regex de extracao, para copiar sem pensar:
   `^HORIZONS-BRIDGE-READY \{"port":([0-9]{1,5}),"token":"([0-9a-f]{64})"\}$`

## 3. Token de sessao e modelo de ameaca

- Gerado pelo **host Java** com CSPRNG do sistema, 32 bytes (256 bits), em hex.
- Entregue apenas pelo **stdout** para o processo pai (o launcher), que o repassa ao
  receptor Rust. O Rust **verifica** o token no campo `Hello.session_token`.
- O host compara com a copia guardada em memoria usando comparacao de tempo constante
  (`MessageDigest.isEqual`), nao `String.equals`.

**O que o token impede** (modelo de ameaca honesto):

- Conexao acidental: outro programa local, um cliente de teste esquecido, um port-scanner
  ingenuo ou um "hello world" de socket batendo na porta.
- Colisao de "primera conexao vencedora": um processo local que varra portas efemeras e
  conecte primeiro **nao** consegue passar do `Hello` — e derrubado e o host pode continuar
  aceitando o proximo cliente (ou encerrar, conforme configuracao).
- Vazamento de porta em logs de ferramentas: sem o token, a porta sozinha e inutil.

**O que o token NAO impede** (limites claros):

- **Nao e uma fronteira de seguranca contra um atacante local com o mesmo usuario.** Qualquer
  processo do mesmo usuario pode: ler o stdout do host se herdar/duplicar handles, ler
  `/proc/<pid>` (Linux) ou inspecionar a memoria do processo; interceptar por `ptrace`; ou
  simplesmente substituir o proprio host Java. Em Windows, ferramentas com elevacao ou
  depuradores fazem o mesmo.
- Nao ha TLS, nao ha assinatura, nao ha autenticacao mutua criptografica. O loopback assume
  **a mesma maquina e a mesma conta de usuario**.
- Nao ha protecao contra processo do mesmo usuario que **escute** o socket (so contra quem
  **conecta** sem o token).

Conclusao: o token e um **handshake de pareamento** (defesa contra erro/ruido/corrida),
nao um mecanismo de autorizacao. Se algum dia a ponte precisar atravessar fronteira de
usuario/maquina, isso exige um desenho diferente (socket de dominio, pipe nomeado com ACL,
ou TLS com pino de certificado) — **fora do escopo** e nao coberto por este documento.

## 4. Enquadramento (framing)

Cada mensagem (imediatamente depois `framing` os bytes do `Envelope` FlatBuffers) viaja como:

```
 +---------------------------+-------------------------------+---------------------------+
 | u32 LE  payload_len        | payload_len bytes (payload)   | u32 LE  crc32(payload)    |
 +---------------------------+-------------------------------+---------------------------+
   4 bytes  (exclui isto)        payload_len bytes             4 bytes (exclui isto)
```

Regras normativas:

| Regra | Valor |
|---|---|
| Endianness do `payload_len` | **LITTLE-ENDIAN** (`0x0000_0004` + payload `ABCD` -> bytes `04 00 00 00 41 42 43 44 ...`) |
| Endianness do `crc32` | **LITTLE-ENDIAN** |
| `payload_len` inclui o prefixo? | **NAO** |
| `payload_len` inclui o CRC? | **NAO** |
| `payload_len` 0 e valido? | **Sim** no enquadramento (nenhum payload). O `Envelope` precisa de `body`, entao o host trata como mensagem invalida (`ProtocolError.MalformedFrame` / `MalformedFrame`), mas o **decoder de frame nao** reclama |
| `payload_len` maximo | `4 * 1024 * 1024` = **4 194 304** bytes (`MAX_PAYLOAD`). Acima disso -> frame invalido, **fecha o socket**, e o erro nao e recuperavel |
| `crc32` cobre o que? | Exatamente os `payload_len` bytes do payload (nada do prefixo, nada do proprio CRC) |
| Overhead fixo | **8 bytes** por frame (4 do prefixo + 4 do CRC). **Nao** hard-codar 12: o valor 12 circulou em anotacoes antigas e esta **errado**; o custo total e `8 + payload_len` |

> O `.fbs` (linha 12) descreve o layout como `[uint32 LE tamanho do payload][payload][uint32 LE checksum CRC32]`.
> Este documento fixa a semantica que o texto do `.fbs` deixa implicita: **o tamanho nao inclui
> nem o prefixo nem o CRC**, e o CRC cobre **somente** o payload. O `.fbs` tambem diz que o CRC e
> "CRC32"; a secao 4.1 fecha qual variante (ISO-HDLC / zlib), porque existem varias ("CRC-32",
> "CRC-32/MPEG-2", "CRC-32C") e elas **nao** sao interoperaveis.

### 4.0 Ordem na realizacao do frame (pseudo-codigo)

```
encode(payload):
    assert len(payload) <= 4_194_304          # rejeitar acima disso
    crc = crc32_iso_hdlc(payload)             # java.util.zip.CRC32 / zlib.crc32
    emit u32_le(len(payload))
    emit payload
    emit u32_le(crc)

decode(stream):
    len = read_exact_u32_le()                 # antes de qualquer alocacao
    if len > 4_194_304: erro OversizedPayload (fechar socket)
    payload = read_exact(len)                 # read_exact: loop ate completar
    crc_recv = read_exact_u32_le()
    if crc_recv != crc32_iso_hdlc(payload): erro ChecksumMismatch (fechar socket)
    return payload
```

### 4.1 CRC-32 exato

**CRC-32/ISO-HDLC** — o mesmo calculo de `java.util.zip.CRC32`, `zlib.crc32`, Python, PNG, ZIP,
Ethernet e `cksum`:

- Polinomio refletido: `0xEDB88320` (polinomio normal `0x04C11DB7`, ISO-HDLC)
- `refin = refout = true`, `init = 0xFFFFFFFF`, `xorout = 0xFFFFFFFF`
- Tabela de 256 entradas geradas a partir de `0xEDB88320`; acumulador comeca em `0xFFFFFFFF`;
  a cada byte: `crc = (crc >>> 8) ^ TAB[(crc ^ byte) & 0xFF]`; resultado final `crc ^ 0xFFFFFFFF`.

**Valor de checagem canonico** (usado no teste do lado Rust e no script Python):

```
crc32("123456789") == 0xCBF43926
```

Ambos os lados e o script de verificacao concordam com esse valor. Se divergir, o lado que
divergir esta errado, ponto.

### 4.2 Byte order — a armadilha

Java: `DataInputStream`/`DataOutputStream` sao **BIG-ENDIAN**. Usar
`DataOutputStream.writeInt()/writeLong()` e `DataInputStream.readInt()/readLong()` para
qualquer numero do protocolo (tamanho, CRC, `sequence`, `uptime_ms`, `request_id`, `tick_count`)
**quebra** o protocolo contra o Rust, que le explicitamente Little-Endian.

Regra: no host Java, **todos** os inteiros multi-byte do protocolo usam
`ByteBuffer` com `ByteOrder.LITTLE_ENDIAN` (recomendado) ou montagem manual de bytes.
`DataInputStream`/`DataOutputStream` **nao** podem ser usados para campos binarios do
protocolo; se forem usados para outra coisa, isso e bug de revisao.

O receptor Rust usa `u32::from_le_bytes` / `u32::to_le_bytes` (ou `to_le`), o que e explicito e
nao depende da endianness da maquina.

> **Prova no codigo**: `bridge/host/FrameCodec.java` monta o prefixo e o trailer com `ByteBuffer`
> `LITTLE_ENDIAN` e NAO importa `DataInputStream`/`DataOutputStream` (o `Host` usa streams apenas
> para *ler* a linha READY do launcher, que e texto — nunca para o protocolo binario).
> `bridge/tools/verify_framing.py` inclui um modelo em Python do caminho do Java (mesma sequencia
> de operacoes) e o compara byte a byte com o caminho "correto" e com `zlib.crc32`; e inclui
> tambem o modelo **big-endian errado**, provando que o teste **detecta** a divergencia.
> Ver secao 9 (bytes) e secao 10 (saida da verificacao).

## 5. Handshake

```
 Cliente (Rust)                                     Host (Java)
   |  connect 127.0.0.1:port                            |
   |--------------------------------------------------->| accept()
   |                                                    |
   |  Envelope{ Hello{ version, "launcher-rust",        |
   |            token, mc_version, loader } }          |
   |===================================================>| valida versao major, token
   |                                                    |
   |  Envelope{ HelloAck{ ok=true, version } }          |
   |<===================================================| (ok=false -> fecha socket)
   |                                                    |
   |   ... mensagens normais (secao 6) ...              |
```

1. Host `bind` -> imprime READY -> `accept()` com timeout de `accept_timeout_ms` (padrao 30 000 ms).
2. Cliente conecta, envia `Hello` como **primeiro** frame. Nenhum outro tipo e aceito antes.
3. Host valida, nesta ordem:
   - Frame legivel (secao 4) e payload decodificavel — se nao, fecha.
   - `Hello.version.major == 1` (major diferente = incompativel). Se falhar, responde
     `HelloAck{ok=false, reject_reason="major"}` e **fecha imediatamente**.
   - `session_token` igual ao gerado (comparacao de tempo constante). Se falhar, responde
     `HelloAck{ok=false, reject_reason="token"}` e **fecha**. O host nao loga o token recebido
     (evita vazar segredo em log).
   - Sucesso: responde `HelloAck{ok=true, version}`, transita para conversa normal.
4. Se o cliente nao enviar `Hello` em `handshake_timeout_ms` (padrao 5 000 ms), o host fecha.
5. Depois do handshake, ambos enviam `Heartbeat` a cada `heartbeat_interval_ms` (padrao 1 000 ms),
   independentemente de haver trafego (a mensagem e barata). Ver secao 6.

## 6. Times, heartbeat e liveness

| Parametro | Padrao | Observacao |
|---|---|---|
| `accept_timeout_ms` | 30 000 | espera pelo cliente apos READY |
| `handshake_timeout_ms` | 5 000 | do `accept` ate receber `Hello` |
| `request_timeout_ms` | **5 000** | timeout padrao de **um pedido** (`.fbs`: "timeout padrao 5000 ms; apos timeout, o pedido e considerado morto") |
| `heartbeat_interval_ms` | 1 000 | ambos os lados enviam `Heartbeat` neste intervalo |
| `heartbeat_timeout_ms` | 5 000 | sem `Heartbeat` do outro lado nesse intervalo -> lado **unresponsive** |
| `shutdown_grace_ms` | 3 000 | do fechamento do socket ao `TerminateProcess`/`SIGKILL` |
| `read_timeout_ms` | 5 000 | `Socket.setSoTimeout` no lado Java; no Rust, `set_read_timeout` |
| `write_timeout_ms` | 5 000 | estourou -> socket declarado morto e fechado (nao ha buffer infinito) |

> Nao definir `write_timeout` maior que `heartbeat_timeout_ms`: a fila de escrita travada e
> indistinguivel de um peer morto a partir do ponto de vista de liveness. Sem esse timeout,
> uma escrita bloqueante no thread de jogo pode congelar o proprio Minecraft.

Liveness:

- Se o Rust nao recebe `Heartbeat` do host dentro de `heartbeat_timeout_ms`, marca o host como
  **unresponsive** e **nao envia novos pedidos** (o `.fbs` diz exatamente isso: "marca o host
  como unresponsive e nao envia novos pedidos").
- Simetricamente, se o host Java nao recebe `Heartbeat` do Rust dentro de
  `heartbeat_timeout_ms`, ele transita para `Stopping`, **atualiza `StateChanged`,
  encerra o socket** e encerra o processo. Nao tenta "seguir sozinho": sem launcher nao ha
  ninguem para falar.
- `Heartbeat.tick_count` e o detector de travao do thread principal: se `tick_count` para de
  crescer mas `Heartbeat`s continuam chegando, o host esta vivo mas o jogo travado; se nem os
  `Heartbeat`s chegam, o host esta morto ou o socket caiu.
- `Heartbeat` e a **unica** mensagem garantida a continuar fluindo durante um travamento do
  thread de jogo: ele e enviado por um thread de I/O dedicado, nao pelo thread do jogo.

Correlacao de pedidos:

- Todo pedido carrega `request_id:uint64` (`.fbs`). O receptor **ecoa** o `request_id` na
  resposta ou no `ProtocolError`. Ids sao monotonos por lado (o valor nao precisa ser global).
- `request_id = 0` e reservado para respostas sem pedido (eventos assincronos nunca o usam;
  `GameEvent` nao carrega `request_id`).
- `Command`, `InputCommand`, `ChatMessage` sao os pedidos do `.fbs`. Timeout -> o pedido e
  descartado e o launcher recebe erro local; o host **pode** ainda emitir `CommandResult` tardio,
  que e **ignorado** pelo correlacionador do launcher.
- Arquitetura particao dos assuntos: o **receiver Rust** nao interpreta `Command`; apenas
  entrega ao launcher. O host Java **nao** interpreta `ChatMessage` como texto de chat do jogo
  ainda; e stub (ver README do host).

## 7. Backpressure e limites de fila

Nao ha controle de fluxo no protocolo (nem TCP window, nem janela de aplicacao). O limite e por
fila + descarte explicito:

| Fila | Capacidade | Politica ao encher |
|---|---|---|
| Pedidos pendentes no host Java (`Command`/`InputCommand`/`ChatMessage` esperando o thread do jogo) | **256** mensagens | Rejeita sem bloquear: responde `ProtocolError{code=InternalError, recoverable=true, message="backpressure"}` com o `request_id`. `InputCommand` mais novo **substitui** o mais antigo da mesma `(action, player_uuid)` (input e estado, nao log) |
| Eventos de saida `GameEvent`/`WorldSnapshot` do host | **1 024** mensagens | Descarta os **mais antigos de `GameEvent`**, incrementando o contador em `GameEvent.sequence` de forma que o Rust detecte a lacuna (o `.fbs` diz "permite ao Rust detectar perda de eventos"). `WorldSnapshot` e telemetria e pode ser **coalescido** (guardar so o mais recente) |
| Escrita no socket | 1 frame por vez | O escritor e um unico thread com fila limitada (mesmo limite acima); ninguem escreve no socket a partir de dois threads |
| Leitura no socket | 1 frame por vez | Um leitor dedicado; payload maximo 4 MiB (secao 4); se o header disser > `MAX_PAYLOAD`, aborta sem alocar |

Regras:

- Antes de `return` do `accept`, o host **nao** bloqueia o thread do jogo para escrever. O
  `Heartbeat` e o caso de borda: se a fila estiver cheia, o `Heartbeat` e **prioritario**
  (pode descartar um `GameEvent` antigo para entrar).
- `pending_requests` no `Heartbeat` reflete o tamanho da fila de pedidos do host, para o Rust
  refrear a si mesmo antes que o host comece a recusar.
- Profundidade de fila > 0 e normal; profundo e sintoma de jogo travado, nao de protocolo.

## 8. Encerramento (shutdown)

Sequencia ordenada; cada lado pode iniciar:

```
 1. Quem inicia para de enfileirar e envia o ultimo frame (opcional, sem handshake de adeus).
 2. Apenas fecha o socket TCP (half-close se possivel: shutdown(SHUT_WR) e depois close).
 3. O host Java sai do read loop, faz join do thread escritor (limite shutdown_grace_ms),
    fecha ServerSocket, e imprime `HORIZONS-BRIDGE-STOPPED` no stdout (opcional; sinaliza
    ao launcher que o processo morreu limpo).
 4. O launcher espera o processo filho sair por ate shutdown_grace_ms (3 000 ms).
 5. Nao saiu? Entao encerra a forca:
    - Windows: `TerminateProcess(handle, exitCode)` (Java: `Process.destroyForcibly()`, que
      mapeia para TerminateProcess).
    - Linux/macOS: `SIGKILL` (Rust: `Child::kill()` que e SIGKILL; Java: `destroyForcibly()`).
 6. Fechar fds, liberar o mundo com seguranca (o passo 5 pode pular o "mundo salvo" — por isso
    nunca matar em estado `Running` sem antes pedir `Command{name:"world.save"}` com timeout).
```

- Encerramento **normal** do lado do jogo e por `Command{name:"world.save"}` seguido de
  `StateChanged{stopping}` e `StateChanged{stopped}` — nao e um pacote especial de "bye".
  Nao inventar novos tipos de mensagem: o `.fbs` e fixo.
- Se o socket cair sem shutdown, o host Java limpa a sessao e encerra o processo (se foi o
  launcher que morreu, nao ha ninguem para conversar).

## 9. Exemplo byte a byte de um `Heartbeat`

A representacao FlatBuffers exata do `Envelope` **ainda nao existe** (sem `flatc`). Por isso o
exemplo abaixo isola o **enquadramento** do transporte usando um payload sintetico de 10 bytes,
`HZ HB 0001` (ASCII `48 5A 20 48 42 20 30 30 30 31`). Quando o `flatc` existir, os bytes do
payload mudam, mas os 8 bytes de borda (len/CRC) continuam exatamente com o mesmo layout.

Os valores de campo que um `Heartbeat` real carregaria, ja em **Little-Endian** como o Rust le:

```
uptime_ms        = 1000  -> 8 bytes LE: E8 03 00 00 00 00 00 00
tick_count       = 400   -> 8 bytes LE: 90 01 00 00 00 00 00 00
pending_requests = 3     -> 4 bytes LE: 03 00 00 00
version          = {1,0} -> major uint16 LE 01 00; minor uint16 LE 00 00
```

> Atencao: criar o `Envelope` a mao com bytes "LSB primeiro" nao produz FlatBuffers valido
> (o formato tem vtable, alinhamento e offsets). A montagem de campo acima serve apenas para
> documentar a **ordem de bytes dos valores**. Hoje, o payload e opaco para o transporte.

Frame completo, **valores reais** gerados por `verify_framing.py` (copiados da saida, nao
inventados):

```
 payload ...... b'HZ HB 0001'  (10 bytes)
 payload_len .. 10        -> LE  0A 00 00 00
 crc32 ........ 0xDE801219 -> LE  19 12 80 DE

 frame (18 bytes, hex):
   0A 00 00 00 | 48 5A 20 48 42 20 30 30 30 31 | 19 12 80 DE
   ^ len LE      ^ payload (10)                  ^ crc32(payload) LE
```

Reproducao independente em Python (coincide com o framing do Java e do Rust):

```python
>>> import struct, zlib
>>> p = b"HZ HB 0001"
>>> struct.pack("<I", len(p)) + p + struct.pack("<I", zlib.crc32(p))
b'\n\x00\x00\x00HZ HB 0001\x19\x12\x80\xde'
```

Interpretacao do lado Rust (`framing.rs`), com os valores do exemplo:

```rust
let len = u32::from_le_bytes([0x0A, 0x00, 0x00, 0x00]);   // 10
let crc = u32::from_le_bytes([0x19, 0x12, 0x80, 0xDE]);   // 0xDE801219
assert_eq!(len, 10);
assert_eq!(crc32(b"HZ HB 0001"), 0xDE801219);
```

Se o lado Java tivesse usado `DataOutputStream.writeInt()` (big-endian), o frame sairia como
`00 00 00 0A ... DE 80 12 19` — **o teste reprova esses bytes** (ver secao 10, item 5).

### 9.1 Seek/leitura em fluxo

Os dois lados tratam o socket como um fluxo de bytes, **nao** como pacotes:

- Leitura: `read_exact(4)` -> `payload_len` LE -> `read_exact(payload_len)` -> `read_exact(4)`
  (CRC). O `read_exact` pode voltar em pedacos; nunca assumir que um `read` devolve um frame
  inteiro. A leitura **nao aloca** o buffer do payload antes de validar `payload_len`, para um
  header malicioso nao provocar alocacao de gigabytes.
- Escrita: um unico `write_all` dos `8 + payload_len` bytes (ou escritas pelas partes, com a
  mesma thread), seguido de `flush`. Sem `TCP_NODELAY` obrigatorio; mensagens sao maiores que
  um codigo de 1 byte.
- Nao existe "delimitador de frame" nos bytes: o unico jeito de saber o tamanho e o prefixo.
  Portanto um byte perdido desalinha o fluxo -> o CRC falha -> **fecha o socket**. Nao tentar
  "ressincronizar" procurando um propago de bytes.

## 10. Verificacao hoje (Python) — o que realmente foi provado

Quatro scripts em `bridge/tools/` para o protocolo, mais um de sanidade de formatos,
**todos executados nesta sessao com codigo de saida 0**. Python 3.12.14, `zlib` 1.3.2. Rodar:

```powershell
$py = "C:\Users\marci\.dsh\dsh-runtimes\dsh-primary-runtime\dependencies\python\python.exe"
& $py bridge\tools\verify_framing.py
& $py bridge\tools\verify_rust_tables.py
& $py bridge\tools\verify_java_sources.py
& $py bridge\tools\verify_handshake_simulation.py
& $py bridge\tools\verify_printf_formats.py
```

| Script | Checagens | Resultado |
|---|---|---|
| `verify_framing.py` | 78 | 78 passaram, 0 falharam |
| `verify_rust_tables.py` | 65 | 65 passaram, 0 falharam |
| `verify_java_sources.py` | 79 | 79 passaram, 0 falharam |
| `verify_handshake_simulation.py` | 32 | 32 passaram, 0 falharam |
| `verify_printf_formats.py` | 9 | 9 passaram, 0 falharam |
| **total** | **263** | **263 passaram, 0 falharam** |

`Cargo.toml` tambem foi validado como TOML via `tomllib` (parser stdlib do Python 3.11+).

### 10.1 `verify_framing.py` — enquadramento e CRC

1. `zlib.crc32(b"123456789") == 0xCBF43926` — conferencia do CRC padrao (e o mesmo valor na
   tabela `0xEDB88320` reimplementada).
2. Amostras conhecidas da tabela: `TAB[0]=0x00000000`, `TAB[1]=0x77073096`,
   `TAB[2]=0xEE0E612C`, `TAB[255]=0x2D02EF8D`.
3. Cross-check da tabela Rust vs `zlib.crc32` em **1 000 buffers aleatorios** (0..16 KiB):
   **0 divergencias**. Casos deterministicos: `""` -> `0x00000000`, `"\x00"` -> `0xD202EF8D`,
   `"\xff"` -> `0xFF000000`, `"a"` -> `0xE8B7BE43`, `"abc"` -> `0x352441C2`.
4. Ida-e-volta dos frames: vazio, 1 byte, 3 bytes, 4 KiB, **4 MiB** (`MAX_PAYLOAD`),
   4 MiB pseudo-aleatorio. Frame maximo: **4 194 312 bytes** = 4 194 304 + 8.
5. Rejeicoes: encode 4 MiB+1, decode 4 MiB+1, decode `len=0xFFFFFFFF`, truncado em 7 pontos, bit
   flip no payload, bit flip no trailer; stream de 3 frames (incluindo vazio) em sequencia.
6. **Byte order**: o modelo do caminho Java (`ByteBuffer` LE) produz **exatamente** os bytes
   corretos; o modelo do caminho errado (`DataOutputStream`, BE) **diverge**
   (`0A 00 00 00 ...` vs `00 00 00 0A ...`), e um decodificador BE leria `payload_len=0x0A000000`
   em vez de `10`. Ou seja: o teste **detecta** o bug.
7. **Cast `(int)` do CRC**: para CRC com bit 31 setado (`0xFF000000`, `0x80000000`, `0xFFFFFFFF`),
   `(int)` vira negativo mas os **bytes** voltam a ser iguais ao valor sem sinal. Confirmado.

### 10.2 `verify_rust_tables.py` — inspecao estatica de `receiver/src/framing.rs`

- Extrai o polinomio por regex: `0xEDB88320` (confere).
- Confere a estrutura do `const fn build_crc32_table` (256 x 8 bits, condicao no bit 0,
  shift-xor, preenchimento por indice) e o laco de `crc32()` (init `0xFFFFFFFF`,
  `(crc >> 8) ^ TAB[(crc ^ byte) & 0xFF]`, xorout final).
- **Reproduz o algoritmo do arquivo** em Python e compara com `zlib.crc32` em 1 000 buffers:
  0 divergencias. Contrafactual: com o polinomio **nao refletido** `0x04C11DB7` (erro classico),
  o valor de checagem sai `0xFC4F2BE9` — nao `0xCBF43926` — provando que o teste pega a troca.
- Confere endianness **no codigo sem comentarios**: usa `to_le_bytes`/`from_le_bytes` (7
  ocorrencias) e **nao** usa `_ne_bytes`/`_be_bytes`.
- Confere que a checagem de `MAX_PAYLOAD` vem **antes** do `vec![...]` no `read_frame`.
- Confere presenca do teste `crc32(b"123456789") == 0xCBF4_3926`.

### 10.3 `verify_java_sources.py` — revisao estatica do host Java

- `FrameCodec` **nao** importa nem usa `DataInputStream`/`DataOutputStream`, nem
  `writeInt`/`readInt` de Data stream.
- Usa `ByteOrder.LITTLE_ENDIAN` em buffer alocado com `.order(...)`, `putInt(len)`,
  `putInt((int) crc.getValue())`.
- Decoder monta manualmente com `& 0xFF` e shifts 8/16/24; CRC com `& 0xFFL` (sem sinal);
  valida `len < 0 || len > MAX_PAYLOAD` **antes** de `new byte[len]`.
- `readFully` faz loop (nao confia em um unico `read`).
- Token: `SecureRandom`, 32 bytes, `HexFormat` (64 hex); **sem** `java.util.Random`/`Math.random`;
  comparacao com `MessageDigest.isEqual`.
- Bind literal `127.0.0.1` (nenhuma ocorrencia de `0.0.0.0`), porta `0` no bind e
  `getLocalPort()`; timeouts 5000 ms; heartbeat 1000/5000 definidos.
- A linha READY montada pelo Java casa com o regex do contrato (porta e token extraidos).
- O byte-hex esperado no autoteste Java (`FrameCodec.main`) e igual ao calculado por `zlib`
  (`0A 00 00 00 48 5A 20 48 42 20 30 30 30 31 19 12 80 DE`).
- Reproducao em Python da montagem manual do decoder, incluindo o **wrap de `int` 32 bits**:
  `0xFFFFFFFF` e `0x80000000` viram negativos e sao recusados; `0x00400000` (4 MiB) e aceito.
- O escape/unescape provisorio do Java e do Rust usam os mesmos tokens (`%25`, `%7C`) e o mesmo
  separador (`|`, com `split("\\|", -1)` no Java).

### 10.4 `verify_handshake_simulation.py` — handshake Java <-> Rust simulado

- Os 4 cruzamentos de framing (`java_enc`/`rust_enc` x `java_dec`/`rust_dec`) produzem **bytes
  identicos** e ida-e-volta correta em 7 payloads.
- Cenario feliz: Rust monta `Hello` -> Java decodifica, token e versao conferem -> Java responde
  `HelloAck{ok=true}` -> Rust decodifica e aceita.
- Cenario de recusa: `HelloAck{ok=false, motivo="token"}` -> Rust decodifica e **recusaria**.
- Formato provisorio: Java e Rust produzem o **mesmo texto** em 4 casos (incluindo `role="r|x"` e
  token com `%`, testando o escape).
- Bordas: token errado, `major=2`, CRC corrompido (recusado pelos dois lados), stream
  `Hello`+`HelloAck` lido em sequencia, e o token extraido da linha READY == token do `Hello`.

### 10.5 `verify_printf_formats.py` — sanidade de `printf`/`format!`

Sem compilador, descasar a quantidade de especificadores (`%s`, `%d`, `{}`) e a de argumentos e o
erro mais bobo e mais provavel. O script conta diretivas por chamada e confere com os argumentos:

- **Java**: 12 chamadas de `printf`/`String.format` analisadas, **0 problemas**. (`%n` e `%%`
  nao consomem argumento e sao ignorados — este era um falso positivo do proprio verificador na
  primeira versao, corrigido.)
- **Rust**: 102 macros de formato (`format!`, `write!`, `println!`, `eprintln!`, `panic!`,
  `assert*!`) analisadas, **0 problemas**.
- Constantes do contrato conferidas entre as linguagens: `MAX_PAYLOAD` 4 MiB, overhead 8 bytes,
  versao 1.0, timeout 5000 ms, papéis `host-java`/`launcher-rust`.

### 10.6 O que estes scripts NAO provam

- **Estes scripts nao provam compilacao.** `javac`/`cargo` existem agora e o build real e o
  teste de fumaca (`bridge/tools/smoke_java_rust.py`) cobrem isso separadamente; os scripts
  sao **modelos** das implementacoes, e uma divergencia entre modelo e codigo real nao seria
  detectada automaticamente (por isso os dois ultimos scripts fazem analise **do fonte**).
- **Sockets reais**: o teste de fumaca abre socket real, bind/accept em `127.0.0.1`, handshake
  e `Heartbeat` bidirecional. Ainda nao cobre congestao/backpressure, `TerminateProcess` no
  meio de um frame, nem todos os testes negativos do checklist.
- FlatBuffers nao esta em lugar nenhum: o payload e opaco para os scripts; o formato real
  hoje e o provisorio de texto (secao 0).

Ver secao 0.

## 11. Checklist de integracao

- [ ] Instalar `flatc` e gerar `--java`/`--rust`; substituir `ProtocolStubs.java` e `proto.rs`.
- [x] `javac -d out *.java` no `bridge/host` (e `jar --create --file horizons-host.jar -C out .`).
- [x] `cargo build` e `cargo test` em `bridge/receiver` (o teste do CRC deve passar: `0xCBF43926`).
- [x] Teste de fumaca: subir o host, ler a linha READY, conectar com o receptor Rust
      (payload real), verificar `Hello`/`HelloAck` e `Heartbeat` bidirecional.
- [x] Injetar `Hello` com token errado -> `HelloAck{ok=false}` e fechamento (teste negativo).
- [ ] Injetar frame com CRC errado -> `MalformedFrame` e fechamento.
- [ ] Injetar `payload_len = MAX_PAYLOAD + 1` -> rejeicao sem alocar 4 GiB.
- [x] Teste de derrubada do host (mata o processo Java) -> receptor sai com codigo 0 (EOF).
- [ ] Confirmar deteccao de `heartbeat_timeout_ms` pelo lado Java.
- [ ] Teste de worlds: `Command{name:"world.load"}` com `args_json` real.
- [ ] Rodar tudo com `127.0.0.1` e confirmar que `netstat` nao mostra bind em `0.0.0.0`.
