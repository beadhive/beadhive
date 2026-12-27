//! `bh config get` through the built shim: what it answers natively and what it hands to
//! Python (bh-kuaoyd).
//!
//! Each case runs the real binary in a scratch world (`BH_HOME`, `HOME`, the working
//! directory) with NO payload: `PATH` holds no `uv` and there is no environment to run,
//! so a delegation shows as the shim's "cannot install the Python payload" refusal (exit
//! 69) and nothing else. A native answer is whatever the port printed. So every case
//! below proves which side answered, without a Python in the loop; the byte parity of
//! the native answers with Python's is `tests/native_replay.rs` (the recorded corpus) and
//! `tests/native_config_parity.rs` (the subset's sample documents).
//!
//! While `config.get` is not native-owned (before its ownership commit) every case must
//! delegate, which these tests check too.
#![cfg(unix)]
#![allow(clippy::unwrap_used, clippy::expect_used, clippy::panic)]

use std::fs;
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};

use beadhive::EXIT_PAYLOAD_UNAVAILABLE;

const HOST: &str = "\
schema_version: 1
providers: [github]
work:
  max_commits: 4
  review_gate: human
managed_repos:
- provider: github
  org: acme
  repo: widgets
  prefix: wd
  work:
    review_gate: gh:pr
";

struct World {
    root: PathBuf,
}

#[derive(Debug)]
struct Out {
    stdout: String,
    stderr: String,
    code: Option<i32>,
}

impl Out {
    fn delegated(&self) -> bool {
        self.code == Some(i32::from(EXIT_PAYLOAD_UNAVAILABLE))
            && self.stdout.is_empty()
            && self
                .stderr
                .starts_with("bh: cannot install the Python payload")
    }
}

impl World {
    fn new(name: &str) -> Self {
        let root =
            std::env::temp_dir().join(format!("bh-native-config-{name}-{}", std::process::id()));
        let _ = fs::remove_dir_all(&root);
        for dir in ["bh", "home", "empty-path"] {
            fs::create_dir_all(root.join(dir)).unwrap();
        }
        fs::write(root.join("bh/config.yaml"), HOST).unwrap();
        Self { root }
    }

    fn path(&self, rel: &str) -> PathBuf {
        self.root.join(rel)
    }

    fn write(&self, rel: &str, text: &str) {
        let path = self.path(rel);
        fs::create_dir_all(path.parent().unwrap()).unwrap();
        fs::write(path, text).unwrap();
    }

    /// Runs `bh <args>` with `BH_HOME`, `HOME` and an empty `PATH`, plus `extra`
    /// (`BH_HOME` is dropped when `extra` sets it to `None`).
    fn run(&self, args: &[&str], extra: &[(&str, Option<&str>)]) -> Out {
        let mut cmd = Command::new(env!("CARGO_BIN_EXE_bh"));
        cmd.env_clear()
            .env("PATH", self.path("empty-path"))
            .env("HOME", self.path("home"))
            .env("BH_HOME", self.path("bh"))
            .env("LANG", "C.UTF-8")
            .current_dir(&self.root)
            .stdin(Stdio::null())
            .args(args);
        for (name, value) in extra {
            match value {
                Some(value) => cmd.env(name, value),
                None => cmd.env_remove(name),
            };
        }
        let out = cmd.output().unwrap();
        Out {
            stdout: String::from_utf8(out.stdout).unwrap(),
            stderr: String::from_utf8(out.stderr).unwrap(),
            code: out.status.code(),
        }
    }
}

impl Drop for World {
    fn drop(&mut self) {
        let _ = fs::remove_dir_all(&self.root);
    }
}

fn owned() -> bool {
    beadhive::catalog::is_native_owned("config.get")
}

/// `out` is the native answer `(stdout, stderr, code)`, or a delegation before the
/// switch.
fn answered(out: &Out, stdout: &str, stderr: &str, code: i32) {
    if owned() {
        assert_eq!(
            (out.stdout.as_str(), out.stderr.as_str(), out.code),
            (stdout, stderr, Some(code)),
            "{out:?}"
        );
    } else {
        assert!(out.delegated(), "not native-owned, yet answered: {out:?}");
    }
}

fn delegated(out: &Out, why: &str) {
    assert!(out.delegated(), "{why}: expected a delegation, got {out:?}");
}

