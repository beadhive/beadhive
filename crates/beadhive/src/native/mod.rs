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
//!    completion, root options, unknown flags and parse errors are not recognised. Every
//!    operation but the `bd` passthrough then delegates, before its handler runs, when
//!    the payload the shim would run writes its streams in a way the shim has not
//!    measured ([`UNMEASURED`]): a write that fails after a byte could not end as it
//!    does.
//! 3. The operation's handler ([`ops`]) decides. It returns [`Handled::Done`] with the
//!    bytes to print and the exit status, or [`Handled::Delegate`]. A handler decides
//!    BEFORE anything is printed or changed: it only returns output, and this module
//!    writes it. So a delegation is always verbatim forwarding, never a half-answered
//!    command. On a verified entry hit a handler also decides before it starts any `bd`
//!    read (a `bd` read is not free of effects): every port that reads `bd` delegates
//!    there, before any process starts.
//!
//! Delegation is not an error and prints nothing: the payload answers as if the shim had
//! never looked (ADR Decision 4, "the worst a missing port can cost is the Python latency
//! of today"). One delegation comes after the decision: an answer whose first write fails
//! with an error the shim cannot report as the payload would is left unwritten
//! ([`pyio::Played::Unwritten`]), and the payload is handed the invocation then.

use std::cell::OnceCell;
use std::ffi::OsString;
use std::io::Write;
use std::os::fd::AsFd;
use std::path::{Path, PathBuf};
use std::process::ExitCode;
use std::time::Duration;

pub(crate) mod argv;
pub mod capture;
pub mod config;
pub mod counter;
mod env;
mod ops;
pub mod overlay;
pub(crate) mod pyio;

pub(crate) use env::Env;

/// The variable that switches native ports off (ADR Decision 4).
pub const NATIVE_VAR: &str = "BH_NATIVE";

/// Why a recognised operation delegates before its handler runs: the payload the shim
/// would run writes its streams in a way the shim has not measured
/// ([`Streams::Unmeasured`]), so a write that fails after a byte could not end as that
/// interpreter ends it (its exit words).
pub(crate) const UNMEASURED: &str =
    "an interpreter, locale or PYTHON* variable whose exit words the shim cannot give";

/// The `bh bd` passthrough's operation: bd writes its own output on the inherited
/// descriptors, nothing goes through Python's streams, so it needs no interpreter.
const PASSTHROUGH: &str = "bd";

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
    /// How Python writes the answer.
    pub(crate) written: Written,
    /// The payload's interpreter, whose buffers decide when a buffered write goes out and
    /// whose words a failed flush at exit takes: a forwarding port sets it, [`decide`]
    /// fills it in for the others when it knows it ([`streams`]).
    pub(crate) interpreter: Option<pyio::Interpreter>,
}

/// How Python writes an answer.
#[derive(Debug, Default, Clone, Copy, PartialEq, Eq)]
pub(crate) enum Written {
    /// Echoed (`typer.echo`): stdout, then stderr, each written and flushed.
    #[default]
    Echoed,
    /// Stdout printed without a flush (`print`), left to `sys.stdout`'s buffer until the
    /// exit: `bh --version` (`cli_entrypoint.main`).
    Printed,
    /// A `bd` forward (`work_reads.emit_forward`, `forward_ready_plain`), written with
    /// `sys.stdout.write` and `sys.stderr.write` and left to the buffers ([`pyio`]).
    Forwarded(Forward),
}

/// How Python writes a `bd` forward's stderr.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(crate) struct Forward {
    /// Where the echoed tail of stderr starts (the `work ready` hint): what comes before
    /// it is bd's own stderr, written with `sys.stderr.write`.
    pub(crate) echoed_from: usize,
}

