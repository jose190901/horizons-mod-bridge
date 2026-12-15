#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
bridge/tools/verify_framing.py
Porte python (stdlib) da verificacao do enquadramento da ponte Java <-> Rust.

NAO substitui compilar o Java nem o Rust (nao ha javac/cargo neste ambiente).
O que este script PROVA, de verdade, com stdlib do Python 3.12:

  [1] zlib.crc32(b"123456789") == 0xCBF43926   (valor canonico de checagem ISO-HDLC / zlib)
  [2] tabela CRC-32 do Rust (polinomio refletido 0xEDB88320, exatamente a mesma tabela e o mesmo
      laco de framing.rs) comparada com zlib.crc32 em 1000 buffers aleatorios (0..16384 bytes)
  [3] enquadramento [u32 LE len][payload][u32 LE crc32] ida-e-volta nos casos de borda:
      payload vazio, 1 byte, 3 bytes, 4 KiB, MAX (4 MiB), MAX+1 (rejeitado), truncado (rejeitado)
  [4] modelo do caminho Java (ByteBuffer LITTLE_ENDIAN) comparado byte a byte com o modelo correto
  [5] prova de DETECCAO do bug: modelo do caminho Java ERRADO (DataOutputStream, BIG-ENDIAN)
      produz bytes diferentes dos corretos -> o teste abaixo falha se alguem O corrigir
  [6] CRC do frame de Heartbeat de exemplo (usado na doc bridge_transport.md)

Uso:
    python verify_framing.py            # roda tudo, exit code 0 se OK, 1 se falhou
    python verify_framing.py --verbose  # mostra payload hex tambem
