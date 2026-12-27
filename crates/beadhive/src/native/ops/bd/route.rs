//! `bh --hive <hive> bd <read verb> ...` and `bh -a bd <read verb> ...`: the passthrough
//! routed to one registered hive or to all of them (bh-huzz9g), for the same read-verb
//! allow-list as the current-directory passthrough.
//!
//! What it mirrors, in the order the payload meets it (`cli_root._root`,
//! `bd_passthrough_cli.bd_passthrough`, `bd.passthrough`, `route.targets`,
//! `route.fan_out`, `bd._run_one`, `engine.BdEngine.invoke`, `route.invalidate_targets`,
//! `metadata.invalidate`):
//!
//! - **Everything the current-directory passthrough checks first** ([`super::prelude`]):
//!   the allow-list, startup, the setup gate, the passthrough switch, the telemetry
//!   overlay. The root options themselves are read by the recogniser
//!   ([`crate::native::argv::routing`]), which leaves every other shape to Python: two of
//!   them, an empty hive, routing on another verb (the root callback's refusal).
//! - **The targets** (`route.targets`): `--hive` resolves through the registry
//!   ([`config::resolve_hive`], `hive_match: flexible`, the only mode the config subset
//!   admits); no match or several delegate, and the payload prints its refusal. `-a` is
//!   every `managed_repos` entry in file order. A target is labelled with its prefix and
//!   lives at `<workspace root>/<provider>/<org>/<repo>` (`registry.hive_dir`); the root
//!   is `$GIT_WORKSPACE`, resolved, or the passthrough delegates (the payload would
//!   derive it from configuration).
//! - **Each target, before anything is printed**: a checkout that is missing
//!   (`Path.exists`) is skipped with a line on stderr, as the payload skips it; one that
//!   is not a directory, that the probe cannot read, or that has a forward marker
//!   (`engine._forwarded` for that checkout) delegates. The guards
//!   (`guard.bd_write_refusal`, `bd.wisp_cleanup_refusal`,
//!   `engine._replica_ident_refusal`) are silent for an allow-listed read in any
//!   checkout.
//! - **The fan-out** (`route.fan_out`; a routed run is always multiplexed, even for one
//!   hive): per target a `=== <prefix>  <checkout> ===` line on stdout, flushed before bd
//!   starts (`click.echo` flushes); bd runs by bare name with the checkout as its working
//!   directory (`pin_process_cwd`, no `-C`) and this process's stdio, under the same 120
//!   s bound and interrupt handling as the current-directory passthrough. bd's exit
//!   status 0 counts as ok and anything else as failed: a non-zero status, a signal
//!   death, a timeout (killed, 124), or no `bd` to start (`run.run`'s exit 127). Then a
//!   blank line and `<ok> ok / <failed> failed / <skipped> skipped`, and exit status 1
//!   when any target failed. A SIGINT stops the fan-out with exit status 130 (the
//!   payload's `KeyboardInterrupt`; nothing of its exit is written, as in the
//!   current-directory passthrough); SIGTERM, SIGHUP and SIGQUIT are died of, as they
//!   kill the payload.
//! - **The metadata cache** (`route.invalidate_targets`, in the payload's `finally`, so
//!   after the summary and after a SIGINT, never after a fatal signal): with two or more
//!   targets the payload replaces `<home>/cache/metadata.json` with an empty cache
//!   stamped with the workspace root (`metadata.invalidate_all`: `json.dumps(indent=2)`
//!   of `version`, `last_updated`, `workspace_root`, `repos`, written to a `mkstemp`
//!   scratch file and renamed over the cache), which [`write_empty_cache`] writes the
//!   same way. With one target it drops that hive's record from the cache, when there is
//!   one, by re-serialising every record it keeps; that rewrite is not reproduced, so a
//!   cache that holds the hive's record delegates before anything runs
//!   ([`holds_record`]). It then starts a background reload of the hive's record
//!   (`metadata._spawn_reload`) on a daemon thread that races the process's exit: the
//!   port takes the outcome where the exit wins and writes nothing, which leaves the
//!   cache as a later `doctor` or `survey` would find it after that outcome (it measures
//!   the missing record then). A read verb changes no hive, so there is nothing stale to
//!   drop.
//!
//! Nothing here reads the corpus or carries recorded output: the frames and the summary
//! are built from the targets and the counts.

use std::fmt::Write as _;
use std::fs::{self, OpenOptions};
use std::io::{self, Write};
use std::os::unix::fs::OpenOptionsExt;
use std::path::{Path, PathBuf};

use serde_json::Value;

