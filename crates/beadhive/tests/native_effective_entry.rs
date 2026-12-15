//! The native schema-2 effective-config entry reader against its oracle, the Python
//! payload (bh-rl4txx; Rust ADR Decision 9).
//!
//! A planted trusted `hq.route: api` host: a temp `HOME` and `BH_HOME`, a host
//! `config.yaml` with an `hq` section (outside the strict native subset, R6), an HQ
//! checkout directory (R4), a learned fleet authority mode (R5), an owner-only restore
//! floor and a complete setup cache. The helper
//! (`tests/fixtures/effective_entry_oracle.py`, this checkout's environment through
//! `uv run --locked --offline`, as `tests/native_config_parity.rs` runs its helper) runs
//! each `bh config get` case twice as fresh processes with the wall clock fixed: the
//! first reads a planted HQ snapshot and writes the real schema-2 entry, the second must
//! be served from it. Then the native decision, with the same clock and this checkout as
//! the payload, must be that served answer byte for byte (stdout, stderr with the
//! authority banner, exit status).
//!
//! The same helper pins the shared tables and digests: the selecting, exact-case and
//! refusing variable lists, the input names, the schema and directory, `env_sha256` under
//! several environments (set, set-but-empty, unset, non-ASCII), and `code`, the payload
//! identity the native walk recomputes.
//!
//! Nothing here reads the real home or the real cache: every path is under the temp
//! world, and the helper swaps its own environment for the planted one before it imports
//! the payload. Fail closed: no `uv`, or a helper that fails, fails. It does not run in a
//! `cargo package` tarball (no helper's environment there), which it says.
#![cfg(unix)]
#![allow(clippy::unwrap_used, clippy::expect_used, clippy::panic)]

use std::ffi::OsString;
use std::fs;
use std::io::Write as _;
use std::os::unix::fs::{OpenOptionsExt, PermissionsExt};
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};

use beadhive::native::config::entry;
use beadhive::native::decide_for_conformance;
use serde_json::{json, Value};

const HELPER: &str = "crates/beadhive/tests/fixtures/effective_entry_oracle.py";

/// The planted clock: any fixed instant; both sides read it, nothing sleeps.
const NOW: f64 = 1_000_000.0;

const FLEET: &str = "\
schema_version: 1
hq:
  mode: dolt-server
work:
  max_commits: 3
  review_gate: human
managed_repos:
- provider: github
  org: planted
  repo: widgets
  prefix: wd
";

const CASES: [&[&str]; 5] = [
    &["config", "get", "work.max_commits"],
    &["config", "get", "work"],
    &["config", "get", "hives.wd.repo"],
    &["config", "get", "work.max_commits", "--hive", "wd"],
    &["config", "get", "hq.route"],
];

fn checkout_root() -> Option<PathBuf> {
    let root = Path::new(env!("CARGO_MANIFEST_DIR")).join("../..");
    let manifest = fs::read_to_string(root.join("Cargo.toml")).ok()?;
    let is_workspace = manifest.contains("[workspace]") && manifest.contains("crates/beadhive");
    is_workspace.then(|| root.canonicalize().unwrap())
}

fn private(path: &Path, bytes: &[u8]) {
    let mut file = fs::OpenOptions::new()
        .write(true)
        .create(true)
        .truncate(true)
        .mode(0o600)
        .open(path)
        .unwrap();
    file.write_all(bytes).unwrap();
}

struct World {
    root: PathBuf,
}

impl Drop for World {
    fn drop(&mut self) {
        let _ = fs::remove_dir_all(&self.root);
    }
}

impl World {
    fn new() -> Self {
        let root = std::env::temp_dir()
            .join(format!("bh-native-effective-entry-{}", std::process::id()))
            .canonicalize_parent();
        let _ = fs::remove_dir_all(&root);
        for dir in ["home", "bh/state", "bh/hq", "cwd"] {
            fs::create_dir_all(root.join(dir)).unwrap();
        }
        let floor = root.join("bh/state/api-floor.json");
        private(&floor, b"{\"head\": \"planted\"}");
        private(
            &root.join("bh/state/hq-fleet-authority-mode.json"),
            br#"{"config_head": "cccccccccccccccccccccccccccccccccccccccc", "learned_at": 0, "mode": "trusted", "via": "api"}"#,
        );
        fs::write(
            root.join("bh/config.yaml"),
            format!(
                "hq:\n  route: api\n  authority_mode: trusted\n  api:\n    url: https://hq.test\n    floor_path: {}\n",
                floor.display()
            ),
        )
        .unwrap();
        fs::write(root.join("bh/setup-state.json"), "{\"setup\": true}").unwrap();
        fs::set_permissions(root.join("bh"), fs::Permissions::from_mode(0o700)).unwrap();
        Self { root }
    }