#[test]
fn host_and_hive_layer_reads_are_answered_natively() {
    let w = World::new("reads");
    answered(
        &w.run(&["config", "get", "work.max_commits"], &[]),
        "4\n",
        "",
        0,
    );
    answered(
        &w.run(&["config", "get", "providers"], &[]),
        "[\"github\"]\n",
        "",
        0,
    );
    answered(
        &w.run(&["config", "get", "work"], &[]),
        "{\"max_commits\": 4, \"review_gate\": \"human\"}\n",
        "",
        0,
    );
    answered(
        &w.run(
            &["config", "get", "--scope", "host", "work.review_gate"],
            &[],
        ),
        "human\n",
        "",
        0,
    );
    // The hive layer: a registry entry, by prefix and by org/repo.
    answered(
        &w.run(&["config", "get", "hives.wd.work.review_gate"], &[]),
        "gh:pr\n",
        "",
        0,
    );
    answered(
        &w.run(&["config", "get", "hives.acme/widgets.prefix"], &[]),
        "wd\n",
        "",
        0,
    );
    answered(
        &w.run(&["config", "get", "--hive", "wd", "providers"], &[]),
        "[\"github\"]\n",
        "layer: config\n",
        0,
    );
    // Refusals whose wording is the contract.
    answered(
        &w.run(
            &["config", "get", "--hive", "wd", "--scope", "host", "work"],
            &[],
        ),
        "",
        "✗ --hive and --scope cannot be combined\n",
        1,
    );
    answered(
        &w.run(&["config", "get", "--scope", "everywhere", "work"], &[]),
        "",
        "✗ --scope must be 'fleet' or 'host', got 'everywhere'\n",
        1,
    );
}

#[test]
fn what_python_answers_with_more_than_the_host_document_delegates() {
    let w = World::new("unsure");
    // Not set: Python suggests a close key.
    delegated(
        &w.run(&["config", "get", "work.max_commit"], &[]),
        "a missing key",
    );
    // An unknown hive, and per-hive views.
    delegated(
        &w.run(&["config", "get", "hives.zz.repo"], &[]),
        "an unknown hive",
    );
    delegated(
        &w.run(&["config", "get", "--hive", "wd", "backfill"], &[]),
        "backfill view",
    );
    // A host document outside the subset, or not there at all.
    w.write(
        "bh/config.yaml",
        "schema_version: 1\notel:\n  enabled: false\n",
    );
    delegated(
        &w.run(&["config", "get", "schema_version"], &[]),
        "outside the subset",
    );
    w.write(
        "bh/config.yaml",
        "schema_version: 1\nwork:\n  max_commits: 0x10\n",
    );
    delegated(
        &w.run(&["config", "get", "work.max_commits"], &[]),
        "an ambiguous scalar",
    );
    fs::remove_file(w.path("bh/config.yaml")).unwrap();
    delegated(&w.run(&["config", "get", "work"], &[]), "no host file");
}

#[test]
fn the_fleet_layer_taking_part_delegates() {
    let w = World::new("fleet");
    answered(
        &w.run(&["config", "get", "work.max_commits"], &[]),
        "4\n",
        "",
        0,
    );
    // A key only the fleet layer sets.
    w.write(
        "bh/hq/fleet.yaml",
        "schema_version: 1\npassthrough:\n  bd_enabled: true\n",
    );
    delegated(
        &w.run(&["config", "get", "passthrough.bd_enabled"], &[]),
        "fleet-only key",
    );
    // A key the host sets and the fleet layer also sets (the host shadows the fleet).
    w.write(
        "bh/hq/fleet.yaml",
        "schema_version: 1\nwork:\n  max_commits: 9\n",
    );
    delegated(
        &w.run(&["config", "get", "work.max_commits"], &[]),
        "fleet-shadowed key",
    );
    // Even a key the fleet layer does not set: the merge and its validation take part.
    delegated(
        &w.run(&["config", "get", "providers"], &[]),
        "fleet present",
    );
    // The fleet layer named, or found through BH_HQ.
    fs::remove_dir_all(w.path("bh/hq")).unwrap();
    delegated(
        &w.run(&["config", "get", "--scope", "fleet", "work"], &[]),
        "--scope fleet",
    );
    w.write("elsewhere/fleet.yaml", "schema_version: 1\n");
    let hq = w.path("elsewhere");
    delegated(
        &w.run(
            &["config", "get", "work"],
            &[("BH_HQ", Some(hq.to_str().unwrap()))],
        ),
        "BH_HQ names an HQ checkout",
    );
    // A host that selects a central HQ (an `hq` section).
    w.write("bh/config.yaml", &format!("{HOST}hq:\n  route: api\n"));
    delegated(
        &w.run(&["config", "get", "work"], &[]),
        "a central HQ route",
    );
}