use super::spawned::{NotStarted, Session};
use super::{
    absent, forward_marker_absent, interrupted, no_inherited_descriptors, prelude, Exit, Started,
    Waited, BD_TIMEOUT, INTERRUPTED, SIGINT, WAIT_FAILED,
};
use crate::native::argv::Routing;
use crate::native::config::{self, HostConfig, Refusal};
use crate::native::ops::roots;
use crate::native::{Context, Env, Finished, Handled};
use crate::process::Outcome;

/// The metadata cache under the home (`metadata._cache_path`: `config.cache_dir()`, which
/// is `<home>/cache` while `BH_CACHE` is unset, as the environment allow-list keeps it).
const CACHE_DIR: &str = "cache";
const CACHE_FILE: &str = "metadata.json";

/// `metadata.CACHE_VERSION`.
const CACHE_VERSION: i64 = 1;

/// The fields of a cached record without a default (`metadata.RepoMetadata`): a record
/// holding all of them is one `metadata.load` keeps, so the payload would rewrite the
/// cache to drop it.
const REQUIRED_RECORD_FIELDS: [&str; 10] = [
    "git_head",
    "git_mtime",
    "measured_at",
    "category",
    "has_origin",
    "stash_count",
    "disk_bytes",
    "commit_count",
    "age_days",
    "last_commit",
];

/// One routed target (`route.targets`).
#[derive(Debug, Clone, PartialEq, Eq)]
struct Target {
    /// The hive's prefix.
    label: String,
    /// Its checkout, `<root>/<provider>/<org>/<repo>`.
    dir: PathBuf,
    /// Whether the checkout exists (`Path.exists`); a missing one is skipped.
    present: bool,
}

/// What the payload's `finally` does to the metadata cache.
#[derive(Debug, PartialEq, Eq)]
enum Invalidation {
    /// Nothing the port writes (no target, a target outside the root, or one target whose
    /// record the cache does not hold).
    Nothing,
    /// Replace the cache with an empty one stamped with this workspace root.
    Empty { dir: PathBuf, root: String },
}

/// Runs a routed `bh bd <read verb> ...` natively, or delegates before anything is
/// printed.
pub(super) fn handle(routing: &Routing, args: &[String], ctx: &Context) -> Handled {
    let (targets, invalidation) = match prepare(routing, args, ctx) {
        Ok(prepared) => prepared,
        Err(reason) => return Handled::Delegate(reason),
    };
    let mut session = match Session::start() {
        Ok(session) => session,
        Err(reason) => return Handled::Delegate(reason),
    };
    let mut stdout = io::stdout();
    let mut stderr = io::stderr();
    let exit = fan_out(
        &targets,
        &mut stdout,
        &mut stderr,
        &mut |session: &mut Session, dir: &Path| run_one(session, args, dir),
        &mut session,
    );
    // A signal caught after the last bd: SIGINT is still the payload's
    // `KeyboardInterrupt` (its `finally` runs, exit 130); any other still kills it first.
    let exit = match (exit, session.pending()) {
        (Exit::Code(_), Some(SIGINT)) => Exit::Code(INTERRUPTED),
        (Exit::Code(_), Some(signal)) => Exit::Die(signal),
        (exit, _) => exit,
    };
    if let Exit::Code(_) = exit {
        invalidate(&invalidation);
    }
    Handled::Done(Finished {
        code: super::exit_code(exit),
        ..Finished::default()
    })
}

/// Every check that decides native-or-delegate, none of which starts bd or prints: the
/// prelude, the targets, each checkout, the encoding of what will be printed, the
/// metadata cache, and the descriptors bd would inherit.
fn prepare(
    routing: &Routing,
    args: &[String],
    ctx: &Context,
) -> Result<(Vec<Target>, Invalidation), Refusal> {
    let host = prelude(args, ctx)?;
    let entries: Vec<&Value> = match routing {
        Routing::Cwd => return Err("not a routed invocation"),
        Routing::Hive(hive) => vec![config::resolve_hive(host.hives(), hive)
            .ok_or("a --hive that resolves to no hive or to several (the payload refuses)")?],
        Routing::All => host.hives().iter().collect(),
    };
    // No target needs no root: the payload never asks for one then.
    let root = if entries.is_empty() {
        String::new()
    } else {
        if roots::workspace_unset(&ctx.env)? {
            return Err("a blank GIT_WORKSPACE (a routed read leaves it to the payload)");
        }
        roots::workspace_root(&ctx.env, &host.paths.home, &host.doc)?
    };
    let targets = entries
        .into_iter()
        .map(|entry| target(&root, entry))
        .collect::<Result<Vec<_>, _>>()?;
    printable(&targets, &ctx.env)?;
    let invalidation = invalidation(&targets, &root, &host, &ctx.env)?;
    no_inherited_descriptors()?;
    Ok((targets, invalidation))
}

