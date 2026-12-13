//! The native replay gate (Rust ADR Decision 9 rules 1 and 4; bh-kuaoyd): every recorded
//! case of every native-owned operation replays at 100% against the BUILT shim.
//!
//! "Done means recorded behaviour matches": stdout, stderr, the exit status and the
//! effects, in the fixture world each case records. This test runs the oracle's replay
//! (`tests/harness/oracle_runner.py replay`) for each operation of the compiled-in
//! ownership table, with `--bh` pointing at this build's `bh`, inside the hermetic fence
//! the recordings were made in (`scripts/hermetic.sh`, which the runner requires). A
//! case the shim delegates reaches the payload of this checkout: a debug build honours
//! `BH_SHIM_DEV_CHECKOUT`, as `tests/payload.rs` uses it, so delegation is replayed too.
//!
//! Fail closed (rule 4). In a repository checkout, a missing runner or fence script, a
//! `uv` that cannot start, a non-zero verdict, a verdict that checked fewer cases than
//! the operation has recorded, and an owned operation with no recordings all fail. With
//! nothing native-owned there is nothing to replay; the test says so and checks that the
//! build agrees. It does not run in a `cargo package` tarball of this crate, which has no
//! corpus (a `SKIPPED` line, as `tests/anticheat_gate.rs` does), nor on a host that is
//! not Linux: the oracle refuses to run a recorded command outside the fence, and the
//! fence is bubblewrap (Linux only), so there the replay is the Linux gate's job
//! (`SKIPPED` too). On Linux, a fence that cannot start fails.
//!
//! The binary is copied under the checkout's `target/` first when it lives elsewhere:
//! the fence replaces `$HOME` with an empty tmpfs and binds only the checkout back, so a
//! `CARGO_TARGET_DIR` under `$HOME` would be invisible inside it.
#![allow(clippy::unwrap_used, clippy::expect_used, clippy::panic)]

use std::fs;
use std::io::Write as _;
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};

const RUNNER: &str = "tests/harness/oracle_runner.py";
const FENCE: &str = "scripts/hermetic.sh";
const CORPUS: &str = "tests/oracle/corpus";

/// The workspace root when this crate sits in a repository checkout (see
/// `tests/anticheat_gate.rs`), `None` in a package tarball.
fn checkout_root() -> Option<PathBuf> {
    let root = Path::new(env!("CARGO_MANIFEST_DIR")).join("../..");
    let manifest = fs::read_to_string(root.join("Cargo.toml")).ok()?;
    let is_workspace = manifest.contains("[workspace]") && manifest.contains("crates/beadhive");
    is_workspace.then(|| root.canonicalize().unwrap())
}

/// `N` from the verdict line `ok: N cases checked` (after any `FLAGGED[...]` line).
fn cases_checked(stdout: &str) -> Option<usize> {
    stdout.lines().find_map(|line| {
        line.strip_prefix("ok: ")?
            .strip_suffix(" cases checked")?
            .parse()
            .ok()
    })
}

/// The verdict's first line: `FLAGGED[...]` when the replay passed through a declared
/// loosening, else the `ok:` / `FAILED` line itself.
fn verdict_head(stdout: &str) -> &str {
    stdout.lines().next().unwrap_or("(no verdict)")
}

/// A copied shim's directory under `target/`, removed however the test ends (a failed
/// assertion included).
struct CopiedShim(Option<PathBuf>);

impl Drop for CopiedShim {
    fn drop(&mut self) {
        if let Some(dir) = self.0.take() {
            let _ = fs::remove_dir_all(dir);
        }
    }
}

/// How many cases `operation` has recorded (its `cases.json`).
fn recorded_cases(root: &Path, operation: &str) -> usize {
    let index = root.join(CORPUS).join(operation).join("cases.json");
    let text = fs::read_to_string(&index).unwrap_or_else(|err| {
        panic!(
            "{operation} is native-owned but {} cannot be read ({err}): a check that cannot run fails",
            index.display()
        )
    });
    let value: serde_json::Value = serde_json::from_str(&text).unwrap();
    value
        .get("cases")
        .and_then(serde_json::Value::as_object)
        .map_or(0, serde_json::Map::len)
}

