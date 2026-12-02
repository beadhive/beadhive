//! How the shim gets uv, through the real binary (bh-7yc7wi): a download whose sha256 is
//! not the pinned one is refused with 74 and nothing from it runs; `BH_UV` is honoured;
//! and a first run does not wait forever for another's install lock (N1). The network is
//! a local `127.0.0.1` server or a refused port, never the internet; the success path of
//! a verified download, which needs an archive of a known hash, is the unit tests'
//! (`acquire::tests`).
#![cfg(unix)]
#![allow(clippy::unwrap_used, clippy::expect_used, clippy::panic)]

mod support;

use std::fs;
use std::io::Write;
use std::process::Stdio;

use beadhive::{EXIT_PAYLOAD_UNAVAILABLE, EXIT_UV_REJECTED};
use support::{dead_url, serve, spawning, stderr, Fixture};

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

#[test]
fn bh_uv_is_used_as_given_and_nothing_is_downloaded() {
    let fx = Fixture::new("uvoverride");
    // The fake reports 0.0.0, which is not the pin: an override is never version-checked.
    let mut cmd = fx.command("bh");
    cmd.env("BH_UV_BASE_URL", dead_url()).stdin(Stdio::null());
    let out = spawning(|| cmd.output()).unwrap();
    assert_eq!(out.status.code(), Some(0), "{}", stderr(&out));
    assert!(!stderr(&out).contains("downloading uv"));
    assert!(!fx.home.join("tools").exists());
}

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
    let first = spawning(|| first.spawn()).unwrap();
    // Opening `entered` for reading returns once the fake uv is inside `pip install`.
    drop(fs::File::open(&entered).unwrap());

    let mut second = fx.command("bh-mcp");
    second
        .env("BH_INSTALL_LOCK_WAIT_SECS", "1")
        .stdin(Stdio::null());
    let out = spawning(|| second.output()).unwrap();
    // Let the first run finish whatever happens next.
    writeln!(fs::OpenOptions::new().write(true).open(&gate).unwrap()).unwrap();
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