/// The target for a registry `entry` under `root`, probed.
fn target(root: &str, entry: &Value) -> Result<Target, Refusal> {
    let field = |key: &str| entry.get(key).and_then(Value::as_str);
    let (Some(provider), Some(org), Some(repo), Some(prefix)) = (
        field("provider"),
        field("org"),
        field("repo"),
        field("prefix"),
    ) else {
        return Err("a registry entry without its triplet or prefix");
    };
    let dir = Path::new(root).join(provider).join(org).join(repo);
    let present = match fs::metadata(&dir) {
        Ok(meta) if meta.is_dir() => true,
        Ok(_) => return Err("a checkout that is not a directory (bd cannot start in it)"),
        Err(error) if absent(&error) => false,
        Err(_) => return Err("a checkout the probe cannot read"),
    };
    if present {
        forward_marker_absent(&dir)?;
    }
    Ok(Target {
        label: prefix.to_string(),
        dir,
        present,
    })
}

/// Text outside ASCII is written as the payload writes it only under a UTF-8 locale: the
/// checkout paths, and the skip line's warning sign.
fn printable(targets: &[Target], env: &Env) -> Result<(), Refusal> {
    if env.utf8_locale() {
        return Ok(());
    }
    let ascii = targets
        .iter()
        .all(|t| t.present && t.label.is_ascii() && t.dir.to_str().is_some_and(str::is_ascii));
    ascii
        .then_some(())
        .ok_or("text outside ASCII under a locale that is not UTF-8")
}

/// What the payload's `route.invalidate_targets` will do to the metadata cache, or why
/// the port cannot do the same.
fn invalidation(
    targets: &[Target],
    root: &str,
    host: &HostConfig,
    env: &Env,
) -> Result<Invalidation, Refusal> {
    let dir = host.paths.home.join(CACHE_DIR);
    match targets {
        [] => Ok(Invalidation::Nothing),
        [one] => {
            let Some(key) = cache_key(&one.dir, root)? else {
                return Ok(Invalidation::Nothing);
            };
            if holds_record(&dir.join(CACHE_FILE), root, &key, env)? {
                return Err("the metadata cache holds the hive's record (the payload rewrites it)");
            }
            Ok(Invalidation::Nothing)
        }
        _ => Ok(Invalidation::Empty {
            dir,
            root: root.to_string(),
        }),
    }
}

/// The cache key `route.invalidate_targets` computes for one checkout: its resolved path
/// relative to the resolved root, `None` when it resolves outside the root.
fn cache_key(dir: &Path, root: &str) -> Result<Option<String>, Refusal> {
    let resolved = resolve_lenient(dir)?;
    let Ok(rel) = resolved.strip_prefix(root) else {
        return Ok(None);
    };
    let parts = rel
        .components()
        .map(|c| c.as_os_str().to_str())
        .collect::<Option<Vec<&str>>>()
        .ok_or("a checkout path that is not UTF-8")?;
    Ok(Some(if parts.is_empty() {
        ".".to_string()
    } else {
        parts.join("/")
    }))
}

/// `Path.resolve()` (not strict): the deepest existing ancestor resolved, the missing
/// rest appended. A component the probe cannot read, or one that does not resolve (a
/// dangling link), delegates.
fn resolve_lenient(path: &Path) -> Result<PathBuf, Refusal> {
    let mut existing = path;
    let mut missing = Vec::new();
    loop {
        match existing.symlink_metadata() {
            Ok(_) => break,
            Err(error) if absent(&error) => {
                missing.push(
                    existing
                        .file_name()
                        .ok_or("a checkout path without a name")?,
                );
                existing = existing
                    .parent()
                    .ok_or("a checkout path without a parent")?;
            }
            Err(_) => return Err("a checkout path the probe cannot read"),
        }
    }
    let mut real =
        fs::canonicalize(existing).map_err(|_| "a checkout path that does not resolve")?;
    for part in missing.iter().rev() {
        real.push(part);
    }
    Ok(real)
}

