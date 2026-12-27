//! `work.brief`: `bh work brief <id> [--hive <hive>]` (bh-2e0pft).
//!
//! It mirrors `work_reads.brief` and `work_guards.print_brief`:
//!
//! - The hive is the bead verbs' (`worktree.locate` through `_resolve_entry`): `--hive`,
//!   or the hive owning the working directory; outside every hive the payload refuses,
//!   and the port prints that refusal. `locate` also derives the bead's branch and
//!   worktree directory, which `brief` never prints; the only way that can change the
//!   outcome is a worktree probe (`Path.exists`) that raises, so the port makes the same
//!   probe under the payload's worktree root ([`super::roots`]) and delegates on any
//!   failure other than "absent". `locate` also asks git for the bead's container branch
//!   with git's stderr left on the terminal, so a checkout git cannot read delegates
//!   ([`work_read::checkout_readable`]). The branch is formatted from
//!   `worktrees.bead_branch`, where a bad template ends the command, so any template but
//!   the default delegates. A bead id outside plain ASCII letters, digits, `-`, `.` and
//!   `_` delegates.
//! - The bead is `bd -C <hive> show <id> --json` (`bd.show`): a failed `bd` (one a signal
//!   ended or that overran its bound included) is "no such bead" (`✗ no such bead: <id>`
//!   on stderr, exit 1), as is an answer `json.loads` refuses (`bd.json` returns `None`)
//!   and one that is neither a non-empty object nor a list whose first item is one
//!   (`print_brief`'s `if not data`). A hive that routes to the Beads API answers the
//!   same read over it ([`super::beads_api`]: its `[<issue>]` is `bd show --json`'s);
//!   with no capable service, under any route, and after the service's `404 not_found`
//!   (bd resolves a partial id and decides the miss), `bd` reads it as before. A failed
//!   API read is the answer as it stands, echoed. Two reads after an API read are
//!   sanctioned, both of them reads (nothing here writes): that `not_found` re-read
//!   through `bd`, and a bead whose text this port would delegate on (below), which
//!   delegates after an API read too: the payload reads it again, as it always does.
//! - The brief prints `# <id>  <title>`, then the description, the acceptance criteria
//!   (`acceptance_criteria`, else `acceptance`) and the design, each only when truthy,
//!   then the validation command: `work.validate_cmd` from the hive entry, else from the
//!   host `work` section, else the payload's default
//!   (`config_work_settings.validate_cmd`; the native config subset admits no per-phase
//!   `work.validate` overrides).
//! - Each field prints as the f-string prints it: `str()` of a string, a number, a
//!   boolean or `None`; a list or a mapping (Python's `repr`) delegates, after `bd` ran
//!   (`docs/NATIVE.md`, residuals: `bd show --json` prints no tip). The lines are echoed,
//!   so a CSI sequence is stripped off a terminal as `click.echo` strips it
//!   ([`crate::native::pyio`]). A locale that is not UTF-8 delegates before anything
//!   runs.
//! - On a verified schema-2 entry hit it reads with `bd` (never the Beads API), the
//!   authority banner written once `bd` has answered ([`work_read::bd_read_prelude`]).
//!
//! What the prelude, the hive resolution and the `bd` run delegate on is in
//! [`super::work_read`].

use std::io;
use std::path::Path;

use serde_json::Value;

use super::roots;
use super::work_read::{self, Hive, Stop};
use crate::native::argv::Invocation;
use crate::native::config::HostConfig;
use crate::native::{Context, Finished, Handled};

/// `config_work_settings.validate_cmd`'s default when nothing sets `work.validate_cmd`.
const DEFAULT_VALIDATE_CMD: &str = "just check";

/// Answers `bh work brief`, or delegates.
pub(crate) fn handle(invocation: &Invocation, ctx: &Context) -> Handled {
    work_read::handled(ctx, answer(invocation, ctx))
}

