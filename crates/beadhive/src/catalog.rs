//! The operation catalog, compiled in (Rust ADR Decision 3; bh-sywt02).
//!
//! `build.rs` reads the wire release this crate ships (`docs/schemas/wire/index.json`
//! `latest`, vendored under `vendor/`), refuses a deprecated `latest`, validates
//! `operation-catalog-v1.json` against its schema, and generates the data behind this
//! module. Nothing here opens a file: the catalog is a build-time declaration, never a
//! runtime dispatcher or service locator (the catalog's own `policy.catalog_role`).
//!
//! What it holds:
//!
//! - **Every operation** ([`operations`], [`operation`]): name, [`Kind`], [`Privilege`],
//!   [`Constraints`], typed [`Parameter`]s, result schema, and its CLI [`Command`] and
//!   [`Mcp`] projections. These are the facts Decision 5's delegation eligibility reads.
//! - **The command tree** ([`tree`], [`command`], [`Node::walk`]): one [`Node`] per word
//!   of every CLI path, aliases included, so an argv can be matched against it word by
//!   word (Decision 4's "parses completely against the generated tree"). The
//!   `cli_parents` groups are in [`groups`].
//! - **The native-ownership table** ([`native_owned`], [`is_native_owned`]): the
//!   operations whose native port is done (`src/native` answers them). The build refuses
//!   an always-delegate operation in it (Decision 5, with A13's four exempt operations)
//!   and a table the switch audit log (`tests/oracle/native-audit.ndjson`) does not
//!   replay to.
//!
//! **Arguments and flags.** Catalog format 1 describes each CLI parameter by its Python
//! name, the operation parameter it binds, its value type and whether it is required. It
//! does not say whether a parameter is positional or an option, nor spell its flag (only
//! the policy's seven conventional parameters, such as `as_json` as `--json`, are spelled
//! out in `policy`). [`CliParameter`] carries exactly what the catalog says and nothing
//! guessed; the policy's spellings are in [`spellings`], and they apply to a parameter
//! only where it is an option, which the catalog leaves to the CLI. `tests/tree_diff.rs`
//! holds this tree to Typer's (bh-tprdxv) and names on its verdict what it can only
//! compare by parameter name.

pub use crate::WIRE_RELEASE;

include!(concat!(env!("OUT_DIR"), "/catalog.rs"));

/// Every operation of the compiled-in wire release, in name order.
#[must_use]
pub fn operations() -> &'static [&'static Operation] {
    OPERATIONS
}

/// The operation named `name` (for example `work.claim`), if the release defines it.
#[must_use]
pub fn operation(name: &str) -> Option<&'static Operation> {
    OPERATIONS
        .binary_search_by(|op| op.name.cmp(name))
        .ok()
        .and_then(|i| OPERATIONS.get(i).copied())
}

/// The `cli_parents` groups, in path order.
#[must_use]
pub fn groups() -> &'static [Group] {
    GROUPS
}

/// The group at `path` (words separated by one space, for example `work labels`).
#[must_use]
pub fn group(path: &str) -> Option<&'static Group> {
    GROUPS
        .binary_search_by(|g| g.path.cmp(path))
        .ok()
        .and_then(|i| GROUPS.get(i))
}

/// The catalog's conventional flag spellings (`policy.naming.parameters`), in parameter
/// order.
#[must_use]
pub fn spellings() -> &'static [Spelling] {
    SPELLINGS
}

/// The conventional spelling of the operation parameter `parameter` (for example
/// `as_json` as `--json`), if the catalog declares one.
#[must_use]
pub fn spelling(parameter: &str) -> Option<&'static Spelling> {
    SPELLINGS
        .binary_search_by(|s| s.parameter.cmp(parameter))
        .ok()
        .and_then(|i| SPELLINGS.get(i))
}

/// The root of the command tree: the bare `bh`, whose children are the top-level words.
#[must_use]
pub fn tree() -> &'static Node {
    &TREE
}

/// The command at `path` (words separated by whitespace, for example `wt add`), with the
/// alias it was reached through, if any.
#[must_use]
pub fn command(path: &str) -> Option<Target> {
    let words: Vec<&str> = path.split_whitespace().collect();
    match TREE.walk(&words) {
        (node, consumed) if consumed == words.len() => node.target,
        _ => None,
    }
}