/// Whether `metadata.invalidate(cfg, key)` would rewrite the cache at `path`: its
/// `metadata.load` keeps a record under `key`. Anything the port cannot read exactly as
/// `json.loads` does delegates.
fn holds_record(path: &Path, root: &str, key: &str, env: &Env) -> Result<bool, Refusal> {
    match fs::metadata(path) {
        Ok(_) => {}
        Err(error) if absent(&error) => return Ok(false),
        Err(_) => return Err("a metadata cache the probe cannot read"),
    }
    // `read_text` failing (a directory, say) reads as a cold cache: nothing to rewrite.
    let Ok(bytes) = fs::read(path) else {
        return Ok(false);
    };
    if !bytes.is_ascii() && !env.utf8_locale() {
        return Err("a non-ASCII metadata cache under a non-UTF-8 locale");
    }
    // Text `json.loads` reads differently, or refuses where serde does not, delegates.
    let doc: Value =
        serde_json::from_slice(&bytes).map_err(|_| "a metadata cache serde_json cannot read")?;
    let Some(doc) = doc.as_object() else {
        return Ok(false);
    };
    // `data.get("version") != CACHE_VERSION` in Python: 1, 1.0 and true are all equal to 1.
    let current = match doc.get("version") {
        Some(Value::Number(n)) => {
            n.as_i64() == Some(CACHE_VERSION) || n.as_f64() == Some(1.0) && n.is_f64()
        }
        Some(Value::Bool(b)) => *b,
        _ => false,
    };
    if !current || doc.get("workspace_root").and_then(Value::as_str) != Some(root) {
        return Ok(false);
    }
    // `(data.get("repos") or {}).items()`: a falsy value holds nothing; a truthy one that is
    // not a mapping raises, which `invalidate` swallows before any rewrite.
    let Some(Value::Object(repos)) = doc.get("repos") else {
        return Ok(false);
    };
    Ok(repos
        .get(key)
        .and_then(Value::as_object)
        .is_some_and(|record| {
            REQUIRED_RECORD_FIELDS
                .iter()
                .all(|field| record.contains_key(*field))
        }))
}

/// One step of the fan-out for a target that exists.
#[derive(Debug, PartialEq, Eq)]
enum Step {
    /// bd ended: whether it counts as ok.
    Done(bool),
    /// The fan-out ends here, with this exit.
    Stop(Exit),
}

/// Runs bd in `dir` under `session` and says what it came to.
fn run_one(session: &mut Session, args: &[String], dir: &Path) -> Step {
    match session.spawn(args, dir, None) {
        Ok(mut bd) => {
            let step = waited(&mut bd);
            bd.finish();
            step
        }
        // `run.run`'s exit 127 (`MISSING_BINARY_EXIT`): a failed target, nothing printed.
        Err(NotStarted::NotFound) => Step::Done(false),
        // The payload's `subprocess.run` raises here, out of the fan-out: exit 1 after its
        // `finally`, with Python's traceback, which only a literal could reproduce.
        Err(NotStarted::Other(_)) => Step::Stop(Exit::Code(WAIT_FAILED)),
    }
}

/// `subprocess.run(timeout=120)` for one routed bd: its status, a timeout (killed, a
/// failure), or the interrupt's answer, which ends the fan-out.
fn waited(child: &mut dyn Started) -> Step {
    match child.wait_within(BD_TIMEOUT) {
        Ok(Waited::Ended(outcome)) => Step::Done(outcome == Outcome::Exited(0)),
        Ok(Waited::Running) => {
            child.kill_and_reap();
            Step::Done(false)
        }
        Ok(Waited::Signal(signal)) => Step::Stop(interrupted(child, signal)),
        Err(_) => Step::Stop(Exit::Code(WAIT_FAILED)),
    }
}

/// How the fan-out ends on a signal caught between two bds.
fn on_signal(signal: i32) -> Exit {
    if signal == SIGINT {
        Exit::Code(INTERRUPTED)
    } else {
        Exit::Die(signal)
    }
}

/// Writes `text` and flushes, as `click.echo` does; a stream that cannot be written loses
/// the bytes, as it would there.
fn echo(stream: &mut dyn Write, text: &str) {
    let _ = stream.write_all(text.as_bytes());
    let _ = stream.flush();
}

/// `route.fan_out` over routed targets: a frame per target, a skip line for a missing
/// checkout, bd for the rest, then the summary. `run` runs one bd; `session` is asked for
/// a signal caught between two of them.
fn fan_out<S>(
    targets: &[Target],
    out: &mut dyn Write,
    err: &mut dyn Write,
    run: &mut dyn FnMut(&mut S, &Path) -> Step,
    session: &mut S,
) -> Exit
where
    S: Pending,
{
    let (mut ok, mut failed, mut skipped) = (0_usize, 0_usize, 0_usize);
    for target in targets {
        if let Some(signal) = session.pending() {
            return on_signal(signal);
        }
        let dir = target.dir.display();
        echo(out, &format!("=== {}  {dir} ===\n", target.label));
        if !target.present {
            echo(err, &format!("  \u{26a0} skip: no checkout at {dir}\n"));
            skipped += 1;
            continue;
        }
        match run(session, &target.dir) {
            Step::Done(true) => ok += 1,
            Step::Done(false) => failed += 1,
            Step::Stop(exit) => return exit,
        }
    }
    echo(
        out,
        &format!("\n{ok} ok / {failed} failed / {skipped} skipped\n"),
    );
    Exit::Code(u8::from(failed > 0))
}

