//! bridge/receiver/src/proto.rs
//!
//! Espelho **estrutural** das mensagens de `docs/contracts/bridge_protocol.fbs`.
//!
//! IMPORTANTE — leia antes de usar:
//!   * Estes tipos NAO sao FlatBuffers. Nao ha vtables, offsets, nem `flatbuffers::Table`.
//!   * Nao existe (ainda) codificacao/decodificacao binaria destes tipos. `Hello` e
//!     `HelloAck` sao escritos/lidos por uma codificacao *provisoria* de texto (ver
//!     `main.rs`), apenas para o esqueleto de handshake ter o que transportar.
//!   * Quando o `flatc` existir, rode:
//!         flatc --rust docs/contracts/bridge_protocol.fbs
//!     e substitua este arquivo pelos tipos gerados (namespace `horizons.bridge`).
//!     Os nomes de campo aqui seguem o `.fbs` deliberadamente, para a troca ser mecanica.
//!
//! Notas de mapeamento (Rust <- .fbs):
//!   string          -> String
//!   uint64          -> u64
//!   uint32          -> u32
//!   uint16          -> u16
//!   short (i16)     -> i16
//!   byte (i8)       -> i8
//!   bool            -> bool
//!   float           -> f32
//!   table (filho)   -> struct OU Option<Box<...>> (campos opcionais; `required` -> direto)
//!   union           -> enum MessageBody

// ---------------------------------------------------------------------------
// Versao e handshake
// ---------------------------------------------------------------------------

/// `table ProtocolVersion` — default { major: 1, minor: 0 }.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct ProtocolVersion {
    pub major: u16,
    pub minor: u16,
}

impl Default for ProtocolVersion {
    fn default() -> Self {
        ProtocolVersion { major: 1, minor: 0 }
    }
}

/// Versao que este receptor implementa. O host Java deve ter o mesmo `major`.
pub const LOCAL_PROTOCOL_VERSION: ProtocolVersion = ProtocolVersion { major: 1, minor: 0 };

/// `table Hello` — primeira mensagem em ambos os sentidos.
#[derive(Debug, Clone, PartialEq)]
pub struct Hello {
    /// Campo opcional no `.fbs`; `None` = ausente.
    pub version: Option<ProtocolVersion>,
    /// `required`: nunca `None`.
    pub role: String,
    /// `required`: token de 64 caracteres hex, emitido pelo host Java.
    pub session_token: String,
    pub minecraft_version: Option<String>,
    pub loader: Option<String>,
}

/// `table HelloAck` — se `ok == false`, o receptor DEVE fechar o socket.
#[derive(Debug, Clone, PartialEq)]
pub struct HelloAck {
    pub ok: bool, // default false no .fbs
    pub version: Option<ProtocolVersion>,
    pub reject_reason: Option<String>,
}

// ---------------------------------------------------------------------------
// Ciclo de vida do host
// ---------------------------------------------------------------------------

/// `enum HostState : byte`
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum HostState {
    Starting,
    /// Carregando classes do Minecraft. Nenhum pedido de jogo e valido ainda.
    LoadingWorld,
    Running,
    Paused,
    Stopping,
    Crashed,
    Stopped,
}

impl HostState {
    /// Valor numerico do enum no `.fbs`.
    pub fn to_fbs(self) -> i8 {
        match self {
            HostState::Starting => 0,
            HostState::LoadingWorld => 1,
            HostState::Running => 2,
            HostState::Paused => 3,
            HostState::Stopping => 4,
            HostState::Crashed => 5,
            HostState::Stopped => 6,
        }
    }
}

/// `table StateChanged`
#[derive(Debug, Clone, PartialEq)]
pub struct StateChanged {
    pub state: HostState,
    /// Progresso [0,1] durante LoadingWorld.
    pub progress: f32,
    pub detail: Option<String>,
}

/// `table Heartbeat`
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Heartbeat {
    /// Milissegundos desde o inicio do host Java.
    pub uptime_ms: u64,
    /// Ticks de jogo processados.
    pub tick_count: u64,
    /// Profundidade da fila de pedidos pendentes no lado Java.
    pub pending_requests: u32,
}

// ---------------------------------------------------------------------------
// Estado do mundo
// ---------------------------------------------------------------------------

/// `table Vec3`
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct Vec3 {
    pub x: f32,
    pub y: f32,
    pub z: f32,
}

/// `table Transform`
#[derive(Debug, Clone, PartialEq)]
pub struct Transform {
    pub position: Option<Vec3>,
    /// Graus.
    pub yaw: f32,
    pub pitch: f32,
    /// Ex.: "minecraft:overworld".
    pub dimension: Option<String>,
}

/// `enum ConnectionStatus : byte`
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum ConnectionStatus {
    Disconnected,
    Connecting,
    Connected,
    Play,
}

/// `table PlayerInfo`
#[derive(Debug, Clone, PartialEq)]
pub struct PlayerInfo {
    pub name: String, // required
    pub uuid: Option<String>,
    pub health: f32,
    pub held_item: Option<String>,
    pub connection: ConnectionStatus,
}

/// `table WorldSnapshot` — telemetria periodica, NAO e a fonte de verdade do jogo.
#[derive(Debug, Clone, PartialEq)]
pub struct WorldSnapshot {
    pub sequence: u64,
    pub game_time: u64,
    pub player: Option<Box<PlayerInfo>>,
    pub transform: Option<Box<Transform>>,
    pub loaded_chunk_count: u32,
    pub entity_count: u32,
    pub tps: f32,
}

// ---------------------------------------------------------------------------
// Entrada do usuario (Rust -> Java)
// ---------------------------------------------------------------------------

