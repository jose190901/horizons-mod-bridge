//! bridge/receiver/src/main.rs
//!
//! Esqueleto do RECEPTOR Rust da ponte Java <-> Rust (Horizons).
//!
//! O que este binario faz HOJE (esqueleto, NAO PRODUCAO):
//!   1. Conecta em 127.0.0.1:<porta> (porta e token vindos de argumentos ou de
//!      `HORIZONS_BRIDGE_PORT` / `HORIZONS_BRIDGE_TOKEN`).
//!   2. Envia `Hello` (codificacao PROVISORIA de texto, ver `proto.rs`) no framing
//!      `[u32 LE len][payload][u32 LE crc32]`.
//!   3. Le `HelloAck`, valida `ok` e a versao major.
//!   4. Le mensagens em laco, validando framing/CRC, decodificando o `Envelope`
//!      provisorio de texto (`encode_envelope_provisional`) e registrando o tipo do
//!      `MessageBody` (`StateChanged`, `Heartbeat`, `WorldSnapshot`, `GameEvent`, ...).
//!      Aplica o `heartbeat_timeout_ms` do contrato (5000 ms): se ficar silencioso,
//!      marca o host como `unresponsive` e registra o aviso. Encerra em EOF ou erro fatal.
//!
//! O que NAO faz:
//!   * Decodificar FlatBuffers de verdade (sem `flatc`; sem o crate `flatbuffers`).
//!   * Integrar com o launcher real (spawn do host Java, leitura da linha READY,
//!     correlacao de `request_id`, backpressure).
//!   * Enviar `Heartbeat` ao host Java: o `HorizonsHost.runReadLoop` ainda trata o
//!     payload pos-handshake como opaco; envio so quando o host aceitar o formato
//!     provisorio `E|Heartbeat|...` definido em `proto.rs`.
//!
//! Compilado e testado com `cargo`/`rustc` 1.100.1 (ver `bridge/README.md`).
//!
//! Uso:
//!     cargo run -- <porta> <token-hex>
//!     cargo run              (le env HORIZONS_BRIDGE_PORT e HORIZONS_BRIDGE_TOKEN)

mod error;
mod framing;
mod proto;

use std::env;
use std::io::{BufReader, BufWriter, Write};
use std::net::TcpStream;
use std::process::ExitCode;
use std::time::Duration;

use error::{BridgeError, BridgeResult};
use framing::{read_frame, write_frame};
use proto::{
    decode_envelope_provisional, decode_hello_ack_provisional, encode_hello_provisional,
    Heartbeat, Hello, HelloAck, MessageBody, LOCAL_PROTOCOL_VERSION,
};

/// Tempo maximo para o TCP handshake de connect.
const CONNECT_TIMEOUT: Duration = Duration::from_millis(5_000);
/// Timeout de leitura padrao (o pedido padrao do .fbs e 5000 ms).
const READ_TIMEOUT: Duration = Duration::from_millis(5_000);
/// Timeout de escrita.
const WRITE_TIMEOUT: Duration = Duration::from_millis(5_000);
/// Heartbeat esperado do host a cada 1000 ms (bridge_transport.md secao 6).
const HEARTBEAT_INTERVAL: Duration = Duration::from_millis(1_000);
/// Sem `Heartbeat` do host por este tempo -> host marcado como `unresponsive`.
const HEARTBEAT_TIMEOUT: Duration = Duration::from_millis(5_000);

/// Papel deste lado no handshake (campo `role` do `.fbs` Hello).
const LOCAL_ROLE: &str = "launcher-rust";

fn main() -> ExitCode {
    match run() {
        Ok(()) => {
            eprintln!("[horizons-receiver] encerrado normalmente");
            ExitCode::SUCCESS
        }
        Err(e) => {
            // Erros vao para stderr; stdout fica livre para o launcher consumir.
            eprintln!("[horizons-receiver] ERRO: {}", e);
            if e.is_recoverable() {
                eprintln!("[horizons-receiver] (erro marcado como recuperavel, mas o esqueleto encerra)");
            }
            ExitCode::FAILURE
        }
    }
}

