//! Native dispatch (Rust ADR Decisions 4 and 9): run a command in the shim only when it
//! is positively recognised and its port can answer it exactly as the Python payload
//! would; otherwise hand it to the payload untouched.
//!
//! [`run`] is entered from [`crate::run`] for the `bh` entry only, before the payload is
//! looked for. In order:
//!
//! 1. `BH_NATIVE`. Unset or empty: native ports may run. `0`: everything goes to Python.
//!    Any other value is reserved (ADR Decision 4) and also goes to Python: the shim does
//!    not guess what a reserved value means. `bh --version` / `-V` alone is answered here
//!    from the embedded lockstep package version, with no payload ([`version`]); it has
//!    no catalog operation.
//! 2. The argv must be UTF-8 and recognised ([`argv::recognise`]): it walks the
//!    compiled-in command tree to one operation that the ownership table lists, and
//!    parses completely through the INTERIM overlay ([`overlay`]). Help, `--`,
//!    completion, root options, unknown flags and parse errors are not recognised.
//! 3. The operation's handler ([`ops`]) decides. It returns [`Handled::Done`] with the
//!    bytes to print and the exit status, or [`Handled::Delegate`]. A handler decides
//!    BEFORE anything is printed or changed: it only returns output, and this module
//!    writes it. So a delegation is always verbatim forwarding, never a half-answered
//!    command.
//!
//! Delegation is not an error and prints nothing: the payload answers as if the shim had
//! never looked (ADR Decision 4, "the worst a missing port can cost is the Python latency
//! of today").

use std::cell::OnceCell;
use std::ffi::OsString;
use std::io::Write;
use std::path::{Path, PathBuf};
use std::process::ExitCode;

pub(crate) mod argv;
pub mod capture;
pub mod config;
pub mod counter;
mod env;
mod ops;
pub mod overlay;

pub(crate) use env::Env;

/// The variable that switches native ports off (ADR Decision 4).
pub const NATIVE_VAR: &str = "BH_NATIVE";

/// What a handler decided.
#[derive(Debug, PartialEq, Eq)]
pub(crate) enum Handled {
    /// The command is answered: print this and exit with it.
    Done(Finished),
    /// Hand the invocation to the payload, unchanged. The reason is for tests and review;
    /// nothing prints it.
    Delegate(&'static str),
}

/// A finished native answer.
#[derive(Debug, Default, PartialEq, Eq)]
pub(crate) struct Finished {
    /// Bytes for stderr that go out, flushed, before anything else: the startup lines
    /// Python's root callback prints before the verb runs (the authority banner of a
    /// verified entry hit). Handlers leave this empty; [`decide`] fills it in.
    pub(crate) startup: Vec<u8>,
    /// Bytes for stdout.
    pub(crate) stdout: Vec<u8>,
    /// Bytes for stderr, after stdout.
    pub(crate) stderr: Vec<u8>,
    /// The exit status.
    pub(crate) code: u8,
    /// Whether Python writes this stdout with `sys.stdout.write` (a `bd` forward,
    /// `work_reads.emit_forward` / `forward_ready_plain`) rather than an echo that
    /// flushes. Off a terminal that stdout is block-buffered (a single write of 8192 or
    /// more encoded bytes goes out at once, a smaller one waits for the exit) while
    /// stderr goes out as written, so where both streams carry output, Python's order
    /// in a merged capture turns on the size of stdout and on whether it is a
    /// terminal.
    pub(crate) stdout_buffered: bool,
}

/// A standard stream [`run`] writes to.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub(crate) enum Stream {
    Stdout,
    Stderr,
}

impl Finished {
    /// What [`run`] writes, in order, each flushed before the next. The startup lines
    /// come first, as Python's `emit_banner` prints them flushed before the command
    /// body; so a reader of both streams at once (a terminal, `2>&1`, an agent's
    /// capture) sees the banner ahead of the answer, as it does from the payload.
    /// Then stdout, then stderr.
    pub(crate) fn writes(&self) -> [(Stream, &[u8]); 3] {
        [
            (Stream::Stderr, &self.startup),
            (Stream::Stdout, &self.stdout),
            (Stream::Stderr, &self.stderr),
        ]
    }

    /// Everything this answer writes to stderr, in order.
    fn whole_stderr(&self) -> Vec<u8> {
        [self.startup.as_slice(), &self.stderr].concat()
    }

