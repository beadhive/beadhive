//! The native config editor against ruamel, the payload's own YAML round trip
//! (bh-ijbztw).
//!
//! `bh config set` / `unset` in the payload load the host document with ruamel, change
//! the tree and dump it back. The native port edits the text with `yaml-edit` instead
//! (`src/native/config/edit.rs`), so this is the differential that licenses it: the
//! bh-n0tooh spike's `yaml_roundtrip.py` edit set (its synthetic fixtures and edit
//! tables, applied by its own `ruamel_apply`, which re-implements `config_edit._set_in` /
//! `_unset_in` on the payload's `round_trip_yaml()` settings) plus edits shaped like the
//! oracle corpus's host config, plus layout probes, run through
//! `tests/fixtures/config_edit_oracle.py` (this checkout's environment through
//! `uv run --locked --offline`, as `tests/native_config_parity.rs` runs its helper).
//!
//! For every case the editor either:
//!
//! - writes EXACTLY the bytes ruamel wrote, or
//! - refuses, which delegates the command to the payload: a delegated shape.
//!
//! A case where it writes something else fails the test; so does a case ruamel itself
//! refuses (a missing key, a scalar on the path) that the editor writes anyway. The one
//! spike edit that differs from ruamel (a new key in a flow-mapping hive entry) is among
//! the cases, and so is every anchor and CRLF case: all of them delegate. Layout probes
//! pin the other half of the claim: a document the editor calls canonical (`canonical`)
//! is one ruamel writes back unchanged, so a lossless edit of it is what ruamel would
//! produce. Fail closed: no `uv`, a helper that fails, or a case set that is smaller than
//! the one this test was written for, fails, and so does an editor that accepts nothing.
//!
//! `BH_ROUNDTRIP_REAL_DIR` (optional) names a directory with private copies of
//! `config.yaml`, `fleet.yaml` and `hive.yaml`: the spike's real-document set, which is
//! never committed. When it is set the same bar applies to them.
#![cfg(unix)]
#![allow(clippy::unwrap_used, clippy::expect_used, clippy::panic)]

use std::collections::BTreeMap;
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};

use beadhive::native::config::edit::{apply, canonical, first_violation, Change};
use serde_json::Value;

const HELPER: &str = "crates/beadhive/tests/fixtures/config_edit_oracle.py";

/// The cases the editor must write natively, byte for byte (a floor, so an editor that
/// refuses everything cannot pass): the corpus-shaped host edits `bh config set` /
/// `unset` make on a document written by bh.
const MUST_BE_NATIVE: &[&str] = &[
    "corpus:noop",
    "corpus:set-int",
    "corpus:set-int-wider",
    "corpus:set-int-same",
    "corpus:set-string-same-width",
    "corpus:set-string-words-new",
    "corpus:set-string-colon-new",
    "corpus:set-bool",
    "corpus:set-bool-new",
    "corpus:set-new-leaf",
    "corpus:set-new-section",
    "corpus:set-list-over-flow",
    "corpus:unset-leaf",
    "corpus:unset-section",
    "corpus:unset-pruning",
    "corpus:unset-list",
    "spike:host-config:set-existing-int",
    "spike:host-config:set-new-leaf",
    "spike:host-config:set-beside-col0-comments",
    "spike:host-config:delete-prune",
];

/// Shapes ruamel treats differently from a lossless editor, which must stay delegated: a
/// quoted scalar's style, a comment's column, comments that move with a deleted node, a
/// new key after a parent's trailing comment, a list item or flow context.
const MUST_DELEGATE: &[&str] = &[
    "corpus:set-string-over-quoted",
    "corpus:set-string-wider",
    "corpus:set-string-narrower",
    "corpus:set-over-section",
    "corpus:set-through-scalar",
    "corpus:set-quoted-needed",
    "corpus:set-reserved-word",
    "corpus:set-numeric-string",
    "busy:set-list-new-nested",
    "busy:unset-first-leaf",
    "busy:unset-section",
    "busy:unset-first-key",
    "spike:host-config:append-needs-quotes",
    "spike:fleet:hive-set-in-flow-entry",
    "spike:anchors:set-in-anchored-map",
    "spike:host-config-crlf:set-existing-int",
];

fn checkout_root() -> Option<PathBuf> {
    let root = Path::new(env!("CARGO_MANIFEST_DIR")).join("../..");
    let manifest = std::fs::read_to_string(root.join("Cargo.toml")).ok()?;
    let is_workspace = manifest.contains("[workspace]") && manifest.contains("crates/beadhive");
    is_workspace.then(|| root.canonicalize().unwrap())
}

/// The edit as the editor takes it, or `None` for a shape it does not take by design (a
/// list index, an append, an unknown op).
fn change_of(edit: &Value) -> Option<(String, Vec<String>, Value)> {
    let op = edit.get("op")?.as_str()?.to_string();
    let path: Option<Vec<String>> = edit
        .get("path")?
        .as_array()?
        .iter()
        .map(|p| p.as_str().map(str::to_string))
        .collect();
    Some((op, path?, edit.get("value").cloned().unwrap_or(Value::Null)))
}

