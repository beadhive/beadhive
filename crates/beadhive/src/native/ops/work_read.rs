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
//!   itself. The workspace root is `$GIT_WORKSPACE` only: without it the payload derives
//!   the root from configuration and the legacy layout, which is not ported, so the read
//!   delegates. A hive directory is `<root>/<provider>/<org>/<repo>`.
//! - **`bd`** (`bd.run` through `Engine.invoke`): `bd -C <hive> <args>`, the process
//!   environment and working directory inherited, stdin inherited, output captured, and a
//!   120 s bound that covers bd's exit and both pipes' ends, as `subprocess.run`'s
//!   `timeout` does (a grandchild holding a pipe open cannot hang the shim). A hive
//!   checkout with a forward marker (`<git common dir>/bh/forward.json`,
//!   `hive_forward.read_marker`) delegates: its `bd` goes to the primary's server. The
//!   output is handed back only when Python's text-mode capture would decode it to the
//!   same bytes: valid UTF-8 (ASCII under a locale that is not UTF-8) with no carriage
//!   return (universal newlines rewrite it). A `bd` that cannot start, that a signal
//!   ended, or that (or whose pipes) overran the bound delegates: the payload says what
//!   happened in its own words, and runs `bd` again to get there.
//! - **A `bd` read is not free of effects.** bd 1.3.4's `list`, `ready` and `show`
//!   without `--json` may print a tip and record it as shown in the store's local
//!   metadata, so a read whose output is thrown away can take a tip from the run that
//!   prints. Off a hit the ports above run `bd` and may still delegate afterwards, as
//!   they did before the entry reader (the audit bead, bh-6f57nv, weighs that). On a
//!   verified entry hit nothing does: the forwards (`work issue`, `list`, `ready`)
//!   delegate straight after the prelude, before any `git` or `bd` starts
//!   ([`forward_prelude`]), and `work brief` runs its one `bd` read after the banner is
//!   written and never delegates after it (`work_brief::BriefRead`). What brief still
//!   runs before its last delegation point is `git rev-parse` (the hive of the working
//!   directory, the forward-marker probe): a query that records nothing, which Python
//!   runs again in the same way.

use std::io;
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};
use std::time::Duration;

use serde_json::{json, Value};

use crate::native::argv::Invocation;
use crate::native::config::{self, HostConfig, Refusal};
use crate::native::{capture, Context, Env, Finished, Handled};

/// `bd.run`'s default bound (`timeout=120.0`).
const BD_TIMEOUT: Duration = Duration::from_mins(2);

/// The setup cache's file name under the home (`setup.setup_state_path`).
const SETUP_STATE: &str = "setup-state.json";

/// Why a gated verb delegates when the setup gate may refuse it.
const GATE_REFUSED: Refusal = "the setup gate may refuse (no setup cache saying setup: true)";

/// The forward marker under the git common directory (`hive_forward.MARKER` under
/// `private_paths.GIT_PRIVATE_DIRNAME`).
const FORWARD_MARKER: [&str; 2] = ["bh", "forward.json"];

/// The handler's verdict: the answer, unless it holds text outside ASCII that a locale
/// other than UTF-8 would make Python write differently (or fail to write).
pub(super) fn handled(ctx: &Context, answer: Result<Finished, Refusal>) -> Handled {
    match answer {
        Ok(done) if (done.stdout.is_ascii() && done.stderr.is_ascii()) || ctx.env.utf8_locale() => {
            Handled::Done(done)
        }
        Ok(_) => Handled::Delegate("non-ASCII output under a non-UTF-8 locale"),
        Err(reason) => Handled::Delegate(reason),
    }
}

/// The host config, once the prelude lets the command run: the host layer, or the
/// effective config of a verified schema-2 entry ([`config::load_read`]).
pub(super) fn prelude(invocation: &Invocation, ctx: &Context) -> Result<HostConfig, Refusal> {
    let host = config::load_read(invocation, ctx)?;
    setup_gate(&ctx.env, &host)?;
    Ok(host)
}

/// Why a `bd` forward delegates on a verified entry hit.
pub(super) const FORWARD_ON_A_HIT: Refusal =
    "a bd forward on a verified entry hit (a bd read is not free of effects: only the payload runs it)";

