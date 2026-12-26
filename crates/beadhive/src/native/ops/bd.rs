//! `bd`: the `bh bd` passthrough, native for an explicit allow-list of bd READ verbs
//! (`show`, `comments`, `list`, `search`) in the current directory (bh-wr0cn5).
//!
//! The catalog models `bd` as one opaque action (`opaque-argv`), so nothing in it says
//! which bd verbs read. This module says it: [`read_verb`] accepts only those four verbs,
//! each with the flags bd 1.3.4 declares for it, and only in shapes the Python guards
//! classify as a plain read. Everything else delegates before anything is printed or
//! started: a mutating verb (`update`, `close`, `comments add`, ...), any verb off the
//! list, a flag bd does not declare, a flag before the verb, a blank token, the
//! interactive `--watch`. bd's own errors for an allow-listed verb (a missing bead, a bad
//! status, no id) are bd's text on bd's stderr, so they pass through unchanged.
//!
//! What it mirrors, in the order the payload meets it (`cli_root._root`,
//! `bd_passthrough_cli.bd_passthrough`, `bd.passthrough`, `bd._run_one`, `bd.run`,
//! `engine.BdEngine.invoke`, `run.run`):
//!
//! - **Startup** (`cli_root._root`): the native config loader ([`config::load`]) answers
//!   only when the payload's startup would be silent. When it refuses, the
//!   current-directory form reads a verified schema-2 entry ([`entry::read`], an HQ host;
//!   bh-29ib4p) without the strict subset, looks only at what Python reads on the way to
//!   bd (the switch, `log.level`, the locale; `docs/NATIVE.md`, the passthrough audit),
//!   and writes the entry's startup lines itself before bd starts. Nothing delegates once
//!   a byte of them is out. Every other refusal delegates.
//! - **The setup gate** (`_enforce_setup_gate`; `bd` is not gate-exempt): passed when
//!   `BH_SKIP_SETUP_CHECK` is truthy (`_env_flag`: `1`/`true`/`yes`/`on` after `strip`
//!   and `lower`) or the setup cache (`<home>/setup-state.json`) is a JSON object whose
//!   `setup` is `true`. Anything else delegates: the payload's refusal is its own text.
//! - **The passthrough switch** (`config.bd_pass_enabled`, `config._pass_enabled`): on
//!   when `BH_DEBUG` is a true token; else `BH_BD_PASS_ENABLED`, when set, decides (a
//!   true token on, any other value off); else the host document's
//!   `passthrough.bd_enabled`; else off. Both variables are read as `_env_flag` reads
//!   them, and a value Python would lower-case differently delegates (bh-8snmro).
//!   Disabled delegates: the refusal names the switch in the payload's wording, which
//!   only a literal could reproduce here.
//! - **Hive routing** (`route.targets`): without a root routing option, the current
//!   directory, below. `bh --hive <hive> bd ...` and `bh -a bd ...` (the recogniser reads
//!   one routing option in front of `bd`, [`crate::native::argv::routing`]) are the
//!   routed passthrough, [`route`]: a frame per hive, bd in each checkout, a summary, and
//!   the payload's metadata-cache invalidation. (`bh bd list --all` is bd's own `list
//!   --all`, not routing; `-r` is bd's `--reverse`, never a hive.)
//! - **The guards** (`route.reject_inline_flags`, `guard.guard_bd`,
//!   `guard.bd_write_refusal`, `bd.wisp_cleanup_refusal`,
//!   `engine._replica_ident_refusal`): for an allow-listed read each one returns without
//!   a word. That holds because the verb is the first token (no routing flag, no
//!   `github`/`mol` verb), no `--strategy` token can pass the flag table (no break-glass
//!   form), and `comments` must name an id, never `add` (`is_bd_write` and the
//!   replica-identity net both treat an `add` as a write).
//! - **The forward write path** (`engine._forwarded`, run for the passthrough with the
//!   process directory): a forward marker (`<git common dir>/bh/forward.json`) can
//!   re-point bd at the hive's primary. [`forward_marker_absent`] asks git for the common
//!   directory as `private_paths._metadata` does and delegates when anything is at the
//!   marker's path.
//! - **The child's environment** (`run.child_env`): the payload's own environment, with
//!   `GIT_WORKSPACE` filled only when blank. A blank one would make the payload resolve
//!   the workspace root from config, so it delegates; otherwise bd inherits this
//!   environment unchanged. Startup can also overlay a seat worktree's telemetry file
//!   (`.bh/observability/otel.env`, or the legacy `.bh/otel.env`) into the environment bd
//!   inherits (`observaloop_env.load_worktree_env`): such a file in the working directory
//!   or any directory above it delegates.
//! - **bd's global flags**: the target-switching and writing ones (`-C`/`--directory`,
//!   `--db`, `--database`, `--global`, `--cpu-profile`, `--mem-profile`,
//!   `--dolt-auto-commit`) are accepted after the verb like the rest. The payload passes
//!   them to bd unchanged, and none of its guards inspects them for these read verbs, so
//!   bd sees the same argument vector on both sides and its effect is bd's own.
//! - **Inherited descriptors** (`subprocess.run`'s `close_fds=True`): bd inherits no
//!   descriptor above 2 from the payload. Safe Rust cannot change the flags of a
//!   descriptor it does not own (`BorrowedFd::borrow_raw` is `unsafe`, which this crate
//!   forbids), so [`no_inherited_descriptors`] only reads them: every open descriptor
//!   above 2 must already be close-on-exec, which `/proc/self/fdinfo/<fd>` shows as
//!   `O_CLOEXEC` in its `flags`. One that is not (a held `flock`, say), or a list that
//!   cannot be read, delegates, and the payload closes it. Linux only: elsewhere there is
//!   no such list, so the passthrough delegates (ADR Decision 2: nothing here forecloses
//!   another platform's equivalent).
//! - **The run** (`bd.run`'s default `timeout=120.0`, `engine.STATE_TIMEOUT`): bd starts
//!   by bare name in the working directory with this process's stdin, stdout and stderr,
//!   as `subprocess.run` without capture starts it. bd's exit status becomes this
//!   process's (`route.fan_out` raises `typer.Exit(rc)`; a signal death `-N` exits `(-N)
//!   & 0xff`, as `sys.exit(-N)` does). A bd still running after [`BD_TIMEOUT`] is killed
//!   with SIGKILL and reaped (`Popen.kill`, then `wait`), and the exit status is
//!   [`TIMED_OUT`] with nothing printed: the engine puts its timeout message on the
//!   result's `stderr`, which the uncaptured passthrough never prints.
//! - **Interrupts**: SIGINT, SIGTERM, SIGHUP and SIGQUIT are caught from before bd starts
//!   (one this process ignored on entry stays ignored, as it does for the payload and so
//!   for bd), and none of them leaves bd running. SIGINT is the payload's
//!   `KeyboardInterrupt`: bd gets [`SIGINT_GRACE`] to end by itself (`Popen`'s
//!   `_sigint_wait_secs`, not shortened near the 120 s bound as there), is then killed
//!   with SIGKILL and reaped (`subprocess.run`'s `process.kill()`), and the exit status
//!   is 130, as typer exits, printing nothing. SIGTERM, SIGHUP and SIGQUIT kill the
//!   payload with their default action and leave bd running, reparented; here bd is
//!   killed with SIGKILL and reaped first, and then this process dies of the same signal
//!   with its default action, so the wait status matches the payload's.
//!
//! - **The Beads API route** (bh-avrqlz, [`super::beads_api`]): in a hive's registry
//!   directory, a `--json` read the API reproduces byte for byte (`show <id>`, `comments
//!   <id>`, `list -n N`, `list --all [-n N]`, `search <q>`) is answered over the hive's
//!   service when its `work.beads.route` selects the API, without starting bd. With no
//!   capable service (under any route, `api` included), with the `cli` route, and after
//!   the service's `404 not_found` for a `show` / `comments` id, bd starts as above. Only
//!   the current-directory mode takes this route: a routed read (`bh --hive` / `bh -a`,
//!   [`route`]) starts bd in each hive's checkout. Everything else starts bd exactly as
//!   before.
//!
//! Nothing here reads the corpus or carries recorded output: the only fixed texts are
//! bd's verb and flag names, the config, marker and `/proc` paths, and git's argument
//! vector.

use std::io::{self, Read};
use std::os::fd::AsFd;
use std::path::{Path, PathBuf};
use std::time::Duration;

use serde_json::Value;

