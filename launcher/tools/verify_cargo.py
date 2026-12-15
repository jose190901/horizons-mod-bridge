"""Valida Cargo.toml (TOML) e os arquivos exigidos pelo build do Tauri."""

import json
import sys
import tomllib
from pathlib import Path

LAUNCHER = Path(r"C:\Users\marci\Desktop\modjavaparahorizons\launcher")
TAURI = LAUNCHER / "src-tauri"
failures = []

with open(TAURI / "Cargo.toml", "rb") as fh:
    cargo = tomllib.load(fh)
print("Cargo.toml TOML valido")
print("  package:", cargo["package"]["name"], cargo["package"]["version"],
      "edition", cargo["package"]["edition"])
print("  lib     :", cargo["lib"])
print("  bin     :", cargo["bin"])
print("  deps    :", {k: (v if isinstance(v, str) else v.get("version")) for k, v in cargo["dependencies"].items()})
print("  build   :", cargo["build-dependencies"])

for section in ("package", "lib", "bin", "build-dependencies", "dependencies", "features"):
    if section not in cargo:
        failures.append(f"Cargo.toml sem [{section}]")

for dep in ("tauri", "serde", "serde_json", "sha2", "zip"):
    if dep not in cargo["dependencies"]:
        failures.append(f"dependencia obrigatoria ausente: {dep}")
for dep in ("chrono", "tokio", "async-std", "reqwest"):
    if dep in cargo["dependencies"]:
        failures.append(f"dependencia nao desejada presente: {dep}")

# lib/bin apontam para arquivos que existem
for key in ("lib", "bin"):
    entries = cargo[key] if isinstance(cargo[key], list) else [cargo[key]]
    for entry in entries:
        path = TAURI / entry["path"]
        if not path.is_file():
            failures.append(f"Cargo.toml aponta para {entry['path']} (nao existe)")
        else:
            print(f"  {key} path existe: {entry['path']}")

conf = json.loads((TAURI / "tauri.conf.json").read_text(encoding="utf-8"))
for rel in conf.get("bundle", {}).get("icon", []):
    target = TAURI / rel
    if target.is_file():
        print("  icone existe:", rel, target.stat().st_size, "bytes")
    else:
        failures.append(f"tauri.conf.json referencia icone inexistente: {rel}")
if not conf.get("bundle", {}).get("icon"):
    failures.append("bundle.icon vazio (Tauri exige icones)")

# frontendDist existe (dist/ nao precisa existir antes do build, mas o caminho
# deve ser relativo ao src-tauri)
fd = conf["build"]["frontendDist"]
if not fd.startswith(".."):
    failures.append(f"frontendDist inesperado: {fd}")

if (TAURI / "build.rs").is_file():
    print("  build.rs existe")
else:
    failures.append("build.rs ausente")

print()
if failures:
    print("FALHAS:")
    for item in failures:
        print("  -", item)
    sys.exit(1)
print("sem falhas")