    fn env(&self) -> Vec<(String, String)> {
        vec![
            ("HOME".into(), self.text("home")),
            ("BH_HOME".into(), self.text("bh")),
            ("PATH".into(), "/usr/bin:/bin".into()),
            ("LANG".into(), "C.UTF-8".into()),
        ]
    }

    fn text(&self, rel: &str) -> String {
        self.root.join(rel).to_str().unwrap().to_string()
    }
}

trait CanonicalParent {
    fn canonicalize_parent(self) -> PathBuf;
}

impl CanonicalParent for PathBuf {
    /// The path with its parent resolved: the entry records resolved paths, and a temp
    /// directory reached through a symlink would otherwise name the HOST file twice.
    fn canonicalize_parent(self) -> PathBuf {
        let name = self.file_name().unwrap().to_owned();
        self.parent().unwrap().canonicalize().unwrap().join(name)
    }
}

fn as_map(pairs: &[(String, String)]) -> Value {
    Value::Object(
        pairs
            .iter()
            .map(|(k, v)| (k.clone(), Value::String(v.clone())))
            .collect(),
    )
}

fn os_pairs(pairs: &[(String, String)]) -> Vec<(OsString, OsString)> {
    pairs.iter().map(|(k, v)| (k.into(), v.into())).collect()
}

fn strings(value: &Value) -> Vec<String> {
    value
        .as_array()
        .unwrap()
        .iter()
        .map(|v| v.as_str().unwrap().to_string())
        .collect()
}

/// `value[key]`, which the test requires to be there.
fn at<'a>(value: &'a Value, key: &str) -> &'a Value {
    value
        .get(key)
        .unwrap_or_else(|| panic!("the oracle's report has no {key}"))
}

/// The environments `env_sha256` is compared under: the world; every selecting name set
/// (one non-ASCII); an empty HOME and an empty `BH_CONFIG`; and nothing but HOME.
fn digest_envs(world: &World) -> Vec<Vec<(String, String)>> {
    let env = world.env();
    let mut every: Vec<(String, String)> = env.clone();
    for name in entry::SELECTING_ENV {
        if !every.iter().any(|(k, _)| k == name) {
            every.push(((*name).to_string(), format!("{name}-värde")));
        }
    }
    every.push(("UNRELATED".into(), "x".into()));
    let mut emptied: Vec<(String, String)> = env
        .iter()
        .map(|(k, v)| {
            (
                k.clone(),
                if k == "HOME" {
                    String::new()
                } else {
                    v.clone()
                },
            )
        })
        .collect();
    emptied.push(("BH_CONFIG".into(), String::new()));
    let only_home = vec![("HOME".to_string(), world.text("home"))];
    vec![env, every, emptied, only_home]
}

/// Runs the oracle helper in `world`; its report.
fn oracle(root: &Path, world: &World, envs: &[Vec<(String, String)>]) -> Value {
    let spec = json!({
        "env": as_map(&world.env()),
        "cwd": world.text("cwd"),
        "now": NOW,
        "fleet": FLEET,
        "runs": CASES,
        "digest_envs": envs.iter().map(|e| as_map(e)).collect::<Vec<_>>(),
    });
    let spec_path = world.root.join("spec.json");
    fs::write(&spec_path, serde_json::to_vec(&spec).unwrap()).unwrap();
    let out = Command::new("uv")
        .args(["run", "--locked", "--offline", "python"])
        .arg(root.join(HELPER))
        .arg(&spec_path)
        .current_dir(root)
        .stdin(Stdio::null())
        .output()
        .unwrap_or_else(|err| {
            panic!("cannot start uv ({err}): the oracle cannot run, which fails")
        });
    assert!(
        out.status.success(),
        "the oracle helper failed ({}): {}",
        out.status,
        String::from_utf8_lossy(&out.stderr)
    );
    serde_json::from_slice(&out.stdout).unwrap()
}