/// `table InputCommand`
#[derive(Debug, Clone, PartialEq)]
pub struct InputCommand {
    pub request_id: u64,
    pub player_uuid: Option<String>,
    pub action: String, // required
    pub pressed: bool,
    /// [0,1] para eixos analogicos e scroll.
    pub magnitude: f32,
}

/// `table ChatMessage`
#[derive(Debug, Clone, PartialEq)]
pub struct ChatMessage {
    pub request_id: u64,
    pub player_uuid: Option<String>,
    pub text: String, // required
}

// ---------------------------------------------------------------------------
// Comandos de alto nivel
// ---------------------------------------------------------------------------

/// `table Command`
#[derive(Debug, Clone, PartialEq)]
pub struct Command {
    pub request_id: u64,
    pub name: String, // required
    /// Argumentos em JSON. Mantido como string para nao acoplar o protocolo binario.
    pub args_json: Option<String>,
}

/// `table CommandResult`
#[derive(Debug, Clone, PartialEq)]
pub struct CommandResult {
    pub request_id: u64,
    pub success: bool,
    pub result_json: Option<String>,
    pub error_code: Option<String>,
    pub error_message: Option<String>,
}

// ---------------------------------------------------------------------------
// Eventos de jogo
// ---------------------------------------------------------------------------

/// `table GameEvent` — assincrono, nao carrega `request_id`.
#[derive(Debug, Clone, PartialEq)]
pub struct GameEvent {
    /// Monotonico por sessao; lacunas indicam perda de eventos.
    pub sequence: u64,
    pub event_type: String, // required
    pub payload_json: Option<String>,
}

// ---------------------------------------------------------------------------
// Erros
// ---------------------------------------------------------------------------

/// `enum ErrorCode : short`
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum ErrorCode {
    None,
    ProtocolVersionMismatch,
    InvalidSessionToken,
    MalformedFrame,
    RequestTimeout,
    HostNotReady,
    UnknownCommand,
    InternalError,
}

impl ErrorCode {
    /// Valor numerico do enum no `.fbs` (short = i16).
    pub fn to_fbs(self) -> i16 {
        match self {
            ErrorCode::None => 0,
            ErrorCode::ProtocolVersionMismatch => 1,
            ErrorCode::InvalidSessionToken => 2,
            ErrorCode::MalformedFrame => 3,
            ErrorCode::RequestTimeout => 4,
            ErrorCode::HostNotReady => 5,
            ErrorCode::UnknownCommand => 6,
            ErrorCode::InternalError => 7,
        }
    }
}

/// `table ProtocolError`
#[derive(Debug, Clone, PartialEq)]
pub struct ProtocolError {
    pub request_id: u64,
    pub code: ErrorCode,
    pub message: Option<String>,
    /// `true` = o receptor pode continuar; senao fecha o socket.
    pub recoverable: bool,
}

// ---------------------------------------------------------------------------
// Envelope (union MessageBody)
// ---------------------------------------------------------------------------

/// `union MessageBody` — exatamente um destes campos deve estar preenchido.
///
/// Ordem dos tipos no `.fbs` importa para o discriminante da union gerada pelo `flatc`;
/// aqui a ordem declarada segue o `.fbs` (Hello=1, HelloAck=2, ...).
#[derive(Debug, Clone, PartialEq)]
pub enum MessageBody {
    Hello(Hello),
    HelloAck(HelloAck),
    StateChanged(StateChanged),
    Heartbeat(Heartbeat),
    WorldSnapshot(WorldSnapshot),
    InputCommand(InputCommand),
    ChatMessage(ChatMessage),
    Command(Command),
    CommandResult(CommandResult),
    GameEvent(GameEvent),
    ProtocolError(ProtocolError),
}

impl MessageBody {
    /// Nome do tipo no `.fbs` (util para log e para a codificacao provisoria de texto).
    pub fn type_name(&self) -> &'static str {
        match self {
            MessageBody::Hello(_) => "Hello",
            MessageBody::HelloAck(_) => "HelloAck",
            MessageBody::StateChanged(_) => "StateChanged",
            MessageBody::Heartbeat(_) => "Heartbeat",
            MessageBody::WorldSnapshot(_) => "WorldSnapshot",
            MessageBody::InputCommand(_) => "InputCommand",
            MessageBody::ChatMessage(_) => "ChatMessage",
            MessageBody::Command(_) => "Command",
            MessageBody::CommandResult(_) => "CommandResult",
            MessageBody::GameEvent(_) => "GameEvent",
            MessageBody::ProtocolError(_) => "ProtocolError",
        }
    }
}

/// `table Envelope` — raiz (`root_type Envelope`, `file_identifier "HRZN"`).
#[derive(Debug, Clone, PartialEq)]
pub struct Envelope {
    pub version: Option<ProtocolVersion>,
    /// `required` no `.fbs`. Modelado como `MessageBody` direto: o "ausente" e o erro
    /// `BridgeError::MissingBody` levantado pelo decoder, nao um `Option`.
    pub body: MessageBody,
}

// ---------------------------------------------------------------------------
// Codificacao PROVISORIA (texto) — so para o esqueleto de handshake
// ---------------------------------------------------------------------------

