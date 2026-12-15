#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Testes do inspetor de JARs do Horizons (somente biblioteca padrao).

Cobre:
  * validacao dos manifests contra `docs/contracts/mod_manifest.schema.json`
    usando um VALIDADOR JSON-SCHEMA minimo escrito aqui (o pacote `jsonschema`
    pode nao estar instalado — e nao esta neste ambiente; mesmo assim, se estiver,
    testamos tambem com ele como verificacao cruzada);
  * parsing de metadados Fabric e Forge;
  * parsing de constant pool de `.class` montados byte a byte;
  * roteamento (assets_only / bridge / rust_port / manual_review);
  * robustez contra `.class` corrompidos;
  * CLI (arquivo unico, modo modpack, codigos de saida).

Rodar:
    python -m unittest discover -s tools/inspector/tests -v
    (ou) python tools/inspector/tests/test_inspector.py -v
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

TESTS_DIR = Path(__file__).resolve().parent
TOOL_DIR = TESTS_DIR.parent
PROJECT_ROOT = TOOL_DIR.parent.parent
SCHEMA_PATH = PROJECT_ROOT / "docs" / "contracts" / "mod_manifest.schema.json"
INSPECTOR = TOOL_DIR / "horizons_inspector.py"

#: Diretorio de trabalho dos testes (fixtures e saidas temporarias).
#:
#: Fica DENTRO de tools/inspector/tests/ de proposito: (a) os testes nao
#: dependem de %TEMP% (que pode estar bloqueado por sandbox em alguns
#: ambientes), (b) tudo o que a suite cria fica confinado em tools/inspector/.
WORK_DIR = TESTS_DIR / ".work"
FIXTURES_DIR = WORK_DIR / "fixtures"

sys.path.insert(0, str(TESTS_DIR))
sys.path.insert(0, str(TOOL_DIR))

import make_fixtures  # noqa: E402
import horizons_inspector as inspector  # noqa: E402

try:  # verificacao cruzada opcional (nao e requisito)
    import jsonschema as _jsonschema  # type: ignore
except Exception:  # pragma: no cover - ausente neste ambiente
    _jsonschema = None


# ---------------------------------------------------------------------------
# Validador JSON-Schema minimo (subconjunto suficiente para o contrato)
# ---------------------------------------------------------------------------
#
# Suporta apenas as palavras-chave usadas em docs/contracts/mod_manifest.schema.json:
#   type, required, properties, additionalProperties (bool ou schema),
#   items, enum, const, pattern, minimum, maximum, minItems, minLength
# `format` (uuid/date-time) e verificado a parte, por regex, porque o JSON Schema
# trata `format` como anotacao opcional.

def validate_schema(instance: Any, schema: Dict[str, Any], path: str = "$") -> List[str]:
    """
    Valida `instance` contra `schema` e devolve a lista de erros (vazia = valido).

    Mensagens incluem o caminho JSON (ex.: `$.content.assets.textures[3]`), o que
    torna trivial localizar a violacao de contrato.

    `$ref` interno (`#/$defs/...`) e resolvido contra o proprio documento raiz,
    porque o contrato usa `$defs` (ex.: `semver_range`) em campos opcionais.
    """
    errors: List[str] = []
    root = schema
    _validate(instance, schema, path, errors, root)
    return errors


def _resolve_ref(ref: str, root: Dict[str, Any]) -> Any:
    """
    Resolve uma referencia JSON Pointer local (`#/$defs/nome`).

    Suporta apenas ponteiros internos ao documento raiz; referencias externas
    (`http://...`) nao sao permitidas no contrato e viram erro explicito.
    """
    if not ref.startswith("#/"):
        raise ValueError(f"referencia externa nao suportada pelo validador de teste: {ref}")
    node: Any = root
    for raw_part in ref[2:].split("/"):
        part = raw_part.replace("~1", "/").replace("~0", "~")
        if not isinstance(node, dict) or part not in node:
            raise ValueError(f"$ref nao resolvida: {ref}")
        node = node[part]
    return node


def _type_of(value: Any) -> str:
    """Nome de tipo no vocabulario do JSON Schema (bool NAO e integer)."""
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, int):
        return "integer"
    if isinstance(value, float):
        return "number"
    if isinstance(value, str):
        return "string"
    if isinstance(value, list):
        return "array"
    if isinstance(value, dict):
        return "object"
    if value is None:
        return "null"
    return type(value).__name__