/// A source of signals caught between two bds.
trait Pending {
    /// The first one, if any.
    fn pending(&mut self) -> Option<i32>;
}

impl Pending for Session {
    fn pending(&mut self) -> Option<i32> {
        Session::pending(self)
    }
}

/// Does what the payload's `finally` does to the metadata cache, best effort as there
/// (`metadata.invalidate` swallows every failure).
fn invalidate(invalidation: &Invalidation) {
    if let Invalidation::Empty { dir, root } = invalidation {
        write_empty_cache(dir, root);
    }
}

/// `metadata.invalidate_all`: an empty cache for `root`, written to a fresh scratch file
/// (mode 0600, as `mkstemp` makes it) in `dir` and renamed over `metadata.json`; the
/// scratch file is removed when anything fails.
fn write_empty_cache(dir: &Path, root: &str) {
    if fs::create_dir_all(dir).is_err() {
        return;
    }
    let text = empty_cache(root);
    for attempt in 0..100_u32 {
        let scratch = dir.join(format!(".{CACHE_FILE}.{}.tmp", scratch_name(attempt)));
        let file = OpenOptions::new()
            .write(true)
            .create_new(true)
            .mode(0o600)
            .open(&scratch);
        match file {
            Ok(mut file) => {
                let written = file.write_all(text.as_bytes()).and_then(|()| file.flush());
                drop(file);
                if written
                    .and_then(|()| fs::rename(&scratch, dir.join(CACHE_FILE)))
                    .is_err()
                {
                    let _ = fs::remove_file(&scratch);
                }
                return;
            }
            Err(error) if error.kind() == io::ErrorKind::AlreadyExists => {}
            Err(_) => return,
        }
    }
}

/// The text of `json.dumps(asdict(MetadataCache(version=1, last_updated=None,
/// workspace_root=root, repos={})), indent=2)`.
fn empty_cache(root: &str) -> String {
    format!(
        "{{\n  \"version\": {CACHE_VERSION},\n  \"last_updated\": null,\n  \
         \"workspace_root\": {},\n  \"repos\": {{}}\n}}",
        json_string(root)
    )
}

/// A JSON string as Python's `json.dumps` writes it (`ensure_ascii`): `"` and `\`
/// escaped, the five short control escapes, printable ASCII as is, everything else as
/// lower-case `\uXXXX` UTF-16 units.
fn json_string(text: &str) -> String {
    let mut out = String::with_capacity(text.len() + 2);
    out.push('"');
    for c in text.chars() {
        match c {
            '"' => out.push_str("\\\""),
            '\\' => out.push_str("\\\\"),
            '\n' => out.push_str("\\n"),
            '\r' => out.push_str("\\r"),
            '\t' => out.push_str("\\t"),
            '\u{8}' => out.push_str("\\b"),
            '\u{c}' => out.push_str("\\f"),
            ' '..='~' => out.push(c),
            _ => {
                let mut units = [0_u16; 2];
                for unit in c.encode_utf16(&mut units) {
                    let _ = write!(out, "\\u{unit:04x}");
                }
            }
        }
    }
    out.push('"');
    out
}

/// Eight characters of `mkstemp`'s alphabet, different per process, call and attempt.
fn scratch_name(attempt: u32) -> String {
    const ALPHABET: &[u8] = b"abcdefghijklmnopqrstuvwxyz0123456789_";
    let nanos = std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .map_or(0, |d| d.as_nanos());
    let mut seed = nanos
        ^ (u128::from(std::process::id()) << 64)
        ^ u128::from(attempt).wrapping_mul(0x9e37_79b9_7f4a_7c15);
    let base = ALPHABET.len() as u128;
    (0..8)
        .map(|_| {
            let index = usize::try_from(seed % base).unwrap_or_default();
            seed /= base;
            char::from(ALPHABET.get(index).copied().unwrap_or(b'_'))
        })
        .collect()
}

#[cfg(test)]
mod tests {
    #![allow(clippy::unwrap_used, clippy::expect_used, clippy::panic)]

    use std::time::Duration;

    use serde_json::json;

    use super::*;

    struct Signals(Vec<i32>);

    impl Pending for Signals {
        fn pending(&mut self) -> Option<i32> {
            (!self.0.is_empty()).then(|| self.0.remove(0))
        }
    }

