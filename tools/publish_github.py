"""
Publica o repositorio no GitHub via API (sem git instalado).

Motivo: esta maquina nao tem `git` nem rede para instala-lo. A API de conteudo
do GitHub permite criar a arvore (blobs + tree), o commit e atualizar a ref,
que e exatamente o que um push faz.

Respeita o .gitignore para nao versionar caches, jars de entrada ou artefatos.

Uso:
    python tools/publish_github.py --dry-run
    python tools/publish_github.py
"""
from __future__ import annotations

import base64
import fnmatch
import json
import sys
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

# Padroes do .gitignore que importam para o pacote publicado.
EXCLUDE_DIRS = {"__pycache__", ".git", "node_modules", "target", "dist", ".vite"}
EXCLUDE_FILES = {"*.pyc", "*.pyo", "*.log", "*.manifest.json"}
# Exceção: manifests que sao parte dos testes versionados
ALLOW = {"docs/contracts/mod_manifest.schema.json", "launcher/src-tauri/Cargo.toml"}


def token() -> str:
    return Path(r"C:\Users\marci\Desktop\tokens\tokengit.txt").read_text(encoding="utf-8").strip()


def api(method: str, url: str, payload: dict | None = None) -> dict:
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    req = urllib.request.Request(url, data=data, method=method)
    req.add_header("Authorization", f"token {token()}")
    req.add_header("User-Agent", "horizons-publisher")
    req.add_header("Accept", "application/vnd.github+json")
    if data:
        req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            return json.loads(resp.read().decode("utf-8") or "{}")
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", "replace")
        raise SystemExit(f"HTTP {exc.code} em {method} {url}\n{body}")


def collect() -> list[Path]:
    out: list[Path] = []
    for p in ROOT.rglob("*"):
        if not p.is_file():
            continue
        rel = p.relative_to(ROOT).as_posix()
        if any(part in EXCLUDE_DIRS for part in p.parts):
            continue
        if rel in ALLOW:
            out.append(p)
            continue
        if any(fnmatch.fnmatch(p.name, pat) for pat in EXCLUDE_FILES):
            continue
        if rel.startswith("input_jars/") and rel.endswith(".jar"):
            continue
        out.append(p)
    return sorted(out)


def main(argv: list[str]) -> int:
    owner, repo = "jose190901", "horizons-mod-bridge"
    dry = "--dry-run" in argv
    files = collect()
    total = sum(f.stat().st_size for f in files)
    print(f"arquivos a publicar: {len(files)} ({total} bytes)")
    for f in files[:8]:
        print("  ", f.relative_to(ROOT).as_posix())
    if len(files) > 8:
        print(f"   ... e {len(files)-8} outros")
    if dry:
        print("[dry-run] nada enviado.")
        return 0

    base = f"https://api.github.com/repos/{owner}/{repo}"
    print("\n1/4 lendo ref base ...")
    try:
        ref = api("GET", f"{base}/git/ref/heads/main")
        base_sha = ref["object"]["sha"]
        base_commit = api("GET", f"{base}/git/commits/{base_sha}")
        base_tree = base_commit["tree"]["sha"]
        parents = [base_sha]
        print("    commit raiz ausente: criando commit inicial")
    except SystemExit:
        # Repositorio recem-criado nao tem nenhuma ref (Git Repository is empty).
        base_tree = None
        parents = []
        print("    repositorio vazio -> primeiro commit")

    print(f"2/4 enviando {len(files)} blobs ...")
    tree_items = []
    for i, f in enumerate(files, 1):
        rel = f.relative_to(ROOT).as_posix()
        blob = api("POST", f"{base}/git/blobs", {
            "content": base64.b64encode(f.read_bytes()).decode("ascii"),
            "encoding": "base64",
        })
        tree_items.append({"path": rel, "mode": "100644", "type": "blob", "sha": blob["sha"]})
        if i % 25 == 0 or i == len(files):
            print(f"    {i}/{len(files)}")

    print("3/4 criando tree ...")
    tree_payload: dict = {"tree": tree_items}
    if base_tree:
        tree_payload["base_tree"] = base_tree
    tree = api("POST", f"{base}/git/trees", tree_payload)

    print("4/4 criando commit e atualizando main ...")
    commit_payload: dict = {
        "message": "Contratos do mod_manifest e do protocolo de ponte Java-Rust\n\n"
                   "- docs/contracts/mod_manifest.schema.json: schema do manifest (jar + modpack_index)\n"
                   "- docs/contracts/bridge_protocol.fbs: protocolo IPC FlatBuffers\n"
                   "- docs/contracts/bridge_transport.md: framing/transporte (LE + CRC-32 ISO-HDLC)\n"
                   "- tools/validate_manifest.py, tools/verify_fbs.py\n"
                   "- tools/inspector: inspetor estatico de jars (Fabric/Forge/NeoForge)\n"
                   "- bridge/, launcher/: esqueleto Java/Rust/Tauri (NAO compilado)",
        "tree": tree["sha"],
    }
    if parents:
        commit_payload["parents"] = parents
    commit = api("POST", f"{base}/git/commits", commit_payload)
    if parents:
        api("PATCH", f"{base}/git/refs/heads/main", {"sha": commit["sha"], "force": False})
    else:
        api("POST", f"{base}/git/refs", {"ref": "refs/heads/main", "sha": commit["sha"]})
    print(f"\nOK commit {commit['sha'][:10]} em https://github.com/{owner}/{repo}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
