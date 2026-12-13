//! INTERIM: the CLI parameter overlay for the M3 operations.
//!
//! **Delete this file when a catalog-format wire release carries each CLI parameter's
//! kind and flag spellings.** Catalog format 1 names a command's CLI parameters and the
//! operation parameters they bind (`catalog::CliParameter`), but not whether a parameter
//! is positional or an option, nor how its flag is spelled (`catalog.rs`, "Arguments and
//! flags"). Until it does, this table says it for the commands of the M3 operations
//! (operator decision 2026-12-12, M3 interim rules), and nothing else uses it.
//!
//! It cannot drift: `tests/overlay_drift.rs` compares it, both ways, with Typer's own
//! tree (`tests/fixtures/typer-tree.json`, which `tests/test_cli_help_content.py` keeps
//! equal to the live CLI) and with the compiled-in catalog (each flag binds a `boolean`
//! operation parameter, each repeatable option an `array` one, each required argument a
//! required one). The shim never reads the fixture: this table is the whole of what it
//! knows at run time.
//!
//! Every M3 command is here now, ported or not, so a sibling port never edits this file.

/// What a CLI parameter is.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Kind {
    /// A positional argument (`nargs=1`).
    Argument {
        /// It must be given (Click reports a usage error otherwise).
        required: bool,
    },
    /// An option that takes one value.
    Option {
        /// It may be given more than once, each value kept (Click `multiple=True`).
        multiple: bool,
    },
    /// A boolean flag: present is `true`; a secondary spelling, if any, is `false`.
    Flag,
}

/// One CLI parameter of a command, in Typer's order.
#[derive(Debug)]
pub struct Param {
    /// The CLI function's parameter name (Typer's `name`).
    pub name: &'static str,
    /// What it is.
    pub kind: Kind,
    /// Its spellings, in Typer's order (`opts`; empty for an argument).
    pub opts: &'static [&'static str],
    /// Its secondary (negative) spellings (`secondary_opts`).
    pub secondary_opts: &'static [&'static str],
    /// Hidden from help.
    pub hidden: bool,
}

/// One command path (an operation's own or an alias).
#[derive(Debug)]
pub struct CommandSpec {
    /// The words after `bh`, for example `config get`.
    pub path: &'static str,
    /// Its parameters, in Typer's order.
    pub params: &'static [Param],
    /// Click's `allow_extra_args`: extra positional words are kept, not refused.
    pub allow_extra_args: bool,
    /// Click's `ignore_unknown_options`: unknown options are kept, not refused.
    pub ignore_unknown_options: bool,
}

impl CommandSpec {
    /// The parameter spelled `opt` (primary or secondary), and whether the spelling was a
    /// secondary one.
    #[must_use]
    pub fn option(&self, opt: &str) -> Option<(&'static Param, bool)> {
        self.params.iter().find_map(|p| {
            if p.opts.contains(&opt) {
                Some((p, false))
            } else if p.secondary_opts.contains(&opt) {
                Some((p, true))
            } else {
                None
            }
        })
    }

    /// Whether any parameter has a short (`-x`) spelling.
    #[must_use]
    pub fn has_short_options(&self) -> bool {
        self.params
            .iter()
            .flat_map(|p| p.opts.iter().chain(p.secondary_opts))
            .any(|o| !o.starts_with("--"))
    }

    /// The positional arguments, in order.
    pub fn arguments(&self) -> impl Iterator<Item = &'static Param> {
        self.params
            .iter()
            .filter(|p| matches!(p.kind, Kind::Argument { .. }))
    }
}

/// The operations this overlay covers: every M3 operation.
pub const OPERATIONS: [&str; 11] = [
    "bd",
    "config.get",
    "config.set",
    "config.unset",
    "hive.context",
    "work.brief",
    "work.issue",
    "work.list",
    "work.ready",
    "work.show",
    "worktree.path",
];

const fn argument(name: &'static str, required: bool) -> Param {
    Param {
        name,
        kind: Kind::Argument { required },
        opts: &[],
        secondary_opts: &[],
        hidden: false,
    }
}

const fn option(name: &'static str, opts: &'static [&'static str]) -> Param {
    Param {
        name,
        kind: Kind::Option { multiple: false },
        opts,
        secondary_opts: &[],
        hidden: false,
    }
}

const fn repeatable(name: &'static str, opts: &'static [&'static str]) -> Param {
    Param {
        name,
        kind: Kind::Option { multiple: true },
        opts,
        secondary_opts: &[],
        hidden: false,
    }
}

const fn flag(name: &'static str, opts: &'static [&'static str]) -> Param {
    Param {
        name,
        kind: Kind::Flag,
        opts,
        secondary_opts: &[],
        hidden: false,
    }
}

const fn command(path: &'static str, params: &'static [Param]) -> CommandSpec {
    CommandSpec {
        path,
        params,
        allow_extra_args: false,
        ignore_unknown_options: false,
    }
}

/// A command whose extra words and unknown options go downstream (`bh bd`, and the
/// `bh work` reads that pass bd's own flags through).
const fn passing(path: &'static str, params: &'static [Param]) -> CommandSpec {
    CommandSpec {
        path,
        params,
        allow_extra_args: true,
        ignore_unknown_options: true,
    }
}

const WORKTREE_PATH: &[Param] = &[
    argument("ref", false),
    option("bead", &["--bead"]),
    option("hive", &["--hive"]),
];

/// Every command path of the covered operations, in path order.
pub const COMMANDS: &[CommandSpec] = &[
    passing("bd", &[]),
    command(
        "config get",
        &[
            argument("key", true),
            option("scope", &["--scope"]),
            option("hive", &["--hive"]),
        ],
    ),
    command(
        "config set",
        &[
            argument("key", true),
            argument("value", true),
            flag("as_json", &["--json"]),
            option("scope", &["--scope"]),
        ],
    ),
    command(
        "config unset",
        &[argument("key", true), option("scope", &["--scope"])],
    ),
    command("hive context", &[flag("hook_json", &["--hook-json"])]),
    command(
        "work brief",
        &[argument("bead", true), option("hive", &["--hive"])],
    ),
    passing(
        "work issue",
        &[argument("bead", true), option("hive", &["--hive"])],
    ),
    passing("work list", &[option("hive", &["--hive"])]),
    passing("work ready", &[option("hive", &["--hive"])]),
    command(
        "work show",
        &[
            argument("bead", true),
            repeatable("view", &["--view"]),
            flag("as_json", &["--json"]),
            option("hive", &["--hive"]),
        ],
    ),
    command("worktree path", WORKTREE_PATH),
    command("wt path", WORKTREE_PATH),
];

/// The spec of the command at `path`, if this overlay covers it.
#[must_use]
pub fn spec(path: &str) -> Option<&'static CommandSpec> {
    COMMANDS.iter().find(|c| c.path == path)
}

#[cfg(test)]
mod tests {
    #![allow(clippy::unwrap_used, clippy::expect_used, clippy::panic)]

    use super::*;

    #[test]
    fn paths_are_unique_and_sorted() {
        assert!(COMMANDS
            .windows(2)
            .all(|w| matches!(w, [a, b] if a.path < b.path)));
        assert!(OPERATIONS.windows(2).all(|w| matches!(w, [a, b] if a < b)));
    }

    #[test]
    fn options_resolve_by_spelling() {
        let get = spec("config get").unwrap();
        assert_eq!(get.option("--scope").unwrap().0.name, "scope");
        assert!(get.option("--json").is_none());
        assert_eq!(get.arguments().count(), 1);
        assert!(spec("config frob").is_none());
    }
}
