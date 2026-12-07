//! `bh-host-launch <subcommand>` end to end: the built binary, invoked under the
//! launcher's name, on a scratch `BH_HOME` (never the real one) with a cleared
//! environment. Release directories are fakes whose `bin/bh` is a shell script standing
//! in for `bh config validate`. Unix only.
#![cfg(unix)]
#![allow(clippy::unwrap_used, clippy::expect_used, clippy::panic)]

mod support;

use std::fs;
use std::os::unix::fs::symlink;
use std::path::{Path, PathBuf};
use std::process::{Command, Output, Stdio};

use serde_json::Value;
use support::{spawning, stderr, stdout, write_script};

/// `value` at a JSON pointer, `Null` when absent (indexing is denied, even in tests).
fn at<'a>(value: &'a Value, pointer: &str) -> &'a Value {
    value.pointer(pointer).unwrap_or(&Value::Null)
}

struct Host {
    root: PathBuf,
    home: PathBuf,
    launcher: PathBuf,
}

impl Drop for Host {
    fn drop(&mut self) {
        if !std::thread::panicking() {
            let _ = fs::remove_dir_all(&self.root);
        }
    }
}

const SEAL: &str = r#"{"format": 1, "version": "VERSION", "wire_release": "2.39.0", "measured_digest": "1111111111111111111111111111111111111111111111111111111111111111", "artifact_sha256": "2222222222222222222222222222222222222222222222222222222222222222", "target": "x86_64-unknown-linux-gnu", "artifact_verified": false, "extras": [], "catalog_row": null, "sealed_at": "2026-12-04T19:30:00Z"}"#;

impl Host {
    fn new(name: &str) -> Self {
        let root = Path::new(env!("CARGO_TARGET_TMPDIR"))
            .join(format!("runtime-{name}-{}", std::process::id()));
        let _ = fs::remove_dir_all(&root);
        let home = root.join("home");
        fs::create_dir_all(&home).unwrap();
        let launcher = root.join(beadhive::LAUNCHER_NAME);
        symlink(env!("CARGO_BIN_EXE_bh"), &launcher).unwrap();
        Self {
            root,
            home,
            launcher,
        }
    }

    /// A sealed release whose `bh config validate` exits `validate`.
    fn release(&self, v: &str, validate: i32) {
        let dir = self.home.join("releases").join(v);
        fs::create_dir_all(dir.join("bin")).unwrap();
        write_script(
            &dir.join("bin").join("bh"),
            &format!(
                "#!/bin/sh\necho \"validate {v}: $*\"\n[ \"$1 $2\" = 'config validate' ] || exit 9\nexit {validate}\n"
            ),
        );
        fs::write(dir.join(".inuse"), "").unwrap();
        fs::write(dir.join(".bh-release"), SEAL.replace("VERSION", v)).unwrap();
    }

    fn run_as(&self, program: &Path, args: &[&str]) -> Output {
        let mut cmd = Command::new(program);
        cmd.args(args)
            .env_clear()
            .env("PATH", "/usr/bin:/bin")
            .env("HOME", &self.root)
            .env("BH_HOME", &self.home)
            .stdin(Stdio::null());
        spawning(|| cmd.output()).unwrap()
    }

    fn run(&self, args: &[&str]) -> Output {
        self.run_as(&self.launcher, args)
    }

    /// Runs with `--json` and parses stdout.
    fn json(&self, args: &[&str], code: i32) -> Value {
        let mut all = args.to_vec();
        all.push("--json");
        let out = self.run(&all);
        assert_eq!(out.status.code(), Some(code), "{args:?}: {}", stderr(&out));
        serde_json::from_str(&stdout(&out))
            .unwrap_or_else(|e| panic!("{args:?}: stdout is not JSON ({e}): {}", stdout(&out)))
    }

    fn link(&self, name: &str) -> Option<String> {
        fs::read_link(self.home.join(name))
            .ok()
            .map(|p| p.display().to_string())
    }
}

