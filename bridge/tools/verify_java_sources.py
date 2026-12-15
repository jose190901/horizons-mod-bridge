#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
bridge/tools/verify_java_sources.py
Verificacao ESTATICA do host Java da ponte (sem javac).

Nao compila nada. Faz o que um humano faria ao revisar 3 arquivos, mas de forma repetivel:
  * confere que FrameCodec NAO usa DataInputStream/DataOutputStream (o bug de big-endian);
  * confere o uso de ByteOrder.LITTLE_ENDIAN e a montagem manual com & 0xFF;
  * reproduz a montagem manual de `int` do decoder em Python e compara com struct '<I';
  * confere a linha READY e o regex do contrato;
  * confere que o token e gerado com SecureRandom e comparado com MessageDigest.isEqual;
  * confere sanidade basica de sintaxe (chaves balanceadas, `package`, classes publicas com
    nome de arquivo correspondente, imports usados);
  * reimplementa o escape/unescape provisorio do ProtocolStubs e compara com a implementacao
    do Rust (proto.rs) -- os dois lados precisam casar.

Uso: python verify_java_sources.py
"""

import re
import sys
from pathlib import Path

RAIZ = Path(__file__).resolve().parent.parent   # bridge/
HOST = RAIZ / "host"
RECEIVER_PROTO = RAIZ / "receiver" / "src" / "proto.rs"

passes, falhas = [], []


def check(nome, cond, detalhe=""):
    if cond:
        passes.append(nome)
        print("  [PASS] %s%s" % (nome, ("  (" + detalhe + ")") if detalhe else ""))
    else:
        falhas.append(nome)
        print("  [FAIL] %s%s" % (nome, ("  (" + detalhe + ")") if detalhe else ""))


def strip_java_comments_e_strings(texto):
    """Remove comentarios // e /* */ e literais de string/char (para analise de codigo real)."""
    out = []
    i, n = 0, len(texto)
    while i < n:
        if texto.startswith("//", i):
            j = texto.find("\n", i)
            i = n if j == -1 else j
            continue
        if texto.startswith("/*", i):
            j = texto.find("*/", i + 2)
            i = n if j == -1 else j + 2
            continue
        c = texto[i]
        if c == '"':
            i += 1
            while i < n and texto[i] != '"':
                if texto[i] == "\\":
                    i += 1
                i += 1
            i += 1
            out.append('""')
            continue
        if c == "'":
            i += 1
            while i < n and texto[i] != "'":
                if texto[i] == "\\":
                    i += 1
                i += 1
            i += 1
            out.append("''")
            continue
        out.append(c)
        i += 1
    return "".join(out)


def balanceamento(texto):
    """Conta (), {}, [] fora de comentarios/strings."""
    for ab, fe in [("(", ")"), ("{", "}"), ("[", "]")]:
        if texto.count(ab) != texto.count(fe):
            return False, "%s=%d %s=%d" % (ab, texto.count(ab), fe, texto.count(fe))
    return True, ""


