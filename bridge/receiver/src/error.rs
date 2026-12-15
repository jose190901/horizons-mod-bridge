//! bridge/receiver/src/error.rs
//!
//! Erros da ponte Java <-> Rust (lado receptor).
//!
//! Politica de recuperabilidade: ver `BridgeError::is_recoverable`. Erros de enquadramento
//! (tamanho invalido, CRC errado, truncado) **nao** sao recuperaveis: o fluxo TCP fica
//! desalinchado e o certo e fechar o socket. Erros de aplicacao (token errado, versao)
//! tambem fecham o socket no handshake.

use std::fmt;

/// Erros desta biblioteca. Sem `thiserror` (o ambiente nao tem rede para baixar crates);
/// o `Display` e escrito a mao.
#[derive(Debug)]
pub enum BridgeError {
    /// O I/O do socket falhou (conexao caiu, reset, EOF no meio de um frame, timeout).
    Io(std::io::Error),

    /// `payload_len` do prefixo excede `MAX_PAYLOAD` (4 MiB). NAO alocamos o buffer antes
    /// de validar: um header malicioso nao deve provocar alocacao de gigabytes.
    OversizedPayload { declared: u32, max: u32 },

    /// O CRC recebido no trailer nao bate com o CRC32 calculado sobre o payload.
    /// Formato: (recebido, calculado).
    ChecksumMismatch { received: u32, calculated: u32 },

    /// O fluxo terminou (EOF) exatamente no meio de um frame.
    TruncatedFrame { needed: usize, got: usize },

    /// A mensagem recebida nao e decodificavel (FlatBuffers invalido, body ausente, etc.).
    /// TODO(flatc): preencher quando o decodificador FlatBuffers for gerado.
    MalformedMessage(String),

    /// Versao major do protocolo diferente. O receptor recusa a conexao.
    ProtocolVersionMismatch { local_major: u16, remote_major: u16 },

    /// Token de sessao invalido no `Hello`.
    InvalidSessionToken,

    /// O host nao esta pronto para receber o tipo de mensagem (estado incorreto).
    HostNotReady(String),

    /// O CORPO do `Envelope` veio sem ninguem preencher (`.fbs`: `body` e required).
    MissingBody,

    /// Mensagem de um tipo que nao e esperado neste ponto do handshake.
    UnexpectedMessage(String),

    /// Timeout de handshake/liveness (nao e erro de I/O; e decisao de protocolo).
    Timeout(String),
}

impl BridgeError {
    /// `true` = o erro e um problema pontual de um pedido e o socket pode continuar.
    /// `false` = o socket deve ser fechado. Hoje TODOS os erros de enquadramento sao fatais.
    pub fn is_recoverable(&self) -> bool {
        match self {
            // Um IO error no socket nao tem volta.
            BridgeError::Io(_) => false,
            // Fluxo desalinchado a partir daqui -> fatal.
            BridgeError::OversizedPayload { .. } => false,
            BridgeError::ChecksumMismatch { .. } => false,
            BridgeError::TruncatedFrame { .. } => false,
            // Handshake invalido -> fatal (o .fbs: "Se ok = false, o receptor DEVE fechar o
            // socket imediatamente").
            BridgeError::ProtocolVersionMismatch { .. } => false,
            BridgeError::InvalidSessionToken => false,
            BridgeError::MalformedMessage(_) => false,
            // Um `HostNotReady` pode ser recuperavel no futuro; hoje tratamos como fatal
            // ate existir maquina de estados real.
            BridgeError::HostNotReady(_) => true,
            BridgeError::MissingBody => false,
            BridgeError::UnexpectedMessage(_) => false,
            BridgeError::Timeout(_) => false,
        }
    }

