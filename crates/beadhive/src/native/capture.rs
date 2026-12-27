//! A child's run and captured output under ONE bound (bh-2e0pft), as Python's
//! `subprocess.run(..., capture_output=True, timeout=...)` bounds it: the bound covers
//! the child exiting AND both pipes reaching their end. A child that outlives the bound
//! is killed and reaped; a pipe still open at the deadline (a grandchild that inherited
//! it) is left to its reader thread, which nothing joins. Either way the answer is a
//! refusal, so the caller delegates having printed nothing.
//!
//! The ports run it on `bd` (`ops::work_read`); the bound is a parameter so a test can
//! hand in a zero bound instead of waiting for a real one.

use std::io::{self, Read};
use std::process::{Child, Command, ExitStatus, Output, Stdio};
use std::sync::mpsc::{self, Receiver, RecvTimeoutError};
use std::thread;
use std::time::{Duration, Instant};

use crate::native::config::Refusal;

/// The child's program is not there (`ENOENT`, as Python's `FileNotFoundError`: no such
/// program on `PATH`, or no such working directory).
pub const NOT_FOUND: Refusal = "the child's program or working directory is not there";
/// The child cannot be started for any other reason (`EACCES`, `ENOEXEC`, ...).
pub const NOT_STARTED: Refusal = "the child cannot be started";
/// The child did not exit within the bound (it was killed and reaped), or waiting failed.
pub const OVERRAN: Refusal = "the child overran its bound, or could not be waited for";
/// The child exited, but a pipe was still open at the deadline (a grandchild holds it).
pub const PIPE_OPEN: Refusal = "a child pipe still open at the deadline";
/// A pipe that could not be read.
pub const UNREADABLE: Refusal = "a child pipe that could not be read";

/// Runs `command` with stdout and stderr piped (stdin and the rest as the caller set
/// them) and collects both, everything within `bound` of the start.
///
/// # Errors
///
/// [`NOT_FOUND`], [`NOT_STARTED`], [`OVERRAN`], [`PIPE_OPEN`] or [`UNREADABLE`]: the
/// caller delegates, unless it reads one as the payload reads it.
#[doc(hidden)]
pub fn capture(command: &mut Command, bound: Duration) -> Result<Output, Refusal> {
    match capture_watched(command, bound, GRACE, &mut || None)? {
        Watched::Done(output) => Ok(output),
        Watched::Interrupted(_) => Err(UNREADABLE),
    }
}

/// How a watched run ended.
#[derive(Debug)]
pub(crate) enum Watched {
    /// The child ended and both pipes reached their end.
    Done(Output),
    /// This signal arrived first: the child is killed and reaped.
    Interrupted(i32),
}

/// How long an interrupt leaves the child to end by itself before it is killed
/// (`Popen`'s `_sigint_wait_secs`): `bd show` writes `.beads/last-touched` as it ends.
pub(crate) const GRACE: Duration = Duration::from_millis(250);

/// How often a wait on a pipe looks for a signal.
const LOOK: Duration = Duration::from_millis(5);

/// [`capture`], asking `interrupt` between waits whether a signal arrived, and then
/// giving the child `grace` to end by itself.
///
/// # Errors
///
/// As [`capture`].
pub(crate) fn capture_watched(
    command: &mut Command,
    bound: Duration,
    grace: Duration,
    interrupt: &mut dyn FnMut() -> Option<i32>,
) -> Result<Watched, Refusal> {
    let start = Instant::now();
    // A bound too large to add is no bound at all: wait as long as it takes.
    let deadline = start.checked_add(bound);
    let mut child = command
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn()
        .map_err(|err| {
            if err.kind() == io::ErrorKind::NotFound {
                NOT_FOUND
            } else {
                NOT_STARTED
            }
        })?;
    let stdout = drain(child.stdout.take());
    let stderr = drain(child.stderr.take());
    let status = match wait_until(&mut child, deadline, interrupt) {
        Ok(status) => status.ok_or(OVERRAN)?,
        Err(signal) => return Ok(Watched::Interrupted(end_on(&mut child, signal, grace))),
    };
    let mut both = Vec::with_capacity(2);
    for reader in [stdout, stderr] {
        match collected(reader, deadline, interrupt)? {
            Ok(bytes) => both.push(bytes),
            Err(signal) => return Ok(Watched::Interrupted(signal)),
        }
    }
    let stderr = both.pop().unwrap_or_default();
    Ok(Watched::Done(Output {
        status,
        stdout: both.pop().unwrap_or_default(),
        stderr,
    }))
}

/// Ends the child for `signal`: `grace` to end by itself, then the kill, and the reap.
fn end_on(child: &mut Child, signal: i32, grace: Duration) -> i32 {
    let deadline = Instant::now().checked_add(grace);
    // A second interrupt is not heeded here: the child is killed either way.
    let _ = wait_until(child, deadline, &mut || None);
    let _ = child.kill();
    let _ = child.wait();
    signal
}

/// A pipe's reader thread: it sends the pipe's bytes once the pipe reaches its end.
type Reader = Option<Receiver<io::Result<Vec<u8>>>>;

