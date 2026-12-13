//! The payload install as an operator meets it, through the real binary: a cold install
//! into `$BH_HOME/payload/<version>/`, a warm run that starts no Python, the four
//! refusals and their exit codes, two concurrent first runs serialized on the lock, and
//! the debug build's editable-checkout override. uv and the payload are the fakes from
//! `support` (no network); Python starts are counted by the fake python's log, not timed.
#![cfg(unix)]
#![allow(clippy::unwrap_used, clippy::expect_used, clippy::panic)]

mod support;

use std::fs;
use std::io::{BufRead, BufReader, Write};
use std::process::Stdio;
use std::sync::mpsc;
use std::time::Duration;

use beadhive::{Refusal, DEPRECATED_WIRE_RELEASES, PACKAGE_VERSION, PYTHON_MINOR, WIRE_RELEASE};
use support::{spawning, stderr, stdout, write_script, Fixture};

#[test]
fn a_cold_install_builds_the_pinned_environment_and_stamps_it() {
    let fx = Fixture::new("cold");
    let out = fx.run("bh", &["hive", "ready"], &[], "");
    assert_eq!(out.status.code(), Some(0), "{}", stderr(&out));
    assert_eq!(stdout(&out), "payload bh 2\narg:hive\narg:ready\nstdin:\n");

    let env = fx.env_dir();
    let calls = fx.uv_calls();
    let [venv, pip] = calls.as_slice() else {
        panic!("two uv calls expected: {calls:?}");
    };
    assert!(
        venv.starts_with("venv ")
            && venv.contains(&format!("--python {PYTHON_MINOR} "))
            && venv.ends_with(&env.display().to_string()),
        "{venv}"
    );
    assert!(
        pip.starts_with("pip install ") && pip.ends_with(&format!(" beadhive=={PACKAGE_VERSION}")),
        "{pip}"
    );
    // The first run after an install asks the payload itself, once.
    assert_eq!(fx.python_starts(), vec!["-I -c"]);

    let stamp = fx.stamp();
    for line in [
        "format=1".to_string(),
        format!("package={PACKAGE_VERSION}"),
        format!("wire={WIRE_RELEASE}"),
        format!("python={PYTHON_MINOR}"),
        format!("record=lib/python3.12/site-packages/beadhive-{PACKAGE_VERSION}.dist-info/RECORD"),
    ] {
        assert!(stamp.lines().any(|l| l == line), "{line} in\n{stamp}");
    }
    assert!(stamp.lines().any(|l| l.starts_with("hash=sha256:")));
    assert!(!fx.marker().exists());
    assert!(!env.join(".installing").exists());
}

#[test]
fn a_warm_run_starts_no_python() {
    let fx = Fixture::new("warm");
    fx.run("bh", &[], &[], "");
    assert_eq!(fx.python_starts().len(), 1);
    for name in ["bh", "bh-mcp", "beadlog"] {
        // `BH_NATIVE=0`: the shim answers a bare `bh --version` itself otherwise (bh-ormz3p).
        let out = fx.run(name, &["--version"], &[("BH_NATIVE", "0")], "");
        assert_eq!(out.status.code(), Some(0));
        assert!(stdout(&out).starts_with(&format!("payload {name} 1\n")));
    }
    assert_eq!(fx.python_starts().len(), 1, "warm runs probed Python");
    assert_eq!(fx.uv_calls().len(), 2, "warm runs called uv");
    // Each run was the payload's own python running a module, never a console script.
    assert_eq!(
        fx.module_runs(),
        [
            "beadhive",
            "beadhive",
            "beadhive.bootstrap.mcp",
            "beadlog_sources.cli"
        ]
    );
    assert_eq!(fx.console_script_runs(), Vec::<String>::new());
}

/// Runs the shim on an installed fixture and checks the refusal: its code, both sides
/// named, the repair, and that the payload never ran.
fn assert_refused(fx: &Fixture, refusal: Refusal, payload_side: &str) {
    // Neither BH_NATIVE=0 nor the old bin-dir variable gets past the check.
    let stub_dir = fx.env_dir().join("bin");
    let ran = fx.module_runs().len();
    let out = fx.run(
        "bh",
        &["--version"],
        &[
            ("BH_NATIVE", "0"),
            ("BH_PAYLOAD_BIN_DIR", stub_dir.to_str().unwrap()),
        ],
        "",
    );
    let err = stderr(&out);
    assert_eq!(
        out.status.code(),
        Some(i32::from(refusal.exit_code())),
        "{err}"
    );
    assert_eq!(stdout(&out), "", "the payload must not run");
    assert_eq!(fx.module_runs().len(), ran, "the payload must not run");
    assert!(err.contains("refusing to run the Python payload"), "{err}");
    assert!(
        err.contains(&format!(
            "beadhive {PACKAGE_VERSION}, wire release {WIRE_RELEASE}"
        )),
        "{err}"
    );
    assert!(err.contains(payload_side), "{err}");
    assert!(err.contains("repair:      rm -rf '"), "{err}");
}

