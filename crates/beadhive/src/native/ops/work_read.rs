//! What the `bh work` read ports share (bh-2e0pft): the command prelude, the hive the
//! read targets, and the `bd` / `git` runs, each the way the Python payload does them, or
//! a reason to delegate.
//!
//! It mirrors:
//!
//! - **The prelude.** `config.load()` ([`config::load_read`]: the host layer, which also
//!   stands for every startup warning, else a verified schema-2 entry's effective config
//!   held to the same strict subset, its `hq` section aside) and the root callback's
//!   setup gate (`cli_root._enforce_setup_gate`): `work` is a gated verb, so it runs only
//!   when `BH_SKIP_SETUP_CHECK` is truthy or the setup cache (`<home>/setup-state.json`)
//!   says `"setup": true`. Anything else delegates: the payload prints the refusal.
//! - **The hive** (`registry.hive_dir_for`, `worktree._resolve_entry`). `--hive` resolves
//!   through the registry ([`config::resolve_hive`]); without it the hive is the one
//!   owning the working directory: its git top level under the workspace root
//!   (`identity.workspace_identity`), else a managed worktree under `$BH_WORKTREES`
//!   (`registry._entry_for_path`), else (for the bead-less reads) the working directory
//!   itself. Both roots are [`super::roots`]'s. A hive directory is
//!   `<root>/<provider>/<org>/<repo>`.
//! - **`bd`** (`bd.run` through `Engine.invoke`): `bd -C <hive> <args>`, the process
//!   environment and working directory inherited, stdin inherited, output captured, and a
//!   120 s bound that covers bd's exit and both pipes' ends, as `subprocess.run`'s
//!   `timeout` does (a grandchild holding a pipe open cannot hang the shim). A hive
//!   checkout with a forward marker (`<git common dir>/bh/forward.json`,
//!   `hive_forward.read_marker`) delegates before `bd` starts: its `bd` goes to the
//!   primary's server. What `bd` prints is decoded as Python's text-mode capture decodes
//!   it (UTF-8, with universal newlines: `\r\n` and `\r` read as `\n`); a `bd` that a
//!   signal ended exits as `sys.exit(-N)` makes the payload exit, `(-N) & 0xff`; one that
//!   (or whose pipes) overran the bound is the engine's timeout result (status 124, no
//!   stdout, `bd <args> timed out after 120s` on stderr).
//! - **A `bd` read is not free of effects.** bd 1.3.4's `list`, `ready` and `show`
//!   without `--json` may print a tip and record it as shown in the store's local
//!   metadata, so a read whose output is thrown away can take a tip from the run that
//!   prints. So every delegation is decided before `bd` starts (bh-6f57nv): a locale that
//!   is not UTF-8, a `git` that may trace its runs ([`Env::git_may_trace`]), and for a
//!   forward an interpreter whose buffering the shim has not measured
//!   ([`forward_interpreter`]). Once `bd` has run the port answers whatever it printed,
//!   except output that is not UTF-8 (Python's decode raises; the payload's traceback
//!   cannot be reproduced) or `bd` output the brief cannot read (`docs/NATIVE.md`,
//!   residuals).
//! - **On a verified entry hit** (`work brief`, `issue`, `list`; `work ready` delegates)
//!   the port runs `bd` as above. The authority banner is written after `bd` has answered
//!   and before any output, or when a signal ends the command, so a delegation after `bd`
//!   ran prints nothing and the payload, which runs `bd` again, prints it once. The
//!   interrupts are caught while `bd` runs ([`Interrupts`]): `bd` has a short grace, then
//!   is killed, and reaped; `SIGINT` ends with 130 and any other signal is died of.
//! - **The Beads API route** ([`read`], [`show_json`], [`super::beads_api`]): a `--json`
//!   read of a hive that routes to the API is asked over it first, after the same
//!   prelude. Its delegations (a forward marker included) are decided before anything is
//!   sent; only no capable service, or the service's `not_found`, reaches `bd`. An
//!   `issue` / `list` answer read over the API is written as a `bd` forward is. Never on
//!   a verified entry hit: the payload starts `bd` for these reads there.

use std::io;
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::Arc;
use std::time::Duration;

use serde_json::{json, Value};

use super::{bd as passthrough, beads_api, footprint_of, roots, UNREAD_KIND};
use crate::native::argv::Invocation;
use crate::native::config::{self, HostConfig, Refusal};
use crate::native::pyio::Interpreter;
use crate::native::{capture, Context, Env, Finished, Forward, Handled, Written};

/// `bd.run`'s default bound (`timeout=120.0`).
pub(crate) const BD_TIMEOUT: Duration = Duration::from_mins(2);

/// The bound on a `git` query the hive resolution runs. The payload's has none (it would
/// wait as long as git takes); past this one the port delegates rather than hang.
const GIT_BOUND: Duration = Duration::from_mins(2);

/// The engine's exit status for a `bd` that overran its bound (`engine.invoke`).
const TIMED_OUT: i32 = 124;

/// The setup cache's file name under the home (`setup.setup_state_path`).
const SETUP_STATE: &str = "setup-state.json";

/// Why a gated verb delegates when the setup gate may refuse it.
const GATE_REFUSED: Refusal = "the setup gate may refuse (no setup cache saying setup: true)";

/// The forward marker under the git common directory (`hive_forward.MARKER` under
/// `private_paths.GIT_PRIVATE_DIRNAME`).
const FORWARD_MARKER: [&str; 2] = ["bh", "forward.json"];

/// Why a port stops short of its own answer: a delegation, or the payload's refusal,
/// which the port prints as the payload does.
#[derive(Debug)]
pub(super) enum Stop {
    /// Hand the invocation to the payload.
    Delegate(Refusal),
    /// The payload's own refusal, answered.
    Answer(Finished),
}

impl From<Refusal> for Stop {
    fn from(reason: Refusal) -> Self {
        Stop::Delegate(reason)
    }
}