/// This build's `bh`, where the fence can see it.
fn visible_shim(root: &Path) -> (PathBuf, CopiedShim) {
    let built = Path::new(env!("CARGO_BIN_EXE_bh")).canonicalize().unwrap();
    if built.starts_with(root) {
        return (built, CopiedShim(None));
    }
    let dir = root
        .join("target")
        .join(format!("native-replay-{}", std::process::id()));
    // Guard first, so a failed copy still cleans up.
    let guard = CopiedShim(Some(dir.clone()));
    fs::create_dir_all(&dir).unwrap();
    let copy = dir.join("bh");
    fs::copy(&built, &copy).unwrap();
    (copy, guard)
}

#[test]
fn every_native_owned_operation_replays_its_corpus_through_the_built_shim() {
    let Some(root) = checkout_root() else {
        eprintln!(
            "SKIPPED: {} is not in a repository checkout (a cargo package tarball has no \
             corpus); the native replay runs from the workspace only",
            env!("CARGO_MANIFEST_DIR")
        );
        return;
    };
    if !cfg!(target_os = "linux") {
        eprintln!(
            "SKIPPED: the oracle replays only inside the hermetic fence (bubblewrap, Linux); \
             the Linux rust gate runs it"
        );
        return;
    }
    let owned = beadhive::catalog::native_owned();
    if owned.is_empty() {
        eprintln!("no native-owned operation: nothing to replay");
        assert!((beadhive::static_fallback_share() - 1.0).abs() < f64::EPSILON);
        return;
    }
    for script in [RUNNER, FENCE] {
        assert!(
            root.join(script).is_file(),
            "{script} is missing: the native replay cannot run, which fails (rule 4)"
        );
    }
    let (shim, _cleanup) = visible_shim(&root);
    let mut failures = Vec::new();
    for operation in owned {
        let expected = recorded_cases(&root, operation);
        assert!(
            expected > 0,
            "{operation} is native-owned with no recorded cases"
        );
        let out = Command::new(root.join(FENCE))
            .args([
                "uv",
                "run",
                "--locked",
                "--offline",
                "python",
                RUNNER,
                "replay",
            ])
            .args(["--corpus", CORPUS, "--templates", "tests/oracle/templates"])
            .arg("--bh")
            .arg(&shim)
            .arg("--bh-env")
            .arg(format!("BH_SHIM_DEV_CHECKOUT={}", root.display()))
            .args(["--only", operation, "-j", "2"])
            .env("PYTHONPATH", root.join("tests"))
            .current_dir(&root)
            .stdin(Stdio::null())
            .output()
            .unwrap_or_else(|err| {
                panic!(
                    "cannot start the fenced replay ({err}): it cannot run, which fails (rule 4)"
                )
            });
        let stdout = String::from_utf8_lossy(&out.stdout);
        let stderr = String::from_utf8_lossy(&out.stderr);
        let checked = cases_checked(&stdout);
        // Straight to the process's stderr, past libtest's capture of `eprintln!`, so a
        // FLAGGED loosening shows on a green run too.
        let _ = writeln!(
            std::io::stderr(),
            "native replay {operation}: {}",
            verdict_head(&stdout)
        );
        if !out.status.success() || checked != Some(expected) {
            failures.push(format!(
                "{operation}: {} with {checked:?} of {expected} cases checked\n{stdout}\n{stderr}",
                out.status
            ));
        }
    }
    assert!(
        failures.is_empty(),
        "the native shim does not replay its corpus at 100%:\n{}",
        failures.join("\n")
    );
}

#[test]
fn the_verdict_line_is_parsed_strictly() {
    assert_eq!(
        cases_checked("FLAGGED[x]: y\nok: 7 cases checked\n"),
        Some(7)
    );
    assert_eq!(
        cases_checked("FAILED (1 problems): 7 cases checked\n"),
        None
    );
    assert_eq!(cases_checked("ok: some cases checked\n"), None);
    assert_eq!(
        verdict_head("FLAGGED[x]: y\nok: 7 cases checked\n"),
        "FLAGGED[x]: y"
    );
    assert_eq!(verdict_head(""), "(no verdict)");
}