/// Codifica um `Hello` numa linha de texto provisoria.
///
/// FORMATO PROVISORIO (NAO E FLATBUFFERS, nao e estavel, sera descartado):
///     H|<major>.<minor>|<role>|<session_token>|<minecraft_version>|<loader>
/// Campos textuais usam escape percent (`%XX`) para nao colidir com `|`.
///
/// TODO(flatc): REMOVER esta funcao. Substituir por `flatbuffers::root::<Envelope>()`
/// sobre `read_frame()` e `flatbuffers::FlatBufferBuilder` em `write_frame()`.
// ---------------------------------------------------------------------------
// Formato PROVISORIO de texto para mensagens pos-handshake (ENVELOPE)
// ---------------------------------------------------------------------------
//
// NAO E FLATBUFFERS e NAO E ESTAVEL. Ainda NAO ha codificacao binaria; este formato
// existe apenas para o laco de mensagens do receptor ter o que transportar/logar.
// O host Java (`HorizonsHost.runReadLoop`) hoje trata o payload como opaco; quando o
// host passar a emitir estas mensagens, os dois lados DEVEM usar exatamente estas regras.
//
// Linha unica, campos separados por `|`:
//     E|<TYPE>|<v1>|<campo>|<campo>|...
//     TYPE = nome do `MessageBody` no `.fbs` (StateChanged, Heartbeat, WorldSnapshot,
//            GameEvent, ChatMessage, InputCommand, Command, CommandResult,
//            ProtocolError, Hello, HelloAck)
//     v1   = "<major>.<minor>" da `ProtocolVersion`
//
// Regras por tipo de campo:
//   - inteiros (u64/u32/i16/i8): decimal;
//   - bool: `1`/`0`;
//   - float: sempre 8 digitos hexadecimais maiusculos com a representacao IEEE-754
//     (`u32::to_bits` em hex) — evita perda de precisao e ambiguidade de `NaN`/`inf`;
//   - string: sempre entre aspas duplas, com `\` e `"` escapados por `\` e `%XX`
//     para bytes de controle (ex.: `"r\"x"`, `""` para `None`/ausente);
//   - tabela aninhada opcional (ex.: PlayerInfo/Transform): string entre aspas com o
//     prefixo `P|` (PlayerInfo) ou `T|` (Transform) seguido da mesma codificacao de
//     campos; `""` quando ausente.
//
// `Envelope` com `body` obrigatorio: uma linha `E|...` sempre tem um body. `None` em
// campos opcionais de string vira `""` (indistinguivel de `Some("")` neste formato
// provisorio; aceitavel ate o `flatc`).

/// Codifica um `Envelope` (qualquer `MessageBody`) numa linha de texto provisoria.
pub fn encode_envelope_provisional(env: &Envelope) -> Vec<u8> {
    let v = env.version.unwrap_or_default();
    let mut partes: Vec<String> = Vec::with_capacity(16);
    partes.push("E".to_string());
    partes.push(body_type_name(&env.body).to_string());
    partes.push(format!("{}.{}", v.major, v.minor));
    encode_body_fields(&env.body, &mut partes);
    partes.join("|").into_bytes()
}

/// Decodifica a linha provisoria produzida por `encode_envelope_provisional`.
/// Retorna `MalformedMessage` se o texto/versao/tipo/campos nao casarem.
pub fn decode_envelope_provisional(payload: &[u8]) -> crate::error::BridgeResult<Envelope> {
    use crate::error::BridgeError;

    let texto = std::str::from_utf8(payload)
        .map_err(|e| BridgeError::MalformedMessage(format!("Envelope nao e UTF-8: {}", e)))?;
    let campos = parse_pipe_fields(texto)
        .map_err(|e| BridgeError::MalformedMessage(format!("Envelope provisorio: {}", e)))?;
    if campos.len() < 3 {
        return Err(BridgeError::MalformedMessage(format!(
            "Envelope provisorio com {} campos, esperava ao menos 3",
            campos.len()
        )));
    }
    if campos[0].trim() != "E" {
        return Err(BridgeError::MalformedMessage(format!(
            "Envelope provisorio: tag inesperada {:?} (esperava \"E\")",
            campos[0]
        )));
    }
    let versao = parse_version(&campos[2])
        .map_err(|e| BridgeError::MalformedMessage(format!("Envelope.version: {}", e)))?;
    let body = decode_body_fields(&campos[1], &campos[3..])
        .map_err(|e| BridgeError::MalformedMessage(format!("Envelope.body: {}", e)))?;
    Ok(Envelope { version: Some(versao), body })
}

fn body_type_name(body: &MessageBody) -> &'static str {
    body.type_name()
}

fn encode_body_fields(body: &MessageBody, out: &mut Vec<String>) {
    match body {
        MessageBody::Hello(h) => encode_hello_fields(h, out),
        MessageBody::HelloAck(a) => encode_hello_ack_fields(a, out),
        MessageBody::StateChanged(s) => {
            out.push(host_state_name(s.state).to_string());
            out.push(f32_hex(s.progress));
            out.push(quoted_opt(s.detail.as_deref()));
        }
        MessageBody::Heartbeat(h) => {
            out.push(h.uptime_ms.to_string());
            out.push(h.tick_count.to_string());
            out.push(h.pending_requests.to_string());
        }
        MessageBody::WorldSnapshot(w) => {
            out.push(w.sequence.to_string());
            out.push(w.game_time.to_string());
            out.push(match &w.player {
                Some(p) => quoted_opt(Some(&encode_player_info(p))),
                None => "\"\"".to_string(),
            });
            out.push(match &w.transform {
                Some(t) => quoted_opt(Some(&encode_transform(t))),
                None => "\"\"".to_string(),
            });
            out.push(w.loaded_chunk_count.to_string());
            out.push(w.entity_count.to_string());
            out.push(f32_hex(w.tps));
        }
        MessageBody::InputCommand(i) => {
            out.push(i.request_id.to_string());
            out.push(quoted_opt(i.player_uuid.as_deref()));
            out.push(quoted(&i.action));
            out.push(bool_txt(i.pressed));
            out.push(f32_hex(i.magnitude));
        }
        MessageBody::ChatMessage(c) => {
            out.push(c.request_id.to_string());
            out.push(quoted_opt(c.player_uuid.as_deref()));
            out.push(quoted(&c.text));
        }
        MessageBody::Command(c) => {
            out.push(c.request_id.to_string());
            out.push(quoted(&c.name));
            out.push(quoted_opt(c.args_json.as_deref()));
        }
        MessageBody::CommandResult(r) => {
            out.push(r.request_id.to_string());
            out.push(bool_txt(r.success));
            out.push(quoted_opt(r.result_json.as_deref()));
            out.push(quoted_opt(r.error_code.as_deref()));
            out.push(quoted_opt(r.error_message.as_deref()));
        }
        MessageBody::GameEvent(e) => {
            out.push(e.sequence.to_string());
            out.push(quoted(&e.event_type));
            out.push(quoted_opt(e.payload_json.as_deref()));
        }
        MessageBody::ProtocolError(e) => {
            out.push(e.request_id.to_string());
            out.push(error_code_name(e.code).to_string());
            out.push(quoted_opt(e.message.as_deref()));
            out.push(bool_txt(e.recoverable));
        }
    }
}

