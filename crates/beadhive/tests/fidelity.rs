//! Process fidelity (bh-k9tx85): the shim must be invisible. Every observation is made
//! three ways, DIRECT (the payload entry point itself, the reference), through the shim's
//! default EXEC, and through its SPAWN-and-wait path, and the shim runs must equal the
//! direct run: exit codes, stdout and stderr bytes, stdin, a terminal, signals by pid, by
//! process group and typed on a pty, bh-mcp's stdio, the `SessionStart` hook scripts,
//! SIGPIPE, the loop guard.
//!
//! The payload is `fixtures/probe.py` under every entry-point name (so no real beadhive
//! is needed), steered by `PROBE`. The shim runs the payload by module (ADR A12): the
//! fake interpreter `support` installs maps each `-P -m <module>` to that entry point's
//! probe (`<env>/modules/<name>`) and execs it, so DIRECT is the probe itself. Nothing
//! waits on a clock: the payload says `ready` once the handlers under test exist and the
//! test signals it only then; the only timers are hang guards that kill a run that can
//! never finish. Unix only; the same file runs on the Linux and macOS legs of
//! `.github/workflows/shim-fidelity.yml`.
#![cfg(unix)]
#![allow(
    clippy::unwrap_used,
    clippy::expect_used,
    clippy::panic,
    clippy::pedantic,
    dead_code,
    unreachable_pub
)]

mod support;

use std::collections::BTreeMap;
use std::io::{BufRead, BufReader, Read, Write};
use std::os::unix::process::{CommandExt, ExitStatusExt};
use std::path::{Path, PathBuf};
use std::process::{Child, Command, ExitStatus, Stdio};
use std::sync::mpsc::{channel, Receiver, Sender};
use std::time::Duration;
use std::{fs, thread};

use rustix::process::{kill_process, kill_process_group, Pid, Signal};
use support::{spawning, stderr, stdout, write_script, writing, Fixture, NAMES};

/// How long a run that cannot finish may hang before it is killed. A hang guard, never a
/// synchronisation point: a healthy run does not get near it.
const HANG_GUARD: Duration = Duration::from_secs(120);

const INT: i32 = 2;
const HUP: i32 = 1;
const QUIT: i32 = 3;
const TERM: i32 = 15;
const PIPE: i32 = 13;

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
enum Mode {
    /// The payload entry point itself: the reference.
    Direct,
    /// Through the shim, which `exec`s.
    Exec,
    /// Through the shim, which spawns and waits (`BH_SHIM_SPAWN=1`).
    Spawn,
}

const SHIM_MODES: [Mode; 2] = [Mode::Exec, Mode::Spawn];
const ALL_MODES: [Mode; 3] = [Mode::Direct, Mode::Exec, Mode::Spawn];

/// A scratch install whose payload entry points are the probe script.
struct Rig {
    fx: Fixture,
    python: PathBuf,
}

fn python3() -> PathBuf {
    let path = std::env::var_os("PATH").unwrap_or_default();
    std::env::split_paths(&path)
        .map(|dir| dir.join("python3"))
        .find(|candidate| candidate.is_file())
        .expect("python3 on PATH (the fidelity payload is a python script)")
}

impl Rig {
    fn new(name: &str) -> Self {
        let fx = Fixture::new(name);
        let out = fx.run("bh", &[], &[], "");
        assert_eq!(out.status.code(), Some(0), "{}", stderr(&out));
        let python = python3();
        let probe = fs::read_to_string(
            Path::new(env!("CARGO_MANIFEST_DIR")).join("tests/fixtures/probe.py"),
        )
        .unwrap();
        for entry in NAMES {
            fx.set_module(entry, &format!("#!{}\n{probe}", python.display()));
        }
        Self { fx, python }
    }

    /// Where each entry point's payload script is, under its entry-point name.
    fn modules(&self) -> PathBuf {
        self.fx.module("bh").parent().unwrap().to_path_buf()
    }

    /// `name` in `mode`, in a cleared environment with `probe` variables added.
    fn command(&self, mode: Mode, name: &str, probe: &[(&str, &str)]) -> Command {
        let mut cmd = match mode {
            Mode::Direct => {
                let mut cmd = Command::new(self.modules().join(name));
                cmd.env_clear()
                    .env("PATH", "/usr/bin:/bin")
                    .env("HOME", &self.fx.root)
                    .env("BH_HOME", &self.fx.home);
                cmd
            }
            Mode::Exec => self.fx.command(name),
            Mode::Spawn => {
                let mut cmd = self.fx.command(name);
                cmd.env(beadhive::process::SPAWN_VAR, "1");
                cmd
            }
        };
        cmd.env("PYTHONIOENCODING", "utf-8")
            .envs(probe.iter().copied());
        cmd
    }

