//! Lancamento do Minecraft Java (vanilla/Fabric/Forge) instalado no
//! `.minecraft` do usuario.
//!
//! O launcher nao embute um cliente Minecraft Java: ele le os JSONs de versao
//! (vanilla em `versions/<id>/<id>.json` e perfis com `inheritsFrom`), monta
//! classpath, natives, JVM e argumentos de jogo e sobe o processo `java`.
//!
//! Tudo que e "puro" (montagem de argumentos/classpath, leitura de JSON,
//! regras) e testavel sem Java nem rede; o spawn fica em
//! `process_manager::start_java_minecraft`.

use std::collections::HashSet;
use std::path::{Path, PathBuf};

use serde_json::Value;

/// Perfil preferido quando o usuario nao escolheu outro (instalado pelo setup).
pub const PREFERRED_VERSION_ID: &str = "fabric-loader-0.20.1-1.20.1";

/// Fallback: Minecraft 1.20.1 vanilla.
pub const FALLBACK_VERSION_ID: &str = "1.20.1";

/// Erro ao preparar o lancamento do Minecraft Java (mensagem pronta para a UI).
#[derive(Debug, Clone)]
pub struct JavaLaunchError {
    pub message: String,
    pub hint: String,
}

impl std::fmt::Display for JavaLaunchError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        if self.hint.is_empty() {
            write!(f, "{}", self.message)
        } else {
            write!(f, "{}. {}", self.message, self.hint)
        }
    }
}

impl std::error::Error for JavaLaunchError {}

fn err(message: impl Into<String>, hint: impl Into<String>) -> JavaLaunchError {
    JavaLaunchError {
        message: message.into(),
        hint: hint.into(),
    }
}

/// Planilha pronta de lancamento (sem I/O): o que `start_java_minecraft` usa
/// para montar o `Command` e o que os testes inspecionam.
#[derive(Debug, Clone)]
pub struct LaunchPlan {
    /// Id da versao efetivamente lancada (perfil Fabric/Forge ou vanilla).
    pub version_id: String,
    /// Classe principal (`net.fabricmc...KnotClient`,
    /// `cpw.mods.bootstraplauncher.BootstrapLauncher` ou
    /// `net.minecraft.client.main.Main`).
    pub main_class: String,
    /// Jars do classpath (absolutos, ordem de resolucao).
    pub classpath: Vec<PathBuf>,
    /// Pasta com os DLLs nativos (LWJGL etc.) extraidos.
    pub natives_dir: PathBuf,
    /// Argumentos de jogo (`--username`, `--gameDir`, ...), sem a main class.
    pub game_args: Vec<String>,
    /// Argumentos da JVM (`-Xmx...`, `-Djava.library.path=...`, `-cp`, ...).
    pub jvm_args: Vec<String>,
    /// Raiz do `.minecraft` (cwd do processo).
    pub game_dir: PathBuf,
}

impl LaunchPlan {
    /// Linha de comando completa: `jvm_args`, main class, `game_args`.
    pub fn command_args(&self) -> Vec<String> {
        let mut args = self.jvm_args.clone();
        args.push(self.main_class.clone());
        args.extend(self.game_args.iter().cloned());
        args
    }
}

/// `%APPDATA%\.minecraft` no Windows (ou `$HOME/.minecraft`).
pub fn default_minecraft_dir() -> PathBuf {
    let base = std::env::var_os("APPDATA")
        .filter(|v| !v.is_empty())
        .or_else(|| std::env::var_os("HOME"))
        .map(PathBuf::from)
        .unwrap_or_else(|| PathBuf::from("."));
    base.join(".minecraft")
}

/// Resolve o diretorio do Minecraft: `HORIZONS_MINECRAFT_DIR` > `%APPDATA%\.minecraft`.
pub fn resolve_minecraft_dir(explicit: Option<&str>) -> PathBuf {
    match explicit {
        Some(p) if !p.trim().is_empty() => PathBuf::from(p),
        _ => default_minecraft_dir(),
    }
}

/// Le e parseia um JSON (UTF-8, tolera BOM).
pub fn read_json(path: &Path) -> Result<Value, JavaLaunchError> {
    let text = std::fs::read_to_string(path).map_err(|e| {
        err(
            format!("nao foi possivel ler '{}': {}", path.display(), e),
            "Verifique se o arquivo existe e e JSON valido.",
        )
    })?;
    let text = text.trim_start_matches('\u{feff}');
    serde_json::from_str(text).map_err(|e| {
        err(
            format!("'{}' nao e um JSON valido: {}", path.display(), e),
            "Reinstale a versao ou remova o arquivo corrompido.",
        )
    })
}

/// Versao vanilla (sem `inheritsFrom`) referenciada por um perfil, ou o
/// proprio id quando o perfil ja e vanilla.
fn vanilla_id(profile: &Value, profile_id: &str) -> String {
    profile
        .get("inheritsFrom")
        .and_then(|v| v.as_str())
        .filter(|s| !s.is_empty())
        .unwrap_or(profile_id)
        .to_string()
}

/// Arquivo do jar do jogo para a versao lida em `json` (caminho no JSON ou,
/// na falta dele, a convencao `versions/<id>/<id>.jar`).
pub fn game_jar_path(mc_dir: &Path, version_id: &str, json: &Value) -> PathBuf {
    if let Some(url) = json.get("jar").and_then(|v| v.as_str()) {
        return mc_dir.join("versions").join(url).join(format!("{}.jar", url));
    }
    mc_dir
        .join("versions")
        .join(version_id)
        .join(format!("{}.jar", version_id))
}

/// Caminho do JSON de uma versao.
pub fn version_json_path(mc_dir: &Path, version_id: &str) -> PathBuf {
    mc_dir
        .join("versions")
        .join(version_id)
        .join(format!("{}.json", version_id))
}

/// Le o JSON de um perfil e devolve `(json_do_perfil, json_vanilla)`.
///
/// Para perfis com `inheritsFrom` (Fabric/Forge/NeoForge), o JSON herdado e o
/// da versao base. Para vanilla, os dois sao o mesmo.
pub fn load_version_jsons(
    mc_dir: &Path,
    version_id: &str,
) -> Result<(Value, Value), JavaLaunchError> {
    let profile_path = version_json_path(mc_dir, version_id);
    let profile = read_json(&profile_path).map_err(|_| {
        err(
            format!(
                "versao '{}' nao esta instalada em '{}'",
                version_id,
                mc_dir.display()
            ),
            "Instale a versao (ou rode o instalador de versoes do Horizons) e tente de novo.",
        )
    })?;
    let vanilla_id = vanilla_id(&profile, version_id);
    if vanilla_id == version_id {
        return Ok((profile.clone(), profile));
    }
    let vanilla_path = version_json_path(mc_dir, &vanilla_id);
    let vanilla = read_json(&vanilla_path).map_err(|_| {
        err(
            format!(
                "a versao base '{}' (herdada por '{}') nao esta instalada",
                vanilla_id, version_id
            ),
            format!("Arquivo esperado: {}", vanilla_path.display()),
        )
    })?;
    Ok((profile, vanilla))
}

/// Lista ids de versao com JSON presente em `versions/`.
pub fn installed_version_ids(mc_dir: &Path) -> Vec<String> {
    let dir = mc_dir.join("versions");
    let mut out = Vec::new();
    if let Ok(entries) = std::fs::read_dir(&dir) {
        for entry in entries.flatten() {
            let name = entry.file_name().to_string_lossy().to_string();
            let json = entry.path().join(format!("{}.json", name));
            if json.is_file() {
                out.push(name);
            }
        }
    }
    out.sort();
    out
}

/// Escolhe qual versao o botao "Iniciar Minecraft" vai lancar.
///
/// Prioridade: `HORIZONS_MINECRAFT_VERSION` > `settings.minecraft_version` >
/// perfil Forge instalado para 1.20.1 (ex.: `1.20.1-forge-47.x.x`) > perfil
/// Fabric instalado (`fabric-loader-0.20.1-1.20.1`) > `1.20.1` > qualquer
/// versao instalada que tenha JSON (preferindo nomes com "forge"/"fabric").
pub fn choose_version_id(
    mc_dir: &Path,
    explicit: Option<&str>,
) -> Result<String, JavaLaunchError> {
    if let Some(id) = explicit.filter(|s| !s.trim().is_empty()) {
        return Ok(id.to_string());
    }
    let installed = installed_version_ids(mc_dir);
    if installed.is_empty() {
        return Err(err(
            format!(
                "nenhuma versao do Minecraft instalada em '{}'",
                mc_dir.join("versions").display()
            ),
            "Instale o Minecraft 1.20.1 (com Fabric ou Forge) nesse diretorio ou instale pelo \
             launcher oficial.",
        ));
    }
    // Forge 1.20.1 tem prioridade quando instalado: o usuario pediu Forge como
    // alvo principal e os mods (JEI/Mekanism) sao jars Forge 1.20.1.
    if let Some(forge) = installed
        .iter()
        .filter(|v| {
            let l = v.to_ascii_lowercase();
            l.contains("forge") && l.contains("1.20.1")
        })
        .max_by(|a, b| a.cmp(b))
    {
        return Ok(forge.clone());
    }
    let has = |id: &str| installed.iter().any(|v| v == id);
    if has(PREFERRED_VERSION_ID) {
        return Ok(PREFERRED_VERSION_ID.to_string());
    }
    if has(FALLBACK_VERSION_ID) {
        return Ok(FALLBACK_VERSION_ID.to_string());
    }
    let fabric: Vec<&String> = installed
        .iter()
        .filter(|v| v.to_ascii_lowercase().contains("fabric"))
        .collect();
    if let Some(first) = fabric.last() {
        return Ok((*first).clone());
    }
    Ok(installed.last().cloned().unwrap_or_default())
}

