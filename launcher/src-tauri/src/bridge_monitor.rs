//! Monitor da ponte Java <-> Rust (transporte TCP + framing).
//!
//! ## Fonte do contrato
//!
//! Derivado de `docs/contracts/bridge_transport.md` (secao 4 — Enquadramento)
//! e dos comentarios de cabecalho de `docs/contracts/bridge_protocol.fbs`.
//! O documento de transporte passou a existir durante o desenvolvimento; onde
//! havia divergencia entre a suposicao inicial e o documento, **o documento
//! venceu**.
//!
//! ```text
//! +---------------------------+-------------------------------+---------------------------+
//! | u32 LE  payload_len        | payload_len bytes (payload)   | u32 LE  crc32(payload)    |
//! +---------------------------+-------------------------------+---------------------------+
//! ```
//!
//! Regras normativas confirmadas (secao 4):
//! * Endianness de `payload_len` e `crc32`: **LITTLE-ENDIAN**.
//! * `payload_len` NAO inclui o prefixo nem o CRC; o CRC cobre SO o payload.
//! * `payload_len == 0` e **valido no enquadramento** (o decoder de frame nao
//!   reclama; quem rejeita e o `Envelope`, porque `body` e obrigatorio).
//! * `payload_len` maximo `4 * 1024 * 1024` (4 194 304). Acima disso: frame
//!   invalido e erro NAO recuperavel (fechar o socket).
//! * Overhead fixo **8 bytes** por frame (nao 12 — anotacoes antigas erravam).
//! * CRC-32/ISO-HDLC (`0xEDB88320`, init/xorout `0xFFFFFFFF`), identico a
//!   `java.util.zip.CRC32` e `zlib.crc32`. Check: `crc32("123456789") ==
//!   0xCBF43926`.
//!
//! ## O que este modulo FAZ
//!
//! * Conecta ao loopback na porta descoberta no stdout do host Java
//!   (`HORIZONS-BRIDGE-READY {"port":N,"token":"..."}`).
//! * Le frames completos com `std::net::TcpStream` + `read_exact`, checando o
//!   tamanho ANTES de alocar o `Vec`.
//! * Valida o CRC32 e expoe um `BridgeStatus`.
//!
//! ## O que este modulo NAO FAZ (TODO explicito)
//!
//! * **Nao decodifica FlatBuffers.** O schema `bridge_protocol.fbs` requer
//!   `flatc` para gerar codigo Rust, e `flatc` nao esta instalado neste
//!   ambiente. Nao ha nenhuma chamada a `flatbuffers`, nenhum acesso a
//!   vtable/offset e nenhuma interpretacao do campo `body:MessageBody`.
//!   O payload e transportado como `Vec<u8>` e o ponto de plug e marcado com
//!   `TODO(flatc)` em `read_frame`.
//! * Nao implementa o handshake `Hello`/`HelloAck` (secao 5 do transporte).
//!   A sequencia esta descrita em `BridgeSession::handshake_todo`.

use std::io::{Read, Write};
use std::net::{Ipv4Addr, SocketAddr, SocketAddrV4, TcpStream};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::Arc;
use std::time::Duration;

use serde::{Deserialize, Serialize};

/// Tamanho maximo de payload (`MAX_PAYLOAD` do contrato): 4 MiB.
pub const MAX_PAYLOAD_BYTES: u32 = 4 * 1024 * 1024;

/// Tamanho do prefixo de comprimento (uint32 LE).
pub const LENGTH_PREFIX_BYTES: usize = 4;

/// Tamanho do checksum de cauda (uint32 LE).
pub const CHECKSUM_BYTES: usize = 4;

/// Overhead total de um frame: prefixo + checksum = 8 bytes (contrato sec. 4).
pub const FRAME_OVERHEAD_BYTES: usize = LENGTH_PREFIX_BYTES + CHECKSUM_BYTES;