fn installed(name: &str) -> Fixture {
    let fx = Fixture::new(name);
    let out = fx.run("bh", &[], &[], "");
    assert_eq!(out.status.code(), Some(0), "{}", stderr(&out));
    fx
}

#[test]
fn refusal_1_package_mismatch_exits_70() {
    let fx = installed("refuse-package");
    fx.edit_stamp("package", "0.0.1");
    assert_refused(&fx, Refusal::PackageMismatch, "beadhive 0.0.1");
    assert_eq!(Refusal::PackageMismatch.exit_code(), 70);

    // On a cold install the payload's own answer is what is refused.
    let cold = Fixture::new("refuse-package-cold");
    let out = cold.run("bh", &[], &[("FAKE_REPORT_PACKAGE", "0.0.2")], "");
    assert_eq!(out.status.code(), Some(70), "{}", stderr(&out));
    assert!(stderr(&out).contains("beadhive 0.0.2"));
    assert!(stderr(&out).contains("as it reports"));
    assert_eq!(stdout(&out), "");
}

#[test]
fn refusal_2_wire_mismatch_exits_71() {
    let fx = installed("refuse-wire");
    fx.edit_stamp("wire", "999.0.0");
    assert_refused(&fx, Refusal::WireMismatch, "wire release 999.0.0");
    assert_eq!(Refusal::WireMismatch.exit_code(), 71);
}

#[test]
fn refusal_3_deprecated_wire_release_exits_72() {
    let deprecated = DEPRECATED_WIRE_RELEASES
        .first()
        .expect("the embedded index marks releases deprecated");
    let fx = installed("refuse-deprecated");
    fx.edit_stamp("wire", deprecated);
    assert_refused(
        &fx,
        Refusal::DeprecatedWire,
        &format!("wire release {deprecated} (deprecated)"),
    );
    assert_eq!(Refusal::DeprecatedWire.exit_code(), 72);
}

#[test]
fn refusal_4_no_stamp_and_a_payload_that_cannot_report_exits_73() {
    let fx = installed("refuse-unverifiable");
    fs::remove_file(fx.env_dir().join(".bh-stamp")).unwrap();
    write_script(
        &fx.env_dir().join("bin").join("python"),
        "#!/bin/sh\necho \"ModuleNotFoundError: No module named 'beadhive'\" >&2\nexit 1\n",
    );
    assert_refused(&fx, Refusal::Unverifiable, "ModuleNotFoundError");
    assert_eq!(Refusal::Unverifiable.exit_code(), 73);
}

#[test]
fn an_unstamped_environment_whose_payload_vouches_is_restamped() {
    let fx = installed("restamp");
    fs::remove_file(fx.env_dir().join(".bh-stamp")).unwrap();
    let out = fx.run("bh", &[], &[], "");
    assert_eq!(out.status.code(), Some(0), "{}", stderr(&out));
    assert_eq!(fx.python_starts().len(), 2);
    assert_eq!(fx.uv_calls().len(), 2, "not reinstalled");
    fx.run("bh", &[], &[], "");
    assert_eq!(fx.python_starts().len(), 2, "warm again");
}