/// Caminho relativo de uma lib no diretorio `libraries/`.
///
/// Usa `downloads.artifact.path` quando presente; senao deriva do Maven
/// `group:artifact:version[:classifier]`.
pub fn library_rel_path(lib: &Value) -> Option<String> {
    if let Some(path) = lib
        .get("downloads")
        .and_then(|d| d.get("artifact"))
        .and_then(|a| a.get("path"))
        .and_then(|p| p.as_str())
    {
        return Some(path.to_string());
    }
    if let Some(path) = lib.get("path").and_then(|p| p.as_str()) {
        return Some(path.to_string());
    }
    let name = lib.get("name").and_then(|n| n.as_str())?;
    maven_coordinates_to_path(name)
}

/// `group:artifact:version[:classifier][@ext]` -> caminho Maven relativo.
///
/// Perfis Forge declaram libs so com `name` (ex.: `net.minecraftforge:fmlloader:1.20.1-47.3.0`)
/// e as vezes `@zip`/`@jar` no classificador ou na extensao.
pub fn maven_coordinates_to_path(name: &str) -> Option<String> {
    let trimmed = name.trim();
    let (coords, ext) = match trimmed.rfind('@') {
        Some(pos) if pos > 0 => (&trimmed[..pos], &trimmed[pos + 1..]),
        _ => (trimmed, "jar"),
    };
    let parts: Vec<&str> = coords.split(':').collect();
    if parts.len() < 3 || parts.len() > 4 {
        return None;
    }
    if parts.iter().any(|p| p.is_empty()) {
        return None;
    }
    let group = parts[0].replace('.', "/");
    let artifact = parts[1];
    let version = parts[2];
    let classifier = parts.get(3);
    let mut file = format!("{}-{}.{}", artifact, version, ext);
    if let Some(c) = classifier {
        file = format!("{}-{}-{}.{}", artifact, version, c, ext);
    }
    Some(format!("{}/{}/{}/{}", group, artifact, version, file))
}

/// Conjunto de features ligadas de uma execucao.
#[derive(Debug, Clone)]
pub struct FeatureSet {
    pub windows: bool,
    pub x64: bool,
    pub arm64: bool,
    pub has_custom_resolution: bool,
    pub is_demo_user: bool,
}

impl FeatureSet {
    pub fn host() -> Self {
        FeatureSet {
            windows: cfg!(target_os = "windows"),
            x64: cfg!(all(target_os = "windows", target_arch = "x86_64")),
            arm64: cfg!(all(target_os = "windows", target_arch = "aarch64")),
            has_custom_resolution: true,
            is_demo_user: false,
        }
    }
}

/// Avalia regras no formato do launcher do Minecraft (`rules` + `features`).
///
/// * Sem `rules` => permitido.
/// * Com `rules` => comeca negado; a ultima regra que casar decide.
/// * `os.name`: casa com o SO atual (`windows`, `osx`, `linux`).
/// * `os.arch`: casa com `x86` (32 bits) ou `x64`/`arm64` (conforme const).
/// * `features`: `has_custom_resolution` ligada no host; demo/quick_play
///   desligadas.
pub fn rules_allow(rules: Option<&[Value]>, features: &FeatureSet) -> bool {
    let Some(rules) = rules else {
        return true;
    };
    let mut allowed = false;
    for rule in rules {
        let action = rule.get("action").and_then(|a| a.as_str()).unwrap_or("allow");
        if rule_matches(rule, features) {
            allowed = action == "allow";
        }
    }
    allowed
}

fn rule_matches(rule: &Value, features: &FeatureSet) -> bool {
    if let Some(os) = rule.get("os") {
        if let Some(name) = os.get("name").and_then(|n| n.as_str()) {
            let current = if features.windows {
                "windows"
            } else if cfg!(target_os = "macos") {
                "osx"
            } else {
                "linux"
            };
            if name != current {
                return false;
            }
        }
        if let Some(arch) = os.get("arch").and_then(|a| a.as_str()) {
            let matches_arch = match arch {
                "x86" => !features.x64 && !features.arm64,
                "x64" => features.x64,
                "arm64" => features.arm64,
                _ => false,
            };
            if !matches_arch {
                return false;
            }
        }
    }
    if let Some(features_rule) = rule.get("features") {
        if let Some(obj) = features_rule.as_object() {
            for (key, want) in obj {
                let want = want.as_bool().unwrap_or(false);
                let have = match key.as_str() {
                    "has_custom_resolution" => features.has_custom_resolution,
                    "is_demo_user" => features.is_demo_user,
                    _ => false,
                };
                if have != want {
                    return false;
                }
            }
        }
    }
    true
}

/// Se a biblioteca e aplicavel neste SO/arquitetura.
///
/// Alem das `rules`, os jars nativos trazem a arquitetura no classifier do
/// nome (`:natives-windows`, `:natives-windows-x86`,
/// `:natives-windows-arm64`). O JSON 1.20.1 nao declara `os.arch`, entao o
/// classifier e o unico filtro: sem isso um host x64 extrairia tambem as DLLs
/// 32-bit (x86) e arm64, que sobrescrevem as x64 (o LWJGL morre com
/// `Can't load IA 32-bit .dll on a AMD 64-bit platform`).
pub fn library_applies(lib: &Value, features: &FeatureSet) -> bool {
    let rules = lib.get("rules").and_then(|r| r.as_array()).map(|v| v.as_slice());
    if !rules_allow(rules, features) {
        return false;
    }
    if let Some(natives) = lib.get("natives").and_then(|n| n.as_object()) {
        // Formato antigo: `natives: {windows: "natives-windows-${arch}"}`.
        let key = if features.windows {
            "windows"
        } else if cfg!(target_os = "macos") {
            "osx"
        } else {
            "linux"
        };
        return natives.contains_key(key);
    }
    !native_classifier_arch_mismatch(lib, features)
}

/// `true` quando o classifier `natives-<os>-<arch>` pede outra arquitetura.
fn native_classifier_arch_mismatch(lib: &Value, features: &FeatureSet) -> bool {
    let name = lib.get("name").and_then(|n| n.as_str()).unwrap_or("");
    let lower = name.to_ascii_lowercase();
    let Some(idx) = lower.rfind(":natives-") else {
        return false;
    };
    let classifier = &lower[idx + ":natives-".len()..];
    let wants_arm64 = classifier.contains("-arm64");
    let wants_x86 = classifier.ends_with("-x86") || classifier == "x86" || classifier.ends_with("-x86_64");
    let host_arm64 = features.arm64;
    let host_x86 = !features.x64 && !features.arm64;
    if wants_arm64 {
        return !host_arm64;
    }
    if wants_x86 {
        return !host_x86;
    }
    // Sem sufixo (x64 generico): vale so para hosts x64.
    !features.x64
}

/// Classifica uma lib `:natives-windows` (jar so com DLLs) do JSON da Mojang.
pub fn is_native_library(lib: &Value) -> bool {
    let name = lib.get("name").and_then(|n| n.as_str()).unwrap_or("");
    let lower = name.to_ascii_lowercase();
    lower.contains(":natives-")
        && lib
            .get("downloads")
            .and_then(|d| d.get("classifiers"))
            .is_none()
}

/// Versao do Java exigida declarada no JSON (`javaVersion.majorVersion`).
pub fn required_java_major(profile: &Value, vanilla: &Value) -> u32 {
    profile
        .get("javaVersion")
        .or_else(|| vanilla.get("javaVersion"))
        .and_then(|j| j.get("majorVersion"))
        .and_then(|v| v.as_u64())
        .unwrap_or(17) as u32
}

/// Pasta de natives do perfil (criada/extraida perto dos JSONs).
pub fn natives_dir_for(mc_dir: &Path, version_id: &str) -> PathBuf {
    mc_dir.join("versions").join(version_id).join("natives")
}

/// Extrai todas as DLLs dos jars nativos para `natives_dir`, sobrescrevendo
/// as existentes. Devolve quantos arquivos foram extraidos.
pub fn extract_natives(native_jars: &[PathBuf], natives_dir: &Path) -> Result<usize, JavaLaunchError> {
    std::fs::create_dir_all(natives_dir).map_err(|e| {
        err(
            format!(
                "nao foi possivel criar a pasta de natives '{}': {}",
                natives_dir.display(),
                e
            ),
            "",
        )
    })?;
    let mut extracted = 0usize;
    for jar in native_jars {
        let file = std::fs::File::open(jar).map_err(|e| {
            err(
                format!("nao foi possivel abrir o jar nativo '{}': {}", jar.display(), e),
                "Reinstale a versao para restaurar as bibliotecas.",
            )
        })?;
        let mut archive = zip::ZipArchive::new(file).map_err(|e| {
            err(
                format!("jar nativo invalido '{}': {}", jar.display(), e),
                "Reinstale a versao para restaurar as bibliotecas.",
            )
        })?;
        for i in 0..archive.len() {
            let mut entry = match archive.by_index(i) {
                Ok(e) => e,
                Err(_) => continue,
            };
            let name = entry.name().to_string();
            let is_lib = name.ends_with(".dll") || name.ends_with(".so") || name.ends_with(".dylib");
            if !is_lib {
                continue;
            }
            let file_name = Path::new(&name)
                .file_name()
                .map(|n| n.to_string_lossy().to_string())
                .unwrap_or_default();
            if file_name.is_empty() {
                continue;
            }
            let target = natives_dir.join(&file_name);
            let mut out = std::fs::File::create(&target).map_err(|e| {
                err(
                    format!(
                        "nao foi possivel escrever o nativo '{}': {}",
                        target.display(),
                        e
                    ),
                    "Feche qualquer Minecraft aberto que possa estar usando essa pasta.",
                )
            })?;
            std::io::copy(&mut entry, &mut out).map_err(|e| {
                err(format!("falha ao extrair '{}': {}", file_name, e), "")
            })?;
            extracted += 1;
        }
    }
    Ok(extracted)
}

