//! `work.brief`: `bh work brief <id> [--hive <hive>]` (bh-2e0pft).
//!
//! It mirrors `work_reads.brief` and `work_guards.print_brief`:
//!
//! - The hive is the bead verbs' (`worktree.locate` through `_resolve_entry`): `--hive`,
//!   or the hive owning the working directory; outside every hive the payload refuses, so
//!   the port delegates. `locate` also derives the bead's branch and worktree directory,
//!   which `brief` never prints; the only way that can change the outcome is a worktree
//!   probe (`Path.exists`) that raises, so the port makes the same probe in every root
//!   the payload may pick and delegates on any failure other than "absent". A bead id
//!   outside plain ASCII letters, digits, `-`, `.` and `_` delegates.
//! - The bead is `bd -C <hive> show <id> --json` (`bd.show`): a failed `bd` is "no such
//!   bead" (`✗ no such bead: <id>` on stderr, exit 1), as is an answer that is neither a
//!   non-empty object nor a list whose first item is one (`print_brief`'s `if not data`).
//! - The brief prints `# <id>  <title>`, then the description, the acceptance criteria
//!   (`acceptance_criteria`, else `acceptance`) and the design, each only when truthy,
//!   then the validation command: `work.validate_cmd` from the hive entry, else from the
//!   host `work` section, else the payload's default
//!   (`config_work_settings.validate_cmd`; the native config subset admits no per-phase
//!   `work.validate` overrides).
//! - A value Python would print through `str()` (anything but a string where one is
//!   printed) delegates, as does an ANSI escape (`click.echo` strips those when stdout is
//!   not a terminal) and non-ASCII text under a non-UTF-8 locale.
//!
//! What the prelude, the hive resolution and the `bd` run delegate on is in
//! [`super::work_read`].
//!
//! On a verified entry hit Python prints the authority banner before `brief` starts, and
//! a banner it cannot write (a closed stderr) ends the command before `bd` runs. So the
//! port decides everything it can before the banner, `bd` aside, and leaves the one `bd`
//! read to [`BriefRead`], which the shim runs only once the banner is written. That read
//! never delegates (the payload would print the banner again and run `bd` a second
//! time): what the payload makes of an outcome it is mapped to, and an answer the port
//! cannot print as the payload would ends with [`UNPRINTED`] instead.
//!
//! - Before the banner, on a hit: a locale that is not UTF-8, a validation command that
//!   is not a string, and no executable `bd` on `PATH` delegate; so does a forward marker
//!   (a `git rev-parse` probe, the last thing that runs before the banner).
//! - After it: `bd` exiting non-zero, ended by a signal or overrunning its bound (Python
//!   sees status 124) is `✗ no such bead`, as an answer that is not an object is. Its
//!   stdout is read as Python's text-mode capture reads it (universal newlines). An ANSI
//!   escape in the text is printed as `click.echo` prints it: stripped (`ESC [ [;?0-9]*
//!   <letter>`) unless stdout is a terminal. A `bd` that cannot be started, output that
//!   is not UTF-8, JSON `serde` does not read and a field Python would print through
//!   `str()` end with [`UNPRINTED`].

use std::io;
use std::path::{Path, PathBuf};

use serde_json::Value;

use super::work_read::{self, Hive};
use crate::native::argv::Invocation;
use crate::native::config::{HostConfig, Refusal};
use crate::native::{capture, Context, Finished, Handled};

/// `config_work_settings.validate_cmd`'s default when nothing sets `work.validate_cmd`.
const DEFAULT_VALIDATE_CMD: &str = "just check";

/// What a brief that cannot be printed as the payload would print says, on stderr after
/// the banner (exit 1), followed by why and a newline. Only [`BriefRead`] writes it.
pub(crate) const UNPRINTED: &str =
    "bh: work brief: the native shim cannot print this bead as the payload would; run it again with BH_NATIVE=0 (";

/// Why a brief on a hit delegates under a locale that is not UTF-8.
const NOT_UTF8_ON_A_HIT: Refusal =
    "a locale that is not UTF-8 on a hit (brief prints whatever bd answers once the banner is out)";

/// Answers `bh work brief`, or delegates.
pub(crate) fn handle(invocation: &Invocation, ctx: &Context) -> Handled {
    work_read::handled(ctx, answer(invocation, ctx))
}

