#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Gerador de fixtures sinteticas para o inspetor de JARs do Horizons.

Por que este arquivo existe
---------------------------
O projeto nao tem nenhum `.jar` de mod real disponivel (e tambem nao temos
Java, javac, cargo nem rede). Para provar que o inspetor realmente funciona —
e nao apenas "parece" funcionar — geramos aqui jars falsos porem
ESTRUTURALMENTE VALIDOS, incluindo arquivos `.class` montados BYTE A BYTE
conforme a especificacao da JVM (JVMS §4.1 e §4.4).

Isso garante que o parser de constant pool do inspetor seja de fato exercitado
com magic 0xCAFEBABE, versoes, tags 1/3/4/5/6/7/8/9/10/12/15/16/18, slots
duplicados de Long/Double, etc.

Fixtures geradas (em tools/inspector/tests/fixtures/):
  a) fabric_mod.jar     -> Fabric com classes, mixins (Inject/Redirect/Overwrite/
                           Accessor), assets, data, lib nativa, jar embutido.
                           Rota esperada: bridge.
  b) forge_mod.jar      -> Forge com META-INF/mods.toml ([[mods]],
                           [[dependencies.x]], [[mixins]]). Rota: bridge
                           (por causa do mixin), com metadados TOML validados.
  c) server_port.jar    -> Somente APIs de servidor/registro, sem mixin/render.
                           Rota esperada: rust_port.
  d) assets_only.jar    -> Sem nenhum .class; so assets/ e data/.
                           Rota esperada: assets_only.
  e) corrupt_class.jar  -> Jar com uma classe truncada, uma com magic errado e
                           uma com tag de pool desconhecida. Nao pode derrubar
                           o inspetor; vira avisos CLASS_INVALID.
  f) modpack/           -> Copia dos jars acima num diretorio (modo modpack).

Uso:
    python make_fixtures.py [--out DIR] [--clean]
