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
//!   A hive that routes to the Beads API answers the same read over it
//!   ([`super::beads_api`]: its `[<issue>]` is `bd show --json`'s); with no capable
//!   service, under any route, and after the service's `404 not_found` (bd resolves a
//!   partial id and decides the miss), `bd` reads it as before. A failed API read is the
//!   answer as it stands. Two reads after an API read are sanctioned, both of them reads
//!   (nothing here writes): that `not_found` re-read through `bd`, and a bead whose text
//!   this port would delegate on (below), which delegates after an API read too: the
//!   payload reads it again, through `bd`, as it always does.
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

use std::io;
use std::path::{Path, PathBuf};

use serde_json::Value;

use super::work_read::{self, Hive};
use crate::native::argv::Invocation;
use crate::native::config::HostConfig;
use crate::native::{Context, Finished, Handled};

/// `config_work_settings.validate_cmd`'s default when nothing sets `work.validate_cmd`.
const DEFAULT_VALIDATE_CMD: &str = "just check";

/// Answers `bh work brief`, or delegates.
pub(crate) fn handle(invocation: &Invocation, ctx: &Context) -> Handled {
    work_read::handled(ctx, answer(invocation, ctx))
}

fn answer(invocation: &Invocation, ctx: &Context) -> Result<Finished, &'static str> {
    let host = work_read::prelude(ctx)?;
    let bead = invocation.text("bead").ok_or("no bead")?;
    if !plain_id(bead) {
        return Err("a bead id outside the plain characters");
    }
    let hive = work_read::bead_hive(&host, ctx, invocation.text("hive").unwrap_or_default())?;
    probe_worktree(ctx, &host, &hive, bead)?;
    let answer = match work_read::show_json(ctx, &host, &hive, bead)? {
        work_read::Shown::Bead(answer) => answer,
        work_read::Shown::Answered(done) => return Ok(done.forwarded()),
    };
    let Some(data) = bead_object(answer) else {
        return Ok(Finished {
            stderr: format!("✗ no such bead: {bead}\n").into_bytes(),
            code: 1,
            ..Finished::default()
        });
    };
    let mut out = String::new();
    let id = match data.get("id") {
        None => bead,
        Some(value) => printable(value)?,
    };
    let title = data.get("title").map_or(Ok(""), printable)?;
    echo(&mut out, &format!("# {id}  {title}"))?;
    let sections: [(&str, &[&str]); 3] = [
        ("Requirements / goals", &["description"]),
        ("Acceptance", &["acceptance_criteria", "acceptance"]),
        ("Design", &["design"]),
    ];
    for (heading, keys) in sections {
        if let Some(text) = first(&data, keys)? {
            echo(&mut out, &format!("\n## {heading}\n{text}"))?;
        }
    }
    let validate = validate_cmd(&host, &hive.entry)?;
    echo(&mut out, &format!("\n## Validate with\n{validate}"))?;
    Ok(Finished {
        stdout: out.into_bytes(),
        ..Finished::default()
    })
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

/// `typer.echo(text)`: the text and a newline, unless an ANSI escape would be stripped.
fn echo(out: &mut String, text: &str) -> Result<(), &'static str> {
    if text.contains('\u{1b}') {
        return Err("an ANSI escape (click.echo strips it off a terminal)");
    }
    out.push_str(text);
    out.push('\n');
    Ok(())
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
    fn echo_refuses_what_click_would_rewrite() {
        let mut out = String::new();
        echo(&mut out, "a").unwrap();
        assert_eq!(out, "a\n");
        assert!(echo(&mut out, "\u{1b}[1mbold").is_err());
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
