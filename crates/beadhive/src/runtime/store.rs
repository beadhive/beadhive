//! The pointer primitive: the one writer of `switch.json`, `current`, `previous` and the
//! launcher (docs/HOST-RUNTIME.md; Rust ADR A13). The launcher (`bh-luz16s`) and the
//! `bh-host-launch` subcommands both drive it through [`Context`].
//!
//! Every write holds the exclusive `switch.lock` for the whole read-compare-write and
//! only for that: nothing here waits on another process, a daemon or the network while
//! holding it, and the lock's descriptor is close-on-exec. The one subprocess
//! (`rollback`'s config check) runs between two critical sections, and the second one
//! re-reads the record and writes only if its `state` and `nonce` are what the first one
//! decided on (compare-and-set).
//!
//! Write order: **record first, then pointer.** Each replace is a temporary, a flush, a
//! rename and a directory flush ([`super::fsio`]), so a crash leaves the record ahead of
//! the pointers, never behind, and [`plan`] (the reconcile table) brings them level.

use std::collections::BTreeSet;
use std::fmt::Write as _;
use std::path::{Path, PathBuf};
use std::{fs, io};

use serde_json::{json, Map, Value};

use super::check::{classify, has_contract, ConfigCheck, Verdict};
use super::fsio::{self, Exclusive};
use super::record::{
    crash_looping, is_reason, read_history, read_record, reason, Attempt, HistoryRead, RecordRead,
    RuntimeSettings, Seal, StartHistory, State, SwitchRecord, LOAD_INCONCLUSIVE, READY,
};
use super::version::Version;

/// The paths of the contract under one `$BH_HOME`.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Home {
    root: PathBuf,
}

impl Home {
    /// The layout under `root`.
    #[must_use]
    pub fn new(root: impl Into<PathBuf>) -> Self {
        Self { root: root.into() }
    }

    /// `$BH_HOME`.
    #[must_use]
    pub fn root(&self) -> &Path {
        &self.root
    }

    /// `releases/`.
    #[must_use]
    pub fn releases(&self) -> PathBuf {
        self.root.join("releases")
    }

    /// `releases/<v>`.
    #[must_use]
    pub fn release(&self, v: &str) -> PathBuf {
        self.releases().join(v)
    }

    /// `releases/<v>/.bh-release`.
    #[must_use]
    pub fn seal_path(&self, v: &str) -> PathBuf {
        self.release(v).join(".bh-release")
    }

    /// `releases/<v>/.inuse`.
    #[must_use]
    pub fn inuse(&self, v: &str) -> PathBuf {
        self.release(v).join(".inuse")
    }

    /// `releases/<v>/bin/bh`.
    #[must_use]
    pub fn release_bh(&self, v: &str) -> PathBuf {
        crate::home::executable(&self.release(v), "bh")
    }

    /// `releases/<v>.installing`.
    #[must_use]
    pub fn installing(&self, v: &str) -> PathBuf {
        self.releases().join(format!("{v}.installing"))
    }

    /// `current`.
    #[must_use]
    pub fn current(&self) -> PathBuf {
        self.root.join("current")
    }

    /// `previous`.
    #[must_use]
    pub fn previous(&self) -> PathBuf {
        self.root.join("previous")
    }

    /// `switch.json`.
    #[must_use]
    pub fn switch_json(&self) -> PathBuf {
        self.root.join("switch.json")
    }

    /// `switch.lock`.
    #[must_use]
    pub fn switch_lock(&self) -> PathBuf {
        self.root.join("switch.lock")
    }

    /// `runtime.json`.
    #[must_use]
    pub fn runtime_json(&self) -> PathBuf {
        self.root.join("runtime.json")
    }

    /// `start-history.json`, the launcher's start history (written only by its start
    /// mode).
    #[must_use]
    pub fn start_history(&self) -> PathBuf {
        self.root.join("start-history.json")
    }

    /// `launcher/`.
    #[must_use]
    pub fn launcher_dir(&self) -> PathBuf {
        self.root.join("launcher")
    }

    /// `launcher/bh-host-launch`.
    #[must_use]
    pub fn launcher(&self) -> PathBuf {
        self.launcher_dir().join(crate::LAUNCHER_NAME)
    }

    /// `launcher/bh-host-launch.previous`.
    #[must_use]
    pub fn launcher_previous(&self) -> PathBuf {
        self.launcher_dir()
            .join(format!("{}.previous", crate::LAUNCHER_NAME))
    }

    /// `launcher/promoted`.
    #[must_use]
    pub fn promoted(&self) -> PathBuf {
        self.launcher_dir().join("promoted")
    }

    fn tmp(&self, name: &str) -> PathBuf {
        self.root.join(name)
    }
}

/// What a pointer symlink names.
#[derive(Clone, Debug, PartialEq, Eq)]
pub enum Pointer {
    /// There is no such link.
    Absent,
    /// Exactly `releases/<v>`, with `<v>` a release version.
    Release(String),
    /// Anything else (an absolute or foreign link, or not a link at all).
    Other(String),
}

impl Pointer {
    /// The release it names, if it names one.
    #[must_use]
    pub fn release(&self) -> Option<&str> {
        match self {
            Self::Release(v) => Some(v),
            _ => None,
        }
    }

    fn describe(&self) -> String {
        match self {
            Self::Absent => "absent".to_string(),
            Self::Release(v) => format!("releases/{v}"),
            Self::Other(text) => text.clone(),
        }
    }

    fn to_json(&self) -> Value {
        match self {
            Self::Absent => Value::Null,
            Self::Release(v) => json!({"release": v}),
            Self::Other(text) => json!({"other": text}),
        }
    }
}

/// Reads the pointer at `path`.
///
/// # Errors
///
/// The link exists but cannot be read.
pub fn read_pointer(path: &Path) -> io::Result<Pointer> {
    let meta = match fs::symlink_metadata(path) {
        Ok(meta) => meta,
        Err(e) if e.kind() == io::ErrorKind::NotFound => return Ok(Pointer::Absent),
        Err(e) => return Err(fsio::at(path, &e)),
    };
    if !meta.file_type().is_symlink() {
        return Ok(Pointer::Other("not a symlink".to_string()));
    }
    let text = fs::read_link(path).map_err(fsio::on(path))?;
    let release = text
        .to_str()
        .and_then(|t| t.strip_prefix("releases/"))
        .filter(|v| Version::parse(v).is_some())
        .map(str::to_string);
    Ok(release.map_or_else(
        || Pointer::Other(text.display().to_string()),
        Pointer::Release,
    ))
}

/// One row of the reconcile table (docs/HOST-RUNTIME.md, "Reconcile").
#[derive(Clone, Debug, PartialEq, Eq)]
pub enum Row {
    /// No `switch.json`: nothing in flight.
    NoRecord,
    /// `switch.json` is unreadable: fail closed, repair nothing.
    Unreadable(String),
    /// `pending` or `held` with `current` = `to`: a switch in progress.
    InProgress,
    /// `rolled-back` with `current` = `from`, or `confirmed` with `previous` = `from`.
    Settled,
    /// `rolled-back`, `current` = `to`: `current` := `from`.
    SetCurrent,
    /// `confirmed`, `previous` is not `from`: `previous` := `from`.
    SetPrevious,
    /// `pending` or `held`, no attempt, `current` = `from`: record `rolled-back`,
    /// `aborted`.
    Aborted,
    /// `pending` or `held`, an attempt opened, `current` = `from`: record `rolled-back`,
    /// `unrecorded-rollback`.
    UnrecordedRollback,
    /// `current` is neither `from` nor `to`: report, do not repair.
    Inconsistent(String),
}

impl Row {
    /// The row's name in `status --json`.
    #[must_use]
    pub const fn name(&self) -> &'static str {
        match self {
            Self::NoRecord => "no-record",
            Self::Unreadable(_) => "unreadable",
            Self::InProgress => "in-progress",
            Self::Settled => "settled",
            Self::SetCurrent => "set-current",
            Self::SetPrevious => "set-previous",
            Self::Aborted => "aborted",
            Self::UnrecordedRollback => "unrecorded-rollback",
            Self::Inconsistent(_) => "inconsistent",
        }
    }

    /// True when `reconcile` would write something.
    #[must_use]
    pub const fn needs_repair(&self) -> bool {
        matches!(
            self,
            Self::SetCurrent | Self::SetPrevious | Self::Aborted | Self::UnrecordedRollback
        )
    }
}