/// Substitui `${...}` pelos valores do mapa. Placeholders desconhecidos ficam
/// intactos (o caller decide o que remover).
fn substitute(template: &str, vars: &[(String, String)]) -> String {
    if !template.contains("${") {
        return template.to_string();
    }
    let mut out = template.to_string();
    for (key, value) in vars {
        let needle = format!("${{{}}}", key);
        if out.contains(&needle) {
            out = out.replace(&needle, value);
        }
    }
    out
}

/// Valores de substituicao padrao para argumentos de jogo/JVM.
pub fn base_vars(
    mc_dir: &Path,
    version_id: &str,
    username: &str,
    uuid: &str,
    access_token: &str,
) -> Vec<(String, String)> {
    vec![
        ("auth_player_name".to_string(), username.to_string()),
        ("version_name".to_string(), version_id.to_string()),
        ("version_type".to_string(), "Horizons".to_string()),
        ("game_directory".to_string(), mc_dir.display().to_string()),
        ("assets_root".to_string(), mc_dir.join("assets").display().to_string()),
        ("assets_index_name".to_string(), String::new()),
        ("auth_uuid".to_string(), uuid.to_string()),
        ("auth_access_token".to_string(), access_token.to_string()),
        ("auth_session".to_string(), format!("token:{}:{}", access_token, uuid)),
        ("auth_player_uuid".to_string(), uuid.to_string()),
        ("user_type".to_string(), "legacy".to_string()),
        ("user_properties".to_string(), "{}".to_string()),
        ("clientid".to_string(), "0".to_string()),
        ("auth_xuid".to_string(), "0".to_string()),
        ("launcher_name".to_string(), "Horizons".to_string()),
        ("launcher_version".to_string(), env!("CARGO_PKG_VERSION").to_string()),
        ("natives_directory".to_string(), String::new()),
        ("classpath".to_string(), String::new()),
        // Placeholders usados pelo perfil Forge (BootstrapLauncher/module path).
        ("library_directory".to_string(), mc_dir.join("libraries").display().to_string()),
        (
            "classpath_separator".to_string(),
            if cfg!(windows) { ";" } else { ":" }.to_string(),
        ),
        // O JSON vanilla inclui `--width ${resolution_width} --height
        // ${resolution_height}` quando `has_custom_resolution` esta ligada;
        // sem valores, os tokens viram flags orfas e o jogo morre com
        // `Option height requires an argument`.
        ("resolution_width".to_string(), "854".to_string()),
        ("resolution_height".to_string(), "480".to_string()),
    ]
}

/// Expande `arguments.game` (strings + objetos com `rules`/`value`) em uma
/// lista de argumentos. Entradas com placeholder nao resolvido sao
/// descartadas; `--demo`, `--quickPlay*` e `--width/--height` ficam de fora
/// conforme as `features` estao desligadas.
pub fn expand_game_arguments(
    args: &[Value],
    features: &FeatureSet,
    vars: &[(String, String)],
) -> Vec<String> {
    let mut out = Vec::new();
    for entry in args {
        if let Some(s) = entry.as_str() {
            push_substituted(&mut out, s, vars);
            continue;
        }
        let Some(obj) = entry.as_object() else {
            continue;
        };
        let rules = obj.get("rules").and_then(|r| r.as_array());
        let rules_slice = rules.map(|v| v.as_slice());
        if !rules_allow(rules_slice, features) {
            continue;
        }
        match obj.get("value") {
            Some(Value::String(s)) => push_substituted(&mut out, s, vars),
            Some(Value::Array(items)) => {
                for item in items {
                    if let Some(s) = item.as_str() {
                        push_substituted(&mut out, s, vars);
                    }
                }
            }
            _ => {}
        }
    }
    out
}

fn push_substituted(out: &mut Vec<String>, template: &str, vars: &[(String, String)]) {
    let value = substitute(template, vars);
    if value.is_empty() {
        return;
    }
    if value.contains("${") {
        for token in value.split_whitespace() {
            if !token.contains("${") && !token.is_empty() {
                out.push(token.to_string());
            }
        }
        return;
    }
    out.push(value);
}

/// Configuracao do usuario para montar o plano de lancamento.
#[derive(Debug, Clone)]
pub struct LaunchOptions {
    /// Nome de usuario offline (o jogo so sobe em modo offline para este perfil).
    pub username: String,
    /// UUID offline (32 hex com o nibble de versao 3).
    pub uuid: String,
    /// Token fake/offline (`0` para contas offline).
    pub access_token: String,
    /// Memoria maxima (MiB). `None` usa 2048.
    pub max_memory_mb: Option<u32>,
    /// Resolucao desejada (largura, altura).
    pub resolution: Option<(u32, u32)>,
}

impl Default for LaunchOptions {
    fn default() -> Self {
        LaunchOptions {
            username: "Player".to_string(),
            uuid: offline_uuid("Player"),
            access_token: "0".to_string(),
            max_memory_mb: None,
            resolution: None,
        }
    }
}

/// UUID offline deterministico e estavel, igual ao do launcher oficial e do
/// servidor dedicado: MD5 de `OfflinePlayer:<nome>`, com versao 3 e variante
/// RFC 4122 (10xx), formatado `8-4-4-4-12` em hex minusculo.
pub fn offline_uuid(name: &str) -> String {
    let input = format!("OfflinePlayer:{}", name);
    let digest = md5::digest(input.as_bytes());
    let mut bytes = digest;
    // Versao 3 (UUID v3): nibble alto do byte 6 vira 3.
    bytes[6] = (bytes[6] & 0x0f) | 0x30;
    // Variante RFC 4122 (10xx): os dois bits altos do byte 8 viram 10.
    bytes[8] = (bytes[8] & 0x3f) | 0x80;
    format!(
        "{:02x}{:02x}{:02x}{:02x}-{:02x}{:02x}-{:02x}{:02x}-{:02x}{:02x}-{:02x}{:02x}{:02x}{:02x}{:02x}{:02x}",
        bytes[0], bytes[1], bytes[2], bytes[3],
        bytes[4], bytes[5],
        bytes[6], bytes[7],
        bytes[8], bytes[9],
        bytes[10], bytes[11], bytes[12], bytes[13], bytes[14], bytes[15]
    )
}

/// MD5 (RFC 1321) minimo, so para derivar o UUID offline.
mod md5 {
    const K: [u32; 64] = [
        0xd76aa478, 0xe8c7b756, 0x242070db, 0xc1bdceee, 0xf57c0faf, 0x4787c62a, 0xa8304613,
        0xfd469501, 0x698098d8, 0x8b44f7af, 0xffff5bb1, 0x895cd7be, 0x6b901122, 0xfd987193,
        0xa679438e, 0x49b40821, 0xf61e2562, 0xc040b340, 0x265e5a51, 0xe9b6c7aa, 0xd62f105d,
        0x02441453, 0xd8a1e681, 0xe7d3fbc8, 0x21e1cde6, 0xc33707d6, 0xf4d50d87, 0x455a14ed,
        0xa9e3e905, 0xfcefa3f8, 0x676f02d9, 0x8d2a4c8a, 0xfffa3942, 0x8771f681, 0x6d9d6122,
        0xfde5380c, 0xa4beea44, 0x4bdecfa9, 0xf6bb4b60, 0xbebfbc70, 0x289b7ec6, 0xeaa127fa,
        0xd4ef3085, 0x04881d05, 0xd9d4d039, 0xe6db99e5, 0x1fa27cf8, 0xc4ac5665, 0xf4292244,
        0x432aff97, 0xab9423a7, 0xfc93a039, 0x655b59c3, 0x8f0ccc92, 0xffeff47d, 0x85845dd1,
        0x6fa87e4f, 0xfe2ce6e0, 0xa3014314, 0x4e0811a1, 0xf7537e82, 0xbd3af235, 0x2ad7d2bb,
        0xeb86d391,
    ];
    pub fn digest(input: &[u8]) -> [u8; 16] {
        // Deslocamentos por rodada da RFC 1321: 16 passos de cada grupo.
        let shifts: [u32; 64] = {
            let mut s = [0u32; 64];
            let groups = [
                (7u32, 12u32, 17u32, 22u32),
                (5, 9, 14, 20),
                (4, 11, 16, 23),
                (6, 10, 15, 21),
            ];
            for (group, step) in groups.iter().enumerate() {
                let base = group * 16;
                for i in 0..16 {
                    s[base + i] = match i % 4 {
                        0 => step.0,
                        1 => step.1,
                        2 => step.2,
                        _ => step.3,
                    };
                }
            }
            s
        };
        let mut a: u32 = 0x67452301;
        let mut b: u32 = 0xefcdab89;
        let mut c: u32 = 0x98badcfe;
        let mut d: u32 = 0x10325476;

        // Padding: 0x80, zeros, comprimento em bits little-endian no fim.
        let mut msg = input.to_vec();
        let bit_len = (input.len() as u64).wrapping_mul(8);
        msg.push(0x80);
        while msg.len() % 64 != 56 {
            msg.push(0);
        }
        msg.extend_from_slice(&bit_len.to_le_bytes());

        for chunk in msg.chunks_exact(64) {
            let mut m = [0u32; 16];
            for (i, word) in m.iter_mut().enumerate() {
                *word = u32::from_le_bytes([
                    chunk[i * 4],
                    chunk[i * 4 + 1],
                    chunk[i * 4 + 2],
                    chunk[i * 4 + 3],
                ]);
            }
            let (mut aa, mut bb, mut cc, mut dd) = (a, b, c, d);
            for i in 0..64 {
                let (f, g) = match i {
                    0..=15 => ((bb & cc) | (!bb & dd), i),
                    16..=31 => ((dd & bb) | (!dd & cc), (5 * i + 1) % 16),
                    32..=47 => (bb ^ cc ^ dd, (3 * i + 5) % 16),
                    _ => (cc ^ (bb | !dd), (7 * i) % 16),
                };
                // Rotacao classica: (a, b, c, d) <- (d, b + rotl(a+f+K+m, s), b, c)
                let sum = aa
                    .wrapping_add(f)
                    .wrapping_add(K[i])
                    .wrapping_add(m[g]);
                let new_b = bb.wrapping_add(sum.rotate_left(shifts[i]));
                let old_d = dd;
                dd = cc;
                cc = bb;
                aa = old_d;
                bb = new_b;
            }
            a = a.wrapping_add(aa);
            b = b.wrapping_add(bb);
            c = c.wrapping_add(cc);
            d = d.wrapping_add(dd);
        }

        let mut out = [0u8; 16];
        out[0..4].copy_from_slice(&a.to_le_bytes());
        out[4..8].copy_from_slice(&b.to_le_bytes());
        out[8..12].copy_from_slice(&c.to_le_bytes());
        out[12..16].copy_from_slice(&d.to_le_bytes());
        out
    }
}

