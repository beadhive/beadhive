//! The native config subset against the Python payload (bh-kuaoyd).
//!
//! `src/native/config/subset.rs` admits only host documents it claims the payload accepts
//! silently, and the shim answers `bh config get` from them. This test checks that claim
//! and the answers: it builds host documents from every shape's sample values
//! (`beadhive::native::config::sample_documents`), writes each as YAML (block style with
//! plain scalars, and with single-quoted ones), and runs the same `bh config get` cases
//! on both sides in identical scratch worlds:
//!
//! - the payload (`tests/fixtures/config_parity.py`, this checkout's environment through
//!   `uv run --locked --offline`, as `tests/anticheat_gate.rs` runs the gate) must accept
//!   every document: exit 0, nothing on stderr but what the case itself prints;
//! - the shim, with no payload to delegate to, must answer every case itself, byte for
//!   byte as the payload did (stdout, stderr, exit status).
//!
//! The cases read the large sections of every document; for the first two (one plain,
//! one quoted) also each top-level key, scalar leaves of each type, hive-layer keys
//! (`hives.<prefix>.…`), `--hive` and `--scope host`; and the `BH_CONFIG` / empty
//! `BH_HOME` overrides. Fail closed: no `uv`, a helper that fails or answers the wrong
//! number of cases, fails. It does not run in a `cargo package` tarball (no helper's
//! environment there), which it says.
#![cfg(unix)]
#![allow(clippy::unwrap_used, clippy::expect_used, clippy::panic)]

use std::fmt::Write as _;
use std::fs;
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};

use beadhive::native::config::sample_documents;
use serde_json::{json, Value};

const HELPER: &str = "crates/beadhive/tests/fixtures/config_parity.py";

fn checkout_root() -> Option<PathBuf> {
    let root = Path::new(env!("CARGO_MANIFEST_DIR")).join("../..");
    let manifest = fs::read_to_string(root.join("Cargo.toml")).ok()?;
    let is_workspace = manifest.contains("[workspace]") && manifest.contains("crates/beadhive");
    is_workspace.then(|| root.canonicalize().unwrap())
}

/// A string both YAML readers take as plain text.
fn plain_safe(s: &str) -> bool {
    s.starts_with(|c: char| c.is_ascii_alphabetic())
        && !s.ends_with(':')
        && s.chars()
            .all(|c| c.is_ascii_alphanumeric() || matches!(c, '.' | '_' | '/' | '-' | ':' | '+'))
        && !matches!(
            s.to_ascii_lowercase().as_str(),
            "y" | "n" | "yes" | "no" | "on" | "off" | "true" | "false" | "null" | "inf" | "nan"
        )
}

fn scalar(value: &Value, quote: bool) -> String {
    match value {
        Value::String(s) if !quote && plain_safe(s) => s.clone(),
        Value::String(s) => format!("'{}'", s.replace('\'', "''")),
        other => other.to_string(),
    }
}

/// `value` as block YAML at `indent`, strings plain where safe unless `quote`.
fn yaml(value: &Value, indent: usize, quote: bool, out: &mut String) {
    let pad = " ".repeat(indent);
    match value {
        Value::Object(map) => {
            for (key, item) in map {
                match item {
                    Value::Object(m) if !m.is_empty() => {
                        writeln!(out, "{pad}{key}:").unwrap();
                        yaml(item, indent + 2, quote, out);
                    }
                    Value::Array(a) if !a.is_empty() => {
                        writeln!(out, "{pad}{key}:").unwrap();
                        yaml(item, indent, quote, out);
                    }
                    Value::Object(_) => writeln!(out, "{pad}{key}: {{}}").unwrap(),
                    Value::Array(_) => writeln!(out, "{pad}{key}: []").unwrap(),
                    scalar_value => {
                        writeln!(out, "{pad}{key}: {}", scalar(scalar_value, quote)).unwrap();
                    }
                }
            }
        }
        Value::Array(items) => {
            for item in items {
                match item {
                    Value::Object(m) if !m.is_empty() => {
                        let mut inner = String::new();
                        yaml(item, indent + 2, quote, &mut inner);
                        let inner = inner.replacen(&" ".repeat(indent + 2), &format!("{pad}- "), 1);
                        out.push_str(&inner);
                    }
                    other => writeln!(out, "{pad}- {}", scalar(other, quote)).unwrap(),
                }
            }
        }
        other => writeln!(out, "{pad}{}", scalar(other, quote)).unwrap(),
    }
}

