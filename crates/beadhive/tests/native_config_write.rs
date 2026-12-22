//! `bh config set` / `unset` on the native shim against the Python payload (bh-ijbztw).
//!
//! Each case is a host document and one `bh config set|unset` argv, run twice in
//! identical scratch worlds: on the payload (`tests/fixtures/config_parity.py`, this
//! checkout's environment through `uv run --locked --offline`, as
//! `tests/native_config_parity.rs` runs it) and on the built shim with no payload to
//! delegate to. A case is one of:
//!
//! - **native**: the shim must answer it itself, and match the payload on stdout, stderr,
//!   the exit status, the BYTES of the host config afterwards and the files the write
//!   leaves beside it (the lock file, no temporary file);
//! - **delegated**: the shim must delegate (exit `EXIT_PAYLOAD_UNAVAILABLE`, since there
//!   is no payload), print nothing and leave the host config exactly as it was. Nothing
//!   of the payload's answer is compared for it, so the payload does not run it
//!   (bh-pxwg1m: about 3 s of payload start-up each); the table still records what the
//!   delegation is for.
//!
//! The cases the corpus records (`tests/oracle/corpus/config.set`, `config.unset`) are
//! among them in spirit, but the corpus replay checks those; this checks the rest: every
//! value kind, a document with comments and blank lines, a quoted scalar, fleet scope,
//! fleet-owned keys, schema violations, a missing key, `BH_NATIVE=0`. Fail closed: no
//! `uv`, a helper that fails or answers the wrong number of cases fails.
#![cfg(unix)]
#![allow(clippy::unwrap_used, clippy::expect_used, clippy::panic)]

use std::collections::BTreeSet;
use std::fs;
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};

use serde_json::{json, Value};

const HELPER: &str = "crates/beadhive/tests/fixtures/config_parity.py";

/// A host document bh wrote (the oracle corpus's shape).
const PLAIN: &str = "# Fixture host config. Every value here is planted.\nschema_version: 1\nproviders: [github]\nwork:\n  max_commits: 4\n  review_gate: human   # planted\n  validate_cmd: 'true'\npassthrough:\n  bd_enabled: true\n";

/// A document with blank lines, comments between entries, an unquoted command and a
/// block list.
const BUSY: &str = "schema_version: 1\n\n# the providers\nproviders:\n  - github\n  - gitlab   # second\n\n# work settings\nwork:\n  max_commits: 4\n  review_gate: human\n  validate_cmd: just check\n  integration_branch: main\n";

/// A document ruamel would lay out differently (four-space indent).
const WIDE: &str = "schema_version: 1\nwork:\n    max_commits: 4\n";

/// A parent mapping followed by a trailing comment, where ruamel puts a new key after the
/// comment.
const TRAILING: &str = "schema_version: 1\nwork:\n  max_commits: 4\n# note\n";

/// Nothing a lossless editor could get wrong: plain scalars, no comments.
const BARE: &str = "schema_version: 1\nproviders:\n  - github\nwork:\n  max_commits: 4\n  review_gate: human\n  validate_cmd: just check\npassthrough:\n  bd_enabled: true\n  git_enabled: false\n";

struct Case {
    name: &'static str,
    config: &'static str,
    args: &'static [&'static str],
    native: bool,
    env: &'static [(&'static str, &'static str)],
    switch: Switch,
}

/// A `$BH_HOME/switch.json` planted before the case runs (host runtime ADR Decision 13:
/// the freeze rule is the payload's to apply, so the shim must delegate on any of them).
#[derive(Clone, Copy, PartialEq)]
enum Switch {
    Absent,
    Regular,
    Dangling,
}

const fn native(name: &'static str, config: &'static str, args: &'static [&'static str]) -> Case {
    Case {
        name,
        config,
        args,
        native: true,
        env: &[],
        switch: Switch::Absent,
    }
}

