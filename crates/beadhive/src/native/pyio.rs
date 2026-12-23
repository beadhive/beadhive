//! What reaches the standard streams, and in what order, when the Python payload prints
//! an answer (bh-6f57nv): a model of Python's `sys.stdout` / `sys.stderr` (a
//! `TextIOWrapper` over a `BufferedWriter`), of the two ways the payload writes to them,
//! and of what its exit does, so that a native answer reaches a reader of both streams at
//! once (a terminal, `2>&1`, an agent's capture) in Python's order, and ends as Python's
//! does when a stream cannot be written.
//!
//! **The writes.** A flushed `print` (the authority banner) writes and flushes its
//! stream; `bh --version`'s `print` does not flush, so it is buffered like a forward's
//! writes ([`Op::Write`]). An echo (`typer.echo`, which is `click.echo`) does the same
//! after stripping what looks like an ANSI CSI sequence (`ESC [ [;?0-9]* <letter>`) when
//! the stream is not a terminal ([`strip_ansi`]). A `bd` forward writes bd's captured
//! output with `sys.stdout.write` and `sys.stderr.write` (`work_reads.emit_forward`,
//! `forward_ready_plain`), which flush nothing themselves.
//!
//! **The buffers** (measured on Python 3.11, 3.12 and 3.14; `_io.TextIOWrapper.write`,
//! `_io.BufferedWriter.write`, `create_stdio`):
//!
//! - The text layer keeps what it is given until it holds [`CHUNK`] bytes or more, or,
//!   when line-buffered, until a write holds `\n` or `\r` (then it also flushes the layer
//!   below). A write that would push it past [`CHUNK`] first hands on what it holds.
//!   `sys.stderr` is always line-buffered; `sys.stdout` only on a terminal.
//! - The buffer below keeps what it is handed while it fits: up to its size on 3.13 and
//!   earlier, strictly below it on 3.14. Its size is the descriptor's `st_blksize` (a
//!   pipe: 4096) on 3.13 and earlier, and `max(min(st_blksize, 8 MiB), 128 KiB)` on 3.14.
//! - At exit the payload's logging flushes `sys.stderr` first (`logging.shutdown`, an
//!   `atexit` hook: the root callback configures a stderr handler for every command that
//!   is not help), ignoring any error; then the interpreter flushes `sys.stdout`, then
//!   `sys.stderr` (`flush_std_files`). A buffer whose write failed keeps its bytes, so a
//!   later flush fails again.
//!
//! So a small forwarded stdout reaches its descriptor at exit, after all of bd's stderr
//! and the `work ready` hint, while 8192 bytes or more go out at once on 3.11 and 3.12,
//! and 128 KiB or more on 3.14.
//!
//! **A stream that cannot be written.** A failed write inside the verb raises out of it,
//! and nothing more of the answer is written. A broken pipe (`EPIPE`) is click's to
//! handle: it exits 1 and makes both streams ignore that error when they are flushed at
//! exit. Any other error (`ENOSPC` on `/dev/full`) leaves click and reaches the payload's
//! boundary handler (`cli_root.run`): it logs a `cli_command_error` event, echoes
//! `✗ <class>: <error>` to stderr and exits 1. That event carries a timestamp, so the
//! shim cannot write it: when such an error comes before any byte reached either stream
//! the answer is left unwritten and the payload is handed the invocation
//! ([`Played::Unwritten`]); after one, the event is the one line the shim leaves out
//! (`docs/NATIVE.md`, residuals). A failed flush at exit makes the interpreter exit 120
//! instead of the verb's status, and a failed `sys.stdout` flush is reported on stderr in
//! the interpreter's own words, from the error's errno
//! ([`Interpreter::stdout_unflushed`]).
//!
//! An answer made only of echoes keeps nothing for the exit unless a write failed, and
//! then the exit's words depend on the interpreter; a forward and `bh --version`'s
//! unflushed `print` depend on it whenever stdout holds bytes at exit, so a forwarding
//! port needs the payload's interpreter version before it runs `bd`
//! ([`Interpreter::of_site`]). Native dispatch delegates every answer whose payload it
//! sees but cannot word for before the port runs (`native::UNMEASURED`); only
//! `--version`, and an echoed answer when no payload is seen, are played without an
//! interpreter. There a failure whose words need it leaves the answer unwritten when
//! nothing was written yet, and after a byte exits 120 without them (`docs/NATIVE.md`,
//! residuals).

use std::io::{self, Write};
use std::path::Path;

/// The text layer's chunk (`_io.TextIOWrapper._CHUNK_SIZE`, 8192 on every version here).
pub(crate) const CHUNK: usize = 8192;

/// `io.DEFAULT_BUFFER_SIZE` on 3.13 and earlier: the buffer size without a usable
/// `st_blksize`.
const OLD_DEFAULT_BUFFER: u64 = 8192;

/// `io.DEFAULT_BUFFER_SIZE` on 3.14.
const DEFAULT_BUFFER_314: u64 = 128 * 1024;

/// The cap 3.14 puts on `st_blksize` when it sizes a buffer.
const BLKSIZE_CAP_314: u64 = 8192 * 1024;