impl Finished {
    /// The writes Python makes for this answer, in order: the startup lines first, as
    /// Python's `emit_banner` prints them flushed before the command body, then the
    /// answer ([`pyio::play`] plays them).
    fn ops(&self) -> Vec<pyio::Op<'_>> {
        use pyio::Op::{Echo, Print, Write};
        use pyio::Stream::{Stderr, Stdout};
        let mut ops = Vec::new();
        if !self.startup.is_empty() {
            ops.push(Print(Stderr, &self.startup));
        }
        match self.written {
            Written::Echoed => {
                if !self.stdout.is_empty() {
                    ops.push(Echo(Stdout, &self.stdout));
                }
                if !self.stderr.is_empty() {
                    ops.push(Echo(Stderr, &self.stderr));
                }
            }
            Written::Printed => {
                if !self.stdout.is_empty() {
                    ops.push(Write(Stdout, &self.stdout));
                }
                if !self.stderr.is_empty() {
                    ops.push(Echo(Stderr, &self.stderr));
                }
            }
            Written::Forwarded(forward) => {
                if !self.stdout.is_empty() {
                    ops.push(Write(Stdout, &self.stdout));
                }
                let at = forward.echoed_from.min(self.stderr.len());
                let (written, echoed) = self.stderr.split_at(at);
                if !written.is_empty() {
                    ops.push(Write(Stderr, written));
                }
                if !echoed.is_empty() {
                    ops.push(Echo(Stderr, echoed));
                }
            }
        }
        ops
    }

    /// Each stream as a reader of it alone sees it when both are pipes, and the exit
    /// status (`Err` only for an answer left unwritten, which writable pipes never
    /// leave).
    pub(crate) fn split(&self) -> Result<(Vec<u8>, Vec<u8>, u8), &'static str> {
        let (mut out, mut err) = (Vec::new(), Vec::new());
        let code = exited(write_answer(
            self,
            (&mut out, pyio::Descriptor::PIPE),
            (&mut err, pyio::Descriptor::PIPE),
        ))?;
        Ok((out, err, code))
    }

    /// Both streams as one reader of them sees the writes when both are one pipe, and
    /// the exit status (`Err` as for [`Self::split`]).
    pub(crate) fn merged(&self) -> Result<(Vec<u8>, u8), &'static str> {
        let shared = Shared::default();
        let (mut out, mut err) = (shared.clone(), shared.clone());
        let code = exited(write_answer(
            self,
            (&mut out, pyio::Descriptor::PIPE),
            (&mut err, pyio::Descriptor::PIPE),
        ))?;
        let bytes = shared.0.borrow().clone();
        Ok((bytes, code))
    }
}

/// The exit status of a written answer; [`pyio::UNWRITTEN`] for one left unwritten.
fn exited(played: pyio::Played) -> Result<u8, &'static str> {
    match played {
        pyio::Played::Exited(code) => Ok(code),
        pyio::Played::Unwritten => Err(pyio::UNWRITTEN),
    }
}

/// One pipe both standard streams write to (the merged conformance seam).
#[derive(Clone, Default)]
struct Shared(std::rc::Rc<std::cell::RefCell<Vec<u8>>>);

impl Write for Shared {
    fn write(&mut self, buf: &[u8]) -> std::io::Result<usize> {
        self.0.borrow_mut().extend_from_slice(buf);
        Ok(buf.len())
    }