fn decode_body_fields(tipo: &str, campos: &[String]) -> crate::error::BridgeResult<MessageBody> {
    use crate::error::BridgeError;

    let esperado = |nome: &str, n: usize| -> BridgeError {
        BridgeError::MalformedMessage(format!(
            "{} provisorio com {} campos, esperava {}",
            nome,
            campos.len(),
            n
        ))
    };

    match tipo {
        "Hello" => {
            if campos.len() != 5 {
                return Err(esperado("Hello", 5));
            }
            let version = parse_version(&campos[0]).map_err(BridgeError::MalformedMessage)?;
            Ok(MessageBody::Hello(Hello {
                version: Some(version),
                role: unquote(&campos[1]).map_err(BridgeError::MalformedMessage)?,
                session_token: unquote(&campos[2]).map_err(BridgeError::MalformedMessage)?,
                minecraft_version: Some(unquote(&campos[3]).map_err(BridgeError::MalformedMessage)?),
                loader: Some(unquote(&campos[4]).map_err(BridgeError::MalformedMessage)?),
            }))
        }
        "HelloAck" => {
            if campos.len() != 3 {
                return Err(esperado("HelloAck", 3));
            }
            let ok = parse_bool(&campos[0]).map_err(BridgeError::MalformedMessage)?;
            let version = parse_version(&campos[1]).map_err(BridgeError::MalformedMessage)?;
            let reject_reason = unquote(&campos[2]).map_err(BridgeError::MalformedMessage)?;
            Ok(MessageBody::HelloAck(HelloAck {
                ok,
                version: Some(version),
                reject_reason: Some(reject_reason),
            }))
        }
        "StateChanged" => {
            if campos.len() != 3 {
                return Err(esperado("StateChanged", 3));
            }
            Ok(MessageBody::StateChanged(StateChanged {
                state: parse_host_state(&campos[0]).map_err(BridgeError::MalformedMessage)?,
                progress: parse_f32_hex(&campos[1]).map_err(BridgeError::MalformedMessage)?,
                detail: opt_string(unquote(&campos[2]).map_err(BridgeError::MalformedMessage)?),
            }))
        }
        "Heartbeat" => {
            if campos.len() != 3 {
                return Err(esperado("Heartbeat", 3));
            }
            Ok(MessageBody::Heartbeat(Heartbeat {
                uptime_ms: parse_u64(&campos[0]).map_err(BridgeError::MalformedMessage)?,
                tick_count: parse_u64(&campos[1]).map_err(BridgeError::MalformedMessage)?,
                pending_requests: parse_u32(&campos[2]).map_err(BridgeError::MalformedMessage)?,
            }))
        }
        "WorldSnapshot" => {
            if campos.len() != 7 {
                return Err(esperado("WorldSnapshot", 7));
            }
            let player_txt = unquote(&campos[2]).map_err(BridgeError::MalformedMessage)?;
            let transform_txt = unquote(&campos[3]).map_err(BridgeError::MalformedMessage)?;
            let player = if player_txt.is_empty() {
                None
            } else {
                Some(Box::new(decode_player_info(&player_txt)?))
            };
            let transform = if transform_txt.is_empty() {
                None
            } else {
                Some(Box::new(decode_transform(&transform_txt)?))
            };
            Ok(MessageBody::WorldSnapshot(WorldSnapshot {
                sequence: parse_u64(&campos[0]).map_err(BridgeError::MalformedMessage)?,
                game_time: parse_u64(&campos[1]).map_err(BridgeError::MalformedMessage)?,
                player,
                transform,
                loaded_chunk_count: parse_u32(&campos[4]).map_err(BridgeError::MalformedMessage)?,
                entity_count: parse_u32(&campos[5]).map_err(BridgeError::MalformedMessage)?,
                tps: parse_f32_hex(&campos[6]).map_err(BridgeError::MalformedMessage)?,
            }))
        }
        "InputCommand" => {
            if campos.len() != 5 {
                return Err(esperado("InputCommand", 5));
            }
            Ok(MessageBody::InputCommand(InputCommand {
                request_id: parse_u64(&campos[0]).map_err(BridgeError::MalformedMessage)?,
                player_uuid: opt_string(unquote(&campos[1]).map_err(BridgeError::MalformedMessage)?),
                action: unquote(&campos[2]).map_err(BridgeError::MalformedMessage)?,
                pressed: parse_bool(&campos[3]).map_err(BridgeError::MalformedMessage)?,
                magnitude: parse_f32_hex(&campos[4]).map_err(BridgeError::MalformedMessage)?,
            }))
        }
        "ChatMessage" => {
            if campos.len() != 3 {
                return Err(esperado("ChatMessage", 3));
            }
            Ok(MessageBody::ChatMessage(ChatMessage {
                request_id: parse_u64(&campos[0]).map_err(BridgeError::MalformedMessage)?,
                player_uuid: opt_string(unquote(&campos[1]).map_err(BridgeError::MalformedMessage)?),
                text: unquote(&campos[2]).map_err(BridgeError::MalformedMessage)?,
            }))
        }
        "Command" => {
            if campos.len() != 3 {
                return Err(esperado("Command", 3));
            }
            Ok(MessageBody::Command(Command {
                request_id: parse_u64(&campos[0]).map_err(BridgeError::MalformedMessage)?,
                name: unquote(&campos[1]).map_err(BridgeError::MalformedMessage)?,
                args_json: opt_string(unquote(&campos[2]).map_err(BridgeError::MalformedMessage)?),
            }))
        }
        "CommandResult" => {
            if campos.len() != 5 {
                return Err(esperado("CommandResult", 5));
            }
            Ok(MessageBody::CommandResult(CommandResult {
                request_id: parse_u64(&campos[0]).map_err(BridgeError::MalformedMessage)?,
                success: parse_bool(&campos[1]).map_err(BridgeError::MalformedMessage)?,
                result_json: opt_string(unquote(&campos[2]).map_err(BridgeError::MalformedMessage)?),
                error_code: opt_string(unquote(&campos[3]).map_err(BridgeError::MalformedMessage)?),
                error_message: opt_string(unquote(&campos[4]).map_err(BridgeError::MalformedMessage)?),
            }))
        }
        "GameEvent" => {
            if campos.len() != 3 {
                return Err(esperado("GameEvent", 3));
            }
            Ok(MessageBody::GameEvent(GameEvent {
                sequence: parse_u64(&campos[0]).map_err(BridgeError::MalformedMessage)?,
                event_type: unquote(&campos[1]).map_err(BridgeError::MalformedMessage)?,
                payload_json: opt_string(unquote(&campos[2]).map_err(BridgeError::MalformedMessage)?),
            }))
        }
        "ProtocolError" => {
            if campos.len() != 4 {
                return Err(esperado("ProtocolError", 4));
            }
            Ok(MessageBody::ProtocolError(ProtocolError {
                request_id: parse_u64(&campos[0]).map_err(BridgeError::MalformedMessage)?,
                code: parse_error_code(&campos[1]).map_err(BridgeError::MalformedMessage)?,
                message: opt_string(unquote(&campos[2]).map_err(BridgeError::MalformedMessage)?),
                recoverable: parse_bool(&campos[3]).map_err(BridgeError::MalformedMessage)?,
            }))
        }
        outro => Err(BridgeError::MalformedMessage(format!(
            "message body provisorio desconhecido: {:?}",
            outro
        ))),
    }
}