use super::{beads_api, roots, work_read};
use crate::native::argv::{Invocation, Routing};
use crate::native::config::{self, entry, HostConfig};
use crate::native::{Context, Env, Finished, Handled};
use crate::process::Outcome;

/// The bound on one passthrough bd: `bd.run`'s default `timeout=120.0`
/// (`engine.STATE_TIMEOUT`); a read verb is never a long transfer, so no longer bound
/// applies (`engine.is_long_transfer`).
const BD_TIMEOUT: Duration = Duration::from_mins(2);

/// The exit status when bd outlived [`BD_TIMEOUT`]: the engine's timeout result code.
const TIMED_OUT: u8 = 124;

/// The exit status when waiting for bd failed (the payload's unhandled-error exit).
const WAIT_FAILED: u8 = 1;

/// SIGINT's number, which XSI fixes at 2 on every Unix.
const SIGINT: i32 = 2;

/// How long a SIGINT leaves bd to end by itself before it is killed: `Popen`'s
/// `_sigint_wait_secs` (bpo-25942), on the assumption that bd got the terminal's ^C too.
const SIGINT_GRACE: Duration = Duration::from_millis(250);

/// The exit status after a SIGINT: typer turns the `KeyboardInterrupt` into `Exit(130)`.
const INTERRUPTED: u8 = 130;

/// The exit status when bd is not there to start (`run.MISSING_BINARY_EXIT`).
const MISSING_BD: u8 = 127;

/// The `log.level` names under which Python prints no debug record on this path.
const QUIET_LEVELS: [&str; 6] = ["info", "warn", "warning", "error", "critical", "exception"];

/// The setup cache under the home (`setup.setup_state_path`).
const SETUP_STATE: &str = "setup-state.json";

/// The forward marker under the git common directory (`hive_forward.marker_path`).
const FORWARD_MARKER: [&str; 2] = ["bh", "forward.json"];

/// The per-worktree telemetry overlays startup may load into the environment
/// (`observaloop_env._ENV_REL`, `_LEGACY_ENV_REL`).
const TELEMETRY_OVERLAYS: [&str; 2] = [".bh/observability/otel.env", ".bh/otel.env"];

/// bd's persistent flags (`bd --help`, "Global Flags", bd 1.3.4), valid after any verb.
const GLOBAL_FLAGS: &[&str] = &[
    "--actor",
    "--cpu-profile",
    "--database",
    "--db",
    "-C",
    "--directory",
    "--dolt-auto-commit",
    "--global",
    "--ignore-schema-skew",
    "--json",
    "--mem-profile",
    "--no-color",
    "-q",
    "--quiet",
    "--readonly",
    "--sandbox",
    "-v",
    "--verbose",
];

/// `bd show`'s own flags (bd 1.3.4), without `-w`/`--watch`: an interactive refresh loop
/// stays the payload's.
const SHOW_FLAGS: &[&str] = &[
    "--as-of",
    "--brief-deps",
    "--children",
    "--current",
    "--id",
    "--include-comments",
    "--include-dependents",
    "--local-time",
    "--long",
    "--refs",
    "--short",
    "--thread",
];

/// `bd comments`'s own flags (bd 1.3.4).
const COMMENTS_FLAGS: &[&str] = &["--local-time"];

/// `bd list`'s own flags (bd 1.3.4), without `-w`/`--watch`.
const LIST_FLAGS: &[&str] = &[
    "--all",
    "-a",
    "--assignee",
    "--brief",
    "--closed-after",
    "--closed-before",
    "--created-after",
    "--created-before",
    "--defer-after",
    "--defer-before",
    "--deferred",
    "--deps",
    "--desc-contains",
    "--due-after",
    "--due-before",
    "--empty-description",
    "--exclude-label",
    "--exclude-type",
    "--external-contains",
    "--external-ref",
    "--flat",
    "--format",
    "--has-metadata-key",
    "--id",
    "--include-ephemeral",
    "--include-gates",
    "--include-infra",
    "--include-templates",
    "-l",
    "--label",
    "--label-any",
    "--label-pattern",
    "--label-regex",
    "-n",
    "--limit",
    "--long",
    "--max-rows",
    "--metadata-field",
    "--mol-type",
    "--no-assignee",
    "--no-labels",
    "--no-pager",
    "--no-parent",
    "--no-pinned",
    "--notes-contains",
    "--offset",
    "--overdue",
    "--parent",
    "--pinned",
    "--pretty",
    "-p",
    "--priority",
    "--priority-max",
    "--priority-min",
    "--ready",
    "-r",
    "--reverse",
    "--skip-labels",
    "--sort",
    "--spec",
    "-s",
    "--status",
    "--title",
    "--title-contains",
    "--tree",
    "-t",
    "--type",
    "--updated-after",
    "--updated-before",
    "--wisp-type",
];

/// `bd search`'s own flags (bd 1.3.4).
const SEARCH_FLAGS: &[&str] = &[
    "-a",
    "--assignee",
    "--closed-after",
    "--closed-before",
    "--created-after",
    "--created-before",
    "--desc-contains",
    "--empty-description",
    "--external-contains",
    "--has-metadata-key",
    "-l",
    "--label",
    "--label-any",
    "-n",
    "--limit",
    "--long",
    "--metadata-field",
    "--no-assignee",
    "--no-labels",
    "--notes-contains",
    "--priority-max",
    "--priority-min",
    "--query",
    "-r",
    "--reverse",
    "--sort",
    "-s",
    "--status",
    "-t",
    "--type",
    "--updated-after",
    "--updated-before",
];

/// The allow-listed read verbs and their own flags.
const READ_VERBS: [(&str, &[&str]); 4] = [
    ("comments", COMMENTS_FLAGS),
    ("list", LIST_FLAGS),
    ("search", SEARCH_FLAGS),
    ("show", SHOW_FLAGS),
];

mod route;

/// Runs `bh bd <read verb> ...` natively, or delegates.
pub(crate) fn handle(invocation: &Invocation, ctx: &Context) -> Handled {
    if invocation.routing != Routing::Cwd {
        return route::handle(&invocation.routing, &invocation.extras, ctx);
    }
    let args = &invocation.extras;
    match prepare(invocation, ctx) {
        Ok(Prepared::Host(host)) => match over_api(args, ctx, &host) {
            Ok(Some(done)) => Handled::Done(done),
            Ok(None) => run(args, ctx, &[]),
            Err(reason) => Handled::Delegate(reason),
        },
        // A verified entry: Python runs `bd` here too, never the Beads API.
        Ok(Prepared::Entry(banner)) => run(args, ctx, &banner),
        Err(reason) => Handled::Delegate(reason),
    }
}

/// Where a current-directory read's settings came from.
#[derive(Debug)]
enum Prepared {
    /// The host layer alone ([`config::load`]): Python's startup prints nothing.
    Host(HostConfig),
    /// A verified entry: the bytes Python's startup prints on stderr before bd runs.
    Entry(Vec<u8>),
}

/// The read's answer over the Beads API ([`super::beads_api`]), when the working
/// directory IS a hive's registry directory, that hive routes to the API and the read has
/// a shape the API answers byte for byte; `None` keeps the `bd` route. Every `Err` is
/// decided before anything is sent.
fn over_api(
    args: &[String],
    ctx: &Context,
    host: &HostConfig,
) -> Result<Option<Finished>, &'static str> {
    // Only a `--json` read can be served: the table reads never ask git for the hive.
    if !args.iter().any(|a| a == "--json") {
        return Ok(None);
    }
    let Ok(Some(hive)) = work_read::current_hive(host, ctx) else {
        return Ok(None);
    };
    if !beads_api::hive_at(&ctx.cwd, &hive) {
        return Ok(None);
    }
    let Some(read) = beads_api::servable(args, beads_api::prefix(&hive.entry)) else {
        return Ok(None);
    };
    let outcome = beads_api::fetch(&ctx.env, host, &hive, &read)?;
    // Written as bd writes to the inherited streams: each written out whole (echoed).
    Ok(beads_api::printed(outcome).map(|answer| Finished {
        stdout: answer.stdout.into_bytes(),
        stderr: answer.stderr.into_bytes(),
        code: answer.code,
        ..Finished::default()
    }))
}

