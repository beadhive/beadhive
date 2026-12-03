//! The payload bootstrapper: one exact-version Python environment per payload version, a
//! version stamp, the four lockstep refusals and a first-run lock (ADR Decision 6 as
//! amended by A5; spike bh-1avl8r, recommendation 2).
//!
//! # Layout
//!
//! ```text
//! $BH_HOME/payload/            (~/.beadhive/payload by default)
//!   <version>.lock             the first-run lock for <version>; never deleted
//!   <version>.installing       present from before the old directory is wiped until the
//!                              new one is stamped: while it exists, <version>/ is rebuilt
//!   <version>/                 the environment, built IN PLACE (console-script shebangs
//!                              hold absolute paths, so it is never moved)
//!     .bh-stamp                written once the payload has vouched for itself
//!     bin/ (Scripts\ on Windows), lib/, pyvenv.cfg, ...
//! ```
//!
//! Versions sit side by side, so an upgrade installs beside the old version and a
//! rollback (an older shim again) finds its environment warm.
//!
//! # Crash safety
//!
//! The install marker sits BESIDE the environment, so no interruption can leave an
//! environment that looks complete: it is created before the old directory is wiped and
//! removed only after the stamp is written, and a directory with no stamp and no
//! interpreter is rebuilt too. On Unix, uv inherits the locked file as its stdin, so the
//! first-run lock is held until uv itself exits: a shim killed mid-install cannot let the
//! next run wipe the directory under a uv that is still writing it.
//!
//! # The warm path starts no Python before the payload
//!
//! It reads the stamp, compares its package version and wire release with the values
//! built into the shim, checks that no `<version>.installing` marker is present and
//! `stat`s the payload's `RECORD`. Then the shim execs the environment's python on the
//! entry point's module (`python -P -m <module>`, ADR A12). Nothing else runs.
//!
//! # Integrity policy (recorded on bh-dtlxfa)
//!
//! The `RECORD` hash is re-computed only when `RECORD`'s size or modification time
//! differs from the stamp: the one file every in-place reinstall rewrites. If the hash
//! still matches, the stamp is refreshed; if not, the environment is treated as unstamped
//! and the payload is asked again. Nothing re-hashes on an unchanged `stat`; the stamp is
//! a lockstep check, not a seal against someone who can write the environment (and so the
//! stamp).
//!
//! # Refusals
//!
//! Each names both sides and the repair, and exits with its own code. There is no
//! variable that skips them; `BH_NATIVE=0` does not either.
//!
//! | Code | Refusal |
//! |---|---|
//! | 70 | package version mismatch |
//! | 71 | wire release mismatch (package versions equal) |
//! | 72 | the payload's wire release is deprecated in the shim's embedded index |
//! | 73 | no readable stamp, and the payload cannot report its versions |
//!
//! When the payload cannot be installed or started at all (no uv, a failed download or
//! install, no home directory, a first-run lock wait that outlasted its limit), the shim
//! exits 69 (`EX_UNAVAILABLE`), as before. With the off-by-default `uv-download` feature,
//! a downloaded uv whose sha256 is not the pinned one is refused with 74 (`EX_IOERR`)
//! (`crate::acquire`); nothing from it is run.
//!
//! # The lock wait is bounded
//!
//! A first run that finds the lock held says so and waits, but not forever: a hung uv (a
//! stalled network, an orphan holding the lock through its stdin) would otherwise block
//! every hook and MCP launch. The limit is `BH_INSTALL_LOCK_WAIT_SECS` (default 600; 0
//! waits without limit); past it the shim exits 69 and names the lock.

use std::fmt;
use std::fs::{self, File, OpenOptions, TryLockError};
use std::path::{Path, PathBuf};
use std::time::Duration;

use crate::stamp::{record_hash, RecordState, Stamp};

/// The Python minor version every payload environment is built with: the repo's pin in
/// `.python-version` (a unit test keeps them equal), which the M2 replay oracle records
/// its cases under (ADR A9). `CPython` 3.12 sums floats differently from 3.11, so the
/// payload's bytes depend on it.
pub const PYTHON_MINOR: &str = "3.12";

/// Exit code when the payload cannot be installed, found or started (`EX_UNAVAILABLE`).
pub const EXIT_PAYLOAD_UNAVAILABLE: u8 = 69;

/// Exit code when a downloaded uv fails its sha256 check (`EX_IOERR`); `uv-download`
/// only.
#[cfg(feature = "uv-download")]
pub const EXIT_UV_REJECTED: u8 = 74;

/// How often a bounded lock wait looks at the lock again.
const LOCK_POLL: Duration = Duration::from_millis(200);

/// Time, behind a trait so a bounded wait is tested with a clock that moves only when
/// told to, never with real sleeps.
pub(crate) trait Clock {
    /// Time since an arbitrary fixed origin; never goes backwards.
    fn now(&self) -> Duration;
    /// Lets `d` pass.
    fn sleep(&self, d: Duration);
}

/// The real clock.
#[derive(Debug)]
pub(crate) struct SystemClock(pub(crate) std::time::Instant);

impl Clock for SystemClock {
    fn now(&self) -> Duration {
        self.0.elapsed()
    }

    fn sleep(&self, d: Duration) {
        std::thread::sleep(d);
    }
}

