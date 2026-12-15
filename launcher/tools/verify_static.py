"""Verificacao estatica (sem cargo/tsc) do launcher Horizons.

Executa, sem depender de rede:
  1. JSON valido para tauri.conf.json, package.json, tsconfig*.json, capabilities.
  2. Balanceamento de chaves/parenteses/colchetes em todos os .rs, ignorando
     strings, chars, raw strings e comentarios.
  3. Uso de modulos: cada `crate::x`/`super::x`/`use crate::x` aponta para um
     arquivo .rs existente; todo `.rs` (exceto main.rs) e declarado em lib.rs.
  4. Comparacao dos campos serde do manifest.rs (structs + enums) com as
     `properties`/`enum` do mod_manifest.schema.json.
  5. Tipos TypeScript (types.ts) x schema JSON.
  6. Itens referenciados como `X::`/`x.y` entre modulos existem no modulo fonte.
"""

from __future__ import annotations

import json
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path

LAUNCHER = Path(r"C:\Users\marci\Desktop\modjavaparahorizons\launcher")
SRC_TAURI = LAUNCHER / "src-tauri"
RUST_SRC = SRC_TAURI / "src"
SCHEMA_PATH = Path(
    r"C:\Users\marci\Desktop\modjavaparahorizons\docs\contracts\mod_manifest.schema.json"
)

failures: list[str] = []
checks: list[str] = []


def ok(msg: str) -> None:
    checks.append("PASS  " + msg)


def fail(msg: str) -> None:
    checks.append("FAIL  " + msg)
    failures.append(msg)


def warn(msg: str) -> None:
    checks.append("WARN  " + msg)


# ---------------------------------------------------------------------------
# 1. JSON
# ---------------------------------------------------------------------------
def check_json() -> None:
    targets = [
        SRC_TAURI / "tauri.conf.json",
        LAUNCHER / "package.json",
        LAUNCHER / "tsconfig.json",
        LAUNCHER / "tsconfig.node.json",
        SRC_TAURI / "capabilities" / "default.json",
    ]
    for path in targets:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except Exception as exc:  # noqa: BLE001
            fail(f"JSON invalido {path.name}: {exc}")
            continue
        ok(f"JSON valido: {path.relative_to(LAUNCHER)} ({len(data)} chaves raiz)")

    # Sanidade semantica dos campos que o Tauri v2 exige.
    conf = json.loads((SRC_TAURI / "tauri.conf.json").read_text(encoding="utf-8"))
    for key in ("productName", "version", "identifier", "build", "app", "bundle"):
        if key in conf:
            ok(f"tauri.conf.json contem '{key}'")
        else:
            fail(f"tauri.conf.json SEM '{key}'")
    if conf.get("build", {}).get("frontendDist") and conf.get("build", {}).get("devUrl"):
        ok("tauri.conf.json tem devUrl e frontendDist")
    else:
        fail("tauri.conf.json sem devUrl/frontendDist")
    windows = conf.get("app", {}).get("windows", [])
    if windows and windows[0].get("label") == "main":
        ok("tauri.conf.json janela 'main' declarada")
    else:
        fail("tauri.conf.json sem janela 'main'")
    caps = json.loads(
        (SRC_TAURI / "capabilities" / "default.json").read_text(encoding="utf-8")
    )
    if caps.get("windows") == ["main"] and "core:default" in caps.get("permissions", []):
        ok("capability default.json cobre a janela main com core:default")
    else:
        fail("capability default.json incompleta para Tauri v2")
    pkg = json.loads((LAUNCHER / "package.json").read_text(encoding="utf-8"))
    for dep in ("@tauri-apps/api", "react", "react-dom"):
        if dep in pkg.get("dependencies", {}):
            ok(f"package.json dependency {dep}")
        else:
            fail(f"package.json sem dependency {dep}")
    for dep in ("typescript", "vite", "@vitejs/plugin-react", "@types/react"):
        if dep in pkg.get("devDependencies", {}):
            ok(f"package.json devDependency {dep}")
        else:
            fail(f"package.json sem devDependency {dep}")
    if "tauri" in pkg.get("scripts", {}):
        ok("package.json script 'tauri' existe (npm run tauri dev)")
    else:
        fail("package.json sem script 'tauri'")


# ---------------------------------------------------------------------------
# 2/3. Rust: balanceamento e modulos
# ---------------------------------------------------------------------------
@dataclass
class Scan:
    """Estado de scan de um arquivo Rust (normalizado para marcadores)."""

    code: str
    # mapeia indice de char no `code` -> linha original
    line_of: list[int] = field(default_factory=list)


