//! The pointer primitive against real files: real `rename(2)` and `flock` on scratch
//! trees, a fixed wall clock, counted nonces and injected crashes. No sleeps.

#![allow(clippy::unwrap_used, clippy::expect_used, clippy::panic)]

use std::cell::{Cell, RefCell};
use std::fs;
use std::os::unix::fs::symlink;
use std::path::{Path, PathBuf};
use std::sync::RwLockReadGuard;

use super::check::{CheckRun, ConfigCheck};
use super::fsio::{is_close_on_exec, try_exclusive_existing, Exclusive};
use super::record::{
    read_history, read_record, reason, HistoryRead, RecordRead, RuntimeSettings, Seal,
    StartHistory, State, SwitchRecord,
};
use super::store::{
    parse_timestamp, plan, protected_set, read_pointer, timestamp, Context, Entropy, Error, Expect,
    Faults, Home, NoFaults, Outcome, Pointer, Row, Sealing, Step, WallClock,
};

pub(super) const NONCE: &str = "0123456789abcdef0123456789abcdef";

pub(super) struct FixedClock(pub(super) u64);

impl WallClock for FixedClock {
    fn now_unix(&self) -> u64 {
        self.0
    }
}

/// Nonces 000...01, 000...02, ...
#[derive(Default)]
pub(super) struct Counter(Cell<u8>);

impl Entropy for Counter {
    fn bytes16(&self) -> std::io::Result<[u8; 16]> {
        self.0.set(self.0.get() + 1);
        let mut b = [0_u8; 16];
        if let Some(last) = b.last_mut() {
            *last = self.0.get();
        }
        Ok(b)
    }
}

/// Dies once, right after `step`.
pub(super) struct CrashAfter(pub(super) Cell<Option<Step>>);

impl Faults for CrashAfter {
    fn after(&self, step: Step) -> std::io::Result<()> {
        if self.0.get() == Some(step) {
            self.0.set(None);
            return Err(std::io::Error::other(format!(
                "simulated crash after {step:?}"
            )));
        }
        Ok(())
    }
}

pub(super) struct Fx {
    pub(super) root: PathBuf,
    pub(super) home: PathBuf,
    pub(super) own: PathBuf,
}

impl Drop for Fx {
    fn drop(&mut self) {
        let _ = fs::remove_dir_all(&self.root);
    }
}

/// 2026-12-04T19:30:00Z.
pub(super) const CLOCK: FixedClock = FixedClock(1_796_412_600);

/// Taken once at the top of every test that locks files (a test makes several fixtures,
/// and a second read of the shared guard behind a waiting writer would deadlock).
pub(super) fn guard() -> RwLockReadGuard<'static, ()> {
    crate::testing::holding_locks()
}

pub(super) fn fx(name: &str) -> Fx {
    let root = std::env::temp_dir().join(format!("bh-rt-{name}-{}", std::process::id()));
    let _ = fs::remove_dir_all(&root);
    let home = root.join("home");
    fs::create_dir_all(&home).unwrap();
    let own = root.join("own-bh");
    fs::write(&own, "own binary").unwrap();
    Fx { root, home, own }
}

fn seal_json(v: &str, verified: bool, allow: bool) -> String {
    format!(
        r#"{{"format": 1, "version": "{v}", "wire_release": "2.39.0", "measured_digest": "{d}", "artifact_sha256": "{d}", "target": "x86_64-unknown-linux-gnu", "artifact_verified": {verified}, "allow_unverified_launcher": {allow}, "extras": [], "catalog_row": null, "sealed_at": "2026-12-04T19:30:00Z"}}"#,
        d = "1".repeat(64)
    )
}

impl Fx {
    pub(super) fn h(&self) -> Home {
        Home::new(&self.home)
    }

    /// A release directory with `bin/bh` and `.inuse`, sealed unless `seal` is `None`.
    pub(super) fn release(&self, v: &str, seal: Option<(bool, bool)>) {
        let dir = self.h().release(v);
        fs::create_dir_all(dir.join("bin")).unwrap();
        fs::write(dir.join("bin").join("bh"), format!("bh {v}")).unwrap();
        fs::write(dir.join(".inuse"), "").unwrap();
        if let Some((verified, allow)) = seal {
            fs::write(dir.join(".bh-release"), seal_json(v, verified, allow)).unwrap();
        }
    }

    pub(super) fn sealed(&self, v: &str) {
        self.release(v, Some((false, false)));
    }

    pub(super) fn link(&self, name: &str, v: &str) {
        let path = self.home.join(name);
        let _ = fs::remove_file(&path);
        symlink(Path::new("releases").join(v), path).unwrap();
    }

    /// A 1.0.0 -> 2.0.0 record.
    pub(super) fn record(&self, state: &str, reason: Option<&str>, n: u64) {
        let held = if state == "held" {
            r#", "held_since": "2026-12-04T19:50:00Z""#
        } else {
            ""
        };
        let reason = reason.map_or("null".to_string(), |r| format!("\"{r}\""));
        fs::write(
            self.h().switch_json(),
            format!(
                r#"{{"format": 1, "nonce": "{NONCE}", "from": "1.0.0", "to": "2.0.0", "started_at": "2026-12-04T19:40:00Z", "gate_s": 600, "attempt": {{"n": {n}, "ready": null}}, "failures": 0, "state": "{state}", "reason": {reason}{held}}}"#
            ),
        )
        .unwrap();
    }

    pub(super) fn read(&self) -> RecordRead {
        read_record(fs::read_to_string(self.h().switch_json()).ok().as_deref())
    }

    pub(super) fn rec(&self) -> SwitchRecord {
        match self.read() {
            RecordRead::Record(r) => r,
            other => panic!("no record: {other:?}"),
        }
    }

    pub(super) fn raw(&self) -> Option<Vec<u8>> {
        fs::read(self.h().switch_json()).ok()
    }

    pub(super) fn current(&self) -> Pointer {
        read_pointer(&self.h().current()).unwrap()
    }

    pub(super) fn previous(&self) -> Pointer {
        read_pointer(&self.h().previous()).unwrap()
    }

    /// The usual starting point: 1.0.0 and 2.0.0 sealed, `current` on 1.0.0.
    pub(super) fn two(&self) {
        self.sealed("1.0.0");
        self.sealed("2.0.0");
        self.link("current", "1.0.0");
    }
}

pub(super) fn ctx<'a>(fx: &Fx, faults: &'a dyn Faults, entropy: &'a Counter) -> Context<'a> {
    Context {
        home: fx.h(),
        frame: false,
        rollout: false,
        own_exe: Some(fx.own.clone()),
        clock: &CLOCK,
        entropy,
        faults,
    }
}

pub(super) fn rel(v: &str) -> Pointer {
    Pointer::Release(v.to_string())
}

type During = RefCell<Option<Box<dyn Fn()>>>;

/// A config check that answers `code` and records what it saw.
struct FakeCheck {
    code: i32,
    since: Option<&'static str>,
    home: PathBuf,
    lock_was_free: Cell<Option<bool>>,
    during: During,
}

impl FakeCheck {
    fn new(fx: &Fx, code: i32) -> Self {
        Self {
            code,
            since: None,
            home: fx.home.clone(),
            lock_was_free: Cell::new(None),
            during: RefCell::new(None),
        }
    }
}

impl ConfigCheck for FakeCheck {
    fn run(&self, bh: &Path) -> CheckRun {
        assert!(bh.ends_with("releases/1.0.0/bin/bh"), "{}", bh.display());
        // switch.lock must be free while the check runs: a second open file description
        // takes it without waiting.
        let file = fs::OpenOptions::new()
            .read(true)
            .write(true)
            .open(self.home.join("switch.lock"))
            .unwrap();
        let free = file.try_lock().is_ok();
        drop(file);
        self.lock_was_free.set(Some(free));
        if let Some(f) = self.during.borrow().as_ref() {
            f();
        }
        CheckRun::Exited(self.code)
    }

    fn contract_since(&self) -> Option<&str> {
        self.since
    }
}

fn decision(out: &Outcome, v: &str) -> String {
    at_map(&out.details, &format!("/releases/{v}"))
        .as_str()
        .unwrap()
        .to_string()
}

/// `value` at a JSON pointer, `Null` when absent (indexing is denied, even in tests).
fn at<'a>(value: &'a serde_json::Value, pointer: &str) -> &'a serde_json::Value {
    value.pointer(pointer).unwrap_or(&serde_json::Value::Null)
}

/// [`at`] over an outcome's details.
fn at_map(map: &serde_json::Map<String, serde_json::Value>, pointer: &str) -> serde_json::Value {
    at(&serde_json::Value::Object(map.clone()), pointer).clone()
}