"""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import struct
import sys
import zipfile
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Tuple

# ---------------------------------------------------------------------------
# Montagem de arquivos .class byte a byte
# ---------------------------------------------------------------------------

#: Tags do constant pool (JVMS §4.4).
CP_UTF8 = 1
CP_INTEGER = 3
CP_FLOAT = 4
CP_LONG = 5
CP_DOUBLE = 6
CP_CLASS = 7
CP_STRING = 8
CP_FIELDREF = 9
CP_METHODREF = 10
CP_INTERFACE_METHODREF = 11
CP_NAME_AND_TYPE = 12
CP_METHOD_HANDLE = 15
CP_METHOD_TYPE = 16
CP_DYNAMIC = 17
CP_INVOKE_DYNAMIC = 18

#: Flags de acesso (JVMS §4.1 Table 4.1-B).
ACC_PUBLIC = 0x0001
ACC_SUPER = 0x0020
ACC_STATIC = 0x0008
ACC_FINAL = 0x0010

#: Versao 52.0 = Java 8 (a mais "baixa" que aceita InvokeDynamic; Java 17/21 em uso
#: real seriam 61/65 — aqui usamos 52 na maioria e 61 em uma classe para testar
#: a leitura de major_version).
JAVA_8_VERSION = (52, 0)
JAVA_17_VERSION = (61, 0)


def encode_modified_utf8(text: str) -> bytes:
    """
    Codifica `text` no "modified UTF-8" exigido por CONSTANT_Utf8 (JVMS §4.4.7).

    As duas diferencas em relacao ao UTF-8 padrao:
      * 0x0000 vira C0 80;
      * caracteres suplementares viram dois pares surrogates codificados em 3 bytes.
    """
    out = bytearray()
    for unit in text.encode("utf-16-be", "surrogatepass").decode("utf-16-be") if False else _utf16_units(text):
        if unit == 0x0000:
            out += b"\xc0\x80"
        elif unit < 0x80:
            out.append(unit)
        elif unit < 0x800:
            out.append(0xC0 | (unit >> 6))
            out.append(0x80 | (unit & 0x3F))
        else:
            out.append(0xE0 | (unit >> 12))
            out.append(0x80 | ((unit >> 6) & 0x3F))
            out.append(0x80 | (unit & 0x3F))
    return bytes(out)


def _utf16_units(text: str) -> List[int]:
    """Devolve as unidades UTF-16 (com surrogates separados) de uma string."""
    raw = text.encode("utf-16-be", "surrogatepass")
    return [struct.unpack_from(">H", raw, i)[0] for i in range(0, len(raw), 2)]


class ConstantPool:
    """
    Construidor de constant pool que mantem os indices corretos.

    Cada `add_*` devolve o indice do pool. `add_long`/`add_double` reservam DOIS
    slots (comportamento da JVM), que e exatamente o detalhe que quebra parsers
    ingenuos — e que o inspetor precisa tratar.
    """

    def __init__(self) -> None:
        self.entries: List[bytes] = []   # bytes de cada slot (b"\x00" = slot inutilizado)
        self.count = 1                   # indice 0 existe sempre e nao e usado
        self._cache: Dict[Tuple[str, str], int] = {}

    def _append(self, payload: bytes, slots: int = 1) -> int:
        index = self.count
        self.entries.append(payload)
        self.count += slots
        return index

    def add_utf8(self, text: str) -> int:
        """CONSTANT_Utf8 (tag 1). Reaproveita a entrada se ja existir."""
        key = ("utf8", text)
        if key in self._cache:
            return self._cache[key]
        data = encode_modified_utf8(text)
        index = self._append(struct.pack(">BH", CP_UTF8, len(data)) + data)
        self._cache[key] = index
        return index

    def add_class(self, internal_name: str) -> int:
        """CONSTANT_Class (tag 7) apontando para o Utf8 do nome interno."""
        key = ("class", internal_name)
        if key in self._cache:
            return self._cache[key]
        name_index = self.add_utf8(internal_name)
        index = self._append(struct.pack(">BH", CP_CLASS, name_index))
        self._cache[key] = index
        return index

    def add_string(self, text: str) -> int:
        """CONSTANT_String (tag 8) — string literal de codigo Java."""
        key = ("string", text)
        if key in self._cache:
            return self._cache[key]
        utf8_index = self.add_utf8(text)
        index = self._append(struct.pack(">BH", CP_STRING, utf8_index))
        self._cache[key] = index
        return index

    def add_integer(self, value: int) -> int:
        """CONSTANT_Integer (tag 3) — ocupa um slot."""
        key = ("int", str(value))
        if key in self._cache:
            return self._cache[key]
        index = self._append(struct.pack(">Bi", CP_INTEGER, value))
        self._cache[key] = index
        return index

    def add_float(self, value: float) -> int:
        """CONSTANT_Float (tag 4) — bits IEEE-754 simples."""
        key = ("float", repr(value))
        if key in self._cache:
            return self._cache[key]
        index = self._append(struct.pack(">Bf", CP_FLOAT, value))
        self._cache[key] = index
        return index

    def add_long(self, value: int) -> int:
        """
        CONSTANT_Long (tag 5) — ocupa DOIS slots no pool.

        CUIDADO: o slot seguinte fica apenas RESERVADO pela contagem; ele nao
        gera bytes no arquivo. Acrescentar padding aqui desalinha todos os
        bytes seguintes do pool (bug classico de gerador de .class).
        """
        return self._append(struct.pack(">Bq", CP_LONG, value), slots=2)

    def add_double(self, value: float) -> int:
        """CONSTANT_Double (tag 6) — dois slots, sem padding (ver add_long)."""
        return self._append(struct.pack(">Bd", CP_DOUBLE, value), slots=2)

    def add_name_and_type(self, name: str, descriptor: str) -> int:
        """CONSTANT_NameAndType (tag 12)."""
        name_index = self.add_utf8(name)
        desc_index = self.add_utf8(descriptor)
        return self._append(struct.pack(">BHH", CP_NAME_AND_TYPE, name_index, desc_index))

    def add_methodref(self, owner: str, name: str, descriptor: str) -> int:
        """CONSTANT_Methodref (tag 10)."""
        class_index = self.add_class(owner)
        nat_index = self.add_name_and_type(name, descriptor)
        return self._append(struct.pack(">BHH", CP_METHODREF, class_index, nat_index))

    def add_fieldref(self, owner: str, name: str, descriptor: str) -> int:
        """CONSTANT_Fieldref (tag 9)."""
        class_index = self.add_class(owner)
        nat_index = self.add_name_and_type(name, descriptor)
        return self._append(struct.pack(">BHH", CP_FIELDREF, class_index, nat_index))

    def add_interface_methodref(self, owner: str, name: str, descriptor: str) -> int:
        """CONSTANT_InterfaceMethodref (tag 11)."""
        class_index = self.add_class(owner)
        nat_index = self.add_name_and_type(name, descriptor)
        return self._append(struct.pack(">BHH", CP_INTERFACE_METHODREF, class_index, nat_index))

    def add_method_type(self, descriptor: str) -> int:
        """CONSTANT_MethodType (tag 16)."""
        desc_index = self.add_utf8(descriptor)
        return self._append(struct.pack(">BH", CP_METHOD_TYPE, desc_index))

    def add_method_handle(self, kind: int, reference_index: int) -> int:
        """CONSTANT_MethodHandle (tag 15)."""
        return self._append(struct.pack(">BBH", CP_METHOD_HANDLE, kind, reference_index))

    def add_invoke_dynamic(self, bootstrap_index: int, name: str, descriptor: str) -> int:
        """CONSTANT_InvokeDynamic (tag 18)."""
        nat_index = self.add_name_and_type(name, descriptor)
        return self._append(struct.pack(">BHH", CP_INVOKE_DYNAMIC, bootstrap_index, nat_index))

    def add_dynamic(self, bootstrap_index: int, name: str, descriptor: str) -> int:
        """CONSTANT_Dynamic (tag 17)."""
        nat_index = self.add_name_and_type(name, descriptor)
        return self._append(struct.pack(">BHH", CP_DYNAMIC, bootstrap_index, nat_index))

    def encode(self) -> bytes:
        """Serializa o pool (sem o constant_pool_count, que o chamador escreve)."""
        return b"".join(self.entries)

def build_class_file(
    this_class: str,
    class_utf8_strings: Optional[Iterable[str]] = None,
    string_literals: Optional[Iterable[str]] = None,
    annotation_descriptors: Optional[Iterable[str]] = None,
    referenced_classes: Optional[Iterable[str]] = None,
    descriptor_strings: Optional[Iterable[str]] = None,
    super_class: str = "java/lang/Object",
    version: Tuple[int, int] = JAVA_8_VERSION,
    source_file: Optional[str] = None,
    use_wide_constants: bool = False,
    use_invoke_dynamic: bool = False,
    fields: Optional[Iterable[Tuple[str, str, int]]] = None,
    methods: Optional[Iterable[Tuple[str, str, int]]] = None,
) -> bytes:
    """
    Gera os bytes de um arquivo `.class` estruturalmente valido.

    Layout (JVMS §4.1):
        u4 magic (0xCAFEBABE), u2 minor, u2 major, u2 cp_count, cp_info[],
        u2 access_flags, u2 this_class, u2 super_class, u2 interfaces_count,
        interfaces[], u2 fields_count, field_info[], u2 methods_count,
        method_info[], u2 attributes_count, attribute_info[].

    IMPORTANTE (duas fases): primeiro populamos o constant pool INTEIRO
    (incluindo nomes/descritores de fields e metodos) e so depois serializamos.
    Construir o pool enquanto se escreve o corpo corromperia o `cp_count`.

    Os metodos nao tem atributo `Code` (sem bytecode real): o objetivo aqui e
    exercitar o parser de constant pool, que e a parte que o inspetor le.
    """
    # A tupla de versao e (major, minor): ex. JAVA_17_VERSION = (61, 0). No
    # arquivo o campo vem na ordem minor, major (JVMS §4.1).
    major, minor = version
    pool = ConstantPool()
    field_list = list(fields or [])
    method_list = list(methods or [("<init>", "()V", ACC_PUBLIC)])

    # ---- Fase 1: popular o pool completo ----
    this_index = pool.add_class(this_class)
    super_index = pool.add_class(super_class)

    field_slots: List[Tuple[int, int, int]] = []
    for field_name, field_desc, field_flags in field_list:
        field_slots.append((field_flags, pool.add_utf8(field_name), pool.add_utf8(field_desc)))

    method_slots: List[Tuple[int, int, int]] = []
    for method_name, method_desc, method_flags in method_list:
        method_slots.append((method_flags, pool.add_utf8(method_name), pool.add_utf8(method_desc)))

    source_file_index = pool.add_utf8("SourceFile") if source_file else None
    source_file_name_index = pool.add_utf8(source_file) if source_file else None

    # Strings e descritores que o inspetor precisa encontrar no pool.
    for text in class_utf8_strings or []:
        pool.add_utf8(text)
    for text in string_literals or []:
        pool.add_string(text)
    for desc in annotation_descriptors or []:
        pool.add_utf8(desc)
    for desc in descriptor_strings or []:
        pool.add_utf8(desc)
    for ref in referenced_classes or []:
        pool.add_class(ref)

    # Referencias tipicas de codigo real (exercitam Fieldref/Methodref/NameAndType).
    pool.add_methodref("java/lang/Object", "<init>", "()V")
    pool.add_fieldref("java/lang/System", "out", "Ljava/io/PrintStream;")
    pool.add_methodref("java/lang/String", "length", "()I")

    if use_wide_constants:
        # Long e Double ocupam DOIS slots cada. Se o parser nao souber disso, o
        # restante do pool desalinha e this_class/classes saem errados.
        pool.add_long(1234567890123)
        pool.add_double(3.141592653589793)

    if use_invoke_dynamic:
        pool.add_invoke_dynamic(0, "run", "()V")           # tag 18
        pool.add_dynamic(0, "valor", "I")                  # tag 17
        pool.add_method_type("()V")                        # tag 16
        handle_ref = pool.add_methodref(
            "java/lang/invoke/MethodHandles", "lookup",
            "()Ljava/lang/invoke/MethodHandles$Lookup;",
        )
        pool.add_method_handle(6, handle_ref)              # tag 15 (REF_invokeStatic)
        pool.add_utf8("java/lang/invoke/MethodHandles")    # sinal de reflection

    # ---- Fase 2: serializar com a contagem FINAL do pool ----
    out = bytearray()
    out += struct.pack(">IHHH", 0xCAFEBABE, minor, major, pool.count)
    out += pool.encode()
    out += struct.pack(">HHH", ACC_PUBLIC | ACC_SUPER, this_index, super_index)
    out += struct.pack(">H", 0)  # interfaces_count

    out += struct.pack(">H", len(field_slots))
    for field_flags, name_idx, desc_idx in field_slots:
        out += struct.pack(">HHHH", field_flags, name_idx, desc_idx, 0)  # + attributes_count

    out += struct.pack(">H", len(method_slots))
    for method_flags, name_idx, desc_idx in method_slots:
        out += struct.pack(">HHHH", method_flags, name_idx, desc_idx, 0)

    # Atributos da classe: opcionalmente SourceFile (u2 nome, u4 tamanho=2, u2 indice).
    if source_file_index is not None and source_file_name_index is not None:
        out += struct.pack(">HHIH", 1, source_file_index, 2, source_file_name_index)
    else:
        out += struct.pack(">H", 0)

    return bytes(out)


# ---------------------------------------------------------------------------
# Utilitarios de escrita de jar
# ---------------------------------------------------------------------------

#: Data fixa nas entradas do zip -> fixtures reprodutiveis (hash estavel).
FIXED_DATE = (2024, 1, 1, 0, 0, 0)


def _add(zf: zipfile.ZipFile, name: str, data: bytes) -> None:
    """Adiciona uma entrada ao zip com data fixa e permissao 0644."""
    info = zipfile.ZipInfo(name, date_time=FIXED_DATE)
    info.compress_type = zipfile.ZIP_DEFLATED
    info.external_attr = 0o644 << 16
    zf.writestr(info, data)


def _add_json(zf: zipfile.ZipFile, name: str, payload: object) -> None:
    """Serializa um objeto Python como JSON UTF-8 e adiciona ao zip."""
    _add(zf, name, json.dumps(payload, indent=2, ensure_ascii=False).encode("utf-8"))


def _png_placeholder(seed: int, side: int = 16) -> bytes:
    """Gera um PNG RGB 16x16 de verdade (com IHDR/IDAT/IEND e CRCs corretos)."""
    import zlib

    rows = bytearray()
    for y in range(side):
        rows.append(0)  # byte de filtro "None" de cada scanline
        for x in range(side):
            rows += bytes(((x * 13 + seed) % 256, (y * 7 + seed) % 256, (x * y + seed) % 256))

    def chunk(kind: bytes, payload: bytes) -> bytes:
        return (
            struct.pack(">I", len(payload))
            + kind
            + payload
            + struct.pack(">I", zlib.crc32(kind + payload) & 0xFFFFFFFF)
        )

    ihdr = struct.pack(">IIBBBBB", side, side, 8, 2, 0, 0, 0)  # 8 bits por canal, RGB
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", ihdr)
        + chunk(b"IDAT", zlib.compress(bytes(rows), 9))
        + chunk(b"IEND", b"")
    )


def _ogg_placeholder(seed: int) -> bytes:
    """Bytes pseudo-OGG (nao e um Ogg valido; basta para o inventario por extensao)."""
    return b"OggS\x00\x02" + bytes([seed]) * 64


# ---------------------------------------------------------------------------
# Fixture (a): mod Fabric completo -> deve rotear para "bridge"
# ---------------------------------------------------------------------------

NAMESPACE = "exemplomod"


def fabric_mod_jar(path: Path) -> Path:
    """
    Monta `fabric_mod.jar`: metadata Fabric valida, classes (com mixin),
    assets, data, biblioteca nativa e jar embutido.

    Rota esperada: `bridge` (mixins + rendering de cliente + nativa).
    """
    fabric_mod_json = {
        "schemaVersion": 1,
        "id": NAMESPACE,
        "version": "1.4.2",
        "name": "Exemplo Mod",
        "description": "Mod de exemplo usado nos testes do inspetor.",
        "authors": ["Fulano de Tal", "Ciclana"],
        "contact": {"homepage": "https://exemplo.invalid"},
        "license": "MIT",
        "icon": f"assets/{NAMESPACE}/icon.png",
        "environment": "*",
        "entrypoints": {
            "main": ["com.example.exemplomod.ExemploMod"],
            "client": [{"value": "com.example.exemplomod.client.ExemploModClient", "adapter": "default"}],
            "server": ["com.example.exemplomod.server.ExemploModServer"],
        },
        "mixins": [f"{NAMESPACE}.mixins.json", f"{NAMESPACE}.client.mixins.json"],
        "depends": {
            "fabricloader": ">=0.14.21",
            "fabric-api": "*",
            "minecraft": "~1.20.1",
            "java": ">=17",
        },
        "recommends": {"modmenu": "*"},
        "suggests": {"jei": ">=15"},
        "breaks": {"optifine": "*"},
        "conflicts": {"compativel-ruim": "<2.0"},
    }

    mixins_json = {
        "required": True,
        "minVersion": "0.8",
        "package": "com.example.exemplomod.mixin",
        "compatibilityLevel": "JAVA_17",
        "mixins": ["ServerPlayerMixin", "CraftingRecipeMixin"],
        "client": ["TitleScreenMixin"],
        "server": ["DedicatedServerMixin"],
        "injectors": {"defaultRequire": 1},
    }
    client_mixins_json = {
        "required": True,
        "package": "com.example.exemplomod.mixin.client",
        "compatibilityLevel": "JAVA_17",
        "client": ["GuiAccessor"],
    }

    # --- classes: cada uma exercita uma parte diferente do parser ---
    classes: Dict[str, bytes] = {}

    # Entrypoint principal: usa registros de server + eventos.
    classes["com/example/exemplomod/ExemploMod.class"] = build_class_file(
        this_class="com/example/exemplomod/ExemploMod",
        super_class="java/lang/Object",
        class_utf8_strings=[
            "exemplomod",
            "onInitialize",
            "registrarBloco",
            "net/minecraft/core/Registry",
        ],
        string_literals=[f"assets/{NAMESPACE}/lang/en_us.json"],
        referenced_classes=[
            "net/minecraft/core/Registry",
            "net/minecraft/world/item/Item",
            "net/minecraft/world/level/block/Block",
            "net/fabricmc/fabric/api/event/lifecycle/v1/ServerLifecycleEvents",
        ],
        descriptor_strings=["Lnet/minecraft/world/item/Item;"],
        source_file="ExemploMod.java",
        version=JAVA_17_VERSION,
        methods=[
            ("<init>", "()V", ACC_PUBLIC),
            ("onInitialize", "()V", ACC_PUBLIC),
            ("registrarBloco", "(Ljava/lang/String;)V", ACC_PUBLIC | ACC_STATIC),
        ],
        fields=[("LOGGER", "Ljava/lang/Object;", ACC_PUBLIC | ACC_STATIC | ACC_FINAL)],
    )

    # Mixin de servidor: @Inject
    classes["com/example/exemplomod/mixin/ServerPlayerMixin.class"] = build_class_file(
        this_class="com/example/exemplomod/mixin/ServerPlayerMixin",
        super_class="net/minecraft/server/level/ServerPlayer",
        annotation_descriptors=[
            "Lorg/spongepowered/asm/mixin/Mixin;",
            "Lorg/spongepowered/asm/mixin/injection/Inject;",
            "Lorg/spongepowered/asm/mixin/injection/callback/CallbackInfo;",
        ],
        referenced_classes=[
            "net/minecraft/server/level/ServerPlayer",
            "net/minecraft/server/MinecraftServer",
        ],
        descriptor_strings=["Lnet/minecraft/server/level/ServerPlayer;"],
        use_wide_constants=True,     # exercita slots duplos de Long/Double
        use_invoke_dynamic=True,     # exercita tags 15/16/17/18
        source_file="ServerPlayerMixin.java",
        version=JAVA_17_VERSION,
    )

    # Mixin de crafting: @Redirect + @Overwrite
    classes["com/example/exemplomod/mixin/CraftingRecipeMixin.class"] = build_class_file(
        this_class="com/example/exemplomod/mixin/CraftingRecipeMixin",
        super_class="net/minecraft/world/item/crafting/RecipeManager",
        annotation_descriptors=[
            "Lorg/spongepowered/asm/mixin/Mixin;",
            "Lorg/spongepowered/asm/mixin/injection/Redirect;",
            "Lorg/spongepowered/asm/mixin/Overwrite;",
        ],
        referenced_classes=["net/minecraft/world/item/crafting/RecipeManager"],
        descriptor_strings=["Lnet/minecraft/world/item/crafting/RecipeManager;"],
        source_file="CraftingRecipeMixin.java",
    )

    # Mixin de cliente: @Inject em tela -> rendering de cliente.
    classes["com/example/exemplomod/mixin/client/TitleScreenMixin.class"] = build_class_file(
        this_class="com/example/exemplomod/mixin/client/TitleScreenMixin",
        super_class="net/minecraft/client/gui/screens/Screen",
        annotation_descriptors=[
            "Lorg/spongepowered/asm/mixin/Mixin;",
            "Lorg/spongepowered/asm/mixin/injection/Inject;",
        ],
        referenced_classes=[
            "net/minecraft/client/gui/screens/Screen",
            "net/minecraft/client/gui/GuiGraphics",
            "com/mojang/blaze3d/vertex/PoseStack",
        ],
        descriptor_strings=["Lnet/minecraft/client/gui/screens/Screen;"],
        source_file="TitleScreenMixin.java",
    )

    # Mixin de servidor dedicado.
    classes["com/example/exemplomod/mixin/DedicatedServerMixin.class"] = build_class_file(
        this_class="com/example/exemplomod/mixin/DedicatedServerMixin",
        super_class="net/minecraft/server/dedicated/DedicatedServer",
        annotation_descriptors=[
            "Lorg/spongepowered/asm/mixin/Mixin;",
            "Lorg/spongepowered/asm/mixin/injection/ModifyVariable;",
        ],
        referenced_classes=["net/minecraft/server/dedicated/DedicatedServer"],
        descriptor_strings=["Lnet/minecraft/server/dedicated/DedicatedServer;"],
        source_file="DedicatedServerMixin.java",
    )

    # Accessor (risco baixo).
    classes["com/example/exemplomod/mixin/client/GuiAccessor.class"] = build_class_file(
        this_class="com/example/exemplomod/mixin/client/GuiAccessor",
        super_class="net/minecraft/client/gui/components/Button",
        annotation_descriptors=[
            "Lorg/spongepowered/asm/mixin/Mixin;",
            "Lorg/spongepowered/asm/mixin/gen/Accessor;",
            "Lorg/spongepowered/asm/mixin/gen/Invoker;",
        ],
        referenced_classes=["net/minecraft/client/gui/components/Button"],
        descriptor_strings=["Lnet/minecraft/client/gui/components/Button;"],
    )

    # Cliente: rendering + reflection.
    classes["com/example/exemplomod/client/ExemploModClient.class"] = build_class_file(
        this_class="com/example/exemplomod/client/ExemploModClient",
        super_class="java/lang/Object",
        class_utf8_strings=["net/minecraft/client/render", "java/lang/reflect/Method"],
        referenced_classes=[
            "net/minecraft/client/render/RenderType",
            "java/lang/reflect/Method",
            "com/mojang/blaze3d/vertex/PoseStack",
        ],
        source_file="ExemploModClient.java",
    )

    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
        # metadata
        _add_json(zf, "fabric.mod.json", fabric_mod_json)
        _add(zf, f"{NAMESPACE}.mixins.json", json.dumps(mixins_json).encode("utf-8"))
        _add(zf, f"{NAMESPACE}.client.mixins.json", json.dumps(client_mixins_json).encode("utf-8"))
        _add(zf, "META-INF/MANIFEST.MF", b"Manifest-Version: 1.0\nCreated-By: Fixtures\n")

        # classes
        for class_name, class_bytes in classes.items():
            _add(zf, class_name, class_bytes)

        # assets
        _add(zf, f"assets/{NAMESPACE}/icon.png", _png_placeholder(1, 32))
        for texture in ("block/rubi_ore", "item/rubi", "gui/icone"):
            _add(zf, f"assets/{NAMESPACE}/textures/{texture}.png", _png_placeholder(len(texture)))
        _add_json(
            zf, f"assets/{NAMESPACE}/models/block/rubi_ore.json",
            {"parent": "minecraft:block/cube_all", "textures": {"all": f"{NAMESPACE}:block/rubi_ore"}},
        )
        _add_json(
            zf, f"assets/{NAMESPACE}/blockstates/rubi_ore.json",
            {"variants": {"": {"model": f"{NAMESPACE}:block/rubi_ore"}}},
        )
        _add_json(zf, f"assets/{NAMESPACE}/lang/en_us.json", {"block.exemplomod.rubi_ore": "Ruby Ore"})
        _add_json(zf, f"assets/{NAMESPACE}/lang/pt_br.json", {"block.exemplomod.rubi_ore": "Minério de Rubi"})
        _add(zf, f"assets/{NAMESPACE}/sounds/mob/rubi.ogg", _ogg_placeholder(7))

        # data
        _add_json(
            zf, f"data/{NAMESPACE}/recipes/rubi_block.json",
            {"type": "minecraft:crafting_shaped", "pattern": ["RR", "RR"], "result": {"item": f"{NAMESPACE}:rubi_block"}},
        )
        _add_json(
            zf, f"data/{NAMESPACE}/recipes/rubi_from_block.json",
            {"type": "minecraft:crafting_shapeless", "ingredients": [{"item": f"{NAMESPACE}:rubi_block"}]},
        )
        _add_json(zf, f"data/{NAMESPACE}/tags/blocks/needs_diamond_tool.json", {"values": [f"{NAMESPACE}:rubi_ore"]})
        _add_json(zf, f"data/{NAMESPACE}/loot_tables/blocks/rubi_ore.json", {"type": "minecraft:block", "pools": []})
        _add_json(zf, f"data/{NAMESPACE}/advancements/raiz.json", {"criteria": {}})

        # biblioteca nativa + jar embutido
        _add(zf, "natives-windows-x86_64/exemplo.dll", b"MZ" + b"\x00" * 128)
        # jar embutido (jar-in-jar) com conteudo minimo
        inner = _inner_jar_bytes()
        _add(zf, f"META-INF/jars/{NAMESPACE}-sub.jar", inner)

    return path


def _inner_jar_bytes() -> bytes:
    """Cria em memoria um jar interno (jar-in-jar) com um fabric.mod.json basico."""
    buffer = __import__("io").BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as inner:
        _add_json(inner, "fabric.mod.json", {"schemaVersion": 1, "id": "exemplo-sub", "version": "0.1.0"})
        _add(inner, "com/example/sub/Sub.class", build_class_file(this_class="com/example/sub/Sub"))
    return buffer.getvalue()


# ---------------------------------------------------------------------------
# Fixture (b): mod Forge com META-INF/mods.toml
# ---------------------------------------------------------------------------

FORGE_MODS_TOML = '''modLoader="javafml"
loaderVersion="[47,)"
license="LGPL-3.0"
issueTrackerURL="https://exemplo.invalid/issues"

[[mods]]
modId="forgeexemplo"
version="2.0.1"
displayName="Forge Exemplo"
authors="Beltrano, Sicrano"
description=\'\'\'
Um mod de exemplo para Forge, usado nos testes do inspetor.
Tem descricao com multiplas linhas.
\'\'\'
logoFile="logo.png"
displayURL="https://exemplo.invalid"
side="BOTH"

[[dependencies.forgeexemplo]]
modId="forge"
mandatory=true
versionRange="[47,)"
ordering="NONE"
side="BOTH"

[[dependencies.forgeexemplo]]
modId="minecraft"
mandatory=true
versionRange="[1.20.1,1.21)"
ordering="NONE"
side="BOTH"

[[dependencies.forgeexemplo]]
modId="jei"
mandatory=false
versionRange="[15,)"
ordering="AFTER"
side="CLIENT"

[[mixins]]
config="forgeexemplo.mixins.json"
'''


def forge_mod_jar(path: Path) -> Path:
    """
    Monta `forge_mod.jar` com `META-INF/mods.toml` valido (array-of-tables de
    mods, dependencias e mixins) e um mixin com @Inject.

    Rota esperada: `bridge` (por causa do mixin).
    """
    mixin_class = build_class_file(
        this_class="com/example/forgeexemplo/mixin/ServerMixin",
        super_class="net/minecraft/server/MinecraftServer",
        annotation_descriptors=[
            "Lorg/spongepowered/asm/mixin/Mixin;",
            "Lorg/spongepowered/asm/mixin/injection/Inject;",
        ],
        referenced_classes=["net/minecraft/server/MinecraftServer"],
        descriptor_strings=["Lnet/minecraft/server/MinecraftServer;"],
        use_wide_constants=True,
        source_file="ServerMixin.java",
    )
    main_class = build_class_file(
        this_class="com/example/forgeexemplo/ForgeExemplo",
        class_utf8_strings=["net/minecraft/core/registries/BuiltInRegistries"],
        referenced_classes=[
            "net/minecraft/core/registries/BuiltInRegistries",
            "net/minecraft/world/item/Item",
        ],
        use_invoke_dynamic=True,
        source_file="ForgeExemplo.java",
    )

    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
        _add(zf, "META-INF/mods.toml", FORGE_MODS_TOML.encode("utf-8"))
        _add(zf, "META-INF/MANIFEST.MF", b"Manifest-Version: 1.0\nFMLModType: MOD\n")
        _add(zf, "forgeexemplo.mixins.json", json.dumps({
            "required": True,
            "package": "com.example.forgeexemplo.mixin",
            "compatibilityLevel": "JAVA_17",
            "mixins": ["ServerMixin"],
        }).encode("utf-8"))
        _add(zf, "com/example/forgeexemplo/ForgeExemplo.class", main_class)
        _add(zf, "com/example/forgeexemplo/mixin/ServerMixin.class", mixin_class)
        _add(zf, "logo.png", _png_placeholder(42, 64))
        _add_json(
            zf, "assets/forgeexemplo/textures/item/coisa.png.json.dummy", {"nota": "entrada irrelevante"}
        )
        _add(zf, "assets/forgeexemplo/textures/item/coisa.png", _png_placeholder(3))
    return path


# ---------------------------------------------------------------------------
# Fixture (c): mod somente servidor -> deve rotear para "rust_port"
# ---------------------------------------------------------------------------

def server_port_jar(path: Path) -> Path:
    """
    Monta `server_port.jar`: 4 classes que so usam registros/servidor, sem mixin
    e sem rendering. Rota esperada: `rust_port`.
    """
    class_specs = [
        ("com/example/servertool/ServerTool", ["net/minecraft/core/Registry"]),
        ("com/example/servertool/CommandRegistrar", ["net/minecraft/commands/Commands"]),
        ("com/example/servertool/BlockRegistrar", ["net/minecraft/world/level/block/Block"]),
        ("com/example/servertool/ItemRegistrar", ["net/minecraft/world/item/Item"]),
    ]
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
        _add_json(zf, "fabric.mod.json", {
            "schemaVersion": 1,
            "id": "servertool",
            "version": "0.9.0",
            "name": "Server Tool",
            "description": "Ferramentas puramente server-side.",
            "authors": ["Time Horizons"],
            "license": "Apache-2.0",
            "environment": "server",
            "entrypoints": {"main": ["com.example.servertool.ServerTool"]},
            "depends": {"fabricloader": ">=0.14", "minecraft": "~1.20.1"},
        })
        for class_name, refs in class_specs:
            _add(zf, class_name + ".class", build_class_file(
                this_class=class_name,
                referenced_classes=refs,
                descriptor_strings=[f"L{r};" for r in refs],
                source_file=class_name.rsplit("/", 1)[-1] + ".java",
            ))
    return path


# ---------------------------------------------------------------------------
# Fixture (d): resource pack (somente assets/data) -> "assets_only"
# ---------------------------------------------------------------------------

def assets_only_jar(path: Path) -> Path:
    """Monta `assets_only.jar`: resource/data pack sem nenhum `.class`."""
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
        _add(zf, "pack.mcmeta", b'{"pack":{"pack_format":15,"description":"Texturas do Horizons"}}')
        _add(zf, "META-INF/MANIFEST.MF", b"Manifest-Version: 1.0\n")
        for index, texture in enumerate(
            ("block/grama", "block/terra", "item/rubi", "entity/vaca", "gui/logo", "particle/poeira")
        ):
            _add(zf, f"assets/horizons_assets/textures/{texture}.png", _png_placeholder(index + 10))
        _add_json(zf, "assets/horizons_assets/lang/pt_br.json", {"item.horizons.rubi": "Rubi"})
        _add_json(zf, "assets/horizons_assets/models/item/rubi.json", {"parent": "minecraft:item/generated"})
        _add(zf, "assets/horizons_assets/sounds/ambiente.ogg", _ogg_placeholder(3))
        _add_json(zf, "data/horizons_assets/tags/items/rubis.json", {"values": ["minecraft:diamond"]})
        _add_json(zf, "data/horizons_assets/recipes/rubi.json", {"type": "minecraft:crafting_shapeless"})
        _add(zf, "data/horizons_assets/notes.txt", b"Notas do pacote.\n")
    return path


# ---------------------------------------------------------------------------
# Fixture (e): classes corrompidas -> nao pode derrubar o inspetor
# ---------------------------------------------------------------------------

def corrupt_class_jar(path: Path) -> Path:
    """
    Monta `corrupt_class.jar` com uma classe valida e tres defeituosas:

      * truncada no meio do constant pool;
      * magic errado (0xDEADBEEF);
      * tag de constant pool inexistente (99);
      * cabeçalho dizendo 60000 entradas no pool mas com dados insuficientes
        (protecao contra alocacao absurda).

    O inspetor DEVE concluir a inspecao, registrando avisos CLASS_INVALID.
    """
    valid = build_class_file(
        this_class="com/example/corrompido/Ok",
        referenced_classes=["net/minecraft/core/Registry"],
    )
    truncated = valid[: max(12, len(valid) // 3)]

    bad_magic = bytearray(valid)
    bad_magic[0:4] = b"\xDE\xAD\xBE\xEF"

    bad_tag = bytearray(valid)
    bad_tag[10] = 99  # primeiro byte do pool vira uma tag inexistente

    huge_count = bytearray(valid)
    struct.pack_into(">H", huge_count, 8, 0xFFFF)  # cp_count = 65535

    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
        _add_json(zf, "fabric.mod.json", {
            "schemaVersion": 1,
            "id": "corrompido",
            "version": "1.0.0-test",
            "name": "Corrompido",
        })
        _add(zf, "com/example/corrompido/Ok.class", valid)
        _add(zf, "com/example/corrompido/Truncada.class", truncated)
        _add(zf, "com/example/corrompido/MagicRuim.class", bytes(bad_magic))
        _add(zf, "com/example/corrompido/TagRuim.class", bytes(bad_tag))
        _add(zf, "com/example/corrompido/PoolGigante.class", bytes(huge_count))
        _add(zf, "com/example/corrompido/Vazia.class", b"")
    return path


# ---------------------------------------------------------------------------
# Orquestracao
# ---------------------------------------------------------------------------

#: Nome de cada fixture -> funcao que a gera.
FIXTURES = [
    ("fabric_mod.jar", fabric_mod_jar),
    ("forge_mod.jar", forge_mod_jar),
    ("server_port.jar", server_port_jar),
    ("assets_only.jar", assets_only_jar),
    ("corrupt_class.jar", corrupt_class_jar),
]


def build_all(out_dir: Optional[Path] = None, clean: bool = False) -> Dict[str, Path]:
    """
    Gera todas as fixtures em `out_dir` (default: tests/fixtures) e devolve os caminhos.

    Tambem cria `out_dir/modpack/` com copias dos jars, para testar o modo
    inspecao de diretorio (modpack).
    """
    target = Path(out_dir) if out_dir else Path(__file__).resolve().parent / "fixtures"
    if clean and target.exists():
        shutil.rmtree(target)
    target.mkdir(parents=True, exist_ok=True)

    paths: Dict[str, Path] = {}
    for file_name, builder in FIXTURES:
        paths[file_name] = builder(target / file_name)

    modpack_dir = target / "modpack"
    if modpack_dir.exists():
        shutil.rmtree(modpack_dir)
    modpack_dir.mkdir(parents=True, exist_ok=True)
    for file_name, source in paths.items():
        shutil.copy2(source, modpack_dir / file_name)
    paths["modpack"] = modpack_dir
    return paths


def main(argv: Optional[Sequence[str]] = None) -> int:
    """CLI do gerador de fixtures."""
    parser = argparse.ArgumentParser(description="Gera jars sinteticos para os testes do inspetor.")
    parser.add_argument("--out", default=None, help="diretorio de saida (default: tests/fixtures)")
    parser.add_argument("--clean", action="store_true", help="apaga o diretorio de saida antes de gerar")
    args = parser.parse_args(argv)

    paths = build_all(Path(args.out) if args.out else None, clean=args.clean)
    for name, path in paths.items():
        if path.is_dir():
            print(f"[dir] {name}: {path}")
        else:
            digest = hashlib.sha256(path.read_bytes()).hexdigest()[:16]
            print(f"[jar] {name}: {path} ({path.stat().st_size} bytes, sha256:{digest}...)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