/// Timeout de conexao TCP. (O contrato fixa `accept_timeout_ms` de 30 s no
/// lado do host; do lado cliente usamos algo curto porque o host ja anunciou
/// READY antes de aceitar.)
pub const CONNECT_TIMEOUT: Duration = Duration::from_secs(3);

/// `read_timeout_ms` do contrato (secao 6) — 5 000 ms no lado Rust.
pub const READ_TIMEOUT: Duration = Duration::from_millis(5_000);

/// `write_timeout_ms` do contrato (secao 6) — 5 000 ms.
pub const WRITE_TIMEOUT: Duration = Duration::from_millis(5_000);

/// Intervalo entre tentativas de reconexao.
pub const RECONNECT_DELAY: Duration = Duration::from_secs(2);

// ---------------------------------------------------------------------------
// CRC32 (IEEE)
// ---------------------------------------------------------------------------

/// Tabela CRC32 gerada uma vez (`std::sync::OnceLock`, Rust 1.70+).
fn crc_table() -> &'static [u32; 256] {
    static TABLE: std::sync::OnceLock<[u32; 256]> = std::sync::OnceLock::new();
    TABLE.get_or_init(|| {
        let mut table = [0u32; 256];
        let mut i = 0usize;
        while i < 256 {
            let mut crc = i as u32;
            let mut bit = 0;
            while bit < 8 {
                if crc & 1 != 0 {
                    crc = (crc >> 1) ^ 0xEDB8_8320;
                } else {
                    crc >>= 1;
                }
                bit += 1;
            }
            table[i] = crc;
            i += 1;
        }
        table
    })
}

/// CRC32 (IEEE 802.3), equivalente a `java.util.zip.CRC32`.
pub fn crc32_ieee(data: &[u8]) -> u32 {
    let table = crc_table();
    let mut crc: u32 = 0xFFFF_FFFF;
    for byte in data {
        let idx = ((crc ^ (*byte as u32)) & 0xFF) as usize;
        crc = (crc >> 8) ^ table[idx];
    }
    crc ^ 0xFFFF_FFFF
}

// ---------------------------------------------------------------------------
// Erros
// ---------------------------------------------------------------------------

#[derive(Debug, Clone)]
pub enum BridgeError {
    /// Endereco invalido ou porta 0.
    InvalidAddress { port: u16 },
    /// Falha ao conectar no loopback.
    Connect { port: u16, message: String },
    /// Falha de I/O lendo/escrevendo um frame.
    Io(String),
    /// Payload maior que `MAX_PAYLOAD_BYTES`.
    PayloadTooLarge { declared: u32, max: u32 },
    /// CRC32 nao confere.
    ChecksumMismatch { expected: u32, found: u32 },
    /// Socket fechado de forma limpa antes de um frame completo.
    ConnectionClosed,
    /// O host nao enviou `HORIZONS-BRIDGE-READY` no prazo.
    ReadyLineTimeout,
}

impl std::fmt::Display for BridgeError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        match self {
            BridgeError::InvalidAddress { port } => {
                write!(f, "endereco da ponte invalido (porta {})", port)
            }
            BridgeError::Connect { port, message } => {
                write!(f, "nao foi possivel conectar a ponte em 127.0.0.1:{}: {}", port, message)
            }
            BridgeError::Io(m) => write!(f, "erro de I/O na ponte: {}", m),
            BridgeError::PayloadTooLarge { declared, max } => write!(
                f,
                "frame declarou {} bytes, acima do maximo de {}",
                declared, max
            ),
            BridgeError::ChecksumMismatch { expected, found } => write!(
                f,
                "CRC32 do frame nao confere (esperado {:08x}, recebido {:08x})",
                expected, found
            ),
            BridgeError::ConnectionClosed => write!(f, "conexao da ponte fechada"),
            BridgeError::ReadyLineTimeout => write!(
                f,
                "host Java nao enviou a linha HORIZONS-BRIDGE-READY a tempo"
            ),
        }
    }
}

impl std::error::Error for BridgeError {}

// ---------------------------------------------------------------------------
// Frame
// ---------------------------------------------------------------------------

