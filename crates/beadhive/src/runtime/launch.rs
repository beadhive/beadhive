//! The launcher's start mode: `bh-host-launch` with no subcommand, the daemon unit's
//! program (host runtime ADR Decision 5; docs/HOST-RUNTIME.md, "The launcher").
//!
//! On every start, under `switch.lock` and in one critical section, it reconciles the
//! pointers with the record ([`Context::reconcile_locked`]) and then decides:
//!
//! 1. **Not unconfirmed** (no record, `confirmed`, `rolled-back`, or a row whose repair
//!    could not be written): `exec current/bin/bh-host-daemon`. An unreadable record and
//!    the "neither `from` nor `to`" row also run `current` and never roll back. Every
//!    `exec` first passes the crash-loop backoff: from `launcher.burst_threshold` runs in
//!    a row shorter than `launcher.burst_window_s` (by the start history,
//!    `start-history.json`, which only this mode writes) it waits a capped exponential
//!    backoff (`launcher.burst_backoff_s` doubling to `launcher.burst_backoff_max_s`) and
//!    logs `crash-looping` (`Launcher::before_exec`), on systemd and launchd alike; after
//!    a wait it decides again, so a switch that landed meanwhile is run as an attempt.
//! 2. **Unconfirmed and `failures >= max_failures`**: roll back (reason `crash-loop`; the
//!    kind of the failures that reached the limit is not on record here) and run `from`,
//!    unless the switch is `held` with `rollback-refused`, which runs `to` with backoff.
//! 3. **Otherwise** open attempt `n + 1` (clearing `ready`), release the lock, run the
//!    daemon of `to` as a **child**, forward stop signals to it and stay its parent until
//!    it exits; then exit with its status.
//!
//! While it is the parent it counts **unplanned** exits into `failures`. An exit is
//! planned only if the launcher itself received a stop signal, or the child exited 0 and
//! the record's `state` or `nonce` changed since the attempt opened. A ready timeout
//! (no `attempt.ready` within `ready_timeout_s` of this attempt's start; a
//! `load-inconclusive` report is exempt) and a liveness hang (a daemon that reported
//! `ready` or `load-inconclusive` and whose control record stops changing for
//! `ready_timeout_s`) are failures too: the launcher stops the child (TERM, then KILL
//! after `launcher.stop_grace_s`) and counts it. The failure that reaches
//! `max_failures` rolls back right away, with reason `crash-loop` or `startup-hang` by
//! its own kind, through the pointer primitive's rollback, so `from`'s `bh config
//! validate` runs first, bounded by [`super::check::DEFAULT_TIMEOUT_S`], with the lock
//! released.
//!
//! **`rollback-refused` is terminal** until the operator acts: no attempt is opened, no
//! failure counted and no rollback tried; the launcher runs `to` as its child and, after
//! each unplanned exit, waits a capped exponential backoff (`launcher.backoff_s` doubling
//! to `launcher.backoff_max_s`) before it decides again, inside this one process and for
//! as long as the hold lasts, so a supervisor that restarts on every exit (launchd
//! `KeepAlive`) never sees a hot loop.
//!
//! The timings (`launcher.poll_s`, `launcher.stop_grace_s`, `launcher.backoff_s`,
//! `launcher.backoff_max_s`, and the `launcher.burst_*` keys) are `runtime.json` keys
//! ([`Timings`]). Every sum and product of them saturates, so no value, `u64::MAX`
//! included, can overflow a clock.
//!
//! **Unwritable state**: when the record cannot be written while unconfirmed, the
//! launcher flips `current` to a sealed `from` without a record and runs it, after
//! `from`'s check passes or is inconclusive; a refusal, or a flip that fails too, runs
//! `current` as it is. Reconcile later records `aborted` or `unrecorded-rollback`.
//!
//! **Clocks.** Every timeout here is on the monotonic clock of this one launcher
//! ([`Clock`]), so an NTP step can neither fire nor suppress it; tests inject a clock
//! that moves only when slept on, and nothing in them sleeps for real.
//!
//! `switch.lock` is held only to decide and write: it is dropped before any `exec`,
//! spawn, config check or wait, and its descriptor is close-on-exec, so no child ever
//! inherits it.

use std::ffi::OsString;
use std::io;
use std::path::{Path, PathBuf};
use std::time::Duration;

use serde_json::Value;

use super::check::{ConfigCheck, Verdict};
use super::record::{
    reason, BurstStart, HistoryRead, RecordRead, StartHistory, State, SwitchRecord,
};
use super::store::{plan, Context, Error, Expect, Pointer, Row};
use crate::payload::Clock;
use crate::process::Outcome;

/// The daemon the launcher runs from a release.
pub(crate) const DAEMON: &str = "bh-host-daemon";

/// The environment variable naming the switch (its nonce) whose attempt the child runs.
pub(crate) const ATTEMPT_NONCE_ENV: &str = "BH_HOST_LAUNCH_NONCE";
/// The environment variable naming the attempt (`attempt.n`) the child runs. The daemon
/// reports `attempt.ready` only for this attempt of this switch, so a daemon the launcher
/// did not start for it (an orphan of a launcher killed with SIGKILL) never reports for
/// another attempt. Absent everywhere else: the launcher removes both from every child it
/// does not run as an attempt.
pub(crate) const ATTEMPT_ENV: &str = "BH_HOST_LAUNCH_ATTEMPT";

