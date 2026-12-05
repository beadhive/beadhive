//! The `beadhive` crate: the native `bh` front end (ADR Decision 10).
//!
//! One binary, five names. It is invoked as `bh`, `bh-mcp`, `bh-host-daemon`, `beadlog`
//! or `beadhive-frame-bridge` (a link to it, one per name); the invoked name picks the
//! PAYLOAD module it runs ([`ENTRIES`]). Forwarding is verbatim: the same argv, the same
//! stdio, the same exit code, because on Unix the shim replaces itself with the payload
//! (`exec`).
//!
//! **The payload runs by module** (ADR amendment A12, point 2): `<python> -P -m
//! <module>`, never a console script, in every channel. `-P` keeps the working directory
//! off `sys.path`, as a console script does; [`ARGV0_VAR`] carries the path the shim was
//! started as, which the payload puts back into `sys.argv[0]`.
//!
//! No catalogued operation is native yet (M1), so every command is forwarded and
//! `BH_NATIVE=0` has nothing to switch off. `bh --version` is the payload's, so its first
//! semver is the payload version, the contract claude-plugin's `bh-preflight.sh` parses
//! (ADR Decision 6).
//!
//! **One native name**, outside `ENTRIES` and the operation catalog: invoked as
//! [`LAUNCHER_NAME`] (`bh-host-launch`, a renamed copy of a release's `bin/bh`), the
//! binary runs the host runtime's release pointer itself (the [`runtime`] module; Rust
//! ADR A13) and forwards nothing. A shim running from a release-pointer release
//! (`$BH_HOME/releases/<v>/`) takes that release's `.inuse` shared before it hands over,
//! so prune never deletes it.
//!
//! Where `<python>` comes from is the CHANNEL:
//!
//! - **The wheel channel** (the `wheel` module): the shim was installed by a `beadhive`
//!   platform wheel into a Python environment that holds its own payload. It runs that
//!   environment's interpreter. No stamp, per-version directory, lock or uv.
//! - **The standalone channel** (the [`payload`] module): anywhere else. An exact-version
//!   Python environment the shim installs and checks itself (per-version environments
//!   under `$BH_HOME/payload/`, the `.bh-stamp`, the four lockstep refusals with exit
//!   codes 70 to 73, and a first-run lock). There is no variable that skips that check,
//!   and no `PATH` search for the payload. uv is a prerequisite: `BH_UV`, or a `PATH` uv
//!   at or above the floor.
//!
//! A debug build (never a release build) honours `BH_SHIM_DEV_CHECKOUT`: the path of an
//! editable payload checkout whose `.venv` it runs instead of either channel. It changes
//! where the payload is found, never whether it is checked: the checkout's payload is
//! asked for its versions on every run and refused exactly as an installed one would be.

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
#[cfg(unix)]
pub mod runtime;
mod stamp;
#[cfg(test)]
mod testing;
mod uv;
mod wheel;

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

/// Every name the shim answers to, and the payload module it runs for it
/// (`python -P -m <module>`). Each module runs the callable `pyproject.toml`'s
/// `[project.scripts]` names for the same command (`tests/test_shim_module_entry.py`
/// holds the two tables together).
pub const ENTRIES: [(&str, &str); 5] = [
    ("bh", "beadhive"),
    ("bh-mcp", "beadhive.bootstrap.mcp"),
    ("bh-host-daemon", "beadhive.bootstrap.host"),
    ("beadlog", "beadlog_sources.cli"),
    ("beadhive-frame-bridge", "beadhive.bootstrap.frame_bridge"),
];

/// The native name: the host runtime launcher and its `status`, `switch`, `rollback`,
/// `confirm`, `hold`, `prune` and `reconcile` subcommands. Recognised by `argv[0]`'s stem
/// before [`ENTRIES`], so `bh-host-launch.previous` answers too; it runs no payload
/// module.
pub const LAUNCHER_NAME: &str = "bh-host-launch";

