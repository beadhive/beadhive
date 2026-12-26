//! `hive.context`: `bh hive context [--hook-json]` (bh-26q57x), the `SessionStart` hook's
//! registry-driven AGF steering payload. It mirrors `cli.hive_context`,
//! `hive.agf_context`, `identity.workspace_identity` and `registry.find_entry`:
//!
//! - The git toplevel of the working directory (`git rev-parse --show-toplevel`) must lie
//!   under the workspace root as `<root>/<provider>/<org>/.../<repo>`; otherwise Python
//!   prints nothing and exits 0 (so does a directory that is no git repository).
//! - The `(provider, org, repo)` triplet must name a `managed_repos` entry; otherwise the
//!   same silent exit 0.
//! - A registered hive prints the AGF hint body plus `This hive: prefix .., kind ..,
//!   footprint ..`, as text or, with `--hook-json`, as the `SessionStart` envelope.
//!
//! What the port decides, and what it hands to Python (it never guesses):
//!
//! - The workspace root is `$GIT_WORKSPACE` only. Without it Python resolves the root
//!   from `git_workspace` config, the internal `<BH_HOME>/ws` default or a populated
//!   legacy `~/workspace`; the port delegates, as it does for a `$GIT_WORKSPACE` with
//!   surrounding white space, a `~`, or a path that cannot be resolved.
//! - The command runs behind the root callback's setup gate
//!   (`cli_root._enforce_setup_gate`; `hive` is not in `_SETUP_GATE_ALLOW`), so it uses
//!   the same prelude as the bead verbs ([`work_read::prelude`]): the gate refuses, and
//!   Python words the refusal, unless `BH_SKIP_SETUP_CHECK` is a true token or
//!   `setup-state.json` says `setup: true`. Any other state delegates before a byte is
//!   printed.
//! - The config comes from `config::load_read` (inside that prelude): the host layer,
//!   else the effective config of a verified schema-2 entry held to the same strict
//!   subset (its `hq` section aside). An unknown config shape, the fleet layer without a
//!   verified entry or anything Python would warn about delegates there. Python swallows
//!   any failure of its own to stay silent; the port never converts a doubt into silence.
//! - `git` is spawned by bare name with the inherited environment. Python runs it through
//!   `run.run(check=False)` inside the `try` that makes every failure silent: a `git`
//!   that cannot be started (exit 127), that a signal ended or that exits non-zero is
//!   "not a repository", and a top level that is not UTF-8 raises in the decode; all four
//!   are the silent exit 0, here too. A `GIT_*` variable other than the few that change
//!   neither the repository git finds nor whether it records its runs delegates. No `bd`
//!   runs here.
//! - Every delegation that does not hang on `git`'s answer is made before `git` starts
//!   ([`settled_before_git`]), on a verified entry hit and off it: the text answer holds
//!   an em dash, so a locale that is not UTF-8 delegates there. What can still delegate
//!   after `git` is `git` overrunning its bound (the payload would wait for it; the
//!   `docs/NATIVE.md` residuals). That `git rev-parse --show-toplevel` is a read-only
//!   query, and the payload, handed the invocation, runs the same query in the same
//!   directory.
//! - A registry entry without a `kind` (or a `prefix`) is Python's `KeyError`, swallowed:
//!   the silent exit 0.

use std::path::Path;
use std::process::{Command, Stdio};
use std::time::Duration;

use serde_json::{json, Map, Value};

use super::work_read;
use crate::native::argv::Invocation;
use crate::native::{capture, Context, Finished, Handled};
use crate::wire::Dumps;

/// The `GIT_*` variables that do not change which repository git finds or what it prints
/// for `rev-parse --show-toplevel`. `GIT_WORKSPACE` is bh's own, read below.
pub(super) const GIT_VARS_ALLOWED: [&str; 5] = [
    "GIT_WORKSPACE",
    "GIT_CONFIG_GLOBAL",
    "GIT_CONFIG_SYSTEM",
    "GIT_TERMINAL_PROMPT",
    "GIT_PAGER",
];