#[test]
fn bh_environment_overrides_resolve_as_python_does() {
    let w = World::new("env");
    // BH_CONFIG names the host document.
    w.write("other.yaml", "schema_version: 1\nwork:\n  max_commits: 6\n");
    let other = w.path("other.yaml");
    answered(
        &w.run(
            &["config", "get", "work.max_commits"],
            &[("BH_CONFIG", Some(other.to_str().unwrap()))],
        ),
        "6\n",
        "",
        0,
    );
    // Empty is unset: ~/.beadhive under HOME, and `~` expands from HOME.
    w.write(
        "home/.beadhive/config.yaml",
        "schema_version: 1\nwork:\n  max_commits: 2\n",
    );
    answered(
        &w.run(
            &["config", "get", "work.max_commits"],
            &[("BH_HOME", Some(""))],
        ),
        "2\n",
        "",
        0,
    );
    answered(
        &w.run(&["config", "get", "work.max_commits"], &[("BH_HOME", None)]),
        "2\n",
        "",
        0,
    );
    answered(
        &w.run(
            &["config", "get", "work.max_commits"],
            &[("BH_HOME", Some("~/.beadhive"))],
        ),
        "2\n",
        "",
        0,
    );
    // An empty BH_HQ is unset; a BH_HQ with nothing behind it leaves no fleet layer.
    answered(
        &w.run(
            &["config", "get", "work.max_commits"],
            &[("BH_HQ", Some(""))],
        ),
        "4\n",
        "",
        0,
    );
    let none = w.path("no-hq-here");
    answered(
        &w.run(
            &["config", "get", "work.max_commits"],
            &[("BH_HQ", Some(none.to_str().unwrap()))],
        ),
        "4\n",
        "",
        0,
    );
    // A pre-rebrand ~/.ws is migrated by Python's startup when BH_HOME is unset.
    fs::create_dir_all(w.path("home/.ws")).unwrap();
    delegated(
        &w.run(&["config", "get", "work"], &[("BH_HOME", None)]),
        "~/.ws migration",
    );
    answered(
        &w.run(&["config", "get", "work.max_commits"], &[]),
        "4\n",
        "",
        0,
    );
    // Spellings and variables only Python implements: legacy WS_*, a case-folded BH_*
    // (pydantic-settings reads names case-insensitively), and BH_* settings the ports
    // have not been shown to be indifferent to.
    for (name, value) in [
        ("WS_HOME", "/tmp"),
        ("bh_config", "/tmp/x.yaml"),
        ("bh_debug", "1"),
        ("WS_DEV", "dev/x"),
        ("BH_HQ_AUTHORITY_MODE", "trusted"),
        ("BH_WORK__MAX_COMMITS", "7"),
        ("PYTHONWARNINGS", "error"),
    ] {
        delegated(
            &w.run(
                &["config", "get", "work.max_commits"],
                &[(name, Some(value))],
            ),
            name,
        );
    }
}

/// The seat's own variables are native (bh-8snmro): `config get` reads none of them, so
/// each set answers as it does unset.
#[test]
fn the_seat_variables_answer_natively() {
    let w = World::new("seat-env");
    for (name, value) in [
        ("BH_DEV", "dev/x"),
        ("BH_DEV", "ctrl/watch"),
        ("BH_BD_PASS_ENABLED", "1"),
        ("BH_DEBUG", "1"),
    ] {
        answered(
            &w.run(
                &["config", "get", "work.max_commits"],
                &[(name, Some(value))],
            ),
            "4\n",
            "",
            0,
        );
    }
}

/// `BH_DURABLE_CACHE_DIR` places a framework cache at provisioning (bh-7l8l28): `config
/// get` does not read it, so it answers as it does unset. Another spelling of it, and the
/// cache variables beside it, stay Python's.
#[test]
fn the_durable_cache_variable_answers_natively_and_its_neighbours_do_not() {
    let w = World::new("durable-cache-env");
    let args = ["config", "get", "work.max_commits"];
    answered(
        &w.run(
            &args,
            &[("BH_DURABLE_CACHE_DIR", Some("/nonexistent/planted-cache"))],
        ),
        "4\n",
        "",
        0,
    );
    for name in [
        "bh_durable_cache_dir",
        "BH_DURABLE_CACHE_DIRS",
        "BH_TMPFS_CACHE_DIR",
        "BH_CACHE_MIN_FREE_BYTES",
    ] {
        delegated(&w.run(&args, &[(name, Some("planted"))]), name);
    }
}

#[test]
fn recognise_or_delegate() {
    let w = World::new("argv");
    answered(
        &w.run(
            &["config", "get", "work.max_commits"],
            &[("BH_NATIVE", Some(""))],
        ),
        "4\n",
        "",
        0,
    );
    for value in ["0", "1", "off"] {
        delegated(
            &w.run(
                &["config", "get", "work.max_commits"],
                &[("BH_NATIVE", Some(value))],
            ),
            &format!("BH_NATIVE={value}"),
        );
    }
    for args in [
        &["config", "get", "work", "--help"][..],
        &["config", "get", "-h"],
        &["config", "get", "--", "work"],
        &["config", "get", "work", "--nope"],
        &["config", "get"],
        &["config", "get", "a", "b"],
        &["config", "get", "work", "--scope"],
        &["--hive", "wd", "config", "get", "work"],
        &["config", "gte", "work"],
    ] {
        delegated(&w.run(args, &[]), &format!("{args:?}"));
    }
    delegated(
        &w.run(
            &["config", "get", "work"],
            &[("_BH_COMPLETE", Some("bash_source"))],
        ),
        "completion",
    );
}

#[test]
fn the_world_is_what_the_cases_assume() {
    // Guard the guard: a world whose HOST does not parse would make every case delegate.
    let w = World::new("guard");
    assert!(Path::new(&w.path("bh/config.yaml")).is_file());
    if owned() {
        assert!(!w.run(&["config", "get", "work"], &[]).delegated());
    }
}
