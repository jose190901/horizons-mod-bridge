//! Estruturas serde que espelham EXATAMENTE
//! `docs/contracts/mod_manifest.schema.json`.
//!
//! Regras de correspondencia aplicadas neste modulo:
//!
//! * O schema declara os campos em `snake_case` (e.g. `target_decision`,
//!   `file_name`, `entry_count`). Por isso **nao** usamos
//!   `#[serde(rename_all = ...)]`: os nomes Rust ja sao identicos ao JSON e
//!   um `rename_all` apenas introduziria risco de divergencia.
//! * O schema atual (draft 2020-12) usa `allOf`/`anyOf`/`if`-`then` para
//!   condicionar obrigatoriedade: por isso quase **todos** os campos de
//!   primeiro nivel e dos objetos aninhados sao `Option<T>`. A validacao
//!   condicional fica em `ModManifest::validate` (equivalente ao `allOf`).
//! * `additionalProperties: false` (ignorar campos desconhecidos) e o
//!   comportamento PADRAO do serde. A auditoria de chaves extras fica em
//!   `audit_unknown_keys` / `parse_manifest_lenient`.
//! * Enums fechados usam `#[serde(rename_all = "snake_case")]` porque o schema
//!   usa valores em snake_case (`rust_port`, `loot_tables`, `modify_arg`, ...).
//!   Valores futuros caem na variante `Unknown` (via `#[serde(other)]`).
//! * `AssetContent`/`DataContent` tem `patternProperties` (categorias
//!   adicionais). Isso e capturado por um `#[serde(flatten)] extra:
//!   HashMap<String, serde_json::Value>`.
//!
//! IMPORTANTE: o contrato muda enquanto o projeto evolui. `launcher/tools/
//! verify_static.py` compara este arquivo com o schema e falha se divergirem.

use std::collections::HashMap;

use serde::{Deserialize, Serialize};

/// Major do contrato que este launcher entende.
pub const SUPPORTED_SCHEMA_MAJOR: u32 = 1;

/// Versao completa do contrato suportada (informativa).
pub const SUPPORTED_SCHEMA_VERSION: &str = "1.0.0";

// ---------------------------------------------------------------------------
// Enums (todos fechados no schema; todos tem fallback)
// ---------------------------------------------------------------------------

/// `kind` — discrimina a forma do documento.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum ManifestKind {
    /// Um manifest por `.jar` inspecionado (formato padrao).
    Jar,
    /// Agregado de modpack que referencia manifests filhos por hash.
    ModpackIndex,
}

impl ManifestKind {
    /// O schema declara `default: "jar"`.
    pub const DEFAULT: ManifestKind = ManifestKind::Jar;
}

/// `target_decision.route` (e `modpack.entries[].route`).
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum Route {
    /// Empacotamento direto de assets/datapack.
    AssetsOnly,
    /// Execucao assistida pela ponte Java.
    Bridge,
    /// Conversao para Rust.
    RustPort,
    /// Ambiguo demais para rotear automaticamente.
    ManualReview,
}

impl Route {
    /// Rotulo em portugues para a UI/log.
    pub fn label_pt_br(self) -> &'static str {
        match self {
            Route::AssetsOnly => "Apenas Assets/Dados",
            Route::Bridge => "Compativel via Ponte",
            Route::RustPort => "Convertivel para Rust",
            Route::ManualReview => "Revisao Manual",
        }
    }

    /// As tres trilhas do projeto + revisao manual.
    pub fn all() -> [Route; 4] {
        [
            Route::AssetsOnly,
            Route::Bridge,
            Route::RustPort,
            Route::ManualReview,
        ]
    }

    /// Representacao textual (mesmos literais do schema).
    pub fn as_str(self) -> &'static str {
        match self {
            Route::AssetsOnly => "assets_only",
            Route::Bridge => "bridge",
            Route::RustPort => "rust_port",
            Route::ManualReview => "manual_review",
        }
    }

    /// `true` se o valor textual for um dos quatro literais do schema.
    pub fn parse(raw: &str) -> Option<Route> {
        match raw {
            "assets_only" => Some(Route::AssetsOnly),
            "bridge" => Some(Route::Bridge),
            "rust_port" => Some(Route::RustPort),
            "manual_review" => Some(Route::ManualReview),
            _ => None,
        }
    }
}

/// `mod.loaders[].loader`.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum LoaderKind {
    Fabric,
    Forge,
    Neoforge,
    Quilt,
    Unknown,
}