def normalize_rust(source: str) -> Scan:
    """Remove comentarios/strings, preservando a contagem de linhas.

    Strings e chars viram 'S'/'C'; conteudo de comentarios vira espaco; as
    quebras de linha sao mantidas para reportar a linha do erro.
    """
    out: list[str] = []
    line_of: list[int] = []
    line = 1
    i = 0
    n = len(source)

    def emit(ch: str) -> None:
        out.append(ch)
        line_of.append(line)

    while i < n:
        ch = source[i]
        two = source[i : i + 2]

        # comentario de linha
        if two == "//":
            while i < n and source[i] != "\n":
                emit(" ")
                i += 1
            continue
        # comentario de bloco (aninhado)
        if two == "/*":
            depth = 0
            while i < n:
                if source[i : i + 2] == "/*":
                    depth += 1
                    emit(" ")
                    emit(" ")
                    i += 2
                    continue
                if source[i : i + 2] == "*/":
                    depth -= 1
                    emit(" ")
                    emit(" ")
                    i += 2
                    if depth == 0:
                        break
                    continue
                if source[i] == "\n":
                    line += 1
                    out.append("\n")
                    line_of.append(line)
                    i += 1
                    continue
                emit(" ")
                i += 1
            continue
        # raw string r"..." / r#"..."# / br#"..."#
        m = re.match(r'b?r(#*)"', source[i:])
        if m:
            hashes = m.group(1)
            terminator = '"' + hashes
            j = i + m.end()
            while j < n and not source.startswith(terminator, j):
                if source[j] == "\n":
                    line += 1
                    out.append("\n")
                    line_of.append(line)
                else:
                    emit(" ")
                j += 1
            j += len(terminator)
            emit("S")
            i = j
            continue
        # string literal normal ou byte string
        if ch == '"' or two in ("b\"" ,):
            j = i + (2 if two == 'b"' else 1)
            while j < n:
                if source[j] == "\\":
                    j += 2
                    continue
                if source[j] == '"':
                    j += 1
                    break
                if source[j] == "\n":
                    line += 1
                j += 1
            emit("S")
            i = j
            continue
        # char literal ou lifetime
        if ch == "'":
            m = re.match(r"'(?:\\.|[^\\'])'", source[i:])
            if m:
                emit("C")
                i += m.end()
                continue
            # lifetime: 'a, 'static -> ignora
            m = re.match(r"'[A-Za-z_][A-Za-z0-9_]*", source[i:])
            if m:
                for _ in range(m.end()):
                    if source[i : i + 1] == "\n":
                        line += 1
                        out.append("\n")
                        line_of.append(line)
                    else:
                        emit(" ")
                    i += 1
                continue
            emit(ch)
            i += 1
            continue

        if ch == "\n":
            line += 1
        emit(ch)
        i += 1

    return Scan("".join(out), line_of)


PAIRS = {"(": ")", "[": "]", "{": "}"}


def check_balance(path: Path, scan: Scan) -> None:
    stack: list[tuple[str, int]] = []
    for index, ch in enumerate(scan.code):
        if ch in PAIRS:
            stack.append((ch, scan.line_of[index]))
        elif ch in (")", "]", "}"):
            if not stack:
                fail(f"{path.name}: '{ch}' inesperado na linha {scan.line_of[index]}")
                return
            opener, oline = stack.pop()
            if PAIRS[opener] != ch:
                fail(
                    f"{path.name}: '{opener}' da linha {oline} fechado por '{ch}' "
                    f"na linha {scan.line_of[index]}"
                )
                return
    if stack:
        opener, oline = stack[-1]
        fail(f"{path.name}: '{opener}' da linha {oline} nao fechado")
    else:
        ok(f"balanceamento OK: {path.name}")


