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
//!    command. On a verified entry hit a handler also decides before it starts any `bd`
//!    read (a `bd` read is not free of effects): every port that reads `bd` delegates
//!    there, before any process starts.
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
pub(crate) mod pyio;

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
    /// `None` when Python echoes the answer (stdout, then stderr, each written and
    /// flushed); a `bd` forward otherwise, which Python writes with `sys.stdout.write`
    /// and `sys.stderr.write` and leaves to its buffers ([`pyio`]).
    pub(crate) forward: Option<Forward>,
}

/// How Python writes a `bd` forward (`work_reads.emit_forward`, `forward_ready_plain`).
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(crate) struct Forward {
    /// The payload's interpreter, whose buffers decide when each write goes out.
    pub(crate) interpreter: pyio::Interpreter,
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
        match self.forward {
            None => {
                if !self.stdout.is_empty() {
                    ops.push(Echo(Stdout, &self.stdout));
                }
                if !self.stderr.is_empty() {
                    ops.push(Echo(Stderr, &self.stderr));
                }
            }
            Some(forward) => {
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
    /// status.
    pub(crate) fn split(&self) -> (Vec<u8>, Vec<u8>, u8) {
        let (mut out, mut err) = (Vec::new(), Vec::new());
        let code = write_answer(
            self,
            (&mut out, pyio::Descriptor::PIPE),
            (&mut err, pyio::Descriptor::PIPE),
        );
        (out, err, code)
    }

    /// Both streams as one reader of them sees the writes when both are one pipe, and
    /// the exit status.
    pub(crate) fn merged(&self) -> (Vec<u8>, u8) {
        let shared = Shared::default();
        let (mut out, mut err) = (shared.clone(), shared.clone());
        let code = write_answer(
            self,
            (&mut out, pyio::Descriptor::PIPE),
            (&mut err, pyio::Descriptor::PIPE),
        );
        let bytes = shared.0.borrow().clone();
        (bytes, code)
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
        (Handled::Done(mut done), Some(startup)) => {
            // Python's root callback prints these to stderr, flushed, before the verb
            // runs: kept apart from the answer's stderr so they are written ahead of its
            // stdout too, not only ahead of the rest of stderr.
            done.startup.clone_from(startup);
            Handled::Done(done)
        }
        (decided, _) => decided,
    }
}

/// Writes `finished` to `out` and `err` as Python would write it to those descriptors
/// ([`pyio::play`]); the exit status.
///
/// The startup lines go first. If they cannot be written, nothing more is and nothing
/// more runs: Python's verb never starts then, and click exits 1. No native answer with
/// startup lines ran a process Python would not: every port that reads `bd` delegates on
/// a hit, and the answers left there (`config get`, `worktree path`, `hive context`)
/// print what they decided without running `bd`.
///
/// After them the answer is written as Python writes it: echoed, or for a `bd` forward
/// left to Python's buffers, which decide the order a reader of both streams sees. A
/// write that fails ends the answer as it ends Python's verb (exit 1), and a buffered
/// stream that cannot be flushed at exit ends it as the interpreter does (exit 120, with
/// its own words for stdout).
///
/// A standard stream that was closed outright never reaches here as one: the Rust
/// runtime opens `/dev/null` on a closed descriptor 0, 1 or 2 before `main`, and a
/// delegation hands the payload that same `/dev/null`.
fn write_answer(
    finished: &Finished,
    out: (&mut dyn Write, pyio::Descriptor),
    err: (&mut dyn Write, pyio::Descriptor),
) -> u8 {
    pyio::play(
        &finished.ops(),
        finished.code,
        finished.forward.map(|forward| forward.interpreter),
        out,
        err,
    )
}

/// A stream every write to fails as a closed pipe's does (`EPIPE`).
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
        Handled::Done(done) => Ok(done.split()),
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
        Handled::Done(done) => Ok(done.merged()),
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
            let code = write_answer(
                &done,
                (&mut stdout, pyio::Descriptor::PIPE),
                (&mut ClosedPipe, pyio::Descriptor::PIPE),
            );
            Ok((stdout, code))
        }
        Handled::Delegate(reason) => Err(reason),
    }
}

/// [`decide_for_conformance`] written as [`run`] writes it with stdout a pipe whose
/// reader has gone, every write to it failing with `EPIPE` (tests only; not part of any
/// interface): `Ok((stderr bytes, exit code))` for a native answer, `Err(reason)` for a
/// delegation.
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
    let mut ctx = Context::new(Env::from_vars(vars), cwd.to_path_buf());
    ctx.entry = config::entry::Inputs::fixed(now, package, purelib);
    match decide(args, &ctx) {
        Handled::Done(done) => {
            let mut stderr = Vec::new();
            let code = write_answer(
                &done,
                (&mut ClosedPipe, pyio::Descriptor::PIPE),
                (&mut stderr, pyio::Descriptor::PIPE),
            );
            Ok((stderr, code))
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
            let (stdout, stderr) = (std::io::stdout(), std::io::stderr());
            let (out, err) = (pyio::Descriptor::of(&stdout), pyio::Descriptor::of(&stderr));
            let code = write_answer(
                &finished,
                (&mut stdout.lock(), out),
                (&mut stderr.lock(), err),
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
        assert_eq!(done.merged(), (b"b\nvalue\nnote\n".to_vec(), 4));
        assert_eq!(
            done.split(),
            (b"value\n".to_vec(), b"b\nnote\n".to_vec(), 4)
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

    fn written(done: &Finished, out: &mut Sink, err: &mut Sink) -> u8 {
        write_answer(
            done,
            (out, pyio::Descriptor::PIPE),
            (err, pyio::Descriptor::PIPE),
        )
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
        let interpreter =
            pyio::Interpreter::of_site(Path::new("/v/lib/python3.12/site-packages")).unwrap();
        let mut done = answer("rows\n", "warn\nhint\n");
        done.forward = Some(Forward {
            interpreter,
            echoed_from: 5,
        });
        // A small stdout waits for the exit; bd's stderr line and the echoed hint do not.
        assert_eq!(done.merged(), (b"warn\nhint\nrows\n".to_vec(), 4));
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
}