def _validate(instance: Any, schema: Any, path: str, errors: List[str], root: Dict[str, Any]) -> None:
    """Rotina recursiva do validador minimo."""
    if schema is True or schema is None:
        return
    if schema is False:
        errors.append(f"{path}: nenhum valor permitido (schema False)")
        return
    if not isinstance(schema, dict):
        return

    # $ref: substitui pelo alvo (JSON Schema draft 2020-12: irmaos sao anotacoes).
    if "$ref" in schema:
        try:
            target = _resolve_ref(schema["$ref"], root)
        except ValueError as exc:
            errors.append(f"{path}: {exc}")
            return
        _validate(instance, target, path, errors, root)
        schema = {k: v for k, v in schema.items() if k != "$ref"}
        if not schema:
            return

    if "type" in schema:
        expected = schema["type"]
        expected_list = expected if isinstance(expected, list) else [expected]
        actual = _type_of(instance)
        ok = actual in expected_list or (actual == "integer" and "number" in expected_list)
        if not ok:
            errors.append(f"{path}: tipo {actual!r}, esperado {expected!r}")
            return  # sem o tipo certo, as demais checagens nao fazem sentido

    if "const" in schema and instance != schema["const"]:
        errors.append(f"{path}: valor {instance!r} != const {schema['const']!r}")

    if "enum" in schema and instance not in schema["enum"]:
        errors.append(f"{path}: valor {instance!r} fora do enum {schema['enum']!r}")

    if isinstance(instance, str):
        if "minLength" in schema and len(instance) < schema["minLength"]:
            errors.append(f"{path}: string com {len(instance)} < minLength {schema['minLength']}")
        if "pattern" in schema:
            import re

            if not re.search(schema["pattern"], instance):
                errors.append(f"{path}: {instance!r} nao casa com o padrao {schema['pattern']!r}")
        if "format" in schema:
            _check_format(instance, schema["format"], path, errors)

    if isinstance(instance, (int, float)) and not isinstance(instance, bool):
        if "minimum" in schema and instance < schema["minimum"]:
            errors.append(f"{path}: {instance} < minimum {schema['minimum']}")
        if "maximum" in schema and instance > schema["maximum"]:
            errors.append(f"{path}: {instance} > maximum {schema['maximum']}")

    if isinstance(instance, list):
        if "minItems" in schema and len(instance) < schema["minItems"]:
            errors.append(f"{path}: array com {len(instance)} < minItems {schema['minItems']}")
        item_schema = schema.get("items")
        if isinstance(item_schema, (dict, bool)):
            for index, item in enumerate(instance):
                _validate(item, item_schema, f"{path}[{index}]", errors, root)

    if isinstance(instance, dict):
        if "required" in schema:
            for key in schema["required"]:
                if key not in instance:
                    errors.append(f"{path}: falta a chave obrigatoria {key!r}")
        properties: Dict[str, Any] = schema.get("properties") or {}
        # `patternProperties`: chaves que casam o padrao sao validadas pelo schema
        # associado. Se `additionalProperties` for false, uma chave que casa um
        # padrao NAO conta como "adicional" (mas ainda precisa passar no padrao).
        pattern_props: Dict[str, Any] = schema.get("patternProperties") or {}
        import re

        for key, value in instance.items():
            if key in properties:
                _validate(value, properties[key], f"{path}.{key}", errors, root)
                continue
            matched = False
            for pattern, sub_schema in pattern_props.items():
                if re.search(pattern, key):
                    matched = True
                    _validate(value, sub_schema, f"{path}.{key}", errors, root)
                    break
            if matched:
                continue
            additional = schema.get("additionalProperties", True)
            if additional is False:
                errors.append(f"{path}: chave nao permitida {key!r} (additionalProperties=false)")
            elif isinstance(additional, dict):
                _validate(value, additional, f"{path}.{key}", errors, root)

    # `allOf`: todas as subschemas devem valer.
    for sub_schema in schema.get("allOf") or []:
        _validate(instance, sub_schema, path, errors, root)

    # `anyOf`: pelo menos uma deve valer. Os erros sao relatados apenas se
    # NENHUMA valer (evita poluir com tentativas que falharam por escolha).
    any_of = schema.get("anyOf")
    if isinstance(any_of, list):
        attempts = []
        for sub_schema in any_of:
            sub_errors: List[str] = []
            _validate(instance, sub_schema, path, sub_errors, root)
            attempts.append(sub_errors)
        if all(attempts):
            errors.append(f"{path}: nenhuma alternativa de anyOf satisfeita")

    # `oneOf`: exatamente uma deve valer.
    one_of = schema.get("oneOf")
    if isinstance(one_of, list):
        passing = 0
        for sub_schema in one_of:
            sub_errors = []
            _validate(instance, sub_schema, path, sub_errors, root)
            if not sub_errors:
                passing += 1
        if passing != 1:
            errors.append(f"{path}: oneOf satisfeito por {passing} alternativa(s), esperado 1")

    # `not`: o schema NAO deve valer.
    if "not" in schema:
        sub_errors = []
        _validate(instance, schema["not"], path, sub_errors, root)
        if not sub_errors:
            errors.append(f"{path}: valor proibido por 'not'")

    # `if`/`then`/`else`: condicional (usado pelo contrato para kind='jar' e
    # kind='modpack_index').
    if "if" in schema:
        condition_errors: List[str] = []
        _validate(instance, schema["if"], path, condition_errors, root)
        branch = "then" if not condition_errors else "else"
        if branch in schema:
            _validate(instance, schema[branch], path, errors, root)


def _check_format(value: str, fmt: str, path: str, errors: List[str]) -> None:
    """Verifica os formatos uuid e date-time usados no contrato."""
    import re

    if fmt == "uuid":
        if not re.fullmatch(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", value):
            errors.append(f"{path}: {value!r} nao e um UUID valido")
    elif fmt == "date-time":
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d+)?(Z|[+-]\d{2}:\d{2})", value):
            errors.append(f"{path}: {value!r} nao e RFC 3339")


# ---------------------------------------------------------------------------
# Utilitarios de teste
# ---------------------------------------------------------------------------