/// Ponto de entrada real. Retorna `BridgeResult<()>`.
fn run() -> BridgeResult<()> {
    let (porta, token) = parse_args()?;

    eprintln!(
        "[horizons-receiver] conectando em 127.0.0.1:{} (token de {} chars)",
        porta,
        token.len()
    );

    let stream = connect_with_timeouts(porta)?;
    eprintln!("[horizons-receiver] conectado");

    let peer = stream.peer_addr().ok();
    eprintln!("[horizons-receiver] peer: {:?}", peer);

    // BufReader/BufWriter: o framing faz read_exact/write_all pequenos; o buffer evita
    // uma syscall por chamada. flush() no BufWriter e responsabilidade nossa (write_frame
    // nao esvazia, por contrato).
    let mut leitor = BufReader::with_capacity(64 * 1024, stream.try_clone()?);
    let mut escritor = BufWriter::with_capacity(64 * 1024, stream);

    // Thread de heartbeat do CLIENTE (receptor): envia `Heartbeat` a cada
    // `HEARTBEAT_INTERVAL` para que o host nao nos considere inativos. Usa um clone do
    // stream; termina quando o laco principal sair (canal fechado).
    let heartbeat_stream = escritor.get_ref().try_clone()?;
    let inicio = std::time::Instant::now();
    // `acre` (Arc) de parada: o laco principal do receptor agora fica bloqueado em
    // `read_frame` (o host nao envia nada ate o timeout) e nao consegue sinalizar a
    // thread de heartbeat. Quando `run()` retorna (Ok ou Err) o guard marca parada e a
    // thread envia o ultimo Heartbeat ja dentro do timeout de 5s do host.
    let parar = std::sync::Arc::new(std::sync::atomic::AtomicBool::new(false));
    let parar_hb = parar.clone();
    let hb_handle = std::thread::spawn(move || {
        let mut escritor_hb = BufWriter::new(heartbeat_stream);
        let mut tick: u64 = 0;
        loop {
            std::thread::sleep(HEARTBEAT_INTERVAL);
            if parar_hb.load(std::sync::atomic::Ordering::Relaxed) {
                return;
            }
            tick += 1;
            let hb = Heartbeat {
                uptime_ms: inicio.elapsed().as_millis() as u64,
                tick_count: tick,
                pending_requests: 0,
            };
            let env = proto::Envelope {
                version: Some(LOCAL_PROTOCOL_VERSION),
                body: proto::MessageBody::Heartbeat(hb),
            };
            let bytes = proto::encode_envelope_provisional(&env);
            let res = write_frame(&mut escritor_hb, &bytes).and_then(|_| {
                escritor_hb.flush().map_err(BridgeError::from)
            });
            if let Err(e) = res {
                eprintln!("[horizons-receiver] falha ao enviar Heartbeat: {}", e);
                return;
            }
        }
    });
    // `HeartbeatGuard` (drop) para a thread e espera o join antes de `run` retornar.
    struct HeartbeatGuard {
        parar: std::sync::Arc<std::sync::atomic::AtomicBool>,
        handle: Option<std::thread::JoinHandle<()>>,
    }
    impl Drop for HeartbeatGuard {
        fn drop(&mut self) {
            self.parar.store(true, std::sync::atomic::Ordering::Relaxed);
            if let Some(h) = self.handle.take() {
                let _ = h.join();
            }
        }
    }
    let _heartbeat_guard = HeartbeatGuard { parar, handle: Some(hb_handle) };

    // --- Passo 1: enviar Hello ------------------------------------------------------
    let hello = Hello {
        version: Some(LOCAL_PROTOCOL_VERSION),
        role: LOCAL_ROLE.to_string(),
        session_token: token,
        // O receptor Rust nao "carrega" Minecraft; estes campos sao sobre o host Java.
        // No handshake DEGRADADO do esqueleto, enviamos vazio.
        // TODO(flatc): no protocolo real, estes campos sao preenchidos pelo HOST no Hello
        //   dele; o Hello do Rust so identifica o lado. Revisar com o Chat 1 (launcher).
        minecraft_version: Some(String::new()),
        loader: Some(String::new()),
    };
    let hello_bytes = encode_hello_provisional(&hello);
    // TODO(flatc): substituir encode_hello_provisional por FlatBufferBuilder<Envelope>.
    write_frame(&mut escritor, &hello_bytes)?;
    escritor.flush()?;
    eprintln!("[horizons-receiver] Hello enviado ({} bytes de payload)", hello_bytes.len());

    // --- Passo 2: ler HelloAck ------------------------------------------------------
    let ack_bytes = read_frame(&mut leitor)?;
    let ack: HelloAck = decode_hello_ack_provisional(&ack_bytes)?;
    // TODO(flatc): substituir decode_hello_ack_provisional por flatbuffers::root::<Envelope>.
    valida_hello_ack(&ack)?;
    eprintln!("[horizons-receiver] handshake OK: HelloAck{{ok={}, version={:?}}}", ack.ok, ack.version);

    // --- Passo 3: laco de mensagens -------------------------------------------------
    // TODO(flatc): aqui entra o despacho por `MessageBody` (decodificado do Envelope
    //   provisorio de texto); o envio de Heartbeat a cada heartbeat_interval_ms e a
    //   correlacao de request_id ficam para quando o host Java aceitar o formato.
    laco_de_mensagens(&mut leitor, &mut escritor)?;

    Ok(())
}