// ---- the contract's example files
// --------------------------------------------------------

fn examples(kind: &str) -> Vec<(String, String)> {
    let dir = Path::new(env!("CARGO_MANIFEST_DIR"))
        .join("../../docs/schemas/host-runtime/examples")
        .join(kind);
    let mut out: Vec<_> = fs::read_dir(&dir)
        .unwrap()
        .map(|e| {
            let p = e.unwrap().path();
            (
                p.file_name().unwrap().to_string_lossy().into_owned(),
                fs::read_to_string(&p).unwrap(),
            )
        })
        .collect();
    out.sort();
    assert!(!out.is_empty(), "{}", dir.display());
    out
}

#[test]
fn every_switch_example_reads_as_the_schema_says() {
    let mut seen = 0;
    for (name, text) in examples("valid") {
        if name.starts_with("switch-") {
            let rec = SwitchRecord::parse(&text).unwrap_or_else(|e| panic!("{name}: {e}"));
            // A rewrite keeps every field, so the record reads back the same.
            assert_eq!(SwitchRecord::parse(&rec.to_json()).unwrap(), rec, "{name}");
            seen += 1;
        }
    }
    assert!(seen >= 10);
    for (name, text) in examples("invalid") {
        if name.starts_with("switch-") {
            assert!(
                matches!(read_record(Some(&text)), RecordRead::Unreadable(_)),
                "{name} must be unreadable"
            );
        }
    }
    assert_eq!(read_record(None), RecordRead::Absent);
    for bad in ["", "[]", "{\"format\": 2}", "not json"] {
        assert!(
            matches!(read_record(Some(bad)), RecordRead::Unreadable(_)),
            "{bad}"
        );
    }
}

#[test]
fn every_seal_example_seals_or_unseals_as_the_schema_says() {
    for (name, text) in examples("valid") {
        if name.starts_with("release-seal") {
            let v: serde_json::Value = serde_json::from_str(&text).unwrap();
            let version = at(&v, "/version").as_str().unwrap();
            Seal::parse(&text, version).unwrap_or_else(|e| panic!("{name}: {e}"));
            // The same seal in another version's directory does not seal it.
            assert!(Seal::parse(&text, "9.9.9").is_err(), "{name}");
        }
    }
    for (name, text) in examples("invalid") {
        if name.starts_with("release-seal") {
            let v: serde_json::Value = serde_json::from_str(&text).unwrap();
            let version = at(&v, "/version").as_str().unwrap_or("0.45.0");
            assert!(Seal::parse(&text, version).is_err(), "{name} must not seal");
        }
    }
    let seal = Seal::parse(&seal_json("1.0.0", false, true), "1.0.0").unwrap();
    assert!(seal.admits_launcher(false) && !seal.admits_launcher(true));
    let seal = Seal::parse(&seal_json("1.0.0", false, false), "1.0.0").unwrap();
    assert!(!seal.admits_launcher(false));
    let seal = Seal::parse(&seal_json("1.0.0", true, false), "1.0.0").unwrap();
    assert!(seal.admits_launcher(true));
}