/// The reconcile table: which row the record and pointers are in.
#[must_use]
pub fn plan(record: &RecordRead, current: &Pointer, previous: &Pointer) -> Row {
    let rec = match record {
        RecordRead::Absent => return Row::NoRecord,
        RecordRead::Unreadable(why) => return Row::Unreadable(why.clone()),
        RecordRead::Record(rec) => rec,
    };
    let cur = current.release();
    let on_from = cur == Some(rec.from.as_str());
    let on_to = cur == Some(rec.to.as_str());
    if !on_from && !on_to {
        return Row::Inconsistent(format!(
            "`current` is {}, neither `from` ({}) nor `to` ({}); someone moved it by hand",
            current.describe(),
            rec.from,
            rec.to
        ));
    }
    match rec.state {
        State::RolledBack if on_from => Row::Settled,
        State::RolledBack => Row::SetCurrent,
        State::Confirmed if previous.release() == Some(rec.from.as_str()) => Row::Settled,
        State::Confirmed => Row::SetPrevious,
        State::Pending | State::Held if on_to => Row::InProgress,
        // `current` = `from` with no attempt opened: the switch never ran (a `held` record
        // included, by operator decision 2026-12-05).
        State::Pending | State::Held if rec.attempt.n == 0 => Row::Aborted,
        State::Pending | State::Held => Row::UnrecordedRollback,
    }
}

/// Whether a release directory is sealed.
#[derive(Clone, Debug, PartialEq, Eq)]
pub enum Sealing {
    /// Sealed, with its seal.
    Sealed(Seal),
    /// Not sealed; never pointed at, switched to or pruned.
    Unsealed(String),
}

/// A point in a write sequence a test can stop at, as if the process died there.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Step {
    /// The launcher was installed from the writer's own binary.
    LauncherInstalled,
    /// `switch.json` was replaced.
    RecordWritten,
    /// `current` was replaced.
    CurrentMoved,
    /// `previous` was replaced.
    PreviousMoved,
    /// A release's `bin/bh` was promoted into `launcher/`.
    LauncherPromoted,
    /// `launcher/promoted` was written.
    MarkerWritten,
    /// A pruned release's seal was removed.
    SealRemoved,
    /// During promotion: the installed launcher was hard-linked to `.previous`, and is
    /// still in place.
    PreviousLinked,
}

/// Crash injection for tests: an error returned here stops the operation right after
/// `step`, with everything before it on disk, as a crash would.
pub trait Faults {
    /// Called after each step.
    ///
    /// # Errors
    ///
    /// The simulated crash.
    fn after(&self, step: Step) -> io::Result<()>;

    /// Called before promotion hard-links the installed launcher to `.previous`: an error
    /// here stands in for a filesystem without hard links, which promotion survives by
    /// copying instead.
    ///
    /// # Errors
    ///
    /// The simulated `link(2)` failure.
    fn before_hard_link(&self) -> io::Result<()> {
        Ok(())
    }
}

/// No faults: production.
#[derive(Debug, Clone, Copy)]
pub struct NoFaults;

impl Faults for NoFaults {
    fn after(&self, _: Step) -> io::Result<()> {
        Ok(())
    }
}

/// The wall clock, for `started_at` and `held_since` (whole seconds since the epoch).
pub trait WallClock {
    /// Seconds since 1970-01-01T00:00:00Z.
    fn now_unix(&self) -> u64;
}

/// The system's wall clock.
#[derive(Debug, Clone, Copy)]
pub struct SystemWallClock;

impl WallClock for SystemWallClock {
    fn now_unix(&self) -> u64 {
        std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .map_or(0, |d| d.as_secs())
    }
}

/// Source of the 128-bit nonce.
pub trait Entropy {
    /// 16 random bytes.
    ///
    /// # Errors
    ///
    /// No randomness is available.
    fn bytes16(&self) -> io::Result<[u8; 16]>;
}

/// The kernel's randomness (`/dev/urandom`).
#[derive(Debug, Clone, Copy)]
pub struct OsEntropy;

impl Entropy for OsEntropy {
    fn bytes16(&self) -> io::Result<[u8; 16]> {
        use std::io::Read;
        let mut buf = [0_u8; 16];
        fs::File::open("/dev/urandom")?.read_exact(&mut buf)?;
        Ok(buf)
    }
}

/// `secs` since the epoch as `YYYY-MM-DDTHH:MM:SSZ`.
#[must_use]
pub fn timestamp(secs: u64) -> String {
    let days = secs / 86_400;
    let rem = secs % 86_400;
    let (hour, minute, second) = (rem / 3600, rem % 3600 / 60, rem % 60);
    // Howard Hinnant's civil_from_days, for days since 1970-01-01 (non-negative here).
    let shifted = days + 719_468;
    let era = shifted / 146_097;
    let doe = shifted - era * 146_097;
    let yoe = (doe - doe / 1460 + doe / 36_524 - doe / 146_096) / 365;
    let doy = doe - (365 * yoe + yoe / 4 - yoe / 100);
    let mp = (5 * doy + 2) / 153;
    let day = doy - (153 * mp + 2) / 5 + 1;
    let month = if mp < 10 { mp + 3 } else { mp - 9 };
    let year = yoe + era * 400 + u64::from(month <= 2);
    format!("{year:04}-{month:02}-{day:02}T{hour:02}:{minute:02}:{second:02}Z")
}

/// `YYYY-MM-DDTHH:MM:SSZ` as seconds since the epoch: the inverse of [`timestamp`].
/// `None` for text that is not such a timestamp, or names a time before the epoch.
#[must_use]
pub fn parse_timestamp(text: &str) -> Option<u64> {
    if !super::record::is_timestamp(text) {
        return None;
    }
    let field = |range: std::ops::Range<usize>| text.get(range)?.parse::<u64>().ok();
    let (year, month, day) = (field(0..4)?, field(5..7)?, field(8..10)?);
    let (hour, minute, second) = (field(11..13)?, field(14..16)?, field(17..19)?);
    if !(1..=12).contains(&month) || !(1..=31).contains(&day) || hour > 23 || minute > 59 {
        return None;
    }
    if second > 59 || year < 1970 {
        return None;
    }
    // Howard Hinnant's days_from_civil, the inverse of the civil_from_days above.
    let y = if month <= 2 { year - 1 } else { year };
    let era = y / 400;
    let yoe = y - era * 400;
    let mp = if month > 2 { month - 3 } else { month + 9 };
    let doy = (153 * mp + 2) / 5 + day - 1;
    let doe = yoe * 365 + yoe / 4 - yoe / 100 + doy;
    let days = (era * 146_097 + doe).checked_sub(719_468)?;
    Some(days * 86_400 + hour * 3600 + minute * 60 + second)
}

/// Why an operation did not do what it was asked.
#[derive(Clone, Debug, PartialEq, Eq)]
pub enum Error {
    /// A precondition does not hold; nothing was written.
    Refused(String),
    /// The record changed since the caller decided (compare-and-set); nothing was
    /// written.
    Conflict(String),
    /// This host holds a frame grant; the operation belongs to the rollout flow.
    Frame(String),
    /// The rollback-target check refused: the switch is (now) `held`, `rollback-refused`.
    RollbackRefused(String),
    /// A file operation failed.
    Io(String),
}

impl From<io::Error> for Error {
    fn from(e: io::Error) -> Self {
        Self::Io(e.to_string())
    }
}

impl std::fmt::Display for Error {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        match self {
            Self::Refused(m)
            | Self::Conflict(m)
            | Self::Frame(m)
            | Self::RollbackRefused(m)
            | Self::Io(m) => f.write_str(m),
        }
    }
}

/// What a caller decided on, for compare-and-set. Empty expects nothing beyond what the
/// operation reads under the lock.
#[derive(Clone, Debug, Default, PartialEq, Eq)]
pub struct Expect {
    /// The record's `nonce` the caller read.
    pub nonce: Option<String>,
    /// The record's `state` the caller read.
    pub state: Option<State>,
}