    /// Both streams as one reader of them would see the writes, in order.
    fn merged(&self) -> Vec<u8> {
        self.writes()
            .iter()
            .flat_map(|(_, bytes)| bytes.iter().copied())
            .collect()
    }
}

/// What a handler may look at: the environment and the working directory of this
/// invocation, and what the schema-2 effective-config entry reader takes from outside
/// them.
#[derive(Debug)]
pub(crate) struct Context {
    pub(crate) env: Env,
    pub(crate) cwd: PathBuf,
    /// The wall clock and the payload the entry reader checks an entry against
    /// ([`config::entry::Inputs`]): the real ones, unless a test fixed them.
    pub(crate) entry: config::entry::Inputs,
    /// The startup lines Python would print on stderr, flushed, before the command's own
    /// output (the authority banner of a verified entry hit, [`config::load_read`]).
    /// [`decide`] moves them into a native answer's [`Finished::startup`], which [`run`]
    /// writes before the answer's stdout and stderr.
    pub(crate) startup: OnceCell<Vec<u8>>,
}

impl Context {
    /// The context of an invocation in `env` and `cwd`, with the real clock and payload.
    pub(crate) fn new(env: Env, cwd: PathBuf) -> Self {
        Self {
            env,
            cwd,
            entry: config::entry::Inputs::default(),
            startup: OnceCell::new(),
        }
    }
}

/// Whether `BH_NATIVE` lets native ports run.
fn native_enabled(env: &Env) -> bool {
    env.get(NATIVE_VAR).is_none_or(std::ffi::OsStr::is_empty)
}

/// `bh --version` / `bh -V` as the whole argv: the lockstep package version (ADR Decision
/// 6), which is what the payload prints (`importlib.metadata.version`,
/// `cli_entrypoint.py`). It has no catalog operation, so it is not in the ownership
/// table. Anything else, a further argument included, is not recognised and goes to the
/// payload.
fn version(args: &[String]) -> Option<Finished> {
    match args {
        [flag] if flag == "--version" || flag == "-V" => Some(Finished {
            stdout: format!("{}\n", crate::PACKAGE_VERSION).into_bytes(),
            ..Finished::default()
        }),
        _ => None,
    }
}

/// The decision for `args` (the argv after the program name) in `ctx`, without printing.
pub(crate) fn decide(args: &[OsString], ctx: &Context) -> Handled {
    if !native_enabled(&ctx.env) {
        return Handled::Delegate("BH_NATIVE forces the Python payload");
    }
    let Some(args) = args
        .iter()
        .map(|a| a.to_str().map(str::to_string))
        .collect::<Option<Vec<String>>>()
    else {
        return Handled::Delegate("an argument that is not UTF-8");
    };
    if let Some(answer) = version(&args) {
        return Handled::Done(answer);
    }
    let invocation = match argv::recognise(&args) {
        Ok(invocation) => invocation,
        Err(reason) => return Handled::Delegate(reason),
    };
    let decided = match ops::handler(invocation.operation.name) {
        Some(handle) => handle(&invocation, ctx),
        None => Handled::Delegate("no native handler"),
    };
    match (decided, ctx.startup.get()) {
        (Handled::Done(done), Some(startup)) => on_a_hit(done, startup),
        (decided, _) => decided,
    }
}

/// Why a `bd` forward with output on both streams delegates on a verified entry hit.
const BOTH_STREAMS_ON_A_HIT: &str =
    "a bd forward with output on both streams on a hit (Python's merged order turns on its stdout buffering)";

/// A native answer on a verified entry hit, whose startup lines are `startup`: the answer
/// with them, or a delegation.
///
/// Python's root callback prints the startup lines to stderr, flushed, before the verb
/// runs: kept apart from the answer's stderr so they are written ahead of its stdout too,
/// not only ahead of the rest of stderr.
///
/// A `bd` forward ([`Finished::stdout_buffered`]) answers only when at most one stream
/// carries output after them: the order Python writes its two streams in on a pipe is not
/// the order a native answer can promise (bd's stderr, the `work ready` truncation hint,
/// then a small stdout at exit; or a large stdout first). The forward is a read, so the
/// payload simply runs `bd` again. Off a hit the same order question is the audit bead's
/// (bh-6f57nv).
fn on_a_hit(mut done: Finished, startup: &[u8]) -> Handled {
    if done.stdout_buffered && !done.stdout.is_empty() && !done.stderr.is_empty() {
        return Handled::Delegate(BOTH_STREAMS_ON_A_HIT);
    }
    done.startup = startup.to_vec();
    Handled::Done(done)
}