/// The handler's verdict: the answer, unless it holds text outside ASCII that a locale
/// other than UTF-8 would make Python write differently (or fail to write).
pub(super) fn handled(ctx: &Context, answer: Result<Finished, Stop>) -> Handled {
    if let Some(&signal) = ctx.interrupted.get() {
        return interrupted(ctx, signal);
    }
    let answer = match answer {
        Ok(done) | Err(Stop::Answer(done)) => done,
        Err(Stop::Delegate(reason)) => return Handled::Delegate(reason),
    };
    if (answer.stdout.is_ascii() && answer.stderr.is_ascii()) || ctx.env.utf8_locale() {
        Handled::Done(answer)
    } else {
        Handled::Delegate("non-ASCII output under a non-UTF-8 locale")
    }
}

/// `✗ <message>` on stderr, exit 1: a refusal the payload echoes.
pub(super) fn refused(message: &str) -> Stop {
    Stop::Answer(Finished {
        stderr: format!("✗ {message}\n").into_bytes(),
        code: 1,
        ..Finished::default()
    })
}

/// The host config, once the prelude lets the command run: the host layer, or the
/// effective config of a verified schema-2 entry ([`config::load_read`]).
pub(super) fn prelude(invocation: &Invocation, ctx: &Context) -> Result<HostConfig, Refusal> {
    let host = config::load_read(invocation, ctx)?;
    setup_gate(&ctx.env, &host)?;
    Ok(host)
}

/// Why a port that reads `bd` delegates on a verified entry hit.
pub(super) const BD_READ_ON_A_HIT: Refusal =
    "a bd read on a verified entry hit (a bd read is not free of effects: only the payload runs it)";

/// [`prelude`] for a port that reads `bd` (`work brief`, `issue`, `list`, `ready`), with
/// the delegations that do not hang on what bd prints: a locale that is not UTF-8 (Python
/// decodes `bd`'s output and writes the answer in the locale's encoding) and a `git` that
/// may record its runs.
///
/// On a verified entry hit the authority banner stays noted on `ctx` until the port has
/// its answer: it is written before that answer, and a port that delegates after `bd` ran
/// has written nothing, so the payload prints it once and runs `bd` again
/// (`docs/NATIVE.md`, accepted differences). The hit also needs what the passthrough
/// needs of the process: no descriptor bd would inherit and Python would close, and no
/// locale Python would change for bd.
pub(super) fn bd_read_prelude(
    invocation: &Invocation,
    ctx: &Context,
) -> Result<HostConfig, Refusal> {
    let host = prelude(invocation, ctx)?;
    if !ctx.env.utf8_locale() {
        return Err("a locale that is not UTF-8 (decided before bd runs)");
    }
    if ctx.env.git_may_trace() {
        return Err("a git that may record its runs (decided before git runs)");
    }
    if host.from_entry {
        passthrough::linux_only()?;
        passthrough::no_inherited_descriptors()?;
        passthrough::locale_left_alone(&ctx.env)?;
    }
    Ok(host)
}

/// The interpreter of the payload the shim would exec, which a `bd` forward needs to
/// write bd's output as Python's buffers would ([`crate::native::pyio`]); decided before
/// `bd` starts. No installed payload (a dev checkout), or an interpreter the shim has not
/// measured, delegates.
pub(super) fn forward_interpreter(ctx: &Context) -> Result<Interpreter, Refusal> {
    ctx.entry
        .payload_site()
        .as_deref()
        .and_then(Interpreter::of_site)
        .ok_or("a payload interpreter whose stream buffering the port has not measured")
}

/// `config.skip_setup_check()`: `BH_SKIP_SETUP_CHECK` stripped and lower-cased is one of
/// Python's true tokens.
fn skip_setup_check(env: &Env) -> Result<bool, Refusal> {
    let value = env
        .text("BH_SKIP_SETUP_CHECK")
        .map_err(|()| "a BH_SKIP_SETUP_CHECK that is not UTF-8")?;
    Ok(value.is_some_and(|v| {
        matches!(
            v.trim().to_ascii_lowercase().as_str(),
            "1" | "true" | "yes" | "on"
        )
    }))
}

/// The root callback's setup gate for a gated verb.
fn setup_gate(env: &Env, host: &HostConfig) -> Result<(), Refusal> {
    if skip_setup_check(env)? {
        return Ok(());
    }
    let bytes = std::fs::read(host.paths.home.join(SETUP_STATE)).map_err(|_| GATE_REFUSED)?;
    if !bytes.is_ascii() && !env.utf8_locale() {
        return Err("a non-ASCII setup cache under a non-UTF-8 locale");
    }
    let cache: Value = serde_json::from_slice(&bytes).map_err(|_| GATE_REFUSED)?;
    match cache.as_object().and_then(|map| map.get("setup")) {
        Some(Value::Bool(true)) => Ok(()),
        _ => Err(GATE_REFUSED),
    }
}

/// The workspace root of this invocation ([`roots::workspace_root`]). One derived with no
/// `$GIT_WORKSPACE` is noted on `ctx`, for the `bd` this port starts.
pub(super) fn workspace_root(ctx: &Context, host: &HostConfig) -> Result<String, Refusal> {
    let root = roots::workspace_root(&ctx.env, &host.paths.home, &host.doc)?;
    if roots::workspace_unset(&ctx.env)? {
        let _ = ctx.workspace.set(root.clone());
    }
    Ok(root)
}

/// A hive entry and its directory.
pub(super) struct Hive {
    /// The registry entry (or the minimal one the payload synthesises for an unregistered
    /// checkout).
    pub(super) entry: Value,
    /// `registry.hive_dir(entry)`.
    pub(super) dir: PathBuf,
}

/// Where a read runs.
pub(super) enum Target {
    /// A hive.
    Hive(Hive),
    /// No hive owns the working directory: bd walks up from it.
    Cwd(PathBuf),
}

impl Target {
    /// The directory `bd -C` names.
    pub(super) fn dir(&self) -> &Path {
        match self {
            Target::Hive(hive) => &hive.dir,
            Target::Cwd(dir) => dir,
        }
    }
}

fn field<'a>(entry: &'a Value, key: &str) -> &'a str {
    entry.get(key).and_then(Value::as_str).unwrap_or_default()
}

