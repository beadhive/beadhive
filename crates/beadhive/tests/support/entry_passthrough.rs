//! `bh bd show|comments|list|search` on a planted HQ host, held to the payload
//! (bh-29ib4p). Python writes the schema-2 entry and serves from it; the native
//! passthrough runs in a child of this test binary, so the banner and `bd` write to real
//! descriptors, with the entry reader's clock and payload fixed. The planted `bd` records
//! its arguments, directory and environment NAMES, never a value.
//!
//! Nothing here sleeps: every step waits on a pipe or a process's end.

// As the including test file: a planted world's missing key or index is a failure.
#![allow(clippy::indexing_slicing)]

use std::fmt::Write as _;
use std::io::{BufRead, BufReader, Read};
use std::os::unix::process::ExitStatusExt;
use std::process::{Child, ExitStatus};

use beadhive::native::run_for_conformance;
use rustix::process::{kill_process, test_kill_process, Pid, Signal};
use sha2::{Digest, Sha256};

use super::*;

/// The child's job file; its one variable the planted environment does not have.
const JOB: &str = "TEST_PASSTHROUGH_JOB";

/// The child's line before it runs, so the parent can close a stream or signal it.
const READY: &str = "@@ready\n";

const OFF_LIST: &str = "a bd verb off the read allow-list (a write, or not yet native)";

/// The child's exit status for a delegation (no `bd` here exits with it).
const DELEGATED: i32 = 200;

/// The planted `bd`: a record, then an answer picked by the bead id or query.
const RECORDING_BD: &str = r#"#!/bin/sh
{
    printf 'argv'; for a in "$@"; do printf ' [%s]' "$a"; done; echo
    echo "cwd $(pwd)"
    awk 'BEGIN { for (name in ENVIRON) print "env " name }' | LC_ALL=C sort
} >> '@COUNT@'
case " $* " in
*" wd-missing "*) echo "Error: no issue found matching wd-missing" >&2; exit 1 ;;
*" wd-down "*) echo "Error: failed to connect to the server" >&2; exit 1 ;;
*" wd-bytes "*) printf '\377\376 raw\n' ;;
*" wd-killed "*) echo partial; kill -9 $$ ;;
*" wd-block "*) echo "$$"; read -r line ;;
*) echo "out $1 $2"; echo "note $1" >&2 ;;
esac
"#;

/// The host layer's part of a factory-shaped config: sections the strict subset refuses.
const HOST_EXTRA: &str = "worktrees:\n  max_live: 50\n";

/// The switch: a fleet-only key.
const SWITCH: &str = "passthrough:\n  bd_enabled: true\n";

/// [`FLEET`] with the passthrough on.
fn fleet() -> String {
    format!("{FLEET}{SWITCH}")
}

/// [`FLEET`] with a `hive.sync` section and `extra` under it.
fn fleet_with(extra: &str) -> String {
    format!(
        "{}hive:\n  sync:\n    single_pusher: true\n{extra}",
        fleet()
    )
}

const LOOKUPS: [&[&str]; 8] = [
    &["bd", "show", "wd-1"],
    &["bd", "show", "wd-1", "--json"],
    &["bd", "comments", "wd-1"],
    &["bd", "comments", "wd-1", "--json"],
    &["bd", "list"],
    &["bd", "list", "--json", "-n", "5"],
    &["bd", "search", "planted"],
    &["bd", "search", "planted", "--json"],
];

fn world(name: &str, host_extra: &str) -> World {
    World::with_bd(&format!("pt-{name}"), host_extra, RECORDING_BD)
}

/// What one run of `bd` recorded.
#[derive(Debug, PartialEq, Eq)]
struct Run {
    argv: String,
    cwd: String,
    env: Vec<String>,
}

/// The `bd` runs recorded since the last call, taken out of the log.
fn bd_log(world: &World) -> Vec<Run> {
    let path = world.root.join(BD_RUNS);
    let text = fs::read_to_string(&path).unwrap_or_default();
    let _ = fs::remove_file(&path);
    let mut runs: Vec<Run> = Vec::new();
    for line in text.lines() {
        if line.starts_with("argv") {
            runs.push(Run {
                argv: line.into(),
                cwd: String::new(),
                env: Vec::new(),
            });
        } else if let Some(cwd) = line.strip_prefix("cwd ") {
            runs.last_mut().unwrap().cwd = cwd.into();
        } else if let Some(name) = line.strip_prefix("env ") {
            if name != JOB {
                runs.last_mut().unwrap().env.push(name.into());
            }
        }
    }
    runs
}