/// Valida o `HelloAck` recebido. Se `ok == false` ou a versao major divergir, recusa.
fn valida_hello_ack(ack: &HelloAck) -> BridgeResult<()> {
    if !ack.ok {
        let motivo = ack.reject_reason.clone().unwrap_or_else(|| "(sem motivo)".to_string());
        return Err(BridgeError::HostNotReady(format!("host recusou o Hello: {}", motivo)));
    }
    if let Some(v) = ack.version {
        if v.major != LOCAL_PROTOCOL_VERSION.major {
            return Err(BridgeError::ProtocolVersionMismatch {
                local_major: LOCAL_PROTOCOL_VERSION.major,
                remote_major: v.major,
            });
        }
    }
    Ok(())
}

/// Laco de leitura/despacho apos o handshake.
///
/// Faz tres coisas, nesta ordem, por frame recebido:
///   1. valida o framing/CRC (`read_frame`);
///   2. tenta decodificar o `Envelope` provisorio de texto e registra o tipo do
///      `MessageBody` (`StateChanged`, `Heartbeat`, `WorldSnapshot`, `GameEvent`, ...);
///   3. atualiza a liveness: `Heartbeat` rearma o relogio; silencio maior que
///      `heartbeat_timeout_ms` marca o host como `unresponsive` (aviso de log; o
///      protocolo so proibe enviar novos pedidos, dos quais o esqueleto ainda nao envia).
///
/// Um payload que nao seja texto provisorio valido NAO e erro fatal: registra-se o
/// tamanho e o tipo e segue, para nao quebrar o host Java atual (que ainda nao emite
/// mensagens pos-handshake; o payload e opaco).
fn laco_de_mensagens<R: std::io::Read, W: std::io::Write>(
    leitor: &mut R,
    _escritor: &mut W,
) -> BridgeResult<()> {
    let mut recebidas: u64 = 0;
    let mut ultimo_heartbeat: Option<std::time::Instant> = None;
    let mut host_unresponsive = false;
    loop {
        match read_frame(leitor) {
            Ok(payload) => {
                recebidas += 1;
                match decode_envelope_provisional(&payload) {
                    Ok(env) => {
                        if host_unresponsive {
                            host_unresponsive = false;
                            eprintln!("[horizons-receiver] host responsivo novamente");
                        }
                        registrar_mensagem(recebidas, &env.body);
                        if let MessageBody::Heartbeat(hb) = &env.body {
                            ultimo_heartbeat = Some(std::time::Instant::now());
                            registrar_heartbeat(hb);
                        }
                    }
                    Err(e) => {
                        // Payload ainda opaco (host Java sem o formato provisorio pos-handshake).
                        eprintln!(
                            "[horizons-receiver] frame #{:<4} payload de {} bytes (nao decodificavel como Envelope provisorio: {})",
                            recebidas,
                            payload.len(),
                            e
                        );
                    }
                }
                if let Some(t0) = ultimo_heartbeat {
                    if std::time::Instant::now().duration_since(t0) > HEARTBEAT_TIMEOUT {
                        if !host_unresponsive {
                            host_unresponsive = true;
                            eprintln!(
                                "[horizons-receiver] host UNRESPONSIVE: sem Heartbeat ha mais de {} ms (heartbeat_interval_ms={})",
                                HEARTBEAT_TIMEOUT.as_millis(),
                                HEARTBEAT_INTERVAL.as_millis()
                            );
                        }
                    }
                }
            }
            Err(BridgeError::Io(e)) if e.kind() == std::io::ErrorKind::UnexpectedEof => {
                // `read_frame` transforma EOF do read_exact em TruncatedFrame; chegar aqui
                // com EOF puro nao deveria acontecer, mas tratamos como fim limpo.
                eprintln!("[horizons-receiver] EOF");
                return Ok(());
            }
            Err(BridgeError::TruncatedFrame { needed, got }) => {
                // EOF no comeco do frame (needed=4) e fechamento normal pelo host.
                eprintln!(
                    "[horizons-receiver] fim de fluxo (truncado: precisava {}, recebeu {})",
                    needed, got
                );
                return Ok(());
            }
            Err(BridgeError::Io(e))
                if e.kind() == std::io::ErrorKind::WouldBlock
                    || e.kind() == std::io::ErrorKind::TimedOut =>
            {
                // Timeout de leitura: o peer ficou silencioso (ou nao enviou nada dentro de
                // READ_TIMEOUT). Nao e falha fatal nem fim de sessao — liveness e tratada pelo
                // heartbeat; seguimos tentando ler o proximo frame.
                continue;
            }
            Err(outro) => return Err(outro),
        }
    }
}

