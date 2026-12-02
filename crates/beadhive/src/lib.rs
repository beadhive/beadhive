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
//! The payload is an exact-version Python environment the shim installs and checks itself
//! (the [`payload`] module: per-version environments under `$BH_HOME/payload/`, the
//! `.bh-stamp`, the four lockstep refusals with exit codes 70 to 73, and a first-run
//! lock). There is no variable that skips that check, and no `PATH` search for the
//! payload. uv acquisition and process fidelity are later beads (bh-7yc7wi, bh-k9tx85).
//!
//! A debug build (never a release build) honours `BH_SHIM_DEV_CHECKOUT`: the path of an
//! editable payload checkout whose `.venv` it runs instead of its own environment. It
//! changes where the payload is found, never whether it is checked: the checkout's
//! payload is asked for its versions on every run and refused exactly as an installed one
//! would be.

use std::env;
use std::ffi::{OsStr, OsString};
use std::path::{Path, PathBuf};
use std::process::{Command, ExitCode};

include!(concat!(env!("OUT_DIR"), "/static_share.rs"));

mod home;
pub mod payload;
mod stamp;
mod uv;

pub use payload::{PayloadError, Refusal, EXIT_PAYLOAD_UNAVAILABLE, PYTHON_MINOR};
pub use uv::UV_VAR;

/// The crate's name on crates.io, the only name this repo publishes (ADR amendment A3).
pub const CRATE_NAME: &str = env!("CARGO_PKG_NAME");

/// The payload entry points the shim answers to, by invoked name.
pub const ENTRY_POINTS: [&str; 5] = [
    "bh",
    "bh-mcp",
    "bh-host-daemon",
    "beadlog",
    "beadhive-frame-bridge",
];

/// Debug builds only: the editable payload checkout to run instead of the installed
/// environment (its `.venv`). Release builds do not have the override at all.
#[cfg(debug_assertions)]
pub const DEV_CHECKOUT_VAR: &str = "BH_SHIM_DEV_CHECKOUT";

/// Whether this build has the editable-checkout override (debug builds only).
pub const HAS_DEV_CHECKOUT_OVERRIDE: bool = cfg!(debug_assertions);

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

/// The editable checkout a debug build was pointed at, if any.
#[cfg(debug_assertions)]
fn dev_checkout() -> Option<PathBuf> {
    env::var_os(DEV_CHECKOUT_VAR)
        .filter(|v| !v.is_empty())
        .map(PathBuf::from)
}

#[cfg(not(debug_assertions))]
fn dev_checkout() -> Option<PathBuf> {
    None
}

/// The payload environment for this run, verified: the installed one (installing it on
/// first run), or a debug build's checkout.
fn payload_env(entry: &'static str) -> Result<PathBuf, PayloadError> {
    let home = home::bh_home(&|name| env::var_os(name)).ok_or_else(|| {
        PayloadError::Unavailable(
            "cannot find a home directory for the payload (set BH_HOME)".to_string(),
        )
    })?;
    let installer = uv::UvInstaller {
        entry,
        uv_var: env::var_os(UV_VAR),
        path: env::var_os("PATH"),
    };
    let on_wait = |lock: &Path| {
        eprintln!(
            "{entry}: waiting for another bh to finish installing the payload (lock {})",
            lock.display()
        );
    };
    let boot = payload::Bootstrap {
        root: home::payload_root(&home),
        expected: payload::Expected {
            package: PACKAGE_VERSION,
            wire: WIRE_RELEASE,
            deprecated: DEPRECATED_WIRE_RELEASES,
        },
        installer: &installer,
        probe: &uv::PythonProbe,
        on_wait: &on_wait,
    };
    match dev_checkout() {
        Some(checkout) => {
            let env = checkout.join(".venv");
            boot.verify_checkout(&env)?;
            Ok(env)
        }
        None => boot.prepare(),
    }
}

/// Set to the shim's pid just before it execs. `exec` keeps the pid, so a shim that finds
/// its own pid here has been exec'd by itself (through copies no file identity check can
/// match). The payload unsets it at startup, so it only ever spans shim-to-shim hops.
pub const LOOP_GUARD_VAR: &str = "BH_SHIM_EXEC_PID";

/// Runs the shim: forwards to the payload and returns only if it could not.
#[must_use]
pub fn run(args: Vec<OsString>) -> ExitCode {
    let mut args = args.into_iter();
    let argv0 = args.next().unwrap_or_default();
    let entry = entry_point(&argv0);
    let pid = std::process::id().to_string();
    let own_exe = env::current_exe().ok();
    if env::var(LOOP_GUARD_VAR).is_ok_and(|v| v == pid) {
        let exe = own_exe
            .as_deref()
            .map_or_else(|| "the shim".into(), |p| p.display().to_string());
        eprintln!("{entry}: refusing to run: this shim exec'd itself ({exe}); is a copy of the shim installed as the payload's `{entry}`?");
        return ExitCode::from(EXIT_PAYLOAD_UNAVAILABLE);
    }
    let payload = match payload_env(entry) {
        Ok(env) => home::executable(&env, entry),
        Err(err) => {
            eprintln!("{entry}: {err}");
            return ExitCode::from(err.exit_code());
        }
    };
    if own_exe
        .as_deref()
        .is_some_and(|own| is_same_file(&payload, own))
    {
        eprintln!(
            "{entry}: refusing to run: {} is this shim, not the Python payload",
            payload.display()
        );
        return ExitCode::from(EXIT_PAYLOAD_UNAVAILABLE);
    }
    forward(entry, &payload, args.collect(), &pid)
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
    fn the_embedded_versions_are_consistent() {
        assert!(!PACKAGE_VERSION.is_empty());
        assert!(!DEPRECATED_WIRE_RELEASES.contains(&WIRE_RELEASE));
        assert_eq!(HAS_DEV_CHECKOUT_OVERRIDE, cfg!(debug_assertions));
    }
}
