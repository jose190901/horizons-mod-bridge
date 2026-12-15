#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
bridge/tools/verify_handshake_simulation.py
Simula, em Python, o handshake Java <-> Rust ponta a ponta — SEM compilar nem abrir socket.

Objetivo: provar que os DOIS lados sao compativeis no nivel de bytes e no nivel de formato das
mensagens, usando traducoes fieis das implementacoes reais:

  - "java_enc"  : modelo de FrameCodec.encodeFrame (ByteBuffer LE + java.util.zip.CRC32)
  - "java_dec"  : modelo de FrameCodec.readFrameOrNull (montagem manual & 0xFF + shifts)
  - "java_hello": modelo de ProtocolStubs.Hello.encodeProvisional/escape
  - "rust_enc"  : modelo de framing::encode_frame (to_le_bytes explicito)
  - "rust_dec"  : modelo de framing::read_frame (from_le_bytes)
  - "rust_hello": modelo de proto::encode_hello_provisional/escape

Cenario:
  1. Rust monta Hello; Java decodifica e valida token/versao.
  2. Java responde HelloAck(ok); Rust decodifica.
  3. Java responde HelloAck(ok=false, "token"); Rust decodifica e recusa.
  4. Os 4 cruzamentos de framing (java->java, java->rust, rust->java, rust->rust) com o
     MESMO payload devem produzir bytes IDENTICOS.