fn encode_hello_fields(h: &Hello, out: &mut Vec<String>) {
    let v = h.version.unwrap_or_default();
    out.push(format!("{}.{}", v.major, v.minor));
    out.push(quoted(&h.role));
    out.push(quoted(&h.session_token));
    out.push(quoted(h.minecraft_version.as_deref().unwrap_or("")));
    out.push(quoted(h.loader.as_deref().unwrap_or("")));
}

fn encode_hello_ack_fields(a: &HelloAck, out: &mut Vec<String>) {
    let v = a.version.unwrap_or_default();
    out.push(bool_txt(a.ok));
    out.push(format!("{}.{}", v.major, v.minor));
    out.push(quoted(a.reject_reason.as_deref().unwrap_or("")));
}

/// `PlayerInfo` achatado no formato `P|name|uuid|health|held_item|connection`.
fn encode_player_info(p: &PlayerInfo) -> String {
    format!(
        "P|{}|{}|{}|{}|{}",
        quoted(&p.name),
        quoted_opt(p.uuid.as_deref()),
        f32_hex(p.health),
        quoted_opt(p.held_item.as_deref()),
        connection_status_name(p.connection)
    )
}

/// `Transform` achatado no formato `T|x,y,z|yaw|pitch|dimension` (posicao vazia = ausente).
fn encode_transform(t: &Transform) -> String {
    let pos = match t.position {
        Some(v) => format!("{},{},{}", f32_hex(v.x), f32_hex(v.y), f32_hex(v.z)),
        None => String::new(),
    };
    format!(
        "T|{}|{}|{}|{}",
        quoted(&pos),
        f32_hex(t.yaw),
        f32_hex(t.pitch),
        quoted_opt(t.dimension.as_deref())
    )
}

fn decode_player_info(txt: &str) -> crate::error::BridgeResult<PlayerInfo> {
    use crate::error::BridgeError;

    let c = parse_pipe_fields(txt).map_err(BridgeError::MalformedMessage)?;
    if c.len() != 6 || c[0] != "P" {
        return Err(BridgeError::MalformedMessage(format!(
            "PlayerInfo provisorio invalido: {:?}",
            txt
        )));
    }
    Ok(PlayerInfo {
        name: unquote(&c[1]).map_err(BridgeError::MalformedMessage)?,
        uuid: opt_string(unquote(&c[2]).map_err(BridgeError::MalformedMessage)?),
        health: parse_f32_hex(&c[3]).map_err(BridgeError::MalformedMessage)?,
        held_item: opt_string(unquote(&c[4]).map_err(BridgeError::MalformedMessage)?),
        connection: parse_connection_status(&c[5]).map_err(BridgeError::MalformedMessage)?,
    })
}