impl Expect {
    fn check(&self, record: &RecordRead) -> Result<(), Error> {
        if self.nonce.is_none() && self.state.is_none() {
            return Ok(());
        }
        let RecordRead::Record(rec) = record else {
            return Err(Error::Conflict(
                "the switch record is not the one the caller read (it is absent or unreadable)"
                    .to_string(),
            ));
        };
        if self.nonce.as_ref().is_some_and(|n| *n != rec.nonce) {
            return Err(Error::Conflict(format!(
                "the switch record's nonce is {}, not the one the caller read",
                rec.nonce
            )));
        }
        if self.state.is_some_and(|s| s != rec.state) {
            return Err(Error::Conflict(format!(
                "the switch record is `{}`, not the state the caller read",
                rec.state
            )));
        }
        Ok(())
    }
}

/// What an operation did, for the caller to print.
#[derive(Clone, Debug, PartialEq)]
pub struct Outcome {
    /// What was done, one kebab-case word (`switched`, `first-pointer`, `none`, ...).
    pub action: String,
    /// One line for an operator.
    pub message: String,
    /// Further lines: warnings and skipped steps.
    pub notes: Vec<String>,
    /// Machine-readable details.
    pub details: Map<String, Value>,
}

impl Outcome {
    fn new(action: &str, message: impl Into<String>) -> Self {
        Self {
            action: action.to_string(),
            message: message.into(),
            notes: Vec::new(),
            details: Map::new(),
        }
    }

    /// The outcome as JSON.
    #[must_use]
    pub fn to_json(&self) -> Value {
        let mut obj = self.details.clone();
        obj.insert("ok".into(), Value::Bool(true));
        obj.insert("action".into(), Value::from(self.action.clone()));
        obj.insert("message".into(), Value::from(self.message.clone()));
        obj.insert("notes".into(), Value::from(self.notes.clone()));
        Value::Object(obj)
    }
}

/// The recovery for an unreadable record (docs/HOST-RUNTIME.md, "Unreadable record").
pub const UNREADABLE_RECOVERY: &str = "check which release `current` names, then move switch.json aside (for example to switch.json.bad) to mean \"no switch\", or run `$BH_HOME/launcher/bh-host-launch reconcile` once `launcher-restore` has put a launcher there that understands the format";

/// A rollback's result and, when `from`'s check ran, its verdict.
#[derive(Debug)]
pub struct RollbackRun {
    /// The check's verdict; `None` when the rollback stopped before the check ran.
    pub verdict: Option<Verdict>,
    /// What the rollback did.
    pub result: Result<Outcome, Error>,
}

/// What one read of the state found (no lock: a reader's view).
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Snapshot {
    /// `switch.json`.
    pub record: RecordRead,
    /// `current`.
    pub current: Pointer,
    /// `previous`.
    pub previous: Pointer,
}

/// Everything one operation needs: the home, whether this host is a frame, whether the
/// caller declared a rollout, the binary a bootstrap installs, and the injectable clock,
/// entropy and faults.
pub struct Context<'a> {
    /// The layout.
    pub home: Home,
    /// True on a host with a frame grant ([`super::frame`]).
    pub frame: bool,
    /// The caller declared itself a rollout (`--rollout` on `switch` and `rollback`). On
    /// a frame it lets `switch` and `rollback` through; elsewhere it changes nothing.
    /// It is a declared caller, not an authority: it stops accidental hand switches
    /// and secures nothing. A frame's first pointer needs a verified seal with or
    /// without it. The launcher's start mode never sets it, so its crash-loop
    /// rollback still refuses on a frame.
    pub rollout: bool,
    /// The running binary, which the launcher bootstrap installs.
    pub own_exe: Option<PathBuf>,
    /// The wall clock.
    pub clock: &'a dyn WallClock,
    /// The nonce source.
    pub entropy: &'a dyn Entropy,
    /// Crash injection.
    pub faults: &'a dyn Faults,
}

impl std::fmt::Debug for Context<'_> {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("Context")
            .field("home", &self.home)
            .field("frame", &self.frame)
            .field("rollout", &self.rollout)
            .field("own_exe", &self.own_exe)
            .finish_non_exhaustive()
    }
}

const FRAME_REFUSAL: &str = "this host holds a frame grant (host.frame_id is set): a frame's release pointer moves only in a declared rollout (`bh-host-launch switch <v> --rollout` or `bh-host-launch rollback --rollout`, run by the operator with the host parked), not by hand";

