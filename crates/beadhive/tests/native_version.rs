//! `bh --version` answered natively, checked DIRECTLY (bh-ormz3p; Rust ADR Decision 6).
//!
//! `--version` has no catalog operation (`tests/oracle/README.md`, "Not recorded"), and a
//! recorded replay case would drift on every version bump, so the replay corpus does not
//! carry it. This test compares the two sides itself:
//!
//! - native: the built shim with a payload that cannot be reached (`BH_SHIM_DEV_CHECKOUT`
//!   names a directory that does not exist), so any answer came from the shim; it must
//!   print the lockstep package version and exit 0;
//! - Python: the same shim under `BH_NATIVE=0`, which forwards to this checkout's payload
//!   (`BH_SHIM_DEV_CHECKOUT`); its output must be byte for byte the native output;
//! - lockstep: both equal the crate version, and the crate version equals
//!   `pyproject.toml` `version`. The payload prints the package version only
//!   (`cli_entrypoint.py`), so the wire release is not part of the output; it is checked
//!   to be the build's `latest` wire release (`beadhive::WIRE_RELEASE`).
//!
//! The first semver of the output is what the plugin's `bh-preflight.sh` parses
//! (`grep -oE '[0-9]+\.[0-9]+\.[0-9]+' | head -1`); that is checked here too.
//!
//! Fail closed: in a repository checkout a payload that cannot run fails the test. It
//! does not run in a `cargo package` tarball (no checkout to read the payload from).
#![cfg(unix)]
#![allow(clippy::unwrap_used, clippy::expect_used, clippy::panic)]

use std::fs;
use std::path::{Path, PathBuf};
use std::process::{Command, Output, Stdio};
use std::sync::atomic::{AtomicUsize, Ordering};

fn checkout_root() -> Option<PathBuf> {
    let root = Path::new(env!("CARGO_MANIFEST_DIR")).join("../..");
    let manifest = fs::read_to_string(root.join("Cargo.toml")).ok()?;
    let is_workspace = manifest.contains("[workspace]") && manifest.contains("crates/beadhive");
    is_workspace.then(|| root.canonicalize().unwrap())
}

/// Runs the built `bh` with a minimal environment plus `env`.
fn bh(args: &[&str], env: &[(&str, &str)]) -> Output {
    static NEXT: AtomicUsize = AtomicUsize::new(0);
    let scratch = std::env::temp_dir().join(format!(
        "bh-native-version-{}-{}",
        std::process::id(),
        NEXT.fetch_add(1, Ordering::Relaxed)
    ));
    fs::create_dir_all(&scratch).unwrap();
    let out = Command::new(env!("CARGO_BIN_EXE_bh"))
        .args(args)
        .env_clear()
        .env("PATH", "/usr/bin:/bin")
        .env("HOME", &scratch)
        .env("BH_HOME", scratch.join("bh-home"))
        .envs(env.iter().copied())
        .current_dir(&scratch)
        .stdin(Stdio::null())
        .output()
        .unwrap();
    let _ = fs::remove_dir_all(&scratch);
    out
}

/// The first `N.N.N` in `text`, as `bh-preflight.sh` takes it.
fn first_semver(text: &str) -> Option<String> {
    let is_digit = |c: char| c.is_ascii_digit();
    let mut best: Option<String> = None;
    for (start, c) in text.char_indices() {
        if !is_digit(c) {
            continue;
        }
        let Some(rest) = text.get(start..) else {
            continue;
        };
        let mut end = 0;
        let mut dots = 0;
        let mut chars = rest.char_indices().peekable();
        while let Some((i, ch)) = chars.next() {
            if is_digit(ch) {
                end = i + 1;
            } else if ch == '.' && dots < 2 && chars.peek().is_some_and(|(_, n)| is_digit(*n)) {
                dots += 1;
            } else {
                break;
            }
        }
        if dots == 2 {
            best = rest.get(..end).map(str::to_string);
            break;
        }
    }
    best
}

