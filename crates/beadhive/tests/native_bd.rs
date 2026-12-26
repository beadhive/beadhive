//! `bh bd <read verb>` through the built shim: the process edges of the native
//! passthrough (bh-wr0cn5), which the recorded corpus cannot show.
//!
//! Each case runs the real binary in a scratch world with NO payload (`PATH` holds no
//! `uv`), so a delegation shows as the shim's "cannot install the Python payload" refusal
//! and nothing else, and a FAKE `bd` (a `sh` script first on `PATH`) that reports what it
//! sees. The fake tells the test it is running by writing its pid to stdout and then
//! blocks reading stdin, which the test never writes: every step waits on a pipe, never
//! on a clock.
//!
//! - Inherited descriptors: the payload starts bd with `close_fds=True`. A descriptor the
//!   shim inherits without close-on-exec makes it delegate, so bd never starts with it;
//!   and without one, the native bd sees no such descriptor.
//! - Interrupts: a SIGTERM or SIGINT aimed at the shim alone never leaves bd running.
//!
//! - The switch's variables (bh-8snmro): with `BH_BD_PASS_ENABLED`, `BH_DEBUG` or
//!   `BH_DEV` set, the shim answers exactly as the payload does (run through
//!   `tests/fixtures/config_parity.py` in the same world), or delegates where the payload
//!   refuses. `BH_DURABLE_CACHE_DIR` (bh-7l8l28) is one more such case.
//!
//! - Hive routing (bh-huzz9g): `bh --hive <hive> bd ...` and `bh -a bd ...` answer
//!   exactly as the payload does in the same world (frames, skip lines, the summary, the
//!   exit status, and the empty metadata cache a fleet run leaves), delegate where it
//!   refuses (an unknown hive), and a SIGINT mid-fan-out kills bd, runs no further hive
//!   and still empties the cache, as the payload's `finally` does.
//! - An unwritable stdout under routing (bh-6f57nv, UNRESOLVED, `docs/NATIVE.md`
//!   residuals): native still runs bd once where the payload's first frame raises before
//!   bd; the test pins the exit statuses and bd's run count on both sides.
//!
//! Before `bd` is native-owned (its ownership commit) every case must delegate.
#![cfg(target_os = "linux")]
#![allow(clippy::unwrap_used, clippy::expect_used, clippy::panic)]

mod support;

use std::fs;
use std::io::{BufRead, BufReader, Read};
use std::os::unix::process::ExitStatusExt;
use std::path::{Path, PathBuf};
use std::process::{Child, Command, Stdio};

use beadhive::EXIT_PAYLOAD_UNAVAILABLE;
use rustix::process::{kill_process, test_kill_process, Pid, Signal};

/// The fake bd. `show <fd>` says whether descriptor `<fd>` is open in bd; `list` prints
/// bd's pid, waits for stdin to end and exits 0; `comments <ok|other>` prints the
/// directory bd runs in and exits 0 for `ok`, 1 otherwise.
const FAKE_BD: &str = r#"#!/bin/sh
case "$1" in
show) if [ -e "/proc/$$/fd/$2" ]; then echo "fd $2 open"; else echo "fd $2 closed"; fi ;;
list) echo "$$"; read -r line; exit 0 ;;
comments) echo "bd in $(pwd)"; [ "$2" = ok ] ;;
*) exit 64 ;;
esac
"#;

const HOST: &str = "schema_version: 1\npassthrough:\n  bd_enabled: true\n";

struct World {
    root: PathBuf,
}

impl World {
    fn new(name: &str) -> Self {
        Self::with_host(name, HOST)
    }

    fn with_host(name: &str, host: &str) -> Self {
        let root = std::env::temp_dir().join(format!("bh-native-bd-{name}-{}", std::process::id()));
        let _ = fs::remove_dir_all(&root);
        for dir in ["bh", "home", "bin", "cwd"] {
            fs::create_dir_all(root.join(dir)).unwrap();
        }
        support::writing(|| fs::write(root.join("bh/config.yaml"), host)).unwrap();
        support::write_script(&root.join("bin/bd"), FAKE_BD);
        // The forward-marker probe runs git; nothing else on PATH (so no uv, no payload).
        let git = which("git");
        std::os::unix::fs::symlink(git, root.join("bin/git")).unwrap();
        Self { root }
    }