fn answer(invocation: &Invocation, ctx: &Context) -> Result<Finished, &'static str> {
    let host = work_read::prelude(invocation, ctx)?;
    let bead = invocation.text("bead").ok_or("no bead")?;
    if !plain_id(bead) {
        return Err("a bead id outside the plain characters");
    }
    let hive = work_read::bead_hive(&host, ctx, invocation.text("hive").unwrap_or_default())?;
    probe_worktree(ctx, &host, &hive, bead)?;
    if host.from_entry {
        return staged_on_a_hit(ctx, &host, hive, bead);
    }
    let Some(data) = bead_object(work_read::bd_json(ctx, &hive.dir, &["show", bead])?) else {
        return Ok(no_such_bead(bead));
    };
    let validate = validate_cmd(&host, &hive.entry)?;
    render(&data, bead, validate, Ansi::Refuse)
}

/// `print_brief`'s refusal: `✗ no such bead: <id>` on stderr, exit 1.
fn no_such_bead(bead: &str) -> Finished {
    Finished {
        stderr: format!("✗ no such bead: {bead}\n").into_bytes(),
        code: 1,
        ..Finished::default()
    }
}

/// `print_brief` of a bead object: the brief on stdout, or a refusal for a value the
/// port does not print as Python would.
fn render(data: &Value, bead: &str, validate: &str, ansi: Ansi) -> Result<Finished, Refusal> {
    let mut out = String::new();
    let id = match data.get("id") {
        None => bead,
        Some(value) => printable(value)?,
    };
    let title = data.get("title").map_or(Ok(""), printable)?;
    echo(&mut out, &format!("# {id}  {title}"), ansi)?;
    let sections: [(&str, &[&str]); 3] = [
        ("Requirements / goals", &["description"]),
        ("Acceptance", &["acceptance_criteria", "acceptance"]),
        ("Design", &["design"]),
    ];
    for (heading, keys) in sections {
        if let Some(text) = first(data, keys)? {
            echo(&mut out, &format!("\n## {heading}\n{text}"), ansi)?;
        }
    }
    echo(&mut out, &format!("\n## Validate with\n{validate}"), ansi)?;
    Ok(Finished {
        stdout: out.into_bytes(),
        ..Finished::default()
    })
}

/// `work brief` on a verified entry hit, up to its `bd` read: every delegation it can
/// make is made here, before the banner; the read itself is left to [`BriefRead`].
fn staged_on_a_hit(
    ctx: &Context,
    host: &HostConfig,
    hive: Hive,
    bead: &str,
) -> Result<Finished, Refusal> {
    if !ctx.env.utf8_locale() {
        return Err(NOT_UTF8_ON_A_HIT);
    }
    let validate = validate_cmd(host, &hive.entry)?.to_string();
    work_read::bd_on_path(&ctx.env)?;
    work_read::not_forwarded(&hive.dir)?;
    Ok(Finished {
        after_startup: Some(BriefRead {
            dir: hive.dir,
            bead: bead.to_string(),
            validate,
        }),
        ..Finished::default()
    })
}

/// The one `bd` read of `work brief` on a verified entry hit, and its answer: run only
/// once the banner is written, and never a delegation.
#[derive(Debug, PartialEq, Eq)]
pub(crate) struct BriefRead {
    /// The hive's directory, `bd -C`'s.
    dir: PathBuf,
    /// The bead id, a plain one.
    bead: String,
    /// The validation command, a string.
    validate: String,
}

impl BriefRead {
    /// Runs `bd -C <dir> show <bead> --json` and answers what Python prints of it.
    pub(crate) fn finish(self, ctx: &Context) -> Finished {
        self.answer(ctx).unwrap_or_else(|reason| Finished {
            stderr: format!("{UNPRINTED}{reason})\n").into_bytes(),
            code: 1,
            ..Finished::default()
        })
    }

