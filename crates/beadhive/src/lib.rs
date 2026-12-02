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

/// Why no payload could be chosen.
#[derive(Debug, PartialEq, Eq)]
pub enum LocateError {
    /// Nothing named `<entry>` that could run.
    NotFound,
    /// The chosen file is this shim (same device and inode on Unix), so running it would
    /// loop.
    IsSelf(PathBuf),
}

/// True when `candidate` is the very file the shim runs from: the same device and inode
/// on Unix (which also catches hardlinks), the same canonical path elsewhere.
fn is_same_file(candidate: &Path, own: &Path) -> bool {
    #[cfg(unix)]
    {
        use std::os::unix::fs::MetadataExt;
        match (candidate.metadata(), own.metadata()) {
            (Ok(a), Ok(b)) => a.dev() == b.dev() && a.ino() == b.ino(),
            _ => false,
        }
    }
    #[cfg(not(unix))]
    {
        matches!((candidate.canonicalize(), own.canonicalize()), (Ok(a), Ok(b)) if a == b)
    }
}

/// True when `path` is a file the OS would execute (an execute bit on Unix, like
/// `execvp`).
fn is_runnable(path: &Path) -> bool {
    let Ok(meta) = path.metadata() else {
        return false;
    };
    if !meta.is_file() {
        return false;
    }
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        meta.permissions().mode() & 0o111 != 0
    }
    #[cfg(not(unix))]
    {
        true
    }
}

/// Finds the payload's console script for `entry`.
///
/// 1. `BH_PAYLOAD_BIN_DIR`, if set: exactly `<dir>/<entry>`, no fallback.
/// 2. Otherwise the first executable `<entry>` on `PATH` that is not this shim itself, so
///    a shim installed as `bh` ahead of a uv-installed payload does not call itself.
///
/// A candidate that is this shim (the bin-dir one included) is an error, never a
/// hand-off.
///
/// TODO(bh-dtlxfa): replace both with the per-version payload environment under
/// `$BH_HOME/payload/<version>/`, including the version stamp check.
///
/// # Errors
/// [`LocateError::NotFound`] when nothing runnable is found; [`LocateError::IsSelf`] when
/// the bin-dir candidate is this shim.
pub fn locate_payload(
    entry: &str,
    path: Option<&OsStr>,
    bin_dir: Option<&OsStr>,
    own_exe: Option<&Path>,
) -> Result<PathBuf, LocateError> {
    let file = exe_name(entry);
    let is_self = |candidate: &Path| own_exe.is_some_and(|own| is_same_file(candidate, own));
    if let Some(dir) = bin_dir {
        let candidate = Path::new(dir).join(file);
        return if is_self(&candidate) {
            Err(LocateError::IsSelf(candidate))
        } else {
            Ok(candidate)
        };
    }
    env::split_paths(path.ok_or(LocateError::NotFound)?)
        .map(|dir| dir.join(&file))
        .filter(|candidate| is_runnable(candidate))
        .find(|candidate| !is_self(candidate))
        .ok_or(LocateError::NotFound)
}

/// Set to the shim's pid just before it execs. `exec` keeps the pid, so a shim that finds
/// its own pid here has been exec'd by itself (through copies no file identity check can
/// match).
pub const LOOP_GUARD_VAR: &str = "BH_SHIM_EXEC_PID";

/// Runs the shim: forwards to the payload and returns only if it could not.
#[must_use]
pub fn run(args: Vec<OsString>) -> ExitCode {
    let mut args = args.into_iter();
    let argv0 = args.next().unwrap_or_default();
    let entry = entry_point(&argv0);
    let pid = std::process::id().to_string();
    if env::var(LOOP_GUARD_VAR).is_ok_and(|v| v == pid) {
        let exe =
            env::current_exe().map_or_else(|_| "the shim".into(), |p| p.display().to_string());
        eprintln!("{entry}: refusing to run: this shim exec'd itself ({exe}); check PATH and {PAYLOAD_BIN_DIR_VAR} for a second copy of the shim");
        return ExitCode::from(EXIT_PAYLOAD_UNAVAILABLE);
    }
    let own_exe = env::current_exe().ok();
    let path = env::var_os("PATH");
    let bin_dir = env::var_os(PAYLOAD_BIN_DIR_VAR).filter(|v| !v.is_empty());
    match locate_payload(
        entry,
        path.as_deref(),
        bin_dir.as_deref(),
        own_exe.as_deref(),
    ) {
        Ok(payload) => forward(entry, &payload, args.collect(), &pid),
        Err(LocateError::NotFound) => {
            eprintln!(
                "{entry}: cannot find the Python payload's `{entry}` on PATH (set {PAYLOAD_BIN_DIR_VAR} to the directory holding it)"
            );
            ExitCode::from(EXIT_PAYLOAD_UNAVAILABLE)
        }
        Err(LocateError::IsSelf(path)) => {
            eprintln!(
                "{entry}: refusing to run: {} is this shim, not the Python payload ({PAYLOAD_BIN_DIR_VAR} must name the payload's directory)",
                path.display()
            );
            ExitCode::from(EXIT_PAYLOAD_UNAVAILABLE)
        }
    }
}

/// Hands over to the payload: `exec` on Unix (identical pid, signals and exit status).
#[cfg(unix)]
fn forward(entry: &str, payload: &Path, args: Vec<OsString>, pid: &str) -> ExitCode {
    use std::os::unix::process::CommandExt;

    // `exec` only returns on failure.
    let err = Command::new(payload)
        .args(args)
        .env(LOOP_GUARD_VAR, pid)
        .exec();
    eprintln!("{entry}: cannot run {}: {err}", payload.display());
    ExitCode::from(EXIT_PAYLOAD_UNAVAILABLE)
}

/// Spawn and wait where there is no `exec`. TODO(bh-k9tx85): the tested spawn path with
/// signal forwarding; this is the minimum that keeps the exit code.
#[cfg(not(unix))]
fn forward(entry: &str, payload: &Path, args: Vec<OsString>, pid: &str) -> ExitCode {
    match Command::new(payload)
        .args(args)
        .env(LOOP_GUARD_VAR, pid)
        .status()
    {
        Ok(status) => status
            .code()
            .and_then(|c| u8::try_from(c & 0xff).ok())
            .map_or(ExitCode::FAILURE, ExitCode::from),
        Err(err) => {
            eprintln!("{entry}: cannot run {}: {err}", payload.display());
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
        assert_eq!(got, Ok(Path::new("/payload/bin").join(exe_name("bh"))));
    }

    #[test]
    fn no_path_and_no_bin_dir_finds_nothing() {
        assert_eq!(
            locate_payload("bh", None, None, None),
            Err(LocateError::NotFound)
        );
    }
}