    /// `program <args>` in this world: a cleared environment that lets the native
    /// passthrough run, stdin a pipe the test holds, stdout and stderr captured.
    fn command(&self, program: &Path, args: &[&str]) -> Command {
        let mut cmd = Command::new(program);
        cmd.env_clear()
            .env("PATH", self.root.join("bin"))
            .env("HOME", self.root.join("home"))
            .env("BH_HOME", self.root.join("bh"))
            .env("BH_SKIP_SETUP_CHECK", "1")
            .env("GIT_WORKSPACE", self.root.join("cwd"))
            .env("LANG", "C.UTF-8")
            .current_dir(self.root.join("cwd"))
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(Stdio::piped())
            .args(args);
        cmd
    }

    /// The environment [`World::command`] gives a child, as pairs.
    fn env(&self) -> Vec<(String, String)> {
        let path = |dir: &str| self.root.join(dir).display().to_string();
        vec![
            ("PATH".into(), path("bin")),
            ("HOME".into(), path("home")),
            ("BH_HOME".into(), path("bh")),
            ("BH_SKIP_SETUP_CHECK".into(), "1".into()),
            ("GIT_WORKSPACE".into(), path("cwd")),
            ("LANG".into(), "C.UTF-8".into()),
        ]
    }

    fn spawn(&self, program: &Path, args: &[&str]) -> Child {
        support::spawning(|| self.command(program, args).spawn()).unwrap()
    }
}

impl Drop for World {
    fn drop(&mut self) {
        let _ = fs::remove_dir_all(&self.root);
    }
}

fn which(name: &str) -> PathBuf {
    let path = std::env::var_os("PATH").unwrap();
    std::env::split_paths(&path)
        .map(|dir| dir.join(name))
        .find(|candidate| candidate.is_file())
        .unwrap_or_else(|| panic!("no {name} on PATH"))
}

fn bh() -> &'static Path {
    Path::new(env!("CARGO_BIN_EXE_bh"))
}

fn owned() -> bool {
    beadhive::catalog::is_native_owned("bd")
}

struct Finished {
    stdout: String,
    stderr: String,
    status: std::process::ExitStatus,
}

impl Finished {
    fn delegated(&self) -> bool {
        self.status.code() == Some(i32::from(EXIT_PAYLOAD_UNAVAILABLE))
            && self.stdout.is_empty()
            && self
                .stderr
                .starts_with("bh: cannot install the Python payload")
    }
}

/// Closes the child's stdin, reads both streams to the end and reaps it.
fn finish(mut child: Child, already: String) -> Finished {
    drop(child.stdin.take());
    let mut stdout = already;
    child
        .stdout
        .take()
        .unwrap()
        .read_to_string(&mut stdout)
        .unwrap();
    let mut stderr = String::new();
    child
        .stderr
        .take()
        .unwrap()
        .read_to_string(&mut stderr)
        .unwrap();
    let status = child.wait().unwrap();
    Finished {
        stdout,
        stderr,
        status,
    }
}

/// Runs `bh bd show <fd>` with `fd` opened by `sh` WITHOUT close-on-exec (`exec N<`), or
/// not opened at all, then `exec`s the shim, so only the shim inherits it.
fn show_with_descriptor(world: &World, fd: u32, open_it: bool) -> Finished {
    let script = if open_it {
        format!("exec {fd}<\"$0\"; exec \"$1\" bd show {fd}")
    } else {
        format!("exec \"$1\" bd show {fd}")
    };
    let bh = bh().to_str().unwrap();
    let child = world.spawn(Path::new("/bin/sh"), &["-c", &script, "/dev/null", bh]);
    finish(child, String::new())
}

#[test]
fn a_descriptor_the_shim_would_pass_on_delegates_so_bd_never_inherits_it() {
    let world = World::new("fds");
    let leaked = show_with_descriptor(&world, 9, true);
    assert!(
        leaked.delegated(),
        "an inheritable fd 9, yet: {:?}",
        leaked.stdout
    );
    let clean = show_with_descriptor(&world, 9, false);
    if owned() {
        assert_eq!(
            (
                clean.stdout.as_str(),
                clean.stderr.as_str(),
                clean.status.code()
            ),
            ("fd 9 closed\n", "", Some(0))
        );
    } else {
        assert!(
            clean.delegated(),
            "not native-owned, yet: {:?}",
            clean.stdout
        );
    }
}

