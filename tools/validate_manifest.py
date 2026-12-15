"""
Validador de contrato — Horizons.

Implementa o subconjunto de JSON Schema 2020-12 efetivamente usado por
docs/contracts/mod_manifest.schema.json, em stdlib pura (sem dependencia do
pacote `jsonschema`).

Por que existe: o manifest e o contrato entre o Chat 1 (Inspetor), o Chat 2
(Ponte) e o Chat 3 (Conversor). Um manifest fora do contrato quebra os outros
dois chats, entao a validacao precisa ser executavel e repetivel.

Subconjunto suportado:
  type, required, properties, additionalProperties, patternProperties,
  items, enum, minimum, maximum, minItems, minLength, pattern, format
  (uuid/date-time), anyOf, allOf, if/then, $defs/$ref (refs locais "#/$defs/x").

Uso:
    python tools/validate_manifest.py docs/contracts/mod_manifest.json
    python tools/validate_manifest.py <arquivo> [<arquivo> ...]
    python tools/validate_manifest.py --selftest
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any

SCHEMA_PATH = Path(__file__).resolve().parent.parent / "docs" / "contracts" / "mod_manifest.schema.json"


class ValidationError(Exception):
    """Erro de validacao com caminho JSON-Pointer-ish para mensagens uteis."""

    def __init__(self, path: str, message: str) -> None:
        super().__init__(f"{path or '$'}: {message}")
        self.path = path or "$"
        self.message = message


# --------------------------------------------------------------------------
# Mapa tipo JSON <-> tipo Python
# --------------------------------------------------------------------------
def _is_type(value: Any, name: str) -> bool:
    if name == "object":
        return isinstance(value, dict)
    if name == "array":
        return isinstance(value, list)
    if name == "string":
        return isinstance(value, str)
    if name == "integer":
        # bool e subclasse de int em Python; JSON distingue os dois.
        return isinstance(value, int) and not isinstance(value, bool)
    if name == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if name == "boolean":
        return isinstance(value, bool)
    if name == "null":
        return value is None
    raise ValidationError("", f"tipo desconhecido no schema: {name!r}")


def _resolve_ref(root: dict[str, Any], ref: str) -> dict[str, Any]:
    if not ref.startswith("#/"):
        raise ValidationError("", f"$ref remoto nao suportado: {ref!r}")
    node: Any = root
    for part in ref[2:].split("/"):
        part = part.replace("~1", "/").replace("~0", "~")
        if not isinstance(node, dict) or part not in node:
            raise ValidationError("", f"$ref nao resolvivel: {ref!r}")
        node = node[part]
    return node


def _check_format(value: str, fmt: str, path: str) -> None:
    if fmt == "uuid":
        try:
            uuid.UUID(value)
        except ValueError:
            raise ValidationError(path, f"nao e um UUID valido: {value!r}") from None
    elif fmt == "date-time":
        txt = value[:-1] + "+00:00" if value.endswith("Z") else value
        try:
            datetime.fromisoformat(txt)
        except ValueError:
            raise ValidationError(path, f"nao e um date-time RFC3339 valido: {value!r}") from None
    # Outros formatos sao anotacoes, nao assercoes (2020-12 default).


def validate(instance: Any, schema: dict[str, Any], root: dict[str, Any], path: str = "") -> None:
    """Valida `instance` contra `schema`. Levanta ValidationError no primeiro erro."""
    if "$ref" in schema:
        return validate(instance, _resolve_ref(root, schema["$ref"]), root, path)

    # allOf / anyOf / if-then
    for sub in schema.get("allOf", []):
        validate(instance, sub, root, path)

    if "anyOf" in schema:
        errors: list[str] = []
        for sub in schema["anyOf"]:
            try:
                validate(instance, sub, root, path)
                break
            except ValidationError as exc:
                errors.append(exc.message)
        else:
            raise ValidationError(path, "nao satisfaz nenhum schema de anyOf: " + " | ".join(errors))

    if "if" in schema:
        try:
            validate(instance, schema["if"], root, path)
        except ValidationError:
            if "else" in schema:
                validate(instance, schema["else"], root, path)
        else:
            if "then" in schema:
                validate(instance, schema["then"], root, path)

    if "type" in schema:
        types = schema["type"] if isinstance(schema["type"], list) else [schema["type"]]
        if not any(_is_type(instance, t) for t in types):
            raise ValidationError(path, f"esperado {types}, recebido {type(instance).__name__}")

    if "const" in schema and instance != schema["const"]:
        raise ValidationError(path, f"valor {instance!r} diferente de const {schema['const']!r}")

    if "not" in schema:
        try:
            validate(instance, schema["not"], root, path)
        except ValidationError:
            pass
        else:
            raise ValidationError(path, "instancia satisfaz schema proibido em 'not'")

    if "enum" in schema and instance not in schema["enum"]:
        raise ValidationError(path, f"valor {instance!r} fora do enum {schema['enum']}")

    if isinstance(instance, str):
        if "minLength" in schema and len(instance) < schema["minLength"]:
            raise ValidationError(path, f"string menor que minLength={schema['minLength']}")
        if "pattern" in schema and not re.search(schema["pattern"], instance):
            raise ValidationError(path, f"nao casa com pattern {schema['pattern']!r}: {instance!r}")
        if "format" in schema:
            _check_format(instance, schema["format"], path)

    if isinstance(instance, (int, float)) and not isinstance(instance, bool):
        if "minimum" in schema and instance < schema["minimum"]:
            raise ValidationError(path, f"menor que minimum={schema['minimum']}")
        if "maximum" in schema and instance > schema["maximum"]:
            raise ValidationError(path, f"maior que maximum={schema['maximum']}")

    if isinstance(instance, list):
        if "minItems" in schema and len(instance) < schema["minItems"]:
            raise ValidationError(path, f"array com menos de minItems={schema['minItems']}")
        items = schema.get("items")
        if isinstance(items, dict):
            for i, item in enumerate(instance):
                validate(item, items, root, f"{path}[{i}]")

    if isinstance(instance, dict):
        for key in schema.get("required", []):
            if key not in instance:
                raise ValidationError(path, f"campo obrigatorio ausente: {key!r}")

        props = schema.get("properties", {})
        pattern_props = schema.get("patternProperties", {})
        additional = schema.get("additionalProperties", True)

        for key, value in instance.items():
            child = f"{path}.{key}"
            matched = False
            if key in props:
                validate(value, props[key], root, child)
                matched = True
            for pat, sub in pattern_props.items():
                if re.search(pat, key):
                    validate(value, sub, root, child)
                    matched = True
            if not matched:
                if additional is False:
                    raise ValidationError(path, f"propriedade nao permitida: {key!r}")
                elif isinstance(additional, dict):
                    validate(value, additional, root, child)


def validate_file(manifest_path: Path, schema_path: Path = SCHEMA_PATH) -> None:
    schema = json.loads(schema_path.read_text(encoding="utf-8"))
    data = json.loads(manifest_path.read_text(encoding="utf-8"))
    validate(data, schema, schema)


# --------------------------------------------------------------------------
# Selftest: prova que o validador ACEITA manifests bons e REJEITA ruins.
# --------------------------------------------------------------------------
def _minimal_manifest() -> dict[str, Any]:
    return {
        "schema_version": "1.0.0",
        "manifest_id": "0f8fad5b-d9cb-469f-a165-70867728950e",
        "generated_at": "2026-12-15T22:10:46Z",
        "kind": "jar",
        "source": {"file_name": "mod.jar", "sha256": "a" * 64, "size_bytes": 1234},
        "mod": {"id": "example", "version": "1.0.0", "loaders": [{"loader": "fabric", "metadata_file": "fabric.mod.json"}]},
        "target_decision": {"route": "bridge", "confidence": 0.9, "reasons": ["usa mixins"]},
        "content": {
            "assets": {"textures": [], "models": [], "sounds": [], "lang": [], "blockstates": [], "other": []},
            "data": {"recipes": [], "tags": [], "loot_tables": [], "advancements": [], "other": []},
            "classes": {"total": 0, "packages": [], "entry_points": []},
            "mixins": {"configs": [], "targets": [], "injection_count": 0},
            "native": {"libraries": []},
            "other": [],
        },
    }


def _minimal_modpack() -> dict[str, Any]:
    return {
        "schema_version": "1.0.0",
        "manifest_id": "1c9ba7e2-7f39-4b1d-9d0d-2b8f9a1e5c33",
        "generated_at": "2026-12-15T22:10:46Z",
        "kind": "modpack_index",
        "modpack": {
            "name": "MyPack",
            "jar_count": 1,
            "entries": [
                {
                    "manifest_id": "0f8fad5b-d9cb-469f-a165-70867728950e",
                    "sha256": "b" * 64,
                    "local_path": "mods/example.jar",
                    "route": "bridge",
                }
            ],
        },
    }


def _mutate(fn) -> dict[str, Any]:
    import copy

    m = copy.deepcopy(_minimal_manifest())
    fn(m)
    return m


def selftest() -> int:
    schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
    failures = 0

    cases_bad = [
        ("route invalido", _mutate(lambda m: m["target_decision"].__setitem__("route", "whatever"))),
        ("sem target_decision", _mutate(lambda m: m.pop("target_decision"))),
        ("confidence > 1", _mutate(lambda m: m["target_decision"].__setitem__("confidence", 1.5))),
        ("sha256 curto", _mutate(lambda m: m["source"].__setitem__("sha256", "abc"))),
        ("uuid invalido", _mutate(lambda m: m.__setitem__("manifest_id", "nao-e-uuid"))),
        ("date-time invalido", _mutate(lambda m: m.__setitem__("generated_at", "ontem"))),
        ("campo extra top-level", _mutate(lambda m: m.__setitem__("campo_proibido", 1))),
        ("reasons vazio", _mutate(lambda m: m["target_decision"].__setitem__("reasons", []))),
        ("loader invalido", _mutate(lambda m: m["mod"]["loaders"][0].__setitem__("loader", "liteloader"))),
        ("sem content", _mutate(lambda m: m.pop("content"))),
        ("schema_version sem patch", _mutate(lambda m: m.__setitem__("schema_version", "1.0"))),
        ("size_bytes string", _mutate(lambda m: m["source"].__setitem__("size_bytes", "1234"))),
        ("classes com chave desconhecida", _mutate(lambda m: m["content"]["classes"].__setitem__("foo", 1))),
        ("assets com categoria invalida (espaco)", _mutate(lambda m: m["content"]["assets"].__setitem__("bad key", []))),
        ("injection_type invalido", _mutate(lambda m: m["content"]["mixins"]["targets"].append(
            {"target_class": "a.B", "mixins": ["C"], "injection_types": ["teleport"]}))),
        ("kind invalido", _mutate(lambda m: m.__setitem__("kind", "zip"))),
        ("sem kind", _mutate(lambda m: m.pop("kind"))),
        ("jar sem source", _mutate(lambda m: m.pop("source"))),
        ("modpack com content (proibido)", {
            **{k: v for k, v in _minimal_modpack().items() if k != "modpack"},
            "modpack": _minimal_modpack()["modpack"],
            "content": _minimal_manifest()["content"],
        }),
        ("jar sem sha mas com size", _mutate(lambda m: m["source"].pop("sha256"))),
    ]
    cases_good = [
        ("minimo valido", _minimal_manifest()),
        ("sem sha/size (agregacao)", _mutate(lambda m: m.__setitem__("source", {"file_name": "x.jar"}))),
        ("categoria extra em assets", _mutate(lambda m: m["content"]["assets"].__setitem__("shaders", ["a.fsh"]))),
        ("mod sem version", _mutate(lambda m: m["mod"].pop("version"))),
        ("com warnings e producer", _mutate(lambda m: (m.__setitem__("warnings", [{"code": "X", "message": "y"}])))),
        ("indice de modpack valido", _minimal_modpack()),
        ("modpack sem entries", {"schema_version": "1.0.0",
                                 "manifest_id": "1c9ba7e2-7f39-4b1d-9d0d-2b8f9a1e5c33",
                                 "generated_at": "2026-12-15T22:10:46Z",
                                 "kind": "modpack_index",
                                 "modpack": {"name": "vazio"}}),
    ]

    for name, doc in cases_good:
        try:
            validate(doc, schema, schema)
        except ValidationError as exc:
            failures += 1
            print(f"[FALHA] deveria ACEITAR -- {name}: {exc}")

    for name, doc in cases_bad:
        try:
            validate(doc, schema, schema)
        except ValidationError:
            pass
        else:
            failures += 1
            print(f"[FALHA] deveria REJEITAR -- {name}")

    total = len(cases_good) + len(cases_bad)
    print(f"selftest: {total - failures}/{total} casos corretos")
    return 1 if failures else 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Valida mod_manifest.json contra o contrato Horizons.")
    ap.add_argument("files", nargs="*", type=Path)
    ap.add_argument("--selftest", action="store_true", help="roda os casos internos do validador")
    args = ap.parse_args(argv)

    if args.selftest:
        return selftest()
    if not args.files:
        ap.print_help()
        return 2

    rc = 0
    for f in args.files:
        try:
            validate_file(f)
        except ValidationError as exc:
            rc = 1
            print(f"INVALIDO {f}: {exc}")
        except FileNotFoundError:
            rc = 1
            print(f"NAO ENCONTRADO {f}")
        except json.JSONDecodeError as exc:
            rc = 1
            print(f"JSON INVALIDO {f}: {exc}")
        else:
            print(f"OK       {f}")
    return rc


if __name__ == "__main__":
    sys.exit(main())