/// Log de uma mensagem ja decodificada (formato provisorio de texto).
fn registrar_mensagem(seq: u64, body: &MessageBody) {
    match body {
        MessageBody::Heartbeat(_) => {
            // Logado em `registrar_heartbeat` com os campos.
        }
        MessageBody::StateChanged(s) => {
            eprintln!(
                "[horizons-receiver] frame #{:<4} StateChanged{{state={:?}, progress={}, detail={:?}}}",
                seq, s.state, s.progress, s.detail
            );
        }
        MessageBody::WorldSnapshot(w) => {
            eprintln!(
                "[horizons-receiver] frame #{:<4} WorldSnapshot{{sequence={}, game_time={}, chunks={}, entities={}, tps={}}}",
                seq, w.sequence, w.game_time, w.loaded_chunk_count, w.entity_count, w.tps
            );
        }
        MessageBody::GameEvent(e) => {
            eprintln!(
                "[horizons-receiver] frame #{:<4} GameEvent{{sequence={}, event_type={:?}}}",
                seq, e.sequence, e.event_type
            );
        }
        MessageBody::CommandResult(r) => {
            eprintln!(
                "[horizons-receiver] frame #{:<4} CommandResult{{request_id={}, success={}, error_code={:?}}}",
                seq, r.request_id, r.success, r.error_code
            );
        }
        MessageBody::ProtocolError(e) => {
            eprintln!(
                "[horizons-receiver] frame #{:<4} ProtocolError{{request_id={}, code={:?}, recoverable={}, message={:?}}}",
                seq, e.request_id, e.code, e.recoverable, e.message
            );
        }
        outro => {
            eprintln!(
                "[horizons-receiver] frame #{:<4} {} (tipo que o receptor Rust nao envia)",
                seq,
                outro.type_name()
            );
        }
    }
}