/// Starts `bh bd list` (a fake bd that blocks), through `sh` first when `prelude` is
/// given, and returns the shim with bd's pid, read from bd's first line; `None` when the
/// shim delegated instead.
fn blocked_bd(world: &World, prelude: Option<&str>) -> (Child, Option<Pid>, String) {
    let mut shim = match prelude {
        None => world.spawn(bh(), &["bd", "list"]),
        Some(prelude) => {
            let script = format!("{prelude}; exec \"$0\" bd list");
            world.spawn(
                Path::new("/bin/sh"),
                &["-c", &script, bh().to_str().unwrap()],
            )
        }
    };
    let mut first = String::new();
    BufReader::new(shim.stdout.as_mut().unwrap())
        .read_line(&mut first)
        .unwrap();
    let bd = first.trim().parse().ok().and_then(Pid::from_raw);
    (shim, bd, first)
}

fn shim_pid(shim: &Child) -> Pid {
    Pid::from_raw(i32::try_from(shim.id()).unwrap()).unwrap()
}

/// Whether this test process ignores `signal` (and so the shim inherits the ignore).
fn ignored_here(signal: Signal) -> bool {
    let status = fs::read_to_string("/proc/self/status").unwrap();
    let hex = status
        .lines()
        .find_map(|line| line.strip_prefix("SigIgn:"))
        .unwrap()
        .trim();
    let mask = u64::from_str_radix(hex, 16).unwrap();
    let bit = u32::try_from(signal.as_raw() - 1).unwrap();
    (mask >> bit) & 1 == 1
}

/// Asserts bd is gone (reaped by the shim), killing it first if it was left running.
fn assert_gone(bd: Pid) {
    let alive = test_kill_process(bd).is_ok();
    if alive {
        let _ = kill_process(bd, Signal::KILL);
    }
    assert!(!alive, "bd (pid {bd:?}) outlived the shim");
}

/// Sends `signal` to the shim alone and waits for it. bd's stdin stays open throughout,
/// so bd cannot end by itself, unless the shim ignores `signal`: then it is closed after
/// the signal is sent (the kernel drops an ignored signal as it is sent), bd ends, and
/// the shim exits as bd did. Then checks bd is gone and collects the rest.
fn interrupt(mut shim: Child, bd: Pid, signal: Signal, ignored: bool) -> Finished {
    let stdin = shim.stdin.take();
    kill_process(shim_pid(&shim), signal).unwrap();
    if ignored {
        drop(stdin);
        let status = shim.wait().unwrap();
        assert_gone(bd);
        return Finished {
            status,
            ..finish(shim, String::new())
        };
    }
    let status = shim.wait().unwrap();
    assert_gone(bd);
    drop(stdin);
    Finished {
        status,
        ..finish(shim, String::new())
    }
}

/// Runs `test` on a shim whose fake bd is running, or checks the shim delegated.
fn with_blocked_bd(name: &str, prelude: Option<&str>, test: impl FnOnce(Child, Pid)) {
    let world = World::new(name);
    let (shim, bd, first) = blocked_bd(&world, prelude);
    if let Some(bd) = bd {
        test(shim, bd);
    } else {
        assert!(!owned(), "native-owned, yet bd did not start: {first:?}");
        assert!(finish(shim, first).delegated());
    }
}

/// bd's own exit, which the shim passes on, when the shim ignores the signal.
fn ended_by_itself(done: &Finished) {
    assert_eq!(
        (
            done.status.code(),
            done.stdout.as_str(),
            done.stderr.as_str()
        ),
        (Some(0), "", "")
    );
}

#[test]
fn a_sigterm_to_the_shim_kills_and_reaps_bd_then_the_shim_dies_of_it() {
    let ignored = ignored_here(Signal::TERM);
    with_blocked_bd("sigterm", None, |shim, bd| {
        let done = interrupt(shim, bd, Signal::TERM, ignored);
        if ignored {
            return ended_by_itself(&done);
        }
        assert_eq!(done.status.signal(), Some(15), "{:?}", done.status);
        assert_eq!((done.stdout.as_str(), done.stderr.as_str()), ("", ""));
    });
}

#[test]
fn a_sigint_to_the_shim_kills_and_reaps_bd_and_exits_130() {
    let ignored = ignored_here(Signal::INT);
    with_blocked_bd("sigint", None, |shim, bd| {
        let done = interrupt(shim, bd, Signal::INT, ignored);
        if ignored {
            return ended_by_itself(&done);
        }
        assert_eq!(done.status.code(), Some(130), "{:?}", done.status);
        assert_eq!((done.stdout.as_str(), done.stderr.as_str()), ("", ""));
    });
}