/// Reads a child's pipe to its end on a thread.
fn drain<R: Read + Send + 'static>(pipe: Option<R>) -> Reader {
    pipe.map(|mut pipe| {
        let (send, receive) = mpsc::sync_channel(1);
        thread::spawn(move || {
            let mut bytes = Vec::new();
            // The receiver is gone once the deadline passed: nobody wants the bytes.
            let _ = send.send(pipe.read_to_end(&mut bytes).map(|_| bytes));
        });
        receive
    })
}

/// The pipe's bytes once it reached its end, if that happens by `deadline`; the inner
/// `Err` is a signal that arrived first.
fn collected(
    reader: Reader,
    deadline: Option<Instant>,
    interrupt: &mut dyn FnMut() -> Option<i32>,
) -> Result<Result<Vec<u8>, i32>, Refusal> {
    let reader = reader.ok_or(UNREADABLE)?;
    loop {
        if let Some(signal) = interrupt() {
            return Ok(Err(signal));
        }
        let left = deadline.map(|d| d.saturating_duration_since(Instant::now()));
        match reader.recv_timeout(left.map_or(LOOK, |left| left.min(LOOK))) {
            Ok(Ok(bytes)) => return Ok(Ok(bytes)),
            Err(RecvTimeoutError::Timeout) if left != Some(Duration::ZERO) => {}
            Err(RecvTimeoutError::Timeout) => return Err(PIPE_OPEN),
            Ok(Err(_)) | Err(RecvTimeoutError::Disconnected) => return Err(UNREADABLE),
        }
    }
}

/// Waits for `child` until `deadline`; past it the child is killed and reaped, and the
/// answer is `None` (as it is when waiting fails). `Err` is a signal that arrived, the
/// child still running.
fn wait_until(
    child: &mut Child,
    deadline: Option<Instant>,
    interrupt: &mut dyn FnMut() -> Option<i32>,
) -> Result<Option<ExitStatus>, i32> {
    let mut pause = Duration::from_millis(1);
    loop {
        if let Some(signal) = interrupt() {
            return Err(signal);
        }
        let left = deadline.map(|d| d.saturating_duration_since(Instant::now()));
        match child.try_wait() {
            Ok(Some(status)) => return Ok(Some(status)),
            Ok(None) if left != Some(Duration::ZERO) => {
                thread::sleep(left.map_or(pause, |left| pause.min(left)));
                pause = (pause * 2).min(LOOK);
            }
            _ => {
                let _ = child.kill();
                let _ = child.wait();
                return Ok(None);
            }
        }
    }
}

#[cfg(test)]
mod tests {
    //! The readers run on in-process pipes (spawn-level behaviour is in
    //! `tests/native_capture.rs`). The one test with real children spawns them under
    //! the shared guard of [`crate::testing`].

    #![allow(clippy::unwrap_used, clippy::expect_used, clippy::panic)]

    use std::io::Write;

    use super::*;
    use crate::testing::exclusive;

    #[test]
    fn a_pipe_still_open_at_the_deadline_refuses_without_waiting() {
        let (pipe, mut writer) = io::pipe().unwrap();
        let reader = drain(Some(pipe));
        writer.write_all(b"partial").unwrap();
        // The deadline has passed and the writer is still open: no answer, no hang.
        assert_eq!(
            collected(reader, Some(Instant::now()), &mut || None),
            Err(PIPE_OPEN)
        );
        drop(writer);
    }

    #[test]
    fn a_pipe_that_reaches_its_end_hands_back_its_bytes() {
        let (pipe, mut writer) = io::pipe().unwrap();
        let reader = drain(Some(pipe));
        writer.write_all(b"all of it").unwrap();
        drop(writer);
        // No deadline: the answer is whatever arrives, however long it takes.
        assert_eq!(
            collected(reader, None, &mut || None).unwrap(),
            Ok(b"all of it".to_vec())
        );
    }

    #[test]
    fn an_interrupted_child_gets_its_grace_and_no_longer() {
        // It ends by itself inside the grace: not killed.
        let mut quick = exclusive(|| Command::new("true").spawn()).unwrap();
        assert_eq!(end_on(&mut quick, 15, Duration::from_mins(1)), 15);
        assert!(quick.wait().unwrap().success());
        // It does not: killed and reaped.
        let mut slow = exclusive(|| Command::new("sleep").arg("150").spawn()).unwrap();
        assert_eq!(end_on(&mut slow, 1, Duration::ZERO), 1);
        assert!(!slow.wait().unwrap().success());
    }

    #[test]
    fn a_signal_ends_the_wait_on_an_open_pipe() {
        let (pipe, writer) = io::pipe().unwrap();
        let reader = drain(Some(pipe));
        assert_eq!(collected(reader, None, &mut || Some(2)), Ok(Err(2)));
        drop(writer);
    }

    #[test]
    fn a_pipe_that_was_not_captured_refuses() {
        assert_eq!(collected(None, None, &mut || None), Err(UNREADABLE));
    }
}
