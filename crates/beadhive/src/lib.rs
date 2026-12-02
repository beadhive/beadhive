//! The `beadhive` crate: the native `bh` front end (ADR Decision 10).
//!
//! One binary, five names. It is invoked as `bh`, `bh-mcp`, `bh-host-daemon`, `beadlog`
//! or `beadhive-frame-bridge` (a link to it, one per name); the invoked name picks the
//! PAYLOAD entry point it forwards to. Forwarding is verbatim: the same argv, the same
//! stdio, the same exit code, because on Unix the shim replaces itself with the payload
//! (`exec`).
//!
//! Nothing is native yet (M1), so every command is forwarded and `BH_NATIVE=0` has
//! nothing to switch off. `bh --version` is the payload's, so its first semver is the
//! payload version, the contract claude-plugin's `bh-preflight.sh` parses (ADR Decision
//! 6).
//!
//! How the payload is found is deliberately small and replaceable (see
//! [`locate_payload`]); the per-version environments, uv acquisition and process fidelity
//! are later beads (bh-dtlxfa, bh-7yc7wi, bh-k9tx85).

use std::env;
use std::ffi::{OsStr, OsString};
use std::path::{Path, PathBuf};
use std::process::{Command, ExitCode};

include!(concat!(env!("OUT_DIR"), "/static_share.rs"));

/// The crate's name on crates.io, the only name this repo publishes (ADR amendment A3).
pub const CRATE_NAME: &str = env!("CARGO_PKG_NAME");

/// Directory holding the payload's console scripts. A stand-in for the per-version
/// payload environment of bh-dtlxfa, which replaces it as the primary locator.
pub const PAYLOAD_BIN_DIR_VAR: &str = "BH_PAYLOAD_BIN_DIR";

/// Exit code when the payload cannot be found or started (sysexits `EX_UNAVAILABLE`).
pub const EXIT_PAYLOAD_UNAVAILABLE: u8 = 69;

/// The payload entry points the shim answers to, by invoked name.
pub const ENTRY_POINTS: [&str; 5] = [
    "bh",
    "bh-mcp",
    "bh-host-daemon",
    "beadlog",
    "beadhive-frame-bridge",
];

/// Picks the payload entry point from the name the shim was invoked as (`argv[0]`).
/// An unknown name behaves as `bh`.
#[must_use]
pub fn entry_point(argv0: &OsStr) -> &'static str {
    let stem = Path::new(argv0)
        .file_stem()
        .and_then(OsStr::to_str)
        .unwrap_or_default();
    ENTRY_POINTS
        .iter()
        .copied()
        .find(|name| *name == stem)
        .unwrap_or("bh")
}

/// The static fallback share (ADR Decision 9 rule 5): the fraction of catalog operations
/// that are not native-owned. Computed at build time from
/// `tests/oracle/native-owned.json`; 1.0 in M1.
#[must_use]
pub fn static_fallback_share() -> f64 {
    // The counts are tiny (a few hundred operations), far inside f64's exact integer range.
    #[allow(clippy::cast_precision_loss)]
    let share = (OPERATIONS_TOTAL - OPERATIONS_NATIVE) as f64 / OPERATIONS_TOTAL as f64;
    share
}

fn exe_name(name: &str) -> String {
    format!("{name}{}", env::consts::EXE_SUFFIX)
}

/// Finds the payload's console script for `entry`.
///
/// 1. `BH_PAYLOAD_BIN_DIR`, if set: exactly `<dir>/<entry>`, no fallback.
/// 2. Otherwise the first `<entry>` on `PATH` that is not this shim itself, so a shim
///    installed as `bh` ahead of a uv-installed payload does not call itself.
///
/// TODO(bh-dtlxfa): replace both with the per-version payload environment under
/// `$BH_HOME/payload/<version>/`, including the version stamp check.
#[must_use]
pub fn locate_payload(
    entry: &str,
    path: Option<&OsStr>,
    bin_dir: Option<&OsStr>,
    own_exe: Option<&Path>,
) -> Option<PathBuf> {
    let file = exe_name(entry);
    if let Some(dir) = bin_dir {
        return Some(Path::new(dir).join(file));
    }
    let own = own_exe.and_then(|p| p.canonicalize().ok());
    env::split_paths(path?)
        .map(|dir| dir.join(&file))
        .filter(|candidate| candidate.is_file())
        .find(|candidate| match (&own, candidate.canonicalize()) {
            (Some(own), Ok(real)) => *own != real,
            _ => true,
        })
}