#[test]
fn two_concurrent_first_runs_serialize_on_the_lock_into_one_environment() {
    // A SessionStart hook and a session starting together. The fake uv blocks its install
    // on a FIFO, so whichever run takes the lock first is held inside the install until the
    // other has announced that it is waiting on the lock; only then is the install released.
    // No sleeps: the FIFO and the "waiting" line are the coordination.
    let fx = Fixture::new("concurrent");
    let gate = fx.root.join("gate");
    Fixture::mkfifo(&gate);

    let (tx, rx) = mpsc::channel::<(usize, String)>();
    let mut children = Vec::new();
    let mut readers = Vec::new();
    for (i, name) in ["bh", "bh-mcp"].into_iter().enumerate() {
        let mut cmd = fx.command(name);
        cmd.env("FAKE_UV_GATE", &gate)
            .stdin(Stdio::null())
            .stdout(Stdio::piped())
            .stderr(Stdio::piped());
        let mut child = spawning(|| cmd.spawn()).unwrap();
        let err = child.stderr.take().unwrap();
        let tx = tx.clone();
        readers.push(std::thread::spawn(move || {
            for line in BufReader::new(err).lines().map_while(Result::ok) {
                let _ = tx.send((i, line));
            }
        }));
        children.push(child);
    }
    drop(tx);

    let mut lines = Vec::new();
    let waiter = loop {
        // A watchdog only, so a regression fails instead of hanging; passing never waits on it.
        match rx.recv_timeout(Duration::from_mins(5)) {
            Ok((i, line)) => {
                let waiting = line.contains("waiting for another bh to finish installing");
                lines.push((i, line));
                if waiting {
                    break i;
                }
            }
            Err(e) => {
                // Release a held install so no child is left blocked, then fail.
                let gate = gate.clone();
                let _release =
                    std::thread::spawn(move || fs::OpenOptions::new().write(true).open(gate));
                panic!("no run waited on the lock ({e}); stderr so far: {lines:?}");
            }
        }
    };
    // Release the install.
    writeln!(fs::OpenOptions::new().write(true).open(&gate).unwrap()).unwrap();

    let outs: Vec<_> = children
        .into_iter()
        .map(|c| c.wait_with_output().unwrap())
        .collect();
    for reader in readers {
        reader.join().unwrap();
    }
    lines.extend(rx.iter());
    for (i, (out, name)) in outs.iter().zip(["bh", "bh-mcp"]).enumerate() {
        assert_eq!(out.status.code(), Some(0), "run {i}: {lines:?}");
        assert!(stdout(out).starts_with(&format!("payload {name} 0\n")));
    }
    let installer = 1 - waiter;
    assert!(lines
        .iter()
        .any(|(i, l)| *i == installer && l.contains("installing the Python payload")));
    assert!(!lines
        .iter()
        .any(|(i, l)| *i == waiter && l.contains("installing the Python payload")));

    // One environment: one venv, one install, one probe; the waiter found it stamped.
    let calls = fx.uv_calls();
    assert_eq!(
        calls.iter().filter(|c| c.starts_with("venv ")).count(),
        1,
        "{calls:?}"
    );
    assert_eq!(
        calls.iter().filter(|c| c.starts_with("pip ")).count(),
        1,
        "{calls:?}"
    );
    assert_eq!(fx.python_starts().len(), 1);
    assert!(fx.stamp().contains(&format!("package={PACKAGE_VERSION}")));
}

#[cfg(debug_assertions)]
#[test]
fn a_debug_build_runs_an_editable_checkout_and_still_checks_it() {
    use beadhive::{DEV_CHECKOUT_VAR, HAS_DEV_CHECKOUT_OVERRIDE};
    const _: () = assert!(HAS_DEV_CHECKOUT_OVERRIDE);

    let fx = Fixture::new("devcheckout");
    let checkout = fx.root.join("checkout");
    fx.fake_install(&checkout.join(".venv"), PACKAGE_VERSION, &[]);
    let starts = fx.python_starts().len();
    for _ in 0..2 {
        let out = fx.run(
            "bh",
            &["x"],
            &[(DEV_CHECKOUT_VAR, checkout.to_str().unwrap())],
            "",
        );
        assert_eq!(out.status.code(), Some(0), "{}", stderr(&out));
        assert_eq!(stdout(&out), "payload bh 1\narg:x\nstdin:\n");
    }
    // Asked every run (never stamped, never skipped); nothing installed under BH_HOME.
    assert_eq!(fx.python_starts().len(), starts + 2);
    assert!(!fx.home.join("payload").exists());

    // A checkout at another version is refused, exactly as an installed payload would be.
    let stale = fx.root.join("stale");
    fx.fake_install(
        &stale.join(".venv"),
        "0.0.3",
        &[("FAKE_REPORT_PACKAGE", "0.0.3")],
    );
    let out = fx.run(
        "bh",
        &[],
        &[(DEV_CHECKOUT_VAR, stale.to_str().unwrap())],
        "",
    );
    assert_eq!(out.status.code(), Some(70), "{}", stderr(&out));
    assert!(stderr(&out).contains("bring the checkout to the shim's commit"));
    assert_eq!(stdout(&out), "");
}