/// Every check that decides native-or-delegate, none of which starts bd or prints: the
/// verb allow-list, the settings (the host layer, else a verified entry), the forward
/// marker and the descriptors bd would inherit; for an entry also that bd can start.
fn prepare(invocation: &Invocation, ctx: &Context) -> Result<Prepared, &'static str> {
    let args = &invocation.extras;
    linux_only()?;
    read_verb(args)?;
    let prepared = match config::load(&ctx.env) {
        Ok(host) => {
            host_gates(&ctx.env, &ctx.cwd, &host)?;
            Prepared::Host(host)
        }
        Err(strict) => Prepared::Entry(entry_gates(invocation, ctx, strict)?),
    };
    if let Prepared::Host(host) = &prepared {
        note_workspace(ctx, &host.paths.home, &host.doc)?;
    }
    forward_marker_absent(&ctx.cwd)?;
    no_inherited_descriptors()?;
    if matches!(prepared, Prepared::Entry(_)) {
        bd_is_a_program(&ctx.env, &ctx.cwd)?;
    }
    Ok(prepared)
}

/// What a routed `bh bd` read checks first: the platform, the verb allow-list, the host
/// layer and its gates. A routed read never takes an entry (bh-29ib4p).
fn prelude(args: &[String], ctx: &Context) -> Result<HostConfig, &'static str> {
    linux_only()?;
    read_verb(args)?;
    let host = config::load(&ctx.env)?;
    host_gates(&ctx.env, &ctx.cwd, &host)?;
    Ok(host)
}

pub(super) fn linux_only() -> Result<(), &'static str> {
    if cfg!(target_os = "linux") {
        Ok(())
    } else {
        Err("the inherited descriptors can only be listed on Linux")
    }
}

/// The setup gate, the passthrough switch and the telemetry overlay startup would load
/// from the working directory, on a host layer.
fn host_gates(env: &Env, cwd: &Path, host: &HostConfig) -> Result<(), &'static str> {
    setup_gate_passes(env, host)?;
    if !passthrough_enabled(env, &host.doc)? {
        return Err(DISABLED);
    }
    no_telemetry_overlay(cwd)
}

const DISABLED: &str = "the bd passthrough is disabled (the payload's refusal is its own text)";

/// The settings of an HQ host, from a verified schema-2 entry ([`entry::read`]): the
/// startup lines to print. The merged config is NOT held to the strict subset: only what
/// Python reads on the way to bd is looked at (`docs/NATIVE.md`, the passthrough audit).
/// `strict` (why the host layer was refused) stands when there is no entry directory.
fn entry_gates(
    invocation: &Invocation,
    ctx: &Context,
    strict: &'static str,
) -> Result<Vec<u8>, &'static str> {
    let hit = match entry::read(
        &ctx.env,
        &ctx.cwd,
        invocation.verb(),
        &invocation.argv,
        &ctx.entry,
    ) {
        Ok(hit) => hit,
        Err(entry::NO_ENTRY) => return Err(strict),
        Err(miss) => return Err(miss),
    };
    if !passthrough_enabled(&ctx.env, &hit.doc)? {
        return Err(DISABLED);
    }
    no_debug_records(&hit.doc)?;
    locale_left_alone(&ctx.env)?;
    note_workspace(ctx, &hit.paths.home, &hit.doc)?;
    Ok(hit.stderr)
}

/// `log.level` lets no debug record through (`log._resolve_level`): a record carries its
/// own time, so only Python can print it.
fn no_debug_records(doc: &Value) -> Result<(), &'static str> {
    const LOUD: &str = "a log section under which Python may print debug records";
    let Some(log) = doc.get("log") else {
        return Ok(());
    };
    match log.as_object().ok_or(LOUD)?.get("level") {
        None => Ok(()),
        Some(Value::String(level))
            if QUIET_LEVELS
                .iter()
                .any(|quiet| level.trim_matches(py_space).eq_ignore_ascii_case(quiet)) =>
        {
            Ok(())
        }
        Some(_) => Err(LOUD),
    }
}

/// `CPython` leaves the locale variables bd inherits as they are. Under the C or POSIX
/// locale without `LC_ALL` it sets `LC_CTYPE` (PEP 538), which this cannot repeat.
pub(super) fn locale_left_alone(env: &Env) -> Result<(), &'static str> {
    let set = |name: &str| env.get(name).filter(|value| !value.is_empty());
    if set("LC_ALL").is_some() {
        return Ok(());
    }
    match set("LC_CTYPE").or_else(|| set("LANG")) {
        Some(value) if value != "C" && value != "POSIX" => Ok(()),
        _ => Err("a C or POSIX locale (the payload adds LC_CTYPE to bd's environment)"),
    }
}

/// `bd` on `PATH` is something the system can start: once the banner is out nothing may
/// delegate, so a missing or broken bd is left to the payload beforehand.
fn bd_is_a_program(env: &Env, cwd: &Path) -> Result<(), &'static str> {
    const NONE: &str = "no bd on PATH (the payload reports that itself)";
    let path = env.get("PATH").ok_or(NONE)?;
    for dir in std::env::split_paths(path) {
        let candidate = cwd.join(dir).join("bd");
        if !candidate.is_file()
            || rustix::fs::access(&candidate, rustix::fs::Access::EXEC_OK).is_err()
        {
            continue;
        }
        let mut head = [0u8; 4];
        let read = std::fs::File::open(&candidate).and_then(|mut file| file.read(&mut head));
        return match read {
            Ok(count) if head.starts_with(b"#!") && count >= 2 => Ok(()),
            Ok(4) if head == *b"\x7fELF" => Ok(()),
            _ => Err("a bd that may not be a program (the payload reports that itself)"),
        };
    }
    Err(NONE)
}

/// The allow-listed verb `args` (the words after `bh bd`) reads with, when it is a read
/// the payload's guards let through silently; otherwise why not.
fn read_verb(args: &[String]) -> Result<&'static str, &'static str> {
    let Some((verb, rest)) = args.split_first() else {
        return Err("no bd verb");
    };
    let Some(&(name, own)) = READ_VERBS.iter().find(|(name, _)| name == verb) else {
        return Err("a bd verb off the read allow-list (a write, or not yet native)");
    };
    if args.iter().any(|a| a.trim().is_empty()) {
        return Err("a blank token (bd's flag parser skips it)");
    }
    for token in rest.iter().filter(|t| t.starts_with('-')) {
        let spelling = if token.starts_with("--") {
            token.split_once('=').map_or(token.as_str(), |(n, _)| n)
        } else {
            token.as_str()
        };
        if !(own.contains(&spelling) || GLOBAL_FLAGS.contains(&spelling)) {
            return Err("a flag bd does not declare for this verb");
        }
    }
    if name == "comments" {
        // `bd comments <id>` reads; `bd comments add <id> ...` writes. The payload classes
        // the first word after the verb, and its replica-identity net any `add` at all.
        match rest.first() {
            Some(first) if !first.starts_with('-') => {}
            _ => return Err("`comments` without an id first"),
        }
        if rest.iter().any(|a| a == "add") {
            return Err("`comments add` writes");
        }
    }
    Ok(name)
}

/// Python's `str.strip()` whitespace: Unicode whitespace plus the four ASCII separators
/// (`\x1c`..`\x1f`) that `str.isspace` counts and Rust's does not.
fn py_space(c: char) -> bool {
    c.is_whitespace() || ('\u{1c}'..='\u{1f}').contains(&c)
}

/// `config._env_flag(name)`: `Some(truthy)` for a set value, `None` when unset or empty.
fn env_flag(env: &Env, name: &str) -> Result<Option<bool>, &'static str> {
    let value = env
        .text(name)
        .map_err(|()| "a flag variable that is not UTF-8")?;
    let Some(value) = value else { return Ok(None) };
    if !value.is_ascii() {
        return Err("a flag variable Python would lower-case differently");
    }
    let word = value.trim_matches(py_space).to_ascii_lowercase();
    Ok(Some(matches!(word.as_str(), "1" | "true" | "yes" | "on")))
}

/// `cli_root._enforce_setup_gate` for `bd`: the bypass, or a complete setup cache.
fn setup_gate_passes(env: &Env, host: &HostConfig) -> Result<(), &'static str> {
    if env_flag(env, "BH_SKIP_SETUP_CHECK")? == Some(true) {
        return Ok(());
    }
    let cache = host.paths.home.join(SETUP_STATE);
    let bytes = std::fs::read(cache).map_err(|_| "no readable setup cache")?;
    if !bytes.is_ascii() && !env.utf8_locale() {
        return Err("a non-ASCII setup cache under a non-UTF-8 locale");
    }
    setup_complete(&bytes)
        .then_some(())
        .ok_or("setup is not complete")
}