/// The Python minor versions whose buffering and exit message this module was measured
/// against.
const KNOWN_MINORS: [u32; 3] = [11, 12, 14];

/// The interpreter the payload runs on: Python `3.<minor>`, one of [`KNOWN_MINORS`].
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(crate) struct Interpreter {
    minor: u32,
}

impl Interpreter {
    /// The interpreter of the payload whose `site-packages` (or `purelib`) is `site`: the
    /// last `python3.<minor>` component of the path (`.../lib/python3.<minor>/...`; one
    /// further up, a directory a user named so, says nothing), when that minor version is
    /// a known one.
    pub(crate) fn of_site(site: &Path) -> Option<Self> {
        let minor = site.components().rev().find_map(|part| {
            part.as_os_str()
                .to_str()?
                .strip_prefix("python3.")?
                .parse::<u32>()
                .ok()
        })?;
        KNOWN_MINORS.contains(&minor).then_some(Self { minor })
    }

    /// Python 3.`minor` (tests).
    #[cfg(test)]
    pub(crate) fn of_minor(minor: u32) -> Option<Self> {
        KNOWN_MINORS.contains(&minor).then_some(Self { minor })
    }

    /// The size of the buffer under a text stream on a descriptor of `blksize`.
    fn buffer_size(self, blksize: u64) -> usize {
        let size = if self.minor >= 14 {
            blksize.clamp(DEFAULT_BUFFER_314, BLKSIZE_CAP_314)
        } else if blksize > 1 {
            blksize
        } else {
            OLD_DEFAULT_BUFFER
        };
        usize::try_from(size).unwrap_or(usize::MAX)
    }

    /// Whether the buffer keeps `len` more bytes when it holds `held` of `size`.
    fn keeps(self, held: usize, len: usize, size: usize) -> bool {
        let total = held.saturating_add(len);
        if self.minor >= 14 {
            total < size
        } else {
            total <= size
        }
    }

    /// What the interpreter prints on stderr when flushing `sys.stdout` at exit fails
    /// with `error` (the default unraisable hook), or `None` when the shim cannot say
    /// ([`raised`]). The stream's encoding is UTF-8: [`crate::native::decide`] knows the
    /// interpreter only under a UTF-8 locale.
    pub(crate) fn stdout_unflushed(self, error: &io::Error) -> Option<Vec<u8>> {
        let raised = raised(error)?;
        let head = if self.minor >= 14 {
            "Exception ignored while flushing sys.stdout:"
        } else {
            "Exception ignored in: <_io.TextIOWrapper name='<stdout>' mode='w' encoding='utf-8'>"
        };
        Some(format!("{head}\n{raised}\n").into_bytes())
    }
}

/// What Python sees of a descriptor it writes a standard stream to.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(crate) struct Descriptor {
    /// `isatty()`: a terminal line-buffers `sys.stdout`.
    pub(crate) tty: bool,
    /// `fstat().st_blksize`.
    pub(crate) blksize: u64,
}

impl Descriptor {
    /// A pipe, as the conformance seams write to: no terminal, `st_blksize` 4096.
    pub(crate) const PIPE: Self = Self {
        tty: false,
        blksize: 4096,
    };

    /// What this process's descriptor for `stream` is, as Python would see it.
    pub(crate) fn of<S: std::os::fd::AsFd + io::IsTerminal>(stream: &S) -> Self {
        Self {
            tty: stream.is_terminal(),
            blksize: rustix::fs::fstat(stream)
                .map_or(0, |stat| u64::try_from(stat.st_blksize).unwrap_or(0)),
        }
    }
}

/// A standard stream.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub(crate) enum Stream {
    Stdout,
    Stderr,
}