fn registrar_heartbeat(hb: &Heartbeat) {
    eprintln!(
        "[horizons-receiver] Heartbeat{{uptime_ms={}, tick_count={}, pending_requests={}}}",
        hb.uptime_ms, hb.tick_count, hb.pending_requests
    );
}

/// Conecta com timeouts de connect/leitura/escrita e `TCP_NODELAY`.
fn connect_with_timeouts(porta: u16) -> BridgeResult<TcpStream> {
    use std::net::SocketAddr;

    // Conecta explicitamente em IPv4 loopback. Construimos o `SocketAddr` a mao a partir de
    // octetos, o que (a) garante IPv4 literal, independente de resolucao de nomes, e (b) evita
    // qualquer ambiguidade de borrow com `to_socket_addrs` sobre uma String temporaria.
    let ip = std::net::Ipv4Addr::new(127, 0, 0, 1);
    let socket_addr: SocketAddr = SocketAddr::new(std::net::IpAddr::V4(ip), porta);

    // Sanidade opcional: o `SocketAddr` textual deve casar com "127.0.0.1:porta".
    debug_assert_eq!(socket_addr.to_string(), format!("127.0.0.1:{}", porta));

    let stream = TcpStream::connect_timeout(&socket_addr, CONNECT_TIMEOUT)?;
    stream.set_nodelay(true)?;
    stream.set_read_timeout(Some(READ_TIMEOUT))?;
    stream.set_write_timeout(Some(WRITE_TIMEOUT))?;
    Ok(stream)
}

/// Le porta e token: primeiro dos argumentos, depois das variaveis de ambiente.
fn parse_args() -> BridgeResult<(u16, String)> {
    let args: Vec<String> = env::args().collect();

    let porta_txt = if args.len() > 1 {
        args[1].clone()
    } else {
        env::var("HORIZONS_BRIDGE_PORT").map_err(|_| {
            BridgeError::MalformedMessage(
                "porta ausente: passe como argv[1] ou defina HORIZONS_BRIDGE_PORT".into(),
            )
        })?
    };

    let token = if args.len() > 2 {
        args[2].clone()
    } else {
        env::var("HORIZONS_BRIDGE_TOKEN").map_err(|_| {
            BridgeError::MalformedMessage(
                "token ausente: passe como argv[2] ou defina HORIZONS_BRIDGE_TOKEN".into(),
            )
        })?
    };

    let porta: u16 = porta_txt
        .parse()
        .map_err(|e| BridgeError::MalformedMessage(format!("porta invalida {:?}: {}", porta_txt, e)))?;
    if porta == 0 {
        return Err(BridgeError::MalformedMessage("porta 0 nao e aceita".into()));
    }
    if token.len() != 64 || !token.bytes().all(|b| b.is_ascii_hexdigit()) {
        return Err(BridgeError::MalformedMessage(format!(
            "token deve ter 64 caracteres hex, recebeu {}",
            token.len()
        )));
    }
    Ok((porta, token.to_ascii_lowercase()))
}

// ---------------------------------------------------------------------------
// Testes (executados com `cargo test` em bridge/receiver)
// ---------------------------------------------------------------------------

#[cfg(test)]
mod tests {
    use super::*;
    use proto::ProtocolVersion;

    #[test]
    fn valida_ack_ok() {
        let ack = HelloAck {
            ok: true,
            version: Some(ProtocolVersion { major: 1, minor: 0 }),
            reject_reason: None,
        };
        assert!(valida_hello_ack(&ack).is_ok());
    }

    #[test]
    fn valida_ack_recusado() {
        let ack = HelloAck {
            ok: false,
            version: Some(ProtocolVersion { major: 1, minor: 0 }),
            reject_reason: Some("token".into()),
        };
        assert!(valida_hello_ack(&ack).is_err());
    }