/// Decisions per start before the launcher stops re-deciding and runs `current` (a guard
/// against a record that keeps changing under it). Only decisions after a change count:
/// the `rollback-refused` hold's backoff cycles never do, so the hold lasts as long as
/// the record says it does.
const MAX_DECISIONS: u32 = 16;

/// The launcher's timings, from `runtime.json`'s `launcher` section (defaults 1 s, 10 s,
/// 2 s and 300 s).
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub(crate) struct Timings {
    /// `launcher.poll_s`: how often the parent looks at its child, the record and the
    /// control record.
    pub(crate) poll: Duration,
    /// `launcher.stop_grace_s`: how long a child stopped for a hang has between TERM and
    /// KILL.
    pub(crate) stop_grace: Duration,
    /// `launcher.backoff_s`: the first backoff of the `rollback-refused` hold.
    pub(crate) backoff: Duration,
    /// `launcher.backoff_max_s`: the longest one.
    pub(crate) backoff_max: Duration,
}

impl Timings {
    pub(crate) fn of(settings: &super::record::RuntimeSettings) -> Self {
        Self {
            poll: Duration::from_secs(settings.launcher_poll_s),
            stop_grace: Duration::from_secs(settings.launcher_stop_grace_s),
            backoff: Duration::from_secs(settings.launcher_backoff_s),
            backoff_max: Duration::from_secs(settings.launcher_backoff_max_s),
        }
    }

    /// `min(backoff * 2^k, backoff_max)`.
    #[must_use]
    pub(crate) fn backoff(self, k: u32) -> Duration {
        self.backoff
            .checked_mul(2_u32.saturating_pow(k))
            .map_or(self.backoff_max, |d| d.min(self.backoff_max))
    }
}

/// A child the launcher supervises.
pub(crate) trait Child {
    /// Its process id.
    fn pid(&self) -> u32;
    /// How it ended, once it has.
    ///
    /// # Errors
    ///
    /// It cannot be waited for.
    fn try_wait(&mut self) -> io::Result<Option<Outcome>>;
    /// Asks it to stop (SIGTERM).
    fn terminate(&mut self);
    /// Stops it (SIGKILL).
    fn kill(&mut self);
}

/// Starts the daemon.
pub(crate) trait Spawner {
    /// Starts `program` with `args`, its stdio inherited, and `attempt` (the switch's
    /// nonce and the attempt number) in [`ATTEMPT_NONCE_ENV`] and [`ATTEMPT_ENV`];
    /// with `None` both are removed from its environment.
    ///
    /// # Errors
    ///
    /// It could not be started.
    fn spawn(
        &self,
        program: &Path,
        args: &[OsString],
        attempt: Option<(&str, u64)>,
    ) -> io::Result<Box<dyn Child>>;
}

/// The daemon's liveness: a token that changes every time the daemon refreshes its
/// control record.
pub(crate) trait Liveness {
    /// The current token for the daemon with process id `pid`; `None` when it has no
    /// control record the launcher can find.
    fn stamp(&self, pid: u32) -> Option<String>;
}

/// The stop signals aimed at the launcher.
pub(crate) trait Stop {
    /// True once the launcher itself received a stop signal (TERM, INT, HUP or QUIT).
    fn received(&self) -> bool;
    /// Forward stop signals to `pid` from now on.
    fn watch(&self, pid: u32);
}

/// What the start mode ends in.
#[derive(Clone, Debug, PartialEq, Eq)]
pub(crate) enum End {
    /// Replace this process with `program` (rule 1, and every "run `current`").
    Exec {
        /// The release it runs, when `current` names one.
        release: Option<String>,
        /// `releases/<v>/bin/bh-host-daemon`, or `current/bin/bh-host-daemon`.
        program: PathBuf,
    },
    /// Exit the way the child did (rule 3).
    Exit(Outcome),
    /// Nothing can run: exit with this code after this message.
    Fail(u8, String),
}

/// Why a supervised child is being stopped or counted.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub(crate) enum Failure {
    /// A crash, a non-zero exit, an unexpected signal, an exit 0 with no transition, or a
    /// daemon that would not start.
    Crash,
    /// A ready timeout or a liveness hang.
    Hang,
}

impl Failure {
    const fn reason(self) -> &'static str {
        match self {
            Self::Crash => reason::CRASH_LOOP,
            Self::Hang => reason::STARTUP_HANG,
        }
    }
}

/// What one decision under the lock chose.
#[derive(Debug)]
enum Plan {
    /// Run `current` and stop deciding.
    Run(End),
    /// Rule 2: roll back.
    Rollback(SwitchRecord, &'static str),
    /// Rule 3: the attempt is open (this is the record as written).
    Attempt(SwitchRecord),
    /// `held`, `rollback-refused`: run `to` with backoff.
    Refused(SwitchRecord),
    /// The attempt could not be recorded: the unwritable-state path.
    Unwritable(SwitchRecord),
}

/// What the loop does next.
enum Flow {
    End(End),
    /// Decide again: something changed (counts against [`MAX_DECISIONS`]).
    Again,
    /// Decide again after a `rollback-refused` backoff in which nothing changed (does not
    /// count).
    Hold,
}

/// The start mode, with every side effect injected.
pub(crate) struct Launcher<'a> {
    /// The pointer primitive.
    pub(crate) ctx: &'a Context<'a>,
    /// The monotonic clock every timeout is measured on.
    pub(crate) clock: &'a dyn Clock,
    /// Starts the daemon.
    pub(crate) spawner: &'a dyn Spawner,
    /// `from`'s `bh config validate`, bounded.
    pub(crate) check: &'a dyn ConfigCheck,
    /// The daemon's control-record refreshes.
    pub(crate) liveness: &'a dyn Liveness,
    /// Stop signals.
    pub(crate) stop: &'a dyn Stop,
    /// Arguments passed to the daemon.
    pub(crate) daemon_args: Vec<OsString>,
    /// One line to the launcher's log (stderr).
    pub(crate) log: &'a dyn Fn(&str),
}