/// `setup.is_setup_complete` over the cache's bytes: a JSON object with `"setup": true`.
fn setup_complete(bytes: &[u8]) -> bool {
    serde_json::from_slice::<Value>(bytes)
        .ok()
        .and_then(|doc| doc.as_object().and_then(|map| map.get("setup")).cloned())
        == Some(Value::Bool(true))
}

/// `config.bd_pass_enabled`: a true `BH_DEBUG` forces it on, then a set
/// `BH_BD_PASS_ENABLED` decides, then `passthrough.bd_enabled`, default off. A value
/// there that is not a boolean delegates.
fn passthrough_enabled(env: &Env, doc: &Value) -> Result<bool, &'static str> {
    const SHAPE: &str = "a passthrough setting that is not a boolean";
    if env_flag(env, "BH_DEBUG")? == Some(true) {
        return Ok(true);
    }
    if let Some(on) = env_flag(env, "BH_BD_PASS_ENABLED")? {
        return Ok(on);
    }
    let Some(section) = doc.get("passthrough") else {
        return Ok(false);
    };
    match section.as_object().ok_or(SHAPE)?.get("bd_enabled") {
        None | Some(Value::Null) => Ok(false),
        Some(Value::Bool(on)) => Ok(*on),
        Some(_) => Err(SHAPE),
    }
}

/// `run.child_env` leaves a non-blank `GIT_WORKSPACE` alone and fills a blank one with
/// the workspace root: derived here as the payload derives it ([`roots::workspace_root`])
/// and noted on `ctx`, for bd's environment.
fn note_workspace(ctx: &Context, home: &Path, doc: &Value) -> Result<(), &'static str> {
    if roots::workspace_unset(&ctx.env)? {
        let _ = ctx
            .workspace
            .set(roots::workspace_root(&ctx.env, home, doc)?);
    }
    Ok(())
}

/// Whether a failed probe shows the path absent (`NotFound`, or a file in a parent's
/// place).
fn absent(error: &io::Error) -> bool {
    matches!(
        error.kind(),
        io::ErrorKind::NotFound | io::ErrorKind::NotADirectory
    )
}

/// Delegates when anything is at `path`, or the probe cannot tell.
fn nothing_at(path: &Path, present: &'static str) -> Result<(), &'static str> {
    match path.symlink_metadata() {
        Err(error) if absent(&error) => Ok(()),
        Ok(_) => Err(present),
        Err(_) => Err("a path the probe cannot read"),
    }
}

/// No telemetry overlay that startup could load into bd's environment: none in `cwd` or
/// any directory above it (the seat worktree it would come from is one of them).
pub(super) fn no_telemetry_overlay(cwd: &Path) -> Result<(), &'static str> {
    for dir in cwd.ancestors() {
        for overlay in TELEMETRY_OVERLAYS {
            nothing_at(&dir.join(overlay), "a worktree telemetry overlay")?;
        }
    }
    Ok(())
}

/// `engine._forwarded` for the process directory: no forward marker under the git common
/// directory. Git is asked exactly what `private_paths._metadata` asks; when it does not
/// answer with a non-bare checkout, the payload finds no marker either.
fn forward_marker_absent(cwd: &Path) -> Result<(), &'static str> {
    let probe = std::process::Command::new("git")
        .arg("-C")
        .arg(cwd)
        .args([
            "rev-parse",
            "--git-common-dir",
            "--is-bare-repository",
            "--show-toplevel",
        ])
        .stdin(std::process::Stdio::null())
        .stderr(std::process::Stdio::null())
        .output()
        .map_err(|_| "git could not be started to look for a forward marker")?;
    let Some(common) = common_dir(probe.status.success(), &probe.stdout, cwd)? else {
        return Ok(());
    };
    let marker = FORWARD_MARKER
        .iter()
        .fold(common, |path, part| path.join(part));
    nothing_at(
        &marker,
        "a forward marker (bd may be re-pointed at the primary)",
    )
}

/// The git common directory from `git rev-parse --git-common-dir --is-bare-repository
/// --show-toplevel`, read as `private_paths._metadata` reads it; `None` where it finds no
/// checkout (so no marker).
fn common_dir(ok: bool, stdout: &[u8], cwd: &Path) -> Result<Option<PathBuf>, &'static str> {
    if !ok {
        return Ok(None);
    }
    let text = std::str::from_utf8(stdout).map_err(|_| "git output that is not UTF-8")?;
    // `str.splitlines` also splits at these; `str.strip` also strips the separators.
    let splits_differently = |c: char| {
        matches!(
            c,
            '\r' | '\u{b}' | '\u{c}' | '\u{1c}'..='\u{1f}' | '\u{85}' | '\u{2028}' | '\u{2029}'
        )
    };
    if text.chars().any(splits_differently) {
        return Err("git output Python would split differently");
    }
    let lines: Vec<&str> = text.lines().map(str::trim).collect();
    let [common, bare, top] = lines.as_slice() else {
        return Ok(None);
    };
    if *bare != "false" || common.is_empty() || top.is_empty() || !Path::new(top).is_absolute() {
        return Ok(None);
    }
    Ok(Some(cwd.join(common)))
}

/// `subprocess.run`'s `close_fds=True` without `unsafe`: every open descriptor above 2
/// must already be close-on-exec, or bd would inherit it. The listing's own descriptor is
/// among them (and close-on-exec); one closed between the listing and its probe is gone.
#[cfg(target_os = "linux")]
pub(super) fn no_inherited_descriptors() -> Result<(), &'static str> {
    const UNREADABLE: &str = "the open descriptors cannot be listed";
    let listing = std::fs::read_dir("/proc/self/fd").map_err(|_| UNREADABLE)?;
    for entry in listing {
        let name = entry.map_err(|_| UNREADABLE)?.file_name();
        let fd: u32 = name
            .to_str()
            .and_then(|n| n.parse().ok())
            .ok_or(UNREADABLE)?;
        if fd <= 2 {
            continue;
        }
        let info = match std::fs::read_to_string(format!("/proc/self/fdinfo/{fd}")) {
            Ok(info) => info,
            Err(error) if absent(&error) => continue,
            Err(_) => return Err(UNREADABLE),
        };
        if !closes_on_exec(&info).ok_or(UNREADABLE)? {
            return Err("a descriptor bd would inherit (the payload closes it; this cannot)");
        }
    }
    Ok(())
}

/// Never reached off Linux: [`prepare`] delegates first.
#[cfg(not(target_os = "linux"))]
pub(super) fn no_inherited_descriptors() -> Result<(), &'static str> {
    Err("the inherited descriptors can only be listed on Linux")
}

/// Whether a `/proc/self/fdinfo/<fd>` text says close-on-exec: its octal `flags` carry
/// `O_CLOEXEC` exactly when the descriptor has `FD_CLOEXEC` (the open file's own flags
/// never keep it). `None` when there is no readable `flags` line.
#[cfg(target_os = "linux")]
fn closes_on_exec(fdinfo: &str) -> Option<bool> {
    let octal = fdinfo
        .lines()
        .find_map(|line| line.strip_prefix("flags:"))?
        .trim();
    let flags = u32::from_str_radix(octal, 8).ok()?;
    Some(flags & rustix::fs::OFlags::CLOEXEC.bits() != 0)
}

/// What one bounded wait for bd saw.
#[derive(Debug)]
enum Waited {
    /// bd ended (and is reaped) with this outcome.
    Ended(Outcome),
    /// bd is still running at the limit.
    Running,
    /// This process caught the signal with this number.
    Signal(i32),
}

/// A started bd as the bounded wait sees it, so the timeout and interrupt paths are
/// tested without a clock or a signal.
trait Started {
    /// Waits at most `limit` for bd to end or a signal to arrive.
    fn wait_within(&mut self, limit: Duration) -> io::Result<Waited>;
    /// Kills bd (SIGKILL, as `Popen.kill`) and waits until it is reaped.
    fn kill_and_reap(&mut self);
}

/// How this process ends once bd is reaped.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum Exit {
    /// Exit with this status.
    Code(u8),
    /// Die of this signal with its default action.
    Die(i32),
}

/// `subprocess.run(timeout=limit)` plus the passthrough's exit: bd's own status,
/// [`TIMED_OUT`] after killing a bd that outlived `limit`, or the interrupt's answer.
fn bounded(child: &mut dyn Started, limit: Duration) -> Exit {
    match child.wait_within(limit) {
        Ok(Waited::Ended(outcome)) => Exit::Code(exit_status(outcome)),
        Ok(Waited::Running) => {
            child.kill_and_reap();
            Exit::Code(TIMED_OUT)
        }
        Ok(Waited::Signal(signal)) => interrupted(child, signal),
        Err(_) => Exit::Code(WAIT_FAILED),
    }
}