/// The native-ownership table: operations whose native port is done, in name order.
#[must_use]
pub fn native_owned() -> &'static [&'static str] {
    NATIVE_OWNED
}

/// Whether the ownership table lists `name`.
#[must_use]
pub fn is_native_owned(name: &str) -> bool {
    NATIVE_OWNED.binary_search(&name).is_ok()
}

/// One catalog operation.
#[derive(Debug)]
pub struct Operation {
    /// The operation id, for example `work.claim`.
    pub name: &'static str,
    /// What it does.
    pub kind: Kind,
    /// The privilege it needs.
    pub privilege: Privilege,
    /// The constraints Decision 5's always-delegate rule reads.
    pub constraints: Constraints,
    /// Its typed parameters, in catalog order.
    pub parameters: &'static [Parameter],
    /// The wire schema of its `--json` result (`urn:beadhive:wire-schema:...`).
    pub result_schema: &'static str,
    /// The operation this one is a compatibility alias of, if any.
    pub alias_of: Option<&'static str>,
    /// Its CLI projection; `None` for an MCP-only operation.
    pub cli: Option<Command>,
    /// Its MCP projection; `None` when it is not allowlisted for MCP.
    pub mcp: Option<Mcp>,
}

impl Operation {
    /// The parameter named `name`.
    #[must_use]
    pub fn parameter(&self, name: &str) -> Option<&'static Parameter> {
        self.parameters.iter().find(|p| p.name == name)
    }
}

/// An operation's kind.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Kind {
    /// `action`: it does something.
    Action,
    /// `read-resource`: it reads and reports.
    ReadResource,
}

/// The privilege an operation needs.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Privilege {
    /// `unprivileged-read`.
    UnprivilegedRead,
    /// `ordinary-mutation`.
    OrdinaryMutation,
    /// `privileged`.
    Privileged,
}

/// An operation's constraints.
#[derive(Debug)]
pub struct Constraints {
    /// It may prompt.
    pub interactive: bool,
    /// It writes HQ state.
    pub hq_write: bool,
    /// It handles secret material.
    pub secret_material: bool,
    /// Parameters that override a privilege check.
    pub override_parameters: &'static [&'static str],
}

/// A typed operation parameter.
#[derive(Debug)]
pub struct Parameter {
    /// The operation's parameter name (Python identifier, for example `as_json`).
    pub name: &'static str,
    /// Its value type.
    pub value: ValueType,
    /// Whether it must be given.
    pub required: bool,
    /// Whether it is a privileged override.
    pub privilege: ParameterPrivilege,
}

/// A parameter's JSON value type.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum ValueType {
    /// `string`.
    String,
    /// `boolean`: a switch.
    Boolean,
    /// `integer`.
    Integer,
    /// `number`.
    Number,
    /// `array`: repeatable.
    Array,
    /// `object`.
    Object,
    /// No declared type.
    Any,
}

/// A parameter's privilege.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum ParameterPrivilege {
    /// `inherited`: the operation's.
    Inherited,
    /// `privileged-override`.
    PrivilegedOverride,
}

/// An operation's CLI command.
#[derive(Debug)]
pub struct Command {
    /// The words after `bh`, separated by one space, for example `work claim`.
    pub path: &'static str,
    /// Hidden from help (`effective_hidden`).
    pub hidden: bool,
    /// Takes opaque downstream argv (`bh bd ...`, `bh git ...`): how, or `None` when it
    /// does not.
    pub passthrough: Option<Passthrough>,
    /// Its CLI parameters, in the command's order.
    pub parameters: &'static [CliParameter],
    /// Its aliases.
    pub aliases: &'static [&'static Alias],
}

/// How a passthrough command takes its downstream argv.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Passthrough {
    /// The passthrough mode.
    pub mode: PassthroughMode,
    /// Extra arguments are kept for the downstream command.
    pub allow_extra_args: bool,
    /// Unknown options are kept for the downstream command rather than refused.
    pub ignore_unknown_options: bool,
}

/// A passthrough mode.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum PassthroughMode {
    /// `opaque-argv`: everything after the path goes downstream as it is.
    OpaqueArgv,
}

