//! bridge/receiver/src/framing.rs
//!
//! Enquadramento da ponte: `[u32 LE payload_len][payload][u32 LE crc32(payload)]`.
//!
//! Regras (fixadas em docs/contracts/bridge_transport.md, secao 4):
//!   - `payload_len` em LITTLE-ENDIAN, **nao** inclui o proprio prefixo nem o CRC.
//!   - `payload_len` maximo: `MAX_PAYLOAD` = 4 MiB (4 194 304). Acima disso, erro `OversizedPayload`
//!     e o socket deve ser fechado.
//!   - `crc32` em LITTLE-ENDIAN, cobre **somente** os `payload_len` bytes do payload.
//!   - CRC-32/ISO-HDLC (a mesma de `java.util.zip.CRC32` e `zlib.crc32`), polinomio refletido
//!     `0xEDB88320`, init/xorout `0xFFFFFFFF`, refin/refout true.
//!   - `payload_len == 0` e um frame VALIDO no enquadramento (o corpo vazio e problema da
//!     camada de mensagem, nao desta).
//!
//! Endianness: usamos explicitamente `u32::to_le_bytes` / `u32::from_le_bytes`. NUNCA
//! `to_ne_bytes`: o protocolo e definido em Little-Endian, independentemente da maquina.
//!
//! Dependencias: **nenhuma**. O CRC-32 e implementado aqui com tabela estatica gerada em
//! tempo de compilacao (`const fn`), para nao exigir `crc32fast` (sem rede para `cargo`).

use std::io::{ErrorKind, Read, Write};

use crate::error::{BridgeError, BridgeResult};

/// Tamanho maximo do payload, em bytes: 4 MiB. Ver docs/contracts/bridge_transport.md secao 4.
pub const MAX_PAYLOAD: usize = 4 * 1024 * 1024;

/// Bytes de borda por frame: 4 (len) + 4 (crc). O frame inteiro tem `8 + payload_len`.
pub const FRAME_OVERHEAD: usize = 8;

// ---------------------------------------------------------------------------
// CRC-32 / ISO-HDLC (polinomio refletido 0xEDB88320) — equivalente a zlib
// ---------------------------------------------------------------------------

/// Polinomio refletido do CRC-32/ISO-HDLC: `0xEDB88320`.
/// (O polinomio "normal" e `0x04C11DB7`; a forma refletida e a usada por zlib/Java/ZIP/PNG.)
const CRC32_POLY_REFLECTED: u32 = 0xEDB8_8320;

/// Tabela de 256 entradas, gerada em tempo de compilacao por `const fn`.
/// Isso garante que a tabela e gerada pelo MESMO polinomio e nao digitada a mao.
const CRC32_TABLE: [u32; 256] = build_crc32_table();

/// `const fn`: pode rodar em tempo de compilacao, entao a tabela acima e um `const` de verdade.
const fn build_crc32_table() -> [u32; 256] {
    let mut table = [0u32; 256];
    let mut i = 0usize;
    while i < 256 {
        let mut crc = i as u32;
        let mut bit = 0;
        while bit < 8 {
            if crc & 1 != 0 {
                crc = (crc >> 1) ^ CRC32_POLY_REFLECTED;
            } else {
                crc >>= 1;
            }
            bit += 1;
        }
        table[i] = crc;
        i += 1;
    }
    table
}

/// CRC-32/ISO-HDLC de `data`, identico a `zlib.crc32` e `java.util.zip.CRC32`.
///
/// Valor de checagem canonico: `crc32(b"123456789") == 0xCBF43926`
/// (coberto por teste em `#[cfg(test)]` abaixo).
pub fn crc32(data: &[u8]) -> u32 {
    let mut crc: u32 = 0xFFFF_FFFF;
    for &byte in data {
        let index = ((crc ^ byte as u32) & 0xFF) as usize;
        crc = (crc >> 8) ^ CRC32_TABLE[index];
    }
    crc ^ 0xFFFF_FFFF
}

// ---------------------------------------------------------------------------
// Escrita
// ---------------------------------------------------------------------------