/// Um frame ja validado (tamanho + CRC32).
#[derive(Debug, Clone)]
pub struct Frame {
    /// Payload FlatBuffers cru (Envelope). NAO decodificado aqui.
    pub payload: Vec<u8>,
    /// CRC32 declarado pelo emissor.
    pub declared_crc: u32,
}

impl Frame {
    /// Tamanho do frame inteiro em bytes (prefixo + payload + checksum).
    pub fn wire_len(&self) -> usize {
        FRAME_OVERHEAD_BYTES + self.payload.len()
    }

    /// `true` se o payload esta vazio. O enquadramento aceita; a camada de
    /// mensagens (FlatBuffers) e que rejeita, porque `Envelope.body` e
    /// obrigatorio.
    pub fn is_empty_payload(&self) -> bool {
        self.payload.is_empty()
    }

    /// Serializa o frame de volta para envio (UI completa o CRC32).
    pub fn encode(payload: &[u8]) -> Vec<u8> {
        let crc = crc32_ieee(payload);
        let mut out = Vec::with_capacity(FRAME_OVERHEAD_BYTES + payload.len());
        out.extend_from_slice(&(payload.len() as u32).to_le_bytes());
        out.extend_from_slice(payload);
        out.extend_from_slice(&crc.to_le_bytes());
        out
    }
}

/// Opcoes do monitor.
#[derive(Debug, Clone)]
pub struct BridgeOptions {
    /// Validar CRC32. Deixe `true` (contrato); `false` so para diagnostico.
    pub verify_crc32: bool,
}

impl Default for BridgeOptions {
    fn default() -> Self {
        BridgeOptions {
            verify_crc32: true,
        }
    }
}

/// Le exatamente um frame de `reader`.
///
/// Passos (contrato, secao 4.0): 4 bytes LE de tamanho -> payload -> 4 bytes LE
/// de CRC32. O tamanho e checado **antes** de alocar o `Vec`.
///
/// `payload_len == 0` e ACEITO aqui (o enquadramento permite); quem rejeita um
/// `Envelope` vazio e a camada de decodificacao FlatBuffers, que nao existe
/// ainda. Ver `Frame::is_empty_payload`.
pub fn read_frame<R: Read>(reader: &mut R, options: &BridgeOptions) -> Result<Frame, BridgeError> {
    let mut len_buf = [0u8; LENGTH_PREFIX_BYTES];
    match reader.read_exact(&mut len_buf) {
        Ok(()) => {}
        Err(e) if e.kind() == std::io::ErrorKind::UnexpectedEof => {
            return Err(BridgeError::ConnectionClosed)
        }
        Err(e) => return Err(BridgeError::Io(e.to_string())),
    }
    let declared_len = u32::from_le_bytes(len_buf);

    // Checagem ANTES de alocar (contrato: "if len > 4 MiB: erro
    // OversizedPayload"). Nao ha limite inferior: 0 e valido.
    if declared_len > MAX_PAYLOAD_BYTES {
        return Err(BridgeError::PayloadTooLarge {
            declared: declared_len,
            max: MAX_PAYLOAD_BYTES,
        });
    }

    let mut payload = vec![0u8; declared_len as usize];
    reader
        .read_exact(&mut payload)
        .map_err(|e| BridgeError::Io(e.to_string()))?;

    let mut crc_buf = [0u8; CHECKSUM_BYTES];
    reader
        .read_exact(&mut crc_buf)
        .map_err(|e| BridgeError::Io(e.to_string()))?;
    let declared_crc = u32::from_le_bytes(crc_buf);

    if options.verify_crc32 {
        let actual = crc32_ieee(&payload);
        if actual != declared_crc {
            return Err(BridgeError::ChecksumMismatch {
                expected: declared_crc,
                found: actual,
            });
        }
    }

    // TODO(flatc): aqui entra a decodificacao.
    //   let envelope = horizons_bridge::root_as_envelope(&flatbuffers::root::<Envelope>(&payload)?)?;
    //   match envelope.body_type() { MessageBody::Heartbeat => ... }
    // Enquanto o `flatc --rust` nao gera `horizons_bridge`, este modulo so
    // entrega o payload cru. NAO ha decodificacao falsa aqui.

    Ok(Frame {
        payload,
        declared_crc,
    })
}

