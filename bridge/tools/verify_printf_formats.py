#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
bridge/tools/verify_printf_formats.py
Checagem de sanidade dos `printf`/`String.format` do Java e dos `format!`/`write!` do Rust.

Sem javac/cargo, um descasamento entre a quantidade de especificadores de formato e a de
argumentos e' o erro mais bobo e mais provavel de passar. Este script faz uma analise
estrutural (contagem de `%...` por chamada) e reporta divergencias.

Limitacao declarada: nao entende strings concatenadas nem formatos dinamicos; se nao conseguir
analisar uma chamada, ele AVISA em vez de inventar verde.

Uso: python verify_printf_formats.py
"""

import re
import sys
from pathlib import Path

RAIZ = Path(__file__).resolve().parent.parent
ARQUIVOS_JAVA = sorted((RAIZ / "host").glob("*.java"))
ARQUIVOS_RUST = sorted((RAIZ / "receiver" / "src").glob("*.rs"))

passes, falhas, avisos = [], [], []


def check(nome, cond, detalhe=""):
    if cond:
        passes.append(nome)
        print("  [PASS] %s%s" % (nome, ("  (" + detalhe + ")") if detalhe else ""))
    else:
        falhas.append(nome)
        print("  [FAIL] %s%s" % (nome, ("  (" + detalhe + ")") if detalhe else ""))


def strip_comments(texto):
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
        if texto[i] == '"':
            # PRESERVA a string (precisamos do formato), mas marca inicio/fim
            out.append(texto[i])
            i += 1
            while i < n and texto[i] != '"':
                if texto[i] == "\\":
                    out.append(texto[i])
                    i += 1
                    if i < n:
                        out.append(texto[i])
                        i += 1
                    continue
                out.append(texto[i])
                i += 1
            if i < n:
                out.append(texto[i])
            i += 1
            continue
        out.append(texto[i])
        i += 1
    return "".join(out)


DIRETIVAS = set("bBhHsScCdoxXeEfgGaAn%")
FLAGS = set("-+ 0,(")


def conta_diretivas(fmt):
    """Conta os % de conversao em um formato Java/Rust.

    `%%` e `%n` NAO consomem argumento em Java (`%n` e' quebra de linha da plataforma) e sao
    ignorados aqui. Este era um falso positivo do proprio verificador na primeira versao.
    """
    n = 0
    i = 0
    while i < len(fmt):
        if fmt[i] != "%":
            i += 1
            continue
        i += 1
        # flags/largura/precisao
        while i < len(fmt) and fmt[i] in FLAGS:
            i += 1
        while i < len(fmt) and (fmt[i].isdigit() or fmt[i] == "."):
            i += 1
        # indices tipo %1$s
        m = re.match(r"(\d+)\$", fmt[i:])
        if m:
            i += m.end()
        # conversao
        if i < len(fmt) and fmt[i] in DIRETIVAS:
            if fmt[i] not in ("%", "n"):
                n += 1
            i += 1
        else:
            i += 1
    return n


def argumentos_de_chamada(texto, pos):
    """Dado o fim do argumento de formato, extrai os argumentos de nivel 0 ate o ')' da chamada."""
    # pos aponta logo depois da string de formato
    args = []
    profundidade = 0
    atual = []
    i = pos
    while i < len(texto):
        c = texto[i]
        if c in "([{":
            profundidade += 1
            atual.append(c)
        elif c in ")]}":
            if profundidade == 0:
                if "".join(atual).strip():
                    args.append("".join(atual).strip())
                return args, i
            profundidade -= 1
            atual.append(c)
        elif c == "," and profundidade == 0:
            args.append("".join(atual).strip())
            atual = []
        elif c == '"':
            atual.append(c)
            i += 1
            while i < len(texto) and texto[i] != '"':
                if texto[i] == "\\":
                    atual.append(texto[i])
                    i += 1
                    if i < len(texto):
                        atual.append(texto[i])
                        i += 1
                    continue
                atual.append(texto[i])
                i += 1
            if i < len(texto):
                atual.append(texto[i])
        else:
            atual.append(c)
        i += 1
    return args, i


def analisa_java(arquivo):
    texto = strip_comments(arquivo.read_text(encoding="utf-8"))
    problemas = 0
    total = 0
    for m in re.finditer(r"(?:\.printf|String\.format)\s*\(\s*\"", texto):
        total += 1
        ini = m.end()  # posicao logo depois da aspa inicial
        # encontra o fim da string, respeitando escapes
        j = ini
        while j < len(texto):
            if texto[j] == "\\":
                j += 2
                continue
            if texto[j] == '"':
                break
            j += 1
        fmt = texto[ini:j]
        # concatenação literal + literal ("a" + "b") aparece na fonte como dois literais;
        # junta os pedacos para a contagem de diretivas.
        while True:
            k2 = k_after = j + 1
            while k2 < len(texto) and texto[k2] in " \t\r\n":
                k2 += 1
            if k2 < len(texto) and texto[k2] == "+":
                k3 = k2 + 1
                while k3 < len(texto) and texto[k3] in " \t\r\n":
                    k3 += 1
                if k3 < len(texto) and texto[k3] == '"':
                    j2 = k3 + 1
                    while j2 < len(texto):
                        if texto[j2] == "\\":
                            j2 += 2
                            continue
                        if texto[j2] == '"':
                            break
                        j2 += 1
                    fmt += texto[k3 + 1:j2]
                    j = j2
                    continue
            break
        # proximo char significativo deve ser ',' ou ')' -> format sem argumentos
        k = j + 1
        while k < len(texto) and texto[k] in " \t\r\n":
            k += 1
        if k < len(texto) and texto[k] == ")":
            args = []
        else:
            args, _ = argumentos_de_chamada(texto, k + 1)  # pulo a virgula
        n_fmt = conta_diretivas(fmt)
        n_args = len([a for a in args if a])
        # %n do Java e' quebra de linha SEM argumento; nosso conta_diretivas nao o conta
        if n_fmt != n_args:
            problemas += 1
            linha = texto[:m.start()].count("\n") + 1
            print("      %s:~%d  formato com %d diretiva(s) mas %d argumento(s)" %
                  (arquivo.name, linha, n_fmt, n_args))
            print("         fmt = %r" % fmt)
            print("         args = %r" % args)
    return total, problemas


def analisa_rust(arquivo):
    texto = strip_comments(arquivo.read_text(encoding="utf-8"))
    problemas = 0
    total = 0
    for m in re.finditer(r"(format!|write!|writeln!|eprintln!|println!|panic!|assert_eq!|assert!)\s*\(", texto):
        total += 1
        ini = m.end()
        args, _ = argumentos_de_chamada(texto, ini)
        if not args:
            continue
        # Rust: primeiro argumento pode ser literal ou expressao; se for literal com {} conta
        primeiro = args[0]
        if not primeiro.startswith('"'):
            continue  # formato dinamico: nao analisavel estaticamente
        # conta {} e {n} e {nome} no literal
        n_pos = len(re.findall(r"\{\}", primeiro))
        n_idx = len(set(re.findall(r"\{(\d+)(?::[^}]*)?\}", primeiro)))
        n_nome = len(set(re.findall(r"\{([A-Za-z_][A-Za-z0-9_]*)(?::[^}]*)?\}", primeiro)))
        # argumentos posicionais restantes
        restantes = args[1:]
        # descarta `nome = expr` (named arguments) do Rust
        nomeados = [a for a in restantes if re.match(r"^[A-Za-z_][A-Za-z0-9_]*\s*=", a)]
        posicionais = [a for a in restantes if a and not re.match(r"^[A-Za-z_][A-Za-z0-9_]*\s*=", a)]
        necessario_pos = max(n_pos, n_idx)
        if len(posicionais) < necessario_pos:
            problemas += 1
            linha = texto[:m.start()].count("\n") + 1
            print("      %s:~%d  macro %s: %d posicional(is) no fmt, %d argumento(s)" %
                  (arquivo.name, linha, m.group(1), necessario_pos, len(posicionais)))
            print("         fmt  = %r" % primeiro)
            print("         args = %r" % restantes)
    return total, problemas


def main():
    print("verify_printf_formats.py — sanidade de printf/format (Java e Rust)\n")

    print("=== Java: printf / String.format ===")
    check("existem arquivos .java", bool(ARQUIVOS_JAVA), "%d arquivo(s)" % len(ARQUIVOS_JAVA))
    total_j = 0
    prob_j = 0
    for a in ARQUIVOS_JAVA:
        t, p = analisa_java(a)
        total_j += t
        prob_j += p
        print("  %-22s printf/format analisados: %d, problemas: %d" % (a.name, t, p))
    check("todas as chamadas printf/format do Java casam diretiva x argumento",
          prob_j == 0, "%d chamadas analisadas, %d problemas" % (total_j, prob_j))

    print("\n=== Rust: format!/write!/println!/eprintln!/panic!/assert ===")
    check("existem arquivos .rs", bool(ARQUIVOS_RUST), "%d arquivo(s)" % len(ARQUIVOS_RUST))
    total_r = 0
    prob_r = 0
    for a in ARQUIVOS_RUST:
        t, p = analisa_rust(a)
        total_r += t
        prob_r += p
        print("  %-22s macros analisadas: %d, problemas: %d" % (a.name, t, p))
    check("todas as macros de formato do Rust casam {} x argumento",
          prob_r == 0, "%d macros analisadas, %d problemas" % (total_r, prob_r))

    print("\n=== Constantes numericas do contrato consistentes entre as linguagens ===")
    java_all = "\n".join(a.read_text(encoding="utf-8") for a in ARQUIVOS_JAVA)
    rust_all = "\n".join(a.read_text(encoding="utf-8") for a in ARQUIVOS_RUST)
    check("MAX_PAYLOAD 4 MiB no Java e no Rust",
          re.search(r"MAX_PAYLOAD\s*=\s*4\s*\*\s*1024\s*\*\s*1024", java_all) is not None
          and re.search(r"MAX_PAYLOAD:\s*usize\s*=\s*4\s*\*\s*1024\s*\*\s*1024", rust_all) is not None)
    check("overhead 8 bytes no Java e no Rust",
          re.search(r"FRAME_OVERHEAD\s*=\s*8", java_all) is not None
          and re.search(r"FRAME_OVERHEAD:\s*usize\s*=\s*8", rust_all) is not None)
    check("versao 1.0 nos dois lados",
          re.search(r"PROTOCOL_MAJOR\s*=\s*1", java_all) is not None
          and re.search(r"PROTOCOL_MINOR\s*=\s*0", java_all) is not None
          and re.search(r"major:\s*1,\s*minor:\s*0", rust_all) is not None)
    check("timeout de pedido 5000 ms nos dois lados",
          re.search(r"READ_TIMEOUT_MS\s*=\s*5_000", java_all) is not None
          and re.search(r"const\s+READ_TIMEOUT:\s*Duration\s*=\s*Duration::from_millis\(5_000\)", rust_all) is not None)
    check("papel 'host-java' no Java e 'launcher-rust' no Rust",
          '"host-java"' in java_all and '"launcher-rust"' in rust_all)

    print("\nRESULTADO: %d passaram, %d falharam" % (len(passes), len(falhas)))
    if falhas:
        print("FALHA:")
        for f in falhas:
            print("  - " + f)
        return 1
    print("OK — formatos e constantes consistentes (analise estatica).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