impl std::fmt::Debug for Launcher<'_> {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("Launcher")
            .field("ctx", &self.ctx)
            .field("daemon_args", &self.daemon_args)
            .finish_non_exhaustive()
    }
}

impl Launcher<'_> {
    /// The daemon of release `v`.
    fn daemon(&self, v: &str) -> PathBuf {
        crate::home::executable(&self.ctx.home.release(v), DAEMON)
    }

    /// "Run `current`": exec the daemon of the release it names.
    fn run_current(&self, current: &Pointer) -> End {
        match current {
            Pointer::Release(v) => End::Exec {
                release: Some(v.clone()),
                program: self.daemon(v),
            },
            Pointer::Other(_) => End::Exec {
                release: None,
                program: crate::home::executable(&self.ctx.home.current(), DAEMON),
            },
            Pointer::Absent => End::Fail(
                69,
                format!(
                    "{} does not exist: nothing to run (stage and switch a release first)",
                    self.ctx.home.current().display()
                ),
            ),
        }
    }

    /// Runs the start mode to its end. Every `exec` (rule 1 and every "run `current`")
    /// goes through the crash-loop backoff first (`before_exec`). After a wait the start
    /// rules are decided again, since a switch, a rollback or a moved `current` may have
    /// landed meanwhile; the same `exec` then goes ahead with no second wait.
    pub(crate) fn run(&self) -> End {
        let mut waited: Option<Waited> = None;
        loop {
            let end = match self.settle() {
                End::Exec { .. } if self.stop.received() => {
                    (self.log)("stopped before the daemon started");
                    return End::Exit(Outcome::Exited(0));
                }
                end @ End::Exec { .. } => end,
                end => return end,
            };
            match self.before_exec(end, waited.take()) {
                Ok(end) => return end,
                Err(w) => waited = Some(w),
            }
        }
    }

    /// The start rules, decided again until one ends.
    fn settle(&self) -> End {
        let mut refused_exits = 0_u32;
        let mut decisions = 0_u32;
        while decisions < MAX_DECISIONS {
            if self.stop.received() {
                (self.log)("stopped before the daemon started");
                return End::Exit(Outcome::Exited(0));
            }
            let flow = match self.decide() {
                Ok(Plan::Run(end)) => Flow::End(end),
                Ok(Plan::Rollback(rec, why)) => self.roll_back(&rec, why),
                Ok(Plan::Attempt(rec)) => self.attempt(&rec),
                Ok(Plan::Refused(rec)) => self.refused(&rec, &mut refused_exits),
                Ok(Plan::Unwritable(rec)) => Flow::End(self.unwritable(&rec, None)),
                Err(err) => {
                    (self.log)(&format!("cannot decide: {err}; running current"));
                    let current = self.ctx.snapshot().map_or(Pointer::Absent, |s| s.current);
                    Flow::End(self.run_current(&current))
                }
            };
            match flow {
                Flow::End(end) => return end,
                Flow::Again => decisions += 1,
                Flow::Hold => {}
            }
        }
        (self.log)("the switch record kept changing under the launcher; running current");
        let current = self.ctx.snapshot().map_or(Pointer::Absent, |s| s.current);
        self.run_current(&current)
    }

    /// One critical section: reconcile, then the start rules. The lock is dropped on
    /// return, before anything runs.
    fn decide(&self) -> Result<Plan, Error> {
        let lock = self.ctx.lock()?;
        match self.ctx.reconcile_locked(&lock) {
            Ok(out) => {
                let repaired = out
                    .details
                    .get("row")
                    .and_then(Value::as_str)
                    .is_some_and(|row| {
                        matches!(
                            row,
                            "set-current" | "set-previous" | "aborted" | "unrecorded-rollback"
                        )
                    });
                if repaired || out.details.contains_key("promoted") {
                    (self.log)(&format!("reconcile: {}", out.message));
                }
            }
            Err(err) => (self.log)(&format!("reconcile: {err}")),
        }
        let snap = self.ctx.snapshot()?;
        let row = plan(&snap.record, &snap.current, &snap.previous);
        let RecordRead::Record(mut rec) = snap.record else {
            // No record, or an unreadable one (fails closed: run current, never roll back).
            return Ok(Plan::Run(self.run_current(&snap.current)));
        };
        if row != Row::InProgress {
            // Rule 1, the inconsistent row, and a repair that could not be written.
            return Ok(Plan::Run(self.run_current(&snap.current)));
        }
        if rec.state == State::Held && rec.reason.as_deref() == Some(reason::ROLLBACK_REFUSED) {
            return Ok(Plan::Refused(rec));
        }
        let settings = self.ctx.settings();
        if rec.failures >= settings.max_failures {
            return Ok(Plan::Rollback(rec, reason::CRASH_LOOP));
        }
        rec.attempt.n += 1;
        rec.attempt.ready = None;
        match self.ctx.write_record_locked(&lock, &rec) {
            Ok(()) => Ok(Plan::Attempt(rec)),
            Err(Error::Io(why)) => {
                (self.log)(&format!("cannot record attempt {}: {why}", rec.attempt.n));
                rec.attempt.n -= 1;
                Ok(Plan::Unwritable(rec))
            }
            Err(err) => Err(err),
        }
    }

    /// Rule 2, and the failure that reaches `max_failures`: the pointer primitive's
    /// rollback (decide, `from`'s bounded check with the lock released, compare-and-set
    /// write), then decide again.
    fn roll_back(&self, rec: &SwitchRecord, why: &str) -> Flow {
        (self.log)(&format!(
            "rolling back {} -> {} ({why}); running {}'s bh config validate first",
            rec.to, rec.from, rec.from
        ));
        let expect = Expect {
            nonce: Some(rec.nonce.clone()),
            state: Some(rec.state),
        };
        let run = self.ctx.rollback_run(why, &expect, self.check);
        match run.result {
            Ok(out) => {
                for note in &out.notes {
                    (self.log)(note);
                }
                (self.log)(&out.message);
                Flow::Again
            }
            Err(Error::RollbackRefused(m) | Error::Conflict(m)) => {
                (self.log)(&m);
                Flow::Again
            }
            Err(Error::Io(m)) => {
                (self.log)(&format!("the rollback could not be recorded: {m}"));
                Flow::End(self.unwritable(rec, run.verdict))
            }
            Err(err @ (Error::Refused(_) | Error::Frame(_))) => {
                (self.log)(&format!("no rollback: {err}; running current"));
                let current = self.ctx.snapshot().map_or(Pointer::Absent, |s| s.current);
                Flow::End(self.run_current(&current))
            }
        }
    }

    /// The unwritable-state path: flip `current` to a sealed `from` with no record, when
    /// `from`'s check does not refuse, and run it; otherwise run `current` as it is.
    fn unwritable(&self, rec: &SwitchRecord, verdict: Option<Verdict>) -> End {
        let verdict = verdict.unwrap_or_else(|| {
            let run = self.check.run(&self.ctx.home.release_bh(&rec.from));
            super::check::classify(
                &run,
                super::check::has_contract(&rec.from, self.check.contract_since()),
            )
        });
        let current = |ctx: &Context<'_>| ctx.snapshot().map_or(Pointer::Absent, |s| s.current);
        if verdict == Verdict::Refuse {
            (self.log)(&format!(
                "{}'s bh config validate refuses the config and the record cannot be written; running current",
                rec.from
            ));
            return self.run_current(&current(self.ctx));
        }
        let flipped = self.ctx.lock().and_then(|lock| {
            let snap = self.ctx.snapshot()?;
            let still = matches!(&snap.record, RecordRead::Record(r)
                if r.nonce == rec.nonce && r.state.unconfirmed()
                    && r.reason.as_deref() != Some(reason::ROLLBACK_REFUSED))
                && snap.current.release() == Some(rec.to.as_str());
            if !still {
                return Err(Error::Conflict(
                    "the switch moved on; not flipping".to_string(),
                ));
            }
            self.ctx.flip_unrecorded(&lock, &rec.from)
        });
        match flipped {
            Ok(()) => {
                (self.log)(&format!(
                    "switch.json cannot be written: flipped current to {} without a record (reconcile records it once it can)",
                    rec.from
                ));
                self.run_current(&Pointer::Release(rec.from.clone()))
            }
            Err(err) => {
                (self.log)(&format!(
                    "cannot flip current to {}: {err}; running current",
                    rec.from
                ));
                self.run_current(&current(self.ctx))
            }
        }
    }

    /// Rule 3: run `to`'s daemon as a child of attempt `rec.attempt.n`, then count.
    fn attempt(&self, rec: &SwitchRecord) -> Flow {
        let settings = self.ctx.settings();
        let ready_timeout = Duration::from_secs(settings.ready_timeout_s);
        let timings = Timings::of(&settings);
        let program = self.daemon(&rec.to);
        let attempt = Some((rec.nonce.as_str(), rec.attempt.n));
        let (outcome, hang) = match self.spawner.spawn(&program, &self.daemon_args, attempt) {
            Ok(mut child) => self.supervise(&mut *child, rec, ready_timeout, timings),
            Err(e) => {
                (self.log)(&format!("cannot start {}: {e}", program.display()));
                (Outcome::Exited(69), false)
            }
        };
        if self.stop.received() {
            return Flow::End(End::Exit(outcome));
        }
        let now = self.ctx.snapshot().ok();
        let transitioned = match now.as_ref().map(|s| &s.record) {
            Some(RecordRead::Record(r)) => r.nonce != rec.nonce || r.state != rec.state,
            _ => true,
        };
        if !hang && outcome == Outcome::Exited(0) && transitioned {
            return Flow::End(End::Exit(outcome));
        }
        let kind = if hang { Failure::Hang } else { Failure::Crash };
        self.count(rec, kind, outcome)
    }

    /// Waits for the child, stopping it on a ready timeout or a liveness hang. Returns
    /// how it ended and whether it was stopped for a hang.
    fn supervise(
        &self,
        child: &mut dyn Child,
        rec: &SwitchRecord,
        ready_timeout: Duration,
        timings: Timings,
    ) -> (Outcome, bool) {
        let pid = child.pid();
        self.stop.watch(pid);
        let mut watch = Watch {
            started: self.clock.now(),
            ready_timeout,
            ready_at: None,
            stamp: None,
            changed_at: Duration::ZERO,
        };
        let mut stopping: Option<Duration> = None;
        let mut killed = false;
        let outcome = loop {
            match child.try_wait() {
                Ok(Some(outcome)) => break outcome,
                Ok(None) => {}
                Err(e) => {
                    (self.log)(&format!("cannot wait for the daemon (pid {pid}): {e}"));
                    child.kill();
                    break Outcome::Exited(70);
                }
            }
            let now = self.clock.now();
            match stopping {
                Some(at) => {
                    if !killed && now.saturating_sub(at) >= timings.stop_grace {
                        (self.log)(&format!("the daemon (pid {pid}) outlived TERM; killing it"));
                        child.kill();
                        killed = true;
                    }
                }
                None if !self.stop.received() => {
                    if let Some(why) = self.hung(rec, pid, now, &mut watch) {
                        (self.log)(&format!(
                            "attempt {}: {why}; stopping the daemon (pid {pid})",
                            rec.attempt.n
                        ));
                        child.terminate();
                        stopping = Some(now);
                    }
                }
                None => {}
            }
            self.clock.sleep(timings.poll);
        };
        self.stop.watch(0);
        (outcome, stopping.is_some())
    }

    /// The hang rules for one poll; `Some(why)` when the attempt is hung.
    fn hung(&self, rec: &SwitchRecord, pid: u32, now: Duration, w: &mut Watch) -> Option<String> {
        let ready_timeout = w.ready_timeout;
        // Only this attempt of this unconfirmed switch is judged: once the switch is
        // confirmed, rolled back, refused or replaced, nothing is counted any more.
        let snap = self.ctx.snapshot().ok()?;
        let RecordRead::Record(now_rec) = snap.record else {
            return None;
        };
        let judged = now_rec.nonce == rec.nonce
            && now_rec.attempt.n == rec.attempt.n
            && now_rec.state.unconfirmed()
            && now_rec.reason.as_deref() != Some(reason::ROLLBACK_REFUSED);
        if !judged {
            return None;
        }
        let Some(reported) = now_rec.attempt.ready.as_deref() else {
            return (now.saturating_sub(w.started) >= ready_timeout).then(|| {
                format!(
                    "not ready within ready_timeout_s ({}s)",
                    ready_timeout.as_secs()
                )
            });
        };
        // `ready`, or `load-inconclusive` (a config load failure during the switch, whose
        // ready timeout is never counted, Decision 13): the daemon is up and keeps
        // refreshing its control record, so liveness applies to both.
        let seen = self.liveness.stamp(pid);
        if w.ready_at.is_none() || seen != w.stamp {
            w.ready_at.get_or_insert(now);
            w.stamp = seen;
            w.changed_at = now;
            return None;
        }
        // A daemon whose control record the launcher cannot find is not judged by
        // liveness: no evidence is not evidence of a hang.
        (w.stamp.is_some() && now.saturating_sub(w.changed_at) >= ready_timeout).then(|| {
            format!(
                "up ({reported}), but its control record has not changed for ready_timeout_s ({}s)",
                ready_timeout.as_secs()
            )
        })
    }

    /// Counts one unplanned exit (compare-and-set on the attempt's nonce), and rolls back
    /// when it reaches `max_failures`.
    fn count(&self, rec: &SwitchRecord, kind: Failure, outcome: Outcome) -> Flow {
        let counted = self.ctx.lock().and_then(|lock| {
            let snap = self.ctx.snapshot()?;
            let RecordRead::Record(mut now) = snap.record else {
                return Ok(None);
            };
            let counts = now.nonce == rec.nonce
                && now.state.unconfirmed()
                && now.reason.as_deref() != Some(reason::ROLLBACK_REFUSED)
                && snap.current.release() == Some(now.to.as_str());
            if !counts {
                return Ok(None);
            }
            now.failures += 1;
            self.ctx
                .write_record_locked(&lock, &now)
                .map(|()| Some(now))
        });
        match counted {
            Ok(Some(now)) => {
                let max = self.ctx.settings().max_failures;
                (self.log)(&format!(
                    "attempt {} ended unplanned ({}, {outcome:?}): failure {} of {max}",
                    rec.attempt.n,
                    kind.reason(),
                    now.failures
                ));
                if now.failures >= max {
                    self.roll_back(&now, kind.reason())
                } else {
                    Flow::End(End::Exit(outcome))
                }
            }
            Ok(None) => Flow::End(End::Exit(outcome)),
            Err(Error::Io(why)) => {
                (self.log)(&format!("cannot count the failure: {why}"));
                Flow::End(self.unwritable(rec, None))
            }
            Err(err) => {
                (self.log)(&format!("cannot count the failure: {err}"));
                Flow::End(End::Exit(outcome))
            }
        }
    }

    /// `held`, `rollback-refused`: run `to` as a child; after an unplanned exit wait the
    /// next backoff, then decide again. No attempt, no count, no rollback.
    fn refused(&self, rec: &SwitchRecord, exits: &mut u32) -> Flow {
        let timings = Timings::of(&self.ctx.settings());
        let program = self.daemon(&rec.to);
        // No attempt is open in the hold: the daemon gets none to report for.
        let outcome = match self.spawner.spawn(&program, &self.daemon_args, None) {
            Ok(mut child) => {
                self.stop.watch(child.pid());
                let outcome = loop {
                    match child.try_wait() {
                        Ok(Some(outcome)) => break outcome,
                        Ok(None) => self.clock.sleep(timings.poll),
                        Err(e) => {
                            (self.log)(&format!("cannot wait for the daemon: {e}"));
                            child.kill();
                            break Outcome::Exited(70);
                        }
                    }
                };
                self.stop.watch(0);
                outcome
            }
            Err(e) => {
                (self.log)(&format!("cannot start {}: {e}", program.display()));
                Outcome::Exited(69)
            }
        };
        if self.stop.received() {
            return Flow::End(End::Exit(stopped(outcome)));
        }
        let transitioned = match self.ctx.snapshot().map(|s| s.record) {
            Ok(RecordRead::Record(r)) => {
                r.nonce != rec.nonce || r.state != rec.state || r.reason != rec.reason
            }
            _ => true,
        };
        if transitioned {
            *exits = 0;
            return Flow::Again;
        }
        let wait = timings.backoff(*exits);
        *exits = exits.saturating_add(1);
        (self.log)(&format!(
            "held (rollback-refused): {} exited ({outcome:?}); waiting {}s before running it again (confirm, or fix the config and roll back)",
            rec.to,
            wait.as_secs()
        ));
        if self.wait(wait, timings.poll) {
            // No daemon is running: a clean stop.
            return Flow::End(End::Exit(Outcome::Exited(0)));
        }
        Flow::Hold
    }

    /// Waits `wait` on the monotonic clock, looking for a stop every `poll`; true when a
    /// stop ended it. Saturating: a wait of any length cannot overflow the clock.
    fn wait(&self, wait: Duration, poll: Duration) -> bool {
        let until = self.clock.now().saturating_add(wait);
        while self.clock.now() < until {
            if self.stop.received() {
                return true;
            }
            self.clock
                .sleep(poll.min(until.saturating_sub(self.clock.now())));
        }
        self.stop.received()
    }

    /// Outside a switch the launcher `exec`s and is not the daemon's parent, so a crash
    /// loop shows only as the supervisor starting it again and again. The start history
    /// (`start-history.json`, written here and nowhere else) records each `exec`: a run
    /// shorter than `launcher.burst_window_s` is a quick exit, and from
    /// `launcher.burst_threshold` quick exits in a row on the launcher waits a capped
    /// exponential backoff before the `exec` and logs `crash-looping`. Another release or
    /// switch (nonce), or a run past the window, starts the history over. A history that
    /// cannot be read is empty; one that cannot be written is logged; neither blocks the
    /// `exec`. A stop during the wait ends the launcher with exit 0.
    ///
    /// `Ok(end)` is how the start ends. `Err(waited)` means it waited: decide again, and
    /// pass `waited` back so the same `exec` is not waited for twice.
    fn before_exec(&self, end: End, waited: Option<Waited>) -> Result<End, Waited> {
        let End::Exec { release, .. } = &end else {
            return Ok(end);
        };
        let release = release.clone();
        let nonce = match self.ctx.snapshot().map(|s| s.record) {
            Ok(RecordRead::Record(rec)) => Some(rec.nonce),
            _ => None,
        };
        if let Some(w) = waited.filter(|w| w.release == release && w.nonce == nonce) {
            // Nothing changed during the wait: exec what it waited for.
            self.record_exec(
                StartHistory {
                    release,
                    nonce,
                    last_exec_unix: 0,
                    quick_exits: w.quick_exits,
                    backoff_until_unix: None,
                },
                w.started_wall,
                w.started,
            );
            return Ok(end);
        }
        let settings = self.ctx.settings();
        let read = self.ctx.start_history();
        if let HistoryRead::Unreadable(why) = &read {
            (self.log)(&format!(
                "start history {why}; reading it as empty and rewriting it"
            ));
        }
        let started_wall = self.ctx.clock.now_unix();
        let started = self.clock.now();
        let burst = BurstStart::decide(
            read.history(),
            release.as_deref(),
            nonce.as_deref(),
            started_wall,
            &settings,
        );
        let mut history = StartHistory {
            release,
            nonce,
            last_exec_unix: read.history().map_or(started_wall, |h| h.last_exec_unix),
            quick_exits: burst.quick_exits,
            backoff_until_unix: None,
        };
        if burst.wait_s == 0 {
            self.record_exec(history, started_wall, started);
            return Ok(end);
        }
        (self.log)(&format!(
            "crash-looping: {} has exited {} times in a row within launcher.burst_window_s ({}s) of its start; waiting {}s before running it again",
            history.release.as_deref().unwrap_or("current"),
            burst.quick_exits,
            settings.launcher_burst_window_s,
            burst.wait_s
        ));
        history.backoff_until_unix = Some(started_wall.saturating_add(burst.wait_s));
        self.record_history(&history);
        let poll = Duration::from_secs(settings.launcher_poll_s);
        if self.wait(Duration::from_secs(burst.wait_s), poll) {
            (self.log)("stopped during the crash-loop backoff");
            return Ok(End::Exit(Outcome::Exited(0)));
        }
        Err(Waited {
            release: history.release,
            nonce: history.nonce,
            quick_exits: burst.quick_exits,
            started_wall,
            started,
        })
    }

    /// Records the `exec` at the wall time `started_wall` plus the monotonic time since
    /// `started` (so a wall-clock step during a wait does not move it).
    fn record_exec(&self, mut history: StartHistory, started_wall: u64, started: Duration) {
        let waited = self.clock.now().saturating_sub(started).as_secs();
        history.last_exec_unix = started_wall.saturating_add(waited);
        history.backoff_until_unix = None;
        self.record_history(&history);
    }

    /// Writes the start history; a failure is logged and never blocks the `exec`.
    fn record_history(&self, history: &StartHistory) {
        if let Err(e) = self.ctx.write_start_history(history) {
            (self.log)(&format!("cannot record the start history: {e}"));
        }
    }
}