    /// Runs to completion with `stdin`, capturing everything.
    fn observe(
        &self,
        mode: Mode,
        name: &str,
        args: &[&str],
        probe: &[(&str, &str)],
        stdin: &[u8],
    ) -> Obs {
        let mut cmd = self.command(mode, name, probe);
        cmd.args(args)
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(Stdio::piped());
        let mut child = spawning(|| cmd.spawn()).unwrap();
        let _guard = Watchdog::arm(&child);
        let mut input = child.stdin.take().unwrap();
        let payload = stdin.to_vec();
        // Feed on a thread: a payload that never reads must not deadlock the test.
        let feeder = thread::spawn(move || {
            let _ = input.write_all(&payload);
        });
        let out = child.wait_with_output().unwrap();
        feeder.join().unwrap();
        Obs::of(&out.status, &out.stdout, &out.stderr)
    }
}

/// What a run looked like from outside.
#[derive(Debug, Eq, PartialEq)]
struct Obs {
    code: Option<i32>,
    signal: Option<i32>,
    stdout: Vec<u8>,
    stderr: Vec<u8>,
}

impl Obs {
    fn of(status: &ExitStatus, stdout: &[u8], stderr: &[u8]) -> Self {
        Self {
            code: status.code(),
            signal: status.signal(),
            stdout: stdout.to_vec(),
            stderr: stderr.to_vec(),
        }
    }

    fn out(&self) -> String {
        String::from_utf8_lossy(&self.stdout).into_owned()
    }
}

/// Kills a child that has not finished after [`HANG_GUARD`]. Dropped (and so disarmed) as
/// soon as the test is done with the child. Only ever kills the pid it was armed with.
struct Watchdog(Sender<()>);

impl Watchdog {
    fn arm(child: &Child) -> Self {
        let pid = Pid::from_child(child);
        let (tx, rx) = channel::<()>();
        thread::spawn(move || {
            if rx.recv_timeout(HANG_GUARD).is_err() {
                // Timed out (a disconnect is the normal, disarmed end).
                if matches!(rx.try_recv(), Err(std::sync::mpsc::TryRecvError::Empty)) {
                    let _ = kill_process(pid, Signal::KILL);
                }
            }
        });
        Self(tx)
    }
}

/// A running child whose stdout lines arrive on a channel read by a thread, so a test
/// never blocks on a pipe that nothing will write to.
struct Running {
    child: Child,
    lines: Receiver<String>,
    stdin: Option<std::process::ChildStdin>,
    _guard: Watchdog,
}

impl Running {
    fn start(mut cmd: Command) -> Self {
        cmd.stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(Stdio::null());
        let mut child = spawning(|| cmd.spawn()).unwrap();
        let guard = Watchdog::arm(&child);
        let stdin = child.stdin.take();
        let stdout = child.stdout.take().unwrap();
        let (tx, lines) = channel();
        thread::spawn(move || {
            for line in BufReader::new(stdout).lines() {
                let Ok(line) = line else { break };
                if tx.send(line).is_err() {
                    break;
                }
            }
        });
        Self {
            child,
            lines,
            stdin,
            _guard: guard,
        }
    }

    /// The next stdout line; a hang guard, not a delay.
    fn line(&self) -> String {
        self.lines
            .recv_timeout(HANG_GUARD)
            .expect("the payload printed a line before the hang guard")
    }

    fn expect(&self, want: &str) {
        let got = self.line();
        assert_eq!(got, want);
    }

    fn pid(&self) -> Pid {
        Pid::from_child(&self.child)
    }

    fn send(&mut self, text: &str) {
        let stdin = self.stdin.as_mut().unwrap();
        stdin.write_all(text.as_bytes()).unwrap();
        stdin.flush().unwrap();
    }

    fn close_stdin(&mut self) {
        self.stdin = None;
    }

    fn finish(mut self) -> ExitStatus {
        self.stdin = None;
        self.child.wait().unwrap()
    }

    /// Waits for the child while STILL holding its stdin, and only then drops it. For a
    /// run ended by a signal: closing stdin first would let a payload blocked on it
    /// see EOF and exit 0 before a forwarded signal lands.
    fn finish_holding_stdin(mut self) -> ExitStatus {
        let status = self.child.wait().unwrap();
        self.stdin = None;
        status
    }
}

fn signal_of(num: i32) -> Signal {
    match num {
        INT => Signal::INT,
        TERM => Signal::TERM,
        HUP => Signal::HUP,
        QUIT => Signal::QUIT,
        other => panic!("no signal {other}"),
    }
}

fn name_of(num: i32) -> &'static str {
    match num {
        INT => "INT",
        TERM => "TERM",
        HUP => "HUP",
        QUIT => "QUIT",
        other => panic!("no signal {other}"),
    }
}

#[derive(Clone, Copy, Debug)]
enum Aim {
    /// `kill(pid)`: only the shim (or the payload, when it is the same process) is aimed
    /// at.
    Pid,
    /// `killpg`: the whole group, shim and payload both.
    Group,
}