fn decode_transform(txt: &str) -> crate::error::BridgeResult<Transform> {
    use crate::error::BridgeError;

    let c = parse_pipe_fields(txt).map_err(BridgeError::MalformedMessage)?;
    if c.len() != 5 || c[0] != "T" {
        return Err(BridgeError::MalformedMessage(format!(
            "Transform provisorio invalido: {:?}",
            txt
        )));
    }
    let pos_txt = unquote(&c[1]).map_err(BridgeError::MalformedMessage)?;
    let position = if pos_txt.is_empty() {
        None
    } else {
        let mut it = pos_txt.split(',');
        let x = it.next().ok_or_else(|| BridgeError::MalformedMessage("position.x ausente".into()))?;
        let y = it.next().ok_or_else(|| BridgeError::MalformedMessage("position.y ausente".into()))?;
        let z = it.next().ok_or_else(|| BridgeError::MalformedMessage("position.z ausente".into()))?;
        if it.next().is_some() {
            return Err(BridgeError::MalformedMessage("position com campos extras".into()));
        }
        Some(Vec3 {
            x: parse_f32_hex(x).map_err(BridgeError::MalformedMessage)?,
            y: parse_f32_hex(y).map_err(BridgeError::MalformedMessage)?,
            z: parse_f32_hex(z).map_err(BridgeError::MalformedMessage)?,
        })
    };
    Ok(Transform {
        position,
        yaw: parse_f32_hex(&c[2]).map_err(BridgeError::MalformedMessage)?,
        pitch: parse_f32_hex(&c[3]).map_err(BridgeError::MalformedMessage)?,
        dimension: opt_string(unquote(&c[4]).map_err(BridgeError::MalformedMessage)?),
    })
}

// --- utilitarios de texto -------------------------------------------------

fn quoted(s: &str) -> String {
    let mut out = String::with_capacity(s.len() + 2);
    out.push('"');
    for b in s.bytes() {
        match b {
            b'\\' => out.push_str("\\\\"),
            b'"' => out.push_str("\\\""),
            0x20..=0x7E => out.push(b as char),
            outro => out.push_str(&format!("%{:02X}", outro)),
        }
    }
    out.push('"');
    out
}

fn quoted_opt(s: Option<&str>) -> String {
    quoted(s.unwrap_or(""))
}

fn unquote(s: &str) -> Result<String, String> {
    let t = s.trim();
    if t.len() < 2 || !t.starts_with('"') || !t.ends_with('"') {
        return Err(format!("string provisoria nao esta entre aspas: {:?}", t));
    }
    let inner = &t.as_bytes()[1..t.len() - 1];
    let mut out = Vec::with_capacity(inner.len());
    let mut i = 0usize;
    while i < inner.len() {
        match inner[i] {
            b'\\' => {
                if i + 1 >= inner.len() {
                    return Err("escape truncado".into());
                }
                match inner[i + 1] {
                    b'\\' => out.push(b'\\'),
                    b'"' => out.push(b'"'),
                    outro => return Err(format!("escape desconhecido: \\{}", outro as char)),
                }
                i += 2;
            }
            b'%' if i + 2 < inner.len() => {
                let hi = (inner[i + 1] as char).to_digit(16);
                let lo = (inner[i + 2] as char).to_digit(16);
                match (hi, lo) {
                    (Some(h), Some(l)) => {
                        out.push(((h << 4) | l) as u8);
                        i += 3;
                    }
                    _ => return Err("escape %XX invalido".into()),
                }
            }
            b => {
                out.push(b);
                i += 1;
            }
        }
    }
    String::from_utf8(out).map_err(|e| format!("string provisoria nao e UTF-8: {}", e))
}

fn opt_string(s: String) -> Option<String> {
    if s.is_empty() { None } else { Some(s) }
}

/// Quebra a linha nos `|` de nivel superior, respeitando `"..."` (com `\"`/`\\`).
fn parse_pipe_fields(texto: &str) -> Result<Vec<String>, String> {
    let mut campos = Vec::new();
    let mut atual = String::new();
    let mut em_aspas = false;
    let mut i = 0usize;
    let bytes = texto.as_bytes();
    while i < bytes.len() {
        let b = bytes[i];
        if em_aspas && b == b'\\' {
            if i + 1 >= bytes.len() {
                return Err("escape truncado dentro de aspas".into());
            }
            atual.push(b as char);
            atual.push(bytes[i + 1] as char);
            i += 2;
            continue;
        }
        if b == b'"' {
            em_aspas = !em_aspas;
            atual.push('"');
        } else if b == b'|' && !em_aspas {
            campos.push(atual);
            atual = String::new();
        } else {
            atual.push(b as char);
        }
        i += 1;
    }
    if em_aspas {
        return Err("aspas nao fechadas".into());
    }
    campos.push(atual);
    Ok(campos)
}

fn bool_txt(b: bool) -> String {
    if b { "1".to_string() } else { "0".to_string() }
}

fn parse_bool(s: &str) -> Result<bool, String> {
    match s.trim() {
        "1" => Ok(true),
        "0" => Ok(false),
        outro => Err(format!("bool provisorio invalido: {:?}", outro)),
    }
}

fn f32_hex(v: f32) -> String {
    format!("{:08X}", v.to_bits())
}

fn parse_f32_hex(s: &str) -> Result<f32, String> {
    u32::from_str_radix(s.trim(), 16)
        .map(f32::from_bits)
        .map_err(|_| format!("float f32 provisorio invalido: {:?}", s))
}

fn parse_u64(s: &str) -> Result<u64, String> {
    s.trim().parse::<u64>().map_err(|_| format!("u64 provisorio invalido: {:?}", s))
}

fn parse_u32(s: &str) -> Result<u32, String> {
    s.trim().parse::<u32>().map_err(|_| format!("u32 provisorio invalido: {:?}", s))
}

fn parse_version(s: &str) -> Result<ProtocolVersion, String> {
    let mut it = s.trim().split('.');
    let major = it
        .next()
        .and_then(|p| p.parse::<u16>().ok())
        .ok_or_else(|| format!("version.major invalido: {:?}", s))?;
    let minor = it
        .next()
        .and_then(|p| p.parse::<u16>().ok())
        .ok_or_else(|| format!("version.minor invalido: {:?}", s))?;
    if it.next().is_some() {
        return Err(format!("version com campos extras: {:?}", s));
    }
    Ok(ProtocolVersion { major, minor })
}