/// How the launcher ends after a stop in the `rollback-refused` hold: as the daemon did
/// when the stop killed it (128 + the signal), else 0, never with an earlier crash code.
fn stopped(outcome: Outcome) -> Outcome {
    match outcome {
        Outcome::Signaled(sig) => Outcome::Signaled(sig),
        Outcome::Exited(_) => Outcome::Exited(0),
    }
}

/// A crash-loop wait that ran to its end: the `exec` it was for, so the decision after
/// it does not wait twice for the same one.
#[derive(Debug)]
pub(crate) struct Waited {
    release: Option<String>,
    nonce: Option<String>,
    quick_exits: u64,
    /// The wall time the waiting start began.
    started_wall: u64,
    /// The monotonic time it began.
    started: Duration,
}

/// One attempt's hang bookkeeping, all on the monotonic clock.
#[derive(Debug)]
struct Watch {
    /// When the attempt's child started.
    started: Duration,
    /// `ready_timeout_s`.
    ready_timeout: Duration,
    /// When `ready` was first seen.
    ready_at: Option<Duration>,
    /// The last control-record token seen.
    stamp: Option<String>,
    /// When the token last changed (or `ready` was first seen).
    changed_at: Duration,
}

// ---- the real side effects
// ---------------------------------------------------------------------

