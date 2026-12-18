//! How the shim gets uv, through the real binary (bh-7yc7wi, bh-8l975m): `BH_UV` is
//! honoured, a PATH uv is used only at the floor version or newer, then (release builds,
//! `uv-download`) the pinned download, unless `BH_UV_DOWNLOAD=0`; and a first run does
//! not wait forever for another's install lock (N1). The network is a local `127.0.0.1`
//! server or a refused port, never the internet; the success path of a verified download,
//! which needs an archive of a known hash, is the unit tests' (`acquire::tests`).
//!
//! The release builds' order is tested with `cargo test -p beadhive --features
//! uv-download --test uv` (`just rust-test`).
#![cfg(unix)]
#![allow(clippy::unwrap_used, clippy::expect_used, clippy::panic)]

mod support;

use std::fs;
use std::io::{BufRead, BufReader, Write};
use std::process::Stdio;
use std::sync::mpsc;
use std::time::Duration;

use beadhive::EXIT_PAYLOAD_UNAVAILABLE;
#[cfg(feature = "uv-download")]
use beadhive::EXIT_UV_REJECTED;
#[cfg(feature = "uv-download")]
use support::serve;

/// A download base nothing can answer: a uv used from `BH_UV` or `PATH` must never get
/// as far as asking it.
#[cfg(feature = "uv-download")]
const NO_DOWNLOAD: &str = "http://uv-download-must-not-happen.invalid";
use support::{spawning, stderr, Fixture};

#[test]
fn bh_uv_is_used_as_given_and_nothing_is_downloaded() {
    let fx = Fixture::new("uvoverride");
    // The fake reports 0.0.0, which is not the pin: an override is never version-checked.
    let mut cmd = fx.command("bh");
    #[cfg(feature = "uv-download")]
    cmd.env("BH_UV_BASE_URL", NO_DOWNLOAD);
    cmd.stdin(Stdio::null());
    let out = spawning(|| cmd.output()).unwrap();
    assert_eq!(out.status.code(), Some(0), "{}", stderr(&out));
    assert!(!stderr(&out).contains("downloading uv"));
    assert!(!fx.home.join("tools").exists());
}

/// The fake uv alone on `PATH` (plus the system tools it needs), reporting `version`.
fn run_with_path_uv(name: &str, version: &str) -> (Fixture, std::process::Output) {
    let fx = Fixture::new(name);
    let path = format!("{}:/usr/bin:/bin", fx.uv.parent().unwrap().display());
    let mut cmd = fx.command("bh");
    cmd.env_remove("BH_UV")
        .env("PATH", &path)
        .env("FAKE_UV_VERSION", version)
        .stdin(Stdio::null());
    #[cfg(feature = "uv-download")]
    cmd.env("BH_UV_BASE_URL", NO_DOWNLOAD);
    let out = spawning(|| cmd.output()).unwrap();
    (fx, out)
}

/// A PATH uv was used: it installed the payload, and nothing was downloaded.
fn assert_used_without_download(fx: &Fixture, out: &std::process::Output) {
    assert_eq!(out.status.code(), Some(0), "{}", stderr(out));
    assert!(fx.uv_calls().iter().any(|c| c.starts_with("pip install")));
    assert!(!stderr(out).contains("downloading uv"), "{}", stderr(out));
    assert!(!fx.home.join("tools").exists());
}

#[test]
fn a_newer_path_uv_than_the_floor_is_accepted() {
    let (fx, out) = run_with_path_uv("uvnewer", "99.0.0");
    assert_used_without_download(&fx, &out);
}

#[test]
fn a_path_uv_at_exactly_the_floor_is_accepted() {
    let (fx, out) = run_with_path_uv("uvfloor", beadhive::UV_VERSION);
    assert_used_without_download(&fx, &out);
}

#[cfg(not(feature = "uv-download"))]
#[test]
fn an_older_path_uv_is_ignored_and_the_hint_names_the_floor_and_bh_uv() {
    let (fx, out) = run_with_path_uv("uvolder", "0.0.1");
    assert_eq!(out.status.code(), Some(i32::from(EXIT_PAYLOAD_UNAVAILABLE)));
    let text = stderr(&out);
    assert!(
        text.contains(&format!(
            "install uv >= {}, or set BH_UV",
            beadhive::UV_VERSION
        )),
        "{text}"
    );
    // Only the `--version` probe ever ran: the older uv was not used.
    assert!(
        fx.uv_calls().iter().all(|c| c == "--version"),
        "{:?}",
        fx.uv_calls()
    );
}