/// `assets/AGF-hint.md` without its `<!--` marker lines, stripped (`hive.agf_context`).
/// The build compiles it in from the vendored asset (`build.rs`), the way it compiles the
/// operation catalog; `sync-crate-vendor.py --check` fails when the vendored copy drifts.
pub(crate) const AGF_HINT_BODY: &str = include_str!(concat!(env!("OUT_DIR"), "/agf_hint.txt"));

/// What `git rev-parse --show-toplevel` said.
#[derive(Debug, PartialEq, Eq)]
pub(crate) enum Toplevel {
    /// Exit 0: the (trimmed) toplevel.
    Path(String),
    /// Non-zero exit: not a repository, or git refused; Python treats both as "none".
    None,
}

/// The bound on the one `git` spawn; an overrun delegates.
const GIT_BOUND: Duration = Duration::from_mins(2);

/// Why `hive context` delegates under a locale that is not UTF-8.
const NOT_UTF8: &str =
    "a locale that is not UTF-8 (the hint holds an em dash; decided before git runs)";

/// Answers `bh hive context`, or delegates.
pub(crate) fn handle(invocation: &Invocation, ctx: &Context) -> Handled {
    handle_with(invocation, ctx, git_toplevel)
}

/// [`handle`] with the toplevel lookup handed in, so a unit test spawns nothing.
fn handle_with(
    invocation: &Invocation,
    ctx: &Context,
    toplevel: impl Fn(&Path) -> Result<Toplevel, &'static str>,
) -> Handled {
    let host = match work_read::prelude(invocation, ctx) {
        Ok(host) => host,
        Err(reason) => return Handled::Delegate(reason),
    };
    if ctx.env.has_other_git_var(&GIT_VARS_ALLOWED) || ctx.env.git_may_trace() {
        return Handled::Delegate("a GIT_* variable that changes what git finds or records");
    }
    let root = match workspace_root(&ctx.env) {
        Ok(root) => root,
        Err(reason) => return Handled::Delegate(reason),
    };
    if let Err(reason) = settled_before_git(ctx, invocation.flag("hook_json")) {
        return Handled::Delegate(reason);
    }
    let top = match toplevel(&ctx.cwd) {
        Ok(top) => top,
        Err(reason) => return Handled::Delegate(reason),
    };
    match answer(host.hives(), &root, &top, invocation.flag("hook_json")) {
        Ok(finished) if finished.stdout.is_ascii() || ctx.env.utf8_locale() => {
            Handled::Done(finished)
        }
        Ok(_) => Handled::Delegate("non-ASCII output under a non-UTF-8 locale"),
        Err(reason) => Handled::Delegate(reason),
    }
}

/// The delegations that do not hang on `git`'s answer, made before it runs: a locale
/// that is not UTF-8 for the text answer (the hint holds an em dash; the `--hook-json`
/// envelope escapes it). Delegating there is always safe; it only gives up a native
/// answer `git` might have allowed (an outcome that prints nothing).
fn settled_before_git(ctx: &Context, hook_json: bool) -> Result<(), &'static str> {
    if !hook_json && !ctx.env.utf8_locale() {
        return Err(NOT_UTF8);
    }
    Ok(())
}

/// The workspace root as `identity.workspace_root` resolves it from `$GIT_WORKSPACE`.
fn workspace_root(env: &crate::native::Env) -> Result<String, &'static str> {
    let raw = env
        .text("GIT_WORKSPACE")
        .map_err(|()| "a GIT_WORKSPACE that is not UTF-8")?
        .ok_or("no GIT_WORKSPACE: the root comes from config")?;
    if raw.trim() != raw || raw.starts_with('~') {
        return Err("a GIT_WORKSPACE Python would strip or expand");
    }
    let resolved =
        std::fs::canonicalize(raw).map_err(|_| "a GIT_WORKSPACE that cannot be resolved")?;
    resolved
        .to_str()
        .map(str::to_string)
        .ok_or("a workspace root that is not UTF-8")
}