/// [`prelude`] for a `bd` forward (`work issue`, `list`, `ready`): off a hit the host
/// config, on a verified entry hit a delegation before anything is spawned. Deciding
/// whether a forward can answer natively there would take a `bd` run whose output (and
/// whatever bd recorded while printing it) a delegation then throws away.
pub(super) fn forward_prelude(
    invocation: &Invocation,
    ctx: &Context,
) -> Result<HostConfig, Refusal> {
    let host = prelude(invocation, ctx)?;
    if host.from_entry {
        return Err(FORWARD_ON_A_HIT);
    }
    Ok(host)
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

/// `identity.workspace_root()` when `$GIT_WORKSPACE` names it: the value, stripped,
/// resolved. Without the variable the payload reads configuration and the legacy layout:
/// delegate.
pub(super) fn workspace_root(env: &Env) -> Result<String, Refusal> {
    let raw = env
        .text("GIT_WORKSPACE")
        .map_err(|()| "a GIT_WORKSPACE that is not UTF-8")?
        .ok_or("no GIT_WORKSPACE (the payload derives the workspace root)")?;
    if raw.trim() != raw || raw.chars().any(char::is_control) {
        return Err("a GIT_WORKSPACE with surrounding blanks or a control character");
    }
    if raw.starts_with('~') {
        return Err("a GIT_WORKSPACE that needs `~` expanded");
    }
    resolved(Path::new(raw)).ok_or("a GIT_WORKSPACE that does not resolve")
}

/// `str(Path(p).resolve())` for a path that exists and is UTF-8.
fn resolved(path: &Path) -> Option<String> {
    let real = std::fs::canonicalize(path).ok()?;
    real.to_str().map(str::to_string)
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
fn named_hive(host: &HostConfig, env: &Env, hive: &str) -> Result<Hive, Refusal> {
    let entry = config::resolve_hive(host.hives(), hive)
        .ok_or("a --hive that resolves to no hive or to several")?
        .clone();
    Ok(hive_at(&workspace_root(env)?, entry))
}

/// `registry.current_hive(cfg)`: the hive owning the working directory, `None` when no
/// hive does.
fn current_hive(host: &HostConfig, ctx: &Context) -> Result<Option<Hive>, Refusal> {
    let root = workspace_root(&ctx.env)?;
    if let Some((provider, org, repo)) = workspace_identity(&ctx.cwd, &root)? {
        let entry = entry_for(host, &provider, &org, &repo);
        return Ok(Some(hive_at(&root, entry)));
    }
    let worktrees = worktree_root(&ctx.env)?;
    worktree_hive(host, &root, &ctx.cwd, worktrees)
}

/// The one worktree root this port resolves for `config.root_containing(cwd)`: an
/// explicit `$BH_WORKTREES` on Linux. Elsewhere, or without it, the payload weighs temp
/// directories, memory-backed file systems and a macOS legacy root: delegate.
fn worktree_root(env: &Env) -> Result<&str, Refusal> {
    let worktrees = env
        .text("BH_WORKTREES")
        .map_err(|()| "a BH_WORKTREES that is not UTF-8")?
        .ok_or("cwd outside the workspace and no BH_WORKTREES")?;
    if !cfg!(target_os = "linux") || worktrees.starts_with('~') {
        return Err("a worktree root the port does not resolve");
    }
    Ok(worktrees)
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
fn workspace_identity(cwd: &Path, root: &str) -> Result<Option<(String, String, String)>, Refusal> {
    let out = Command::new("git")
        .args(["rev-parse", "--show-toplevel"])
        .current_dir(cwd)
        .stdin(Stdio::null())
        .output()
        .map_err(|_| "git cannot be started")?;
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
/// and outside every hive the payload refuses: delegate.
pub(super) fn bead_hive(host: &HostConfig, ctx: &Context, hive: &str) -> Result<Hive, Refusal> {
    if !hive.is_empty() {
        return named_hive(host, &ctx.env, hive);
    }
    current_hive(host, ctx)?.ok_or("cwd belongs to no hive (the payload refuses)")
}

/// `registry.hive_dir_for(cfg, hive)`: where a bead-less read runs.
pub(super) fn read_target(host: &HostConfig, ctx: &Context, hive: &str) -> Result<Target, Refusal> {
    if !hive.is_empty() {
        return named_hive(host, &ctx.env, hive).map(Target::Hive);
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
    pub(super) code: u8,
}

impl Captured {
    /// `work_reads.emit_forward`: bd's output verbatim, and its exit status.
    pub(super) fn forwarded(self) -> Finished {
        Finished {
            stdout: self.stdout.into_bytes(),
            stderr: self.stderr.into_bytes(),
            code: self.code,
            ..Finished::default()
        }
    }
}

/// Whether a path probe shows the path is absent.
fn absent(err: &io::Error) -> bool {
    matches!(
        err.kind(),
        io::ErrorKind::NotFound | io::ErrorKind::NotADirectory
    )
}

/// `Err` when `dir` is a checkout with a forward marker, or when that cannot be told.
pub(super) fn not_forwarded(dir: &Path) -> Result<(), Refusal> {
    let out = Command::new("git")
        .arg("-C")
        .arg(dir)
        .args(["rev-parse", "--git-common-dir"])
        .stdin(Stdio::null())
        .output()
        .map_err(|_| "git cannot be started")?;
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

/// Runs `bd -C <dir> <args>` as `bd.run(..., capture=True)` does: stdin inherited, and
/// the 120 s bound covering bd's exit and both pipes' ends ([`capture::capture`]).
pub(super) fn bd(ctx: &Context, dir: &Path, args: &[String]) -> Result<Captured, Refusal> {
    not_forwarded(dir)?;
    let out = run_bd(dir, args)?;
    let code = out.status.code().ok_or("bd ended by a signal")?;
    let code = u8::try_from(code).map_err(|_| "a bd exit status outside 0..=255")?;
    Ok(Captured {
        stdout: text(ctx, out.stdout)?,
        stderr: text(ctx, out.stderr)?,
        code,
    })
}

/// `bd -C <dir> <args>` run and captured, nothing more: stdin inherited, and the 120 s
/// bound covering bd's exit and both pipes' ends ([`capture::capture`]).
pub(super) fn run_bd(dir: &Path, args: &[String]) -> Result<std::process::Output, Refusal> {
    capture::capture(
        Command::new("bd")
            .arg("-C")
            .arg(dir)
            .args(args)
            .stdin(Stdio::inherit()),
        BD_TIMEOUT,
    )
}

/// `Ok` when `PATH` (as `env` holds it) names an executable file `bd`, which `bd` is
/// started from: without one, Python narrates the missing binary in its own words.
pub(super) fn bd_on_path(env: &Env) -> Result<(), Refusal> {
    let path = env
        .text("PATH")
        .map_err(|()| "a PATH that is not UTF-8")?
        .ok_or("no PATH (bd is looked for in a default one)")?;
    let found = path.split(':').any(|dir| {
        let dir = if dir.is_empty() { "." } else { dir };
        std::fs::metadata(Path::new(dir).join("bd"))
            .is_ok_and(|meta| meta.is_file() && executable(&meta))
    });
    if found {
        Ok(())
    } else {
        Err("no executable bd on PATH (the payload narrates the missing binary)")
    }
}

/// Whether a file's mode lets someone execute it.
#[cfg(unix)]
fn executable(meta: &std::fs::Metadata) -> bool {
    use std::os::unix::fs::PermissionsExt;
    meta.permissions().mode() & 0o111 != 0
}

/// Off Unix no mode says so: nothing counts as found, and the read delegates.
#[cfg(not(unix))]
fn executable(_: &std::fs::Metadata) -> bool {
    false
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
    serde_json::from_str(body)
        .map(Some)
        .map_err(|_| "bd output that serde does not parse")
}

/// The bytes Python's text-mode capture would decode to the same text, as that text.
fn text(ctx: &Context, bytes: Vec<u8>) -> Result<String, Refusal> {
    if bytes.contains(&b'\r') {
        return Err("a carriage return (universal newlines rewrite it)");
    }
    if !bytes.is_ascii() && !ctx.env.utf8_locale() {
        return Err("non-ASCII output under a non-UTF-8 locale");
    }
    String::from_utf8(bytes).map_err(|_| "output that is not UTF-8")
}

#[cfg(test)]
mod tests {
    #![allow(clippy::unwrap_used, clippy::expect_used, clippy::panic)]

    use std::fs;

    use super::*;

    fn ctx(pairs: &[(&str, &str)], cwd: &Path) -> Context {
        Context::new(Env::of(pairs), cwd.to_path_buf())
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
                    Handled::Delegate(reason) if reason.starts_with("no GIT_WORKSPACE")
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
    fn the_workspace_root_comes_from_git_workspace_only() {
        let root = scratch("ws");
        let given = root.to_str().unwrap();
        assert_eq!(
            workspace_root(&Env::of(&[("GIT_WORKSPACE", given)])).unwrap(),
            given
        );
        for value in ["", " /x", "~/w", "/no/such/workspace/anywhere"] {
            assert!(
                workspace_root(&Env::of(&[("GIT_WORKSPACE", value)])).is_err(),
                "{value:?}"
            );
        }
        assert!(workspace_root(&Env::of(&[])).is_err());
        fs::remove_dir_all(&root).unwrap();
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
        let env = Env::of(&[("GIT_WORKSPACE", root.to_str().unwrap())]);
        let hive = named_hive(&host, &env, "fx").unwrap();
        assert_eq!(hive.dir, root.join("github/o/r"));
        assert_eq!(field(&hive.entry, "prefix"), "fx");
        assert!(named_hive(&host, &env, "zz").is_err());
        // An unregistered checkout gets the payload's minimal entry.
        assert_eq!(
            entry_for(&host, "gitlab", "a", "b"),
            json!({"provider": "gitlab", "org": "a", "repo": "b", "prefix": "b"})
        );
        fs::remove_dir_all(&root).unwrap();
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
        // Too shallow, outside the root, or a root that does not exist: no hive.
        assert!(worktree_hive(&host, ws, &wts.join("github/o"), wts_text)
            .unwrap()
            .is_none());
        assert!(worktree_hive(&host, ws, &root, wts_text).unwrap().is_none());
        let missing = root.join("none");
        assert!(worktree_hive(&host, ws, &leaf, missing.to_str().unwrap())
            .unwrap()
            .is_none());
        // Without $BH_WORKTREES, or one that needs `~`, the payload decides.
        assert!(worktree_root(&Env::of(&[])).is_err());
        assert!(worktree_root(&Env::of(&[("BH_WORKTREES", "~/w")])).is_err());
        if cfg!(target_os = "linux") {
            assert_eq!(
                worktree_root(&Env::of(&[("BH_WORKTREES", "/w")])).unwrap(),
                "/w"
            );
        }
        fs::remove_dir_all(&root).unwrap();
    }

    #[test]
    fn only_text_python_decodes_identically_is_handed_back() {
        let c = ctx(&[("LANG", "C.UTF-8")], Path::new("/"));
        assert_eq!(text(&c, b"a\n".to_vec()).unwrap(), "a\n");
        assert_eq!(text(&c, "é".as_bytes().to_vec()).unwrap(), "é");
        assert!(text(&c, b"a\r\n".to_vec()).is_err());
        assert!(text(&c, vec![0xff]).is_err());
        let latin = ctx(&[("LANG", "en_US.ISO-8859-1")], Path::new("/"));
        assert!(text(&latin, "é".as_bytes().to_vec()).is_err());
        assert!(text(&latin, b"a".to_vec()).is_ok());
    }

    #[cfg(unix)]
    #[test]
    fn bd_must_be_an_executable_file_on_path() {
        use std::os::unix::fs::PermissionsExt;
        let root = scratch("path");
        let (plain, dir) = (root.join("plain"), root.join("dir"));
        fs::create_dir_all(&plain).unwrap();
        fs::create_dir_all(dir.join("bd")).unwrap();
        fs::write(plain.join("bd"), "#!/bin/sh\n").unwrap();
        let path = |dirs: &[&Path]| {
            dirs.iter()
                .map(|d| d.to_str().unwrap())
                .collect::<Vec<_>>()
                .join(":")
        };
        let on = |value: &str| bd_on_path(&Env::of(&[("PATH", value)]));
        // Not executable, or a directory: not found.
        assert!(on(&path(&[&plain, &dir])).is_err());
        assert!(bd_on_path(&Env::of(&[])).is_err());
        fs::set_permissions(plain.join("bd"), fs::Permissions::from_mode(0o755)).unwrap();
        assert!(on(&path(&[&dir, &plain])).is_ok());
        assert!(on(&path(&[&root])).is_err());
        fs::remove_dir_all(&root).unwrap();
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