    fn answer(&self, ctx: &Context) -> Result<Finished, Refusal> {
        let args = ["show", &self.bead, "--json"].map(str::to_string);
        let out = match work_read::run_bd(&self.dir, &args) {
            Ok(out) => out,
            // `subprocess.TimeoutExpired`: the engine answers status 124.
            Err(capture::OVERRAN | capture::PIPE_OPEN) => return Ok(no_such_bead(&self.bead)),
            Err(reason) => return Err(reason),
        };
        // Python's text-mode capture decodes both streams, strictly; stderr is then unused.
        let stdout = String::from_utf8(out.stdout).map_err(|_| "output that is not UTF-8")?;
        if std::str::from_utf8(&out.stderr).is_err() {
            return Err("output that is not UTF-8");
        }
        // A signal (a negative status in Python) or a failure: `bd.json` answers None.
        if out.status.code() != Some(0) {
            return Ok(no_such_bead(&self.bead));
        }
        let stdout = universal_newlines(&stdout);
        let body = if stdout.is_empty() { "null" } else { &stdout };
        let value: Value =
            serde_json::from_str(body).map_err(|_| "bd output that serde does not parse")?;
        let Some(data) = bead_object(Some(value)) else {
            return Ok(no_such_bead(&self.bead));
        };
        let ansi = if ctx.stdout_tty {
            Ansi::Keep
        } else {
            Ansi::Strip
        };
        render(&data, &self.bead, &self.validate, ansi)
    }
}

/// Text-mode decoding's universal newlines: `\r\n` and a lone `\r` read as `\n`.
fn universal_newlines(text: &str) -> String {
    text.replace("\r\n", "\n").replace('\r', "\n")
}

/// `bd.show`'s answer as `print_brief` reads it: the object (or a list's first item when
/// that is one), `None` for "no such bead". An empty object is no such bead too:
/// `print_brief` refuses on `if not data`, and `{}` is falsy.
fn bead_object(answer: Option<Value>) -> Option<Value> {
    let data = match answer? {
        Value::Array(items) => items.into_iter().next()?,
        other => other,
    };
    match &data {
        Value::Object(map) if !map.is_empty() => Some(data),
        _ => None,
    }
}

/// A bead id this port handles: ASCII letters, digits, `-`, `.` and `_`, starting with a
/// letter or digit.
pub(super) fn plain_id(bead: &str) -> bool {
    bead.starts_with(|c: char| c.is_ascii_alphanumeric())
        && bead
            .chars()
            .all(|c| c.is_ascii_alphanumeric() || matches!(c, '-' | '.' | '_'))
}

/// What [`echo`] does with an ANSI escape.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
enum Ansi {
    /// Refuse the text: off a hit the answer delegates.
    Refuse,
    /// Strip it as `click.echo` does when stdout is not a terminal.
    Strip,
    /// Keep it, as `click.echo` does on a terminal.
    Keep,
}

/// `typer.echo(text)`: the text and a newline, an ANSI escape handled as `ansi` says.
fn echo(out: &mut String, text: &str, ansi: Ansi) -> Result<(), &'static str> {
    match ansi {
        Ansi::Refuse if text.contains('\u{1b}') => {
            return Err("an ANSI escape (click.echo strips it off a terminal)");
        }
        Ansi::Strip => out.push_str(&strip_ansi(text)),
        Ansi::Refuse | Ansi::Keep => out.push_str(text),
    }
    out.push('\n');
    Ok(())
}

/// `click._compat.strip_ansi`: every match of `\033\[[;?0-9]*[a-zA-Z]` removed. The
/// run of `[;?0-9]` holds no letter, so the match at an escape is that run and the letter
/// after it, or nothing.
fn strip_ansi(text: &str) -> String {
    let mut out = String::with_capacity(text.len());
    let mut rest = text;
    while let Some(at) = rest.find('\u{1b}') {
        out.push_str(&rest[..at]);
        let after = &rest[at + 1..];
        let sequence = after.strip_prefix('[').and_then(|params| {
            let end = params
                .find(|c: char| !matches!(c, ';' | '?' | '0'..='9'))
                .unwrap_or(params.len());
            params[end..]
                .chars()
                .next()
                .filter(char::is_ascii_alphabetic)
                .map(|letter| 1 + end + letter.len_utf8())
        });
        if let Some(len) = sequence {
            rest = &after[len..];
        } else {
            out.push('\u{1b}');
            rest = after;
        }
    }
    out.push_str(rest);
    out
}

/// A value an f-string prints as itself: a string.
fn printable(value: &Value) -> Result<&str, &'static str> {
    value
        .as_str()
        .ok_or("a field Python would print through str()")
}

/// Python's truth value of a JSON value.
fn truthy(value: &Value) -> bool {
    match value {
        Value::Null => false,
        Value::Bool(b) => *b,
        Value::Number(n) => n.as_f64().is_some_and(|f| f != 0.0),
        Value::String(s) => !s.is_empty(),
        Value::Array(a) => !a.is_empty(),
        Value::Object(o) => !o.is_empty(),
    }
}