/// Escreve um frame completo em `writer`.
///
/// Payload vazio e permitido pelo enquadramento (contrato sec. 4); um
/// `Envelope` vazio continua sendo invalido na camada de mensagens.
pub fn write_frame<W: Write>(writer: &mut W, payload: &[u8]) -> Result<(), BridgeError> {
    if payload.len() > MAX_PAYLOAD_BYTES as usize {
        return Err(BridgeError::PayloadTooLarge {
            declared: payload.len() as u32,
            max: MAX_PAYLOAD_BYTES,
        });
    }
    writer
        .write_all(&Frame::encode(payload))
        .map_err(|e| BridgeError::Io(e.to_string()))?;
    writer.flush().map_err(|e| BridgeError::Io(e.to_string()))
}

// ---------------------------------------------------------------------------
// Estado exposto a UI
// ---------------------------------------------------------------------------

/// Estado da conexao com a ponte.
#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct BridgeStatus {
    /// Conectado e recebendo frames.
    pub connected: bool,
    /// Porta do loopback (descoberta na linha HORIZONS-BRIDGE-READY).
    pub port: Option<u16>,
    /// Frames recebidos com sucesso.
    pub frames_received: u64,
    /// Frames rejeitados (CRC, tamanho, I/O).
    pub frames_rejected: u64,
    /// Ultimo erro legivel.
    pub last_error: Option<String>,
    /// Instante (ms epoch) da ultima mensagem recebida.
    pub last_frame_at_ms: Option<u64>,
    /// Estado do host Java reportado pela ponte.
    pub host_state: HostState,
    /// Mensagem explicativa para a UI (ex.: "aguardando flatc").
    pub detail: String,
}

impl BridgeStatus {
    pub fn disconnected() -> Self {
        BridgeStatus {
            connected: false,
            port: None,
            frames_received: 0,
            frames_rejected: 0,
            last_error: None,
            last_frame_at_ms: None,
            host_state: HostState::Unknown,
            detail: "Ponte desconectada. Inicie o host Java.".to_string(),
        }
    }

    /// Enviado quando o launcher descobre a porta mas a decodificacao
    /// FlatBuffers ainda nao esta disponivel.
    pub fn waiting_for_flatbuffers(port: u16) -> Self {
        BridgeStatus {
            connected: false,
            port: Some(port),
            frames_received: 0,
            frames_rejected: 0,
            last_error: None,
            last_frame_at_ms: None,
            host_state: HostState::Unknown,
            detail: format!(
                "Porta {} descoberta. Decodificacao FlatBuffers pendente (flatc nao gerado).",
                port
            ),
        }
    }
}

/// `HostState` do `bridge_protocol.fbs` (enum `HostState : byte`).
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum HostState {
    /// Ainda recebendo nenhuma informacao (sem decodificacao).
    Unknown,
    Starting,
    LoadingWorld,
    Running,
    Paused,
    Stopping,
    Crashed,
    Stopped,
}

// ---------------------------------------------------------------------------
// Conexao
// ---------------------------------------------------------------------------

/// Abre a conexao TCP com a ponte no loopback.
///
/// Recusa porta 0 e nao aceita enderecos remotos: o contrato diz *loopback
/// apenas*. Como o endereco e construido aqui, nunca apontamos para fora.
pub fn connect(port: u16) -> Result<TcpStream, BridgeError> {
    if port == 0 {
        return Err(BridgeError::InvalidAddress { port });
    }
    let addr = SocketAddr::V4(SocketAddrV4::new(Ipv4Addr::LOCALHOST, port));
    let stream = TcpStream::connect_timeout(&addr, CONNECT_TIMEOUT)
        .map_err(|e| BridgeError::Connect {
            port,
            message: e.to_string(),
        })?;
    // Timeouts do contrato (secao 6): read/write de 5 000 ms.
    let _ = stream.set_read_timeout(Some(READ_TIMEOUT));
    let _ = stream.set_write_timeout(Some(WRITE_TIMEOUT));
    let _ = stream.set_nodelay(true);
    Ok(stream)
}

