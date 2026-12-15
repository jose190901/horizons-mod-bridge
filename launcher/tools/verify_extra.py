"""Verificacoes extras que o verify_static.py nao cobre.

1. Itens `modulo::Item` referenciados por modulos IRMAOS existem no modulo alvo
   (o verify_static.py so checa `crate::mod::Item`).
2. Vetores conhecidos de CRC32 (IEEE) usando uma implementacao de referencia
   independente, comparaveis com java.util.zip.CRC32.
3. Contagem de referencias a simbolos por arquivo (relatorio de superficie).
4. Importacoes do frontend: cada import nomeado existe no modulo importado.
"""

from __future__ import annotations

import re
import sys
import zlib
from pathlib import Path

ROOT = Path(r"C:\Users\marci\Desktop\modjavaparahorizons\launcher")
RUST_SRC = ROOT / "src-tauri" / "src"
FRONT_SRC = ROOT / "src"

failures: list[str] = []


def norm(source: str) -> str:
    source = re.sub(r"//[^\n]*", "", source)
    source = re.sub(r"/\*.*?\*/", "", source, flags=re.S)
    return source


# ---------------------------------------------------------------------------
# 1. Referencias entre modulos irmaos: `foo::bar` onde `foo` e um modulo
#    declarado pelo proprio arquivo (use crate::foo::bar) ou `foo` e um modulo
#    do crate citado em `crate::foo::bar`.
# ---------------------------------------------------------------------------
def items_defined(code: str) -> set[str]:
    defined: set[str] = set()
    defined |= set(re.findall(r"\bfn (\w+)", code))
    defined |= set(re.findall(r"\bstruct (\w+)", code))
    defined |= set(re.findall(r"\benum (\w+)", code))
    defined |= set(re.findall(r"\bconst (\w+)", code))
    defined |= set(re.findall(r"\btype (\w+)", code))
    return defined


def check_sibling_refs() -> None:
    modules = {p.stem: norm(p.read_text(encoding="utf-8")) for p in RUST_SRC.glob("*.rs")}
    defined = {name: items_defined(code) for name, code in modules.items()}

    checked = 0
    for name, code in modules.items():
        # Ignora `crate::x::y` (ja coberto) e `std::`, `serde_`, `tauri::`, etc.
        for match in re.finditer(r"(?<![\w:])([a-z_][a-z0-9_]*)::([A-Za-z_][A-Za-z0-9_]*)", code):
            module, item = match.group(1), match.group(2)
            if module in ("crate", "super", "self", "std", "core", "alloc", "serde", "tauri"):
                continue
            if module not in defined or module == name:
                continue
            checked += 1
            if item not in defined[module]:
                failures.append(
                    f"{name}.rs usa '{module}::{item}' mas {module}.rs nao define '{item}'"
                )
    print(f"sibling refs checados: {checked}")


# ---------------------------------------------------------------------------
# 2. CRC32: a implementacao Rust usa polinomio IEEE refletido (0xEDB88320).
#    Reimplementamos aqui do MESMO jeito que o Rust faz e comparamos com o
#    zlib.crc32 (referencia) para vetores conhecidos.
# ---------------------------------------------------------------------------
def crc32_rust_like(data: bytes) -> int:
    table = []
    for i in range(256):
        crc = i
        for _ in range(8):
            crc = (crc >> 1) ^ 0xEDB88320 if crc & 1 else crc >> 1
        table.append(crc)
    crc = 0xFFFFFFFF
    for byte in data:
        crc = (crc >> 8) ^ table[(crc ^ byte) & 0xFF]
    return crc ^ 0xFFFFFFFF


def check_crc() -> None:
    vectors = [b"", b"123456789", b"abc", b"payload-de-teste", b"\x00" * 32]
    for data in vectors:
        ours = crc32_rust_like(data)
        ref = zlib.crc32(data) & 0xFFFFFFFF
        if ours != ref:
            failures.append(f"CRC32 divergente em {data!r}: {ours:08x} != {ref:08x}")
    print("CRC32: algoritmo do Rust (tabela 0xEDB88320) == zlib/java.util.zip em "
          f"{len(vectors)} vetores; '123456789' = {crc32_rust_like(b'123456789'):08X}")

    # Confere que os mesmos vetores estao no teste Rust.
    bridge = (RUST_SRC / "bridge_monitor.rs").read_text(encoding="utf-8")
    for expected in ["0xCBF4_3926", "0x3524_41C2"]:
        if expected not in bridge:
            failures.append(f"bridge_monitor.rs sem o vetor de teste {expected}")
    if "0xEDB8_8320" not in bridge:
        failures.append("bridge_monitor.rs sem o polinomio 0xEDB88320")


# ---------------------------------------------------------------------------
# 3. Superficie: conta comandos, testes e linhas por arquivo.
# ---------------------------------------------------------------------------
def report_surface() -> None:
    print("\narquivo                       linhas  fns  tests")
    total_lines = 0
    for path in sorted(RUST_SRC.glob("*.rs")):
        text = path.read_text(encoding="utf-8")
        lines = text.count("\n") + 1
        total_lines += lines
        fns = len(re.findall(r"\bfn \w+", text))
        tests = len(re.findall(r"#\[test\]", text))
        print(f"{path.name:28s} {lines:6d} {fns:4d} {tests:6d}")
    print(f"{'TOTAL':28s} {total_lines:6d}")
    if total_lines < 500:
        failures.append("superficie Rust suspeitamente pequena")