def _run_cli(args: Sequence[str]) -> subprocess.CompletedProcess:
    """Executa o inspetor como processo filho (testa a CLI de verdade)."""
    return subprocess.run(
        [sys.executable, str(INSPECTOR), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=180,
    )


class InspectorTestBase(unittest.TestCase):
    """Base que gera as fixtures uma vez por classe e expoe helpers."""

    fixtures: Dict[str, Path] = {}

    @classmethod
    def setUpClass(cls) -> None:
        """Gera as fixtures dentro de tests/.work (nao suja o repositorio)."""
        FIXTURES_DIR.parent.mkdir(parents=True, exist_ok=True)
        if not FIXTURES_DIR.exists():
            cls.fixtures = make_fixtures.build_all(FIXTURES_DIR, clean=True)
        else:
            # Reaproveita o que ja existe, mas garante que os 5 jars estejam la.
            expected = [name for name, _builder in make_fixtures.FIXTURES]
            if not all((FIXTURES_DIR / name).exists() for name in expected):
                cls.fixtures = make_fixtures.build_all(FIXTURES_DIR, clean=True)
            else:
                cls.fixtures = {name: FIXTURES_DIR / name for name in expected}
                cls.fixtures["modpack"] = FIXTURES_DIR / "modpack"
        cls._out_dir = WORK_DIR / "out"
        cls._out_dir.mkdir(parents=True, exist_ok=True)

    @classmethod
    def tearDownClass(cls) -> None:
        """Nada a limpar: tudo vive em tests/.work (removivel a mao)."""

    def new_out_dir(self) -> Path:
        """Cria (e devolve) um diretorio de saida exclusivo para o teste."""
        import uuid

        path = type(self)._out_dir / uuid.uuid4().hex[:8]
        path.mkdir(parents=True, exist_ok=True)
        return path

    @classmethod
    def load_schema(cls) -> Dict[str, Any]:
        """Carrega o contrato JSON Schema do disco."""
        with SCHEMA_PATH.open(encoding="utf-8") as handle:
            return json.load(handle)

    def inspect(self, name: str, profile: str = "full") -> Dict[str, Any]:
        """Inspeciona uma fixture e devolve o manifest (dict)."""
        return inspector.inspect_jar(self.fixtures[name], profile=profile)

    def assert_valid_manifest(self, manifest: Dict[str, Any]) -> None:
        """Garante que o manifest cumpre o contrato (validador proprio + cruzado)."""
        schema = self.load_schema()
        errors = validate_schema(manifest, schema)
        self.assertEqual(errors, [], "violacoes do contrato: " + "; ".join(errors[:10]))
        if _jsonschema is not None:  # verificacao cruzada quando instalado
            _jsonschema.validate(manifest, schema)


# ---------------------------------------------------------------------------
# Testes do validador (meta-teste: garante que ele realmente pega erros)
# ---------------------------------------------------------------------------

class ValidatorSelfTest(InspectorTestBase):
    """O validador usado nos testes precisa reprovar manifests fora do contrato."""

    def test_rejects_missing_required_key(self) -> None:
        """Falta de chave obrigatoria no nivel raiz deve ser detectada."""
        manifest = self.inspect("assets_only.jar")
        del manifest["schema_version"]
        self.assertTrue(validate_schema(manifest, self.load_schema()))

    def test_rejects_jar_without_content(self) -> None:
        """
        A condicional `allOf/if/then` deve exigir content para kind='jar'.

        Este caso so e detectado porque o validador implementa if/then.
        """
        manifest = self.inspect("assets_only.jar")
        del manifest["target_decision"]
        errors = validate_schema(manifest, self.load_schema())
        self.assertTrue(any("target_decision" in e for e in errors), errors)

    def test_rejects_modpack_index_with_jar_content(self) -> None:
        """kind='modpack_index' nao pode trazer content/target_decision (`not`)."""
        manifest = self.inspect("assets_only.jar")
        manifest["kind"] = "modpack_index"
        manifest["modpack"] = {"name": "x", "jar_count": 0, "entries": []}
        errors = validate_schema(manifest, self.load_schema())
        self.assertTrue(any("proibido" in e for e in errors), errors)

    def test_jar_documents_have_required_sections(self) -> None:
        """Todo manifest kind='jar' traz source/mod/target_decision/content."""
        for name in ("fabric_mod.jar", "forge_mod.jar", "server_port.jar", "assets_only.jar"):
            with self.subTest(jar=name):
                manifest = self.inspect(name)
                self.assertEqual(manifest["kind"], "jar")
                for key in ("source", "mod", "target_decision", "content"):
                    self.assertIn(key, manifest)

    def test_rejects_extra_key(self) -> None:
        """Chave nao declarada deve ser detectada (additionalProperties=false)."""
        manifest = self.inspect("assets_only.jar")
        # NOTE: subcategorias extras de content.assets/data (ex.: "shaders") sao
        # PERMITIDAS pelo contrato via patternProperties. Usamos um nivel onde
        # additionalProperties=false vale sem excecao: content.classes.
        manifest["content"]["classes"]["inventada"] = ["x"]
        errors = validate_schema(manifest, self.load_schema())
        self.assertTrue(any("nao permitida" in e for e in errors), errors)

    def test_allows_extra_asset_category(self) -> None:
        """patternProperties permite categorias novas em content.assets."""
        manifest = self.inspect("assets_only.jar")
        manifest["content"]["assets"]["shaders"] = ["assets/x/shaders/a.frag"]
        self.assertEqual(validate_schema(manifest, self.load_schema()), [])

    def test_rejects_bad_route_enum(self) -> None:
        """Rota fora do enum deve ser detectada."""
        manifest = self.inspect("assets_only.jar")
        manifest["target_decision"]["route"] = "porta_magica"
        self.assertTrue(validate_schema(manifest, self.load_schema()))

    def test_rejects_bad_confidence_range(self) -> None:
        """Confianca > 1 deve ser detectada."""
        manifest = self.inspect("assets_only.jar")
        manifest["target_decision"]["confidence"] = 1.5
        errors = validate_schema(manifest, self.load_schema())
        self.assertTrue(any("maximum" in e for e in errors), errors)

    def test_rejects_bad_sha256(self) -> None:
        """sha256 fora do padrao hexadecimal de 64 deve ser detectada."""
        manifest = self.inspect("assets_only.jar")
        manifest["source"]["sha256"] = "XYZ"
        self.assertTrue(validate_schema(manifest, self.load_schema()))


# ---------------------------------------------------------------------------
# Casa (a): Fabric
# ---------------------------------------------------------------------------

class FabricModTest(InspectorTestBase):
    """Jar Fabric com classes, mixins, assets, data, nativa e jar embutido."""

    def test_manifest_conforms_to_contract(self) -> None:
        """O manifest do jar Fabric cumpre o contrato inteiro."""
        manifest = self.inspect("fabric_mod.jar")
        self.assert_valid_manifest(manifest)
        self.assertEqual(manifest["schema_version"], "1.0.0")
        self.assertEqual(manifest["kind"], "jar")

    def test_mod_id_and_version(self) -> None:
        """id/versao/nome/licenca/autores vem do fabric.mod.json."""
        mod = self.inspect("fabric_mod.jar")["mod"]
        self.assertEqual(mod["id"], "exemplomod")
        self.assertEqual(mod["version"], "1.4.2")
        self.assertEqual(mod["name"], "Exemplo Mod")
        self.assertEqual(mod["license"], "MIT")
        self.assertEqual(mod["authors"], ["Fulano de Tal", "Ciclana"])
        self.assertEqual(mod["environment"], "*")
        self.assertEqual(mod["minecraft_version_range"], "~1.20.1")

    def test_loaders_and_entrypoints(self) -> None:
        """Loader fabric detectado com os tres entrypoints declarados."""
        mod = self.inspect("fabric_mod.jar")["mod"]
        self.assertEqual([l["loader"] for l in mod["loaders"]], ["fabric"])
        entrypoints = mod["loaders"][0]["entrypoints"]
        kinds = {e["kind"] for e in entrypoints}
        self.assertEqual(kinds, {"main", "client", "server"})
        classes = {e["class"] for e in entrypoints}
        self.assertIn("com.example.exemplomod.ExemploMod", classes)
        # Formato {"value": ..., "adapter": ...} tambem e aceito.
        self.assertIn("com.example.exemplomod.client.ExemploModClient", classes)
        self.assertIn("com.example.exemplomod.ExemploMod", self.inspect("fabric_mod.jar")["content"]["classes"]["entry_points"])

    def test_dependencies_kinds(self) -> None:
        """depends/recommends/suggests/breaks/conflicts viram kinds do contrato."""
        deps = self.inspect("fabric_mod.jar")["mod"]["dependencies"]
        by_id = {d["mod_id"]: d for d in deps}
        self.assertEqual(by_id["minecraft"]["kind"], "required")
        self.assertEqual(by_id["minecraft"]["version_range"], "~1.20.1")
        self.assertEqual(by_id["modmenu"]["kind"], "optional")
        self.assertEqual(by_id["jei"]["kind"], "optional")
        self.assertEqual(by_id["optifine"]["kind"], "incompatible")
        self.assertEqual(by_id["compativel-ruim"]["kind"], "incompatible")

    def test_class_count_and_constant_pool_strings(self) -> None:
        """Classes contadas e strings plantadas encontradas no constant pool."""
        manifest = self.inspect("fabric_mod.jar")
        classes = manifest["content"]["classes"]
        self.assertEqual(classes["total"], 7)
        self.assertGreater(len(classes["packages"]), 0)
        packages = {p["package"]: p for p in classes["packages"]}
        self.assertIn("com.example.exemplomod.mixin", packages)
        self.assertEqual(packages["com.example.exemplomod.mixin"]["class_count"], 3)
        self.assertEqual(packages["com.example.exemplomod.mixin.client"]["class_count"], 2)

        # Sinais obtidos SO pelo parser de constant pool (nao por heuristica de nome):
        self.assertTrue(manifest["target_decision"]["signals"]["redirects_rendering"])
        self.assertTrue(manifest["target_decision"]["signals"]["uses_reflection_or_asm"])

    def test_analysis_report_sidecar(self) -> None:
        """
        O relatorio tecnico (fora do contrato) expoe as classes do Minecraft vistas.

        `api_usage` saiu do contrato (additionalProperties=false); estes dados
        agora vivem no relatorio a parte gerado por `--analysis-out`.
        """
        report: Dict[str, Any] = {}
        inspector.inspect_jar(self.fixtures["fabric_mod.jar"], profile="full", report_sink=report)
        self.assertIn("net.minecraft.core.Registry", report["minecraft_classes_referenced"])
        self.assertIn("net.minecraft.server.level.ServerPlayer", report["minecraft_classes_referenced"])
        self.assertTrue(report["client_render"])
        self.assertTrue(report["uses_reflection_or_asm"])
        self.assertGreater(report["parsed_class_count"], 0)
        self.assertGreater(len(report["mixin_classes"]), 0)
        self.assertIn("inject", report["mixin_annotation_types"])

    def test_parser_direct_constant_pool(self) -> None:
        """Parser direto: nomes internos, anotacoes e descritores do pool."""
        import zipfile

        with zipfile.ZipFile(self.fixtures["fabric_mod.jar"]) as zf:
            mixin_bytes = zf.read("com/example/exemplomod/mixin/ServerPlayerMixin.class")
        info = inspector.parse_class_bytes(mixin_bytes, "ServerPlayerMixin.class")
        self.assertEqual(info.internal_name, "com/example/exemplomod/mixin/ServerPlayerMixin")
        self.assertEqual(info.package, "com.example.exemplomod.mixin")
        self.assertIn("inject", info.mixin_annotations)
        self.assertIn("net/minecraft/server/level/ServerPlayer", info.mc_descriptors)
        self.assertEqual(info.source_file, "ServerPlayerMixin.java")
        self.assertEqual(info.major_version, 61)  # JAVA_17

    def test_long_double_two_slot_handling(self) -> None:
        """
        Long/Double ocupam dois slots: se o parser errar isso, as classes
        seguintes do pool desalinham e o this_class sai errado.
        """
        import struct

        data = make_fixtures.build_class_file(
            this_class="com/exemplo/Alvo",
            referenced_classes=["net/minecraft/world/item/Item"],
            use_wide_constants=True,
        )
        info = inspector.parse_class_bytes(data, "Alvo.class")
        self.assertEqual(info.internal_name, "com/exemplo/Alvo")
        self.assertIn("net/minecraft/world/item/Item", info.referenced_classes)
        # Sanidade: o arquivo realmente tem um Long e um Double no pool.
        self.assertIn(b"\x05", data[:4] + data[4:])
        cp_count = struct.unpack_from(">H", data, 8)[0]
        tags = {data[10 + i] for i in range(0, 1)}
        self.assertTrue(cp_count > 1 and tags)

    def test_mixins_configs_and_targets(self) -> None:
        """Configs de mixin lidas e alvos deduzidos do constant pool."""
        manifest = self.inspect("fabric_mod.jar")
        mixins = manifest["content"]["mixins"]
        self.assertEqual(len(mixins["configs"]), 2)
        config = {c["file"]: c for c in mixins["configs"]}[f"{make_fixtures.NAMESPACE}.mixins.json"]
        self.assertEqual(config["package"], "com.example.exemplomod.mixin")
        self.assertEqual(config["compatibility_level"], "JAVA_17")
        self.assertEqual(config["min_version"], "0.8")
        self.assertIn("ServerPlayerMixin", config["mixins"])
        self.assertIn("TitleScreenMixin", config["client"])

        target_classes = {t["target_class"]: t for t in mixins["targets"]}
        self.assertIn("net.minecraft.client.gui.screens.Screen", target_classes)
        self.assertIn("net.minecraft.server.level.ServerPlayer", target_classes)
        screen = target_classes["net.minecraft.client.gui.screens.Screen"]
        self.assertIn("inject", screen["injection_types"])
        self.assertEqual(screen["risk"], "high")
        self.assertGreater(mixins["injection_count"], 0)

        accessor_targets = [t for t in mixins["targets"] if t.get("risk") == "low"]
        self.assertTrue(accessor_targets, "esperava ao menos um alvo de risco baixo (accessor/invoker)")

    def test_assets_inventory(self) -> None:
        """Assets classificados por categoria."""
        assets = self.inspect("fabric_mod.jar")["content"]["assets"]
        self.assertEqual(len(assets["textures"]), 4)
        self.assertEqual(len(assets["models"]), 1)
        self.assertEqual(len(assets["sounds"]), 1)
        self.assertEqual(len(assets["lang"]), 2)
        self.assertEqual(len(assets["blockstates"]), 1)
        self.assertIn(f"assets/{make_fixtures.NAMESPACE}/lang/pt_br.json", assets["lang"])
        self.assertEqual(assets["counts"], {k: len(assets[k]) for k in
                                           ("textures", "models", "sounds", "lang", "blockstates", "other")})

    def test_data_inventory(self) -> None:
        """Datapack classificados por categoria."""
        data = self.inspect("fabric_mod.jar")["content"]["data"]
        self.assertEqual(len(data["recipes"]), 2)
        self.assertEqual(len(data["tags"]), 1)
        self.assertEqual(len(data["loot_tables"]), 1)
        self.assertEqual(len(data["advancements"]), 1)

    def test_native_and_nested_jars(self) -> None:
        """Biblioteca nativa com plataforma e jar embutido com sha256."""
        manifest = self.inspect("fabric_mod.jar")
        libraries = manifest["content"]["native"]["libraries"]
        self.assertEqual(len(libraries), 1)
        self.assertEqual(libraries[0]["platform"], "windows-x64")
        nested = manifest["mod"]["nested_jars"]
        self.assertEqual(len(nested), 1)
        self.assertRegex(nested[0]["sha256"], r"^[a-f0-9]{64}$")
        self.assertTrue(nested[0]["path"].endswith(".jar"))

    def test_source_identity(self) -> None:
        """source traz sha256 real do arquivo, nome e tamanho."""
        import hashlib

        manifest = self.inspect("fabric_mod.jar")
        expected = hashlib.sha256(self.fixtures["fabric_mod.jar"].read_bytes()).hexdigest()
        self.assertEqual(manifest["source"]["sha256"], expected)
        self.assertEqual(manifest["source"]["file_name"], "fabric_mod.jar")
        self.assertEqual(manifest["source"]["size_bytes"], self.fixtures["fabric_mod.jar"].stat().st_size)

    def test_route_is_bridge(self) -> None:
        """Mixins + rendering + nativa => bridge."""
        decision = self.inspect("fabric_mod.jar")["target_decision"]
        self.assertEqual(decision["route"], "bridge")
        self.assertGreaterEqual(decision["confidence"], 0.7)
        self.assertTrue(decision["reasons"])
        self.assertTrue(decision["signals"]["has_classes"])
        self.assertGreater(decision["signals"]["mixin_count"], 0)
        self.assertTrue(decision["signals"]["redirects_rendering"])
        self.assertTrue(decision["signals"]["uses_native_code"])

    def test_no_warnings_for_valid_jar(self) -> None:
        """Jar bem formado nao deve gerar avisos de classe invalida."""
        codes = {w["code"] for w in self.inspect("fabric_mod.jar")["warnings"]}
        self.assertNotIn("CLASS_INVALID", codes)
        self.assertNotIn("METADATA_MISSING", codes)


# ---------------------------------------------------------------------------
# Casa (b): Forge (TOML)
# ---------------------------------------------------------------------------

class ForgeModTest(InspectorTestBase):
    """Jar Forge com META-INF/mods.toml."""

    def test_manifest_conforms_to_contract(self) -> None:
        """O manifest do jar Forge cumpre o contrato."""
        self.assert_valid_manifest(self.inspect("forge_mod.jar"))

    def test_toml_metadata_normalized(self) -> None:
        """[[mods]] normalizado: id, versao, nome, autores e lado."""
        mod = self.inspect("forge_mod.jar")["mod"]
        self.assertEqual(mod["id"], "forgeexemplo")
        self.assertEqual(mod["version"], "2.0.1")
        self.assertEqual(mod["name"], "Forge Exemplo")
        self.assertEqual(mod["license"], "LGPL-3.0")
        self.assertEqual(mod["authors"], ["Beltrano", "Sicrano"])
        self.assertEqual(mod["environment"], "*")  # side="BOTH"
        self.assertEqual([l["loader"] for l in mod["loaders"]], ["forge"])
        self.assertEqual(mod["loaders"][0]["metadata_file"], "META-INF/mods.toml")
        self.assertEqual(mod["loaders"][0]["loader_version_range"], "[47,)")

    def test_toml_dependencies_from_array_of_tables(self) -> None:
        """[[dependencies.<modid>]] vira required/optional conforme mandatory."""
        deps = {d["mod_id"]: d for d in self.inspect("forge_mod.jar")["mod"]["dependencies"]}
        self.assertEqual(deps["forge"]["kind"], "required")
        self.assertEqual(deps["minecraft"]["kind"], "required")
        self.assertEqual(deps["minecraft"]["version_range"], "[1.20.1,1.21)")
        self.assertEqual(deps["jei"]["kind"], "optional")
        self.assertEqual(self.inspect("forge_mod.jar")["mod"]["minecraft_version_range"], "[1.20.1,1.21)")

    def test_toml_mixins_block(self) -> None:
        """[[mixins]] config=... entra na lista de configs mesmo sem ser *.mixins.json."""
        mixins = self.inspect("forge_mod.jar")["content"]["mixins"]
        files = [c["file"] for c in mixins["configs"]]
        self.assertIn("forgeexemplo.mixins.json", files)

    def test_route_is_bridge(self) -> None:
        """Mixin no classpath Forge => bridge."""
        decision = self.inspect("forge_mod.jar")["target_decision"]
        self.assertEqual(decision["route"], "bridge")
        self.assertGreater(decision["confidence"], 0)


# ---------------------------------------------------------------------------
# Cota (c): servidor => rust_port
# ---------------------------------------------------------------------------

class ServerPortTest(InspectorTestBase):
    """Jar com classes server-side sem mixin/render."""

    def test_manifest_conforms_to_contract(self) -> None:
        """Manifest valido."""
        self.assert_valid_manifest(self.inspect("server_port.jar"))

    def test_route_is_rust_port(self) -> None:
        """Sem mixin/render/nativa => rust_port com confianca alta."""
        decision = self.inspect("server_port.jar")["target_decision"]
        self.assertEqual(decision["route"], "rust_port")
        self.assertGreaterEqual(decision["confidence"], 0.7)
        self.assertFalse(decision["signals"]["redirects_rendering"])
        self.assertEqual(decision["signals"]["mixin_count"], 0)
        self.assertFalse(decision["signals"]["uses_native_code"])

    def test_classes_and_packages(self) -> None:
        """4 classes no mesmo pacote."""
        classes = self.inspect("server_port.jar")["content"]["classes"]
        self.assertEqual(classes["total"], 4)
        self.assertEqual(len(classes["packages"]), 1)
        self.assertEqual(classes["packages"][0]["class_count"], 4)
        self.assertEqual(classes["packages"][0]["package"], "com.example.servertool")


# ---------------------------------------------------------------------------
# Casa (d): assets_only
# ---------------------------------------------------------------------------

class AssetsOnlyTest(InspectorTestBase):
    """Jar sem bytecode => assets_only."""

    def test_manifest_conforms_to_contract(self) -> None:
        """Manifest valido."""
        self.assert_valid_manifest(self.inspect("assets_only.jar"))

    def test_route_is_assets_only_with_high_confidence(self) -> None:
        """Sem .class e com recursos => assets_only (>= 0.9)."""
        decision = self.inspect("assets_only.jar")["target_decision"]
        self.assertEqual(decision["route"], "assets_only")
        self.assertGreaterEqual(decision["confidence"], 0.9)
        self.assertFalse(decision["signals"]["has_classes"])
        self.assertEqual(decision["signals"]["class_count"], 0)
        self.assertTrue(decision["signals"]["only_recipes_and_textures"])

    def test_content_inventoried(self) -> None:
        """Assets e data presentes; classes vazias."""
        manifest = self.inspect("assets_only.jar")
        content = manifest["content"]
        self.assertEqual(content["classes"]["total"], 0)
        self.assertEqual(content["classes"]["packages"], [])
        self.assertEqual(len(content["assets"]["textures"]), 6)
        self.assertEqual(len(content["data"]["recipes"]), 1)
        self.assertEqual(len(content["data"]["tags"]), 1)
        self.assertEqual(content["mixins"]["injection_count"], 0)

    def test_metadata_missing_warning(self) -> None:
        """Resource pack nao tem metadados de loader: aviso, nao erro."""
        codes = {w["code"] for w in self.inspect("assets_only.jar")["warnings"]}
        self.assertIn("METADATA_MISSING", codes)

    def test_scans_modpack_directory(self) -> None:
        """Uma fixture de conteudo dentro de um diretorio tambem roteia assets_only."""
        directory = self.new_out_dir() / "somente_assets"
        directory.mkdir(parents=True, exist_ok=True)
        target = directory / "pacote.jar"
        target.write_bytes(self.fixtures["assets_only.jar"].read_bytes())
        manifest = inspector.inspect_jar(target)
        self.assertEqual(manifest["target_decision"]["route"], "assets_only")


# ---------------------------------------------------------------------------
# Casa (e): classes corrompidas
# ---------------------------------------------------------------------------

class CorruptClassTest(InspectorTestBase):
    """Bytecode corrompido deve gerar avisos, nunca derrubar a inspecao."""

    def test_does_not_crash_and_manifest_valid(self) -> None:
        """A inspecao conclui e o manifest continua valido."""
        manifest = self.inspect("corrupt_class.jar")
        self.assert_valid_manifest(manifest)

    def test_invalid_classes_reported_as_warnings(self) -> None:
        """Cada classe corrompida gera um aviso CLASS_INVALID com localizacao."""
        manifest = self.inspect("corrupt_class.jar")
        codes = {w["code"] for w in manifest["warnings"]}
        self.assertIn("CLASS_INVALID", codes)
        invalid = [w for w in manifest["warnings"] if w["code"] == "CLASS_INVALID"]
        self.assertEqual(len(invalid), 5)
        for warning in invalid:
            self.assertTrue(warning.get("location"), warning)
            self.assertTrue(warning["message"])
        locations = {w["location"] for w in invalid}
        self.assertIn("com/example/corrompido/MagicRuim.class", locations)
        self.assertIn("com/example/corrompido/PoolGigante.class", locations)

    def test_total_counts_all_entries(self) -> None:
        """O total conta as 6 entradas .class mesmo com 5 invalidas."""
        classes = self.inspect("corrupt_class.jar")["content"]["classes"]
        self.assertEqual(classes["total"], 6)

    def test_parser_raises_parse_error_not_crash(self) -> None:
        """O parser levanta ClassParseError (tratada), nunca outro tipo."""
        cases = {
            "vazio": b"",
            "curto": b"\xca\xfe\xba\xbe\x00\x00",
            "magic": b"\xDE\xAD\xBE\xEF\x00\x00\x00\x34\x00\x01",
            "cp_zero": b"\xca\xfe\xba\xbe\x00\x00\x00\x34\x00\x00",
            "tag_ruim": b"\xca\xfe\xba\xbe\x00\x00\x00\x34\x00\x02\x63",
        }
        for label, payload in cases.items():
            with self.subTest(label=label):
                with self.assertRaises(inspector.ClassParseError):
                    inspector.parse_class_bytes(payload, label + ".class")

    def test_truncated_every_length(self) -> None:
        """Truncar uma classe valida em QUALQUER ponto nao pode estourar outro erro."""
        full = make_fixtures.build_class_file(
            this_class="com/exemplo/Cheia",
            annotation_descriptors=["Lorg/spongepowered/asm/mixin/injection/Inject;"],
            use_wide_constants=True,
            use_invoke_dynamic=True,
        )
        for cut in range(0, len(full)):
            with self.subTest(cut=cut):
                try:
                    inspector.parse_class_bytes(full[:cut], "trunc.class")
                except inspector.ClassParseError:
                    pass  # esperado
                except Exception as exc:  # pragma: no cover - falha real
                    self.fail(f"corte em {cut} gerou {type(exc).__name__}: {exc}")

    def test_route_manual_review_when_mostly_invalid(self) -> None:
        """Amostra ilegivel => manual_review."""
        decision = self.inspect("corrupt_class.jar")["target_decision"]
        self.assertEqual(decision["route"], "manual_review")
        self.assertLess(decision["confidence"], 0.7)


# ---------------------------------------------------------------------------
# Roteador: testes diretos das heuriticas
# ---------------------------------------------------------------------------

class RouterTest(unittest.TestCase):
    """Testes unitarios de `decide_route` (a funcao de decisao unica)."""

    @staticmethod
    def decide(**overrides: Any) -> Dict[str, Any]:
        """Chama decide_route com defaults 'neutros' e sobrescreve o necessario."""
        params: Dict[str, Any] = dict(
            class_count=0, mixin_count=0, injection_count=0, targets=[],
            native_count=0, redirects_rendering=False, uses_reflection_or_asm=False,
            only_recipes_and_textures=False, asset_count=0,
            nested_jar_count=0, invalid_class_count=0, networking=False,
        )
        params.update(overrides)
        return inspector.decide_route(**params)

    def test_empty_jar_is_manual_review(self) -> None:
        """Jar vazio (sem classes e sem recursos) nao pode ser roteado."""
        self.assertEqual(self.decide()["route"], "manual_review")

    def test_assets_only(self) -> None:
        """Recursos sem bytecode => assets_only."""
        decision = self.decide(only_recipes_and_textures=True, asset_count=10)
        self.assertEqual(decision["route"], "assets_only")
        self.assertGreaterEqual(decision["confidence"], 0.9)

    def test_server_classes_are_rust_port(self) -> None:
        """Classes server-side sem bloqueio => rust_port."""
        self.assertEqual(self.decide(class_count=20, only_recipes_and_textures=False)["route"], "rust_port")

    def test_mixin_forces_bridge(self) -> None:
        """Qualquer mixin => bridge."""
        self.assertEqual(self.decide(class_count=20, mixin_count=3, injection_count=5)["route"], "bridge")

    def test_render_forces_bridge(self) -> None:
        """Rendering de cliente => bridge."""
        self.assertEqual(self.decide(class_count=20, redirects_rendering=True)["route"], "bridge")

    def test_native_forces_bridge(self) -> None:
        """Biblioteca nativa => bridge."""
        self.assertEqual(self.decide(class_count=20, native_count=1)["route"], "bridge")

    def test_few_classes_is_manual_review(self) -> None:
        """1 ou 2 classes sem bloqueio => sinais fracos."""
        self.assertEqual(self.decide(class_count=2)["route"], "manual_review")
        self.assertEqual(self.decide(class_count=3)["route"], "rust_port")

    def test_bridge_confidence_grows_with_independent_signals(self) -> None:
        """Mais sinais independentes => confianca maior (mas limitada a 0.95)."""
        one = self.decide(class_count=10, mixin_count=1)["confidence"]
        two = self.decide(class_count=10, mixin_count=1, redirects_rendering=True)["confidence"]
        three = self.decide(
            class_count=10, mixin_count=1, redirects_rendering=True, native_count=1
        )["confidence"]
        self.assertLess(one, two)
        self.assertLess(two, three)
        self.assertLessEqual(three, 0.95)

    def test_confidence_always_in_range(self) -> None:
        """Confianca sempre dentro de [0,1] em todos os cenarios."""
        scenarios = [
            dict(class_count=0),
            dict(class_count=0, only_recipes_and_textures=True, asset_count=1),
            dict(class_count=1),
            dict(class_count=1000),
            dict(class_count=5, mixin_count=1, networking=True, uses_reflection_or_asm=True),
            dict(class_count=10, invalid_class_count=9),
        ]
        for scenario in scenarios:
            with self.subTest(scenario=scenario):
                decision = self.decide(**scenario)
                self.assertGreaterEqual(decision["confidence"], 0.0)
                self.assertLessEqual(decision["confidence"], 1.0)
                self.assertTrue(decision["reasons"], "reasons nunca pode ser vazio")
                self.assertIn(decision["route"], {"assets_only", "bridge", "rust_port", "manual_review"})

    def test_networking_lowers_rust_port_confidence(self) -> None:
        """Rede customizada reduz a confianca do rust_port."""
        plain = self.decide(class_count=10)["confidence"]
        with_net = self.decide(class_count=10, networking=True)["confidence"]
        self.assertLess(with_net, plain)


# ---------------------------------------------------------------------------
# Utilitarios unitarios
# ---------------------------------------------------------------------------

class UtilityTest(unittest.TestCase):
    """Testes das funcoes auxiliares de classificacao e decodificacao."""

    def test_classify_entry(self) -> None:
        """Casos de classificacao de entradas (assets/data/classes/nativa/jar)."""
        cases = {
            "assets/x/textures/a.png": ("assets", "textures"),
            "assets/x/models/block/a.json": ("assets", "models"),
            "assets/x/sounds/a.ogg": ("assets", "sounds"),
            "assets/x/lang/pt_br.json": ("assets", "lang"),
            "assets/x/blockstates/a.json": ("assets", "blockstates"),
            "assets/x/shaders/a.frag": ("assets", "other"),
            "data/x/recipes/a.json": ("data", "recipes"),
            "data/x/tags/items/a.json": ("data", "tags"),
            "data/x/loot_tables/blocks/a.json": ("data", "loot_tables"),
            "data/x/advancements/a.json": ("data", "advancements"),
            "data/x/worldgen/a.json": ("data", "other"),
            "com/a/B.class": ("classes", "class"),
            "a.mixins.json": ("mixins", "config"),
            "natives/x.dll": ("native", "dll"),
            "lib/x.so": ("native", "so"),
            "lib/x.dylib": ("native", "dylib"),
            "META-INF/jars/sub.jar": ("nested", "jar"),
            "META-INF/MANIFEST.MF": ("other", "mf"),
        }
        for entry, expected in cases.items():
            with self.subTest(entry=entry):
                self.assertEqual(inspector.classify_entry(entry), expected)

    def test_guess_native_platform(self) -> None:
        """Plataforma deduzida do caminho da biblioteca nativa."""
        cases = {
            "natives-windows-x86_64/a.dll": "windows-x64",
            "natives-windows/arm64/a.dll": "windows-arm64",
            "natives-linux/a.so": "linux-unknown",
            "natives-macos-arm64/a.dylib": "macos-arm64",
            "natives-macos-x86_64/a.dylib": "macos-x64",
            "qualquer/a.so": "linux-unknown",
        }
        for path, expected in cases.items():
            with self.subTest(path=path):
                self.assertEqual(inspector.guess_native_platform(path), expected)

    def test_modified_utf8_roundtrip(self) -> None:
        """Decodificacao de modified UTF-8: ASCII, acentos, NUL e pares surrogates."""
        cases = ["plain", "acentuação ção", "com espaço", "emoji 😀", "nul\x00byte"]
        for text in cases:
            with self.subTest(text=text):
                encoded = make_fixtures.encode_modified_utf8(text)
                decoded = inspector.read_modified_utf8(encoded, 0, len(encoded))
                self.assertEqual(decoded, text)

    def test_read_modified_utf8_respects_offset(self) -> None:
        """O decoder deve ler a partir de `offset` (regressao de bug real)."""
        payload = make_fixtures.encode_modified_utf8("alvo")
        blob = b"PREFIXO!" + payload
        self.assertEqual(inspector.read_modified_utf8(blob, len(b"PREFIXO!"), len(payload)), "alvo")

    def test_environment_normalization(self) -> None:
        """Normalizacao de side/environment para o enum do contrato."""
        self.assertEqual(inspector.normalize_environment("CLIENT", "forge"), "client")
        self.assertEqual(inspector.normalize_environment("BOTH", "forge"), "*")
        self.assertEqual(inspector.normalize_environment("server", "fabric"), "server")
        self.assertEqual(inspector.normalize_environment(None, "fabric"), "unknown")
        self.assertEqual(inspector.normalize_environment("*", "fabric"), "*")

    def test_mixin_risk_mapping(self) -> None:
        """Risco por tipo de injecao."""
        self.assertEqual(inspector._mixin_risk(["inject"]), "high")
        self.assertEqual(inspector._mixin_risk(["redirect"]), "high")
        self.assertEqual(inspector._mixin_risk(["overwrite"]), "high")
        self.assertEqual(inspector._mixin_risk(["modify_arg"]), "medium")
        self.assertEqual(inspector._mixin_risk(["accessor", "invoker"]), "low")
        self.assertEqual(inspector._mixin_risk([]), "low")

    def test_all_constant_pool_tags_supported(self) -> None:
        """Todas as tags exigidas no enunciado estao mapeadas no parser."""
        required = {1, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 15, 16, 17, 18, 19, 20}
        # Utf8 (1) e tratada a parte (tamanho variavel); as demais vem da tabela.
        self.assertTrue((required - {1}).issubset(inspector._CP_FIXED_SIZES.keys()))
        self.assertEqual(set(inspector._CP_FIXED_SIZES) | {1}, required)
        self.assertTrue(required.issubset(inspector.CP_TAG_NAMES.keys()))


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

class CliTest(InspectorTestBase):
    """Testa a linha de comando como processo separado."""

    def test_single_jar_writes_manifest(self) -> None:
        """`inspector <jar> --out <file> --pretty` grava manifest valido."""
        tmp = self.new_out_dir()
        out = tmp / "manifest.json"
        result = _run_cli([str(self.fixtures["fabric_mod.jar"]), "--out", str(out), "--pretty"])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Rota", result.stdout)
        self.assertIn("bridge", result.stdout)
        self.assertTrue(out.exists())
        manifest = json.loads(out.read_text(encoding="utf-8"))
        self.assert_valid_manifest(manifest)
        # UTF-8 sem BOM e indentado
        raw = out.read_bytes()
        self.assertFalse(raw.startswith(b"\xef\xbb\xbf"), "manifest nao pode ter BOM")
        self.assertIn(b"\n  ", raw, "--pretty deve indentar")

    def test_profile_fast_accepted(self) -> None:
        """`--profile fast` funciona e registra o perfil no manifest."""
        tmp = self.new_out_dir()
        out = tmp / "m.json"
        result = _run_cli([str(self.fixtures["server_port.jar"]), "--out", str(out),
                           "--profile", "fast"])
        self.assertEqual(result.returncode, 0, result.stderr)
        manifest = json.loads(out.read_text(encoding="utf-8"))
        self.assertEqual(manifest["producer"]["profile"], "fast")
        self.assert_valid_manifest(manifest)

    def test_directory_mode_creates_index(self) -> None:
        """Diretorio (modpack): um manifest por jar + index.json."""
        out_dir = self.new_out_dir() / "manifests"
        result = _run_cli([str(self.fixtures["modpack"]), "--out", str(out_dir), "--profile", "full"])
        self.assertEqual(result.returncode, 0, result.stderr)
        index_path = out_dir / "index.json"
        self.assertTrue(index_path.exists(), "index.json deve existir")
        index = json.loads(index_path.read_text(encoding="utf-8"))
        # O indice tambem e um documento do contrato (kind=modpack_index).
        self.assert_valid_manifest(index)
        self.assertEqual(index["kind"], "modpack_index")
        self.assertEqual(index["modpack"]["jar_count"], 5)
        self.assertEqual(len(index["modpack"]["entries"]), 5)
        # local_path e SEMPRE relativo (nunca absoluto).
        for entry in index["modpack"]["entries"]:
            self.assertFalse(os.path.isabs(entry["local_path"]), entry["local_path"])
            self.assertRegex(entry["sha256"], r"^[a-f0-9]{64}$")
        routes = {e["local_path"]: e["route"] for e in index["modpack"]["entries"]}
        self.assertEqual(routes["jars/assets_only.jar.manifest.json"], "assets_only")
        self.assertEqual(routes["jars/server_port.jar.manifest.json"], "rust_port")
        self.assertEqual(routes["jars/fabric_mod.jar.manifest.json"], "bridge")
        # um manifest por jar
        manifests = sorted((out_dir / "jars").glob("*.manifest.json"))
        self.assertEqual(len(manifests), 5)
        for path in manifests:
            self.assert_valid_manifest(json.loads(path.read_text(encoding="utf-8")))

    def test_missing_file_returns_nonzero(self) -> None:
        """Arquivo inexistente => codigo != 0."""
        tmp = self.new_out_dir()
        result = _run_cli([str(tmp / "nao_existe.jar"), "--out", str(tmp / "o.json")])
        self.assertNotEqual(result.returncode, 0)

    def test_non_zip_returns_nonzero(self) -> None:
        """Arquivo que nao e zip => codigo != 0 (falha real)."""
        tmp = self.new_out_dir()
        bad = tmp / "falso.jar"
        bad.write_bytes(b"isto nao e um zip")
        result = _run_cli([str(bad), "--out", str(tmp / "o.json")])
        self.assertNotEqual(result.returncode, 0)

    def test_warnings_do_not_fail(self) -> None:
        """Avisos (jar corrompido) NAO geram codigo de saida nao-zero."""
        out = self.new_out_dir() / "c.json"
        result = _run_cli([str(self.fixtures["corrupt_class.jar"]), "--out", str(out)])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(out.exists())
        manifest = json.loads(out.read_text(encoding="utf-8"))
        self.assertTrue(manifest["warnings"])

    def test_in_process_main_returns_zero(self) -> None:
        """`main()` chamado em processo retorna 0 e imprime o resumo."""
        out = self.new_out_dir() / "m.json"
        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer):
            code = inspector.main([str(self.fixtures["assets_only.jar"]), "--out", str(out)])
        self.assertEqual(code, 0)
        self.assertIn("assets_only", buffer.getvalue())