fn host_state_name(s: HostState) -> &'static str {
    match s {
        HostState::Starting => "Starting",
        HostState::LoadingWorld => "LoadingWorld",
        HostState::Running => "Running",
        HostState::Paused => "Paused",
        HostState::Stopping => "Stopping",
        HostState::Crashed => "Crashed",
        HostState::Stopped => "Stopped",
    }
}

fn parse_host_state(s: &str) -> Result<HostState, String> {
    match s.trim() {
        "Starting" => Ok(HostState::Starting),
        "LoadingWorld" => Ok(HostState::LoadingWorld),
        "Running" => Ok(HostState::Running),
        "Paused" => Ok(HostState::Paused),
        "Stopping" => Ok(HostState::Stopping),
        "Crashed" => Ok(HostState::Crashed),
        "Stopped" => Ok(HostState::Stopped),
        outro => Err(format!("HostState provisorio invalido: {:?}", outro)),
    }
}

fn connection_status_name(s: ConnectionStatus) -> &'static str {
    match s {
        ConnectionStatus::Disconnected => "Disconnected",
        ConnectionStatus::Connecting => "Connecting",
        ConnectionStatus::Connected => "Connected",
        ConnectionStatus::Play => "Play",
    }
}

fn parse_connection_status(s: &str) -> Result<ConnectionStatus, String> {
    match s.trim() {
        "Disconnected" => Ok(ConnectionStatus::Disconnected),
        "Connecting" => Ok(ConnectionStatus::Connecting),
        "Connected" => Ok(ConnectionStatus::Connected),
        "Play" => Ok(ConnectionStatus::Play),
        outro => Err(format!("ConnectionStatus provisorio invalido: {:?}", outro)),
    }
}

fn error_code_name(c: ErrorCode) -> &'static str {
    match c {
        ErrorCode::None => "None",
        ErrorCode::ProtocolVersionMismatch => "ProtocolVersionMismatch",
        ErrorCode::InvalidSessionToken => "InvalidSessionToken",
        ErrorCode::MalformedFrame => "MalformedFrame",
        ErrorCode::RequestTimeout => "RequestTimeout",
        ErrorCode::HostNotReady => "HostNotReady",
        ErrorCode::UnknownCommand => "UnknownCommand",
        ErrorCode::InternalError => "InternalError",
    }
}

fn parse_error_code(s: &str) -> Result<ErrorCode, String> {
    match s.trim() {
        "None" => Ok(ErrorCode::None),
        "ProtocolVersionMismatch" => Ok(ErrorCode::ProtocolVersionMismatch),
        "InvalidSessionToken" => Ok(ErrorCode::InvalidSessionToken),
        "MalformedFrame" => Ok(ErrorCode::MalformedFrame),
        "RequestTimeout" => Ok(ErrorCode::RequestTimeout),
        "HostNotReady" => Ok(ErrorCode::HostNotReady),
        "UnknownCommand" => Ok(ErrorCode::UnknownCommand),
        "InternalError" => Ok(ErrorCode::InternalError),
        outro => Err(format!("ErrorCode provisorio invalido: {:?}", outro)),
    }
}

pub fn encode_hello_provisional(h: &Hello) -> Vec<u8> {
    let v = h.version.unwrap_or_default();
    let linha = format!(
        "H|{}.{}|{}|{}|{}|{}",
        v.major,
        v.minor,
        escape(&h.role),
        escape(&h.session_token),
        escape(h.minecraft_version.as_deref().unwrap_or("")),
        escape(h.loader.as_deref().unwrap_or("")),
    );
    linha.into_bytes()
}

/// Decodifica o formato provisorio de `encode_hello_provisional`.
/// Retorna `MalformedMessage` se o texto nao casar com o formato.
pub fn decode_hello_provisional(payload: &[u8]) -> crate::error::BridgeResult<Hello> {
    use crate::error::BridgeError;

    let texto = std::str::from_utf8(payload)
        .map_err(|e| BridgeError::MalformedMessage(format!("Hello nao e UTF-8: {}", e)))?;
    let partes: Vec<&str> = texto.split('|').collect();
    if partes.len() != 6 {
        return Err(BridgeError::MalformedMessage(format!(
            "Hello provisorio com {} campos, esperava 6",
            partes.len()
        )));
    }
    if partes[0] != "H" {
        return Err(BridgeError::MalformedMessage(format!(
            "tag inesperada {:?} (esperava \"H\")",
            partes[0]
        )));
    }
    let versao = {
        let mut it = partes[1].split('.');
        let major = it
            .next()
            .ok_or_else(|| BridgeError::MalformedMessage("version.major ausente".into()))?
            .parse::<u16>()
            .map_err(|_| BridgeError::MalformedMessage("version.major invalido".into()))?;
        let minor = it
            .next()
            .ok_or_else(|| BridgeError::MalformedMessage("version.minor ausente".into()))?
            .parse::<u16>()
            .map_err(|_| BridgeError::MalformedMessage("version.minor invalido".into()))?;
        ProtocolVersion { major, minor }
    };
    Ok(Hello {
        version: Some(versao),
        role: unescape(partes[2]),
        session_token: unescape(partes[3]),
        minecraft_version: Some(unescape(partes[4])),
        loader: Some(unescape(partes[5])),
    })
}

/// Codifica um `HelloAck` provisoriamente:
///     A|<0|1>|<major>.<minor>|<reject_reason>
pub fn encode_hello_ack_provisional(a: &HelloAck) -> Vec<u8> {
    let v = a.version.unwrap_or_default();
    format!(
        "A|{}|{}.{}|{}",
        if a.ok { 1 } else { 0 },
        v.major,
        v.minor,
        escape(a.reject_reason.as_deref().unwrap_or(""))
    )
    .into_bytes()
}