fn answer(invocation: &Invocation, ctx: &Context) -> Result<Finished, Stop> {
    let host = work_read::bd_read_prelude(invocation, ctx)?;
    default_branch_template(&host)?;
    let bead = invocation.text("bead").ok_or("no bead")?;
    if !plain_id(bead) {
        return Err(Stop::Delegate("a bead id outside the plain characters"));
    }
    let hive = work_read::bead_hive(&host, ctx, invocation.text("hive").unwrap_or_default())?;
    work_read::checkout_readable(ctx, &hive.dir, bead)?;
    probe_worktree(ctx, &host, &hive, bead)?;
    let answer = match work_read::show_json(ctx, &host, &hive, bead)? {
        work_read::Shown::Bead(answer) => answer,
        work_read::Shown::Answered(done) => return Ok(done.echoed()),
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
        None => bead.to_string(),
        Some(value) => printable(value)?,
    };
    let title = data.get("title").map_or(Ok(String::new()), printable)?;
    echo(&mut out, &format!("# {id}  {title}"));
    let sections: [(&str, &[&str]); 3] = [
        ("Requirements / goals", &["description"]),
        ("Acceptance", &["acceptance_criteria", "acceptance"]),
        ("Design", &["design"]),
    ];
    for (heading, keys) in sections {
        if let Some(text) = first(&data, keys)? {
            echo(&mut out, &format!("\n## {heading}\n{text}"));
        }
    }
    let validate = validate_cmd(&host, &hive.entry)?;
    echo(&mut out, &format!("\n## Validate with\n{validate}"));
    Ok(Finished {
        stdout: out.into_bytes(),
        ..Finished::default()
    })
}

/// `worktree.locate` formats `worktrees.bead_branch` with the bead's id, and a template
/// that does not format ends the command: only the default one is read here.
fn default_branch_template(host: &HostConfig) -> Result<(), &'static str> {
    match host.doc.get("worktrees").and_then(|w| w.get("bead_branch")) {
        None => Ok(()),
        Some(Value::String(template)) if template == "bead/{kind}/{id}" => Ok(()),
        Some(_) => Err("a worktrees.bead_branch other than the default"),
    }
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

/// `typer.echo(text)`: the text and a newline (written as an echo, so a CSI sequence is
/// stripped off a terminal, [`crate::native::pyio`]).
fn echo(out: &mut String, text: &str) {
    out.push_str(text);
    out.push('\n');
}

/// What an f-string prints for `value`: `str()` of it, for a string, a number, a boolean
/// and `None`. A list or an object (Python's `repr`, quotes and all) delegates.
fn printable(value: &Value) -> Result<String, &'static str> {
    Ok(match value {
        Value::String(text) => text.clone(),
        Value::Null => "None".to_string(),
        Value::Bool(true) => "True".to_string(),
        Value::Bool(false) => "False".to_string(),
        Value::Number(n) => match (n.as_i64(), n.as_u64(), n.as_f64()) {
            (Some(i), _, _) => i.to_string(),
            (None, Some(u), _) => u.to_string(),
            (None, None, Some(f)) => crate::wire::py_float_repr(f),
            _ => return Err("a number Python would print differently"),
        },
        Value::Array(_) | Value::Object(_) => {
            return Err("a list or a mapping Python would print through repr()")
        }
    })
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
fn first(data: &Value, keys: &[&str]) -> Result<Option<String>, &'static str> {
    match keys.iter().find_map(|k| data.get(*k).filter(|v| truthy(v))) {
        None => Ok(None),
        Some(value) => printable(value).map(Some),
    }
}