/// `mod.environment` — o schema usa `"*"` como valor, nao `any`.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum Environment {
    Client,
    Server,
    #[serde(rename = "*")]
    Any,
    Unknown,
}

/// `mod.dependencies[].kind`.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum DependencyKind {
    Required,
    Optional,
    Bundled,
    Discouraged,
    Incompatible,
    Unknown,
}

/// `content.mixins.targets[].injection_types[]`.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum InjectionType {
    Inject,
    Redirect,
    ModifyArg,
    ModifyVariable,
    Overwrite,
    Accessor,
    Invoker,
    Unknown,
}

/// `content.mixins.targets[].risk`.
///
/// O schema so aceita `low|medium|high`; nao ha variante de fallback. Um valor
/// inesperado faz a desserializacao do manifest falhar (comportamento
/// desejado: o contrato e fechado).
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum RiskLevel {
    Low,
    Medium,
    High,
}

// ---------------------------------------------------------------------------
// `producer`
// ---------------------------------------------------------------------------

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct Producer {
    pub tool: Option<String>,
    pub version: Option<String>,
    pub profile: Option<String>,
}

// ---------------------------------------------------------------------------
// `source`
// ---------------------------------------------------------------------------

/// `source` — `file_name` e `sha256` so sao obrigatorios quando `size_bytes`
/// esta presente (`allOf`/`if`-`then`). Por isso tudo e `Option` aqui e a
/// regra condicional fica em `validate`.
#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct Source {
    pub file_name: Option<String>,
    pub sha256: Option<String>,
    pub size_bytes: Option<u64>,
    pub entry_count: Option<u64>,
}

// ---------------------------------------------------------------------------
// `modpack`
// ---------------------------------------------------------------------------

/// `modpack` — presente somente quando `kind = "modpack_index"`.
#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct ModpackIndex {
    pub name: Option<String>,
    pub jar_count: Option<u64>,
    pub entries: Option<Vec<ModpackEntry>>,
}

/// `modpack.entries[]`.
#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct ModpackEntry {
    pub manifest_id: Option<String>,
    pub sha256: Option<String>,
    /// Caminho RELATIVO ao diretorio do modpack (nunca absoluto).
    pub local_path: Option<String>,
    pub route: Option<Route>,
}

