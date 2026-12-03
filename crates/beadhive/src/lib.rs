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
//! payload. uv comes from `BH_UV`, a `PATH` uv of exactly the pinned version, or a
//! sha256-verified download of the pinned uv (the [`acquire`] module); process fidelity
//! is a later bead (bh-k9tx85).
//!
//! A debug build (never a release build) honours `BH_SHIM_DEV_CHECKOUT`: the path of an
//! editable payload checkout whose `.venv` it runs instead of its own environment. It
//! changes where the payload is found, never whether it is checked: the checkout's
//! payload is asked for its versions on every run and refused exactly as an installed one
//! would be.

use std::env;
use std::ffi::{OsStr, OsString};
use std::path::{Path, PathBuf};
use std::process::ExitCode;
use std::time::{Duration, Instant};

include!(concat!(env!("OUT_DIR"), "/static_share.rs"));

#[cfg(feature = "uv-download")]
mod acquire;
mod guard;
mod home;
pub mod payload;
pub mod process;
mod stamp;
#[cfg(test)]
mod testing;
mod uv;

use guard::Loop;
pub use guard::{LOOP_GUARD_VAR, MAX_HOPS};
#[cfg(feature = "uv-download")]
pub use payload::EXIT_UV_REJECTED;
pub use payload::{PayloadError, Refusal, EXIT_PAYLOAD_UNAVAILABLE, PYTHON_MINOR};
pub use uv::UV_VAR;

/// Overrides where the pinned uv archive is downloaded from
/// (`<base>/<version>/<archive>`), for a mirror. The archive is verified against the
/// built-in sha256 wherever it comes from.
pub const UV_BASE_URL_VAR: &str = "BH_UV_BASE_URL";

/// Seconds the uv download may take, connect to last byte (default 300). `uv-download`
/// only.
#[cfg(feature = "uv-download")]
pub const UV_DOWNLOAD_TIMEOUT_VAR: &str = "BH_UV_DOWNLOAD_TIMEOUT_SECS";

/// Seconds a first run waits for another's install lock before exiting 69 (default 600;
/// 0 waits without limit).
pub const LOCK_WAIT_VAR: &str = "BH_INSTALL_LOCK_WAIT_SECS";

#[cfg(feature = "uv-download")]
const DEFAULT_DOWNLOAD_SECS: u64 = 300;
const DEFAULT_LOCK_WAIT_SECS: u64 = 600;