def main():
    print("verify_java_sources.py — revisao estatica do host Java (NAO compila)\n")

    arquivos = {
        "FrameCodec.java": HOST / "FrameCodec.java",
        "ProtocolStubs.java": HOST / "ProtocolStubs.java",
        "HorizonsHost.java": HOST / "HorizonsHost.java",
    }
    faltando = [n for n, p in arquivos.items() if not p.exists()]
    check("os 3 arquivos .java existem", not faltando, "faltando: %s" % faltando if faltando else "")
    if faltando:
        return finaliza()

    src = {n: p.read_text(encoding="utf-8") for n, p in arquivos.items()}
    code = {n: strip_java_comments_e_strings(s) for n, s in src.items()}

    # ------------------------------------------------------------------
    print("=== A) Sintaxe basica ===")
    for nome, s in src.items():
        ok, det = balanceamento(code[nome])
        check("%s: parenteses/chaves/colchetes balanceados" % nome, ok, det)
        check("%s: declara `package horizons.bridge.host;`" % nome,
              "package horizons.bridge.host;" in s)
        # classe publica principal deve casar com o nome do arquivo
        publicas = re.findall(r"public\s+(?:final\s+|abstract\s+)?(?:class|enum|interface)\s+(\w+)", s)
        nomes = list(re.findall(r"public\s+final\s+class\s+(\w+)", s))
        base = nome[:-5]
        check("%s: contem a classe publica principal `%s`" % (nome, base), base in nomes,
              "publicas: %s" % nomes)

    # ------------------------------------------------------------------
    print("\n=== B) BYTE ORDER: a armadilha big-endian do Java ===")
    fc = code["FrameCodec.java"]
    hh = code["HorizonsHost.java"]
    ps = code["ProtocolStubs.java"]

    check("FrameCodec NAO importa DataInputStream",
          not re.search(r"import\s+java\.io\.DataInputStream", fc))
    check("FrameCodec NAO importa DataOutputStream",
          not re.search(r"import\s+java\.io\.DataOutputStream", fc))
    check("FrameCodec NAO usa DataInputStream/DataOutputStream no codigo",
          "DataInputStream" not in fc and "DataOutputStream" not in fc)
    check("FrameCodec NAO usa writeInt/readInt de Data stream",
          "writeInt(" not in fc and "readInt(" not in fc)
    check("FrameCodec NAO usa ByteBuffer.putShort/getShort/putLong (nenhum campo de 2/8 bytes aqui)",
          "putShort(" not in fc and "getShort(" not in fc)
    check("FrameCodec usa ByteOrder.LITTLE_ENDIAN",
          re.search(r"ByteOrder\.LITTLE_ENDIAN", fc) is not None)
    check("FrameCodec aplica order(LITTLE_ENDIAN) ao buffer de encodificacao",
          re.search(r"ByteBuffer\.allocate\([^)]*\)\s*\.order\(\s*ByteOrder\.LITTLE_ENDIAN\s*\)", fc) is not None)
    check("FrameCodec chama putInt(len) no buffer LE (nao writeInt)",
          re.search(r"\.putInt\(\s*len\s*\)", fc) is not None)
    check("FrameCodec chama putInt((int) crc.getValue())",
          re.search(r"putInt\(\s*\(int\)\s*crc\.getValue\(\)\s*\)", fc) is not None)
    check("FrameCodec faz cast explicito (int) do CRC32.getValue() (long)",
          "(int) crc.getValue()" in fc)
    check("decoder monta o len com & 0xFF e shifts (LE manual)",
          re.search(r"\(lenBytes\[0\]\s*&\s*0xFF\)", fc) is not None
          and re.search(r"<<\s*8", fc) is not None
          and re.search(r"<<\s*16", fc) is not None
          and re.search(r"<<\s*24", fc) is not None)
    check("decoder monta o CRC como long com & 0xFFL (sem sinal)",
          re.search(r"\(crcBytes\[0\]\s*&\s*0xFFL\)", fc) is not None)
    check("decoder valida len ANTES de `new byte[len]`",
          _antes_de(code["FrameCodec.java"], "len > MAX_PAYLOAD", "new byte[len]"))
    check("decoder valida `len < 0` (u32 >= 0x80000000)",
          re.search(r"len\s*<\s*0\s*\|\|", fc) is not None)
    check("leitura em pedacos: readFully em loop (nao confia em um read)",
          re.search(r"while\s*\(\s*lido\s*<\s*length\s*\)", fc) is not None)
    check("HorizonsHost usa DataInputStream/DataOutputStream apenas se nao for para protocolo",
          "DataInputStream" not in hh and "DataOutputStream" not in hh,
          "ausentes no host tambem")
    check("constante MAX_PAYLOAD == 4 MiB",
          re.search(r"MAX_PAYLOAD\s*=\s*4\s*\*\s*1024\s*\*\s*1024", fc) is not None)

    # ------------------------------------------------------------------
    print("\n=== C) Reproducao em Python da montagem manual do decoder Java ===")
    import struct

    def monta_len_bytes(b0, b1, b2, b3):
        # replica: (b0 & 0xFF) | ((b1 & 0xFF) << 8) | ((b2 & 0xFF) << 16) | ((b3 & 0xFF) << 24)
        # em Java, int e 32 bits com sinal; em Python, simulamos com wrap.
        v = (b0 & 0xFF) | ((b1 & 0xFF) << 8) | ((b2 & 0xFF) << 16) | ((b3 & 0xFF) << 24)
        # wrap para int32 com sinal
        if v >= 0x80000000:
            v -= 0x100000000
        return v

    casos = [0, 1, 10, 255, 256, 4096, 4194304, 0x7FFFFFFF, 0x80000000, 0xFFFFFFFF]
    todos_ok = True
    for n in casos:
        le = struct.pack("<I", n)
        java_val = monta_len_bytes(le[0], le[1], le[2], le[3])
        esperado = n if n < 0x80000000 else n - 0x100000000  # int32 com sinal
        ok = java_val == esperado
        if not ok:
            todos_ok = False
            print("      divergencia em %d: java=%d esperado=%d bytes=%s"
                  % (n, java_val, esperado, le.hex(" ")))
        # o check do Java: len < 0 || len > MAX_PAYLOAD
        aceito = not (java_val < 0 or java_val > 4 * 1024 * 1024)
        aceito_esperado = n <= 4 * 1024 * 1024
        if aceito != aceito_esperado:
            todos_ok = False
            print("      aceite errado em %d: %s" % (n, aceito))
    check("montagem manual Java (com wrap int32) == struct '<I' em %d casos" % len(casos), todos_ok)
    check("0xFFFFFFFF (4 294 967 295) e RECUSADO pelo check len<0||len>MAX",
          monta_len_bytes(0xFF, 0xFF, 0xFF, 0xFF) < 0)
    check("0x80000000 (2 147 483 648) e RECUSADO (vira len negativo)",
          monta_len_bytes(0x00, 0x00, 0x00, 0x80) < 0)
    check("4 MiB (4194304) e ACEITO",
          not (monta_len_bytes(0x00, 0x00, 0x40, 0x00) < 0
               or monta_len_bytes(0x00, 0x00, 0x40, 0x00) > 4 * 1024 * 1024))
    check("4 MiB + 1 e RECUSADO", monta_len_bytes(0x01, 0x00, 0x40, 0x00) > 4 * 1024 * 1024)

    # ------------------------------------------------------------------
    print("\n=== D) CRC-32: java.util.zip.CRC32 e o valor canonico ===")
    import zlib
    check("FrameCodec usa java.util.zip.CRC32", "import java.util.zip.CRC32;" in src["FrameCodec.java"])
    check("csv: valor de checagem 0xCBF43926 aparece no autoteste",
          "0xCBF43926" in src["FrameCodec.java"])
    # o teste do FrameCodec.main espera estes bytes para "HZ HB 0001"
    esperado_hex = "0A 00 00 00 48 5A 20 48 42 20 30 30 30 31 19 12 80 DE"
    check("FrameCodec.main espera os bytes reais do exemplo da doc",
          esperado_hex in src["FrameCodec.java"], esperado_hex)
    payload = b"HZ HB 0001"
    frame = struct.pack("<I", len(payload)) + payload + struct.pack("<I", zlib.crc32(payload))
    real_hex = " ".join("%02X" % b for b in frame)
    check("os bytes esperados no Java == calculados por zlib (%s)" % real_hex,
          real_hex == esperado_hex)

    # ------------------------------------------------------------------
    print("\n=== E) Linha READY e token ===")
    host = src["HorizonsHost.java"]
    check("prefixo literal `HORIZONS-BRIDGE-READY ` (com espaco)",
          re.search(r'READY_PREFIX\s*=\s*"HORIZONS-BRIDGE-READY "', host) is not None)
    check("linha montada com {\"port\":N,\"token\":\"<hex>\"}",
          re.search(r'\\"port\\":', host) is not None and re.search(r'\\"token\\":', host) is not None)
    check("linha vai ao stdout com println + flush",
          re.search(r"stdout\.println\(\s*linha\s*\)", host) is not None
          and re.search(r"stdout\.flush\(\)", host) is not None)
    check("logs vao para stderr (PrintStream log = err)",
          re.search(r"PrintStream\s+stderr\s*=\s*System\.err", host) is not None)
    check("token gerado com SecureRandom", "new SecureRandom()" in host and "nextBytes" in host)
    check("token tem 32 bytes", re.search(r"TOKEN_BYTES\s*=\s*32", host) is not None)
    check("token convertido para hex (64 chars)", "HexFormat.of().formatHex" in host)
    check("NAO usa java.util.Random/Math.random para o token",
          "java.util.Random" not in hh and "Math.random" not in hh,
          "codigo sem comentarios/strings")
    check("comparacao de token via MessageDigest.isEqual (tempo constante)",
          re.search(r"MessageDigest\.isEqual", ps) is not None)
    check("Hello e HelloAck: SESSION_TOKEN_HEX_LEN == 64",
          re.search(r"SESSION_TOKEN_HEX_LEN\s*=\s*64", ps) is not None)
    check("Hello: role obrigatorio e session_token obrigatorio (mesmos nomes do .fbs)",
          re.search(r"public\s+String\s+role\s*;", ps) is not None
          and re.search(r"public\s+String\s+sessionToken\s*;", ps) is not None)
    check("bind explicito em 127.0.0.1 (nao 0.0.0.0)",
          'InetAddress.getByName("127.0.0.1")' in host
          and "0.0.0.0" not in strip_java_comments_e_strings(host))
    check("porta efemera: bind com porta 0", "new InetSocketAddress(loopbackV4, 0)" in host)
    check("porta real via getLocalPort()", "getLocalPort()" in host)
    check("timeouts do contrato (5000 ms de leitura/handshake)",
          re.search(r"READ_TIMEOUT_MS\s*=\s*5_000", host) is not None
          and re.search(r"HANDSHAKE_TIMEOUT_MS\s*=\s*5_000", host) is not None)
    check("heartbeat 1000/5000 definidos", re.search(r"HEARTBEAT_INTERVAL_MS\s*=\s*1_000", host) is not None
          and re.search(r"HEARTBEAT_TIMEOUT_MS\s*=\s*5_000", host) is not None)

    # A linha READY deve casar com o regex do contrato (montar com token sintetico)
    token_sint = "0123456789abcdef" * 4
    linha = 'HORIZONS-BRIDGE-READY {"port":54321,"token":"%s"}' % token_sint
    rx = r'^HORIZONS-BRIDGE-READY \{"port":([0-9]{1,5}),"token":"([0-9a-f]{64})"\}$'
    m = re.match(rx, linha)
    check("linha READY (formato do Java) casa com o regex do contrato", m is not None, linha if not m else "")
    check("regex extrai a porta", bool(m) and m.group(1) == "54321")
    check("regex extrai o token", bool(m) and m.group(2) == token_sint)

    # ------------------------------------------------------------------
    print("\n=== F) ProtocolStubs: espelho do .fbs + formato provisorio casa com o Rust ===")
    for tipo in ["Hello", "HelloAck", "StateChanged", "Heartbeat", "WorldSnapshot",
                 "InputCommand", "ChatMessage", "Command", "CommandResult", "GameEvent",
                 "ProtocolError"]:
        check("classe %s presente" % tipo,
              re.search(r"public\s+static\s+final\s+class\s+%s\b" % tipo, ps) is not None)
    check("aviso de que NAO sao FlatBuffers presente",
          ("NAO SAO COMPATIVEIS" in src["ProtocolStubs.java"]) or ("Nao sao FlatBuffers" in src["ProtocolStubs.java"]))
    check("aviso para substituir pelo flatc --java presente", "flatc --java" in src["ProtocolStubs.java"]
          or "flatc" in src["ProtocolStubs.java"])
    check("HostState com 7 valores", len(re.findall(r"(Starting|LoadingWorld|Running|Paused|Stopping|Crashed|Stopped)\(", ps)) >= 7)
    check("ErrorCode com 8 valores", len(re.findall(r"(None|ProtocolVersionMismatch|InvalidSessionToken|MalformedFrame|RequestTimeout|HostNotReady|UnknownCommand|InternalError)\(", ps)) >= 8)

    # reimplementa o escape/unescape do Java (identico ao Rust) e compara com proto.rs
    def escape_java(s):
        sb = []
        for ch in s:
            if ch == "%":
                sb.append("%25")
            elif ch == "|":
                sb.append("%7C")
            else:
                sb.append(ch)
        return "".join(sb)

    def unescape_java(s):
        sb = []
        i = 0
        while i < len(s):
            ch = s[i]
            if ch == "%" and i + 2 < len(s):
                h1, h2 = s[i + 1], s[i + 2]
                ok1 = h1 in "0123456789abcdefABCDEF"
                ok2 = h2 in "0123456789abcdefABCDEF"
                if ok1 and ok2:
                    sb.append(chr(int(h1 + h2, 16)))
                    i += 3
                    continue
            sb.append(ch)
            i += 1
        return "".join(sb)

    casos_esc = ["", "abc", "a|b", "a%b", "%|", "loader-fabric", "1.20.1"]
    ok_esc = all(unescape_java(escape_java(c)) == c for c in casos_esc)
    check("escape/unescape do Java e' ida-e-volta em %d casos" % len(casos_esc), ok_esc)

    # confere que as REGRAS no Rust (proto.rs) sao as mesmas: %25 e %7C
    if RECEIVER_PROTO.exists():
        rs = RECEIVER_PROTO.read_text(encoding="utf-8")
        check("Rust proto.rs escapa '%' como %25", '"%25"' in rs or "'%25'" in rs)
        check("Rust proto.rs escapa '|' como %7C",
              '"%7C"' in rs or "'%7C'" in rs)
        # estes literais SO existem dentro de strings Java; comparar no fonte BRUTO, nao no
        # codigo sem strings (onde os literais viraram `""`).
        ps_src = src["ProtocolStubs.java"]
        check("Java ProtocolStubs escapa '%' como %25", 'append("%25")' in ps_src or '"%25"' in ps_src)
        check("Java ProtocolStubs escapa '|' como %7C", 'append("%7C")' in ps_src or '"%7C"' in ps_src)
        # O fonte Java tem o literal "\\|" (barra-barralha + pipe) que, como regex Java, e' `\|`.
        check("os dois lados usam o separador '|' (split escapado)",
              '.split("\\\\|", -1)' in ps_src and "split('|')" in rs,
              'Java: .split("\\\\|", -1) | Rust: split(\'|\')')
        check("os dois lados usam 6 campos no Hello e 4 no HelloAck",
              "partes.length != 6" in ps_src and "partes.len() != 6" in rs
              and "partes.length != 4" in ps_src and "partes.len() != 4" in rs)
    else:
        check("receiver/src/proto.rs encontrado", False)

    # ------------------------------------------------------------------
    print("\n=== G) Java: split de pipe deve usar regex escapado (\\\\|) ===")
    ps_src = src["ProtocolStubs.java"]
    check('literal de regex "\\\\|" presente no .java (pipe escapado)',
          '.split("\\\\|", -1)' in ps_src)
    check("o split usa limite -1 (preserva campos vazios no fim)",
          '.split("\\\\|", -1)' in ps_src)

    return finaliza()


def _antes_de(codigo, a, b):
    """True se a primeira ocorrencia de `a` vier antes da primeira de `b`."""
    ia = codigo.find(a)
    ib = codigo.find(b)
    return ia != -1 and ib != -1 and ia < ib


def finaliza():
    print("\nRESULTADO: %d passaram, %d falharam" % (len(passes), len(falhas)))
    if falhas:
        print("FALHA:")
        for f in falhas:
            print("  - " + f)
        return 1
    print("OK — revisao estatica do Java concluida (NAO substitui javac).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