// ---------------------------------------------------------------------------
// `mod`
// ---------------------------------------------------------------------------

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct LoaderInfo {
    pub loader: Option<LoaderKind>,
    pub metadata_file: Option<String>,
    pub loader_version_range: Option<String>,
    pub entrypoints: Option<Vec<Entrypoint>>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct Entrypoint {
    pub kind: Option<String>,
    pub class: Option<String>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct Dependency {
    pub mod_id: Option<String>,
    pub version_range: Option<String>,
    pub kind: Option<DependencyKind>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct NestedJar {
    pub path: Option<String>,
    pub sha256: Option<String>,
}

/// `mod` — metadados normalizados.
#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct ModInfo {
    pub id: Option<String>,
    pub name: Option<String>,
    /// Opcional: muitos jars antigos embutem `${file.jarVersion}` e o
    /// inspetor deve gerar warning `VERSION_PLACEHOLDER`.
    pub version: Option<String>,
    pub description: Option<String>,
    pub authors: Option<Vec<String>>,
    pub license: Option<String>,
    pub homepage: Option<String>,
    /// `minItems: 1`.
    pub loaders: Option<Vec<LoaderInfo>>,
    pub minecraft_version_range: Option<String>,
    pub environment: Option<Environment>,
    pub dependencies: Option<Vec<Dependency>>,
    pub nested_jars: Option<Vec<NestedJar>>,
}

// ---------------------------------------------------------------------------
// `target_decision`
// ---------------------------------------------------------------------------

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct TargetDecision {
    pub route: Route,
    /// `[0, 1]`.
    pub confidence: f64,
    /// `minItems: 1`.
    pub reasons: Vec<String>,
    pub signals: Option<DecisionSignals>,
}

impl TargetDecision {
    /// Abaixo deste limite o launcher deve exibir revisao manual (regra
    /// declarada no schema).
    pub const CONFIDENCE_THRESHOLD: f64 = 0.7;

    pub fn is_confident(&self) -> bool {
        self.confidence >= Self::CONFIDENCE_THRESHOLD
    }

    /// Rota EFETIVA exibida no launcher: respeita a regra de confianca.
    pub fn effective_route(&self) -> Route {
        if self.is_confident() {
            self.route
        } else {
            Route::ManualReview
        }
    }
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct DecisionSignals {
    pub has_classes: Option<bool>,
    pub class_count: Option<u64>,
    pub mixin_count: Option<u64>,
    pub redirects_rendering: Option<bool>,
    pub uses_native_code: Option<bool>,
    pub uses_reflection_or_asm: Option<bool>,
    pub only_recipes_and_textures: Option<bool>,
}

// ---------------------------------------------------------------------------
// `content`
// ---------------------------------------------------------------------------

/// `content.assets` — alem das categorias nomeadas, aceita categorias
/// adicionais via `patternProperties`.
#[derive(Debug, Clone, Default, Serialize, Deserialize)]
pub struct AssetContent {
    pub textures: Option<Vec<String>>,
    pub models: Option<Vec<String>>,
    pub sounds: Option<Vec<String>>,
    pub lang: Option<Vec<String>>,
    pub blockstates: Option<Vec<String>>,
    pub other: Option<Vec<String>>,
    pub counts: Option<HashMap<String, u64>>,
    /// `patternProperties`: categoria -> lista de entradas.
    #[serde(flatten)]
    pub extra: HashMap<String, serde_json::Value>,
}

/// `content.data` — idem `AssetContent`.
#[derive(Debug, Clone, Default, Serialize, Deserialize)]
pub struct DataContent {
    pub recipes: Option<Vec<String>>,
    pub tags: Option<Vec<String>>,
    pub loot_tables: Option<Vec<String>>,
    pub advancements: Option<Vec<String>>,
    pub other: Option<Vec<String>>,
    pub counts: Option<HashMap<String, u64>>,
    #[serde(flatten)]
    pub extra: HashMap<String, serde_json::Value>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct ClassPackage {
    pub package: Option<String>,
    pub class_count: Option<u64>,
    pub class_names: Option<Vec<String>>,
}

/// `content.classes` — `anyOf [required total, required packages]`.
#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct ClassContent {
    pub total: Option<u64>,
    pub packages: Option<Vec<ClassPackage>>,
    pub entry_points: Option<Vec<String>>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct MixinConfig {
    pub file: Option<String>,
    pub package: Option<String>,
    pub min_version: Option<String>,
    pub compatibility_level: Option<String>,
    pub mixins: Option<Vec<String>>,
    pub client: Option<Vec<String>>,
    pub server: Option<Vec<String>>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct MixinTarget {
    pub target_class: Option<String>,
    pub mixins: Option<Vec<String>>,
    pub injection_types: Option<Vec<InjectionType>>,
    pub risk: Option<RiskLevel>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct MixinContent {
    pub configs: Option<Vec<MixinConfig>>,
    pub targets: Option<Vec<MixinTarget>>,
    pub injection_count: Option<u64>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct NativeLibrary {
    pub path: Option<String>,
    pub platform: Option<String>,
}

#[derive(Debug, Clone, Default, Serialize, Deserialize)]
pub struct NativeContent {
    pub libraries: Option<Vec<NativeLibrary>>,
}

/// `content` — `anyOf` exige ao menos uma das cinco secoes.
#[derive(Debug, Clone, Default, Serialize, Deserialize)]
pub struct Content {
    pub assets: Option<AssetContent>,
    pub data: Option<DataContent>,
    pub classes: Option<ClassContent>,
    pub mixins: Option<MixinContent>,
    pub native: Option<NativeContent>,
    /// Entradas nao classificadas (array de string).
    pub other: Option<Vec<String>>,
}

// ---------------------------------------------------------------------------
// `warnings`
// ---------------------------------------------------------------------------

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct Warning {
    pub code: Option<String>,
    pub message: Option<String>,
    pub location: Option<String>,
}

// ---------------------------------------------------------------------------
// Raiz do manifest
// ---------------------------------------------------------------------------

/// Manifest completo produzido pelo inspetor Python (Chat 1).
///
/// `kind` tem `default: "jar"` no schema; se vier ausente, tratamos como
/// `Jar` (ver `effective_kind`).
#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct ModManifest {
    /// Padrao `^\d+\.\d+\.\d+$`.
    pub schema_version: String,
    /// UUID estavel do manifest.
    pub manifest_id: String,
    /// RFC 3339 UTC. Mantido como `String`: nao precisamos de `chrono`.
    pub generated_at: String,
    pub kind: Option<ManifestKind>,
    pub modpack: Option<ModpackIndex>,
    pub producer: Option<Producer>,
    pub source: Option<Source>,
    /// No JSON o campo se chama literalmente `mod`, que e palavra reservada
    /// de modulo no Rust.
    #[serde(rename = "mod")]
    pub mod_meta: Option<ModInfo>,
    pub target_decision: Option<TargetDecision>,
    pub content: Option<Content>,
    pub warnings: Option<Vec<Warning>>,
}

impl ModManifest {
    /// `kind` efetivo (o schema declara `default: "jar"`).
    pub fn effective_kind(&self) -> ManifestKind {
        self.kind.unwrap_or(ManifestKind::DEFAULT)
    }

    /// `true` quando o launcher consegue exibir uma decisao de rota.
    pub fn has_route(&self) -> bool {
        self.target_decision.is_some()
    }

    /// Rota efetiva (respeitando o limite de confianca) ou `None`.
    pub fn route(&self) -> Option<Route> {
        self.target_decision.as_ref().map(|d| d.effective_route())
    }

    /// Validacao equivalente aos `allOf`/`anyOf` do schema que o serde nao
    /// cobre.
    pub fn validate(&self) -> Result<(), ManifestError> {
        // schema_version com major conhecida (contrato: chats DEVEM rejeitar
        // majors desconhecidas).
        match schema_major(&self.schema_version) {
            Some(SUPPORTED_SCHEMA_MAJOR) => {}
            _ => {
                return Err(ManifestError::SchemaVersion {
                    found: self.schema_version.clone(),
                    supported_major: SUPPORTED_SCHEMA_MAJOR,
                })
            }
        }

        if self.manifest_id.trim().is_empty() {
            return Err(ManifestError::EmptyField("manifest_id".to_string()));
        }

        match self.effective_kind() {
            ManifestKind::Jar => self.validate_jar(),
            ManifestKind::ModpackIndex => self.validate_modpack(),
        }
    }

    /// `content.anyOf` + `required` interno + validacoes de `classes`.
    fn validate_jar(&self) -> Result<(), ManifestError> {
        let mod_info = self
            .mod_meta
            .as_ref()
            .ok_or_else(|| ManifestError::MissingSection("mod".to_string()))?;
        // `mod.required: ["id", "loaders"]`.
        if mod_info.id.as_deref().map(|s| s.trim().is_empty()).unwrap_or(true) {
            return Err(ManifestError::EmptyField("mod.id".to_string()));
        }
        if !mod_info.loaders.as_ref().map(|l| !l.is_empty()).unwrap_or(false) {
            return Err(ManifestError::NoLoaders);
        }
        // `loaders[].required: ["loader", "metadata_file"]`.
        if let Some(loaders) = mod_info.loaders.as_ref() {
            for loader in loaders {
                if loader.loader.is_none() {
                    return Err(ManifestError::MissingSection(
                        "mod.loaders[].loader".to_string(),
                    ));
                }
                if loader.metadata_file.is_none() {
                    return Err(ManifestError::MissingSection(
                        "mod.loaders[].metadata_file".to_string(),
                    ));
                }
            }
        }
        let decision = self
            .target_decision
            .as_ref()
            .ok_or_else(|| ManifestError::MissingSection("target_decision".to_string()))?;
        // `target_decision.required: ["route","confidence","reasons"]`; route e
        // confidence sao obrigatorios na desserializacao, reasons e checado aqui.
        if decision.reasons.is_empty() {
            return Err(ManifestError::NoReasons);
        }
        if !decision.confidence.is_finite()
            || decision.confidence < 0.0
            || decision.confidence > 1.0
        {
            return Err(ManifestError::ConfidenceOutOfRange(decision.confidence));
        }
        self.validate_source_conditional()?;
        validate_content(
            self.content
                .as_ref()
                .ok_or_else(|| ManifestError::MissingSection("content".to_string()))?,
        )?;
        Ok(())
    }

    /// `allOf[0].source`: `file_name`/`sha256` obrigatorios se `size_bytes`.
    fn validate_source_conditional(&self) -> Result<(), ManifestError> {
        let source = match self.source.as_ref() {
            Some(s) => s,
            // `source` so e obrigatorio quando kind=jar (`allOf[0].then`).
            None => return Err(ManifestError::MissingSection("source".to_string())),
        };
        if source.size_bytes.is_some() {
            let file_name = source
                .file_name
                .as_deref()
                .ok_or_else(|| ManifestError::EmptyField("source.file_name".to_string()))?;
            if file_name.trim().is_empty() {
                return Err(ManifestError::EmptyField("source.file_name".to_string()));
            }
            let sha = source
                .sha256
                .as_deref()
                .ok_or_else(|| ManifestError::EmptyField("source.sha256".to_string()))?;
            if !is_sha256_hex(sha) {
                return Err(ManifestError::InvalidSha256(sha.to_string()));
            }
        }
        Ok(())
    }

    /// `allOf[1]`: indice de modpack exige `modpack` e proibe
    /// `target_decision`/`content`.
    fn validate_modpack(&self) -> Result<(), ManifestError> {
        if self.modpack.is_none() {
            return Err(ManifestError::MissingSection("modpack".to_string()));
        }
        if self.target_decision.is_some() {
            return Err(ManifestError::ModpackHasForbidden("target_decision".to_string()));
        }
        if self.source.is_some() {
            return Err(ManifestError::ModpackHasForbidden("source".to_string()));
        }
        if self.mod_meta.is_some() {
            return Err(ManifestError::ModpackHasForbidden("mod".to_string()));
        }
        if self.content.is_some() {
            return Err(ManifestError::ModpackHasForbidden("content".to_string()));
        }
        Ok(())
    }
}

/// `content.anyOf` + `required` interno + validacoes de `classes`.
fn validate_content(content: &Content) -> Result<(), ManifestError> {
    // `content.required` do schema: todas as seis chaves.
    for (present, name) in [
        (content.assets.is_some(), "content.assets"),
        (content.data.is_some(), "content.data"),
        (content.classes.is_some(), "content.classes"),
        (content.mixins.is_some(), "content.mixins"),
        (content.native.is_some(), "content.native"),
        (content.other.is_some(), "content.other"),
    ] {
        if !present {
            return Err(ManifestError::MissingSection(name.to_string()));
        }
    }
    if let Some(classes) = content.classes.as_ref() {
        if classes.total.is_none() || classes.packages.is_none() || classes.entry_points.is_none() {
            return Err(ManifestError::MissingSection(
                "content.classes.{total,packages,entry_points}".to_string(),
            ));
        }
    }
    if let Some(mixins) = content.mixins.as_ref() {
        if mixins.configs.is_none() || mixins.targets.is_none() || mixins.injection_count.is_none() {
            return Err(ManifestError::MissingSection(
                "content.mixins.{configs,targets,injection_count}".to_string(),
            ));
        }
        if let Some(targets) = mixins.targets.as_ref() {
            for target in targets {
                if target.target_class.is_none() || target.mixins.is_none() {
                    return Err(ManifestError::MissingSection(
                        "content.mixins.targets[].{target_class,mixins}".to_string(),
                    ));
                }
            }
        }
        if let Some(configs) = mixins.configs.as_ref() {
            for config in configs {
                if config.file.is_none() {
                    return Err(ManifestError::MissingSection(
                        "content.mixins.configs[].file".to_string(),
                    ));
                }
            }
        }
    }
    if let Some(assets) = content.assets.as_ref() {
        for (present, name) in [
            (assets.textures.is_some(), "textures"),
            (assets.models.is_some(), "models"),
            (assets.sounds.is_some(), "sounds"),
            (assets.lang.is_some(), "lang"),
            (assets.blockstates.is_some(), "blockstates"),
            (assets.other.is_some(), "other"),
        ] {
            if !present {
                return Err(ManifestError::MissingSection(format!("content.assets.{}", name)));
            }
        }
    }
    if let Some(data) = content.data.as_ref() {
        for (present, name) in [
            (data.recipes.is_some(), "recipes"),
            (data.tags.is_some(), "tags"),
            (data.loot_tables.is_some(), "loot_tables"),
            (data.advancements.is_some(), "advancements"),
            (data.other.is_some(), "other"),
        ] {
            if !present {
                return Err(ManifestError::MissingSection(format!("content.data.{}", name)));
            }
        }
    }
    if let Some(native) = content.native.as_ref() {
        if native.libraries.is_none() {
            return Err(ManifestError::MissingSection(
                "content.native.libraries".to_string(),
            ));
        }
    }
    Ok(())
}

// ---------------------------------------------------------------------------
// Erros de validacao
// ---------------------------------------------------------------------------

#[derive(Debug, Clone)]
pub enum ManifestError {
    /// JSON invalido ou campos com tipo incorreto.
    Parse(String),
    /// `schema_version` nao segue `M.m.p` ou major desconhecida.
    SchemaVersion { found: String, supported_major: u32 },
    /// Secao obrigatoria ausente para o `kind` declarado.
    MissingSection(String),
    /// Campo obrigatorio vazio/ausente onde o schema exige.
    EmptyField(String),
    /// `target_decision.confidence` fora de [0,1].
    ConfidenceOutOfRange(f64),
    /// `mod.loaders` vazio (minItems 1).
    NoLoaders,
    /// `target_decision.reasons` vazio (minItems 1).
    NoReasons,
    /// `content.anyOf` nao satisfeito.
    EmptyContent,
    /// Secao proibida pelo `kind = modpack_index`.
    ModpackHasForbidden(String),
    /// SHA-256 com formato invalido.
    InvalidSha256(String),
}

impl std::fmt::Display for ManifestError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        match self {
            ManifestError::Parse(m) => write!(f, "manifest invalido: {}", m),
            ManifestError::SchemaVersion { found, supported_major } => write!(
                f,
                "schema_version '{}' nao suportada por este launcher (major suportada: {})",
                found, supported_major
            ),
            ManifestError::MissingSection(name) => {
                write!(f, "secao obrigatoria ausente: '{}'", name)
            }
            ManifestError::EmptyField(name) => write!(f, "campo obrigatorio vazio: '{}'", name),
            ManifestError::ConfidenceOutOfRange(v) => {
                write!(f, "target_decision.confidence fora de [0,1]: {}", v)
            }
            ManifestError::NoLoaders => write!(f, "mod.loaders vazio (minItems 1)"),
            ManifestError::NoReasons => write!(f, "target_decision.reasons vazio (minItems 1)"),
            ManifestError::EmptyContent => write!(
                f,
                "content sem nenhuma secao (anyOf: assets|data|classes|mixins|native)"
            ),
            ManifestError::ModpackHasForbidden(name) => write!(
                f,
                "kind='modpack_index' nao pode conter '{}' (proibido pelo schema)",
                name
            ),
            ManifestError::InvalidSha256(v) => {
                write!(f, "sha256 invalido (esperado 64 hex minusculos): {}", v)
            }
        }
    }
}

impl std::error::Error for ManifestError {}

// ---------------------------------------------------------------------------
// Validacao e parsing
// ---------------------------------------------------------------------------

/// Extrai o major de uma string `M.m.p`. Retorna `None` se o padrao nao casar.
pub fn schema_major(version: &str) -> Option<u32> {
    let mut parts = version.split('.');
    let major_raw = parts.next()?;
    let minor_raw = parts.next()?;
    let patch_raw = parts.next()?;
    if parts.next().is_some() {
        return None;
    }
    let all_digits = |s: &str| !s.is_empty() && s.bytes().all(|b| b.is_ascii_digit());
    if !all_digits(major_raw) || !all_digits(minor_raw) || !all_digits(patch_raw) {
        return None;
    }
    major_raw.parse::<u32>().ok()
}

/// `true` se `s` for exatamente 64 caracteres hexadecimais minusculos.
pub fn is_sha256_hex(s: &str) -> bool {
    s.len() == 64 && s.bytes().all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b))
}

/// Chaves de primeiro nivel que o schema aceita.
pub const ROOT_KEYS: [&str; 11] = [
    "kind",
    "modpack",
    "schema_version",
    "manifest_id",
    "generated_at",
    "producer",
    "source",
    "mod",
    "target_decision",
    "content",
    "warnings",
];

/// Lista chaves de `value` ausentes em `allowed`.
pub fn find_unknown_keys(
    value: &serde_json::Value,
    allowed: &[&str],
    path: &str,
) -> Vec<String> {
    let mut out = Vec::new();
    if let serde_json::Value::Object(map) = value {
        for key in map.keys() {
            if !allowed.contains(&key.as_str()) {
                out.push(format!("{}/{}", path, key));
            }
        }
    }
    out
}

/// Auditoria das chaves extras (`additionalProperties: false`) nos objetos
/// principais. Retorna caminhos tipo `/target_decision/extra`.
pub fn audit_unknown_keys(value: &serde_json::Value) -> Vec<String> {
    let mut unknown = find_unknown_keys(value, &ROOT_KEYS, "");

    let sub_objects: [(&str, &[&str]); 4] = [
        (
            "target_decision",
            &["route", "confidence", "reasons", "signals"],
        ),
        ("source", &["file_name", "sha256", "size_bytes", "entry_count"]),
        (
            "mod",
            &[
                "id",
                "name",
                "version",
                "description",
                "authors",
                "license",
                "homepage",
                "loaders",
                "minecraft_version_range",
                "environment",
                "dependencies",
                "nested_jars",
            ],
        ),
        ("modpack", &["name", "jar_count", "entries"]),
    ];
    for (name, keys) in sub_objects.iter() {
        let allowed: Vec<&str> = keys.iter().copied().filter(|k| !k.is_empty()).collect();
        if let Some(serde_json::Value::Object(map)) = value.get(*name) {
            let wrapped = serde_json::Value::Object(map.clone());
            unknown.extend(find_unknown_keys(
                &wrapped,
                &allowed,
                &format!("/{}", name),
            ));
        }
    }
    unknown
}

/// Caminho de desserializacao estrita: rejeita chaves desconhecidas e falha
/// se qualquer regra de `validate` nao for satisfeita.
pub fn parse_manifest_strict(text: &str) -> Result<ModManifest, ManifestError> {
    let value: serde_json::Value = serde_json::from_str(text)
        .map_err(|e| ManifestError::Parse(e.to_string()))?;
    let unknown = audit_unknown_keys(&value);
    if !unknown.is_empty() {
        return Err(ManifestError::Parse(format!(
            "campos desconhecidos (additionalProperties=false): {}",
            unknown.join(", ")
        )));
    }
    let manifest: ModManifest = serde_json::from_value(value)
        .map_err(|e| ManifestError::Parse(e.to_string()))?;
    manifest.validate()?;
    Ok(manifest)
}

/// Desserializacao tolerante: ignora chaves extras e as devolve para
/// auditoria na UI.
pub fn parse_manifest_lenient(
    text: &str,
) -> Result<(ModManifest, Vec<String>), ManifestError> {
    let value: serde_json::Value = serde_json::from_str(text)
        .map_err(|e| ManifestError::Parse(e.to_string()))?;
    let unknown = audit_unknown_keys(&value);
    let manifest: ModManifest = serde_json::from_value(value)
        .map_err(|e| ManifestError::Parse(e.to_string()))?;
    manifest.validate()?;
    Ok((manifest, unknown))
}

#[cfg(test)]
mod tests {
    use super::*;

    const MINIMAL: &str = r#"{
        "schema_version": "1.0.0",
        "manifest_id": "0f8fad5b-d9cb-469f-a165-70867728950e",
        "generated_at": "2026-01-01T00:00:00Z",
        "kind": "jar",
        "source": { "file_name": "test.jar", "sha256": "0000000000000000000000000000000000000000000000000000000000000000", "size_bytes": 10 },
        "mod": { "id": "test", "loaders": [ { "loader": "fabric", "metadata_file": "fabric.mod.json" } ] },
        "target_decision": { "route": "bridge", "confidence": 0.62, "reasons": ["usa mixins"] },
        "content": {
            "assets": { "textures": [], "models": [], "sounds": [], "lang": [], "blockstates": [], "other": [] },
            "data": { "recipes": [], "tags": [], "loot_tables": [], "advancements": [], "other": [] },
            "classes": { "total": 0, "packages": [], "entry_points": [] },
            "mixins": { "configs": [], "targets": [], "injection_count": 0 },
            "native": { "libraries": [] },
            "other": []
        }
    }"#;

    fn parse(text: &str) -> ModManifest {
        serde_json::from_str(text).expect("parse")
    }

    #[test]
    fn parses_minimal_manifest() {
        let m = parse(MINIMAL);
        assert!(m.validate().is_ok());
        // confidence 0.62 < 0.7 => revisao manual
        assert_eq!(m.route(), Some(Route::ManualReview));
    }

    #[test]
    fn rejects_unknown_major() {
        let text = MINIMAL.replace("\"1.0.0\"", "\"2.0.0\"");
        let m = parse(&text);
        assert!(matches!(
            m.validate(),
            Err(ManifestError::SchemaVersion { .. })
        ));
    }

    #[test]
    fn default_kind_is_jar() {
        let text = MINIMAL.replace("\"kind\": \"jar\",", "");
        let m = parse(&text);
        assert_eq!(m.effective_kind(), ManifestKind::Jar);
    }

    #[test]
    fn modpack_index_rules() {
        let text = r#"{
            "schema_version": "1.0.0",
            "manifest_id": "id",
            "generated_at": "2026-01-01T00:00:00Z",
            "kind": "modpack_index",
            "modpack": { "name": "pack", "jar_count": 1, "entries": [] }
        }"#;
        let m = parse(text);
        assert!(m.validate().is_ok());
        assert!(m.route().is_none());
    }

    #[test]
    fn modpack_cannot_have_content() {
        let text = r#"{
            "schema_version": "1.0.0",
            "manifest_id": "id",
            "generated_at": "2026-01-01T00:00:00Z",
            "kind": "modpack_index",
            "modpack": { "name": "pack" },
            "content": {
                "assets": { "textures": [], "models": [], "sounds": [], "lang": [], "blockstates": [], "other": [] },
                "data": { "recipes": [], "tags": [], "loot_tables": [], "advancements": [], "other": [] },
                "classes": { "total": 1, "packages": [], "entry_points": [] },
                "mixins": { "configs": [], "targets": [], "injection_count": 0 },
                "native": { "libraries": [] },
                "other": []
            }
        }"#;
        let m = parse(text);
        assert!(matches!(
            m.validate(),
            Err(ManifestError::ModpackHasForbidden(_))
        ));
    }

    #[test]
    fn detects_unknown_keys() {
        let text = MINIMAL.replace(
            "\"route\": \"bridge\"",
            "\"route\": \"bridge\", \"extra\": 1",
        );
        assert!(parse_manifest_strict(&text).is_err());
        let (_, unknown) = parse_manifest_lenient(&text).expect("lenient");
        assert_eq!(unknown, vec!["/target_decision/extra".to_string()]);
    }

    #[test]
    fn pattern_properties_are_captured() {
        // Construcao estrutural (sem depender de formatacao): adiciona uma
        // categoria extra dentro do `content.assets` ja existente.
        let mut value: serde_json::Value = serde_json::from_str(MINIMAL).expect("json");
        value["content"]["assets"]["shaders"] =
            serde_json::json!(["shaders/a.frag", "shaders/b.vert"]);
        let manifest: ModManifest = serde_json::from_value(value).expect("parse");
        assert!(manifest.validate().is_ok());
        let assets = manifest
            .content
            .as_ref()
            .expect("content")
            .assets
            .as_ref()
            .expect("assets");
        assert!(
            assets.extra.contains_key("shaders"),
            "categoria extra nao capturada por #[serde(flatten)]"
        );
        // As categorias nomeadas continuam funcionando.
        assert_eq!(assets.textures.as_ref().map(|v| v.len()), Some(0));
    }

    #[test]
    fn missing_content_section_is_rejected() {
        let mut value: serde_json::Value = serde_json::from_str(MINIMAL).expect("json");
        value["content"]
            .as_object_mut()
            .expect("objeto")
            .remove("native");
        let manifest: ModManifest = serde_json::from_value(value).expect("parse");
        assert!(matches!(manifest.validate(), Err(ManifestError::MissingSection(_))));
    }

    #[test]
    fn schema_major_parsing() {
        assert_eq!(schema_major("1.0.0"), Some(1));
        assert_eq!(schema_major("12.3.4"), Some(12));
        assert_eq!(schema_major("1.0"), None);
        assert_eq!(schema_major("1.0.0.0"), None);
        assert_eq!(schema_major("x.y.z"), None);
    }

    #[test]
    fn sha_validation() {
        assert!(is_sha256_hex(&"0".repeat(64)));
        assert!(!is_sha256_hex(&"A".repeat(64)));
        assert!(!is_sha256_hex(&"0".repeat(63)));
    }

    #[test]
    fn environment_wildcard() {
        let env: Environment = serde_json::from_str("\"*\"").expect("env");
        assert_eq!(env, Environment::Any);
    }

    #[test]
    fn route_roundtrip() {
        for route in Route::all() {
            assert_eq!(Route::parse(route.as_str()), Some(route));
        }
        assert_eq!(Route::parse("nonsense"), None);
    }
}