    fn flush(&mut self) -> std::io::Result<()> {
        Ok(())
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
    /// The workspace root a port derived with no `$GIT_WORKSPACE`, for its `bd`.
    pub(crate) workspace: OnceCell<String>,
    /// The signal that interrupted a port's `bd`.
    pub(crate) interrupted: OnceCell<i32>,
    /// The bound on a port's `bd` (the engine's 120 s; a conformance test shortens it).
    pub(crate) bd_timeout: Duration,
    /// Stdout or stderr was closed when this process started ([`closed_at_start`]).
    pub(crate) closed_stream: bool,
}

impl Context {
    /// The context of an invocation in `env` and `cwd`, with the real clock and payload.
    pub(crate) fn new(env: Env, cwd: PathBuf) -> Self {
        Self {
            env,
            cwd,
            entry: config::entry::Inputs::default(),
            startup: OnceCell::new(),
            workspace: OnceCell::new(),
            interrupted: OnceCell::new(),
            bd_timeout: ops::BD_TIMEOUT,
            closed_stream: false,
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
///
/// The payload `print`s it without a flush, before any command tree or logging exists:
/// the line waits in `sys.stdout` for the exit ([`Written::Printed`]), where a stdout
/// that cannot be written makes the interpreter exit 120 in its own words. Those words
/// need the payload's interpreter ([`streams`]). Without it such a failure leaves the
/// answer unwritten for the payload to write when no byte went out, and after one exits
/// 120 without them (`docs/NATIVE.md`, residuals), so a written answer needs no payload.
fn version(args: &[String]) -> Option<Finished> {
    match args {
        [flag] if flag == "--version" || flag == "-V" => Some(Finished {
            stdout: format!("{}\n", crate::PACKAGE_VERSION).into_bytes(),
            written: Written::Printed,
            ..Finished::default()
        }),
        _ => None,
    }
}

/// What the shim knows of how the payload's standard streams behave in this environment.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum Streams {
    /// A measured interpreter ([`pyio::Interpreter::of_site`]) under a UTF-8 locale (the
    /// exit's words name the stream's encoding) with no `PYTHON*` variable (they change
    /// the streams' buffering and encoding).
    Known(pyio::Interpreter),
    /// A payload the shim would run whose words it cannot give: an interpreter it has not
    /// measured, a locale that is not UTF-8 or a `PYTHON*` variable.
    Unmeasured,
    /// No payload the shim can see without installing one (a standalone channel not
    /// installed or not warm, a debug build's checkout without its `.venv`): a delegation
    /// would install it first (or refuse), so no Python answer is there to match.
    Unseen,
}

impl Streams {
    fn interpreter(self) -> Option<pyio::Interpreter> {
        match self {
            Self::Known(interpreter) => Some(interpreter),
            Self::Unmeasured | Self::Unseen => None,
        }
    }
}

/// What the shim knows of the payload's streams in `ctx` ([`Streams`]).
fn streams(ctx: &Context) -> Streams {
    let python_var = ctx.env.pairs().any(|(name, _)| {
        name.to_str()
            .is_none_or(|n| n.to_ascii_uppercase().starts_with("PYTHON"))
    });
    if python_var || !ctx.env.utf8_locale() {
        return Streams::Unmeasured;
    }
    match ctx.entry.payload_site() {
        None => Streams::Unseen,
        Some(site) => pyio::Interpreter::of_site(&site).map_or(Streams::Unmeasured, Streams::Known),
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
    if let Some(mut answer) = version(&args) {
        answer.interpreter = streams(ctx).interpreter();
        return Handled::Done(answer);
    }
    let invocation = match argv::recognise(&args) {
        Ok(invocation) => invocation,
        Err(reason) => return Handled::Delegate(reason),
    };
    // Every answer but the passthrough's is written through Python's streams, whose
    // exit words a write that fails after a byte needs: when the payload's are not ones
    // the shim can give, delegate now, before any process runs or anything is written.
    let streams = streams(ctx);
    if streams == Streams::Unmeasured && invocation.operation.name != PASSTHROUGH {
        return Handled::Delegate(UNMEASURED);
    }
    let decided = match ops::handler(invocation.operation.name) {
        Some(handle) => handle(&invocation, ctx),
        None => Handled::Delegate("no native handler"),
    };
    let Handled::Done(mut done) = decided else {
        return decided;
    };
    if let Some(startup) = ctx.startup.get() {
        // Python's root callback prints these to stderr, flushed, before the verb runs:
        // kept apart from the answer's stderr so they are written ahead of its stdout
        // too, not only ahead of the rest of stderr.
        done.startup.clone_from(startup);
    }
    if done.interpreter.is_none() {
        done.interpreter = streams.interpreter();
    }
    Handled::Done(done)
}

/// Writes `finished` to `out` and `err` as Python would write it to those descriptors
/// ([`pyio::play`]); the exit status, or [`pyio::Played::Unwritten`].
///
/// The startup lines go first. If they cannot be written, nothing more is and nothing
/// more runs: Python's verb never starts then, and click exits 1. A port that reads `bd`
/// has run it by now, which Python's verb would not have (`docs/NATIVE.md`, accepted
/// differences); its interrupts are its own ([`ops`], `work_read`).
///
/// After them the answer is written as Python writes it: echoed, printed, or for a `bd`
/// forward left to Python's buffers, which decide the order a reader of both streams
/// sees. A write that fails ends the answer as it ends Python's verb: a broken pipe exits
/// 1; any other error before a byte was written leaves the answer unwritten, and after
/// one is reported as the payload's boundary handler reports it (its timestamped event
/// left out). A buffered stream that cannot be flushed at exit ends it as the interpreter
/// does (exit 120, with its own words for stdout).
///
/// A standard stream that was closed outright never reaches here as one: the Rust
/// runtime opens `/dev/null` on a closed descriptor 0, 1 or 2 before `main`, and a
/// delegation hands the payload that same `/dev/null`.
fn write_answer(
    finished: &Finished,
    out: (&mut dyn Write, pyio::Descriptor),
    err: (&mut dyn Write, pyio::Descriptor),
) -> pyio::Played {
    pyio::play(
        &finished.ops(),
        finished.code,
        finished.interpreter,
        out,
        err,
    )
}

/// A standard stream written with one `write(2)` per call, nothing buffered in this
/// process: what reached the descriptor is known exactly, an error keeps its errno, and
/// an answer left unwritten leaves nothing behind for the payload's process.
pub(crate) struct Descriptor<'fd>(pub(crate) std::os::fd::BorrowedFd<'fd>);

impl Write for Descriptor<'_> {
    fn write(&mut self, buf: &[u8]) -> std::io::Result<usize> {
        rustix::io::write(self.0, buf).map_err(std::io::Error::from)
    }

    fn flush(&mut self) -> std::io::Result<()> {
        Ok(())
    }
}

/// A stream that takes `room` bytes (kept in `taken`), then fails every write with the
/// errno `errno` (`EPIPE` for a closed pipe, `ENOSPC` for `/dev/full`, `EFBIG` for a file
/// at its size limit).
struct Failing {
    room: usize,
    errno: i32,
    taken: Vec<u8>,
}

impl Failing {
    fn new(room: usize, errno: i32) -> Self {
        Self {
            room,
            errno,
            taken: Vec::new(),
        }
    }
}

impl Write for Failing {
    fn write(&mut self, buf: &[u8]) -> std::io::Result<usize> {
        if self.room == 0 {
            return Err(std::io::Error::from_raw_os_error(self.errno));
        }
        let took = buf.len().min(self.room);
        self.room -= took;
        self.taken
            .extend_from_slice(buf.get(..took).unwrap_or_default());
        Ok(took)
    }