#[test]
fn a_signal_ignored_on_entry_stays_ignored() {
    with_blocked_bd("ignored", Some("trap '' INT"), |shim, bd| {
        ended_by_itself(&interrupt(shim, bd, Signal::INT, true));
    });
}

/// One case of the switch's variables: the host document's `passthrough.bd_enabled`, the
/// variables set, and whether the shim answers (the payload runs bd) or delegates (the
/// payload refuses).
struct SwitchCase {
    name: &'static str,
    enabled: bool,
    env: &'static [(&'static str, &'static str)],
    native: bool,
}

const fn case(
    name: &'static str,
    enabled: bool,
    env: &'static [(&'static str, &'static str)],
    native: bool,
) -> SwitchCase {
    SwitchCase {
        name,
        enabled,
        env,
        native,
    }
}

fn switch_cases() -> Vec<SwitchCase> {
    vec![
        case("off", false, &[], false),
        case("on", true, &[], true),
        case(
            "pass-enabled-over-off",
            false,
            &[("BH_BD_PASS_ENABLED", "1")],
            true,
        ),
        case(
            "pass-disabled-over-on",
            true,
            &[("BH_BD_PASS_ENABLED", "0")],
            false,
        ),
        case(
            "pass-word-over-off",
            false,
            &[("BH_BD_PASS_ENABLED", " Yes ")],
            true,
        ),
        case(
            "pass-junk-over-on",
            true,
            &[("BH_BD_PASS_ENABLED", "maybe")],
            false,
        ),
        case("debug-over-off", false, &[("BH_DEBUG", "1")], true),
        case("debug-false-over-off", false, &[("BH_DEBUG", "0")], false),
        case(
            "debug-over-pass-disabled",
            false,
            &[("BH_DEBUG", "on"), ("BH_BD_PASS_ENABLED", "0")],
            true,
        ),
        case("dev-seat", true, &[("BH_DEV", "dev/x")], true),
        case("controller-seat", true, &[("BH_DEV", "ctrl/watch")], true),
        case("dev-seat-over-off", false, &[("BH_DEV", "dev/x")], false),
        case(
            "durable-cache-dir",
            true,
            &[("BH_DURABLE_CACHE_DIR", "/nonexistent/planted-cache")],
            true,
        ),
    ]
}

fn checkout_root() -> Option<PathBuf> {
    let root = Path::new(env!("CARGO_MANIFEST_DIR")).join("../..");
    let manifest = fs::read_to_string(root.join("Cargo.toml")).ok()?;
    let is_workspace = manifest.contains("[workspace]") && manifest.contains("crates/beadhive");
    is_workspace.then(|| root.canonicalize().unwrap())
}

/// `bh bd show 9` on the payload, one run per world, each with exactly that world's
/// environment: `(stdout, stderr, exit)` in case order.
fn payload_runs(
    root: &Path,
    worlds: &[(World, Vec<(String, String)>)],
) -> Vec<(String, String, i32)> {
    let runs: Vec<PayloadRun<'_>> = worlds
        .iter()
        .map(|(world, env)| (world, env.clone(), vec!["bd", "show", "9"]))
        .collect();
    payload_runs_of(root, &runs)
}

/// One payload run: the world (its `cwd` is the working directory), the whole
/// environment, and the argv after `bh`.
type PayloadRun<'w> = (&'w World, Vec<(String, String)>, Vec<&'w str>);

/// The payload helper's scratch directories: one per call, since the parity tests run
/// side by side in this process.
static PAYLOAD_CALLS: std::sync::atomic::AtomicUsize = std::sync::atomic::AtomicUsize::new(0);