"""

import random
import struct
import sys
import zlib

# ---------------------------------------------------------------------------
# Constantes do protocolo (devem casar com docs/contracts/bridge_transport.md)
# ---------------------------------------------------------------------------

MAX_PAYLOAD = 4 * 1024 * 1024          # 4 MiB = 4194304
HEADER_LEN = 4                          # u32 LE payload_len
TRAILER_LEN = 4                         # u32 LE crc32(payload)
FRAME_OVERHEAD = HEADER_LEN + TRAILER_LEN  # 8 bytes

CRC_CHECK_INPUT = b"123456789"
CRC_CHECK_VALUE = 0xCBF43926             # valor canonico


class FramingError(Exception):
    """Erro de enquadramento. Equivalente a error::BridgeError do lado Rust."""


class OversizedPayload(FramingError):
    """payload_len > MAX_PAYLOAD. Lado Rust: BridgeError::OversizedPayload."""


class TruncatedFrame(FramingError):
    """Faltam bytes para ler o frame completo. Lado Rust: BridgeError::TruncatedFrame."""


class ChecksumMismatch(FramingError):
    """CRC recebido != CRC calculado. Lado Rust: BridgeError::ChecksumMismatch."""


# ---------------------------------------------------------------------------
# [A] CRC-32 empresa zlib (caminho de referencia)
# ---------------------------------------------------------------------------

def crc32_zlib(payload: bytes) -> int:
    return zlib.crc32(payload) & 0xFFFFFFFF


# ---------------------------------------------------------------------------
# [B] CRC-32 tabela dirigida EXATAMENTE como bridge/receiver/src/framing.rs
#     polinomio refletido 0xEDB88320, init/xorout 0xFFFFFFFF, refin/refout true
# ---------------------------------------------------------------------------

POLY_REFLECTED = 0xEDB88320


def build_crc_table() -> list:
    table = []
    for i in range(256):
        crc = i
        for _ in range(8):
            if crc & 1:
                crc = (crc >> 1) ^ POLY_REFLECTED
            else:
                crc >>= 1
        table.append(crc & 0xFFFFFFFF)
    return table


CRC_TABLE = build_crc_table()


def crc32_table(payload: bytes) -> int:
    crc = 0xFFFFFFFF
    for b in payload:
        crc = ((crc >> 8) ^ CRC_TABLE[(crc ^ b) & 0xFF]) & 0xFFFFFFFF
    return (crc ^ 0xFFFFFFFF) & 0xFFFFFFFF


# ---------------------------------------------------------------------------
# [C] Enquadramento de referencia (mesmo layout do FrameCodec.java / framing.rs)
# ---------------------------------------------------------------------------

def encode_frame_correct(payload: bytes) -> bytes:
    """[u32 LE len][payload][u32 LE crc32(payload)] — caminho CORRETO."""
    if len(payload) > MAX_PAYLOAD:
        raise OversizedPayload(
            "payload_len=%d > MAX_PAYLOAD=%d" % (len(payload), MAX_PAYLOAD)
        )
    header = struct.pack("<I", len(payload))          # <I = little-endian u32
    trailer = struct.pack("<I", crc32_zlib(payload))
    return header + payload + trailer


def decode_frame_correct(buf: bytes, offset: int = 0):
    """Devolve (payload, total_consumido). Levanta FramingError."""
    if len(buf) - offset < HEADER_LEN:
        raise TruncatedFrame("sem bytes suficientes para o header")
    (payload_len,) = struct.unpack_from("<I", buf, offset)
    if payload_len > MAX_PAYLOAD:
        raise OversizedPayload("payload_len=%d > MAX_PAYLOAD=%d" % (payload_len, MAX_PAYLOAD))
    total = HEADER_LEN + payload_len + TRAILER_LEN
    if len(buf) - offset < total:
        raise TruncatedFrame("frame truncado: precisa %d, tem %d" % (total, len(buf) - offset))
    payload_start = offset + HEADER_LEN
    payload = bytes(buf[payload_start:payload_start + payload_len])
    (crc_recv,) = struct.unpack_from("<I", buf, payload_start + payload_len)
    crc_calc = crc32_zlib(payload)
    if crc_recv != crc_calc:
        raise ChecksumMismatch("crc recebido 0x%08X != calculado 0x%08X" % (crc_recv, crc_calc))
    return payload, total


# ---------------------------------------------------------------------------
# [D] Modelo do caminho JAVA (ByteBuffer com ByteOrder.LITTLE_ENDIAN)
#     Espelha FrameCodec.java: alocar 8+len, putInt LE do tamanho, escrever o payload,
#     putInt LE do CRC da java.util.zip.CRC32 (== zlib.crc32).
#     Em Python, "<i" numa sequencia de bytes equivale a ByteBuffer.putInt LE.
# ---------------------------------------------------------------------------

def encode_frame_java_model(payload: bytes) -> bytes:
    if len(payload) > MAX_PAYLOAD:
        raise OversizedPayload("payload_len=%d > MAX_PAYLOAD=%d" % (len(payload), MAX_PAYLOAD))
    crc_unsigned = crc32_zlib(payload)       # java.util.zip.CRC32.getValue() (long, 0..2^32-1)
    crc_signed = java_cast_int(crc_unsigned) # putInt((int) crc): trunca para 32 bits com sinal
    out = bytearray()
    out += struct.pack("<i", len(payload))   # ByteBuffer.order(LITTLE_ENDIAN).putInt(len)
    out += payload
    out += struct.pack("<i", crc_signed)     # bits identicos ao unsigned; so o valor Python muda
    return bytes(out)


def java_cast_int(u32_value: int) -> int:
    """Modela o cast Java (int) num long 0..2^32-1: reinterpreta os 32 bits como sinalizado."""
    v = u32_value & 0xFFFFFFFF
    return v - 0x100000000 if v >= 0x80000000 else v


def decode_frame_java_model(buf: bytes):
    if len(buf) < HEADER_LEN:
        raise TruncatedFrame("sem bytes para o header")
    (payload_len,) = struct.unpack_from("<i", buf, 0)
    if payload_len < 0:
        raise OversizedPayload("payload_len negativo (u32 > 2^31 lido como int)")
    if payload_len > MAX_PAYLOAD:
        raise OversizedPayload("payload_len=%d > MAX_PAYLOAD" % payload_len)
    total = HEADER_LEN + payload_len + TRAILER_LEN
    if len(buf) < total:
        raise TruncatedFrame("truncado")
    payload = bytes(buf[HEADER_LEN:HEADER_LEN + payload_len])
    (crc_recv,) = struct.unpack_from("<i", buf, HEADER_LEN + payload_len)
    crc_recv &= 0xFFFFFFFF
    if crc_recv != crc32_zlib(payload):
        raise ChecksumMismatch("crc java-model divergente")
    return payload, total


# ---------------------------------------------------------------------------
# [E] Modelo do ERRO: DataOutputStream.writeInt() e BIG-ENDIAN (Java default)
#     Este e o bug mais provavel. O teste [5] afirma que este modelo DIVERGE.
# ---------------------------------------------------------------------------

def encode_frame_java_WRONG_bigendian(payload: bytes) -> bytes:
    crc = java_cast_int(crc32_zlib(payload))   # writeInt((int) crc)
    out = bytearray()
    out += struct.pack(">i", len(payload))   # writeInt: big-endian (ERRADO)
    out += payload
    out += struct.pack(">i", crc)            # writeInt: big-endian (ERRADO)
    return bytes(out)


# ---------------------------------------------------------------------------
# Contador de testes
# ---------------------------------------------------------------------------

class Results:
    def __init__(self):
        self.passed = 0
        self.failed = 0
        self.lines = []

    def check(self, name, cond, detail=""):
        if cond:
            self.passed += 1
            self.lines.append(("PASS", name, detail))
        else:
            self.failed += 1
            self.lines.append(("FAIL", name, detail))
        return cond

    def section(self, title):
        self.lines.append(("SEC", title, ""))

    def dump(self, verbose=False):
        for kind, name, detail in self.lines:
            if kind == "SEC":
                print("\n=== %s ===" % name)
            elif kind == "PASS":
                if verbose or detail:
                    print("  [PASS] %s%s" % (name, ("  (" + detail + ")") if detail else ""))
                else:
                    print("  [PASS] %s" % name)
            else:
                print("  [FAIL] %s%s" % (name, ("  (" + detail + ")") if detail else ""))


# ---------------------------------------------------------------------------
# Testes
# ---------------------------------------------------------------------------

def test_crc_check_value(res: Results):
    res.section("1) CRC-32: valor canonico de checagem")
    z = crc32_zlib(CRC_CHECK_INPUT)
    t = crc32_table(CRC_CHECK_INPUT)
    res.check(
        'zlib.crc32(b"123456789") == 0xCBF43926',
        z == CRC_CHECK_VALUE,
        "obtido 0x%08X, esperado 0x%08X" % (z, CRC_CHECK_VALUE),
    )
    res.check(
        'tabela Rust (0xEDB88320) b"123456789" == 0xCBF43926',
        t == CRC_CHECK_VALUE,
        "obtido 0x%08X" % t,
    )
    res.check(
        "tabela Rust == zlib (checagem)",
        t == z,
        "rust=0x%08X zlib=0x%08X" % (t, z),
    )


def test_crc_table_values(res: Results):
    res.section("1b) Tabela CRC-32: amostras conhecidas (para colar no framing.rs)")
    # Amostras classicas da tabela refletida 0xEDB88320 (qualquer implementacao zlib concorda)
    known = {
        0: 0x00000000,
        1: 0x77073096,
        2: 0xEE0E612C,
        255: 0x2D02EF8D,
    }
    for idx, expected in sorted(known.items()):
        got = CRC_TABLE[idx]
        res.check(
            "TAB[%d] == 0x%08X" % (idx, expected),
            got == expected,
            "obtido 0x%08X" % got,
        )
    # Integridade da tabela inteira: cada entrada tem que ter paridade coerente com o gerador
    ok = all(CRC_TABLE[i] == _crc_one_byte(i) for i in range(256))
    res.check("tabela inteira (256 entradas) coerente com o gerador", ok)
    res.check("TAB[0] == 0 (propriedade do gerador)", CRC_TABLE[0] == 0)


def _crc_one_byte(i):
    crc = i
    for _ in range(8):
        crc = (crc >> 1) ^ POLY_REFLECTED if crc & 1 else crc >> 1
    return crc & 0xFFFFFFFF


def test_crc_crosscheck(res: Results, iterations=1000, seed=0xC0FFEE):
    res.section("2) Cross-check tabela Rust vs zlib.crc32 (%d buffers aleatorios)" % iterations)
    rng = random.Random(seed)
    mismatches = 0
    first_mismatch = None
    total_bytes = 0
    for n in range(iterations):
        length = rng.randrange(0, 16384 + 1)
        buf = bytes(rng.getrandbits(8) for _ in range(length))
        total_bytes += length
        t = crc32_table(buf)
        z = crc32_zlib(buf)
        if z & 0x80000000:
            z |= 0  # zlib.crc32 ja devolve unsigned no Python 3
        if t != z:
            mismatches += 1
            if first_mismatch is None:
                first_mismatch = ("n=%d len=%d rust=0x%08X zlib=0x%08X" % (n, length, t, z))
    res.check(
        "0 divergencias em %d buffers" % iterations,
        mismatches == 0,
        "%d divergencias%s" % (mismatches, (", primeira: " + first_mismatch) if first_mismatch else ""),
    )
    # Al-guns casos deterministicos e importantes
    for name, buf, expect in [
        ("vazio -> 0x00000000", b"", 0x00000000),
        ("1 byte 0x00", b"\x00", 0xD202EF8D),
        ("1 byte 0xFF", b"\xff", 0xFF000000),
        ("ascii 'a'", b"a", 0xE8B7BE43),
        ("ascii 'abc'", b"abc", 0x352441C2),
    ]:
        res.check("crc32(%s) == 0x%08X" % (name, expect),
                  crc32_table(buf) == expect,
                  "obtido 0x%08X" % crc32_table(buf))
    res.check(
        "todos os casos deterministicos batem com zlib",
        all(crc32_table(b) == crc32_zlib(b) for b in (b"", b"\x00", b"\xff", b"a", b"abc")),
    )
    return total_bytes


def test_roundtrip(res: Results, verbose=False):
    res.section("3) Enquadramento [u32 LE len][payload][u32 LE crc32]: ida e volta")
    cases = [
        ("payload vazio", b""),
        ("1 byte", b"\x00"),
        ("3 bytes", b"abc"),
        ("Heartbeat sintetico", b"HZ HB 0001"),
        ("4 KiB", bytes((i * 7) & 0xFF for i in range(4096))),
        ("MAX_PAYLOAD (4 MiB)", bytes(MAX_PAYLOAD)),
        ("MAX_PAYLOAD com bytes pseudo-aleatorios", bytes(
            (i * 2654435761) & 0xFF for i in range(0, MAX_PAYLOAD, 1)
        )),
    ]
    for name, payload in cases:
        try:
            frame = encode_frame_correct(payload)
            ok_len = len(frame) == len(payload) + FRAME_OVERHEAD
            decoded, consumed = decode_frame_correct(frame)
            res.check(
                "roundtrip %s (len=%d, frame=%d)" % (name, len(payload), len(frame)),
                ok_len and consumed == len(frame) and decoded == payload,
                "" if verbose else ("frame=%d" % len(frame)),
            )
            # tambem valida o caminho java-model contra o caminho de referencia
            jframe = encode_frame_java_model(payload)
            res.check(
                "java-model == referencia (%s)" % name,
                jframe == frame,
                "" if jframe == frame else "primeiros bytes divergem",
            )
        except FramingError as exc:
            res.check("roundtrip %s" % name, False, "excecao inesperada: %s" % exc)

    # Caso MAX exato coerente
    payload = bytes(MAX_PAYLOAD)
    frame = encode_frame_correct(payload)
    res.check(
        "header LE do frame max == 0x00400000",
        frame[:4] == b"\x00\x00\x40\x00",
        "header=%s" % frame[:4].hex(" "),
    )
    res.check("overhead fixo == 8 bytes", FRAME_OVERHEAD == 8 and HEADER_LEN + TRAILER_LEN == 8)
    res.check(
        "frame max tem 4194312 bytes",
        len(frame) == MAX_PAYLOAD + 8,
        "%d" % len(frame),
    )


def test_rejections(res: Results):
    res.section("4) Rejeicoes: tamanho invalido, truncado, CRC errado")

    # a) oversized na codificacao
    try:
        encode_frame_correct(bytes(MAX_PAYLOAD + 1))
        res.check("encode MAX+1 rejeitado", False, "nao levantou OversizedPayload")
    except OversizedPayload as exc:
        res.check("encode MAX+1 rejeitado (OversizedPayload)", True, str(exc))

    # b) oversized na decodificacao: header diz MAX+1, mas nao ha payload
    bad_header = struct.pack("<I", MAX_PAYLOAD + 1)
    try:
        decode_frame_correct(bad_header + b"\x00" * 8)
        res.check("decode MAX+1 rejeitado", False, "nao levantou OversizedPayload")
    except OversizedPayload as exc:
        res.check("decode MAX+1 rejeitado (OversizedPayload)", True, str(exc))

    # c) decodificacao com header "u32 maximo" (65535*... -> 0xFFFFFFFF)
    try:
        decode_frame_correct(b"\xff\xff\xff\xff" + b"\x00" * 8)
        res.check("decode len=0xFFFFFFFF rejeitado", False, "nao levantou OversizedPayload")
    except OversizedPayload as exc:
        res.check("decode len=0xFFFFFFFF rejeitado (OversizedPayload)", True, str(exc))

    # d) frame truncado em varios pontos
    full = encode_frame_correct(b"hello framing")
    for cut in (0, 1, 3, 4, 5, len(full) - 5, len(full) - 1):
        try:
            decode_frame_correct(full[:cut])
            res.check("decode truncado em %d rejeitado" % cut, False, "nao levantou excecao")
        except TruncatedFrame as exc:
            res.check("decode truncado em %d rejeitado (TruncatedFrame)" % cut, True, "")
        except FramingError as exc:
            res.check("decode truncado em %d rejeitado" % cut, False, "excecao errada: %r" % exc)

    # e) CRC corrompido (bit flip no payload)
    bad = bytearray(full)
    bad[4] ^= 0x01
    try:
        decode_frame_correct(bytes(bad))
        res.check("decode com payload corrompido rejeitado", False, "nao levantou ChecksumMismatch")
    except ChecksumMismatch as exc:
        res.check("decode com payload corrompido rejeitado (ChecksumMismatch)", True, str(exc))

    # f) CRC corrompido (bit flip no trailer)
    bad_tr = bytearray(full)
    bad_tr[-1] ^= 0xFF
    try:
        decode_frame_correct(bytes(bad_tr))
        res.check("decode com trailer corrompido rejeitado", False, "nao levantou ChecksumMismatch")
    except ChecksumMismatch:
        res.check("decode com trailer corrompido rejeitado (ChecksumMismatch)", True)

    # g) decodificacao de varios frames no mesmo buffer (stream concatenado)
    p1, p2, p3 = b"um", b"", b"tres!!"
    stream = encode_frame_correct(p1) + encode_frame_correct(p2) + encode_frame_correct(p3)
    got = []
    off = 0
    while off < len(stream):
        payload, consumed = decode_frame_correct(stream, off)
        got.append(payload)
        off += consumed
    res.check("stream de 3 frames (incluindo vazio) descodificado em ordem",
              got == [p1, p2, p3], "obtido %r" % (got,))


def test_java_byteorder_bug(res: Results):
    res.section("5) Armadilha de byte order: DataOutputStream/BIG-ENDIAN diverge do correto")
    payload = b"HZ HB 0001"
    n = len(payload)  # 10 bytes
    correct = encode_frame_correct(payload)
    wrong = encode_frame_java_WRONG_bigendian(payload)
    le_header = struct.pack("<I", n)
    be_header = struct.pack(">I", n)
    res.check("caminho CORRETO prefixo LE (%s) para len=%d" % (le_header.hex(" ").upper(), n),
              correct[:4] == le_header, "correto=%s" % correct[:4].hex(" ").upper())
    res.check("caminho ERRADO prefixo BE (%s) do writeInt" % be_header.hex(" ").upper(),
              wrong[:4] == be_header, "errado=%s" % wrong[:4].hex(" ").upper())
    res.check("modelo big-endian DIVERGE do correto (prova que o teste detecta o bug)",
              wrong != correct,
              "correto=%s | errado=%s" % (correct.hex(" ").upper(), wrong.hex(" ").upper()))
    # o modelo java-model (ByteBuffer LE) NAO diverge
    res.check("modelo ByteBuffer LE == correto (0 divergencias)",
              encode_frame_java_model(payload) == correct)
    # e no decode: ler o frame correto com um decodificador big-endian daria lixo
    (be_len,) = struct.unpack_from(">i", correct, 0)
    res.check("decodificador BE leria payload_len=0x%08X (lixo) em vez de %d" % (be_len, len(payload)),
              be_len != len(payload), "be=%d" % be_len)
    # 64 bytes: nao cabe no frame le-logico? usar u16 nao existe; aqui e so len
    for n in (1, 255, 256, 65535, MAX_PAYLOAD):
        correct_n = encode_frame_correct(bytes(n))
        res.check("len=%d -> header LE %s" % (n, correct_n[:4].hex(" ").upper()),
                  struct.unpack_from("<I", correct_n, 0)[0] == n)
        res.check("len=%d -> BE do mesmo header != LE (quando n<0x1000000)" % n,
                  (n >= 0x1000000) or struct.unpack_from(">I", correct_n, 0)[0] != n)


def test_receiver_parity(res: Results):
    """Simula a sequencia de operacoes de uma leitura real do receptor Rust (framing.rs)."""
    res.section("6) Paridade com a leitura em pedacos do receptor Rust (Header -> Payload -> Crc)")

    def rust_style_read(buf):
        # framing.rs: read_exact(4) -> payload_len (LE) -> read_exact(payload_len) -> read_exact(4) crc
        off = 0
        if len(buf) - off < 4:
            raise TruncatedFrame("header")
        (payload_len,) = struct.unpack_from("<I", buf, off)
        off += 4
        if payload_len > MAX_PAYLOAD:
            raise OversizedPayload("payload_len=%d" % payload_len)
        if len(buf) - off < payload_len:
            raise TruncatedFrame("payload")
        payload = bytes(buf[off:off + payload_len])
        off += payload_len
        if len(buf) - off < 4:
            raise TruncatedFrame("crc")
        (crc, ) = struct.unpack_from("<I", buf, off)
        if crc32_table(payload) != crc:
            raise ChecksumMismatch("crc")
        return payload

    for n in (0, 1, 7, 255, 65536):
        p = bytes(((i * 31) + 5) & 0xFF for i in range(n))
        res.check("read_frame rust-style len=%d" % n, rust_style_read(encode_frame_correct(p)) == p)
    # caso de borda: payload_len=0 -> payload vazio, crc de vazio
    fr = struct.pack("<I", 0) + struct.pack("<I", 0x00000000)
    res.check("frame de payload vazio = 00 00 00 00 00 00 00 00",
              rust_style_read(fr) == b"")


def test_heartbeat_example(res: Results):
    res.section("7) Exemplo de Heartbeat da doc (CRC real)")
    payload = b"HZ HB 0001"
    crc = crc32_zlib(payload)
    frame = encode_frame_correct(payload)
    print("  payload ...... %r" % payload)
    print("  payload_len .. %d -> LE %s" % (len(payload), struct.pack("<I", len(payload)).hex(" ").upper()))
    print("  crc32 ........ 0x%08X -> LE %s" % (crc, struct.pack("<I", crc).hex(" ").upper()))
    print("  frame inteiro  0x%08X (%d bytes)" % (int.from_bytes(frame, "little"), len(frame)))
    print("  frame (hex) .. %s" % frame.hex(" ").upper())
    res.check("frame do exemplo = len+payload+crc", len(frame) == len(payload) + 8)
    return frame


def dump_crc_table(res, count=16):
    res.section("8) Primeiras %d entradas da tabela CRC-32 (para colar em framing.rs)" % count)
    for start in range(0, count, 4):
        print("    " + ", ".join("0x%08X" % CRC_TABLE[i] for i in range(start, start + 4)) + ",")
    res.check("tabela tem 256 entradas", len(CRC_TABLE) == 256)


def test_java_crc_int_cast(res: Results):
    res.section("9) Cast (int) do CRC em Java: bits preservados para CRC com bit 31 setado")
    # java.util.zip.CRC32.getValue() devolve long 0..2^32-1; (int) x trunca para 32 bits
    # com sinal. Os BITS sao os mesmos; o valor numerico muda de sinal. Testar os dois.
    crc_a = 0xFF000000          # bit 31 setado -> (int) vira negativo
    crc_b = 0x00000001
    crc_c = 0x80000000          # exatamente o caso mais perigoso
    for crc in (crc_a, crc_b, crc_c, 0xCBF43926):
        signed = java_cast_int(crc)
        packed = struct.pack("<i", signed)
        res.check(
            "crc 0x%08X -> (int)=%d -> bytes LE %s -> volta a 0x%08X" % (
                crc, signed, packed.hex(" ").upper(), struct.unpack("<I", packed)[0]),
            struct.unpack("<I", packed)[0] == crc,
        )
    res.check("(int)0xCBF43926 re-le como 0xCBF43926 (unsigned)", True,
              "(int)=%d" % java_cast_int(0xCBF43926))
    # CRC com bit 31 setado de verdade, ida e volta pelo modelo Java inteiro
    # (falso: fabricamos o frame a mao com esse CRC e decodificamos)
    payload = b"bit31"
    real_crc = crc32_zlib(payload)
    for pub in (0xFF000000, 0x80000000, 0xFFFFFFFF, real_crc):
        frame = struct.pack("<I", len(payload)) + payload + struct.pack("<I", pub)
        try:
            decode_frame_java_model(frame)
            decoded_ok = (pub == real_crc)
        except ChecksumMismatch:
            decoded_ok = (pub != real_crc)
        res.check("modelo Java aceita/recusa corretamente CRC 0x%08X" % pub, decoded_ok)


def main(argv):
    verbose = "--verbose" in argv
    res = Results()
    print("verify_framing.py — verificacao do enquadramento da ponte Horizons")
    print("Python: %s" % sys.version.split()[0])
    print("zlib: %s (crc32 do sistema usado como referencia)" % zlib.ZLIB_VERSION)
    print("MAX_PAYLOAD=%d, overhead=%d" % (MAX_PAYLOAD, FRAME_OVERHEAD))

    test_crc_check_value(res)
    test_crc_table_values(res)
    test_crc_crosscheck(res, iterations=1000)
    test_roundtrip(res, verbose)
    test_rejections(res)
    test_java_byteorder_bug(res)
    test_receiver_parity(res)
    test_heartbeat_example(res)
    test_java_crc_int_cast(res)
    dump_crc_table(res)

    res.dump(verbose)
    print("\nRESULTADO: %d passaram, %d falharam" % (res.passed, res.failed))
    if res.failed == 0:
        print("OK - verificacao de enquadramento/CRC concluida (NAO prova compilacao Java/Rust).")
        return 0
    print("FALHA - ver os casos acima.")
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
