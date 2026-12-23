//! `worktree.path`: `bh worktree path [<ref>] [--bead <id>] [--hive <hive>]` and its
//! `bh wt path` alias (bh-3vq5l2).
//!
//! It mirrors `cli.wt_path` and `worktree.path_of`:
//!
//! - The target is `--bead`, else the positional ref (`bead or ref`); neither is the
//!   payload's own usage refusal, so the port delegates. A ref this port resolves is a
//!   plain id (ASCII letters, digits, `-`, `.`, `_`): its leaf is the sanitised id. A ref
//!   with a `/` (a branch, a `batch/` group) takes other leaf rules and delegates.
//! - The hive is the bead verbs' (`_resolve_entry`): `--hive`, else the hive owning the
//!   working directory ([`super::work_read::bead_hive`]); outside every hive the payload
//!   refuses (`✗ no --hive given and cwd is not a repo under $GIT_WORKSPACE`, exit 1),
//!   and so does the port, in the payload's words. The hive entry must carry a provider,
//!   an org and a repo (`registry.entry_triplet`), each a plain path segment.
//! - The worktree root is `$BH_WORKTREES` only, on Linux, as an already normalised
//!   absolute path (`Path(value).expanduser()` would otherwise rewrite it). Without it
//!   the payload weighs configuration, temp directories and memory-backed file systems:
//!   delegate.
//! - `wt_dir` answers `<root>/<provider>/<org>/<repo>/<leaf>`; the command prints it when
//!   it exists. A probe that fails for any reason but "absent" delegates (Python's
//!   `Path.exists` raises on those). A worktree that does not exist is the payload's
//!   refusal (`✗ no managed worktree: <path>`, exit 1), which the port prints.
//! - Processes: none with `--hive`. Without it the hive of the working directory comes
//!   from `git rev-parse --show-toplevel`, after every delegation that does not hang on
//!   its answer (the prelude, the target, the worktree root, a locale that is not UTF-8,
//!   a `GIT_*` variable outside the few that change neither the repository git finds nor
//!   whether it records its runs). What git's answer leads to is answered, refusals
//!   included, except a probe that raises, a path that is not UTF-8 and git itself
//!   overrunning its bound (`docs/NATIVE.md`, residuals). On a verified entry hit too: a
//!   read-only query, which the payload, handed the invocation, runs the same way. No
//!   `bd` runs here.

use std::io;
use std::path::PathBuf;

use serde_json::Value;

use super::work_read::Stop;
use super::{hive_context, work_brief, work_read};
use crate::native::argv::Invocation;
use crate::native::{Context, Finished, Handled};

/// Answers `bh worktree path`, or delegates.
pub(crate) fn handle(invocation: &Invocation, ctx: &Context) -> Handled {
    work_read::handled(ctx, answer(invocation, ctx))
}

fn non_empty<'a>(invocation: &'a Invocation, name: &str) -> Option<&'a str> {
    invocation.text(name).filter(|v| !v.is_empty())
}

/// `bead or ref`, when this port resolves it.
fn target_of(invocation: &Invocation) -> Result<&str, &'static str> {
    let target = non_empty(invocation, "bead")
        .or_else(|| non_empty(invocation, "ref"))
        .ok_or("neither a ref nor --bead (the payload refuses)")?;
    if !work_brief::plain_id(target) {
        return Err("a ref outside the plain id characters");
    }
    Ok(target)
}

fn answer(invocation: &Invocation, ctx: &Context) -> Result<Finished, Stop> {
    let host = work_read::prelude(invocation, ctx)?;
    let target = target_of(invocation)?;
    // Ahead of the hive: without `--hive` that resolution runs `git rev-parse
    // --show-toplevel`, and a delegation that does not hang on git's answer is made first.
    let root = worktree_root(ctx)?;
    let named = invocation.text("hive").unwrap_or_default();
    if named.is_empty() {
        if ctx.env.has_other_git_var(&hive_context::GIT_VARS_ALLOWED) || ctx.env.git_may_trace() {
            return Err(Stop::Delegate(
                "a GIT_* variable that changes what git finds or records (decided before git runs)",
            ));
        }
        if !ctx.env.utf8_locale() {
            return Err(Stop::Delegate(
                "a locale that is not UTF-8 (decided before git runs)",
            ));
        }
    }
    let hive = work_read::bead_hive(&host, ctx, named)?;
    let mut path = PathBuf::from(root);
    for key in ["provider", "org", "repo"] {
        path.push(segment(&hive.entry, key)?);
    }
    path.push(work_brief::leaf(target));
    match std::fs::metadata(&path) {
        Ok(_) => {}
        Err(err)
            if matches!(
                err.kind(),
                io::ErrorKind::NotFound | io::ErrorKind::NotADirectory
            ) =>
        {
            let text = path.to_str().ok_or("a worktree path that is not UTF-8")?;
            return Err(work_read::refused(&format!("no managed worktree: {text}")));
        }
        Err(_) => return Err(Stop::Delegate("a worktree probe that would raise")),
    }
    let text = path.to_str().ok_or("a worktree path that is not UTF-8")?;
    Ok(Finished {
        stdout: format!("{text}\n").into_bytes(),
        ..Finished::default()
    })
}