/// Whether a port may answer for `entry`'s hive. The Factory HQ entry's directory is
/// `config.hq_dir()`, not its triplet under the workspace (`registry.hive_dir`), and a
/// `kind` the ports do not name is Python's ([`footprint_of`]). No `kind`,
/// as on an unregistered checkout's minimal entry, is the empty one.
fn ported_hive(entry: &Value) -> Result<(), Refusal> {
    let kind = field(entry, "kind");
    if kind == "hq" {
        return Err("the Factory HQ hive (its directory is not under the workspace)");
    }
    footprint_of(kind).map(|_| ()).ok_or(UNREAD_KIND)
}

/// `registry.hive_dir(entry)` under the workspace `root`.
fn hive_at(root: &str, entry: Value) -> Hive {
    let dir = Path::new(root)
        .join(field(&entry, "provider"))
        .join(field(&entry, "org"))
        .join(field(&entry, "repo"));
    Hive { entry, dir }
}

/// `registry.find_entry(...)` or the synthesised `{provider, org, repo, prefix: repo}`.
fn entry_for(host: &HostConfig, provider: &str, org: &str, repo: &str) -> Value {
    host.hives()
        .iter()
        .find(|e| {
            field(e, "provider") == provider && field(e, "org") == org && field(e, "repo") == repo
        })
        .cloned()
        .unwrap_or_else(|| json!({"provider": provider, "org": org, "repo": repo, "prefix": repo}))
}

/// The hive `--hive` names (`registry.resolve_hive`); `Err` when none or several match
/// (the payload reports both).
fn named_hive(host: &HostConfig, ctx: &Context, hive: &str) -> Result<Hive, Refusal> {
    let entry = config::resolve_hive(host.hives(), hive)
        .ok_or("a --hive that resolves to no hive or to several")?
        .clone();
    ported_hive(&entry)?;
    Ok(hive_at(&workspace_root(ctx, host)?, entry))
}

/// `registry.current_hive(cfg)`: the hive owning the working directory, `None` when no
/// hive does (a directory under the worktree root above any worktree's leaf included:
/// `registry._entry_for_path` returns `None` there).
pub(super) fn current_hive(host: &HostConfig, ctx: &Context) -> Result<Option<Hive>, Stop> {
    let root = workspace_root(ctx, host)?;
    if let Some((provider, org, repo)) = workspace_identity(&ctx.cwd, &root)? {
        let entry = entry_for(host, &provider, &org, &repo);
        ported_hive(&entry)?;
        return Ok(Some(hive_at(&root, entry)));
    }
    let worktrees = roots::worktrees_root(&ctx.env, &host.paths.home, &host.doc)?;
    Ok(worktree_hive(host, &root, &ctx.cwd, &worktrees)?)
}

/// `config.root_containing(cwd)` then `registry._entry_for_path`: the hive of a managed
/// worktree `<worktrees>/<provider>/<org>/<repo>/<leaf>` holding `cwd`, `None` when the
/// root does not hold it.
fn worktree_hive(
    host: &HostConfig,
    root: &str,
    cwd: &Path,
    worktrees: &str,
) -> Result<Option<Hive>, Refusal> {
    let cwd = std::fs::canonicalize(cwd).map_err(|_| "a cwd that does not resolve")?;
    let Ok(base) = std::fs::canonicalize(worktrees) else {
        // `Path.resolve()` of a missing root is not an error in Python: no root holds cwd.
        return absent_root(worktrees);
    };
    let Ok(rel) = cwd.strip_prefix(&base) else {
        return Ok(None);
    };
    let parts: Vec<&str> = rel
        .components()
        .map(|c| c.as_os_str().to_str())
        .collect::<Option<_>>()
        .ok_or("a worktree path that is not UTF-8")?;
    match parts.as_slice() {
        [provider, org, repo, _leaf, ..] => {
            let entry = entry_for(host, provider, org, repo);
            ported_hive(&entry)?;
            Ok(Some(hive_at(root, entry)))
        }
        _ => Ok(None),
    }
}

/// A `$BH_WORKTREES` that does not exist holds nothing, but only a plain miss says so.
fn absent_root(worktrees: &str) -> Result<Option<Hive>, Refusal> {
    match std::fs::symlink_metadata(worktrees) {
        Err(err) if err.kind() == io::ErrorKind::NotFound => Ok(None),
        _ => Err("a worktree root the port cannot resolve"),
    }
}

/// `identity.workspace_identity()`: `(provider, org, repo)` of the working directory's
/// git top level under `root`, or `None`.
///
/// The payload runs `git` through `run.run(check=False)`: a `git` that is not there
/// (`FileNotFoundError`) comes back as exit 127, and one a signal ended as a negative
/// status, both "not zero", so both are `None` here too. Any other failure to start it
/// (`EACCES` for a `git` that is not executable, `ENOEXEC`) raises out of `run.run`, and
/// output that is not UTF-8 raises in Python's decode: both delegate, as does a `git`
/// past [`GIT_BOUND`], which would still hold the payload.
fn workspace_identity(cwd: &Path, root: &str) -> Result<Option<(String, String, String)>, Refusal> {
    let out = match capture::capture(
        Command::new("git")
            .args(["rev-parse", "--show-toplevel"])
            .current_dir(cwd)
            .stdin(Stdio::null()),
        GIT_BOUND,
    ) {
        Ok(out) => out,
        Err(capture::NOT_FOUND) => return Ok(None),
        Err(capture::NOT_STARTED) => {
            return Err("a git that cannot be started, and is there (the payload raises)")
        }
        Err(_) => return Err("a git query that overran its bound"),
    };
    if !out.status.success() {
        return Ok(None);
    }
    let text = String::from_utf8(out.stdout).map_err(|_| "a git top level that is not UTF-8")?;
    let top = text.trim();
    let Some(rest) = top.strip_prefix(root).and_then(|r| r.strip_prefix('/')) else {
        return Ok(None);
    };
    let parts: Vec<&str> = rest.split('/').collect();
    match parts.as_slice() {
        [provider, org, .., repo] if parts.len() >= 3 => Ok(Some((
            (*provider).to_string(),
            (*org).to_string(),
            (*repo).to_string(),
        ))),
        _ => Ok(None),
    }
}

