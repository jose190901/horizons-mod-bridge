#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Inspetor estatico de JARs de mods de Minecraft para o projeto Horizons.

O que este script faz
---------------------
Inspeciona um arquivo `.jar` (ou todos os `.jar` de um diretorio, no modo
"modpack") SEM executar Java e SEM extrair arquivos para o disco. Todo o
trabalho e feito em memoria:

1. Le os metadados do mod (`fabric.mod.json`, `META-INF/mods.toml`,
   `META-INF/neoforge.mods.toml`) e normaliza tudo em um unico modelo.
2. Faz o inventario do conteudo do zip (assets/, data/, classes, mixins,
   bibliotecas nativas, jars embutidos, restante).
3. Parseia de verdade o formato de arquivo de classe do Java (big-endian,
   magic 0xCAFEBABE + constant pool) lendo os bytes com `struct`, para coletar
   classes referenciadas, anotacoes de Mixin, uso de rendering/reflection/ASM.
4. Roteia o mod para uma das trilhas: `assets_only`, `bridge`, `rust_port`
   ou `manual_review`.
5. Emite um manifest JSON validado contra `docs/contracts/mod_manifest.schema.json`.

Uso:
    python horizons_inspector.py <jar-ou-diretorio> --out <manifest.json> [--pretty] [--profile fast|full]