/// `git rev-parse --show-toplevel` in `cwd`, under one bound: [`Toplevel::None`] for
/// every outcome Python reads as "not a repository" or swallows.
fn git_toplevel(cwd: &Path) -> Result<Toplevel, &'static str> {
    let out = match capture::capture(
        Command::new("git")
            .args(["rev-parse", "--show-toplevel"])
            .current_dir(cwd)
            .stdin(Stdio::null()),
        GIT_BOUND,
    ) {
        Ok(out) => out,
        Err(capture::NOT_FOUND | capture::NOT_STARTED) => return Ok(Toplevel::None),
        Err(reason) => return Err(reason),
    };
    if !out.status.success() {
        return Ok(Toplevel::None);
    }
    Ok(
        String::from_utf8(out.stdout).map_or(Toplevel::None, |text| {
            Toplevel::Path(text.trim().to_string())
        }),
    )
}

/// The `(provider, org, repo)` of `top` under `root` (`workspace_identity`).
fn identity<'a>(root: &str, top: &'a str) -> Option<(&'a str, &'a str, &'a str)> {
    let rest = top.strip_prefix(&format!("{root}/"))?;
    let parts: Vec<&str> = rest.split('/').collect();
    match (parts.first(), parts.get(1), parts.last()) {
        (Some(p), Some(o), Some(r)) if parts.len() >= 3 => Some((p, o, r)),
        _ => None,
    }
}

/// The delegation for a hive whose `kind` the ports do not name.
pub(super) const UNREAD_KIND: &str = "a hive kind the port does not interpret";

/// `registry.furnish_of` for a `kind` the ports name, `None` for any other: an entry
/// admits any string (`subset`), so an op that reads `kind` delegates on the rest. Forks
/// are among the rest (`docs/NATIVE.md`, audited sections).
pub(super) fn footprint_of(kind: &str) -> Option<&'static str> {
    match kind {
        "external" => Some("none"),
        "org-native" | "personal" | "prototype" | "hq" | "" => Some("full"),
        _ => None,
    }
}

/// The finished answer for a toplevel, or a refusal where Python's outcome is not
/// certain.
pub(crate) fn answer(
    hives: &[Value],
    root: &str,
    top: &Toplevel,
    hook_json: bool,
) -> Result<Finished, &'static str> {
    let silent = Finished::default();
    let Toplevel::Path(top) = top else {
        return Ok(silent);
    };
    let Some((provider, org, repo)) = identity(root, top) else {
        return Ok(silent);
    };
    let field =
        |entry: &Value, key: &str| entry.get(key).and_then(Value::as_str).map(str::to_string);
    let Some(entry) = hives.iter().find(|e| {
        field(e, "provider").as_deref() == Some(provider)
            && field(e, "org").as_deref() == Some(org)
            && field(e, "repo").as_deref() == Some(repo)
    }) else {
        return Ok(silent);
    };
    // `entry['prefix']` and `entry['kind']`: a missing one is a `KeyError`, swallowed.
    let (Some(prefix), Some(kind)) = (field(entry, "prefix"), field(entry, "kind")) else {
        return Ok(silent);
    };
    let implied = footprint_of(&kind).ok_or(UNREAD_KIND)?;
    // `registry.furnish_of`: the entry's own footprint, else inferred from its kind.
    let furnish = field(entry, "furnish")
        .filter(|value| !value.is_empty())
        .unwrap_or_else(|| implied.into());
    let text = format!(
        "{AGF_HINT_BODY}\n\nThis hive: prefix `{prefix}`, kind `{kind}`, footprint `{furnish}`."
    );
    let stdout = if hook_json {
        let mut inner = Map::new();
        inner.insert("hookEventName".into(), json!("SessionStart"));
        inner.insert("additionalContext".into(), Value::String(text));
        let mut outer = Map::new();
        outer.insert("hookSpecificOutput".into(), Value::Object(inner));
        let dumped = Dumps::COMPACT
            .dumps(&Value::Object(outer))
            .map_err(|_| "a payload json.dumps would write differently")?;
        format!("{dumped}\n")
    } else {
        format!("{text}\n")
    };
    Ok(Finished {
        stdout: stdout.into_bytes(),
        ..Finished::default()
    })
}

#[cfg(test)]
mod tests {
    #![allow(clippy::unwrap_used, clippy::expect_used, clippy::panic)]

    use super::*;
    use crate::native::Env;

    fn host(kind: Option<&str>) -> Vec<Value> {
        let mut entry = json!({"provider": "github", "org": "o", "repo": "r", "prefix": "xy"});
        if let (Some(kind), Some(map)) = (kind, entry.as_object_mut()) {
            map.insert("kind".into(), json!(kind));
        }
        vec![entry]
    }