/// Codifica um payload em frame: `[len LE][payload][crc LE]`.
///
/// Aloca um buffer novo de `8 + payload.len()` bytes. Retorna `OversizedPayload` se
/// `payload.len() > MAX_PAYLOAD`.
pub fn encode_frame(payload: &[u8]) -> BridgeResult<Vec<u8>> {
    if payload.len() > MAX_PAYLOAD {
        return Err(BridgeError::OversizedPayload {
            declared: payload.len() as u32,
            max: MAX_PAYLOAD as u32,
        });
    }
    let mut out = Vec::with_capacity(FRAME_OVERHEAD + payload.len());
    out.extend_from_slice(&(payload.len() as u32).to_le_bytes()); // LE explicito
    out.extend_from_slice(payload);
    out.extend_from_slice(&crc32(payload).to_le_bytes()); // LE explicito
    Ok(out)
}

/// Escreve um frame direto no escritor (sem alocar o buffer do frame inteiro).
///
/// Faz tres `write_all` (prefixo, payload, trailer) e **nao** chama `flush`: o chamador
/// decide quando esvaziar (ex.: nao esvaziar a cada mensagem em um `BufWriter`).
pub fn write_frame<W: Write>(writer: &mut W, payload: &[u8]) -> BridgeResult<()> {
    if payload.len() > MAX_PAYLOAD {
        return Err(BridgeError::OversizedPayload {
            declared: payload.len() as u32,
            max: MAX_PAYLOAD as u32,
        });
    }
    let len_bytes = (payload.len() as u32).to_le_bytes();
    writer.write_all(&len_bytes)?;
    writer.write_all(payload)?;
    writer.write_all(&crc32(payload).to_le_bytes())?;
    Ok(())
}

// ---------------------------------------------------------------------------
// Leitura
// ---------------------------------------------------------------------------

/// Le exatamente `buf.len()` bytes; devolve `TruncatedFrame` se o EOF chegar no meio.
///
/// `read_exact` do std ja faz o loop por nos; usamos um wrapper so para transformar
/// `UnexpectedEof` num erro de protocolo mais claro (com contagem).
fn read_exact_counted<R: Read>(reader: &mut R, buf: &mut [u8], contexto: &str) -> BridgeResult<()> {
    // Em socket com `SO_RCVTIMEO`, um `read_exact` que ja consumiu bytes e depois da
    // timeout devolve `TimedOut`/`WouldBlock`. O `read_exact` do std nao informa quantos
    // bytes consumiu, e retentar do zero desalinharia o stream; por isso lemos em laco
    // avancando `lido` — timeout com progresso parcial e retomado, e timeout ocioso
    // (nenhum byte) e propagado como erro retentavel (`TimedOut`/`WouldBlock`).
    let mut lido = 0usize;
    while lido < buf.len() {
        match reader.read(&mut buf[lido..]) {
            Ok(0) => {
                return Err(BridgeError::TruncatedFrame {
                    needed: buf.len(),
                    got: lido,
                })
            }
            Ok(n) => lido += n,
            Err(e) if e.kind() == ErrorKind::Interrupted => continue,
            Err(e) if e.kind() == ErrorKind::WouldBlock || e.kind() == ErrorKind::TimedOut => {
                if lido == 0 {
                    return Err(BridgeError::Io(e));
                }
                // Progresso parcial antes do timeout: retoma de onde parou.
            }
            Err(e) if e.kind() == ErrorKind::ConnectionReset => {
                // Reset no meio equivale a truncamento.
                return Err(BridgeError::TruncatedFrame {
                    needed: buf.len(),
                    got: lido,
                });
            }
            Err(e) => return Err(BridgeError::Io(e)),
        }
    }
    let _ = contexto;
    Ok(())
}

/// Versao antiga (mantida so como referencia): usa `read_exact` do std.
#[allow(dead_code)]
fn _read_exact_counted_legacy<R: Read>(reader: &mut R, buf: &mut [u8], contexto: &str) -> BridgeResult<()> {
    match reader.read_exact(buf) {
        Ok(()) => Ok(()),
        Err(e) if e.kind() == ErrorKind::UnexpectedEof => Err(BridgeError::TruncatedFrame {
            needed: buf.len(),
            got: 0, // o std nao informa quantos bytes leu antes do EOF
        }),
        Err(e) if e.kind() == ErrorKind::Interrupted => Err(BridgeError::Io(
            // `Read::read_exact` do std JA retenta `Interrupted` internamente; este ramo
            // existe por conservadorismo e nao deveria ser alcancado.
            std::io::Error::new(
                ErrorKind::Interrupted,
                format!("interrompido durante leitura do {}", contexto),
            ),
        )),
        Err(e) => Err(BridgeError::Io(e)),
    }
}