/// Starts `name` running the `wait` scenario (handlers, then `ready`), signals it, and
/// returns how many signals the payload counted and how the run ended.
fn signalled(
    rig: &Rig,
    mode: Mode,
    aim: Aim,
    sig: i32,
    scenario: &str,
) -> (Option<usize>, ExitStatus) {
    let mut cmd = rig.command(mode, "bh", &[("PROBE", scenario)]);
    if matches!(aim, Aim::Group) {
        cmd.process_group(0);
    }
    let mut run = Running::start(cmd);
    run.expect("ready");
    match aim {
        Aim::Pid => kill_process(run.pid(), signal_of(sig)).unwrap(),
        Aim::Group => kill_process_group(run.pid(), signal_of(sig)).unwrap(),
    }
    if scenario != "wait" {
        return (None, run.finish_holding_stdin());
    }
    run.expect(&format!("got {}", name_of(sig)));
    run.send("done\n");
    // Every signal that reached the payload before this line is counted in it.
    // (A duplicate delivery may print further `got` lines first.)
    let count = loop {
        let line = run.line();
        if let Some(n) = line.strip_prefix("final n=") {
            break n.parse().unwrap();
        }
        assert!(line.starts_with("got "), "{line}");
    };
    (Some(count), run.finish())
}

// ----------------------------------------------------------------------------------------
// exit codes, output, arguments
// ----------------------------------------------------------------------------------------

#[test]
fn exit_codes_equal_the_direct_payload() {
    let rig = Rig::new("codes");
    for code in [0, 1, 2, 3, 64, 69, 70, 73, 126, 127, 128, 130, 143, 255] {
        let env = [("PROBE", "exit"), ("PROBE_CODE", &code.to_string())];
        for mode in ALL_MODES {
            let got = rig.observe(mode, "bh", &[], &env, b"");
            assert_eq!(got.code, Some(code), "{mode:?} exit {code}");
            assert_eq!(got.signal, None, "{mode:?} exit {code}");
        }
    }
}

#[test]
fn argv_stdout_and_stderr_are_byte_identical_for_every_name() {
    let rig = Rig::new("argv");
    let args = [
        "--flag",
        "two words",
        "",
        "-",
        "caf\u{e9} \u{2713}",
        "--",
        "$HOME",
        "a'b\"c",
    ];
    for name in NAMES {
        let direct = rig.observe(Mode::Direct, name, &args, &[], b"");
        assert!(direct.out().contains(&format!("\"name\": \"{name}\"")));
        for mode in SHIM_MODES {
            let got = rig.observe(mode, name, &args, &[], b"");
            // Only the loop-guard field of the payload's report may differ.
            let strip = |o: &Obs| {
                let mut v: serde_like::Report = serde_like::parse(&o.out());
                v.guard = String::new();
                v
            };
            assert_eq!(strip(&got), strip(&direct), "{name} {mode:?}");
            assert_eq!(got.stderr, direct.stderr, "{name} {mode:?} stderr");
            assert_eq!(got.code, direct.code, "{name} {mode:?}");
        }
    }
}

/// A tiny reader for the probe's one-line JSON report, so the suite needs no JSON crate.
mod serde_like {
    #[derive(Debug, Eq, PartialEq)]
    pub struct Report {
        pub name: String,
        pub args: String,
        pub tty: String,
        pub guard: String,
    }

    fn field(line: &str, key: &str) -> String {
        let marker = format!("\"{key}\": ");
        let rest = line.split(&marker).nth(1).unwrap_or_default();
        // The fields are printed in a fixed order; a value runs to the next top-level key.
        let end = ["\"name\": ", "\"args\": ", "\"tty\": ", "\"guard\": "]
            .iter()
            .filter_map(|next| rest.find(&format!(", {next}")))
            .min()
            .unwrap_or_else(|| rest.trim_end().len() - 1);
        rest[..end].to_string()
    }

    pub fn parse(out: &str) -> Report {
        let line = out.lines().next().unwrap_or_default();
        Report {
            name: field(line, "name"),
            args: field(line, "args"),
            tty: field(line, "tty"),
            guard: field(line, "guard"),
        }
    }
}

#[test]
fn the_payload_sees_the_loop_guard_only_through_the_shim() {
    let rig = Rig::new("guardvar");
    let direct = serde_like::parse(&rig.observe(Mode::Direct, "bh", &[], &[], b"").out());
    assert_eq!(direct.guard, "\"\"");
    // exec: the guard is the pid, which exec keeps; spawn: a chain of file identities.
    let mut cmd = rig.command(Mode::Exec, "bh", &[]);
    cmd.stdout(Stdio::piped()).stdin(Stdio::null());
    let child = spawning(|| cmd.spawn()).unwrap();
    let pid = child.id();
    let out = child.wait_with_output().unwrap();
    let report = serde_like::parse(&String::from_utf8_lossy(&out.stdout));
    assert_eq!(report.guard, format!("\"{pid}\""));
    let spawned = serde_like::parse(&rig.observe(Mode::Spawn, "bh", &[], &[], b"").out());
    assert!(spawned.guard.starts_with("\"spawn:"), "{}", spawned.guard);
    assert_eq!(
        spawned.guard.matches(',').count(),
        0,
        "one shim on the chain"
    );
}