const fn delegated(
    name: &'static str,
    config: &'static str,
    args: &'static [&'static str],
) -> Case {
    Case {
        name,
        config,
        args,
        native: false,
        env: &[],
        switch: Switch::Absent,
    }
}

/// `set` cases that must be answered natively.
fn set_cases() -> Vec<Case> {
    vec![
        // bh-8snmro: each native variable set, the write the same as the payload's.
        seated(
            "seat-dev-set",
            true,
            &[("BH_DEV", "dev/x")],
            &["config", "set", "work.max_commits", "9"],
        ),
        seated(
            "seat-dev-unset",
            true,
            &[("BH_DEV", "cust/x")],
            &["config", "unset", "work.max_commits"],
        ),
        seated(
            "seat-debug-set",
            true,
            &[("BH_DEBUG", "1")],
            &["config", "set", "passthrough.bd_enabled", "false"],
        ),
        seated(
            "seat-bd-pass-set",
            true,
            &[("BH_BD_PASS_ENABLED", "0")],
            &["config", "set", "passthrough.bd_enabled", "false"],
        ),
        // set: every value kind, plain and busy documents
        native(
            "set-bool-true",
            PLAIN,
            &["config", "set", "passthrough.bd_enabled", "true"],
        ),
        native(
            "set-bool-false-cased",
            PLAIN,
            &["config", "set", "passthrough.bd_enabled", "False"],
        ),
        native(
            "set-bool-new-key",
            PLAIN,
            &["config", "set", "passthrough.git_enabled", "true"],
        ),
        native(
            "set-int",
            PLAIN,
            &["config", "set", "work.max_commits", "9"],
        ),
        native(
            "set-int-padded",
            PLAIN,
            &["config", "set", "work.max_commits", "0007"],
        ),
        native(
            "set-int-wide",
            PLAIN,
            &["config", "set", "work.max_commits", "1000"],
        ),
        native(
            "set-string-same-width",
            PLAIN,
            &["config", "set", "work.review_gate", "agent"],
        ),
        native(
            "set-string-host-scope",
            PLAIN,
            &["config", "set", "--scope", "host", "work.max_commits", "7"],
        ),
        native(
            "set-json-list",
            PLAIN,
            &[
                "config",
                "set",
                "--json",
                "providers",
                "[\"github\", \"gitlab\"]",
            ],
        ),
        native(
            "set-json-list-one",
            PLAIN,
            &["config", "set", "--json", "providers", "[\"gitlab\"]"],
        ),
        native(
            "set-json-int",
            PLAIN,
            &["config", "set", "--json", "work.max_commits", "12"],
        ),
        native(
            "set-json-bool",
            PLAIN,
            &["config", "set", "--json", "passthrough.bd_enabled", "false"],
        ),
        native(
            "set-json-string",
            PLAIN,
            &["config", "set", "--json", "work.review_gate", "\"agent\""],
        ),
    ]
}

/// `set` cases on a document with comments, blank lines and an unquoted command.
fn busy_set_cases() -> Vec<Case> {
    vec![
        native(
            "busy-set-gate-free-string",
            BUSY,
            &["config", "set", "work.review_gate", "agent smith"],
        ),
        native(
            "busy-set-gate-listed",
            BUSY,
            &["config", "set", "work.review_gate", "gh:pr"],
        ),
        native(
            "busy-set-command",
            BUSY,
            &["config", "set", "work.validate_cmd", "uv run pytest -x"],
        ),
        native(
            "busy-set-branch",
            BUSY,
            &["config", "set", "work.integration_branch", "release/1.x"],
        ),
        native(
            "busy-set-nested-new",
            BUSY,
            &["config", "set", "work.beads.route", "api"],
        ),
        native(
            "busy-set-new-section",
            BUSY,
            &["config", "set", "passthrough.git_enabled", "false"],
        ),
        delegated(
            "busy-set-list-over-block-list",
            BUSY,
            &[
                "config",
                "set",
                "--json",
                "providers",
                "[\"a\", \"b\", \"c\"]",
            ],
        ),
        native(
            "bare-set-everything-else",
            BARE,
            &["config", "set", "work.integration_branch", "trunk"],
        ),
    ]
}

