"""Confere o exemplo de frame do contrato (bridge_transport.md sec. 5.2) contra
a implementacao Rust, e outros vetores normativos.
"""

import re
import struct
import zlib
from pathlib import Path

ROOT = Path(r"C:\Users\marci\Desktop\modjavaparahorizons")
RUST = (ROOT / "launcher" / "src-tauri" / "src" / "bridge_monitor.rs").read_text(encoding="utf-8")
DOC = (ROOT / "docs" / "contracts" / "bridge_transport.md").read_text(encoding="utf-8")

failures = []

# 1. Vetores do contrato
checks = {
    b"123456789": 0xCBF43926,
    b"HZ HB 0001": 0xDE801219,
}
for payload, expected in checks.items():
    got = zlib.crc32(payload) & 0xFFFFFFFF
    status = "ok" if got == expected else "ERRO"
    print(f"crc32({payload!r}) = 0x{got:08X} esperado 0x{expected:08X} {status}")
    if got != expected:
        failures.append(f"vetor {payload!r}")

# 2. Frame de 18 bytes do documento
payload = b"HZ HB 0001"
frame = struct.pack("<I", len(payload)) + payload + struct.pack("<I", zlib.crc32(payload))
print("frame hex:", frame.hex())
expected_hex = "0a000000" + payload.hex() + "191280de"
if frame.hex() == expected_hex:
    print("  frame 18 bytes == bytes documentados (0a000000 ... 191280de): ok")
else:
    failures.append("bytes do frame nao conferem com o documento")

# 3. Os mesmos valores estao nos testes Rust?
for constant in ["0xDE80_1219", "0xCBF4_3926", "0x0A, 0x00, 0x00, 0x00", "0x19, 0x12, 0x80, 0xDE"]:
    if constant in RUST:
        print(f"  teste Rust contem {constant}: ok")
    else:
        failures.append(f"teste Rust sem {constant}")

# 4. Constantes normativas
norms = {
    "MAX_PAYLOAD_BYTES: u32 = 4 * 1024 * 1024": "MAX_PAYLOAD 4 MiB",
    "FRAME_OVERHEAD_BYTES: usize = LENGTH_PREFIX_BYTES + CHECKSUM_BYTES": "overhead = prefixo + crc",
    "READ_TIMEOUT: Duration = Duration::from_millis(5_000)": "read_timeout 5000",
    "WRITE_TIMEOUT: Duration = Duration::from_millis(5_000)": "write_timeout 5000",
    "0xEDB8_8320": "polinomio CRC-32/ISO-HDLC",
}
for snippet, label in norms.items():
    if snippet in RUST:
        print(f"  {label}: ok")
    else:
        failures.append(f"constante ausente no Rust: {label}")

if "4 * 1024 * 1024" in DOC and "4 194 304" in DOC:
    print("  documento confirma MAX_PAYLOAD 4 194 304: ok")
if "8 bytes" in DOC:
    print("  documento confirma overhead de 8 bytes: ok")

# 5. payload_len = 0 aceito (contrato sec. 4)
if "payload_len 0 e valido? | **Sim**" in DOC.replace("é", "e").replace("**", "**"):
    pass
if "e valido" in DOC.lower() and "payload_len 0" in DOC.lower():
    print("  documento: payload_len 0 VALIDO no enquadramento: ok")
if "rejects_empty" in RUST or "EmptyPayload" in RUST.split("#[cfg(test)]")[0]:
    failures.append("Rust ainda rejeita payload vazio no enquadramento (contrato diz que e valido)")
else:
    print("  Rust nao rejeita payload vazio no enquadramento: ok (confere com o contrato)")
if "empty_payload_is_accepted_by_framing" in RUST:
    print("  teste covering payload vazio presente: ok")
else:
    failures.append("sem teste para payload vazio aceito")

print()
if failures:
    print("FALHAS:")
    for item in failures:
        print("  -", item)
    raise SystemExit(1)
print("sem falhas")