/// One write the payload makes to a standard stream.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub(crate) enum Op<'a> {
    /// Written and flushed (`print(..., flush=True)`).
    Print(Stream, &'a [u8]),
    /// `click.echo`: stripped of CSI sequences off a terminal, written and flushed.
    Echo(Stream, &'a [u8]),
    /// `sys.<stream>.write`, or a `print` without a flush: buffered as the stream
    /// buffers.
    Write(Stream, &'a [u8]),
}

/// One of Python's standard text streams over a real sink.
struct PyStream<'s> {
    sink: &'s mut dyn Write,
    tty: bool,
    line_buffering: bool,
    buffer_size: usize,
    interpreter: Option<Interpreter>,
    /// What the text layer holds.
    text: Vec<u8>,
    /// What the buffer below it holds.
    buffered: Vec<u8>,
    /// Whether any byte reached the sink.
    wrote: bool,
}

impl<'s> PyStream<'s> {
    /// `sys.stdout` (`stderr` false) or `sys.stderr` over `sink`.
    fn new(
        (sink, at): (&'s mut dyn Write, Descriptor),
        stderr: bool,
        interpreter: Option<Interpreter>,
    ) -> Self {
        Self {
            sink,
            tty: at.tty,
            line_buffering: stderr || at.tty,
            buffer_size: interpreter.map_or(usize::MAX, |i| i.buffer_size(at.blksize)),
            interpreter,
            text: Vec::new(),
            buffered: Vec::new(),
            wrote: false,
        }
    }

    fn write(&mut self, bytes: &[u8]) -> io::Result<()> {
        if !self.text.is_empty() && self.text.len() + bytes.len() > CHUNK {
            self.hand_on()?;
        }
        self.text.extend_from_slice(bytes);
        let line = self.line_buffering && bytes.iter().any(|b| matches!(b, b'\n' | b'\r'));
        if self.text.len() >= CHUNK || line {
            self.hand_on()?;
        }
        if line {
            self.flush_buffer()?;
        }
        Ok(())
    }

    fn flush(&mut self) -> io::Result<()> {
        self.hand_on()?;
        self.flush_buffer()
    }

    /// `click.echo(bytes)` on this stream.
    fn echo(&mut self, bytes: &[u8]) -> io::Result<()> {
        if self.tty {
            self.write(bytes)?;
        } else {
            self.write(&strip_ansi(bytes))?;
        }
        self.flush()
    }

    /// The text layer hands what it holds to the buffer below.
    fn hand_on(&mut self) -> io::Result<()> {
        if self.text.is_empty() {
            return Ok(());
        }
        let bytes = std::mem::take(&mut self.text);
        // Without the interpreter (an answer of echoes only) every hand-on is followed by
        // a flush, so whether the buffer would keep the bytes changes nothing.
        let keeps = self
            .interpreter
            .is_some_and(|i| i.keeps(self.buffered.len(), bytes.len(), self.buffer_size));
        if keeps {
            self.buffered.extend_from_slice(&bytes);
            return Ok(());
        }
        let mut all = std::mem::take(&mut self.buffered);
        all.extend_from_slice(&bytes);
        self.raw(&all)
    }

    fn flush_buffer(&mut self) -> io::Result<()> {
        if self.buffered.is_empty() {
            return Ok(());
        }
        let bytes = std::mem::take(&mut self.buffered);
        self.raw(&bytes)
    }

    /// Writes `bytes` through, retrying an interrupted write as Python does (PEP 475); on
    /// failure what was not written stays buffered, as `BufferedWriter` keeps it.
    fn raw(&mut self, bytes: &[u8]) -> io::Result<()> {
        let mut rest = bytes;
        while !rest.is_empty() {
            match self.sink.write(rest) {
                Ok(0) => {
                    self.buffered = rest.to_vec();
                    return Err(io::ErrorKind::WriteZero.into());
                }
                Ok(n) => {
                    self.wrote = true;
                    rest = rest.get(n..).unwrap_or_default();
                }
                Err(error) if error.kind() == io::ErrorKind::Interrupted => {}
                Err(error) => {
                    self.buffered = rest.to_vec();
                    return Err(error);
                }
            }
        }
        self.sink.flush()
    }
}

/// `click._compat.strip_ansi`: `bytes` without the matches of `\033\[[;?0-9]*[a-zA-Z]`.
pub(crate) fn strip_ansi(bytes: &[u8]) -> Vec<u8> {
    let mut out = Vec::with_capacity(bytes.len());
    let mut at = 0;
    while let Some(&byte) = bytes.get(at) {
        if byte == 0x1b && bytes.get(at + 1) == Some(&b'[') {
            let params = bytes
                .get(at + 2..)
                .unwrap_or_default()
                .iter()
                .take_while(|b| matches!(b, b';' | b'?' | b'0'..=b'9'))
                .count();
            if bytes
                .get(at + 2 + params)
                .is_some_and(u8::is_ascii_alphabetic)
            {
                at += 3 + params;
                continue;
            }
        }
        out.push(byte);
        at += 1;
    }
    out
}

/// What the exit status is when a write inside the verb failed: click's handler for a
/// broken pipe (`sys.exit(1)`), or the payload's boundary handler for any other error
/// (`raise SystemExit(1)`).
pub(crate) const WRITE_FAILED: u8 = 1;

/// What the interpreter exits with when flushing a standard stream at exit failed.
pub(crate) const FLUSH_FAILED: u8 = 120;

/// Why an answer is left unwritten ([`Played::Unwritten`]).
pub(crate) const UNWRITTEN: &str =
    "a write that failed before any byte was written, in words the shim cannot give";

/// How playing an answer ended.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub(crate) enum Played {
    /// Written as Python writes it; the process's exit status.
    Exited(u8),
    /// Nothing reached either stream, and what Python would write next is not something
    /// the shim can: a write failed with an error other than a broken pipe inside the
    /// verb (the payload's `cli_command_error` event carries a timestamp), or at exit
    /// without the interpreter or the error's words the exit message needs. The payload,
    /// handed the invocation, writes it.
    Unwritten,
}

/// Whether `error` is a broken pipe (`EPIPE`): the one write error click handles.
fn broken_pipe(error: &io::Error) -> bool {
    match error.raw_os_error() {
        Some(raw) => raw == rustix::io::Errno::PIPE.raw_os_error(),
        None => error.kind() == io::ErrorKind::BrokenPipe,
    }
}

/// `str(type(exc).__name__) + ": " + str(exc)` for the `OSError` the payload raises when
/// a write fails with `error`: the subclass its errno selects, then `[Errno <n>]
/// <strerror>`. `None` for an error without an errno, and for the two a buffered write
/// treats apart: `EAGAIN` (a `BlockingIOError` with its own words) and `EINTR` (retried).
pub(crate) fn raised(error: &io::Error) -> Option<String> {
    use rustix::io::Errno;
    let raw = match error.raw_os_error() {
        Some(raw) => raw,
        None if error.kind() == io::ErrorKind::BrokenPipe => Errno::PIPE.raw_os_error(),
        None => return None,
    };
    let class = match Errno::from_raw_os_error(raw) {
        Errno::AGAIN | Errno::INTR => return None,
        Errno::PERM | Errno::ACCESS => "PermissionError",
        Errno::NOENT => "FileNotFoundError",
        Errno::SRCH => "ProcessLookupError",
        Errno::CHILD => "ChildProcessError",
        Errno::EXIST => "FileExistsError",
        Errno::NOTDIR => "NotADirectoryError",
        Errno::ISDIR => "IsADirectoryError",
        Errno::PIPE | Errno::SHUTDOWN => "BrokenPipeError",
        Errno::CONNABORTED => "ConnectionAbortedError",
        Errno::CONNRESET => "ConnectionResetError",
        Errno::TIMEDOUT => "TimeoutError",
        Errno::CONNREFUSED => "ConnectionRefusedError",
        Errno::ALREADY | Errno::INPROGRESS => "BlockingIOError",
        _ => "OSError",
    };
    // `strerror`, as `std::io::Error` words it before its own ` (os error <n>)`.
    let words = io::Error::from_raw_os_error(raw).to_string();
    let strerror = words
        .strip_suffix(&format!(" (os error {raw})"))
        .unwrap_or(&words);
    Some(format!("{class}: [Errno {raw}] {strerror}"))
}

/// Plays `ops` as the payload would, on `out` and `err` as Python sees them, then the
/// verb's exit with `code`. `interpreter` decides how a [`Op::Write`] is buffered and how
/// the exit words a failed `sys.stdout` flush.
pub(crate) fn play(
    ops: &[Op<'_>],
    code: u8,
    interpreter: Option<Interpreter>,
    out: (&mut dyn Write, Descriptor),
    err: (&mut dyn Write, Descriptor),
) -> Played {
    let mut stdout = PyStream::new(out, false, interpreter);
    let mut stderr = PyStream::new(err, true, interpreter);
    let wrote = |stdout: &PyStream<'_>, stderr: &PyStream<'_>| stdout.wrote || stderr.wrote;
    let mut status = code;
    let mut pacified = false;
    for op in ops {
        let done = match *op {
            Op::Print(Stream::Stdout, bytes) => stdout.write(bytes).and_then(|()| stdout.flush()),
            Op::Print(Stream::Stderr, bytes) => stderr.write(bytes).and_then(|()| stderr.flush()),
            Op::Echo(Stream::Stdout, bytes) => stdout.echo(bytes),
            Op::Echo(Stream::Stderr, bytes) => stderr.echo(bytes),
            Op::Write(Stream::Stdout, bytes) => stdout.write(bytes),
            Op::Write(Stream::Stderr, bytes) => stderr.write(bytes),
        };
        let Err(error) = done else {
            continue;
        };
        // The error leaves the verb: nothing more of it is written.
        if broken_pipe(&error) {
            // Click exits 1 and wraps both streams so that their flush at exit ignores a
            // broken pipe.
            pacified = true;
        } else if !wrote(&stdout, &stderr) {
            return Played::Unwritten;
        } else if let Some(raised) = raised(&error) {
            // Past click, the payload's boundary handler logs `cli_command_error` (left
            // out: its timestamp), echoes this and exits 1. If stderr is the stream that
            // failed, the echo fails too, and so does stderr's flush at exit.
            let _ = stderr.echo(format!("\u{2717} {raised}\n").as_bytes());
        }
        status = WRITE_FAILED;
        break;
    }
    // `logging.shutdown` (an `atexit` hook) flushes the stderr handler, errors ignored.
    let _ = stderr.flush();
    // `flush_std_files`: stdout, then stderr.
    if let Err(error) = stdout.flush() {
        if !pacified {
            match interpreter.and_then(|i| i.stdout_unflushed(&error)) {
                Some(words) => {
                    let _ = stderr.write(&words).and_then(|()| stderr.flush());
                }
                None if !wrote(&stdout, &stderr) => return Played::Unwritten,
                None => {}
            }
            status = FLUSH_FAILED;
        }
    }
    if stderr.flush().is_err() && !pacified {
        status = FLUSH_FAILED;
    }
    Played::Exited(status)
}

#[cfg(test)]
mod tests {
    #![allow(clippy::unwrap_used, clippy::expect_used, clippy::panic)]

    use std::cell::RefCell;
    use std::path::PathBuf;
    use std::rc::Rc;

    use super::*;

    /// Which stream wrote what, in order.
    type Log = Rc<RefCell<Vec<(Stream, Vec<u8>)>>>;

    /// A sink recording which stream wrote what, in order, into one shared log; or one
    /// that takes `room` bytes and then fails every write with the errno `fails` (a
    /// closed pipe's `EPIPE`, a full device's `ENOSPC`, a file at its size limit's
    /// `EFBIG`).
    struct Tap {
        log: Log,
        stream: Stream,
        fails: Option<i32>,
        room: usize,
    }

    impl Write for Tap {
        fn write(&mut self, buf: &[u8]) -> io::Result<usize> {
            let mut took = buf.len();
            if let Some(errno) = self.fails {
                if self.room == 0 {
                    return Err(io::Error::from_raw_os_error(errno));
                }
                took = took.min(self.room);
                self.room -= took;
            }
            let bytes = buf.get(..took).unwrap_or_default().to_vec();
            self.log.borrow_mut().push((self.stream, bytes));
            Ok(took)
        }

        fn flush(&mut self) -> io::Result<()> {
            Ok(())
        }
    }

    const EPIPE: i32 = rustix::io::Errno::PIPE.raw_os_error();
    const ENOSPC: i32 = rustix::io::Errno::NOSPC.raw_os_error();
    const EFBIG: i32 = rustix::io::Errno::FBIG.raw_os_error();

    struct Got {
        log: Vec<(Stream, Vec<u8>)>,
        status: u8,
    }

    impl Got {
        fn merged(&self) -> Vec<u8> {
            self.log.iter().flat_map(|(_, b)| b.clone()).collect()
        }

        fn of(&self, stream: Stream) -> Vec<u8> {
            self.log
                .iter()
                .filter(|(s, _)| *s == stream)
                .flat_map(|(_, b)| b.clone())
                .collect()
        }
    }

    fn played(ops: &[Op<'_>], minor: u32, out: Descriptor, closed: [bool; 2]) -> Got {
        let fails = closed.map(|closed| closed.then_some(EPIPE));
        played_failing(ops, Interpreter::of_minor(minor), out, fails).unwrap()
    }

    /// `ops` played with each stream failing with its errno, if it has one; `None` for an
    /// answer left unwritten.
    fn played_failing(
        ops: &[Op<'_>],
        interpreter: Option<Interpreter>,
        out: Descriptor,
        fails: [Option<i32>; 2],
    ) -> Option<Got> {
        played_partly(
            ops,
            interpreter,
            out,
            fails.map(|f| f.map(|errno| (0, errno))),
        )
    }

    /// [`played_failing`], each failing stream first taking the bytes its `(room, errno)`
    /// gives it room for.
    fn played_partly(
        ops: &[Op<'_>],
        interpreter: Option<Interpreter>,
        out: Descriptor,
        fails: [Option<(usize, i32)>; 2],
    ) -> Option<Got> {
        let log = Rc::new(RefCell::new(Vec::new()));
        let tap = |stream, fails: Option<(usize, i32)>| Tap {
            log: Rc::clone(&log),
            stream,
            fails: fails.map(|(_, errno)| errno),
            room: fails.map_or(0, |(room, _)| room),
        };
        let [out_fails, err_fails] = fails;
        let (mut o, mut e) = (
            tap(Stream::Stdout, out_fails),
            tap(Stream::Stderr, err_fails),
        );
        let played = play(
            ops,
            4,
            interpreter,
            (&mut o, out),
            (&mut e, Descriptor::PIPE),
        );
        let log = log.borrow().clone();
        match played {
            Played::Exited(status) => Some(Got { log, status }),
            Played::Unwritten => {
                assert!(log.is_empty(), "left unwritten after writing {log:?}");
                None
            }
        }
    }

    use Op::{Echo, Print, Write as W};
    use Stream::{Stderr, Stdout};

    #[test]
    fn the_interpreter_comes_from_the_site_path() {
        let site = |p: &str| Interpreter::of_site(&PathBuf::from(p));
        assert_eq!(
            site("/e/lib/python3.12/site-packages"),
            Interpreter::of_minor(12)
        );
        assert_eq!(site("/e/lib/python3.14/site-packages").unwrap().minor, 14);
        // The last version component counts: a directory further up named so does not.
        assert_eq!(
            site("/home/python3.14/env/lib/python3.12/site-packages"),
            Interpreter::of_minor(12)
        );
        // Unmeasured, or no version in the path: unknown.
        for path in [
            "/e/lib/python3.13/site-packages",
            "/python3.12/e/lib/python3.13/site-packages",
            "/e/lib/site-packages",
            "/e/python3.x",
        ] {
            assert_eq!(site(path), None, "{path}");
        }
    }

    #[test]
    fn a_small_forwarded_stdout_goes_out_at_exit_after_stderr_lines() {
        for minor in KNOWN_MINORS {
            let got = played(
                &[W(Stdout, b"rows\n"), W(Stderr, b"warn\n")],
                minor,
                Descriptor::PIPE,
                [false, false],
            );
            assert_eq!(got.merged(), b"warn\nrows\n", "3.{minor}");
            assert_eq!(got.status, 4);
            // Stderr without a newline waits for the exit too, and logging's shutdown
            // flushes it ahead of stdout.
            let got = played(
                &[W(Stdout, b"rows\n"), W(Stderr, b"warn")],
                minor,
                Descriptor::PIPE,
                [false, false],
            );
            assert_eq!(got.merged(), b"warnrows\n", "3.{minor}");
        }
    }

    #[test]
    fn a_large_forwarded_stdout_goes_out_at_once_by_the_interpreters_sizes() {
        for (minor, size, first) in [
            (12, CHUNK - 1, false),
            (12, CHUNK, true),
            (11, CHUNK, true),
            (14, CHUNK, false),
            (14, 131_071, false),
            (14, 131_072, true),
        ] {
            let big = vec![b'x'; size];
            let got = played(
                &[W(Stdout, &big), W(Stderr, b"E\n")],
                minor,
                Descriptor::PIPE,
                [false, false],
            );
            let at = got.merged().iter().position(|b| *b == b'E').unwrap();
            assert_eq!(at == size, first, "3.{minor} {size}");
            assert_eq!(got.of(Stdout).len(), size);
        }
        // A file whose block size is larger keeps more on 3.12.
        let big = vec![b'x'; CHUNK];
        let file = Descriptor {
            tty: false,
            blksize: 65_536,
        };
        let got = played(
            &[W(Stdout, &big), W(Stderr, b"E\n")],
            12,
            file,
            [false, false],
        );
        assert_eq!(got.merged().first(), Some(&b'E'));
    }

    #[test]
    fn a_terminal_line_buffers_stdout() {
        let tty = Descriptor {
            tty: true,
            blksize: 1024,
        };
        let got = played(
            &[W(Stdout, b"rows\n"), W(Stderr, b"warn\n")],
            12,
            tty,
            [false, false],
        );
        assert_eq!(got.merged(), b"rows\nwarn\n");
        let got = played(
            &[W(Stdout, b"rows"), W(Stderr, b"warn\n")],
            12,
            tty,
            [false, false],
        );
        assert_eq!(got.merged(), b"warn\nrows");
    }

    #[test]
    fn an_echo_flushes_what_its_stream_held() {
        // `work ready`'s hint is echoed after bd's stderr: both go out before stdout.
        let got = played(
            &[
                W(Stdout, b"rows\n"),
                W(Stderr, b"warn"),
                Echo(Stderr, b"hint\n"),
            ],
            12,
            Descriptor::PIPE,
            [false, false],
        );
        assert_eq!(got.merged(), b"warnhint\nrows\n");
        // Echoes alone keep their order.
        let got = played(
            &[Echo(Stdout, b"7\n"), Echo(Stderr, b"layer\n")],
            12,
            Descriptor::PIPE,
            [false, false],
        );
        assert_eq!(got.merged(), b"7\nlayer\n");
    }

    #[test]
    fn an_echo_strips_csi_sequences_off_a_terminal_only() {
        assert_eq!(strip_ansi(b"a\x1b[1mB\x1b[0m"), b"aB");
        assert_eq!(strip_ansi(b"\x1b[?25l\x1b[2Kx\x1b[;m"), b"x");
        // An OSC sequence, a lone escape, a CSI without its letter: kept.
        for kept in [
            &b"\x1b]8;;x\x1b\\l"[..],
            b"\x1b",
            b"\x1b[",
            b"\x1b[12",
            b"\x1b[1;~",
        ] {
            assert_eq!(strip_ansi(kept), kept, "{kept:?}");
        }
        let got = played(
            &[Echo(Stdout, b"a\x1b[1mb\n")],
            12,
            Descriptor::PIPE,
            [false, false],
        );
        assert_eq!(got.merged(), b"ab\n");
        let tty = Descriptor {
            tty: true,
            blksize: 1024,
        };
        let got = played(&[Echo(Stdout, b"a\x1b[1mb\n")], 12, tty, [false, false]);
        assert_eq!(got.merged(), b"a\x1b[1mb\n");
        // A print is not stripped.
        let got = played(
            &[Print(Stderr, b"a\x1b[1mb\n")],
            12,
            Descriptor::PIPE,
            [false, false],
        );
        assert_eq!(got.merged(), b"a\x1b[1mb\n");
    }

    #[test]
    fn a_failed_echo_ends_the_verb_with_status_1() {
        for closed in [[true, false], [false, true]] {
            let got = played(
                &[
                    Print(Stderr, b"banner\n"),
                    Echo(Stdout, b"7\n"),
                    Echo(Stderr, b"layer\n"),
                ],
                12,
                Descriptor::PIPE,
                closed,
            );
            assert_eq!(got.status, WRITE_FAILED, "{closed:?}");
            // Stdout closed: the banner went out, the layer line never did.
            if closed[0] {
                assert_eq!(got.of(Stderr), b"banner\n");
            } else {
                assert!(got.log.is_empty());
            }
        }
    }

    #[test]
    fn a_forwarded_stdout_that_cannot_be_flushed_at_exit_exits_120_with_the_interpreters_words() {
        for minor in KNOWN_MINORS {
            let got = played(
                &[W(Stdout, b"rows\n"), W(Stderr, b"warn")],
                minor,
                Descriptor::PIPE,
                [true, false],
            );
            assert_eq!(got.status, FLUSH_FAILED, "3.{minor}");
            let mut want = b"warn".to_vec();
            let words = Interpreter::of_minor(minor)
                .unwrap()
                .stdout_unflushed(&io::Error::from_raw_os_error(EPIPE))
                .unwrap();
            want.extend_from_slice(&words);
            assert_eq!(got.of(Stderr), want, "3.{minor}");
        }
        // A large stdout fails inside the verb: status 1, and bd's stderr is never written.
        let big = vec![b'x'; CHUNK];
        let got = played(
            &[W(Stdout, &big), W(Stderr, b"warn\n")],
            12,
            Descriptor::PIPE,
            [true, false],
        );
        assert_eq!((got.status, got.log.is_empty()), (WRITE_FAILED, true));
    }

    #[test]
    fn a_forwarded_stderr_that_cannot_be_written() {
        // A line fails inside the verb (status 1); stdout still goes out at exit.
        let got = played(
            &[W(Stdout, b"rows\n"), W(Stderr, b"warn\n")],
            12,
            Descriptor::PIPE,
            [false, true],
        );
        assert_eq!(
            (got.status, got.of(Stdout)),
            (WRITE_FAILED, b"rows\n".to_vec())
        );
        // Without a newline it fails at exit: status 120, nothing said.
        let got = played(
            &[W(Stdout, b"rows\n"), W(Stderr, b"warn")],
            12,
            Descriptor::PIPE,
            [false, true],
        );
        assert_eq!(
            (got.status, got.of(Stdout)),
            (FLUSH_FAILED, b"rows\n".to_vec())
        );
    }

    #[test]
    fn a_failed_write_is_worded_by_its_errno_as_python_raises_it() {
        let raised_by = |errno| raised(&io::Error::from_raw_os_error(errno));
        assert_eq!(
            raised_by(EPIPE).as_deref(),
            Some("BrokenPipeError: [Errno 32] Broken pipe")
        );
        assert_eq!(
            raised_by(ENOSPC).as_deref(),
            Some("OSError: [Errno 28] No space left on device")
        );
        assert_eq!(
            raised_by(rustix::io::Errno::ACCESS.raw_os_error()).as_deref(),
            Some("PermissionError: [Errno 13] Permission denied")
        );
        // A buffered write's EAGAIN and EINTR are not worded, nor an error without errno.
        for errno in [rustix::io::Errno::AGAIN, rustix::io::Errno::INTR] {
            assert_eq!(raised_by(errno.raw_os_error()), None);
        }
        assert_eq!(raised(&io::ErrorKind::WriteZero.into()), None);
        for minor in KNOWN_MINORS {
            let words = Interpreter::of_minor(minor)
                .unwrap()
                .stdout_unflushed(&io::Error::from_raw_os_error(ENOSPC))
                .unwrap();
            assert!(
                words.ends_with(b":\nOSError: [Errno 28] No space left on device\n")
                    || words.ends_with(b">\nOSError: [Errno 28] No space left on device\n"),
                "3.{minor}: {}",
                String::from_utf8_lossy(&words)
            );
        }
    }

    #[test]
    fn an_unflushed_print_fails_at_exit_with_status_120_in_the_interpreters_words() {
        // `bh --version`: a `print` without a flush, so stdout holds it until the exit.
        for minor in KNOWN_MINORS {
            for errno in [EPIPE, ENOSPC] {
                let got = played_failing(
                    &[W(Stdout, b"0.1.0\n")],
                    Interpreter::of_minor(minor),
                    Descriptor::PIPE,
                    [Some(errno), None],
                )
                .unwrap();
                let words = Interpreter::of_minor(minor)
                    .unwrap()
                    .stdout_unflushed(&io::Error::from_raw_os_error(errno))
                    .unwrap();
                assert_eq!(
                    (got.status, got.of(Stderr)),
                    (FLUSH_FAILED, words),
                    "3.{minor} errno {errno}"
                );
            }
        }
        // Without the interpreter the words are unknown, and nothing was written: the
        // payload writes it.
        let unwritten = played_failing(
            &[W(Stdout, b"0.1.0\n")],
            None,
            Descriptor::PIPE,
            [Some(EPIPE), None],
        );
        assert!(unwritten.is_none());
        // Written, it needs no interpreter.
        let got = played_failing(&[W(Stdout, b"0.1.0\n")], None, Descriptor::PIPE, [None; 2]);
        assert_eq!(
            got.map(|g| (g.merged(), g.status)),
            Some((b"0.1.0\n".to_vec(), 4))
        );
    }

    #[test]
    fn a_write_error_other_than_a_broken_pipe_before_any_byte_leaves_the_answer_unwritten() {
        let interpreter = Interpreter::of_minor(12);
        // An echo first, on either stream.
        for (first, fails) in [
            (Echo(Stdout, b"7\n"), [Some(ENOSPC), None]),
            (Echo(Stderr, b"layer\n"), [None, Some(ENOSPC)]),
        ] {
            let ops = [first, Echo(Stderr, b"layer\n")];
            assert!(
                played_failing(&ops, interpreter, Descriptor::PIPE, fails).is_none(),
                "{fails:?}"
            );
        }
        // A forward whose stderr line fails while its stdout is still buffered.
        let got = played_failing(
            &[W(Stdout, b"rows\n"), W(Stderr, b"warn\n")],
            interpreter,
            Descriptor::PIPE,
            [None, Some(ENOSPC)],
        );
        assert!(got.is_none());
    }

    #[test]
    fn a_write_error_other_than_a_broken_pipe_after_a_byte_is_reported_as_the_payload_does() {
        let interpreter = Interpreter::of_minor(12);
        // Stdout full after the banner: the boundary handler's echo (its timestamped event
        // left out), then the exit's words for stdout, and status 120.
        let got = played_failing(
            &[Print(Stderr, b"banner\n"), Echo(Stdout, b"7\n")],
            interpreter,
            Descriptor::PIPE,
            [Some(ENOSPC), None],
        )
        .unwrap();
        let mut want =
            b"banner\n\xe2\x9c\x97 OSError: [Errno 28] No space left on device\n".to_vec();
        want.extend(
            interpreter
                .unwrap()
                .stdout_unflushed(&io::Error::from_raw_os_error(ENOSPC))
                .unwrap(),
        );
        assert_eq!((got.status, got.of(Stderr)), (FLUSH_FAILED, want));
        // Stderr full after stdout was echoed: nothing more reaches stderr, and its flush
        // at exit fails (status 120).
        let got = played_failing(
            &[Echo(Stdout, b"7\n"), Echo(Stderr, b"layer\n")],
            interpreter,
            Descriptor::PIPE,
            [None, Some(ENOSPC)],
        )
        .unwrap();
        assert_eq!(
            (got.status, got.of(Stdout)),
            (FLUSH_FAILED, b"7\n".to_vec())
        );
        // A forward's large stdout went out before its stderr line failed: the same.
        let big = vec![b'x'; CHUNK];
        let got = played_failing(
            &[W(Stdout, &big), W(Stderr, b"warn\n")],
            interpreter,
            Descriptor::PIPE,
            [None, Some(ENOSPC)],
        )
        .unwrap();
        assert_eq!((got.status, got.of(Stdout)), (FLUSH_FAILED, big));
        // A forward whose small stdout fails only at exit, after its stderr: the exit's
        // words name the real error.
        let got = played_failing(
            &[W(Stdout, b"rows\n"), W(Stderr, b"warn\n")],
            interpreter,
            Descriptor::PIPE,
            [Some(ENOSPC), None],
        )
        .unwrap();
        assert_eq!(got.status, FLUSH_FAILED);
        assert!(got
            .of(Stderr)
            .ends_with(b"\nOSError: [Errno 28] No space left on device\n"));
    }

    /// The ops played, the interpreter, then the stdout and stderr they write.
    type Case<'a> = (&'a [Op<'a>], Option<Interpreter>, &'a [u8], Vec<u8>);

    /// A stdout that takes one byte and then fails with another error than a broken pipe
    /// (a file at its size limit, `EFBIG`), off a hit: the payload's boundary handler
    /// reports the error after its timestamped `cli_command_error` event (the line the
    /// shim leaves out, an unresolved residual in `docs/NATIVE.md`), and the interpreter
    /// fails the flush at exit in its own words, status 120. Without the interpreter (no
    /// payload the shim can see, or `--version` under any unknown one) those words are
    /// left out too: the residual this pins.
    #[test]
    fn a_stdout_that_fails_after_a_byte_ends_as_the_payload_does_but_its_event() {
        let known = Interpreter::of_minor(12);
        let exit_words = known
            .unwrap()
            .stdout_unflushed(&io::Error::from_raw_os_error(EFBIG))
            .unwrap();
        let echo = [Echo(Stdout, &b"3\n"[..])];
        let version = [W(Stdout, &b"0.49.3\n"[..])];
        let reported = "\u{2717} OSError: [Errno 27] File too large\n".as_bytes();
        let cases: [Case<'_>; 4] = [
            (&echo, known, b"3", [reported, &exit_words].concat()),
            (&echo, None, b"3", reported.to_vec()),
            (&version, known, b"0", exit_words.clone()),
            (&version, None, b"0", Vec::new()),
        ];
        for (ops, interpreter, stdout, stderr) in cases {
            let fails = [Some((1, EFBIG)), None];
            let got = played_partly(ops, interpreter, Descriptor::PIPE, fails).unwrap();
            assert_eq!(
                (got.status, got.of(Stdout), got.of(Stderr)),
                (FLUSH_FAILED, stdout.to_vec(), stderr),
                "{ops:?} under {interpreter:?}"
            );
        }
    }
}