/// `worktree._resolve_entry(cfg, hive)`: the hive a bead verb works in. Without `--hive`
/// and outside every hive the payload refuses, and the port answers that refusal.
pub(super) fn bead_hive(host: &HostConfig, ctx: &Context, hive: &str) -> Result<Hive, Stop> {
    if !hive.is_empty() {
        return Ok(named_hive(host, ctx, hive)?);
    }
    current_hive(host, ctx)?
        .ok_or_else(|| refused("no --hive given and cwd is not a repo under $GIT_WORKSPACE"))
}

/// `registry.hive_dir_for(cfg, hive)`: where a bead-less read runs.
pub(super) fn read_target(host: &HostConfig, ctx: &Context, hive: &str) -> Result<Target, Stop> {
    if !hive.is_empty() {
        return Ok(named_hive(host, ctx, hive).map(Target::Hive)?);
    }
    Ok(match current_hive(host, ctx)? {
        Some(hive) => Target::Hive(hive),
        None => Target::Cwd(ctx.cwd.clone()),
    })
}

/// What `bd` printed, as the payload's text-mode capture would hand it on.
#[derive(Debug)]
pub(super) struct Captured {
    pub(super) stdout: String,
    pub(super) stderr: String,
    /// `returncode`: negative for a signal.
    pub(super) code: i32,
}

impl Captured {
    /// `work_reads.emit_forward`: bd's output verbatim, written as Python's buffers write
    /// it, and its exit status ([`exit_status`]).
    pub(super) fn forwarded(self, interpreter: Interpreter) -> Finished {
        let echoed_from = self.stderr.len();
        Finished {
            stdout: self.stdout.into_bytes(),
            stderr: self.stderr.into_bytes(),
            code: exit_status(self.code),
            written: Written::Forwarded(Forward { echoed_from }),
            interpreter: Some(interpreter),
            ..Finished::default()
        }
    }

    /// The answer echoed as it stands (a failed API read the brief prints): its text, and
    /// its exit status ([`exit_status`]).
    pub(super) fn echoed(self) -> Finished {
        Finished {
            stdout: self.stdout.into_bytes(),
            stderr: self.stderr.into_bytes(),
            code: exit_status(self.code),
            ..Finished::default()
        }
    }
}

/// The process status of `raise typer.Exit(code)`: click's `sys.exit(code)`, which the
/// interpreter hands to `exit()`, so a signal's `-N` is `(-N) & 0xff`.
pub(super) fn exit_status(code: i32) -> u8 {
    u8::try_from(code & 0xff).unwrap_or_default()
}

/// Whether a path probe shows the path is absent.
fn absent(err: &io::Error) -> bool {
    matches!(
        err.kind(),
        io::ErrorKind::NotFound | io::ErrorKind::NotADirectory
    )
}

/// `worktree._bead_kind`'s own query, with git's stderr left where the payload leaves it:
/// on the terminal. Anything but a silent yes or no (a checkout that is missing or
/// broken) delegates. As `worktree._run_git` runs it, without any `GIT_*` variable.
pub(super) fn checkout_readable(ctx: &Context, dir: &Path, bead: &str) -> Result<(), Refusal> {
    const UNREADABLE: Refusal =
        "a hive checkout git cannot read (git's own words are the payload's)";
    let mut git = Command::new("git");
    git.arg("-C")
        .arg(dir)
        .args(["show-ref", "--verify", "--quiet"])
        .arg(format!("refs/heads/wt/bead/epic/{bead}"))
        .stdin(Stdio::null());
    for (name, _) in ctx.env.pairs() {
        if name.as_encoded_bytes().starts_with(b"GIT_") {
            git.env_remove(name);
        }
    }
    let out = capture::capture(&mut git, GIT_BOUND).map_err(|_| UNREADABLE)?;
    if matches!(out.status.code(), Some(0 | 1)) && out.stderr.is_empty() && out.stdout.is_empty() {
        Ok(())
    } else {
        Err(UNREADABLE)
    }
}

/// `Err` when `dir` is a checkout with a forward marker, or when that cannot be told.
fn not_forwarded(dir: &Path) -> Result<(), Refusal> {
    let out = capture::capture(
        Command::new("git")
            .arg("-C")
            .arg(dir)
            .args(["rev-parse", "--git-common-dir"])
            .stdin(Stdio::null()),
        GIT_BOUND,
    )
    .map_err(|_| "a git query that could not run within its bound")?;
    if !out.status.success() {
        // Not a checkout: the payload's fuller probe fails there too, so nothing forwards.
        return Ok(());
    }
    let text = String::from_utf8(out.stdout).map_err(|_| "a git common dir that is not UTF-8")?;
    marker_absent(dir, text.trim())
}

/// `Err` when `<dir>/<common>/bh/forward.json` exists, or when the probe cannot tell.
fn marker_absent(dir: &Path, common: &str) -> Result<(), Refusal> {
    if common.is_empty() || common.contains('\n') {
        return Err("a git common dir the port cannot read");
    }
    let mut marker = dir.join(common);
    marker.extend(FORWARD_MARKER);
    match std::fs::symlink_metadata(&marker) {
        Err(err) if absent(&err) => Ok(()),
        Ok(_) => Err("a forward marker (bd goes to the primary)"),
        Err(_) => Err("a forward marker the port cannot probe"),
    }
}

/// A read verb for `target`: over the hive's Beads API when [`beads_api`] answers it (the
/// hive routes to the API and the read has a shape the API reproduces byte for byte),
/// else `bd -C <dir> <args>` as [`bd`] runs it. The API is asked only under a UTF-8
/// locale: past the first request nothing may delegate on the output's encoding, since
/// that would ask again through `bd`. On a verified entry hit it is not asked: the
/// payload starts `bd` for every one of these reads there.
pub(super) fn read(
    ctx: &Context,
    host: &HostConfig,
    target: &Target,
    args: &[String],
) -> Result<Captured, Refusal> {
    if let Target::Hive(hive) = target {
        if let Some(read) = api_read(ctx, host, hive, args)? {
            let outcome = beads_api::fetch(&ctx.env, host, hive, &read)?;
            if let Some(answer) = beads_api::printed(outcome) {
                return Ok(Captured {
                    stdout: answer.stdout,
                    stderr: answer.stderr,
                    code: i32::from(answer.code),
                });
            }
        }
    }
    bd(ctx, target.dir(), args)
}