/// `unset` cases that must be answered natively.
fn unset_cases() -> Vec<Case> {
    vec![
        // unset
        native(
            "unset-leaf",
            PLAIN,
            &["config", "unset", "work.validate_cmd"],
        ),
        native(
            "unset-commented-leaf",
            PLAIN,
            &["config", "unset", "work.review_gate"],
        ),
        native("unset-section", PLAIN, &["config", "unset", "work"]),
        native(
            "unset-pruning",
            PLAIN,
            &["config", "unset", "passthrough.bd_enabled"],
        ),
        native("unset-list", PLAIN, &["config", "unset", "providers"]),
        native(
            "unset-host-scope",
            PLAIN,
            &["config", "unset", "--scope", "host", "work.max_commits"],
        ),
        native(
            "unset-missing-leaf",
            PLAIN,
            &["config", "unset", "work.integration_branch"],
        ),
        native(
            "bare-unset-last-leaf",
            BARE,
            &["config", "unset", "passthrough.git_enabled"],
        ),
        native(
            "bare-unset-section",
            BARE,
            &["config", "unset", "passthrough"],
        ),
    ]
}

/// Cases where the payload decides: the shim must delegate without a trace.
fn delegated_cases() -> Vec<Case> {
    vec![
        // delegated: where the payload decides
        delegated(
            "fleet-scope-set",
            PLAIN,
            &["config", "set", "--scope", "fleet", "work.max_commits", "9"],
        ),
        delegated(
            "fleet-scope-unset",
            PLAIN,
            &["config", "unset", "--scope", "fleet", "work.max_commits"],
        ),
        delegated(
            "fleet-owned-hive-key",
            PLAIN,
            &["config", "set", "hives.xy.work.max_commits", "9"],
        ),
        delegated(
            "bad-scope",
            PLAIN,
            &["config", "set", "--scope", "bogus", "work.max_commits", "9"],
        ),
        delegated(
            "schema-violation",
            PLAIN,
            &["config", "set", "work.max_commits", "notanint"],
        ),
        delegated(
            "int-out-of-range",
            PLAIN,
            &["config", "set", "work.max_commits", "0"],
        ),
        delegated(
            "negative-int",
            PLAIN,
            &["config", "set", "work.max_commits", "-3"],
        ),
        delegated(
            "big-int",
            PLAIN,
            &["config", "set", "work.max_commits", "99999999999999999999"],
        ),
        delegated(
            "float-json",
            PLAIN,
            &["config", "set", "--json", "work.max_commits", "1.5"],
        ),
        delegated(
            "null-json",
            PLAIN,
            &["config", "set", "--json", "work.max_commits", "null"],
        ),
        delegated(
            "bad-json",
            PLAIN,
            &["config", "set", "--json", "work.max_commits", "{"],
        ),
        delegated(
            "empty-json-list",
            PLAIN,
            &["config", "set", "--json", "providers", "[]"],
        ),
        delegated(
            "json-map",
            PLAIN,
            &["config", "set", "--json", "work", "{\"max_commits\": 5}"],
        ),
        delegated(
            "unknown-section",
            PLAIN,
            &["config", "set", "nope.key", "1"],
        ),
        delegated("unknown-key", PLAIN, &["config", "set", "work.nope", "1"]),
        delegated(
            "scalar-on-path",
            PLAIN,
            &["config", "set", "work.max_commits.x", "1"],
        ),
        delegated(
            "section-over-scalar",
            PLAIN,
            &["config", "set", "work", "1"],
        ),
        delegated(
            "quoted-old-value",
            PLAIN,
            &["config", "set", "work.validate_cmd", "just ci"],
        ),
        delegated(
            "comment-width-changes",
            PLAIN,
            &["config", "set", "work.review_gate", "gh:run"],
        ),
    ]
}

