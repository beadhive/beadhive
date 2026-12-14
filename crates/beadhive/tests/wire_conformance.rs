//! The Python-against-Rust `--json` conformance test (bh-j2yucg; Rust ADR Decision 3).
//!
//! 1. **The M3 replay corpus.** For every M3 operation, its catalog `result_schema` has a
//!    Rust type ([`wire::Schema`]), and every `--json` case recorded from the Python
//!    commands (`tests/oracle/corpus/<operation>/<case>.stdout`, written only by `just
//!    oracle-record` in the hermetic fixture worlds) parses as that type and re-emits
//!    byte for byte: the same key order, the same values, the same layout.
//! 2. **Python-produced edge cases** (`tests/fixtures/wire_conformance.py`, run with the
//!    checkout's Python): strings, controls, astral code points, the float repr sweep,
//!    nesting and unsorted keys in each `json.dumps` layout, and envelopes printed by the
//!    real `beadhive.jsonout`, which [`wire::envelope`] must rebuild natively.
//!
//! A case that cannot be read, a stdout that does not parse, or a selected case with
//! nothing to compare fails the test; nothing is skipped silently.
#![allow(clippy::unwrap_used, clippy::expect_used, clippy::panic)]

use std::collections::BTreeSet;
use std::fs;
use std::path::{Path, PathBuf};
use std::process::Command;

use beadhive::catalog;
use beadhive::wire::{self, Dumps};
use serde_json::Value;

/// The M3 operations: `docs/spikes/bh-4ac0he-verdict.md` "Input for the M1–M3 replan /
/// M3" (from the `bh-37jb2y` command profile), as recorded under `tests/oracle/corpus`.
/// `bh --version` has no catalog operation (the catalog excludes the root callback).
const M3_OPERATIONS: [&str; 11] = [
    "bd",
    "config.get",
    "config.set",
    "config.unset",
    "hive.context",
    "work.brief",
    "work.issue",
    "work.list",
    "work.ready",
    "work.show",
    "worktree.path",
];

/// Cases that carry a JSON flag but print no JSON document, and why.
const NOT_A_DOCUMENT: [(&str, &str, &str); 4] = [
    (
        "bd",
        "all-fleet-json",
        "a routed `bh -a bd`: bd's document sits between the fan-out's frames and summary",
    ),
    (
        "bd",
        "routed-list-json",
        "a routed `bh --hive bd`: bd's document sits between a frame and the summary",
    ),
    (
        "config.set",
        "json-list",
        "`--json` parses the VALUE as JSON; stdout is the human `✓ key = value` line",
    ),
    (
        "hive.context",
        "hook-json-outside-a-hive",
        "outside a hive the hook prints nothing, the documented contract",
    ),
];

/// The layout each operation's `--json` stdout has. bd-backed verbs pass bd's own
/// indented UTF-8 through; `hive context --hook-json` and `work show --json` are a bare
/// `json.dumps(obj)`.
fn layout(operation: &str) -> Dumps {
    match operation {
        "bd" | "work.issue" | "work.list" | "work.ready" => Dumps::INDENT2_UTF8,
        "hive.context" | "work.show" => Dumps::COMPACT,
        other => panic!("no recorded --json layout for {other}; add one with its evidence"),
    }
}

fn repo() -> PathBuf {
    let root = Path::new(env!("CARGO_MANIFEST_DIR")).join("../..");
    assert!(
        root.join("pyproject.toml").is_file() && root.join("tests/oracle/corpus").is_dir(),
        "the crate is not inside a beadhive checkout ({})",
        root.display()
    );
    root
}

/// `args` and `status.code` of a trycmd `<case>.toml`. The corpus writes `args` as one
/// line of basic strings, which is also a JSON array; anything else fails loudly.
fn case_toml(path: &Path) -> (Vec<String>, i64) {
    let text = fs::read_to_string(path).unwrap();
    let value = |key: &str| {
        let line = text
            .lines()
            .find_map(|l| l.strip_prefix(key).map(str::trim))
            .and_then(|l| l.strip_prefix('='));
        line.unwrap_or_else(|| panic!("{}: no `{key}` line", path.display()))
            .trim()
    };
    let args = serde_json::from_str(value("args")).unwrap_or_else(|e| {
        panic!(
            "{}: `args` is not one line of basic strings: {e}",
            path.display()
        )
    });
    let code = value("status.code").parse().unwrap();
    (args, code)
}

/// The first line where `got` and `want` differ, for a readable failure.
fn first_difference(got: &str, want: &str) -> String {
    let (g, w): (Vec<_>, Vec<_>) = (got.lines().collect(), want.lines().collect());
    let n = g.iter().zip(&w).take_while(|(a, b)| a == b).count();
    format!(
        "line {}: rust {:?} / python {:?}",
        n + 1,
        g.get(n).copied().unwrap_or("<end>"),
        w.get(n).copied().unwrap_or("<end>")
    )
}

/// `text` parsed as `schema`, re-emitted in `layout` with the newline the CLI prints.
fn round_trip(schema: wire::Schema, layout: Dumps, text: &str, what: &str) {
    let value = schema.parse(text).unwrap_or_else(|e| panic!("{what}: {e}"));
    let mut again = layout.dumps(&value).unwrap();
    if text.ends_with('\n') {
        again.push('\n');
    }
    assert!(again == text, "{what}: {}", first_difference(&again, text));
}