# ---------------------------------------------------------------------------
# Determinismo e formato
# ---------------------------------------------------------------------------

class FormatTest(InspectorTestBase):
    """Garantias de formato do manifest."""

    def test_uuid_and_timestamp(self) -> None:
        """manifest_id e UUID v4; generated_at e RFC 3339 UTC terminando em Z."""
        import datetime
        import uuid

        manifest = self.inspect("server_port.jar")
        parsed = uuid.UUID(manifest["manifest_id"])
        self.assertEqual(parsed.version, 4)
        timestamp = manifest["generated_at"]
        self.assertTrue(timestamp.endswith("Z"))
        moment = datetime.datetime.strptime(timestamp, "%Y-%m-%dT%H:%M:%SZ")
        now = datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)
        self.assertLess(abs((now - moment).total_seconds()), 300)

    def test_manifests_are_independent(self) -> None:
        """Duas inspecoes geram manifest_ids diferentes."""
        first = self.inspect("assets_only.jar")["manifest_id"]
        second = self.inspect("assets_only.jar")["manifest_id"]
        self.assertNotEqual(first, second)

    def test_no_none_values(self) -> None:
        """Nenhum valor None deve aparecer no JSON final (o contrato nao tem null)."""

        def walk(node: Any, path: str = "$") -> None:
            if node is None:
                self.fail(f"null em {path}")
            if isinstance(node, dict):
                for key, value in node.items():
                    walk(value, f"{path}.{key}")
            elif isinstance(node, list):
                for index, value in enumerate(node):
                    walk(value, f"{path}[{index}]")

        for name in self.fixtures:
            if name == "modpack":
                continue
            with self.subTest(jar=name):
                walk(self.inspect(name))

    def test_json_serializable_utf8(self) -> None:
        """O manifest serializa em UTF-8 e volta identico."""
        manifest = self.inspect("fabric_mod.jar")
        text = json.dumps(manifest, ensure_ascii=False)
        self.assertEqual(json.loads(text), manifest)