/// `work_guards.first(data, *keys)`: the first truthy value among `keys`.
fn first<'a>(data: &'a Value, keys: &[&str]) -> Result<Option<&'a str>, &'static str> {
    match keys.iter().find_map(|k| data.get(*k).filter(|v| truthy(v))) {
        None => Ok(None),
        Some(value) => printable(value).map(Some),
    }
}

/// `config.layered(cfg, entry, "work", "validate_cmd", default)`, as `str()`.
fn validate_cmd<'a>(host: &'a HostConfig, entry: &'a Value) -> Result<&'a str, &'static str> {
    let work_key = |section: Option<&'a Value>| {
        section
            .and_then(|s| s.get("work"))
            .filter(|w| truthy(w))
            .and_then(|w| w.get("validate_cmd"))
    };
    match work_key(Some(entry)).or_else(|| work_key(Some(&host.doc))) {
        Some(value) => printable(value),
        None => Ok(DEFAULT_VALIDATE_CMD),
    }
}

/// `sanitize_leaf` of the bead branch's last segment: lower case, runs of anything but
/// `[a-z0-9-]` as one `-`, no `-` at either end.
pub(super) fn leaf(bead: &str) -> String {
    let mut leaf = String::new();
    for c in bead.to_ascii_lowercase().chars() {
        let c = if c.is_ascii_lowercase() || c.is_ascii_digit() || c == '-' {
            c
        } else {
            '-'
        };
        if !(c == '-' && leaf.ends_with('-')) {
            leaf.push(c);
        }
    }
    leaf.trim_matches('-').to_string()
}

/// Every root `config.worktrees_roots()` may name on Linux: `$BH_WORKTREES`, else the
/// disk root `<home>/worktrees` and each temp directory `tempfile.gettempdir()` may pick,
/// under `bh-worktrees`.
fn worktree_roots(ctx: &Context, host: &HostConfig) -> Result<Vec<PathBuf>, &'static str> {
    if !cfg!(target_os = "linux") {
        return Err("worktree roots off Linux (the payload weighs a macOS legacy root)");
    }
    let var = |name: &str| {
        ctx.env
            .text(name)
            .map_err(|()| "a path variable that is not UTF-8")
    };
    if let Some(root) = var("BH_WORKTREES")? {
        if root.starts_with('~') {
            return Err("a BH_WORKTREES that needs `~` expanded");
        }
        return Ok(vec![PathBuf::from(root)]);
    }
    let mut roots = vec![host.paths.home.join("worktrees")];
    let mut temps: Vec<PathBuf> = Vec::new();
    for name in ["TMPDIR", "TEMP", "TMP"] {
        if let Some(dir) = var(name)? {
            temps.push(PathBuf::from(dir));
        }
    }
    temps.extend(["/tmp", "/var/tmp", "/usr/tmp"].map(PathBuf::from));
    temps.push(ctx.cwd.clone());
    roots.extend(temps.into_iter().map(|t| t.join("bh-worktrees")));
    Ok(roots)
}