struct Case {
    args: Vec<String>,
    env: Vec<(String, String)>,
    cwd: PathBuf,
}

fn get(args: &[&str]) -> Vec<String> {
    ["config", "get"]
        .iter()
        .chain(args)
        .map(|a| (*a).to_string())
        .collect()
}

/// The `bh` argvs for document `doc`: its large sections (each run is a full payload
/// startup, about a second, so the cases are few); with `full`, also every top-level key,
/// scalar leaves of each type, `--scope host` and the hive-layer reads.
fn argvs_for(doc: &Value, full: bool) -> Vec<Vec<String>> {
    let present = |path: &str| doc.pointer(path).is_some();
    let mut keys: Vec<String> = if full {
        doc.as_object().unwrap().keys().cloned().collect()
    } else {
        ["work", "managed_repos", "schema_version"]
            .iter()
            .filter(|key| {
                doc.get(**key)
                    .is_some_and(|v| v.as_array().is_none_or(|a| !a.is_empty()))
            })
            .take(2)
            .map(|key| (*key).to_string())
            .collect()
    };
    if full {
        for leaf in [
            "work.review_gate",
            "work.max_commits",
            "passthrough.bd_enabled",
        ] {
            if present(&format!("/{}", leaf.replace('.', "/"))) {
                keys.push(leaf.to_string());
            }
        }
    }
    let mut argvs: Vec<Vec<String>> = keys.iter().map(|k| get(&[k])).collect();
    if full {
        argvs.push(get(&["--scope", "host", "schema_version"]));
        if let Some(prefix) = doc
            .pointer("/managed_repos/0/prefix")
            .and_then(Value::as_str)
        {
            argvs.push(get(&[&format!("hives.{prefix}.repo")]));
            argvs.push(get(&[&format!("hives.{prefix}.prefix")]));
            argvs.push(get(&["--hive", prefix, "schema_version"]));
        }
    }
    argvs
}

/// The override cases (document 0's world): `BH_CONFIG` names the host file; an empty
/// `BH_HOME` is unset (`~/.beadhive`).
fn override_cases(world: &Path, home: &Path, env: &[(String, String)]) -> Vec<Case> {
    let other = world.join("other.yaml");
    fs::write(&other, "schema_version: 1\nwork:\n  max_commits: 9\n").unwrap();
    let mut with_config = env.to_vec();
    with_config.push(("BH_CONFIG".into(), other.display().to_string()));
    fs::create_dir_all(home.join(".beadhive")).unwrap();
    fs::write(
        home.join(".beadhive/config.yaml"),
        "schema_version: 1\nproviders: [x]\n",
    )
    .unwrap();
    let mut empty_home = env.to_vec();
    empty_home.retain(|(name, _)| name != "BH_HOME");
    empty_home.push(("BH_HOME".into(), String::new()));
    vec![
        Case {
            args: get(&["work"]),
            env: with_config,
            cwd: world.to_path_buf(),
        },
        Case {
            args: get(&["providers"]),
            env: empty_home,
            cwd: world.to_path_buf(),
        },
    ]
}

/// Builds the world and the cases for document `k` (plain scalars for even `k`, quoted
/// for odd).
fn cases_for(base: &Path, k: usize, doc: &Value) -> Vec<Case> {
    let world = base.join(format!("doc{k}"));
    let (bh, home, path) = (
        world.join("bh"),
        world.join("home"),
        world.join("empty-path"),
    );
    for dir in [&bh, &home, &path] {
        fs::create_dir_all(dir).unwrap();
    }
    let mut text = String::new();
    yaml(doc, 0, k % 2 == 1, &mut text);
    fs::write(bh.join("config.yaml"), &text).unwrap();
    let env = vec![
        ("PATH".to_string(), path.display().to_string()),
        ("HOME".to_string(), home.display().to_string()),
        ("BH_HOME".to_string(), bh.display().to_string()),
        ("LANG".to_string(), "C.UTF-8".to_string()),
    ];
    let mut cases: Vec<Case> = argvs_for(doc, k < 2)
        .into_iter()
        .map(|args| Case {
            args,
            env: env.clone(),
            cwd: world.clone(),
        })
        .collect();
    if k == 0 {
        cases.extend(override_cases(&world, &home, &env));
    }
    cases
}