/// Monta o plano completo de lancamento do Minecraft Java.
///
/// Puro (sem rede): toda a informacao vem dos JSONs/arquivos em `mc_dir`.
/// Os jars faltantes sao reportados de forma agregada (ate 5 nomes).
pub fn build_launch_plan(
    mc_dir: &Path,
    version_id: &str,
    opts: &LaunchOptions,
) -> Result<LaunchPlan, JavaLaunchError> {
    let (profile, vanilla) = load_version_jsons(mc_dir, version_id)?;
    let features = FeatureSet::host();
    let is_profile = profile != vanilla;

    // Main class: o perfil (Fabric/Forge) sobrepoe a vanilla.
    let main_class = profile
        .get("mainClass")
        .and_then(|v| v.as_str())
        .or_else(|| vanilla.get("mainClass").and_then(|v| v.as_str()))
        .unwrap_or("net.minecraft.client.main.Main")
        .to_string();

    // Classpath: libs da vanilla + libs do perfil, na ordem de resolve.
    let mut classpath: Vec<PathBuf> = Vec::new();
    let mut seen: HashSet<String> = HashSet::new();
    let mut missing: Vec<String> = Vec::new();
    let mut native_jars: Vec<PathBuf> = Vec::new();
    let libraries_dir = mc_dir.join("libraries");

    for json in [&vanilla, &profile] {
        let Some(libs) = json.get("libraries").and_then(|v| v.as_array()) else {
            continue;
        };
        for lib in libs {
            if !library_applies(lib, &features) {
                continue;
            }
            let Some(rel) = library_rel_path(lib) else {
                continue;
            };
            let abs = libraries_dir.join(rel.replace('/', std::path::MAIN_SEPARATOR_STR));
            if is_native_library(lib) {
                if !abs.is_file() {
                    missing.push(rel);
                    continue;
                }
                native_jars.push(abs);
                continue;
            }
            if !seen.insert(abs.to_string_lossy().to_string()) {
                continue;
            }
            if abs.is_file() {
                classpath.push(abs);
            } else {
                missing.push(rel);
            }
        }
    }

    // Jar do jogo (classes do Minecraft) vai por ultimo. Perfis Fabric/Quilt
    // nao tem jar proprio: o jar de classes e o da versao vanilla herdada.
    let inherited_id = vanilla_id(&profile, version_id);
    let jar_version: String = vanilla
        .get("jar")
        .and_then(|v| v.as_str())
        .filter(|s| !s.is_empty())
        .map(|s| s.to_string())
        .unwrap_or_else(|| {
            if is_profile {
                inherited_id.clone()
            } else {
                version_id.to_string()
            }
        });
    let game_jar = game_jar_path(mc_dir, &jar_version, &vanilla);
    let game_jar_name = game_jar
        .file_name()
        .and_then(|n| n.to_str())
        .unwrap_or_default()
        .to_string();
    if game_jar.is_file() {
        let s = game_jar.to_string_lossy().to_string();
        if seen.insert(s) {
            classpath.push(game_jar);
        }
    } else {
        missing.push(format!("versions/{}/{}.jar", jar_version, jar_version));
    }

    if !missing.is_empty() {
        let shown: Vec<String> = missing.iter().take(5).cloned().collect();
        let extra = if missing.len() > 5 {
            format!(" (+{} outros)", missing.len() - 5)
        } else {
            String::new()
        };
        return Err(err(
            format!(
                "instalacao incompleta para '{}': {} arquivo(s) faltando: {}{}",
                version_id,
                missing.len(),
                shown.join(", "),
                extra
            ),
            format!(
                "Reinstale a versao em '{}' pelo instalador de versoes do Horizons \
                 (assets/libraries do Mojang).",
                mc_dir.display()
            ),
        ));
    }

    // Assets: precisa do index.
    let asset_index_id = vanilla
        .get("assetIndex")
        .and_then(|a| a.get("id"))
        .and_then(|v| v.as_str())
        .unwrap_or("legacy")
        .to_string();
    let index_path = mc_dir
        .join("assets")
        .join("indexes")
        .join(format!("{}.json", asset_index_id));
    if !index_path.is_file() {
        return Err(err(
            format!(
                "asset index '{}' ausente em '{}'",
                asset_index_id, index_path.display()
            ),
            "Os assets da versao nao foram baixados; rode a instalacao de assets do Horizons.",
        ));
    }

    // Natives: extrai DLLs dos jars nativos para versions/<id>/natives.
    let natives_dir = natives_dir_for(mc_dir, version_id);
    if is_windows_now() || !native_jars.is_empty() {
        extract_natives(&native_jars, &natives_dir)?;
    }

    // Variaveis de substituicao.
    let mut vars = base_vars(mc_dir, version_id, &opts.username, &opts.uuid, &opts.access_token);
    let set_var = |vars: &mut Vec<(String, String)>, key: &str, value: String| {
        if let Some(slot) = vars.iter_mut().find(|(k, _)| k == key) {
            slot.1 = value;
        } else {
            vars.push((key.to_string(), value));
        }
    };
    set_var(&mut vars, "assets_index_name", asset_index_id);
    set_var(&mut vars, "natives_directory", natives_dir.display().to_string());
    let cp_sep = if cfg!(windows) { ";" } else { ":" };
    let classpath_joined = classpath
        .iter()
        .map(|p| p.display().to_string())
        .collect::<Vec<_>>()
        .join(cp_sep);
    set_var(&mut vars, "classpath", classpath_joined.clone());
    if let Some((w, h)) = opts.resolution {
        set_var(&mut vars, "resolution_width", w.to_string());
        set_var(&mut vars, "resolution_height", h.to_string());
    }

    // Argumentos de jogo: os do perfil (quando ha) seguidos dos da vanilla.
    let mut game_args: Vec<String> = Vec::new();
    let sources: Vec<&Value> = if is_profile {
        vec![&profile, &vanilla]
    } else {
        vec![&vanilla]
    };
    for json in sources {
        let Some(args) = json
            .get("arguments")
            .and_then(|a| a.get("game"))
            .and_then(|g| g.as_array())
        else {
            continue;
        };
        game_args.extend(expand_game_arguments(args, &features, &vars));
    }

    // `--width/--height` quando o usuario escolheu resolucao.
    if let Some((w, h)) = opts.resolution {
        let mut with_res: Vec<String> = Vec::new();
        let mut i = 0;
        while i < game_args.len() {
            if game_args[i] == "--width" || game_args[i] == "--height" {
                i += 2;
                continue;
            }
            with_res.push(game_args[i].clone());
            i += 1;
        }
        with_res.push("--width".to_string());
        with_res.push(w.to_string());
        with_res.push("--height".to_string());
        with_res.push(h.to_string());
        game_args = with_res;
    }

    // Argumentos da JVM: perfil + vanilla, com classpath/natives resolvidos.
    let heap = opts.max_memory_mb.unwrap_or(2048);
    let mut jvm_args: Vec<String> = vec![
        format!("-Xms{}M", heap.min(512).max(128)),
        format!("-Xmx{}M", heap.max(256)),
        "-XX:+UnlockExperimentalVMOptions".to_string(),
        "-XX:+UseG1GC".to_string(),
        "-Dminecraft.launcher.brand=Horizons".to_string(),
    ];
    let mut cp_added = false;
    // Flags JVM que esperam um valor que ocupa um (ou mais, no caso de -p)
    // tokens seguintes. Sem esse agrupamento o loop trataria o valor como
    // token avulso e o `dedup` descartaria repetidos (`--add-opens`/`-cp`),
    // deixando o operando orfao que o java interpreta como classe principal.
    // Ex.: Forge tem `--add-opens java.base/java.util.jar=cpw.mods.securejarhandler`.
    const JVM_VALUE_FLAGS: &[&str] = &[
        "-p",
        "--module-path",
        "--upgrade-module-path",
        "--add-modules",
        "--add-opens",
        "--add-exports",
        "--add-reads",
        "--add-opens-ignore-module",
        "--enable-native-access",
        "-javaagent",
        "-agentpath",
        "-agentlib",
        "-D",
        "-Xbootclasspath",
        "-Xbootclasspath/a",
        "-Xbootclasspath/p",
    ];
    let jvm_sources: Vec<&Value> = if is_profile {
        vec![&profile, &vanilla]
    } else {
        vec![&vanilla]
    };
    let mut pending_flag: Option<String> = None;
    for json in jvm_sources {
        let Some(args) = json
            .get("arguments")
            .and_then(|a| a.get("jvm"))
            .and_then(|j| j.as_array())
        else {
            continue;
        };
        for entry in args {
            let mut templates: Vec<String> = Vec::new();
            match entry {
                Value::String(s) => templates.push(s.clone()),
                Value::Object(obj) => {
                    let rules = obj.get("rules").and_then(|r| r.as_array());
                    if !rules_allow(rules.map(|v| v.as_slice()), &features) {
                        continue;
                    }
                    match obj.get("value") {
                        Some(Value::String(s)) => templates.push(s.clone()),
                        Some(Value::Array(items)) => {
                            for it in items {
                                if let Some(s) = it.as_str() {
                                    templates.push(s.to_string());
                                }
                            }
                        }
                        _ => {}
                    }
                }
                _ => {}
            }
            // `-DFabricMcEmu= net.minecraft.client.main.Main` (Fabric) e um
            // unico argumento com espaco dentro do valor: nunca dividir um
            // template `-D...` (o espaco separaria a propriedade de um token
            // solto que o java interpretaria como classe principal).
            // `-Xss1M`, `-XX:+foo` e afins sao um unico token por template.
            // Um template com a flag + operando separados por espaco (ex.:
            // `--add-opens x=y`) vira varios tokens.
            let mut tokens: Vec<String> = Vec::new();
            for t in templates {
                let expanded = substitute(&t, &vars);
                if expanded.is_empty() || expanded.contains("${") {
                    continue;
                }
                if expanded.starts_with("-D") {
                    tokens.push(expanded.trim().to_string());
                    continue;
                }
                for part in expanded.split_whitespace() {
                    tokens.push(part.to_string());
                }
            }
            for t in tokens {
                if t == "-cp" || t == "-classpath" {
                    pending_flag = None;
                    if cp_added {
                        continue;
                    }
                    cp_added = true;
                    jvm_args.push(t);
                    jvm_args.push(classpath_joined.clone());
                    continue;
                }
                if let Some(flag) = pending_flag.take() {
                    if flag == "-p" || flag == "--module-path" || flag == "--upgrade-module-path" {
                        if t == classpath_joined || (cp_added && t == "${classpath}") {
                            continue;
                        }
                    }
                    jvm_args.push(flag);
                    jvm_args.push(t);
                    continue;
                }
                if JVM_VALUE_FLAGS.contains(&t.as_str()) {
                    pending_flag = Some(t);
                    continue;
                }
                // Em alguns JSONs (1.20.1) o classpath aparece como `-cp` e,
                // logo depois, um token avulso `${classpath}` (ou o valor
                // expandido). Depois de `-cp` esse token nao pode ser
                // repetido (viraria a classe principal).
                if cp_added && t == classpath_joined {
                    continue;
                }
                if !jvm_args.contains(&t) {
                    jvm_args.push(t);
                }
            }
        }
    }
    if let Some(flag) = pending_flag.take() {
        return Err(err(
            format!("argumento JVM '{}' sem valor no perfil '{}'", flag, version_id),
            "O perfil pode ter sido gerado para outra versao; reinstale o loader.",
        ));
    }
    if !cp_added {
        jvm_args.push("-cp".to_string());
        jvm_args.push(classpath_joined.clone());
    }
    // Forge: o BootstrapLauncher transforma cada jar do classpath em modulo
    // automatico, exceto os que casam com um prefixo de `-DignoreList`. O
    // perfil Forge espera que o jar vanilla esteja em
    // `versions/<id-forge>/<id-forge>.jar` (nome coberto por `ignoreList`),
    // mas aqui o jar vanilla herdado fica em `versions/1.20.1/1.20.1.jar` e
    // viraria o modulo `_1._20._1`, conflitando com o modulo `minecraft` (srg
    // + extra) nas packages `com.mojang.blaze3d.systems`/`net.minecraft.obfuscate`.
    // Sem o ignoreList o Forge morre em `ResolutionException`.
    if let Some(ignore) = jvm_args
        .iter_mut()
        .find(|a| a.starts_with("-DignoreList="))
    {
        if !game_jar_name.is_empty() {
            let list = &ignore["-DignoreList=".len()..];
            let already = list
                .split(',')
                .filter(|e| !e.is_empty())
                .any(|entry| game_jar_name.starts_with(entry));
            if !already {
                ignore.push(',');
                ignore.push_str(&game_jar_name);
            }
        }
    }
    let lib_path = natives_dir.display().to_string();
    for (switch, prop) in [
        ("-Djava.library.path=", format!("-Djava.library.path={}", lib_path)),
        ("-Dorg.lwjgl.librarypath=", format!("-Dorg.lwjgl.librarypath={}", lib_path)),
        ("-Djna.tmpdir=", format!("-Djna.tmpdir={}", lib_path)),
        (
            "-Dorg.lwjgl.system.SharedLibraryExtractPath=",
            format!("-Dorg.lwjgl.system.SharedLibraryExtractPath={}", lib_path),
        ),
        ("-Dio.netty.native.workdir=", format!("-Dio.netty.native.workdir={}", lib_path)),
        ("-Dminecraft.launcher.version=", format!("-Dminecraft.launcher.version={}", env!("CARGO_PKG_VERSION"))),
    ] {
        if !jvm_args.iter().any(|a| a.starts_with(switch)) {
            jvm_args.push(prop);
        }
    }

    // Uma flag de opcao sem operando (ex.: `-p` isolado) derruba o Java antes
    // do jogo iniciar. Acontece quando o JSON do perfil usa um placeholder
    // que o planner nao define (ex.: Forge com indice de modulo proprio).
    for flag in ["-p", "--module-path", "-cp", "-classpath"] {
        if jvm_args.iter().any(|a| a == flag) {
            let pos = jvm_args.iter().position(|a| a == flag).unwrap();
            if jvm_args.get(pos + 1).map(|v| v.is_empty()).unwrap_or(true) {
                return Err(err(
                    format!("argumento JVM '{}' sem valor no perfil '{}'", flag, version_id),
                    "O perfil pode ter sido gerado para outra versao; reinstale o loader.",
                ));
            }
        }
    }
    // Tokens com placeholder nao resolvido nao devem chegar ao java.
    if jvm_args.iter().any(|a| a.contains("${")) || game_args.iter().any(|a| a.contains("${")) {
        return Err(err(
            format!("perfil '{}' tem argumentos com placeholders nao resolvidos", version_id),
            "O perfil do loader nao e compativel com este launcher; reinstale o loader.",
        ));
    }

    Ok(LaunchPlan {
        version_id: version_id.to_string(),
        main_class,
        classpath,
        natives_dir,
        game_args,
        jvm_args,
        game_dir: mc_dir.to_path_buf(),
    })
}

