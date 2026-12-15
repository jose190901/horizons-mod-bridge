#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
bridge/tools/verify_rust_tables.py
Verificacao ESTATICA (sem cargo) dos trechos criticos do receptor Rust.

O que faz: le `bridge/receiver/src/framing.rs`, extrai (por regex) a constante do polinomio e a
estrutura do `const fn build_crc32_table()`, confere que a estrutura e a esperada, e reproduz o
algoritmo em Python comparando com `zlib.crc32` em buffers aleatorios.

Nao substitui `cargo test`. Prova que o ALGORITMO descrito no arquivo (polinomio refletido
0xEDB88320, 8 iteracoes por byte, acumulador 0xFFFFFFFF, xorout final) e o CRC-32/zlib. Se
alguem trocar o polinomio, o numero de bits ou os iniciais no Rust, este script FALHA.

Uso:
    python verify_rust_tables.py
"""

import random
import re
import sys
from pathlib import Path

RAIZ = Path(__file__).resolve().parent.parent  # bridge/
FRAMING_RS = RAIZ / "receiver" / "src" / "framing.rs"
PROTO_RS = RAIZ / "receiver" / "src" / "proto.rs"

import zlib

falhas = []
passes = []


def check(nome, cond, detalhe=""):
    if cond:
        passes.append(nome)
        print("  [PASS] %s%s" % (nome, ("  (" + detalhe + ")") if detalhe else ""))
    else:
        falhas.append(nome)
        print("  [FAIL] %s%s" % (nome, ("  (" + detalhe + ")") if detalhe else ""))


def strip_rust_comments(texto):
    """Remove comentarios de linha (//) e de bloco (/* */) de Rust, preservando strings simples.

    Necessario porque os proprios comentarios de framing.rs citam `to_ne_bytes` como exemplo
    PROIBIDO; so a ocorrencia em codigo conta. Heuristica conservadora: descarta conteudo
    entre aspas duplas da analise (nao ha strings relevantes para esta checagem).
    """
    out = []
    i = 0
    n = len(texto)
    while i < n:
        if texto.startswith("//", i):
            j = texto.find("\n", i)
            i = n if j == -1 else j
            continue
        if texto.startswith("/*", i):
            j = texto.find("*/", i + 2)
            i = n if j == -1 else j + 2
            continue
        if texto[i] == '"':
            # pula a string literal (com escapes simples)
            i += 1
            while i < n and texto[i] != '"':
                if texto[i] == "\\":
                    i += 1
                i += 1
            i += 1
            out.append('""')
            continue
        out.append(texto[i])
        i += 1
    return "".join(out)


def main():
    print("verify_rust_tables.py — verificacao estatica dos trechos criticos do Rust")
    if not FRAMING_RS.exists():
        print("  [FAIL] %s nao encontrado" % FRAMING_RS)
        return 1
    src = FRAMING_RS.read_text(encoding="utf-8")
    # Analise de endianness roda sobre o codigo SEM comentarios/strings, para nao confundir
    # a mencao proibitiva em comentario com uso real.
    code = strip_rust_comments(src)

    print("\n=== A) framing.rs: constante do polinomio CRC-32 ===")
    m = re.search(r"const\s+CRC32_POLY_REFLECTED\s*:\s*u32\s*=\s*0x([0-9A-Fa-f_]+)\s*;", src)
    if not m:
        check("declaracao de CRC32_POLY_REFLECTED encontrada", False)
        poly = None
    else:
        texto = m.group(1).replace("_", "")
        poly = int(texto, 16)
        check("declaracao de CRC32_POLY_REFLECTED encontrada", True, "0x%s" % texto.upper())
        check("polinomio refletido == 0xEDB88320", poly == 0xEDB88320, "obtido 0x%08X" % poly)

    print("\n=== B) framing.rs: estrutura do const fn build_crc32_table ===")
    # extrai o corpo da funcao
    mfun = re.search(r"const\s+fn\s+build_crc32_table\s*\(\s*\)\s*->\s*\[u32\s*;\s*256\]\s*\{(.*?)\n\}\n",
                     src, re.DOTALL)
    if not mfun:
        check("const fn build_crc32_table com assinatura [u32; 256] encontrada", False)
        body = ""
    else:
        body = mfun.group(1)
        check("const fn build_crc32_table com assinatura [u32; 256] encontrada", True)
        check("usa `let mut table = [0u32; 256]`", "let mut table = [0u32; 256]" in body)
        check("laco externo cobre 256 entradas", re.search(r"while\s+i\s*<\s*256", body) is not None)
        check("laco interno de 8 bits", re.search(r"while\s+bit\s*<\s*8", body) is not None)
        check("condicao `crc & 1 != 0` presente", re.search(r"crc\s*&\s*1\s*!=\s*0", body) is not None)
        check("ramo de shift-xor com o polinomio presente",
              re.search(r"\(crc\s*>>\s*1\)\s*\^\s*CRC32_POLY_REFLECTED", body) is not None)
        check("ramo de shift simples presente", re.search(r"else\s*\{\s*crc\s*>>=\s*1", body, re.DOTALL) is not None)
        check("tabela preenchida por indice `table[i] = crc`", "table[i] = crc" in body)

    print("\n=== C) framing.rs: laco de crc32() ===")
    mfun2 = re.search(r"pub\s+fn\s+crc32\s*\(data:\s*&\[u8\]\)\s*->\s*u32\s*\{(.*?)\n\}\n", src, re.DOTALL)
    if not mfun2:
        check("fn crc32(&[u8]) -> u32 encontrada", False)
        cbody = ""
    else:
        cbody = mfun2.group(1)
        check("fn crc32(&[u8]) -> u32 encontrada", True)
        check("acumulador inicializado em 0xFFFF_FFFF", re.search(r"0xFFFF_FFFF", cbody) is not None)
        check("indice = ((crc ^ byte) & 0xFF) as usize",
              re.search(r"\(\s*crc\s*\^\s*byte\s*as\s*u32\s*\)\s*&\s*0xFF", cbody) is not None)
        check("crc = (crc >> 8) ^ CRC32_TABLE[index]",
              re.search(r"\(crc\s*>>\s*8\)\s*\^\s*CRC32_TABLE\[index\]", cbody) is not None)
        check("retorno com xor final 0xFFFF_FFFF", re.search(r"crc\s*\^\s*0xFFFF_FFFF", cbody) is not None)

    print("\n=== D) framing.rs: endianness explicita (LE) ===")
    check("encode usa to_le_bytes para o tamanho",
          re.search(r"\(payload\.len\(\)\s*as\s*u32\)\.to_le_bytes\(\)", src) is not None)
    check("encode usa to_le_bytes para o crc32",
          re.search(r"crc32\(payload\)\.to_le_bytes\(\)", src) is not None)
    check("decode usa from_le_bytes para o tamanho",
          re.search(r"u32::from_le_bytes\(len_buf\)", src) is not None)
    check("decode usa from_le_bytes para o crc32",
          re.search(r"u32::from_le_bytes\(crc_buf\)", src) is not None)
    check("NAO usa to_ne_bytes/from_ne_bytes (proibido no protocolo)",
          "to_ne_bytes" not in code and "from_ne_bytes" not in code,
          "codigo sem comentarios; ocorrencia so em comentario e' OK")
    check("NAO usa to_be_bytes/from_be_bytes (protocolo e LE)",
          "to_be_bytes" not in code and "from_be_bytes" not in code)
    check("as 4 conversoes LE aparecem no codigo (nao comentadas)",
          len(re.findall(r"(?:to|from)_le_bytes", code)) >= 4,
          "%d ocorrencias em codigo" % len(re.findall(r"(?:to|from)_le_bytes", code)))

    print("\n=== E) framing.rs: validacao de tamanho antes de alocar ===")
    mread = re.search(r"pub\s+fn\s+read_frame<R:\s*Read>\(.*?\n\}", src, re.DOTALL)
    if not mread:
        check("fn read_frame<R: Read> encontrada", False)
        rbody = ""
    else:
        rbody = mread.group(0)
        check("fn read_frame<R: Read> encontrada", True)
        idx_check = rbody.find("if payload_len as usize > MAX_PAYLOAD")
        idx_alloc = rbody.find("vec![0u8; payload_len as usize]")
        check("checagem de MAX_PAYLOAD ocorre ANTES do vec! (sem alocacao gigante)",
              idx_check != -1 and idx_alloc != -1 and idx_check < idx_alloc,
              "ordem: check@%d, alloc@%d" % (idx_check, idx_alloc))
        check("MAX_PAYLOAD == 4 * 1024 * 1024",
              re.search(r"pub\s+const\s+MAX_PAYLOAD\s*:\s*usize\s*=\s*4\s*\*\s*1024\s*\*\s*1024", src) is not None)

    print("\n=== F) framing.rs: teste com o valor de checagem zlib ===")
    check("teste `crc32(b\"123456789\") == 0xCBF4_3926` presente",
          re.search(r'crc32\(b"123456789"\),\s*0xCBF4_3926', src) is not None)

    print("\n=== G) proto.rs: espelha os tipos do .fbs ===")
    if PROTO_RS.exists():
        p = PROTO_RS.read_text(encoding="utf-8")
        for tipo in ["ProtocolVersion", "Hello", "HelloAck", "StateChanged", "Heartbeat",
                     "WorldSnapshot", "InputCommand", "ChatMessage", "Command", "CommandResult",
                     "GameEvent", "ProtocolError", "Vec3", "Transform", "PlayerInfo"]:
            check("tipo %s presente" % tipo, re.search(r"pub\s+struct\s+%s\b" % tipo, p) is not None)
        for variante in ["Starting", "LoadingWorld", "Running", "Paused", "Stopping", "Crashed", "Stopped"]:
            check("HostState::%s presente" % variante, variante in p)
        for variante in ["None", "ProtocolVersionMismatch", "InvalidSessionToken", "MalformedFrame",
                         "RequestTimeout", "HostNotReady", "UnknownCommand", "InternalError"]:
            check("ErrorCode::%s presente" % variante, variante in p)
        check("union MessageBody com 11 variantes",
              len(re.findall(r"MessageBody::(\w+)\(", p)) >= 11)
        check("aviso de que NAO e FlatBuffers presente",
              "NAO sao FlatBuffers" in p or "NAO e FlatBuffers" in p)
    else:
        check("proto.rs encontrado", False)

    print("\n=== H) Reproducao do algoritmo do framing.rs em Python vs zlib (1000 buffers) ===")
    if poly is None or not body:
        check("nao foi possivel reproduzir (polinomio/funcao ausentes)", False)
        return finaliza()

    # Reproduz EXATAMENTE o const fn: 8 iteracoes, condicao no bit 0, shift-xor com `poly`
    def build_table(ponteiro_polinomio):
        tabela = [0] * 256
        for i in range(256):
            crc = i
            for _ in range(8):
                if crc & 1 != 0:
                    crc = (crc >> 1) ^ ponteiro_polinomio
                else:
                    crc >>= 1
            tabela[i] = crc & 0xFFFFFFFF
        return tabela

    tabela = build_table(poly)

    def crc_com_tabela(buf, tabela):
        crc = 0xFFFFFFFF
        for b in buf:
            crc = (crc >> 8) ^ tabela[(crc ^ b) & 0xFF]
        return crc ^ 0xFFFFFFFF

    rng = random.Random(20260101)
    divergencias = 0
    n_total = 1000
    for _ in range(n_total):
        n = rng.randrange(0, 8192 + 1)
        buf = bytes(rng.getrandbits(8) for _ in range(n))
        if crc_com_tabela(buf, tabela) != (zlib.crc32(buf) & 0xFFFFFFFF):
            divergencias += 1
    check("0 divergencias em %d buffers aleatorios vs zlib.crc32" % n_total, divergencias == 0,
          "%d divergencias" % divergencias)
    check('crc("123456789") == 0xCBF43926',
          crc_com_tabela(b"123456789", tabela) == 0xCBF43926,
          "0x%08X" % crc_com_tabela(b"123456789", tabela))
    check('crc("HZ HB 0001") == 0xDE801219 (exemplo da doc)',
          crc_com_tabela(b"HZ HB 0001", tabela) == 0xDE801219,
          "0x%08X" % crc_com_tabela(b"HZ HB 0001", tabela))
    check("tabela[0] == 0", tabela[0] == 0)
    check("tabela[1] == 0x77073096", tabela[1] == 0x77073096, "0x%08X" % tabela[1])
    check("tabela[255] == 0x2D02EF8D", tabela[255] == 0x2D02EF8D, "0x%08X" % tabela[255])

    # contrafactual: se o polinomio estivesse errado, nao bateria
    tabela_errada = build_table(0x04C11DB7)  # polinomio NAO refletido (erro classico)
    check("contrafactual: polinomio nao-refletido 0x04C11DB7 DIVERGE (o teste detecta bobagem)",
          crc_com_tabela(b"123456789", tabela_errada) != 0xCBF43926,
          "0x%08X" % crc_com_tabela(b"123456789", tabela_errada))

    return finaliza()


def finaliza():
    print("\nRESULTADO: %d passaram, %d falharam" % (len(passes), len(falhas)))
    if falhas:
        print("FALHA:")
        for f in falhas:
            print("  - " + f)
        return 1
    print("OK — trechos criticos do Rust conferidos estaticamente (NAO e compilacao).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