impl Context<'_> {
    /// Takes `switch.lock` (exclusive, blocking, close-on-exec).
    ///
    /// # Errors
    ///
    /// `$BH_HOME` is missing or the lock cannot be taken.
    pub fn lock(&self) -> Result<Exclusive, Error> {
        if !self.home.root().is_dir() {
            return Err(Error::Refused(format!(
                "{} is not a directory (set BH_HOME)",
                self.home.root().display()
            )));
        }
        Ok(Exclusive::acquire(&self.home.switch_lock())?)
    }

    /// Reads the pointers, then the record.
    ///
    /// Fail closed, the same answer the Python reader gives: a `switch.json` that exists
    /// but cannot be opened (a directory, no permission) is
    /// [`RecordRead::Unreadable`], and so is the record when a pointer exists but
    /// cannot be read (both pointers then read as absent). Every writer refuses an
    /// unreadable record, so nothing is written over it.
    ///
    /// # Errors
    ///
    /// None today; the `Result` is kept for the callers' `?`.
    pub fn snapshot(&self) -> Result<Snapshot, Error> {
        let pointers = read_pointer(&self.home.current())
            .and_then(|current| Ok((current, read_pointer(&self.home.previous())?)));
        let (current, previous) = match pointers {
            Ok(pointers) => pointers,
            Err(e) => {
                return Ok(Snapshot {
                    record: RecordRead::Unreadable(format!("a pointer cannot be read: {e}")),
                    current: Pointer::Absent,
                    previous: Pointer::Absent,
                })
            }
        };
        let record = match fsio::read_optional(&self.home.switch_json()) {
            Ok(text) => read_record(text.as_deref()),
            Err(e) => RecordRead::Unreadable(format!("cannot be read: {e}")),
        };
        Ok(Snapshot {
            record,
            current,
            previous,
        })
    }

    /// The runtime settings.
    #[must_use]
    pub fn settings(&self) -> RuntimeSettings {
        let text = fsio::read_optional(&self.home.runtime_json());
        match text {
            Ok(text) => RuntimeSettings::parse(text.as_deref()),
            Err(e) => {
                let mut s = RuntimeSettings::default();
                s.warnings.push(format!(
                    "runtime.json cannot be read ({e}); every setting is its default"
                ));
                s
            }
        }
    }

    /// Reads the launcher's start history. An unopenable file is unreadable, which reads
    /// as empty: it never blocks anything.
    #[must_use]
    pub fn start_history(&self) -> HistoryRead {
        match fsio::read_optional(&self.home.start_history()) {
            Ok(text) => read_history(text.as_deref()),
            Err(e) => HistoryRead::Unreadable(format!("cannot be read: {e}")),
        }
    }

    /// Replaces the start history (a temporary in `$BH_HOME`, flushed, renamed over it,
    /// the directory flushed) under `switch.lock`, held for this write only, so two
    /// launchers never share the temporary. Only the launcher's start mode calls this.
    ///
    /// # Errors
    ///
    /// The lock cannot be taken, or a step failed; the file is then unchanged or wholly
    /// replaced.
    pub(crate) fn write_start_history(&self, history: &StartHistory) -> io::Result<()> {
        let _lock = self.lock().map_err(|e| io::Error::other(e.to_string()))?;
        fsio::replace_file(
            &self.home.tmp("start-history.json.new"),
            &self.home.start_history(),
            history.to_json().as_bytes(),
            0o644,
        )
    }

    /// Whether release `v` is sealed.
    #[must_use]
    pub fn sealing(&self, v: &str) -> Sealing {
        if Version::parse(v).is_none() {
            return Sealing::Unsealed(format!("{v:?} is not a release version"));
        }
        // A symlinked `releases/<v>` is never trusted: its seal would vouch for another tree.
        match fs::symlink_metadata(self.home.release(v)) {
            Ok(meta) if meta.file_type().is_dir() => {}
            Ok(_) => {
                return Sealing::Unsealed("releases/<v> is not a real directory".to_string());
            }
            Err(e) => return Sealing::Unsealed(format!("no release directory ({e})")),
        }
        match fsio::read_optional(&self.home.seal_path(v)) {
            Ok(None) => Sealing::Unsealed("no seal (.bh-release)".to_string()),
            Err(e) => Sealing::Unsealed(format!("the seal cannot be read: {e}")),
            Ok(Some(text)) => match Seal::parse(&text, v) {
                Ok(seal) => Sealing::Sealed(seal),
                Err(why) => Sealing::Unsealed(format!("the seal {why}")),
            },
        }
    }

    fn require_sealed(&self, v: &str, role: &str) -> Result<Seal, Error> {
        match self.sealing(v) {
            Sealing::Sealed(seal) => Ok(seal),
            Sealing::Unsealed(why) => Err(Error::Refused(format!(
                "{role} release {v} is not sealed ({why}); an unsealed release is never pointed at"
            ))),
        }
    }

    fn nonce(&self) -> Result<String, Error> {
        let bytes = self.entropy.bytes16()?;
        Ok(bytes.iter().fold(String::with_capacity(32), |mut hex, b| {
            let _ = write!(hex, "{b:02x}");
            hex
        }))
    }

    fn now(&self) -> String {
        timestamp(self.clock.now_unix())
    }

    fn write_record(&self, rec: &SwitchRecord) -> Result<(), Error> {
        rec.check_pairings()
            .map_err(|why| Error::Io(format!("refusing to write an invalid record: {why}")))?;
        fsio::replace_file(
            &self.home.tmp("switch.json.new"),
            &self.home.switch_json(),
            rec.to_json().as_bytes(),
            0o644,
        )?;
        self.faults.after(Step::RecordWritten)?;
        Ok(())
    }

    fn point(&self, which: &str, v: &str) -> Result<(), Error> {
        self.require_sealed(v, which)?;
        let (tmp, target, step) = if which == "current" {
            (
                self.home.tmp("current.new"),
                self.home.current(),
                Step::CurrentMoved,
            )
        } else {
            (
                self.home.tmp("previous.new"),
                self.home.previous(),
                Step::PreviousMoved,
            )
        };
        fsio::replace_link(&tmp, &target, &Path::new("releases").join(v))?;
        self.faults.after(step)?;
        Ok(())
    }

    /// The no-launcher bootstrap (docs/HOST-RUNTIME.md): under the lock, before the
    /// record is touched, install `launcher/bh-host-launch` from `source` (the
    /// writer's own binary unless given) when it is absent. No `.previous`, no
    /// `promoted` marker, non-frame hosts only, and exempt from the seal's launcher
    /// rule.
    fn bootstrap_launcher(&self, source: Option<&Path>, out: &mut Outcome) -> Result<(), Error> {
        let launcher = self.home.launcher();
        if self.frame || fs::symlink_metadata(&launcher).is_ok() {
            return Ok(());
        }
        let Some(source) = source.or(self.own_exe.as_deref()) else {
            out.notes.push(
                "launcher bootstrap skipped: this binary cannot name its own executable".into(),
            );
            return Ok(());
        };
        self.launcher_dir()?;
        let tmp = self
            .home
            .launcher_dir()
            .join(format!("{}.new", crate::LAUNCHER_NAME));
        fsio::copy_executable(source, &tmp)?;
        fsio::rename(&tmp, &launcher)?;
        fsio::sync_dir(&self.home.launcher_dir())?;
        self.faults.after(Step::LauncherInstalled)?;
        out.notes.push(format!(
            "installed the launcher {} from {}",
            launcher.display(),
            source.display()
        ));
        out.details
            .insert("launcher_installed".into(), Value::from(true));
        Ok(())
    }

    /// The launcher promotion of `confirm` and the `confirmed` row: steps 3 and 4.
    fn promote(&self, nonce: &str, current: &Pointer, out: &mut Outcome) -> Result<(), Error> {
        let skip = |out: &mut Outcome, why: String| {
            out.notes.push(format!("launcher promotion skipped: {why}"));
            out.details.insert("promoted".into(), Value::from(false));
        };
        let marker = fsio::read_optional(&self.home.promoted())?;
        if marker.as_deref() == Some(nonce) {
            return Ok(());
        }
        let Some(v) = current.release() else {
            skip(out, "`current` names no release".into());
            return Ok(());
        };
        let seal = match self.sealing(v) {
            Sealing::Sealed(seal) => seal,
            Sealing::Unsealed(why) => {
                skip(out, format!("`current` ({v}) is not sealed: {why}"));
                return Ok(());
            }
        };
        if !seal.admits_launcher(self.frame) {
            skip(
                out,
                format!(
                    "the seal of {v} does not pass the launcher rule (artifact_verified is false{})",
                    if self.frame {
                        " on a frame"
                    } else {
                        " and allow_unverified_launcher is not set"
                    }
                ),
            );
            return Ok(());
        }
        let source = self.home.release_bh(v);
        let launcher = self.home.launcher();
        let equal = fs::symlink_metadata(&launcher).is_ok()
            && fsio::same_bytes(&launcher, &source).unwrap_or(false);
        if equal {
            out.notes.push(
                "the launcher already equals current/bin/bh; only the marker is written".into(),
            );
        } else {
            self.launcher_dir()?;
            let tmp = self
                .home
                .launcher_dir()
                .join(format!("{}.new", crate::LAUNCHER_NAME));
            fsio::copy_executable(&source, &tmp)?;
            if fs::symlink_metadata(&launcher).is_ok() {
                // Keep a launcher in place throughout: hard-link the installed one to
                // `.previous` (through a temporary and a rename), then rename the new file
                // over it.
                let previous_tmp = self
                    .home
                    .launcher_dir()
                    .join(format!("{}.previous.new", crate::LAUNCHER_NAME));
                fsio::remove_if_present(&previous_tmp)?;
                if let Err(link_err) = self
                    .faults
                    .before_hard_link()
                    .and_then(|()| fs::hard_link(&launcher, &previous_tmp))
                {
                    // A filesystem without hard links: copy instead, as crash-safe (a
                    // fresh temporary, flushed, then renamed). The installed launcher
                    // stays in place throughout either way.
                    fsio::remove_if_present(&previous_tmp)?;
                    fsio::copy_executable(&launcher, &previous_tmp)?;
                    out.notes.push(format!(
                        "{} could not be hard-linked ({}); copied instead",
                        launcher.display(),
                        fsio::at(&previous_tmp, &link_err)
                    ));
                }
                fsio::rename(&previous_tmp, &self.home.launcher_previous())?;
                fsio::sync_dir(&self.home.launcher_dir())?;
                self.faults.after(Step::PreviousLinked)?;
            }
            fsio::rename(&tmp, &launcher)?;
            fsio::sync_dir(&self.home.launcher_dir())?;
            self.faults.after(Step::LauncherPromoted)?;
        }
        fsio::replace_file(
            &self.home.launcher_dir().join("promoted.new"),
            &self.home.promoted(),
            nonce.as_bytes(),
            0o644,
        )?;
        self.faults.after(Step::MarkerWritten)?;
        out.details.insert("promoted".into(), Value::from(true));
        Ok(())
    }

    /// `launcher/`, created when absent; refused unless it is a real directory (a symlink
    /// would carry every launcher write out of `$BH_HOME`).
    fn launcher_dir(&self) -> Result<(), Error> {
        let dir = self.home.launcher_dir();
        match fs::symlink_metadata(&dir) {
            Ok(meta) if meta.file_type().is_dir() => Ok(()),
            Ok(_) => Err(Error::Refused(format!(
                "{} is not a real directory; refusing to write the launcher through it",
                dir.display()
            ))),
            Err(e) if e.kind() == io::ErrorKind::NotFound => {
                Ok(fs::create_dir(&dir).map_err(fsio::on(&dir))?)
            }
            Err(e) => Err(fsio::at(&dir, &e).into()),
        }
    }

    /// Replaces `switch.json` with `rec` (record first, then pointer) for a caller that
    /// holds `switch.lock` and has compared the record it read under it (the launcher's
    /// attempt and failure counts).
    ///
    /// # Errors
    ///
    /// The write failed ([`Error::Io`]): the unwritable-state path.
    pub(crate) fn write_record_locked(
        &self,
        _lock: &Exclusive,
        rec: &SwitchRecord,
    ) -> Result<(), Error> {
        self.write_record(rec)
    }

    /// The unwritable-state flip (docs/HOST-RUNTIME.md, "Unwritable state"): `current` :=
    /// `from` with no record written, because the record cannot be written. Only for a
    /// caller holding `switch.lock`; refuses an unsealed `from`.
    ///
    /// # Errors
    ///
    /// `from` is not sealed, or the pointer cannot be replaced either.
    pub(crate) fn flip_unrecorded(&self, _lock: &Exclusive, from: &str) -> Result<(), Error> {
        self.point("current", from)
    }

    fn unreadable(why: &str) -> Error {
        Error::Refused(format!(
            "switch.json is unreadable ({why}); it fails closed and nothing repairs it automatically. Recovery: {UNREADABLE_RECOVERY}"
        ))
    }

    /// Whether a frame may `switch` to `to` from `snap` (read under the lock); always
    /// `Ok` off a frame. The first pointer (no `current`, no record) is admitted only
    /// when `to`'s seal says `artifact_verified: true`, with or without `--rollout`,
    /// so a first pointer never comes from an unverified seal. Every other row needs
    /// the declared rollout caller.
    fn frame_admits_switch(&self, to: &str, snap: &Snapshot) -> Result<(), Error> {
        if !self.frame {
            return Ok(());
        }
        if matches!(
            (&snap.current, &snap.record),
            (Pointer::Absent, RecordRead::Absent)
        ) {
            let why = match self.sealing(to) {
                Sealing::Sealed(seal) if seal.admits_launcher(true) => return Ok(()),
                Sealing::Sealed(_) => "its seal says artifact_verified: false".to_string(),
                Sealing::Unsealed(why) => format!("it is not sealed ({why})"),
            };
            return Err(Error::Frame(format!(
                "{FRAME_REFUSAL}. Its first pointer needs a release sealed artifact_verified: true, with or without --rollout, and releases/{to} does not qualify: {why}"
            )));
        }
        if self.rollout {
            return Ok(());
        }
        Err(Error::Frame(FRAME_REFUSAL.to_string()))
    }

    /// `switch <to>`: record `pending`, then point `current` at `to`. With no `current`
    /// and no record, the first pointer: `current` only, no record. On a frame the first
    /// pointer needs `to` sealed `artifact_verified: true` (with or without
    /// [`Context::rollout`]), every other row needs [`Context::rollout`], and the
    /// launcher bootstrap never runs.
    ///
    /// # Errors
    ///
    /// See [`Error`].
    pub fn switch(&self, to: &str, expect: &Expect) -> Result<Outcome, Error> {
        if Version::parse(to).is_none() {
            return Err(Error::Refused(format!("{to:?} is not a release version")));
        }
        let _lock = self.lock()?;
        let snap = self.snapshot()?;
        self.frame_admits_switch(to, &snap)?;
        expect.check(&snap.record)?;
        match &snap.record {
            RecordRead::Unreadable(why) => return Err(Self::unreadable(why)),
            RecordRead::Record(rec) if rec.state.unconfirmed() => {
                return Err(Error::Refused(format!(
                    "a switch from {} to {} is `{}`; confirm or roll it back first",
                    rec.from, rec.to, rec.state
                )));
            }
            _ => {}
        }
        self.require_sealed(to, "target")?;
        let from = match (&snap.current, &snap.record) {
            (Pointer::Absent, RecordRead::Absent) => {
                let mut out = Outcome::new(
                    "first-pointer",
                    format!(
                        "current -> releases/{to} (first pointer: no record, not rollback-able)"
                    ),
                );
                self.bootstrap_launcher(Some(&self.home.release_bh(to)), &mut out)?;
                self.point("current", to)?;
                out.details.insert("to".into(), Value::from(to));
                return Ok(out);
            }
            (Pointer::Release(v), _) => v.clone(),
            (other, RecordRead::Record(_)) => {
                return Err(Error::Refused(format!(
                    "a switch record exists but `current` is {}: the \"neither from nor to\" row, which is reported, not repaired",
                    other.describe()
                )));
            }
            (other, _) => {
                return Err(Error::Refused(format!(
                    "`current` is {}, not a releases/<v> link; fix it by hand first",
                    other.describe()
                )));
            }
        };
        let row = plan(&snap.record, &snap.current, &snap.previous);
        match &row {
            Row::Inconsistent(why) => return Err(Error::Refused(why.clone())),
            r if r.needs_repair() => {
                return Err(Error::Refused(format!(
                    "the record and pointers disagree (row `{}`); run `bh-host-launch reconcile` first",
                    r.name()
                )));
            }
            _ => {}
        }
        if from == to {
            let mut out = Outcome::new("none", format!("current is already releases/{to}"));
            out.details.insert("to".into(), Value::from(to));
            return Ok(out);
        }
        let mut out = Outcome::new("switched", format!("switch {from} -> {to} is pending"));
        self.bootstrap_launcher(None, &mut out)?;
        let rec = SwitchRecord {
            nonce: self.nonce()?,
            from: from.clone(),
            to: to.to_string(),
            started_at: self.now(),
            gate_s: self.settings().gate_s,
            attempt: Attempt { n: 0, ready: None },
            failures: 0,
            state: State::Pending,
            reason: None,
            held_since: None,
            unknown: Map::new(),
        };
        self.write_record(&rec)?;
        self.point("current", to)?;
        out.details.insert(
            "record".into(),
            serde_json::from_str(&rec.to_json()).unwrap_or(Value::Null),
        );
        Ok(out)
    }

    /// The unconfirmed record a rollback, confirm or hold acts on, with `current` = `to`.
    fn unconfirmed_on_to(snap: &Snapshot, verb: &str) -> Result<SwitchRecord, Error> {
        let rec = match &snap.record {
            RecordRead::Absent => {
                return Err(Error::Refused(format!(
                    "no switch is in flight; nothing to {verb}"
                )));
            }
            RecordRead::Unreadable(why) => return Err(Self::unreadable(why)),
            RecordRead::Record(rec) => rec.clone(),
        };
        if !rec.state.unconfirmed() {
            return Err(Error::Refused(format!(
                "the last switch ({} -> {}) is `{}`; only a `pending` or `held` switch can {verb}",
                rec.from, rec.to, rec.state
            )));
        }
        match plan(&snap.record, &snap.current, &snap.previous) {
            Row::InProgress => Ok(rec),
            Row::Inconsistent(why) => Err(Error::Refused(why)),
            row => Err(Error::Refused(format!(
                "`current` is already `from` ({}) under a `{}` record (row `{}`); run `bh-host-launch reconcile`",
                rec.from,
                rec.state,
                row.name()
            ))),
        }
    }

    /// `rollback`: run `from`'s config check with the lock released, then, if the record
    /// is still what was decided on, record `rolled-back` and point `current` at `from`,
    /// or leave the switch `held`, `rollback-refused`. On a frame it needs
    /// [`Context::rollout`].
    ///
    /// # Errors
    ///
    /// See [`Error`]; [`Error::RollbackRefused`] after writing `held`.
    pub fn rollback(
        &self,
        why: &str,
        expect: &Expect,
        check: &dyn ConfigCheck,
    ) -> Result<Outcome, Error> {
        self.rollback_run(why, expect, check).result
    }

    /// [`Context::rollback`], also returning the check's verdict when the check ran, so
    /// the launcher can tell a write that failed after a refusal (never flip `current`)
    /// from one that failed after a pass (the unwritable-state flip).
    pub fn rollback_run(&self, why: &str, expect: &Expect, check: &dyn ConfigCheck) -> RollbackRun {
        let verdict = std::cell::RefCell::new(None);
        let result = self.rollback_inner(why, expect, check, &verdict);
        RollbackRun {
            verdict: verdict.into_inner(),
            result,
        }
    }

    fn rollback_inner(
        &self,
        why: &str,
        expect: &Expect,
        check: &dyn ConfigCheck,
        verdict_out: &std::cell::RefCell<Option<Verdict>>,
    ) -> Result<Outcome, Error> {
        if !is_reason(why)
            || matches!(
                why,
                reason::GATE_TIMEOUT
                    | reason::ROLLBACK_REFUSED
                    | reason::ABORTED
                    | reason::UNRECORDED_ROLLBACK
            )
        {
            return Err(Error::Refused(format!(
                "{why:?} is not a rollback reason (kebab-case, not a held or reconcile reason)"
            )));
        }
        if self.frame && !self.rollout {
            return Err(Error::Frame(FRAME_REFUSAL.to_string()));
        }
        let mut out = Outcome::new("rolled-back", String::new());
        // Decide, under the lock.
        let decided = {
            let _lock = self.lock()?;
            let snap = self.snapshot()?;
            expect.check(&snap.record)?;
            let rec = Self::unconfirmed_on_to(&snap, "roll back")?;
            self.require_sealed(&rec.from, "rollback target (`from`)")?;
            self.bootstrap_launcher(None, &mut out)?;
            rec
        };
        // Check, with the lock released.
        let run = check.run(&self.home.release_bh(&decided.from));
        let verdict = classify(&run, has_contract(&decided.from, check.contract_since()));
        verdict_out.replace(Some(verdict.clone()));
        out.details
            .insert("check".into(), Value::from(format!("{run:?}")));
        // Write, under the lock, only if nothing moved.
        let _lock = self.lock()?;
        let snap = self.snapshot()?;
        let same = matches!(&snap.record, RecordRead::Record(r)
            if r.nonce == decided.nonce && r.state == decided.state)
            && snap.current.release() == Some(decided.to.as_str());
        if !same {
            return Err(Error::Conflict(
                "the switch record or `current` changed while `from` was checked; nothing written"
                    .to_string(),
            ));
        }
        let RecordRead::Record(mut rec) = snap.record else {
            return Err(Error::Conflict("the switch record vanished".to_string()));
        };
        match verdict {
            Verdict::Refuse => {
                let already = rec.state == State::Held
                    && rec.reason.as_deref() == Some(reason::ROLLBACK_REFUSED);
                if !already {
                    if rec.state != State::Held {
                        rec.held_since = Some(self.now());
                    }
                    rec.state = State::Held;
                    rec.reason = Some(reason::ROLLBACK_REFUSED.to_string());
                    self.write_record(&rec)?;
                }
                Err(Error::RollbackRefused(format!(
                    "{}'s `bh config validate` refuses the config: no rollback; the switch is `held`, reason `rollback-refused`. Fix the host config until `from` accepts it, then roll back again, or confirm {}",
                    rec.from, rec.to
                )))
            }
            Verdict::Pass | Verdict::Inconclusive(_) => {
                if let Verdict::Inconclusive(warning) = verdict {
                    out.notes
                        .push(format!("warning: {warning}; rolling back anyway"));
                }
                rec.state = State::RolledBack;
                rec.reason = Some(why.to_string());
                rec.held_since = None;
                self.write_record(&rec)?;
                self.point("current", &rec.from)?;
                out.message = format!("rolled back {} -> {} ({why})", rec.to, rec.from);
                Ok(out)
            }
        }
    }

    /// `confirm`: record `confirmed`, move `previous` to `from`, promote the launcher
    /// when the seal's launcher rule allows, write the marker.
    ///
    /// # Errors
    ///
    /// See [`Error`].
    pub fn confirm(&self, expect: &Expect) -> Result<Outcome, Error> {
        let _lock = self.lock()?;
        let snap = self.snapshot()?;
        expect.check(&snap.record)?;
        let mut rec = Self::unconfirmed_on_to(&snap, "be confirmed")?;
        let mut out = Outcome::new("confirmed", format!("confirmed {} -> {}", rec.from, rec.to));
        self.bootstrap_launcher(None, &mut out)?;
        rec.state = State::Confirmed;
        rec.reason = None;
        rec.held_since = None;
        self.write_record(&rec)?;
        match self.sealing(&rec.from) {
            Sealing::Sealed(_) => self.point("previous", &rec.from)?,
            Sealing::Unsealed(why) => out.notes.push(format!(
                "`previous` not moved: `from` ({}) is not sealed ({why})",
                rec.from
            )),
        }
        self.promote(&rec.nonce, &snap.current, &mut out)?;
        Ok(out)
    }

    /// `hold`: `pending` -> `held` with `reason` (`gate-timeout`, or `rollback-refused`),
    /// or `held`, `gate-timeout` -> `held`, `rollback-refused`.
    ///
    /// # Errors
    ///
    /// See [`Error`].
    pub fn hold(&self, why: &str, expect: &Expect) -> Result<Outcome, Error> {
        if !matches!(why, reason::GATE_TIMEOUT | reason::ROLLBACK_REFUSED) {
            return Err(Error::Refused(format!(
                "{why:?} is not a held reason (gate-timeout or rollback-refused)"
            )));
        }
        let _lock = self.lock()?;
        let snap = self.snapshot()?;
        expect.check(&snap.record)?;
        let mut rec = Self::unconfirmed_on_to(&snap, "be held")?;
        let mut out = Outcome::new(
            "held",
            format!("{} -> {} is held ({why})", rec.from, rec.to),
        );
        if rec.state == State::Held {
            match rec.reason.as_deref() {
                Some(r) if r == why => {
                    out.action = "none".into();
                    out.message = format!("{} -> {} is already held ({why})", rec.from, rec.to);
                    return Ok(out);
                }
                Some(reason::ROLLBACK_REFUSED) => {
                    return Err(Error::Refused(
                        "the switch is held with `rollback-refused`, which is terminal until the operator confirms or rolls back".into(),
                    ));
                }
                _ => {}
            }
        } else {
            rec.held_since = Some(self.now());
        }
        self.bootstrap_launcher(None, &mut out)?;
        rec.state = State::Held;
        rec.reason = Some(why.to_string());
        self.write_record(&rec)?;
        Ok(out)
    }

    /// `ready`: record what attempt `attempt` of the switch `nonce` reported
    /// (`attempt.ready`: `ready` or `load-inconclusive`), the writer the daemon calls
    /// (docs/HOST-RUNTIME.md, "The ready report"). Compare-and-set on the nonce **and**
    /// the attempt: a report from another switch, an attempt that is no longer the open
    /// one, or a switch that is no longer `pending` or `held` is stale and writes
    /// nothing ([`Error::Conflict`]). The same value again is a no-op.
    ///
    /// # Errors
    ///
    /// See [`Error`].
    pub fn ready(&self, nonce: &str, attempt: u64, value: &str) -> Result<Outcome, Error> {
        if !matches!(value, READY | LOAD_INCONCLUSIVE) {
            return Err(Error::Refused(format!(
                "{value:?} is not a ready report (ready or load-inconclusive)"
            )));
        }
        if attempt == 0 {
            return Err(Error::Refused(
                "attempt 0 is not an attempt: no launcher opened one, so there is nothing to report on"
                    .to_string(),
            ));
        }
        let _lock = self.lock()?;
        let snap = self.snapshot()?;
        let mut rec = match &snap.record {
            RecordRead::Absent => {
                return Err(Error::Conflict(
                    "no switch is recorded any more; the report is stale".to_string(),
                ))
            }
            RecordRead::Unreadable(why) => return Err(Self::unreadable(why)),
            RecordRead::Record(rec) => rec.clone(),
        };
        if rec.nonce != nonce {
            return Err(Error::Conflict(format!(
                "the switch record's nonce is {}, not {nonce}; the report is stale",
                rec.nonce
            )));
        }
        if !rec.state.unconfirmed() {
            return Err(Error::Conflict(format!(
                "the switch is `{}`; the report is stale",
                rec.state
            )));
        }
        if rec.attempt.n != attempt {
            return Err(Error::Conflict(format!(
                "the open attempt is {}, not {attempt}; the report is stale",
                rec.attempt.n
            )));
        }
        match plan(&snap.record, &snap.current, &snap.previous) {
            Row::InProgress => {}
            Row::Inconsistent(why) => return Err(Error::Refused(why)),
            row => {
                return Err(Error::Refused(format!(
                    "`current` is not `to` under this `{}` record (row `{}`); run `bh-host-launch reconcile`",
                    rec.state,
                    row.name()
                )))
            }
        }
        let mut out = Outcome::new(
            "ready",
            format!(
                "attempt {attempt} of {} -> {} reported {value}",
                rec.from, rec.to
            ),
        );
        if rec.attempt.ready.as_deref() == Some(value) {
            out.action = "none".into();
            out.message = format!("attempt {attempt} already reported {value}");
            return Ok(out);
        }
        self.bootstrap_launcher(None, &mut out)?;
        rec.attempt.ready = Some(value.to_string());
        self.write_record(&rec)?;
        Ok(out)
    }

    /// `reconcile`: make the pointers agree with the record (the table in [`plan`]), and
    /// promote the launcher for a `confirmed` record whose promotion did not land.
    ///
    /// # Errors
    ///
    /// [`Error::Refused`] for an unreadable record or the inconsistent row, which are
    /// reported and never repaired.
    pub fn reconcile(&self) -> Result<Outcome, Error> {
        let lock = self.lock()?;
        self.reconcile_locked(&lock)
    }

    /// [`Context::reconcile`] for a caller that already holds `switch.lock` (the
    /// launcher, which reconciles and decides in one critical section).
    ///
    /// # Errors
    ///
    /// As [`Context::reconcile`].
    pub fn reconcile_locked(&self, _lock: &Exclusive) -> Result<Outcome, Error> {
        let snap = self.snapshot()?;
        let row = plan(&snap.record, &snap.current, &snap.previous);
        let mut out = Outcome::new(row.name(), String::new());
        out.details.insert("row".into(), Value::from(row.name()));
        match &row {
            Row::Unreadable(why) => return Err(Self::unreadable(why)),
            Row::Inconsistent(why) => {
                return Err(Error::Refused(format!(
                    "inconsistent: {why}. Reported, not repaired; a `pending` or `held` record counts as unconfirmed"
                )));
            }
            _ => {}
        }
        self.bootstrap_launcher(None, &mut out)?;
        let RecordRead::Record(mut rec) = snap.record.clone() else {
            out.message = "no switch record; nothing to reconcile".into();
            return Ok(out);
        };
        let mut current = snap.current.clone();
        match row {
            Row::SetCurrent => {
                self.point("current", &rec.from)?;
                current = Pointer::Release(rec.from.clone());
                out.message = format!("current := releases/{} (rolled-back)", rec.from);
            }
            Row::SetPrevious => {
                self.point("previous", &rec.from)?;
                out.message = format!("previous := releases/{} (confirmed)", rec.from);
            }
            Row::Aborted | Row::UnrecordedRollback => {
                let r = if row == Row::Aborted {
                    reason::ABORTED
                } else {
                    reason::UNRECORDED_ROLLBACK
                };
                rec.state = State::RolledBack;
                rec.reason = Some(r.to_string());
                rec.held_since = None;
                self.write_record(&rec)?;
                out.message = format!("recorded rolled-back ({r}) for {} -> {}", rec.from, rec.to);
            }
            _ => out.message = format!("consistent ({})", row.name()),
        }
        if rec.state == State::Confirmed {
            self.promote(&rec.nonce, &current, &mut out)?;
        }
        Ok(out)
    }

    /// `prune`: delete sealed releases that are not protected, not among the newest
    /// `keep` and whose `.inuse` exclusive lock is free. `references` are the grant's
    /// reference release and any emergency pin, which a caller that read the grant passes
    /// in (no HQ I/O here); a frame must pass at least one.
    ///
    /// # Errors
    ///
    /// See [`Error`].
    pub fn prune(&self, references: &[String], dry_run: bool) -> Result<Outcome, Error> {
        for r in references {
            if Version::parse(r).is_none() {
                return Err(Error::Refused(format!("{r:?} is not a release version")));
            }
        }
        if self.frame && references.is_empty() {
            return Err(Error::Frame(
                "this host holds a frame grant: prune must keep the grant's reference release, which only HQ knows; pass it with --reference-release (the `bh host runtime prune` wrapper reads it)".into(),
            ));
        }
        let _lock = self.lock()?;
        let snap = self.snapshot()?;
        match &snap.record {
            RecordRead::Unreadable(why) => return Err(Self::unreadable(why)),
            RecordRead::Record(rec) if rec.state.unconfirmed() => {
                return Err(Error::Refused(format!(
                    "a switch from {} to {} is `{}`; prune never runs while a switch is unconfirmed",
                    rec.from, rec.to, rec.state
                )));
            }
            _ => {}
        }
        // A pointer prune cannot read could name any release: protect nothing by guess.
        for (name, pointer) in [("current", &snap.current), ("previous", &snap.previous)] {
            if let Pointer::Other(text) = pointer {
                return Err(Error::Refused(format!(
                    "`{name}` is {text}, not a releases/<v> link, so prune cannot tell which release it protects; fix it by hand first"
                )));
            }
        }
        let mut out = Outcome::new(
            if dry_run { "would-prune" } else { "pruned" },
            String::new(),
        );
        if !dry_run {
            self.bootstrap_launcher(None, &mut out)?;
        }
        let protected = protected_set(&snap, references);
        let keep = self.settings().keep;
        let releases = self.list_releases()?;
        let mut decisions = Vec::new();
        let mut candidates = Vec::new();
        for (v, sealing) in releases {
            let decision = if let Sealing::Unsealed(why) = &sealing {
                Some(format!("skipped: unsealed ({why})"))
            } else if protected.contains(v.as_str()) {
                Some("kept: protected".to_string())
            } else {
                None
            };
            match decision {
                Some(d) => decisions.push((v.to_string(), d)),
                None => candidates.push(v),
            }
        }
        candidates.sort_by(|a, b| b.cmp(a));
        let mut deleted = Vec::new();
        for (i, v) in candidates.into_iter().enumerate() {
            let name = v.to_string();
            if (i as u64) < keep {
                decisions.push((name, format!("kept: among the newest {keep}")));
                continue;
            }
            if dry_run {
                decisions.push((name, "would delete".to_string()));
                continue;
            }
            match self.delete_release(&name) {
                Ok(true) => {
                    deleted.push(name.clone());
                    decisions.push((name, "deleted".to_string()));
                }
                Ok(false) => decisions.push((name, "skipped: in use (.inuse is held)".to_string())),
                Err(e) => decisions.push((name, format!("skipped: {e}"))),
            }
        }
        decisions.sort();
        out.message = if dry_run {
            "prune plan (nothing deleted)".to_string()
        } else {
            format!("deleted {} release(s)", deleted.len())
        };
        out.details.insert(
            "releases".into(),
            Value::Object(
                decisions
                    .into_iter()
                    .map(|(v, d)| (v, Value::from(d)))
                    .collect(),
            ),
        );
        out.details.insert("deleted".into(), Value::from(deleted));
        Ok(out)
    }

    /// Deletes release `v` if its `.inuse` exclusive lock can be taken without waiting:
    /// the seal goes first (so a crash leaves an unsealed directory, which the next
    /// install starts over), then the directory.
    fn delete_release(&self, v: &str) -> Result<bool, Error> {
        let Some(_inuse) = fsio::try_exclusive_existing(&self.home.inuse(v))
            .map_err(|e| Error::Io(format!("cannot lock its .inuse: {e}")))?
        else {
            return Ok(false);
        };
        let seal = self.home.seal_path(v);
        fs::remove_file(&seal).map_err(fsio::on(&seal))?;
        fsio::sync_dir(&self.home.release(v))?;
        self.faults.after(Step::SealRemoved)?;
        let dir = self.home.release(v);
        fs::remove_dir_all(&dir).map_err(fsio::on(&dir))?;
        fsio::sync_dir(&self.home.releases())?;
        Ok(true)
    }

    /// Every directory under `releases/` named by a release version, with its sealing.
    ///
    /// # Errors
    ///
    /// `releases/` exists but cannot be listed.
    pub fn list_releases(&self) -> Result<Vec<(Version, Sealing)>, Error> {
        let releases = self.home.releases();
        let entries = match fs::read_dir(&releases) {
            Ok(entries) => entries,
            Err(e) if e.kind() == io::ErrorKind::NotFound => return Ok(Vec::new()),
            Err(e) => return Err(fsio::at(&releases, &e).into()),
        };
        let mut out = Vec::new();
        for entry in entries {
            let entry = entry.map_err(fsio::on(&releases))?;
            if !entry.file_type().map_err(fsio::on(&entry.path()))?.is_dir() {
                continue;
            }
            let Some(name) = entry.file_name().to_str().map(str::to_string) else {
                continue;
            };
            let Some(v) = Version::parse(&name) else {
                continue;
            };
            let mut sealing = self.sealing(&name);
            if matches!(sealing, Sealing::Sealed(_)) && self.home.installing(&name).exists() {
                sealing = Sealing::Unsealed("an install is in progress (.installing)".into());
            }
            out.push((v, sealing));
        }
        out.sort_by(|a, b| a.0.cmp(&b.0));
        Ok(out)
    }

    /// `status`: everything a reader needs, writing nothing.
    ///
    /// # Errors
    ///
    /// A file exists but cannot be read.
    pub fn status(&self) -> Result<Value, Error> {
        let snap = self.snapshot()?;
        let row = plan(&snap.record, &snap.current, &snap.previous);
        let settings = self.settings();
        let record = match &snap.record {
            RecordRead::Absent | RecordRead::Unreadable(_) => Value::Null,
            RecordRead::Record(rec) => serde_json::from_str(&rec.to_json()).unwrap_or(Value::Null),
        };
        let unconfirmed = match &snap.record {
            RecordRead::Unreadable(_) => true,
            RecordRead::Record(rec) => rec.state.unconfirmed(),
            RecordRead::Absent => false,
        };
        let releases: Vec<Value> = self
            .list_releases()?
            .into_iter()
            .map(|(v, sealing)| {
                let name = v.to_string();
                let mut obj = Map::new();
                obj.insert("version".into(), Value::from(name.clone()));
                match sealing {
                    Sealing::Sealed(seal) => {
                        obj.insert("sealed".into(), Value::from(true));
                        obj.insert(
                            "artifact_verified".into(),
                            Value::from(seal.artifact_verified),
                        );
                    }
                    Sealing::Unsealed(why) => {
                        obj.insert("sealed".into(), Value::from(false));
                        obj.insert("unsealed_because".into(), Value::from(why));
                    }
                }
                obj.insert(
                    "current".into(),
                    Value::from(snap.current.release() == Some(name.as_str())),
                );
                obj.insert(
                    "previous".into(),
                    Value::from(snap.previous.release() == Some(name.as_str())),
                );
                Value::Object(obj)
            })
            .collect();
        let detail = match &row {
            Row::Unreadable(why) => format!("{why}. Recovery: {UNREADABLE_RECOVERY}"),
            Row::Inconsistent(why) => why.clone(),
            r if r.needs_repair() => {
                "the record is ahead of the pointers; `bh-host-launch reconcile` repairs it"
                    .to_string()
            }
            _ => String::new(),
        };
        Ok(json!({
            "home": self.home.root().display().to_string(),
            "frame": self.frame,
            "current": snap.current.to_json(),
            "previous": snap.previous.to_json(),
            "record": record,
            "record_status": match &snap.record {
                RecordRead::Absent => "absent",
                RecordRead::Unreadable(_) => "unreadable",
                RecordRead::Record(_) => "ok",
            },
            "unconfirmed": unconfirmed,
            "reconcile": {
                "row": row.name(),
                "needs_repair": row.needs_repair(),
                "inconsistent": matches!(row, Row::Inconsistent(_)),
                "detail": detail,
            },
            "releases": releases,
            "launcher": {
                "present": fs::symlink_metadata(self.home.launcher()).is_ok(),
                "previous_present": fs::symlink_metadata(self.home.launcher_previous()).is_ok(),
                "promoted": fsio::read_optional(&self.home.promoted()).ok().flatten(),
            },
            "crash_loop": self.crash_loop_status(&snap, &settings),
            "held": self.held_status(&snap, &settings),
            "runtime": runtime_status(&settings),
        }))
    }
}