/// `worktree.wt_dir(entry, leaf)` probes `<root>/<provider>/<org>/<repo>/<leaf>` with
/// `Path.exists`, which raises on anything but an absent path: delegate on those.
fn probe_worktree(
    ctx: &Context,
    host: &HostConfig,
    hive: &Hive,
    bead: &str,
) -> Result<(), &'static str> {
    let field = |k: &str| {
        hive.entry
            .get(k)
            .and_then(Value::as_str)
            .unwrap_or_default()
    };
    let rel = Path::new(field("provider"))
        .join(field("org"))
        .join(field("repo"))
        .join(leaf(bead));
    for root in worktree_roots(ctx, host)? {
        match std::fs::metadata(root.join(&rel)) {
            Ok(_) => {}
            Err(err)
                if matches!(
                    err.kind(),
                    io::ErrorKind::NotFound | io::ErrorKind::NotADirectory
                ) => {}
            Err(_) => return Err("a worktree probe that would raise"),
        }
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    #![allow(clippy::unwrap_used, clippy::expect_used, clippy::panic)]

    use serde_json::json;

    use super::*;
    use crate::native::{config, Env};

    fn host(doc: Value) -> HostConfig {
        HostConfig {
            paths: config::Paths::resolve(&Env::of(&[("BH_HOME", "/x")])).unwrap(),
            doc,
            from_entry: false,
        }
    }

    #[test]
    fn the_validation_command_layers_hive_then_host_then_default() {
        let entry = json!({"work": {"validate_cmd": "make hive"}});
        let bare = json!({"provider": "p"});
        let with_host = host(json!({"work": {"validate_cmd": "make host"}}));
        assert_eq!(validate_cmd(&with_host, &entry).unwrap(), "make hive");
        assert_eq!(validate_cmd(&with_host, &bare).unwrap(), "make host");
        let empty_work = json!({"work": {}});
        assert_eq!(validate_cmd(&with_host, &empty_work).unwrap(), "make host");
        let none = host(json!({"schema_version": 1}));
        assert_eq!(validate_cmd(&none, &bare).unwrap(), DEFAULT_VALIDATE_CMD);
    }

    #[test]
    fn sections_print_only_truthy_strings() {
        let data = json!({"description": "", "acceptance": "ok", "design": 0, "x": 5});
        assert_eq!(first(&data, &["description"]).unwrap(), None);
        assert_eq!(
            first(&data, &["acceptance_criteria", "acceptance"]).unwrap(),
            Some("ok")
        );
        assert_eq!(first(&data, &["design"]).unwrap(), None);
        assert!(first(&data, &["x"]).is_err());
    }

    #[test]
    fn echo_refuses_what_click_would_rewrite_off_a_hit() {
        let mut out = String::new();
        echo(&mut out, "a", Ansi::Refuse).unwrap();
        assert_eq!(out, "a\n");
        assert!(echo(&mut out, "\u{1b}[1mbold", Ansi::Refuse).is_err());
    }

    #[test]
    fn on_a_hit_echo_strips_escapes_as_click_does_off_a_terminal() {
        for (text, stripped) in [
            ("\u{1b}[1mbold\u{1b}[0m", "bold"),
            ("a\u{1b}[b", "a"),
            ("\u{1b}[?25l\u{1b}[2K\u{1b}[;1;31mx", "x"),
            // An OSC sequence and its string terminator are lone escapes to click.
            (
                "plain\u{1b}[0m \u{1b}]8;;x\u{1b}\\link",
                "plain \u{1b}]8;;x\u{1b}\\link",
            ),
            ("\u{1b}[12", "\u{1b}[12"),
            ("\u{1b}[1é", "\u{1b}[1é"),
            ("\u{1b}", "\u{1b}"),
            ("tail\u{1b}[", "tail\u{1b}["),
            ("é\u{1b}[mé", "éé"),
        ] {
            let mut out = String::new();
            echo(&mut out, text, Ansi::Strip).unwrap();
            assert_eq!(out, format!("{stripped}\n"), "{text:?}");
            let mut kept = String::new();
            echo(&mut kept, text, Ansi::Keep).unwrap();
            assert_eq!(kept, format!("{text}\n"), "{text:?}");
        }
    }

    #[test]
    fn text_mode_reads_every_carriage_return_as_a_newline() {
        assert_eq!(universal_newlines("a\r\nb\rc\n\r\n"), "a\nb\nc\n\n");
    }

    #[test]
    fn an_empty_or_missing_object_is_no_such_bead() {
        for answer in [
            None,
            Some(json!(null)),
            Some(json!({})),
            Some(json!([{}])),
            Some(json!([])),
            Some(json!("fx-1")),
            Some(json!([["fx-1"]])),
        ] {
            assert_eq!(bead_object(answer.clone()), None, "{answer:?}");
        }
        let bead = json!({"id": "fx-1"});
        assert_eq!(bead_object(Some(bead.clone())), Some(bead.clone()));
        assert_eq!(bead_object(Some(json!([bead.clone(), {}]))), Some(bead));
    }

    #[test]
    fn ids_and_leaves() {
        assert!(plain_id("bh-3p67sy.1"));
        assert!(plain_id("A_b"));
        for bad in ["", "-x", "a/b", "a b", "é", ".x"] {
            assert!(!plain_id(bad), "{bad:?}");
        }
        assert_eq!(leaf("bh-3p67sy.1"), "bh-3p67sy-1");
        assert_eq!(leaf("A__b--c."), "a-b-c");
    }
}