// ----------------------------------------------------------------------------------------
// stdin and the terminal
// ----------------------------------------------------------------------------------------

#[test]
fn stdin_reaches_the_payload_whole() {
    let rig = Rig::new("stdin");
    let big: Vec<u8> = (0..1_048_576_u32).map(|i| (i % 251) as u8).collect();
    for input in [&b""[..], b"one line\n", &big[..]] {
        let direct = rig.observe(Mode::Direct, "bh", &[], &[("PROBE", "stdin")], input);
        assert!(direct.out().starts_with(&format!("len={} ", input.len())));
        for mode in SHIM_MODES {
            let got = rig.observe(mode, "bh", &[], &[("PROBE", "stdin")], input);
            assert_eq!(got, direct, "{mode:?} stdin of {} bytes", input.len());
        }
    }
}

#[test]
fn a_closed_stdin_is_end_of_file_not_an_error() {
    let rig = Rig::new("nullin");
    for mode in ALL_MODES {
        let mut cmd = rig.command(mode, "bh", &[("PROBE", "stdin")]);
        cmd.stdin(Stdio::null())
            .stdout(Stdio::piped())
            .stderr(Stdio::null());
        let out = spawning(|| cmd.output()).unwrap();
        assert_eq!(stdout(&out).split(' ').next(), Some("len=0"), "{mode:?}");
        assert_eq!(out.status.code(), Some(0));
    }
}

/// Runs `spec` on a pty through `fixtures/pty_driver.py`.
fn on_pty(
    rig: &Rig,
    mode: Mode,
    name: &str,
    probe: &[(&str, &str)],
    steps: &[(&str, &str)],
) -> PtyRun {
    let cmd = rig.command(mode, name, probe);
    let env: BTreeMap<String, String> = cmd
        .get_envs()
        .filter_map(|(k, v)| Some((k.to_str()?.to_string(), v?.to_str()?.to_string())))
        .collect();
    let program = cmd.get_program().to_str().unwrap();
    let out = drive_pty(rig, &[program], &env, steps);
    assert_eq!(out.status.code(), Some(0), "pty driver: {}", stderr(&out));
    let text = stdout(&out);
    let pick = |key: &str| -> Option<i32> {
        let rest = text.split(&format!("\"{key}\": ")).nth(1)?;
        rest.split([',', '}']).next()?.trim().parse().ok()
    };
    let (code, signal) = (pick("code"), pick("signal"));
    PtyRun {
        transcript: text,
        code,
        signal,
    }
}

/// Runs the driver on `cmd` and returns its own output, a refusal included.
fn drive_pty(
    rig: &Rig,
    cmd: &[&str],
    env: &BTreeMap<String, String>,
    steps: &[(&str, &str)],
) -> std::process::Output {
    let spec = format!(
        "{{\"cmd\": [{}], \"env\": {{{}}}, \"steps\": [{}]}}",
        cmd.iter()
            .map(|word| json_str(word))
            .collect::<Vec<_>>()
            .join(", "),
        env.iter()
            .map(|(k, v)| format!("{}: {}", json_str(k), json_str(v)))
            .collect::<Vec<_>>()
            .join(", "),
        steps
            .iter()
            .map(|(k, v)| format!("[{}, {}]", json_str(k), json_str(v)))
            .collect::<Vec<_>>()
            .join(", "),
    );
    let driver = Path::new(env!("CARGO_MANIFEST_DIR")).join("tests/fixtures/pty_driver.py");
    let mut driver_cmd = Command::new(&rig.python);
    driver_cmd
        .arg(driver)
        .arg(spec)
        .stdin(Stdio::null())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped());
    let child = spawning(|| driver_cmd.spawn()).unwrap();
    let _guard = Watchdog::arm(&child);
    child.wait_with_output().unwrap()
}

#[derive(Debug)]
struct PtyRun {
    transcript: String,
    code: Option<i32>,
    signal: Option<i32>,
}

fn json_str(s: &str) -> String {
    let mut out = String::from("\"");
    for c in s.chars() {
        match c {
            '"' => out.push_str("\\\""),
            '\\' => out.push_str("\\\\"),
            '\n' => out.push_str("\\n"),
            c if (c as u32) < 0x20 => out.push_str(&format!("\\u{:04x}", c as u32)),
            c => out.push(c),
        }
    }
    out.push('"');
    out
}

