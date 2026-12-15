//! What reaches the standard streams, and in what order, when the Python payload prints
//! an answer (bh-6f57nv): a model of Python's `sys.stdout` / `sys.stderr` (a
//! `TextIOWrapper` over a `BufferedWriter`), of the two ways the payload writes to them,
//! and of what its exit does, so that a native answer reaches a reader of both streams at
//! once (a terminal, `2>&1`, an agent's capture) in Python's order, and ends as Python's
//! does when a stream cannot be written.
//!
//! **The three writes.** A flushed `print` (the authority banner) writes and flushes its
//! stream. An echo (`typer.echo`, which is `click.echo`) does the same after stripping
//! what looks like an ANSI CSI sequence (`ESC [ [;?0-9]* <letter>`) when the stream is
//! not a terminal ([`strip_ansi`]). A `bd` forward writes bd's captured output with
//! `sys.stdout.write` and `sys.stderr.write` (`work_reads.emit_forward`,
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
//! **A stream that cannot be written.** A failed write inside the verb raises out of it:
//! the rest of the answer is not written, click's handler for a broken pipe exits 1, and
//! at exit both streams are flushed with that error ignored. A failed flush at exit makes
//! the interpreter exit 120 instead of the verb's status, and a failed `sys.stdout` flush
//! is reported on stderr in the interpreter's own words
//! ([`Interpreter::stdout_unflushed`]). A write error other than a broken pipe (a full
//! device) is taken as one: Python would print a traceback there, which the shim cannot
//! reproduce (`docs/NATIVE.md`).
//!
//! An answer made only of echoes does not depend on the interpreter (each echo flushes,
//! so nothing is left for the exit); a forward does, so a port that forwards needs the
//! payload's interpreter version, known before it runs `bd` ([`Interpreter::of_site`]).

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
    /// `python3.<minor>` component of the path, when that minor version is a known one.
    pub(crate) fn of_site(site: &Path) -> Option<Self> {
        let minor = site.components().find_map(|part| {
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
    /// with a broken pipe (the default unraisable hook; the stream's encoding is
    /// UTF-8, the only locale a forwarding port answers under).
    fn stdout_unflushed(self) -> &'static [u8] {
        if self.minor >= 14 {
            b"Exception ignored while flushing sys.stdout:\nBrokenPipeError: [Errno 32] Broken pipe\n"
        } else {
            b"Exception ignored in: <_io.TextIOWrapper name='<stdout>' mode='w' encoding='utf-8'>\nBrokenPipeError: [Errno 32] Broken pipe\n"
        }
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
    /// `sys.<stream>.write`: buffered as the stream buffers.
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

    /// Writes `bytes` through; on failure they stay buffered, as `BufferedWriter` keeps
    /// what it could not write.
    fn raw(&mut self, bytes: &[u8]) -> io::Result<()> {
        let written = self.sink.write_all(bytes).and_then(|()| self.sink.flush());
        if written.is_err() {
            self.buffered = bytes.to_vec();
        }
        written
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
/// broken pipe (`sys.exit(1)`).
pub(crate) const WRITE_FAILED: u8 = 1;

/// What the interpreter exits with when flushing a standard stream at exit failed.
pub(crate) const FLUSH_FAILED: u8 = 120;

/// Plays `ops` as the payload would, on `out` and `err` as Python sees them, then the
/// verb's exit with `code`; the process's exit status. `interpreter` is needed only when
/// `ops` holds a [`Op::Write`].
pub(crate) fn play(
    ops: &[Op<'_>],
    code: u8,
    interpreter: Option<Interpreter>,
    out: (&mut dyn Write, Descriptor),
    err: (&mut dyn Write, Descriptor),
) -> u8 {
    let mut stdout = PyStream::new(out, false, interpreter);
    let mut stderr = PyStream::new(err, true, interpreter);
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
        if done.is_err() {
            // The error leaves the verb: nothing more of it is written, click exits 1 and
            // wraps both streams so that their flush at exit ignores a broken pipe.
            status = WRITE_FAILED;
            pacified = true;
            break;
        }
    }
    // `logging.shutdown` (an `atexit` hook) flushes the stderr handler, errors ignored.
    let _ = stderr.flush();
    // `flush_std_files`: stdout, then stderr.
    if stdout.flush().is_err() && !pacified {
        if let Some(interpreter) = interpreter {
            let _ = stderr
                .write(interpreter.stdout_unflushed())
                .and_then(|()| stderr.flush());
        }
        status = FLUSH_FAILED;
    }
    if stderr.flush().is_err() && !pacified {
        status = FLUSH_FAILED;
    }
    status
}

#[cfg(test)]
mod tests {
    #![allow(clippy::unwrap_used, clippy::expect_used, clippy::panic)]

    use std::cell::RefCell;
    use std::path::PathBuf;
    use std::rc::Rc;

    use super::*;

    /// A sink recording which stream wrote what, in order, into one shared log; or one
    /// whose every write fails as a closed pipe's does.
    /// Which stream wrote what, in order.
    type Log = Rc<RefCell<Vec<(Stream, Vec<u8>)>>>;

    struct Tap {
        log: Log,
        stream: Stream,
        closed: bool,
    }

    impl Write for Tap {
        fn write(&mut self, buf: &[u8]) -> io::Result<usize> {
            if self.closed {
                return Err(io::ErrorKind::BrokenPipe.into());
            }
            self.log.borrow_mut().push((self.stream, buf.to_vec()));
            Ok(buf.len())
        }

        fn flush(&mut self) -> io::Result<()> {
            if self.closed {
                return Err(io::ErrorKind::BrokenPipe.into());
            }
            Ok(())
        }
    }

    struct Played {
        log: Vec<(Stream, Vec<u8>)>,
        status: u8,
    }

    impl Played {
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

    fn played(ops: &[Op<'_>], minor: u32, out: Descriptor, closed: [bool; 2]) -> Played {
        let log = Rc::new(RefCell::new(Vec::new()));
        let tap = |stream, closed| Tap {
            log: Rc::clone(&log),
            stream,
            closed,
        };
        let (mut o, mut e) = (
            tap(Stream::Stdout, closed[0]),
            tap(Stream::Stderr, closed[1]),
        );
        let status = play(
            ops,
            4,
            Interpreter::of_minor(minor),
            (&mut o, out),
            (&mut e, Descriptor::PIPE),
        );
        let log = log.borrow().clone();
        Played { log, status }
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
        // Unmeasured, or no version in the path: unknown.
        for path in [
            "/e/lib/python3.13/site-packages",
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
            want.extend_from_slice(Interpreter::of_minor(minor).unwrap().stdout_unflushed());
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
}
