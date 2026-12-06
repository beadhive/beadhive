//! The launcher's start mode against real files (real `rename(2)` and `flock` on scratch
//! trees) with every process, signal and clock faked: the daemon is a scripted
//! [`Child`], time moves only when the launcher sleeps on the [`FakeClock`], and nothing
//! here sleeps for real or runs a real daemon.

#![allow(clippy::unwrap_used, clippy::expect_used, clippy::panic)]

use std::cell::{Cell, RefCell};
use std::collections::VecDeque;
use std::ffi::OsString;
use std::os::unix::fs::MetadataExt;
use std::path::{Path, PathBuf};
use std::rc::Rc;
use std::time::Duration;
use std::{fs, io};

use super::check::{CheckRun, ConfigCheck, CONTRACT_SINCE};
use super::launch::{Child, End, Launcher, Liveness, Spawner, Stop, Timings};
use super::record::{
    capped_backoff, read_record, BurstStart, RecordRead, RuntimeSettings, StartHistory, State,
    SwitchRecord, MAX_BACKOFF_S,
};
use super::store::{Faults, NoFaults, Step, WallClock};
use super::tests::{ctx, fx, guard, rel, Counter, Fx};
use crate::payload::Clock;
use crate::process::Outcome;

fn secs(s: u64) -> Duration {
    Duration::from_secs(s)
}

type Event = (Duration, Box<dyn Fn()>);

/// Time moves only when slept on; scripted events fire as it passes them.
#[derive(Default)]
struct FakeClock {
    now: Cell<Duration>,
    events: RefCell<Vec<Event>>,
}

impl FakeClock {
    fn at(&self, t: u64, f: impl Fn() + 'static) {
        self.events.borrow_mut().push((secs(t), Box::new(f)));
    }
}

impl Clock for FakeClock {
    fn now(&self) -> Duration {
        self.now.get()
    }

    fn sleep(&self, d: Duration) {
        let now = self.now.get().saturating_add(d);
        self.now.set(now);
        let due: Vec<Event> = {
            let mut events = self.events.borrow_mut();
            let (due, rest) = events.drain(..).partition(|(t, _)| *t <= now);
            *events = rest;
            due
        };
        for (_, f) in due {
            f();
        }
    }
}

/// How one scripted daemon behaves.
#[derive(Clone, Copy, Debug)]
struct Spec {
    /// Exits by itself at this time (seconds on the fake clock), or never.
    exit_at: Option<u64>,
    /// How it exits by itself.
    code: Outcome,
    /// Whether TERM stops it (a hung daemon may ignore it).
    obeys_term: bool,
}

fn exits(at: u64, code: i32) -> Spec {
    Spec {
        exit_at: Some(at),
        code: Outcome::Exited(code),
        obeys_term: true,
    }
}

fn runs_forever() -> Spec {
    Spec {
        exit_at: None,
        code: Outcome::Exited(0),
        obeys_term: true,
    }
}

struct FakeChild {
    clock: Rc<FakeClock>,
    spec: Spec,
    ended: Option<Outcome>,
    signals: Rc<RefCell<Vec<&'static str>>>,
}

impl Child for FakeChild {
    fn pid(&self) -> u32 {
        4242
    }

    fn try_wait(&mut self) -> io::Result<Option<Outcome>> {
        if self.ended.is_none()
            && self
                .spec
                .exit_at
                .is_some_and(|t| self.clock.now() >= secs(t))
        {
            self.ended = Some(self.spec.code);
        }
        Ok(self.ended)
    }

    fn terminate(&mut self) {
        self.signals.borrow_mut().push("TERM");
        if self.spec.obeys_term {
            self.ended.get_or_insert(Outcome::Signaled(15));
        }
    }

    fn kill(&mut self) {
        self.signals.borrow_mut().push("KILL");
        self.ended.get_or_insert(Outcome::Signaled(9));
    }
}

/// One spawn the launcher made.
#[derive(Debug)]
struct Spawned {
    program: PathBuf,
    /// When (fake clock).
    at: Duration,
    /// `switch.lock` could be taken by another open file description at that moment.
    lock_free: bool,
    /// The attempt passed to the child (nonce, n), if any.
    attempt: Option<(String, u64)>,
}

struct FakeSpawner {
    clock: Rc<FakeClock>,
    home: PathBuf,
    specs: RefCell<VecDeque<Spec>>,
    spawned: RefCell<Vec<Spawned>>,
    signals: Rc<RefCell<Vec<&'static str>>>,
}

fn lock_is_free(home: &Path) -> bool {
    let file = fs::OpenOptions::new()
        .read(true)
        .write(true)
        .open(home.join("switch.lock"))
        .unwrap();
    file.try_lock().is_ok()
}

impl Spawner for FakeSpawner {
    fn spawn(
        &self,
        program: &Path,
        _args: &[OsString],
        attempt: Option<(&str, u64)>,
    ) -> io::Result<Box<dyn Child>> {
        self.spawned.borrow_mut().push(Spawned {
            program: program.to_path_buf(),
            at: self.clock.now(),
            lock_free: lock_is_free(&self.home),
            attempt: attempt.map(|(nonce, n)| (nonce.to_string(), n)),
        });
        let spec = self
            .specs
            .borrow_mut()
            .pop_front()
            .expect("the launcher spawned more daemons than the test scripted");
        Ok(Box::new(FakeChild {
            clock: Rc::clone(&self.clock),
            spec,
            ended: None,
            signals: Rc::clone(&self.signals),
        }))
    }
}

#[derive(Default)]
struct FakeLiveness(Rc<RefCell<Option<String>>>);

impl Liveness for FakeLiveness {
    fn stamp(&self, _pid: u32) -> Option<String> {
        self.0.borrow().clone()
    }
}

#[derive(Default)]
struct FakeStop {
    received: Rc<Cell<bool>>,
    watched: RefCell<Vec<u32>>,
}

impl Stop for FakeStop {
    fn received(&self) -> bool {
        self.received.get()
    }

    fn watch(&self, pid: u32) {
        self.watched.borrow_mut().push(pid);
    }
}

/// `from`'s `bh config validate`: answers the queued codes (0 when empty), checking that
/// `switch.lock` is free while it runs. `since` is the trait's default (the shipped
/// [`CONTRACT_SINCE`]) unless overridden.
struct FakeCheck {
    home: PathBuf,
    codes: RefCell<VecDeque<i32>>,
    since: Option<&'static str>,
    runs: Cell<u32>,
}

impl ConfigCheck for FakeCheck {
    fn run(&self, bh: &Path) -> CheckRun {
        assert!(bh.ends_with("releases/1.0.0/bin/bh"), "{}", bh.display());
        assert!(
            lock_is_free(&self.home),
            "switch.lock is held during the check"
        );
        self.runs.set(self.runs.get() + 1);
        CheckRun::Exited(self.codes.borrow_mut().pop_front().unwrap_or(0))
    }

    fn contract_since(&self) -> Option<&str> {
        self.since
    }
}

/// The wall clock a launcher start reads (one value per start: a test sets it).
struct Wall(Cell<u64>);

impl WallClock for Wall {
    fn now_unix(&self) -> u64 {
        self.0.get()
    }
}

struct H {
    f: Fx,
    clock: Rc<FakeClock>,
    wall: Wall,
    spawner: FakeSpawner,
    check: FakeCheck,
    liveness: FakeLiveness,
    stop: FakeStop,
    logs: RefCell<Vec<String>>,
}

impl H {
    fn new(name: &str) -> Self {
        let f = fx(&format!("launch-{name}"));
        let clock = Rc::new(FakeClock::default());
        let home = f.home.clone();
        Self {
            spawner: FakeSpawner {
                clock: Rc::clone(&clock),
                home: home.clone(),
                specs: RefCell::new(VecDeque::new()),
                spawned: RefCell::new(Vec::new()),
                signals: Rc::new(RefCell::new(Vec::new())),
            },
            check: FakeCheck {
                home,
                codes: RefCell::new(VecDeque::new()),
                since: CONTRACT_SINCE,
                runs: Cell::new(0),
            },
            f,
            clock,
            wall: Wall(Cell::new(super::tests::CLOCK.now_unix())),
            liveness: FakeLiveness::default(),
            stop: FakeStop::default(),
            logs: RefCell::new(Vec::new()),
        }
    }

    /// 1.0.0 and 2.0.0 sealed, `current` on `to` (2.0.0) under a `state` record.
    fn switched(name: &str, state: &str, why: Option<&str>, n: u64) -> Self {
        let h = Self::new(name);
        h.f.two();
        h.f.link("current", "2.0.0");
        h.f.record(state, why, n);
        h
    }