/// Estatisticas acumuladas por uma sessao de monitoramento.
#[derive(Debug, Clone, Copy, Default)]
pub struct MonitorStats {
    pub frames_received: u64,
    pub frames_rejected: u64,
}

/// Sessao de monitoramento (esqueleto). NAO e iniciada automaticamente.
///
/// A ideia de uso futuro:
/// ```ignore
/// let stop = Arc::new(AtomicBool::new(false));
/// let stream = bridge_monitor::connect(port)?;
/// let handle = bridge_monitor::spawn_monitor(stream, &state_ref, stop.clone());
/// ```
pub struct BridgeSession {
    pub stream: TcpStream,
    pub stop_signal: Arc<AtomicBool>,
}

impl BridgeSession {
    /// Cria a sessao a partir de uma porta descoberta.
    pub fn open(port: u16) -> Result<Self, BridgeError> {
        Ok(BridgeSession {
            stream: connect(port)?,
            stop_signal: Arc::new(AtomicBool::new(false)),
        })
    }

    /// Le exatamente um frame (bloqueante ate `READ_TIMEOUT`).
    pub fn next_frame(&mut self, options: &BridgeOptions) -> Result<Frame, BridgeError> {
        read_frame(&mut self.stream, options)
    }

    /// Pede o encerramento do loop (a thread checa entre frames).
    pub fn stop(&self) {
        self.stop_signal.store(true, Ordering::SeqCst);
    }

    /// TODO(flatc): implementar quando o codigo gerado por `flatc` existir.
    ///
    /// Sequencia exigida pelo contrato (`bridge_transport.md`, secao 5 e
    /// `bridge_protocol.fbs`):
    ///   1. O launcher envia `Envelope { version: {1,0}, body: Hello { role:
    ///      "launcher-rust", session_token, ... } }` como PRIMEIRO frame.
    ///   2. Recebe `HelloAck`. Se `ok == false`, fecha o socket imediatamente
    ///      (`reject_reason` = "major" ou "token").
    ///   3. Verifica `ProtocolVersion.major == 1`; major diferente e recusada.
    ///   4. Depois do handshake: `Heartbeat` a cada 1 000 ms nos DOIS sentidos.
    ///      Sem `Heartbeat` em `heartbeat_timeout_ms` (5 000 ms), marca o host
    ///      como unresponsive e nao envia novos pedidos.
    ///   5. Trata `StateChanged`, `GameEvent`, `CommandResult` e
    ///      `ProtocolError`; `Heartbeat.tick_count` para de crescer enquanto os
    ///      heartbeats continuam => thread do jogo travado.
    pub fn handshake_todo(&self) -> &'static str {
        "HANDSHAKE E DECODIFICACAO FLATBUFFERS PENDENTES (requer `flatc`). O transporte \
         (TCP loopback + framing + CRC32 ISO-HDLC) esta implementado conforme \
         docs/contracts/bridge_transport.md; o payload e entregue cru."
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::io::Cursor;

    #[test]
    fn crc32_known_vectors() {
        // Vetor canonico do contrato (secao 4.1).
        assert_eq!(crc32_ieee(b"123456789"), 0xCBF4_3926);
        assert_eq!(crc32_ieee(b""), 0x0000_0000);
        assert_eq!(crc32_ieee(b"abc"), 0x3524_41C2);
        // Exemplo real do contrato (secao 5.2): payload do frame Heartbeat.
        assert_eq!(crc32_ieee(b"HZ HB 0001"), 0xDE80_1219);
    }