#[test]
fn every_m3_json_case_round_trips_byte_for_byte() {
    let corpus = repo().join("tests/oracle/corpus");
    let recorded: BTreeSet<String> = fs::read_dir(&corpus)
        .unwrap()
        .map(|e| e.unwrap().file_name().to_string_lossy().into_owned())
        .collect();
    let m3: BTreeSet<String> = M3_OPERATIONS.iter().map(ToString::to_string).collect();
    assert_eq!(recorded, m3, "the corpus's operations are not the M3 set");

    let mut covered = BTreeSet::new();
    let mut excluded = BTreeSet::new();
    let mut documents = 0;
    for op in M3_OPERATIONS {
        let operation = catalog::operation(op).unwrap_or_else(|| panic!("{op} not in catalog"));
        let schema = wire::Schema::for_urn(operation.result_schema).unwrap_or_else(|| {
            panic!(
                "{op}: no Rust type for its result schema {}",
                operation.result_schema
            )
        });
        let mut cases: Vec<PathBuf> = fs::read_dir(corpus.join(op))
            .unwrap()
            .map(|e| e.unwrap().path())
            .filter(|p| p.extension().is_some_and(|x| x == "toml"))
            .collect();
        cases.sort();
        assert!(!cases.is_empty(), "{op}: no recorded cases");
        for toml in cases {
            let (args, code) = case_toml(&toml);
            if !args.iter().any(|a| a == "--json" || a == "--hook-json") {
                continue;
            }
            let case = toml.file_stem().unwrap().to_string_lossy().into_owned();
            let stdout = fs::read_to_string(toml.with_extension("stdout")).unwrap();
            if NOT_A_DOCUMENT
                .iter()
                .any(|(o, c, _)| *o == op && *c == case)
            {
                excluded.insert((op, case));
                continue;
            }
            assert_eq!(code, 0, "{op}/{case}: a --json case that is not exit 0");
            round_trip(schema, layout(op), &stdout, &format!("{op}/{case}"));
            covered.insert(op);
            documents += 1;
        }
    }
    let declared: BTreeSet<_> = NOT_A_DOCUMENT
        .iter()
        .map(|(o, c, _)| (*o, (*c).to_string()))
        .collect();
    assert_eq!(excluded, declared, "a declared non-document case is gone");
    let expected: BTreeSet<&str> = [
        "bd",
        "hive.context",
        "work.issue",
        "work.list",
        "work.ready",
        "work.show",
    ]
    .into();
    assert_eq!(
        covered, expected,
        "operations with a round-tripped --json case"
    );
    assert!(documents >= expected.len());
    println!("{documents} recorded --json documents round-tripped across {covered:?}");
}

/// The fixture's document, produced by the checkout's own Python (`uv run`).
fn python_cases() -> Value {
    let root = repo();
    let script = Path::new(env!("CARGO_MANIFEST_DIR")).join("tests/fixtures/wire_conformance.py");
    let out = Command::new("uv")
        .args(["run", "--frozen", "python"])
        .arg(&script)
        .current_dir(&root)
        .output()
        .unwrap_or_else(|e| panic!("uv is needed for the Python side of this test: {e}"));
    assert!(
        out.status.success(),
        "{} failed: {}",
        script.display(),
        String::from_utf8_lossy(&out.stderr)
    );
    serde_json::from_slice(&out.stdout).unwrap()
}

#[test]
fn python_produced_edge_cases_round_trip_and_envelopes_rebuild() {
    let doc = python_cases();
    let cases = doc.get("cases").unwrap().as_array().unwrap();
    assert!(cases.len() >= 24, "too few cases: {}", cases.len());
    for case in cases {
        let name = case.get("name").unwrap().as_str().unwrap();
        let layout = match case.get("style").unwrap().as_str().unwrap() {
            "COMPACT" => Dumps::COMPACT,
            "JSONOUT" => Dumps::JSONOUT,
            "INDENT2_UTF8" => Dumps::INDENT2_UTF8,
            other => panic!("{name}: unknown style {other}"),
        };
        round_trip(
            wire::Schema::JsonValue,
            layout,
            case.get("text").unwrap().as_str().unwrap(),
            name,
        );
    }
    let envelopes = doc.get("envelopes").unwrap().as_array().unwrap();
    assert!(envelopes.len() >= 4);
    for e in envelopes {
        let command = e.get("command").unwrap().as_str().unwrap();
        let stdout = e.get("stdout").unwrap().as_str().unwrap();
        // Parsed and re-emitted ...
        round_trip(
            wire::Schema::JsonValue,
            Dumps::JSONOUT,
            stdout,
            &format!("emit {command}"),
        );
        // ... and built natively from the payload.
        let Value::Object(payload) =
            wire::parse(e.get("payload").unwrap().as_str().unwrap()).unwrap()
        else {
            panic!("{command}: payload is not an object");
        };
        let version = e.get("schema_version").unwrap().as_u64().unwrap();
        let built = wire::emit(&wire::envelope(command, version, payload)).unwrap();
        assert!(
            built == stdout,
            "envelope {command}: {}",
            first_difference(&built, stdout)
        );
    }
    println!(
        "{} Python {} cases and {} envelopes conform",
        cases.len(),
        doc.get("python").unwrap(),
        envelopes.len()
    );
}