    fn path(p: &str) -> Toplevel {
        Toplevel::Path(p.to_string())
    }

    fn out(f: &Finished) -> String {
        String::from_utf8(f.stdout.clone()).unwrap()
    }

    #[test]
    fn a_registered_hive_prints_text_and_the_envelope() {
        let h = host(Some("personal"));
        let text = out(&answer(&h, "/w", &path("/w/github/o/r"), false).unwrap());
        assert!(text.starts_with("## AGF — Agentic Git Flow\n"));
        assert!(text.ends_with("\n\nThis hive: prefix `xy`, kind `personal`, footprint `full`.\n"));
        let json = out(&answer(&h, "/w", &path("/w/github/o/r"), true).unwrap());
        assert!(json.starts_with("{\"hookSpecificOutput\": {\"hookEventName\": \"SessionStart\", \"additionalContext\": \"## AGF \\u2014 Agentic"));
        assert!(json.ends_with("footprint `full`.\"}}\n"));
    }

    #[test]
    fn the_footprint_is_the_entrys_own_else_the_kinds() {
        let footprint = |kind: &str, furnish: Option<&str>| {
            let mut h = host(Some(kind));
            if let (Some(value), Some(map)) =
                (furnish, h.first_mut().and_then(Value::as_object_mut))
            {
                map.insert("furnish".into(), json!(value));
            }
            let text = out(&answer(&h, "/w", &path("/w/github/o/r"), false).unwrap());
            text.rsplit_once("footprint `")
                .map(|(_, tail)| tail.trim_end_matches("`.\n").to_string())
                .unwrap()
        };
        assert_eq!(footprint("external", None), "none");
        for kind in ["org-native", "personal", "prototype", "hq", ""] {
            assert_eq!(footprint(kind, None), "full", "{kind:?}");
        }
        assert_eq!(footprint("external", Some("full")), "full");
        assert_eq!(footprint("personal", Some("none")), "none");
    }

    /// A fork and an invented kind are the payload's, with or without a `furnish`.
    #[test]
    fn a_kind_the_port_does_not_name_delegates() {
        for kind in ["fork", "spoon", "External"] {
            for furnish in [None, Some("full"), Some("none")] {
                let mut h = host(Some(kind));
                if let (Some(value), Some(map)) =
                    (furnish, h.first_mut().and_then(Value::as_object_mut))
                {
                    map.insert("furnish".into(), json!(value));
                }
                assert!(
                    matches!(
                        answer(&h, "/w", &path("/w/github/o/r"), false),
                        Err(UNREAD_KIND)
                    ),
                    "{kind:?} {furnish:?}"
                );
            }
        }
    }

    #[test]
    fn external_kind_has_no_footprint() {
        let h = host(Some("external"));
        let text = out(&answer(&h, "/w", &path("/w/github/o/r"), false).unwrap());
        assert!(text.ends_with("footprint `none`.\n"));
    }

    #[test]
    fn outside_a_hive_is_silent() {
        let h = host(Some("personal"));
        for top in [
            Toplevel::None,
            path("/elsewhere/github/o/r"),
            path("/w/github/o"),
            path("/w/github/o/other"),
            path("/w/gitlab/o/r"),
            path("/wx/github/o/r"),
        ] {
            assert_eq!(
                answer(&h, "/w", &top, true).unwrap(),
                Finished::default(),
                "{top:?}"
            );
        }
        // A nested checkout takes provider, org and the last segment.
        assert!(!answer(&h, "/w", &path("/w/github/o/deep/er/r"), true)
            .unwrap()
            .stdout
            .is_empty());
    }

    #[test]
    fn an_entry_without_a_kind_is_silent() {
        let h = host(None);
        assert_eq!(
            answer(&h, "/w", &path("/w/github/o/r"), true).unwrap(),
            Finished::default()
        );
        // Unregistered stays silent even then.
        assert!(answer(&h, "/w", &path("/w/github/o/z"), true)
            .unwrap()
            .stdout
            .is_empty());
    }