fn native(case: &Case) -> (String, String, i32) {
    let out = Command::new(env!("CARGO_BIN_EXE_bh"))
        .env_clear()
        .envs(case.env.iter().map(|(k, v)| (k, v)))
        .args(&case.args)
        .current_dir(&case.cwd)
        .stdin(Stdio::null())
        .output()
        .unwrap();
    (
        String::from_utf8(out.stdout).unwrap(),
        String::from_utf8(out.stderr).unwrap(),
        out.status.code().unwrap_or(-1),
    )
}

#[test]
fn the_payload_accepts_every_subset_sample_and_the_shim_answers_as_it_does() {
    let Some(root) = checkout_root() else {
        eprintln!("SKIPPED: not in a repository checkout; the payload parity runs from the workspace only");
        return;
    };
    let owned = beadhive::catalog::is_native_owned("config.get");
    let base = std::env::temp_dir().join(format!("bh-native-parity-{}", std::process::id()));
    let _ = fs::remove_dir_all(&base);
    let cases: Vec<Case> = sample_documents()
        .iter()
        .enumerate()
        .flat_map(|(k, doc)| cases_for(&base, k, doc))
        .collect();
    let spec: Vec<Value> = cases
        .iter()
        .map(|c| {
            json!({
                "args": c.args,
                "env": c.env.iter()
                    .map(|(k, v)| (k.clone(), Value::from(v.as_str())))
                    .collect::<serde_json::Map<String, Value>>(),
                "cwd": c.cwd.display().to_string(),
            })
        })
        .collect();
    let spec_path = base.join("cases.json");
    fs::write(&spec_path, serde_json::to_string(&spec).unwrap()).unwrap();
    let out = Command::new("uv")
        .args(["run", "--locked", "--offline", "python"])
        .arg(root.join(HELPER))
        .arg(&spec_path)
        .current_dir(&root)
        .stdin(Stdio::null())
        .output()
        .unwrap_or_else(|err| {
            panic!("cannot start uv ({err}): the parity check cannot run, which fails")
        });
    assert!(
        out.status.success(),
        "the payload helper failed ({}): {}",
        out.status,
        String::from_utf8_lossy(&out.stderr)
    );
    let results: Vec<Value> = serde_json::from_slice(&out.stdout).unwrap();
    assert_eq!(
        results.len(),
        cases.len(),
        "the helper answered a different number of cases"
    );
    let mut problems = Vec::new();
    for (case, python) in cases.iter().zip(&results) {
        let py = (
            python
                .get("stdout")
                .and_then(Value::as_str)
                .unwrap()
                .to_string(),
            python
                .get("stderr")
                .and_then(Value::as_str)
                .unwrap()
                .to_string(),
            i32::try_from(python.get("code").and_then(Value::as_i64).unwrap()).unwrap(),
        );
        let config = fs::read_to_string(case.cwd.join("bh/config.yaml")).unwrap_or_default();
        if py.2 != 0 {
            problems.push(format!(
                "the payload rejects what the native subset admits: {:?} -> {py:?}\n{config}",
                case.args
            ));
            continue;
        }
        let rs = native(case);
        if owned && rs != py {
            problems.push(format!(
                "{:?}: native {rs:?} != python {py:?}\n{config}",
                case.args
            ));
        }
        if !owned && rs.2 != i32::from(beadhive::EXIT_PAYLOAD_UNAVAILABLE) {
            problems.push(format!(
                "{:?}: answered natively while not native-owned: {rs:?}",
                case.args
            ));
        }
    }
    let _ = fs::remove_dir_all(&base);
    assert!(
        problems.is_empty(),
        "{} problems:\n{}",
        problems.len(),
        problems.join("\n")
    );
}