/// True when the binary was invoked as [`LAUNCHER_NAME`].
#[must_use]
pub fn is_launcher(argv0: &OsStr) -> bool {
    Path::new(argv0)
        .file_stem()
        .and_then(OsStr::to_str)
        .is_some_and(|stem| stem == LAUNCHER_NAME)
}

/// The payload entry points the shim answers to, by invoked name.
pub const ENTRY_POINTS: [&str; 5] = [
    ENTRIES[0].0,
    ENTRIES[1].0,
    ENTRIES[2].0,
    ENTRIES[3].0,
    ENTRIES[4].0,
];

/// Set for the payload to the path the shim was started as, so the payload's
/// `sys.argv[0]` is what a console script's would have been (the payload unsets it at
/// startup: `beadhive.bootstrap.SHIM_ARGV0`).
pub const ARGV0_VAR: &str = "BH_SHIM_ARGV0";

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

/// The payload module for an entry point; `beadhive` (the `bh` command) for any other
/// name.
#[must_use]
pub fn payload_module(entry: &str) -> &'static str {
    ENTRIES
        .iter()
        .find(|(name, _)| *name == entry)
        .map_or(ENTRIES[0].1, |(_, module)| module)
}

/// The interpreter arguments that run `entry`'s module with `args`: `-P -m <module>
/// <args>...`.
#[must_use]
pub fn payload_args(entry: &str, args: impl IntoIterator<Item = OsString>) -> Vec<OsString> {
    let mut all = vec![
        OsString::from("-P"),
        OsString::from("-m"),
        OsString::from(payload_module(entry)),
    ];
    all.extend(args);
    all
}

/// The path the shim was started as, for the payload's `sys.argv[0]`: `argv0` itself
/// when it names a path (it holds a separator); else the first executable `argv0` on
/// `path`, as the shell that started the shim found it, but only when that is this very
/// file (a link to it counts); else the shim's own file. A first match that is some
/// other program means the shim was not started through `PATH`, so the own file is the
/// honest answer.
#[must_use]
pub fn invoked_path(argv0: &OsStr, path: Option<&OsStr>, own_exe: Option<&Path>) -> OsString {
    let given = Path::new(argv0);
    if given.components().count() > 1 || given.has_root() {
        return argv0.to_os_string();
    }
    let found = (!argv0.is_empty())
        .then(|| path.map(env::split_paths))
        .flatten()
        .into_iter()
        .flatten()
        .map(|dir| dir.join(argv0))
        .find(|candidate| is_executable(candidate))
        .filter(|candidate| own_exe.is_none_or(|own| is_same_file(candidate, own)));
    found
        .map(PathBuf::into_os_string)
        .or_else(|| own_exe.map(|p| p.as_os_str().to_os_string()))
        .unwrap_or_else(|| argv0.to_os_string())
}

/// A file this process could run.
fn is_executable(path: &Path) -> bool {
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        path.metadata()
            .is_ok_and(|m| m.is_file() && m.permissions().mode() & 0o111 != 0)
    }
    #[cfg(not(unix))]
    {
        path.is_file()
    }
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

/// A release's `.inuse`, held shared and kept open across `exec` (Unix); `None` when the
/// shim does not run from a release-pointer release.
#[cfg(unix)]
type InUse = Option<std::fs::File>;
#[cfg(not(unix))]
type InUse = ();

/// The payload interpreter for this run, verified: a debug build's checkout, the wheel
/// channel's own environment, or the standalone channel's installed one (installing it on
/// first run). A wheel-channel shim under `$BH_HOME/releases/<v>/` also holds that
/// release's `.inuse` (docs/HOST-RUNTIME.md), returned so it stays open until `exec`.
fn payload_python(
    entry: &'static str,
    own_exe: Option<&Path>,
) -> Result<(PathBuf, InUse), PayloadError> {
    if dev_checkout().is_none() {
        // The shim's own file, links resolved (`uv tool install` links `~/.local/bin/bh`).
        if let Some(own) = own_exe.and_then(|p| std::fs::canonicalize(p).ok()) {
            if let wheel::Channel::Wheel { python, .. } = wheel::detect(&own, PACKAGE_VERSION)? {
                return Ok((python, release_inuse(&own)?));
            }
        }
    }
    #[cfg(unix)]
    let none = None;
    #[cfg(not(unix))]
    let none = ();
    payload_env(entry).map(|env| (home::python(&env), none))
}