/// Python writes the entry and serves each of `cases` from it: the report, the served
/// answers, and each served run's `bd` records.
fn python(
    root: &Path,
    world: &World,
    fleet: &str,
    cases: &[&'static [&'static str]],
) -> (Value, Vec<Value>, Vec<Vec<Run>>) {
    let asked: Vec<Case> = cases.iter().map(|argv| case(argv)).collect();
    let ask = Ask {
        writes: Writes::Once,
        ..Ask::default()
    };
    let report = oracle_asking(root, world, fleet, &asked, &[], &ask);
    let counts = at(at(&report, "bd_runs"), "served").as_array().unwrap();
    let writer = at(at(&report, "bd_runs"), "writer").as_array().unwrap();
    let mut log = bd_log(world).into_iter();
    let mut runs = Vec::new();
    for (index, count) in counts.iter().enumerate() {
        if index == 0 {
            // The writing run of the first case comes first.
            let lines = writer.first().and_then(Value::as_u64).unwrap();
            if lines > 0 {
                log.next();
            }
        }
        let per_run = usize::from(count.as_u64().unwrap() > 0);
        runs.push(log.by_ref().take(per_run).collect());
    }
    let served = at(&report, "served").as_array().unwrap().clone();
    (report, served, runs)
}

/// A native run in a planted child, held at [`READY`].
struct Native {
    child: Child,
    stdout: BufReader<std::process::ChildStdout>,
    reason: PathBuf,
}

/// What a finished process left.
#[derive(Debug)]
struct Left {
    stdout: String,
    stdout_bytes: Vec<u8>,
    stderr: String,
    status: ExitStatus,
    /// Why the child delegated.
    delegated: Option<String>,
}

fn native_start(
    world: &World,
    report: &Value,
    argv: &[&str],
    env: &[(String, String)],
    now: f64,
) -> Native {
    let (package, purelib) = payload(report);
    let job = world.root.join("passthrough-job.json");
    let reason = world.root.join("passthrough-reason");
    let _ = fs::remove_file(&reason);
    let spec = json!({
        "argv": argv,
        "package": package,
        "purelib": purelib,
        "now": now,
        "reason": reason,
    });
    fs::write(&job, serde_json::to_vec(&spec).unwrap()).unwrap();
    let mut child = Command::new(std::env::current_exe().unwrap())
        .args([
            "--exact",
            "passthrough::passthrough_child",
            "--test-threads=1",
        ])
        .env_clear()
        .envs(env.iter().cloned())
        .env(JOB, &job)
        .current_dir(world.root.join("cwd"))
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn()
        .unwrap();
    let mut stdout = BufReader::new(child.stdout.take().unwrap());
    let mut line = String::new();
    while line != READY {
        line.clear();
        assert!(stdout.read_line(&mut line).unwrap() > 0, "no ready line");
    }
    Native {
        child,
        stdout,
        reason,
    }
}

impl Native {
    fn go(&mut self) {
        self.child
            .stdin
            .as_mut()
            .unwrap()
            .write_all(b"go\n")
            .unwrap();
    }

    /// Closes stdout's reader, then lets the child run.
    fn go_with_stdout_closed(mut self) -> Left {
        drop(self.stdout);
        self.child.stdin.take().unwrap().write_all(b"go\n").unwrap();
        let mut stderr = String::new();
        self.child
            .stderr
            .take()
            .unwrap()
            .read_to_string(&mut stderr)
            .unwrap();
        Left {
            stdout: String::new(),
            stdout_bytes: Vec::new(),
            stderr,
            status: self.child.wait().unwrap(),
            delegated: fs::read_to_string(&self.reason).ok(),
        }
    }