/// A daemon started with `std::process::Command`, its stdio inherited. It holds the
/// release's `.inuse` shared for as long as it runs (inherited across the spawn, so the
/// daemon keeps holding it too).
struct ProcessChild {
    child: std::process::Child,
    _inuse: Option<std::fs::File>,
}

impl Child for ProcessChild {
    fn pid(&self) -> u32 {
        self.child.id()
    }

    fn try_wait(&mut self) -> io::Result<Option<Outcome>> {
        use std::os::unix::process::ExitStatusExt;
        Ok(self
            .child
            .try_wait()?
            .map(|status| match (status.code(), status.signal()) {
                (Some(code), _) => Outcome::Exited(code),
                (None, Some(sig)) => Outcome::Signaled(sig),
                (None, None) => Outcome::Exited(1),
            }))
    }

    fn terminate(&mut self) {
        if let Some(pid) = i32::try_from(self.child.id())
            .ok()
            .and_then(rustix::process::Pid::from_raw)
        {
            let _ = rustix::process::kill_process(pid, rustix::process::Signal::TERM);
        }
    }

    fn kill(&mut self) {
        // SIGKILL, then reap it, so no zombie is left even on the paths that stop waiting.
        let _ = self.child.kill();
        let _ = self.child.wait();
    }
}