Uso: python verify_handshake_simulation.py
"""

import struct
import sys
import zlib

MAX_PAYLOAD = 4 * 1024 * 1024
passes, falhas = [], []


def check(nome, cond, detalhe=""):
    if cond:
        passes.append(nome)
        print("  [PASS] %s%s" % (nome, ("  (" + detalhe + ")") if detalhe else ""))
    else:
        falhas.append(nome)
        print("  [FAIL] %s%s" % (nome, ("  (" + detalhe + ")") if detalhe else ""))


# ---------------------------------------------------------------------------
# CRC-32 (comum; zlib e java.util.zip.CRC32 sao a mesma variante)
# ---------------------------------------------------------------------------

def crc32(b):
    return zlib.crc32(b) & 0xFFFFFFFF


class FramingError(Exception):
    pass


# ---------------------------------------------------------------------------
# Lado JAVA (FrameCodec)
# ---------------------------------------------------------------------------

def java_enc(payload):
    """ByteBuffer.allocate(8+len).order(LITTLE_ENDIAN); putInt(len); put(payload); putInt((int)crc)."""
    if len(payload) > MAX_PAYLOAD:
        raise FramingError("IllegalArgumentException: payload excede MAX_PAYLOAD")
    crc = crc32(payload)
    crc_signed = crc - 0x100000000 if crc >= 0x80000000 else crc  # (int) cast
    return struct.pack("<i", len(payload)) + payload + struct.pack("<i", crc_signed)


def java_dec(buf):
    """readFrameOrNull: le 4 (manual LE), valida, le payload, le 4 (manual LE), compara."""
    if len(buf) < 4:
        raise FramingError("EOF no prefixo")
    b = buf[:4]
    # montagem manual: (b[0]&0xFF) | ((b[1]&0xFF)<<8) | ((b[2]&0xFF)<<16) | ((b[3]&0xFF)<<24)
    v = (b[0] & 0xFF) | ((b[1] & 0xFF) << 8) | ((b[2] & 0xFF) << 16) | ((b[3] & 0xFF) << 24)
    if v >= 0x80000000:
        v -= 0x100000000  # int32 com sinal
    if v < 0 or v > MAX_PAYLOAD:
        raise FramingError("payload_len invalido: %d" % (v & 0xFFFFFFFF))
    total = 8 + v
    if len(buf) < total:
        raise FramingError("frame truncado")
    payload = buf[4:4 + v]
    c = buf[4 + v:8 + v]
    crc_recv = ((c[0] & 0xFF) | ((c[1] & 0xFF) << 8) | ((c[2] & 0xFF) << 16) | ((c[3] & 0xFF) << 24)) & 0xFFFFFFFF
    if crc_recv != crc32(payload):
        raise FramingError("crc divergente: 0x%08X vs 0x%08X" % (crc_recv, crc32(payload)))
    return payload


def java_escape(s):
    return s.replace("%", "%25").replace("|", "%7C")


def java_unescape(s):
    out = []
    i = 0
    while i < len(s):
        ch = s[i]
        if ch == "%" and i + 2 < len(s):
            h1, h2 = s[i + 1], s[i + 2]
            if h1 in "0123456789abcdefABCDEF" and h2 in "0123456789abcdefABCDEF":
                out.append(chr(int(h1 + h2, 16)))
                i += 3
                continue
        out.append(ch)
        i += 1
    return "".join(out)


def java_encode_hello(h):
    # "H|major.minor|role|token|mc|loader"
    return ("H|%d.%d|%s|%s|%s|%s" % (
        h["major"], h["minor"], java_escape(h["role"]), java_escape(h["token"]),
        java_escape(h.get("mc", "")), java_escape(h.get("loader", "")),
    )).encode("utf-8")


def java_decode_hello(payload):
    texto = payload.decode("utf-8")
    partes = texto.split("|")  # Java: split("\\|", -1) equivalente para strings sem vazios no fim
    if len(partes) != 6 or partes[0] != "H":
        raise FramingError("Hello provisorio invalido")
    major, minor = partes[1].split(".")
    return {
        "major": int(major), "minor": int(minor),
        "role": java_unescape(partes[2]), "token": java_unescape(partes[3]),
        "mc": java_unescape(partes[4]), "loader": java_unescape(partes[5]),
    }


def java_encode_ack(a):
    return ("A|%s|%d.%d|%s" % (
        "1" if a["ok"] else "0", a["major"], a["minor"], java_escape(a.get("motivo", "")),
    )).encode("utf-8")


def java_decode_ack(payload):
    texto = payload.decode("utf-8")
    partes = texto.split("|")
    if len(partes) != 4 or partes[0] != "A":
        raise FramingError("HelloAck invalido")
    if partes[1] not in ("0", "1"):
        raise FramingError("HelloAck.ok invalido")
    major, minor = partes[2].split(".")
    return {"ok": partes[1] == "1", "major": int(major), "minor": int(minor),
            "motivo": java_unescape(partes[3])}


# ---------------------------------------------------------------------------
# Lado RUST (framing.rs / proto.rs)
# ---------------------------------------------------------------------------

def rust_enc(payload):
    """encode_frame: to_le_bytes explicito."""
    if len(payload) > MAX_PAYLOAD:
        raise FramingError("OversizedPayload")
    return struct.pack("<I", len(payload)) + payload + struct.pack("<I", crc32(payload))


def rust_dec(buf):
    """read_frame: from_le_bytes; valida antes de alocar."""
    if len(buf) < 4:
        raise FramingError("TruncatedFrame(prefixo)")
    (ln,) = struct.unpack_from("<I", buf, 0)
    if ln > MAX_PAYLOAD:
        raise FramingError("OversizedPayload %d" % ln)
    total = 8 + ln
    if len(buf) < total:
        raise FramingError("TruncatedFrame(payload)")
    payload = buf[4:4 + ln]
    (crc_recv,) = struct.unpack_from("<I", buf, 4 + ln)
    if crc_recv != crc32(payload):
        raise FramingError("ChecksumMismatch")
    return payload


def rust_escape(s):
    return s.replace("%", "%25").replace("|", "%7C")


def rust_unescape(s):
    out = []
    i = 0
    while i < len(s):
        if s[i] == "%" and i + 2 < len(s):
            try:
                out.append(chr(int(s[i + 1:i + 3], 16)))
                i += 3
                continue
            except ValueError:
                pass
        out.append(s[i])
        i += 1
    return "".join(out)


def rust_encode_hello(h):
    return ("H|%d.%d|%s|%s|%s|%s" % (
        h["major"], h["minor"], rust_escape(h["role"]), rust_escape(h["token"]),
        rust_escape(h.get("mc", "")), rust_escape(h.get("loader", "")),
    )).encode("utf-8")


def rust_decode_hello(payload):
    texto = payload.decode("utf-8")
    partes = texto.split("|")
    if len(partes) != 6 or partes[0] != "H":
        raise FramingError("MalformedMessage")
    major, minor = partes[1].split(".")
    return {"major": int(major), "minor": int(minor),
            "role": rust_unescape(partes[2]), "token": rust_unescape(partes[3]),
            "mc": rust_unescape(partes[4]), "loader": rust_unescape(partes[5])}


def rust_decode_ack(payload):
    texto = payload.decode("utf-8")
    partes = texto.split("|")
    if len(partes) != 4 or partes[0] != "A" or partes[1] not in ("0", "1"):
        raise FramingError("MalformedMessage")
    major, minor = partes[2].split(".")
    return {"ok": partes[1] == "1", "major": int(major), "minor": int(minor),
            "motivo": rust_unescape(partes[3])}


# ---------------------------------------------------------------------------
# Cenario
# ---------------------------------------------------------------------------

def main():
    print("verify_handshake_simulation.py — handshake simulado Java <-> Rust\n")

    token = "5f3a9c1e" * 8  # 64 hex
    assert len(token) == 64

    print("=== 1) Framing: os 4 cruzamentos produzem os MESMOS bytes ===")
    payloads = [b"", b"H", b"HZ HB 0001", b"\x00\xFF", bytes(range(256)),
                bytes(1000), b"A" * 65535]
    todos = True
    for p in payloads:
        a = java_enc(p)
        b = rust_enc(p)
        if a != b:
            todos = False
            print("      divergencia len=%d: java=%s rust=%s" % (len(p), a[:8].hex(), b[:8].hex()))
    check("java_enc == rust_enc em %d payloads" % len(payloads), todos)

    # cruzamentos de decode
    ok_cross = True
    for p in payloads:
        for enc_nome, enc in (("java", java_enc), ("rust", rust_enc)):
            frame = enc(p)
            for dec_nome, dec in (("java", java_dec), ("rust", rust_dec)):
                try:
                    volta = dec(frame)
                    if volta != p:
                        ok_cross = False
                        print("      %s->%s divergiu len=%d" % (enc_nome, dec_nome, len(p)))
                except FramingError as e:
                    ok_cross = False
                    print("      %s->%s falhou: %s" % (enc_nome, dec_nome, e))
    check("todos os 4 cruzamentos enc/dec ida-e-volta", ok_cross)

    print("\n=== 2) Handshake feliz: Rust Hello -> Java valida -> Java HelloAck -> Rust valida ===")
    hello_rust = {"major": 1, "minor": 0, "role": "launcher-rust", "token": token,
                  "mc": "", "loader": ""}
    hello_payload = rust_encode_hello(hello_rust)
    frame_rust = rust_enc(hello_payload)

    # Java recebe
    try:
        recebido_payload = java_dec(frame_rust)
        hello_java = java_decode_hello(recebido_payload)
        check("Java decodifica o Hello do Rust", True, "campos: %d" % len(hello_java))
    except FramingError as e:
        check("Java decodifica o Hello do Rust", False, str(e))
        return finaliza()

    check("token preservado", hello_java["token"] == token,
          "java=%s..." % hello_java["token"][:8])
    # validacao do host: major == 1 e token igual
    check("Java aceita o token (MessageDigest.isEqual equivalente)",
          java_unescape(hello_java["token"]) == token)
    check("Java aceita a versao major", hello_java["major"] == 1)
    check("Java ve role correto", hello_java["role"] == "launcher-rust")

    # Java responde
    ack = {"ok": True, "major": 1, "minor": 0, "motivo": ""}
    frame_java = java_enc(java_encode_ack(ack))
    try:
        ack_rust = rust_decode_ack(rust_dec(frame_java))
        check("Rust decodifica o HelloAck do Java", True)
        check("HelloAck.ok == true", ack_rust["ok"])
        check("HelloAck.version == 1.0", ack_rust["major"] == 1 and ack_rust["minor"] == 0)
        check("Rust valida a versao major do ack", ack_rust["major"] == 1)
    except FramingError as e:
        check("Rust decodifica o HelloAck do Java", False, str(e))

    print("\n=== 3) Handshake recusado: HelloAck(ok=false, 'token') ===")
    ack_rec = {"ok": False, "major": 1, "minor": 0, "motivo": "token"}
    frame_rec = java_enc(java_encode_ack(ack_rec))
    try:
        ack_rust2 = rust_decode_ack(rust_dec(frame_rec))
        check("Rust decodifica HelloAck de recusa", True)
        check("ok == false", not ack_rust2["ok"])
        check("motivo == 'token'", ack_rust2["motivo"] == "token")
        # comportamento do receptor Rust (valida_hello_ack): ok=false -> erro HostNotReady
        recusou = not ack_rust2["ok"]
        check("Rust RECUSARIA a conexao com ok=false (fecha sem tentar usar)", recusou)
    except FramingError as e:
        check("Rust decodifica HelloAck de recusa", False, str(e))

    print("\n=== 4) Formato provisorio: Java e Rust produzem o MESMO texto ===")
    casos = [
        {"major": 1, "minor": 0, "role": "launcher-rust", "token": token},
        {"major": 1, "minor": 2, "role": "host-java", "token": "ab" * 32},
        {"major": 1, "minor": 0, "role": "r|x", "token": "ab%cd" + "0" * 59, "mc": "1.20.1", "loader": "fabric"},
        {"major": 2, "minor": 5, "role": "", "token": "00" * 32},
    ]
    for i, h in enumerate(casos):
        j = java_encode_hello(h)
        r = rust_encode_hello(h)
        check("Hello #%d: java_enc == rust_enc" % i, j == r, j.decode())
        # e cada lado decodifica o que o outro escreveu
        hj = java_decode_hello(r)
        hr = rust_decode_hello(j)
        check("Hello #%d: Java decodifica o do Rust e Rust decodifica o do Java" % i,
              hj == hr == {"major": h["major"], "minor": h["minor"], "role": h["role"],
                           "token": h["token"], "mc": h.get("mc", ""), "loader": h.get("loader", "")},
              "role=%r token=%r" % (hj["role"], hj["token"]))

    print("\n=== 5) Casos de borda do handshake ===")
    # token trocado
    hello_errado = dict(hello_rust)
    hello_errado["token"] = "0" * 64
    hj = java_decode_hello(java_dec(rust_enc(rust_encode_hello(hello_errado))))
    check("token errado e' detectado (Java)", not (hj["token"] == token))
    # versao major errada
    hello_v2 = dict(hello_rust)
    hello_v2["major"] = 2
    hj2 = java_decode_hello(java_dec(rust_enc(rust_encode_hello(hello_v2))))
    check("major 2 e' detectado (Java)", hj2["major"] != 1)
    # framing corrompido no meio do fluxo
    frame_bom = rust_enc(rust_encode_hello(hello_rust))
    frame_ruim = bytearray(frame_bom)
    frame_ruim[-1] ^= 0xFF  # corrompe o ultimo byte do CRC
    try:
        java_dec(bytes(frame_ruim))
        check("Java recusa CRC corrompido", False, "nao levantou erro")
    except FramingError:
        check("Java recusa CRC corrompido", True)
    try:
        rust_dec(bytes(frame_ruim))
        check("Rust recusa CRC corrompido", False, "nao levantou erro")
    except FramingError:
        check("Rust recusa CRC corrompido", True)
    # stream de 2 frames (Hello + HelloAck) lido em sequencia
    stream = rust_enc(rust_encode_hello(hello_rust)) + java_enc(java_encode_ack(ack))
    restante = stream
    p1 = java_dec(restante)
    restante = restante[8 + len(p1):]
    p2 = java_dec(restante)
    check("stream Hello+HelloAck lido em sequencia (Java)",
          p1 == rust_encode_hello(hello_rust) and p2 == java_encode_ack(ack))

    print("\n=== 6) Linha READY: formato do host aceito pelo leitor ===")
    porta = 54321
    linha = 'HORIZONS-BRIDGE-READY {"port":%d,"token":"%s"}' % (porta, token)
    import re
    m = re.match(r'^HORIZONS-BRIDGE-READY \{"port":([0-9]{1,5}),"token":"([0-9a-f]{64})"\}$', linha)
    check("linha READY casa com o regex do contrato", bool(m))
    if m:
        check("porta extraida == %d" % porta, int(m.group(1)) == porta)
        check("token extraido == token", m.group(2) == token)
        # o token extraido da linha READY e o que o Rust envia no Hello
        check("token da linha READY == token enviado no Hello do Rust",
              m.group(2) == hello_rust["token"])

    return finaliza()


def finaliza():
    print("\nRESULTADO: %d passaram, %d falharam" % (len(passes), len(falhas)))
    if falhas:
        print("FALHA:")
        for f in falhas:
            print("  - " + f)
        return 1
    print("OK — handshake simulado compativel nos dois sentidos (NAO prova compilacao).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
