//! Recognise an invocation (ADR Decision 4): the argv walks the compiled-in command tree
//! to exactly one operation, that operation is native-owned, and the rest parses
//! completely, the way Click would parse it, through the INTERIM parameter overlay
//! ([`super::overlay`]). Anything else is "not recognised" and the shim delegates: help
//! tokens, `--`, a root option, an unknown word or flag, a missing or surplus argument, a
//! repeated option, a value that looks like a flag, and every Click corner this parser
//! does not reproduce. It never reports a usage error itself; Python does.
//!
//! The one root option it reads is the hive routing (`cli_root._root`'s `-a`/`--all` and
//! `--hive <hive>`, bh-huzz9g), and only once, first, in front of an operation that
//! routes ([`ROUTED`]): Python's root callback refuses routing on every other verb, and
//! that refusal stays Python's. Two routing options, a routing option with anything else
//! in front of the command, an empty hive (which Python reads as no routing) and a hive
//! that looks like a flag are not recognised.

use std::collections::BTreeMap;

use super::overlay::{self, CommandSpec, Kind};
use crate::catalog::{self, Operation};

/// Tokens that send any invocation to the full Python tree.
const HELP: [&str; 2] = ["--help", "-h"];

/// A parameter's parsed value.
#[derive(Debug, Clone, PartialEq, Eq)]
pub(crate) enum Given {
    /// An argument's or a single-valued option's value.
    Text(String),
    /// A flag's value.
    Flag(bool),
    /// A repeatable option's values, in order.
    Many(Vec<String>),
}

/// The operations the root callback lets the hive routing reach (`bd`; `git` is not
/// native).
const ROUTED: [&str; 1] = ["bd"];

/// The root callback's hive routing (`cli_root._resolve_hive_routing_mode`).
#[derive(Debug, Clone, Default, PartialEq, Eq)]
pub(crate) enum Routing {
    /// No routing option: the current directory.
    #[default]
    Cwd,
    /// `--hive <hive>`: the one hive the registry resolves the value to.
    Hive(String),
    /// `-a` / `--all`: every registered hive.
    All,
}

/// A leading hive routing option and the words after it; `Routing::Cwd` and all of
/// `args` when the first word is not one. Only the spellings Click reads exactly so
/// (it never abbreviates a long option): `-a`, `--all`, `--hive <hive>`, `--hive=<hive>`.
pub(crate) fn routing(args: &[String]) -> Result<(Routing, &[String]), NotRecognised> {
    let hive = |value: &str| {
        if value.is_empty() || value.starts_with('-') {
            Err("an empty hive, or one that looks like a flag")
        } else {
            Ok(Routing::Hive(value.to_string()))
        }
    };
    match args {
        [flag, rest @ ..] if flag == "-a" || flag == "--all" => Ok((Routing::All, rest)),
        [flag, value, rest @ ..] if flag == "--hive" => Ok((hive(value)?, rest)),
        [flag] if flag == "--hive" => Err("`--hive` without its value"),
        [flag, rest @ ..] if flag.starts_with("--hive=") => {
            Ok((hive(flag.get("--hive=".len()..).unwrap_or_default())?, rest))
        }
        _ => Ok((Routing::Cwd, args)),
    }
}

/// A recognised invocation.
#[derive(Debug)]
pub(crate) struct Invocation {
    /// The command path it named (`config get`, or an alias such as `wt path`).
    pub(crate) path: &'static str,
    /// The operation the path runs.
    pub(crate) operation: &'static Operation,
    /// The parameters given, by CLI parameter name. A parameter not given is absent.
    pub(crate) values: BTreeMap<&'static str, Given>,
    /// Extra words and unknown options, in order, for a command that passes them on.
    #[allow(dead_code)] // the first readers are sibling ports (bd, work.issue/list/ready)
    pub(crate) extras: Vec<String>,
    /// The hive routing in front of the command ([`Routing::Cwd`] without one).
    pub(crate) routing: Routing,
    /// The whole argv after the program name, as given: what Python's startup scans for
    /// `--json`, `--dry-run` and the like (`sys.argv[1:]`).
    pub(crate) argv: Vec<String>,
}

impl Invocation {
    /// The top-level command word Python's root callback sees (`ctx.invoked_subcommand`):
    /// `config` for `config get`, `wt` for `wt path`.
    pub(crate) fn verb(&self) -> &'static str {
        self.path.split(' ').next().unwrap_or_default()
    }

    /// The text value of `name`, when given.
    pub(crate) fn text(&self, name: &str) -> Option<&str> {
        match self.values.get(name) {
            Some(Given::Text(value)) => Some(value),
            _ => None,
        }
    }

    /// Whether the flag `name` was given as `true`.
    #[allow(dead_code)] // the first reader is a sibling port (config.set, hive.context)
    pub(crate) fn flag(&self, name: &str) -> bool {
        matches!(self.values.get(name), Some(Given::Flag(true)))
    }
}

/// Why an argv is not recognised (the shim then delegates); for tests and diagnostics.
pub(crate) type NotRecognised = &'static str;

