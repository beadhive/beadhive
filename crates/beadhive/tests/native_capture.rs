//! The native ports' bounded capture (`beadhive::native::capture`, bh-2e0pft) against
//! stub children: `sh` and `cat`, nothing of Beadhive. The `bd` reads run through it, so
//! these are the spawn-level halves of its unit tests (which spawn nothing).
//!
//! Nothing here waits for a clock: a bound is either zero (the deadline has passed at
//! the first look, so the child is still blocked on a pipe this test holds open) or
//! absent (`Duration::MAX`, the answer is whatever the child produces). A stub blocks on
//! reading a pipe whose writer the test holds, and is released by dropping that writer,
//! so no stub outlives its test.
#![cfg(unix)]
#![allow(clippy::unwrap_used, clippy::expect_used, clippy::panic)]

use std::io::{self, PipeWriter};
use std::process::{Command, Stdio};
use std::time::Duration;

use beadhive::native::capture::{self, capture};

/// `sh -c <script>` in a cleared environment, its stdin the read end of a fresh pipe
/// whose writer is handed back.
fn stub(script: &str) -> (Command, PipeWriter) {
    let (stdin, writer) = io::pipe().unwrap();
    let mut command = Command::new("sh");
    command
        .args(["-c", script])
        .env_clear()
        .env("PATH", "/usr/bin:/bin")
        .stdin(Stdio::from(stdin));
    (command, writer)
}

#[test]
fn a_child_within_its_bound_hands_back_its_status_and_both_streams() {
    let (mut command, writer) = stub("printf out; printf err >&2; exit 3");
    drop(writer);
    let out = capture(&mut command, Duration::MAX).unwrap();
    assert_eq!(out.status.code(), Some(3));
    assert_eq!(out.stdout, b"out");
    assert_eq!(out.stderr, b"err");
}

#[test]
fn a_child_past_its_bound_is_killed_and_the_read_refuses() {
    // `cat` blocks on the pipe this test holds open, so with a zero bound it is still
    // running at the first look: the capture kills and reaps it, and refuses.
    let (mut command, writer) = stub("exec cat");
    assert_eq!(
        capture(&mut command, Duration::ZERO).unwrap_err(),
        capture::OVERRAN
    );
    drop(writer);
}

#[test]
fn a_grandchild_holding_the_pipes_cannot_hang_the_capture() {
    // The child leaves a `cat` behind that holds stdout and stderr open until this test
    // drops the writer. Whether the child is still running at the first look (killed:
    // OVERRAN) or already gone (its pipes are not: PIPE_OPEN), the capture returns
    // instead of reading pipes that never end.
    let (mut command, writer) = stub("exec 3<&0; cat <&3 & exit 0");
    let refused = capture(&mut command, Duration::ZERO).unwrap_err();
    assert!(
        [capture::OVERRAN, capture::PIPE_OPEN].contains(&refused),
        "{refused}"
    );
    drop(writer);
}

#[test]
fn a_child_that_cannot_start_refuses() {
    // Not there (Python's `FileNotFoundError`) is told apart from any other failure to
    // start it (a file that is not executable: `EACCES`).
    let mut command = Command::new("/nonexistent/bh-native-capture-stub");
    assert_eq!(
        capture(&mut command, Duration::ZERO).unwrap_err(),
        capture::NOT_FOUND
    );
    let dir = std::env::temp_dir().join(format!("bh-native-capture-{}", std::process::id()));
    std::fs::create_dir_all(&dir).unwrap();
    let plain = dir.join("not-executable");
    std::fs::write(&plain, "#!/bin/sh\nexit 0\n").unwrap();
    let mut command = Command::new(&plain);
    let refused = capture(&mut command, Duration::ZERO).unwrap_err();
    std::fs::remove_dir_all(&dir).unwrap();
    assert_eq!(refused, capture::NOT_STARTED);
}