fn is_windows_now() -> bool {
    cfg!(target_os = "windows")
}

/// Resolve o executavel `java` para o Minecraft.
///
/// Ordem: `explicit` (settings) > `HORIZONS_JAVA` > `java` do PATH > runtimes
/// conhecidos (`%APPDATA%\sklauncher\jre\bin\javaw.exe`, Java runtime do
/// launcher oficial, scoop `adoptium*`, `C:\Program Files\Eclipse Adoptium\*`).
pub fn resolve_java_minecraft(explicit: Option<&str>) -> Result<PathBuf, JavaLaunchError> {
    if let Some(p) = explicit.filter(|s| !s.trim().is_empty()) {
        let path = PathBuf::from(p);
        if path.is_file() {
            return Ok(path);
        }
        return Err(err(
            format!("executavel Java configurado nao existe: '{}'", p),
            "Ajuste HORIZONS_JAVA ou instale um JDK 17+.",
        ));
    }
    if let Some(env_java) = std::env::var_os("HORIZONS_JAVA") {
        if !env_java.is_empty() {
            let path = PathBuf::from(&env_java);
            if path.is_file() {
                return Ok(path);
            }
        }
    }
    if let Ok(path) = which("java") {
        return Ok(path);
    }
    let mut candidates: Vec<PathBuf> = Vec::new();
    if let Some(appdata) = std::env::var_os("APPDATA") {
        let base = PathBuf::from(appdata);
        candidates.push(base.join("sklauncher").join("jre").join("bin").join("javaw.exe"));
        candidates.push(
            base.join(".minecraft")
                .join("runtime")
                .join("java-runtime-gamma")
                .join("windows-x64")
                .join("java-runtime-gamma")
                .join("bin")
                .join("javaw.exe"),
        );
    }
    if let Some(local) = std::env::var_os("LOCALAPPDATA") {
        let scoop = PathBuf::from(&local).join("Programs");
        if let Ok(entries) = std::fs::read_dir(&scoop) {
            for entry in entries.flatten() {
                let p = entry.path();
                if let Some(name) = p.file_name().and_then(|n| n.to_str()) {
                    if name.to_ascii_lowercase().starts_with("adoptium") {
                        candidates.push(p.join("bin").join("javaw.exe"));
                    }
                }
            }
        }
    }
    let program_files = std::env::var_os("ProgramFiles")
        .map(PathBuf::from)
        .unwrap_or_else(|| PathBuf::from("C:\\Program Files"));
    let adoptium = program_files.join("Eclipse Adoptium");
    if let Ok(entries) = std::fs::read_dir(&adoptium) {
        for entry in entries.flatten() {
            candidates.push(entry.path().join("bin").join("javaw.exe"));
        }
    }
    if let Some(found) = candidates.into_iter().find(|p| p.is_file()) {
        return Ok(found);
    }
    Err(err(
        "executavel 'java' (17+) nao encontrado".to_string(),
        "Instale um JDK 17 ou superior (Eclipse Temurin) e garanta que 'java -version' \
         funcione no terminal, ou defina HORIZONS_JAVA.",
    ))
}