#[test]
fn usage_and_the_launcher_name() {
    let host = Host::new("usage");
    // No subcommand is the start mode; with no `current` there is nothing to run.
    let out = host.run(&[]);
    assert_eq!(out.status.code(), Some(69), "{}", stderr(&out));
    assert!(stderr(&out).contains("nothing to run"), "{}", stderr(&out));
    for bad in [
        &["bogus"][..],
        &["switch"],
        &["status", "--nonce", "x"],
        &["prune", "--frob"],
    ] {
        assert_eq!(host.run(bad).status.code(), Some(2), "{bad:?}");
    }
    let out = host.run(&["help"]);
    assert_eq!(out.status.code(), Some(0));
    assert!(stdout(&out).contains("reconcile"));
    // `bh-host-launch.previous` is the launcher too (launcher-restore puts it back).
    let previous = host
        .root
        .join(format!("{}.previous", beadhive::LAUNCHER_NAME));
    symlink(env!("CARGO_BIN_EXE_bh"), &previous).unwrap();
    let out = host.run_as(&previous, &["status", "--json"]);
    assert_eq!(out.status.code(), Some(0), "{}", stderr(&out));
    assert!(beadhive::is_launcher(previous.as_os_str()));
    assert!(!beadhive::is_launcher("bh".as_ref()));
}