/// Spawns the daemon for real.
#[derive(Debug)]
struct ProcessSpawner {
    releases: PathBuf,
}

impl Spawner for ProcessSpawner {
    fn spawn(
        &self,
        program: &Path,
        args: &[OsString],
        attempt: Option<(&str, u64)>,
    ) -> io::Result<Box<dyn Child>> {
        let inuse = hold_inuse(program, &self.releases);
        let mut cmd = std::process::Command::new(program);
        cmd.args(args);
        match attempt {
            Some((nonce, n)) => cmd
                .env(ATTEMPT_NONCE_ENV, nonce)
                .env(ATTEMPT_ENV, n.to_string()),
            None => cmd.env_remove(ATTEMPT_NONCE_ENV).env_remove(ATTEMPT_ENV),
        };
        let child = cmd.spawn()?;
        Ok(Box::new(ProcessChild {
            child,
            _inuse: inuse,
        }))
    }
}

/// Takes `.inuse` of the release `program` runs from, kept across `exec` or the spawn
/// (best effort: a release without `.inuse` predates it, and current is never pruned).
fn hold_inuse(program: &Path, releases: &Path) -> Option<std::fs::File> {
    let release = program.parent()?.parent()?;
    if release.parent()? != releases {
        return None;
    }
    match super::inuse::hold_for_exec(release) {
        Ok(file) => file,
        Err(why) => {
            eprintln!("{}: {why}", crate::LAUNCHER_NAME);
            None
        }
    }
}