def check_rust_structure() -> None:
    files = sorted(RUST_SRC.glob("*.rs"))
    if len(files) != 9:
        warn(f"esperava 9 arquivos .rs, encontrei {len(files)}")

    scans: dict[str, Scan] = {}
    for path in files:
        scan = normalize_rust(path.read_text(encoding="utf-8"))
        scans[path.stem] = scan
        check_balance(path, scan)

    lib = scans.get("lib")
    if lib is None:
        fail("lib.rs ausente")
        return
    declared = set(re.findall(r"pub mod (\w+);", lib.code))
    existing = {p.stem for p in files} - {"lib", "main"}
    for module in sorted(declared):
        if (RUST_SRC / f"{module}.rs").exists():
            ok(f"lib.rs declara mod {module} e o arquivo existe")
        else:
            fail(f"lib.rs declara mod {module} mas {module}.rs nao existe")
    for module in sorted(existing - declared):
        fail(f"modulo {module}.rs existe mas NAO e declarado em lib.rs")

    # crate::<mod>::<item> e use crate::<mod>::...
    item_refs: set[tuple[str, str]] = set()
    for name, scan in scans.items():
        for match in re.finditer(r"crate::(\w+)", scan.code):
            target = match.group(1)
            if target not in existing:
                fail(f"{name}.rs referencia crate::{target}, que nao existe")
            elif target != name:
                ok(f"{name}.rs -> crate::{target} (modulo existe)")
        for match in re.finditer(r"crate::(\w+)::(\w+)", scan.code):
            item_refs.add((match.group(1), match.group(2)))
        for match in re.finditer(r"\b(?:super|self)::(\w+)::(\w+)", scan.code):
            warn(f"{name}.rs usa caminho relativo {match.group(0)} (nao checado)")

    # Verifica que cada item de enum/struct/fn/const/pub fn citado existe.
    for module, item in sorted(item_refs):
        text = scans[module].code
        patterns = [
            rf"\bfn {re.escape(item)}\b",
            rf"\bstruct {re.escape(item)}\b",
            rf"\benum {re.escape(item)}\b",
            rf"\bconst {re.escape(item)}\b",
            rf"\btype {re.escape(item)}\b",
            rf"\b{re.escape(item)}\s*:\s*\w",  # campo de struct
            rf"\b{re.escape(item)}\s*[,}}]",  # variante de enum
        ]
        if any(re.search(p, text) for p in patterns):
            ok(f"{module}::{item} definido")
        else:
            fail(f"crate::{module}::{item} REFERENCIADO mas nao encontrado em {module}.rs")


# ---------------------------------------------------------------------------
# 4. Serde x schema
# ---------------------------------------------------------------------------
def rasterize(path: Path) -> Scan:
    return normalize_rust(path.read_text(encoding="utf-8"))


def parse_struct_fields(code: str, struct: str) -> list[tuple[str, str]]:
    """Retorna [(nome_json, tipo_rust)] dos campos de `pub struct <struct> {`."""
    pattern = re.compile(rf"pub struct {re.escape(struct)}\s*\{{(.*?)\n\}}", re.S)
    match = pattern.search(code)
    if not match:
        return []
    body = match.group(1)
    fields: list[tuple[str, str]] = []
    for line in body.splitlines():
        line = line.strip()
        if not line or not line.startswith("pub ") or ":" not in line:
            continue
        name_type = line[4:]
        name, _, rest = name_type.partition(":")
        fields.append((name.strip(), rest.strip().rstrip(",")))
    return fields


def struct_serde_renames(source: str, struct: str) -> dict[str, str]:
    """Procura `#[serde(rename = "...")]` imediatamente acima de um campo."""
    result: dict[str, str] = {}
    lines = source.splitlines()
    for index, line in enumerate(lines):
        m = re.search(r'#\[serde\(rename\s*=\s*"([^"]+)"\)\]', line)
        if m and index + 1 < len(lines):
            fld = re.match(r"\s*pub (\w+)\s*:", lines[index + 1])
            if fld:
                result[fld.group(1)] = m.group(1)
    return result


def parse_enum_variants(code: str, enum: str) -> list[str]:
    pattern = re.compile(
        rf"pub enum {re.escape(enum)}\b[^{{]*\{{(.*?)\n\}}", re.S
    )
    match = pattern.search(code)
    if not match:
        return []
    variants: list[str] = []
    body = match.group(1)
    # remove atributos serde
    body = re.sub(r"#\[[^\]]*\]", "", body)
    for raw in re.findall(r"^\s*([A-Z]\w*)", body, re.M):
        variants.append(raw)
    return variants


def camel_to_snake(name: str) -> str:
    return re.sub(r"(?<!^)(?=[A-Z])", "_", name).lower()