/// Procura um executavel no PATH (Windows: usa PATHEXT).
fn which(program: &str) -> Result<PathBuf, ()> {
    let path_var = std::env::var_os("PATH").unwrap_or_default();
    let exts: Vec<String> = if cfg!(windows) {
        let pathext = std::env::var("PATHEXT").unwrap_or_else(|_| ".EXE;.CMD;.BAT;.COM".to_string());
        let mut v = vec![String::new()];
        v.extend(pathext.split(';').map(|s| s.to_ascii_lowercase()));
        v
    } else {
        vec![String::new()]
    };
    for dir in std::env::split_paths(&path_var) {
        for ext in &exts {
            let candidate = if ext.is_empty() {
                dir.join(program)
            } else {
                dir.join(format!("{}{}", program, ext))
            };
            if candidate.is_file() {
                return Ok(candidate);
            }
        }
    }
    Err(())
}

#[cfg(test)]
mod tests {
    use super::*;

    fn temp_dir(tag: &str) -> PathBuf {
        let dir = std::env::temp_dir().join(format!(
            "horizons-java-mc-{}-{}",
            tag,
            std::process::id()
        ));
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(&dir).unwrap();
        dir
    }

    fn host_features() -> FeatureSet {
        FeatureSet {
            windows: true,
            x64: true,
            arm64: false,
            has_custom_resolution: true,
            is_demo_user: false,
        }
    }

    fn write_jar(path: &Path) {
        std::fs::create_dir_all(path.parent().unwrap()).unwrap();
        let mut z = zip::ZipWriter::new(std::fs::File::create(path).unwrap());
        z.start_file("META-INF/MANIFEST.MF", zip::write::FileOptions::default())
            .unwrap();
        use std::io::Write;
        z.write_all(b"Manifest-Version: 1.0\n").unwrap();
        z.finish().unwrap();
    }

    #[test]
    fn native_classifier_matches_host_architecture() {
        let host = FeatureSet {
            windows: true,
            x64: true,
            arm64: false,
            has_custom_resolution: true,
            is_demo_user: false,
        };
        let lib = |name: &str| serde_json::json!({"name": name});
        assert!(library_applies(&lib("org.lwjgl:lwjgl:3.3.1:natives-windows"), &host));
        assert!(!library_applies(&lib("org.lwjgl:lwjgl:3.3.1:natives-windows-x86"), &host));
        assert!(!library_applies(&lib("org.lwjgl:lwjgl:3.3.1:natives-windows-arm64"), &host));
        assert!(library_applies(&lib("org.lwjgl:lwjgl:3.3.1"), &host));
        // Host 32 bits aceita o jar x86, nao o x64 generico.
        let host32 = FeatureSet { x64: false, arm64: false, ..host.clone() };
        assert!(library_applies(&lib("org.lwjgl:lwjgl:3.3.1:natives-windows-x86"), &host32));
        assert!(!library_applies(&lib("org.lwjgl:lwjgl:3.3.1:natives-windows"), &host32));
        // Host arm64 aceita o jar arm64, nao o x64.
        let hostarm = FeatureSet { x64: false, arm64: true, ..host };
        assert!(library_applies(&lib("org.lwjgl:lwjgl:3.3.1:natives-windows-arm64"), &hostarm));
        assert!(!library_applies(&lib("org.lwjgl:lwjgl:3.3.1:natives-windows"), &hostarm));
    }

    #[test]
    fn maven_coordinates_to_path_handles_classifier() {
        assert_eq!(
            maven_coordinates_to_path("org.ow2.asm:asm:9.10.1").as_deref(),
            Some("org/ow2/asm/asm/9.10.1/asm-9.10.1.jar")
        );
        assert_eq!(
            maven_coordinates_to_path("org.lwjgl:lwjgl:3.3.1:natives-windows").as_deref(),
            Some("org/lwjgl/lwjgl/3.3.1/lwjgl-3.3.1-natives-windows.jar")
        );
        assert_eq!(maven_coordinates_to_path("bad"), None);
    }

    #[test]
    fn rules_respect_os_and_features() {
        let link_win = serde_json::json!([{"action":"allow","os":{"name":"windows"}}]);
        let link_linux = serde_json::json!([{"action":"allow","os":{"name":"linux"}}]);
        let feats = host_features();
        assert!(rules_allow(link_win.as_array().map(|v| v.as_slice()), &feats));
        assert!(!rules_allow(link_linux.as_array().map(|v| v.as_slice()), &feats));
        let allow_then_deny = serde_json::json!([
            {"action":"allow"},
            {"action":"disallow","os":{"name":"windows"}}
        ]);
        assert!(!rules_allow(allow_then_deny.as_array().map(|v| v.as_slice()), &feats));
        let demo = serde_json::json!([{"action":"allow","features":{"is_demo_user":true}}]);
        assert!(!rules_allow(demo.as_array().map(|v| v.as_slice()), &feats));
        let res = serde_json::json!([{"action":"allow","features":{"has_custom_resolution":true}}]);
        assert!(rules_allow(res.as_array().map(|v| v.as_slice()), &feats));
    }

    #[test]
    fn game_arguments_expand_and_skip_disabled_features() {
        let args = serde_json::json!([
            "--username", "${auth_player_name}",
            "--version", "${version_name}",
            "--gameDir", "${game_directory}",
            {"rules":[{"action":"allow","features":{"is_demo_user":true}}],"value":"--demo"},
            {"rules":[{"action":"allow","features":{"has_custom_resolution":true}}],
             "value":["--width","${resolution_width}","--height","${resolution_height}"]},
            {"rules":[{"action":"allow","features":{"is_quick_play_multiplayer":true}}],
             "value":["--quickPlayMultiplayer","${quickPlayMultiplayer}"]}
        ]);
        let vars = base_vars(
            Path::new("C:\\mc"),
            "fabric-loader-0.20.1-1.20.1",
            "Player",
            "uuid-x",
            "0",
        );
        let out = expand_game_arguments(args.as_array().unwrap(), &host_features(), &vars);
        assert_eq!(out[0], "--username");
        assert_eq!(out[1], "Player");
        assert!(out.contains(&"--gameDir".to_string()));
        assert!(!out.contains(&"--demo".to_string()));
        assert!(!out.contains(&"--quickPlayMultiplayer".to_string()));
        assert!(!out.contains(&"${resolution_width}".to_string()));
        // Resolucao padrao sempre com valor (o jogo morre sem ela).
        let w = out.iter().position(|a| a == "--width").expect("--width");
        assert_eq!(out[w + 1], "854");
        let h = out.iter().position(|a| a == "--height").expect("--height");
        assert_eq!(out[h + 1], "480");
        // Nenhuma flag de resolucao pode ficar orfa (seguida de outra flag).
        for flag in ["--width", "--height"] {
            if let Some(i) = out.iter().position(|a| a == flag) {
                assert!(out.get(i + 1).map(|v| !v.starts_with("--")).unwrap_or(false));
            }
        }
    }

    #[test]
    fn choose_version_prefers_installed_fabric_profile() {
        let mc = temp_dir("choose");
        for id in ["1.20.1", "fabric-loader-0.20.1-1.20.1", "1.8.9"] {
            let dir = mc.join("versions").join(id);
            std::fs::create_dir_all(&dir).unwrap();
            std::fs::write(dir.join(format!("{}.json", id)), "{}").unwrap();
        }
        assert_eq!(choose_version_id(&mc, None).unwrap(), PREFERRED_VERSION_ID);
        assert_eq!(
            choose_version_id(&mc, Some("1.8.9")).unwrap(),
            "1.8.9",
            "explicito vence"
        );
        let _ = std::fs::remove_dir_all(&mc);
    }

    #[test]
    fn choose_version_errors_when_nothing_installed() {
        let mc = temp_dir("empty");
        let err = choose_version_id(&mc, None).unwrap_err();
        assert!(err.message.contains("nenhuma versao"), "{}", err.message);
        let _ = std::fs::remove_dir_all(&mc);
    }