    #[test]
    fn the_root_comes_from_git_workspace_alone() {
        let root = workspace_root(&Env::of(&[]));
        assert_eq!(
            root.unwrap_err(),
            "no GIT_WORKSPACE: the root comes from config"
        );
        for bad in ["~/w", " /tmp", "/tmp ", "/definitely/not/there"] {
            assert!(
                workspace_root(&Env::of(&[("GIT_WORKSPACE", bad)])).is_err(),
                "{bad:?}"
            );
        }
        assert_eq!(
            workspace_root(&Env::of(&[("GIT_WORKSPACE", "/")])).unwrap(),
            "/"
        );
    }

    #[test]
    fn a_git_variable_that_changes_the_repository_delegates() {
        let env = Env::of(&[("GIT_WORKSPACE", "/w"), ("GIT_CONFIG_GLOBAL", "/g")]);
        assert!(!env.has_other_git_var(&GIT_VARS_ALLOWED));
        for name in ["GIT_DIR", "GIT_WORK_TREE", "GIT_CEILING_DIRECTORIES"] {
            assert!(
                Env::of(&[(name, "x")]).has_other_git_var(&GIT_VARS_ALLOWED),
                "{name}"
            );
        }
    }

    // ---- the whole handler, over a throwaway world -------------------------------------

    use std::fs;
    use std::path::PathBuf;

    use crate::native::argv::recognise_with;

    const CONFIG: &str =
        "schema_version: 1\nmanaged_repos:\n  - provider: github\n    org: o\n    \
                          repo: r\n    prefix: xy\n    kind: personal\n";

    struct World {
        root: PathBuf,
    }

    impl World {
        fn new(name: &str, config: &str) -> Self {
            let root =
                std::env::temp_dir().join(format!("bh-native-ctx-{name}-{}", std::process::id()));
            let _ = fs::remove_dir_all(&root);
            for d in ["home", "bh", "ws/github/o/r", "ws/github/o/z", "outside"] {
                fs::create_dir_all(root.join(d)).unwrap();
            }
            fs::write(root.join("bh/config.yaml"), config).unwrap();
            // The setup gate passes by default; its own test varies the cache.
            fs::write(root.join("bh/setup-state.json"), "{\"setup\": true}").unwrap();
            let root = fs::canonicalize(root).unwrap();
            Self { root }
        }

        fn env(&self, extra: &[(&str, &str)]) -> Env {
            let p = |d: &str| self.root.join(d).to_str().unwrap().to_string();
            let mut pairs = vec![
                ("HOME".to_string(), p("home")),
                ("BH_HOME".to_string(), p("bh")),
                ("GIT_WORKSPACE".to_string(), p("ws")),
                ("GIT_CONFIG_GLOBAL".to_string(), "/dev/null".to_string()),
                ("GIT_CONFIG_SYSTEM".to_string(), "/dev/null".to_string()),
                ("LANG".to_string(), "C.UTF-8".to_string()),
            ];
            for (k, v) in extra {
                pairs.retain(|(name, _)| name != k);
                pairs.push(((*k).to_string(), (*v).to_string()));
            }
            let refs: Vec<(&str, &str)> = pairs
                .iter()
                .map(|(k, v)| (k.as_str(), v.as_str()))
                .collect();
            Env::of(&refs)
        }