    fn finish(mut self) -> Left {
        drop(self.child.stdin.take());
        let (mut out, mut err) = (Vec::new(), Vec::new());
        self.stdout.read_to_end(&mut out).unwrap();
        if let Some(mut stderr) = self.child.stderr.take() {
            stderr.read_to_end(&mut err).unwrap();
        }
        let status = self.child.wait().unwrap();
        Left {
            stdout: String::from_utf8_lossy(&out).into_owned(),
            stdout_bytes: out,
            stderr: String::from_utf8_lossy(&err).into_owned(),
            status,
            delegated: fs::read_to_string(&self.reason).ok(),
        }
    }
}

fn native_run(world: &World, report: &Value, argv: &[&str]) -> Left {
    native_run_in(world, report, argv, &world.env(), NOW)
}

fn native_run_in(
    world: &World,
    report: &Value,
    argv: &[&str],
    env: &[(String, String)],
    now: f64,
) -> Left {
    let mut run = native_start(world, report, argv, env, now);
    run.go();
    run.finish()
}

/// The child half: a no-op unless [`JOB`] names a job.
#[test]
fn passthrough_child() {
    let Some(job) = std::env::var_os(JOB) else {
        return;
    };
    let spec: Value = serde_json::from_slice(&fs::read(job).unwrap()).unwrap();
    let dir = |key: &str| PathBuf::from(at(&spec, key).as_str().unwrap());
    let argv: Vec<OsString> = strings(at(&spec, "argv"))
        .into_iter()
        .map(OsString::from)
        .collect();
    let now = at(&spec, "now").as_f64().unwrap();
    let mut stdout = std::io::stdout();
    stdout.write_all(format!("\n{READY}").as_bytes()).unwrap();
    stdout.flush().unwrap();
    // One byte at a time, so bd inherits whatever follows.
    let mut byte = [0u8; 1];
    while rustix::io::read(std::os::fd::AsFd::as_fd(&std::io::stdin()), &mut byte).unwrap() == 1
        && byte != *b"\n"
    {}
    let (package, purelib) = (dir("package"), dir("purelib"));
    let code = run_for_conformance(&argv, now, &package, &purelib);
    let code = code.map_or_else(
        || {
            // A delegation has no effect, so asking again for its reason repeats none.
            let vars = std::env::vars_os()
                .filter(|(name, _)| name != JOB)
                .collect();
            let cwd = std::env::current_dir().unwrap();
            let reason = decide_for_conformance(&argv, vars, &cwd, now, &package, &purelib)
                .err()
                .unwrap_or("delegated after the decision");
            fs::write(dir("reason"), reason).unwrap();
            DELEGATED
        },
        i32::from,
    );
    std::process::exit(code);
}

fn assert_delegated(left: &Left, reason: &str, what: &str) {
    assert_eq!(
        (left.delegated.as_deref(), left.status.code()),
        (Some(reason), Some(DELEGATED)),
        "{what}: {left:?}"
    );
    assert_eq!(
        (left.stdout.as_str(), left.stderr.as_str()),
        ("", ""),
        "{what}: a delegation wrote"
    );
}

fn hex(bytes: &[u8]) -> String {
    bytes.iter().fold(String::new(), |mut text, byte| {
        write!(text, "{byte:02x}").unwrap();
        text
    })
}

fn assert_as_python(left: &Left, python: &Value, what: &str) {
    assert_eq!(left.delegated, None, "{what}: {left:?}");
    // Bytes, not lossy text: the oracle sends `stdout_hex` for output that is not UTF-8.
    let expected = python
        .get("stdout_hex")
        .and_then(Value::as_str)
        .map_or_else(
            || hex(at(python, "stdout").as_str().unwrap().as_bytes()),
            str::to_string,
        );
    assert_eq!(hex(&left.stdout_bytes), expected, "{what}: {left:?}");
    assert_eq!(
        left.stderr,
        at(python, "stderr").as_str().unwrap(),
        "{what}"
    );
    assert_eq!(
        left.status.code().map(i64::from),
        at(python, "code").as_i64(),
        "{what}"
    );
}