/// The host daemon's control record (`$BH_HOME/run/host-daemon/daemon-*.json`) whose
/// `pid` is the child's: its modification time and size change on every refresh.
#[derive(Debug)]
struct ControlRecordLiveness {
    dir: PathBuf,
}

impl Liveness for ControlRecordLiveness {
    fn stamp(&self, pid: u32) -> Option<String> {
        for entry in std::fs::read_dir(&self.dir).ok()?.flatten() {
            let name = entry.file_name();
            let name = name.to_string_lossy();
            if !(name.starts_with("daemon-") && name.ends_with(".json")) {
                continue;
            }
            let path = entry.path();
            let Ok(text) = std::fs::read_to_string(&path) else {
                continue;
            };
            let owner = serde_json::from_str::<Value>(&text)
                .ok()
                .and_then(|v| v.get("pid").and_then(Value::as_u64));
            if owner != Some(u64::from(pid)) {
                continue;
            }
            let meta = std::fs::metadata(&path).ok()?;
            let modified = meta
                .modified()
                .ok()?
                .duration_since(std::time::UNIX_EPOCH)
                .ok()?;
            return Some(format!("{}:{}", modified.as_nanos(), meta.len()));
        }
        None
    }
}

/// Stop signals for real: a thread notes every TERM, INT, HUP and QUIT, and forwards the
/// ones another process sent to the child being watched (a terminal's signal already
/// reached the child, which shares its process group).
#[derive(Debug)]
struct SignalStop {
    received: std::sync::Arc<std::sync::atomic::AtomicBool>,
    pid: std::sync::Arc<std::sync::atomic::AtomicI32>,
}