fn pyproject_version(root: &Path) -> String {
    let text = fs::read_to_string(root.join("pyproject.toml")).unwrap();
    let mut in_project = false;
    for line in text.lines() {
        if line.starts_with('[') {
            in_project = line.trim() == "[project]";
        } else if in_project {
            if let Some(value) = line.strip_prefix("version = ") {
                return value.trim().trim_matches('"').to_string();
            }
        }
    }
    panic!("pyproject.toml has no [project] version: a check that cannot run fails");
}

const UNREACHABLE: &str = "/nonexistent-payload-bh-ormz3p";

#[test]
fn native_answers_the_lockstep_version_without_a_payload() {
    let expected = format!("{}\n", env!("CARGO_PKG_VERSION"));
    for flag in ["--version", "-V"] {
        let out = bh(&[flag], &[("BH_SHIM_DEV_CHECKOUT", UNREACHABLE)]);
        assert_eq!(
            out.status.code(),
            Some(0),
            "{flag}: {}",
            String::from_utf8_lossy(&out.stderr)
        );
        assert_eq!(String::from_utf8_lossy(&out.stdout), expected, "{flag}");
        assert!(out.stderr.is_empty(), "{flag}");
    }
}

#[test]
fn the_output_satisfies_the_preflight_parse() {
    let out = bh(&["--version"], &[("BH_SHIM_DEV_CHECKOUT", UNREACHABLE)]);
    let text = String::from_utf8(out.stdout).unwrap();
    assert_eq!(
        first_semver(&text).as_deref(),
        Some(env!("CARGO_PKG_VERSION"))
    );
    assert_eq!(
        first_semver("bh 0.47.0 (x 1.2.3)\n").as_deref(),
        Some("0.47.0")
    );
    assert_eq!(first_semver("no version"), None);
}

#[test]
fn bh_native_zero_forces_the_payload_and_prints_the_same() {
    let Some(root) = checkout_root() else {
        eprintln!("SKIPPED: not in a repository checkout; the payload is the checkout's");
        return;
    };
    let native = bh(&["--version"], &[("BH_SHIM_DEV_CHECKOUT", UNREACHABLE)]);
    let checkout = root.to_str().unwrap();
    let python = bh(
        &["--version"],
        &[("BH_NATIVE", "0"), ("BH_SHIM_DEV_CHECKOUT", checkout)],
    );
    assert_eq!(
        python.status.code(),
        Some(0),
        "the payload cannot run, which fails (rule 4): {}",
        String::from_utf8_lossy(&python.stderr)
    );
    assert_eq!(
        native.stdout, python.stdout,
        "native and BH_NATIVE=0 differ"
    );
    // BH_NATIVE=0 must not be answered by the shim: with no payload it fails instead.
    let refused = bh(
        &["--version"],
        &[("BH_NATIVE", "0"), ("BH_SHIM_DEV_CHECKOUT", UNREACHABLE)],
    );
    assert_ne!(refused.status.code(), Some(0));
    assert!(refused.stdout.is_empty());
}

#[test]
fn package_and_wire_versions_are_the_lockstep_ones() {
    let Some(root) = checkout_root() else {
        eprintln!("SKIPPED: not in a repository checkout");
        return;
    };
    assert_eq!(env!("CARGO_PKG_VERSION"), pyproject_version(&root));
    assert_eq!(env!("CARGO_PKG_VERSION"), beadhive::PACKAGE_VERSION);
    let index: serde_json::Value = serde_json::from_str(
        &fs::read_to_string(root.join("docs/schemas/wire/index.json")).unwrap(),
    )
    .unwrap();
    assert_eq!(
        index.get("latest").and_then(serde_json::Value::as_str),
        Some(beadhive::WIRE_RELEASE)
    );
}

#[test]
fn anything_beyond_the_bare_flag_is_left_to_the_payload() {
    // Not recognised whole: the payload answers (or here, cannot, and the shim says so).
    for args in [
        &["--version", "extra"][..],
        &["--hive", "x", "--version"],
        &["-V", "--help"],
    ] {
        let out = bh(args, &[("BH_SHIM_DEV_CHECKOUT", UNREACHABLE)]);
        assert_ne!(out.status.code(), Some(0), "{args:?}");
        assert!(out.stdout.is_empty(), "{args:?}");
    }
}