    fn flush(&mut self) -> std::io::Result<()> {
        Ok(())
    }
}

/// The conformance seams' context: `vars`, `cwd`, and the schema-2 entry reader's wall
/// clock and payload fixed.
fn conformance_context(
    vars: Vec<(OsString, OsString)>,
    cwd: &Path,
    now: f64,
    package: &Path,
    purelib: &Path,
) -> Context {
    let mut ctx = Context::new(Env::from_vars(vars), cwd.to_path_buf());
    ctx.entry = config::entry::Inputs::fixed(now, package, purelib);
    ctx
}

/// [`decide_for_conformance`] with a port's `bd` bounded by `limit`, so that an overrun
/// can be seen without waiting out the engine's 120 s (tests only).
///
/// # Errors
///
/// The delegation reason.
#[doc(hidden)]
pub fn decide_bounded_for_conformance(
    args: &[OsString],
    vars: Vec<(OsString, OsString)>,
    cwd: &Path,
    now: f64,
    package: &Path,
    purelib: &Path,
    limit: Duration,
) -> Result<(Vec<u8>, Vec<u8>, u8), &'static str> {
    let mut ctx = conformance_context(vars, cwd, now, package, purelib);
    ctx.bd_timeout = limit;
    match decide(args, &ctx) {
        Handled::Done(done) => done.split(),
        Handled::Delegate(reason) => Err(reason),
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
    let ctx = conformance_context(vars, cwd, now, package, purelib);
    match decide(args, &ctx) {
        Handled::Done(done) => done.split(),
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
    let ctx = conformance_context(vars, cwd, now, package, purelib);
    match decide(args, &ctx) {
        Handled::Done(done) => done.merged(),
        Handled::Delegate(reason) => Err(reason),
    }
}

/// [`decide_for_conformance`] written as [`run`] writes it with one stream unwritable,
/// every write to it failing with `errno` (tests only; not part of any interface): stdout
/// when `stdout_fails`, else stderr. `Ok((the other stream's bytes, Some(exit code)))`
/// for a native answer; `Ok((the other stream's bytes, None))` for an answer left
/// unwritten ([`pyio::Played::Unwritten`]: the bytes are what reached the stream before,
/// which must be none); `Err(reason)` for a delegation.
///
/// # Errors
///
/// The delegation reason when the shim would hand the invocation to the payload.
#[doc(hidden)]
#[allow(clippy::too_many_arguments)]
pub fn unwritable_for_conformance(
    args: &[OsString],
    vars: Vec<(OsString, OsString)>,
    cwd: &Path,
    now: f64,
    package: &Path,
    purelib: &Path,
    stdout_fails: bool,
    errno: i32,
) -> Result<(Vec<u8>, Option<u8>), &'static str> {
    let ctx = conformance_context(vars, cwd, now, package, purelib);
    let done = match decide(args, &ctx) {
        Handled::Done(done) => done,
        Handled::Delegate(reason) => return Err(reason),
    };
    let (mut other, mut failing) = (Vec::new(), Failing::new(0, errno));
    let pipe = pyio::Descriptor::PIPE;
    let played = if stdout_fails {
        write_answer(&done, (&mut failing, pipe), (&mut other, pipe))
    } else {
        write_answer(&done, (&mut other, pipe), (&mut failing, pipe))
    };
    Ok((other, exited(played).ok()))
}

/// What [`partly_writable_for_conformance`] saw: the bytes stdout took, stderr, and the
/// exit status (`None` for an answer left unwritten).
pub type PartlyWritten = (Vec<u8>, Vec<u8>, Option<u8>);

/// [`decide_for_conformance`] written as [`run`] writes it with a stdout that takes
/// `room` bytes and then fails every write with `errno`, as a file at its size limit does
/// (`EFBIG`) (tests only; not part of any interface): `Ok((the bytes stdout took, stderr,
/// Some(exit code)))` for a native answer, with `None` for one left unwritten (having
/// written nothing); `Err(reason)` for a delegation.
///
/// # Errors
///
/// The delegation reason when the shim would hand the invocation to the payload.
#[doc(hidden)]
#[allow(clippy::too_many_arguments)]
pub fn partly_writable_for_conformance(
    args: &[OsString],
    vars: Vec<(OsString, OsString)>,
    cwd: &Path,
    now: f64,
    package: &Path,
    purelib: &Path,
    room: usize,
    errno: i32,
) -> Result<PartlyWritten, &'static str> {
    let ctx = conformance_context(vars, cwd, now, package, purelib);
    let done = match decide(args, &ctx) {
        Handled::Done(done) => done,
        Handled::Delegate(reason) => return Err(reason),
    };
    let (mut stdout, mut stderr) = (Failing::new(room, errno), Vec::new());
    let pipe = pyio::Descriptor::PIPE;
    let played = write_answer(&done, (&mut stdout, pipe), (&mut stderr, pipe));
    Ok((stdout.taken, stderr, exited(played).ok()))
}

/// [`unwritable_for_conformance`] with stderr a pipe whose reader has gone (`EPIPE`)
/// (tests only; not part of any interface): `Ok((stdout bytes, exit code))` for a native
/// answer, `Err(reason)` for a delegation or an answer left unwritten.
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
    let epipe = rustix::io::Errno::PIPE.raw_os_error();
    match unwritable_for_conformance(args, vars, cwd, now, package, purelib, false, epipe)? {
        (stdout, Some(code)) => Ok((stdout, code)),
        (_, None) => Err(pyio::UNWRITTEN),
    }
}