/// `config.layered(cfg, entry, "work", "validate_cmd", default)`, as `str()`.
fn validate_cmd<'a>(host: &'a HostConfig, entry: &'a Value) -> Result<String, &'static str> {
    let work_key = |section: Option<&'a Value>| {
        section
            .and_then(|s| s.get("work"))
            .filter(|w| truthy(w))
            .and_then(|w| w.get("validate_cmd"))
    };
    match work_key(Some(entry)).or_else(|| work_key(Some(&host.doc))) {
        Some(value) => printable(value),
        None => Ok(DEFAULT_VALIDATE_CMD.to_string()),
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
    let root = roots::worktrees_root(&ctx.env, &host.paths.home, &host.doc)?;
    match std::fs::metadata(Path::new(&root).join(rel)) {
        Ok(_) => Ok(()),
        Err(err)
            if matches!(
                err.kind(),
                io::ErrorKind::NotFound | io::ErrorKind::NotADirectory
            ) =>
        {
            Ok(())
        }
        Err(_) => Err("a worktree probe that would raise"),
    }
}

#[cfg(test)]
mod tests {
    #![allow(clippy::unwrap_used, clippy::expect_used, clippy::panic)]

    use serde_json::json;

    use super::*;
    use crate::native::{config, Context, Env};

    fn host(doc: Value) -> HostConfig {
        HostConfig {
            paths: config::Paths::resolve(&Env::of(&[("BH_HOME", "/x")])).unwrap(),
            doc,
            from_entry: false,
        }
    }

    #[test]
    fn the_worktree_probe_looks_under_the_configured_root() {
        use std::os::unix::fs::PermissionsExt as _;
        let base = std::env::temp_dir().join(format!("bh-probe-{}", std::process::id()));
        let shut = base.join("root/github/o/r");
        std::fs::create_dir_all(&shut).unwrap();
        let doc = json!({"worktrees": {"ephemeral": false, "path": base.join("root")}});
        let hive = Hive {
            entry: json!({"provider": "github", "org": "o", "repo": "r"}),
            dir: base.clone(),
        };
        let ctx = Context::new(Env::of(&[]), base.clone());
        let probe = || probe_worktree(&ctx, &host(doc.clone()), &hive, "fx-1");
        if cfg!(target_os = "linux") {
            assert_eq!(probe(), Ok(()));
            std::fs::set_permissions(&shut, std::fs::Permissions::from_mode(0o0)).unwrap();
            // Root reads it anyway.
            if std::fs::read_dir(&shut).is_err() {
                assert_eq!(probe(), Err("a worktree probe that would raise"));
            }
            std::fs::set_permissions(&shut, std::fs::Permissions::from_mode(0o700)).unwrap();
        }
        std::fs::remove_dir_all(&base).unwrap();
    }

    #[test]
    fn only_the_default_branch_template_is_read() {
        let host = |doc| HostConfig {
            paths: config::Paths::resolve(&Env::of(&[("BH_HOME", "/x")])).unwrap(),
            doc,
            from_entry: true,
        };
        for doc in [
            json!({}),
            json!({"worktrees": {"bead_branch": "bead/{kind}/{id}"}}),
        ] {
            assert_eq!(default_branch_template(&host(doc)), Ok(()));
        }
        for template in ["x/{id}", "x/{nope}"] {
            let doc = json!({"worktrees": {"bead_branch": template}});
            assert!(default_branch_template(&host(doc)).is_err(), "{template}");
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
            Some("ok".to_string())
        );
        assert_eq!(first(&data, &["design"]).unwrap(), None);
        // A truthy number prints through `str()`.
        assert_eq!(first(&data, &["x"]).unwrap(), Some("5".to_string()));
    }

    #[test]
    fn a_field_prints_as_an_f_string_prints_it() {
        for (value, printed) in [
            (json!("t"), "t"),
            (json!(7), "7"),
            (json!(-2), "-2"),
            (
                json!(18_446_744_073_709_551_615_u64),
                "18446744073709551615",
            ),
            (json!(2.5), "2.5"),
            (json!(1e16), "1e+16"),
            (json!(null), "None"),
            (json!(true), "True"),
        ] {
            assert_eq!(printable(&value).unwrap(), printed, "{value}");
        }
        assert!(printable(&json!([1])).is_err());
        assert!(printable(&json!({"a": 1})).is_err());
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