/// Le um frame de `reader` e devolve o payload ja validado (tamanho + CRC).
///
/// Ordem de leitura (e a razao de nao alocar antes de validar):
///   1. `read_exact(4)` -> `payload_len` (LE)
///   2. se `payload_len > MAX_PAYLOAD` -> `OversizedPayload` (NAO aloca)
///   3. `read_exact(payload_len)` -> payload
///   4. `read_exact(4)` -> `crc_recv` (LE)
///   5. se `crc32(payload) != crc_recv` -> `ChecksumMismatch`
pub fn read_frame<R: Read>(reader: &mut R) -> BridgeResult<Vec<u8>> {
    let mut len_buf = [0u8; 4];
    read_exact_counted(reader, &mut len_buf, "prefixo de tamanho")?;
    let payload_len = u32::from_le_bytes(len_buf); // LE explicito

    // Validar ANTES de alocar: `payload_len` e controlado pelo peer.
    if payload_len as usize > MAX_PAYLOAD {
        return Err(BridgeError::OversizedPayload {
            declared: payload_len,
            max: MAX_PAYLOAD as u32,
        });
    }

    let mut payload = vec![0u8; payload_len as usize];
    read_exact_counted(reader, &mut payload, "payload")?;

    let mut crc_buf = [0u8; 4];
    read_exact_counted(reader, &mut crc_buf, "crc32")?;
    let crc_recv = u32::from_le_bytes(crc_buf); // LE explicito

    // A partir daqui o frame foi consumido por inteiro; qualquer erro e definitivo.
    let crc_calc = crc32(&payload);
    if crc_recv != crc_calc {
        return Err(BridgeError::ChecksumMismatch {
            received: crc_recv,
            calculated: crc_calc,
        });
    }

    Ok(payload)
}

/// Antiga implementacao de `read_frame` (mantida como referencia; nao usar).
#[allow(dead_code)]
fn _read_frame_legacy<R: Read>(reader: &mut R) -> BridgeResult<Vec<u8>> {
    let mut len_buf = [0u8; 4];
    _read_exact_counted_legacy(reader, &mut len_buf, "prefixo de tamanho")?;
    let payload_len = u32::from_le_bytes(len_buf);
    if payload_len as usize > MAX_PAYLOAD {
        return Err(BridgeError::OversizedPayload { declared: payload_len, max: MAX_PAYLOAD as u32 });
    }
    let mut payload = vec![0u8; payload_len as usize];
    _read_exact_counted_legacy(reader, &mut payload, "payload")?;
    let mut crc_buf = [0u8; 4];
    _read_exact_counted_legacy(reader, &mut crc_buf, "crc32")?;
    let crc_recv = u32::from_le_bytes(crc_buf);

    let crc_calc = crc32(&payload);
    if crc_recv != crc_calc {
        return Err(BridgeError::ChecksumMismatch {
            received: crc_recv,
            calculated: crc_calc,
        });
    }

    Ok(payload)
}

/// Le um frame e devolve (payload, bytes consumidos). Util para testes e para contabilizar
/// trafego; a implementacao delega a `read_frame`.
pub fn read_frame_with_size<R: Read>(reader: &mut R) -> BridgeResult<(Vec<u8>, usize)> {
    let payload = read_frame(reader)?;
    let consumed = FRAME_OVERHEAD + payload.len();
    Ok((payload, consumed))
}

// ---------------------------------------------------------------------------
// Testes
//
// Nao foram executados neste ambiente (`cargo` nao esta instalado). A logica e verificada
// por `bridge/tools/verify_framing.py`, que reimplementa ESTA tabela e ESTE laco em Python
// e compara com `zlib.crc32` em 1000 buffers aleatorios + casos de borda.
// ---------------------------------------------------------------------------

