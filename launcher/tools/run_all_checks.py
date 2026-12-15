"""Executa todas as verificacoes estaticas do launcher e resume o resultado.

Nao substitui cargo/cargo test. Uso:
    <python> launcher/tools/run_all_checks.py
"""

import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
PYTHON = sys.executable

SCRIPTS = [
    ("verify_static.py", "JSON, balanceamento, modulos, serde x schema, TS x schema, wiring"),
    ("verify_extra.py", "refs entre modulos, CRC32 vs zlib, imports nao usados, imports TS"),
    ("verify_cargo.py", "Cargo.toml (TOML), icones, build.rs"),
    ("verify_fixtures.py", "fixtures dos testes Rust contra o schema real"),
    ("verify_bridge_contract.py", "framing/CRC contra docs/contracts/bridge_transport.md"),
]

summary = []
for script, description in SCRIPTS:
    print("=" * 78)
    print(f"{script} — {description}")
    print("=" * 78)
    result = subprocess.run(
        [PYTHON, str(HERE / script)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    output = result.stdout + result.stderr
    # Mostra so o resumo para scripts muito verbosos.
    lines = [line for line in output.splitlines() if line.strip()]
    if script == "verify_static.py":
        lines = [line for line in lines if line.startswith(("FAIL", "WARN", "checks:"))]
    print("\n".join(lines))
    summary.append((script, result.returncode == 0))

print()
print("=" * 78)
print("RESUMO")
print("=" * 78)
ok_all = True
for script, passed in summary:
    print(f"  {'PASS' if passed else 'FAIL'}  {script}")
    ok_all = ok_all and passed
print()
print("TODAS AS VERIFICACOES PASSARAM" if ok_all else "HOUVE FALHAS")
sys.exit(0 if ok_all else 1)
