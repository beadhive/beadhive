//! The native replay gate (Rust ADR Decision 9 rules 1 and 4; bh-kuaoyd): every recorded
//! case of every native-owned operation replays at 100% against the BUILT shim.
//!
//! "Done means recorded behaviour matches": stdout, stderr, the exit status and the
//! effects, in the fixture world each case records. This test runs the oracle's replay
//! (`tests/harness/oracle_runner.py replay`) once, over every operation of the
//! compiled-in ownership table, with `--bh` pointing at this build's `bh`, inside the
//! hermetic fence the recordings were made in (`scripts/hermetic.sh`, which the runner
//! requires). A case the shim delegates reaches the payload of this checkout: a debug
//! build honours `BH_SHIM_DEV_CHECKOUT`, as `tests/payload.rs` uses it, so delegation is
//! replayed too.
//!
//! Fail closed (rule 4). In a repository checkout, a missing runner or fence script, a
//! `uv` that cannot start, a non-zero verdict, a verdict that checked fewer cases than
//! the operations have recorded, an operation whose own replayed count (the runner's
//! `replayed <operation>: N` lines) is not its recorded count, and an owned operation
//! with no recordings all fail. With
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

use std::collections::BTreeMap;
use std::fs;
use std::io::Write as _;
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};

const RUNNER: &str = "tests/harness/oracle_runner.py";
const FENCE: &str = "scripts/hermetic.sh";
const CORPUS: &str = "tests/oracle/corpus";
/// Prefix of the runner's per-operation count lines (`oracle_runner.REPLAYED_PREFIX`).
const REPLAYED: &str = "replayed ";
/// The most replay workers, whatever the grant: each case already runs several processes.
const MAX_JOBS: usize = 8;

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
    let expected: Vec<(&str, usize)> = owned
        .iter()
        .map(|operation| (*operation, recorded_cases(&root, operation)))
        .collect();
    for (operation, count) in &expected {
        assert!(
            *count > 0,
            "{operation} is native-owned with no recorded cases"
        );
    }
    // ONE fenced replay of every owned operation (bh-pxwg1m): one fence, one `uv run`, each
    // fixture template built once, and the cases of all operations spread over the workers.
    // Each operation's count is still proven, from the runner's per-operation lines.
    let jobs = replay_jobs();
    let out = fenced_replay(&root, &shim, &expected, jobs);
    let stdout = String::from_utf8_lossy(&out.stdout);
    let stderr = String::from_utf8_lossy(&out.stderr);
    // Straight to the process's stderr, past libtest's capture of `eprintln!`, so a FLAGGED
    // loosening shows on a green run too.
    let _ = writeln!(
        std::io::stderr(),
        "native replay ({} operations, -j {jobs}): {}",
        expected.len(),
        verdict_head(&stdout)
    );
    let failures = verdict_failures(out.status.success(), &stdout, &expected);
    assert!(
        failures.is_empty(),
        "the native shim does not replay its corpus at 100%:\n{}\n{stdout}\n{stderr}",
        failures.join("\n")
    );
}

/// The runner's replay of `expected`'s operations against `shim`, in the fence.
fn fenced_replay(
    root: &Path,
    shim: &Path,
    expected: &[(&str, usize)],
    jobs: usize,
) -> std::process::Output {
    let mut command = Command::new(root.join(FENCE));
    command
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
        .arg(shim)
        .arg("--bh-env")
        .arg(format!("BH_SHIM_DEV_CHECKOUT={}", root.display()));
    for (operation, _) in expected {
        command.args(["--only", operation]);
    }
    command
        .args(["-j", &jobs.to_string()])
        .env("PYTHONPATH", root.join("tests"))
        .current_dir(root)
        .stdin(Stdio::null())
        .output()
        .unwrap_or_else(|err| {
            panic!("cannot start the fenced replay ({err}): it cannot run, which fails (rule 4)")
        })
}

/// What is wrong with a replay's verdict: a failed run, a total short of every recorded
/// case, and any operation whose own replayed count is not its recorded one (or missing,
/// or not owned).
fn verdict_failures(success: bool, stdout: &str, expected: &[(&str, usize)]) -> Vec<String> {
    let mut failures = Vec::new();
    let total: usize = expected.iter().map(|(_, count)| count).sum();
    let checked = cases_checked(stdout);
    if !success || checked != Some(total) {
        failures.push(format!(
            "exit success {success} with {checked:?} of {total} cases checked"
        ));
    }
    let replayed = replayed_per_operation(stdout);
    for (operation, count) in expected {
        let got = replayed.get(*operation).copied();
        if got != Some(*count) {
            failures.push(format!(
                "{operation}: {got:?} of {count} recorded cases replayed"
            ));
        }
    }
    if replayed.len() != expected.len() {
        failures.push(format!(
            "the runner replayed {} operations, {} are native-owned",
            replayed.len(),
            expected.len()
        ));
    }
    failures
}

/// The workers of the replay: the CPUs this validation key was granted (`BH_GRANT_CPUS`,
/// as `oracle_runner.default_jobs` reads it), else this host's, at least 2 and at most
/// `MAX_JOBS`. Every case spawns its own processes in its own world, so the count only
/// trades wall time for load, never what is checked.
fn replay_jobs() -> usize {
    let granted = std::env::var("BH_GRANT_CPUS")
        .ok()
        .and_then(|value| value.parse::<usize>().ok())
        .filter(|cpus| *cpus > 0);
    let cpus = granted.unwrap_or_else(|| {
        std::thread::available_parallelism().map_or(2, std::num::NonZeroUsize::get)
    });
    cpus.clamp(2, MAX_JOBS)
}

/// `{operation: N}` from the runner's `replayed <operation>: N` lines (after the
/// verdict).
fn replayed_per_operation(stdout: &str) -> BTreeMap<&str, usize> {
    stdout
        .lines()
        .filter_map(|line| {
            let (operation, count) = line.strip_prefix(REPLAYED)?.split_once(": ")?;
            Some((operation, count.parse().ok()?))
        })
        .collect()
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
    let counts = replayed_per_operation(
        "ok: 3 cases checked\nreplayed bd: 2\nreplayed config.get: 1\nreplayed x: many\n",
    );
    assert_eq!(counts.get("bd"), Some(&2));
    assert_eq!(counts.get("config.get"), Some(&1));
    assert_eq!(counts.len(), 2);
    let expected = [("bd", 2), ("config.get", 1)];
    let green = "ok: 3 cases checked\nreplayed bd: 2\nreplayed config.get: 1\n";
    assert!(verdict_failures(true, green, &expected).is_empty());
    assert_eq!(verdict_failures(false, green, &expected).len(), 1);
    // A right total is not enough: each operation is held to its own count.
    let skewed = "ok: 3 cases checked\nreplayed bd: 3\nreplayed config.get: 0\n";
    assert_eq!(verdict_failures(true, skewed, &expected).len(), 2);
    let missing = "ok: 3 cases checked\nreplayed bd: 2\n";
    assert_eq!(verdict_failures(true, missing, &expected).len(), 2);
    let extra = "ok: 3 cases checked\nreplayed bd: 2\nreplayed config.get: 1\nreplayed x: 1\n";
    assert_eq!(verdict_failures(true, extra, &expected).len(), 1);
}