#[cfg(test)]
mod tests {
    use super::*;

    /// Invariante REAL e verificavel: o valor de checagem do CRC-32 (zlib/ISO-HDLC).
    #[test]
    fn crc32_valor_de_checagem_zlib() {
        assert_eq!(crc32(b"123456789"), 0xCBF4_3926);
    }

    #[test]
    fn crc32_casos_conhecidos() {
        assert_eq!(crc32(b""), 0x0000_0000);
        assert_eq!(crc32(b"\x00"), 0xD202_EF8D);
        assert_eq!(crc32(b"\xff"), 0xFF00_0000);
        assert_eq!(crc32(b"a"), 0xE8B7_BE43);
        assert_eq!(crc32(b"abc"), 0x3524_41C2);
        // mesmo payload do exemplo da doc bridge_transport.md secao 9
        assert_eq!(crc32(b"HZ HB 0001"), 0xDE80_1219);
    }

    #[test]
    fn crc32_tabela_primeiras_entradas() {
        assert_eq!(CRC32_TABLE[0], 0x0000_0000);
        assert_eq!(CRC32_TABLE[1], 0x7707_3096);
        assert_eq!(CRC32_TABLE[2], 0xEE0E_612C);
        assert_eq!(CRC32_TABLE[255], 0x2D02_EF8D);
    }

    #[test]
    fn frame_do_exemplo_da_doc() {
        // docs/contracts/bridge_transport.md secao 9 — bytes reais gerados por verify_framing.py
        let payload = b"HZ HB 0001";
        let frame = encode_frame(payload).expect("encode");
        let esperado: [u8; 18] = [
            0x0A, 0x00, 0x00, 0x00, // len = 10 LE
            0x48, 0x5A, 0x20, 0x48, 0x42, 0x20, 0x30, 0x30, 0x30, 0x31, // "HZ HB 0001"
            0x19, 0x12, 0x80, 0xDE, // crc = 0xDE801219 LE
        ];
        assert_eq!(frame.as_slice(), &esperado[..]);
    }

    #[test]
    fn prefixo_e_little_endian() {
        // len=10 -> 0A 00 00 00 ; se fosse big-endian seria 00 00 00 0A
        let frame = encode_frame(b"0123456789").unwrap();
        assert_eq!(&frame[..4], &[0x0A, 0x00, 0x00, 0x00]);
        // len=1 -> 01 00 00 00
        let frame1 = encode_frame(b"x").unwrap();
        assert_eq!(&frame1[..4], &[0x01, 0x00, 0x00, 0x00]);
        // len=256 -> 00 01 00 00
        let frame256 = encode_frame(&vec![0u8; 256]).unwrap();
        assert_eq!(&frame256[..4], &[0x00, 0x01, 0x00, 0x00]);
        // len=MAX_PAYLOAD (4194304 = 0x00400000) -> 00 00 40 00
        let frame_max = encode_frame(&vec![0u8; MAX_PAYLOAD]).unwrap();
        assert_eq!(&frame_max[..4], &[0x00, 0x00, 0x40, 0x00]);
    }

    #[test]
    fn roundtrip_ida_e_volta() {
        for payload in [
            &b""[..],
            &b"\x00"[..],
            &b"abc"[..],
            &b"HZ HB 0001"[..],
            &vec![0xABu8; 4096][..],
        ] {
            let frame = encode_frame(payload).unwrap();
            assert_eq!(frame.len(), FRAME_OVERHEAD + payload.len());
            let mut cursor = std::io::Cursor::new(frame);
            let volta = read_frame(&mut cursor).unwrap();
            assert_eq!(volta.as_slice(), payload);
        }
    }

    #[test]
    fn roundtrip_payload_maximo() {
        let payload = vec![0x5Au8; MAX_PAYLOAD];
        let frame = encode_frame(&payload).unwrap();
        assert_eq!(frame.len(), MAX_PAYLOAD + FRAME_OVERHEAD);
        let mut cursor = std::io::Cursor::new(frame);
        let volta = read_frame(&mut cursor).unwrap();
        assert_eq!(volta.len(), MAX_PAYLOAD);
        assert_eq!(volta, payload);
    }

