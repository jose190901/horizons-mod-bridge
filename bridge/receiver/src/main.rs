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
//!   4. Le mensagens em laco, validando framing/CRC, e encerra em EOF ou erro fatal.
//!
//! O que NAO faz (impossivel neste ambiente):
//!   * Decodificar FlatBuffers de verdade (sem `flatc`; sem o crate `flatbuffers`).
//!   * Integrar com o launcher real (spawn do host Java, leitura da linha READY,
//!     heartbeat, correlacao de `request_id`, backpressure).
//!   * Nada disto foi compilado ou executado: `cargo`/`rustc` NAO estao instalados.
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
    decode_hello_ack_provisional, encode_hello_provisional, Hello, HelloAck, ProtocolVersion,
    LOCAL_PROTOCOL_VERSION,
};

/// Tempo maximo para o TCP handshake de connect.
const CONNECT_TIMEOUT: Duration = Duration::from_millis(5_000);
/// Timeout de leitura padrao (o pedido padrao do .fbs e 5000 ms).
const READ_TIMEOUT: Duration = Duration::from_millis(5_000);
/// Timeout de escrita.
const WRITE_TIMEOUT: Duration = Duration::from_millis(5_000);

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
    // TODO(flatc): aqui entra o despacho por `MessageBody` (decodificado do Envelope),
    //   o envio de Heartbeat a cada heartbeat_interval_ms, a correlacao de request_id e
    //   o encaminhamento ao launcher.
    laco_de_mensagens(&mut leitor)?;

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

/// Laco de leitura/despacho. No esqueleto apenas relata o que recebe.
fn laco_de_mensagens<R: std::io::Read>(leitor: &mut R) -> BridgeResult<()> {
    let mut recebidas: u64 = 0;
    loop {
        match read_frame(leitor) {
            Ok(payload) => {
                recebidas += 1;
                // TODO(flatc): decodificar Envelope e despachar por MessageBody.
                eprintln!(
                    "[horizons-receiver] frame #{:<4} payload de {} bytes (TODO: decodificar FlatBuffers)",
                    recebidas,
                    payload.len()
                );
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
            Err(outro) => return Err(outro),
        }
    }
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
// Testes (nao executados aqui: sem cargo)
// ---------------------------------------------------------------------------

#[cfg(test)]
mod tests {
    use super::*;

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
}