/// The API read `args` asks of `hive`, if any; `Err` for a forwarded hive (its `bd` goes
/// to the primary: the payload answers), checked before anything is sent.
fn api_read(
    ctx: &Context,
    host: &HostConfig,
    hive: &Hive,
    args: &[String],
) -> Result<Option<beads_api::Read>, Refusal> {
    if host.from_entry {
        return Ok(None);
    }
    let Some(read) = beads_api::servable(args, beads_api::prefix(&hive.entry)) else {
        return Ok(None);
    };
    not_forwarded(&hive.dir)?;
    Ok(ctx.env.utf8_locale().then_some(read))
}

/// `bd.show(bead, hive)` for the brief: the bead's `bd show --json` answer parsed (`None`
/// when there is no such bead or bd failed), over the hive's Beads API when it answers,
/// else from `bd` (the API's `not_found` included). [`Shown::Answered`] is a failed API
/// read, final as it stands.
pub(super) fn show_json(
    ctx: &Context,
    host: &HostConfig,
    hive: &Hive,
    bead: &str,
) -> Result<Shown, Refusal> {
    let args = ["show".to_string(), bead.to_string(), "--json".to_string()];
    if let Some(read) = api_read(ctx, host, hive, &args)? {
        match beads_api::fetch(&ctx.env, host, hive, &read)? {
            // No capable service, or its `not_found`: bd reads it, resolving a partial id.
            beads_api::Outcome::Bd => {}
            beads_api::Outcome::Found(document) => {
                return Ok(match serde_json::from_str(&document) {
                    Ok(value) => Shown::Bead(Some(value)),
                    Err(_) => Shown::Answered(Captured {
                        stdout: String::new(),
                        stderr: "✗ Beads read failed: an answer that does not parse\n".to_string(),
                        code: 1,
                    }),
                });
            }
            beads_api::Outcome::Done(answer) => {
                return Ok(Shown::Answered(Captured {
                    stdout: answer.stdout,
                    stderr: answer.stderr,
                    code: i32::from(answer.code),
                }))
            }
        }
    }
    bd_json(ctx, &hive.dir, &["show", bead]).map(Shown::Bead)
}

/// What [`show_json`] read.
#[derive(Debug)]
pub(super) enum Shown {
    /// The parsed `bd show --json` answer, or `None` for no such bead.
    Bead(Option<Value>),
    /// The command's answer as it stands (a failed API read).
    Answered(Captured),
}

/// Runs `bd -C <dir> <args>` as `bd.run(..., capture=True)` does: stdin inherited, and
/// the 120 s bound covering bd's exit and both pipes' ends ([`capture::capture`]). bd's
/// own auto-push is off, as `engine.no_auto_push_env` sets it for every bd, and a blank
/// `GIT_WORKSPACE` is filled, as `run.child_env` fills it.
///
/// The interrupts are caught while bd runs ([`Interrupts`]). One that arrives is noted on
/// `ctx`, which [`handled`] turns into the command's end, whatever the port made of the
/// empty result.
pub(super) fn bd(ctx: &Context, dir: &Path, args: &[String]) -> Result<Captured, Refusal> {
    not_forwarded(dir)?;
    let mut command = Command::new("bd");
    command
        .arg("-C")
        .arg(dir)
        .args(args)
        .env("BD_DOLT_AUTO_PUSH", "false")
        .stdin(Stdio::inherit());
    if roots::workspace_unset(&ctx.env)? {
        let root = ctx
            .workspace
            .get()
            .ok_or("no GIT_WORKSPACE and no root derived for bd")?;
        command.env("GIT_WORKSPACE", root);
    }
    let mut interrupts = Interrupts::arm()?;
    let out = capture::capture_watched(&mut command, ctx.bd_timeout, ctx.bd_grace, &mut || {
        interrupts.pending()
    });
    // From here a signal acts by default; one that arrived before is still seen.
    interrupts.release();
    let interrupted = match (&out, interrupts.pending()) {
        (Ok(capture::Watched::Interrupted(signal)), _) => Some(*signal),
        (_, signal) => signal,
    };
    if let Some(signal) = interrupted {
        let _ = ctx.interrupted.set(signal);
        return Ok(Captured {
            stdout: String::new(),
            stderr: String::new(),
            code: signal.wrapping_neg(),
        });
    }
    let out = match out {
        Ok(capture::Watched::Done(out)) => out,
        Ok(capture::Watched::Interrupted(_)) => return Err("an interrupt without a signal"),
        Err(capture::OVERRAN | capture::PIPE_OPEN) => return Ok(timed_out(args)),
        Err(reason) => return Err(reason),
    };
    let code = out.status.code().unwrap_or_else(|| -signal_of(out.status));
    Ok(Captured {
        stdout: text(ctx, out.stdout)?,
        stderr: text(ctx, out.stderr)?,
        code,
    })
}

/// The interrupts a port catches while its bd runs, so that none leaves bd running
/// without its bound: the passthrough's set ([`passthrough::spawned`]). After
/// [`Interrupts::release`] each acts by default again.
struct Interrupts {
    #[cfg(target_os = "linux")]
    signals: signal_hook::iterator::Signals,
    released: Arc<AtomicBool>,
}

#[cfg(target_os = "linux")]
impl Interrupts {
    fn arm() -> Result<Self, Refusal> {
        const UNCAUGHT: Refusal = "the interrupt signals cannot be caught";
        let caught = passthrough::spawned::not_ignored()?;
        let released = Arc::new(AtomicBool::new(false));
        for &signal in &caught {
            signal_hook::flag::register_conditional_default(signal, Arc::clone(&released))
                .map_err(|_| UNCAUGHT)?;
        }
        let signals = signal_hook::iterator::Signals::new(caught).map_err(|_| UNCAUGHT)?;
        Ok(Self { signals, released })
    }