/// One of the four lockstep refusals (ADR Decision 6, "What the shim refuses").
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Refusal {
    /// The payload's package version is not the shim's.
    PackageMismatch,
    /// Same package version, another wire release: a hand-edited or corrupted
    /// environment, or a build bug.
    WireMismatch,
    /// The payload's wire release is marked deprecated in the shim's embedded index.
    DeprecatedWire,
    /// No readable stamp, and the payload cannot report its versions.
    Unverifiable,
}

impl Refusal {
    /// The refusal's documented, final exit code.
    #[must_use]
    pub const fn exit_code(self) -> u8 {
        match self {
            Self::PackageMismatch => 70,
            Self::WireMismatch => 71,
            Self::DeprecatedWire => 72,
            Self::Unverifiable => 73,
        }
    }

    fn summary(self) -> &'static str {
        match self {
            Self::PackageMismatch => "package version mismatch",
            Self::WireMismatch => "wire release mismatch",
            Self::DeprecatedWire => "the payload's wire release is deprecated",
            Self::Unverifiable => "the payload's versions cannot be verified",
        }
    }
}

/// The versions a payload must have, as built into the shim.
#[derive(Debug, Clone, Copy)]
pub(crate) struct Expected<'a> {
    pub(crate) package: &'a str,
    pub(crate) wire: &'a str,
    pub(crate) deprecated: &'a [&'a str],
}

/// What the payload says about itself when asked.
#[derive(Debug, Clone, PartialEq, Eq)]
pub(crate) struct Report {
    pub(crate) package: String,
    pub(crate) wire: String,
    pub(crate) python: String,
    /// The payload's dist-info `RECORD`, as the payload located it.
    pub(crate) record: Option<PathBuf>,
}

/// Builds a payload environment in place. Implemented on uv (`crate::uv`).
pub(crate) trait Installer {
    /// Creates the environment `env` with Python `python_minor` and installs exactly
    /// `beadhive==<package>` into it. `env` exists, empty, behind the install marker.
    /// `lock` is the held first-run lock: an implementation that starts processes hands
    /// them a clone of it, so the lock outlives a shim killed mid-install.
    ///
    /// # Errors
    /// [`PayloadError::Unavailable`] when it cannot, [`PayloadError::UvRejected`] when
    /// the uv it was to use failed verification.
    fn install(
        &self,
        env: &Path,
        package: &str,
        python_minor: &str,
        lock: &File,
    ) -> Result<(), PayloadError>;
}

/// Asks a payload environment's own Python which versions it holds. Only the cold path
/// and a doubtful stamp use it.
pub(crate) trait Probe {
    /// `lock` is the held first-run lock when there is one: the probe's process inherits
    /// a clone of it, so a probe orphaned by a killed shim still holds the lock (L1).
    fn ask(&self, env: &Path, lock: Option<&File>) -> Result<Report, String>;
}

/// Where the payload came from, for messages and the repair hint.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum Source {
    /// The shim's own environment under the payload root.
    Installed,
    /// A debug build's editable checkout (`BH_SHIM_DEV_CHECKOUT`).
    Checkout,
}

/// Why the payload cannot be run.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum PayloadError {
    /// One of the four refusals.
    Refused {
        /// Which refusal.
        refusal: Refusal,
        /// The shim's side.
        shim: String,
        /// The payload's side, and where that came from.
        payload: String,
        /// The payload environment.
        env: PathBuf,
        /// What to do about it.
        repair: String,
    },
    /// The payload could not be installed or reached.
    Unavailable(String),
    /// The downloaded uv's sha256 is not the pinned one; nothing from it was run.
    #[cfg(feature = "uv-download")]
    UvRejected(String),
}

impl PayloadError {
    /// The exit code the shim leaves with.
    #[must_use]
    pub fn exit_code(&self) -> u8 {
        match self {
            Self::Refused { refusal, .. } => refusal.exit_code(),
            Self::Unavailable(_) => EXIT_PAYLOAD_UNAVAILABLE,
            #[cfg(feature = "uv-download")]
            Self::UvRejected(_) => EXIT_UV_REJECTED,
        }
    }

    /// The refusal, if this is one.
    #[must_use]
    pub fn refusal(&self) -> Option<Refusal> {
        match self {
            Self::Refused { refusal, .. } => Some(*refusal),
            Self::Unavailable(_) => None,
            #[cfg(feature = "uv-download")]
            Self::UvRejected(_) => None,
        }
    }
}

impl fmt::Display for PayloadError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::Refused {
                refusal,
                shim,
                payload,
                env,
                repair,
            } => write!(
                f,
                "refusing to run the Python payload: {} (exit {})\n  shim:        {shim}\n  payload:     {payload}\n  environment: {}\n  repair:      {repair}",
                refusal.summary(),
                refusal.exit_code(),
                env.display()
            ),
            Self::Unavailable(why) => f.write_str(why),
            #[cfg(feature = "uv-download")]
            Self::UvRejected(why) => f.write_str(why),
        }
    }
}

/// Quotes `path` for a POSIX shell (`'...'`, with `'` as `'\''`).
fn shell_quote(path: &Path) -> String {
    format!("'{}'", path.display().to_string().replace('\'', r"'\''"))
}

fn repair_for(source: Source, env: &Path, package: &str) -> String {
    match source {
        Source::Installed if cfg!(windows) => format!(
            "delete the folder {} and run bh again; it reinstalls beadhive=={package}",
            env.display()
        ),
        Source::Installed => format!(
            "rm -rf {} && bh --version   (reinstalls beadhive=={package})",
            shell_quote(env)
        ),
        Source::Checkout => "bring the checkout to the shim's commit (or rebuild the shim from it), then `uv sync` it".to_string(),
    }
}