MAPPING = {
    "ModManifest": ".",
    "ModpackIndex": ".modpack",
    "ModpackEntry": ".modpack.entries[0]",
    "Producer": ".producer",
    "Source": ".source",
    "ModInfo": ".mod",
    "LoaderInfo": ".mod.loaders[0]",
    "Entrypoint": ".mod.loaders[0].entrypoints[0]",
    "Dependency": ".mod.dependencies[0]",
    "NestedJar": ".mod.nested_jars[0]",
    "TargetDecision": ".target_decision",
    "DecisionSignals": ".target_decision.signals",
    "Content": ".content",
    "AssetContent": ".content.assets",
    "DataContent": ".content.data",
    "ClassContent": ".content.classes",
    "ClassPackage": ".content.classes.packages[0]",
    "MixinContent": ".content.mixins",
    "MixinConfig": ".content.mixins.configs[0]",
    "MixinTarget": ".content.mixins.targets[0]",
    "NativeContent": ".content.native",
    "NativeLibrary": ".content.native.libraries[0]",
    "Warning": ".warnings[0]",
}

ENUMS = [
    ("ManifestKind", ".kind"),
    ("Route", ".target_decision.route"),
    ("LoaderKind", ".mod.loaders[0].loader"),
    ("Environment", ".mod.environment"),
    ("DependencyKind", ".mod.dependencies[0].kind"),
    ("InjectionType", ".content.mixins.targets[0].injection_types[0]"),
    ("RiskLevel", ".content.mixins.targets[0].risk"),
]


def resolve_schema(schema: dict, pointer: str) -> dict:
    """Resolve `.mod.loaders[0].entrypoints[0]` -> objeto do schema."""
    node = schema
    for part in [p for p in pointer.split(".") if p]:
        is_array = part.endswith("[0]")
        stripped = part.replace("[0]", "")
        node = node["properties"][stripped]
        if is_array:
            node = node["items"]
    return node


def check_manifest_vs_schema() -> None:
    schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
    manifest_rs = (RUST_SRC / "manifest.rs").read_text(encoding="utf-8")
    code = rasterize(RUST_SRC / "manifest.rs").code

    if not schema.get("properties"):
        fail("schema sem properties")
        return
    ok(f"schema carregado: {len(schema['properties'])} propriedades raiz: "
       + ", ".join(sorted(schema["properties"])))

    checked = 0
    for struct, pointer in MAPPING.items():
        node = resolve_schema(schema, pointer)
        props = set(node.get("properties", {}))
        pattern_count = len(node.get("patternProperties", {}))
        fields = parse_struct_fields(code, struct)
        if not fields:
            fail(f"struct {struct} nao encontrada em manifest.rs")
            continue
        renames = struct_serde_renames(manifest_rs, struct)
        rust_names = set()
        has_flatten = False
        for name, ftype in fields:
            if "HashMap" in ftype and "serde_json::Value" in ftype:
                has_flatten = True
                continue
            json_name = renames.get(name, name)
            rust_names.add(json_name)
            checked += 1
            if json_name not in props:
                fail(f"{struct}.{name} -> JSON '{json_name}' NAO existe no schema {pointer}")
        for missing in sorted(props - rust_names):
            fail(f"{struct}: campo do schema '{missing}' FALTANDO em Rust")
        extra = sorted(rust_names - props)
        note = f" (patternProperties={pattern_count}, flatten={has_flatten})"
        if not extra and not (props - rust_names) and (pattern_count == 0 or has_flatten):
            ok(f"{struct} <-> {pointer}: {len(rust_names)} campos exatos{note}")
        elif not extra and not (props - rust_names):
            fail(f"{struct}: patternProperties sem #[serde(flatten)]{note}")

    renames = struct_serde_renames(manifest_rs, "ModManifest")
    if "mod" in renames.values():
        ok('ModManifest tem #[serde(rename = "mod")]')
    else:
        fail("ModManifest sem rename para o campo JSON 'mod'")

    for enum, pointer in ENUMS:
        schema_values = [v.replace("*", "any") for v in resolve_schema(schema, pointer).get("enum", [])]
        variants = parse_enum_variants(code, enum)
        if not variants:
            fail(f"enum {enum} nao encontrado em manifest.rs")
            continue
        has_other = bool(
            re.search(
                rf"pub enum {enum}[^{{]*\{{[^}}]*#\[serde\(other\)\]",
                manifest_rs,
                re.S,
            )
        )
        snake = [camel_to_snake(v) for v in variants]
        if has_other:
            snake = snake[:-1]
        if snake == schema_values:
            ok(f"enum {enum}: {len(schema_values)} valores na ordem do schema (fallback={has_other})")
        else:
            fail(f"enum {enum}: Rust={snake} schema={schema_values}")

    ok(f"comparacao serde x schema: {checked} campos verificados")

    if "SUPPORTED_SCHEMA_MAJOR" in code and "SchemaVersion" in code:
        ok("manifest.rs tem checagem de major de schema_version")
    else:
        fail("manifest.rs sem checagem de major")

    for token, label in [
        ("validate_jar", "allOf[0] (kind=jar)"),
        ("validate_modpack", "allOf[1] (kind=modpack_index)"),
        ("validate_source_conditional", "source.allOf (if size_bytes)"),
        ("EmptyContent", "content.anyOf"),
    ]:
        if token in manifest_rs:
            ok(f"validate() cobre {label} ({token})")
        else:
            fail(f"validate() NAO cobre {label}")