#[test]
fn a_terminal_stays_a_terminal() {
    let rig = Rig::new("tty");
    let steps = [("expect", "\"tty\": [true, true, true]")];
    for mode in ALL_MODES {
        let run = on_pty(&rig, mode, "bh", &[("PROBE", "argv")], &steps);
        assert_eq!(run.code, Some(0), "{mode:?}: {}", run.transcript);
        assert!(run.transcript.contains("on stderr"), "{mode:?}");
    }
}

// ----------------------------------------------------------------------------------------
// signals
// ----------------------------------------------------------------------------------------

#[test]
fn a_signal_to_the_pid_reaches_the_payload_once_and_the_exit_code_survives() {
    let rig = Rig::new("sigpid");
    for sig in [INT, TERM, HUP, QUIT] {
        for mode in ALL_MODES {
            let (count, status) = signalled(&rig, mode, Aim::Pid, sig, "wait");
            assert_eq!(
                count,
                Some(1),
                "{mode:?} {}: delivered exactly once",
                name_of(sig)
            );
            assert_eq!(status.code(), Some(42), "{mode:?} {}", name_of(sig));
        }
    }
}

#[test]
fn a_signal_to_the_pid_that_kills_the_payload_kills_the_shim_the_same_way() {
    let rig = Rig::new("sigdie");
    for sig in [INT, TERM, HUP] {
        for mode in ALL_MODES {
            let (_, status) = signalled(&rig, mode, Aim::Pid, sig, "die");
            assert_eq!(status.signal(), Some(sig), "{mode:?} {}", name_of(sig));
            assert_eq!(
                status.code(),
                None,
                "{mode:?} {}: died, did not exit",
                name_of(sig)
            );
        }
    }
}

#[test]
fn a_signal_to_the_process_group_behaves_as_it_does_for_the_payload_alone() {
    // The shim and the payload are both in the group, so both get the signal from the
    // sender; the shim still forwards one (kill(2) and killpg(2) look alike to it), so the
    // payload may count more than one in spawn mode. What must hold is the outcome.
    let rig = Rig::new("siggroup");
    for sig in [INT, TERM, HUP, QUIT] {
        for mode in ALL_MODES {
            let (count, status) = signalled(&rig, mode, Aim::Group, sig, "wait");
            assert!(count.is_some_and(|n| n >= 1), "{mode:?} {}", name_of(sig));
            // Known limit, pinned: the shim cannot tell killpg from kill, so in spawn mode
            // it forwards a second copy. If that lands after the payload's own handlers are
            // gone (interpreter shutdown) the payload dies of it and the shim mirrors that.
            // Either way the shim's end equals the payload's: exit 42, or that signal.
            let ok =
                status.code() == Some(42) || (mode == Mode::Spawn && status.signal() == Some(sig));
            assert!(ok, "{mode:?} {}: {status:?}", name_of(sig));
        }
    }
    for sig in [INT, TERM, HUP] {
        for mode in ALL_MODES {
            let (_, status) = signalled(&rig, mode, Aim::Group, sig, "die");
            assert_eq!(status.signal(), Some(sig), "{mode:?} {}", name_of(sig));
        }
    }
}

#[test]
fn ctrl_c_on_a_pty_reaches_the_payload_once() {
    // The terminal signals the whole foreground group, shim included. The shim must NOT
    // forward its copy (it is not a process's kill), which macOS makes hard: there the
    // signal names the pty's owner as its sender, exactly as a kill(2) would (bh-j2ijn1).
    //
    // The TERM is a barrier, not a delay: the shim forwards signals in order, so once the
    // payload has seen the TERM it has seen any copy of the typed signal too, and the count
    // is exact. It also holds the other half: a kill(2) is still forwarded on a terminal.
    let rig = Rig::new("ptyint");
    for (key, name) in [("\x03", "INT"), ("\x1c", "QUIT")] {
        let got = format!("got {name}");
        for mode in ALL_MODES {
            let steps = [
                ("expect", "ready"),
                ("send", key),
                ("expect", got.as_str()),
                ("kill", "TERM"),
                ("expect", "got TERM"),
                ("send", "done\n"),
                ("expect", "final n="),
            ];
            let run = on_pty(&rig, mode, "bh", &[("PROBE", "wait")], &steps);
            let context = format!("{mode:?} {name}: {}", run.transcript);
            assert_eq!(run.transcript.matches(&got).count(), 1, "{context}");
            assert!(run.transcript.contains("final n=2"), "{context}");
            assert_eq!(run.code, Some(42), "{context}");
            assert_eq!(run.signal, None, "{context}");
        }
    }
}

#[test]
fn a_kill_from_inside_the_session_is_forwarded_on_a_pty() {
    // The shim is in the terminal's foreground group, as for a Ctrl-C, but the sender is in
    // its session, where no terminal emulator is: only the shim got this one. Spawn mode
    // only: under exec there is no shim left to aim at.
    let rig = Rig::new("ptykill");
    let steps = [
        ("expect", "got INT"),
        ("send", "done\n"),
        ("expect", "final n=1"),
    ];
    let probe = [("PROBE", "wait"), ("PROBE_KILL_PARENT", "1")];
    let run = on_pty(&rig, Mode::Spawn, "bh", &probe, &steps);
    assert_eq!(run.code, Some(42), "{}", run.transcript);
}