    /// Diaparo "sintetico" para o `ProtocolError.code` do `.fbs` (enum ErrorCode).
    /// TODO(flatc): trocar o retorno pelo tipo gerado `ErrorCode`.
    pub fn protocol_error_code(&self) -> &'static str {
        match self {
            BridgeError::ProtocolVersionMismatch { .. } => "ProtocolVersionMismatch",
            BridgeError::InvalidSessionToken => "InvalidSessionToken",
            BridgeError::MalformedMessage(_) | BridgeError::MissingBody => "MalformedFrame",
            BridgeError::OversizedPayload { .. }
            | BridgeError::ChecksumMismatch { .. }
            | BridgeError::TruncatedFrame { .. } => "MalformedFrame",
            BridgeError::Timeout(_) => "RequestTimeout",
            BridgeError::HostNotReady(_) => "HostNotReady",
            BridgeError::Io(_) | BridgeError::UnexpectedMessage(_) => "InternalError",
        }
    }
}

impl fmt::Display for BridgeError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            BridgeError::Io(e) => write!(f, "erro de I/O: {}", e),
            BridgeError::OversizedPayload { declared, max } => {
                write!(f, "payload declarado {} excede MAX_PAYLOAD {}", declared, max)
            }
            BridgeError::ChecksumMismatch { received, calculated } => write!(
                f,
                "crc32 divergente: recebido 0x{:08X}, calculado 0x{:08X}",
                received, calculated
            ),
            BridgeError::TruncatedFrame { needed, got } => {
                write!(f, "frame truncado: precisava {} bytes, recebeu {}", needed, got)
            }
            BridgeError::MalformedMessage(m) => write!(f, "mensagem invalida: {}", m),
            BridgeError::ProtocolVersionMismatch { local_major, remote_major } => write!(
                f,
                "versao de protocolo incompativel: local major {}, remoto major {}",
                local_major, remote_major
            ),
            BridgeError::InvalidSessionToken => write!(f, "token de sessao invalido"),
            BridgeError::HostNotReady(m) => write!(f, "host nao pronto: {}", m),
            BridgeError::MissingBody => write!(f, "envelope sem body (required no .fbs)"),
            BridgeError::UnexpectedMessage(m) => write!(f, "mensagem inesperada: {}", m),
            BridgeError::Timeout(m) => write!(f, "timeout: {}", m),
        }
    }
}

impl std::error::Error for BridgeError {
    fn source(&self) -> Option<&(dyn std::error::Error + 'static)> {
        match self {
            BridgeError::Io(e) => Some(e),
            _ => None,
        }
    }
}

impl From<std::io::Error> for BridgeError {
    fn from(e: std::io::Error) -> Self {
        BridgeError::Io(e)
    }
}

/// Alias de resultado usado no crate inteiro.
pub type BridgeResult<T> = Result<T, BridgeError>;

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn erros_de_enquadramento_nao_sao_recuperaveis() {
        assert!(!BridgeError::OversizedPayload { declared: 4_194_305, max: 4_194_304 }.is_recoverable());
        assert!(!BridgeError::ChecksumMismatch { received: 1, calculated: 2 }.is_recoverable());
        assert!(!BridgeError::TruncatedFrame { needed: 16, got: 5 }.is_recoverable());
        assert!(!BridgeError::MalformedMessage("x".into()).is_recoverable());
        assert!(!BridgeError::MissingBody.is_recoverable());
    }

    #[test]
    fn erro_de_versao_nao_e_recuperavel_e_mapeia_para_o_codigo_do_fbs() {
        let e = BridgeError::ProtocolVersionMismatch { local_major: 1, remote_major: 2 };
        assert!(!e.is_recoverable());
        assert_eq!(e.protocol_error_code(), "ProtocolVersionMismatch");
    }

    #[test]
    fn display_nao_quebra() {
        let e = BridgeError::ChecksumMismatch { received: 0xDEADBEEF, calculated: 0x00000001 };
        let s = format!("{}", e);
        assert!(s.contains("0xDEADBEEF"), "display inesperado: {}", s);
    }
}
