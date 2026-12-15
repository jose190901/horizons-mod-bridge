//! Escaneamento local de `.jar`: SHA-256, leitura do ZIP em processo e
//! heuristica minima de rota usada como **fallback** quando o inspetor Python
//! nao esta disponivel.
//!
//! O caminho principal continua sendo `inspector::inspect_jar` (o inspetor e
//! a autoridade do contrato). Este modulo existe para que o launcher ainda
//! mostre algo util em ambientes sem Python — e para hashear antes de chamar
//! o inspetor (cache futuro por sha256).

use std::fs::File;
use std::io::{BufReader, Read};
use std::path::Path;

// `Digest` e o trait que fornece `Sha256::new()/update()/finalize()`: a
// importacao e OBRIGATORIA mesmo sem usar o nome como tipo.
use sha2::{Digest, Sha256};
use zip::ZipArchive;

/// Calcula SHA-256 (hex minusculo) em streaming — jars podem ter centenas de MB.
pub fn sha256_file(path: &Path) -> std::io::Result<String> {
    use std::fmt::Write as _;

    let file = File::open(path)?;
    let mut reader = BufReader::with_capacity(64 * 1024, file);
    let mut hasher = Sha256::new();
    let mut buffer = [0u8; 64 * 1024];
    loop {
        let read = reader.read(&mut buffer)?;
        if read == 0 {
            break;
        }
        hasher.update(&buffer[..read]);
    }
    let digest = hasher.finalize();
    let mut hex = String::with_capacity(64);
    for byte in digest.iter() {
        // `write!` em `String` nao falha; o `expect` e inofensivo.
        write!(&mut hex, "{:02x}", byte).expect("escrita em String nao falha");
    }
    Ok(hex)
}

/// Resumo obtido lendo o ZIP diretamente.
#[derive(Debug, Clone, Default)]
pub struct JarSummary {
    pub entry_count: u64,
    pub has_classes: bool,
    pub class_count: u64,
    pub mixin_configs: Vec<String>,
    pub metadata_files: Vec<String>,
    pub has_fabric: bool,
    pub has_forge: bool,
    pub has_neoforge: bool,
    pub has_quilt: bool,
    pub has_native: bool,
    pub asset_count: u64,
    pub data_count: u64,
}

/// Le o sumario de um jar. Tolerante: um jar aberto mas com entradas
/// ilegiveis ainda retorna o que conseguiu ler.
pub fn summarize_jar(path: &Path) -> Result<JarSummary, String> {
    let file = File::open(path).map_err(|e| format!("nao foi possivel abrir o jar: {}", e))?;
    let mut archive = ZipArchive::new(file)
        .map_err(|e| format!("nao parece ser um jar/ZIP valido: {}", e))?;

    let mut summary = JarSummary::default();
    let count = archive.len();
    summary.entry_count = count as u64;

    for index in 0..count {
        // `by_index` pode falhar em entradas corrompidas: ignoramos.
        let file = match archive.by_index(index) {
            Ok(f) => f,
            Err(_) => continue,
        };
        let name = file.name().to_string();
        if name.ends_with(".class") {
            summary.has_classes = true;
            summary.class_count += 1;
        }
        if name.ends_with(".mixins.json") || name.ends_with(".mixin.json") {
            summary.mixin_configs.push(name.clone());
        }
        match name.as_str() {
            "fabric.mod.json" => {
                summary.has_fabric = true;
                summary.metadata_files.push(name.clone());
            }
            "quilt.mod.json" => {
                summary.has_quilt = true;
                summary.metadata_files.push(name.clone());
            }
            "META-INF/mods.toml" => {
                summary.has_forge = true;
                summary.metadata_files.push(name.clone());
            }
            "META-INF/neoforge.mods.toml" => {
                summary.has_neoforge = true;
                summary.metadata_files.push(name.clone());
            }
            _ => {}
        }
        if name.ends_with(".dll") || name.ends_with(".so") || name.ends_with(".dylib") {
            summary.has_native = true;
        }
        if name.starts_with("assets/") {
            summary.asset_count += 1;
        }
        if name.starts_with("data/") {
            summary.data_count += 1;
        }
    }

    Ok(summary)
}