/// A conventional flag spelling from the catalog's `policy.naming.parameters`.
///
/// It says how the operation parameter `parameter` is spelled where a command takes it as
/// an option. Catalog format 1 does not say which parameters are options, so a command
/// may take the same parameter positionally.
#[derive(Debug)]
pub struct Spelling {
    /// The operation parameter, for example `as_json`.
    pub parameter: &'static str,
    /// The policy's name for the convention, for example `machine_output`.
    pub convention: &'static str,
    /// The long flag, for example `--json`.
    pub flag: &'static str,
    /// The short flag.
    pub short: Short,
}

/// What a conventional spelling says about the short flag.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Short {
    /// The policy does not mention one.
    Unspecified,
    /// The policy says there is none (`"short": null`, for example `--hive`).
    Forbidden,
    /// The policy names it, for example `-f` for `--force`.
    Flag(&'static str),
}

/// A CLI alias of a command: its own path, parameters and defaults.
#[derive(Debug)]
pub struct Alias {
    /// The alias path, for example `wt add`.
    pub path: &'static str,
    /// Hidden from help (`effective_hidden`).
    pub hidden: bool,
    /// Its CLI parameters, in the alias's order.
    pub parameters: &'static [CliParameter],
    /// `(operation parameter, JSON value)` the alias fixes, for example `("kind",
    /// "\"harness\"")`.
    pub defaults: &'static [(&'static str, &'static str)],
}

/// One parameter of a CLI command or alias.
#[derive(Debug)]
pub struct CliParameter {
    /// The CLI function's parameter name.
    pub name: &'static str,
    /// The operation parameter it binds (the same name unless `parameter_map` renames
    /// it).
    pub parameter: &'static str,
}

/// An operation's MCP projection.
#[derive(Debug)]
pub struct Mcp {
    /// The MCP tool name.
    pub tool: Option<&'static str>,
    /// The MCP resource URI (template).
    pub resource: Option<&'static str>,
}

/// A `cli_parents` group (a word with subcommands, not itself an operation).
#[derive(Debug)]
pub struct Group {
    /// Its path, for example `work labels`.
    pub path: &'static str,
    /// Hidden from help (`effective_hidden`).
    pub hidden: bool,
    /// The help panel it appears in (`effective_panel`).
    pub panel: Option<&'static str>,
    /// The group this one is a compatibility alias of, for example `worktree` for `wt`.
    pub alias_of: Option<&'static str>,
}

/// One word of the command tree.
#[derive(Debug)]
pub struct Node {
    /// The word (empty at the root).
    pub word: &'static str,
    /// The words from the root to here, separated by one space (empty at the root).
    pub path: &'static str,
    /// Hidden from help: the group's `effective_hidden`, else the command's.
    pub hidden: bool,
    /// The command this path runs, if it is one.
    pub target: Option<Target>,
    /// The next words, in order.
    pub children: &'static [Node],
}

impl Node {
    /// The child for `word`.
    #[must_use]
    pub fn child(&self, word: &str) -> Option<&'static Node> {
        self.children
            .binary_search_by(|n| n.word.cmp(word))
            .ok()
            .and_then(|i| self.children.get(i))
    }

    /// Follows `words` from here as far as the tree goes: the last node reached and how
    /// many words it consumed. A caller recognises a command only when the node has a
    /// target.
    #[must_use]
    pub fn walk<S: AsRef<str>>(&'static self, words: &[S]) -> (&'static Node, usize) {
        let mut node = self;
        let mut consumed = 0;
        for word in words {
            match node.child(word.as_ref()) {
                Some(next) => {
                    node = next;
                    consumed += 1;
                }
                None => break,
            }
        }
        (node, consumed)
    }
}

/// What a command path runs: an operation, reached directly or through one of its
/// aliases.
#[derive(Debug, Clone, Copy)]
pub struct Target {
    /// The operation.
    pub operation: &'static Operation,
    /// The alias the path names, or `None` for the operation's own command.
    pub alias: Option<&'static Alias>,
}

impl Target {
    /// The CLI parameters at this path: the alias's when reached through one, else the
    /// command's.
    #[must_use]
    pub fn parameters(&self) -> &'static [CliParameter] {
        match (self.alias, &self.operation.cli) {
            (Some(alias), _) => alias.parameters,
            (None, Some(command)) => command.parameters,
            (None, None) => &[],
        }
    }

    /// Whether this path is hidden from help.
    #[must_use]
    pub fn hidden(&self) -> bool {
        match (self.alias, &self.operation.cli) {
            (Some(alias), _) => alias.hidden,
            (None, Some(command)) => command.hidden,
            (None, None) => true,
        }
    }
}

