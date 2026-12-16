//! Regenerate `crates/beadhive/src/bd_api_v0/generated.rs` from the pinned bd `/v0`
//! `OpenAPI` spec, or check it for drift: the Rust analogue of
//! `packages/beadhive-beads-client/regenerate.py`.
//!
//! ```text
//! bd-api-v0-client-gen            # check: digest, then regenerate in memory, then compare bytes
//! bd-api-v0-client-gen --write    # the same, but replace generated.rs when it differs
//! ```
//!
//! `just bd-api-v0-client-check` runs the check as a leaf of the `rust` attest key;
//! `just bd-api-v0-client-regen` writes.
//!
//! The pipeline is deterministic: the same spec bytes, progenitor-impl and prettyplease
//! releases (both pinned exactly in this crate's manifest, the rest by Cargo.lock) give
//! the same output bytes.
//!
//! 1. **Digest.** The spec's sha256 must equal [`EXPECTED_SHA256`] and the `spec/SHA256`
//!    pin file beside it, the same three-way check `regenerate.py` makes.
//! 2. **Preprocess** ([`preprocess`]), in memory, on the parsed document; the spec file
//!    is never rewritten. The ONLY step: drop each operation in [`EXCLUDED`] (the SSE
//!    `watchEvents` stream, which progenitor would type as a plain byte stream). Each
//!    exclusion must still match the spec (path, method, operation id and content type),
//!    so a changed spec fails here instead of silently generating it.
//! 3. **Inventory.** The remaining operation ids must equal [`OPERATIONS`], so an added
//!    or removed operation is a reviewed change to this list (and the client module's
//!    docs).
//! 4. **Generate** with progenitor (builder interface, one merged client; `date-time` as
//!    [`DATE_TIME_TYPE`]), print with prettyplease and prepend [`header`].

use std::collections::BTreeSet;
use std::fmt::Write as _;
use std::path::{Path, PathBuf};
use std::process::ExitCode;

use openapiv3::{OpenAPI, ReferenceOr};
use progenitor_impl::TypeImpl;
use schemars::schema::{InstanceType, SchemaObject};
use sha2::{Digest, Sha256};

/// The pinned spec: bd v1.4.0 `internal/httpapi/spec/openapi.v0.yaml` (bh-o6qb6s).
const EXPECTED_SHA256: &str = "98a306c8bd63b1734488f539ddfe2ae58e9f720b422c3a70cd39ba580e40c203";
/// Relative to the repository root.
const SPEC: &str = "packages/beadhive-beads-client/spec/openapi.v0.yaml";
const SPEC_PIN: &str = "packages/beadhive-beads-client/spec/SHA256";
const OUTPUT: &str = "crates/beadhive/src/bd_api_v0/generated.rs";

/// The Rust type for `format: date-time`. typify's default is `chrono::DateTime<Utc>`,
/// but chrono is unmaintained (RUSTSEC-2026-0543, which cargo-deny fails on for a direct
/// dependency); jiff is the advisory's recommended replacement. `Timestamp`
/// (de)serializes as RFC 3339, as the spec's `date-time` is, and implements `Display`,
/// `FromStr` and `Default`.
const DATE_TIME_TYPE: &str = "::jiff::Timestamp";

/// An operation the generated client leaves out, and why.
#[derive(Debug)]
struct Exclusion {
    path: &'static str,
    method: &'static str,
    operation_id: &'static str,
    content_type: &'static str,
    reason: &'static str,
}

const EXCLUDED: &[Exclusion] = &[Exclusion {
    path: "/v0/beads/events:watch",
    method: "get",
    operation_id: "watchEvents",
    content_type: "text/event-stream",
    reason: "a server-sent event stream; progenitor has no SSE support, so a caller that needs \
             it writes it by hand",
}];

/// Every operation the generated client has, in spec order: all of `/v0` except
/// [`EXCLUDED`], plus the unversioned `/healthz`.
const OPERATIONS: &[&str] = &[
    "health",
    "getContext",
    "listReadyWork",
    "getStats",
    "listBlockedIssues",
    "listDependencyCycles",
    "getDependencyTree",
    "countReadyWork",
    "listIssues",
    "createIssue",
    "queryIssues",
    "countIssues",
    "getIssue",
    "updateIssue",
    "listRelatedIssues",
    "addComment",
    "claimIssue",
    "releaseIssue",
    "heartbeatIssue",
    "closeIssue",
    "advanceMolecule",
    "reopenIssue",
    "compareAndSetMetadata",
    "sweepIssues",
    "deleteIssues",
    "batchGetIssues",
    "reclaimIssues",
    "batchCreateIssues",
    "applyBatch",
    "batchCloseIssues",
    "claimNextIssue",
    "listSettings",
    "getSetting",
    "setSetting",
    "unsetSetting",
    "listDependencies",
    "countDependencyEdges",
    "listBlockingAnnotations",
    "addDependencies",
    "removeDependency",
    "listMemories",
    "rememberMemory",
    "getMemory",
    "forgetMemory",
    "listEvents",
];