#[test]
fn a_manual_switch_end_to_end() {
    let host = Host::new("flow");
    host.release("1.0.0", 0);
    host.release("2.0.0", 0);
    let status = host.json(&["status"], 0);
    assert_eq!(at(&status, "/record_status"), "absent");
    assert_eq!(at(&status, "/frame"), false);

    // First pointer: current only, no record, the target's binary as the launcher.
    let out = host.json(&["switch", "1.0.0"], 0);
    assert_eq!(at(&out, "/action"), "first-pointer");
    assert_eq!(host.link("current").as_deref(), Some("releases/1.0.0"));
    assert!(!host.home.join("switch.json").exists());
    let launcher = host.home.join("launcher").join(beadhive::LAUNCHER_NAME);
    assert_eq!(
        fs::read(&launcher).unwrap(),
        fs::read(host.home.join("releases/1.0.0/bin/bh")).unwrap()
    );

    // A switch: pending, current on 2.0.0.
    let out = host.json(&["switch", "2.0.0"], 0);
    assert_eq!(at(&out, "/action"), "switched");
    let nonce = at(&out, "/record/nonce").as_str().unwrap().to_string();
    assert_eq!(nonce.len(), 32);
    let status = host.json(&["status"], 0);
    assert_eq!(at(&status, "/record/state"), "pending");
    assert_eq!(at(&status, "/reconcile/row"), "in-progress");
    assert_eq!(at(&status, "/unconfirmed"), true);

    // A stale compare-and-set key writes nothing.
    let out = host.json(&["confirm", "--nonce", &"f".repeat(32)], 3);
    assert_eq!(at(&out, "/error"), "conflict");
    let out = host.json(&["hold", "--state", "held"], 3);
    assert_eq!(at(&out, "/ok"), false);

    // Rollback: from's check passes (its output goes to stderr, not the JSON on stdout).
    let out = host.run(&[
        "rollback", "--json", "--nonce", &nonce, "--state", "pending",
    ]);
    assert_eq!(out.status.code(), Some(0), "{}", stderr(&out));
    assert!(
        stderr(&out).contains("validate 1.0.0: config validate"),
        "{}",
        stderr(&out)
    );
    let parsed: Value = serde_json::from_str(&stdout(&out)).unwrap();
    assert_eq!(at(&parsed, "/action"), "rolled-back");
    assert_eq!(host.link("current").as_deref(), Some("releases/1.0.0"));
    let status = host.json(&["status"], 0);
    assert_eq!(at(&status, "/record/reason"), "operator-rollback");
    // Nothing to roll back now.
    host.json(&["rollback"], 1);

    // Switch again, hold, then confirm by hand.
    host.json(&["switch", "2.0.0"], 0);
    let out = host.json(&["hold"], 0);
    assert_eq!(at(&out, "/action"), "held");
    let status = host.json(&["status"], 0);
    assert_eq!(at(&status, "/record/reason"), "gate-timeout");
    let out = host.json(&["confirm"], 0);
    assert_eq!(at(&out, "/action"), "confirmed");
    assert_eq!(host.link("previous").as_deref(), Some("releases/1.0.0"));
    // A sub-epic A seal is unverified: no promotion, the bootstrap launcher stays.
    assert_eq!(at(&out, "/promoted"), false);
    assert!(!host.home.join("launcher/promoted").exists());

    // Reconcile has nothing to do; prune keeps current and previous.
    let out = host.json(&["reconcile"], 0);
    assert_eq!(at(&out, "/row"), "settled");
    host.release("0.9.0", 0);
    fs::write(host.home.join("runtime.json"), r#"{"keep": 0}"#).unwrap();
    let out = host.json(&["prune", "--dry-run"], 0);
    assert_eq!(at(&out, "/releases/0.9.0"), "would delete");
    assert_eq!(at(&out, "/releases/1.0.0"), "kept: protected");
    assert_eq!(at(&out, "/releases/2.0.0"), "kept: protected");
    let out = host.json(&["prune"], 0);
    assert_eq!(*at(&out, "/deleted"), serde_json::json!(["0.9.0"]));
    assert!(!host.home.join("releases/0.9.0").exists());

    // The human status names the state.
    let out = host.run(&["status"]);
    assert!(
        stdout(&out).contains("confirmed 1.0.0 -> 2.0.0"),
        "{}",
        stdout(&out)
    );
}

#[test]
fn a_pre_contract_from_that_exits_1_does_not_block_the_rollback() {
    // 0.44.4 predates the exit-code contract (CONTRACT_SINCE 0.45.0).
    let host = Host::new("precontract");
    host.release("0.44.4", 1);
    host.release("0.45.0", 0);
    host.json(&["switch", "0.44.4"], 0);
    host.json(&["switch", "0.45.0"], 0);
    let out = host.json(
        &[
            "rollback",
            "--reason",
            "crash-loop",
            "--check-timeout",
            "30",
        ],
        0,
    );
    let notes = at(&out, "/notes").to_string();
    assert!(notes.contains("warning"), "{notes}");
    assert_eq!(host.link("current").as_deref(), Some("releases/0.44.4"));
}

#[test]
fn a_contract_era_from_that_exits_1_leaves_the_switch_held_rollback_refused() {
    let host = Host::new("contract");
    host.release("0.45.0", 1);
    host.release("0.45.1", 0);
    host.json(&["switch", "0.45.0"], 0);
    host.json(&["switch", "0.45.1"], 0);
    let out = host.json(&["rollback", "--check-timeout", "30"], 4);
    assert_eq!(at(&out, "/error"), "rollback-refused");
    assert_eq!(host.link("current").as_deref(), Some("releases/0.45.1"));
    let status = host.json(&["status"], 0);
    assert_eq!(at(&status, "/record/state"), "held");
    assert_eq!(at(&status, "/record/reason"), "rollback-refused");
}

#[test]
fn a_frame_host_refuses_switch_and_rollback() {
    let host = Host::new("frame");
    host.release("1.0.0", 0);
    host.release("2.0.0", 0);
    fs::write(
        host.home.join("config.yaml"),
        "host:\n  frame_id: frame-test\n",
    )
    .unwrap();
    let out = host.json(&["switch", "2.0.0"], 5);
    assert_eq!(at(&out, "/error"), "frame");
    assert!(at(&out, "/message").as_str().unwrap().contains("rollout"));
    host.json(&["rollback"], 5);
    host.json(&["prune"], 5);
    let status = host.json(&["status"], 0);
    assert_eq!(at(&status, "/frame"), true);
    assert!(!host.home.join("current").exists());
    assert!(
        !host.home.join("launcher").exists(),
        "no bootstrap on a frame"
    );
    // BH_CONFIG names another HOST config: no frame_id there, so not a frame.
    fs::write(host.root.join("other.yaml"), "otel: {}\n").unwrap();
    let mut cmd = Command::new(&host.launcher);
    cmd.args(["status", "--json"])
        .env_clear()
        .env("PATH", "/usr/bin:/bin")
        .env("HOME", &host.root)
        .env("BH_HOME", &host.home)
        .env("BH_CONFIG", host.root.join("other.yaml"));
    let out = spawning(|| cmd.output()).unwrap();
    let status: Value = serde_json::from_str(&stdout(&out)).unwrap();
    assert_eq!(at(&status, "/frame"), false);
}

#[test]
fn an_unreadable_record_fails_closed_with_its_recovery() {
    let host = Host::new("unreadable");
    host.release("1.0.0", 0);
    host.release("2.0.0", 0);
    host.json(&["switch", "1.0.0"], 0);
    fs::write(host.home.join("switch.json"), "{\"format\": 9}").unwrap();
    for args in [
        &["switch", "2.0.0"][..],
        &["confirm"],
        &["reconcile"],
        &["prune"],
    ] {
        let out = host.run(args);
        assert_eq!(out.status.code(), Some(1), "{args:?}");
        assert!(stderr(&out).contains("switch.json.bad"), "{}", stderr(&out));
    }
    let status = host.json(&["status"], 0);
    assert_eq!(at(&status, "/record_status"), "unreadable");
    assert_eq!(at(&status, "/unconfirmed"), true);
    assert_eq!(
        fs::read_to_string(host.home.join("switch.json")).unwrap(),
        "{\"format\": 9}"
    );
}

impl Host {
    /// Gives release `v` a `bin/bh-host-daemon` script with this body (scratch only:
    /// the launcher never runs anything outside this `BH_HOME`).
    fn daemon(&self, v: &str, body: &str) {
        let path = self
            .home
            .join("releases")
            .join(v)
            .join("bin")
            .join("bh-host-daemon");
        write_script(&path, &format!("#!/bin/sh\n{body}\n"));
    }

    fn record(&self) -> Value {
        serde_json::from_str(&fs::read_to_string(self.home.join("switch.json")).unwrap()).unwrap()
    }
}

#[test]
fn the_start_mode_counts_crashes_rolls_back_and_runs_from() {
    let host = Host::new("start");
    host.release("1.0.0", 0);
    host.release("2.0.0", 0);
    host.daemon(
        "1.0.0",
        "echo \"daemon 1.0.0 $* attempt=${BH_HOST_LAUNCH_ATTEMPT-none}\"\nexit 0",
    );
    host.daemon(
        "2.0.0",
        "echo \"daemon 2.0.0 crashing attempt=$BH_HOST_LAUNCH_ATTEMPT nonce=$BH_HOST_LAUNCH_NONCE\"\nexit 3",
    );
    host.json(&["switch", "1.0.0"], 0);
    host.json(&["switch", "2.0.0"], 0);
    fs::write(host.home.join("runtime.json"), r#"{"max_failures": 2}"#).unwrap();

    // Attempt 1: to's daemon runs as the launcher's child; its exit is the launcher's,
    // and it is counted.
    let out = host.run(&["--", "--flag"]);
    assert_eq!(out.status.code(), Some(3), "{}", stderr(&out));
    let rec = host.record();
    // The child is told its attempt and switch, for its ready report.
    let told = format!(
        "daemon 2.0.0 crashing attempt=1 nonce={}",
        at(&rec, "/nonce").as_str().unwrap()
    );
    assert!(stdout(&out).contains(&told), "{}", stdout(&out));
    assert_eq!(at(&rec, "/attempt/n"), 1);
    assert_eq!(at(&rec, "/failures"), 1);
    assert_eq!(at(&rec, "/state"), "pending");

    // Attempt 2 reaches max_failures: from's `bh config validate` runs, the switch is
    // rolled back as a crash loop, and the launcher execs from's daemon with the args.
    let out = host.run(&["--", "--flag"]);
    assert_eq!(out.status.code(), Some(0), "{}", stderr(&out));
    assert!(
        stderr(&out).contains("validate 1.0.0: config validate"),
        "{}",
        stderr(&out)
    );
    assert!(
        stdout(&out).contains("daemon 1.0.0 --flag attempt=none"),
        "{}",
        stdout(&out)
    );
    let rec = host.record();
    assert_eq!(at(&rec, "/state"), "rolled-back");
    assert_eq!(at(&rec, "/reason"), "crash-loop");
    assert_eq!(at(&rec, "/failures"), 2);
    assert_eq!(host.link("current").as_deref(), Some("releases/1.0.0"));

    // From now on (not unconfirmed), every start execs current.
    let out = host.run(&[]);
    assert_eq!(out.status.code(), Some(0), "{}", stderr(&out));
    assert!(stdout(&out).contains("daemon 1.0.0"), "{}", stdout(&out));
}

#[test]
fn the_ready_report_end_to_end() {
    let host = Host::new("ready");
    host.release("1.0.0", 0);
    host.release("2.0.0", 0);
    host.json(&["switch", "1.0.0"], 0);
    let out = host.json(&["switch", "2.0.0"], 0);
    let nonce = at(&out, "/record/nonce").as_str().unwrap().to_string();
    // A manual switch opens no attempt: there is nothing to report on.
    host.json(&["ready", "ready", "--nonce", &nonce, "--attempt", "0"], 1);
    // The launcher opens attempt 1 (stood in for here by editing the record).
    let path = host.home.join("switch.json");
    let mut rec: Value = serde_json::from_str(&fs::read_to_string(&path).unwrap()).unwrap();
    *rec.pointer_mut("/attempt/n").unwrap() = Value::from(1);
    fs::write(&path, rec.to_string()).unwrap();
    for bad in [
        &["ready", "ready", "--nonce", nonce.as_str()][..],
        &["ready", "--nonce", nonce.as_str(), "--attempt", "1"],
        &[
            "ready",
            "ready",
            "--nonce",
            nonce.as_str(),
            "--attempt",
            "x",
        ],
        &["ready", "ready", "--attempt", "1", "--state", "pending"],
    ] {
        assert_eq!(host.run(bad).status.code(), Some(2), "{bad:?}");
    }
    let stale = "f".repeat(32);
    let out = host.json(&["ready", "ready", "--nonce", &stale, "--attempt", "1"], 3);
    assert_eq!(at(&out, "/error"), "conflict");
    host.json(&["ready", "ready", "--nonce", &nonce, "--attempt", "2"], 3);
    host.json(&["ready", "up", "--nonce", &nonce, "--attempt", "1"], 1);
    let out = host.json(
        &[
            "ready",
            "load-inconclusive",
            "--nonce",
            &nonce,
            "--attempt",
            "1",
        ],
        0,
    );
    assert_eq!(at(&out, "/action"), "ready");
    let out = host.json(&["ready", "ready", "--nonce", &nonce, "--attempt", "1"], 0);
    assert_eq!(at(&out, "/action"), "ready");
    let status = host.json(&["status"], 0);
    assert_eq!(at(&status, "/record/attempt/ready"), "ready");
    assert_eq!(at(&status, "/record/state"), "pending");
    // Once confirmed, a late report is stale.
    host.json(&["confirm"], 0);
    host.json(&["ready", "ready", "--nonce", &nonce, "--attempt", "1"], 3);
}

#[test]
fn outside_a_switch_each_exec_is_on_the_start_history_and_status_reports_a_crash_loop() {
    let host = Host::new("burst");
    host.release("1.0.0", 0);
    host.daemon("1.0.0", "echo \"daemon 1.0.0\"\nexit 3");
    // The first pointer: no record, so every start is rule 1, an exec.
    host.json(&["switch", "1.0.0"], 0);
    let runtime = host.home.join("runtime.json");
    fs::write(&runtime, r#"{"launcher": {"burst_threshold": 5}}"#).unwrap();
    let history = host.home.join("start-history.json");
    for n in 0..3_u64 {
        let out = host.run(&[]);
        // The exec'd daemon's exit is the process's: the launcher is gone.
        assert_eq!(out.status.code(), Some(3), "{}", stderr(&out));
        assert!(stdout(&out).contains("daemon 1.0.0"), "{}", stdout(&out));
        let h: Value = serde_json::from_str(&fs::read_to_string(&history).unwrap()).unwrap();
        assert_eq!(at(&h, "/format"), 1);
        assert_eq!(at(&h, "/release"), "1.0.0");
        assert_eq!(at(&h, "/nonce"), &Value::Null);
        assert_eq!(at(&h, "/quick_exits"), n, "start {n}");
        assert_eq!(at(&h, "/backoff_until_unix"), &Value::Null);
    }
    assert!(!host.home.join("start-history.json.new").exists());
    // Two quick exits, below the threshold of 5: not a crash loop yet.
    let status = host.json(&["status"], 0);
    assert_eq!(at(&status, "/crash_loop/history"), "ok");
    assert_eq!(at(&status, "/crash_loop/quick_exits"), 2);
    assert_eq!(at(&status, "/crash_loop/crash_looping"), false);
    // With a threshold of 2 the same history is one; status only reads it.
    fs::write(&runtime, r#"{"launcher": {"burst_threshold": 2}}"#).unwrap();
    let before = fs::read(&history).unwrap();
    let status = host.json(&["status"], 0);
    assert_eq!(at(&status, "/crash_loop/crash_looping"), true);
    assert_eq!(at(&status, "/runtime/launcher/burst_threshold"), 2);
    let text = host.run(&["status"]);
    assert!(stdout(&text).contains("CRASH-LOOPING"), "{}", stdout(&text));
    assert_eq!(fs::read(&history).unwrap(), before);
}