#[test]
fn the_pty_driver_says_which_end_the_stream_came_to() {
    let rig = Rig::new("ptyeof");
    let refusal = |script: &str| {
        let steps = [("expect", "never printed")];
        let out = drive_pty(&rig, &["/bin/sh", "-c", script], &BTreeMap::new(), &steps);
        assert_eq!(out.status.code(), Some(1), "{script}");
        stderr(&out)
    };
    let mut ends = vec![
        ("echo last words; exit 3", "payload exited with code 3"),
        (
            "echo last words; kill -TERM $$",
            "payload was killed by signal 15",
        ),
    ];
    // Linux only: on macOS a session leader that closes every descriptor still holds its
    // controlling terminal open, so the stream ends only with the leader itself.
    if cfg!(target_os = "linux") {
        ends.push((
            "echo last words; exec sleep 600 <&- >&- 2>&-",
            "pty closed early, payload still running",
        ));
    }
    for (script, want) in ends {
        let said = refusal(script);
        assert!(said.contains(want), "{script}: {said}");
        assert!(said.contains("last words"), "{script}: {said}");
    }
}

#[test]
fn ctrl_c_on_a_pty_kills_a_payload_that_does_not_catch_it_and_the_shim_follows() {
    let rig = Rig::new("ptydie");
    for mode in ALL_MODES {
        let steps = [("expect", "ready"), ("send", "\x03")];
        let run = on_pty(&rig, mode, "bh", &[("PROBE", "die")], &steps);
        assert_eq!(run.signal, Some(INT), "{mode:?}: {}", run.transcript);
        assert_eq!(run.code, None, "{mode:?}");
    }
}

// ----------------------------------------------------------------------------------------
// bh-mcp stdio
// ----------------------------------------------------------------------------------------

#[test]
fn bh_mcp_speaks_json_rpc_over_stdio_and_ends_at_eof() {
    let rig = Rig::new("mcp");
    for mode in ALL_MODES {
        let mut run = Running::start(rig.command(mode, "bh-mcp", &[("PROBE", "mcp")]));
        for (id, method) in [(1, "initialize"), (2, "tools/list")] {
            run.send(&format!(
                "{{\"jsonrpc\":\"2.0\",\"id\":{id},\"method\":\"{method}\"}}\n"
            ));
            let reply = run.line();
            assert!(
                reply.contains(&format!("\"id\": {id}")),
                "{mode:?}: {reply}"
            );
            assert!(
                reply.starts_with("{\"jsonrpc\": \"2.0\""),
                "{mode:?}: {reply}"
            );
        }
        run.send("{\"jsonrpc\":\"2.0\",\"method\":\"notifications/initialized\"}\n");
        run.close_stdin();
        assert_eq!(run.finish().code(), Some(0), "{mode:?}: EOF is a clean end");
    }
}

#[test]
fn an_idle_bh_mcp_dies_of_sigterm_as_the_payload_does() {
    let rig = Rig::new("mcpterm");
    for mode in ALL_MODES {
        let run = Running::start(rig.command(mode, "bh-mcp", &[("PROBE", "mcp-idle")]));
        run.expect("ready");
        kill_process(run.pid(), Signal::TERM).unwrap();
        assert_eq!(run.finish_holding_stdin().signal(), Some(TERM), "{mode:?}");
    }
}

// ----------------------------------------------------------------------------------------
// SessionStart hooks (the real scripts, copied verbatim into tests/fixtures/plugin)
// ----------------------------------------------------------------------------------------

/// Runs a plugin hook script with `bh` resolved from the front of PATH.
fn hook(rig: &Rig, mode: Mode, script: &str, stdin: &str, probe: &[(&str, &str)]) -> (Obs, String) {
    let bindir = match mode {
        Mode::Direct => rig.modules(),
        Mode::Exec | Mode::Spawn => rig.fx.shim.clone(),
    };
    let tmp = rig.fx.root.join(format!("tmp-{mode:?}-{script}"));
    writing(|| fs::create_dir_all(&tmp)).unwrap();
    let scripts = Path::new(env!("CARGO_MANIFEST_DIR")).join("tests/fixtures/plugin/scripts");
    let mut cmd = Command::new("bash");
    cmd.arg(scripts.join(script))
        .env_clear()
        .env("PATH", format!("{}:/usr/bin:/bin", bindir.display()))
        .env("HOME", &rig.fx.root)
        .env("BH_HOME", &rig.fx.home)
        .env("BH_UV", &rig.fx.uv)
        .env("FAKE_LOG_DIR", &rig.fx.logs)
        .env("TMPDIR", &tmp)
        .env("PYTHONIOENCODING", "utf-8")
        .envs(probe.iter().copied())
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped());
    if mode == Mode::Spawn {
        cmd.env(beadhive::process::SPAWN_VAR, "1");
    }
    let mut child = spawning(|| cmd.spawn()).unwrap();
    let _guard = Watchdog::arm(&child);
    child
        .stdin
        .take()
        .unwrap()
        .write_all(stdin.as_bytes())
        .unwrap();
    let out = child.wait_with_output().unwrap();
    // The sentinel the preflight leaves behind is part of what it does.
    let sentinel = fs::read_to_string(tmp.join("beadhive-preflight").join("s1_.env"))
        .unwrap_or_else(|e| format!("ERR {e} {} {}", stderr(&out), tmp.display()));
    (Obs::of(&out.status, &out.stdout, &out.stderr), sentinel)
}