/// The shared tables and digests: both sides name the same variables and inputs, and hash
/// the environment and the payload alike.
fn tables_and_digests_agree(report: &Value, envs: &[Vec<(String, String)>]) {
    let names = at(report, "names");
    assert_eq!(strings(at(names, "selecting")), entry::SELECTING_ENV);
    assert_eq!(strings(at(names, "exact_case")), entry::EXACT_CASE_ENV);
    assert_eq!(strings(at(names, "refusing")), entry::REFUSING_ENV);
    assert_eq!(strings(at(names, "inputs")), entry::INPUTS);
    assert_eq!(at(names, "schema"), &json!(entry::SCHEMA));
    assert_eq!(at(names, "dir"), &json!(entry::DIR));
    let digests = at(report, "digests").as_array().unwrap();
    assert_eq!(digests.len(), envs.len());
    for (python, vars) in digests.iter().zip(envs) {
        assert_eq!(
            python.as_str().unwrap(),
            entry::env_digest_of(&os_pairs(vars)),
            "env_sha256 under {vars:?}"
        );
    }
    let (package, purelib) = payload(report);
    assert_eq!(
        entry::code_identity(&package, &purelib).unwrap(),
        at(report, "code").as_str().unwrap(),
        "the payload's code identity"
    );
}

/// The payload the helper ran: its package directory and purelib.
fn payload(report: &Value) -> (PathBuf, PathBuf) {
    let dir = |key: &str| PathBuf::from(at(report, key).as_str().unwrap());
    (dir("package"), dir("purelib"))
}

/// Python wrote one answerable entry, the same for every case.
fn python_wrote_an_answerable_entry(report: &Value, env: &[(String, String)]) {
    let entries = at(report, "entries").as_array().unwrap();
    assert_eq!(entries.len(), CASES.len());
    let first = entries
        .first()
        .unwrap()
        .as_array()
        .unwrap()
        .first()
        .unwrap();
    for (case, written) in CASES.iter().zip(entries) {
        assert_eq!(
            written.as_array().unwrap(),
            std::slice::from_ref(first),
            "{case:?}"
        );
    }
    for (field, want) in [
        ("schema", json!(2)),
        ("route", json!("api")),
        ("nudges", json!(0)),
        ("stale", json!(false)),
        ("editable", json!(false)),
        ("code", at(report, "code").clone()),
        ("env_sha256", json!(entry::env_digest_of(&os_pairs(env)))),
    ] {
        assert_eq!(at(first, field), &want, "the entry's {field}");
    }
}

#[test]
fn a_verified_entry_answers_what_python_serves_from_it_and_both_sides_agree_on_its_digests() {
    let Some(root) = checkout_root() else {
        eprintln!(
            "SKIPPED: {} is not in a repository checkout (a cargo package tarball has no \
             payload environment); the effective-entry oracle runs from the workspace only",
            env!("CARGO_MANIFEST_DIR")
        );
        return;
    };
    let world = World::new();
    let env = world.env();
    let envs = digest_envs(&world);
    let report = oracle(&root, &world, &envs);
    tables_and_digests_agree(&report, &envs);
    python_wrote_an_answerable_entry(&report, &env);
    let (package, purelib) = payload(&report);
    let native = |case: &[&str], now: f64| {
        let args: Vec<OsString> = case.iter().map(OsString::from).collect();
        let cwd = world.root.join("cwd");
        decide_for_conformance(&args, os_pairs(&env), &cwd, now, &package, &purelib)
    };
    let served = at(&report, "served").as_array().unwrap();
    let writer = at(&report, "writer").as_array().unwrap();
    for ((case, python), wrote) in CASES.iter().zip(served).zip(writer) {
        assert_eq!(
            python, wrote,
            "{case:?}: Python served what it printed live"
        );
        assert_eq!(at(python, "code"), &json!(0), "{case:?}: {python}");
        let (stdout, stderr, code) =
            native(case, NOW).unwrap_or_else(|reason| panic!("{case:?} delegated: {reason}"));
        assert_eq!(
            (
                String::from_utf8(stdout).unwrap(),
                String::from_utf8(stderr).unwrap(),
                i64::from(code)
            ),
            (
                at(python, "stdout").as_str().unwrap().to_string(),
                at(python, "stderr").as_str().unwrap().to_string(),
                at(python, "code").as_i64().unwrap()
            ),
            "{case:?}"
        );
    }
    // The entry's window ends, as Python's does: the native side delegates then.
    let first = CASES.first().unwrap();
    assert_eq!(
        native(first, NOW + 30.0),
        Err("outside the entry's validity window")
    );
}