    fn script(&self, specs: &[Spec]) {
        self.spawner
            .specs
            .borrow_mut()
            .extend(specs.iter().copied());
    }

    fn settings(&self, json: &str) {
        fs::write(self.f.h().runtime_json(), json).unwrap();
    }

    fn launch_with(&self, faults: &dyn Faults) -> End {
        let entropy = Counter::default();
        let mut c = ctx(&self.f, faults, &entropy);
        c.clock = &self.wall;
        let log = |line: &str| self.logs.borrow_mut().push(line.to_string());
        let launcher = Launcher {
            ctx: &c,
            clock: &*self.clock,
            spawner: &self.spawner,
            check: &self.check,
            liveness: &self.liveness,
            stop: &self.stop,
            daemon_args: Vec::new(),
            log: &log,
        };
        launcher.run()
    }

    fn launch(&self) -> End {
        self.launch_with(&NoFaults)
    }

    fn daemon(&self, v: &str) -> PathBuf {
        self.f
            .h()
            .release(v)
            .join("bin")
            .join(format!("bh-host-daemon{}", std::env::consts::EXE_SUFFIX))
    }

    fn exec(&self, v: &str) -> End {
        End::Exec {
            release: Some(v.to_string()),
            program: self.daemon(v),
        }
    }

    fn spawns(&self) -> usize {
        self.spawner.spawned.borrow().len()
    }

    fn logged(&self, needle: &str) -> bool {
        self.logs.borrow().iter().any(|l| l.contains(needle))
    }
}

/// Rewrites `switch.json` under `home` (standing in for the daemon's own writes).
fn edit(home: &Path, f: impl FnOnce(&mut SwitchRecord)) {
    let path = home.join("switch.json");
    let RecordRead::Record(mut rec) = read_record(fs::read_to_string(&path).ok().as_deref()) else {
        panic!("no record to edit");
    };
    f(&mut rec);
    fs::write(path, rec.to_json()).unwrap();
}

// ---- rule 1: not unconfirmed -> exec current
// -------------------------------------------

#[test]
fn rule_1_execs_current_when_nothing_is_unconfirmed() {
    let _guard = guard();
    // No record.
    let h = H::new("r1-none");
    h.f.two();
    assert_eq!(h.launch(), h.exec("1.0.0"));
    assert_eq!(h.spawns(), 0);
    // A confirmed switch.
    let h = H::switched("r1-confirmed", "confirmed", None, 1);
    h.f.link("previous", "1.0.0");
    assert_eq!(h.launch(), h.exec("2.0.0"));
    // A rolled-back record whose pointer flip did not land: reconcile first, then from.
    let h = H::switched("r1-rolled", "rolled-back", Some("crash-loop"), 3);
    assert_eq!(h.launch(), h.exec("1.0.0"));
    assert_eq!(h.f.current(), rel("1.0.0"));
    // Nothing to run at all.
    let h = H::new("r1-empty");
    assert!(matches!(h.launch(), End::Fail(69, _)));
}

