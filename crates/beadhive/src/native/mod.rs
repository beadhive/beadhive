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
            // Python writes as it goes and ignores nothing it is told to print; a stream
            // that cannot be written (a closed pipe) loses the bytes, as it would there.
            for (stream, bytes) in finished.writes() {
                if bytes.is_empty() {
                    continue;
                }
                match stream {
                    Stream::Stdout => {
                        let mut out = std::io::stdout().lock();
                        let _ = out.write_all(bytes);
                        let _ = out.flush();
                    }
                    Stream::Stderr => {
                        let mut err = std::io::stderr().lock();
                        let _ = err.write_all(bytes);
                        let _ = err.flush();
                    }
                }
            }
            Some(ExitCode::from(finished.code))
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