/// A hive-entry field that is one plain path segment.
fn segment<'a>(entry: &'a Value, key: &str) -> Result<&'a str, &'static str> {
    let value = entry
        .get(key)
        .and_then(Value::as_str)
        .filter(|v| !v.is_empty())
        .ok_or("a hive entry without a provider, org and repo")?;
    if value.contains(['/', '\0']) || matches!(value, "." | "..") {
        return Err("a hive entry field that is not a plain path segment");
    }
    Ok(value)
}

/// `config.worktrees_roots()` when `$BH_WORKTREES` names the one root, as a path
/// `Path(value)` would print unchanged.
fn worktree_root(ctx: &Context) -> Result<&str, &'static str> {
    if !cfg!(target_os = "linux") {
        return Err("worktree roots off Linux (the payload weighs a macOS legacy root)");
    }
    let root = ctx
        .env
        .text("BH_WORKTREES")
        .map_err(|()| "a BH_WORKTREES that is not UTF-8")?
        .filter(|v| !v.is_empty())
        .ok_or("no BH_WORKTREES (the payload resolves the root)")?;
    let normal = root.strip_prefix('/').is_some_and(|rest| {
        !rest.is_empty()
            && rest
                .split('/')
                .all(|part| !part.is_empty() && part != "." && part != "..")
            && !root.contains('\0')
    });
    if normal {
        Ok(root)
    } else {
        Err("a BH_WORKTREES that Path would rewrite")
    }
}

#[cfg(test)]
mod tests {
    #![allow(clippy::unwrap_used, clippy::expect_used, clippy::panic)]

    use serde_json::json;

    use super::*;
    use crate::native::argv::recognise_with;
    use crate::native::Env;

    fn invocation(words: &[&str]) -> Invocation {
        let args: Vec<String> = words.iter().map(|w| (*w).to_string()).collect();
        recognise_with(&args, |op| op == "worktree.path").unwrap()
    }

    #[test]
    fn the_target_is_bead_then_ref_and_only_a_plain_id() {
        let both = invocation(&["worktree", "path", "r-1", "--bead", "b-2"]);
        assert_eq!(target_of(&both).unwrap(), "b-2");
        assert_eq!(
            target_of(&invocation(&["wt", "path", "r-1"])).unwrap(),
            "r-1"
        );
        let blank = invocation(&["worktree", "path", "r-1", "--bead", ""]);
        assert_eq!(target_of(&blank).unwrap(), "r-1");
        for bad in [
            &["worktree", "path"][..],
            &["worktree", "path", ""],
            &["worktree", "path", "wt/bead/issue/x"],
            &["worktree", "path", "--bead", "a b"],
            &["worktree", "path", "-x"],
        ] {
            let parsed = recognise_with(
                &bad.iter().map(|w| (*w).to_string()).collect::<Vec<_>>(),
                |_| true,
            );
            if let Ok(inv) = parsed {
                assert!(target_of(&inv).is_err(), "{bad:?}");
            }
        }
    }

    fn ctx(pairs: &[(&str, &str)]) -> Context {
        Context::new(Env::of(pairs), PathBuf::from("/"))
    }

    #[test]
    fn only_a_normalised_absolute_root_is_taken() {
        let ok = ctx(&[("BH_WORKTREES", "/data/wt")]);
        if cfg!(target_os = "linux") {
            assert_eq!(worktree_root(&ok), Ok("/data/wt"));
        } else {
            // Off Linux no root is taken: the payload weighs a macOS legacy root.
            assert!(worktree_root(&ok).is_err());
        }
        for bad in [
            "", "wt", "/", "/a/", "/a//b", "/a/./b", "/a/../b", "~/wt", "//a", "/a/.",
        ] {
            let c = ctx(&[("BH_WORKTREES", bad)]);
            assert!(worktree_root(&c).is_err(), "{bad:?}");
        }
        assert!(worktree_root(&ctx(&[])).is_err());
    }

    #[test]
    fn a_hive_entry_field_must_be_one_plain_segment() {
        let entry = json!({"provider": "github", "org": "a/b", "repo": "", "x": 1});
        assert_eq!(segment(&entry, "provider").unwrap(), "github");
        for key in ["org", "repo", "x", "missing"] {
            assert!(segment(&entry, key).is_err(), "{key}");
        }
        assert!(segment(&json!({"org": ".."}), "org").is_err());
    }
}