/// The four lookups, text and JSON, on a config the strict subset refuses (a `hive.sync`
/// section included): Python's bytes and status, and `bd` once with Python's arguments,
/// directory and environment names. Then `bd`'s own failures.
#[test]
fn the_four_lookups_and_bds_failures_answer_as_python() {
    let Some(root) = checkout_root() else {
        return skipped();
    };
    let world = world("parity", HOST_EXTRA);
    let failures: [&[&str]; 4] = [
        &["bd", "show", "wd-missing"],
        &["bd", "comments", "wd-down", "--json"],
        &["bd", "show", "wd-bytes"],
        &["bd", "show", "wd-killed"],
    ];
    let cases: Vec<&[&str]> = LOOKUPS.into_iter().chain(failures).collect();
    let (report, served, python_runs) = python(&root, &world, &fleet_with(""), &cases);
    for ((argv, python), runs) in cases.iter().zip(&served).zip(&python_runs) {
        let what = argv.join(" ");
        assert_eq!(runs.len(), 1, "{what}: Python ran bd once");
        assert_eq!(
            python.get("stdout_hex").is_some(),
            argv.contains(&"wd-bytes"),
            "{what}: only the raw bytes are not UTF-8"
        );
        let left = native_run(&world, &report, argv);
        assert_as_python(&left, python, &what);
        assert!(left.stderr.contains("TRUSTED"), "{what}: {}", left.stderr);
        assert_eq!(&bd_log(&world), runs, "{what}: bd's argv, directory, names");
    }
}

/// The SQL route (the factory's): the same lookups from an `sql` entry.
#[test]
fn an_sql_route_host_answers_the_lookups_as_python() {
    let Some(root) = checkout_root() else {
        return skipped();
    };
    let world = World::sql("pt-sql");
    let script = RECORDING_BD.replace("@COUNT@", &world.text(BD_RUNS));
    fs::write(world.root.join("bin/bd"), script).unwrap();
    let cases = [LOOKUPS[0], LOOKUPS[7]];
    let (report, served, python_runs) = python(&root, &world, &fleet_with(""), &cases);
    for ((argv, python), runs) in cases.iter().zip(&served).zip(&python_runs) {
        let what = argv.join(" ");
        assert_as_python(&native_run(&world, &report, argv), python, &what);
        assert_eq!(&bd_log(&world), runs, "{what}: bd's argv, directory, names");
    }
}

/// Everything that must delegate: nothing written, no `bd`.
#[test]
fn what_the_passthrough_does_not_take_delegates_with_nothing_written() {
    let Some(root) = checkout_root() else {
        return skipped();
    };
    let world = world("refused", HOST_EXTRA);
    let show: &[&str] = &["bd", "show", "wd-1"];
    let (report, _, _) = python(&root, &world, &fleet(), &[show]);
    for argv in [
        &["bd", "children", "wd-1"][..],
        &["bd", "ready"],
        &["bd", "ready", "--json"],
        &["bd", "update", "wd-1", "--claim"],
        &["bd", "close", "wd-1"],
        &["bd", "create", "--title", "x"],
    ] {
        assert_delegated(
            &native_run(&world, &report, argv),
            OFF_LIST,
            &argv.join(" "),
        );
    }
    let add = native_run(&world, &report, &["bd", "comments", "wd-1", "add"]);
    assert_delegated(&add, "`comments add` writes", "comments add");
    // The routed form reads the host layer only.
    let routed = native_run(&world, &report, &["--hive", "wd", "bd", "show", "wd-1"]);
    assert!(routed.delegated.is_some(), "{routed:?}");
    let with = |name: &str, value: &str| {
        let mut env = world.env();
        env.retain(|(k, _)| k != name);
        env.push((name.into(), value.into()));
        env
    };
    let git_only = world.root.join("git-only");
    fs::create_dir(&git_only).unwrap();
    let git = std::env::split_paths("/usr/bin:/bin")
        .map(|dir| dir.join("git"))
        .find(|git| git.is_file())
        .unwrap();
    std::os::unix::fs::symlink(git, git_only.join("git")).unwrap();
    for (env, now, reason) in [
        (
            world.env(),
            NOW + 30.0,
            "outside the entry's validity window",
        ),
        (
            with("LANG", "C"),
            NOW,
            "a C or POSIX locale (the payload adds LC_CTYPE to bd's environment)",
        ),
        (
            with("BH_BD_PASS_ENABLED", "0"),
            NOW,
            "the bd passthrough is disabled (the payload's refusal is its own text)",
        ),
        (
            with("PATH", git_only.to_str().unwrap()),
            NOW,
            "no bd on PATH (the payload reports that itself)",
        ),
    ] {
        assert_delegated(
            &native_run_in(&world, &report, show, &env, now),
            reason,
            reason,
        );
    }
    // A bd that is there but is no program.
    fs::write(world.root.join("bin/bd"), "not a program\n").unwrap();
    let broken = native_run(&world, &report, show);
    assert_delegated(
        &broken,
        "a bd that may not be a program (the payload reports that itself)",
        "a broken bd",
    );
    assert!(bd_log(&world).is_empty(), "a delegation ran bd");
}