    #[test]
    fn matches_contract_example_bytes() {
        // Frame de 18 bytes documentado em bridge_transport.md sec. 5.2.
        let payload = b"HZ HB 0001";
        let encoded = Frame::encode(payload);
        assert_eq!(encoded.len(), 18);
        // payload_len = 10 em LE
        assert_eq!(&encoded[0..4], &[0x0A, 0x00, 0x00, 0x00]);
        // crc32 = 0xDE801219 em LE
        assert_eq!(&encoded[14..18], &[0x19, 0x12, 0x80, 0xDE]);
    }

    #[test]
    fn roundtrip_frame() {
        let payload = b"payload-de-teste".to_vec();
        let bytes = Frame::encode(&payload);
        assert_eq!(bytes.len(), FRAME_OVERHEAD_BYTES + payload.len());
        let mut cursor = Cursor::new(bytes);
        let frame = read_frame(&mut cursor, &BridgeOptions::default()).expect("frame");
        assert_eq!(frame.payload, payload);
        assert_eq!(frame.wire_len(), FRAME_OVERHEAD_BYTES + payload.len());
        assert!(!frame.is_empty_payload());
    }

    #[test]
    fn empty_payload_is_accepted_by_framing() {
        // Contrato sec. 4: payload_len 0 e VALIDO no enquadramento.
        let bytes = Frame::encode(&[]);
        assert_eq!(bytes.len(), FRAME_OVERHEAD_BYTES);
        let mut cursor = Cursor::new(bytes);
        let frame = read_frame(&mut cursor, &BridgeOptions::default()).expect("frame vazio");
        assert!(frame.is_empty_payload());
        assert_eq!(frame.wire_len(), 8);
    }

    #[test]
    fn rejects_bad_crc() {
        let mut bytes = Frame::encode(b"conteudo");
        let last = bytes.len() - 1;
        bytes[last] ^= 0xFF;
        let mut cursor = Cursor::new(bytes);
        let err = read_frame(&mut cursor, &BridgeOptions::default()).expect_err("crc");
        assert!(matches!(err, BridgeError::ChecksumMismatch { .. }));
    }

    #[test]
    fn rejects_oversized() {
        let bytes = (MAX_PAYLOAD_BYTES + 1).to_le_bytes().to_vec();
        let mut cursor = Cursor::new(bytes);
        let err = read_frame(&mut cursor, &BridgeOptions::default()).expect_err("tamanho");
        assert!(matches!(err, BridgeError::PayloadTooLarge { .. }));
    }

    #[test]
    fn accepts_max_payload_boundary() {
        // `MAX_PAYLOAD` exato deve ser aceito (contrato sec. 10.1 item 5).
        let mut bytes = MAX_PAYLOAD_BYTES.to_le_bytes().to_vec();
        bytes.resize(bytes.len() + MAX_PAYLOAD_BYTES as usize + CHECKSUM_BYTES, 0);
        let mut cursor = Cursor::new(bytes);
        // CRC de MAX_PAYLOAD zeros: calculado aqui com a mesma funcao.
        let crc = crc32_ieee(&vec![0u8; MAX_PAYLOAD_BYTES as usize]);
        let len = cursor.get_ref().len();
        cursor.get_mut()[len - 4..].copy_from_slice(&crc.to_le_bytes());
        let frame = read_frame(&mut cursor, &BridgeOptions::default()).expect("4 MiB");
        assert_eq!(frame.payload.len(), MAX_PAYLOAD_BYTES as usize);
        assert_eq!(frame.wire_len(), MAX_PAYLOAD_BYTES as usize + 8);
    }

    #[test]
    fn rejects_truncated_stream() {
        let mut cursor = Cursor::new(Vec::new());
        assert!(matches!(
            read_frame(&mut cursor, &BridgeOptions::default()),
            Err(BridgeError::ConnectionClosed)
        ));
        // Prefixo presente mas payload faltando.
        let mut cursor = Cursor::new(vec![0x04, 0x00, 0x00, 0x00, b'a', b'b']);
        assert!(matches!(
            read_frame(&mut cursor, &BridgeOptions::default()),
            Err(BridgeError::Io(_))
        ));
    }
}
