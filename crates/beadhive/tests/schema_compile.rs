//! The schema-compile differential (bh-j2yucg), brought in from the bh-n0tooh spike (E5:
//! `docs/spikes/scripts/bh-n0tooh/schema_compile.py` and its `schemacheck` prototype).
//!
//! Every JSON document under `docs/schemas`, `src/beadhive/schemas` and `packages` that
//! declares `$schema` (outside `tests` and `.venv` directories) is found here and, by
//! `tests/fixtures/schema_compile.py`, by Python. The two discoveries must agree. Every
//! one whose dialect is draft 2020-12 must then meta-validate and compile with the
//! `jsonschema` crate (offline, `file://` references only, the crate the port will use) AND pass Python
//! `jsonschema`'s `check_schema`. A document in another dialect must be one of
//! [`OTHER_DIALECT`], each with its reason.
//!
//! It runs in `cargo test --workspace`, so under the `rust` key (`just attest-rust` →
//! `just rust-test`). The count is printed, never hard-coded: it grows with every wire
//! release.
#![allow(clippy::unwrap_used, clippy::expect_used, clippy::panic)]

use std::collections::BTreeMap;
use std::fs;
use std::path::{Path, PathBuf};
use std::process::Command;

use serde_json::Value;

const DRAFT_2020_12: &str = "https://json-schema.org/draft/2020-12/schema";
const ROOTS: [&str; 3] = ["docs/schemas", "src/beadhive/schemas", "packages"];
const SKIPPED_DIRS: [&str; 2] = ["tests", ".venv"];

/// Documents that declare `$schema` but are not draft 2020-12 schemas, and why.
const OTHER_DIALECT: [(&str, &str); 1] = [(
    "docs/schemas/report-channel.example.json",
    "an INSTANCE whose `$schema` names its schema's remote URL (bh-n0tooh E5), not a schema",
)];

fn repo() -> PathBuf {
    let root = Path::new(env!("CARGO_MANIFEST_DIR")).join("../..");
    assert!(
        root.join("pyproject.toml").is_file() && root.join("docs/schemas").is_dir(),
        "the crate is not inside a beadhive checkout ({})",
        root.display()
    );
    fs::canonicalize(root).unwrap()
}

fn walk(dir: &Path, out: &mut Vec<PathBuf>) {
    let Ok(entries) = fs::read_dir(dir) else {
        return;
    };
    for entry in entries {
        let path = entry.unwrap().path();
        if path.is_dir() {
            walk(&path, out);
        } else if path.extension().is_some_and(|x| x == "json") {
            out.push(path);
        }
    }
}

/// Repository-relative path → (dialect, document), as the Python side discovers them.
fn discover(repo: &Path) -> BTreeMap<String, (String, Value)> {
    let mut files = Vec::new();
    for root in ROOTS {
        walk(&repo.join(root), &mut files);
    }
    let mut found = BTreeMap::new();
    for path in files {
        let rel = path.strip_prefix(repo).unwrap();
        let skipped = rel
            .parent()
            .into_iter()
            .flat_map(Path::components)
            .any(|c| SKIPPED_DIRS.iter().any(|s| c.as_os_str() == *s));
        if skipped {
            continue;
        }
        let Ok(text) = fs::read_to_string(&path) else {
            continue;
        };
        let Ok(doc) = serde_json::from_str::<Value>(&text) else {
            continue;
        };
        if let Some(dialect) = doc.get("$schema") {
            let dialect = dialect.as_str().unwrap_or_default().to_string();
            found.insert(rel.to_str().unwrap().replace('\\', "/"), (dialect, doc));
        }
    }
    found
}

/// The `jsonschema` crate's verdict: `None` when it meta-validates and compiles.
fn rust_error(path: &Path, schema: &Value) -> Option<String> {
    if let Err(e) = jsonschema::meta::validate(schema) {
        return Some(format!("meta: {e}"));
    }
    let base = format!("file://{}", path.display());
    jsonschema::options()
        .with_base_uri(base)
        .build(schema)
        .err()
        .map(|e| format!("compile: {e}"))
}

/// Python's verdicts, path → `None` or its first error line.
fn python_verdicts(repo: &Path) -> (String, BTreeMap<String, Option<String>>) {
    let script = Path::new(env!("CARGO_MANIFEST_DIR")).join("tests/fixtures/schema_compile.py");
    let out = Command::new("uv")
        .args(["run", "--frozen", "python"])
        .arg(&script)
        .current_dir(repo)
        .output()
        .unwrap_or_else(|e| panic!("uv is needed for the Python side of this test: {e}"));
    assert!(
        out.status.success(),
        "{} failed: {}",
        script.display(),
        String::from_utf8_lossy(&out.stderr)
    );
    let doc: Value = serde_json::from_slice(&out.stdout).unwrap();
    let rows = doc
        .get("schemas")
        .unwrap()
        .as_array()
        .unwrap()
        .iter()
        .map(|r| {
            let ok = r.get("ok").unwrap().as_bool().unwrap();
            let error = r.get("error").unwrap().as_str().map(str::to_string);
            assert_eq!(ok, error.is_none(), "{r}");
            (r.get("path").unwrap().as_str().unwrap().to_string(), error)
        })
        .collect();
    (
        doc.get("jsonschema").unwrap().as_str().unwrap().to_string(),
        rows,
    )
}

#[test]
fn every_draft_2020_12_schema_compiles_in_rust_and_python() {
    let repo = repo();
    // Python runs on its own thread while the crate compiles the same files here.
    let python = std::thread::spawn({
        let repo = repo.clone();
        move || python_verdicts(&repo)
    });
    let found = discover(&repo);
    let mut other = Vec::new();
    let mut rust = BTreeMap::new();
    for (rel, (dialect, doc)) in &found {
        if dialect.trim_end_matches('#') == DRAFT_2020_12 {
            rust.insert(rel.as_str(), rust_error(&repo.join(rel), doc));
        } else {
            other.push(rel.as_str());
        }
    }
    let (py_version, python) = python.join().unwrap();
    let ours: Vec<&String> = found.keys().collect();
    let theirs: Vec<&String> = python.keys().collect();
    assert_eq!(ours, theirs, "Rust and Python found different schema files");

    let schemas = rust.len();
    let mut failures = Vec::new();
    for (rel, rust) in &rust {
        let py = python.get(*rel).cloned().flatten();
        if rust.is_some() || py.is_some() {
            failures.push(format!("{rel}: rust {rust:?} / python {py:?}"));
        }
    }
    let declared: Vec<&str> = OTHER_DIALECT.iter().map(|(p, _)| *p).collect();
    assert_eq!(other, declared, "documents outside draft 2020-12");
    assert!(
        failures.is_empty(),
        "{} of {schemas} draft 2020-12 schemas do not compile in both:\n{}",
        failures.len(),
        failures.join("\n")
    );
    assert!(schemas > 0, "no draft 2020-12 schema found");
    println!(
        "{schemas} draft 2020-12 schemas compile in both (jsonschema crate, Python jsonschema \
         {py_version}); {} other-dialect document(s) declared",
        other.len()
    );
}