/// The answer to a caught `signal`, with bd reaped first: SIGINT is the payload's
/// `KeyboardInterrupt` (a grace, the kill, exit 130); any other kills bd at once and then
/// this process dies of it, as the payload does.
fn interrupted(child: &mut dyn Started, signal: i32) -> Exit {
    if signal != SIGINT {
        child.kill_and_reap();
        return Exit::Die(signal);
    }
    if !matches!(child.wait_within(SIGINT_GRACE), Ok(Waited::Ended(_))) {
        child.kill_and_reap();
    }
    Exit::Code(INTERRUPTED)
}

/// The exit status `typer.Exit(returncode)` gives: the code, or `(-signal) & 0xff`.
fn exit_status(outcome: Outcome) -> u8 {
    let returncode = match outcome {
        Outcome::Exited(code) => code,
        Outcome::Signaled(signal) => signal.wrapping_neg(),
    };
    u8::try_from(returncode & 0xff).unwrap_or(WAIT_FAILED)
}

/// How much of the startup lines went out.
#[derive(Debug, PartialEq, Eq)]
enum Banner {
    Written,
    /// Not one byte: the payload may still be handed the invocation.
    Nothing,
    /// Some of it: the answer is final.
    Cut,
}

/// Writes `lines` to `out`, one `write(2)` at a time, noting whether any byte went.
fn write_banner(out: &mut dyn io::Write, lines: &[u8]) -> Banner {
    let mut left = lines;
    while !left.is_empty() {
        match out.write(left) {
            Ok(0) => break,
            Ok(count) => left = left.get(count..).unwrap_or_default(),
            Err(error) if error.kind() == io::ErrorKind::Interrupted => {}
            Err(_) => break,
        }
    }
    match left.len() {
        0 => Banner::Written,
        n if n == lines.len() => Banner::Nothing,
        _ => Banner::Cut,
    }
}

/// An answer that is only an exit status (bd wrote its own output).
fn ended(code: u8) -> Handled {
    Handled::Done(Finished {
        code,
        ..Finished::default()
    })
}

/// Prints `banner` (empty on a host without HQ), starts bd and answers with its exit
/// status. Once a byte of the banner is out, or bd has started, the answer is final:
/// nothing past that point may delegate, or a line or bd would be repeated.
fn run(args: &[String], ctx: &Context, banner: &[u8]) -> Handled {
    // Before the signals are caught: a write that blocks can still be interrupted.
    if !banner.is_empty() {
        let stderr = io::stderr();
        match write_banner(&mut crate::native::Descriptor(stderr.as_fd()), banner) {
            Banner::Written => {}
            Banner::Nothing => return Handled::Delegate("a banner that cannot be written"),
            // Python's verb never starts: its failed print ends it.
            Banner::Cut => return ended(WAIT_FAILED),
        }
    }
    let committed = !banner.is_empty();
    let mut session = match spawned::Session::start() {
        Ok(session) => session,
        Err(reason) if !committed => return Handled::Delegate(reason),
        Err(reason) => return not_started_after_banner(reason),
    };
    if let Some(signal) = session.pending() {
        // Caught before bd started: none is started.
        return ended(exit_code(if signal == SIGINT {
            Exit::Code(INTERRUPTED)
        } else {
            Exit::Die(signal)
        }));
    }
    let exit = match session.spawn(args, &ctx.cwd, ctx.workspace.get()) {
        Ok(mut bd) => {
            let exit = bounded(&mut bd, BD_TIMEOUT);
            bd.finish();
            exit
        }
        Err(not_started) => {
            session.release();
            let reason = match not_started {
                spawned::NotStarted::NotFound => {
                    if committed {
                        return ended(MISSING_BD);
                    }
                    "bd could not be started (the payload reports that itself)"
                }
                spawned::NotStarted::Other(reason) => reason,
            };
            if committed {
                return not_started_after_banner(reason);
            }
            return Handled::Delegate(reason);
        }
    };
    ended(exit_code(exit))
}

/// bd did not start and the banner is out: the failure is said here and the exit is the
/// payload's unhandled-error one (its timestamped event is left out).
fn not_started_after_banner(reason: &str) -> Handled {
    let _ = io::Write::write_all(&mut io::stderr(), format!("✗ {reason}\n").as_bytes());
    ended(WAIT_FAILED)
}

/// The exit status for `exit`, dying of its signal first when it names one.
fn exit_code(exit: Exit) -> u8 {
    match exit {
        Exit::Code(code) => code,
        Exit::Die(signal) => {
            spawned::die_of(signal);
            // Only if dying failed: the shell's `128 + signal`.
            u8::try_from(signal.saturating_add(128) & 0xff).unwrap_or(WAIT_FAILED)
        }
    }
}

#[cfg(target_os = "linux")]
pub(crate) mod spawned {
    use std::path::Path;
    use std::process::{Child, Command};
    use std::sync::mpsc::{self, Receiver, RecvTimeoutError, Sender};
    use std::thread::{self, JoinHandle};
    use std::time::{Duration, Instant};
    use std::{fs, io};

    use rustix::io::Errno;
    use rustix::process::{waitid, Pid, WaitId, WaitIdOptions};
    use signal_hook::consts::{SIGHUP, SIGINT, SIGQUIT, SIGTERM};
    use signal_hook::iterator::{Handle, Signals};

    use super::{Started, Waited};

    /// The signals that end the passthrough, each only after bd is reaped.
    const CAUGHT: [i32; 4] = [SIGINT, SIGTERM, SIGHUP, SIGQUIT];

    /// What the helper threads report.
    enum Event {
        /// The bd with this pid has ended; it is still waitable (not reaped).
        Exited(u32),
        /// This process caught the signal with this number.
        Signal(i32),
    }

    /// The interrupts, caught for the life of the passthrough: one bd in the current
    /// directory, or one per routed hive (a signal between two of them is held until the
    /// fan-out asks, [`Session::pending`]).
    pub(super) struct Session {
        catcher: Handle,
        catching: Option<JoinHandle<()>>,
        send: Sender<Event>,
        events: Receiver<Event>,
        /// Signals drained while clearing a finished bd's events.
        held: Vec<i32>,
    }

    /// Why a bd did not start; bd does not exist in either case.
    #[derive(Debug, PartialEq, Eq)]
    pub(super) enum NotStarted {
        /// No `bd` on `PATH`, or no such working directory: the payload's
        /// `FileNotFoundError`, which its `run.run` turns into exit 127.
        NotFound,
        /// Anything else.
        Other(&'static str),
    }

    /// A bd running in the foreground. Only [`Bd::child`] reaps it, so its pid cannot be
    /// reused before a kill: the waiting thread only watches (`WNOWAIT`).
    pub(super) struct Bd<'s> {
        session: &'s mut Session,
        child: Child,
        pid: u32,
        watcher: Option<JoinHandle<()>>,
    }

    impl Session {
        /// Catches the interrupts. Every failure here is before bd exists.
        pub(super) fn start() -> Result<Self, &'static str> {
            let caught = not_ignored()?;
            let mut signals =
                Signals::new(caught).map_err(|_| "the interrupt signals cannot be caught")?;
            let catcher = signals.handle();
            let (send, events) = mpsc::channel();
            let on_signal = send.clone();
            let catching = thread::Builder::new()
                .name("bh-bd-signals".into())
                .spawn(move || {
                    for signal in signals.forever() {
                        if on_signal.send(Event::Signal(signal)).is_err() {
                            return;
                        }
                    }
                })
                .map_err(|_| "no thread to catch the interrupt signals on")?;
            Ok(Self {
                catcher,
                catching: Some(catching),
                send,
                events,
                held: Vec::new(),
            })
        }