/// Recognises `args` (the argv after the program name) for a native-owned operation.
pub(crate) fn recognise(args: &[String]) -> Result<Invocation, NotRecognised> {
    recognise_with(args, catalog::is_native_owned)
}

/// [`recognise`] with the ownership test injected, so the parser is testable before any
/// operation is owned.
pub(crate) fn recognise_with(
    args: &[String],
    owned: impl Fn(&str) -> bool,
) -> Result<Invocation, NotRecognised> {
    let all = args;
    if args.iter().any(|a| HELP.contains(&a.as_str())) {
        return Err("a help token");
    }
    if args.iter().any(|a| a == "--") {
        return Err("`--`");
    }
    let (routing, args) = routing(args)?;
    if args.first().is_none_or(|a| a.starts_with('-')) {
        return Err("no command word, or a root option");
    }
    let (node, consumed) = catalog::tree().walk(args);
    let Some(target) = node.target else {
        return Err("not a command of the tree");
    };
    let operation = target.operation;
    if routing != Routing::Cwd && !ROUTED.contains(&operation.name) {
        return Err("hive routing on a verb the root callback refuses it for");
    }
    if !owned(operation.name) {
        return Err("not native-owned");
    }
    let Some(spec) = overlay::spec(node.path) else {
        return Err("no overlay entry for the command");
    };
    let rest = args.get(consumed..).unwrap_or_default();
    let (values, extras) = parse(spec, rest)?;
    Ok(Invocation {
        path: node.path,
        operation,
        values,
        extras,
        routing,
        argv: all.to_vec(),
    })
}