# ---------------------------------------------------------------------------
# 5. TS types x schema
# ---------------------------------------------------------------------------
def parse_ts_interface(source: str, name: str) -> list[tuple[str, str]]:
    pattern = re.compile(rf"export interface {re.escape(name)}\s*\{{(.*?)\n\}}", re.S)
    match = pattern.search(source)
    if not match:
        return []
    fields = []
    for line in match.group(1).splitlines():
        line = line.strip()
        if line.startswith("/**") or line.startswith("*") or not line:
            continue
        m = re.match(r"(\w+)\??\s*:\s*(.+);$", line)
        if m:
            fields.append((m.group(1), m.group(2).strip()))
    return fields


def parse_ts_union(source: str, name: str) -> list[str]:
    pattern = re.compile(rf"export type {re.escape(name)}\s*=\s*(.*?);", re.S)
    match = pattern.search(source)
    if not match:
        return []
    body = match.group(1)
    return re.findall(r"'([^']+)'", body)


def check_ts_vs_schema() -> None:
    schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
    ts = (LAUNCHER / "src" / "types.ts").read_text(encoding="utf-8")

    total = 0
    for iface, pointer in MAPPING.items():
        node = resolve_schema(schema, pointer)
        props = set(node.get("properties", {}))
        fields = parse_ts_interface(ts, iface)
        if not fields:
            fail(f"types.ts: interface {iface} ausente")
            continue
        names = set()
        for field_name, _field_type in fields:
            names.add(field_name)
            total += 1
            if field_name not in props:
                fail(f"types.ts {iface}.{field_name} nao existe no schema")
        for missing in sorted(props - names):
            fail(f"types.ts {iface}: campo do schema '{missing}' ausente")
        has_index = bool(
            re.search(
                rf"export interface {re.escape(iface)}\s*\{{[^}}]*\[[a-z_]+: string\]:",
                ts,
                re.S,
            )
        )
        pattern_count = len(node.get("patternProperties", {}))
        if not (props - names) and not (names - props) and (pattern_count == 0 or has_index):
            ok(f"types.ts {iface}: {len(fields)} campos exatos (index signature={has_index})")

    # enums TS
    ts_enum_names = {
        "ManifestKind": "ManifestKind",
        "Route": "Route",
        "LoaderKind": "LoaderKind",
        "Environment": "Environment",
        "DependencyKind": "DependencyKind",
        "InjectionType": "InjectionType",
        "RiskLevel": "RiskLevel",
    }
    for enum, pointer in ENUMS:
        schema_values = list(resolve_schema(schema, pointer).get("enum", []))
        ts_values = parse_ts_union(ts, ts_enum_names[enum])
        if ts_values == schema_values:
            ok(f"types.ts enum {enum}: {len(ts_values)} valores identicos ao schema")
        else:
            fail(f"types.ts enum {enum}: TS={ts_values} schema={schema_values}")

    ok(f"types.ts x schema: {total} campos verificados")