#[cfg(not(debug_assertions))]
#[test]
fn a_release_build_has_no_checkout_override() {
    const _: () = assert!(!beadhive::HAS_DEV_CHECKOUT_OVERRIDE);
    let fx = Fixture::new("relcheckout");
    let stale = fx.root.join("stale");
    fx.fake_install(
        &stale.join(".venv"),
        "0.0.3",
        &[("FAKE_REPORT_PACKAGE", "0.0.3")],
    );
    let out = fx.run(
        "bh",
        &[],
        &[("BH_SHIM_DEV_CHECKOUT", stale.to_str().unwrap())],
        "",
    );
    // Ignored: the shim installs and runs its own environment.
    assert_eq!(out.status.code(), Some(0), "{}", stderr(&out));
    assert!(fx.env_dir().join(".bh-stamp").is_file());
}

#[test]
fn an_environment_with_no_marker_no_stamp_and_no_interpreter_is_reinstalled() {
    let fx = installed("no-interpreter");
    fs::remove_file(fx.env_dir().join(".bh-stamp")).unwrap();
    fs::remove_file(fx.env_dir().join("bin").join("python")).unwrap();
    let out = fx.run("bh", &[], &[], "");
    assert_eq!(out.status.code(), Some(0), "{}", stderr(&out));
    let pips = fx
        .uv_calls()
        .iter()
        .filter(|c| c.starts_with("pip "))
        .count();
    assert_eq!(pips, 2, "reinstalled, not refused 73");
}

#[test]
fn a_shim_killed_mid_install_holds_the_lock_until_its_uv_exits() {
    // Killing only the shim (the hook's parent gave up, say) leaves its uv running. The
    // next run must wait for that uv, not wipe the directory under it, then rebuild.
    // Coordination is two FIFOs and the "waiting" line; nothing is timed.
    let fx = Fixture::new("killed");
    let (gate, entered) = (fx.root.join("gate"), fx.root.join("entered"));
    Fixture::mkfifo(&gate);
    Fixture::mkfifo(&entered);
    let release = |gate: std::path::PathBuf| {
        std::thread::spawn(move || {
            let _ = writeln!(fs::OpenOptions::new().write(true).open(gate).unwrap());
        })
    };
    // A watchdog only, so a regression fails instead of hanging; passing never waits on it.
    let watchdog = Duration::from_mins(5);

    let mut first = fx.command("bh");
    first
        .env("FAKE_UV_GATE", &gate)
        .env("FAKE_UV_ENTERED", &entered)
        .stdin(Stdio::null())
        .stdout(Stdio::null())
        .stderr(Stdio::null());
    let mut first = spawning(|| first.spawn()).unwrap();

    // Opening `entered` for reading returns once the fake uv opens it inside pip install.
    let (tx, rx) = mpsc::channel();
    let entered_reader = entered.clone();
    std::thread::spawn(move || {
        let mut line = String::new();
        let _ = BufReader::new(fs::File::open(entered_reader).unwrap()).read_line(&mut line);
        let _ = tx.send(line);
    });
    if rx.recv_timeout(watchdog).is_err() {
        let _ = first.kill();
        panic!("the first run never reached uv pip install");
    }
    // Kill the shim only: a pid this test started. Its uv is orphaned, still in the install.
    first.kill().unwrap();
    first.wait().unwrap();
    assert!(fx.marker().exists(), "the killed install left its marker");

    let mut second = fx.command("bh");
    second
        .stdin(Stdio::null())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped());
    let mut second = spawning(|| second.spawn()).unwrap();
    let err = second.stderr.take().unwrap();
    let (tx, rx) = mpsc::channel::<String>();
    let reader = std::thread::spawn(move || {
        for line in BufReader::new(err).lines().map_while(Result::ok) {
            let _ = tx.send(line);
        }
    });
    let mut lines = Vec::new();
    loop {
        match rx.recv_timeout(watchdog) {
            Ok(line) => {
                let waiting = line.contains("waiting for another bh to finish installing");
                lines.push(line);
                if waiting {
                    break;
                }
            }
            Err(e) => {
                release(gate.clone());
                panic!("the second run did not wait for the orphaned uv ({e}): {lines:?}");
            }
        }
    }
    // Let the orphaned uv finish; only then is the lock free.
    release(gate.clone()).join().unwrap();

    let out = second.wait_with_output().unwrap();
    reader.join().unwrap();
    lines.extend(rx.iter());
    assert_eq!(out.status.code(), Some(0), "{lines:?}");
    assert!(stdout(&out).starts_with("payload bh 0\n"));
    assert!(!lines.iter().any(|l| l.contains("os error")), "{lines:?}");
    let pips = fx
        .uv_calls()
        .iter()
        .filter(|c| c.starts_with("pip "))
        .count();
    assert_eq!(pips, 2, "the orphaned install, then the rebuild");
    assert!(!fx.marker().exists());
    assert!(fx.stamp().contains(&format!("package={PACKAGE_VERSION}")));
}