/// The study's entry rows for the passthrough: a changed entry file.
#[test]
fn a_changed_entry_delegates_and_a_recorded_banner_is_printed_as_recorded() {
    let Some(root) = checkout_root() else {
        return skipped();
    };
    let world = world("entry", HOST_EXTRA);
    let show: &[&str] = &["bd", "show", "wd-1"];
    let (report, served, _) = python(&root, &world, &fleet(), &[show]);
    let file = entry_file(&world);
    let original = fs::read(&file).unwrap();
    let change = |edit: &dyn Fn(&mut Value)| {
        let mut entry: Value = serde_json::from_slice(&original).unwrap();
        edit(&mut entry);
        fs::write(&file, serde_json::to_vec(&entry).unwrap()).unwrap();
    };
    fs::set_permissions(&file, fs::Permissions::from_mode(0o644)).unwrap();
    assert_delegated(
        &native_run(&world, &report, show),
        "an entry that is not an owner-only regular file",
        "open to others",
    );
    fs::set_permissions(&file, fs::Permissions::from_mode(0o600)).unwrap();
    change(&|entry| entry["payload"] = json!("{}"));
    assert_delegated(
        &native_run(&world, &report, show),
        "a payload that does not match its digest",
        "payload edited",
    );
    // Edited with its digest recomputed: both sides follow the edit, here a switch that
    // is now off.
    change(&|entry| {
        let payload = entry["payload"]
            .as_str()
            .unwrap()
            .replace("\"bd_enabled\":true", "\"bd_enabled\":false");
        assert!(payload.contains("\"bd_enabled\":false"), "{payload}");
        let digest = Sha256::digest(payload.as_bytes());
        entry["payload_sha256"] = json!(format!("{digest:x}"));
        entry["payload"] = json!(payload);
    });
    assert_delegated(
        &native_run(&world, &report, show),
        "the bd passthrough is disabled (the payload's refusal is its own text)",
        "payload and digest edited",
    );
    // Known difference (docs/NATIVE.md): the recorded banner is trusted.
    change(&|entry| entry["stderr"] = json!(["edited banner"]));
    let left = native_run(&world, &report, show);
    assert_eq!(left.stderr, "edited banner\nnote show\n");
    assert_ne!(left.stderr, at(&served[0], "stderr").as_str().unwrap());
}

/// `passthrough.bd_enabled` false in the merged config is refused as Python refuses it
/// (native hands it over), and a `log.level` that lets debug records through too.
#[test]
fn a_disabled_switch_and_a_debug_log_level_delegate() {
    let Some(root) = checkout_root() else {
        return skipped();
    };
    let show: &[&str] = &["bd", "show", "wd-1"];
    let off = world("off", HOST_EXTRA);
    let fleet_off = format!("{FLEET}passthrough:\n  bd_enabled: false\n");
    let (report, served, runs) = python(&root, &off, &fleet_off, &[show]);
    assert!(runs[0].is_empty(), "Python ran bd with the switch off");
    assert_eq!(at(&served[0], "code"), &json!(1));
    assert_delegated(
        &native_run(&off, &report, show),
        "the bd passthrough is disabled (the payload's refusal is its own text)",
        "disabled",
    );
    let loud = world("debug", HOST_EXTRA);
    let fleet_loud = format!("{}log:\n  level: debug\n", fleet());
    let (report, _, _) = python(&root, &loud, &fleet_loud, &[show]);
    assert_delegated(
        &native_run(&loud, &report, show),
        "a log section under which Python may print debug records",
        "log.level debug",
    );
}