/// More delegated cases: values and layouts the editor refuses, and the environment.
fn more_delegated_cases() -> Vec<Case> {
    vec![
        delegated(
            "needs-quotes",
            BUSY,
            &["config", "set", "work.validate_cmd", "a: b"],
        ),
        delegated(
            "reserved-word",
            BUSY,
            &["config", "set", "work.validate_cmd", "yes"],
        ),
        delegated(
            "numeric-looking-json-string",
            BUSY,
            &["config", "set", "--json", "work.validate_cmd", "\"12\""],
        ),
        delegated(
            "non-ascii-value",
            BUSY,
            &["config", "set", "work.validate_cmd", "caf\u{e9}"],
        ),
        delegated(
            "new-key-after-trailing-comment",
            TRAILING,
            &["config", "set", "work.review_gate", "human"],
        ),
        delegated(
            "non-canonical-layout",
            WIDE,
            &["config", "set", "work.max_commits", "9"],
        ),
        delegated(
            "unset-missing-parent",
            PLAIN,
            &["config", "unset", "nope.key"],
        ),
        delegated(
            "unset-required-key",
            PLAIN,
            &["config", "unset", "schema_version"],
        ),
        delegated(
            "unset-with-trailing-comments",
            BUSY,
            &["config", "unset", "providers"],
        ),
        delegated("unset-unknown-section", PLAIN, &["config", "unset", "hq"]),
        delegated("empty-key", PLAIN, &["config", "set", "", "1"]),
        delegated("dotted-empty-key", PLAIN, &["config", "set", "..", "1"]),
        Case {
            name: "bh-native-zero",
            config: PLAIN,
            args: &["config", "set", "work.max_commits", "9"],
            native: false,
            env: &[("BH_NATIVE", "0")],
            switch: Switch::Absent,
        },
        Case {
            name: "unlisted-bh-variable",
            config: PLAIN,
            args: &["config", "set", "work.max_commits", "9"],
            native: false,
            env: &[("BH_GIT_PASS_ENABLED", "0")],
            switch: Switch::Absent,
        },
        // bh-8snmro: a controller seat's host write is the payload's refusal.
        seated(
            "controller-seat-set",
            false,
            &[("BH_DEV", "ctrl/watch")],
            &["config", "set", "work.max_commits", "9"],
        ),
        seated(
            "controller-seat-unset",
            false,
            &[("BH_DEV", "ctrl/watch")],
            &["config", "unset", "work.max_commits"],
        ),
        // The operator's 2026-12-06 comment: the host-config freeze while a release switch is
        // unconfirmed (tests/test_host_runtime_freeze.py). The shim never decides it: a
        // regular switch.json, and a dangling link where the file should be, both delegate.
        switched(
            "switch-regular-set",
            Switch::Regular,
            &["config", "set", "work.max_commits", "9"],
        ),
        switched(
            "switch-dangling-set",
            Switch::Dangling,
            &["config", "set", "work.max_commits", "9"],
        ),
        switched(
            "switch-regular-unset",
            Switch::Regular,
            &["config", "unset", "passthrough.bd_enabled"],
        ),
        switched(
            "switch-dangling-unset",
            Switch::Dangling,
            &["config", "unset", "passthrough.bd_enabled"],
        ),
    ]
}

/// A case run with more variables set (bh-8snmro: the native variables `BH_DEV`,
/// `BH_BD_PASS_ENABLED` and `BH_DEBUG`).
const fn seated(
    name: &'static str,
    native: bool,
    env: &'static [(&'static str, &'static str)],
    args: &'static [&'static str],
) -> Case {
    Case {
        name,
        config: PLAIN,
        args,
        native,
        env,
        switch: Switch::Absent,
    }
}

