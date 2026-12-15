"""Valida manifests REAIS gerados pelo inspetor contra a estrutura serde do
launcher (manifest.rs), simulando o que o serde faria.

Cobre:
  * toda chave do JSON existe como campo da struct correspondente
    (senao seria ignorada -> dado perdido, ou rejeitada se strict);
  * todo campo obrigatorio (nao-Option) da struct existe no JSON;
  * valores de enum sao aceitos pelas variantes Rust;
  * `#[serde(flatten)]` captura categorias extras de assets/data.

Uso: <python> launcher/tools/verify_real_manifests.py <dir-de-manifests>
"""

import json
import re
import sys
from pathlib import Path

ROOT = Path(r"C:\Users\marci\Desktop\modjavaparahorizons")
RUST = (ROOT / "launcher" / "src-tauri" / "src" / "manifest.rs").read_text(encoding="utf-8")

# Mapa struct -> caminho no JSON do manifest.
MAPPING = {
    "ModManifest": [],
    "ModpackIndex": ["modpack"],
    "ModpackEntry": ["modpack", "entries"],
    "Producer": ["producer"],
    "Source": ["source"],
    "ModInfo": ["mod"],
    "LoaderInfo": ["mod", "loaders"],
    "Entrypoint": ["mod", "loaders", "entrypoints"],
    "Dependency": ["mod", "dependencies"],
    "NestedJar": ["mod", "nested_jars"],
    "TargetDecision": ["target_decision"],
    "DecisionSignals": ["target_decision", "signals"],
    "Content": ["content"],
    "AssetContent": ["content", "assets"],
    "DataContent": ["content", "data"],
    "ClassContent": ["content", "classes"],
    "ClassPackage": ["content", "classes", "packages"],
    "MixinContent": ["content", "mixins"],
    "MixinConfig": ["content", "mixins", "configs"],
    "MixinTarget": ["content", "mixins", "targets"],
    "NativeContent": ["content", "native"],
    "NativeLibrary": ["content", "native", "libraries"],
    "Warning": ["warnings"],
}

# Ultimo elemento do path e uma ARRAY (os outros sao objetos).
ARRAY_TAILS = {"entries", "loaders", "entrypoints", "dependencies", "nested_jars",
               "signals_never", "packages", "configs", "targets", "libraries", "warnings"}

ENUM_VARIANTS = {
    "ManifestKind": ["jar", "modpack_index"],
    "Route": ["assets_only", "bridge", "rust_port", "manual_review"],
    "LoaderKind": ["fabric", "forge", "neoforge", "quilt", "unknown"],
    "Environment": ["client", "server", "*", "unknown"],
    "DependencyKind": ["required", "optional", "bundled", "discouraged", "incompatible", "unknown"],
    "InjectionType": ["inject", "redirect", "modify_arg", "modify_variable", "overwrite",
                      "accessor", "invoker", "unknown"],
    "RiskLevel": ["low", "medium", "high"],
}

# Campo -> tipo declarado (para saber se e Option/Vec/HashMap).
def struct_fields(name):
    """Retorna {nome_json: (tipo, tem_flatten)} dos campos de `struct name`."""
    pattern = re.compile(r"pub struct " + name + r"\s*\{(.*?)\n\}", re.S)
    match = pattern.search(RUST)
    if not match:
        return None
    fields = {}
    pending_rename = None
    pending_flatten = False
    for line in match.group(1).splitlines():
        line = line.strip()
        if not line:
            continue
        rename = re.search(r'#\[serde\(rename\s*=\s*"([^"]+)"', line)
        if rename:
            pending_rename = rename.group(1)
            continue
        if line.startswith("#[serde(flatten)]"):
            pending_flatten = True
            continue
        fld = re.match(r"pub (\w+)\s*:\s*(.+?),$", line)
        if fld:
            json_name = pending_rename or fld.group(1)
            fields[json_name] = (fld.group(2), pending_flatten)
            pending_rename = None
            pending_flatten = False
    return fields


# `kind` significa coisas diferentes em structs diferentes; so o enum correto
# vale por struct.
ENUM_FIELD_PER_STRUCT = {
    "ModManifest": {"kind": "ManifestKind"},
    "Entrypoint": {},           # kind e string livre no schema
    "Dependency": {"kind": "DependencyKind"},
    "ModpackEntry": {"route": "Route"},
    "LoaderInfo": {"loader": "LoaderKind"},
    "ModInfo": {"environment": "Environment"},
    "MixinTarget": {"risk": "RiskLevel"},
    "TargetDecision": {"route": "Route"},
}


failures = []
checked_objects = 0


def walk(value, struct):
    global checked_objects
    fields = struct_fields(struct)
    if fields is None:
        failures.append(f"struct {struct} nao encontrada no Rust")
        return
    if not isinstance(value, dict):
        failures.append(f"{struct}: esperava objeto, veio {type(value).__name__}")
        return
    checked_objects += 1

    for key in value:
        if key in fields:
            continue
        # Um campo com #[serde(flatten)] captura qualquer chave desconhecida.
        if any(flatten for _type, flatten in fields.values()):
            continue
        failures.append(
            f"{struct}: JSON tem '{key}' que NAO existe no struct Rust "
            f"(serde ignoraria -> dado perdido)"
        )

    for json_name, (ftype, flatten) in fields.items():
        if json_name in value:
            continue
        if flatten:
            continue  # flatten nunca e "obrigatorio" no JSON
        if not ftype.strip().startswith("Option<"):
            failures.append(
                f"{struct}: campo obrigatorio '{json_name}' ({ftype}) AUSENTE no JSON "
                f"-> serde falharia"
            )

    for field, enum_name in ENUM_FIELD_PER_STRUCT.get(struct, {}).items():
        if field in value and isinstance(value[field], str):
            if value[field] not in ENUM_VARIANTS[enum_name]:
                failures.append(
                    f"{struct}.{field} = '{value[field]}' nao casa com enum {enum_name}"
                )


def descend(node, path):
    """Navega pelo path; o ultimo elemento pode ser lista."""
    if not path:
        return [node]
    head, rest = path[0], path[1:]
    if not isinstance(node, dict) or head not in node:
        return []
    child = node[head]
    if not rest:
        return child if isinstance(child, list) else [child]
    results = []
    if isinstance(child, list):
        for item in child:
            results.extend(descend(item, rest))
    else:
        results.extend(descend(child, rest))
    return results


def check_manifest(path: Path) -> None:
    data = json.loads(path.read_text(encoding="utf-8"))
    before = len(failures)
    for struct, json_path in MAPPING.items():
        for node in descend(data, json_path):
            walk(node, struct)
    status = "OK  " if len(failures) == before else "ERRO"
    kind = data.get("kind", "jar")
    print(f"{status} {path.name} (kind={kind})")


target = Path(sys.argv[1]) if len(sys.argv) > 1 else None
if target is None or not target.is_dir():
    print("uso: verify_real_manifests.py <diretorio com manifests .json>")
    raise SystemExit(2)

manifests = sorted(target.glob("*.json"))
print(f"manifests encontrados: {len(manifests)}")
for manifest in manifests:
    check_manifest(manifest)

print(f"\nobjetos verificados: {checked_objects}")
if failures:
    print("FALHAS:")
    for item in failures:
        print("  -", item)
    raise SystemExit(1)
print("sem falhas")