/// What the startup lines' failed write exits with: Python's banner `print` raises (a
/// closed stderr pipe's `EPIPE`, or any other error), and click exits 1 before the verb
/// runs, its stdout empty.
const STARTUP_UNWRITTEN: u8 = 1;

/// Writes `finished` to `out` and `err` in [`Finished::writes`] order, each flushed; the
/// exit status.
///
/// The startup lines go first. If they cannot be written, nothing more is: Python's verb
/// never runs then ([`STARTUP_UNWRITTEN`]). Every `bd` a native answer runs has already
/// run by then (a read: [`decide`] runs it to know whether to delegate, and a delegation
/// must print nothing), so none starts after a failed banner.
///
/// After them, a stream that cannot be written loses its bytes and the exit status is
/// the answer's. Where that differs from Python (a closed stdout: Python's click reports
/// `EPIPE` its own way, or a buffered `sys.stdout.write` fails at exit with status 120)
/// it does so with or without an entry hit: those are the audit bead's (bh-6f57nv).
///
/// A standard stream that was closed outright never reaches here as one: the Rust
/// runtime opens `/dev/null` on a closed descriptor 0, 1 or 2 before `main`, and a
/// delegation hands the payload that same `/dev/null`.
fn write_answer(finished: &Finished, out: &mut dyn Write, err: &mut dyn Write) -> u8 {
    for (at, (stream, bytes)) in finished.writes().into_iter().enumerate() {
        if bytes.is_empty() {
            continue;
        }
        let sink: &mut dyn Write = match stream {
            Stream::Stdout => &mut *out,
            Stream::Stderr => &mut *err,
        };
        let written = sink.write_all(bytes).and_then(|()| sink.flush());
        if at == 0 && written.is_err() {
            return STARTUP_UNWRITTEN;
        }
    }
    finished.code
}

/// A stderr every write to fails as a closed pipe's does (`EPIPE`).
struct ClosedPipe;

impl Write for ClosedPipe {
    fn write(&mut self, _: &[u8]) -> std::io::Result<usize> {
        Err(std::io::ErrorKind::BrokenPipe.into())
    }

    fn flush(&mut self) -> std::io::Result<()> {
        Err(std::io::ErrorKind::BrokenPipe.into())
    }
}

/// The conformance seam (tests only; not part of any interface): the native decision for
/// `args` under exactly `vars` in `cwd`, with the schema-2 entry reader's wall clock
/// fixed at `now` and the payload it checks an entry's `code` against fixed at `package`
/// (the resolved package directory) and `purelib`. `Ok((stdout, stderr, exit code))` for
/// a native answer, `Err(reason)` for a delegation.
///
/// # Errors
///
/// The delegation reason when the shim would hand the invocation to the payload.
#[doc(hidden)]
pub fn decide_for_conformance(
    args: &[OsString],
    vars: Vec<(OsString, OsString)>,
    cwd: &Path,
    now: f64,
    package: &Path,
    purelib: &Path,
) -> Result<(Vec<u8>, Vec<u8>, u8), &'static str> {
    let mut ctx = Context::new(Env::from_vars(vars), cwd.to_path_buf());
    ctx.entry = config::entry::Inputs::fixed(now, package, purelib);
    match decide(args, &ctx) {
        Handled::Done(done) => Ok((done.stdout.clone(), done.whole_stderr(), done.code)),
        Handled::Delegate(reason) => Err(reason),
    }
}

/// [`decide_for_conformance`] with both streams merged into one, in the order [`run`]
/// writes them (tests only; not part of any interface): `Ok((merged bytes, exit code))`
/// for a native answer, `Err(reason)` for a delegation. This is what a terminal, a
/// `2>&1` or an agent capturing both streams on one pipe reads.
///
/// # Errors
///
/// The delegation reason when the shim would hand the invocation to the payload.
#[doc(hidden)]
pub fn decide_merged_for_conformance(
    args: &[OsString],
    vars: Vec<(OsString, OsString)>,
    cwd: &Path,
    now: f64,
    package: &Path,
    purelib: &Path,
) -> Result<(Vec<u8>, u8), &'static str> {
    let mut ctx = Context::new(Env::from_vars(vars), cwd.to_path_buf());
    ctx.entry = config::entry::Inputs::fixed(now, package, purelib);
    match decide(args, &ctx) {
        Handled::Done(done) => Ok((done.merged(), done.code)),
        Handled::Delegate(reason) => Err(reason),
    }
}