        /// Starts `bd <args>` in `cwd` with this process's stdio and environment, but
        /// for `BD_DOLT_AUTO_PUSH=false`: bd's own auto-push is an unfenced pusher, so
        /// every bd a port starts has it off, as `engine.no_auto_push_env` does.
        pub(super) fn spawn(
            &mut self,
            args: &[String],
            cwd: &Path,
            workspace: Option<&String>,
        ) -> Result<Bd<'_>, NotStarted> {
            let (give, take) = mpsc::channel::<Pid>();
            let on_exit = self.send.clone();
            let watcher = thread::Builder::new()
                .name("bh-bd-wait".into())
                .spawn(move || watch(&take, &on_exit))
                .map_err(|_| NotStarted::Other("no thread to wait for bd on"))?;
            let mut command = Command::new("bd");
            command
                .args(args)
                .current_dir(cwd)
                .env("BD_DOLT_AUTO_PUSH", "false");
            if let Some(root) = workspace {
                command.env("GIT_WORKSPACE", root);
            }
            let mut child = match command.spawn() {
                Ok(child) => child,
                Err(error) => {
                    // `give` goes with this frame, so the watcher ends without a pid.
                    drop(give);
                    let _ = watcher.join();
                    return Err(if error.kind() == io::ErrorKind::NotFound {
                        NotStarted::NotFound
                    } else {
                        NotStarted::Other(
                            "bd could not be started (the payload reports that itself)",
                        )
                    });
                }
            };
            let pid = child.id();
            let handed = i32::try_from(pid)
                .ok()
                .and_then(Pid::from_raw)
                .is_some_and(|raw| give.send(raw).is_ok());
            if !handed {
                // No watcher: wait here, unbounded, rather than run bd twice.
                let _ = child.wait();
                let _ = self.send.send(Event::Exited(pid));
            }
            Ok(Bd {
                session: self,
                child,
                pid,
                watcher: Some(watcher),
            })
        }

        /// The first signal caught while no bd was being waited for, if any.
        pub(super) fn pending(&mut self) -> Option<i32> {
            for event in self.events.try_iter() {
                if let Event::Signal(signal) = event {
                    self.held.push(signal);
                }
            }
            (!self.held.is_empty()).then(|| self.held.remove(0))
        }

        /// Undoes the catching after a failed start, so the payload answers as if nothing
        /// had been caught: a signal that already arrived gets its default action now.
        pub(super) fn release(mut self) {
            self.catcher.close();
            if let Some(catching) = self.catching.take() {
                let _ = catching.join();
            }
            if let Some(signal) = self.pending() {
                die_of(signal);
            }
        }
    }

    impl Bd<'_> {
        /// Lets the waiting thread end (bd is reaped by now, so it does at once) and
        /// keeps any signal its events held, so no report of this bd reaches the
        /// next one.
        pub(super) fn finish(mut self) {
            if let Some(watcher) = self.watcher.take() {
                let _ = watcher.join();
            }
            for event in self.session.events.try_iter() {
                if let Event::Signal(signal) = event {
                    self.session.held.push(signal);
                }
            }
        }
    }

    /// The waiting thread: reports once bd has ended, leaving it for [`Bd`] to reap.
    fn watch(take: &Receiver<Pid>, on_exit: &Sender<Event>) {
        let Ok(pid) = take.recv() else { return };
        let until_ended = WaitIdOptions::EXITED | WaitIdOptions::NOWAIT;
        while matches!(waitid(WaitId::Pid(pid), until_ended), Err(Errno::INTR)) {}
        let _ = on_exit.send(Event::Exited(pid.as_raw_nonzero().get().unsigned_abs()));
    }

    /// The caught signals this process does not ignore. One ignored on entry stays
    /// ignored, as the payload leaves it (and so for bd, which inherits the ignore).
    pub(crate) fn not_ignored() -> Result<Vec<i32>, &'static str> {
        let status = fs::read_to_string("/proc/self/status")
            .map_err(|_| "the ignored signals cannot be read")?;
        let ignored =
            super::ignored_signals(&status).ok_or("the ignored signals cannot be read")?;
        Ok(CAUGHT
            .into_iter()
            .filter(|&signal| !super::in_mask(ignored, signal))
            .collect())
    }

    /// Dies of `signal` with its default action. Returns only if that failed.
    pub(crate) fn die_of(signal: i32) {
        let _ = signal_hook::low_level::emulate_default_handler(signal);
    }

    impl Started for Bd<'_> {
        fn wait_within(&mut self, limit: Duration) -> io::Result<Waited> {
            let deadline = Instant::now().checked_add(limit);
            loop {
                let left = deadline.map_or(limit, |d| d.saturating_duration_since(Instant::now()));
                match self.session.events.recv_timeout(left) {
                    Ok(Event::Exited(pid)) if pid == self.pid => {
                        return self
                            .child
                            .wait()
                            .map(|status| Waited::Ended(super::outcome(status)));
                    }
                    // An earlier bd's report: it is reaped already.
                    Ok(Event::Exited(_)) => {}
                    Ok(Event::Signal(signal)) => return Ok(Waited::Signal(signal)),
                    Err(RecvTimeoutError::Timeout) => return Ok(Waited::Running),
                    Err(RecvTimeoutError::Disconnected) => {
                        return Err(io::ErrorKind::BrokenPipe.into())
                    }
                }
            }
        }

        fn kill_and_reap(&mut self) {
            // Unreaped until the `wait` below, so the pid is still bd's (or its zombie's).
            let _ = self.child.kill();
            let _ = self.child.wait();
        }
    }
}

#[cfg(not(target_os = "linux"))]
pub(crate) mod spawned {
    use std::path::Path;

    /// Never built: [`super::prepare`] delegates off Linux.
    pub(super) enum Session {}

    /// Never built.
    pub(super) enum Bd {}

    /// Why a bd did not start.
    #[derive(Debug, PartialEq, Eq)]
    pub(super) enum NotStarted {
        /// Never built.
        NotFound,
        /// Never built.
        Other(&'static str),
    }

    impl Session {
        pub(super) fn start() -> Result<Self, &'static str> {
            Err("the inherited descriptors can only be listed on Linux")
        }

        pub(super) fn spawn(
            &mut self,
            _args: &[String],
            _cwd: &Path,
            _workspace: Option<&String>,
        ) -> Result<Bd, NotStarted> {
            match *self {}
        }

        pub(super) fn pending(&mut self) -> Option<i32> {
            match *self {}
        }

        pub(super) fn release(self) {
            match self {}
        }
    }

    impl Bd {
        pub(super) fn finish(self) {
            match self {}
        }
    }

    pub(super) fn die_of(_signal: i32) {}

    impl super::Started for Bd {
        fn wait_within(&mut self, _limit: std::time::Duration) -> std::io::Result<super::Waited> {
            match *self {}
        }

        fn kill_and_reap(&mut self) {
            match *self {}
        }
    }
}

/// The `SigIgn` mask of a `/proc/self/status` text (bit `n - 1` for signal `n`).
#[cfg_attr(not(target_os = "linux"), allow(dead_code))]
fn ignored_signals(status: &str) -> Option<u64> {
    let hex = status
        .lines()
        .find_map(|line| line.strip_prefix("SigIgn:"))?
        .trim();
    u64::from_str_radix(hex, 16).ok()
}

/// Whether `signal` is in a `/proc` signal mask.
#[cfg_attr(not(target_os = "linux"), allow(dead_code))]
fn in_mask(mask: u64, signal: i32) -> bool {
    u32::try_from(signal - 1)
        .ok()
        .and_then(|bit| mask.checked_shr(bit))
        .is_some_and(|rest| rest & 1 == 1)
}

/// How bd ended, from its wait status.
#[cfg(target_os = "linux")]
fn outcome(status: std::process::ExitStatus) -> Outcome {
    use std::os::unix::process::ExitStatusExt;
    match (status.code(), status.signal()) {
        (Some(code), _) => Outcome::Exited(code),
        (None, Some(signal)) => Outcome::Signaled(signal),
        (None, None) => Outcome::Exited(i32::from(WAIT_FAILED)),
    }
}

#[cfg(test)]
mod tests {
    #![allow(clippy::unwrap_used, clippy::expect_used, clippy::panic)]

    use std::ffi::OsString;
    use std::fs;

    use serde_json::json;

    use super::*;
    use crate::native::argv;

    fn words(list: &[&str]) -> Vec<String> {
        list.iter().map(|w| (*w).to_string()).collect()
    }

    fn reads(list: &[&str]) -> bool {
        read_verb(&words(list)).is_ok()
    }

    #[test]
    fn the_four_read_verbs_with_declared_flags_are_allow_listed() {
        for list in [
            &["show", "fx-aaa"][..],
            &["show", "fx-aaa", "--json"],
            &["show"],
            &[
                "show",
                "a",
                "b",
                "--long",
                "--as-of",
                "main",
                "--actor=x",
                "-q",
            ],
            &["comments", "fx-aaa"],
            &["comments", "fx-aaa", "--json", "--local-time"],
            &["list"],
            &["list", "--all"],
            &["list", "--json"],
            &[
                "list",
                "--status",
                "closed",
                "-n",
                "5",
                "--limit=0",
                "-s",
                "open",
            ],
            &["list", "--status", "bogus"],
            &["search", "Fixture"],
            &["search", "Fixture", "--json", "--query=x", "-C", "/tmp"],
        ] {
            assert!(reads(list), "{list:?}");
        }
        assert_eq!(read_verb(&words(&["list", "--all"])), Ok("list"));
    }