/// [`unwritable_for_conformance`] with stdout a pipe whose reader has gone (`EPIPE`)
/// (tests only; not part of any interface): `Ok((stderr bytes, exit code))` for a native
/// answer, `Err(reason)` for a delegation or an answer left unwritten.
///
/// # Errors
///
/// The delegation reason when the shim would hand the invocation to the payload.
#[doc(hidden)]
pub fn closed_stdout_for_conformance(
    args: &[OsString],
    vars: Vec<(OsString, OsString)>,
    cwd: &Path,
    now: f64,
    package: &Path,
    purelib: &Path,
) -> Result<(Vec<u8>, u8), &'static str> {
    let epipe = rustix::io::Errno::PIPE.raw_os_error();
    match unwritable_for_conformance(args, vars, cwd, now, package, purelib, true, epipe)? {
        (stderr, Some(code)) => Ok((stderr, code)),
        (_, None) => Err(pyio::UNWRITTEN),
    }
}

/// What CPython raises when a write fails with `errno`, as the shim words it
/// (`<class>: [Errno <n>] <strerror>`), or `None` when it does not (tests only; not part
/// of any interface).
#[doc(hidden)]
#[must_use]
pub fn raised_for_conformance(errno: i32) -> Option<String> {
    pyio::raised(&std::io::Error::from_raw_os_error(errno))
}