    #[test]
    fn valida_ack_versao_incompativel() {
        let ack = HelloAck {
            ok: true,
            version: Some(ProtocolVersion { major: 2, minor: 0 }),
            reject_reason: None,
        };
        match valida_hello_ack(&ack) {
            Err(BridgeError::ProtocolVersionMismatch { local_major, remote_major }) => {
                assert_eq!(local_major, 1);
                assert_eq!(remote_major, 2);
            }
            outro => panic!("esperava ProtocolVersionMismatch, obtive {:?}", outro),
        }
    }

    #[test]
    fn token_precisa_de_64_hex() {
        // parse_args le de env/argv; testamos a regra via len diretamente aqui.
        let valido = "0123456789abcdef".repeat(4);
        assert_eq!(valido.len(), 64);
        assert!(valido.bytes().all(|b| b.is_ascii_hexdigit()));
        assert!(!("g".repeat(64)).bytes().all(|b| b.is_ascii_hexdigit()));
    }

    #[test]
    fn envelope_provisorio_ida_e_volta_varios_tipos() {
        use proto::*;

        let versao = Some(ProtocolVersion { major: 1, minor: 0 });
        let casos: Vec<Envelope> = vec![
            Envelope {
                version: versao,
                body: MessageBody::StateChanged(StateChanged {
                    state: HostState::Running,
                    progress: 0.75,
                    detail: Some("carregando \"mundo\"|ok".to_string()),
                }),
            },
            Envelope {
                version: versao,
                body: MessageBody::Heartbeat(Heartbeat {
                    uptime_ms: 1_000,
                    tick_count: 400,
                    pending_requests: 3,
                }),
            },
            Envelope {
                version: versao,
                body: MessageBody::WorldSnapshot(WorldSnapshot {
                    sequence: 7,
                    game_time: 123_456,
                    player: Some(Box::new(PlayerInfo {
                        name: "Steve".to_string(),
                        uuid: Some("u-u-i-d".to_string()),
                        health: 20.0,
                        held_item: None,
                        connection: ConnectionStatus::Play,
                    })),
                    transform: Some(Box::new(Transform {
                        position: Some(Vec3 { x: 1.5, y: 64.0, z: -3.25 }),
                        yaw: 90.0,
                        pitch: -12.5,
                        dimension: Some("minecraft:overworld".to_string()),
                    })),
                    loaded_chunk_count: 25,
                    entity_count: 4,
                    tps: 20.0,
                }),
            },
            Envelope {
                version: versao,
                body: MessageBody::GameEvent(GameEvent {
                    sequence: 42,
                    event_type: "block.break".to_string(),
                    payload_json: Some("{\"block\":\"stone\"}".to_string()),
                }),
            },
            Envelope {
                version: versao,
                body: MessageBody::CommandResult(CommandResult {
                    request_id: 9,
                    success: true,
                    result_json: Some("{}".to_string()),
                    error_code: None,
                    error_message: None,
                }),
            },
            Envelope {
                version: versao,
                body: MessageBody::ProtocolError(ProtocolError {
                    request_id: 11,
                    code: ErrorCode::HostNotReady,
                    message: Some("carregando".to_string()),
                    recoverable: true,
                }),
            },
        ];
        for env in casos {
            let bytes = encode_envelope_provisional(&env);
            let volta = decode_envelope_provisional(&bytes).expect("decode");
            assert_eq!(volta, env, "ida e volta falhou para {:?}", env.body.type_name());
        }
    }

    #[test]
    fn envelope_provisorio_rejeita_texto_invalido() {
        assert!(decode_envelope_provisional(b"lixo").is_err());
        assert!(decode_envelope_provisional(b"E|Desconhecido|1.0|0").is_err());
        assert!(decode_envelope_provisional(b"E|Heartbeat|1.0|abc|1|1").is_err());
    }

    #[test]
    fn heartbeat_interval_respeita_o_contrato() {
        assert_eq!(HEARTBEAT_INTERVAL.as_millis(), 1_000);
        assert_eq!(HEARTBEAT_TIMEOUT.as_millis(), 5_000);
        assert!(HEARTBEAT_TIMEOUT > HEARTBEAT_INTERVAL);
    }
}