    fn t(label: &str, dir: &str, present: bool) -> Target {
        Target {
            label: label.into(),
            dir: PathBuf::from(dir),
            present,
        }
    }

    /// Runs the fan-out with `steps` answering each bd in order; the dirs bd ran in, the
    /// two streams and the exit.
    fn fan(
        targets: &[Target],
        steps: Vec<Step>,
        signals: Vec<i32>,
    ) -> (Vec<PathBuf>, String, String, Exit) {
        let mut steps = steps.into_iter();
        let mut ran = Vec::new();
        let (mut out, mut err) = (Vec::new(), Vec::new());
        let exit = fan_out(
            targets,
            &mut out,
            &mut err,
            &mut |_: &mut Signals, dir: &Path| {
                ran.push(dir.to_path_buf());
                steps.next().unwrap()
            },
            &mut Signals(signals),
        );
        (
            ran,
            String::from_utf8(out).unwrap(),
            String::from_utf8(err).unwrap(),
            exit,
        )
    }

    #[test]
    fn one_hive_is_framed_and_summarised_like_a_fleet() {
        let (ran, out, err, exit) =
            fan(&[t("fx", "/w/g/o/r", true)], vec![Step::Done(true)], vec![]);
        assert_eq!(ran, [PathBuf::from("/w/g/o/r")]);
        assert_eq!(out, "=== fx  /w/g/o/r ===\n\n1 ok / 0 failed / 0 skipped\n");
        assert_eq!((err.as_str(), exit), ("", Exit::Code(0)));
    }

    #[test]
    fn a_missing_checkout_is_skipped_and_a_failure_fails_the_run_after_the_rest() {
        let targets = [
            t("a", "/w/g/o/a", true),
            t("b", "/w/g/o/b", false),
            t("c", "/w/g/o/c", true),
        ];
        let (ran, out, err, exit) =
            fan(&targets, vec![Step::Done(false), Step::Done(true)], vec![]);
        assert_eq!(ran, [PathBuf::from("/w/g/o/a"), PathBuf::from("/w/g/o/c")]);
        assert_eq!(
            out,
            "=== a  /w/g/o/a ===\n=== b  /w/g/o/b ===\n=== c  /w/g/o/c ===\n\n\
             1 ok / 1 failed / 1 skipped\n"
        );
        assert_eq!(err, "  \u{26a0} skip: no checkout at /w/g/o/b\n");
        assert_eq!(exit, Exit::Code(1));
    }

    #[test]
    fn no_target_prints_only_the_summary() {
        let (ran, out, err, exit) = fan(&[], vec![], vec![]);
        assert!(ran.is_empty());
        assert_eq!(out, "\n0 ok / 0 failed / 0 skipped\n");
        assert_eq!((err.as_str(), exit), ("", Exit::Code(0)));
    }

    #[test]
    fn an_interrupt_ends_the_fan_out_without_a_summary() {
        let targets = [t("a", "/a", true), t("b", "/b", true)];
        let (ran, out, _, exit) = fan(&targets, vec![Step::Stop(Exit::Code(130))], vec![]);
        assert_eq!((ran.len(), exit), (1, Exit::Code(130)));
        assert_eq!(out, "=== a  /a ===\n");
        // Caught between two bds: SIGINT exits 130, anything else is died of.
        let (ran, out, _, exit) = fan(&targets, vec![], vec![SIGINT]);
        assert_eq!((ran.len(), out.as_str(), exit), (0, "", Exit::Code(130)));
        let (ran, _, _, exit) = fan(&targets, vec![], vec![15]);
        assert_eq!((ran.len(), exit), (0, Exit::Die(15)));
    }

    /// A bd whose waits answer from `script` in order (then "still running").
    struct Fake {
        script: Vec<Waited>,
        killed: bool,
    }