/// `bh <args>` on the payload, one run per world, each with exactly the environment
/// given: `(stdout, stderr, exit)` in case order.
fn payload_runs_of(root: &Path, runs: &[PayloadRun<'_>]) -> Vec<(String, String, i32)> {
    payload_runs_to(root, runs, &vec![None; runs.len()])
}

/// [`payload_runs_of`], each run's stdout `"full"` (`/dev/full`) or `"epipe"` (a pipe
/// whose read end is closed) instead of captured where `stdouts` names one; that run's
/// stdout is then `""`.
fn payload_runs_to(
    root: &Path,
    runs: &[PayloadRun<'_>],
    stdouts: &[Option<&str>],
) -> Vec<(String, String, i32)> {
    assert_eq!(runs.len(), stdouts.len());
    let spec: Vec<serde_json::Value> = runs
        .iter()
        .zip(stdouts)
        .map(|((world, env, args), stdout)| {
            serde_json::json!({
                "args": args,
                "env": env.iter().cloned().collect::<std::collections::BTreeMap<_, _>>(),
                "cwd": world.root.join("cwd").display().to_string(),
                "stdout": stdout,
            })
        })
        .collect();
    let call = PAYLOAD_CALLS.fetch_add(1, std::sync::atomic::Ordering::Relaxed);
    let base = std::env::temp_dir().join(format!(
        "bh-native-bd-payload-{}-{call}",
        std::process::id()
    ));
    fs::create_dir_all(&base).unwrap();
    let spec_path = base.join("cases.json");
    support::writing(|| fs::write(&spec_path, serde_json::to_string(&spec).unwrap())).unwrap();
    let out = support::spawning(|| {
        Command::new("uv")
            .args(["run", "--locked", "--offline", "python"])
            .arg(root.join("crates/beadhive/tests/fixtures/config_parity.py"))
            .arg(&spec_path)
            .current_dir(root)
            .stdin(Stdio::null())
            .output()
    })
    .unwrap_or_else(|err| {
        panic!("cannot start uv ({err}): the parity check cannot run, which fails")
    });
    let _ = fs::remove_dir_all(&base);
    assert!(
        out.status.success(),
        "the payload helper failed ({}): {}",
        out.status,
        String::from_utf8_lossy(&out.stderr)
    );
    let results: Vec<serde_json::Value> = serde_json::from_slice(&out.stdout).unwrap();
    assert_eq!(
        results.len(),
        runs.len(),
        "the helper answered a different number of cases"
    );
    results
        .iter()
        .map(|r| {
            (
                r["stdout"].as_str().unwrap().to_string(),
                r["stderr"].as_str().unwrap().to_string(),
                i32::try_from(r["code"].as_i64().unwrap()).unwrap(),
            )
        })
        .collect()
}

#[test]
fn the_switch_variables_answer_as_the_payload_does_or_delegate_where_it_refuses() {
    let Some(root) = checkout_root() else {
        eprintln!("SKIPPED: not in a repository checkout; the payload parity runs from the workspace only");
        return;
    };
    let cases = switch_cases();
    let worlds: Vec<(World, Vec<(String, String)>)> = cases
        .iter()
        .map(|case| {
            let host = format!(
                "schema_version: 1\npassthrough:\n  bd_enabled: {}\n",
                case.enabled
            );
            let world = World::with_host(&format!("switch-{}", case.name), &host);
            let mut env = world.env();
            env.extend(
                case.env
                    .iter()
                    .map(|(k, v)| ((*k).to_string(), (*v).to_string())),
            );
            (world, env)
        })
        .collect();
    let python = payload_runs(&root, &worlds);
    let mut problems = Vec::new();
    for ((case, (world, _)), py) in cases.iter().zip(&worlds).zip(&python) {
        let mut cmd = world.command(bh(), &["bd", "show", "9"]);
        cmd.envs(case.env.iter().copied()).stdin(Stdio::null());
        let child = support::spawning(|| cmd.spawn()).unwrap();
        let rs = finish(child, String::new());
        let name = case.name;
        if !owned() || !case.native {
            if !rs.delegated() {
                problems.push(format!(
                    "{name}: expected a delegation, got {:?}",
                    rs.stdout
                ));
            }
            if case.native == (py.2 != 0) {
                problems.push(format!(
                    "{name}: the payload's answer is not the expected kind: {py:?}"
                ));
            }
            continue;
        }
        let got = (
            rs.stdout.clone(),
            rs.stderr.clone(),
            rs.status.code().unwrap_or(-1),
        );
        if &got != py {
            problems.push(format!("{name}: native {got:?} != python {py:?}"));
        }
    }
    assert!(
        problems.is_empty(),
        "{} problems:\n{}",
        problems.len(),
        problems.join("\n")
    );
}

/// A host document registering `fx` (`github/o/r`), and `nc` (`github/o/gone`, never
/// checked out) when `fleet`.
fn routed_host(fleet: bool) -> String {
    let mut host = String::from(
        "schema_version: 1\npassthrough:\n  bd_enabled: true\nmanaged_repos:\n\
         - provider: github\n  org: o\n  repo: r\n  prefix: fx\n",
    );
    if fleet {
        host.push_str("- provider: github\n  org: o\n  repo: gone\n  prefix: nc\n");
    }
    host
}

/// A world whose workspace (`cwd`) holds the `fx` checkout `github/o/r` (a plain
/// directory: bd is the fake).
fn routed_world(name: &str, fleet: bool) -> World {
    let world = World::with_host(name, &routed_host(fleet));
    fs::create_dir_all(world.root.join("cwd/github/o/r")).unwrap();
    world
}

/// `text` with this world's root (as given and resolved) replaced by `<WORLD>`.
fn scrubbed(world: &World, text: &str) -> String {
    let real = world.root.canonicalize().unwrap();
    text.replace(&real.display().to_string(), "<WORLD>")
        .replace(&world.root.display().to_string(), "<WORLD>")
}

/// The world's metadata cache, scrubbed, or `None` when there is none.
fn metadata_cache(world: &World) -> Option<String> {
    let text = fs::read_to_string(world.root.join("bh/cache/metadata.json")).ok()?;
    Some(scrubbed(world, &text))
}

#[test]
fn routed_reads_answer_as_the_payload_does_or_delegate_where_it_refuses() {
    let Some(root) = checkout_root() else {
        eprintln!("SKIPPED: not in a repository checkout; the payload parity runs from the workspace only");
        return;
    };
    // (name, fleet host, args, answered natively)
    let cases: [(&str, bool, &[&str], bool); 6] = [
        (
            "hive",
            false,
            &["--hive", "fx", "bd", "comments", "ok"],
            true,
        ),
        (
            "triplet",
            false,
            &["--hive=github/o/r", "bd", "comments", "ok"],
            true,
        ),
        (
            "hive-fails",
            false,
            &["--hive", "r", "bd", "comments", "no"],
            true,
        ),
        ("fleet", true, &["-a", "bd", "comments", "ok"], true),
        (
            "fleet-fails",
            true,
            &["--all", "bd", "comments", "no"],
            true,
        ),
        (
            "unknown-hive",
            true,
            &["--hive", "nope", "bd", "comments", "ok"],
            false,
        ),
    ];
    // Separate worlds for each side: the runs write the metadata cache.
    let pairs: Vec<(World, World)> = cases
        .iter()
        .map(|(name, fleet, _, _)| {
            (
                routed_world(&format!("route-py-{name}"), *fleet),
                routed_world(&format!("route-rs-{name}"), *fleet),
            )
        })
        .collect();
    let runs: Vec<PayloadRun<'_>> = cases
        .iter()
        .zip(&pairs)
        .map(|((_, _, args, _), (py, _))| (py, py.env(), args.to_vec()))
        .collect();
    let python = payload_runs_of(&root, &runs);
    let mut problems = Vec::new();
    for (((name, fleet, args, native), (py_world, rs_world)), py) in
        cases.iter().zip(&pairs).zip(&python)
    {
        let mut cmd = rs_world.command(bh(), args);
        cmd.stdin(Stdio::null());
        let rs = finish(support::spawning(|| cmd.spawn()).unwrap(), String::new());
        if !native {
            if !rs.delegated() {
                problems.push(format!(
                    "{name}: expected a delegation, got {:?}",
                    rs.stdout
                ));
            }
            if py.2 == 0 {
                problems.push(format!("{name}: the payload did not refuse: {py:?}"));
            }
            continue;
        }
        let got = (
            scrubbed(rs_world, &rs.stdout),
            scrubbed(rs_world, &rs.stderr),
            rs.status.code().unwrap_or(-1),
        );
        let want = (scrubbed(py_world, &py.0), scrubbed(py_world, &py.1), py.2);
        if got != want {
            problems.push(format!("{name}: native {got:?} != python {want:?}"));
        }
        // A fleet run empties the cache on both sides; one hive leaves the native side's
        // alone (the payload's background reload races its exit, see ops/bd/route.rs).
        if *fleet {
            let (py_cache, rs_cache) = (metadata_cache(py_world), metadata_cache(rs_world));
            if py_cache.is_none() || py_cache != rs_cache {
                problems.push(format!("{name}: cache {rs_cache:?} != python {py_cache:?}"));
            }
        } else if metadata_cache(rs_world).is_some() {
            problems.push(format!("{name}: one routed hive wrote the native cache"));
        }
    }
    assert!(
        problems.is_empty(),
        "{} problems:\n{}",
        problems.len(),
        problems.join("\n")
    );
}

#[test]
fn a_cached_record_of_the_routed_hive_delegates() {
    let world = routed_world("route-cached", false);
    let real = world.root.join("cwd").canonicalize().unwrap();
    let record: serde_json::Map<String, serde_json::Value> = [
        "git_head",
        "git_mtime",
        "measured_at",
        "category",
        "has_origin",
        "stash_count",
        "disk_bytes",
        "commit_count",
        "age_days",
        "last_commit",
    ]
    .iter()
    .map(|f| ((*f).to_string(), serde_json::Value::Null))
    .collect();
    let cache = serde_json::json!({
        "version": 1,
        "workspace_root": real.display().to_string(),
        "repos": {"github/o/r": record},
    });
    fs::create_dir_all(world.root.join("bh/cache")).unwrap();
    support::writing(|| fs::write(world.root.join("bh/cache/metadata.json"), cache.to_string()))
        .unwrap();
    let mut cmd = world.command(bh(), &["--hive", "fx", "bd", "comments", "ok"]);
    cmd.stdin(Stdio::null());
    let done = finish(support::spawning(|| cmd.spawn()).unwrap(), String::new());
    assert!(done.delegated(), "{:?}", done.stdout);
}

#[test]
fn a_sigint_mid_fan_out_kills_bd_runs_no_further_hive_and_empties_the_cache() {
    if ignored_here(Signal::INT) {
        eprintln!("SKIPPED: SIGINT is ignored here, so the shim inherits the ignore");
        return;
    }
    let host = format!(
        "{}- provider: github\n  org: o\n  repo: s\n  prefix: fy\n",
        routed_host(false)
    );
    let world = World::with_host("route-sigint", &host);
    for repo in ["r", "s"] {
        fs::create_dir_all(world.root.join("cwd/github/o").join(repo)).unwrap();
    }
    let mut shim = world.spawn(bh(), &["-a", "bd", "list"]);
    let mut out = BufReader::new(shim.stdout.take().unwrap());
    let (mut frame, mut pid) = (String::new(), String::new());
    out.read_line(&mut frame).unwrap();
    assert!(frame.starts_with("=== fx  "), "{frame:?}");
    out.read_line(&mut pid).unwrap();
    let bd = pid.trim().parse().ok().and_then(Pid::from_raw).unwrap();
    let stdin = shim.stdin.take();
    kill_process(shim_pid(&shim), Signal::INT).unwrap();
    let status = shim.wait().unwrap();
    assert_gone(bd);
    drop(stdin);
    let mut rest = String::new();
    out.read_to_string(&mut rest).unwrap();
    assert_eq!((status.code(), rest.as_str()), (Some(130), ""));
    let cache = metadata_cache(&world).expect("the payload's finally empties the cache");
    assert!(cache.contains("\"repos\": {}"), "{cache}");
}

/// A routed world whose fake bd first appends a line to `<world>/bd-runs`.
fn counting_world(name: &str) -> World {
    let world = routed_world(name, false);
    let count = format!(
        "#!/bin/sh\necho run >> '{}'\n",
        world.root.join("bd-runs").display()
    );
    support::write_script(
        &world.root.join("bin/bd"),
        &FAKE_BD.replacen("#!/bin/sh\n", &count, 1),
    );
    world
}

/// How many times the world's fake bd started.
fn bd_runs(world: &World) -> usize {
    fs::read_to_string(world.root.join("bd-runs")).map_or(0, |runs| runs.lines().count())
}

/// The native shim's stdout for `target`: `/dev/full`, or a pipe whose read end is
/// closed.
fn unwritable(target: &str) -> Stdio {
    match target {
        "full" => Stdio::from(
            fs::OpenOptions::new()
                .write(true)
                .open("/dev/full")
                .unwrap(),
        ),
        "epipe" => {
            let (reader, writer) = std::io::pipe().unwrap();
            drop(reader);
            Stdio::from(writer)
        }
        other => panic!("unknown stdout target {other}"),
    }
}

/// bh-6f57nv, UNRESOLVED (needs operator acceptance; `docs/NATIVE.md`, residuals): with
/// stdout unwritable, the routed passthrough runs bd where the payload does not. Python's
/// `typer.echo` of the first frame (`route.fan_out`) raises before its runner starts bd:
/// on `/dev/full` exit 120 with its `OSError` report on stderr, on a closed pipe exit 1,
/// and bd never runs. The native fan-out's `echo` (`ops/bd/route.rs`) drops the write
/// error, so bd runs once: on `/dev/full` bd succeeds and the summary exits 0; on a
/// closed pipe bd dies of SIGPIPE writing its own line, and the summary exits 1. This
/// pins that difference exactly; the deferred follow-up (delegate on a frame write that
/// fails before any byte and before any bd, stop the fan-out after one) turns it into a
/// match.
#[test]
fn an_unwritable_stdout_still_runs_routed_bd_where_the_payload_raises_first() {
    let Some(root) = checkout_root() else {
        eprintln!("SKIPPED: not in a repository checkout; the payload parity runs from the workspace only");
        return;
    };
    // (name, args, stdout target, native exit, Python exit)
    let cases: [(&str, &[&str], &str, i32, i32); 4] = [
        (
            "hive-full",
            &["--hive", "fx", "bd", "comments", "ok"],
            "full",
            0,
            120,
        ),
        (
            "hive-epipe",
            &["--hive", "fx", "bd", "comments", "ok"],
            "epipe",
            1,
            1,
        ),
        (
            "fleet-full",
            &["-a", "bd", "comments", "ok"],
            "full",
            0,
            120,
        ),
        (
            "fleet-epipe",
            &["-a", "bd", "comments", "ok"],
            "epipe",
            1,
            1,
        ),
    ];
    let pairs: Vec<(World, World)> = cases
        .iter()
        .map(|(name, ..)| {
            (
                counting_world(&format!("unwritable-py-{name}")),
                counting_world(&format!("unwritable-rs-{name}")),
            )
        })
        .collect();
    let runs: Vec<PayloadRun<'_>> = cases
        .iter()
        .zip(&pairs)
        .map(|((_, args, ..), (py, _))| (py, py.env(), args.to_vec()))
        .collect();
    let targets: Vec<Option<&str>> = cases.iter().map(|case| Some(case.2)).collect();
    let python = payload_runs_to(&root, &runs, &targets);
    let mut problems = Vec::new();
    for (((name, args, target, native_exit, python_exit), (py_world, rs_world)), py) in
        cases.iter().zip(&pairs).zip(python)
    {
        let (_, py_stderr, py_code) = py;
        let mut cmd = rs_world.command(bh(), args);
        cmd.stdin(Stdio::null()).stdout(unwritable(target));
        let rs = support::spawning(|| cmd.output()).unwrap();
        let rs_stderr = String::from_utf8_lossy(&rs.stderr);
        if !owned() {
            if rs.status.code() != Some(i32::from(EXIT_PAYLOAD_UNAVAILABLE)) {
                problems.push(format!(
                    "{name}: expected a delegation, got {:?}",
                    rs.status
                ));
            }
            continue;
        }
        let got = (rs.status.code(), bd_runs(rs_world));
        if got != (Some(*native_exit), 1) {
            problems.push(format!("{name}: native (exit, bd runs) {got:?}"));
        }
        let want = (py_code, bd_runs(py_world));
        if want != (*python_exit, 0) {
            problems.push(format!("{name}: Python (exit, bd runs) {want:?}"));
        }
        // On /dev/full Python reports the error (its event, the `✗` line, the interpreter's
        // exit lines); native reports nothing of its own (bd's shell may complain). On a
        // closed pipe neither writes to stderr.
        let reported = "\u{2717} OSError: [Errno 28] No space left on device\n";
        let (py_ok, rs_ok) = if *target == "full" {
            (
                py_stderr.contains(reported),
                !rs_stderr.contains('\u{2717}'),
            )
        } else {
            (py_stderr.is_empty(), rs_stderr.is_empty())
        };
        if !(py_ok && rs_ok) {
            problems.push(format!(
                "{name}: stderr native {rs_stderr:?}, Python {py_stderr:?}"
            ));
        }
    }
    assert!(
        problems.is_empty(),
        "{} problems:\n{}",
        problems.len(),
        problems.join("\n")
    );
}