/// Holds the first-run lock until dropped.
#[derive(Debug)]
pub(crate) struct InstallLock(File);

/// The bootstrapper for one payload version under one payload root.
pub(crate) struct Bootstrap<'a> {
    /// `$BH_HOME/payload`.
    pub(crate) root: PathBuf,
    pub(crate) expected: Expected<'a>,
    pub(crate) installer: &'a dyn Installer,
    pub(crate) probe: &'a dyn Probe,
    /// Called with the lock path when another process holds the first-run lock, just
    /// before this one blocks on it.
    pub(crate) on_wait: &'a dyn Fn(&Path),
    /// The longest a first run waits for another's lock; `None` waits without limit.
    pub(crate) lock_wait: Option<Duration>,
    pub(crate) clock: &'a dyn Clock,
}

impl fmt::Debug for Bootstrap<'_> {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.debug_struct("Bootstrap")
            .field("root", &self.root)
            .field("expected", &self.expected)
            .finish_non_exhaustive()
    }
}

impl Bootstrap<'_> {
    /// `<root>/<package version>`.
    pub(crate) fn env_dir(&self) -> PathBuf {
        self.root.join(self.expected.package)
    }

    fn lock_path(&self) -> PathBuf {
        self.root.join(format!("{}.lock", self.expected.package))
    }

    /// `<root>/<package version>.installing`: beside the environment, never inside it.
    pub(crate) fn marker_path(&self) -> PathBuf {
        self.root
            .join(format!("{}.installing", self.expected.package))
    }

    /// Returns the verified environment, installing it first if needed.
    pub(crate) fn prepare(&self) -> Result<PathBuf, PayloadError> {
        let env = self.env_dir();
        if let Some(warm) = self.warm(&env) {
            return warm.map(|()| env);
        }
        let lock = self.lock()?;
        // Another first run may have finished while this one waited.
        if let Some(warm) = self.warm(&env) {
            return warm.map(|()| env);
        }
        self.cold(&env, &lock)?;
        Ok(env)
    }

    /// Verifies an editable checkout's environment by asking its payload, every run: a
    /// checkout changes under edits, so it is never stamped, and the check never skipped.
    pub(crate) fn verify_checkout(&self, env: &Path) -> Result<(), PayloadError> {
        let report = self
            .probe
            .ask(env, None)
            .map_err(|why| self.unverifiable(Source::Checkout, env, &why))?;
        self.check(
            Source::Checkout,
            env,
            &report.package,
            &report.wire,
            "as it reports",
        )
    }

    /// The warm path: `Some(Ok)` to run, `Some(Err)` to refuse on the stamp, `None` when
    /// the slow path must decide (no stamp, an unreadable one, an interrupted install, or
    /// a `RECORD` whose `stat` changed). Starts no process.
    fn warm(&self, env: &Path) -> Option<Result<(), PayloadError>> {
        let stamp = Stamp::read(env)?;
        if self.marker_path().exists() {
            return None;
        }
        if let Err(refused) = self.check(
            Source::Installed,
            env,
            &stamp.package,
            &stamp.wire,
            "from its version stamp",
        ) {
            return Some(Err(refused));
        }
        let state = RecordState::of(&stamp.record_path(env))?;
        (state == stamp.state).then_some(Ok(()))
    }

    /// The first-run lock, waiting (and saying so) when another process holds it.
    fn lock(&self) -> Result<InstallLock, PayloadError> {
        let path = self.lock_path();
        let unavailable = |e: std::io::Error| {
            PayloadError::Unavailable(format!(
                "cannot take the payload install lock {}: {e}",
                path.display()
            ))
        };
        fs::create_dir_all(&self.root).map_err(unavailable)?;
        let file = OpenOptions::new()
            .create(true)
            .truncate(false)
            .write(true)
            .open(&path)
            .map_err(unavailable)?;
        match file.try_lock() {
            Ok(()) => {}
            Err(TryLockError::WouldBlock) => {
                (self.on_wait)(&path);
                self.wait_for(&file, &path, &unavailable)?;
            }
            Err(TryLockError::Error(e)) => return Err(unavailable(e)),
        }
        Ok(InstallLock(file))
    }

    /// Blocks until `file`'s lock is ours, or, with a limit, until the limit has passed.
    fn wait_for(
        &self,
        file: &File,
        path: &Path,
        unavailable: &dyn Fn(std::io::Error) -> PayloadError,
    ) -> Result<(), PayloadError> {
        let Some(limit) = self.lock_wait else {
            return file.lock().map_err(unavailable);
        };
        let started = self.clock.now();
        loop {
            match file.try_lock() {
                Ok(()) => return Ok(()),
                Err(TryLockError::Error(e)) => return Err(unavailable(e)),
                Err(TryLockError::WouldBlock) => {}
            }
            if self.clock.now().saturating_sub(started) >= limit {
                return Err(PayloadError::Unavailable(format!(
                    "gave up after {}s waiting for another bh to finish installing the payload (lock {}); a stuck install may be holding it. Wait longer with BH_INSTALL_LOCK_WAIT_SECS (0 waits without limit), or stop the process that holds the lock",
                    limit.as_secs(),
                    path.display()
                )));
            }
            self.clock.sleep(LOCK_POLL);
        }
    }

    /// Under the lock: build the environment, or re-verify a complete one.
    fn cold(&self, env: &Path, lock: &InstallLock) -> Result<(), PayloadError> {
        let stamp = Stamp::read(env);
        // Rebuild when an install was interrupted (the marker), when there is no
        // directory, and when there is neither a stamp nor an interpreter to ask: nothing
        // to verify, so nothing to refuse.
        if self.marker_path().exists()
            || !env.is_dir()
            || (stamp.is_none() && !crate::home::python(env).exists())
        {
            return self.install(env, lock);
        }
        // A complete environment whose stamp is missing or unreadable, or whose RECORD's
        // stat changed. If RECORD's content did not change, refresh the stat and run.
        if let Some(stamp) = stamp {
            let record = stamp.record_path(env);
            if let (Some(state), Ok(hash)) = (RecordState::of(&record), record_hash(&record)) {
                if hash == stamp.hash {
                    return Stamp { state, ..stamp }
                        .write(env)
                        .map_err(|e| Self::cannot_stamp(env, &e));
                }
            }
        }
        self.vouch(env, &lock.0)
    }

    /// Builds `env` in place behind the install marker, then lets the payload vouch.
    ///
    /// Order is what makes it crash-safe: the marker is written BEFORE anything is wiped
    /// and removed only AFTER the stamp, so a kill at any point leaves the marker and the
    /// next run rebuilds.
    fn install(&self, env: &Path, lock: &InstallLock) -> Result<(), PayloadError> {
        let failed = |what: &str, e: &dyn fmt::Display| {
            PayloadError::Unavailable(format!(
                "cannot install the Python payload into {}: {what}: {e}",
                env.display()
            ))
        };
        let marker = self.marker_path();
        fs::write(&marker, "").map_err(|e| failed("writing the install marker", &e))?;
        match fs::symlink_metadata(env) {
            Ok(meta) if meta.is_dir() => fs::remove_dir_all(env),
            // A file (or a link) where the directory belongs: remove just that.
            Ok(_) => fs::remove_file(env),
            Err(e) if e.kind() == std::io::ErrorKind::NotFound => Ok(()),
            Err(e) => Err(e),
        }
        .map_err(|e| failed("removing a previous or partial install", &e))?;
        fs::create_dir_all(env).map_err(|e| failed("creating the directory", &e))?;
        self.installer
            .install(env, self.expected.package, PYTHON_MINOR, &lock.0)?;
        self.vouch(env, &lock.0)?;
        fs::remove_file(&marker).map_err(|e| failed("removing the install marker", &e))
    }

    /// Asks the payload for its versions, refuses on doubt, and stamps what it said.
    fn vouch(&self, env: &Path, lock: &File) -> Result<(), PayloadError> {
        let report = self
            .probe
            .ask(env, Some(lock))
            .map_err(|why| self.unverifiable(Source::Installed, env, &why))?;
        self.check(
            Source::Installed,
            env,
            &report.package,
            &report.wire,
            "as it reports",
        )?;
        let Some(reported) = report.record else {
            return Err(self.unverifiable(
                Source::Installed,
                env,
                "it did not name its dist-info RECORD",
            ));
        };
        let record = reported
            .strip_prefix(env)
            .map_or_else(|_| reported.clone(), Path::to_path_buf);
        let absolute = env.join(&record);
        let unreadable = |e: &dyn fmt::Display| {
            self.unverifiable(
                Source::Installed,
                env,
                &format!("its RECORD {} is unreadable: {e}", absolute.display()),
            )
        };
        let hash = record_hash(&absolute).map_err(|e| unreadable(&e))?;
        let state = RecordState::of(&absolute).ok_or_else(|| unreadable(&"cannot stat it"))?;
        Stamp {
            package: report.package,
            wire: report.wire,
            python: report.python,
            record,
            state,
            hash,
        }
        .write(env)
        .map_err(|e| Self::cannot_stamp(env, &e))
    }

    /// The lockstep comparison, in refusal order: package, deprecated wire, wire.
    fn check(
        &self,
        source: Source,
        env: &Path,
        package: &str,
        wire: &str,
        how: &str,
    ) -> Result<(), PayloadError> {
        let refusal = if package != self.expected.package {
            Refusal::PackageMismatch
        } else if self.expected.deprecated.contains(&wire) {
            Refusal::DeprecatedWire
        } else if wire != self.expected.wire {
            Refusal::WireMismatch
        } else {
            return Ok(());
        };
        let deprecated = if refusal == Refusal::DeprecatedWire {
            " (deprecated)"
        } else {
            ""
        };
        Err(self.refused(
            refusal,
            source,
            env,
            format!("beadhive {package}, wire release {wire}{deprecated}, {how}"),
        ))
    }

    fn unverifiable(&self, source: Source, env: &Path, why: &str) -> PayloadError {
        let payload = match source {
            Source::Installed => format!(
                "no readable version stamp, and the payload cannot report its versions: {why}"
            ),
            Source::Checkout => {
                format!("the checkout's payload cannot report its versions: {why}")
            }
        };
        self.refused(Refusal::Unverifiable, source, env, payload)
    }

    fn refused(
        &self,
        refusal: Refusal,
        source: Source,
        env: &Path,
        payload: String,
    ) -> PayloadError {
        PayloadError::Refused {
            refusal,
            shim: format!(
                "beadhive {}, wire release {}",
                self.expected.package, self.expected.wire
            ),
            payload,
            env: env.to_path_buf(),
            repair: repair_for(source, env, self.expected.package),
        }
    }

    fn cannot_stamp(env: &Path, e: &std::io::Error) -> PayloadError {
        PayloadError::Unavailable(format!(
            "cannot write the version stamp into {}: {e}",
            env.display()
        ))
    }
}