        fn run(&self, cwd: &str, env: Env, hook_json: bool) -> Handled {
            let words: Vec<String> = if hook_json {
                vec!["hive".into(), "context".into(), "--hook-json".into()]
            } else {
                vec!["hive".into(), "context".into()]
            };
            let invocation = recognise_with(&words, |_| true).unwrap();
            let ctx = Context::new(env, self.root.join(cwd));
            // No process is spawned: `ws/github/o/<repo>` stand for repository roots, any
            // other directory for "not a repository".
            let top = |dir: &Path| -> Result<Toplevel, &'static str> {
                let under = dir.strip_prefix(&self.root).ok().and_then(Path::to_str);
                Ok(match under {
                    Some(d) if d.starts_with("ws/github/") && d.matches('/').count() == 3 => {
                        Toplevel::Path(dir.to_str().unwrap().to_string())
                    }
                    _ => Toplevel::None,
                })
            };
            handle_with(&invocation, &ctx, top)
        }
    }

    impl Drop for World {
        fn drop(&mut self) {
            let _ = fs::remove_dir_all(&self.root);
        }
    }

    fn done(h: Handled) -> Finished {
        match h {
            Handled::Done(f) => f,
            Handled::Delegate(why) => panic!("delegated: {why}"),
        }
    }

    fn delegated(h: &Handled) -> bool {
        matches!(h, Handled::Delegate(_))
    }

    #[test]
    fn a_registered_checkout_is_answered_and_an_unregistered_or_foreign_one_is_silent() {
        let w = World::new("answer", CONFIG);
        let got = done(w.run("ws/github/o/r", w.env(&[]), true));
        assert!(out(&got).contains("This hive: prefix `xy`, kind `personal`, footprint `full`."));
        assert_eq!(got.code, 0);
        // A repo under the root that no entry names, and a directory outside any repo.
        for cwd in ["ws/github/o/z", "outside", "ws"] {
            assert_eq!(
                done(w.run(cwd, w.env(&[]), true)),
                Finished::default(),
                "{cwd}"
            );
        }
    }

    #[test]
    fn the_fleet_layer_and_odd_registries_delegate() {
        let w = World::new("fleet", CONFIG);
        // An HQ checkout exists, so the signed fleet layer may take part.
        fs::create_dir_all(w.root.join("bh/hq")).unwrap();
        assert!(delegated(&w.run("ws/github/o/r", w.env(&[]), true)));
        fs::remove_dir_all(w.root.join("bh/hq")).unwrap();
        assert!(!delegated(&w.run("ws/github/o/r", w.env(&[]), true)));
        // A registry entry the native subset does not admit (an unknown key; a missing
        // prefix; a fork kind; no config at all).
        for config in [
            "schema_version: 1\nmanaged_repos:\n  - provider: github\n    org: o\n    repo: r\n    \
             prefix: xy\n    kind: personal\n    furnish: none\n",
            "schema_version: 1\nmanaged_repos:\n  - provider: github\n    org: o\n    repo: r\n",
            "schema_version: 1\nmanaged_repos:\n  - provider: github\n    org: o\n    repo: r\n    \
             prefix: xy\n    kind: fork\n",
            "schema_version: 1\nmanaged_repos: nope\n",
        ] {
            fs::write(w.root.join("bh/config.yaml"), config).unwrap();
            assert!(delegated(&w.run("ws/github/o/r", w.env(&[]), true)), "{config}");
            // Even from outside a hive: Python's startup would have spoken or refused.
            assert!(delegated(&w.run("outside", w.env(&[]), true)), "{config}");
        }
        fs::remove_file(w.root.join("bh/config.yaml")).unwrap();
        assert!(delegated(&w.run("ws/github/o/r", w.env(&[]), true)));
    }

    #[test]
    fn the_setup_gate_decides_before_anything_is_printed() {
        let w = World::new("gate", CONFIG);
        let cache = w.root.join("bh/setup-state.json");
        for cwd in ["ws/github/o/r", "outside"] {
            for hook in [false, true] {
                // setup: true answers (silently outside a hive).
                assert!(!delegated(&w.run(cwd, w.env(&[]), hook)), "{cwd}");
                // setup: false, or BH_SKIP_SETUP_CHECK=0, delegates.
                fs::write(&cache, "{\"setup\": false}").unwrap();
                assert!(delegated(&w.run(cwd, w.env(&[]), hook)), "{cwd} false");
                assert!(delegated(&w.run(
                    cwd,
                    w.env(&[("BH_SKIP_SETUP_CHECK", "0")]),
                    hook
                )));
                // The skip flag opens the gate over a false cache.
                assert!(!delegated(&w.run(
                    cwd,
                    w.env(&[("BH_SKIP_SETUP_CHECK", "1")]),
                    hook
                )));
                // No cache at all delegates, with or without the flag set to 0.
                fs::remove_file(&cache).unwrap();
                assert!(delegated(&w.run(cwd, w.env(&[]), hook)), "{cwd} none");
                assert!(delegated(&w.run(
                    cwd,
                    w.env(&[("BH_SKIP_SETUP_CHECK", "0")]),
                    hook
                )));
                fs::write(&cache, "{\"setup\": true}").unwrap();
            }
        }
    }

    #[test]
    fn a_registered_entry_without_a_kind_is_silent_as_pythons_swallowed_key_error() {
        let w = World::new(
            "nokind",
            "schema_version: 1\nmanaged_repos:\n  - provider: github\n    \
                                      org: o\n    repo: r\n    prefix: xy\n",
        );
        assert_eq!(
            done(w.run("ws/github/o/r", w.env(&[]), false)),
            Finished::default()
        );
        assert_eq!(
            done(w.run("ws/github/o/z", w.env(&[]), false)),
            Finished::default()
        );
    }

    #[test]
    fn what_the_port_cannot_see_delegates() {
        let w = World::new("doubt", CONFIG);
        let cwd = "ws/github/o/r";
        // No GIT_WORKSPACE: the root would come from config.
        let env = Env::of(&[
            ("HOME", w.root.join("home").to_str().unwrap()),
            ("BH_HOME", w.root.join("bh").to_str().unwrap()),
        ]);
        assert!(delegated(&w.run(cwd, env, true)));
        // A GIT_* variable that moves git's repository; a non-UTF-8 locale.
        let git_dir = w.root.join("outside");
        assert!(delegated(&w.run(
            cwd,
            w.env(&[("GIT_DIR", git_dir.to_str().unwrap())]),
            true
        )));
        let latin1 = w.env(&[("LANG", "en_US.ISO-8859-1")]);
        assert!(delegated(&w.run(cwd, latin1, false)));
        // The hook envelope is pure ASCII, so the locale does not matter there.
        let latin1 = w.env(&[("LANG", "en_US.ISO-8859-1")]);
        assert!(!delegated(&w.run(cwd, latin1, true)));
        // A BH_* variable the ports do not implement.
        assert!(delegated(&w.run(cwd, w.env(&[("BH_TRACE", "1")]), true)));
    }

    #[test]
    fn what_git_cannot_change_delegates_before_git_runs() {
        let ctx = |lang: &str| Context::new(Env::of(&[("LANG", lang)]), PathBuf::from("/"));
        let (utf8, latin1) = (ctx("C.UTF-8"), ctx("en_US.ISO-8859-1"));
        assert_eq!(settled_before_git(&utf8, false), Ok(()));
        assert_eq!(settled_before_git(&latin1, false), Err(NOT_UTF8));
        // The envelope is ASCII under any locale.
        assert_eq!(settled_before_git(&latin1, true), Ok(()));
        // Off a hit too: the toplevel lookup is never asked.
        let w = World::new("before", CONFIG);
        let words = vec!["hive".to_string(), "context".to_string()];
        let invocation = recognise_with(&words, |_| true).unwrap();
        let ctx = Context::new(
            w.env(&[("LANG", "en_US.ISO-8859-1")]),
            w.root.join("ws/github/o/r"),
        );
        let asked = std::cell::Cell::new(false);
        let decided = handle_with(&invocation, &ctx, |_| {
            asked.set(true);
            Ok(Toplevel::None)
        });
        assert_eq!(decided, Handled::Delegate(NOT_UTF8));
        assert!(!asked.get());
        // A tracing variable delegates before git as well.
        let ctx = Context::new(
            w.env(&[("GIT_TRACE2_EVENT", "/x")]),
            w.root.join("ws/github/o/r"),
        );
        assert!(delegated(&handle_with(&invocation, &ctx, |_| {
            asked.set(true);
            Ok(Toplevel::None)
        })));
        assert!(!asked.get());
    }

    #[test]
    fn bh_native_zero_forces_python_even_for_a_registered_hive() {
        let w = World::new("off", CONFIG);
        let words = vec!["hive".to_string(), "context".to_string()];
        let invocation = recognise_with(&words, |_| true).unwrap();
        assert_eq!(invocation.operation.name, "hive.context");
        // `decide` is the layer that honours BH_NATIVE and answers before any handler
        // runs, so the check is on the switch itself.
        let ctx = Context::new(w.env(&[("BH_NATIVE", "0")]), w.root.join("ws/github/o/r"));
        let decided =
            crate::native::decide(&["hive", "context"].map(std::ffi::OsString::from), &ctx);
        assert_eq!(
            decided,
            Handled::Delegate("BH_NATIVE forces the Python payload")
        );
    }
}