impl SignalStop {
    fn install() -> io::Result<Self> {
        use std::sync::atomic::{AtomicBool, AtomicI32, Ordering};
        use std::sync::Arc;

        use signal_hook::consts::{SIGHUP, SIGINT, SIGQUIT, SIGTERM};
        use signal_hook::iterator::exfiltrator::origin::WithOrigin;
        use signal_hook::iterator::SignalsInfo;
        use signal_hook::low_level::siginfo::Cause;

        let mut signals = SignalsInfo::<WithOrigin>::new([SIGINT, SIGTERM, SIGHUP, SIGQUIT])?;
        let received = Arc::new(AtomicBool::new(false));
        let pid = Arc::new(AtomicI32::new(0));
        let (flag, target) = (Arc::clone(&received), Arc::clone(&pid));
        std::thread::Builder::new()
            .name("bh-host-launch-signals".into())
            .spawn(move || {
                for origin in signals.forever() {
                    flag.store(true, Ordering::SeqCst);
                    let seen = crate::process::SignalOrigin {
                        sent_by_process: matches!(origin.cause, Cause::Sent(_)),
                        has_sender: origin.process.is_some_and(|p| p.pid != 0),
                    };
                    let sig = match origin.signal {
                        SIGINT => rustix::process::Signal::INT,
                        SIGHUP => rustix::process::Signal::HUP,
                        SIGQUIT => rustix::process::Signal::QUIT,
                        _ => rustix::process::Signal::TERM,
                    };
                    if let (true, Some(child)) = (
                        seen.should_forward(),
                        rustix::process::Pid::from_raw(target.load(Ordering::SeqCst)),
                    ) {
                        let _ = rustix::process::kill_process(child, sig);
                    }
                }
            })?;
        Ok(Self { received, pid })
    }
}

impl Stop for SignalStop {
    fn received(&self) -> bool {
        self.received.load(std::sync::atomic::Ordering::SeqCst)
    }

    fn watch(&self, pid: u32) {
        self.pid.store(
            i32::try_from(pid).unwrap_or(0),
            std::sync::atomic::Ordering::SeqCst,
        );
    }
}

/// Runs the start mode for real and ends this process the way it says.
pub(crate) fn start(ctx: &Context<'_>, daemon_args: Vec<OsString>) -> std::process::ExitCode {
    use std::process::ExitCode;
    let name = crate::LAUNCHER_NAME;
    let stop = match SignalStop::install() {
        Ok(stop) => stop,
        Err(e) => {
            eprintln!("{name}: cannot watch for stop signals: {e}");
            return ExitCode::from(69);
        }
    };
    let clock = crate::payload::SystemClock(std::time::Instant::now());
    let check = super::check::ProcessCheck {
        timeout: Duration::from_secs(super::check::DEFAULT_TIMEOUT_S),
        clock: &clock,
    };
    let spawner = ProcessSpawner {
        releases: ctx.home.releases(),
    };
    let liveness = ControlRecordLiveness {
        dir: ctx.home.root().join("run").join("host-daemon"),
    };
    let log = |line: &str| eprintln!("{name}: {line}");
    let launcher = Launcher {
        ctx,
        clock: &clock,
        spawner: &spawner,
        check: &check,
        liveness: &liveness,
        stop: &stop,
        daemon_args,
        log: &log,
    };
    match launcher.run() {
        End::Exec { program, .. } => {
            let _inuse = hold_inuse(&program, &ctx.home.releases());
            // Outside an attempt the daemon reports for none: never pass one on.
            let err = {
                use std::os::unix::process::CommandExt;
                std::process::Command::new(&program)
                    .args(&launcher.daemon_args)
                    .env_remove(ATTEMPT_NONCE_ENV)
                    .env_remove(ATTEMPT_ENV)
                    .exec()
            };
            eprintln!("{name}: cannot run {}: {err}", program.display());
            ExitCode::from(69)
        }
        End::Exit(outcome) => crate::process::finish(outcome),
        End::Fail(code, why) => {
            eprintln!("{name}: {why}");
            ExitCode::from(code)
        }
    }
}