/// [`decide_for_conformance`] written as [`run`] writes it with stderr a pipe whose
/// reader has gone, every write to it failing with `EPIPE` (tests only; not part of any
/// interface): `Ok((stdout bytes, exit code))` for a native answer, `Err(reason)` for a
/// delegation.
///
/// # Errors
///
/// The delegation reason when the shim would hand the invocation to the payload.
#[doc(hidden)]
pub fn closed_stderr_for_conformance(
    args: &[OsString],
    vars: Vec<(OsString, OsString)>,
    cwd: &Path,
    now: f64,
    package: &Path,
    purelib: &Path,
) -> Result<(Vec<u8>, u8), &'static str> {
    let mut ctx = Context::new(Env::from_vars(vars), cwd.to_path_buf());
    ctx.entry = config::entry::Inputs::fixed(now, package, purelib);
    match decide(args, &ctx) {
        Handled::Done(done) => {
            let mut stdout = Vec::new();
            let code = write_answer(&done, &mut stdout, &mut ClosedPipe);
            Ok((stdout, code))
        }
        Handled::Delegate(reason) => Err(reason),
    }
}

/// Runs `args` natively when a port can answer them: `Some(exit code)` once the answer is
/// written, `None` to forward to the payload (nothing has been written then).
pub(crate) fn run(args: &[OsString]) -> Option<ExitCode> {
    let env = Env::capture();
    // A working directory that cannot be read is something only Python should report.
    let Ok(cwd) = std::env::current_dir() else {
        counter::record(
            &env,
            args,
            &Handled::Delegate("an unreadable working directory"),
        );
        return None;
    };
    let ctx = Context::new(env, cwd);
    let decided = decide(args, &ctx);
    // The fallback counter (opt-in; a lookup in `ctx.env` while off). It records before
    // anything is printed and can never change what is.
    counter::record(&ctx.env, args, &decided);
    match decided {
        Handled::Delegate(_) => None,
        Handled::Done(finished) => {
            let code = write_answer(
                &finished,
                &mut std::io::stdout().lock(),
                &mut std::io::stderr().lock(),
            );
            Some(ExitCode::from(code))
        }
    }
}

#[cfg(test)]
mod tests {
    #![allow(clippy::unwrap_used, clippy::expect_used, clippy::panic)]

    use super::*;

    fn ctx(pairs: &[(&str, &str)]) -> Context {
        Context::new(Env::of(pairs), PathBuf::from("/"))
    }

    fn args(words: &[&str]) -> Vec<OsString> {
        words.iter().map(OsString::from).collect()
    }

    #[test]
    fn the_bare_version_flags_answer_the_embedded_version() {
        for flag in ["--version", "-V"] {
            let Handled::Done(done) = decide(&args(&[flag]), &ctx(&[])) else {
                panic!("{flag} was not answered");
            };
            assert_eq!(
                done.stdout,
                format!("{}\n", crate::PACKAGE_VERSION).into_bytes()
            );
            assert_eq!((done.stderr.is_empty(), done.code), (true, 0));
        }
        for argv in [
            &["--version", "x"][..],
            &["x", "--version"],
            &["--hive", "h", "-V"],
        ] {
            assert!(
                matches!(decide(&args(argv), &ctx(&[])), Handled::Delegate(_)),
                "{argv:?}"
            );
        }
        assert_eq!(
            decide(&args(&["--version"]), &ctx(&[(NATIVE_VAR, "0")])),
            Handled::Delegate("BH_NATIVE forces the Python payload")
        );
    }

    #[test]
    fn bh_native_zero_and_reserved_values_force_python() {
        for value in ["0", "1", "rust", "no"] {
            let decided = decide(&args(&["config", "get", "k"]), &ctx(&[(NATIVE_VAR, value)]));
            assert_eq!(
                decided,
                Handled::Delegate("BH_NATIVE forces the Python payload"),
                "{value}"
            );
        }
        assert!(native_enabled(&Env::of(&[(NATIVE_VAR, "")])));
        assert!(native_enabled(&Env::of(&[])));
    }

