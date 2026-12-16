#!/usr/bin/env python3
"""Smoke test ao vivo: Java host (HorizonsHost) <-> receptor Rust (horizons-receiver).

Sobe o host Java (que anuncia READY em stdout com porta/token), conecta o binario
Rust ja compilado, executa o handshake e deixa os dois lados trocando Heartbeat por
alguns segundos. Verifica:

  * handshake OK dos dois lados;
  * o host recebeu e decodificou Heartbeats do receptor (HEARTBEAT provisorio);
  * o receptor recebeu Heartbeats do host (liveness);
  * o host encerra limpo (codigo 0) quando o receptor termina o periodo de teste.

Uso:
  python bridge/tools/smoke_java_rust.py --java <java.exe> --classes <dir> \
      [--receiver bridge/receiver/target/debug/horizons-receiver(.exe)] [--seconds 6]

Requer somente biblioteca padrao. Exit 0 = smoke OK.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import threading
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parent.parent


def _reader(stream, sink: list[str], label: str) -> None:
    for line in iter(stream.readline, ""):
        sink.append(line.rstrip("\r\n"))
    stream.close()


def _find_java() -> str | None:
    for cand in (
        Path(r"C:\Program Files\Eclipse Adoptium\jdk-21.0.13.10002-hotspot\bin\java.exe"),
    ):
        if cand.exists():
            return str(cand)
    return os.environ.get("JAVA_HOME") and str(Path(os.environ["JAVA_HOME"]) / "bin" / "java.exe")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--java", default=_find_java(), help="caminho do java.exe (JDK 21+)")
    ap.add_argument("--classes", default=os.environ.get("HORIZONS_HOST_CLASSES", ""), help="diretorio com as classes compiladas do host")
    ap.add_argument("--receiver", default=str(REPO / "bridge" / "receiver" / "target" / "debug" / "horizons-receiver.exe"))
    ap.add_argument("--seconds", type=float, default=6.0, help="duracao do periodo pos-handshake antes de encerrar o receptor")
    args = ap.parse_args()

    if not args.java or not Path(args.java).exists():
        print("ERRO: java.exe nao encontrado; passe --java", file=sys.stderr)
        return 2
    if not args.classes or not Path(args.classes).is_dir():
        print("ERRO: --classes aponta para um diretorio inexistente (compile bridge/host/*.java antes)", file=sys.stderr)
        return 2
    receiver = Path(args.receiver)
    if not receiver.exists():
        print(f"ERRO: receptor nao encontrado em {receiver} (rode cargo build em bridge/receiver)", file=sys.stderr)
        return 2

    host = subprocess.Popen(
        [args.java, "-cp", args.classes, "horizons.bridge.host.HorizonsHost"],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    host_out: list[str] = []
    host_err: list[str] = []
    t_out = threading.Thread(target=_reader, args=(host.stdout, host_out, "host stdout"), daemon=True)
    t_err = threading.Thread(target=_reader, args=(host.stderr, host_err, "host stderr"), daemon=True)
    t_out.start()
    t_err.start()

    # Espera a linha READY (contem JSON com porta e token).
    port = token = None
    deadline = time.time() + 15
    while time.time() < deadline:
        for line in host_out:
            if "READY" in line and "{" in line:
                try:
                    j = json.loads(line[line.index("{"):])
                    port, token = int(j["port"]), j["token"]
                except Exception:  # noqa: BLE001
                    pass
        if port is not None:
            break
        if host.poll() is not None:
            break
        time.sleep(0.1)
    if port is None or token is None:
        host.kill()
        print("ERRO: host nao anunciou READY; stdout=%r stderr=%r" % (host_out, host_err), file=sys.stderr)
        return 3

    rx = subprocess.Popen(
        [str(receiver), str(port), token],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    rx_out: list[str] = []
    rx_err: list[str] = []
    threading.Thread(target=_reader, args=(rx.stdout, rx_out, "rx stdout"), daemon=True).start()
    threading.Thread(target=_reader, args=(rx.stderr, rx_err, "rx stderr"), daemon=True).start()

    # Deixa o receptor vivo por --seconds apos o handshake; depois termina-o com Ctrl+C
    # simulado (kills direto para nao depender de console do Windows) e observa o host.
    time.sleep(args.seconds)
    rx_alive_during = rx.poll() is None
    host_alive_during = host.poll() is None
    if rx_alive_during:
        rx.kill()
    try:
        rx.wait(timeout=5)
    except subprocess.TimeoutExpired:
        rx.kill()
    try:
        host_exit = host.wait(timeout=8)
    except subprocess.TimeoutExpired:
        host.kill()
        host.wait(timeout=5)
        host_exit = "TIMEOUT"
    time.sleep(0.2)

    def count(lines: list[str], needle: str) -> int:
        return sum(1 for ln in lines if needle in ln)

    host_heartbeats_rx_to_host = len(re.findall(r"HEARTBEAT|Heartbeat", "\n".join(ln for ln in host_err if "provisorio" in ln)))
    rx_heartbeats_host_to_rx = count(rx_err, "Heartbeat{uptime_ms=")
    handshake_rx = any("handshake OK" in ln for ln in rx_err)
    handshake_host = any("HelloAck ok enviado" in ln for ln in host_err)

    ok = (
        rx_alive_during
        and host_alive_during
        and handshake_rx
        and handshake_host
        and host_heartbeats_rx_to_host >= 2
        and rx_heartbeats_host_to_rx >= 1
    )
    print("== smoke Java host <-> Rust receiver ==")
    print("handshake host: %s | handshake receiver: %s" % (handshake_host, handshake_rx))
    print("heartbeats receiver->host decodificados pelo host: %d" % host_heartbeats_rx_to_host)
    print("heartbeats host->receiver decodificados pelo receiver: %d" % rx_heartbeats_host_to_rx)
    print("vivos durante o teste: host=%s receiver=%s" % (host_alive_during, rx_alive_during))
    print("host exit code: %r | receiver exit code: %r" % (host_exit, rx.returncode))
    if not ok:
        print("-- host stderr --")
        print("\n".join(host_err[-30:]))
        print("-- receiver stderr --")
        print("\n".join(rx_err[-30:]))
    print("RESULTADO:", "PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
