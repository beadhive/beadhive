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
    let status = wait_until(&mut child, deadline).ok_or(OVERRAN)?;
    Ok(Output {
        status,
        stdout: collected(stdout, deadline)?,
        stderr: collected(stderr, deadline)?,
    })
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

/// The pipe's bytes once it reached its end, if that happens by `deadline`.
fn collected(reader: Reader, deadline: Option<Instant>) -> Result<Vec<u8>, Refusal> {
    let reader = reader.ok_or(UNREADABLE)?;
    let read = match deadline {
        None => reader.recv().map_err(|_| RecvTimeoutError::Disconnected),
        Some(deadline) => reader.recv_timeout(deadline.saturating_duration_since(Instant::now())),
    };
    match read {
        Ok(Ok(bytes)) => Ok(bytes),
        Err(RecvTimeoutError::Timeout) => Err(PIPE_OPEN),
        Ok(Err(_)) | Err(RecvTimeoutError::Disconnected) => Err(UNREADABLE),
    }
}

/// Waits for `child` until `deadline`; past it the child is killed and reaped, and the
/// answer is `None` (as it is when waiting fails).
fn wait_until(child: &mut Child, deadline: Option<Instant>) -> Option<ExitStatus> {
    let mut pause = Duration::from_millis(1);
    loop {
        let left = deadline.map(|d| d.saturating_duration_since(Instant::now()));
        match child.try_wait() {
            Ok(Some(status)) => return Some(status),
            Ok(None) if left != Some(Duration::ZERO) => {
                thread::sleep(left.map_or(pause, |left| pause.min(left)));
                pause = (pause * 2).min(Duration::from_millis(5));
            }
            _ => {
                let _ = child.kill();
                let _ = child.wait();
                return None;
            }
        }
    }
}

#[cfg(test)]
mod tests {
    //! No process is spawned here (spawn-level behaviour is in
    //! `tests/native_capture.rs`): the readers run on in-process pipes.

    #![allow(clippy::unwrap_used, clippy::expect_used, clippy::panic)]

    use std::io::Write;

    use super::*;

    #[test]
    fn a_pipe_still_open_at_the_deadline_refuses_without_waiting() {
        let (pipe, mut writer) = io::pipe().unwrap();
        let reader = drain(Some(pipe));
        writer.write_all(b"partial").unwrap();
        // The deadline has passed and the writer is still open: no answer, no hang.
        assert_eq!(collected(reader, Some(Instant::now())), Err(PIPE_OPEN));
        drop(writer);
    }

    #[test]
    fn a_pipe_that_reaches_its_end_hands_back_its_bytes() {
        let (pipe, mut writer) = io::pipe().unwrap();
        let reader = drain(Some(pipe));
        writer.write_all(b"all of it").unwrap();
        drop(writer);
        // No deadline: the answer is whatever arrives, however long it takes.
        assert_eq!(collected(reader, None).unwrap(), b"all of it");
    }

    #[test]
    fn a_pipe_that_was_not_captured_refuses() {
        assert_eq!(collected(None, None), Err(UNREADABLE));
    }
}