    #[test]
    fn build_plan_merges_profile_and_vanilla() {
        let mc = temp_dir("plan");
        let versions = mc.join("versions");
        let libs = mc.join("libraries");

        let vanilla = serde_json::json!({
            "id": "1.20.1",
            "mainClass": "net.minecraft.client.main.Main",
            "javaVersion": {"majorVersion": 17},
            "assetIndex": {"id": "5"},
            "libraries": [
                {"name": "com.example:base:1.0", "downloads": {"artifact": {"path": "com/example/base/1.0/base-1.0.jar"}}},
                {"name": "org.lwjgl:lwjgl:3.3.1:natives-windows", "downloads": {"artifact": {"path": "org/lwjgl/lwjgl/3.3.1/lwjgl-3.3.1-natives-windows.jar"}}},
                {"name": "org.lwjgl:lwjgl:3.3.1:natives-linux", "rules": [{"action":"allow","os":{"name":"linux"}}], "downloads": {"artifact": {"path": "org/lwjgl/lwjgl/3.3.1/lwjgl-3.3.1-natives-linux.jar"}}}
            ],
            "arguments": {
                "game": ["--username","${auth_player_name}","--version","${version_name}","--gameDir","${game_directory}","--assetIndex","${assets_index_name}"],
                "jvm": ["-Djava.library.path=${natives_directory}","-cp","${classpath}"]
            }
        });
        let profile = serde_json::json!({
            "id": "fabric-loader-0.20.1-1.20.1",
            "inheritsFrom": "1.20.1",
            "mainClass": "net.fabricmc.loader.impl.launch.knot.KnotClient",
            "libraries": [
                {"name": "net.fabricmc:fabric-loader:0.20.1", "url": "https://maven.fabricmc.net/"}
            ]
        });
        let vdir = versions.join("1.20.1");
        std::fs::create_dir_all(&vdir).unwrap();
        std::fs::write(vdir.join("1.20.1.json"), vanilla.to_string()).unwrap();
        write_jar(&vdir.join("1.20.1.jar"));
        let fdir = versions.join("fabric-loader-0.20.1-1.20.1");
        std::fs::create_dir_all(&fdir).unwrap();
        std::fs::write(
            fdir.join("fabric-loader-0.20.1-1.20.1.json"),
            profile.to_string(),
        )
        .unwrap();
        write_jar(&libs.join("com/example/base/1.0/base-1.0.jar"));
        write_jar(&libs.join("net/fabricmc/fabric-loader/0.20.1/fabric-loader-0.20.1.jar"));
        // Jar nativo valido com uma DLL dentro.
        let natjar = libs.join("org/lwjgl/lwjgl/3.3.1/lwjgl-3.3.1-natives-windows.jar");
        std::fs::create_dir_all(natjar.parent().unwrap()).unwrap();
        {
            let mut z = zip::ZipWriter::new(std::fs::File::create(&natjar).unwrap());
            z.start_file("lwjgl.dll", zip::write::FileOptions::default()).unwrap();
            use std::io::Write;
            z.write_all(b"dll").unwrap();
            z.finish().unwrap();
        }
        std::fs::create_dir_all(mc.join("assets/indexes")).unwrap();
        std::fs::write(mc.join("assets/indexes/5.json"), "{}").unwrap();

        let opts = LaunchOptions::default();
        let plan = build_launch_plan(&mc, PREFERRED_VERSION_ID, &opts).unwrap();
        assert_eq!(plan.version_id, PREFERRED_VERSION_ID);
        assert_eq!(plan.main_class, "net.fabricmc.loader.impl.launch.knot.KnotClient");
        assert!(plan.classpath.iter().any(|p| p.ends_with("base-1.0.jar")));
        assert!(plan.classpath.iter().any(|p| p.ends_with("fabric-loader-0.20.1.jar")));
        assert!(plan.classpath.iter().any(|p| p.ends_with("1.20.1.jar")));
        assert!(!plan.classpath.iter().any(|p| p.to_string_lossy().contains("natives")));
        assert!(plan.natives_dir.join("lwjgl.dll").is_file());
        let user = plan.game_args.iter().position(|a| a == "--username").unwrap();
        assert_eq!(plan.game_args[user + 1], "Player");
        let idx = plan.game_args.iter().position(|a| a == "--assetIndex").unwrap();
        assert_eq!(plan.game_args[idx + 1], "5");
        assert_eq!(plan.game_args.iter().filter(|a| *a == "--username").count(), 1);
        assert!(plan.jvm_args.iter().any(|a| a.starts_with("-Djava.library.path=")));
        assert!(plan.jvm_args.iter().any(|a| a == "-cp"));
        let cp_pos = plan.jvm_args.iter().position(|a| a == "-cp").unwrap();
        assert!(plan.jvm_args[cp_pos + 1].contains("fabric-loader-0.20.1.jar"));
        assert_eq!(plan.jvm_args.iter().filter(|a| *a == "-cp").count(), 1);
        let all = plan.command_args();
        assert!(all.contains(&plan.main_class));
        assert!(all.contains(&"--username".to_string()));

        let _ = std::fs::remove_dir_all(&mc);
    }

    #[test]
    fn fabric_d_property_with_space_stays_one_token() {
        let mc = temp_dir("fabric-dprop");
        let versions = mc.join("versions");
        let vanilla = serde_json::json!({
            "id": "1.20.1",
            "mainClass": "net.minecraft.client.main.Main",
            "assetIndex": {"id": "5"},
            "libraries": [],
            "arguments": {"game": [], "jvm": []}
        });
        let fabric = serde_json::json!({
            "id": "fabric-loader-0.20.1-1.20.1",
            "inheritsFrom": "1.20.1",
            "mainClass": "net.fabricmc.loader.impl.launch.knot.KnotClient",
            "libraries": [],
            "arguments": {
                "jvm": [
                    "-XX:+UnlockDiagnosticVMOptions",
                    "-DFabricMcEmu= net.minecraft.client.main.Main "
                ]
            }
        });
        let vdir = versions.join("1.20.1");
        std::fs::create_dir_all(&vdir).unwrap();
        std::fs::write(vdir.join("1.20.1.json"), vanilla.to_string()).unwrap();
        write_jar(&vdir.join("1.20.1.jar"));
        let fdir = versions.join("fabric-loader-0.20.1-1.20.1");
        std::fs::create_dir_all(&fdir).unwrap();
        std::fs::write(
            fdir.join("fabric-loader-0.20.1-1.20.1.json"),
            fabric.to_string(),
        )
        .unwrap();
        std::fs::create_dir_all(mc.join("assets/indexes")).unwrap();
        std::fs::write(mc.join("assets/indexes/5.json"), "{}").unwrap();

        let plan = build_launch_plan(
            &mc,
            "fabric-loader-0.20.1-1.20.1",
            &LaunchOptions::default(),
        )
        .unwrap();
        assert!(plan
            .jvm_args
            .iter()
            .any(|a| a == "-DFabricMcEmu= net.minecraft.client.main.Main"));
        assert!(!plan
            .jvm_args
            .iter()
            .any(|a| a == "net.minecraft.client.main.Main"));
        let _ = std::fs::remove_dir_all(&mc);
    }

    #[test]
    fn forge_plan_adds_vanilla_jar_to_ignore_list() {
        let mc = temp_dir("forge-ignore");
        let versions = mc.join("versions");
        let vanilla = serde_json::json!({
            "id": "1.20.1",
            "mainClass": "net.minecraft.client.main.Main",
            "assetIndex": {"id": "5"},
            "libraries": [],
            "arguments": {
                "game": ["--username","${auth_player_name}"],
                "jvm": ["-Djava.library.path=${natives_directory}","-cp","${classpath}"]
            }
        });
        let forge = serde_json::json!({
            "id": "1.20.1-forge-47.4.29",
            "inheritsFrom": "1.20.1",
            "mainClass": "cpw.mods.bootstraplauncher.BootstrapLauncher",
            "libraries": [],
            "arguments": {
                "jvm": [
                    "-DignoreList=bootstraplauncher,securejarhandler,client-extra,forge-,1.20.1-forge-47.4.29.jar",
                    "-p", "a.jar:b.jar",
                    "--add-modules", "ALL-MODULE-PATH",
                    "--add-opens", "java.base/java.lang=cpw.mods.securejarhandler"
                ]
            }
        });
        let vdir = versions.join("1.20.1");
        std::fs::create_dir_all(&vdir).unwrap();
        std::fs::write(vdir.join("1.20.1.json"), vanilla.to_string()).unwrap();
        write_jar(&vdir.join("1.20.1.jar"));
        let fdir = versions.join("1.20.1-forge-47.4.29");
        std::fs::create_dir_all(&fdir).unwrap();
        std::fs::write(
            fdir.join("1.20.1-forge-47.4.29.json"),
            forge.to_string(),
        )
        .unwrap();
        std::fs::create_dir_all(mc.join("assets/indexes")).unwrap();
        std::fs::write(mc.join("assets/indexes/5.json"), "{}").unwrap();

        let plan = build_launch_plan(&mc, "1.20.1-forge-47.4.29", &LaunchOptions::default())
            .unwrap();
        let ignore = plan
            .jvm_args
            .iter()
            .find(|a| a.starts_with("-DignoreList="))
            .expect("-DignoreList");
        assert!(
            ignore.contains("1.20.1-forge-47.4.29.jar,1.20.1.jar"),
            "{}",
            ignore
        );
        // O jar vanilla continua no classpath (legacy classpath do Forge), so
        // deixa de virar modulo automatico `_1._20._1`.
        assert!(plan.classpath.iter().any(|p| p.ends_with("1.20.1.jar")));
        let _ = std::fs::remove_dir_all(&mc);
    }

    #[test]
    fn forge_ignore_list_is_not_duplicated_when_already_covered() {
        let mc = temp_dir("forge-ignore-dup");
        let versions = mc.join("versions");
        let vanilla = serde_json::json!({
            "id": "1.20.1",
            "mainClass": "net.minecraft.client.main.Main",
            "assetIndex": {"id": "5"},
            "libraries": [],
            "arguments": {"game": [], "jvm": []}
        });
        let forge = serde_json::json!({
            "id": "1.20.1-forge-47.4.29",
            "inheritsFrom": "1.20.1",
            "mainClass": "cpw.mods.bootstraplauncher.BootstrapLauncher",
            "libraries": [],
            "arguments": {
                "jvm": ["-DignoreList=bootstraplauncher,1.20.1"]
            }
        });
        let vdir = versions.join("1.20.1");
        std::fs::create_dir_all(&vdir).unwrap();
        std::fs::write(vdir.join("1.20.1.json"), vanilla.to_string()).unwrap();
        write_jar(&vdir.join("1.20.1.jar"));
        let fdir = versions.join("1.20.1-forge-47.4.29");
        std::fs::create_dir_all(&fdir).unwrap();
        std::fs::write(
            fdir.join("1.20.1-forge-47.4.29.json"),
            forge.to_string(),
        )
        .unwrap();
        std::fs::create_dir_all(mc.join("assets/indexes")).unwrap();
        std::fs::write(mc.join("assets/indexes/5.json"), "{}").unwrap();

        let plan = build_launch_plan(&mc, "1.20.1-forge-47.4.29", &LaunchOptions::default())
            .unwrap();
        let ignore = plan
            .jvm_args
            .iter()
            .find(|a| a.starts_with("-DignoreList="))
            .expect("-DignoreList");
        assert_eq!(ignore, "-DignoreList=bootstraplauncher,1.20.1");
        let _ = std::fs::remove_dir_all(&mc);
    }