/// Holds `.inuse` when `own` (links resolved) is `$BH_HOME/releases/<v>/bin/bh`.
#[cfg(unix)]
fn release_inuse(own: &Path) -> Result<InUse, PayloadError> {
    let Some(home) = home::bh_home(&|name| env::var_os(name)) else {
        return Ok(None);
    };
    match runtime::inuse::release_of(own, &home.join("releases")) {
        None => Ok(None),
        Some(release) => runtime::inuse::hold_for_exec(&release).map_err(PayloadError::Unavailable),
    }
}

#[cfg(not(unix))]
fn release_inuse(_own: &Path) -> Result<InUse, PayloadError> {
    Ok(())
}

/// The standalone payload environment for this run, verified: the installed one
/// (installing it on first run), or a debug build's checkout.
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
    if is_launcher(&argv0) {
        return launcher(args.collect());
    }
    let entry = entry_point(&argv0);
    let pid = std::process::id().to_string();
    let own_exe = env::current_exe().ok();
    let guard = env::var(LOOP_GUARD_VAR).ok();
    let own_id = own_exe.as_deref().and_then(guard::identity);
    if let Some(looped) = guard::check(guard.as_deref(), &pid, own_id.as_deref()) {
        let exe = own_exe
            .as_deref()
            .map_or_else(|| "the shim".into(), |p| p.display().to_string());
        eprintln!("{entry}: refusing to run: {}; is a copy of the shim installed as the payload's Python?", match looped {
            Loop::ExecedItself => format!("this shim exec'd itself ({exe})"),
            Loop::Revisited => format!("this shim already forwarded on the way here ({exe})"),
            Loop::TooDeep => format!("{} shims have already forwarded on the way here", guard::MAX_HOPS),
        });
        return ExitCode::from(EXIT_PAYLOAD_UNAVAILABLE);
    }
    // `_inuse` stays open (and locked) through the hand-off: across `exec`, or for the
    // life of the spawned child.
    let (payload, _inuse) = match payload_python(entry, own_exe.as_deref()) {
        Ok(found) => found,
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
            "{entry}: refusing to run: {} is this shim, not the payload's Python",
            payload.display()
        );
        return ExitCode::from(EXIT_PAYLOAD_UNAVAILABLE);
    }
    let invoked = invoked_path(&argv0, env::var_os("PATH").as_deref(), own_exe.as_deref());
    let args = payload_args(entry, args);
    forward(
        entry,
        &payload,
        &args,
        &invoked,
        &pid,
        guard.as_deref(),
        own_id.as_deref(),
    )
}

/// `bh-host-launch`: the native release pointer (Unix only).
#[cfg(unix)]
fn launcher(args: Vec<OsString>) -> ExitCode {
    runtime::cli::main(args)
}

#[cfg(not(unix))]
fn launcher(_args: Vec<OsString>) -> ExitCode {
    // TODO(bh-0mq18t): Windows needs a pointer-file encoding of `current` (host runtime ADR
    // Decision 2); until then the release pointer is not built there.
    eprintln!(
        "{LAUNCHER_NAME}: the host runtime release pointer is not supported on this platform"
    );
    ExitCode::from(EXIT_PAYLOAD_UNAVAILABLE)
}