/// Decodifica o formato provisorio do `HelloAck`.
pub fn decode_hello_ack_provisional(payload: &[u8]) -> crate::error::BridgeResult<HelloAck> {
    use crate::error::BridgeError;

    let texto = std::str::from_utf8(payload)
        .map_err(|e| BridgeError::MalformedMessage(format!("HelloAck nao e UTF-8: {}", e)))?;
    let partes: Vec<&str> = texto.split('|').collect();
    if partes.len() != 4 || partes[0] != "A" {
        return Err(BridgeError::MalformedMessage(
            "HelloAck provisorio invalido".into(),
        ));
    }
    let ok = match partes[1] {
        "1" => true,
        "0" => false,
        outro => {
            return Err(BridgeError::MalformedMessage(format!(
                "HelloAck.ok invalido: {:?}",
                outro
            )))
        }
    };
    let versao = {
        let mut it = partes[2].split('.');
        let major = it
            .next()
            .and_then(|s| s.parse::<u16>().ok())
            .ok_or_else(|| BridgeError::MalformedMessage("HelloAck.version invalida".into()))?;
        let minor = it
            .next()
            .and_then(|s| s.parse::<u16>().ok())
            .ok_or_else(|| BridgeError::MalformedMessage("HelloAck.version invalida".into()))?;
        ProtocolVersion { major, minor }
    };
    Ok(HelloAck {
        ok,
        version: Some(versao),
        reject_reason: Some(unescape(partes[3])),
    })
}

/// Escape percent (`%XX`) para os campos textuais do formato provisorio.
/// Codificamos `%` e `|` — os unicos que quebram o formato — e deixamos o resto legivel.
fn escape(s: &str) -> String {
    let mut out = String::with_capacity(s.len());
    for c in s.chars() {
        match c {
            '%' => out.push_str("%25"),
            '|' => out.push_str("%7C"),
            _ => out.push(c),
        }
    }
    out
}

/// Inverso de `escape`. `%XX` malformado fica literal (conservador: nao perde dados).
///
/// Implementacao byte a byte de proposito: `escape` gera APENAS ASCII, mas esta funcao
/// aceita texto arbitrario vindo do peer. Trabalhamos sobre `&[u8]` e validamos o resultado
/// final com `String::from_utf8_lossy`, para nunca fatiar `str` no meio de um caractere
/// UTF-8 multi-byte (isso entraria em pânico).
fn unescape(s: &str) -> String {
    let bytes = s.as_bytes();
    let mut out: Vec<u8> = Vec::with_capacity(bytes.len());
    let mut i = 0usize;
    while i < bytes.len() {
        if bytes[i] == b'%' && i + 2 < bytes.len() {
            let hi = (bytes[i + 1] as char).to_digit(16);
            let lo = (bytes[i + 2] as char).to_digit(16);
            if let (Some(hi), Some(lo)) = (hi, lo) {
                let v = ((hi << 4) | lo) as u8;
                out.push(v);
                i += 3;
                continue;
            }
        }
        out.push(bytes[i]);
        i += 1;
    }
    String::from_utf8_lossy(&out).into_owned()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn hello_provisorio_ida_e_volta() {
        let h = Hello {
            version: Some(ProtocolVersion { major: 1, minor: 0 }),
            role: "launcher-rust".to_string(),
            session_token: "a".repeat(64),
            minecraft_version: Some("1.20.1".to_string()),
            loader: Some("fabric".to_string()),
        };
        let bytes = encode_hello_provisional(&h);
        let volta = decode_hello_provisional(&bytes).expect("decode");
        assert_eq!(volta, h);
    }

    #[test]
    fn hello_provisorio_escapa_pipe_e_percento() {
        let h = Hello {
            version: Some(ProtocolVersion::default()),
            role: "r|x".to_string(),
            session_token: "ab%cd".to_string(),
            minecraft_version: None,
            loader: None,
        };
        let bytes = encode_hello_provisional(&h);
        let texto = String::from_utf8(bytes.clone()).unwrap();
        assert!(!texto[2..].contains("|r|x|"), "pipe deveria estar escapado: {}", texto);
        let volta = decode_hello_provisional(&bytes).expect("decode");
        assert_eq!(volta.role, "r|x");
        assert_eq!(volta.session_token, "ab%cd");
    }

    #[test]
    fn hello_ack_provisorio_ida_e_volta() {
        let a = HelloAck {
            ok: false,
            version: Some(ProtocolVersion { major: 1, minor: 2 }),
            reject_reason: Some("token".to_string()),
        };
        let bytes = encode_hello_ack_provisional(&a);
        let volta = decode_hello_ack_provisional(&bytes).expect("decode");
        assert_eq!(volta, a);
    }

    #[test]
    fn decode_rejeita_texto_invalido() {
        assert!(decode_hello_provisional(b"lixo").is_err());
        assert!(decode_hello_provisional(b"H|a.b|r|t|m|l").is_err()); // versao invalida
        assert!(decode_hello_provisional(&[0xFFu8, 0xFE]).is_err()); // nao-UTF8
    }

    #[test]
    fn enums_numericos_batem_com_o_fbs() {
        assert_eq!(HostState::Starting.to_fbs(), 0);
        assert_eq!(HostState::Running.to_fbs(), 2);
        assert_eq!(HostState::Stopped.to_fbs(), 6);
        assert_eq!(ErrorCode::None.to_fbs(), 0);
        assert_eq!(ErrorCode::InvalidSessionToken.to_fbs(), 2);
        assert_eq!(ErrorCode::InternalError.to_fbs(), 7);
    }
}