    #[test]
    fn build_plan_reports_missing_libraries() {
        let mc = temp_dir("missing");
        let vdir = mc.join("versions/1.20.1");
        std::fs::create_dir_all(&vdir).unwrap();
        let vanilla = serde_json::json!({
            "id": "1.20.1",
            "mainClass": "net.minecraft.client.main.Main",
            "libraries": [{"name": "a.b:c:1.0"}],
            "assetIndex": {"id": "5"}
        });
        std::fs::write(vdir.join("1.20.1.json"), vanilla.to_string()).unwrap();
        write_jar(&vdir.join("1.20.1.jar"));
        let e = build_launch_plan(&mc, "1.20.1", &LaunchOptions::default()).unwrap_err();
        assert!(e.message.contains("instalacao incompleta"), "{}", e.message);
        assert!(e.message.contains("a/b/c/1.0/c-1.0.jar"), "{}", e.message);
        let _ = std::fs::remove_dir_all(&mc);
    }

    #[test]
    fn offline_uuid_is_stable_and_well_formed() {
        let a = offline_uuid("Player");
        let b = offline_uuid("Player");
        assert_eq!(a, b);
        assert_ne!(a, offline_uuid("Other"));
        let parts: Vec<&str> = a.split('-').collect();
        assert_eq!(parts.len(), 5);
        assert_eq!(
            [parts[0].len(), parts[1].len(), parts[2].len(), parts[3].len(), parts[4].len()],
            [8, 4, 4, 4, 12]
        );
        assert!(a.chars().all(|c| c.is_ascii_hexdigit() || c == '-'));
        // Versao 3 e variante RFC 4122.
        assert_eq!(parts[2].chars().next(), Some('3'));
        assert!(matches!(parts[3].chars().next(), Some('8' | '9' | 'a' | 'b')));
        // Mesmo UUID que o Minecraft Java gera para "Player" offline (MD5 de
        // "OfflinePlayer:Player" com versao/variante aplicadas).
        assert_eq!(a, "a01e3843-e521-3998-958a-f459800e4d11");
    }

    #[test]
    fn md5_matches_known_rfc_vectors() {
        let hex = |d: [u8; 16]| d.iter().map(|b| format!("{:02x}", b)).collect::<String>();
        assert_eq!(hex(md5::digest(b"")), "d41d8cd98f00b204e9800998ecf8427e");
        assert_eq!(hex(md5::digest(b"abc")), "900150983cd24fb0d6963f7d28e17f72");
        assert_eq!(
            hex(md5::digest(b"message digest")),
            "f96b697d7cb7938d525a2f31aaf161d0"
        );
        // Entrada maior que um bloco (64 bytes), para cobrir o loop de chunks.
        assert_eq!(
            hex(md5::digest(b"12345678901234567890123456789012345678901234567890123456789012345678901234567890")),
            "57edf4a22be3c955ac49da2e2107b67a"
        );
    }

    #[test]
    fn missing_version_gives_friendly_error() {
        let mc = temp_dir("no-version");
        let e = build_launch_plan(&mc, "nao-existe", &LaunchOptions::default()).unwrap_err();
        assert!(e.message.contains("nao esta instalada"), "{}", e.message);
        let _ = std::fs::remove_dir_all(&mc);
    }

    /// Valida o plano contra a instalacao real do usuario, quando existir.
    /// Rodar com: `cargo test --lib real_install -- --ignored --nocapture`
    #[test]
    #[ignore]
    fn real_install_plan_is_consistent() {
        let mc = default_minecraft_dir();
        let explicit = std::env::var("HORIZONS_MINECRAFT_VERSION").ok();
        let version = choose_version_id(&mc, explicit.as_deref()).expect("versao instalada");
        let opts = LaunchOptions::default();
        let plan = build_launch_plan(&mc, &version, &opts).expect("plano");
        println!(
            "version={} main={} cp={} natives={} game_args={} jvm_args={}",
            plan.version_id,
            plan.main_class,
            plan.classpath.len(),
            plan.natives_dir.display(),
            plan.game_args.len(),
            plan.jvm_args.len()
        );
        if let Ok(dir) = std::env::var("HORIZONS_DUMP_PLAN") {
            let mut lines: Vec<String> = Vec::new();
            lines.push(format!("main={}", plan.main_class));
            lines.push("jvm_args:".to_string());
            lines.extend(plan.jvm_args.iter().cloned());
            lines.push("game_args:".to_string());
            lines.extend(plan.game_args.iter().cloned());
            lines.push("classpath:".to_string());
            lines.extend(plan.classpath.iter().map(|p| p.display().to_string()));
            let _ = std::fs::write(dir, lines.join("\n"));
        }
        // Exatamente um -cp e o argumento seguinte tem todos os jars.
        assert_eq!(plan.jvm_args.iter().filter(|a| *a == "-cp").count(), 1);
        let cp_pos = plan.jvm_args.iter().position(|a| a == "-cp").unwrap();
        let cp = &plan.jvm_args[cp_pos + 1];
        assert_eq!(cp.split(';').count(), plan.classpath.len());
        assert!(!plan.jvm_args.iter().any(|a| a == "${classpath}"));
        assert!(plan.natives_dir.is_dir());
        assert!(plan.game_args.windows(2).any(|w| w[0] == "--username" && w[1] == "Player"));
        assert!(plan.game_args.windows(2).any(|w| w[0] == "--assetIndex" && w[1] == "5"));
        if version.starts_with("fabric") {
            assert_eq!(plan.main_class, "net.fabricmc.loader.impl.launch.knot.KnotClient");
            assert!(plan.classpath.iter().any(|p| p.ends_with("1.20.1.jar")));
        }
    }

    /// Sobe o jogo de verdade com o comando produzido pelo planner e verifica
    /// que o processo continua vivo (nao morre por classpath/argumento errado).
    /// Ignorado por padrao (abre janela do jogo):
    /// `cargo test --lib real_install_launches_game -- --ignored --nocapture`
    #[test]
    #[ignore]
    fn real_install_launches_game() {
        let mc = default_minecraft_dir();
        let explicit = std::env::var("HORIZONS_MINECRAFT_VERSION").ok();
        let version = choose_version_id(&mc, explicit.as_deref()).expect("versao instalada");
        let plan = build_launch_plan(&mc, &version, &LaunchOptions::default()).expect("plano");
        println!("lancando {} main={}", plan.version_id, plan.main_class);
        let java = resolve_java_minecraft(None).expect("java");
        let spawned_at = std::time::SystemTime::now();
        let mut child = std::process::Command::new(&java)
            .args(plan.command_args())
            .current_dir(&plan.game_dir)
            .stdout(std::process::Stdio::null())
            .stderr(std::process::Stdio::piped())
            .spawn()
            .expect("spawn java");
        // O Forge leva ~15-25 s para reescrever o latest.log e inicializar o
        // LWJGL (o Fabric leva bem menos); espera ate o log dar sinal de vida.
        let log_path = mc.join("logs").join("latest.log");
        let mut alive_for = 0u32;
        for _ in 0..90 {
            std::thread::sleep(std::time::Duration::from_millis(500));
            if child.try_wait().expect("wait").is_some() {
                break;
            }
            alive_for += 1;
            let fresh = std::fs::metadata(&log_path)
                .and_then(|m| m.modified())
                .map(|m| m.duration_since(spawned_at).map(|_| true).unwrap_or(false))
                .unwrap_or(false);
            if fresh {
                let log = std::fs::read_to_string(&log_path).unwrap_or_default();
                if log.contains("Backend library: LWJGL") {
                    break;
                }
            }
        }
        let exited = child.try_wait().expect("wait");
        if exited.is_some() {
            let out = child.stderr.take().map(|mut s| {
                use std::io::Read;
                let mut buf = String::new();
                let _ = s.read_to_string(&mut buf);
                buf
            }).unwrap_or_default();
            panic!("processo morreu cedo (exited={:?}):\n{}", exited, out);
        }
        // Processo vivo nao basta: o Fabric pode exibir a tela de crash e
        // continuar vivo. Confere o log do proprio jogo.
        let fresh = std::fs::metadata(&log_path)
            .and_then(|m| m.modified())
            .map(|m| m.duration_since(spawned_at).map(|_| true).unwrap_or(false))
            .unwrap_or(false);
        assert!(fresh, "latest.log nao foi reescrito pelo lancamento atual (jogo nao iniciou de fato)");
        let log = std::fs::read_to_string(&log_path).unwrap_or_default();
        let crashed = log.contains("Minecraft has crashed!")
            || log.contains("A mod crashed on startup!")
            || log.contains("java.lang.UnsatisfiedLinkError")
            || log.contains("OptionMissingRequiredArgumentException");
        if crashed {
            let tail: Vec<&str> = log.lines().rev().take(40).collect();
            panic!(
                "jogo vivo mas com crash no log ({}):\n{}",
                log_path.display(),
                tail.into_iter().rev().collect::<Vec<_>>().join("\n")
            );
        }
        assert!(
            log.contains("Loading Minecraft")
                || log.contains("ModLauncher running")
                || log.contains("MinecraftForge v"),
            "log sem linha de carregamento do Minecraft (jogo nem chegou a iniciar)"
        );
        assert!(
            log.contains("Backend library: LWJGL"),
            "LWJGL nao inicializou (natives invalidos?)"
        );
        println!("jogo vivo apos {} ms", alive_for * 500);
        let _ = child.kill();
        let _ = child.wait();
    }
}