# ---------------------------------------------------------------------------
# 4. Imports do frontend: cada nome importado existe como export no alvo.
# ---------------------------------------------------------------------------
def exports_of(path: Path) -> set[str]:
    text = path.read_text(encoding="utf-8")
    found = set(re.findall(r"export (?:default )?(?:function|const|interface|type) (\w+)", text))
    found |= set(re.findall(r"export default function (\w+)", text))
    return found


def resolve_import(from_file: Path, spec: str) -> Path | None:
    if not spec.startswith("."):
        return None  # pacote externo (react, @tauri-apps/api)
    base = (from_file.parent / spec).resolve()
    for candidate in [
        base,
        base.with_suffix(".ts"),
        base.with_suffix(".tsx"),
        base / "index.ts",
        base / "index.tsx",
    ]:
        if candidate.is_file() and candidate.suffix in (".ts", ".tsx"):
            return candidate
    return None


def check_frontend_imports() -> None:
    checked = 0
    for path in list(FRONT_SRC.rglob("*.ts")) + list(FRONT_SRC.rglob("*.tsx")):
        text = path.read_text(encoding="utf-8")
        for match in re.finditer(r"import\s+\{([^}]*)\}\s+from\s+'([^']+)'", text, re.S):
            names_raw, spec = match.group(1), match.group(2)
            target = resolve_import(path, spec)
            if target is None:
                continue
            available = exports_of(target)
            for raw in names_raw.split(","):
                name = raw.strip()
                if not name:
                    continue
                name = name.split(" as ")[0].strip()
                if name.startswith("type "):
                    name = name[5:].strip()
                checked += 1
                if name not in available:
                    failures.append(f"{path.name} importa '{name}' de {target.name}, que nao exporta")
        # import default de componente
        for match in re.finditer(r"import (\w+) from '(\.[^']+)'", text):
            target = resolve_import(path, match.group(2))
            if target is None:
                continue
            checked += 1
            if not re.search(r"export default", target.read_text(encoding="utf-8")):
                failures.append(f"{path.name}: default import de {target.name} sem export default")
    print(f"imports do frontend verificados: {checked}")


def main() -> int:
    check_sibling_refs()
    check_crc()
    report_surface()
    check_frontend_imports()
    check_unused_imports()
    check_undefined_paths()
    print()
    if failures:
        print("FALHAS:")
        for item in failures:
            print("  -", item)
        return 1
    print("sem falhas")
    return 0


# ---------------------------------------------------------------------------
# 5. Imports Rust nunca usados (aviso: `unused import` e erro com deny(warnings)
#    em alguns CI; aqui tratamos como aviso forte).
# ---------------------------------------------------------------------------
def strip_comments(source: str) -> str:
    source = re.sub(r"//[^\n]*", "", source)
    source = re.sub(r"/\*.*?\*/", "", source, flags=re.S)
    return source


# Traits de `std`/crates cujo nome nunca aparece como tipo, mas que precisam
# ser importados para os metodos funcionarem. Mantido curto de proposito.
TRAIT_IMPORTS = {
    "Read",      # read_to_end/read_exact/read
    "Write",     # write_all/flush
    "BufRead",   # read_line
    "Digest",    # sha2: new/update/finalize
    "Manager",   # tauri: Builder::manage / AppHandle::state
    "CommandExt",  # std::os::windows: creation_flags
    "Seek",
    "Error",
}


def check_unused_imports() -> None:
    used_traits = 0
    for path in sorted(RUST_SRC.glob("*.rs")):
        raw = path.read_text(encoding="utf-8")
        code = strip_comments(raw)
        # Isola o bloco de `use ...;` do topo.
        body = re.sub(r"^use [^;]+;", "", code, flags=re.M)
        for match in re.finditer(r"^use ([^;]+);", code, flags=re.M):
            for raw_name in match.group(1).split(","):
                name = raw_name.strip().split(" as ")[-1].strip()
                name = name.split("::")[-1].strip()
                name = re.sub(r"[{}]", "", name).strip()
                if not name or name == "self":
                    continue
                if re.search(rf"\b{re.escape(name)}\b", body):
                    continue
                if name in TRAIT_IMPORTS:
                    used_traits += 1
                    continue
                failures.append(f"{path.name}: import '{name}' nunca usado")
    print(f"trait imports reconhecidos (nao sao 'unused'): {used_traits}")


# ---------------------------------------------------------------------------
# 6. Caminhos `crate::mod::Item` (e std/self) existem no modulo alvo.
# ---------------------------------------------------------------------------
def check_undefined_paths() -> None:
    modules = {p.stem: strip_comments(p.read_text(encoding="utf-8")) for p in RUST_SRC.glob("*.rs")}
    defined = {name: items_defined(code) for name, code in modules.items()}
    checked = 0
    for name, code in modules.items():
        for match in re.finditer(r"crate::([a-z_][a-z0-9_]*)::([A-Za-z_][A-Za-z0-9_]*)", code):
            module, item = match.group(1), match.group(2)
            if module not in defined:
                failures.append(f"{name}.rs: crate::{module} nao e modulo")
                continue
            checked += 1
            if item not in defined[module]:
                failures.append(f"{name}.rs: crate::{module}::{item} nao existe em {module}.rs")
    print(f"crate:: paths verificados: {checked}")


if __name__ == "__main__":
    sys.exit(main())