    fn pending(&mut self) -> Option<i32> {
        self.signals.pending().next()
    }
}

#[cfg(not(target_os = "linux"))]
impl Interrupts {
    fn arm() -> Result<Self, Refusal> {
        Ok(Self {
            released: Arc::new(AtomicBool::new(false)),
        })
    }

    fn pending(&mut self) -> Option<i32> {
        None
    }
}

impl Interrupts {
    fn release(&self) {
        self.released.store(true, Ordering::SeqCst);
    }
}

/// The end of a command whose bd was interrupted: SIGINT is the payload's
/// `KeyboardInterrupt`, exit 130 and nothing printed but the startup lines; any other
/// signal is died of, the startup lines written first.
fn interrupted(ctx: &Context, signal: i32) -> Handled {
    const SIGINT: i32 = 2;
    if signal == SIGINT {
        return Handled::Done(Finished {
            code: 130,
            ..Finished::default()
        });
    }
    if let Some(lines) = ctx.startup.get() {
        let _ = io::Write::write_all(&mut io::stderr(), lines);
    }
    #[cfg(target_os = "linux")]
    passthrough::spawned::die_of(signal);
    // Only if dying failed: the shell's `128 + signal`.
    Handled::Done(Finished {
        code: u8::try_from(signal.saturating_add(128) & 0xff).unwrap_or(1),
        ..Finished::default()
    })
}

/// The signal that ended a child, as `Popen.returncode` reports it negated.
#[cfg(unix)]
fn signal_of(status: std::process::ExitStatus) -> i32 {
    use std::os::unix::process::ExitStatusExt;
    status.signal().unwrap_or_default()
}

#[cfg(not(unix))]
fn signal_of(_status: std::process::ExitStatus) -> i32 {
    0
}

/// `engine.invoke`'s answer for a `bd` that overran `bd.run`'s 120 s (`subprocess.run`
/// killed it): no stdout, and `engine.timeout_message` on stderr, without a newline.
fn timed_out(args: &[String]) -> Captured {
    let secs = BD_TIMEOUT.as_secs();
    Captured {
        stdout: String::new(),
        stderr: format!("bd {} timed out after {secs}s", args.join(" ")),
        code: TIMED_OUT,
    }
}

/// `bd.json(args, dir)`: bd's `--json` answer parsed, `None` when bd failed. `Err` when
/// the answer is not JSON this port reads exactly as Python's `json.loads` does.
pub(super) fn bd_json(ctx: &Context, dir: &Path, args: &[&str]) -> Result<Option<Value>, Refusal> {
    let mut words: Vec<String> = args.iter().map(|a| (*a).to_string()).collect();
    words.push("--json".to_string());
    let done = bd(ctx, dir, &words)?;
    if done.code != 0 {
        return Ok(None);
    }
    let body = if done.stdout.is_empty() {
        "null"
    } else {
        done.stdout.as_str()
    };
    match serde_json::from_str(body) {
        Ok(value) => Ok(Some(value)),
        // `json.loads` refuses it too: `bd.json` returns None.
        Err(error) if !python_may_parse(body, &error) => Ok(None),
        Err(_) => Err("bd output that json.loads may read where serde does not"),
    }
}

/// Whether `json.loads` may accept `body` although `serde_json` refused it with `error`:
/// the literals `NaN` and `Infinity`, a number out of a float's range (Python reads
/// `inf`), a `\u` escape serde will not take (a lone surrogate, which Python keeps), or
/// nesting past `serde_json`'s recursion limit. Anything else serde refuses (a truncated
/// or empty document, text around it, a control character in a string, a byte-order
/// mark), Python refuses too.
fn python_may_parse(body: &str, error: &serde_json::Error) -> bool {
    let said = error.to_string();
    body.contains("NaN")
        || body.contains("Infinity")
        || [
            "number out of range",
            "recursion limit",
            "surrogate",
            "hex escape",
            "code point",
        ]
        .iter()
        .any(|why| said.contains(why))
}

/// The text Python's text-mode capture decodes `bytes` to (`Popen._translate_newlines`):
/// UTF-8 (the locale is, [`bd_read_prelude`]), then `\r\n` and every other `\r` read as
/// `\n`. Bytes that are not UTF-8 raise there.
fn text(ctx: &Context, bytes: Vec<u8>) -> Result<String, Refusal> {
    if !bytes.is_ascii() && !ctx.env.utf8_locale() {
        return Err("non-ASCII output under a non-UTF-8 locale");
    }
    let text = String::from_utf8(bytes).map_err(|_| "output that is not UTF-8")?;
    if !text.contains('\r') {
        return Ok(text);
    }
    Ok(text.replace("\r\n", "\n").replace('\r', "\n"))
}

#[cfg(test)]
mod tests {
    #![allow(clippy::unwrap_used, clippy::expect_used, clippy::panic)]

    use std::fs;

    use super::*;

    /// A context whose payload is a planted Python 3.12 one: nothing here looks for the
    /// installed payload (or reads the real home to find it).
    fn ctx(pairs: &[(&str, &str)], cwd: &Path) -> Context {
        let mut ctx = Context::new(Env::of(pairs), cwd.to_path_buf());
        ctx.entry = config::entry::Inputs::fixed(
            0.0,
            Path::new("/nonexistent/beadhive"),
            Path::new("/nonexistent/lib/python3.12/site-packages"),
        );
        ctx
    }

    fn scratch(name: &str) -> PathBuf {
        let root = std::env::temp_dir().join(format!("bh-work-read-{name}-{}", std::process::id()));
        let _ = fs::remove_dir_all(&root);
        fs::create_dir_all(&root).unwrap();
        root.canonicalize().unwrap()
    }

    fn decide(words: &[&str], ctx: &Context) -> Handled {
        let args: Vec<std::ffi::OsString> = words.iter().map(Into::into).collect();
        crate::native::decide(&args, ctx)
    }

