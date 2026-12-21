//! The anti-cheat gate from `cargo test` (bh-b35xs1; Rust ADR Decision 9 rule 7).
//!
//! The gate is `tests/harness/oracle_anticheat.py` at the workspace root. The Python lane
//! runs it through `tests/test_oracle_anticheat.py`, but a change under `crates/` alone
//! selects only the rust key, and that is exactly the change the gate exists to catch. So
//! this test runs the gate's `check` over the real tree the way the Python lane does: the
//! project's own Python environment (`uv run --locked --offline python`, which has the
//! payload installed and the interpreter the corpus was recorded under) with `tests/` on
//! `PYTHONPATH`, from the workspace root. It also hands the gate this build's `OUT_DIR`,
//! so the code `build.rs` generates (and `include!`s into the shim) gets the spawn checks
//! the Python lane, which has no build, cannot give it.
//!
//! Fail closed (rule 4). In a repository checkout (the workspace manifest two levels up
//! names this crate), a missing gate script, a `uv` that cannot be started, a non-zero
//! exit, or a verdict that checked no cases fails the test. The one place it does not run
//! is a `cargo package` tarball of this crate, which has no workspace root and so no
//! `tests/` tree or corpus to judge: there it prints a SKIPPED line and returns.
//!
//! This file is not scanned by the gate (`NATIVE_SOURCE_GLOBS` covers `crates/*/src`,
//! `build.rs` and `buildscript`, never `crates/*/tests`), so its own `uv` spawn is not a
//! spawn of the shim, and the gate's allow-list has no entry for it.
#![allow(clippy::unwrap_used, clippy::expect_used, clippy::panic)]

use std::fs;
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};

/// The gate script, relative to the workspace root.
const GATE: &str = "tests/harness/oracle_anticheat.py";

/// The fewest recorded cases a meaningful verdict covers (the corpus has 63 today).
const MIN_CASES: usize = 60;

/// The workspace root when this crate sits in a repository checkout, `None` in a package
/// tarball. A checkout is recognised by the workspace manifest naming this crate, so a
/// checkout with its `tests/` tree removed is still a checkout, and fails.
fn checkout_root() -> Option<PathBuf> {
    let root = Path::new(env!("CARGO_MANIFEST_DIR")).join("../..");
    let manifest = fs::read_to_string(root.join("Cargo.toml")).ok()?;
    let is_workspace = manifest.contains("[workspace]") && manifest.contains("crates/beadhive");
    is_workspace.then(|| root.canonicalize().unwrap())
}

/// `N` from the verdict line `ok: N cases checked`.
fn cases_checked(stdout: &str) -> Option<usize> {
    stdout.lines().find_map(|line| {
        line.strip_prefix("ok: ")?
            .strip_suffix(" cases checked")?
            .parse()
            .ok()
    })
}

#[test]
fn the_anticheat_gate_passes_on_this_tree() {
    let Some(root) = checkout_root() else {
        eprintln!(
            "SKIPPED: {} is not in a repository checkout (a cargo package tarball has no \
             tests/ tree or corpus); the anti-cheat gate runs from the workspace only",
            env!("CARGO_MANIFEST_DIR")
        );
        return;
    };
    let gate = root.join(GATE);
    assert!(
        gate.is_file(),
        "{} is missing: the anti-cheat gate cannot run, which fails (rule 4)",
        gate.display()
    );
    let out = Command::new("uv")
        .args(["run", "--locked", "--offline", "python"])
        .arg(&gate)
        .arg("check")
        .arg("--generated")
        .arg(env!("OUT_DIR"))
        .env("PYTHONPATH", root.join("tests"))
        .current_dir(&root)
        .stdin(Stdio::null())
        .output()
        .unwrap_or_else(|err| {
            panic!("cannot start uv ({err}): the anti-cheat gate cannot run, which fails (rule 4)")
        });
    let stdout = String::from_utf8_lossy(&out.stdout);
    let stderr = String::from_utf8_lossy(&out.stderr);
    assert!(
        out.status.success(),
        "the anti-cheat gate refused this tree ({}):\n{stdout}\n{stderr}",
        out.status
    );
    let checked = cases_checked(&stdout)
        .unwrap_or_else(|| panic!("no `ok: N cases checked` verdict line:\n{stdout}\n{stderr}"));
    assert!(
        checked >= MIN_CASES,
        "the gate checked {checked} cases, fewer than {MIN_CASES}: a vacuous verdict\n{stdout}"
    );
}

#[test]
fn the_verdict_line_is_parsed_strictly() {
    assert_eq!(
        cases_checked("FLAGGED[x]: y\nok: 63 cases checked\n"),
        Some(63)
    );
    assert_eq!(
        cases_checked("FAILED (1 problems): 63 cases checked\n"),
        None
    );
    assert_eq!(cases_checked("ok: many cases checked\n"), None);
}