/// Runs `args` natively when a port can answer them: `Some(exit code)` once the answer is
/// written, `None` to forward to the payload (nothing has been written then).
pub(crate) fn run(args: &[OsString]) -> Option<ExitCode> {
    run_with(args, config::entry::Inputs::default()).map(ExitCode::from)
}

/// Whether stdout or stderr was closed when this process started. The Rust runtime
/// opens `/dev/null`, for reading and writing, on a closed standard descriptor before
/// `main`; a shell redirection to `/dev/null` opens it for writing alone. A `/dev/null`
/// the parent opened both ways reads as closed, which only delegates.
#[cfg(unix)]
fn closed_at_start() -> bool {
    use rustix::fs::{fcntl_getfl, fstat, stat, OFlags};

    let Ok(null) = stat("/dev/null") else {
        return false;
    };
    let reopened = |fd: std::os::fd::BorrowedFd<'_>| {
        fstat(fd).is_ok_and(|s| s.st_rdev == null.st_rdev && s.st_mode == null.st_mode)
            && fcntl_getfl(fd).is_ok_and(|flags| flags & OFlags::RWMODE == OFlags::RDWR)
    };
    reopened(std::io::stdout().as_fd()) || reopened(std::io::stderr().as_fd())
}

/// [`run`] in this process's environment, directory and standard streams with the entry
/// reader's clock and payload fixed (tests only; not part of any interface): the exit
/// status, or `None` for a delegation. For the `bh bd` passthrough, whose banner and bd
/// write to the real descriptors.
#[doc(hidden)]
#[must_use]
pub fn run_for_conformance(
    args: &[OsString],
    now: f64,
    package: &Path,
    purelib: &Path,
) -> Option<u8> {
    run_with(args, config::entry::Inputs::fixed(now, package, purelib))
}

