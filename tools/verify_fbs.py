"""
Verificador estático de docs/contracts/bridge_protocol.fbs.

Motivo: `flatc` NÃO está instalado neste ambiente e não há rede, então o
schema não pode ser compilado. Este script faz a próxima melhor coisa:
valida o subconjunto de FlatBuffers IDL usado pelo contrato, de forma que
erros estruturais (campo duplicado, tipo inexistente, union malformada,
namespace/identificador inválido) sejam pegos sem `flatc`.

NÃO substitui `flatc`. Quando `flatc` existir, rode:
    flatc --rust --java --cpp docs/contracts/bridge_protocol.fbs
e trate a saída dele como autoridade final.

Uso:
    python tools/verify_fbs.py
    python tools/verify_fbs.py docs/contracts/bridge_protocol.fbs
"""
from __future__ import annotations

import re
import sys
from pathlib import Path
from typing import Any

DEFAULT = Path(__file__).resolve().parent.parent / "docs" / "contracts" / "bridge_protocol.fbs"

SCALARS = {
    "bool", "byte", "ubyte", "short", "ushort", "int", "uint",
    "float", "long", "ulong", "double", "string",
}
INT_TYPES = {"byte", "ubyte", "short", "ushort", "int", "uint", "long", "ulong"}

IDENT = r"[A-Za-z_][A-Za-z0-9_]*"
FULL_IDENT = rf"{IDENT}(?:\.{IDENT})*"


def strip_comments(text: str) -> str:
    text = re.sub(r"/\*.*?\*/", "", text, flags=re.S)
    return re.sub(r"//[^\n]*", "", text)


class FbsError(Exception):
    pass


def parse(text: str) -> dict[str, Any]:
    """Parse leve do IDL. Devolve estrutura para permitir checagem semântica."""
    out: dict[str, Any] = {"tables": {}, "structs": {}, "enums": {}, "unions": {}, "root_type": None, "file_identifier": None, "namespace": None, "declaration_order": []}
    body = strip_comments(text)

    m = re.search(rf"namespace\s+({FULL_IDENT})\s*;", body)
    if m:
        out["namespace"] = m.group(1)

    for kind, store in (("table", "tables"), ("struct", "structs")):
        for m in re.finditer(rf"\b{kind}\s+({IDENT})\s*\{{(.*?)\}}", body, flags=re.S):
            name, inner = m.group(1), m.group(2)
            if name in out[store]:
                raise FbsError(f"{kind} duplicada: {name}")
            out[store][name] = [d.strip() for d in inner.split(";") if d.strip()]
            out["declaration_order"].append((kind, name))

    for m in re.finditer(rf"\benum\s+({IDENT})\s*:\s*({IDENT})\s*\{{(.*?)\}}", body, flags=re.S):
        name, base, inner = m.group(1), m.group(2), m.group(3)
        if base not in INT_TYPES:
            raise FbsError(f"enum {name}: tipo base {base!r} nao e inteiro")
        vals: dict[str, int] = {}
        nxt = 0
        for entry in (e.strip() for e in inner.split(",")):
            if not entry:
                continue
            em = re.fullmatch(rf"({IDENT})\s*(?:=\s*(-?\d+))?", entry)
            if not em:
                raise FbsError(f"enum {name}: entrada invalida {entry!r}")
            vname = em.group(1)
            if em.group(2) is not None:
                nxt = int(em.group(2))
            if vname in vals:
                raise FbsError(f"enum {name}: valor duplicado {vname}")
            vals[vname] = nxt
            nxt += 1
        out["enums"][name] = {"base": base, "values": vals}

    for m in re.finditer(rf"\bunion\s+({IDENT})\s*\{{(.*?)\}}", body, flags=re.S):
        name = m.group(1)
        members = [x.strip() for x in m.group(2).split(",") if x.strip()]
        out["unions"][name] = members

    rt = re.search(rf"\broot_type\s+({IDENT})\s*;", body)
    if rt:
        out["root_type"] = rt.group(1)
    fi = re.search(r'\bfile_identifier\s+"([^"]*)"\s*;', body)
    if fi:
        out["file_identifier"] = fi.group(1)
    return out


FIELD_RE = re.compile(rf"^({IDENT})\s*:\s*({FULL_IDENT})\s*(\([^)]*\))?\s*(=\s*[^ ]+)?$")


def check(model: dict[str, Any]) -> list[str]:
    problems: list[str] = []

    if not model["namespace"]:
        problems.append("namespace ausente")
    if not model["root_type"]:
        problems.append("root_type ausente")
    elif model["root_type"] not in model["tables"]:
        problems.append(f"root_type {model['root_type']!r} nao e uma table declarada")

    fi = model["file_identifier"]
    if fi is None:
        problems.append("file_identifier ausente")
    elif not re.fullmatch(r"[\x20-\x7E]{4}", fi):
        problems.append(f"file_identifier deve ter exatamente 4 caracteres ASCII: {fi!r}")

    union_members: set[str] = set()
    for uname, members in model["unions"].items():
        for mem in members:
            if mem not in model["tables"]:
                problems.append(f"union {uname}: membro {mem!r} nao e uma table")
            union_members.add(mem)

    known = set(model["tables"]) | set(model["structs"]) | set(model["enums"]) | set(model["unions"])

    for kind, store in (("table", "tables"), ("struct", "structs")):
        for name, fields in model[store].items():
            seen: set[str] = set()
            for raw in fields:
                fm = FIELD_RE.match(raw)
                if not fm:
                    problems.append(f"{kind} {name}: campo nao parseavel -> {raw!r}")
                    continue
                fname, ftype = fm.group(1), fm.group(2).lstrip(".")
                if fname in seen:
                    problems.append(f"{kind} {name}: campo duplicado {fname!r}")
                seen.add(fname)
                if ftype not in SCALARS and ftype not in known:
                    problems.append(f"{kind} {name}.{fname}: tipo desconhecido {ftype!r}")
                if fm.group(3) and kind == "struct":
                    problems.append(f"{kind} {name}.{fname}: struct nao aceita atributos")
            if kind == "table" and not fields:
                problems.append(f"table {name} vazia (rerifique se e intencional)")

    return problems


def summarize(model: dict[str, Any]) -> None:
    print(f"namespace      : {model['namespace']}")
    print(f"root_type      : {model['root_type']}")
    print(f"file_identifier: {model['file_identifier']}")
    print(f"tables ({len(model['tables'])}): {', '.join(sorted(model['tables']))}")
    print(f"enums  ({len(model['enums'])}): {', '.join(sorted(model['enums']))}")
    print(f"unions ({len(model['unions'])}): " + ", ".join(f"{u}({len(m)})" for u, m in model["unions"].items()))
    total = sum(len(v) for v in model["tables"].values())
    print(f"campos em tables: {total}")


def main(argv: list[str]) -> int:
    path = Path(argv[1]) if len(argv) > 1 else DEFAULT
    if not path.exists():
        print(f"arquivo nao encontrado: {path}")
        return 2
    text = path.read_text(encoding="utf-8")
    try:
        model = parse(text)
    except FbsError as exc:
        print(f"[ERRO DE PARSE] {exc}")
        return 1
    problems = check(model)
    summarize(model)
    print()
    if problems:
        print(f"[HOUVE PROBLEMAS] {len(problems)}:")
        for p in problems:
            print("  -", p)
        return 1
    print("[OK] estrutura do .fbs consistente (semanticamente).")
    print("AVISO: isto NAO substitui `flatc`; a compilacao real segue pendente.")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