/// The `hive.sync` host: an unpublished store delegates whatever its age unless argv or
/// `unpublished_after: off` silences the line.
#[test]
fn a_hive_sync_host_answers_unless_state_is_unpublished() {
    let Some(root) = checkout_root() else {
        return skipped();
    };
    let show: &[&str] = &["bd", "show", "wd-1"];
    let json_show: &[&str] = &["bd", "show", "wd-1", "--json"];
    // One failed push at the planted clock's epoch day: old for any threshold.
    let failed = "1970-01-01T00:00:00+00:00 pid=1 \u{26a0} state push failed store=abc123: x\n";
    let plant = |world: &World| {
        fs::create_dir_all(world.root.join("bh/logs")).unwrap();
        fs::write(world.root.join("bh/logs/state-push.log"), failed).unwrap();
    };
    let on = world("sync", HOST_EXTRA);
    let (report, clean, _) = python(&root, &on, &fleet_with(""), &[show]);
    assert_as_python(&native_run(&on, &report, show), &clean[0], "clean log");
    bd_log(&on);
    plant(&on);
    let (report, printed, _) = python(&root, &on, &fleet_with(""), &[show, json_show]);
    assert!(
        at(&printed[0], "stderr")
            .as_str()
            .unwrap()
            .contains("unpublished"),
        "{}",
        printed[0]
    );
    assert_delegated(
        &native_run(&on, &report, show),
        "unpublished state Python's startup may report",
        "failed push",
    );
    assert!(bd_log(&on).is_empty());
    assert_as_python(&native_run(&on, &report, json_show), &printed[1], "--json");
    let off = world("sync-off", HOST_EXTRA);
    plant(&off);
    let fleet = fleet_with("    unpublished_after: \"off\"\n");
    let (report, quiet, _) = python(&root, &off, &fleet, &[show]);
    assert_as_python(&native_run(&off, &report, show), &quiet[0], "off");
}

/// A closed stream. Stderr: the banner cannot be written, so nothing runs (Python exits
/// 1 without `bd` either). Stdout: `bd` meets the closed pipe itself, on both sides.
#[test]
fn a_closed_stream_ends_as_python() {
    let Some(root) = checkout_root() else {
        return skipped();
    };
    let world = world("closed", HOST_EXTRA);
    let show: &[&str] = &["bd", "show", "wd-1"];
    let ask = Ask {
        streams: true,
        closed_stdout: true,
        ..Ask::default()
    };
    let report = oracle_asking(&root, &world, &fleet(), &[case(show)], &[], &ask);
    bd_log(&world);
    let first = |key: &str| at(&report, key).as_array().unwrap()[0].clone();

    let mut run = native_start(&world, &report, show, &world.env(), NOW);
    drop(run.child.stderr.take());
    run.go();
    let left = run.finish();
    assert_eq!(
        left.delegated.as_deref(),
        Some("a banner that cannot be written"),
        "{left:?}"
    );
    assert!(bd_log(&world).is_empty(), "bd ran without a banner");
    assert_eq!(at(&first("closed_stderr"), "code"), &json!(1));
    assert_eq!(at(at(&report, "bd_runs"), "closed_stderr"), &json!([0]));

    let run = native_start(&world, &report, show, &world.env(), NOW);
    let left = run.go_with_stdout_closed();
    let python = first("closed_stdout");
    assert_eq!(left.stderr, at(&python, "stderr").as_str().unwrap());
    assert_eq!(
        left.status.code().map(i64::from),
        at(&python, "code").as_i64(),
        "{left:?}"
    );
    assert_eq!(bd_log(&world).len(), 1);
}

/// Whether this process ignores `signal` (and so its children inherit the ignore).
fn ignored_here(signal: Signal) -> bool {
    let status = fs::read_to_string("/proc/self/status").unwrap();
    let hex = status
        .lines()
        .find_map(|line| line.strip_prefix("SigIgn:"))
        .unwrap()
        .trim();
    let mask = u64::from_str_radix(hex, 16).unwrap();
    (mask >> (signal.as_raw() - 1)) & 1 == 1
}