    #[test]
    fn rejeita_payload_acima_do_maximo() {
        let grande = vec![0u8; MAX_PAYLOAD + 1];
        match encode_frame(&grande) {
            Err(BridgeError::OversizedPayload { declared, max }) => {
                assert_eq!(declared, (MAX_PAYLOAD + 1) as u32);
                assert_eq!(max, MAX_PAYLOAD as u32);
            }
            other => panic!("esperava OversizedPayload, obtive {:?}", other.map(|v| v.len())),
        }
    }

    #[test]
    fn decodificador_rejeita_tamanho_declarado_gigante_sem_alocar() {
        // Header diz MAX_PAYLOAD+1, sem payload. Deve falhar ANTES de alocar.
        let mut buf = Vec::new();
        buf.extend_from_slice(&((MAX_PAYLOAD as u32) + 1).to_le_bytes());
        let mut cursor = std::io::Cursor::new(buf);
        match read_frame(&mut cursor) {
            Err(BridgeError::OversizedPayload { .. }) => {}
            Err(outro) => panic!("esperava OversizedPayload, obtive erro {:?}", outro),
            Ok(v) => panic!("esperava OversizedPayload, obtive Ok de {} bytes", v.len()),
        }
    }

    #[test]
    fn decodificador_rejeita_frame_truncado() {
        let frame = encode_frame(b"hello framing").unwrap();
        for corte in [0usize, 1, 3, 4, 5, frame.len() - 1] {
            let mut cursor = std::io::Cursor::new(frame[..corte].to_vec());
            let r = read_frame(&mut cursor);
            assert!(r.is_err(), "corte={} deveria falhar", corte);
        }
    }

    #[test]
    fn decodificador_rejeita_crc_corrompido() {
        let frame = encode_frame(b"payload").unwrap();
        let mut corrompido = frame.clone();
        let n = corrompido.len();
        corrompido[4] ^= 0x01; // bit flip no payload
        let mut cursor = std::io::Cursor::new(corrompido);
        match read_frame(&mut cursor) {
            Err(BridgeError::ChecksumMismatch { .. }) => {}
            Err(outro) => panic!("esperava ChecksumMismatch, obtive erro {:?}", outro),
            Ok(v) => panic!("esperava ChecksumMismatch, obtive Ok de {} bytes", v.len()),
        }
        // bit flip no trailer
        let mut corrompido2 = frame;
        corrompido2[n - 1] ^= 0xFF;
        let mut cursor2 = std::io::Cursor::new(corrompido2);
        assert!(matches!(
            read_frame(&mut cursor2),
            Err(BridgeError::ChecksumMismatch { .. })
        ));
    }

    #[test]
    fn write_frame_equivale_a_encode_frame() {
        let payload = b"escrita direta";
        let mut buf: Vec<u8> = Vec::new();
        write_frame(&mut buf, payload).unwrap();
        let via_encode = encode_frame(payload).unwrap();
        assert_eq!(buf, via_encode);
        // o write_frame NAO chama flush; num Vec<u8> isso nao importa, mas aqui so conferimos
        // que os bytes estao corretos.
    }

    #[test]
    fn frames_concatenados_sao_lidos_em_sequencia() {
        let mut stream: Vec<u8> = Vec::new();
        stream.extend_from_slice(&encode_frame(b"um").unwrap());
        stream.extend_from_slice(&encode_frame(b"").unwrap());
        stream.extend_from_slice(&encode_frame(b"tres!!").unwrap());
        let mut cursor = std::io::Cursor::new(stream);
        let (p1, _) = read_frame_with_size(&mut cursor).unwrap();
        let (p2, _) = read_frame_with_size(&mut cursor).unwrap();
        let (p3, _) = read_frame_with_size(&mut cursor).unwrap();
        assert_eq!(p1, b"um");
        assert_eq!(p2, b"");
        assert_eq!(p3, b"tres!!");
    }

    #[test]
    fn frame_de_payload_vazio() {
        let frame = encode_frame(b"").unwrap();
        assert_eq!(frame, vec![0, 0, 0, 0, 0, 0, 0, 0]);
        let mut cursor = std::io::Cursor::new(frame);
        assert_eq!(read_frame(&mut cursor).unwrap(), b"");
    }
}