#[cfg(test)]
mod tests {
    #![allow(clippy::unwrap_used, clippy::expect_used, clippy::panic)]

    use super::*;

    #[test]
    fn the_ownership_table_lists_catalogued_operations_in_order() {
        assert!(native_owned()
            .windows(2)
            .all(|w| matches!(w, [a, b] if a < b)));
        assert!(native_owned().iter().all(|op| operation(op).is_some()));
        assert!(native_owned().iter().all(|op| is_native_owned(op)));
        assert!(!is_native_owned("work.claim"));
        assert_eq!(crate::OPERATIONS_NATIVE, native_owned().len());
    }

    #[test]
    fn operations_are_in_name_order_and_match_the_static_share() {
        assert_eq!(operations().len(), crate::OPERATIONS_TOTAL);
        assert!(operations()
            .windows(2)
            .all(|w| matches!(w, [a, b] if a.name < b.name)));
        assert_eq!(operation("work.claim").unwrap().name, "work.claim");
        assert!(operation("work.nope").is_none());
    }

    #[test]
    fn a_command_resolves_through_the_tree() {
        let target = command("work claim").unwrap();
        assert_eq!(target.operation.name, "work.claim");
        assert!(target.alias.is_none());
        assert_eq!(target.operation.kind, Kind::Action);
        assert_eq!(target.operation.privilege, Privilege::OrdinaryMutation);
        assert!(target.parameters().iter().any(|p| p.name == "as_json"));
    }

    #[test]
    fn an_alias_resolves_to_its_operation_with_its_own_parameters() {
        let target = command("wt add").unwrap();
        assert_eq!(target.operation.name, "worktree.add");
        let alias = target.alias.unwrap();
        assert_eq!(alias.path, "wt add");
        assert!(std::ptr::eq(target.parameters(), alias.parameters));
        let defaults = command("harness list").unwrap().alias.unwrap().defaults;
        assert_eq!(defaults, &[("kind", "\"harness\"")]);
    }

    #[test]
    fn walking_stops_at_the_first_unknown_word() {
        let (node, consumed) = tree().walk(&["work", "claim", "bh-x", "--as"]);
        assert_eq!((node.path, consumed), ("work claim", 2));
        let (node, consumed) = tree().walk(&["work", "frobnicate"]);
        assert_eq!((node.path, consumed), ("work", 1));
        assert!(node.target.is_none());
        assert!(command("work").is_none());
        assert!(command("").is_none());
    }

    #[test]
    fn groups_carry_hidden_and_alias_facts() {
        let wt = group("wt").unwrap();
        assert!(wt.hidden);
        assert_eq!(wt.alias_of, Some("worktree"));
        assert!(tree().child("wt").unwrap().hidden);
        assert!(!group("work").unwrap().hidden);
    }

    #[test]
    fn passthrough_commands_carry_their_mode_and_settings() {
        let bd = command("bd").unwrap().operation.cli.as_ref().unwrap();
        assert_eq!(
            bd.passthrough,
            Some(Passthrough {
                mode: PassthroughMode::OpaqueArgv,
                allow_extra_args: true,
                ignore_unknown_options: true,
            })
        );
        let claim = command("work claim")
            .unwrap()
            .operation
            .cli
            .as_ref()
            .unwrap();
        assert!(claim.passthrough.is_none());
    }

    #[test]
    fn the_policy_spells_its_conventional_parameters() {
        assert!(spellings()
            .windows(2)
            .all(|w| matches!(w, [a, b] if a.parameter < b.parameter)));
        let json = spelling("as_json").unwrap();
        assert_eq!((json.flag, json.short), ("--json", Short::Unspecified));
        assert_eq!(spelling("hive").unwrap().short, Short::Forbidden);
        assert_eq!(spelling("force").unwrap().short, Short::Flag("-f"));
        assert_eq!(spelling("as_").unwrap().convention, "actor");
        assert!(spelling("plan_path").is_none());
    }

    #[test]
    fn a_renamed_cli_parameter_binds_its_operation_parameter() {
        let target = command("hive status").unwrap();
        let renamed = target
            .parameters()
            .iter()
            .find(|p| p.name == "hive_id")
            .unwrap();
        assert_eq!(renamed.parameter, "hive");
        assert!(target.operation.parameter("hive").is_some());
    }
}
