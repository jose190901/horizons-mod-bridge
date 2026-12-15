"""Valida as fixtures JSON dos testes Rust contra o schema real (sem jsonschema).

Cobre: required, allOf if/then (incluindo `not`), anyOf, enum, type,
additionalProperties/patternProperties e minItems.
"""

import json
import re
import sys
from pathlib import Path

ROOT = Path(r"C:\Users\marci\Desktop\modjavaparahorizons")
SCHEMA = json.loads(
    (ROOT / "docs" / "contracts" / "mod_manifest.schema.json").read_text(encoding="utf-8")
)
RUST = (ROOT / "launcher" / "src-tauri" / "src" / "manifest.rs").read_text(encoding="utf-8")

TYPES = {
    "object": dict,
    "array": list,
    "string": str,
    "integer": int,
    "number": (int, float),
    "boolean": bool,
}


def check(value, schema, path="$"):
    errors = []

    declared = schema.get("type")
    if declared and declared in TYPES:
        expected = TYPES[declared]
        ok_type = isinstance(value, expected)
        if declared in ("integer", "number") and isinstance(value, bool):
            ok_type = False
        if not ok_type:
            return [f"{path}: esperado {declared}, veio {type(value).__name__}"]

    if "enum" in schema and value not in schema["enum"]:
        errors.append(f"{path}: {value!r} fora do enum {schema['enum']}")
    if "const" in schema and value != schema["const"]:
        errors.append(f"{path}: esperado const {schema['const']!r}, veio {value!r}")

    if isinstance(value, dict):
        for key in schema.get("required", []):
            if key not in value:
                errors.append(f"{path}: campo obrigatorio ausente '{key}'")
        props = schema.get("properties", {})
        pattern_props = schema.get("patternProperties", {})
        if schema.get("additionalProperties") is False:
            extra = [
                key
                for key in value
                if key not in props
                and not any(re.search(pattern, key) for pattern in pattern_props)
            ]
            if extra:
                errors.append(f"{path}: chaves nao permitidas {extra}")
        for pattern, sub in pattern_props.items():
            for key, item in value.items():
                if key not in props and re.search(pattern, key):
                    errors.extend(check(item, sub, f"{path}.{key}"))
        for key, sub in props.items():
            if key in value:
                errors.extend(check(value[key], sub, f"{path}.{key}"))

    if isinstance(value, list):
        if "minItems" in schema and len(value) < schema["minItems"]:
            errors.append(f"{path}: minItems {schema['minItems']} (tem {len(value)})")
        if "items" in schema:
            for index, item in enumerate(value):
                errors.extend(check(item, schema["items"], f"{path}[{index}]"))

    if isinstance(value, str) and "pattern" in schema:
        if not re.search(schema["pattern"], value):
            errors.append(f"{path}: '{value}' nao casa com {schema['pattern']}")

    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if "minimum" in schema and value < schema["minimum"]:
            errors.append(f"{path}: menor que minimum {schema['minimum']}")
        if "maximum" in schema and value > schema["maximum"]:
            errors.append(f"{path}: maior que maximum {schema['maximum']}")

    for index, sub in enumerate(schema.get("allOf", [])):
        if "if" in sub:
            if not check(value, sub["if"], path + ".if"):
                errors.extend(check(value, sub.get("then", {}), f"{path}.allOf[{index}]"))
        else:
            errors.extend(check(value, sub, f"{path}.allOf[{index}]"))

    if "anyOf" in schema:
        if not any(not check(value, sub, path) for sub in schema["anyOf"]):
            errors.append(f"{path}: nenhum anyOf satisfeito")

    if "if" in schema and "then" in schema:
        if not check(value, schema["if"], path):
            errors.extend(check(value, schema["then"], path + ".then"))

    if "not" in schema and not check(value, schema["not"], path + ".not"):
        errors.append(f"{path}: viola o 'not' do schema")

    return errors


failures = []
validated = 0

# Fixtures que os testes Rust usam de proposito como INVALIDAS (devem ser
# rejeitadas pelo schema).
EXPECT_INVALID = {
    2: "content proibido em kind=modpack_index",
}

fixtures = re.findall(r'r#"(\{.*?\})"#', RUST, re.S)
print(f"fixtures JSON encontradas: {len(fixtures)}")
for index, text in enumerate(fixtures):
    try:
        value = json.loads(text)
    except json.JSONDecodeError as exc:
        print(f"  fixture {index}: nao e JSON estatico ({exc}) -> ignorada")
        continue
    validated += 1
    kind = value.get("kind", "(default jar)")
    errors = check(value, SCHEMA)
    if index in EXPECT_INVALID:
        if errors:
            print(
                f"  fixture {index} (kind={kind}): rejeitada como esperado "
                f"[{EXPECT_INVALID[index]}]"
            )
        else:
            failures.append(
                f"fixture {index}: deveria ser INVALIDA ({EXPECT_INVALID[index]}) mas o schema aceitou"
            )
        continue
    if errors:
        for error in errors:
            failures.append(f"fixture {index} (kind={kind}): {error}")
    else:
        print(f"  fixture {index} (kind={kind}): VALIDA")

# A fixture principal tambem e transformada pelos testes.
base = json.loads(fixtures[0])

variants = {
    # `kind` e OBRIGATORIO no schema (apesar de `default: "jar"`, que so vale
    # para quem aplica defaults, nao para validacao). O teste Rust
    # `default_kind_is_jar` cobre apenas o comportamento do launcher.
    "sem kind (INVALIDA no schema; launcher trata como jar)": True,
    "sem native (INVALIDA)": True,
    "assets.shaders extra (patternProperties)": False,
}
mutators = {
    "sem kind (INVALIDA no schema; launcher trata como jar)": lambda v: v.pop("kind"),
    "sem native (INVALIDA)": lambda v: v["content"].pop("native"),
    "assets.shaders extra (patternProperties)":
        lambda v: v["content"]["assets"].__setitem__("shaders", ["a.frag"]),
}
for label, expect_invalid in variants.items():
    value = json.loads(json.dumps(base))
    mutators[label](value)
    errors = check(value, SCHEMA)
    if expect_invalid:
        if errors:
            print(f"  transformacao '{label}': rejeitada pelo schema (ok)")
        else:
            failures.append(f"transformacao '{label}': schema deveria rejeitar")
    else:
        if errors:
            failures.append(f"transformacao '{label}': {errors}")
        else:
            print(f"  transformacao '{label}': VALIDA")

print()
if failures:
    print("FALHAS:")
    for item in failures:
        print("  -", item)
    sys.exit(1)
print(f"sem falhas ({validated} fixtures estaticas validadas)")