#[cfg(test)]
mod tests {
    #![allow(clippy::unwrap_used, clippy::expect_used, clippy::panic)]

    use std::cell::{Cell, RefCell};

    use super::*;
    use crate::stamp::STAMP_FILE;

    const WIRE: &str = "2.39.0";
    const DEPRECATED: &[&str] = &["1.4.0"];

    /// Lays down a RECORD the way an install would, and counts installs.
    #[derive(Default)]
    struct FakeInstaller {
        calls: Cell<usize>,
        fail: bool,
    }

    impl Installer for FakeInstaller {
        fn install(
            &self,
            env: &Path,
            package: &str,
            python_minor: &str,
            lock: &File,
        ) -> Result<(), PayloadError> {
            self.calls.set(self.calls.get() + 1);
            let root = env.parent().unwrap();
            assert!(
                root.join(format!("{package}.installing")).is_file(),
                "built behind the marker beside it"
            );
            assert_eq!(fs::read_dir(env).unwrap().count(), 0, "starts empty");
            assert_eq!(python_minor, PYTHON_MINOR);
            // The lock handed in is the held first-run lock.
            let other = File::options()
                .write(true)
                .open(root.join(format!("{package}.lock")))
                .unwrap();
            assert!(matches!(other.try_lock(), Err(TryLockError::WouldBlock)));
            assert!(lock.try_clone().is_ok());
            if self.fail {
                return Err(PayloadError::Unavailable("fake install failed".into()));
            }
            let record = env.join(format!("beadhive-{package}.dist-info"));
            fs::create_dir_all(&record).unwrap();
            fs::write(record.join("RECORD"), format!("RECORD of {package}\n")).unwrap();
            let python = crate::home::python(env);
            fs::create_dir_all(python.parent().unwrap()).unwrap();
            fs::write(python, "").unwrap();
            Ok(())
        }
    }