/// What the editor does with one case: `Some(output)` or `None` (delegates).
fn native(text: &str, edit: &Value) -> Result<String, String> {
    let (op, path, value) = change_of(edit).ok_or("a shape the editor does not take by design")?;
    let path: Vec<&str> = path.iter().map(String::as_str).collect();
    match op.as_str() {
        "noop" => canonical(text)
            .then(|| text.to_string())
            .ok_or_else(|| "not a canonical layout".to_string()),
        "set" => apply(
            text,
            &Change::Set {
                path: &path,
                value: &value,
            },
        )
        .map_err(str::to_string),
        "delete" => apply(text, &Change::Unset { path: &path }).map_err(str::to_string),
        _ => Err("an op the editor does not take".to_string()),
    }
}

/// The cases, as the helper (ruamel's side) prints them. Fail closed: no `uv`, a helper
/// that fails, or a case set smaller than the one this test was written for, fails.
fn ruamel_cases(root: &Path) -> Vec<Value> {
    let mut command = Command::new("uv");
    command
        .args(["run", "--locked", "--offline", "python"])
        .arg(root.join(HELPER));
    if let Ok(real) = std::env::var("BH_ROUNDTRIP_REAL_DIR") {
        command.arg(real);
    }
    let out = command
        .current_dir(root)
        .stdin(Stdio::null())
        .output()
        .unwrap_or_else(|err| {
            panic!("cannot start uv ({err}): the differential cannot run, which fails")
        });
    assert!(
        out.status.success(),
        "the ruamel helper failed ({}): {}",
        out.status,
        String::from_utf8_lossy(&out.stderr)
    );
    let cases: Vec<Value> = serde_json::from_slice(&out.stdout).unwrap();
    assert!(
        cases.len() >= 100,
        "the helper answered {} cases; the edit set this test was written for has 120",
        cases.len()
    );
    cases
}

#[test]
fn the_editor_matches_ruamel_on_the_spike_edit_set_or_delegates() {
    let Some(root) = checkout_root() else {
        eprintln!("SKIPPED: not in a repository checkout; the ruamel differential runs from the workspace only");
        return;
    };
    let cases = ruamel_cases(&root);
    let mut problems = Vec::new();
    let mut table: BTreeMap<String, (usize, usize)> = BTreeMap::new();
    let mut native_ids = Vec::new();
    for case in &cases {
        let id = case["id"].as_str().unwrap();
        let document = case["document"].as_str().unwrap();
        let text = case["text"].as_str().unwrap();
        let edit = &case["edit"];
        let ruamel = case["ruamel"].as_str();
        let probe = document.starts_with("probe:");
        let row = table.entry(document.to_string()).or_default();
        let done = native(text, edit);
        if std::env::var_os("BH_EDIT_DIFF_VERBOSE").is_some() {
            eprintln!(
                "{id}: {}",
                done.as_ref()
                    .map_or_else(|why| format!("delegates ({why})"), |_| "native".to_string())
            );
        }
        match (done.ok(), ruamel) {
            // A probe: the editor calls the layout canonical only when ruamel keeps it.
            (Some(_), Some(expected)) if probe && expected != text => {
                problems.push(format!("{id}: called canonical, but ruamel rewrites it"));
            }
            (Some(got), Some(expected)) if got == expected => {
                row.0 += 1;
                native_ids.push(id.to_string());
            }
            (Some(got), Some(expected)) => problems.push(format!(
                "{id}: native bytes differ from ruamel\n--- native\n{got}\n--- ruamel\n{expected}"
            )),
            (Some(got), None) => problems.push(format!(
                "{id}: ruamel refuses the edit but the editor wrote\n{got}"
            )),
            (None, _) => row.1 += 1,
        }
    }
    for case in cases
        .iter()
        .filter(|c| c["id"].as_str().is_some_and(|i| i.ends_with(":noop")))
    {
        let text = case["text"].as_str().unwrap();
        if let Some(line) = first_violation(text) {
            eprintln!(
                "{}: not canonical at line {line}",
                case["id"].as_str().unwrap()
            );
        }
    }
    for (document, (matched, delegated)) in &table {
        eprintln!("{document:34} native byte-identical {matched:3}   delegated {delegated:3}");
    }
    for id in MUST_DELEGATE {
        if native_ids.iter().any(|n| n == id) {
            problems.push(format!(
                "{id}: a shape that must stay delegated was edited natively"
            ));
        }
        if !cases.iter().any(|c| c["id"].as_str() == Some(id)) {
            problems.push(format!("{id}: not among the cases (a renamed edit?)"));
        }
    }
    for id in MUST_BE_NATIVE {
        if !native_ids.iter().any(|n| n == id) {
            problems.push(format!(
                "{id}: expected to be edited natively, byte for byte"
            ));
        }
    }
    assert!(
        problems.is_empty(),
        "{} problem(s):\n{}",
        problems.len(),
        problems.join("\n")
    );
}