/// Runs the shim: forwards to the payload and returns only if it could not.
#[must_use]
pub fn run(args: Vec<OsString>) -> ExitCode {
    let mut args = args.into_iter();
    let argv0 = args.next().unwrap_or_default();
    let entry = entry_point(&argv0);
    let own_exe = env::current_exe().ok();
    let path = env::var_os("PATH");
    let bin_dir = env::var_os(PAYLOAD_BIN_DIR_VAR).filter(|v| !v.is_empty());
    let Some(payload) = locate_payload(
        entry,
        path.as_deref(),
        bin_dir.as_deref(),
        own_exe.as_deref(),
    ) else {
        eprintln!(
            "{entry}: cannot find the Python payload's `{entry}` on PATH (set {PAYLOAD_BIN_DIR_VAR} to the directory holding it)"
        );
        return ExitCode::from(EXIT_PAYLOAD_UNAVAILABLE);
    };
    forward(&payload, args.collect())
}

/// Hands over to the payload: `exec` on Unix (identical pid, signals and exit status).
#[cfg(unix)]
fn forward(payload: &Path, args: Vec<OsString>) -> ExitCode {
    use std::os::unix::process::CommandExt;

    // `exec` only returns on failure.
    let err = Command::new(payload).args(args).exec();
    eprintln!("bh: cannot run {}: {err}", payload.display());
    ExitCode::from(EXIT_PAYLOAD_UNAVAILABLE)
}

/// Spawn and wait where there is no `exec`. TODO(bh-k9tx85): the tested spawn path with
/// signal forwarding; this is the minimum that keeps the exit code.
#[cfg(not(unix))]
fn forward(payload: &Path, args: Vec<OsString>) -> ExitCode {
    match Command::new(payload).args(args).status() {
        Ok(status) => status
            .code()
            .and_then(|c| u8::try_from(c & 0xff).ok())
            .map_or(ExitCode::FAILURE, ExitCode::from),
        Err(err) => {
            eprintln!("bh: cannot run {}: {err}", payload.display());
            ExitCode::from(EXIT_PAYLOAD_UNAVAILABLE)
        }
    }
}

#[cfg(test)]
mod tests {
    #![allow(clippy::unwrap_used, clippy::expect_used, clippy::panic)]

    use super::*;

    #[test]
    fn crate_is_named_beadhive() {
        assert_eq!(CRATE_NAME, "beadhive");
    }

    #[test]
    fn entry_point_follows_the_invoked_name() {
        for name in ENTRY_POINTS {
            assert_eq!(
                entry_point(OsStr::new(&format!("/usr/local/bin/{name}"))),
                name
            );
        }
        assert_eq!(entry_point(OsStr::new("bh-mcp.exe")), "bh-mcp");
        assert_eq!(entry_point(OsStr::new("something-else")), "bh");
        assert_eq!(entry_point(OsStr::new("")), "bh");
    }

    #[test]
    fn nothing_is_native_yet_so_the_static_fallback_share_is_total() {
        assert!((static_fallback_share() - 1.0).abs() < f64::EPSILON);
        assert!(!WIRE_RELEASE.is_empty());
    }

    #[test]
    fn bin_dir_wins_and_is_not_searched() {
        let got = locate_payload(
            "bh",
            Some(OsStr::new("/nonexistent")),
            Some(OsStr::new("/payload/bin")),
            None,
        );
        assert_eq!(got, Some(Path::new("/payload/bin").join(exe_name("bh"))));
    }

    #[test]
    fn no_path_and_no_bin_dir_finds_nothing() {
        assert_eq!(locate_payload("bh", None, None, None), None);
    }
}