Dependencias: SOMENTE a biblioteca padrao do Python (3.11+ para `tomllib`).
"""

from __future__ import annotations

import argparse
import datetime as _dt
import hashlib
import io
import json
import os
import re
import struct
import sys
import traceback
import uuid
import zipfile
from collections import Counter, OrderedDict
from pathlib import Path, PurePosixPath
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

try:  # Python 3.11+
    import tomllib  # type: ignore
except ModuleNotFoundError:  # pragma: no cover - so cai em Python < 3.11
    tomllib = None  # type: ignore

# ---------------------------------------------------------------------------
# Constantes do contrato / da ferramenta
# ---------------------------------------------------------------------------

TOOL_NAME = "horizons-inspector"
TOOL_VERSION = "1.0.0"
SCHEMA_VERSION = "1.0.0"

#: Nome default do diretorio de saida quando o usuario passa um diretorio de pedacos.
CHUNK_SUBDIR = "jars"

#: Tamanho maximo de uma entrada que leemos inteira para memoria (em bytes).
#:
#: Motivo: um zip malicioso (zip bomb) pode declarar GBs descompactados. Para
#: leitura em memoria o mais seguro e simples e limitar o tamanho. No perfil
#: `fast` nem lemos o corpo de `.class` grandes (contamos apenas).
MAX_READ_BYTES = 128 * 1024 * 1024

#: Caminhos relativos de metadados, por loader.
METADATA_FABRIC = "fabric.mod.json"
METADATA_FORGE = "META-INF/mods.toml"
METADATA_NEOFORGE = "META-INF/neoforge.mods.toml"

RE_MIXINS_JSON = re.compile(r"\.mixins\.json$", re.IGNORECASE)

# Extensoes de biblioteca nativa -> plataforma "generica" (sem arquitetura).
NATIVE_EXT_MAP = {".dll": "windows", ".so": "linux", ".dylib": "macos"}

# Prefixos de pacotes que indicam uso da API do Minecraft.
MC_PREFIXES = ("net/minecraft/", "com/mojang/")

# Prefixos que indicam renderizacao de CLIENTE (bloqueiam porte puro para Rust).
RENDER_PREFIXES = (
    "com/mojang/blaze3d",
    "net/minecraft/client/gui",
    "net/minecraft/client/render",
    "net/minecraft/client/renderer",
)

# Prefixos de reflection / manipulacao de bytecode.
REFLECTION_PREFIXES = (
    "java/lang/reflect/",
    "java/lang/invoke/",
    "org/objectweb/asm/",
    "sun/misc/Unsafe",
)

# Prefixos de registro de conteudo (blocks, items, entities...).
REGISTRY_PREFIXES = (
    "net/minecraft/core/Registry",
    "net/minecraft/core/registries/",
    "net/minecraft/registries/",
    "net/minecraft/world/level/block/",
    "net/minecraft/world/item/",
    "net/minecraft/world/entity/",
    "net/minecraft/world/effect/",
    "net/minecraft/world/inventory/",
    "net/minecraft/sounds/",
    "net/minecraft/core/particles/",
    "net/minecraft/world/item/enchantment/",
    "net/fabricmc/fabric/api/registry/",
)

# Prefixos que indicam geracao de mundo.
WORLDGEN_PREFIXES = (
    "net/minecraft/world/level/levelgen/",
    "net/minecraft/world/level/biome/",
    "net/minecraft/world/level/chunk/",
    "net/minecraft/world/level/structure/",
    "net/minecraft/world/level/feature/",
    "net/minecraft/world/level/placement/",
)

# Prefixos que indicam rede customizada (payloads/trafego cliente-servidor).
NETWORKING_PREFIXES = (
    "net/minecraft/network/",
    "net/fabricmc/fabric/api/networking/",
    "io/netty/",
    "net/minecraftforge/network/",
    "net/neoforged/neoforge/network/",
)

# Descritores de anotacao do SpongePowered Mixin (armazenados como Utf8 no pool).
MIXIN_ANNOTATION_TYPES: Dict[str, str] = {
    "Lorg/spongepowered/asm/mixin/injection/Inject;": "inject",
    "Lorg/spongepowered/asm/mixin/injection/Redirect;": "redirect",
    "Lorg/spongepowered/asm/mixin/injection/ModifyArg;": "modify_arg",
    "Lorg/spongepowered/asm/mixin/injection/ModifyArgs;": "modify_arg",
    "Lorg/spongepowered/asm/mixin/injection/ModifyVariable;": "modify_variable",
    "Lorg/spongepowered/asm/mixin/injection/ModifyConstant;": "modify_variable",
    "Lorg/spongepowered/asm/mixin/Overwrite;": "overwrite",
    "Lorg/spongepowered/asm/mixin/Mixin;": "mixin",
    "Lorg/spongepowered/asm/mixin/gen/Accessor;": "accessor",
    "Lorg/spongepowered/asm/mixin/gen/Invoker;": "invoker",
}

#: Tipos de injecao que, se presentes, elevam o risco de traduzir para Rust.
RISKY_INJECTIONS = {"inject", "redirect", "modify_arg", "modify_variable", "overwrite"}

# Ordem canonica dos tipos de injecao (usada para saida deterministica).
INJECTION_ORDER = [
    "inject", "redirect", "modify_arg", "modify_variable", "overwrite",
    "accessor", "invoker", "unknown",
]


# ---------------------------------------------------------------------------
# Avisos (warnings) nao fatais
# ---------------------------------------------------------------------------

class WarningSink:
    """Coletor de avisos. Nunca levanta excecao: a inspecao sempre continua."""

    def __init__(self) -> None:
        self._items: List[Dict[str, str]] = []

    def add(self, code: str, message: str, location: Optional[str] = None) -> None:
        item = {"code": code, "message": message}
        if location:
            item["location"] = location
        self._items.append(item)

    def extend(self, other: "WarningSink") -> None:
        self._items.extend(other._items)

    def as_list(self) -> List[Dict[str, str]]:
        return list(self._items)

    def __len__(self) -> int:
        return len(self._items)


# ---------------------------------------------------------------------------
# Parser do formato de arquivo de classe Java (.class)
# ---------------------------------------------------------------------------
#
# Referencia: JVMS §4.1 (estrutura ClassFile) e §4.4 (constant pool).
#
#   ClassFile {
#     u4             magic;              // 0xCAFEBABE
#     u2             minor_version;
#     u2             major_version;
#     u2             constant_pool_count; // = numero de entradas + 1
#     cp_info        constant_pool[constant_pool_count-1];
#     ...
#   }
#
# IMPORTANTE: Long (tag 5) e Double (tag 6) ocupam DOIS slots no pool. A
# proxima entrada pula o slot seguinte (que e tratado como invalido pelo JVM).
# Nao levar isso em conta desalinha todo o resto do parser.

#: Tamanho em bytes do payload de cada tag de constant pool (apos o byte de tag).
_CP_FIXED_SIZES: Dict[int, int] = {
    3: 4,   # Integer  -> u4 bytes
    4: 4,   # Float    -> u4 bytes
    5: 8,   # Long     -> u8 bytes
    6: 8,   # Double   -> u8 bytes
    7: 2,   # Class        -> u2 name_index
    8: 2,   # String       -> u2 string_index
    9: 4,   # Fieldref         -> u2 class_index, u2 name_and_type_index
    10: 4,  # Methodref        -> u2 class_index, u2 name_and_type_index
    11: 4,  # InterfaceMethodref -> u2 class_index, u2 name_and_type_index
    12: 4,  # NameAndType  -> u2 name_index, u2 descriptor_index
    15: 3,  # MethodHandle -> u1 reference_kind, u2 reference_index
    16: 2,  # MethodType   -> u2 descriptor_index
    17: 4,  # Dynamic      -> u2 bootstrap_method_attr_index, u2 name_and_type_index
    18: 4,  # InvokeDynamic-> u2 bootstrap_method_attr_index, u2 name_and_type_index
    19: 2,  # Module       -> u2 name_index (module-info.class)
    20: 2,  # Package      -> u2 name_index
}

CP_TAG_NAMES: Dict[int, str] = {
    1: "Utf8", 3: "Integer", 4: "Float", 5: "Long", 6: "Double", 7: "Class",
    8: "String", 9: "Fieldref", 10: "Methodref", 11: "InterfaceMethodref",
    12: "NameAndType", 15: "MethodHandle", 16: "MethodType", 17: "Dynamic",
    18: "InvokeDynamic", 19: "Module", 20: "Package",
}


class ClassParseError(ValueError):
    """Erro de estrutura em um arquivo .class (truncado, corrompido, invalido)."""


def read_modified_utf8(data: bytes, offset: int, length: int) -> str:
    """
    Decodifica uma string CONSTANT_Utf8 (JVMS §4.4.7: "modified UTF-8").

    O formato do Java difere do UTF-8 normal em dois pontos:
      * U+0000 e codificado como 0xC0 0x80 (e nao como 0x00);
      * caracteres suplementares sao codificados como dois pares surrogates de
        3 bytes (CESU-8), e nao como um unico caractere de 4 bytes.

    Implementamos isso pela propria maquina de estados para nunca falhar com
    bytes invalidos (usamos `errors="replace"` como rede de seguranca).
    """
    units: List[int] = []
    i = offset          # posicao absoluta dentro de `data` (inicio do payload)
    end = offset + length  # posicao absoluta do fim do payload
    while i < end:
        b = data[i]
        if b < 0x80:
            units.append(b)
            i += 1
        elif (b & 0xE0) == 0xC0 and i + 1 < end:
            b2 = data[i + 1]
            units.append(((b & 0x1F) << 6) | (b2 & 0x3F))
            i += 2
        elif (b & 0xF0) == 0xE0 and i + 2 < end:
            b2, b3 = data[i + 1], data[i + 2]
            units.append(((b & 0x0F) << 12) | ((b2 & 0x3F) << 6) | (b3 & 0x3F))
            i += 3
        else:  # byte de continuacao solto ou sequencia incompleta: substitui
            units.append(0xFFFD)
            i += 1

    # Reinterpreta pares de surrogates (CESU-8) como codepoints completos.
    text = "".join(chr(u) if u <= 0x10FFFF else "\ufffd" for u in units)
    try:
        text = text.encode("utf-16", "surrogatepass").decode("utf-16")
    except (UnicodeDecodeError, UnicodeEncodeError):
        pass
    return text


class ClassInfo:
    """Resultado da analise estatica de um unico `.class`."""

    __slots__ = (
        "path", "internal_name", "major_version", "minor_version",
        "constant_pool_count", "utf8_strings", "class_utf8", "referenced_classes",
        "mixin_annotations", "mc_descriptors", "flags", "source_file",
    )

    def __init__(self, path: str) -> None:
        self.path = path
        self.internal_name: Optional[str] = None   # ex.: "com/exemplo/Foo"
        self.major_version: int = 0
        self.minor_version: int = 0
        self.constant_pool_count: int = 0
        self.utf8_strings: List[str] = []          # todas as Utf8, na ordem
        self.class_utf8: List[str] = []            # Utf8 usadas por CONSTANT_Class
        self.referenced_classes: List[str] = []    # do CONSTANT_Class, em formato interno
        self.mixin_annotations: List[str] = []     # tipos: inject, redirect, ...
        self.mc_descriptors: List[str] = []        # alvos Lnet/minecraft/...; tentados
        self.flags: Dict[str, bool] = {
            "rendering": False,
            "reflection_asm": False,
            "networking": False,
            "worldgen": False,
        }
        self.source_file: Optional[str] = None

    @property
    def package(self) -> str:
        """Pacote Java da classe (vazio se a classe estiver no pacote default)."""
        name = self.internal_name or ""
        return name.rsplit("/", 1)[0].replace("/", ".") if "/" in name else ""

    @property
    def binary_name(self) -> str:
        """Nome binario Java, ex.: `com.exemplo.Foo`."""
        return (self.internal_name or "").replace("/", ".")


def parse_class_bytes(data: bytes, path: str) -> ClassInfo:
    """
    Analisa o constant pool de um `.class` e extrai os sinais de interesse.

    Nunca levanta excecao para dados invalidos: chama `ClassParseError` para o
    chamador tratar (a inspecao do jar continua). Retorna um `ClassInfo`.
    """
    # Parse principal do pool (com a checagem estrutural completa).
    n = len(data)
    if n < 10:
        raise ClassParseError(f"arquivo muito curto ({n} bytes, minimo 10)")
    magic, minor, major, cp_count = struct.unpack_from(">IHHH", data, 0)
    if magic != 0xCAFEBABE:
        raise ClassParseError(f"magic invalido: 0x{magic:08X} (esperado 0xCAFEBABE)")
    if cp_count == 0:
        raise ClassParseError("constant_pool_count == 0 (invalido; minimo e 1)")

    entries: List[Optional[Tuple[int, int, int]]] = [None] * cp_count
    pos = 10
    index = 1
    while index < cp_count:
        if pos >= n:
            raise ClassParseError(f"pool truncado ao ler a tag do indice #{index} (offset {pos})")
        tag = data[pos]
        pos += 1
        if tag == 1:
            if pos + 2 > n:
                raise ClassParseError(f"Utf8 #{index}: cabecalho de tamanho truncado")
            (length,) = struct.unpack_from(">H", data, pos)
            pos += 2
            if pos + length > n:
                raise ClassParseError(f"Utf8 #{index}: declarou {length} bytes, restam {n - pos}")
            entries[index] = (1, pos, length)
            pos += length
        elif tag in _CP_FIXED_SIZES:
            size = _CP_FIXED_SIZES[tag]
            if pos + size > n:
                raise ClassParseError(f"{CP_TAG_NAMES[tag]} #{index}: truncado")
            entries[index] = (tag, pos, size)
            pos += size
            if tag in (5, 6):
                index += 1  # Long/Double ocupam dois slots
                if index >= cp_count:
                    raise ClassParseError(f"{CP_TAG_NAMES[tag]} #{index - 1}: slot duplo excede o pool")
        else:
            raise ClassParseError(f"tag desconhecida {tag} no indice #{index} (offset {pos - 1})")
        index += 1
    pool_end = pos

    info = ClassInfo(path)
    info.minor_version = minor
    info.major_version = major
    info.constant_pool_count = cp_count

    def utf8_at(idx: int) -> Optional[str]:
        if idx <= 0 or idx >= cp_count:
            return None
        entry = entries[idx]
        if entry is None or entry[0] != 1:
            return None
        return read_modified_utf8(data, entry[1], entry[2])

    # --- this_class (u2 logo apos access_flags) ---
    if pool_end + 4 <= n:
        this_class_idx = struct.unpack_from(">H", data, pool_end + 2)[0]
        if 0 < this_class_idx < cp_count:
            entry = entries[this_class_idx]
            if entry is not None and entry[0] == 7:
                (name_idx,) = struct.unpack_from(">H", data, entry[1])
                info.internal_name = utf8_at(name_idx)

    # --- coleta de Utf8 e das Utf8 referenciadas por CONSTANT_Class ---
    desc_mc = re.compile(r"L([\w/$]+);")  # descritores de tipo, ex.: Lnet/minecraft/Foo;
    seen_utf8: set = set()
    for i in range(1, cp_count):
        entry = entries[i]
        if entry is None or entry[0] != 1:
            continue
        s = read_modified_utf8(data, entry[1], entry[2])
        info.utf8_strings.append(s)
        if s in seen_utf8:
            continue
        seen_utf8.add(s)

        if s in MIXIN_ANNOTATION_TYPES:
            kind = MIXIN_ANNOTATION_TYPES[s]
            info.mixin_annotations.append(kind)
            continue
        # Descritores de campo/metodo podem conter tipos do Minecraft em
        # formato interno (ex.: "Lnet/minecraft/client/MinecraftClient;").
        if "/" in s and ("L" in s or s.startswith("(")):
            for m in desc_mc.finditer(s):
                internal = m.group(1)
                if internal.startswith(MC_PREFIXES):
                    info.mc_descriptors.append(internal)

    for i in range(1, cp_count):
        entry = entries[i]
        if entry is None or entry[0] != 7:
            continue
        (name_idx,) = struct.unpack_from(">H", data, entry[1])
        name = utf8_at(name_idx)
        if not name:
            continue
        info.class_utf8.append(name)
        info.referenced_classes.append(name)
        if name.startswith(RENDER_PREFIXES):
            info.flags["rendering"] = True
        if name.startswith(REFLECTION_PREFIXES):
            info.flags["reflection_asm"] = True
        if name.startswith(NETWORKING_PREFIXES):
            info.flags["networking"] = True
        if name.startswith(WORLDGEN_PREFIXES):
            info.flags["worldgen"] = True

    # Alguns sinais so aparecem como Utf8 (ex.: nomes de metodos de reflect).
    for s in info.utf8_strings:
        if s.startswith("java/lang/reflect/") or s.startswith("org/objectweb/asm/"):
            info.flags["reflection_asm"] = True
        if s.startswith("java/lang/invoke/MethodHandles"):
            info.flags["reflection_asm"] = True

    info.source_file = _scan_source_file_attribute(data, pool_end, utf8_at)
    return info


def _scan_source_file_attribute(data: bytes, pool_end: int, utf8_at) -> Optional[str]:
    """
    Caminha pelos atributos do class file para ler `SourceFile` (informativo).

    O caminho e tolerante: qualquer erro estrutural apenas interrompe a leitura
    e retorna None — nao invalida a classe (o pool ja foi validado).

    Layout percorrido (JVMS §4.1), sempre com `struct.unpack_from` que levanta
    `struct.error` se passarmos do fim do buffer (tratado abaixo):
        access_flags u2, this_class u2, super_class u2,
        interfaces_count u2 + interfaces[], fields[], methods[], attributes[]
    Cada membro/atributo e: u2 acesso/name + ... + attributes_count + attribute_info[].
    Cada attribute_info e: u2 attribute_name_index, u4 length, bytes[length].
    """
    try:
        p = pool_end
        p += 2  # access_flags
        p += 2  # this_class
        p += 2  # super_class
        (interfaces_count,) = struct.unpack_from(">H", data, p)
        p += 2 + 2 * interfaces_count

        def skip_members(p: int) -> int:
            """Pula fields ou methods, cuja estrutura eh identica."""
            (count,) = struct.unpack_from(">H", data, p)
            p += 2
            for _ in range(count):
                p += 6  # access_flags, name_index, descriptor_index
                (attr_count,) = struct.unpack_from(">H", data, p)
                p += 2
                for _ in range(attr_count):
                    (alen,) = struct.unpack_from(">I", data, p + 2)  # p+2 = name_index
                    p += 6 + alen  # u2 + u4 + corpo
            return p

        p = skip_members(p)  # fields
        p = skip_members(p)  # methods
        (class_attr_count,) = struct.unpack_from(">H", data, p)
        p += 2
        for _ in range(class_attr_count):
            (name_idx,) = struct.unpack_from(">H", data, p)
            (alen,) = struct.unpack_from(">I", data, p + 2)
            if utf8_at(name_idx) == "SourceFile" and alen == 2:
                (sfi,) = struct.unpack_from(">H", data, p + 6)
                return utf8_at(sfi)
            p += 6 + alen
    except (struct.error, ValueError):
        return None
    return None

# ---------------------------------------------------------------------------
# Modelo normalizado de metadados (comum a Fabric/Quilt/Forge/NeoForge)
# ---------------------------------------------------------------------------

class ModMetadata:
    """
    Modelo interno unico para os metadados do mod, independente do loader.

    Fabric/Quilt, Forge e NeoForge descrevem as mesmas coisas com formatos
    diferentes. Normalizamos tudo aqui para que o resto do inspetor (e os
    Chats 2 e 3) nunca precise saber qual loader gerou o manifest.
    """

    def __init__(self) -> None:
        self.id: Optional[str] = None
        self.name: Optional[str] = None
        self.version: Optional[str] = None
        self.description: Optional[str] = None
        self.authors: List[str] = []
        self.license: Optional[str] = None
        self.homepage: Optional[str] = None
        self.environment: str = "unknown"          # client | server | * | unknown
        self.minecraft_version_range: Optional[str] = None
        self.loaders: List[Dict[str, Any]] = []
        self.dependencies: List[Dict[str, str]] = []
        self.entry_classes: List[str] = []          # classes de entrada declaradas

    def add_entrypoint(self, kind: str, class_name: str, loader_entry: Dict[str, Any]) -> None:
        """Registra um entrypoint no loader e na lista plana de classes de entrada."""
        entry = {"kind": kind, "class": class_name}
        loader_entry.setdefault("entrypoints", []).append(entry)
        if class_name and class_name not in self.entry_classes:
            self.entry_classes.append(class_name)

    def add_dependency(self, mod_id: str, kind: str, version_range: Optional[str] = None) -> None:
        """Adiciona uma dependencia, evitando duplicatas identicas."""
        dep: Dict[str, str] = {"mod_id": mod_id, "kind": kind}
        if version_range:
            dep["version_range"] = version_range
        if dep not in self.dependencies:
            self.dependencies.append(dep)


#: Mapeamento das tags de dependencia do Forge/NeoForge para os kinds do contrato.
TOML_DEPENDENCY_KINDS = {
    "required": "required",
    "optional": "optional",
    "incompatible": "incompatible",
    "discouraged": "discouraged",
    "unknown": "unknown",
    "bundled": "bundled",
}


def _as_text(value: Any) -> Optional[str]:
    """Converte um valor arbitrario de metadata em string (ou None)."""
    if value is None:
        return None
    if isinstance(value, str):
        return value
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return str(value)
    if isinstance(value, dict):
        # Forge aceita {"description": "..."} e Fabric aceita mapas por idioma.
        for key in ("description", "text", "en_us", "pt_br"):
            if key in value:
                return _as_text(value[key])
        return None
    if isinstance(value, (list, tuple)):
        return ", ".join(t for t in (_as_text(v) for v in value) if t) or None
    return str(value)


def _entrypoint_class_name(value: Any) -> Optional[str]:
    """
    Extrai o nome de classe de um valor de entrypoint do Fabric/Quilt.

    fabric.mod.json aceita tres formatos:
      * "com.exemplo.Main"                         (string)
      * ["com.exemplo.Main", "com.exemplo.Other"]   (lista)
      * {"value": "com.exemplo.Main", "adapter": "kotlin"}  (objeto)
    """
    if isinstance(value, str):
        # Corte de assinatura/qualificador, ex.: "com.exemplo.Main::registrar".
        return value.split("::")[0].split("(")[0].strip() or None
    if isinstance(value, dict):
        return _entrypoint_class_name(value.get("value"))
    return None


def normalize_environment(raw: Any, loader: str) -> str:
    """
    Normaliza o campo `environment` (Fabric) / `side` (Forge) para o enum do contrato.

    O contrato so aceita: client | server | * | unknown.
    """
    if not isinstance(raw, str):
        return "unknown"
    value = raw.strip().lower()
    if value in ("client", "client_only", "client-only"):
        return "client"
    if value in ("server", "server_only", "server-only", "dedicated_server", "dedicatedserver"):
        return "server"
    if value in ("*", "both", "any", "universal", "all"):
        return "*"
    return "unknown"


def parse_fabric_json(text: str) -> Tuple[ModMetadata, Dict[str, Any]]:
    """
    Interpreta um `fabric.mod.json` (que tambem serve para Quilt) -> modelo normalizado.

    Retorna (mod, extras); `extras["loader_entry"]` traz os entrypoints e o
    `loader_version_range` quando declarado pelo loader.
    """
    data = json.loads(text)
    if not isinstance(data, dict):
        raise ValueError("fabric.mod.json: a raiz do JSON nao e um objeto")

    mod = ModMetadata()
    mod.id = _as_text(data.get("id"))
    mod.name = _as_text(data.get("name"))
    mod.version = _as_text(data.get("version"))
    mod.description = _as_text(data.get("description"))
    contact = data.get("contact")
    if isinstance(contact, dict):
        mod.homepage = _as_text(contact.get("homepage")) or _as_text(contact.get("sources"))
    # Fabric aceita string, lista ou {"name": "...", "url": "..."}.
    mod.license = _as_text(data.get("license"))

    authors = data.get("authors")
    if isinstance(authors, list):
        for author in authors:
            text_author = _as_text(author)
            if text_author:
                mod.authors.append(text_author)
    elif authors:
        text_author = _as_text(authors)
        if text_author:
            mod.authors.append(text_author)
    contributors = data.get("contributors")
    if isinstance(contributors, dict):
        for name, role in contributors.items():
            role_text = _as_text(role)
            label = f"{name} ({role_text})" if role_text else str(name)
            if label not in mod.authors:
                mod.authors.append(label)

    mod.environment = normalize_environment(data.get("environment"), "fabric")

    # --- dependencias: depends/recommends/suggests/breaks/conflicts ---
    for key, kind in (
        ("depends", "required"),
        ("recommends", "optional"),
        ("suggests", "optional"),
        ("breaks", "incompatible"),
        ("conflicts", "incompatible"),
    ):
        block = data.get(key)
        if not isinstance(block, dict):
            continue
        for dep_id, dep_range in block.items():
            mod.add_dependency(str(dep_id), kind, _as_text(dep_range))
    depends = data.get("depends")
    if isinstance(depends, dict) and "minecraft" in depends:
        mod.minecraft_version_range = _as_text(depends["minecraft"])

    # --- entrypoints ---
    loader_entry: Dict[str, Any] = {}
    fabric_loader_version = _as_text(data.get("depends", {}).get("fabricloader")) if isinstance(data.get("depends"), dict) else None
    if fabric_loader_version:
        loader_entry["loader_version_range"] = fabric_loader_version
    entrypoints = data.get("entrypoints")
    if isinstance(entrypoints, dict):
        for kind, values in entrypoints.items():
            values_list = values if isinstance(values, list) else [values]
            for value in values_list:
                class_name = _entrypoint_class_name(value)
                if class_name:
                    mod.add_entrypoint(str(kind), class_name, loader_entry)
    elif isinstance(entrypoints, list):
        for value in entrypoints:
            class_name = _entrypoint_class_name(value)
            if class_name:
                mod.add_entrypoint("main", class_name, loader_entry)

    return mod, {"loader_entry": loader_entry}


def parse_toml_mods(text: str, loader: str, metadata_file: str) -> Tuple[ModMetadata, Dict[str, Any], WarningSink]:
    """
    Interpreta `mods.toml` (Forge) ou `neoforge.mods.toml` (NeoForge).

    Estrutura relevante (TOML):
        modLoader="javafml"
        loaderVersion="[47,)"
        license="MIT"
        [[mods]]
        modId="exemplo"
        version="1.0.0"
        displayName="Exemplo"
        side="BOTH"
        description=''' ... '''
        [[dependencies.exemplo]]
        modId="minecraft"
        mandatory=true
        versionRange="[1.20,1.21)"
        [[mixins]]
        config="exemplo.mixins.json"

    Nota: `[[dependencies.<modid>]]` e um array-of-tables cujo NOME depende do
    modId declarado em `[[mods]]`; por isso lemos `mods` primeiro e so depois
    buscamos o bloco de dependencias.
    """
    warnings = WarningSink()
    if tomllib is None:
        raise RuntimeError("tomllib indisponivel (Python >= 3.11 necessario para mods.toml)")
    data = tomllib.loads(text)
    mod = ModMetadata()

    mods_entries = data.get("mods")
    primary: Dict[str, Any] = {}
    if isinstance(mods_entries, list) and mods_entries:
        primary = mods_entries[0] if isinstance(mods_entries[0], dict) else {}
        if len(mods_entries) > 1:
            warnings.add(
                "MULTI_MOD_ARCHIVE",
                f"o arquivo declara {len(mods_entries)} blocos [[mods]]; usando o "
                f"primeiro ('{primary.get('modId', '?')}') como mod principal",
                metadata_file,
            )
    elif isinstance(mods_entries, dict):  # tolera TOML com [mods] em vez de [[mods]]
        primary = mods_entries

    mod.id = _as_text(primary.get("modId"))
    mod.version = _as_text(primary.get("version"))
    mod.name = _as_text(primary.get("displayName")) or mod.id
    mod.description = _as_text(primary.get("description"))
    # `license` pode estar no topo do arquivo ou dentro de [[mods]].
    mod.license = _as_text(primary.get("license")) or _as_text(data.get("license"))
    mod.homepage = _as_text(primary.get("displayURL")) or _as_text(primary.get("displayUrl"))
    mod.environment = normalize_environment(primary.get("side") or data.get("side"), loader)

    author = _as_text(primary.get("authors"))
    if author:
        # Forge usa uma unica string "A, B"; separamos em lista.
        mod.authors.extend(a.strip() for a in author.split(",") if a.strip())

    loader_entry: Dict[str, Any] = {}
    if primary:
        # No Forge/NeoForge a inversao de controle vem de @Mod + event bus, nao de
        # um entrypoint explicito; registramos a classe declarada, se houver.
        declared = _as_text(primary.get("modClass")) or _as_text(primary.get("entrypoint"))
        if declared:
            mod.add_entrypoint("mod", declared, loader_entry)

    # --- dependencias ---
    deps_block = data.get("dependencies")
    if isinstance(deps_block, dict):
        for owner, entries in deps_block.items():
            # Aceita o bloco cujo nome bate com o modId; se o arquivo so tem um
            # bloco, aceita esse de qualquer forma (jar de autor unico).
            if mod.id and owner != mod.id and len(deps_block) > 1:
                continue
            if not isinstance(entries, list):
                continue
            for entry in entries:
                if not isinstance(entry, dict):
                    continue
                dep_id = _as_text(entry.get("modId"))
                if not dep_id:
                    continue
                mandatory = entry.get("mandatory")
                type_raw = _as_text(entry.get("type"))
                if type_raw and type_raw.lower() in TOML_DEPENDENCY_KINDS:
                    kind = TOML_DEPENDENCY_KINDS[type_raw.lower()]
                elif mandatory is True:
                    kind = "required"
                elif mandatory is False:
                    kind = "optional"
                else:
                    kind = "unknown"
                version_range = _as_text(entry.get("versionRange"))
                mod.add_dependency(dep_id, kind, version_range)
                if dep_id == "minecraft" and version_range:
                    mod.minecraft_version_range = version_range

    # --- configs de mixin declaradas no TOML ([[mixins]] config="...") ---
    mixins: List[str] = []
    mixin_blocks = data.get("mixins")
    if isinstance(mixin_blocks, list):
        for block in mixin_blocks:
            if isinstance(block, dict):
                config = _as_text(block.get("config"))
                if config:
                    mixins.append(config)
    elif isinstance(mixin_blocks, dict):
        config = _as_text(mixin_blocks.get("config"))
        if config:
            mixins.append(config)

    loader_entry["loader"] = loader
    loader_entry["metadata_file"] = metadata_file
    loader_version = _as_text(data.get("loaderVersion"))
    if loader_version:
        loader_entry["loader_version_range"] = loader_version
    mod.loaders.append(loader_entry)

    return mod, {"mixin_configs": mixins}, warnings


def read_metadata(zf: zipfile.ZipFile, names: Sequence[str], warnings: WarningSink) -> Tuple[ModMetadata, Dict[str, Any]]:
    """
    Le e normaliza TODOS os metadados presentes no jar.

    Um mesmo jar pode ser multi-loader (ex.: jar "vestido" com mods.toml e
    fabric.mod.json apontando para jars embutidos). Nesse caso `loaders[]` fica
    com mais de um elemento, como o contrato permite.
    """
    name_set = set(names)
    combined = ModMetadata()
    extras: Dict[str, Any] = {"mixin_configs": [], "providers": {}}
    found_any = False

    def merge(part: ModMetadata) -> None:
        """Mescla um modelo parcial no combinado (o primeiro valor nao vazio vence)."""
        for field in ("id", "name", "version", "description", "license", "homepage"):
            if getattr(combined, field) is None and getattr(part, field) is not None:
                setattr(combined, field, getattr(part, field))
        if combined.environment == "unknown" and part.environment != "unknown":
            combined.environment = part.environment
        if combined.minecraft_version_range is None and part.minecraft_version_range:
            combined.minecraft_version_range = part.minecraft_version_range
        for author in part.authors:
            if author not in combined.authors:
                combined.authors.append(author)
        for dep in part.dependencies:
            if dep not in combined.dependencies:
                combined.dependencies.append(dep)
        combined.loaders.extend(part.loaders)
        for cls in part.entry_classes:
            if cls not in combined.entry_classes:
                combined.entry_classes.append(cls)

    def read_text(entry_name: str) -> Optional[str]:
        """Le uma entrada de metadados como texto (tolera BOM e latin-1)."""
        try:
            src_info = zf.getinfo(entry_name)
            if src_info.file_size > MAX_READ_BYTES:
                warnings.add("METADATA_TOO_LARGE", f"metadado maior que {MAX_READ_BYTES} bytes", entry_name)
                return None
            raw = zf.read(entry_name)
        except (zipfile.BadZipFile, OSError, RuntimeError, KeyError) as exc:
            warnings.add("METADATA_UNREADABLE", f"nao foi possivel ler: {exc}", entry_name)
            return None
        for encoding in ("utf-8-sig", "latin-1"):
            try:
                return raw.decode(encoding)
            except UnicodeDecodeError:
                continue
        return None

    # --- Fabric / Quilt (o mesmo fabric.mod.json serve para os dois) ---
    if METADATA_FABRIC in name_set:
        text = read_text(METADATA_FABRIC)
        if text is not None:
            try:
                part, info = parse_fabric_json(text)
                # Quilt usa fabric.mod.json com a chave "quilt_loader".
                loader_name = "quilt" if "quilt_loader" in text else "fabric"
                entry = info.get("loader_entry") or {}
                loader_obj: Dict[str, Any] = {"loader": loader_name, "metadata_file": METADATA_FABRIC}
                if entry.get("loader_version_range"):
                    loader_obj["loader_version_range"] = entry["loader_version_range"]
                if entry.get("entrypoints"):
                    loader_obj["entrypoints"] = entry["entrypoints"]
                part.loaders.append(loader_obj)
                merge(part)
                found_any = True
            except (json.JSONDecodeError, ValueError, TypeError) as exc:
                warnings.add("METADATA_INVALID", f"fabric.mod.json invalido: {exc}", METADATA_FABRIC)

    # --- NeoForge ---
    if METADATA_NEOFORGE in name_set:
        text = read_text(METADATA_NEOFORGE)
        if text is not None:
            try:
                part, info, sub_warnings = parse_toml_mods(text, "neoforge", METADATA_NEOFORGE)
                warnings.extend(sub_warnings)
                merge(part)
                extras["mixin_configs"].extend(info.get("mixin_configs") or [])
                found_any = True
            except Exception as exc:  # tomllib.TOMLDecodeError deriva de ValueError
                warnings.add("METADATA_INVALID", f"neoforge.mods.toml invalido: {exc}", METADATA_NEOFORGE)

    # --- Forge ---
    if METADATA_FORGE in name_set:
        text = read_text(METADATA_FORGE)
        if text is not None:
            try:
                part, info, sub_warnings = parse_toml_mods(text, "forge", METADATA_FORGE)
                warnings.extend(sub_warnings)
                merge(part)
                extras["mixin_configs"].extend(info.get("mixin_configs") or [])
                found_any = True
            except Exception as exc:
                warnings.add("METADATA_INVALID", f"mods.toml invalido: {exc}", METADATA_FORGE)

    if not found_any:
        warnings.add(
            "METADATA_MISSING",
            "nenhum metadado de loader encontrado "
            "(fabric.mod.json, META-INF/mods.toml, META-INF/neoforge.mods.toml)",
        )
        combined.loaders.append({"loader": "unknown", "metadata_file": "unknown"})

    # Fallback de id: sem id declarado, inferimos pelo namespace mais frequente.
    if not combined.id:
        fallback = _guess_namespace(names)
        combined.id = fallback or "unknown"
        if fallback:
            warnings.add("MOD_ID_GUESSED", f"mod id ausente nos metadados; inferido como '{fallback}'")
    # A versao NAO e obrigatoria no contrato (mod_manifest.schema.json): muitos
    # jars embutem a versao via placeholder do gradle (`${file.jarVersion}`).
    # Por isso o campo e omitido e registramos um aviso, em vez de inventar um
    # valor falseavel como "0.0.0-unknown".
    if not combined.version:
        warnings.add(
            "MOD_VERSION_MISSING",
            "versao ausente nos metadados (ex.: placeholder ${file.jarVersion} nao "
            "substituido); o campo 'mod.version' foi omitido",
        )
    elif re.search(r"\$\{[^}]*\}", combined.version):
        warnings.add(
            "VERSION_PLACEHOLDER",
            f"versao nao resolvida ('{combined.version}') preservada literalmente; "
            "use source.sha256 como chave de cache",
        )

    return combined, extras


def _guess_namespace(names: Iterable[str]) -> Optional[str]:
    """Infere o namespace do mod pela raiz mais frequente de assets/ ou data/."""
    counter: Counter = Counter()
    for name in names:
        parts = name.split("/")
        if len(parts) > 2 and parts[0] in ("assets", "data"):
            counter[parts[1]] += 1
    if not counter:
        return None
    return counter.most_common(1)[0][0]


# ---------------------------------------------------------------------------
# Inventario de conteudo
# ---------------------------------------------------------------------------

def classify_entry(name: str) -> Tuple[str, str]:
    """
    Classifica uma entrada do zip em (categoria, subcategoria).

    Categorias (nivel 1): assets, data, classes, mixins, native, nested, other.
    Subcategorias dependem da categoria:
      assets -> textures | models | sounds | lang | blockstates | other
      data   -> recipes | tags | loot_tables | advancements | other

    A classificacao olha o DIRETORIO (nao so a extensao), porque ex.: `json`
    em models/ e um modelo, mas `json` em recipes/ e uma receita.
    """
    if name.endswith("/"):
        return "other", "directory"
    lower = name.lower()
    suffix = PurePosixPath(lower).suffix

    if suffix == ".class":
        return "classes", "class"
    if lower.startswith("assets/"):
        parts = lower.split("/")
        sub = parts[2] if len(parts) > 2 else ""
        if sub == "textures" and suffix == ".png":
            return "assets", "textures"
        if sub == "models" and suffix == ".json":
            return "assets", "models"
        if sub == "sounds" and suffix == ".ogg":
            return "assets", "sounds"
        if sub == "lang" and suffix == ".json":
            return "assets", "lang"
        if sub == "blockstates" and suffix == ".json":
            return "assets", "blockstates"
        if suffix == ".png":       # textura fora do diretorio canonico
            return "assets", "textures"
        if suffix == ".ogg":       # som fora do diretorio canonico
            return "assets", "sounds"
        return "assets", "other"
    if lower.startswith("data/"):
        parts = lower.split("/")
        # data/<namespace>/<tipo>/... -> o tipo fica no indice 2.
        sub = parts[2] if len(parts) > 2 else ""
        if sub in ("recipes", "recipe"):
            return "data", "recipes"
        if sub == "tags":
            return "data", "tags"
        if sub in ("loot_tables", "loot_table", "loot"):
            return "data", "loot_tables"
        if sub in ("advancements", "advancement"):
            return "data", "advancements"
        return "data", "other"
    if RE_MIXINS_JSON.search(lower):
        return "mixins", "config"
    if suffix in NATIVE_EXT_MAP:
        return "native", suffix.lstrip(".")
    if suffix == ".jar":
        return "nested", "jar"
    return "other", suffix.lstrip(".") or "none"


def guess_native_platform(path: str) -> str:
    """
    "Adivinha" a plataforma de uma biblioteca nativa pelo caminho em que esta.

    Convencoes comuns: `natives-windows`, `natives-windows-x86_64`,
    `natives-linux`, `natives-macos-arm64`, `windows-x64`, `linux-arm64`...
    A arquitetura pode nao estar declarada; nesse caso devolvemos
    `<os>-unknown` (o contrato exige string, e ser explicito e melhor que inventar).
    """
    lower = path.lower()
    if "windows" in lower or "win32" in lower or "win64" in lower:
        os_name: Optional[str] = "windows"
    elif "macos" in lower or "osx" in lower or "darwin" in lower:
        os_name = "macos"
    elif "linux" in lower:
        os_name = "linux"
    else:
        # Pista secundaria: extensao do binario.
        suffix = PurePosixPath(lower).suffix
        os_name = {".dll": "windows", ".so": "linux", ".dylib": "macos"}.get(suffix)
    if os_name is None:
        return "unknown"

    if any(token in lower for token in ("arm64", "aarch64", "armv8")):
        arch = "arm64"
    elif any(token in lower for token in ("x86_64", "amd64", "x64", "x86-64")):
        arch = "x64"
    elif any(token in lower for token in ("aarch32", "armv7", "arm32")):
        arch = "arm32"
    elif "i386" in lower or "i686" in lower or re.search(r"(^|[/_.-])x86([/_.-]|$)", lower):
        arch = "x86"
    else:
        arch = "unknown"
    return f"{os_name}-{arch}"


class ContentInventory:
    """Acumulador do inventario de conteudo de um jar."""

    def __init__(self) -> None:
        self.assets: Dict[str, List[str]] = {
            "textures": [], "models": [], "sounds": [], "lang": [], "blockstates": [], "other": [],
        }
        self.data: Dict[str, List[str]] = {
            "recipes": [], "tags": [], "loot_tables": [], "advancements": [], "other": [],
        }
        self.class_paths: List[str] = []
        self.mixin_configs: List[str] = []
        self.native: List[Dict[str, str]] = []
        self.nested_jars: List[Dict[str, str]] = []
        self.other: List[str] = []
        self.entry_count = 0

    def add(self, name: str) -> None:
        """Classifica e registra uma entrada do zip."""
        self.entry_count += 1
        category, sub = classify_entry(name)
        if category == "assets":
            self.assets[sub].append(name)
        elif category == "data":
            self.data[sub].append(name)
        elif category == "classes":
            self.class_paths.append(name)
        elif category == "mixins":
            self.mixin_configs.append(name)
        elif category == "native":
            self.native.append({"path": name, "platform": guess_native_platform(name)})
        elif category == "nested":
            self.nested_jars.append({"path": name})
        else:
            self.other.append(name)

    def asset_count(self) -> int:
        """Numero total de arquivos de recursos (assets + data)."""
        return sum(len(v) for v in self.assets.values()) + sum(len(v) for v in self.data.values())

    def only_recipes_and_textures(self) -> bool:
        """
        True se o jar tem apenas conteudo de recursos e nada que exija codigo.

        "Apenas conteudo" = assets/ e/ou data/ nao vazios. Qualquer bytecode,
        biblioteca nativa ou jar embutido desqualifica.

        Entradas em `other` que NAO desqualificam (ruido esperado em packs):
          * tudo sob META-INF/ (MANIFEST, .SF, .RSA de jar assinado);
          * `pack.mcmeta` (obrigatorio em resource/data packs);
          * `LICENSE`, `COPYING`, `README*`, `.git*` e arquivos de documentacao.

        Qualquer outra entrada solta (ex.: um `.cfg` estranho na raiz) faz o jar
        cair em revisao manual, porque pode ser codigo/configuracao compilada.
        """
        if self.class_paths or self.native or self.nested_jars:
            return False
        if not self.asset_count():
            return False

        def is_benign(entry: str) -> bool:
            """Ruido documental/estrutural que nao implica codigo executavel."""
            upper = entry.upper()
            if upper.startswith("META-INF/"):
                return True
            base = upper.rsplit("/", 1)[-1]
            if base in ("PACK.MCMETA", "LICENSE", "LICENCE", "COPYING", "COPYING.LESSER"):
                return True
            if base.startswith(("README", "CHANGELOG", "LICENSE", ".")):
                return True
            return False

        return all(is_benign(entry) for entry in self.other)


# ---------------------------------------------------------------------------
# Analise de mixins
# ---------------------------------------------------------------------------

def parse_mixin_config(config_path: str, raw: bytes, warnings: WarningSink) -> Optional[Dict[str, Any]]:
    """
    Le um `*.mixins.json` e devolve um item da lista `content.mixins.configs`.

    Estrutura tipica:
        {
          "required": true,
          "minVersion": "0.8",
          "package": "com.exemplo.mixin",
          "compatibilityLevel": "JAVA_17",
          "mixins": ["ServerMixin"],
          "client": ["TitleScreenMixin"],
          "server": ["PlayerMixin"],
          "injectors": {"defaultRequire": 1}
        }
    """
    try:
        data = json.loads(raw.decode("utf-8", "replace"))
    except (json.JSONDecodeError, ValueError) as exc:
        warnings.add("MIXIN_UNPARSEABLE", f"config de mixin invalida: {exc}", config_path)
        return None
    if not isinstance(data, dict):
        warnings.add("MIXIN_UNPARSEABLE", "config de mixin nao e um objeto JSON", config_path)
        return None

    def str_list(value: Any) -> List[str]:
        if isinstance(value, list):
            return [str(v) for v in value if isinstance(v, (str, int))]
        if isinstance(value, str):
            return [value]
        return []

    config: Dict[str, Any] = {"file": config_path, "package": _as_text(data.get("package")) or ""}
    min_version = _as_text(data.get("minVersion"))
    if min_version:
        config["min_version"] = min_version
    compat = _as_text(data.get("compatibilityLevel"))
    if compat:
        config["compatibility_level"] = compat
    for key in ("mixins", "client", "server"):
        values = str_list(data.get(key))
        if values:
            config[key] = values
    return config


def guess_mixin_targets(info: ClassInfo) -> List[str]:
    """
    Melhor esforco para descobrir a(s) classe(s) alvo de um mixin.

    O constant pool NAO guarda o alvo de `@Mixin` de forma confiavel: a anotacao
    e lida por reflexao pela biblioteca Mixin em runtime. O que temos e:
      1. descritores `Lnet/minecraft/...;` referenciados pela classe mixin
         (o construtor chama o super do alvo, campos do alvo, casts, etc.);
      2. o nome da propria classe mixin (`TitleScreenMixin` -> `TitleScreen`).
    Registramos o que foi encontrado. Quando o alvo e realmente incerto a lista
    pode conter varios candidatos (o contrato aceita varios targets), e quando so
    o nome ajuda usamos o prefixo `unresolved:` para deixar a incerteza explicita.
    """
    own_name = info.internal_name or ""
    candidates: List[str] = []
    for internal in info.mc_descriptors:
        dotted = internal.replace("/", ".")
        if dotted.startswith("org.spongepowered.") or "$" in dotted:
            continue
        if dotted.startswith("net.minecraft.") and dotted not in candidates:
            candidates.append(dotted)

    if not candidates and own_name:
        simple = own_name.rsplit("/", 1)[-1]
        if simple.endswith("Mixin") and len(simple) > len("Mixin"):
            candidates.append(f"unresolved:{simple[: -len('Mixin')]}")
    return candidates


def _mixin_risk(injection_types: Sequence[str]) -> str:
    """
    Risco de traduzir o mixin para Rust.

    * overwrite/inject/redirect: risco ALTO — dependem de estrutura interna
      (bytecode, ordem de chamadas) que quase nunca sobrevive a uma reescrita.
    * accessor/invoker: risco BAIXO — so expoem campo/metodo, mapeamento direto.
    * modify_arg/modify_variable: risco MEDIO.
    """
    if not injection_types:
        return "low"
    types = set(injection_types)
    if types & {"overwrite", "inject", "redirect"}:
        return "high"
    if types & {"modify_arg", "modify_variable"}:
        return "medium"
    if types <= {"accessor", "invoker"}:
        return "low"
    return "medium"


def build_mixin_report(
    configs: List[Dict[str, Any]],
    class_infos: Sequence[ClassInfo],
    warnings: WarningSink,
) -> Dict[str, Any]:
    """Monta o bloco `content.mixins` do contrato a partir das classes analisadas."""
    targets: "OrderedDict[str, Dict[str, Any]]" = OrderedDict()
    injection_count = 0
    mixin_classes_found = 0

    for info in class_infos:
        if not info.mixin_annotations:
            continue
        mixin_classes_found += 1
        injection_types = [t for t in info.mixin_annotations if t != "mixin"]
        injection_count += len(injection_types)

        resolved = guess_mixin_targets(info)
        if not resolved:
            warnings.add(
                "MIXIN_TARGET_UNKNOWN",
                "classe de mixin sem alvo identificavel no constant pool",
                info.path,
            )
            continue
        for target in resolved:
            bucket = targets.setdefault(
                target,
                {"target_class": target, "mixins": [], "injection_types": [], "risk": "low"},
            )
            if info.binary_name not in bucket["mixins"]:
                bucket["mixins"].append(info.binary_name)
            for inj_type in injection_types:
                if inj_type not in bucket["injection_types"]:
                    bucket["injection_types"].append(inj_type)

    for bucket in targets.values():
        bucket["injection_types"].sort(
            key=lambda t: INJECTION_ORDER.index(t) if t in INJECTION_ORDER else len(INJECTION_ORDER)
        )
        bucket["risk"] = _mixin_risk(bucket["injection_types"])

    return {
        "configs": configs,
        "targets": list(targets.values()),
        "injection_count": injection_count,
        "mixin_classes_found": mixin_classes_found,
    }


# ---------------------------------------------------------------------------
# Analise estatica dos .class (agregacao por jar)
# ---------------------------------------------------------------------------

class ClassAnalysis:
    """Agrega o resultado do parser de classes de todo o jar."""

    def __init__(self) -> None:
        self.infos: List[ClassInfo] = []
        self.invalid: List[str] = []
        self.minecraft_classes: set = set()
        self.events: set = set()
        self.registries: set = set()
        self.networking = False
        self.client_render = False
        self.worldgen = False
        self.uses_reflection_or_asm = False
        self.major_versions: Counter = Counter()

    @property
    def total(self) -> int:
        """Total de entradas .class no jar (validas + invalidas)."""
        return len(self.infos) + len(self.invalid)

    def ingest(self, info: ClassInfo) -> None:
        """Absorve as informacoes de uma classe parseada com sucesso."""
        self.infos.append(info)
        self.major_versions[info.major_version] += 1
        if info.flags.get("rendering"):
            self.client_render = True
        if info.flags.get("reflection_asm"):
            self.uses_reflection_or_asm = True
        if info.flags.get("networking"):
            self.networking = True
        if info.flags.get("worldgen"):
            self.worldgen = True
        for ref in info.referenced_classes:
            if not ref.startswith(MC_PREFIXES):
                continue
            self.minecraft_classes.add(ref.replace("/", "."))
            if ref.startswith("net/minecraft/client/"):
                self.client_render = True
            if _is_event_name(ref):
                self.events.add(ref.replace("/", "."))
            if ref.startswith(REGISTRY_PREFIXES):
                parts = ref.split("/")
                if len(parts) >= 3:
                    self.registries.add(parts[2])
        # Descritores tambem revelam rendering de cliente (ex.: campo do tipo Screen).
        for desc in info.mc_descriptors:
            if desc.startswith("net/minecraft/client/"):
                self.client_render = True


def _is_event_name(internal_name: str) -> bool:
    """Heuristica para nomes de classes de evento de plataforma."""
    simple = internal_name.rsplit("/", 1)[-1]
    return simple.endswith("Callback") or simple.endswith("Events") or simple.endswith("Event")


def analyze_classes(
    zf: zipfile.ZipFile,
    class_paths: Sequence[str],
    profile: str,
    warnings: WarningSink,
) -> ClassAnalysis:
    """
    Parseia todos os `.class` do jar direto do zip (sem extrair para o disco).

    Robustez: cada classe e tratada isoladamente. Uma classe corrompida vira um
    aviso `CLASS_INVALID` e a inspecao continua. No perfil `fast`, classes muito
    grandes sao contadas mas nao parseadas (troca profundidade por velocidade).
    """
    analysis = ClassAnalysis()
    limit = MAX_READ_BYTES if profile == "full" else 16 * 1024 * 1024
    for path in class_paths:
        try:
            zip_info = zf.getinfo(path)
        except KeyError:
            analysis.invalid.append(path)
            warnings.add("CLASS_INVALID", "entrada .class ausente no zip", path)
            continue
        if zip_info.file_size > limit:
            analysis.invalid.append(path)
            warnings.add(
                "CLASS_SKIPPED",
                f"classe de {zip_info.file_size} bytes ignorada no perfil '{profile}'",
                path,
            )
            continue
        try:
            data = zf.read(path)
        except (zipfile.BadZipFile, OSError, RuntimeError, NotImplementedError, ValueError) as exc:
            analysis.invalid.append(path)
            warnings.add("CLASS_INVALID", f"nao foi possivel ler: {exc}", path)
            continue
        try:
            info = parse_class_bytes(data, path)
        except ClassParseError as exc:
            analysis.invalid.append(path)
            warnings.add("CLASS_INVALID", f"bytecode invalido: {exc}", path)
            continue
        except Exception as exc:  # rede de seguranca: NUNCA derruba a inspecao
            analysis.invalid.append(path)
            warnings.add("CLASS_INVALID", f"erro inesperado ao parsear: {exc!r}", path)
            continue
        analysis.ingest(info)
    if analysis.invalid:
        warnings.add(
            "CLASS_INVALID_SUMMARY",
            f"{len(analysis.invalid)} classe(s) de {analysis.total} nao puderam ser parseadas",
        )
    return analysis


def build_packages(analysis: ClassAnalysis) -> List[Dict[str, Any]]:
    """
    Agrupa as classes por pacote Java, ordenado por nome de pacote.

    O contrato usa `packages` para o Chat 1 dividir trabalho entre subagentes,
    portanto a ordem precisa ser estavel (sorted, nunca set/dict sem ordenacao).
    """
    buckets: Dict[str, List[str]] = {}
    for info in analysis.infos:
        buckets.setdefault(info.package, []).append(info.binary_name)
    for path in analysis.invalid:
        pkg = path.rsplit("/", 1)[0].replace("/", ".") if "/" in path else ""
        buckets.setdefault(pkg, []).append(path)
    packages: List[Dict[str, Any]] = []
    for pkg in sorted(buckets):
        names = sorted(buckets[pkg])
        packages.append({"package": pkg, "class_count": len(names), "class_names": names})
    return packages


# ---------------------------------------------------------------------------
# ROTEADOR / VEREDITO
# ---------------------------------------------------------------------------

def decide_route(
    class_count: int,
    mixin_count: int,
    injection_count: int,
    targets: Sequence[Dict[str, Any]],
    native_count: int,
    redirects_rendering: bool,
    uses_reflection_or_asm: bool,
    only_recipes_and_textures: bool,
    asset_count: int,
    nested_jar_count: int,
    invalid_class_count: int,
    networking: bool = False,
) -> Dict[str, Any]:
    """
    Roteador: decide a trilha do mod a partir dos sinais estaticos.
    ===========================================================================
    ESTA E A UNICA FUNCAO COM A LOGICA DE DECISAO. Ajustar heuristica = ajustar
    aqui (nenhuma outra parte do inspetor decide rota).

    Trilhas do contrato:
      * `assets_only`   : so recursos (assets/data). Empacotar e pronto, sem codigo.
      * `bridge`        : exige o processo Java (mixins, rendering de cliente,
                          nativas, reflection/ASM). Traduzir para Rust quebraria.
      * `rust_port`     : codigo server-side/registro sem mixin/render -> traduzivel.
      * `manual_review` : sinais contraditorios ou fracos demais para rotear.

    Regras, em ordem (a primeira que casa vence):
      R1. Sem classes E sem nativas E sem jars embutidos E com recursos ->
          assets_only, confianca 0.95.
      R2. Sem classes mas com nativas ou jars embutidos -> manual_review: jar
          incomum (provavel "wrapper" multi-loader ou artefato incompleto).
      R3. Classes + qualquer bloqueio de traducao (mixin, rendering de cliente,
          nativa) -> bridge. Confianca = 0.75 + 0.05 por bloqueio EXTRA, teto
          0.95: dois sinais independentes valem mais que um.
      R4. Classes + sem bloqueio + >= 3 classes -> rust_port.
          Confianca 0.80 + 0.02/classe, teto +0.15 (=> 0.80..0.95).
      R5. Classes + sem bloqueio + 1..2 classes -> manual_review (0.35): amostra
          pequena demais para afirmar que o mod e server-side.
      R6. Se >= 10% do bytecode nao pode ser lido, os sinais sao incompletos:
          rebaixa a confianca e, no caso de rust_port, vira manual_review.

    `networking` NAO bloqueia o porte por si so (o contrato diz que impede porte
    "puro"), mas reduz a confianca do rust_port e entra nos reasons.
    ===========================================================================
    """
    # `injection_count` entra no texto dos reasons (ver R3), nao muda a rota:
    # a existencia de QUALQUER mixin ja basta para o veredito de ponte.
    reasons: List[str] = []
    signals: Dict[str, Any] = {
        "has_classes": class_count > 0,
        "class_count": class_count,
        "mixin_count": mixin_count,
        "redirects_rendering": bool(redirects_rendering),
        "uses_native_code": native_count > 0,
        "uses_reflection_or_asm": bool(uses_reflection_or_asm),
        "only_recipes_and_textures": bool(only_recipes_and_textures),
    }
    # NOTA: `networking` NAO entra em signals{} — o contrato
    # (mod_manifest.schema.json) usa additionalProperties:false e so permite as
    # sete chaves acima. O sinal de rede aparece apenas em reasons[] e reduz a
    # confianca do rust_port.

    def result(route: str, confidence: float) -> Dict[str, Any]:
        """Empacota o veredito com a confianca presa em [0,1]."""
        return {
            "route": route,
            "confidence": round(max(0.0, min(1.0, confidence)), 3),
            "reasons": list(reasons),
            "signals": signals,
        }

    has_classes = class_count > 0
    has_blockers = mixin_count > 0 or redirects_rendering or native_count > 0
    invalid_ratio = (invalid_class_count / class_count) if class_count else 0.0

    # ---- R1/R2: sem bytecode ----
    if not has_classes:
        if native_count == 0 and nested_jar_count == 0 and only_recipes_and_textures:
            reasons.append(
                f"jar sem bytecode (.class) e com {asset_count} recurso(s) de assets/data: "
                "nada precisa ser executado"
            )
            return result("assets_only", 0.95)
        if native_count > 0:
            reasons.append(
                f"jar sem bytecode mas com {native_count} biblioteca(s) nativa(s): "
                "provavel wrapper ou artefato incompleto"
            )
            return result("manual_review", 0.3)
        if nested_jar_count > 0:
            reasons.append(
                f"jar sem bytecode proprio mas com {nested_jar_count} jar(s) embutido(s): "
                "o codigo real esta dentro dos jars internos"
            )
            return result("manual_review", 0.35)
        reasons.append("jar sem bytecode e sem conteudo de assets/data reconhecivel")
        return result("manual_review", 0.2)

    # ---- R3: com codigo e com bloqueio de traducao -> bridge ----
    if has_blockers:
        blocker_count = 0
        if mixin_count > 0:
            blocker_count += 1
            reasons.append(
                f"{mixin_count} classe(s) de mixin alteram o bytecode do Minecraft "
                f"({injection_count} anotacao(oes) de injecao): so a biblioteca Mixin "
                "em JVM reproduz este comportamento"
            )
            if targets:
                high_risk = sum(1 for t in targets if t.get("risk") == "high")
                reasons.append(
                    f"{len(targets)} classe(s) alvo de mixin identificada(s), "
                    f"{high_risk} de risco alto (inject/redirect/overwrite)"
                )
        if redirects_rendering:
            blocker_count += 1
            reasons.append(
                "referencias a pipeline de rendering de cliente "
                "(com/mojang/blaze3d, net/minecraft/client/gui, client/render)"
            )
        if native_count > 0:
            blocker_count += 1
            reasons.append(
                f"{native_count} biblioteca(s) nativa(s) embutida(s): exigem o binario "
                "original ou recompilacao"
            )
        if uses_reflection_or_asm:
            # Reflection/ASM nao bloqueia sozinho (aparece em mods simples), mas
            # e um sinal de risco que soma quando ja ha bloqueio.
            reasons.append(
                "uso de reflection/ASM detectado: superficie dinamica nao visivel "
                "estaticamente"
            )
        confidence = min(0.95, 0.75 + 0.05 * max(0, blocker_count - 1))
        if invalid_ratio > 0.1:
            reasons.append(
                f"{invalid_class_count} classe(s) ilegivel(is): parte do bytecode nao foi vista"
            )
            confidence = max(0.55, confidence - 0.1)
        return result("bridge", confidence)

    # ---- R4/R5/R6: com codigo e sem bloqueio -> rust_port (ou revisao) ----
    reasons.append(
        f"{class_count} classe(s) sem mixins, sem rendering de cliente e sem codigo nativo"
    )
    if networking:
        reasons.append(
            "usa rede customizada (net/minecraft/network, netty): o porte para Rust "
            "exige servidor/protocolo compativel"
        )
    if invalid_ratio > 0.1:
        reasons.append(
            f"{invalid_class_count} de {class_count} classe(s) ilegivel(is) "
            f"({invalid_ratio:.0%}): sinais insuficientes para rotear automaticamente"
        )
        return result("manual_review", 0.35)

    if class_count >= 3:
        confidence = 0.80 + min(0.15, 0.02 * class_count)
        if networking:
            confidence -= 0.1
        if uses_reflection_or_asm:
            reasons.append(
                "reflection/ASM presente (nao bloqueia a ponte, mas aumenta o esforco)"
            )
            confidence -= 0.05
        reasons.append(
            "API usada e majoritariamente servidor/registro -> candidato a conversao Rust"
        )
        return result("rust_port", confidence)

    reasons.append("amostra de bytecode muito pequena (1-2 classes): sinais fracos")
    return result("manual_review", 0.35)


# ---------------------------------------------------------------------------
# Montagem do manifest (contrato mod_manifest.schema.json)
# ---------------------------------------------------------------------------

def utc_now_rfc3339() -> str:
    """Data/hora atual em UTC no formato RFC 3339 (ex.: 2026-12-15T22:30:00Z)."""
    return _dt.datetime.now(_dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def sha256_of(data: bytes) -> str:
    """SHA-256 hexadecimal minusculo de um blob."""
    return hashlib.sha256(data).hexdigest()


def sha256_of_file(path: Path, chunk_size: int = 1024 * 1024) -> str:
    """SHA-256 de um arquivo lido em blocos (evita carregar o jar inteiro)."""
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while True:
            chunk = handle.read(chunk_size)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def build_analysis_report(analysis: ClassAnalysis) -> Dict[str, Any]:
    """
    Monta o RELATORIO TECNICO detalhado da analise estatica (arquivo a parte).

    Por que existe: o contrato (`mod_manifest.schema.json`) tem
    `additionalProperties: false` e NAO declara mais `api_usage` — portanto este
    relatorio nao pode ir para dentro do manifest. Ele e gravado em um arquivo
    separado (`--analysis-out`), para uso do Chat 3 (conversor Rust) e para
    depuracao do inspetor: lista as classes do Minecraft referenciadas, eventos,
    registries e os sinais booleanos detectados no constant pool.

    As listas sao limitadas para nao explodir em mods grandes.
    """
    return {
        "schema_version": SCHEMA_VERSION,
        "tool": TOOL_NAME,
        "minecraft_classes_referenced": sorted(analysis.minecraft_classes)[:5000],
        "events": sorted(analysis.events)[:500],
        "registries": sorted(analysis.registries)[:200],
        "networking": bool(analysis.networking),
        "client_render": bool(analysis.client_render),
        "worldgen": bool(analysis.worldgen),
        "uses_reflection_or_asm": bool(analysis.uses_reflection_or_asm),
        "class_file_major_versions": {str(k): v for k, v in sorted(analysis.major_versions.items()) if k},
        "parsed_class_count": len(analysis.infos),
        "invalid_class_count": len(analysis.invalid),
        "mixin_classes": sorted(
            info.binary_name for info in analysis.infos if info.mixin_annotations
        )[:1000],
        "mixin_annotation_types": sorted(
            {ann for info in analysis.infos for ann in info.mixin_annotations}
        ),
    }


def read_nested_jar_hashes(zf: zipfile.ZipFile, paths: Sequence[str], warnings: WarningSink) -> List[Dict[str, str]]:
    """
    Calcula o SHA-256 de cada jar embutido (jar-in-jar).

    O contrato exige `{path, sha256}`. Um jar interno corrompido nao pode derrubar
    a inspecao: nesse caso ele e omitido da lista com um aviso.
    """
    result: List[Dict[str, str]] = []
    for path in paths:
        try:
            info_zip = zf.getinfo(path)
            if info_zip.file_size > MAX_READ_BYTES:
                warnings.add("NESTED_JAR_TOO_LARGE", "jar embutido grande demais para hash", path)
                continue
            data = zf.read(path)
        except (zipfile.BadZipFile, OSError, RuntimeError, KeyError, NotImplementedError) as exc:
            warnings.add("NESTED_JAR_UNREADABLE", f"nao foi possivel ler jar embutido: {exc}", path)
            continue
        result.append({"path": path, "sha256": sha256_of(data)})
    return result


def inspect_jar(
    jar_path: Path,
    profile: str = "full",
    report_sink: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """
    Executa a inspecao completa de um jar e devolve o manifest (dict) pronto.

    Levanta excecao SOMENTE se o arquivo nao puder ser aberto como zip
    (arquivo ausente, ilegivel ou nao-zip) — nesse caso o chamador decide o
    codigo de saida. Problemas internos viram avisos em `warnings`.

    `report_sink`: se informado (um dict vazio), recebe o relatorio tecnico
    detalhado (`build_analysis_report`), que NAO cabe no manifest por causa do
    `additionalProperties: false` do contrato. E assim que a CLI implementa
    `--analysis-out` sem adulterar o contrato.
    """
    warnings = WarningSink()
    size_bytes = jar_path.stat().st_size
    file_sha256 = sha256_of_file(jar_path)

    with zipfile.ZipFile(jar_path, "r") as zf:
        names = [info.filename for info in zf.infolist()]

        # 1) Inventario de conteudo
        inventory = ContentInventory()
        for name in names:
            inventory.add(name)

        # 2) Metadados normalizados
        meta, meta_extras = read_metadata(zf, names, warnings)

        # 3) Analise das classes (parser de constant pool)
        analysis = analyze_classes(zf, inventory.class_paths, profile, warnings)

        # 4) Configs de mixin (do disco/jar) + declaradas no TOML
        configs: List[Dict[str, Any]] = []
        config_paths = list(inventory.mixin_configs)
        for declared in meta_extras.get("mixin_configs", []):
            if declared and declared not in config_paths:
                # Configs declaradas no TOML podem nao existir no jar: avisamos.
                try:
                    zf.getinfo(declared)
                    config_paths.append(declared)
                except KeyError:
                    warnings.add(
                        "MIXIN_CONFIG_MISSING",
                        "config de mixin declarada no metadados nao existe no jar",
                        declared,
                    )
        for config_path in config_paths:
            try:
                raw = zf.read(config_path)
            except (zipfile.BadZipFile, OSError, RuntimeError, KeyError, NotImplementedError) as exc:
                warnings.add("MIXIN_UNPARSEABLE", f"nao foi possivel ler: {exc}", config_path)
                continue
            parsed = parse_mixin_config(config_path, raw, warnings)
            if parsed is not None:
                configs.append(parsed)
        mixin_report = build_mixin_report(configs, analysis.infos, warnings)

        # 5) Jars embutidos + hashes
        nested_jars = read_nested_jar_hashes(zf, [n["path"] for n in inventory.nested_jars], warnings)

        entry_count = len(names)

    # 6) Roteamento
    only_recipes = inventory.only_recipes_and_textures()
    decision = decide_route(
        class_count=len(inventory.class_paths),
        mixin_count=mixin_report["mixin_classes_found"] if mixin_report["mixin_classes_found"] else len(
            [c for c in configs if c.get("mixins") or c.get("client") or c.get("server")]
        ),
        injection_count=mixin_report["injection_count"],
        targets=mixin_report["targets"],
        native_count=len(inventory.native),
        redirects_rendering=analysis.client_render,
        uses_reflection_or_asm=analysis.uses_reflection_or_asm,
        only_recipes_and_textures=only_recipes,
        asset_count=inventory.asset_count(),
        nested_jar_count=len(nested_jars),
        invalid_class_count=len(analysis.invalid),
        networking=analysis.networking,
    )

    # Se a rota e assets_only mas ha mixins, os sinais se contradizem: revisao.
    # (Nunca deve ocorrer: mixin implica .class. Mantido como guarda explicita.)
    if decision["route"] == "assets_only" and decision["signals"]["mixin_count"]:
        warnings.add("ROUTE_INCONSISTENT", "rota assets_only com mixins detectados; revise")
        decision["route"] = "manual_review"
        decision["confidence"] = 0.3

    # 7) Montagem literal do contrato
    manifest: Dict[str, Any] = {
        "kind": "jar",
        "schema_version": SCHEMA_VERSION,
        "manifest_id": str(uuid.uuid4()),
        "generated_at": utc_now_rfc3339(),
        "producer": {"tool": TOOL_NAME, "version": TOOL_VERSION, "profile": profile},
        "source": {
            "file_name": jar_path.name,
            "sha256": file_sha256,
            "size_bytes": size_bytes,
            "entry_count": entry_count,
        },
        "mod": {
            "id": meta.id or "unknown",
            "loaders": meta.loaders or [{"loader": "unknown", "metadata_file": "unknown"}],
        },
        "target_decision": decision,
        "content": {
            "assets": {
                **{key: inventory.assets[key] for key in ("textures", "models", "sounds", "lang", "blockstates", "other")},
                "counts": {key: len(value) for key, value in inventory.assets.items()},
            },
            "data": {
                **{key: inventory.data[key] for key in ("recipes", "tags", "loot_tables", "advancements", "other")},
                "counts": {key: len(value) for key, value in inventory.data.items()},
            },
            "classes": {
                "total": len(inventory.class_paths),
                "packages": build_packages(analysis),
                "entry_points": list(meta.entry_classes),
            },
            "mixins": {
                "configs": mixin_report["configs"],
                "targets": mixin_report["targets"],
                "injection_count": mixin_report["injection_count"],
            },
            "native": {"libraries": inventory.native},
            "other": list(inventory.other),
        },
        "warnings": warnings.as_list(),
    }
    if nested_jars:
        manifest["mod"]["nested_jars"] = nested_jars

    # Campos opcionais do `mod` — so emitidos quando ha valor real declarado.
    # `version` e opcional no contrato: so entra se o jar realmente declarou uma.
    if meta.version:
        manifest["mod"]["version"] = meta.version
    if meta.name:
        manifest["mod"]["name"] = meta.name
    if meta.description:
        manifest["mod"]["description"] = meta.description
    if meta.authors:
        manifest["mod"]["authors"] = meta.authors
    if meta.license:
        manifest["mod"]["license"] = meta.license
    if meta.homepage:
        manifest["mod"]["homepage"] = meta.homepage
    if meta.minecraft_version_range:
        manifest["mod"]["minecraft_version_range"] = meta.minecraft_version_range
    manifest["mod"]["environment"] = meta.environment
    if meta.dependencies:
        manifest["mod"]["dependencies"] = meta.dependencies

    # Relatorio tecnico detalhado (fora do contrato) para o chamador que pedir.
    if report_sink is not None:
        report_sink.update(build_analysis_report(analysis))

    return manifest


def inspect_directory(input_dir: Path, out_path: Path, profile: str) -> Dict[str, Any]:
    """
    Inspeciona TODOS os `.jar` de um diretorio (modpack) e grava um manifest por jar.

    Convencao de saida (simples e previsivel):
      * se `--out` tem extensao `.json`, esse arquivo recebe o INDICE do modpack;
      * senao, `--out` e um diretorio e o indice vai para `<out>/index.json`;
      * os manifests individuais ficam sempre em `<out_dir>/jars/<nome>.jar.manifest.json`.

    O indice segue o contrato (`kind: "modpack_index"`): a secao `modpack` agrega
    `entries[]` com `manifest_id`, `sha256`, `local_path` (RELATIVO, nunca
    absoluto) e `route`. Jars ilegiveis nao entram em `entries` — sem sha256 e
    sem manifest nao ha o que referenciar; eles vao para o stderr e para o
    resumo no stdout, sem impedir a conclusao dos demais.
    """
    jars = sorted(p for p in input_dir.iterdir() if p.is_file() and p.suffix.lower() == ".jar")
    if out_path.suffix.lower() == ".json":
        out_dir = out_path.parent
        index_path: Optional[Path] = out_path
    else:
        out_dir = out_path
        index_path = out_dir / "index.json"
    jars_dir = out_dir / CHUNK_SUBDIR
    jars_dir.mkdir(parents=True, exist_ok=True)

    entries: List[Dict[str, Any]] = []
    failures: List[Dict[str, str]] = []
    for jar in jars:
        try:
            manifest = inspect_jar(jar, profile=profile)
        except (zipfile.BadZipFile, OSError) as exc:
            failures.append({"file_name": jar.name, "error": str(exc)})
            print(f"[ERRO] {jar.name}: {exc}", file=sys.stderr)
            continue
        manifest_path = jars_dir / f"{jar.name}.manifest.json"
        write_manifest(manifest, manifest_path, pretty=True)
        entries.append(
            {
                "manifest_id": manifest["manifest_id"],
                "sha256": manifest["source"]["sha256"],
                "local_path": f"{CHUNK_SUBDIR}/{manifest_path.name}",
                "route": manifest["target_decision"]["route"],
            }
        )

    index: Dict[str, Any] = {
        "kind": "modpack_index",
        "schema_version": SCHEMA_VERSION,
        "manifest_id": str(uuid.uuid4()),
        "generated_at": utc_now_rfc3339(),
        "producer": {"tool": TOOL_NAME, "version": TOOL_VERSION, "profile": profile},
        "modpack": {
            "name": input_dir.name,
            "jar_count": len(jars),
            "entries": entries,
        },
    }
    if index_path is not None:
        write_manifest(index, index_path, pretty=True)

    # Chaves com "_" sao apenas para o resumo da CLI; nunca sao gravadas no JSON.
    index["_index_path"] = str(index_path) if index_path else str(jars_dir)
    index["_failures"] = failures
    index["_inspected_count"] = len(entries)
    index["_jar_count"] = len(jars)
    return index


def write_manifest(manifest: Dict[str, Any], out_path: Path, pretty: bool = False) -> None:
    """Grava o manifest em UTF-8 sem BOM (indentado ou compacto)."""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    if pretty:
        text = json.dumps(manifest, ensure_ascii=False, indent=2)
    else:
        text = json.dumps(manifest, ensure_ascii=False, separators=(",", ":"))
    # encoding="utf-8" no Python NAO escreve BOM; explicitamos para clareza.
    with out_path.open("w", encoding="utf-8", newline="\n") as handle:
        handle.write(text)
        handle.write("\n")


# ---------------------------------------------------------------------------
# CLI / saida legivel para humanos (em portugues)
# ---------------------------------------------------------------------------

ROUTE_LABELS_PT = {
    "assets_only": "assets_only (somente recursos, empacotar direto)",
    "bridge": "bridge (precisa da ponte Java)",
    "rust_port": "rust_port (candidato a conversao Rust)",
    "manual_review": "manual_review (revisao manual)",
}


def format_manifest_summary(manifest: Dict[str, Any]) -> str:
    """Resumo curto e legivel por humanos de um manifest."""
    decision = manifest.get("target_decision", {})
    content = manifest.get("content", {})
    classes = content.get("classes", {})
    mixins = content.get("mixins", {})
    mod = manifest.get("mod", {})
    source = manifest.get("source", {})
    assets = content.get("assets", {})
    data = content.get("data", {})
    loaders = ", ".join(l.get("loader", "?") for l in mod.get("loaders", [])) or "?"

    lines = [
        f"Arquivo    : {source.get('file_name')} ({source.get('size_bytes', 0)} bytes)",
        f"Mod        : {mod.get('id')} v{mod.get('version', '(sem versao)')} [{loaders}]",
        f"Rota       : {ROUTE_LABELS_PT.get(decision.get('route'), decision.get('route'))}",
        f"Confianca  : {decision.get('confidence')}",
        f"Classes    : {classes.get('total', 0)} em {len(classes.get('packages', []))} pacote(s)",
        f"Mixins     : {mixins.get('injection_count', 0)} injecao(oes), "
        f"{len(mixins.get('configs', []))} config(s), {len(mixins.get('targets', []))} alvo(s)",
        f"Assets     : texturas={len(assets.get('textures', []))} modelos={len(assets.get('models', []))} "
        f"sons={len(assets.get('sounds', []))} lang={len(assets.get('lang', []))} "
        f"blockstates={len(assets.get('blockstates', []))}",
        f"Data       : receitas={len(data.get('recipes', []))} tags={len(data.get('tags', []))} "
        f"loot={len(data.get('loot_tables', []))} advancements={len(data.get('advancements', []))}",
        f"Nativas    : {len(content.get('native', {}).get('libraries', []))}",
    ]
    for reason in decision.get("reasons", []):
        lines.append(f"  - {reason}")
    warning_count = len(manifest.get("warnings", []))
    if warning_count:
        lines.append(f"Avisos     : {warning_count}")
        for warning in manifest["warnings"][:5]:
            lines.append(f"  ! [{warning.get('code')}] {warning.get('message')}")
        if warning_count > 5:
            lines.append(f"  ... e mais {warning_count - 5} aviso(s)")
    return "\n".join(lines)


def format_directory_summary(index: Dict[str, Any]) -> str:
    """Resumo do modo modpack (indice `kind: "modpack_index"`)."""
    modpack = index.get("modpack", {})
    entries = modpack.get("entries", [])
    failures = index.get("_failures", [])
    lines = [
        f"Modpack    : {modpack.get('name')}",
        f"Jars       : {index.get('_jar_count', modpack.get('jar_count', 0))} encontrado(s), "
        f"{index.get('_inspected_count', len(entries))} inspecionado(s), {len(failures)} falha(s)",
        f"Indice     : {index.get('_index_path', '')}",
    ]
    for entry in entries:
        lines.append(f"  - {entry.get('local_path')}: {entry.get('route')}")
    for failure in failures:
        lines.append(f"  ! {failure['file_name']}: {failure['error']}")
    return "\n".join(lines)


def build_arg_parser() -> argparse.ArgumentParser:
    """Monta o parser de argumentos da CLI (textos em portugues)."""
    parser = argparse.ArgumentParser(
        prog="horizons_inspector",
        description=(
            "Inspecao estatica de JARs de mods de Minecraft (sem Java, sem extrair "
            "arquivos) produzindo o manifest do contrato Horizons."
        ),
        epilog=(
            "Exemplos:\n"
            "  python horizons_inspector.py mod.jar --out mod.manifest.json --pretty\n"
            "  python horizons_inspector.py ./mods --out ./manifests --profile fast\n"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("target", help="caminho de um .jar ou de um diretorio com .jar (modpack)")
    parser.add_argument("--out", required=True, help="arquivo JSON de saida (ou diretorio, no modo modpack)")
    parser.add_argument("--pretty", action="store_true", help="indenta o JSON de saida")
    parser.add_argument(
        "--profile",
        choices=("fast", "full"),
        default="full",
        help="perfil de analise: fast (raso) ou full (padrao, le todo o bytecode)",
    )
    parser.add_argument(
        "--analysis-out",
        default=None,
        help=(
            "grava um relatorio tecnico detalhado (classes do Minecraft referenciadas, "
            "eventos, registries, mixins) em um arquivo SEPARADO — esse conteudo nao "
            "cabe no manifest por causa do contratado additionalProperties=false"
        ),
    )
    parser.add_argument("--quiet", action="store_true", help="nao imprime o resumo no stdout")
    parser.add_argument("--version", action="version", version=f"{TOOL_NAME} {TOOL_VERSION}")
    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    """
    Ponto de entrada da CLI.

    Codigos de saida:
      * 0 => inspecao concluida (avisos NAO geram codigo nao-zero);
      * 1 => falha real: arquivo/diretorio inexistente, nao-zip, I/O;
      * 2 => erro de uso dos argumentos (tratado pelo argparse).
    """
    parser = build_arg_parser()
    args = parser.parse_args(argv)
    target = Path(args.target)
    out_path = Path(args.out)

    if not target.exists():
        print(f"[ERRO] caminho inexistente: {target}", file=sys.stderr)
        return 1

    try:
        if target.is_dir():
            index = inspect_directory(target, out_path, args.profile)
            if not args.quiet:
                print(format_directory_summary(index))
                print()
                print(f"OK: indice gravado em {index['_index_path']}")
            return 0

        report: Dict[str, Any] = {}
        manifest = inspect_jar(target, profile=args.profile, report_sink=report)
        write_manifest(manifest, out_path, pretty=args.pretty)
        if args.analysis_out:
            # Relatorio tecnico fora do contrato (ver build_analysis_report).
            analysis_path = Path(args.analysis_out)
            report["file_name"] = target.name
            report["sha256"] = manifest["source"]["sha256"]
            write_manifest(report, analysis_path, pretty=True)
        if not args.quiet:
            print(format_manifest_summary(manifest))
            print()
            print(f"OK: manifest gravado em {out_path}")
            if args.analysis_out:
                print(f"OK: relatorio tecnico gravado em {args.analysis_out}")
        return 0
    except (zipfile.BadZipFile, OSError) as exc:
        # Falha real (arquivo ilegivel / nao e zip) => codigo nao-zero.
        print(f"[ERRO] nao foi possivel ler '{target}': {exc}", file=sys.stderr)
        return 1
    except Exception as exc:  # pragma: no cover - erro inesperado
        print(f"[ERRO] falha inesperada ao inspecionar '{target}': {exc}", file=sys.stderr)
        if os.environ.get("HORIZONS_DEBUG"):
            traceback.print_exc()
        return 1


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