#[test]
fn an_unreadable_record_or_the_inconsistent_row_runs_current_and_never_rolls_back() {
    let _guard = guard();
    let h = H::new("r1-unreadable");
    h.f.two();
    h.f.link("current", "2.0.0");
    fs::write(h.f.h().switch_json(), "{not json").unwrap();
    h.settings(r#"{"max_failures": 1}"#);
    assert_eq!(h.launch(), h.exec("2.0.0"));
    assert_eq!(
        fs::read_to_string(h.f.h().switch_json()).unwrap(),
        "{not json"
    );
    assert_eq!(h.check.runs.get(), 0);
    // `current` moved by hand to a third release: reported, not repaired, run as is.
    let h = H::switched("r1-inconsistent", "pending", None, 1);
    h.f.sealed("3.0.0");
    h.f.link("current", "3.0.0");
    let before = h.f.raw();
    assert_eq!(h.launch(), h.exec("3.0.0"));
    assert_eq!(h.f.raw(), before);
    assert_eq!(h.spawns(), 0);
}

// ---- rule 3: attempts and unplanned-exit counting
// --------------------------------------

#[test]
fn rule_3_opens_an_attempt_and_runs_to_as_a_child_with_the_lock_released() {
    let _guard = guard();
    let h = H::switched("r3-open", "pending", None, 0);
    edit(&h.f.home, |r| r.attempt.ready = Some("ready".into()));
    h.script(&[exits(5, 3)]);
    let end = h.launch();
    // The child's status is the launcher's.
    assert_eq!(end, End::Exit(Outcome::Exited(3)));
    let spawned = h.spawner.spawned.borrow();
    assert_eq!(spawned.len(), 1);
    assert_eq!(spawned.first().unwrap().program, h.daemon("2.0.0"));
    // The child is told which attempt of which switch it runs (BH_HOST_LAUNCH_NONCE and
    // BH_HOST_LAUNCH_ATTEMPT), so it reports ready only for that attempt.
    assert_eq!(
        spawned.first().unwrap().attempt,
        Some((super::tests::NONCE.to_string(), 1))
    );
    assert!(
        spawned.first().unwrap().lock_free,
        "switch.lock must be released before the spawn"
    );
    assert_eq!(h.stop.watched.borrow().as_slice(), &[4242, 0]);
    // Attempt 1 opened (ready cleared), and the exit counted.
    let rec = h.f.rec();
    assert_eq!((rec.attempt.n, rec.attempt.ready.as_deref()), (1, None));
    assert_eq!((rec.state, rec.failures), (State::Pending, 1));
    assert!(lock_is_free(&h.f.home));
}

#[test]
fn planned_exits_are_never_counted() {
    let _guard = guard();
    // The launcher itself received a stop signal: planned, whatever the child's status.
    let h = H::switched("planned-stop", "pending", None, 0);
    h.script(&[exits(8, 143)]);
    let stop = Rc::clone(&h.stop.received);
    h.clock.at(3, move || stop.set(true));
    assert_eq!(h.launch(), End::Exit(Outcome::Exited(143)));
    assert_eq!(h.f.rec().failures, 0);
    // Exit 0 after this attempt wrote a transition (the gate confirmed): planned.
    let h = H::switched("planned-confirm", "pending", None, 0);
    h.script(&[exits(8, 0)]);
    let home = h.f.home.clone();
    h.clock.at(4, move || {
        edit(&home, |r| {
            r.attempt.ready = Some("ready".into());
            r.state = State::Confirmed;
        });
    });
    assert_eq!(h.launch(), End::Exit(Outcome::Exited(0)));
    assert_eq!(h.f.rec().failures, 0);
    // Exit 0 with no transition is unplanned: counted, so an exit-0 loop rolls back.
    let h = H::switched("unplanned-zero", "pending", None, 0);
    h.script(&[exits(8, 0)]);
    assert_eq!(h.launch(), End::Exit(Outcome::Exited(0)));
    assert_eq!(h.f.rec().failures, 1);
    // A killing signal the launcher did not receive is unplanned too.
    let h = H::switched("unplanned-signal", "pending", None, 0);
    h.script(&[Spec {
        exit_at: Some(2),
        code: Outcome::Signaled(11),
        obeys_term: true,
    }]);
    assert_eq!(h.launch(), End::Exit(Outcome::Signaled(11)));
    assert_eq!(h.f.rec().failures, 1);
}

/// A daemon that cannot be started.
struct NoSpawn;

impl Spawner for NoSpawn {
    fn spawn(
        &self,
        _: &Path,
        _: &[OsString],
        _: Option<(&str, u64)>,
    ) -> io::Result<Box<dyn Child>> {
        Err(io::Error::from(io::ErrorKind::NotFound))
    }
}

#[test]
fn a_daemon_that_cannot_start_is_a_failure() {
    let _guard = guard();
    let h = H::switched("no-spawn", "pending", None, 0);
    let entropy = Counter::default();
    let c = ctx(&h.f, &NoFaults, &entropy);
    let log = |_: &str| {};
    let end = Launcher {
        ctx: &c,
        clock: &*h.clock,
        spawner: &NoSpawn,
        check: &h.check,
        liveness: &h.liveness,
        stop: &h.stop,
        daemon_args: Vec::new(),
        log: &log,
    }
    .run();
    assert_eq!(end, End::Exit(Outcome::Exited(69)));
    assert_eq!(h.f.rec().failures, 1);
}

// ---- crash-loop rollback after max_failures
// --------------------------------------------

#[test]
fn the_failure_that_reaches_max_failures_rolls_back_as_a_crash_loop_and_runs_from() {
    let _guard = guard();
    let h = H::switched("crash-loop", "pending", None, 2);
    h.settings(r#"{"max_failures": 3}"#);
    edit(&h.f.home, |r| r.failures = 2);
    h.script(&[exits(1, 1)]);
    // Failure 3 of 3: from's check runs (lock free, see FakeCheck), then rolled-back and
    // current := from, then the next decision execs from.
    assert_eq!(h.launch(), h.exec("1.0.0"));
    assert_eq!(h.check.runs.get(), 1);
    let rec = h.f.rec();
    assert_eq!(
        (
            rec.state,
            rec.reason.as_deref(),
            rec.failures,
            rec.attempt.n
        ),
        (State::RolledBack, Some("crash-loop"), 3, 3)
    );
    assert_eq!(h.f.current(), rel("1.0.0"));
}

#[test]
fn rule_2_rolls_back_at_start_when_the_count_already_reached_the_limit() {
    let _guard = guard();
    // A launcher that died between counting and rolling back (or a lowered limit).
    let h = H::switched("rule-2", "held", Some("gate-timeout"), 4);
    h.settings(r#"{"max_failures": 2}"#);
    edit(&h.f.home, |r| r.failures = 3);
    assert_eq!(h.launch(), h.exec("1.0.0"));
    assert_eq!(h.spawns(), 0, "no attempt is opened past the limit");
    let rec = h.f.rec();
    assert_eq!(
        (rec.state, rec.reason.as_deref(), rec.held_since.as_deref()),
        (State::RolledBack, Some("crash-loop"), None)
    );
}

// ---- hangs: ready timeout and liveness
// -------------------------------------------------

#[test]
fn a_ready_timeout_stops_the_daemon_and_counts_a_startup_hang() {
    let _guard = guard();
    let h = H::switched("hang-ready", "pending", None, 0);
    h.settings(r#"{"ready_timeout_s": 30, "max_failures": 1}"#);
    h.script(&[runs_forever()]);
    // Never ready: TERM at 30 s on the monotonic clock, counted, and with max_failures 1
    // rolled back as a startup hang.
    assert_eq!(h.launch(), h.exec("1.0.0"));
    assert_eq!(h.spawner.signals.borrow().as_slice(), &["TERM"]);
    assert!(h.clock.now() >= secs(30) && h.clock.now() < secs(32));
    let rec = h.f.rec();
    assert_eq!(
        (rec.state, rec.reason.as_deref(), rec.failures),
        (State::RolledBack, Some("startup-hang"), 1)
    );
}

#[test]
fn a_daemon_that_ignores_term_is_killed_after_the_grace() {
    let _guard = guard();
    let h = H::switched("hang-kill", "pending", None, 0);
    h.settings(r#"{"ready_timeout_s": 30}"#);
    h.script(&[Spec {
        exit_at: None,
        code: Outcome::Exited(0),
        obeys_term: false,
    }]);
    assert_eq!(h.launch(), End::Exit(Outcome::Signaled(9)));
    assert_eq!(h.spawner.signals.borrow().as_slice(), &["TERM", "KILL"]);
    assert!(h.clock.now() >= secs(40));
    assert_eq!(h.f.rec().failures, 1);
}

#[test]
fn a_ready_daemon_whose_control_record_stops_changing_is_a_liveness_hang() {
    let _guard = guard();
    let h = H::switched("hang-live", "pending", None, 0);
    h.settings(r#"{"ready_timeout_s": 30}"#);
    h.script(&[runs_forever()]);
    let home = h.f.home.clone();
    h.clock.at(5, move || {
        edit(&home, |r| r.attempt.ready = Some("ready".into()));
    });
    *h.liveness.0.borrow_mut() = Some("t0".into());
    for t in [10, 20, 40] {
        let live = Rc::clone(&h.liveness.0);
        h.clock
            .at(t, move || *live.borrow_mut() = Some(format!("t{t}")));
    }
    assert_eq!(h.launch(), End::Exit(Outcome::Signaled(15)));
    // The last refresh was at 40 s, so the hang fires at 70 s, not at 30 s.
    assert!(
        h.clock.now() >= secs(70) && h.clock.now() < secs(72),
        "{:?}",
        h.clock.now()
    );
    assert_eq!(h.f.rec().failures, 1);
    assert!(h.logged("control record has not changed"));
}

#[test]
fn a_daemon_with_no_control_record_is_not_judged_by_liveness() {
    let _guard = guard();
    let h = H::switched("live-none", "pending", None, 0);
    h.settings(r#"{"ready_timeout_s": 30}"#);
    h.script(&[exits(500, 1)]);
    let home = h.f.home.clone();
    h.clock.at(5, move || {
        edit(&home, |r| r.attempt.ready = Some("ready".into()));
    });
    assert_eq!(h.launch(), End::Exit(Outcome::Exited(1)));
    assert!(h.spawner.signals.borrow().is_empty());
    assert!(h.clock.now() >= secs(500));
}

#[test]
fn load_inconclusive_is_never_counted_as_a_ready_timeout() {
    let _guard = guard();
    let h = H::switched("load-inc", "pending", None, 0);
    h.settings(r#"{"ready_timeout_s": 30, "max_failures": 1}"#);
    let home = h.f.home.clone();
    h.clock.at(10, move || {
        edit(&home, |r| {
            r.attempt.ready = Some("load-inconclusive".into());
        });
    });
    // The operator stops the unit at 900 s, long past ready_timeout_s; the forwarded
    // signal ends the daemon a second later. No TERM from the launcher, no failure, no
    // rollback.
    let stop = Rc::clone(&h.stop.received);
    h.clock.at(900, move || stop.set(true));
    h.script(&[Spec {
        exit_at: Some(901),
        code: Outcome::Signaled(15),
        obeys_term: true,
    }]);
    assert_eq!(h.launch(), End::Exit(Outcome::Signaled(15)));
    assert!(
        h.spawner.signals.borrow().is_empty(),
        "the launcher never stopped it"
    );
    let rec = h.f.rec();
    assert_eq!((rec.state, rec.failures), (State::Pending, 0));
    assert_eq!(h.check.runs.get(), 0);
}

#[test]
fn liveness_still_applies_while_the_daemon_reports_load_inconclusive() {
    let _guard = guard();
    let h = H::switched("load-inc-live", "pending", None, 0);
    h.settings(r#"{"ready_timeout_s": 30}"#);
    h.script(&[runs_forever()]);
    let home = h.f.home.clone();
    h.clock.at(5, move || {
        edit(&home, |r| {
            r.attempt.ready = Some("load-inconclusive".into());
        });
    });
    *h.liveness.0.borrow_mut() = Some("t0".into());
    let live = Rc::clone(&h.liveness.0);
    h.clock
        .at(20, move || *live.borrow_mut() = Some("t20".into()));
    // Refreshed at 20 s, then silent: a liveness hang at 50 s, though never `ready`.
    assert_eq!(h.launch(), End::Exit(Outcome::Signaled(15)));
    assert!(
        h.clock.now() >= secs(50) && h.clock.now() < secs(52),
        "{:?}",
        h.clock.now()
    );
    assert_eq!(h.f.rec().failures, 1);
    assert!(h.logged("up (load-inconclusive)"));
}

#[test]
fn the_poll_and_the_grace_come_from_runtime_json() {
    let _guard = guard();
    let h = H::switched("timings", "pending", None, 0);
    h.settings(r#"{"ready_timeout_s": 30, "launcher": {"poll_s": 7, "stop_grace_s": 21}}"#);
    h.script(&[Spec {
        exit_at: None,
        code: Outcome::Exited(0),
        obeys_term: false,
    }]);
    assert_eq!(h.launch(), End::Exit(Outcome::Signaled(9)));
    // Polls at 0, 7, ..., 35 (TERM), then KILL at the first poll 21 s later (56).
    assert_eq!(h.clock.now(), secs(63));
}

#[test]
fn a_daemon_that_exits_non_zero_after_its_own_rollback_is_not_counted() {
    let _guard = guard();
    // The gate rolled back (the record is `rolled-back`, `current` is `from`), then the
    // daemon exited 75 for a restart: not counted, and the launcher ends with 75, a
    // non-zero status, so the supervisor starts it again (onto `from`).
    let h = H::switched("gate-rollback", "pending", None, 0);
    h.script(&[exits(20, 75)]);
    let home = h.f.home.clone();
    h.clock.at(10, move || {
        edit(&home, |r| {
            r.attempt.ready = Some("ready".into());
            r.state = State::RolledBack;
            r.reason = Some("hq-refused".into());
        });
        let current = home.join("current");
        fs::remove_file(&current).unwrap();
        std::os::unix::fs::symlink("releases/1.0.0", &current).unwrap();
    });
    assert_eq!(h.launch(), End::Exit(Outcome::Exited(75)));
    let rec = h.f.rec();
    assert_eq!((rec.state, rec.failures), (State::RolledBack, 0));
}

#[test]
fn nothing_is_counted_once_the_switch_leaves_unconfirmed() {
    let _guard = guard();
    let h = H::switched("confirmed-mid", "pending", None, 0);
    h.settings(r#"{"ready_timeout_s": 30, "max_failures": 1}"#);
    h.script(&[exits(1000, 1)]);
    let home = h.f.home.clone();
    h.clock.at(10, move || {
        edit(&home, |r| {
            r.attempt.ready = Some("ready".into());
            r.state = State::Confirmed;
        });
    });
    assert_eq!(h.launch(), End::Exit(Outcome::Exited(1)));
    assert!(h.spawner.signals.borrow().is_empty());
    assert_eq!(h.f.rec().failures, 0);
}

// ---- rollback-refused is terminal
// ------------------------------------------------------

#[test]
fn a_contract_era_froms_exit_1_leaves_the_switch_held_rollback_refused() {
    let _guard = guard();
    // The shipped CONTRACT_SINCE (0.45.0): from 1.0.0 has the contract, so its exit 1 is
    // a schema refusal, and the launcher's crash-loop rollback leaves the switch held.
    assert_eq!(CONTRACT_SINCE, Some("0.45.0"));
    let h = H::switched("refused-contract", "pending", None, 0);
    h.settings(r#"{"max_failures": 1}"#);
    h.check.codes.borrow_mut().push_back(1);
    h.script(&[exits(1, 1), exits(2, 1)]);
    let stop = Rc::clone(&h.stop.received);
    h.clock.at(3, move || stop.set(true));
    assert_eq!(h.launch(), End::Exit(Outcome::Exited(0)));
    let rec = h.f.rec();
    assert_eq!(
        (rec.state, rec.reason.as_deref()),
        (State::Held, Some("rollback-refused"))
    );
    // After the refusal the launcher ran `to` again, in the hold, not another attempt.
    assert_eq!(h.spawns(), 2);
    assert_eq!(rec.attempt.n, 1);
    assert_eq!(h.f.current(), rel("2.0.0"), "current stays on to");
    assert_eq!(
        h.check.runs.get(),
        1,
        "one check, no second rollback attempt"
    );
    assert!(h.logged("refuses the config"));
}

#[test]
fn a_pre_contract_froms_exit_1_is_inconclusive_and_the_rollback_proceeds() {
    let _guard = guard();
    let mut h = H::switched("refused-pre", "pending", None, 0);
    h.settings(r#"{"max_failures": 1}"#);
    h.check.codes.borrow_mut().push_back(1);
    h.check.since = Some("9.0.0");
    h.script(&[exits(1, 1)]);
    assert_eq!(h.launch(), h.exec("1.0.0"));
    assert_eq!(h.f.rec().reason.as_deref(), Some("crash-loop"));
    assert!(h.logged("older than the exit-code contract"));
}

#[test]
fn rollback_refused_runs_to_with_capped_backoff_and_no_further_rollback() {
    let _guard = guard();
    let h = H::switched("refused-hold", "held", Some("rollback-refused"), 2);
    h.settings(r#"{"max_failures": 1}"#);
    edit(&h.f.home, |r| r.failures = 5);
    let before = h.f.raw();
    // Three crashes of `to`, each right away; then the operator stops the unit.
    h.script(&[exits(0, 1), exits(0, 1), exits(0, 1), runs_forever()]);
    let stop = Rc::clone(&h.stop.received);
    let stop_at = 2 + 4 + 8 + 5;
    h.clock.at(stop_at, move || stop.set(true));
    // The forever-running fourth daemon is stopped through the forwarded signal.
    h.spawner.specs.borrow_mut().back_mut().unwrap().exit_at = Some(stop_at + 1);
    assert_eq!(h.launch(), End::Exit(Outcome::Exited(0)));
    // No gate re-run, no rollback attempt, no attempt opened, nothing counted: the record
    // is byte-for-byte what it was.
    assert_eq!(h.check.runs.get(), 0);
    assert_eq!(h.f.raw(), before);
    assert_eq!(h.f.current(), rel("2.0.0"));
    // `to` each time, spaced by the backoff (2, 4, 8 s): no hot loop.
    let spawned = h.spawner.spawned.borrow();
    let times: Vec<u64> = spawned.iter().map(|s| s.at.as_secs()).collect();
    assert_eq!(times, vec![0, 2, 6, 14]);
    assert!(spawned
        .iter()
        .all(|s| s.program == h.daemon("2.0.0") && s.lock_free));
    // No attempt is open in the hold: the child gets none to report for.
    assert!(spawned.iter().all(|s| s.attempt.is_none()));
}

#[test]
fn the_timings_are_runtime_json_keys_and_the_backoff_doubles_to_its_cap() {
    let t = Timings::of(&RuntimeSettings::default());
    assert_eq!(
        (t.poll, t.stop_grace, t.backoff, t.backoff_max),
        (secs(1), secs(10), secs(2), secs(300))
    );
    assert_eq!(t.backoff(0), secs(2));
    assert_eq!(t.backoff(1), secs(4));
    assert_eq!(t.backoff(3), secs(16));
    assert_eq!(t.backoff(20), secs(300));
    assert_eq!(t.backoff(u32::MAX), secs(300));
    let t = Timings::of(&RuntimeSettings::parse(Some(
        r#"{"launcher": {"poll_s": 5, "stop_grace_s": 3, "backoff_s": 7, "backoff_max_s": 20}}"#,
    )));
    assert_eq!(
        (t.poll, t.stop_grace, t.backoff, t.backoff_max),
        (secs(5), secs(3), secs(7), secs(20))
    );
    assert_eq!(
        (t.backoff(0), t.backoff(1), t.backoff(2)),
        (secs(7), secs(14), secs(20))
    );
    // A bad value is named and its default applies.
    let s = RuntimeSettings::parse(Some(r#"{"launcher": {"backoff_s": 0}}"#));
    assert_eq!(s.launcher_backoff_s, 2);
    assert!(s.warnings.iter().any(|w| w.contains("launcher.backoff_s")));
}

#[test]
fn the_hold_outlasts_the_decision_guard_and_the_cap_holds() {
    let _guard = guard();
    let h = H::switched("refused-long", "held", Some("rollback-refused"), 2);
    let before = h.f.raw();
    // 25 immediate crashes of `to`, far past the 16-decision guard, then the operator
    // stops the unit while the 26th runs.
    let crashes = 25_u32;
    let t = Timings::of(&RuntimeSettings::default());
    let mut want = vec![0_u64];
    for k in 0..crashes {
        want.push(want.last().unwrap() + t.backoff(k).as_secs());
    }
    let last = *want.last().unwrap();
    let mut specs: Vec<Spec> = (0..crashes).map(|_| exits(0, 1)).collect();
    specs.push(Spec {
        exit_at: Some(last + 6),
        code: Outcome::Signaled(15),
        obeys_term: true,
    });
    h.script(&specs);
    let stop = Rc::clone(&h.stop.received);
    h.clock.at(last + 5, move || stop.set(true));
    // The stop killed the running daemon: the launcher ends as it did.
    assert_eq!(h.launch(), End::Exit(Outcome::Signaled(15)));
    let times: Vec<u64> = h
        .spawner
        .spawned
        .borrow()
        .iter()
        .map(|s| s.at.as_secs())
        .collect();
    assert_eq!(times, want, "supervised the whole time, never exec'd");
    // The gaps double to 300 s and stay there.
    let gaps: Vec<u64> = times
        .iter()
        .zip(times.iter().skip(1))
        .map(|(a, b)| b - a)
        .collect();
    assert_eq!(gaps.len(), 25, "26 spawns: far past the 16-decision guard");
    let head: Vec<u64> = gaps.iter().copied().take(9).collect();
    assert_eq!(head, vec![2, 4, 8, 16, 32, 64, 128, 256, 300]);
    assert!(gaps.iter().skip(8).all(|g| *g == 300), "{gaps:?}");
    assert_eq!(h.f.raw(), before);
    assert_eq!(h.check.runs.get(), 0);
}

#[test]
fn a_held_refusal_resolved_by_the_operator_is_picked_up_without_a_restart() {
    let _guard = guard();
    let h = H::switched("refused-confirm", "held", Some("rollback-refused"), 2);
    h.f.link("previous", "1.0.0");
    // While `to` runs, the operator confirms; `to` then exits to restart (exit 0).
    h.script(&[exits(10, 0)]);
    let home = h.f.home.clone();
    h.clock.at(5, move || {
        edit(&home, |r| {
            r.state = State::Confirmed;
            r.reason = None;
            r.held_since = None;
        });
    });
    assert_eq!(h.launch(), h.exec("2.0.0"));
    assert_eq!(h.spawns(), 1);
    assert_eq!(h.clock.now(), secs(10), "no backoff after a transition");
}

#[test]
fn a_stop_during_the_backoff_ends_the_launcher() {
    let _guard = guard();
    let h = H::switched("refused-stop", "held", Some("rollback-refused"), 2);
    h.script(&[exits(0, 1)]);
    let stop = Rc::clone(&h.stop.received);
    h.clock.at(1, move || stop.set(true));
    // No daemon is running during the backoff: a clean exit, not the crash's code.
    assert_eq!(h.launch(), End::Exit(Outcome::Exited(0)));
    assert_eq!(h.spawns(), 1);
}

// ---- reconcile on start and the unwritable state
// ---------------------------------------

#[test]
fn reconcile_on_start_records_an_unrecorded_rollback_and_an_abort() {
    let _guard = guard();
    // An attempt had opened, and a rollback's flip landed without its record.
    let h = H::switched("unrecorded", "pending", None, 2);
    h.f.link("current", "1.0.0");
    assert_eq!(h.launch(), h.exec("1.0.0"));
    let rec = h.f.rec();
    assert_eq!(
        (rec.state, rec.reason.as_deref()),
        (State::RolledBack, Some("unrecorded-rollback"))
    );
    assert!(h.logged("unrecorded-rollback"));
    // No attempt opened: the switch never ran (a held record included).
    let h = H::switched("aborted", "held", Some("gate-timeout"), 0);
    h.f.link("current", "1.0.0");
    assert_eq!(h.launch(), h.exec("1.0.0"));
    assert_eq!(h.f.rec().reason.as_deref(), Some("aborted"));
    assert_eq!(h.spawns(), 0);
}

/// Makes `switch.json` unwritable without touching the directory: a directory where the
/// writer's temporary goes cannot be unlinked as a file.
fn block_record_writes(f: &Fx) {
    fs::create_dir_all(f.home.join("switch.json.new")).unwrap();
}

#[test]
fn an_unwritable_record_flips_current_to_a_sealed_from_and_reconcile_records_it_later() {
    let _guard = guard();
    let h = H::switched("unwritable", "pending", None, 1);
    block_record_writes(&h.f);
    let before = h.f.raw();
    // Attempt 2 cannot be recorded: from's check passes, current := from with no record,
    // and from runs.
    assert_eq!(h.launch(), h.exec("1.0.0"));
    assert_eq!(h.f.current(), rel("1.0.0"));
    assert_eq!(h.f.raw(), before, "the record could not be written");
    assert_eq!(h.check.runs.get(), 1);
    assert_eq!(h.spawns(), 0);
    // Writable again: the next start records it as an unrecorded rollback.
    fs::remove_dir(h.f.home.join("switch.json.new")).unwrap();
    assert_eq!(h.launch(), h.exec("1.0.0"));
    assert_eq!(h.f.rec().reason.as_deref(), Some("unrecorded-rollback"));
    // With no attempt ever opened, the same path reconciles to `aborted`.
    let h = H::switched("unwritable-0", "pending", None, 0);
    block_record_writes(&h.f);
    assert_eq!(h.launch(), h.exec("1.0.0"));
    fs::remove_dir(h.f.home.join("switch.json.new")).unwrap();
    assert_eq!(h.launch(), h.exec("1.0.0"));
    assert_eq!(h.f.rec().reason.as_deref(), Some("aborted"));
}

#[test]
fn an_unwritable_record_never_flips_when_from_refuses_or_is_unsealed() {
    let _guard = guard();
    // from's check refuses (a contract-era exit 1): run current (to) as it is.
    let h = H::switched("unwritable-refuse", "pending", None, 1);
    block_record_writes(&h.f);
    h.check.codes.borrow_mut().push_back(1);
    assert_eq!(h.launch(), h.exec("2.0.0"));
    assert_eq!(h.f.current(), rel("2.0.0"));
    // from is not sealed: nothing to flip to.
    let h = H::switched("unwritable-unsealed", "pending", None, 1);
    block_record_writes(&h.f);
    fs::remove_file(h.f.h().seal_path("1.0.0")).unwrap();
    assert_eq!(h.launch(), h.exec("2.0.0"));
    assert_eq!(h.f.current(), rel("2.0.0"));
    // held, rollback-refused: never flips, and never runs the check either.
    let h = H::switched("unwritable-held", "held", Some("rollback-refused"), 1);
    block_record_writes(&h.f);
    h.script(&[exits(0, 0)]);
    let stop = Rc::clone(&h.stop.received);
    h.clock.at(1, move || stop.set(true));
    assert_eq!(h.launch(), End::Exit(Outcome::Exited(0)));
    assert_eq!(h.f.current(), rel("2.0.0"));
    assert_eq!(h.check.runs.get(), 0);
}

#[test]
fn a_failure_that_cannot_be_counted_takes_the_unwritable_path() {
    let _guard = guard();
    let h = H::switched("uncountable", "pending", None, 0);
    h.script(&[exits(3, 1)]);
    let home = h.f.home.clone();
    // The disk fills while the attempt runs.
    h.clock.at(1, move || {
        fs::create_dir_all(home.join("switch.json.new")).unwrap();
    });
    assert_eq!(h.launch(), h.exec("1.0.0"));
    assert_eq!(h.f.current(), rel("1.0.0"));
    let rec = h.f.rec();
    assert_eq!(
        (rec.state, rec.attempt.n, rec.failures),
        (State::Pending, 1, 0)
    );
}

#[test]
fn a_stop_before_the_daemon_starts_execs_nothing() {
    let _guard = guard();
    let h = H::new("stop-first");
    h.f.two();
    h.stop.received.set(true);
    assert_eq!(h.launch(), End::Exit(Outcome::Exited(0)));
}

// ---- promotion on a filesystem without hard links
// --------------------------------------

/// `link(2)` is not supported here.
struct NoHardLinks;

impl Faults for NoHardLinks {
    fn after(&self, _: Step) -> io::Result<()> {
        Ok(())
    }

    fn before_hard_link(&self) -> io::Result<()> {
        Err(io::Error::from(io::ErrorKind::Unsupported))
    }
}

#[test]
fn promotion_copies_the_old_launcher_to_previous_when_hard_links_are_unsupported() {
    let _guard = guard();
    let f = fx("no-hardlink");
    f.sealed("1.0.0");
    f.release("2.0.0", Some((true, false)));
    f.link("current", "2.0.0");
    f.record("pending", None, 1);
    fs::create_dir_all(f.h().launcher_dir()).unwrap();
    fs::write(f.h().launcher(), "old launcher").unwrap();
    let entropy = Counter::default();
    let out = ctx(&f, &NoHardLinks, &entropy)
        .confirm(&super::store::Expect::default())
        .unwrap();
    assert!(
        out.notes.iter().any(|n| n.contains("copied instead")),
        "{:?}",
        out.notes
    );
    assert_eq!(
        fs::read(f.h().launcher_previous()).unwrap(),
        b"old launcher"
    );
    assert_eq!(fs::read(f.h().launcher()).unwrap(), b"bh 2.0.0");
    assert!(!f
        .h()
        .launcher_dir()
        .join("bh-host-launch.previous.new")
        .exists());
    assert_eq!(fs::read_to_string(f.h().promoted()).unwrap(), f.rec().nonce);
    // The copy is a separate file (not a second link to the new launcher).
    assert_ne!(
        fs::metadata(f.h().launcher()).unwrap().ino(),
        fs::metadata(f.h().launcher_previous()).unwrap().ino()
    );
}

// ---- file errors name their file
// -------------------------------------------------------

#[test]
fn file_errors_name_the_path() {
    let _guard = guard();
    let f = fx("err-path");
    let target = f.home.join("switch.json");
    fs::create_dir_all(&target).unwrap();
    let err = super::fsio::read_optional(&target).unwrap_err();
    assert!(err.to_string().contains("switch.json"), "{err}");
    let err = super::fsio::replace_file(&f.home.join("switch.json.new"), &target, b"{}", 0o644)
        .unwrap_err();
    assert!(
        err.to_string().contains("switch.json.new") && err.to_string().contains("switch.json"),
        "{err}"
    );
    fs::remove_file(f.home.join("switch.json.new")).unwrap();
    // The kind survives the wrapping.
    let err = super::fsio::sync_dir(&f.home.join("absent")).unwrap_err();
    assert_eq!(err.kind(), io::ErrorKind::NotFound);
    assert!(err.to_string().contains("absent"), "{err}");
    // And the store's own I/O errors carry it to the operator.
    let entropy = Counter::default();
    let c = ctx(&f, &NoFaults, &entropy);
    fs::remove_dir(&target).unwrap();
    f.two();
    f.link("current", "2.0.0");
    f.record("pending", None, 1);
    fs::create_dir_all(f.home.join("switch.json.new")).unwrap();
    let err = c
        .hold("gate-timeout", &super::store::Expect::default())
        .unwrap_err();
    assert!(err.to_string().contains("switch.json.new"), "{err}");
}

// ---- outside a switch: the crash-loop backoff and the start history
// --------------------

impl H {
    /// One launcher start at wall time `wall`; returns how it ended and how long it
    /// waited (fake monotonic seconds) before ending.
    fn start_at(&self, wall: u64) -> (End, u64) {
        self.wall.0.set(wall);
        let before = self.clock.now();
        let end = self.launch();
        (end, self.clock.now().saturating_sub(before).as_secs())
    }

    fn history(&self) -> StartHistory {
        let text = fs::read_to_string(self.f.h().start_history()).unwrap();
        StartHistory::parse(&text).unwrap_or_else(|e| panic!("{e}: {text}"))
    }

    fn status_at(&self, wall: u64) -> serde_json::Value {
        let entropy = Counter::default();
        let mut c = ctx(&self.f, &NoFaults, &entropy);
        let clock = Wall(Cell::new(wall));
        c.clock = &clock;
        c.status().unwrap()
    }

    /// A confirmed 1.0.0 -> 2.0.0 switch: rule 1 runs 2.0.0 by `exec`.
    fn confirmed(name: &str) -> Self {
        let h = Self::switched(name, "confirmed", None, 1);
        h.f.link("previous", "1.0.0");
        h
    }

    /// Starts the launcher `n` times, each time the supervisor restarting it `restart`
    /// seconds after the daemon it `exec`ed died `run` seconds in. Returns each start's
    /// wait and the wall time of the last `exec`.
    fn burst(&self, mut wall: u64, n: usize, run: u64, restart: u64) -> (Vec<u64>, u64) {
        let mut waits = Vec::new();
        let mut exec_at = wall;
        for _ in 0..n {
            let (end, waited) = self.start_at(wall);
            assert_eq!(end, self.exec("2.0.0"));
            waits.push(waited);
            exec_at = wall + waited;
            wall = exec_at + run + restart;
        }
        (waits, exec_at)
    }
}

const T0: u64 = 1_796_420_000;

#[test]
fn a_restart_burst_of_a_confirmed_release_backs_off_exponentially_to_the_cap_before_exec() {
    let _guard = guard();
    let h = H::confirmed("burst-backoff");
    h.settings(
        r#"{"launcher": {"burst_window_s": 60, "burst_threshold": 2, "burst_backoff_s": 5, "burst_backoff_max_s": 40}}"#,
    );
    // The daemon dies 1 s after each exec and the supervisor restarts the launcher 2 s
    // later (systemd RestartSec=2): every run is far shorter than the window.
    let (waits, exec_at) = h.burst(T0, 10, 1, 2);
    // Two quick exits are tolerated; from the second on the wait doubles to the cap.
    assert_eq!(waits, vec![0, 0, 5, 10, 20, 40, 40, 40, 40, 40]);
    // Never a child: outside a switch the launcher only execs.
    assert_eq!(h.spawns(), 0);
    assert!(h.logged("crash-looping: 2.0.0 has exited 9 times in a row"));
    let hist = h.history();
    assert_eq!(
        hist,
        StartHistory {
            release: Some("2.0.0".into()),
            nonce: Some(super::tests::NONCE.into()),
            last_exec_unix: exec_at,
            quick_exits: 9,
            backoff_until_unix: None,
        }
    );
    // status reports it while the latest run is younger than the window.
    let v = h.status_at(exec_at + 1);
    assert_eq!(v.pointer("/crash_loop/crash_looping"), Some(&true.into()));
    assert_eq!(v.pointer("/crash_loop/quick_exits"), Some(&9.into()));
    assert_eq!(v.pointer("/crash_loop/history"), Some(&"ok".into()));
    assert_eq!(
        v.pointer("/runtime/launcher/burst_threshold"),
        Some(&2.into())
    );
}

#[test]
fn with_restart_always_there_is_no_hot_loop_and_the_cap_holds() {
    let _guard = guard();
    let h = H::confirmed("burst-always");
    // The defaults; the daemon dies at once and the supervisor restarts at once
    // (launchd KeepAlive: true, or Restart=always with no RestartSec): 30 starts.
    let s = RuntimeSettings::default();
    assert_eq!(
        (
            s.launcher_burst_window_s,
            s.launcher_burst_threshold,
            s.launcher_burst_backoff_s,
            s.launcher_burst_backoff_max_s
        ),
        (60, 3, 2, 300)
    );
    let (waits, _) = h.burst(T0, 30, 0, 0);
    let head: Vec<u64> = waits.iter().copied().take(13).collect();
    assert_eq!(head, vec![0, 0, 0, 2, 4, 8, 16, 32, 64, 128, 256, 300, 300]);
    assert!(waits.iter().skip(11).all(|w| *w == 300), "{waits:?}");
    assert_eq!(h.spawns(), 0);
}

#[test]
fn a_run_that_lasts_past_the_window_resets_the_history() {
    let _guard = guard();
    let h = H::confirmed("burst-reset-run");
    h.settings(r#"{"launcher": {"burst_window_s": 60, "burst_threshold": 1}}"#);
    let (waits, exec_at) = h.burst(T0, 4, 0, 1);
    assert_eq!(waits, vec![0, 2, 4, 8]);
    // The fourth run lasts the whole window: no longer a loop, even before the restart.
    let v = h.status_at(exec_at + 60);
    assert_eq!(v.pointer("/crash_loop/crash_looping"), Some(&false.into()));
    // The next start begins a new history: no wait, no quick exit.
    let (end, waited) = h.start_at(exec_at + 60);
    assert_eq!((end, waited), (h.exec("2.0.0"), 0));
    assert_eq!(h.history().quick_exits, 0);
    assert_eq!(h.history().last_exec_unix, exec_at + 60);
    // And it counts from one again.
    assert_eq!(h.start_at(exec_at + 61).1, 2);
}

#[test]
fn a_new_switch_or_another_release_resets_the_history() {
    let _guard = guard();
    let h = H::confirmed("burst-reset-switch");
    h.settings(r#"{"launcher": {"burst_threshold": 1}}"#);
    let (_, exec_at) = h.burst(T0, 5, 0, 0);
    assert_eq!(h.history().quick_exits, 4);
    // A new switch (another nonce) was confirmed: its daemon starts with a clean slate.
    let other = "fedcba9876543210fedcba9876543210";
    edit(&h.f.home, |r| r.nonce = other.to_string());
    assert_eq!(
        h.status_at(exec_at).pointer("/crash_loop/crash_looping"),
        Some(&false.into())
    );
    let (end, waited) = h.start_at(exec_at);
    assert_eq!((end, waited), (h.exec("2.0.0"), 0));
    let hist = h.history();
    assert_eq!((hist.nonce.as_deref(), hist.quick_exits), (Some(other), 0));
    // Quick exits build up again, then `current` names another release (an unrecorded
    // flip, or the first pointer): it starts over too.
    let (_, exec_at) = h.burst(exec_at, 3, 0, 0);
    assert_eq!(h.history().quick_exits, 3);
    fs::remove_file(h.f.h().switch_json()).unwrap();
    h.f.link("current", "1.0.0");
    let (end, waited) = h.start_at(exec_at);
    assert_eq!((end, waited), (h.exec("1.0.0"), 0));
    let hist = h.history();
    assert_eq!(
        (hist.release.as_deref(), hist.nonce, hist.quick_exits),
        (Some("1.0.0"), None, 0)
    );
}

#[test]
fn a_corrupt_or_unreadable_history_is_empty_rewritten_and_never_blocks_exec() {
    let _guard = guard();
    let h = H::confirmed("burst-corrupt");
    h.settings(r#"{"launcher": {"burst_threshold": 1}}"#);
    let path = h.f.h().start_history();
    for bad in [
        "{not json",
        "[]",
        r#"{"format": 2, "release": null, "nonce": null, "last_exec_unix": 0, "quick_exits": 9, "backoff_until_unix": null}"#,
        r#"{"format": 1, "release": "../x", "nonce": null, "last_exec_unix": 0, "quick_exits": 9, "backoff_until_unix": null}"#,
        r#"{"format": 1, "release": "2.0.0", "nonce": null, "last_exec_unix": -1, "quick_exits": 9, "backoff_until_unix": null}"#,
    ] {
        fs::write(&path, bad).unwrap();
        let v = h.status_at(T0);
        assert_eq!(v.pointer("/crash_loop/history"), Some(&"unreadable".into()));
        assert_eq!(v.pointer("/crash_loop/crash_looping"), Some(&false.into()));
        let (end, waited) = h.start_at(T0);
        assert_eq!((end, waited), (h.exec("2.0.0"), 0), "{bad}");
        // Rewritten as a valid history that starts over.
        assert_eq!(h.history().quick_exits, 0, "{bad}");
        assert_eq!(h.history().last_exec_unix, T0, "{bad}");
    }
    assert!(h.logged("reading it as empty and rewriting it"));
    // A history that cannot be opened or written (a directory in its place): exec all
    // the same, logged.
    fs::remove_file(&path).unwrap();
    fs::create_dir(&path).unwrap();
    let (end, waited) = h.start_at(T0);
    assert_eq!((end, waited), (h.exec("2.0.0"), 0));
    assert!(h.logged("cannot record the start history"));
    assert!(path.is_dir());
}

#[test]
fn a_stop_during_the_crash_loop_backoff_ends_the_launcher_with_exit_0() {
    let _guard = guard();
    let h = H::confirmed("burst-stop");
    let hist = StartHistory {
        release: Some("2.0.0".into()),
        nonce: Some(super::tests::NONCE.into()),
        last_exec_unix: T0,
        quick_exits: 6,
        backoff_until_unix: None,
    };
    fs::write(h.f.h().start_history(), hist.to_json()).unwrap();
    let stop = Rc::clone(&h.stop.received);
    h.clock.at(3, move || stop.set(true));
    // Seventh quick exit: the wait is 2 * 2^4 = 32 s; the stop arrives 3 s in.
    let (end, waited) = h.start_at(T0 + 1);
    assert_eq!((end, waited), (End::Exit(Outcome::Exited(0)), 3));
    assert_eq!(h.spawns(), 0);
    assert!(h.logged("stopped during the crash-loop backoff"));
    // The wait was on record while it lasted, so status said so.
    let hist = h.history();
    assert_eq!(
        (
            hist.quick_exits,
            hist.last_exec_unix,
            hist.backoff_until_unix
        ),
        (7, T0, Some(T0 + 1 + 32))
    );
    let v = h.status_at(T0 + 2);
    assert_eq!(v.pointer("/crash_loop/crash_looping"), Some(&true.into()));
    assert_eq!(
        v.pointer("/crash_loop/backoff_until"),
        Some(&super::store::timestamp(T0 + 33).into())
    );
}

#[test]
fn extreme_backoff_keys_never_overflow() {
    let _guard = guard();
    let max = u64::MAX;
    let day = MAX_BACKOFF_S;
    // The backoff and burst seconds stop at one day: past it, the default applies, named.
    for key in [
        "backoff_s",
        "backoff_max_s",
        "burst_window_s",
        "burst_backoff_s",
        "burst_backoff_max_s",
    ] {
        let settings =
            RuntimeSettings::parse(Some(&format!(r#"{{"launcher": {{"{key}": {max}}}}}"#)));
        assert_eq!(
            settings
                .warnings
                .iter()
                .filter(|w| w.contains(&format!(
                    "`launcher.{key}` must be an integer from 1 to 86400"
                )))
                .count(),
            1,
            "{key}: {:?}",
            settings.warnings
        );
        let settings =
            RuntimeSettings::parse(Some(&format!(r#"{{"launcher": {{"{key}": {day}}}}}"#)));
        assert!(settings.warnings.is_empty(), "{key}");
    }
    // The other keys have no maximum; every use of every key saturates besides.
    let settings = RuntimeSettings::parse(Some(&format!(
        r#"{{"launcher": {{"poll_s": {max}, "stop_grace_s": {max}, "burst_threshold": {max}}}}}"#
    )));
    assert!(settings.warnings.is_empty(), "{:?}", settings.warnings);
    let timings = Timings {
        poll: Duration::from_secs(max),
        stop_grace: Duration::from_secs(max),
        backoff: Duration::from_secs(max),
        backoff_max: Duration::from_secs(max),
    };
    assert_eq!(timings.backoff(u32::MAX), Duration::from_secs(max));
    assert_eq!(capped_backoff(max, max, max), max);
    assert_eq!(capped_backoff(2, 300, max), 300);
    assert_eq!(capped_backoff(max, 300, 0), 300);
    let mut wide = RuntimeSettings::default();
    (
        wide.launcher_burst_window_s,
        wide.launcher_burst_threshold,
        wide.launcher_burst_backoff_s,
        wide.launcher_burst_backoff_max_s,
    ) = (max, max, max, max);
    let prior = StartHistory {
        last_exec_unix: max,
        quick_exits: max,
        ..StartHistory::default()
    };
    let burst = BurstStart::decide(Some(&prior), None, None, 0, &wide);
    assert_eq!((burst.quick_exits, burst.wait_s), (max, max));
    let resumed = StartHistory {
        backoff_until_unix: Some(max),
        ..prior
    };
    let burst = BurstStart::decide(Some(&resumed), None, None, 0, &wide);
    assert_eq!((burst.quick_exits, burst.wait_s), (max, max));
    // The rollback-refused hold at the largest backoff (it used to panic adding the wait
    // to the clock): it waits, and a stop ends it.
    let h = H::switched("max-refused", "held", Some("rollback-refused"), 2);
    h.settings(&format!(
        r#"{{"launcher": {{"backoff_s": {day}, "backoff_max_s": {day}}}}}"#
    ));
    h.script(&[exits(0, 1)]);
    let stop = Rc::clone(&h.stop.received);
    h.clock.at(4, move || stop.set(true));
    assert_eq!(h.launch(), End::Exit(Outcome::Exited(0)));
    // Outside a switch at the largest burst keys, at the end of the wall clock: the end
    // of the wait on record saturates, and a stop ends the wait.
    let h = H::confirmed("max-burst");
    h.settings(&format!(
        r#"{{"launcher": {{"burst_window_s": {day}, "burst_threshold": 1, "burst_backoff_s": {day}, "burst_backoff_max_s": {day}}}}}"#
    ));
    let hist = StartHistory {
        release: Some("2.0.0".into()),
        nonce: Some(super::tests::NONCE.into()),
        last_exec_unix: max - 1,
        quick_exits: 1,
        backoff_until_unix: None,
    };
    fs::write(h.f.h().start_history(), hist.to_json()).unwrap();
    let stop = Rc::clone(&h.stop.received);
    h.clock.at(4, move || stop.set(true));
    assert_eq!(h.start_at(max).0, End::Exit(Outcome::Exited(0)));
    assert_eq!(h.history().backoff_until_unix, Some(max));
    let v = h.status_at(max - 1);
    assert_eq!(v.pointer("/crash_loop/crash_looping"), Some(&true.into()));
    // The unbounded keys at u64::MAX at once, the poll included: no panic either.
    let h = H::confirmed("max-all");
    h.settings(&format!(
        r#"{{"launcher": {{"poll_s": {max}, "stop_grace_s": {max}, "burst_threshold": {max}}}}}"#
    ));
    assert_eq!(h.start_at(T0), (h.exec("2.0.0"), 0));
}

/// A history at `quick_exits` for 2.0.0 under the fixture's nonce, last `exec` at `T0`.
fn looping(h: &H, quick_exits: u64, backoff_until_unix: Option<u64>) {
    let hist = StartHistory {
        release: Some("2.0.0".into()),
        nonce: Some(super::tests::NONCE.into()),
        last_exec_unix: T0,
        quick_exits,
        backoff_until_unix,
    };
    fs::write(h.f.h().start_history(), hist.to_json()).unwrap();
}

#[test]
fn after_the_wait_with_nothing_changed_the_same_exec_goes_ahead_once() {
    let _guard = guard();
    let h = H::confirmed("redecide-same");
    looping(&h, 4, None);
    // Fifth quick exit: 2 * 2^2 = 8 s, waited once, then exec'd.
    let (end, waited) = h.start_at(T0 + 1);
    assert_eq!((end, waited), (h.exec("2.0.0"), 8));
    assert_eq!(h.spawns(), 0);
    let hist = h.history();
    assert_eq!(
        (
            hist.quick_exits,
            hist.last_exec_unix,
            hist.backoff_until_unix
        ),
        (5, T0 + 1 + 8, None)
    );
    assert_eq!(
        h.logs
            .borrow()
            .iter()
            .filter(|l| l.contains("crash-looping"))
            .count(),
        1,
        "no second wait"
    );
}

#[test]
fn a_switch_during_the_wait_is_decided_again_and_opens_an_attempt() {
    let _guard = guard();
    // 2.0.0 is confirmed and crash-looping; during the wait the operator switches to a
    // fixed 3.0.0.
    let h = H::confirmed("redecide-switch");
    h.f.sealed("3.0.0");
    looping(&h, 4, None);
    let home = h.f.home.clone();
    h.clock.at(3, move || {
        edit(&home, |r| {
            r.nonce = "fedcba9876543210fedcba9876543210".into();
            r.from = "2.0.0".into();
            r.to = "3.0.0".into();
            r.state = State::Pending;
            r.attempt.n = 0;
            r.failures = 0;
        });
        let current = home.join("current");
        fs::remove_file(&current).unwrap();
        std::os::unix::fs::symlink("releases/3.0.0", &current).unwrap();
    });
    h.script(&[exits(20, 4)]);
    let (end, _) = h.start_at(T0 + 1);
    // Rule 3: 3.0.0 runs as the launcher's child under attempt 1, not 2.0.0 by exec.
    assert_eq!(end, End::Exit(Outcome::Exited(4)));
    let spawned = h.spawner.spawned.borrow();
    assert_eq!(spawned.len(), 1);
    assert_eq!(spawned.first().unwrap().program, h.daemon("3.0.0"));
    assert_eq!(spawned.first().unwrap().at, secs(8), "after the whole wait");
    assert_eq!(
        spawned.first().unwrap().attempt,
        Some(("fedcba9876543210fedcba9876543210".to_string(), 1))
    );
    assert_eq!(h.f.rec().attempt.n, 1);
}

#[test]
fn current_moving_during_the_wait_is_decided_again_and_execs_with_a_new_history() {
    let _guard = guard();
    let h = H::confirmed("redecide-current");
    looping(&h, 4, None);
    // During the wait the record goes and current is put back on 1.0.0 by hand.
    let home = h.f.home.clone();
    h.clock.at(3, move || {
        fs::remove_file(home.join("switch.json")).unwrap();
        let current = home.join("current");
        fs::remove_file(&current).unwrap();
        std::os::unix::fs::symlink("releases/1.0.0", &current).unwrap();
    });
    let (end, waited) = h.start_at(T0 + 1);
    assert_eq!((end, waited), (h.exec("1.0.0"), 8));
    let hist = h.history();
    assert_eq!(
        (
            hist.release.as_deref(),
            hist.nonce,
            hist.quick_exits,
            hist.backoff_until_unix
        ),
        (Some("1.0.0"), None, 0, None)
    );
    // A fresh decision reads the wall clock afresh (this fake one does not move).
    assert_eq!(hist.last_exec_unix, T0 + 1);
}

#[test]
fn a_launcher_killed_during_the_wait_resumes_it_instead_of_resetting() {
    let _guard = guard();
    let h = H::confirmed("resume-wait");
    // The last start waited 32 s from T0 + 100 for its seventh quick exit and was killed
    // (SIGKILL: nothing recorded after the wait began); its last exec is long past the
    // window. The supervisor starts the launcher again 10 s into that wait.
    looping(&h, 7, Some(T0 + 100 + 32));
    let (end, waited) = h.start_at(T0 + 110);
    assert_eq!((end, waited), (h.exec("2.0.0"), 22), "the rest of the wait");
    let hist = h.history();
    assert_eq!(
        (
            hist.quick_exits,
            hist.last_exec_unix,
            hist.backoff_until_unix
        ),
        (7, T0 + 132, None),
        "no run happened: not counted, not reset"
    );
    // Started again after that wait would have ended: no wait, still the same count, and
    // the next quick exit keeps doubling.
    looping(&h, 7, Some(T0 + 132));
    assert_eq!(h.start_at(T0 + 500), (h.exec("2.0.0"), 0));
    assert_eq!(h.history().quick_exits, 7);
    assert_eq!(h.start_at(T0 + 501).1, 64);
}

#[test]
fn only_the_start_mode_writes_the_start_history() {
    let _guard = guard();
    // status, reconcile and the switch verbs never create it.
    let h = H::confirmed("history-writer");
    let entropy = Counter::default();
    let c = ctx(&h.f, &NoFaults, &entropy);
    c.status().unwrap();
    c.reconcile().unwrap();
    assert!(!h.f.h().start_history().exists());
    // Nor does a switch in flight: rule 3 supervises its child and counts failures in
    // the record instead.
    let p = H::switched("history-attempt", "pending", None, 0);
    p.script(&[exits(5, 3)]);
    assert_eq!(p.launch(), End::Exit(Outcome::Exited(3)));
    assert!(!p.f.h().start_history().exists());
    // The start mode's exec does.
    assert_eq!(h.launch(), h.exec("2.0.0"));
    assert!(h.f.h().start_history().is_file());
    // No temporary is left behind.
    assert!(!h.f.home.join("start-history.json.new").exists());
}

#[test]
fn the_burst_keys_fall_back_to_their_defaults_with_a_warning_naming_them() {
    for key in [
        "burst_window_s",
        "burst_threshold",
        "burst_backoff_s",
        "burst_backoff_max_s",
    ] {
        for bad in ["0", "\"5\"", "-1", "1.5", "null"] {
            let s = RuntimeSettings::parse(Some(&format!(r#"{{"launcher": {{"{key}": {bad}}}}}"#)));
            let d = RuntimeSettings::default();
            assert_eq!(
                (
                    s.launcher_burst_window_s,
                    s.launcher_burst_threshold,
                    s.launcher_burst_backoff_s,
                    s.launcher_burst_backoff_max_s
                ),
                (
                    d.launcher_burst_window_s,
                    d.launcher_burst_threshold,
                    d.launcher_burst_backoff_s,
                    d.launcher_burst_backoff_max_s
                ),
                "{key}={bad}"
            );
            assert!(
                s.warnings
                    .iter()
                    .any(|w| w.contains(&format!("`launcher.{key}`"))),
                "{key}={bad}: {:?}",
                s.warnings
            );
        }
    }
    // Unknown keys are ignored.
    let s = RuntimeSettings::parse(Some(
        r#"{"launcher": {"burst_window_s": 9, "burst_future": 1}}"#,
    ));
    assert_eq!((s.launcher_burst_window_s, s.warnings.len()), (9, 0));
}

#[test]
fn status_reports_held_for_and_past_held_max_without_changing_anything() {
    // held_since 2026-12-04T19:50:00Z; held_max 100 s.
    let since = 1_796_413_800;
    let h = H::switched("status-held", "held", Some("gate-timeout"), 1);
    h.settings(r#"{"held_max": 100}"#);
    let before = fs::read_to_string(h.f.h().switch_json()).unwrap();
    let v = h.status_at(since + 100);
    assert_eq!(
        v.pointer("/held/since"),
        Some(&"2026-12-04T19:50:00Z".into())
    );
    assert_eq!(v.pointer("/held/reason"), Some(&"gate-timeout".into()));
    assert_eq!(v.pointer("/held/for_s"), Some(&100.into()));
    assert_eq!(v.pointer("/held/held_max"), Some(&100.into()));
    assert_eq!(v.pointer("/held/past_held_max"), Some(&false.into()));
    let v = h.status_at(since + 101);
    assert_eq!(v.pointer("/held/past_held_max"), Some(&true.into()));
    // A wall clock that stepped back counts as no time.
    let v = h.status_at(since - 5);
    assert_eq!(v.pointer("/held/for_s"), Some(&0.into()));
    // status only reads.
    assert_eq!(fs::read_to_string(h.f.h().switch_json()).unwrap(), before);
    // Not held: no `held`.
    let h = H::switched("status-pending", "pending", None, 1);
    assert_eq!(
        h.status_at(since).pointer("/held"),
        Some(&serde_json::Value::Null)
    );
}