impl Context<'_> {
    /// `status`'s `held`: how long a `held` switch has been held, from `held_since`, and
    /// whether that is past `held_max` (the daemon's `held-max` alert: more than
    /// `held_max` seconds). `null` when the switch is not `held`. Read only; nothing
    /// changes.
    fn held_status(&self, snap: &Snapshot, settings: &RuntimeSettings) -> Value {
        let RecordRead::Record(rec) = &snap.record else {
            return Value::Null;
        };
        let Some(since) = rec.held_since.as_deref() else {
            return Value::Null;
        };
        // A wall clock that stepped back counts as no time.
        let held_for = parse_timestamp(since).map(|at| self.clock.now_unix().saturating_sub(at));
        json!({
            "since": since,
            "reason": rec.reason,
            "for_s": held_for,
            "held_max": settings.held_max,
            "past_held_max": held_for.is_some_and(|s| s > settings.held_max),
        })
    }

    /// `status`'s `crash_loop`: what the start history says about the daemon of the
    /// release `current` names under the record's nonce, outside a switch. Read only.
    fn crash_loop_status(&self, snap: &Snapshot, settings: &RuntimeSettings) -> Value {
        let read = self.start_history();
        let nonce = match &snap.record {
            RecordRead::Record(rec) => Some(rec.nonce.as_str()),
            _ => None,
        };
        let release = snap.current.release();
        let now = self.clock.now_unix();
        let (history, why) = match &read {
            HistoryRead::Absent => ("absent", None),
            HistoryRead::Unreadable(why) => ("unreadable", Some(why.clone())),
            HistoryRead::History(_) => ("ok", None),
        };
        let mut obj = Map::new();
        obj.insert("history".into(), Value::from(history));
        if let Some(why) = why {
            obj.insert("unreadable_because".into(), Value::from(why));
        }
        let h = read.history().filter(|h| h.same_run(release, nonce));
        obj.insert(
            "crash_looping".into(),
            Value::from(h.is_some_and(|h| crash_looping(h, release, nonce, now, settings))),
        );
        obj.insert(
            "quick_exits".into(),
            Value::from(h.map_or(0, |h| h.quick_exits)),
        );
        obj.insert(
            "last_exec".into(),
            h.map_or(Value::Null, |h| Value::from(timestamp(h.last_exec_unix))),
        );
        obj.insert(
            "backoff_until".into(),
            h.and_then(|h| h.backoff_until_unix)
                .filter(|until| now < *until)
                .map_or(Value::Null, |until| Value::from(timestamp(until))),
        );
        Value::Object(obj)
    }
}