    #[test]
    fn bh_native_zero_forces_python_for_every_work_read() {
        let off = ctx(&[("BH_NATIVE", "0")], Path::new("/"));
        for words in [
            &["work", "issue", "fx-1"][..],
            &["work", "list", "--json"],
            &["work", "ready"],
            &["work", "brief", "fx-1"],
        ] {
            assert_eq!(
                decide(words, &off),
                Handled::Delegate("BH_NATIVE forces the Python payload"),
                "{words:?}"
            );
        }
    }

    /// Parses `words` as the shim would once the operation is native-owned (the table is
    /// injected, so the test does not depend on it) and hands the result to its handler.
    fn handle(words: &[&str], ctx: &Context) -> Handled {
        let args: Vec<String> = words.iter().map(|w| (*w).to_string()).collect();
        match crate::native::argv::recognise_with(&args, |_| true) {
            Err(reason) => Handled::Delegate(reason),
            Ok(invocation) => {
                super::super::handler(invocation.operation.name).unwrap()(&invocation, ctx)
            }
        }
    }

    #[test]
    fn unrecognised_work_reads_delegate_before_anything_runs() {
        let on = ctx(&[], Path::new("/"));
        for (words, reason) in [
            (&["work", "issue"][..], "a missing argument"),
            (&["work", "brief", "fx-1", "--json"], "an unknown option"),
            (&["work", "brief", "fx-1", "extra"], "an extra argument"),
            (&["work", "list", "--help"], "a help token"),
            (&["work", "ready", "--", "x"], "`--`"),
            (
                &["work", "issue", "--json", "fx-1"],
                "an unknown option where an argument belongs",
            ),
            (
                &["work", "issue", "fx-1", "--hive", "a", "--hive", "b"],
                "a repeated option",
            ),
        ] {
            assert_eq!(handle(words, &on), Handled::Delegate(reason), "{words:?}");
        }
    }

    #[test]
    fn the_prelude_delegates_without_a_host_config_a_setup_or_a_workspace() {
        let root = scratch("prelude");
        let home = root.to_str().unwrap();
        let only_home = [("BH_HOME", home), ("HOME", home)];
        let on = ctx(&only_home, &root);
        for words in [
            &["work", "list"][..],
            &["work", "ready"],
            &["work", "issue", "fx-1"],
            &["work", "brief", "fx-1"],
        ] {
            assert_eq!(
                handle(words, &on),
                Handled::Delegate("no host config file"),
                "{words:?}"
            );
        }
        fs::write(root.join("config.yaml"), "schema_version: 1\n").unwrap();
        assert!(matches!(
            handle(&["work", "ready"], &on),
            Handled::Delegate(reason) if reason.starts_with("the setup gate")
        ));
        let skip = [
            ("BH_HOME", home),
            ("HOME", home),
            ("BH_SKIP_SETUP_CHECK", "1"),
        ];
        for words in [&["work", "issue", "fx-1"][..], &["work", "brief", "fx-1"]] {
            assert!(
                matches!(
                    handle(words, &ctx(&skip, &root)),
                    Handled::Delegate("a derived workspace root that does not resolve")
                ),
                "{words:?}"
            );
        }
        // A bead id the brief does not handle delegates before anything runs.
        assert_eq!(
            handle(&["work", "brief", "a/b"], &ctx(&skip, &root)),
            Handled::Delegate("a bead id outside the plain characters")
        );
        fs::remove_dir_all(&root).unwrap();
    }

    #[test]
    fn the_setup_gate_follows_the_flag_and_the_cache() {
        let root = scratch("gate");
        let host = HostConfig {
            paths: config::Paths::resolve(&Env::of(&[("BH_HOME", root.to_str().unwrap())]))
                .unwrap(),
            doc: json!({"schema_version": 1}),
            from_entry: false,
        };
        for flag in ["1", "TRUE", " yes ", "on"] {
            assert!(setup_gate(&Env::of(&[("BH_SKIP_SETUP_CHECK", flag)]), &host).is_ok());
        }
        for flag in ["0", "no", "", "2"] {
            assert!(setup_gate(&Env::of(&[("BH_SKIP_SETUP_CHECK", flag)]), &host).is_err());
        }
        for (cache, ok) in [
            ("{\"setup\": true}", true),
            ("{\"setup\": false}", false),
            ("{\"setup\": 1}", false),
            ("[true]", false),
            ("not json", false),
        ] {
            fs::write(root.join(SETUP_STATE), cache).unwrap();
            assert_eq!(setup_gate(&Env::of(&[]), &host).is_ok(), ok, "{cache}");
        }
        fs::remove_dir_all(&root).unwrap();
    }

    #[test]
    fn the_beads_api_is_not_asked_on_an_entry_hit() {
        let ctx = ctx(&[("LANG", "C.UTF-8")], Path::new("/"));
        let hive = Hive {
            entry: json!({"prefix": "fx"}),
            dir: PathBuf::from("/nonexistent/hive"),
        };
        let args = ["show", "fx-abc1", "--json"].map(String::from);
        let asked = |from_entry| {
            let host = HostConfig {
                paths: config::Paths::resolve(&Env::of(&[("BH_HOME", "/x")])).unwrap(),
                doc: json!({"schema_version": 1}),
                from_entry,
            };
            // It runs git: see `crate::testing`.
            crate::testing::exclusive(|| api_read(&ctx, &host, &hive, &args))
                .unwrap()
                .is_some()
        };
        assert!(asked(false));
        assert!(!asked(true));
    }

    #[test]
    fn a_named_hive_lives_under_the_workspace() {
        let root = scratch("named");
        let host = HostConfig {
            paths: config::Paths::resolve(&Env::of(&[("BH_HOME", "/x")])).unwrap(),
            doc: json!({"schema_version": 1, "managed_repos": [
                {"provider": "github", "org": "o", "repo": "r", "prefix": "fx"},
            ]}),
            from_entry: false,
        };
        let c = ctx(&[("GIT_WORKSPACE", root.to_str().unwrap())], Path::new("/"));
        let hive = named_hive(&host, &c, "fx").unwrap();
        assert_eq!(hive.dir, root.join("github/o/r"));
        assert_eq!(field(&hive.entry, "prefix"), "fx");
        assert!(named_hive(&host, &c, "zz").is_err());
        // An unregistered checkout gets the payload's minimal entry.
        assert_eq!(
            entry_for(&host, "gitlab", "a", "b"),
            json!({"provider": "gitlab", "org": "a", "repo": "b", "prefix": "b"})
        );
        fs::remove_dir_all(&root).unwrap();
    }