fn main() -> ExitCode {
    let write = match std::env::args().skip(1).collect::<Vec<_>>().as_slice() {
        [] => false,
        [flag] if flag == "--write" => true,
        _ => {
            eprintln!("usage: bd-api-v0-client-gen [--write]");
            return ExitCode::from(2);
        }
    };
    match run(&repo_root(), write) {
        Ok(code) => code,
        Err(message) => {
            eprintln!("bd-api-v0-client-gen: {message}");
            ExitCode::FAILURE
        }
    }
}

/// `crates/bd-api-v0-client-gen` sits two levels below the repository root.
fn repo_root() -> PathBuf {
    let manifest = Path::new(env!("CARGO_MANIFEST_DIR"));
    manifest
        .ancestors()
        .nth(2)
        .unwrap_or(manifest)
        .to_path_buf()
}

fn run(root: &Path, write: bool) -> Result<ExitCode, String> {
    let spec = read(&root.join(SPEC))?;
    let digest = sha256_hex(spec.as_bytes());
    let pin = read(&root.join(SPEC_PIN))?;
    let pinned = pin.split_whitespace().next().unwrap_or_default();
    if digest != EXPECTED_SHA256 || pinned != EXPECTED_SHA256 {
        return Err(format!(
            "OpenAPI digest drift: expected {EXPECTED_SHA256}, got {digest}, pin {pinned}"
        ));
    }
    let (generated, dependencies) = generate(&spec)?;
    let output = root.join(OUTPUT);
    let current = std::fs::read_to_string(&output).unwrap_or_default();
    if current == generated {
        println!(
            "Generated client matches {OUTPUT} ({} operations)",
            OPERATIONS.len()
        );
    } else if write {
        std::fs::write(&output, &generated)
            .map_err(|e| format!("cannot write {}: {e}", output.display()))?;
        println!("Regenerated {OUTPUT} ({} operations)", OPERATIONS.len());
        println!("The generated code depends on:\n{dependencies}");
    } else {
        let line = first_difference(&current, &generated);
        println!("Generated client drift: {OUTPUT} differs from line {line}");
        println!("Run `just bd-api-v0-client-regen` and review the diff.");
        return Ok(ExitCode::FAILURE);
    }
    println!("OpenAPI SHA-256 {digest}");
    Ok(ExitCode::SUCCESS)
}

fn read(path: &Path) -> Result<String, String> {
    std::fs::read_to_string(path).map_err(|e| format!("cannot read {}: {e}", path.display()))
}

fn sha256_hex(bytes: &[u8]) -> String {
    Sha256::digest(bytes)
        .iter()
        .fold(String::with_capacity(64), |mut hex, b| {
            let _ = write!(hex, "{b:02x}");
            hex
        })
}

fn first_difference(a: &str, b: &str) -> usize {
    a.lines()
        .zip(b.lines())
        .position(|(x, y)| x != y)
        .unwrap_or_else(|| a.lines().count().min(b.lines().count()))
        + 1
}

/// `type: string, format: date-time` (with or without `nullable`, which typify unwraps
/// first).
fn date_time_schema() -> SchemaObject {
    SchemaObject {
        instance_type: Some(InstanceType::String.into()),
        format: Some("date-time".to_owned()),
        ..SchemaObject::default()
    }
}

/// The full pipeline from spec text to the bytes of `generated.rs`, with the crate
/// dependencies progenitor says that code needs (as TOML, for crates/beadhive's
/// manifest).
fn generate(spec: &str) -> Result<(String, String), String> {
    let mut document: OpenAPI = serde_saphyr::from_str(spec)
        .map_err(|e| format!("spec is not an OpenAPI 3.0 document: {e}"))?;
    preprocess(&mut document)?;
    let found = operation_ids(&document)?;
    if found != OPERATIONS {
        return Err(format!(
            "operation inventory changed; update OPERATIONS and the client docs.\n  \
             expected: {OPERATIONS:?}\n  found:    {found:?}"
        ));
    }
    let mut settings = progenitor_impl::GenerationSettings::default();
    settings
        .with_interface(progenitor_impl::InterfaceStyle::Builder)
        .with_tag(progenitor_impl::TagStyle::Merged)
        .with_conversion(
            date_time_schema(),
            DATE_TIME_TYPE,
            [TypeImpl::Display, TypeImpl::FromStr, TypeImpl::Default].into_iter(),
        );
    let generator = progenitor_impl::Generator::build(&settings, &document)
        .map_err(|e| format!("progenitor: {e}"))?;
    let sdk = generator.generate_sdk();
    let dependencies = sdk.to_toml_dependencies();
    let tokens = sdk.into_stream();
    let file: syn::File =
        syn::parse2(tokens).map_err(|e| format!("generated tokens do not parse: {e}"))?;
    Ok((
        format!("{}{}", header(), prettyplease::unparse(&file)),
        dependencies,
    ))
}