    #[test]
    fn writes_and_verbs_off_the_list_delegate() {
        for list in [
            &[][..],
            &["update", "fx-aaa", "--status", "closed"],
            &["close", "fx-aaa"],
            &["create", "--title", "x"],
            &["delete", "fx-aaa"],
            &["dep", "add", "a", "b"],
            &["ready"],
            &["sql", "select 1"],
            &["github", "push"],
            &["mol", "squash", "x"],
            &["dolt", "push"],
            &["comments", "add", "fx-aaa", "hi"],
            &["comments", "fx-aaa", "add"],
            &["comments"],
            &["comments", "--local-time", "fx-aaa"],
            &["SHOW", "fx-aaa"],
        ] {
            assert!(!reads(list), "{list:?}");
        }
    }

    #[test]
    fn undeclared_flags_and_odd_shapes_delegate() {
        for list in [
            &["search", "Fixture", "--bogus"][..],
            &["show", "fx-aaa", "--watch"],
            &["list", "-w"],
            &["list", "--strategy", "x"],
            &["list", "--strategy=ours"],
            &["list", "-n5"],
            &["list", "-qv"],
            &["--json", "show", "fx-aaa"],
            &["-C", "/x", "show", "fx-aaa"],
            &["show", ""],
            &["show", " "],
            &["comments", "fx-aaa", "--status", "x"],
            &["search", "x", "--all"],
        ] {
            assert!(!reads(list), "{list:?}");
        }
    }

    #[test]
    fn the_flag_tables_hold_each_spelling_once_and_never_watch_strategy_or_help() {
        for (verb, own) in READ_VERBS {
            for flag in own.iter().chain(GLOBAL_FLAGS) {
                assert!(flag.starts_with('-'), "{verb}: {flag}");
                assert!(
                    !matches!(*flag, "-w" | "--watch" | "--strategy" | "-h" | "--help"),
                    "{verb}: {flag}"
                );
            }
            let mut seen: Vec<&&str> = own.iter().chain(GLOBAL_FLAGS).collect();
            let total = seen.len();
            seen.sort();
            seen.dedup();
            assert_eq!(seen.len(), total, "{verb} repeats a flag");
        }
    }

    fn env(pairs: &[(&str, &str)]) -> Env {
        Env::of(pairs)
    }

    #[test]
    fn env_flags_read_as_the_payload_reads_them() {
        let flag = |v: &str| env_flag(&env(&[("F", v)]), "F");
        for truthy in ["1", "true", "YES", " on ", "\u{1c}On\t"] {
            assert_eq!(flag(truthy), Ok(Some(true)), "{truthy:?}");
        }
        for falsy in ["0", "no", "2", "t"] {
            assert_eq!(flag(falsy), Ok(Some(false)), "{falsy:?}");
        }
        assert_eq!(flag(""), Ok(None));
        assert_eq!(env_flag(&env(&[]), "F"), Ok(None));
        assert!(flag("tru\u{e9}").is_err());
    }

    fn host(home: &Path, doc: Value) -> HostConfig {
        let home = home.to_str().unwrap();
        HostConfig {
            paths: config::Paths::resolve(&env(&[("BH_HOME", home)])).unwrap(),
            doc,
            from_entry: false,
        }
    }

    fn scratch(name: &str) -> PathBuf {
        let root = std::env::temp_dir().join(format!("bh-native-bd-{name}-{}", std::process::id()));
        let _ = fs::remove_dir_all(&root);
        fs::create_dir_all(&root).unwrap();
        root
    }