/// Hands over to the payload: `exec` on Unix by default (identical pid, signals and exit
/// status), spawn and wait where there is no `exec` or when [`process::SPAWN_VAR`] asks
/// for it.
fn forward(
    entry: &str,
    payload: &Path,
    args: &[OsString],
    invoked: &OsStr,
    pid: &str,
    guard: Option<&str>,
    own_id: Option<&str>,
) -> ExitCode {
    let argv0 = (OsString::from(ARGV0_VAR), invoked.to_os_string());
    #[cfg(unix)]
    if !process::spawn_requested(env::var_os(process::SPAWN_VAR).as_deref()) {
        // `exec` only returns on failure.
        let env = [
            (OsString::from(LOOP_GUARD_VAR), OsString::from(pid)),
            argv0.clone(),
        ];
        let err = process::exec(payload, args, &env);
        eprintln!("{entry}: cannot run {}: {err}", payload.display());
        return ExitCode::from(EXIT_PAYLOAD_UNAVAILABLE);
    }
    // The pid changes across a spawn, so the guard carries file identities instead.
    let _ = pid;
    let env = [
        (
            OsString::from(LOOP_GUARD_VAR),
            OsString::from(guard::spawn_value(guard, own_id)),
        ),
        argv0,
    ];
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
    fn every_name_runs_its_payload_module_and_never_a_console_script() {
        let want = [
            ("bh", "beadhive"),
            ("bh-mcp", "beadhive.bootstrap.mcp"),
            ("bh-host-daemon", "beadhive.bootstrap.host"),
            ("beadlog", "beadlog_sources.cli"),
            ("beadhive-frame-bridge", "beadhive.bootstrap.frame_bridge"),
        ];
        assert_eq!(ENTRIES, want);
        for (name, module) in want {
            let entry = entry_point(OsStr::new(&format!("/opt/env/bin/{name}")));
            let args = payload_args(entry, [OsString::from("--help"), OsString::from("")]);
            assert_eq!(args, ["-P", "-m", module, "--help", ""], "{name}");
            // Nothing in the argv names the console script.
            assert!(!args.contains(&OsString::from(name)), "{name}");
        }
        assert_eq!(payload_module("python"), "beadhive");
    }

    #[cfg(unix)]
    #[test]
    fn the_invoked_path_is_what_a_console_script_would_have_seen() {
        use std::os::unix::fs::{symlink, PermissionsExt};
        let root = std::env::temp_dir().join(format!("bh-invoked-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&root);
        let (noexec, other, linked, real) = (
            root.join("a"),
            root.join("b"),
            root.join("c"),
            root.join("real"),
        );
        for dir in [&noexec, &other, &linked, &real] {
            std::fs::create_dir_all(dir).unwrap();
        }
        let own = real.join("bh");
        let exec = std::fs::Permissions::from_mode(0o755);
        std::fs::write(&own, "shim").unwrap();
        std::fs::set_permissions(&own, exec.clone()).unwrap();
        std::fs::write(noexec.join("bh"), "").unwrap();
        std::fs::write(other.join("bh"), "another bh").unwrap();
        std::fs::set_permissions(other.join("bh"), exec).unwrap();
        symlink(&own, linked.join("bh")).unwrap();
        let own = own.as_path();

        // A path is kept as given, relative or absolute.
        for given in ["/usr/local/bin/bh", "./bh", "bin/bh-mcp"] {
            assert_eq!(invoked_path(OsStr::new(given), None, Some(own)), given);
        }
        // A bare name: the first executable on PATH, when it is this shim (a link counts).
        let path = env::join_paths([&noexec, &linked, &other]).unwrap();
        assert_eq!(
            invoked_path(OsStr::new("bh"), Some(&path), Some(own)),
            linked.join("bh").into_os_string()
        );
        // The first executable is some other `bh`: the shim's own file, not that one.
        let path = env::join_paths([&other, &linked]).unwrap();
        assert_eq!(
            invoked_path(OsStr::new("bh"), Some(&path), Some(own)),
            own.as_os_str()
        );
        // With no own file to compare, the first executable stands.
        assert_eq!(
            invoked_path(OsStr::new("bh"), Some(&path), None),
            other.join("bh").into_os_string()
        );
        // Not on PATH: the shim's own file; with none either, the name itself.
        assert_eq!(
            invoked_path(OsStr::new("beadlog"), Some(&path), Some(own)),
            own.as_os_str()
        );
        assert_eq!(invoked_path(OsStr::new("beadlog"), None, None), "beadlog");
        assert_eq!(
            invoked_path(OsStr::new(""), Some(&path), Some(own)),
            own.as_os_str()
        );
        std::fs::remove_dir_all(root).unwrap();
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