type Parsed = (BTreeMap<&'static str, Given>, Vec<String>);

/// Parses a command's tokens as Click's `OptionParser` would, or says why it will not.
fn parse(spec: &'static CommandSpec, tokens: &[String]) -> Result<Parsed, NotRecognised> {
    let mut values: BTreeMap<&'static str, Given> = BTreeMap::new();
    // Click's `largs`: positional words and (with `ignore_unknown_options`) unknown options,
    // in order. The declared arguments are taken from its front.
    let mut largs: Vec<String> = Vec::new();
    let mut tokens = tokens.iter();
    while let Some(token) = tokens.next() {
        if token == "-" {
            return Err("a lone `-`");
        }
        if !token.starts_with('-') {
            largs.push(token.clone());
            continue;
        }
        let (name, inline) = match token.split_once('=') {
            Some((name, value)) if token.starts_with("--") => (name, Some(value)),
            _ => (token.as_str(), None),
        };
        if !token.starts_with("--") && token.len() > 2 && spec.has_short_options() {
            // Click splits `-abc` into `-a -b -c`; this parser does not.
            return Err("combined short options");
        }
        let Some((param, secondary)) = spec.option(name) else {
            if !token.starts_with("--") && inline.is_none() && token.contains('=') {
                return Err("a short option with `=`");
            }
            if spec.ignore_unknown_options {
                largs.push(token.clone());
                continue;
            }
            return Err("an unknown option");
        };
        match param.kind {
            Kind::Flag => {
                if inline.is_some() {
                    return Err("a value given to a flag");
                }
                if values.insert(param.name, Given::Flag(!secondary)).is_some() {
                    return Err("a repeated flag");
                }
            }
            Kind::Option { multiple } => {
                let value = match inline {
                    Some(value) => value.to_string(),
                    None => tokens.next().ok_or("an option without its value")?.clone(),
                };
                if value.starts_with('-') {
                    return Err("an option value that looks like a flag");
                }
                if multiple {
                    match values
                        .entry(param.name)
                        .or_insert_with(|| Given::Many(Vec::new()))
                    {
                        Given::Many(all) => all.push(value),
                        _ => return Err("a repeated option"),
                    }
                } else if values.insert(param.name, Given::Text(value)).is_some() {
                    return Err("a repeated option");
                }
            }
            Kind::Argument { .. } => return Err("an argument spelled as an option"),
        }
    }
    let mut largs = largs.into_iter();
    for param in spec.arguments() {
        match largs.next() {
            Some(value) if value.starts_with('-') => {
                return Err("an unknown option where an argument belongs")
            }
            Some(value) => {
                values.insert(param.name, Given::Text(value));
            }
            None if matches!(param.kind, Kind::Argument { required: true }) => {
                return Err("a missing argument");
            }
            None => {}
        }
    }
    let extras: Vec<String> = largs.collect();
    if !extras.is_empty() && !spec.allow_extra_args {
        return Err("an extra argument");
    }
    Ok((values, extras))
}

#[cfg(test)]
mod tests {
    #![allow(clippy::unwrap_used, clippy::expect_used, clippy::panic)]

    use super::*;

    fn argv(words: &[&str]) -> Vec<String> {
        words.iter().map(|w| (*w).to_string()).collect()
    }

    fn all(_: &str) -> bool {
        true
    }

    fn ok(words: &[&str]) -> Invocation {
        recognise_with(&argv(words), all).unwrap()
    }

    fn no(words: &[&str]) -> NotRecognised {
        recognise_with(&argv(words), all).unwrap_err()
    }

    #[test]
    fn a_full_parse_names_the_operation_and_its_values() {
        let inv = ok(&["config", "get", "--scope", "host", "work.x"]);
        assert_eq!(inv.path, "config get");
        assert_eq!(inv.operation.name, "config.get");
        assert_eq!(inv.text("key"), Some("work.x"));
        assert_eq!(inv.text("scope"), Some("host"));
        assert_eq!(inv.text("hive"), None);
        let inv = ok(&["config", "get", "k", "--hive=fx"]);
        assert_eq!(inv.text("hive"), Some("fx"));
        assert_eq!(
            ok(&["config", "get", "k", "--scope="]).text("scope"),
            Some("")
        );
    }

    #[test]
    fn flags_repeatables_aliases_and_extras() {
        let inv = ok(&["config", "set", "k", "v", "--json"]);
        assert!(inv.flag("as_json"));
        let inv = ok(&["work", "show", "b", "--view", "log", "--view=diff"]);
        assert_eq!(
            inv.values.get("view"),
            Some(&Given::Many(vec!["log".into(), "diff".into()]))
        );
        assert_eq!(ok(&["wt", "path", "x"]).operation.name, "worktree.path");
        let inv = ok(&["work", "list", "--status", "open", "-n", "5"]);
        assert_eq!(inv.extras, argv(&["--status", "open", "-n", "5"]));
        let inv = ok(&["bd", "show", "fx-1", "--json"]);
        assert_eq!(inv.extras, argv(&["show", "fx-1", "--json"]));
    }

    #[test]
    fn everything_unusual_is_not_recognised() {
        for words in [
            &["config", "get", "k", "--help"][..],
            &["config", "get", "-h"],
            &["config", "get", "--", "k"],
            &["--hive", "x", "config", "get", "k"],
            &[],
            &["config"],
            &["config", "frobnicate"],
            &["config", "get"],
            &["config", "get", "a", "b"],
            &["config", "get", "k", "--nope"],
            &["config", "get", "k", "--scope"],
            &["config", "get", "k", "--scope", "--hive"],
            &["config", "get", "k", "--scope", "a", "--scope", "b"],
            &["config", "set", "k", "v", "--json=1"],
            &["config", "get", "-"],
            &["work", "issue", "--status", "x"],
            &["config", "get", "k", "-x=1"],
        ] {
            assert!(recognise_with(&argv(words), all).is_err(), "{words:?}");
        }
        assert_eq!(no(&["config", "get", "k", "--json"]), "an unknown option");
    }

    #[test]
    fn one_leading_hive_routing_option_is_read_for_bd_only() {
        for (words, want) in [
            (
                &["--hive", "fx", "bd", "show", "x"][..],
                Routing::Hive("fx".into()),
            ),
            (
                &["--hive=g/o/r", "bd", "list"],
                Routing::Hive("g/o/r".into()),
            ),
            (&["-a", "bd", "list"], Routing::All),
            (&["--all", "bd", "list", "--all"], Routing::All),
            (&["bd", "list", "-a"], Routing::Cwd),
        ] {
            let inv = ok(words);
            assert_eq!(inv.routing, want, "{words:?}");
            assert_eq!(inv.operation.name, "bd", "{words:?}");
        }
        assert_eq!(
            ok(&["--hive", "fx", "bd", "show", "x", "--json"]).extras,
            argv(&["show", "x", "--json"])
        );
        for words in [
            &["--hive", "fx", "config", "get", "k"][..],
            &["-a", "work", "list"],
            &["--hive", "fx", "--hive", "fy", "bd", "list"],
            &["-a", "--hive", "fx", "bd", "list"],
            &["--hive", "fx", "-a", "bd", "list"],
            &["-a", "-a", "bd", "list"],
            &["--hive", "", "bd", "list"],
            &["--hive=", "bd", "list"],
            &["--hive", "-a", "bd", "list"],
            &["--hive"],
            &["-a"],
            &["-aV", "bd", "list"],
            &["--hiv", "fx", "bd", "list"],
            // `-r` is not a hive option (removed in bh-2l1m.5; bd 1.3.4 reads it as --reverse).
            &["-r", "fx", "bd", "list"],
            &["--version", "--hive", "fx", "bd", "list"],
            &["--hive", "fx", "bd", "list", "--help"],
            &["--hive", "fx", "bd", "--", "list"],
        ] {
            assert!(recognise_with(&argv(words), all).is_err(), "{words:?}");
        }
        assert_eq!(
            no(&["--hive", "fx", "config", "get", "k"]),
            "hive routing on a verb the root callback refuses it for"
        );
        assert_eq!(ok(&["config", "get", "k"]).routing, Routing::Cwd);
    }

    #[test]
    fn an_operation_that_is_not_owned_is_not_recognised() {
        let err = recognise_with(&argv(&["config", "get", "k"]), |_| false).unwrap_err();
        assert_eq!(err, "not native-owned");
        // A command outside the overlay, even if it were owned.
        assert!(recognise_with(&argv(&["work", "claim", "b"]), all).is_err());
    }
}