/// A whole number of seconds from `name` (unset or empty is `default`); anything else is
/// an error naming the variable, never a silent fallback.
fn seconds(
    var: &dyn Fn(&str) -> Option<OsString>,
    name: &str,
    default: u64,
) -> Result<u64, PayloadError> {
    match var(name).filter(|v| !v.is_empty()) {
        None => Ok(default),
        Some(v) => v
            .to_str()
            .and_then(|t| t.trim().parse().ok())
            .ok_or_else(|| {
                PayloadError::Unavailable(format!(
                    "{name} must be a whole number of seconds, not {}",
                    v.to_string_lossy()
                ))
            }),
    }
}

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
    let var = |name: &str| env::var_os(name);
    #[cfg(feature = "uv-download")]
    let fetch = acquire::HttpFetch {
        timeout: Duration::from_secs(seconds(
            &var,
            UV_DOWNLOAD_TIMEOUT_VAR,
            DEFAULT_DOWNLOAD_SECS,
        )?),
    };
    let lock_wait = Some(seconds(&var, LOCK_WAIT_VAR, DEFAULT_LOCK_WAIT_SECS)?)
        .filter(|secs| *secs > 0)
        .map(Duration::from_secs);
    let installer = uv::UvInstaller {
        entry,
        uv_var: env::var_os(UV_VAR),
        path: env::var_os("PATH"),
        floor: UV_VERSION,
        #[cfg(feature = "uv-download")]
        download: uv::Download {
            tools: home::uv_dir(&home),
            pin: acquire::pin_for(TARGET),
            target: TARGET,
            base_url: env::var(UV_BASE_URL_VAR)
                .ok()
                .filter(|u| !u.is_empty())
                .unwrap_or_else(|| UV_BASE_URL.to_string()),
            fetch: &fetch,
        },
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
        lock_wait,
        clock: &payload::SystemClock(Instant::now()),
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

/// Runs the shim: forwards to the payload and returns only if it could not.
#[must_use]
pub fn run(args: Vec<OsString>) -> ExitCode {
    let mut args = args.into_iter();
    let argv0 = args.next().unwrap_or_default();
    let entry = entry_point(&argv0);
    let pid = std::process::id().to_string();
    let own_exe = env::current_exe().ok();
    let guard = env::var(LOOP_GUARD_VAR).ok();
    let own_id = own_exe.as_deref().and_then(guard::identity);
    if let Some(looped) = guard::check(guard.as_deref(), &pid, own_id.as_deref()) {
        let exe = own_exe
            .as_deref()
            .map_or_else(|| "the shim".into(), |p| p.display().to_string());
        eprintln!("{entry}: refusing to run: {}; is a copy of the shim installed as the payload's `{entry}`?", match looped {
            Loop::ExecedItself => format!("this shim exec'd itself ({exe})"),
            Loop::Revisited => format!("this shim already forwarded on the way here ({exe})"),
            Loop::TooDeep => format!("{} shims have already forwarded on the way here", guard::MAX_HOPS),
        });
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
    let args: Vec<OsString> = args.collect();
    forward(
        entry,
        &payload,
        &args,
        &pid,
        guard.as_deref(),
        own_id.as_deref(),
    )
}

/// Hands over to the payload: `exec` on Unix by default (identical pid, signals and exit
/// status), spawn and wait where there is no `exec` or when [`process::SPAWN_VAR`] asks
/// for it.
fn forward(
    entry: &str,
    payload: &Path,
    args: &[OsString],
    pid: &str,
    guard: Option<&str>,
    own_id: Option<&str>,
) -> ExitCode {
    #[cfg(unix)]
    if !process::spawn_requested(env::var_os(process::SPAWN_VAR).as_deref()) {
        // `exec` only returns on failure.
        let env = [(OsString::from(LOOP_GUARD_VAR), OsString::from(pid))];
        let err = process::exec(payload, args, &env);
        eprintln!("{entry}: cannot run {}: {err}", payload.display());
        return ExitCode::from(EXIT_PAYLOAD_UNAVAILABLE);
    }
    // The pid changes across a spawn, so the guard carries file identities instead.
    let _ = pid;
    let env = [(
        OsString::from(LOOP_GUARD_VAR),
        OsString::from(guard::spawn_value(guard, own_id)),
    )];
    match process::spawn_and_wait(payload, args, &env) {
        Ok(outcome) => process::finish(outcome),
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

    #[cfg(feature = "uv-download")]
    #[test]
    fn the_uv_pin_is_embedded_and_covers_the_release_targets_and_windows() {
        assert!(!UV_VERSION.is_empty());
        for target in [
            "x86_64-unknown-linux-gnu",
            "aarch64-unknown-linux-gnu",
            "aarch64-apple-darwin",
            // Recorded, not built (ADR Decision 2).
            "x86_64-pc-windows-msvc",
        ] {
            let pin = acquire::pin_for(target).unwrap();
            assert_eq!(pin.version, UV_VERSION);
            assert!(
                pin.archive.starts_with(&format!("uv-{target}.")),
                "{target}"
            );
            assert_eq!(pin.sha256.len(), 64);
        }
        assert_eq!(
            acquire::pin_for("x86_64-apple-darwin"),
            None,
            "Intel macOS is unsupported"
        );
    }

    #[test]
    fn the_uv_floor_is_embedded_and_every_pinned_target_is_recorded() {
        assert!(uv::at_least(UV_VERSION, "0.12.1"), "{UV_VERSION}");
        for target in [
            "x86_64-unknown-linux-gnu",
            "aarch64-unknown-linux-gnu",
            "aarch64-apple-darwin",
            // Recorded, not built (ADR Decision 2).
            "x86_64-pc-windows-msvc",
        ] {
            let row = UV_PINS.iter().find(|(t, _, _)| *t == target).unwrap();
            assert!(row.1.starts_with(&format!("uv-{target}.")), "{target}");
            assert_eq!(row.2.len(), 64);
        }
        assert!(UV_PINS.iter().all(|(t, _, _)| *t != "x86_64-apple-darwin"));
    }

    #[test]
    fn seconds_settings_are_numbers_or_a_named_error() {
        let var = |name: &str| (name == "N").then(|| OsString::from(" 12 "));
        assert_eq!(seconds(&var, "N", 5).unwrap(), 12);
        assert_eq!(seconds(&var, "UNSET", 5).unwrap(), 5);
        let bad = |_: &str| Some(OsString::from("soon"));
        let err = seconds(&bad, "N", 5).unwrap_err().to_string();
        assert!(err.contains('N') && err.contains("soon"), "{err}");
    }

    #[test]
    fn the_embedded_versions_are_consistent() {
        assert!(!PACKAGE_VERSION.is_empty());
        assert!(!DEPRECATED_WIRE_RELEASES.contains(&WIRE_RELEASE));
        assert_eq!(HAS_DEV_CHECKOUT_OVERRIDE, cfg!(debug_assertions));
    }
}