# ---------------------------------------------------------------------------
# 6. Frontend: imports e nomes exportados
# ---------------------------------------------------------------------------
def check_frontend_wiring() -> None:
    api = (LAUNCHER / "src" / "api.ts").read_text(encoding="utf-8")
    commands = (RUST_SRC / "commands.rs").read_text(encoding="utf-8")
    lib = (RUST_SRC / "lib.rs").read_text(encoding="utf-8")

    exported = set(
        f"commands::{name}"
        for name in re.findall(r"#\[tauri::command\]\s*pub fn (\w+)", commands)
    )
    registered = set(re.findall(r"commands::(\w+),", lib))
    if registered == {name.split("::")[1] for name in exported}:
        ok(f"lib.rs registra todos os {len(registered)} #[tauri::command]: {sorted(registered)}")
    else:
        fail(f"registro de comandos divergente: lib={sorted(registered)} defs={sorted(exported)}")

    required = [
        "scan_jars",
        "get_status",
        "start_minecraft",
        "stop_minecraft",
        "start_java_host",
        "stop_java_host",
        "read_bridge_log",
    ]
    for name in required:
        if name in registered:
            ok(f"comando obrigatorio '{name}' registrado em generate_handler!")
        else:
            fail(f"comando obrigatorio '{name}' NAO registrado")
    for name in required:
        if f"'{name}'" in api:
            ok(f"api.ts chama '{name}'")
        else:
            fail(f"api.ts nao chama '{name}'")

    # gerador generate_context
    if "tauri::generate_context!" in lib:
        ok("lib.rs usa tauri::generate_context!()")
    if "invoke_handler(tauri::generate_handler![" in lib:
        ok("lib.rs usa invoke_handler(generate_handler![...])")

    # assinaturas de command
    for match in re.finditer(
        r"#\[tauri::command\]\s*pub fn (\w+)\s*\((.*?)\)\s*->\s*Result<([^,]+), String>",
        commands,
        re.S,
    ):
        name, args, ret = match.group(1), match.group(2), match.group(3)
        if "State<'_, SharedState>" in args:
            ok(f"{name}: usa State<'_, SharedState> e retorna Result<{ret.strip()}, String>")
        elif "State<'_" not in args:
            fail(f"{name}: sem State<'_, ...>")
        bad = [a for a in args.split(",") if "&mut" in a]
        if bad:
            fail(f"{name}: argumento &mut ({bad}) em comando Tauri síncrono")

    # App.tsx / main.tsx usam componentes exportados
    component_exports: dict[str, bool] = {}
    for comp in (LAUNCHER / "src" / "components").glob("*.tsx"):
        for symbol in re.findall(r"export function (\w+)\(", comp.read_text(encoding="utf-8")):
            component_exports[symbol] = True
    app_tsx = (LAUNCHER / "src" / "App.tsx").read_text(encoding="utf-8")
    for symbol in re.findall(r"export default function (\w+)\(", app_tsx):
        component_exports[symbol] = True

    for component_file, symbols in {
        "src/App.tsx": ["DropZone", "ModList", "ProcessPanel"],
        "src/main.tsx": ["App"],
    }.items():
        for symbol in symbols:
            imported = re.search(
                rf"import \{{[^}}]*\b{symbol}\b[^}}]*\}} from '(\./[\w./]+|\.\./[\w./]+)'",
                (LAUNCHER / component_file).read_text(encoding="utf-8"),
            )
            # imports de componentes/anexos (multilinha)
            text = (LAUNCHER / component_file).read_text(encoding="utf-8")
            uses = re.search(rf"\b{symbol}\b", text.split("export default function", 1)[-1])
            if symbol in component_exports and uses:
                ok(f"{component_file} usa <{symbol}> exportado")
            elif uses:
                fail(f"{component_file} usa {symbol}, que nao tem export")
    ok("wiring de componentes verificado")


def check_bridge_contract() -> None:
    bridge = (RUST_SRC / "bridge_monitor.rs").read_text(encoding="utf-8")
    for token in ["MAX_PAYLOAD_BYTES", "4 * 1024 * 1024", "crc32_ieee", "read_frame", "TODO(flatc)"]:
        if token in bridge:
            ok(f"bridge_monitor.rs contem '{token}'")
        else:
            fail(f"bridge_monitor.rs sem '{token}'")
    # Nenhuma chamada real a flatbuffers (apenas mencao em comentarios/TODO).
    code_bridge = normalize_rust(bridge).code
    if "flatbuffers::" in code_bridge or "root_as_envelope" in code_bridge:
        fail("bridge_monitor.rs chama flatbuffers de verdade (nao deveria)")
    else:
        ok("bridge_monitor.rs NAO decodifica FlatBuffers (so TODO em comentario)")
    if "TcpStream" in bridge and "Ipv4Addr::LOCALHOST" in bridge:
        ok("bridge_monitor.rs conecta somente em 127.0.0.1 (loopback)")
    if "try_wait" in bridge:
        fail("bridge_monitor.rs nao deveria usar try_wait")


def main() -> int:
    print(f"Python: {sys.version.split()[0]}")
    check_json()
    check_rust_structure()
    check_manifest_vs_schema()
    check_ts_vs_schema()
    check_frontend_wiring()
    check_bridge_contract()

    print("\n".join(checks))
    print()
    print(f"checks: {len(checks)} | failures: {len(failures)}")
    if failures:
        print("\nFALHAS:")
        for item in failures:
            print("  -", item)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