fn pid_of(child: &Child) -> Pid {
    Pid::from_raw(i32::try_from(child.id()).unwrap()).unwrap()
}

/// The pid the blocked `bd` wrote as its first line.
fn blocked_pid(stdout: &mut impl BufRead) -> Pid {
    let mut line = String::new();
    stdout.read_line(&mut line).unwrap();
    Pid::from_raw(line.trim().parse().unwrap()).unwrap()
}

/// Signals Python alone while its `bd` blocks: how it ended, its stderr, and whether
/// `bd` was left running (it is killed here then).
fn signal_python(world: &World, report: &Value, signal: Signal) -> (ExitStatus, String, bool) {
    let serve = strings(at(report, "serve"));
    let mut child = Command::new(&serve[0])
        .args(&serve[1..])
        .args(["bd", "show", "wd-block"])
        .env_clear()
        .envs(world.env())
        .current_dir(world.root.join("cwd"))
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn()
        .unwrap();
    let mut stdout = BufReader::new(child.stdout.take().unwrap());
    let bd = blocked_pid(&mut stdout);
    let stdin = child.stdin.take();
    kill_process(pid_of(&child), signal).unwrap();
    let status = child.wait().unwrap();
    let left = test_kill_process(bd).is_ok();
    if left {
        let _ = kill_process(bd, Signal::KILL);
    }
    drop(stdin);
    let mut stderr = String::new();
    child
        .stderr
        .take()
        .unwrap()
        .read_to_string(&mut stderr)
        .unwrap();
    (status, stderr, left)
}

/// [`signal_python`] for the native passthrough.
fn signal_native(world: &World, report: &Value, signal: Signal) -> (ExitStatus, String, bool) {
    let argv = ["bd", "show", "wd-block"];
    let mut run = native_start(world, report, &argv, &world.env(), NOW);
    run.go();
    let bd = blocked_pid(&mut run.stdout);
    let stdin = run.child.stdin.take();
    kill_process(pid_of(&run.child), signal).unwrap();
    let status = run.child.wait().unwrap();
    let left = test_kill_process(bd).is_ok();
    if left {
        let _ = kill_process(bd, Signal::KILL);
    }
    drop(stdin);
    let done = run.finish_reaped();
    (status, done, left)
}

impl Native {
    /// The stderr of a child already waited for.
    fn finish_reaped(mut self) -> String {
        let mut stderr = String::new();
        self.child
            .stderr
            .take()
            .unwrap()
            .read_to_string(&mut stderr)
            .unwrap();
        stderr
    }
}

/// SIGINT and SIGTERM to `bh` alone. SIGINT: both kill `bd` and exit 130. SIGTERM: both
/// die of it, and here they differ: Python leaves `bd` running, the shim kills it first
/// (listed for the operator in `docs/NATIVE.md`).
#[test]
fn signals_to_bh_alone_against_python() {
    let Some(root) = checkout_root() else {
        return skipped();
    };
    let world = world("signals", HOST_EXTRA);
    let show: &[&str] = &["bd", "show", "wd-1"];
    let (report, served, _) = python(&root, &world, &fleet(), &[show]);
    let banner = at(&served[0], "stderr")
        .as_str()
        .unwrap()
        .strip_suffix("note show\n")
        .unwrap();
    if !ignored_here(Signal::INT) {
        let (status, stderr, left) = signal_python(&world, &report, Signal::INT);
        assert_eq!(
            (status.code(), stderr.as_str(), left),
            (Some(130), banner, false)
        );
        let (status, stderr, left) = signal_native(&world, &report, Signal::INT);
        assert_eq!(
            (status.code(), stderr.as_str(), left),
            (Some(130), banner, false)
        );
    }
    if !ignored_here(Signal::TERM) {
        let (status, stderr, left) = signal_python(&world, &report, Signal::TERM);
        assert_eq!(
            (status.signal(), stderr.as_str(), left),
            (Some(15), banner, true)
        );
        let (status, stderr, left) = signal_native(&world, &report, Signal::TERM);
        assert_eq!(
            (status.signal(), stderr.as_str(), left),
            (Some(15), banner, false)
        );
    }
}