    #[cfg(unix)]
    #[test]
    fn a_non_utf8_argument_delegates() {
        use std::os::unix::ffi::OsStringExt;
        let bad = vec![
            OsString::from("config"),
            OsString::from("get"),
            OsString::from_vec(vec![0xff]),
        ];
        assert_eq!(
            decide(&bad, &ctx(&[])),
            Handled::Delegate("an argument that is not UTF-8")
        );
    }

    fn answer(stdout: &str, stderr: &str, buffered: bool) -> Finished {
        Finished {
            stdout: stdout.into(),
            stderr: stderr.into(),
            code: 4,
            stdout_buffered: buffered,
            ..Finished::default()
        }
    }

    #[test]
    fn a_bd_forward_on_a_hit_answers_only_with_at_most_one_stream() {
        for (stdout, stderr) in [("rows\n", ""), ("", "warn"), ("", "")] {
            let Handled::Done(done) = on_a_hit(answer(stdout, stderr, true), b"banner\n") else {
                panic!("{stdout:?} {stderr:?} delegated");
            };
            assert_eq!(done.startup, b"banner\n");
            assert_eq!(
                done.merged(),
                format!("banner\n{stdout}{stderr}").into_bytes()
            );
        }
        assert_eq!(
            on_a_hit(answer("rows\n", "warn", true), b"banner\n"),
            Handled::Delegate(BOTH_STREAMS_ON_A_HIT)
        );
        // An answer Python echoes (each write flushed) keeps its order on both streams.
        let Handled::Done(echoed) = on_a_hit(answer("value\n", "note\n", false), b"b\n") else {
            panic!("an echoed answer delegated");
        };
        assert_eq!(echoed.merged(), b"b\nvalue\nnote\n");
    }

    /// A sink that records what it is given, or fails every write as a closed pipe.
    struct Sink {
        bytes: Vec<u8>,
        closed: bool,
    }

    impl Write for Sink {
        fn write(&mut self, buf: &[u8]) -> std::io::Result<usize> {
            if self.closed {
                return Err(std::io::ErrorKind::BrokenPipe.into());
            }
            self.bytes.extend_from_slice(buf);
            Ok(buf.len())
        }

        fn flush(&mut self) -> std::io::Result<()> {
            Ok(())
        }
    }

    fn sink(closed: bool) -> Sink {
        Sink {
            bytes: Vec::new(),
            closed,
        }
    }

    #[test]
    fn a_banner_that_cannot_be_written_ends_the_answer_with_status_1() {
        let mut done = answer("value\n", "note\n", false);
        done.startup = b"banner\n".to_vec();
        let (mut out, mut err) = (sink(false), sink(true));
        assert_eq!(write_answer(&done, &mut out, &mut err), STARTUP_UNWRITTEN);
        assert!(out.bytes.is_empty());
        let mut out = Vec::new();
        assert_eq!(write_answer(&done, &mut out, &mut ClosedPipe), 1);
        assert!(out.is_empty());
        // Written, the banner is followed by the answer and its own status.
        let (mut out, mut err) = (sink(false), sink(false));
        assert_eq!(write_answer(&done, &mut out, &mut err), 4);
        assert_eq!(
            (out.bytes, err.bytes),
            (b"value\n".to_vec(), b"banner\nnote\n".to_vec())
        );
    }

    #[test]
    fn without_a_banner_a_stream_that_cannot_be_written_loses_only_its_bytes() {
        let done = answer("value\n", "note\n", false);
        let (mut out, mut err) = (sink(false), sink(true));
        assert_eq!(write_answer(&done, &mut out, &mut err), 4);
        assert_eq!(out.bytes, b"value\n");
        let (mut out, mut err) = (sink(true), sink(false));
        assert_eq!(write_answer(&done, &mut out, &mut err), 4);
        assert_eq!(err.bytes, b"note\n");
    }

    #[test]
    fn an_unrecognised_argv_delegates_with_its_reason() {
        assert_eq!(
            decide(&args(&["config", "get", "k", "--help"]), &ctx(&[])),
            Handled::Delegate("a help token")
        );
        assert_eq!(
            decide(&args(&["work", "claim", "b"]), &ctx(&[])),
            Handled::Delegate("not native-owned")
        );
    }
}