#[cfg(feature = "uv-download")]
#[test]
fn a_bad_download_timeout_is_named_not_ignored() {
    let fx = Fixture::new("uvtimeout");
    let mut cmd = fx.command("bh");
    cmd.env("BH_UV_DOWNLOAD_TIMEOUT_SECS", "soon")
        .stdin(Stdio::null());
    let out = spawning(|| cmd.output()).unwrap();
    assert_eq!(out.status.code(), Some(i32::from(EXIT_PAYLOAD_UNAVAILABLE)));
    assert!(
        stderr(&out).contains("BH_UV_DOWNLOAD_TIMEOUT_SECS"),
        "{}",
        stderr(&out)
    );
}

#[test]
fn a_first_run_gives_up_on_a_held_lock_with_69_and_a_message() {
    // N1. The first run is held inside the (fake) uv install on a FIFO until the test lets
    // go; a second run with a 1 second limit must end in 69 naming the lock. The limit only
    // has to elapse: nothing here depends on how long that takes.
    let fx = Fixture::new("lockwait");
    let gate = fx.root.join("gate");
    let entered = fx.root.join("entered");
    Fixture::mkfifo(&gate);
    Fixture::mkfifo(&entered);

    let mut first = fx.command("bh");
    first
        .env("FAKE_UV_GATE", &gate)
        .env("FAKE_UV_ENTERED", &entered)
        .stdin(Stdio::null())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped());
    let mut first = spawning(|| first.spawn()).unwrap();
    // The fake uv writes one line to `entered` once inside `pip install`. READ it (a reader
    // that closes unread kills the writer with SIGPIPE), on a thread, so a first run that
    // never gets there fails the test instead of hanging it: the watchdog kills only the
    // child this test started.
    let (ready, ready_rx) = mpsc::channel();
    let entered_path = entered.clone();
    std::thread::spawn(move || {
        let mut line = String::new();
        let read = fs::File::open(&entered_path).map(|f| BufReader::new(f).read_line(&mut line));
        let _ = ready.send(read.is_ok());
    });
    // A hang guard only: passing never waits on it.
    match ready_rx.recv_timeout(Duration::from_mins(5)) {
        Ok(true) => {}
        other => {
            let _ = first.kill();
            panic!("the first run never reached uv pip install ({other:?})");
        }
    }

    let mut second = fx.command("bh-mcp");
    second
        .env("BH_INSTALL_LOCK_WAIT_SECS", "1")
        .stdin(Stdio::null());
    let out = spawning(|| second.output()).unwrap();
    // Let the first run finish whatever happens next. The fake uv is inside `read < gate`,
    // so this open pairs with it at once; on a thread with the same watchdog regardless.
    let (opened, opened_rx) = mpsc::channel();
    let gate_path = gate.clone();
    std::thread::spawn(move || {
        let wrote = fs::OpenOptions::new()
            .write(true)
            .open(&gate_path)
            .and_then(|mut g| writeln!(g));
        let _ = opened.send(wrote.is_ok());
    });
    if opened_rx.recv_timeout(Duration::from_mins(5)) != Ok(true) {
        let _ = first.kill();
        panic!("could not release the first run through the gate");
    }
    let first = first.wait_with_output().unwrap();

    assert_eq!(
        out.status.code(),
        Some(i32::from(EXIT_PAYLOAD_UNAVAILABLE)),
        "{}",
        stderr(&out)
    );
    let text = stderr(&out);
    assert!(text.contains("waiting for another bh"), "{text}");
    assert!(text.contains("gave up after 1s"), "{text}");
    assert!(
        text.contains(".lock") && text.contains("BH_INSTALL_LOCK_WAIT_SECS"),
        "{text}"
    );
    assert_eq!(first.status.code(), Some(0), "{}", stderr(&first));
    assert_eq!(
        fx.uv_calls()
            .iter()
            .filter(|c| c.starts_with("venv "))
            .count(),
        1
    );
}