/// Drop every [`EXCLUDED`] operation, refusing one that no longer matches the spec.
fn preprocess(document: &mut OpenAPI) -> Result<(), String> {
    for exclusion in EXCLUDED {
        let Some(ReferenceOr::Item(item)) = document.paths.paths.get_mut(exclusion.path) else {
            return Err(format!(
                "excluded path {} is not in the spec",
                exclusion.path
            ));
        };
        let slot = match exclusion.method {
            "get" => &mut item.get,
            "post" => &mut item.post,
            other => return Err(format!("unsupported excluded method {other}")),
        };
        let Some(operation) = slot.take() else {
            return Err(format!(
                "excluded operation {} {} is not in the spec",
                exclusion.method, exclusion.path
            ));
        };
        if operation.operation_id.as_deref() != Some(exclusion.operation_id) {
            return Err(format!(
                "{} {} is {:?}, not the excluded {}",
                exclusion.method, exclusion.path, operation.operation_id, exclusion.operation_id
            ));
        }
        let streams = operation
            .responses
            .responses
            .values()
            .any(|response| match response {
                ReferenceOr::Item(r) => r.content.contains_key(exclusion.content_type),
                ReferenceOr::Reference { .. } => false,
            });
        if !streams {
            return Err(format!(
                "{} no longer answers {}; review its exclusion",
                exclusion.operation_id, exclusion.content_type
            ));
        }
        if item.iter().next().is_none() {
            document.paths.paths.shift_remove(exclusion.path);
        }
    }
    Ok(())
}

/// Operation ids in spec order; a duplicate or a missing id is an error.
fn operation_ids(document: &OpenAPI) -> Result<Vec<String>, String> {
    let mut seen = BTreeSet::new();
    let mut ids = Vec::new();
    for (path, item) in &document.paths.paths {
        let ReferenceOr::Item(item) = item else {
            return Err(format!("path {path} is a reference"));
        };
        for (method, operation) in item.iter() {
            let id = operation
                .operation_id
                .clone()
                .ok_or_else(|| format!("{method} {path} has no operation id"))?;
            if !seen.insert(id.clone()) {
                return Err(format!("duplicate operation id {id}"));
            }
            ids.push(id);
        }
    }
    Ok(ids)
}

fn header() -> String {
    let mut text = format!(
        "// @generated by crates/bd-api-v0-client-gen (progenitor-impl 0.17.1) from\n\
         // {SPEC}\n\
         // (sha256 {EXPECTED_SHA256}). DO NOT EDIT: run `just bd-api-v0-client-regen`.\n\
         //\n\
         // Excluded operations:\n"
    );
    for exclusion in EXCLUDED {
        let _ = writeln!(
            text,
            "// - {} ({} {}): {}",
            exclusion.operation_id,
            exclusion.method.to_uppercase(),
            exclusion.path,
            exclusion.reason
        );
    }
    text.push('\n');
    text
}

#[cfg(test)]
mod tests {
    #![allow(clippy::unwrap_used, clippy::expect_used, clippy::panic)]

    use super::*;

    const MINI: &str = r"
openapi: 3.0.3
info: {title: t, version: '0'}
paths:
  /healthz:
    get:
      operationId: health
      responses:
        '200': {description: ok}
  /v0/beads/events:watch:
    get:
      operationId: watchEvents
      responses:
        '200':
          description: stream
          content:
            text/event-stream:
              schema: {type: string}
";

    fn mini() -> OpenAPI {
        serde_saphyr::from_str(MINI).unwrap()
    }

    #[test]
    fn preprocess_drops_the_sse_operation_and_its_empty_path() {
        let mut document = mini();
        preprocess(&mut document).unwrap();
        assert_eq!(operation_ids(&document).unwrap(), ["health"]);
        assert!(!document.paths.paths.contains_key("/v0/beads/events:watch"));
    }

    #[test]
    fn preprocess_refuses_an_exclusion_the_spec_no_longer_matches() {
        let mut renamed: OpenAPI =
            serde_saphyr::from_str(&MINI.replace("watchEvents", "streamEvents")).unwrap();
        assert!(preprocess(&mut renamed)
            .unwrap_err()
            .contains("not the excluded watchEvents"));

        let mut json: OpenAPI =
            serde_saphyr::from_str(&MINI.replace("text/event-stream", "application/json")).unwrap();
        assert!(preprocess(&mut json)
            .unwrap_err()
            .contains("no longer answers"));

        let mut missing: OpenAPI =
            serde_saphyr::from_str(&MINI.replace("/v0/beads/events:watch", "/v0/other")).unwrap();
        assert!(preprocess(&mut missing)
            .unwrap_err()
            .contains("is not in the spec"));
    }

    #[test]
    fn the_inventory_has_no_sse_operation_and_no_duplicates() {
        let unique: BTreeSet<_> = OPERATIONS.iter().collect();
        assert_eq!(unique.len(), OPERATIONS.len());
        assert!(!OPERATIONS.contains(&"watchEvents"));
    }

    #[test]
    fn first_difference_is_one_based() {
        assert_eq!(first_difference("a\nb\n", "a\nc\n"), 2);
        assert_eq!(first_difference("a\n", "a\nb\n"), 2);
    }
}