fn run_with(args: &[OsString], entry: config::entry::Inputs) -> Option<u8> {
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
    let mut ctx = Context::new(env, cwd);
    ctx.entry = entry;
    ctx.closed_stream = closed_at_start();
    let decided = decide(args, &ctx);
    let Handled::Done(finished) = decided else {
        // The fallback counter (opt-in; a lookup in `ctx.env` while off). It can never
        // change what is printed.
        counter::record(&ctx.env, args, &decided);
        return None;
    };
    let (stdout, stderr) = (std::io::stdout(), std::io::stderr());
    let (out, err) = (pyio::Descriptor::of(&stdout), pyio::Descriptor::of(&stderr));
    let played = write_answer(
        &finished,
        (&mut Descriptor(stdout.as_fd()), out),
        (&mut Descriptor(stderr.as_fd()), err),
    );
    match played {
        pyio::Played::Exited(code) => {
            counter::record(&ctx.env, args, &Handled::Done(finished));
            Some(code)
        }
        pyio::Played::Unwritten => {
            counter::record(&ctx.env, args, &Handled::Delegate(pyio::UNWRITTEN));
            None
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
            assert_eq!(
                done.written,
                Written::Printed,
                "{flag}: a print, not an echo"
            );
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

    fn answer(stdout: &str, stderr: &str) -> Finished {
        Finished {
            stdout: stdout.into(),
            stderr: stderr.into(),
            code: 4,
            ..Finished::default()
        }
    }

    #[test]
    fn on_a_hit_the_startup_lines_go_ahead_of_both_streams() {
        let mut done = answer("value\n", "note\n");
        done.startup = b"b\n".to_vec();
        assert_eq!(done.merged(), Ok((b"b\nvalue\nnote\n".to_vec(), 4)));
        assert_eq!(
            done.split(),
            Ok((b"value\n".to_vec(), b"b\nnote\n".to_vec(), 4))
        );
    }

    /// A sink that records what it is given, or fails every write as a closed pipe.
    struct Sink {
        bytes: Vec<u8>,
        closed: bool,
    }

    impl Write for Sink {
        fn write(&mut self, buf: &[u8]) -> std::io::Result<usize> {
            if self.closed {
                return Err(std::io::Error::from_raw_os_error(
                    rustix::io::Errno::PIPE.raw_os_error(),
                ));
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

    fn written(done: &Finished, out: &mut Sink, err: &mut Sink) -> u8 {
        let played = write_answer(
            done,
            (out, pyio::Descriptor::PIPE),
            (err, pyio::Descriptor::PIPE),
        );
        exited(played).unwrap()
    }

    #[test]
    fn a_banner_that_cannot_be_written_ends_the_answer_with_status_1() {
        let banner = || {
            let mut done = answer("value\n", "note\n");
            done.startup = b"banner\n".to_vec();
            done
        };
        let (mut out, mut err) = (sink(false), sink(true));
        assert_eq!(written(&banner(), &mut out, &mut err), pyio::WRITE_FAILED);
        assert!(out.bytes.is_empty());
        // Written, the banner is followed by the answer and its own status.
        let (mut out, mut err) = (sink(false), sink(false));
        assert_eq!(written(&banner(), &mut out, &mut err), 4);
        assert_eq!(
            (out.bytes, err.bytes),
            (b"value\n".to_vec(), b"banner\nnote\n".to_vec())
        );
    }

    #[test]
    fn an_echoed_answer_whose_stream_cannot_be_written_stops_there_with_status_1() {
        // Stdout closed: Python's echo raises, click exits 1 and the stderr line after it
        // (`config get --hive`'s layer) is never written.
        let (mut out, mut err) = (sink(true), sink(false));
        assert_eq!(
            written(&answer("value\n", "note\n"), &mut out, &mut err),
            pyio::WRITE_FAILED
        );
        assert!(err.bytes.is_empty());
        let (mut out, mut err) = (sink(false), sink(true));
        assert_eq!(
            written(&answer("value\n", "note\n"), &mut out, &mut err),
            pyio::WRITE_FAILED
        );
        assert_eq!(out.bytes, b"value\n");
        // Nothing to write on the closed stream: the answer's own status.
        let (mut out, mut err) = (sink(true), sink(false));
        assert_eq!(written(&answer("", "note\n"), &mut out, &mut err), 4);
    }

    #[test]
    fn a_forward_is_written_as_pythons_buffers_write_it() {
        let interpreter = pyio::Interpreter::of_site(Path::new("/v/lib/python3.12/site-packages"));
        let mut done = answer("rows\n", "warn\nhint\n");
        done.written = Written::Forwarded(Forward { echoed_from: 5 });
        done.interpreter = interpreter;
        // A small stdout waits for the exit; bd's stderr line and the echoed hint do not.
        assert_eq!(done.merged(), Ok((b"warn\nhint\nrows\n".to_vec(), 4)));
        let (mut out, mut err) = (sink(true), sink(false));
        assert_eq!(written(&done, &mut out, &mut err), pyio::FLUSH_FAILED);
        assert!(err.bytes.starts_with(b"warn\nhint\nException ignored in: "));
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

    /// A payload whose exit words the shim cannot give (an unmeasured interpreter, a
    /// locale that is not UTF-8, a `PYTHON*` variable) has every recognised operation but
    /// the passthrough delegate before its handler runs (no process, nothing read), so no
    /// write of an answer can fail after a byte without those words; `--version` still
    /// answers, with no interpreter.
    #[test]
    fn an_unmeasured_payload_delegates_before_the_handler_and_version_still_answers() {
        let at = |site: &str, pairs: &[(&str, &str)]| {
            let mut ctx = ctx(pairs);
            ctx.entry = config::entry::Inputs::fixed(0.0, Path::new("/v/pkg"), Path::new(site));
            ctx
        };
        let measured = "/v/lib/python3.12/site-packages";
        assert_eq!(
            streams(&at(measured, &[("LANG", "C.UTF-8")])),
            Streams::Known(pyio::Interpreter::of_site(Path::new(measured)).unwrap())
        );
        let unmeasured = [
            at("/v/lib/python3.13/site-packages", &[]),
            at("/v/lib/site-packages", &[]),
            at(measured, &[("LANG", "en_US.ISO-8859-1")]),
            at(measured, &[("LC_ALL", "de_DE"), ("LANG", "C.UTF-8")]),
            at(measured, &[("PYTHONUNBUFFERED", "1")]),
        ];
        for ctx in &unmeasured {
            assert_eq!(streams(ctx), Streams::Unmeasured, "{:?}", ctx.env);
            for argv in [
                &["config", "get", "work.max_commits"][..],
                &["worktree", "path", "--bead", "wd-1"],
                &["work", "brief", "wd-1"],
                &["work", "list"],
                &["hive", "context"],
                &["config", "set", "work.max_commits", "4"],
            ] {
                assert_eq!(
                    decide(&args(argv), ctx),
                    Handled::Delegate(UNMEASURED),
                    "{argv:?} under {:?}",
                    ctx.env
                );
            }
            let Handled::Done(version) = decide(&args(&["--version"]), ctx) else {
                panic!("--version delegated under {:?}", ctx.env);
            };
            assert_eq!(version.interpreter, None);
        }
        // The passthrough writes nothing through Python's streams: it is not held to this.
        assert!(ops::handler(PASSTHROUGH).is_some());
    }

    /// `bh --version` with a stdout that cannot be written: the interpreter's exit, in
    /// its words, when the payload's interpreter is known in this environment;
    /// otherwise the answer is left unwritten for the payload to write.
    #[test]
    fn a_version_that_cannot_be_written_exits_as_the_interpreter_or_is_left_unwritten() {
        let site = Path::new("/v/lib/python3.12/site-packages");
        let decided = |pairs: &[(&str, &str)]| {
            let mut ctx = ctx(pairs);
            ctx.entry = config::entry::Inputs::fixed(0.0, Path::new("/v/pkg"), site);
            match decide(&args(&["--version"]), &ctx) {
                Handled::Done(done) => done,
                Handled::Delegate(reason) => panic!("--version delegated: {reason}"),
            }
        };
        let closed = |done: &Finished| {
            let (mut out, mut err) = (sink(true), sink(false));
            let played = write_answer(
                done,
                (&mut out, pyio::Descriptor::PIPE),
                (&mut err, pyio::Descriptor::PIPE),
            );
            (played, err.bytes)
        };
        let known = decided(&[("LANG", "C.UTF-8")]);
        assert_eq!(known.interpreter, pyio::Interpreter::of_site(site));
        let (played, stderr) = closed(&known);
        assert_eq!(played, pyio::Played::Exited(pyio::FLUSH_FAILED));
        assert!(stderr.starts_with(b"Exception ignored in: "), "{stderr:?}");
        assert!(stderr.ends_with(b"\nBrokenPipeError: [Errno 32] Broken pipe\n"));
        // A locale that is not UTF-8, or a PYTHON* variable: the words are not known.
        for pairs in [
            &[("LANG", "en_US.ISO-8859-1")][..],
            &[("PYTHONUNBUFFERED", "1")],
            &[("PYTHONIOENCODING", "latin-1")],
        ] {
            let unknown = decided(pairs);
            assert_eq!(unknown.interpreter, None, "{pairs:?}");
            assert_eq!(
                closed(&unknown),
                (pyio::Played::Unwritten, Vec::new()),
                "{pairs:?}"
            );
            // Written, it is the same answer.
            assert_eq!(unknown.split(), known.split(), "{pairs:?}");
        }
    }
}