    /// Answers as the payload in the environment would: its directory name is its
    /// version, unless told to lie. Counts every question (a Python start in real
    /// life).
    #[derive(Default)]
    struct FakeProbe {
        calls: Cell<usize>,
        /// How many of the questions were handed the held first-run lock (L1).
        with_lock: Cell<usize>,
        package: RefCell<Option<String>>,
        wire: RefCell<Option<String>>,
        broken: Cell<bool>,
    }

    impl Probe for FakeProbe {
        fn ask(&self, env: &Path, lock: Option<&File>) -> Result<Report, String> {
            self.calls.set(self.calls.get() + 1);
            if let Some(lock) = lock {
                self.with_lock.set(self.with_lock.get() + 1);
                let other = File::options()
                    .write(true)
                    .open(env.parent().unwrap().join(format!(
                        "{}.lock",
                        env.file_name().unwrap().to_str().unwrap()
                    )))
                    .unwrap();
                assert!(matches!(other.try_lock(), Err(TryLockError::WouldBlock)));
                assert!(lock.try_clone().is_ok());
            }
            if self.broken.get() {
                return Err("ModuleNotFoundError: beadhive".into());
            }
            let own = env.file_name().unwrap().to_str().unwrap().to_string();
            let package = self.package.borrow().clone().unwrap_or(own);
            Ok(Report {
                record: Some(
                    env.join(format!("beadhive-{package}.dist-info"))
                        .join("RECORD"),
                ),
                package,
                wire: self.wire.borrow().clone().unwrap_or_else(|| WIRE.into()),
                python: PYTHON_MINOR.into(),
            })
        }
    }