    #[test]
    fn the_setup_gate_passes_on_the_bypass_or_a_complete_cache_only() {
        let root = scratch("gate");
        let h = host(&root, json!({}));
        let bypass = env(&[("BH_SKIP_SETUP_CHECK", "1")]);
        assert_eq!(setup_gate_passes(&bypass, &h), Ok(()));
        let plain = env(&[]);
        assert!(setup_gate_passes(&plain, &h).is_err(), "no cache");
        assert!(setup_gate_passes(&env(&[("BH_SKIP_SETUP_CHECK", "0")]), &h).is_err());
        fs::write(root.join(SETUP_STATE), br#"{"setup": true, "tools": {}}"#).unwrap();
        assert_eq!(setup_gate_passes(&plain, &h), Ok(()));
        fs::remove_dir_all(&root).unwrap();
    }

    #[test]
    fn only_a_json_object_with_setup_true_is_complete() {
        assert!(setup_complete(br#"{"setup": true}"#));
        assert!(setup_complete(br#"{"setup": false, "setup": true}"#));
        for text in [
            &br#"{"setup": 1}"#[..],
            br#"{"setup": "true"}"#,
            br#"{"setup": true, "setup": false}"#,
            br#"[{"setup": true}]"#,
            b"{",
            b"",
        ] {
            assert!(!setup_complete(text), "{:?}", String::from_utf8_lossy(text));
        }
    }

    #[test]
    fn the_passthrough_switch_is_off_unless_set_true() {
        let on = |doc: Value| passthrough_enabled(&env(&[]), &doc).unwrap();
        assert!(on(json!({"passthrough": {"bd_enabled": true}})));
        assert!(!on(json!({"passthrough": {"bd_enabled": false}})));
        assert!(!on(json!({"passthrough": {"git_enabled": true}})));
        assert!(!on(json!({})));
    }

    /// `config._pass_enabled`'s precedence, one row per environment (bh-8snmro): a true
    /// `BH_DEBUG` above all, then a set `BH_BD_PASS_ENABLED`, then the document.
    #[test]
    fn the_environment_overrides_the_switch_as_the_payload_does() {
        type Row = (&'static [(&'static str, &'static str)], bool, bool);
        let on_doc = json!({"passthrough": {"bd_enabled": true}});
        let off_doc = json!({"passthrough": {"bd_enabled": false}});
        let switch = |pairs: &[(&str, &str)], doc: &Value| passthrough_enabled(&env(pairs), doc);
        let rows: [Row; 13] = [
            // (environment, answer over an off document, answer over an on document)
            (&[], false, true),
            (&[("BH_DEBUG", "1")], true, true),
            (&[("BH_DEBUG", " Yes ")], true, true),
            (&[("BH_DEBUG", "0")], false, true),
            (&[("BH_DEBUG", "")], false, true),
            (&[("BH_BD_PASS_ENABLED", "1")], true, true),
            (&[("BH_BD_PASS_ENABLED", "on")], true, true),
            (&[("BH_BD_PASS_ENABLED", "0")], false, false),
            (&[("BH_BD_PASS_ENABLED", "maybe")], false, false),
            (&[("BH_BD_PASS_ENABLED", "")], false, true),
            (
                &[("BH_DEBUG", "1"), ("BH_BD_PASS_ENABLED", "0")],
                true,
                true,
            ),
            (
                &[("BH_DEBUG", "0"), ("BH_BD_PASS_ENABLED", "1")],
                true,
                true,
            ),
            (&[("BH_DEV", "dev/x")], false, true),
        ];
        for (pairs, off, on) in rows {
            assert_eq!(switch(pairs, &off_doc), Ok(off), "{pairs:?} over off");
            assert_eq!(switch(pairs, &on_doc), Ok(on), "{pairs:?} over on");
        }
        // A value Python would lower-case differently is Python's to read.
        for name in ["BH_DEBUG", "BH_BD_PASS_ENABLED"] {
            assert!(switch(&[(name, "\u{130}")], &on_doc).is_err(), "{name}");
        }
    }

    #[test]
    fn a_telemetry_overlay_in_or_above_the_directory_delegates() {
        let root = scratch("overlay");
        let deep = root.join("wt/sub/dir");
        fs::create_dir_all(&deep).unwrap();
        assert_eq!(no_telemetry_overlay(&deep), Ok(()));
        for overlay in TELEMETRY_OVERLAYS {
            let file = root.join("wt").join(overlay);
            fs::create_dir_all(file.parent().unwrap()).unwrap();
            fs::write(&file, "PLANTED=dummy\n").unwrap();
            assert!(no_telemetry_overlay(&deep).is_err(), "{overlay}");
            fs::remove_file(&file).unwrap();
        }
        assert_eq!(no_telemetry_overlay(&deep), Ok(()));
        fs::remove_dir_all(&root).unwrap();
    }

    #[test]
    fn the_common_dir_is_read_as_private_paths_reads_it() {
        let cwd = Path::new("/w/hive");
        let read = |ok, out: &str| common_dir(ok, out.as_bytes(), cwd);
        assert_eq!(
            read(true, ".git\nfalse\n/w/hive\n"),
            Ok(Some(PathBuf::from("/w/hive/.git")))
        );
        assert_eq!(
            read(true, "/w/main/.git\nfalse\n/w/wt\n"),
            Ok(Some(PathBuf::from("/w/main/.git")))
        );
        // No checkout, a bare one, or output of another shape: the payload finds no marker.
        assert_eq!(read(false, ""), Ok(None));
        assert_eq!(read(true, ".\ntrue\n/w\n"), Ok(None));
        assert_eq!(read(true, ".git\nfalse\n"), Ok(None));
        assert_eq!(read(true, ".git\nfalse\nrelative\n"), Ok(None));
        // Output Python would split or strip differently delegates.
        assert!(read(true, ".git\r\nfalse\n/w\n").is_err());
        assert!(read(true, ".git\nfalse\n/w\u{2028}x\n").is_err());
        assert!(common_dir(true, b"\xff\nfalse\n/w\n", cwd).is_err());
    }

    /// A bd whose waits answer from `script` in order (then "still running"); records
    /// each limit it was asked to wait for and the kill.
    struct Fake {
        script: Vec<Waited>,
        killed: bool,
        asked: Vec<Duration>,
    }

    impl Started for Fake {
        fn wait_within(&mut self, limit: Duration) -> io::Result<Waited> {
            self.asked.push(limit);
            Ok(if self.script.is_empty() {
                Waited::Running
            } else {
                self.script.remove(0)
            })
        }

        fn kill_and_reap(&mut self) {
            self.killed = true;
        }
    }

    fn fake(script: Vec<Waited>) -> Fake {
        Fake {
            script,
            killed: false,
            asked: Vec::new(),
        }
    }

    #[test]
    fn a_bd_past_the_bound_is_killed_and_exits_124() {
        let mut never = fake(vec![]);
        assert_eq!(bounded(&mut never, BD_TIMEOUT), Exit::Code(124));
        assert!(never.killed);
        assert_eq!(never.asked, [Duration::from_mins(2)]);
    }

    #[test]
    fn bds_status_becomes_the_exit_status_as_sys_exit_makes_it() {
        for (ends, want) in [
            (Outcome::Exited(0), 0),
            (Outcome::Exited(1), 1),
            (Outcome::Exited(2), 2),
            (Outcome::Exited(255), 255),
            (Outcome::Signaled(9), 247),
            (Outcome::Signaled(15), 241),
            (Outcome::Signaled(13), 243),
        ] {
            let mut child = fake(vec![Waited::Ended(ends)]);
            assert_eq!(
                bounded(&mut child, BD_TIMEOUT),
                Exit::Code(want),
                "{ends:?}"
            );
            assert!(!child.killed);
        }
    }

    #[test]
    fn a_failed_wait_exits_1() {
        struct Broken;
        impl Started for Broken {
            fn wait_within(&mut self, _: Duration) -> io::Result<Waited> {
                Err(io::ErrorKind::Other.into())
            }
            fn kill_and_reap(&mut self) {
                panic!("nothing to kill");
            }
        }
        assert_eq!(bounded(&mut Broken, BD_TIMEOUT), Exit::Code(1));
    }

    #[test]
    fn a_sigint_gives_bd_the_grace_then_kills_it_and_exits_130() {
        // bd did not get the ^C (a kill aimed at this process alone): killed after the grace.
        let mut deaf = fake(vec![Waited::Signal(SIGINT)]);
        assert_eq!(bounded(&mut deaf, BD_TIMEOUT), Exit::Code(130));
        assert!(deaf.killed);
        assert_eq!(deaf.asked, [BD_TIMEOUT, Duration::from_millis(250)]);
        // bd ended within the grace (the terminal's ^C reached it too): nothing to kill.
        let ends = Waited::Ended(Outcome::Signaled(2));
        let mut heard = fake(vec![Waited::Signal(SIGINT), ends]);
        assert_eq!(bounded(&mut heard, BD_TIMEOUT), Exit::Code(130));
        assert!(!heard.killed);
        // A second signal ends the grace.
        let mut twice = fake(vec![Waited::Signal(SIGINT), Waited::Signal(15)]);
        assert_eq!(bounded(&mut twice, BD_TIMEOUT), Exit::Code(130));
        assert!(twice.killed);
    }

    #[test]
    fn any_other_signal_kills_bd_at_once_and_is_died_of() {
        for signal in [1, 3, 15] {
            let mut child = fake(vec![Waited::Signal(signal)]);
            assert_eq!(bounded(&mut child, BD_TIMEOUT), Exit::Die(signal));
            assert!(child.killed, "{signal}");
            assert_eq!(child.asked, [BD_TIMEOUT], "{signal}: no grace");
        }
    }

    #[test]
    fn the_ignored_signal_mask_is_read_from_proc_status() {
        let status =
            "Name:\tbh\nSigBlk:\t0000000000000000\nSigIgn:\t0000000000001001\nSigCgt:\t0\n";
        let mask = ignored_signals(status).unwrap();
        assert!(in_mask(mask, 1), "SIGHUP");
        assert!(in_mask(mask, 13), "SIGPIPE");
        for signal in [2, 3, 15, 0, -1, 65] {
            assert!(!in_mask(mask, signal), "{signal}");
        }
        assert_eq!(ignored_signals("Name:\tbh\n"), None);
        assert_eq!(ignored_signals("SigIgn:\tzz\n"), None);
    }

    #[cfg(target_os = "linux")]
    #[test]
    fn close_on_exec_is_read_from_the_fdinfo_flags() {
        let info = |flags: &str| format!("pos:\t0\nflags:\t{flags}\nmnt_id:\t25\n");
        let cloexec = rustix::fs::OFlags::CLOEXEC.bits();
        assert_eq!(
            closes_on_exec(&info(&format!("0{:o}", cloexec | 0o100_002))),
            Some(true)
        );
        assert_eq!(closes_on_exec(&info("0100002")), Some(false));
        assert_eq!(closes_on_exec(&info("02")), Some(false));
        assert_eq!(closes_on_exec("pos:\t0\n"), None);
        assert_eq!(closes_on_exec(&info("9")), None);
    }

    fn ctx(pairs: &[(&str, &str)]) -> Context {
        Context::new(Env::of(pairs), PathBuf::from("/"))
    }

    fn invocation(list: &[&str]) -> Invocation {
        argv::recognise_with(&words(list), |_| true).unwrap()
    }

    #[test]
    fn bh_native_0_forces_python_for_a_read() {
        let args: Vec<OsString> = ["bd", "show", "fx-aaa"]
            .iter()
            .map(OsString::from)
            .collect();
        assert_eq!(
            crate::native::decide(&args, &ctx(&[("BH_NATIVE", "0")])),
            Handled::Delegate("BH_NATIVE forces the Python payload")
        );
    }

    #[test]
    fn the_handler_delegates_before_starting_anything() {
        // Off the list, or an undeclared flag: decided before the config is read. Off Linux
        // the platform is decided first, for every verb.
        let reason = |on_linux| {
            if cfg!(target_os = "linux") {
                on_linux
            } else {
                "the inherited descriptors can only be listed on Linux"
            }
        };
        assert_eq!(
            handle(&invocation(&["bd", "update", "fx-aaa"]), &ctx(&[])),
            Handled::Delegate(reason(
                "a bd verb off the read allow-list (a write, or not yet native)"
            ))
        );
        assert_eq!(
            handle(&invocation(&["bd", "search", "x", "--bogus"]), &ctx(&[])),
            Handled::Delegate(reason("a flag bd does not declare for this verb"))
        );
        // On the list, but the loader refuses (no HOME to find the config): nothing started.
        assert!(matches!(
            handle(&invocation(&["bd", "show", "fx-aaa"]), &ctx(&[])),
            Handled::Delegate(_)
        ));
        // Routed the same way: decided before the config is read.
        for routed in [
            &["--hive", "fx", "bd", "update", "x"][..],
            &["-a", "bd", "list", "--bogus"],
            &["--all", "bd"],
        ] {
            assert!(
                matches!(handle(&invocation(routed), &ctx(&[])), Handled::Delegate(_)),
                "{routed:?}"
            );
        }
    }
}