/// Resultado da heuristica de fallback.
pub struct HeuristicDecision {
    /// `"assets_only" | "bridge" | "rust_port" | "manual_review"`
    pub route: &'static str,
    pub confidence: f64,
    pub reasons: Vec<String>,
}

/// Heuristica OFFLINE (nao e a roteadora oficial; apenas fallback).
///
/// Regras:
/// * Sem classes e com assets/data => `assets_only`, 0.9.
/// * Classes + mixins + biblioteca nativa => `bridge`, 0.8 (nativo bloqueia Rust).
/// * Classes + mixins => `bridge`, 0.75.
/// * Classes sem mixins => `rust_port`, 0.6 (abaixo de 0.7 => a UI mostra
///   revisao manual, que e o desejado para um palpite fraco).
/// * Nada reconhecivel => `manual_review`, 0.0.
pub fn heuristic_route(summary: &JarSummary) -> HeuristicDecision {
    if !summary.has_classes {
        if summary.asset_count > 0 || summary.data_count > 0 {
            return HeuristicDecision {
                route: "assets_only",
                confidence: 0.9,
                reasons: vec![
                    "Nenhuma classe .class no jar.".to_string(),
                    format!(
                        "Conteudo apenas de assets ({}) e data ({}).",
                        summary.asset_count, summary.data_count
                    ),
                ],
            };
        }
        return HeuristicDecision {
            route: "manual_review",
            confidence: 0.0,
            reasons: vec!["Jar sem classes e sem assets/data reconheciveis.".to_string()],
        };
    }

    let mut reasons = vec![format!(
        "{} classe(s) .class detectada(s) (inspecao local, sem Python).",
        summary.class_count
    )];
    if !summary.mixin_configs.is_empty() {
        reasons.push(format!(
            "{} configuracao(oes) de mixin encontrada(s).",
            summary.mixin_configs.len()
        ));
    }
    if summary.has_native {
        reasons.push("Biblioteca nativa (.dll/.so/.dylib) presente no jar.".to_string());
    }

    if !summary.mixin_configs.is_empty() {
        let confidence = if summary.has_native { 0.8 } else { 0.75 };
        return HeuristicDecision {
            route: "bridge",
            confidence,
            reasons,
        };
    }

    reasons.push(
        "Sem mixins lidos; conversao para Rust possivel mas nao confirmada por analise estatica."
            .to_string(),
    );
    HeuristicDecision {
        route: "rust_port",
        confidence: 0.6,
        reasons,
    }
}

/// Descobre loaders a partir do sumario (para exibicao quando o manifest
/// falhou).
pub fn loaders_summary(summary: &JarSummary) -> Vec<String> {
    let mut out = Vec::new();
    if summary.has_fabric {
        out.push("fabric".to_string());
    }
    if summary.has_forge {
        out.push("forge".to_string());
    }
    if summary.has_neoforge {
        out.push("neoforge".to_string());
    }
    if summary.has_quilt {
        out.push("quilt".to_string());
    }
    if out.is_empty() {
        out.push("unknown".to_string());
    }
    out
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn assets_only_when_no_classes() {
        let summary = JarSummary {
            asset_count: 12,
            data_count: 3,
            ..Default::default()
        };
        let decision = heuristic_route(&summary);
        assert_eq!(decision.route, "assets_only");
    }

    #[test]
    fn bridge_when_mixins() {
        let summary = JarSummary {
            has_classes: true,
            class_count: 40,
            mixin_configs: vec!["mixins.json".to_string()],
            ..Default::default()
        };
        let decision = heuristic_route(&summary);
        assert_eq!(decision.route, "bridge");
    }

    #[test]
    fn unknown_loader_default() {
        assert_eq!(loaders_summary(&JarSummary::default()), vec!["unknown".to_string()]);
    }
}