    #[test]
    fn a_hive_of_a_kind_the_port_does_not_name_delegates() {
        let entry = |kind: &str| json!({"prefix": "fx", "kind": kind});
        for kind in ["org-native", "personal", "prototype", "external", ""] {
            assert_eq!(ported_hive(&entry(kind)), Ok(()), "{kind:?}");
        }
        assert_eq!(ported_hive(&json!({"prefix": "fx"})), Ok(()));
        for kind in ["fork", "spoon"] {
            assert_eq!(ported_hive(&entry(kind)), Err(UNREAD_KIND), "{kind:?}");
        }
        assert!(ported_hive(&entry("hq")).is_err());
    }

    #[test]
    fn a_cwd_in_a_worktree_maps_back_to_its_hive() {
        let root = scratch("wt");
        let ws = root.join("ws");
        let wts = root.join("wts");
        let leaf = wts.join("github/o/r/fx-1/sub");
        fs::create_dir_all(&ws).unwrap();
        fs::create_dir_all(&leaf).unwrap();
        let host = HostConfig {
            paths: config::Paths::resolve(&Env::of(&[("BH_HOME", "/x")])).unwrap(),
            doc: json!({"schema_version": 1}),
            from_entry: false,
        };
        let (ws, wts_text) = (ws.to_str().unwrap(), wts.to_str().unwrap());
        let hive = worktree_hive(&host, ws, &leaf, wts_text).unwrap().unwrap();
        assert_eq!(hive.dir, Path::new(ws).join("github/o/r"));
        // Too shallow (the root itself included), outside the root, or a root that does
        // not exist: no hive (`registry._entry_for_path` returns None).
        for elsewhere in [wts.join("github/o"), wts.clone(), root.clone()] {
            assert!(worktree_hive(&host, ws, &elsewhere, wts_text)
                .unwrap()
                .is_none());
        }
        let missing = root.join("none");
        assert!(worktree_hive(&host, ws, &leaf, missing.to_str().unwrap())
            .unwrap()
            .is_none());
        fs::remove_dir_all(&root).unwrap();
    }

    #[test]
    fn only_text_python_decodes_identically_is_handed_back() {
        let c = ctx(&[("LANG", "C.UTF-8")], Path::new("/"));
        assert_eq!(text(&c, b"a\n".to_vec()).unwrap(), "a\n");
        assert_eq!(text(&c, "é".as_bytes().to_vec()).unwrap(), "é");
        // Universal newlines: `\r\n` and a lone `\r` both read as `\n`.
        assert_eq!(
            text(&c, b"a\r\nb\rc\r\r\n".to_vec()).unwrap(),
            "a\nb\nc\n\n"
        );
        assert!(text(&c, vec![0xff]).is_err());
        let latin = ctx(&[("LANG", "en_US.ISO-8859-1")], Path::new("/"));
        assert!(text(&latin, "é".as_bytes().to_vec()).is_err());
        assert!(text(&latin, b"a".to_vec()).is_ok());
    }

    #[test]
    fn a_forward_needs_a_measured_interpreter_decided_before_bd() {
        let root = scratch("interp");
        assert!(forward_interpreter(&ctx(&[], &root)).is_ok());
        for purelib in ["/e/lib/python3.13/site-packages", "/e/lib/site-packages"] {
            let mut c = ctx(&[], &root);
            c.entry = config::entry::Inputs::fixed(0.0, Path::new("/e/pkg"), Path::new(purelib));
            assert!(forward_interpreter(&c).is_err(), "{purelib}");
        }
        fs::remove_dir_all(&root).unwrap();
    }

    #[test]
    fn a_bd_that_overran_is_the_engines_timeout_result_and_a_signal_exits_as_sys_exit() {
        let words: Vec<String> = ["list", "--status", "open"].map(String::from).to_vec();
        let late = timed_out(&words);
        assert_eq!(
            (late.stdout.as_str(), late.stderr.as_str(), late.code),
            ("", "bd list --status open timed out after 120s", 124)
        );
        assert_eq!(exit_status(-9), 247);
        assert_eq!(exit_status(-15), 241);
        assert_eq!(exit_status(3), 3);
    }

    #[test]
    fn json_python_refuses_is_no_bead_and_json_it_may_read_delegates() {
        let may = |body: &str| {
            let error = serde_json::from_str::<Value>(body).unwrap_err();
            python_may_parse(body, &error)
        };
        for body in [
            "not json",
            "{\"id\": ",
            "Warning: x\n{}",
            "[1,]",
            "[\"a\u{1}\"]",
            "",
        ] {
            assert!(!may(body), "{body:?}");
        }
        for body in [
            "{\"x\": NaN}",
            "[-Infinity]",
            "[1e400]",
            "[\"\\ud800\"]",
            "[\"\\udc00\"]",
            &"[".repeat(200),
        ] {
            assert!(may(body), "{body:?}");
        }
    }

    #[test]
    fn a_forward_marker_delegates() {
        let root = scratch("fwd");
        assert!(marker_absent(&root, ".git").is_ok());
        fs::create_dir_all(root.join(".git/bh")).unwrap();
        assert!(marker_absent(&root, ".git").is_ok());
        fs::write(root.join(".git/bh/forward.json"), "{}").unwrap();
        assert!(marker_absent(&root, ".git").is_err());
        // An absolute common dir (a linked worktree's) is probed as given.
        let common = root.join(".git");
        assert!(marker_absent(Path::new("/elsewhere"), common.to_str().unwrap()).is_err());
        assert!(marker_absent(&root, "").is_err());
        fs::remove_dir_all(&root).unwrap();
    }
}