#[cfg(feature = "uv-download")]
#[test]
fn a_download_that_is_not_the_pinned_archive_is_refused_with_74_and_nothing_runs() {
    let fx = Fixture::new("uvhash");
    // What the server returns can never hash to the embedded sha256.
    let (base, server) = serve(b"#!/bin/sh\ntouch RAN\n".to_vec(), 1);
    let mut cmd = fx.command("bh");
    cmd.env_remove("BH_UV")
        .env("BH_UV_BASE_URL", &base)
        .current_dir(&fx.root)
        .stdin(Stdio::null());
    let out = spawning(|| cmd.output()).unwrap();
    assert_eq!(
        out.status.code(),
        Some(i32::from(EXIT_UV_REJECTED)),
        "{}",
        stderr(&out)
    );
    let text = stderr(&out);
    assert!(text.contains("sha256 is not the pinned one"), "{text}");
    assert!(
        text.contains("expected:") && text.contains("actual:"),
        "{text}"
    );
    // It asked for the pinned version's archive for this target, from the override.
    let requests = server.join().unwrap();
    let requested = requests.first().unwrap();
    assert!(
        requested.starts_with(&format!("GET /{}/uv-", beadhive::UV_VERSION)),
        "{requested}"
    );
    // Nothing was cached or installed, and nothing ran.
    assert!(!fx
        .home
        .join("tools")
        .join("uv")
        .join(beadhive::UV_VERSION)
        .exists());
    assert!(!fx.root.join("RAN").exists());
    assert!(fx.uv_calls().is_empty());
    assert!(!fx.env_dir().join(".bh-stamp").exists());
}

#[cfg(feature = "uv-download")]
#[test]
fn an_older_path_uv_is_ignored_and_the_pinned_download_comes_next() {
    // The order is BH_UV, then a PATH uv at the floor, then the download: with only an
    // older uv on PATH the shim asks the (overridden) base URL for the pinned archive.
    let fx = Fixture::new("uvolderdl");
    let (base, server) = serve(b"not the pinned archive".to_vec(), 1);
    let mut cmd = fx.command("bh");
    cmd.env_remove("BH_UV")
        .env(
            "PATH",
            format!("{}:/usr/bin:/bin", fx.uv.parent().unwrap().display()),
        )
        .env("FAKE_UV_VERSION", "0.0.1")
        .env("BH_UV_BASE_URL", &base)
        .stdin(Stdio::null());
    let out = spawning(|| cmd.output()).unwrap();
    assert_eq!(
        out.status.code(),
        Some(i32::from(EXIT_UV_REJECTED)),
        "{}",
        stderr(&out)
    );
    assert!(stderr(&out).contains("downloading uv"), "{}", stderr(&out));
    assert_eq!(server.join().unwrap().len(), 1);
    // Only the `--version` probe ever ran: the older uv was not used.
    assert!(
        fx.uv_calls().iter().all(|c| c == "--version"),
        "{:?}",
        fx.uv_calls()
    );
}

#[cfg(feature = "uv-download")]
#[test]
fn bh_uv_download_off_exits_69_with_the_hint_and_fetches_nothing() {
    let fx = Fixture::new("uvdloff");
    let mut cmd = fx.command("bh");
    cmd.env_remove("BH_UV")
        .env("PATH", "/nonexistent")
        .env("BH_UV_DOWNLOAD", "0")
        .env("BH_UV_BASE_URL", NO_DOWNLOAD)
        .stdin(Stdio::null());
    let out = spawning(|| cmd.output()).unwrap();
    assert_eq!(
        out.status.code(),
        Some(i32::from(EXIT_PAYLOAD_UNAVAILABLE)),
        "{}",
        stderr(&out)
    );
    let text = stderr(&out);
    assert!(text.contains("BH_UV_DOWNLOAD"), "{text}");
    assert!(
        text.contains(&format!(
            "install uv >= {}, or set BH_UV",
            beadhive::UV_VERSION
        )),
        "{text}"
    );
    assert!(!text.contains("downloading uv"), "{text}");
    assert!(!fx.home.join("tools").exists());
}

#[cfg(feature = "uv-download")]
#[test]
fn a_bad_download_switch_is_named_not_ignored() {
    let fx = Fixture::new("uvdlbad");
    let mut cmd = fx.command("bh");
    cmd.env("BH_UV_DOWNLOAD", "later").stdin(Stdio::null());
    let out = spawning(|| cmd.output()).unwrap();
    assert_eq!(out.status.code(), Some(i32::from(EXIT_PAYLOAD_UNAVAILABLE)));
    assert!(stderr(&out).contains("BH_UV_DOWNLOAD"), "{}", stderr(&out));
}