const fn switched(name: &'static str, switch: Switch, args: &'static [&'static str]) -> Case {
    Case {
        name,
        config: PLAIN,
        args,
        native: false,
        env: &[],
        switch,
    }
}

fn cases() -> Vec<Case> {
    let mut all = set_cases();
    all.extend(busy_set_cases());
    all.extend(unset_cases());
    all.extend(delegated_cases());
    all.extend(more_delegated_cases());
    all
}

fn checkout_root() -> Option<PathBuf> {
    let root = Path::new(env!("CARGO_MANIFEST_DIR")).join("../..");
    let manifest = fs::read_to_string(root.join("Cargo.toml")).ok()?;
    let is_workspace = manifest.contains("[workspace]") && manifest.contains("crates/beadhive");
    is_workspace.then(|| root.canonicalize().unwrap())
}

/// A world's environment: nothing of this process's.
fn world_env(world: &Path, extra: &[(&str, &str)]) -> Vec<(String, String)> {
    let mut env = vec![
        (
            "PATH".to_string(),
            world.join("empty-path").display().to_string(),
        ),
        ("HOME".to_string(), world.join("home").display().to_string()),
        (
            "BH_HOME".to_string(),
            world.join("bh").display().to_string(),
        ),
        ("LANG".to_string(), "C.UTF-8".to_string()),
    ];
    env.extend(
        extra
            .iter()
            .map(|(k, v)| ((*k).to_string(), (*v).to_string())),
    );
    env
}

fn build_world(base: &Path, case: &Case, side: &str) -> PathBuf {
    let world = base.join(case.name).join(side);
    for dir in ["bh", "home", "empty-path"] {
        fs::create_dir_all(world.join(dir)).unwrap();
    }
    fs::write(world.join("bh/config.yaml"), case.config).unwrap();
    match case.switch {
        Switch::Absent => {}
        Switch::Regular => fs::write(world.join("bh/switch.json"), "{}").unwrap(),
        Switch::Dangling => {
            std::os::unix::fs::symlink("no-such-switch-target", world.join("bh/switch.json"))
                .unwrap();
        }
    }
    world
}

/// The files beside the host config (names only), the lock and any leftover temporary
/// file included; the payload's state directory is its own cache, and the `payload`
/// directory a delegating shim starts to install, are left out.
fn listing(world: &Path) -> BTreeSet<String> {
    fs::read_dir(world.join("bh"))
        .unwrap()
        .flatten()
        .map(|e| e.file_name().to_string_lossy().to_string())
        .filter(|n| n != "state" && n != "payload")
        .collect()
}

/// The files a delegation leaves beside the host config: the config, and the switch file
/// the case planted (a delegation neither removes nor creates anything).
fn expected_listing(case: &Case) -> BTreeSet<String> {
    let mut names = BTreeSet::from(["config.yaml".to_string()]);
    if case.switch != Switch::Absent {
        names.insert("switch.json".to_string());
    }
    names
}

fn switch_untouched(case: &Case, world: &Path) -> bool {
    let path = world.join("bh/switch.json");
    match case.switch {
        Switch::Absent => !path.exists() && path.symlink_metadata().is_err(),
        Switch::Regular => fs::read_to_string(&path).is_ok_and(|text| text == "{}"),
        Switch::Dangling => {
            fs::read_link(&path).is_ok_and(|target| target == Path::new("no-such-switch-target"))
        }
    }
}

fn shim(case: &Case, world: &Path) -> (String, String, i32) {
    let out = Command::new(env!("CARGO_BIN_EXE_bh"))
        .env_clear()
        .envs(world_env(world, case.env))
        .args(case.args)
        .current_dir(world)
        .stdin(Stdio::null())
        .output()
        .unwrap();
    (
        String::from_utf8(out.stdout).unwrap(),
        String::from_utf8(out.stderr).unwrap(),
        out.status.code().unwrap_or(-1),
    )
}

/// Whether the payload's answer to `case` is compared, so whether the payload runs it: a
/// native case while the operation is native-owned.
fn compares_payload(case: &Case, owned: bool) -> bool {
    owned && case.native
}

/// What is wrong with one case, if anything: the shim's answer and the files it left,
/// against the payload's (`python`, which every case `compares_payload` has).
fn judge(case: &Case, python: Option<&Value>, base: &Path, owned: bool) -> Vec<String> {
    let mut problems = Vec::new();
    let (py_world, rs_world) = (
        base.join(case.name).join("py"),
        base.join(case.name).join("rs"),
    );
    let rs = shim(case, &rs_world);
    let rs_file = fs::read_to_string(rs_world.join("bh/config.yaml")).unwrap();
    let name = case.name;
    if !owned {
        if rs.2 != i32::from(beadhive::EXIT_PAYLOAD_UNAVAILABLE) {
            problems.push(format!(
                "{name}: answered natively while not native-owned: {rs:?}"
            ));
        }
        return problems;
    }
    if case.native {
        let python = python.expect("a compared case has the payload's answer");
        let py = (
            python["stdout"].as_str().unwrap().to_string(),
            python["stderr"].as_str().unwrap().to_string(),
            i32::try_from(python["code"].as_i64().unwrap()).unwrap(),
        );
        let py_file = fs::read_to_string(py_world.join("bh/config.yaml")).unwrap();
        if rs != py {
            problems.push(format!("{name}: native {rs:?} != python {py:?}"));
        }
        if rs_file != py_file {
            problems.push(format!(
                "{name}: the host config differs\n--- native\n{rs_file}\n--- python\n{py_file}"
            ));
        }
        if listing(&rs_world) != listing(&py_world) {
            problems.push(format!(
                "{name}: files beside the config: native {:?}, python {:?}",
                listing(&rs_world),
                listing(&py_world)
            ));
        }
        return problems;
    }
    // The payload's exit and what it printed are not the shim's to match here; the shim's own
    // stderr is the payload-unavailable notice, and nothing else.
    let untouched = rs.0.is_empty()
        && rs.2 == i32::from(beadhive::EXIT_PAYLOAD_UNAVAILABLE)
        && rs_file == case.config
        && listing(&rs_world) == expected_listing(case)
        && switch_untouched(case, &rs_world);
    if !untouched {
        problems.push(format!(
            "{name}: expected a delegation that leaves no trace, got {rs:?} / {:?}",
            listing(&rs_world)
        ));
    }
    problems
}

#[test]
fn the_shim_writes_what_the_payload_writes_or_delegates_without_a_trace() {
    let Some(root) = checkout_root() else {
        eprintln!("SKIPPED: not in a repository checkout; the payload parity runs from the workspace only");
        return;
    };
    let owned = beadhive::catalog::is_native_owned("config.set")
        && beadhive::catalog::is_native_owned("config.unset");
    let base = std::env::temp_dir().join(format!("bh-native-write-{}", std::process::id()));
    let _ = fs::remove_dir_all(&base);
    let all = cases();
    for case in &all {
        build_world(&base, case, "py");
        build_world(&base, case, "rs");
    }
    let compared: Vec<&Case> = all
        .iter()
        .filter(|case| compares_payload(case, owned))
        .collect();
    let spec: Vec<Value> = compared
        .iter()
        .map(|case| {
            let world = base.join(case.name).join("py");
            let env = world_env(&world, case.env);
            json!({
                "args": case.args,
                "env": env.iter().map(|(k, v)| (k.clone(), Value::from(v.as_str())))
                    .collect::<serde_json::Map<String, Value>>(),
                "cwd": world.display().to_string(),
            })
        })
        .collect();
    assert!(
        !owned || !compared.is_empty(),
        "no case compares the payload's answer: the parity check cannot run, which fails"
    );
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
        compared.len(),
        "the helper answered a different number of cases"
    );
    let mut answers = results.iter();
    let mut problems = Vec::new();
    for case in &all {
        let python = if compares_payload(case, owned) {
            answers.next()
        } else {
            None
        };
        problems.extend(judge(case, python, &base, owned));
    }
    let _ = fs::remove_dir_all(&base);
    assert!(
        problems.is_empty(),
        "{} problems:\n{}",
        problems.len(),
        problems.join("\n")
    );
}