    /// A scratch payload root, removed when the test ends. Holds the unit tests' read
    /// guard (`crate::testing`) while the test's locks exist, so no spawning test
    /// forks under them.
    #[allow(dead_code)] // the guard is held, never read
    struct Scratch(PathBuf, std::sync::RwLockReadGuard<'static, ()>);

    impl std::ops::Deref for Scratch {
        type Target = Path;
        fn deref(&self) -> &Path {
            &self.0
        }
    }

    impl Drop for Scratch {
        fn drop(&mut self) {
            let _ = fs::remove_dir_all(&self.0);
        }
    }

    fn scratch(name: &str) -> Scratch {
        let dir =
            std::env::temp_dir().join(format!("beadhive-payload-{name}-{}", std::process::id()));
        let _ = fs::remove_dir_all(&dir);
        fs::create_dir_all(&dir).unwrap();
        Scratch(dir, crate::testing::holding_locks())
    }

    /// A clock that moves only when slept on; `on_sleep` runs after each sleep with the
    /// number of sleeps so far.
    type OnSleep = Box<dyn FnMut(usize)>;

    #[derive(Default)]
    struct FakeClock {
        now: Cell<Duration>,
        sleeps: Cell<usize>,
        on_sleep: RefCell<Option<OnSleep>>,
    }

    impl Clock for FakeClock {
        fn now(&self) -> Duration {
            self.now.get()
        }

        fn sleep(&self, d: Duration) {
            self.now.set(self.now.get() + d);
            self.sleeps.set(self.sleeps.get() + 1);
            if let Some(hook) = self.on_sleep.borrow_mut().as_mut() {
                hook(self.sleeps.get());
            }
        }
    }

    fn boot<'a>(
        root: &Path,
        package: &'a str,
        installer: &'a FakeInstaller,
        probe: &'a FakeProbe,
    ) -> Bootstrap<'a> {
        // Never sleeps unless the lock is held, which the plain tests never arrange.
        let clock: &'static FakeClock = Box::leak(Box::default());
        Bootstrap {
            root: root.to_path_buf(),
            expected: Expected {
                package,
                wire: WIRE,
                deprecated: DEPRECATED,
            },
            installer,
            probe,
            on_wait: &|_| panic!("nothing else holds the lock in a unit test"),
            lock_wait: None,
            clock,
        }
    }

    fn rewrite_stamp(env: &Path, key: &str, value: &str) {
        let text = fs::read_to_string(env.join(STAMP_FILE)).unwrap();
        let prefix = format!("{key}=");
        let replaced = format!("{key}={value}");
        let text = text
            .lines()
            .map(|l| if l.starts_with(&prefix) { &replaced } else { l })
            .collect::<Vec<_>>()
            .join("\n");
        fs::write(env.join(STAMP_FILE), text).unwrap();
    }

    #[test]
    fn a_cold_install_is_built_in_place_vouched_for_and_stamped() {
        let root = scratch("cold");
        let (installer, probe) = (FakeInstaller::default(), FakeProbe::default());
        let env = boot(&root, "1.0.0", &installer, &probe).prepare().unwrap();
        assert_eq!(env, root.join("1.0.0"));
        assert_eq!((installer.calls.get(), probe.calls.get()), (1, 1));
        assert!(!root.join("1.0.0.installing").exists());
        let stamp = Stamp::read(&env).unwrap();
        assert_eq!(stamp.package, "1.0.0");
        assert_eq!(stamp.wire, WIRE);
        assert_eq!(stamp.python, PYTHON_MINOR);
        assert_eq!(
            stamp.record,
            Path::new("beadhive-1.0.0.dist-info").join("RECORD")
        );
        assert_eq!(stamp.hash, record_hash(&stamp.record_path(&env)).unwrap());
    }

    #[test]
    fn a_warm_run_asks_nothing() {
        let root = scratch("warm");
        let (installer, probe) = (FakeInstaller::default(), FakeProbe::default());
        let b = boot(&root, "1.0.0", &installer, &probe);
        b.prepare().unwrap();
        for _ in 0..3 {
            b.prepare().unwrap();
        }
        assert_eq!((installer.calls.get(), probe.calls.get()), (1, 1));
    }

    #[test]
    fn upgrade_installs_beside_and_rollback_is_warm() {
        let root = scratch("updown");
        let (installer, probe) = (FakeInstaller::default(), FakeProbe::default());
        let old = boot(&root, "1.0.0", &installer, &probe);
        let new = boot(&root, "1.1.0", &installer, &probe);
        old.prepare().unwrap();
        new.prepare().unwrap(); // upgrade
        assert_eq!((installer.calls.get(), probe.calls.get()), (2, 2));
        assert!(root.join("1.0.0").join(STAMP_FILE).is_file());
        assert!(root.join("1.1.0").join(STAMP_FILE).is_file());
        assert_eq!(old.prepare().unwrap(), root.join("1.0.0")); // rollback
        assert_eq!(new.prepare().unwrap(), root.join("1.1.0")); // and forward again
        assert_eq!((installer.calls.get(), probe.calls.get()), (2, 2));
    }

    /// Installs 1.0.0, then leaves the state a kill at some point of the NEXT install
    /// would leave, via `crash`; the run after it must rebuild, never refuse, and end
    /// warm.
    fn rebuilt_after(name: &str, crash: impl FnOnce(&Path, &Path)) {
        let root = scratch(name);
        let (installer, probe) = (FakeInstaller::default(), FakeProbe::default());
        let b = boot(&root, "1.0.0", &installer, &probe);
        let env = b.prepare().unwrap();
        crash(&root, &env);
        assert_eq!(b.prepare().unwrap(), env, "{name}");
        assert_eq!(installer.calls.get(), 2, "{name}: rebuilt");
        assert!(!b.marker_path().exists(), "{name}");
        assert!(Stamp::read(&env).is_some(), "{name}");
        b.prepare().unwrap();
        assert_eq!(installer.calls.get(), 2, "{name}: warm afterwards");
    }

    fn mark(root: &Path) {
        fs::write(root.join("1.0.0.installing"), "").unwrap();
    }

    #[test]
    fn a_kill_after_the_marker_before_or_during_the_wipe_rebuilds() {
        // Nothing wiped yet: the old stamp is still there, and must not be trusted.
        rebuilt_after("kill-before-wipe", |root, _| mark(root));
        // Part-way through remove_dir_all: the interpreter gone, the stamp left behind.
        rebuilt_after("kill-mid-wipe", |root, env| {
            mark(root);
            fs::remove_dir_all(crate::home::bin_dir(env)).unwrap();
        });
        // The directory gone entirely.
        rebuilt_after("kill-after-wipe", |root, env| {
            mark(root);
            fs::remove_dir_all(env).unwrap();
        });
    }

    #[test]
    fn a_kill_after_creating_the_directory_rebuilds() {
        rebuilt_after("kill-after-create", |root, env| {
            mark(root);
            fs::remove_dir_all(env).unwrap();
            fs::create_dir_all(env).unwrap();
        });
    }

    #[test]
    fn a_kill_after_uv_before_the_stamp_rebuilds() {
        // Everything installed but not yet vouched for: rebuilt, not refused 73.
        rebuilt_after("kill-before-stamp", |root, env| {
            mark(root);
            fs::remove_file(env.join(STAMP_FILE)).unwrap();
        });
    }

    #[test]
    fn no_marker_no_stamp_and_no_interpreter_is_reinstalled_not_refused() {
        // e.g. a directory left half-deleted by hand, or by the older in-env marker layout.
        rebuilt_after("no-interpreter", |_, env| {
            fs::remove_file(env.join(STAMP_FILE)).unwrap();
            fs::remove_dir_all(crate::home::bin_dir(env)).unwrap();
        });
    }

    #[test]
    fn a_file_where_the_environment_belongs_is_replaced() {
        rebuilt_after("env-is-a-file", |_, env| {
            fs::remove_dir_all(env).unwrap();
            fs::write(env, "not a directory").unwrap();
        });
    }

    #[test]
    fn a_failed_install_is_unavailable_and_retried_next_time() {
        let root = scratch("failed");
        let probe = FakeProbe::default();
        let failing = FakeInstaller {
            fail: true,
            ..FakeInstaller::default()
        };
        let err = boot(&root, "1.0.0", &failing, &probe)
            .prepare()
            .unwrap_err();
        assert_eq!(err.exit_code(), EXIT_PAYLOAD_UNAVAILABLE);
        assert!(root.join("1.0.0.installing").exists());
        let working = FakeInstaller::default();
        boot(&root, "1.0.0", &working, &probe).prepare().unwrap();
        assert_eq!(working.calls.get(), 1);
    }

    #[test]
    fn the_stamp_refusals_and_their_codes() {
        let root = scratch("refusals");
        let (installer, probe) = (FakeInstaller::default(), FakeProbe::default());
        let b = boot(&root, "1.0.0", &installer, &probe);
        let env = b.prepare().unwrap();
        for (key, value, refusal) in [
            ("package", "0.9.0", Refusal::PackageMismatch),
            ("wire", "2.38.0", Refusal::WireMismatch),
            ("wire", "1.4.0", Refusal::DeprecatedWire),
        ] {
            rewrite_stamp(&env, key, value);
            let err = b.prepare().unwrap_err();
            assert_eq!(err.refusal(), Some(refusal), "{key}={value}");
            let text = err.to_string();
            assert!(
                text.contains(value) && text.contains("beadhive 1.0.0"),
                "{text}"
            );
            assert!(text.contains("repair:"), "{text}");
            rewrite_stamp(&env, key, if key == "wire" { WIRE } else { "1.0.0" });
        }
        assert_eq!(
            [
                Refusal::PackageMismatch,
                Refusal::WireMismatch,
                Refusal::DeprecatedWire,
                Refusal::Unverifiable
            ]
            .map(Refusal::exit_code),
            [70, 71, 72, 73]
        );
        // The stamp is only ever read on these paths: no Python started.
        assert_eq!(probe.calls.get(), 1);
    }

    #[test]
    fn without_a_stamp_the_payload_is_asked_and_refused_on_doubt() {
        let root = scratch("unstamped");
        let (installer, probe) = (FakeInstaller::default(), FakeProbe::default());
        let b = boot(&root, "1.0.0", &installer, &probe);
        let env = b.prepare().unwrap();

        // Unreadable stamp, payload fine: re-stamped from the payload's own answer.
        fs::write(env.join(STAMP_FILE), "garbage").unwrap();
        b.prepare().unwrap();
        assert_eq!(probe.calls.get(), 2);
        assert!(Stamp::read(&env).is_some());

        // No stamp and a payload that cannot report: refusal 4.
        fs::remove_file(env.join(STAMP_FILE)).unwrap();
        probe.broken.set(true);
        let err = b.prepare().unwrap_err();
        assert_eq!(err.refusal(), Some(Refusal::Unverifiable));
        assert!(err.to_string().contains("ModuleNotFoundError"));

        // No stamp and a payload that reports another version: refusal 1, by its own word.
        probe.broken.set(false);
        *probe.package.borrow_mut() = Some("0.9.0".into());
        let err = b.prepare().unwrap_err();
        assert_eq!(err.refusal(), Some(Refusal::PackageMismatch));
        assert!(err.to_string().contains("as it reports"));
        assert_eq!(installer.calls.get(), 1, "never reinstalls a complete env");
    }

    #[test]
    fn a_changed_record_is_rehashed_and_a_new_one_reverified() {
        let root = scratch("record");
        let (installer, probe) = (FakeInstaller::default(), FakeProbe::default());
        let b = boot(&root, "1.0.0", &installer, &probe);
        let env = b.prepare().unwrap();
        let record = Stamp::read(&env).unwrap().record_path(&env);

        // Same bytes, new mtime: re-hashed (equal), re-stamped, no Python.
        let later =
            fs::metadata(&record).unwrap().modified().unwrap() + std::time::Duration::from_secs(5);
        File::options()
            .write(true)
            .open(&record)
            .unwrap()
            .set_modified(later)
            .unwrap();
        b.prepare().unwrap();
        assert_eq!(probe.calls.get(), 1);
        assert_eq!(
            Stamp::read(&env).unwrap().state,
            RecordState::of(&record).unwrap()
        );

        // New bytes (an in-place reinstall): the payload is asked again.
        fs::write(&record, "RECORD of something else, longer\n").unwrap();
        b.prepare().unwrap();
        assert_eq!(probe.calls.get(), 2);
        b.prepare().unwrap();
        assert_eq!(probe.calls.get(), 2, "warm again after re-stamping");

        // ...and refused if it is now another version.
        fs::write(&record, "RECORD of 0.9.0, reinstalled in place\n").unwrap();
        *probe.package.borrow_mut() = Some("0.9.0".into());
        assert_eq!(
            b.prepare().unwrap_err().refusal(),
            Some(Refusal::PackageMismatch)
        );
    }

    #[test]
    fn a_checkout_is_asked_every_time_and_held_to_the_same_check() {
        let root = scratch("checkout");
        let (installer, probe) = (FakeInstaller::default(), FakeProbe::default());
        let b = boot(&root, "1.0.0", &installer, &probe);
        let checkout = root.join("1.0.0");
        b.verify_checkout(&checkout).unwrap();
        b.verify_checkout(&checkout).unwrap();
        assert_eq!(probe.calls.get(), 2);
        *probe.wire.borrow_mut() = Some("2.38.0".into());
        let err = b.verify_checkout(&checkout).unwrap_err();
        assert_eq!(err.refusal(), Some(Refusal::WireMismatch));
        assert!(err.to_string().contains("checkout"));
        probe.broken.set(true);
        let err = b.verify_checkout(&checkout).unwrap_err().to_string();
        assert!(
            err.contains("the checkout's payload cannot report its versions"),
            "{err}"
        );
        assert!(!err.contains("version stamp"), "{err}");
        assert_eq!(installer.calls.get(), 0);
    }

    #[test]
    fn the_cold_probe_is_handed_the_lock_and_a_checkout_probe_has_none() {
        let root = scratch("probe-lock");
        let (installer, probe) = (FakeInstaller::default(), FakeProbe::default());
        let b = boot(&root, "1.0.0", &installer, &probe);
        let env = b.prepare().unwrap();
        // The probe itself asserts the lock it got is the held one.
        assert_eq!((probe.calls.get(), probe.with_lock.get()), (1, 1));
        b.verify_checkout(&env).unwrap();
        assert_eq!((probe.calls.get(), probe.with_lock.get()), (2, 1));
    }

    /// Another process's hold on the first-run lock for `package`.
    fn held_elsewhere(root: &Path, package: &str) -> File {
        fs::create_dir_all(root).unwrap();
        let file = OpenOptions::new()
            .create(true)
            .truncate(false)
            .write(true)
            .open(root.join(format!("{package}.lock")))
            .unwrap();
        file.lock().unwrap();
        file
    }

    #[test]
    fn a_lock_wait_past_its_limit_ends_in_69_with_the_lock_named() {
        let root = scratch("lock-limit");
        let _holder = held_elsewhere(&root, "1.0.0");
        let (installer, probe) = (FakeInstaller::default(), FakeProbe::default());
        let clock = FakeClock::default();
        let waits = Cell::new(0);
        let on_wait = |_: &Path| waits.set(waits.get() + 1);
        let mut b = boot(&root, "1.0.0", &installer, &probe);
        b.lock_wait = Some(Duration::from_secs(3));
        b.clock = &clock;
        b.on_wait = &on_wait;
        let err = b.prepare().unwrap_err();
        assert_eq!(err.exit_code(), EXIT_PAYLOAD_UNAVAILABLE);
        let text = err.to_string();
        assert!(text.contains("gave up after 3s"), "{text}");
        assert!(text.contains("1.0.0.lock"), "{text}");
        assert!(text.contains("BH_INSTALL_LOCK_WAIT_SECS"), "{text}");
        assert_eq!(waits.get(), 1, "said so once");
        assert_eq!(clock.sleeps.get(), 15, "3s in 200ms polls, in fake time");
        assert_eq!(
            installer.calls.get(),
            0,
            "nothing installed without the lock"
        );
    }

    #[test]
    fn a_lock_released_inside_the_limit_is_taken_and_the_install_proceeds() {
        let root = scratch("lock-released");
        let holder = RefCell::new(Some(held_elsewhere(&root, "1.0.0")));
        let (installer, probe) = (FakeInstaller::default(), FakeProbe::default());
        let clock = FakeClock::default();
        *clock.on_sleep.borrow_mut() = Some(Box::new(move |n| {
            if n == 4 {
                holder.borrow_mut().take();
            }
        }));
        let mut b = boot(&root, "1.0.0", &installer, &probe);
        b.lock_wait = Some(Duration::from_mins(1));
        b.clock = &clock;
        b.on_wait = &|_| {};
        b.prepare().unwrap();
        assert_eq!(clock.sleeps.get(), 4);
        assert_eq!(installer.calls.get(), 1);
    }

    #[test]
    fn the_python_minor_is_the_repo_pin() {
        let pin = fs::read_to_string(concat!(
            env!("CARGO_MANIFEST_DIR"),
            "/../../.python-version"
        ))
        .unwrap();
        assert_eq!(pin.trim(), PYTHON_MINOR);
    }

    #[test]
    fn repair_hints_quote_the_path() {
        let hint = repair_for(Source::Installed, Path::new("/a b/it's"), "1.0.0");
        if !cfg!(windows) {
            assert!(hint.starts_with(r"rm -rf '/a b/it'\''s'"), "{hint}");
        }
        assert!(hint.contains("beadhive==1.0.0"));
    }
}