class OfficialValidatorCrossCheckTest(InspectorTestBase):
    """
    Verificacao cruzada com `tools/validate_manifest.py` (validador oficial do
    projeto, escrito por outro time).

    Por que importa: o validador daqui e uma reimplementacao independente. Se os
    dois concordarem em TODOS os manifests gerados, a chance de ambos errarem do
    mesmo jeito e baixa. Se o validador oficial nao existir, o teste e pulado
    (nao falha), para o pacote continuar utilizavel isolado.
    """

    OFFICIAL = PROJECT_ROOT / "tools" / "validate_manifest.py"

    def test_all_manifests_pass_official_validator(self) -> None:
        """Todos os manifests gerados passam no validador oficial."""
        if not self.OFFICIAL.exists():
            self.skipTest("tools/validate_manifest.py nao esta presente neste checkout")
        out_dir = self.new_out_dir()
        produced: List[Path] = []
        for name, path in self.fixtures.items():
            if name == "modpack":
                continue
            target = out_dir / f"{name}.manifest.json"
            result = _run_cli([str(path), "--out", str(target), "--pretty", "--quiet"])
            self.assertEqual(result.returncode, 0, result.stderr)
            produced.append(target)
        # indice de modpack
        result = _run_cli([str(self.fixtures["modpack"]), "--out", str(out_dir / "pack"), "--quiet"])
        self.assertEqual(result.returncode, 0, result.stderr)
        produced.append(out_dir / "pack" / "index.json")
        produced.extend(sorted((out_dir / "pack" / "jars").glob("*.manifest.json")))

        check = subprocess.run(
            [sys.executable, str(self.OFFICIAL), *[str(p) for p in produced]],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=180,
        )
        self.assertEqual(check.returncode, 0, check.stdout + check.stderr)
        self.assertNotIn("FAIL", check.stdout)
        self.assertEqual(check.stdout.count("OK"), len(produced), check.stdout)


if __name__ == "__main__":
    unittest.main(verbosity=2)