    impl Started for Fake {
        fn wait_within(&mut self, _: Duration) -> io::Result<Waited> {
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

    #[test]
    fn a_routed_bd_counts_ok_only_on_exit_0() {
        let step = |script: Vec<Waited>| {
            let mut fake = Fake {
                script,
                killed: false,
            };
            (waited(&mut fake), fake.killed)
        };
        assert_eq!(
            step(vec![Waited::Ended(Outcome::Exited(0))]),
            (Step::Done(true), false)
        );
        assert_eq!(
            step(vec![Waited::Ended(Outcome::Exited(1))]),
            (Step::Done(false), false)
        );
        assert_eq!(
            step(vec![Waited::Ended(Outcome::Signaled(9))]),
            (Step::Done(false), false)
        );
        // Past the bound: killed, a failure, and the fan-out goes on.
        assert_eq!(step(vec![]), (Step::Done(false), true));
        // A SIGINT while waiting: the grace, the kill, and the fan-out stops with exit 130.
        assert_eq!(
            step(vec![Waited::Signal(SIGINT)]),
            (Step::Stop(Exit::Code(130)), true)
        );
        assert_eq!(
            step(vec![Waited::Signal(15)]),
            (Step::Stop(Exit::Die(15)), true)
        );
    }

    #[test]
    fn the_empty_cache_is_what_json_dumps_writes() {
        assert_eq!(
            empty_cache("/w/s"),
            "{\n  \"version\": 1,\n  \"last_updated\": null,\n  \"workspace_root\": \"/w/s\",\n  \
             \"repos\": {}\n}"
        );
        assert_eq!(
            json_string("a\"b\\c\n\u{7f}\u{e9}\u{1f600}"),
            "\"a\\\"b\\\\c\\n\\u007f\\u00e9\\ud83d\\ude00\""
        );
    }

    fn scratch(name: &str) -> PathBuf {
        let root =
            std::env::temp_dir().join(format!("bh-native-bd-route-{name}-{}", std::process::id()));
        let _ = fs::remove_dir_all(&root);
        fs::create_dir_all(&root).unwrap();
        fs::canonicalize(root).unwrap()
    }

    #[test]
    fn the_empty_cache_replaces_the_old_one_and_leaves_no_scratch() {
        let root = scratch("empty");
        let dir = root.join("home/cache");
        write_empty_cache(&dir, "/w");
        assert_eq!(
            fs::read_to_string(dir.join(CACHE_FILE)).unwrap(),
            empty_cache("/w")
        );
        fs::write(dir.join(CACHE_FILE), "{\"old\": 1}").unwrap();
        write_empty_cache(&dir, "/w2");
        assert_eq!(
            fs::read_to_string(dir.join(CACHE_FILE)).unwrap(),
            empty_cache("/w2")
        );
        let names: Vec<_> = fs::read_dir(&dir)
            .unwrap()
            .map(|e| e.unwrap().file_name())
            .collect();
        assert_eq!(names, [CACHE_FILE]);
        {
            use std::os::unix::fs::PermissionsExt;
            let mode = fs::metadata(dir.join(CACHE_FILE))
                .unwrap()
                .permissions()
                .mode();
            assert_eq!(mode & 0o777, 0o600);
        }
        fs::remove_dir_all(&root).unwrap();
    }

    #[test]
    fn only_a_kept_record_for_the_key_is_held() {
        let root = scratch("held");
        let path = root.join(CACHE_FILE);
        let env = Env::of(&[]);
        let record: serde_json::Map<String, Value> = REQUIRED_RECORD_FIELDS
            .iter()
            .map(|f| ((*f).to_string(), json!(0)))
            .collect();
        let held = |doc: &Value| {
            fs::write(&path, doc.to_string()).unwrap();
            holds_record(&path, "/w", "g/o/r", &env)
        };
        assert_eq!(
            holds_record(&path, "/w", "g/o/r", &env),
            Ok(false),
            "no cache"
        );
        let doc = |version: Value, root: &str, repos: Value| json!({"version": version, "workspace_root": root, "repos": repos});
        assert_eq!(
            held(&doc(json!(1), "/w", json!({"g/o/r": record}))),
            Ok(true)
        );
        assert_eq!(
            held(&doc(json!(1.0), "/w", json!({"g/o/r": record}))),
            Ok(true)
        );
        assert_eq!(
            held(&doc(json!(true), "/w", json!({"g/o/r": record}))),
            Ok(true)
        );
        // Another version or root reads as a cold cache; another key, a partial record or
        // a repos value that is not a mapping holds nothing to drop.
        assert_eq!(
            held(&doc(json!(2), "/w", json!({"g/o/r": record}))),
            Ok(false)
        );
        assert_eq!(
            held(&doc(json!("1"), "/w", json!({"g/o/r": record}))),
            Ok(false)
        );
        assert_eq!(
            held(&doc(json!(1), "/x", json!({"g/o/r": record}))),
            Ok(false)
        );
        assert_eq!(
            held(&doc(json!(1), "/w", json!({"g/o/s": record}))),
            Ok(false)
        );
        assert_eq!(
            held(&doc(json!(1), "/w", json!({"g/o/r": {"git_head": "x"}}))),
            Ok(false)
        );
        assert_eq!(held(&doc(json!(1), "/w", json!(["g/o/r"]))), Ok(false));
        assert_eq!(held(&doc(json!(1), "/w", Value::Null)), Ok(false));
        assert_eq!(held(&json!([1])), Ok(false));
        // What serde cannot read as Python does delegates.
        fs::write(&path, "{\"version\": NaN}").unwrap();
        assert!(holds_record(&path, "/w", "g/o/r", &env).is_err());
        fs::remove_dir_all(&root).unwrap();
    }

    #[test]
    fn the_cache_key_is_the_resolved_checkout_under_the_root() {
        let root = scratch("key");
        let real = root.join("g/o/r");
        fs::create_dir_all(&real).unwrap();
        let top = root.to_str().unwrap();
        assert_eq!(cache_key(&real, top), Ok(Some("g/o/r".into())));
        // A missing checkout resolves lexically below its deepest existing ancestor.
        assert_eq!(
            cache_key(&root.join("g/o/missing"), top),
            Ok(Some("g/o/missing".into()))
        );
        // A link out of the root: no key, so the payload invalidates nothing.
        let outside = scratch("key-outside");
        std::os::unix::fs::symlink(&outside, root.join("g/o/away")).unwrap();
        assert_eq!(cache_key(&root.join("g/o/away"), top), Ok(None));
        fs::remove_dir_all(&outside).unwrap();
        fs::remove_dir_all(&root).unwrap();
    }

    #[test]
    fn two_or_more_targets_empty_the_cache_and_one_never_rewrites_it() {
        let root = scratch("plan");
        let top = root.to_str().unwrap();
        let home = root.join("home");
        let host = HostConfig {
            paths: config::Paths::resolve(&Env::of(&[("BH_HOME", home.to_str().unwrap())]))
                .unwrap(),
            doc: json!({}),
            from_entry: false,
        };
        let env = Env::of(&[]);
        let a = t("a", &format!("{top}/g/o/a"), false);
        let b = t("b", &format!("{top}/g/o/b"), false);
        assert_eq!(
            invalidation(&[], top, &host, &env),
            Ok(Invalidation::Nothing)
        );
        assert_eq!(
            invalidation(std::slice::from_ref(&a), top, &host, &env),
            Ok(Invalidation::Nothing)
        );
        assert_eq!(
            invalidation(&[a.clone(), b], top, &host, &env),
            Ok(Invalidation::Empty {
                dir: home.join(CACHE_DIR),
                root: top.to_string()
            })
        );
        let record: serde_json::Map<String, Value> = REQUIRED_RECORD_FIELDS
            .iter()
            .map(|f| ((*f).to_string(), json!(null)))
            .collect();
        fs::create_dir_all(home.join(CACHE_DIR)).unwrap();
        fs::write(
            home.join(CACHE_DIR).join(CACHE_FILE),
            json!({"version": 1, "workspace_root": top, "repos": {"g/o/a": record}}).to_string(),
        )
        .unwrap();
        assert!(invalidation(&[a], top, &host, &env).is_err());
        fs::remove_dir_all(&root).unwrap();
    }

    #[test]
    fn a_target_is_its_prefix_and_checkout_and_odd_checkouts_delegate() {
        let root = scratch("target");
        let top = root.to_str().unwrap();
        let entry = json!({"provider": "g", "org": "o", "repo": "r", "prefix": "fx"});
        assert_eq!(
            target(top, &entry),
            Ok(t("fx", &format!("{top}/g/o/r"), false))
        );
        fs::create_dir_all(root.join("g/o")).unwrap();
        fs::write(root.join("g/o/r"), "").unwrap();
        assert!(
            target(top, &entry).is_err(),
            "a file where the checkout belongs"
        );
        fs::remove_file(root.join("g/o/r")).unwrap();
        fs::create_dir_all(root.join("g/o/r")).unwrap();
        // A directory with no git checkout has no forward marker.
        // An existing checkout is asked of git: see `crate::testing`.
        assert_eq!(
            crate::testing::exclusive(|| target(top, &entry)),
            Ok(t("fx", &format!("{top}/g/o/r"), true))
        );
        fs::remove_dir_all(&root).unwrap();
    }

    #[test]
    fn only_ascii_prints_under_a_locale_that_is_not_utf8() {
        let latin = Env::of(&[("LANG", "en_US.ISO-8859-1")]);
        assert_eq!(printable(&[t("fx", "/w/g/o/r", true)], &latin), Ok(()));
        assert!(
            printable(&[t("fx", "/w/g/o/r", false)], &latin).is_err(),
            "the skip line"
        );
        assert!(printable(&[t("fx", "/w/\u{e9}/o/r", true)], &latin).is_err());
        let utf8 = Env::of(&[("LANG", "C.UTF-8")]);
        assert_eq!(printable(&[t("fx", "/w/\u{e9}/o/r", false)], &utf8), Ok(()));
    }
}