#[test]
fn session_start_hive_context_emits_the_payloads_json_unchanged() {
    let rig = Rig::new("hookctx");
    let with_hive = [("PROBE", "hook-bh"), ("PROBE_HIVE", "1")];
    let direct = hook(&rig, Mode::Direct, "hive-context.sh", "", &with_hive).0;
    // Non-empty JSON, with non-ASCII text: the case the spike's silent hooks never covered.
    assert!(
        direct.out().contains("\"hookEventName\": \"SessionStart\""),
        "{}",
        direct.out()
    );
    assert!(
        direct.out().contains("caf\u{e9} \u{2713}"),
        "{}",
        direct.out()
    );
    for mode in SHIM_MODES {
        let got = hook(&rig, mode, "hive-context.sh", "", &with_hive).0;
        assert_eq!(got, direct, "{mode:?}");
    }
    // And the silent case (no hive) stays silent.
    let silent = [("PROBE", "hook-bh")];
    let direct = hook(&rig, Mode::Direct, "hive-context.sh", "", &silent).0;
    assert!(direct.stdout.is_empty());
    for mode in SHIM_MODES {
        assert_eq!(
            hook(&rig, mode, "hive-context.sh", "", &silent).0,
            direct,
            "{mode:?}"
        );
    }
}

#[test]
fn session_start_preflight_reads_the_payload_version_through_the_shim() {
    let rig = Rig::new("hookpre");
    let input = "{\"session_id\":\"s1\"}";
    // A current bh: silent, sentinel verdict=ok. An old one: a JSON advisory. `BH_NATIVE=0`
    // forces the payload: the shim answers `bh --version` itself otherwise (bh-ormz3p;
    // `tests/native_version.rs`), and this test is about forwarding the payload's answer.
    for (version, advisory) in [("bh 0.43.0", false), ("bh 0.2.0", true)] {
        let probe = [
            ("PROBE", "hook-bh"),
            ("PROBE_VERSION", version),
            ("BH_NATIVE", "0"),
        ];
        let (direct, direct_sentinel) = hook(&rig, Mode::Direct, "bh-preflight.sh", input, &probe);
        assert_eq!(direct.stdout.is_empty(), !advisory, "{}", direct.out());
        assert!(
            direct_sentinel.contains(if advisory {
                "verdict=too-old"
            } else {
                "verdict=ok"
            }),
            "{direct_sentinel} / {}",
            direct.out()
        );
        for mode in SHIM_MODES {
            let (got, sentinel) = hook(&rig, mode, "bh-preflight.sh", input, &probe);
            assert_eq!(got, direct, "{version} {mode:?}");
            assert_eq!(sentinel, direct_sentinel, "{version} {mode:?}");
        }
    }
}

// ----------------------------------------------------------------------------------------
// SIGPIPE: the pinned policy (beadhive::process::SIGPIPE_POLICY)
// ----------------------------------------------------------------------------------------

/// Runs `yes` as the payload with stdout closed after one line, the caller either leaving
/// SIGPIPE alone or ignoring it. Returns how the run ended.
fn pipe_end(rig: &Rig, mode: Mode, caller_ignores_sigpipe: bool) -> ExitStatus {
    write_script(&rig.modules().join("bh"), "#!/bin/sh\nexec yes\n");
    let inner = rig.command(mode, "bh", &[]);
    let program = inner.get_program().to_owned();
    // `sh` applies the trap, then execs the command with SIGPIPE ignored (an ignored signal
    // survives exec); the Rust test harness cannot hand that down itself.
    let mut cmd = Command::new("sh");
    let ignore = if caller_ignores_sigpipe {
        "trap '' PIPE; "
    } else {
        ""
    };
    cmd.arg("-c")
        .arg(format!("{ignore}exec \"$0\""))
        .arg(program)
        .env_clear()
        .envs(inner.get_envs().filter_map(|(k, v)| Some((k, v?))))
        .stdin(Stdio::null())
        .stdout(Stdio::piped())
        .stderr(Stdio::null());
    let mut child = spawning(|| cmd.spawn()).unwrap();
    let _guard = Watchdog::arm(&child);
    let mut stdout = child.stdout.take().unwrap();
    let mut one = [0_u8; 1];
    stdout.read_exact(&mut one).unwrap();
    drop(stdout); // the reader goes away: the next write has no reader
    child.wait().unwrap()
}