#[test]
fn runtime_examples_never_block_and_bad_values_are_named() {
    for (name, text) in examples("valid") {
        if name.starts_with("runtime-") {
            let s = RuntimeSettings::parse(Some(&text));
            assert!(s.warnings.is_empty(), "{name}: {:?}", s.warnings);
        }
    }
    for (name, text) in examples("invalid") {
        if name.starts_with("runtime-") {
            let s = RuntimeSettings::parse(Some(&text));
            assert!(!s.warnings.is_empty(), "{name} must warn");
            assert_eq!(s.keep, 3, "{name}: the default applies");
        }
    }
    let s = RuntimeSettings::parse(Some(
        r#"{"keep": 1, "gate_s": 0, "rollout": {"pull": true}}"#,
    ));
    assert_eq!((s.keep, s.gate_s, s.rollout_pull), (1, 600, true));
    assert_eq!(s.warnings.len(), 1);
    assert!(
        s.warnings.first().unwrap().contains("gate_s"),
        "{:?}",
        s.warnings
    );
    assert_eq!(RuntimeSettings::parse(None), RuntimeSettings::default());
    assert_eq!(RuntimeSettings::parse(Some("")), RuntimeSettings::default());
    assert_eq!(RuntimeSettings::parse(Some(r#"{"keep": 4.0}"#)).keep, 4);
}

#[test]
fn every_start_history_example_reads_as_the_schema_says() {
    let mut seen = 0;
    for (name, text) in examples("valid") {
        if name.starts_with("start-history-") {
            let h = StartHistory::parse(&text).unwrap_or_else(|e| panic!("{name}: {e}"));
            assert_eq!(StartHistory::parse(&h.to_json()).unwrap(), h, "{name}");
            seen += 1;
        }
    }
    assert!(seen >= 3);
    for (name, text) in examples("invalid") {
        if name.starts_with("start-history-") {
            assert!(
                matches!(read_history(Some(&text)), HistoryRead::Unreadable(_)),
                "{name} must be unreadable"
            );
        }
    }
    assert_eq!(read_history(None), HistoryRead::Absent);
}

#[test]
fn timestamps_are_rfc_3339_utc_whole_seconds() {
    assert_eq!(timestamp(0), "1970-01-01T00:00:00Z");
    assert_eq!(timestamp(1_796_412_600), "2026-12-04T19:30:00Z");
    assert_eq!(timestamp(951_782_400), "2000-02-29T00:00:00Z");
}

#[test]
fn parse_timestamp_inverts_timestamp() {
    for secs in [0, 59, 86_399, 951_782_400, 1_796_412_600, 4_102_444_799] {
        assert_eq!(parse_timestamp(&timestamp(secs)), Some(secs));
    }
    assert_eq!(parse_timestamp("2026-12-04T19:30:00Z"), Some(1_796_412_600));
    for bad in [
        "",
        "2026-12-04 19:30:00Z",
        "2026-13-04T19:30:00Z",
        "2026-12-04T24:00:00Z",
        "1969-12-31T23:59:59Z",
        "2026-12-04T19:30:00Z ",
    ] {
        assert_eq!(parse_timestamp(bad), None, "{bad}");
    }
}

// ---- the reconcile table
// -----------------------------------------------------------------

#[test]
fn the_reconcile_table_row_by_row() {
    let record = |state: State, reason: Option<&str>, n: u64| {
        let mut rec = SwitchRecord::parse(&format!(
            r#"{{"format": 1, "nonce": "{NONCE}", "from": "1.0.0", "to": "2.0.0", "started_at": "2026-12-04T19:40:00Z", "gate_s": 600, "attempt": {{"n": 0, "ready": null}}, "failures": 0, "state": "pending", "reason": null}}"#
        ))
        .unwrap();
        rec.state = state;
        rec.reason = reason.map(str::to_string);
        rec.attempt.n = n;
        if state == State::Held {
            rec.held_since = Some("2026-12-04T19:50:00Z".into());
        }
        RecordRead::Record(rec)
    };
    let rb = record(State::RolledBack, Some(reason::OPERATOR_ROLLBACK), 1);
    let ok = record(State::Confirmed, None, 1);
    let p0 = record(State::Pending, None, 0);
    let p2 = record(State::Pending, None, 2);
    let h1 = record(State::Held, Some(reason::GATE_TIMEOUT), 1);
    let h0 = record(State::Held, Some(reason::GATE_TIMEOUT), 0);
    let none = Pointer::Absent;
    let cases = [
        (&rb, rel("2.0.0"), none.clone(), "set-current"),
        (&rb, rel("1.0.0"), none.clone(), "settled"),
        (&ok, rel("2.0.0"), none.clone(), "set-previous"),
        (&ok, rel("2.0.0"), rel("0.9.0"), "set-previous"),
        (&ok, rel("2.0.0"), rel("1.0.0"), "settled"),
        (&p0, rel("1.0.0"), none.clone(), "aborted"),
        (&p2, rel("1.0.0"), none.clone(), "unrecorded-rollback"),
        (&h1, rel("1.0.0"), none.clone(), "unrecorded-rollback"),
        (&p0, rel("2.0.0"), none.clone(), "in-progress"),
        (&h1, rel("2.0.0"), none.clone(), "in-progress"),
        // current neither from nor to, in any state, including absent and foreign links.
        (&p0, rel("3.0.0"), none.clone(), "inconsistent"),
        (&ok, rel("3.0.0"), none.clone(), "inconsistent"),
        (&rb, Pointer::Absent, none.clone(), "inconsistent"),
        (
            &h1,
            Pointer::Other("/opt/bh".into()),
            none.clone(),
            "inconsistent",
        ),
        // held with no attempt and current = from: aborted (operator decision 2026-12-05).
        (&h0, rel("1.0.0"), none.clone(), "aborted"),
    ];
    for (rec, current, previous, want) in cases {
        let row = plan(rec, &current, &previous);
        assert_eq!(row.name(), want, "{rec:?} {current:?} {previous:?}");
    }
    assert_eq!(
        plan(&RecordRead::Absent, &rel("1.0.0"), &none),
        Row::NoRecord
    );
    assert_eq!(
        plan(&RecordRead::Unreadable("x".into()), &rel("1.0.0"), &none).name(),
        "unreadable"
    );
}

#[test]
fn reconcile_repairs_each_row_on_disk() {
    let _guard = guard();
    let entropy = Counter::default();
    // rolled-back with current = to: current := from.
    let f = fx("rc-rb");
    f.two();
    f.link("current", "2.0.0");
    f.record("rolled-back", Some("crash-loop"), 3);
    let out = ctx(&f, &NoFaults, &entropy).reconcile().unwrap();
    assert_eq!(out.action, "set-current");
    assert_eq!(f.current(), rel("1.0.0"));
    // confirmed with previous elsewhere: previous := from.
    let f = fx("rc-ok");
    f.two();
    f.link("current", "2.0.0");
    f.record("confirmed", None, 1);
    ctx(&f, &NoFaults, &entropy).reconcile().unwrap();
    assert_eq!(f.previous(), rel("1.0.0"));
    // pending or held, no attempt, current = from: aborted.
    for (state, reason) in [("pending", None), ("held", Some("gate-timeout"))] {
        let f = fx(&format!("rc-ab-{state}"));
        f.two();
        f.record(state, reason, 0);
        ctx(&f, &NoFaults, &entropy).reconcile().unwrap();
        let rec = f.rec();
        assert_eq!(
            (rec.state, rec.reason.as_deref(), rec.held_since.as_deref()),
            (State::RolledBack, Some("aborted"), None),
            "{state}"
        );
        assert_eq!(rec.nonce, NONCE);
    }
    // pending or held, an attempt opened, current = from: unrecorded-rollback.
    for state in ["pending", "held"] {
        let f = fx(&format!("rc-ur-{state}"));
        f.two();
        f.record(state, (state == "held").then_some("gate-timeout"), 2);
        ctx(&f, &NoFaults, &entropy).reconcile().unwrap();
        let rec = f.rec();
        assert_eq!(
            rec.reason.as_deref(),
            Some("unrecorded-rollback"),
            "{state}"
        );
        assert_eq!(rec.held_since, None);
        assert_eq!(f.current(), rel("1.0.0"));
    }
    // current = to while unconfirmed: a no-op, byte for byte.
    let f = fx("rc-ip");
    f.two();
    f.link("current", "2.0.0");
    f.record("pending", None, 1);
    let before = f.raw();
    let out = ctx(&f, &NoFaults, &entropy).reconcile().unwrap();
    assert_eq!(out.action, "in-progress");
    assert_eq!(f.raw(), before);
    assert_eq!(f.current(), rel("2.0.0"));
    // neither from nor to: reported, nothing written.
    let f = fx("rc-nx");
    f.two();
    f.sealed("3.0.0");
    f.link("current", "3.0.0");
    f.record("pending", None, 1);
    let before = f.raw();
    let err = ctx(&f, &NoFaults, &entropy).reconcile().unwrap_err();
    assert!(
        matches!(&err, Error::Refused(m) if m.contains("inconsistent")),
        "{err:?}"
    );
    assert_eq!((f.raw(), f.current()), (before, rel("3.0.0")));
    // unreadable: fails closed, nothing written, the recovery is named.
    let f = fx("rc-bad");
    f.two();
    fs::write(f.h().switch_json(), "{\"format\": 2}").unwrap();
    let err = ctx(&f, &NoFaults, &entropy).reconcile().unwrap_err();
    assert!(
        matches!(&err, Error::Refused(m) if m.contains("switch.json.bad")),
        "{err:?}"
    );
    assert_eq!(f.raw().unwrap(), b"{\"format\": 2}");
}

// ---- switch, first pointer, bootstrap
// ----------------------------------------------------

#[test]
fn the_first_pointer_writes_no_record_and_installs_the_targets_binary() {
    let _guard = guard();
    let f = fx("first");
    f.sealed("1.0.0");
    let entropy = Counter::default();
    let c = ctx(&f, &NoFaults, &entropy);
    let out = c.switch("1.0.0", &Expect::default()).unwrap();
    assert_eq!(out.action, "first-pointer");
    assert_eq!(f.current(), rel("1.0.0"));
    assert_eq!(f.raw(), None, "no record");
    // The launcher is the target's own bin/bh, with no .previous and no marker.
    assert_eq!(fs::read_to_string(f.h().launcher()).unwrap(), "bh 1.0.0");
    assert!(!f.h().launcher_previous().exists() && !f.h().promoted().exists());
    // Not rollback-able: there is no record.
    let err = c.rollback(
        "operator-rollback",
        &Expect::default(),
        &FakeCheck::new(&f, 0),
    );
    assert!(matches!(err, Err(Error::Refused(_))), "{err:?}");
}

#[test]
fn a_switch_records_pending_first_then_points_current_and_bootstraps_the_launcher() {
    let _guard = guard();
    let f = fx("switch");
    f.two();
    fs::write(f.h().runtime_json(), r#"{"gate_s": 900}"#).unwrap();
    let entropy = Counter::default();
    let c = ctx(&f, &NoFaults, &entropy);
    let out = c.switch("2.0.0", &Expect::default()).unwrap();
    assert_eq!(out.action, "switched");
    let rec = f.rec();
    assert_eq!(
        (rec.state, rec.from.as_str(), rec.to.as_str(), rec.gate_s),
        (State::Pending, "1.0.0", "2.0.0", 900)
    );
    assert_eq!(rec.nonce, "00000000000000000000000000000001");
    assert_eq!(rec.started_at, "2026-12-04T19:30:00Z");
    assert_eq!(
        (rec.attempt.n, rec.attempt.ready.clone(), rec.failures),
        (0, None, 0)
    );
    assert_eq!(f.current(), rel("2.0.0"));
    // Bootstrap: the writer's own binary, no .previous, no marker.
    assert_eq!(fs::read_to_string(f.h().launcher()).unwrap(), "own binary");
    assert!(!f.h().launcher_previous().exists() && !f.h().promoted().exists());
    // A second switch is refused while this one is unconfirmed.
    f.sealed("3.0.0");
    assert!(matches!(
        c.switch("3.0.0", &Expect::default()),
        Err(Error::Refused(_))
    ));
    // Switching to what current already names is a no-op.
    c.confirm(&Expect::default()).unwrap();
    let out = c.switch("2.0.0", &Expect::default()).unwrap();
    assert_eq!(out.action, "none");
    // The next switch gets a fresh nonce.
    c.switch("3.0.0", &Expect::default()).unwrap();
    assert_eq!(f.rec().nonce, "00000000000000000000000000000002");
    assert_eq!(f.rec().from, "2.0.0");
}

#[test]
fn a_record_without_current_refuses_and_unsealed_releases_are_never_pointed_at() {
    let _guard = guard();
    let entropy = Counter::default();
    // A record exists but current does not: the neither-from-nor-to row.
    let f = fx("nocur");
    f.sealed("1.0.0");
    f.sealed("2.0.0");
    f.record("confirmed", None, 1);
    let err = ctx(&f, &NoFaults, &entropy).switch("2.0.0", &Expect::default());
    assert!(
        matches!(&err, Err(Error::Refused(m)) if m.contains("neither")),
        "{err:?}"
    );
    assert_eq!(f.current(), Pointer::Absent);

    let f = fx("unsealed");
    f.sealed("1.0.0");
    f.link("current", "1.0.0");
    f.release("2.0.0", None);
    // A seal that names another version does not seal the directory either.
    f.release("3.0.0", None);
    fs::write(f.h().seal_path("3.0.0"), seal_json("3.0.1", false, false)).unwrap();
    let c = ctx(&f, &NoFaults, &entropy);
    for v in ["2.0.0", "3.0.0", "4.0.0"] {
        let err = c.switch(v, &Expect::default());
        assert!(
            matches!(&err, Err(Error::Refused(m)) if m.contains("not sealed")),
            "{v}: {err:?}"
        );
        assert_eq!(f.current(), rel("1.0.0"));
        assert_eq!(f.raw(), None);
    }
    // A first pointer at an unsealed release is refused too.
    let f = fx("unsealed-first");
    f.release("1.0.0", None);
    assert!(ctx(&f, &NoFaults, &entropy)
        .switch("1.0.0", &Expect::default())
        .is_err());
    assert_eq!(f.current(), Pointer::Absent);
    // Reconcile never points at an unsealed `from`.
    let f = fx("unsealed-from");
    f.release("1.0.0", None);
    f.sealed("2.0.0");
    f.link("current", "2.0.0");
    f.record("rolled-back", Some("crash-loop"), 1);
    assert!(ctx(&f, &NoFaults, &entropy).reconcile().is_err());
    assert_eq!(f.current(), rel("2.0.0"));
    // ...and a rollback to an unsealed `from` is refused before anything is written.
    let f = fx("unsealed-rb");
    f.release("1.0.0", None);
    f.sealed("2.0.0");
    f.link("current", "2.0.0");
    f.record("pending", None, 1);
    let before = f.raw();
    let check = FakeCheck::new(&f, 0);
    assert!(ctx(&f, &NoFaults, &entropy)
        .rollback("operator-rollback", &Expect::default(), &check)
        .is_err());
    assert_eq!((f.raw(), f.current()), (before, rel("2.0.0")));
    assert_eq!(check.lock_was_free.get(), None, "the check never ran");
}

// ---- crashes between steps
// ---------------------------------------------------------------

/// After a crash at any step, the record is never behind the pointers: the state is one a
/// repairing (or no-op) row covers, and reconcile brings it level.
#[test]
fn a_crash_between_steps_never_leaves_the_record_behind_the_pointer() {
    let _guard = guard();
    let entropy = Counter::default();
    // switch: crash after the launcher, after the record, after the pointer.
    for (step, want) in [
        (Step::LauncherInstalled, None),
        (Step::RecordWritten, Some("aborted")),
        (Step::CurrentMoved, Some("in-progress")),
    ] {
        let f = fx(&format!("crash-switch-{step:?}"));
        f.two();
        let crash = CrashAfter(Cell::new(Some(step)));
        let err = ctx(&f, &crash, &entropy).switch("2.0.0", &Expect::default());
        assert!(matches!(err, Err(Error::Io(_))), "{step:?}: {err:?}");
        let row = plan(&f.read(), &f.current(), &f.previous());
        match want {
            None => assert_eq!(row, Row::NoRecord, "{step:?}"),
            Some(name) => assert_eq!(row.name(), name, "{step:?}"),
        }
        // Never: current on `to` without a pending record.
        if f.current() == rel("2.0.0") {
            assert_eq!(f.rec().state, State::Pending);
        }
        ctx(&f, &NoFaults, &entropy).reconcile().unwrap();
        let row = plan(&f.read(), &f.current(), &f.previous());
        assert!(!row.needs_repair(), "{step:?}: {row:?}");
    }
    // rollback: a crash after the record leaves `rolled-back` with current = to.
    let f = fx("crash-rb");
    f.two();
    f.link("current", "2.0.0");
    f.record("pending", None, 1);
    let crash = CrashAfter(Cell::new(Some(Step::RecordWritten)));
    let check = FakeCheck::new(&f, 0);
    assert!(ctx(&f, &crash, &entropy)
        .rollback("operator-rollback", &Expect::default(), &check)
        .is_err());
    assert_eq!(
        plan(&f.read(), &f.current(), &f.previous()),
        Row::SetCurrent
    );
    ctx(&f, &NoFaults, &entropy).reconcile().unwrap();
    assert_eq!(f.current(), rel("1.0.0"));
    // confirm: after the record, previous is behind; during promotion, the marker is stale
    // and the confirmed row promotes again (idempotent).
    for step in [
        Step::RecordWritten,
        Step::PreviousMoved,
        Step::LauncherPromoted,
    ] {
        let f = fx(&format!("crash-ok-{step:?}"));
        f.sealed("1.0.0");
        f.release("2.0.0", Some((true, false)));
        f.link("current", "2.0.0");
        f.record("pending", None, 1);
        let crash = CrashAfter(Cell::new(Some(step)));
        assert!(ctx(&f, &crash, &entropy)
            .confirm(&Expect::default())
            .is_err());
        assert_eq!(f.rec().state, State::Confirmed, "{step:?}");
        ctx(&f, &NoFaults, &entropy).reconcile().unwrap();
        assert_eq!(f.previous(), rel("1.0.0"), "{step:?}");
        assert_eq!(fs::read_to_string(f.h().launcher()).unwrap(), "bh 2.0.0");
        assert_eq!(fs::read_to_string(f.h().promoted()).unwrap(), NONCE);
    }
}

// ---- compare-and-set and the lock
// ---------------------------------------------------------

#[test]
fn a_stale_nonce_or_state_writes_nothing() {
    let _guard = guard();
    let f = fx("cas");
    f.two();
    f.link("current", "2.0.0");
    f.record("pending", None, 1);
    let entropy = Counter::default();
    let c = ctx(&f, &NoFaults, &entropy);
    let before = f.raw();
    let stale = Expect {
        nonce: Some("ffffffffffffffffffffffffffffffff".into()),
        state: None,
    };
    assert!(matches!(c.confirm(&stale), Err(Error::Conflict(_))));
    let wrong_state = Expect {
        nonce: Some(NONCE.into()),
        state: Some(State::Held),
    };
    assert!(matches!(
        c.hold("gate-timeout", &wrong_state),
        Err(Error::Conflict(_))
    ));
    let check = FakeCheck::new(&f, 0);
    assert!(matches!(
        c.rollback("operator-rollback", &stale, &check),
        Err(Error::Conflict(_))
    ));
    assert_eq!(f.raw(), before);
    // The matching expectation goes through.
    let right = Expect {
        nonce: Some(NONCE.into()),
        state: Some(State::Pending),
    };
    c.hold("gate-timeout", &right).unwrap();
    assert_eq!(f.rec().state, State::Held);
}

#[test]
fn the_launchers_rollback_and_a_confirm_cannot_both_win() {
    let _guard = guard();
    // The record is confirmed while the rollback's check runs (the lock is free then):
    // the rollback re-reads under the lock, sees another state and writes nothing.
    let f = fx("race");
    f.two();
    f.link("current", "2.0.0");
    f.record("pending", None, 1);
    let entropy = Counter::default();
    let check = FakeCheck::new(&f, 0);
    let home = f.home.clone();
    let own = f.own.clone();
    *check.during.borrow_mut() = Some(Box::new(move || {
        let entropy = Counter::default();
        let other = Context {
            home: Home::new(&home),
            frame: false,
            rollout: false,
            own_exe: Some(own.clone()),
            clock: &CLOCK,
            entropy: &entropy,
            faults: &NoFaults,
        };
        other.confirm(&Expect::default()).unwrap();
    }));
    let err =
        ctx(&f, &NoFaults, &entropy).rollback("operator-rollback", &Expect::default(), &check);
    assert!(matches!(err, Err(Error::Conflict(_))), "{err:?}");
    assert_eq!(
        check.lock_was_free.get(),
        Some(true),
        "switch.lock is free during the check"
    );
    assert_eq!(f.rec().state, State::Confirmed);
    assert_eq!(f.current(), rel("2.0.0"));
}

#[test]
fn switch_lock_is_close_on_exec_and_released_on_drop() {
    let _guard = guard();
    let f = fx("lock");
    let lock = Exclusive::acquire(&f.h().switch_lock()).unwrap();
    assert!(
        is_close_on_exec(lock.file()).unwrap(),
        "never inherited by a child"
    );
    assert!(try_exclusive_existing(&f.h().switch_lock())
        .unwrap()
        .is_none());
    drop(lock);
    assert!(try_exclusive_existing(&f.h().switch_lock())
        .unwrap()
        .is_some());
}

// ---- rollback, confirm, hold
// --------------------------------------------------------------

#[test]
fn rollback_reads_froms_check_under_the_exit_code_contract() {
    let _guard = guard();
    let entropy = Counter::default();
    // 0 passes: rolled-back, current := from, held_since dropped.
    let f = fx("rb-pass");
    f.two();
    f.link("current", "2.0.0");
    f.record("held", Some("gate-timeout"), 1);
    let check = FakeCheck::new(&f, 0);
    let out = ctx(&f, &NoFaults, &entropy)
        .rollback("operator-rollback", &Expect::default(), &check)
        .unwrap();
    assert!(
        out.notes.iter().all(|n| !n.contains("warning")),
        "{:?}",
        out.notes
    );
    let rec = f.rec();
    assert_eq!(
        (rec.state, rec.reason.as_deref(), rec.held_since.as_deref()),
        (State::RolledBack, Some("operator-rollback"), None)
    );
    assert_eq!(f.current(), rel("1.0.0"));
    // 75, and 1 or 70 from a release older than the contract: inconclusive, proceed with
    // a warning.
    for code in [75, 1, 70] {
        let f = fx(&format!("rb-inc-{code}"));
        f.two();
        f.link("current", "2.0.0");
        f.record("pending", None, 1);
        let check = FakeCheck::new(&f, code);
        let out = ctx(&f, &NoFaults, &entropy)
            .rollback("crash-loop", &Expect::default(), &check)
            .unwrap();
        assert!(
            out.notes.iter().any(|n| n.contains("warning")),
            "{code}: {:?}",
            out.notes
        );
        assert_eq!(f.rec().reason.as_deref(), Some("crash-loop"));
        assert_eq!(f.current(), rel("1.0.0"));
    }
    // 1 from a release with the contract refuses: held, rollback-refused, current stays.
    let f = fx("rb-refuse");
    f.two();
    f.link("current", "2.0.0");
    f.record("pending", None, 1);
    let mut check = FakeCheck::new(&f, 1);
    check.since = Some("1.0.0");
    let c = ctx(&f, &NoFaults, &entropy);
    let err = c.rollback("operator-rollback", &Expect::default(), &check);
    assert!(matches!(err, Err(Error::RollbackRefused(_))), "{err:?}");
    let rec = f.rec();
    assert_eq!(
        (rec.state, rec.reason.as_deref()),
        (State::Held, Some("rollback-refused"))
    );
    assert_eq!(rec.held_since.as_deref(), Some("2026-12-04T19:30:00Z"));
    assert_eq!(f.current(), rel("2.0.0"));
    // Terminal for the gate: hold cannot turn it back into gate-timeout...
    assert!(matches!(
        c.hold("gate-timeout", &Expect::default()),
        Err(Error::Refused(_))
    ));
    // ...but the operator's rollback re-runs the check, and passes once the config is fixed.
    let check = FakeCheck::new(&f, 0);
    c.rollback("operator-rollback", &Expect::default(), &check)
        .unwrap();
    assert_eq!(f.current(), rel("1.0.0"));
    // A held or reconcile reason is not a rollback reason; a rolled-back switch is not
    // rolled back again.
    for bad in ["gate-timeout", "aborted", "Not Kebab", "operator-rollback"] {
        assert!(
            matches!(
                c.rollback(bad, &Expect::default(), &check),
                Err(Error::Refused(_))
            ),
            "{bad}"
        );
    }
}

#[test]
fn confirm_moves_previous_and_promotes_only_under_the_launcher_rule() {
    let _guard = guard();
    let entropy = Counter::default();
    // A sub-epic A seal (unverified, no allowance): confirmed, previous moved, no
    // promotion and no marker; the bootstrap launcher stays.
    let f = fx("ok-a");
    f.two();
    f.link("current", "2.0.0");
    f.record("held", Some("rollback-refused"), 2);
    let out = ctx(&f, &NoFaults, &entropy)
        .confirm(&Expect::default())
        .unwrap();
    let rec = f.rec();
    assert_eq!(
        (rec.state, rec.reason, rec.held_since),
        (State::Confirmed, None, None)
    );
    assert_eq!(f.previous(), rel("1.0.0"));
    assert!(
        out.notes.iter().any(|n| n.contains("promotion skipped")),
        "{:?}",
        out.notes
    );
    assert_eq!(fs::read_to_string(f.h().launcher()).unwrap(), "own binary");
    assert!(!f.h().promoted().exists());
    // A seal that passes: the release's bin/bh is promoted, the old launcher kept as
    // .previous, and the nonce recorded.
    let f = fx("ok-promote");
    f.sealed("1.0.0");
    f.release("2.0.0", Some((false, true)));
    f.link("current", "2.0.0");
    fs::create_dir_all(f.h().launcher_dir()).unwrap();
    fs::write(f.h().launcher(), "old launcher").unwrap();
    f.record("pending", None, 1);
    ctx(&f, &NoFaults, &entropy)
        .confirm(&Expect::default())
        .unwrap();
    assert_eq!(fs::read_to_string(f.h().launcher()).unwrap(), "bh 2.0.0");
    assert_eq!(
        fs::read_to_string(f.h().launcher_previous()).unwrap(),
        "old launcher"
    );
    assert_eq!(fs::read_to_string(f.h().promoted()).unwrap(), NONCE);
    // Reconcile with the marker current changes nothing.
    ctx(&f, &NoFaults, &entropy).reconcile().unwrap();
    assert_eq!(
        fs::read_to_string(f.h().launcher_previous()).unwrap(),
        "old launcher"
    );
    // On a frame, allow_unverified_launcher does not count.
    let f = fx("ok-frame");
    f.sealed("1.0.0");
    f.release("2.0.0", Some((false, true)));
    f.link("current", "2.0.0");
    f.record("pending", None, 1);
    let mut c = ctx(&f, &NoFaults, &entropy);
    c.frame = true;
    c.confirm(&Expect::default()).unwrap();
    assert!(
        !f.h().launcher().exists(),
        "no bootstrap and no promotion on a frame"
    );
    // Re-promotion when the launcher already equals current/bin/bh: no copy, no rename,
    // only the marker.
    let f = fx("ok-equal");
    f.sealed("1.0.0");
    f.release("2.0.0", Some((true, false)));
    f.link("current", "2.0.0");
    fs::create_dir_all(f.h().launcher_dir()).unwrap();
    fs::write(f.h().launcher(), "bh 2.0.0").unwrap();
    f.record("pending", None, 1);
    let out = ctx(&f, &NoFaults, &entropy)
        .confirm(&Expect::default())
        .unwrap();
    assert!(
        out.notes.iter().any(|n| n.contains("already equals")),
        "{:?}",
        out.notes
    );
    assert!(!f.h().launcher_previous().exists());
    assert_eq!(fs::read_to_string(f.h().promoted()).unwrap(), NONCE);
    // confirm cannot run against an unreadable record.
    fs::write(f.h().switch_json(), "garbage").unwrap();
    assert!(matches!(
        ctx(&f, &NoFaults, &entropy).confirm(&Expect::default()),
        Err(Error::Refused(_))
    ));
}

#[test]
fn hold_enters_held_once_and_keeps_held_since() {
    let _guard = guard();
    let f = fx("hold");
    f.two();
    f.link("current", "2.0.0");
    f.record("pending", None, 1);
    let entropy = Counter::default();
    let c = ctx(&f, &NoFaults, &entropy);
    c.hold("gate-timeout", &Expect::default()).unwrap();
    let rec = f.rec();
    assert_eq!(rec.reason.as_deref(), Some("gate-timeout"));
    assert_eq!(rec.held_since.as_deref(), Some("2026-12-04T19:30:00Z"));
    let before = f.raw();
    assert_eq!(
        c.hold("gate-timeout", &Expect::default()).unwrap().action,
        "none"
    );
    assert_eq!(f.raw(), before);
    // gate-timeout -> rollback-refused keeps the original held_since.
    let later = FixedClock(1_796_416_200);
    let mut c2 = ctx(&f, &NoFaults, &entropy);
    c2.clock = &later;
    c2.hold("rollback-refused", &Expect::default()).unwrap();
    assert_eq!(f.rec().held_since.as_deref(), Some("2026-12-04T19:30:00Z"));
    assert!(matches!(
        c.hold("crash-loop", &Expect::default()),
        Err(Error::Refused(_))
    ));
}

#[test]
fn ready_writes_only_for_the_open_attempt_of_the_same_switch() {
    let _guard = guard();
    let f = fx("ready");
    f.two();
    f.link("current", "2.0.0");
    f.record("pending", None, 2);
    let entropy = Counter::default();
    let c = ctx(&f, &NoFaults, &entropy);
    let before = f.raw();
    // A stale nonce, an attempt that is not the open one: nothing written.
    let stale = "ffffffffffffffffffffffffffffffff";
    assert!(matches!(
        c.ready(stale, 2, "ready"),
        Err(Error::Conflict(_))
    ));
    assert!(matches!(
        c.ready(NONCE, 1, "ready"),
        Err(Error::Conflict(_))
    ));
    assert!(matches!(
        c.ready(NONCE, 3, "ready"),
        Err(Error::Conflict(_))
    ));
    assert!(matches!(c.ready(NONCE, 0, "ready"), Err(Error::Refused(_))));
    assert!(matches!(c.ready(NONCE, 2, "up"), Err(Error::Refused(_))));
    assert_eq!(f.raw(), before);
    // The right nonce and attempt: load-inconclusive, then ready; state and nonce stay,
    // so the launcher never reads the report as a transition.
    let out = c.ready(NONCE, 2, "load-inconclusive").unwrap();
    assert_eq!(out.action, "ready");
    assert_eq!(f.rec().attempt.ready.as_deref(), Some("load-inconclusive"));
    c.ready(NONCE, 2, "ready").unwrap();
    let rec = f.rec();
    assert_eq!(rec.attempt.ready.as_deref(), Some("ready"));
    assert_eq!(
        (rec.state, rec.nonce.as_str(), rec.attempt.n),
        (State::Pending, NONCE, 2)
    );
    let same = f.raw();
    assert_eq!(c.ready(NONCE, 2, "ready").unwrap().action, "none");
    assert_eq!(f.raw(), same);
    // Held (either reason) still takes the report; a settled switch does not.
    f.record("held", Some("gate-timeout"), 2);
    c.ready(NONCE, 2, "ready").unwrap();
    f.record("confirmed", None, 2);
    let settled = f.raw();
    assert!(matches!(
        c.ready(NONCE, 2, "ready"),
        Err(Error::Conflict(_))
    ));
    assert_eq!(f.raw(), settled);
    // `current` is `from` under an unconfirmed record: a repair row, refused.
    f.record("pending", None, 2);
    f.link("current", "1.0.0");
    assert!(matches!(c.ready(NONCE, 2, "ready"), Err(Error::Refused(_))));
    // No record, an unreadable one.
    fs::remove_file(f.h().switch_json()).unwrap();
    assert!(matches!(
        c.ready(NONCE, 2, "ready"),
        Err(Error::Conflict(_))
    ));
    fs::write(f.h().switch_json(), "{").unwrap();
    assert!(matches!(c.ready(NONCE, 2, "ready"), Err(Error::Refused(_))));
}

#[test]
fn a_ready_report_and_a_new_attempt_cannot_both_win() {
    let _guard = guard();
    // The launcher opened attempt 3 after the daemon of attempt 2 read the record: the
    // late report of attempt 2 is refused and attempt 3's `ready: null` stands.
    let f = fx("ready-cas");
    f.two();
    f.link("current", "2.0.0");
    f.record("pending", None, 3);
    let entropy = Counter::default();
    let c = ctx(&f, &NoFaults, &entropy);
    assert!(matches!(
        c.ready(NONCE, 2, "ready"),
        Err(Error::Conflict(_))
    ));
    assert_eq!(f.rec().attempt.ready, None);
    // The writer holds switch.lock: while another writer holds it, nothing is written
    // until it is released, and then the compare runs on what that writer left.
    let lock = c.lock().unwrap();
    assert!(try_exclusive_existing(&f.h().switch_lock())
        .unwrap()
        .is_none());
    drop(lock);
    c.ready(NONCE, 3, "ready").unwrap();
    assert_eq!(f.rec().attempt.ready.as_deref(), Some("ready"));
}

// ---- frames
// ------------------------------------------------------------------------------

#[test]
fn a_frame_host_refuses_switch_and_rollback_and_prune_needs_the_reference_release() {
    let _guard = guard();
    let f = fx("frame");
    f.two();
    let entropy = Counter::default();
    let mut c = ctx(&f, &NoFaults, &entropy);
    c.frame = true;
    assert!(matches!(
        c.switch("2.0.0", &Expect::default()),
        Err(Error::Frame(_))
    ));
    let check = FakeCheck::new(&f, 0);
    assert!(matches!(
        c.rollback("operator-rollback", &Expect::default(), &check),
        Err(Error::Frame(_))
    ));
    assert!(matches!(c.prune(&[], true), Err(Error::Frame(_))));
    c.prune(&["1.0.0".to_string()], true).unwrap();
    assert_eq!(f.current(), rel("1.0.0"));
    assert_eq!(f.raw(), None);
    assert!(!f.h().launcher().exists());
}

fn frame_message(result: Result<Outcome, Error>) -> String {
    match result {
        Err(Error::Frame(m)) => m,
        other => panic!("not a frame refusal: {other:?}"),
    }
}

#[test]
fn a_frame_switches_and_rolls_back_only_with_rollout() {
    let _guard = guard();
    let f = fx("frame-rollout");
    f.two();
    f.sealed("3.0.0");
    let entropy = Counter::default();
    let mut c = ctx(&f, &NoFaults, &entropy);
    c.frame = true;
    let check = FakeCheck::new(&f, 0);
    // Without --rollout: refused, and the refusal names the flag.
    let m = frame_message(c.switch("2.0.0", &Expect::default()));
    assert!(m.contains("`bh-host-launch switch <v> --rollout`"), "{m}");
    assert_eq!((f.current(), f.raw()), (rel("1.0.0"), None));
    // With it: the pending switch is recorded, and still no launcher bootstrap.
    c.rollout = true;
    let out = c.switch("2.0.0", &Expect::default()).unwrap();
    assert_eq!(out.action, "switched");
    assert_eq!((f.current(), f.rec().state), (rel("2.0.0"), State::Pending));
    assert!(!f.h().launcher().exists(), "no bootstrap on a frame");
    // The pending row: refused without the flag; with it, the usual rules apply.
    c.rollout = false;
    frame_message(c.switch("3.0.0", &Expect::default()));
    c.rollout = true;
    assert!(matches!(
        c.switch("3.0.0", &Expect::default()),
        Err(Error::Refused(_))
    ));
    // Rollback: refused without the flag, nothing written; rolled back with it.
    c.rollout = false;
    let before = f.raw();
    let m = frame_message(c.rollback("operator-rollback", &Expect::default(), &check));
    assert!(m.contains("--rollout"), "{m}");
    assert_eq!((f.current(), f.raw()), (rel("2.0.0"), before));
    assert_eq!(check.lock_was_free.get(), None, "the check never ran");
    c.rollout = true;
    let out = c
        .rollback("operator-rollback", &Expect::default(), &check)
        .unwrap();
    assert_eq!(out.action, "rolled-back");
    assert_eq!(
        (f.current(), f.rec().state, f.rec().reason.as_deref()),
        (rel("1.0.0"), State::RolledBack, Some("operator-rollback"))
    );
    // A confirmed row (a later switch) needs the flag too.
    c.rollout = false;
    frame_message(c.switch("3.0.0", &Expect::default()));
    assert_eq!(f.current(), rel("1.0.0"));
    assert!(!f.h().launcher().exists());
}

#[test]
fn a_frames_first_pointer_needs_a_verified_seal_with_or_without_rollout() {
    let _guard = guard();
    let f = fx("frame-first");
    f.release("1.0.0", Some((false, false))); // unverified
    f.release("1.1.0", Some((false, true))); // unverified, allow_unverified_launcher
    f.release("1.2.0", None); // unsealed
    f.release("2.0.0", Some((true, false))); // verified
    let entropy = Counter::default();
    let mut c = ctx(&f, &NoFaults, &entropy);
    c.frame = true;
    for rollout in [false, true] {
        c.rollout = rollout;
        for v in ["1.0.0", "1.1.0", "1.2.0"] {
            let m = frame_message(c.switch(v, &Expect::default()));
            assert!(m.contains("artifact_verified: true"), "{v}: {m}");
            assert!(m.contains("rollout"), "{v}: {m}");
            assert_eq!(f.current(), Pointer::Absent, "{v}, rollout {rollout}");
        }
    }
    assert_eq!(f.raw(), None);
    // A verified seal: admitted without the flag (adopt runs a plain `switch <v>`); the
    // first pointer writes `current` only, and the launcher bootstrap stays off.
    c.rollout = false;
    let out = c.switch("2.0.0", &Expect::default()).unwrap();
    assert_eq!(out.action, "first-pointer");
    assert_eq!((f.current(), f.raw()), (rel("2.0.0"), None));
    assert!(!f.h().launcher().exists(), "no bootstrap on a frame");
    assert!(!out.details.contains_key("launcher_installed"));
    // And with it.
    let g = fx("frame-first-rollout");
    g.release("2.0.0", Some((true, false)));
    let mut c = ctx(&g, &NoFaults, &entropy);
    c.frame = true;
    c.rollout = true;
    let out = c.switch("2.0.0", &Expect::default()).unwrap();
    assert_eq!(out.action, "first-pointer");
    assert_eq!((g.current(), g.raw()), (rel("2.0.0"), None));
    assert!(!g.h().launcher().exists());
}

#[test]
fn the_launchers_crash_loop_rollback_still_refuses_on_a_frame() {
    let _guard = guard();
    // The launcher's start mode builds its context without `rollout` and rolls back the
    // way launch.rs does: `rollback_run` with the record's nonce and state.
    let f = fx("frame-crash-loop");
    f.two();
    f.link("current", "2.0.0");
    f.record("pending", None, 3);
    let entropy = Counter::default();
    let mut c = ctx(&f, &NoFaults, &entropy);
    c.frame = true;
    assert!(!c.rollout);
    let check = FakeCheck::new(&f, 0);
    let before = f.raw();
    let expect = Expect {
        nonce: Some(NONCE.into()),
        state: Some(State::Pending),
    };
    let run = c.rollback_run(reason::CRASH_LOOP, &expect, &check);
    assert!(
        matches!(run.result, Err(Error::Frame(_))),
        "{:?}",
        run.result
    );
    assert!(run.verdict.is_none(), "the check never ran");
    assert_eq!((f.current(), f.raw()), (rel("2.0.0"), before));
}

// ---- prune
// -------------------------------------------------------------------------------

#[test]
fn prune_keeps_the_protected_and_newest_and_skips_unsealed_and_in_use() {
    let _guard = guard();
    let f = fx("prune");
    for v in [
        "1.0.0", "1.1.0", "1.2.0", "1.3.0", "1.4.0", "1.5.0", "1.6.0",
    ] {
        f.sealed(v);
    }
    f.release("1.7.0", None); // unsealed
    f.sealed("1.8.0");
    fs::write(f.h().installing("1.8.0"), "").unwrap(); // a reinstall in progress
    f.link("current", "1.6.0");
    f.link("previous", "1.5.0");
    // The record's 1.0.0 -> 2.0.0 is confirmed, so it protects nothing by itself.
    f.record("confirmed", None, 1);
    fs::write(f.h().runtime_json(), r#"{"keep": 1}"#).unwrap();
    // 1.2.0 is in use: a process holds its .inuse shared.
    let inuse = fs::File::open(f.h().inuse("1.2.0")).unwrap();
    inuse.lock_shared().unwrap();
    let entropy = Counter::default();
    let c = ctx(&f, &NoFaults, &entropy);
    let refs = vec!["1.0.0".to_string()];
    let dry = c.prune(&refs, true).unwrap();
    assert_eq!(decision(&dry, "1.1.0"), "would delete");
    assert!(f.h().release("1.1.0").exists(), "a dry run deletes nothing");
    let out = c.prune(&refs, false).unwrap();
    assert_eq!(decision(&out, "1.6.0"), "kept: protected"); // current
    assert_eq!(decision(&out, "1.5.0"), "kept: protected"); // previous
    assert_eq!(decision(&out, "1.0.0"), "kept: protected"); // the grant's reference
    assert_eq!(decision(&out, "1.4.0"), "kept: among the newest 1");
    assert!(decision(&out, "1.7.0").starts_with("skipped: unsealed"));
    assert!(decision(&out, "1.8.0").starts_with("skipped: unsealed"));
    assert!(decision(&out, "1.2.0").starts_with("skipped: in use"));
    for v in ["1.1.0", "1.3.0"] {
        assert_eq!(decision(&out, v), "deleted");
        assert!(!f.h().release(v).exists(), "{v}");
    }
    for v in [
        "1.0.0", "1.2.0", "1.4.0", "1.5.0", "1.6.0", "1.7.0", "1.8.0",
    ] {
        assert!(f.h().release(v).exists(), "{v}");
    }
    drop(inuse);
    // An unconfirmed switch protects its from and to, and prune refuses to run at all.
    f.record("pending", None, 1);
    let snap = c.snapshot().unwrap();
    let set = protected_set(&snap, &[]);
    assert!(set.contains("1.0.0") && set.contains("2.0.0"), "{set:?}");
    assert!(matches!(c.prune(&[], false), Err(Error::Refused(_))));
}

#[test]
fn a_prune_that_dies_after_the_seal_leaves_an_unsealed_directory() {
    let _guard = guard();
    let f = fx("prune-crash");
    for v in ["1.0.0", "1.1.0", "1.2.0"] {
        f.sealed(v);
    }
    f.link("current", "1.2.0");
    fs::write(f.h().runtime_json(), r#"{"keep": 0}"#).unwrap();
    let entropy = Counter::default();
    let crash = CrashAfter(Cell::new(Some(Step::SealRemoved)));
    let out = ctx(&f, &crash, &entropy).prune(&[], false).unwrap();
    let crashed = at_map(&out.details, "/releases")
        .as_object()
        .cloned()
        .unwrap()
        .values()
        .filter(|d| d.as_str().unwrap().contains("simulated crash"))
        .count();
    assert_eq!(crashed, 1);
    // The interrupted one is unsealed now: never pointed at, never pruned.
    let c = ctx(&f, &NoFaults, &entropy);
    let unsealed = c
        .list_releases()
        .unwrap()
        .into_iter()
        .filter(|(_, s)| matches!(s, Sealing::Unsealed(_)))
        .count();
    assert_eq!(unsealed, 1);
}

// ---- status
// ------------------------------------------------------------------------------

#[test]
fn status_reports_without_writing() {
    let _guard = guard();
    let f = fx("status");
    f.two();
    f.sealed("3.0.0");
    f.link("current", "3.0.0");
    f.record("held", Some("gate-timeout"), 1);
    fs::write(f.h().runtime_json(), r#"{"keep": "3"}"#).unwrap();
    let entropy = Counter::default();
    let c = ctx(&f, &NoFaults, &entropy);
    let before = f.raw();
    let v = c.status().unwrap();
    assert_eq!(at(&v, "/reconcile/row"), "inconsistent");
    assert_eq!(at(&v, "/unconfirmed"), true);
    assert_eq!(at(&v, "/current/release"), "3.0.0");
    assert_eq!(at(&v, "/record/state"), "held");
    assert_eq!(at(&v, "/releases").as_array().unwrap().len(), 3);
    assert!(at(&v, "/runtime/warnings/0")
        .as_str()
        .unwrap()
        .contains("keep"));
    assert_eq!(f.raw(), before);
    assert!(!f.h().switch_lock().exists(), "status takes no lock");
    fs::write(f.h().switch_json(), "[]").unwrap();
    let v = c.status().unwrap();
    assert_eq!(at(&v, "/record_status"), "unreadable");
    assert_eq!(at(&v, "/unconfirmed"), true, "unreadable fails closed");
    assert!(at(&v, "/reconcile/detail")
        .as_str()
        .unwrap()
        .contains("switch.json.bad"));
}

/// A `switch.json` that exists but cannot be opened is unreadable (fail closed), never an
/// I/O error: `status` reports it and every writer refuses (exit 1), writing nothing
/// (bh-vukgy5, matching the Python reader).
#[test]
fn a_switch_record_that_cannot_be_opened_is_unreadable_not_an_io_error() {
    let _guard = guard();
    let f = fx("record-dir");
    f.two();
    f.link("current", "2.0.0");
    fs::create_dir(f.h().switch_json()).unwrap();
    let entropy = Counter::default();
    let c = ctx(&f, &NoFaults, &entropy);
    let v = c.status().unwrap();
    assert_eq!(at(&v, "/reconcile/row"), "unreadable");
    assert_eq!(at(&v, "/record_status"), "unreadable");
    assert_eq!(at(&v, "/unconfirmed"), true);
    assert!(matches!(c.reconcile(), Err(Error::Refused(_))));
    assert!(matches!(
        c.switch("1.0.0", &Expect::default()),
        Err(Error::Refused(_))
    ));
    assert!(matches!(
        c.confirm(&Expect::default()),
        Err(Error::Refused(_))
    ));
    assert!(matches!(c.prune(&[], false), Err(Error::Refused(_))));
    assert!(f.h().switch_json().is_dir(), "nothing written over it");
    assert_eq!(f.current(), rel("2.0.0"));
    assert!(!f.h().launcher().exists(), "no launcher bootstrap");
}

// ---- the cross-language reconcile cases (bh-3tjjct)
// ------------------------------------------------------

/// A pointer that exists but cannot be read (here: the home cannot be searched) makes the
/// record unreadable and both pointers absent, never an I/O error (bh-vukgy5).
#[test]
fn a_pointer_that_cannot_be_read_makes_the_record_unreadable() {
    use std::os::unix::fs::PermissionsExt;
    let _guard = guard();
    if rustix::process::geteuid().is_root() {
        return; // permissions are not enforced for root
    }
    let f = fx("pointer-unreadable");
    f.two();
    let entropy = Counter::default();
    let c = ctx(&f, &NoFaults, &entropy);
    fs::set_permissions(&f.home, fs::Permissions::from_mode(0o600)).unwrap();
    let snap = c.snapshot();
    fs::set_permissions(&f.home, fs::Permissions::from_mode(0o755)).unwrap();
    let snap = snap.unwrap();
    assert!(
        matches!(&snap.record, RecordRead::Unreadable(why) if why.contains("a pointer cannot be read")),
        "{snap:?}"
    );
    assert_eq!(
        (snap.current, snap.previous),
        (Pointer::Absent, Pointer::Absent)
    );
}

/// `docs/schemas/host-runtime/reconcile-cases.json` is read by this test and by the
/// Python reader's (`tests/test_host_runtime_reader.py`): both build each case's tree and
/// must classify it to the case's row, so the two languages agree through one checked-in
/// table.
#[test]
fn every_shared_reconcile_case_classifies_as_the_file_says() {
    let _guard = guard();
    let path = Path::new(env!("CARGO_MANIFEST_DIR"))
        .join("../../docs/schemas/host-runtime/reconcile-cases.json");
    let doc: serde_json::Value = serde_json::from_str(&fs::read_to_string(&path).unwrap()).unwrap();
    let cases = at(&doc, "/cases").as_array().unwrap();
    assert!(cases.len() > 40, "{} cases", cases.len());
    let mut rows = std::collections::BTreeSet::new();
    for (i, case) in cases.iter().enumerate() {
        let name = case["name"].as_str().unwrap();
        let f = fx(&format!("case{i}"));
        if let Some(text) = case["switch_text"].as_str() {
            fs::write(f.h().switch_json(), text).unwrap();
        } else if case["switch_dir"].as_bool() == Some(true) {
            fs::create_dir(f.h().switch_json()).unwrap();
        } else if case.get("switch").is_some() {
            fs::write(f.h().switch_json(), case["switch"].to_string()).unwrap();
        }
        for which in ["current", "previous"] {
            let path = f.home.join(which);
            match &case[which] {
                serde_json::Value::Null => {}
                serde_json::Value::String(v) => {
                    symlink(Path::new("releases").join(v), path).unwrap();
                }
                other => {
                    let target = other["other"].as_str().unwrap();
                    if target == "not a symlink" {
                        fs::write(path, "").unwrap();
                    } else {
                        symlink(target, path).unwrap();
                    }
                }
            }
        }
        let entropy = Counter::default();
        let v = ctx(&f, &NoFaults, &entropy).status().unwrap();
        let want = case["row"].as_str().unwrap();
        assert_eq!(at(&v, "/reconcile/row"), want, "{name}");
        assert_eq!(at(&v, "/unconfirmed"), &case["unconfirmed"], "{name}");
        assert_eq!(
            at(&v, "/reconcile/needs_repair"),
            matches!(
                want,
                "set-current" | "set-previous" | "aborted" | "unrecorded-rollback"
            ),
            "{name}"
        );
        rows.insert(want.to_string());
    }
    // Every row of the table is covered.
    assert_eq!(rows.len(), 9, "{rows:?}");
}

// ---- hostile layouts (review bh-fnxq4y, 2026-12-05)
// ----------------------------------------

#[test]
fn prune_refuses_when_a_pointer_is_not_a_releases_link() {
    let _guard = guard();
    let entropy = Counter::default();
    for name in ["current", "previous"] {
        let f = fx(&format!("prune-other-{name}"));
        f.sealed("1.0.0");
        f.sealed("2.0.0");
        f.link("current", "2.0.0");
        // An absolute link to a real release: it resolves, but is not `releases/<v>`.
        let path = f.home.join(name);
        let _ = fs::remove_file(&path);
        symlink(f.h().release("1.0.0"), &path).unwrap();
        fs::write(f.h().runtime_json(), r#"{"keep": 0}"#).unwrap();
        let c = ctx(&f, &NoFaults, &entropy);
        for dry_run in [true, false] {
            let err = c.prune(&[], dry_run);
            assert!(
                matches!(&err, Err(Error::Refused(m)) if m.contains(name)),
                "{name}: {err:?}"
            );
        }
        assert!(f.h().release("1.0.0").exists() && f.h().release("2.0.0").exists());
    }
}

#[test]
fn planted_symlinks_at_temporaries_never_carry_a_write_outside_the_home() {
    let _guard = guard();
    let f = fx("planted");
    f.sealed("1.0.0");
    f.release("2.0.0", Some((true, false)));
    f.link("current", "1.0.0");
    let outside = f.root.join("outside");
    fs::create_dir_all(&outside).unwrap();
    let bait = |name: &str| {
        let target = outside.join(name);
        fs::write(&target, "untouched").unwrap();
        target
    };
    fs::create_dir_all(f.h().launcher_dir()).unwrap();
    fs::write(f.h().launcher(), "old launcher").unwrap();
    let planted = [
        (f.home.join("switch.json.new"), bait("record")),
        (
            f.h()
                .launcher_dir()
                .join(format!("{}.new", crate::LAUNCHER_NAME)),
            bait("launcher"),
        ),
        (f.h().launcher_dir().join("promoted.new"), bait("marker")),
        (
            f.h()
                .launcher_dir()
                .join(format!("{}.previous.new", crate::LAUNCHER_NAME)),
            bait("previous"),
        ),
    ];
    for (tmp, target) in &planted {
        symlink(target, tmp).unwrap();
    }
    let entropy = Counter::default();
    let c = ctx(&f, &NoFaults, &entropy);
    c.switch("2.0.0", &Expect::default()).unwrap();
    c.confirm(&Expect::default()).unwrap();
    for (_, target) in &planted {
        assert_eq!(
            fs::read_to_string(target).unwrap(),
            "untouched",
            "{}",
            target.display()
        );
    }
    assert_eq!(f.rec().state, State::Confirmed);
    assert_eq!(fs::read_to_string(f.h().launcher()).unwrap(), "bh 2.0.0");
    assert_eq!(
        fs::read_to_string(f.h().launcher_previous()).unwrap(),
        "old launcher"
    );
    assert_eq!(fs::read_to_string(f.h().promoted()).unwrap(), f.rec().nonce);
}

#[test]
fn a_symlinked_launcher_directory_or_release_is_not_trusted() {
    let _guard = guard();
    let entropy = Counter::default();
    // launcher/ as a symlink: the bootstrap refuses rather than write through it.
    let f = fx("launcher-link");
    f.two();
    let elsewhere = f.root.join("elsewhere");
    fs::create_dir_all(&elsewhere).unwrap();
    symlink(&elsewhere, f.h().launcher_dir()).unwrap();
    let err = ctx(&f, &NoFaults, &entropy).switch("2.0.0", &Expect::default());
    assert!(
        matches!(&err, Err(Error::Refused(m)) if m.contains("not a real directory")),
        "{err:?}"
    );
    assert_eq!(fs::read_dir(&elsewhere).unwrap().count(), 0);
    assert_eq!(f.raw(), None);
    // releases/<v> as a symlink to a sealed tree: unsealed, never pointed at.
    let f = fx("release-link");
    f.sealed("1.0.0");
    f.link("current", "1.0.0");
    let real = f.root.join("real-2.0.0");
    fs::create_dir_all(real.join("bin")).unwrap();
    fs::write(real.join(".bh-release"), seal_json("2.0.0", false, false)).unwrap();
    symlink(&real, f.h().release("2.0.0")).unwrap();
    let c = ctx(&f, &NoFaults, &entropy);
    assert!(matches!(c.sealing("2.0.0"), Sealing::Unsealed(_)));
    assert!(matches!(
        c.switch("2.0.0", &Expect::default()),
        Err(Error::Refused(_))
    ));
    assert_eq!(f.current(), rel("1.0.0"));
}

#[test]
fn a_launcher_is_in_place_at_every_step_of_a_promotion() {
    let _guard = guard();
    let f = fx("promote-window");
    f.sealed("1.0.0");
    f.release("2.0.0", Some((true, false)));
    f.link("current", "2.0.0");
    fs::create_dir_all(f.h().launcher_dir()).unwrap();
    fs::write(f.h().launcher(), "old launcher").unwrap();
    f.record("pending", None, 1);
    let entropy = Counter::default();
    let crash = CrashAfter(Cell::new(Some(Step::PreviousLinked)));
    assert!(ctx(&f, &crash, &entropy)
        .confirm(&Expect::default())
        .is_err());
    // Died between the link and the rename: the old launcher is still installed, and
    // `.previous` is the same file.
    assert_eq!(
        fs::read_to_string(f.h().launcher()).unwrap(),
        "old launcher"
    );
    assert_eq!(
        fs::read_to_string(f.h().launcher_previous()).unwrap(),
        "old launcher"
    );
    ctx(&f, &NoFaults, &entropy).reconcile().unwrap();
    assert_eq!(fs::read_to_string(f.h().launcher()).unwrap(), "bh 2.0.0");
    assert_eq!(
        fs::read_to_string(f.h().launcher_previous()).unwrap(),
        "old launcher"
    );
    assert_eq!(fs::read_to_string(f.h().promoted()).unwrap(), NONCE);
}