/// `status`'s `runtime`: every setting as read, and the warnings.
fn runtime_status(settings: &RuntimeSettings) -> Value {
    json!({
        "keep": settings.keep,
        "gate_s": settings.gate_s,
        "ready_timeout_s": settings.ready_timeout_s,
        "max_failures": settings.max_failures,
        "held_max": settings.held_max,
        "frame_evidence": {"in_process": settings.frame_evidence_in_process},
        "rollout": {
            "pull": settings.rollout_pull,
            "max_unavailable": settings.rollout_max_unavailable,
        },
        "launcher": {
            "poll_s": settings.launcher_poll_s,
            "stop_grace_s": settings.launcher_stop_grace_s,
            "backoff_s": settings.launcher_backoff_s,
            "backoff_max_s": settings.launcher_backoff_max_s,
            "burst_window_s": settings.launcher_burst_window_s,
            "burst_threshold": settings.launcher_burst_threshold,
            "burst_backoff_s": settings.launcher_burst_backoff_s,
            "burst_backoff_max_s": settings.launcher_burst_backoff_max_s,
        },
        "warnings": settings.warnings,
    })
}

/// The releases prune never deletes: `current`, `previous`, an unconfirmed (or
/// unreadable, so unknown) switch's `from` and `to`, and the caller's references.
#[must_use]
pub fn protected_set<'a>(snap: &'a Snapshot, references: &'a [String]) -> BTreeSet<&'a str> {
    let mut set: BTreeSet<&str> = references.iter().map(String::as_str).collect();
    set.extend(snap.current.release());
    set.extend(snap.previous.release());
    if let RecordRead::Record(rec) = &snap.record {
        if rec.state.unconfirmed() {
            set.insert(rec.from.as_str());
            set.insert(rec.to.as_str());
        }
    }
    set
}