#[test]
fn sigpipe_is_default_for_the_payload_whatever_the_caller_had() {
    assert_eq!(beadhive::process::SIGPIPE_POLICY, "default");
    let rig = Rig::new("sigpipe");
    // A caller that leaves SIGPIPE alone: the payload dies of it, with or without the shim.
    for mode in ALL_MODES {
        assert_eq!(
            pipe_end(&rig, mode, false).signal(),
            Some(PIPE),
            "{mode:?}, default caller"
        );
    }
    // A caller that IGNORES it. Directly, the payload inherits the ignore (`yes` sees EPIPE
    // and exits 1). Through the shim it does not: Rust's `Command` restores the default
    // before exec. That is the pinned policy; the Python payload is unaffected because the
    // interpreter ignores SIGPIPE itself at startup.
    let direct = pipe_end(&rig, Mode::Direct, true);
    assert_eq!((direct.code(), direct.signal()), (Some(1), None));
    for mode in SHIM_MODES {
        assert_eq!(
            pipe_end(&rig, mode, true).signal(),
            Some(PIPE),
            "{mode:?}, ignoring caller"
        );
    }
}

#[test]
fn an_ignored_sigint_stays_ignored_for_the_payload_under_exec() {
    // `bh &` from a non-interactive shell starts with SIGINT ignored; exec passes that on
    // (it is only SIGPIPE that Rust resets). The probe reports the disposition it started
    // with before it installs its own.
    let rig = Rig::new("ignint");
    write_script(
        &rig.modules().join("bh"),
        &format!(
            "#!{}\nimport signal\nprint('ignored' if signal.getsignal(signal.SIGINT) == signal.SIG_IGN else 'default')\n",
            rig.python.display()
        ),
    );
    for mode in ALL_MODES {
        let inner = rig.command(mode, "bh", &[]);
        let program = inner.get_program().to_owned();
        let mut cmd = Command::new("sh");
        cmd.arg("-c")
            .arg("trap '' INT; exec \"$0\"")
            .arg(program)
            .env_clear()
            .envs(inner.get_envs().filter_map(|(k, v)| Some((k, v?))))
            .stdin(Stdio::null());
        let out = spawning(|| cmd.output()).unwrap();
        // Known limit, pinned: the spawn path catches INT to forward it, which replaces the
        // caller's ignore, so its child starts with the default. exec keeps the ignore.
        let want = if mode == Mode::Spawn {
            "default\n"
        } else {
            "ignored\n"
        };
        assert_eq!(stdout(&out), want, "{mode:?}: {}", stderr(&out));
    }
}

// ----------------------------------------------------------------------------------------
// the loop guard across spawn (F3), and a payload that cannot start
// ----------------------------------------------------------------------------------------

/// Runs a shim chain that can only loop: the payload entry point is a script that `exec`s
/// a COPY of the shim whose own payload is that same script.
fn looping(rig: &Rig, mode: Mode) -> (Option<i32>, String) {
    let copy = rig.fx.root.join("copy").join("bh");
    writing(|| {
        fs::create_dir_all(copy.parent().unwrap())?;
        fs::copy(env!("CARGO_BIN_EXE_bh"), &copy)
    })
    .unwrap();
    write_script(
        &rig.modules().join("bh"),
        &format!("#!/bin/sh\nexec '{}' \"$@\"\n", copy.display()),
    );
    let mut cmd = rig.command(mode, "bh", &[]);
    cmd.stdin(Stdio::null())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped());
    let child = spawning(|| cmd.spawn()).unwrap();
    let _guard = Watchdog::arm(&child);
    let out = child.wait_with_output().unwrap();
    (out.status.code(), stderr(&out))
}

#[test]
fn a_chain_of_shims_that_loops_stops_in_exec_and_in_spawn_mode() {
    let rig = Rig::new("loop");
    for mode in SHIM_MODES {
        let (code, err) = looping(&rig, mode);
        assert_eq!(code, Some(69), "{mode:?}: {err}");
        assert!(err.contains("refusing to run"), "{mode:?}: {err}");
    }
}

#[test]
fn a_payload_that_cannot_start_is_unavailable_in_both_modes() {
    let rig = Rig::new("nostart");
    let python = rig.fx.env_dir().join("bin").join("python");
    writing(|| fs::remove_file(&python)).unwrap();
    for mode in SHIM_MODES {
        let out = rig.observe(mode, "bh", &[], &[], b"");
        assert_eq!(out.code, Some(69), "{mode:?} missing");
        assert!(
            String::from_utf8_lossy(&out.stderr).contains("bh:"),
            "{mode:?}"
        );
    }
}
