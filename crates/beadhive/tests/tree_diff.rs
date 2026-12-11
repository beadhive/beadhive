//! The generated command tree against Typer's (bh-tprdxv; Rust ADR Decision 4, amendment
//! A8 answer 3): the tree `beadhive::catalog` generates from the operation catalog must
//! have the same commands, arguments and flags as the Typer tree `bh` parses today.
//!
//! Cargo cannot import Typer, so the Typer side is `fixtures/typer-tree.json`, written by
//! `scripts/render_typer_tree.py`; the root `tests/test_cli_help_content.py` fails when
//! that dump is not the live tree. The dump is a test input only: the shim never reads
//! it, nor the catalog, at runtime (Decision 3).
//!
//! What is compared, path by path:
//!
//! - every command path (aliases included) and every group, both ways, with its effective
//!   hidden state; a group that is also a command (`hive remote`) is compared as both;
//! - every command's parameters by name, both ways and in order, so an argument or a flag
//!   present on one side only is a difference;
//! - the flags the catalog does spell (`policy.naming.parameters`,
//!   [`catalog::spellings`]): a parameter Typer takes as an option carries the declared
//!   long flag, never a short flag the policy forbids, and no short flag but the declared
//!   one;
//! - passthrough: Typer's `allow_extra_args` / `ignore_unknown_options` against the
//!   catalog's passthrough declaration.
//!
//! Catalog format 1 does not say whether a parameter is positional or an option, and
//! spells no flag outside the policy, so the rest of an argument's or option's shape is
//! Typer's alone. That, and every Typer path the catalog does not describe, is a named
//! flag on the verdict's first line (Decision 9 rule 3), never a silent skip. A side that
//! cannot be enumerated fails (rule 4).
#![allow(clippy::unwrap_used, clippy::expect_used, clippy::panic)]

use std::collections::{BTreeMap, BTreeSet};
use std::path::PathBuf;
use std::{fmt, fs};

use beadhive::catalog::{self, CliParameter, Node, Passthrough, PassthroughMode, Short, Target};
use serde_json::{json, Value};

/// The dump `scripts/render_typer_tree.py` writes.
const DUMP: &str = "tests/fixtures/typer-tree.json";

/// The format of the dump this test reads.
const FORMAT: u64 = 1;

/// The flags in force on today's verdict. A new one is a new tolerance: it changes this
/// list in the same review.
const EXPECTED_FLAGS: &[&str] = &[
    "compared-by-name",
    "conventional-parameter-positional",
    "conventional-short-absent",
    "plugin-manifest",
    "transport-mechanics",
];

/// One loosening in force: its name and what it covers.
#[derive(Debug)]
struct Flag {
    name: &'static str,
    detail: String,
}

/// The diff's outcome. The first line of its `Display` is the verdict with every flag.
#[derive(Debug, Default)]
struct Verdict {
    flags: Vec<Flag>,
    compared: String,
    failures: Vec<String>,
}

impl Verdict {
    fn passed(&self) -> bool {
        self.failures.is_empty()
    }

    fn flag_names(&self) -> Vec<&'static str> {
        self.flags.iter().map(|f| f.name).collect()
    }

    fn mentions(&self, needles: &[&str]) -> bool {
        self.failures
            .iter()
            .any(|f| needles.iter().all(|n| f.contains(n)))
    }
}

impl fmt::Display for Verdict {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        let outcome = if self.passed() {
            "PASS".to_string()
        } else {
            format!("FAIL ({} differences)", self.failures.len())
        };
        let flags = if self.flags.is_empty() {
            "none".to_string()
        } else {
            self.flags
                .iter()
                .map(|flag| format!("{}[{}]", flag.name, flag.detail))
                .collect::<Vec<_>>()
                .join(", ")
        };
        writeln!(
            f,
            "tree diff, wire {}: {outcome}; flags: {flags}",
            catalog::WIRE_RELEASE
        )?;
        writeln!(f, "compared: {}", self.compared)?;
        for failure in &self.failures {
            writeln!(f, "- {failure}")?;
        }
        Ok(())
    }
}

/// One Typer parameter as the dump records it.
#[derive(Debug, Clone)]
struct TyperParameter {
    name: String,
    option: bool,
    spellings: Vec<String>,
    hidden: bool,
}

impl TyperParameter {
    fn describe(&self) -> String {
        if self.option {
            format!("option `{}` ({})", self.spellings.join("/"), self.name)
        } else {
            format!("argument `{}`", self.name)
        }
    }

    fn shorts(&self) -> Vec<&str> {
        self.spellings
            .iter()
            .map(String::as_str)
            .filter(|s| !s.starts_with("--"))
            .collect()
    }
}

/// One Typer group or command.
#[derive(Debug)]
struct TyperPath {
    hidden: bool,
    parameters: Vec<TyperParameter>,
    /// `(allow_extra_args, ignore_unknown_options)`; groups have none.
    settings: Option<(bool, bool)>,
}

/// The Typer side, parsed.
#[derive(Debug)]
struct Typer {
    root: Vec<TyperParameter>,
    groups: BTreeMap<String, TyperPath>,
    commands: BTreeMap<String, TyperPath>,
    manifest_commands: BTreeSet<String>,
    manifest_groups: BTreeSet<String>,
    mechanics: BTreeSet<String>,
}

fn field<'v>(value: &'v Value, key: &str, at: &str) -> Result<&'v Value, String> {
    value.get(key).ok_or_else(|| format!("{at}: no `{key}`"))
}

fn text(value: &Value, key: &str, at: &str) -> Result<String, String> {
    field(value, key, at)?
        .as_str()
        .map(str::to_string)
        .ok_or_else(|| format!("{at}: `{key}` is not a string"))
}

fn boolean(value: &Value, key: &str, at: &str) -> Result<bool, String> {
    field(value, key, at)?
        .as_bool()
        .ok_or_else(|| format!("{at}: `{key}` is not a boolean"))
}

fn list<'v>(value: &'v Value, key: &str, at: &str) -> Result<&'v [Value], String> {
    field(value, key, at)?
        .as_array()
        .map(Vec::as_slice)
        .ok_or_else(|| format!("{at}: `{key}` is not an array"))
}

fn strings(value: &Value, key: &str, at: &str) -> Result<Vec<String>, String> {
    list(value, key, at)?
        .iter()
        .map(|v| {
            v.as_str()
                .map(str::to_string)
                .ok_or_else(|| format!("{at}: `{key}` holds a non-string"))
        })
        .collect()
}

fn parameters(value: &Value, at: &str) -> Result<Vec<TyperParameter>, String> {
    list(value, "parameters", at)?
        .iter()
        .map(|p| {
            let name = text(p, "name", at)?;
            let here = format!("{at} `{name}`");
            let option = match text(p, "kind", &here)?.as_str() {
                "option" => true,
                "argument" => false,
                other => return Err(format!("{here}: unknown kind `{other}`")),
            };
            let mut spellings = strings(p, "opts", &here)?;
            spellings.extend(strings(p, "secondary_opts", &here)?);
            if option == spellings.is_empty() {
                return Err(format!(
                    "{here}: an option needs a spelling, an argument has none"
                ));
            }
            Ok(TyperParameter {
                name,
                option,
                spellings,
                hidden: boolean(p, "hidden", &here)?,
            })
        })
        .collect()
}

fn paths(dump: &Value, key: &str, command: bool) -> Result<BTreeMap<String, TyperPath>, String> {
    let mut out = BTreeMap::new();
    for row in list(dump, key, "dump")? {
        let path = text(row, "path", key)?;
        let at = format!("{key} `{path}`");
        let settings = if command {
            Some((
                boolean(row, "allow_extra_args", &at)?,
                boolean(row, "ignore_unknown_options", &at)?,
            ))
        } else {
            None
        };
        let entry = TyperPath {
            hidden: boolean(row, "hidden", &at)?,
            parameters: parameters(row, &at)?,
            settings,
        };
        if out.insert(path.clone(), entry).is_some() {
            return Err(format!("{at} is listed twice"));
        }
    }
    if out.is_empty() {
        return Err(format!("dump lists no {key}"));
    }
    Ok(out)
}

/// Parses the dump; any shape it does not expect means the Typer side cannot be
/// enumerated.
fn typer(dump: &Value) -> Result<Typer, String> {
    match dump.get("format").and_then(Value::as_u64) {
        Some(FORMAT) => {}
        other => return Err(format!("dump format {other:?}, this test reads {FORMAT}")),
    }
    let manifest = field(dump, "plugin_manifest", "dump")?;
    Ok(Typer {
        root: parameters(field(dump, "root", "dump")?, "root")?,
        groups: paths(dump, "groups", false)?,
        commands: paths(dump, "commands", true)?,
        manifest_commands: strings(manifest, "commands", "plugin_manifest")?
            .into_iter()
            .collect(),
        manifest_groups: strings(manifest, "groups", "plugin_manifest")?
            .into_iter()
            .collect(),
        mechanics: strings(dump, "transport_mechanics", "dump")?
            .into_iter()
            .collect(),
    })
}

fn nodes(node: &'static Node, out: &mut Generated) {
    for child in node.children {
        out.insert(child.path, child);
        nodes(child, out);
    }
}

/// Running counts for the `compared` line and the flags.
#[derive(Debug, Default)]
struct Tally {
    commands: usize,
    aliases: usize,
    hidden_commands: usize,
    passthrough: usize,
    group_defaults: usize,
    groups: usize,
    hidden_groups: usize,
    parameters: usize,
    spelled: usize,
    arguments_by_name: usize,
    options_by_name: usize,
    extra_spellings: usize,
    short_absent: Vec<String>,
    positional: Vec<String>,
}

impl Tally {
    fn compared(&self) -> String {
        format!(
            "{} commands ({} aliases, {} hidden, {} passthrough), {} groups ({} hidden, {} also \
             commands), {} parameters ({} with the catalog's spelling)",
            self.commands,
            self.aliases,
            self.hidden_commands,
            self.passthrough,
            self.groups,
            self.hidden_groups,
            self.group_defaults,
            self.parameters,
            self.spelled
        )
    }
}

/// Compares one path's parameters: names both ways and in order, then the catalog's
/// conventional spellings.
fn compare_parameters(
    path: &str,
    generated: &[CliParameter],
    typer: &[TyperParameter],
    tally: &mut Tally,
    failures: &mut Vec<String>,
) {
    for p in typer.iter().filter(|p| p.hidden) {
        failures.push(format!(
            "`{path}`: {} is hidden in Typer; catalog format 1 cannot say a parameter is hidden",
            p.describe()
        ));
    }
    let generated_names: Vec<&str> = generated.iter().map(|p| p.name).collect();
    let typer_names: Vec<&str> = typer.iter().map(|p| p.name.as_str()).collect();
    for p in typer
        .iter()
        .filter(|p| !generated_names.contains(&p.name.as_str()))
    {
        failures.push(format!("`{path}`: {} is in Typer only", p.describe()));
    }
    for name in generated_names.iter().filter(|n| !typer_names.contains(n)) {
        failures.push(format!(
            "`{path}`: parameter `{name}` is in the generated tree only"
        ));
    }
    let same: BTreeSet<&str> = generated_names.iter().copied().collect();
    if same == typer_names.iter().copied().collect() && generated_names != typer_names {
        failures.push(format!(
            "`{path}`: parameters in a different order: generated {generated_names:?}, Typer \
             {typer_names:?}"
        ));
    }

    for cli in generated {
        let Some(typer) = typer.iter().find(|p| p.name == cli.name) else {
            continue;
        };
        tally.parameters += 1;
        let Some(spelling) = catalog::spelling(cli.parameter) else {
            if typer.option {
                tally.options_by_name += 1;
            } else {
                tally.arguments_by_name += 1;
            }
            continue;
        };
        if !typer.option {
            tally.positional.push(format!("{path} {}", typer.name));
            continue;
        }
        tally.spelled += 1;
        if !typer.spellings.iter().any(|s| s == spelling.flag) {
            failures.push(format!(
                "`{path}`: {} lacks `{}`, the catalog's spelling of `{}`",
                typer.describe(),
                spelling.flag,
                cli.parameter
            ));
        }
        let shorts = typer.shorts();
        match spelling.short {
            Short::Forbidden => {
                for short in &shorts {
                    failures.push(format!(
                        "`{path}`: {} has short flag `{short}`; the catalog says `{}` has none",
                        typer.describe(),
                        spelling.flag
                    ));
                }
            }
            Short::Flag(declared) => {
                for short in shorts.iter().filter(|s| **s != declared) {
                    failures.push(format!(
                        "`{path}`: {} has short flag `{short}`; the catalog spells `{declared}`",
                        typer.describe()
                    ));
                }
                if shorts.is_empty() {
                    tally.short_absent.push(format!("{path} {declared}"));
                }
            }
            Short::Unspecified => {}
        }
        let declared =
            |s: &str| s == spelling.flag || matches!(spelling.short, Short::Flag(d) if d == s);
        tally.extra_spellings += typer.spellings.iter().filter(|s| !declared(s)).count();
    }
}

/// The passthrough settings a Typer command has, against the catalog's declaration.
fn compare_passthrough(
    path: &str,
    generated: Option<Passthrough>,
    settings: Option<(bool, bool)>,
    tally: &mut Tally,
    failures: &mut Vec<String>,
) {
    let typer = settings.filter(|(extra, unknown)| *extra || *unknown);
    match (generated, typer) {
        (None, None) => {}
        (Some(p), Some((extra, unknown)))
            if p.mode == PassthroughMode::OpaqueArgv
                && p.allow_extra_args == extra
                && p.ignore_unknown_options == unknown =>
        {
            tally.passthrough += 1;
        }
        (generated, typer) => failures.push(format!(
            "`{path}`: passthrough differs: generated {generated:?}, Typer \
             (allow_extra_args, ignore_unknown_options) {typer:?}"
        )),
    }
}

type Generated = BTreeMap<&'static str, &'static Node>;

/// Checks the Typer side's own lists of what the catalog does not describe: a listed path
/// Typer does not have is stale and fails. Returns the transport mechanics' callback
/// options, for the flag.
fn exemptions(typer: &Typer, failures: &mut Vec<String>) -> Vec<String> {
    for (set, paths, kind) in [
        (&typer.manifest_commands, &typer.commands, "command"),
        (&typer.manifest_groups, &typer.groups, "group"),
    ] {
        for path in set.iter().filter(|p| !paths.contains_key(p.as_str())) {
            failures.push(format!(
                "plugin manifest {kind} `{path}` is not in the Typer tree"
            ));
        }
    }
    let mut mechanics = Vec::new();
    for mechanic in &typer.mechanics {
        let parameters = if mechanic == "<root>" {
            Some(&typer.root)
        } else {
            typer.groups.get(mechanic).map(|g| &g.parameters)
        };
        match parameters {
            None => failures.push(format!(
                "transport mechanic `{mechanic}` is not a Typer group"
            )),
            Some(parameters) if !parameters.is_empty() => {
                let spelled: Vec<String> = parameters
                    .iter()
                    .map(|p| {
                        if p.option {
                            p.spellings.join("/")
                        } else {
                            p.name.clone()
                        }
                    })
                    .collect();
                mechanics.push(format!("{mechanic}: {}", spelled.join(" ")));
            }
            Some(_) => {}
        }
    }
    if !typer.mechanics.contains("<root>") {
        for p in &typer.root {
            failures.push(format!("root: {} is in Typer only", p.describe()));
        }
    }
    mechanics
}

/// A generated command path (no subcommands) against Typer's.
fn compare_command(
    path: &str,
    node: &'static Node,
    target: Target,
    typer: &Typer,
    tally: &mut Tally,
    failures: &mut Vec<String>,
) {
    let Some(command) = typer.commands.get(path) else {
        failures.push(if typer.groups.contains_key(path) {
            format!("`{path}`: a command in the generated tree, a group in Typer")
        } else {
            format!("`{path}`: command in the generated tree only")
        });
        return;
    };
    tally.commands += 1;
    tally.aliases += usize::from(target.alias.is_some());
    tally.hidden_commands += usize::from(node.hidden);
    if node.hidden != command.hidden {
        failures.push(format!(
            "`{path}`: hidden {} in the generated tree, {} in Typer",
            node.hidden, command.hidden
        ));
    }
    compare_parameters(
        path,
        target.parameters(),
        &command.parameters,
        tally,
        failures,
    );
    let declared = match (target.alias, &target.operation.cli) {
        (None, Some(cli)) => cli.passthrough,
        _ => None,
    };
    compare_passthrough(path, declared, command.settings, tally, failures);
}

/// A generated path with subcommands against Typer's group. When it is also a command
/// (`hive remote`, the group's default), Typer's group callback takes its parameters.
fn compare_group(
    path: &str,
    node: &'static Node,
    typer: &Typer,
    tally: &mut Tally,
    failures: &mut Vec<String>,
) {
    let Some(group) = typer.groups.get(path) else {
        failures.push(if typer.commands.contains_key(path) {
            format!("`{path}`: a group in the generated tree, a command in Typer")
        } else {
            format!("`{path}`: group in the generated tree only")
        });
        return;
    };
    tally.groups += 1;
    tally.hidden_groups += usize::from(node.hidden);
    if node.hidden != group.hidden {
        failures.push(format!(
            "`{path}`: hidden {} in the generated tree, {} in Typer",
            node.hidden, group.hidden
        ));
    }
    match node.target {
        Some(target) => {
            tally.group_defaults += 1;
            compare_parameters(
                path,
                target.parameters(),
                &group.parameters,
                tally,
                failures,
            );
        }
        None if typer.mechanics.contains(path) => {}
        None => {
            for p in &group.parameters {
                failures.push(format!("`{path}`: group {} is in Typer only", p.describe()));
            }
        }
    }
}

/// The Typer paths the generated tree lacks: a difference, unless a plugin manifest
/// mounts it. Returns how many commands and groups the manifests account for.
fn typer_only(typer: &Typer, generated: &Generated, failures: &mut Vec<String>) -> (usize, usize) {
    let mut manifest = (0, 0);
    for (paths, listed, kind, count) in [
        (
            &typer.commands,
            &typer.manifest_commands,
            "command",
            &mut manifest.0,
        ),
        (
            &typer.groups,
            &typer.manifest_groups,
            "group",
            &mut manifest.1,
        ),
    ] {
        for path in paths.keys().filter(|p| !generated.contains_key(p.as_str())) {
            if listed.contains(path) {
                *count += 1;
            } else {
                failures.push(format!("`{path}`: {kind} in Typer only"));
            }
        }
    }
    manifest
}

/// The flags in force, from what the comparison could only take on Typer's word.
fn flags(tally: &Tally, manifest: (usize, usize), mechanics: &[String]) -> Vec<Flag> {
    let mut flags = vec![Flag {
        name: "compared-by-name",
        detail: format!(
            "{} arguments and {} options: catalog format 1 neither says a parameter is \
             positional nor spells its flag outside policy.naming.parameters, so their kind \
             and spellings are Typer's alone; {} more spellings of the {} catalog-spelled \
             options too",
            tally.arguments_by_name, tally.options_by_name, tally.extra_spellings, tally.spelled
        ),
    }];
    if !tally.positional.is_empty() {
        flags.push(Flag {
            name: "conventional-parameter-positional",
            detail: format!(
                "{} positional parameters carry a conventionally spelled name: {}",
                tally.positional.len(),
                tally.positional.join(", ")
            ),
        });
    }
    if !tally.short_absent.is_empty() {
        flags.push(Flag {
            name: "conventional-short-absent",
            detail: format!(
                "{} options lack the policy's short flag: {}",
                tally.short_absent.len(),
                tally.short_absent.join(", ")
            ),
        });
    }
    if manifest != (0, 0) {
        flags.push(Flag {
            name: "plugin-manifest",
            detail: format!(
                "{} commands and {} groups in Typer only, mounted from plugin manifests",
                manifest.0, manifest.1
            ),
        });
    }
    if !mechanics.is_empty() {
        flags.push(Flag {
            name: "transport-mechanics",
            detail: format!("callback options in Typer only: {}", mechanics.join("; ")),
        });
    }
    flags
}

/// Diffs the generated tree under `root` against the Typer dump.
fn diff(dump: &Value, root: &'static Node) -> Verdict {
    let mut verdict = Verdict {
        compared: "nothing".into(),
        ..Verdict::default()
    };
    let typer = match typer(dump) {
        Ok(typer) => typer,
        Err(e) => {
            verdict
                .failures
                .push(format!("cannot enumerate the Typer side: {e}"));
            return verdict;
        }
    };
    let mut generated = Generated::new();
    nodes(root, &mut generated);
    if generated.is_empty() {
        verdict
            .failures
            .push("cannot enumerate the generated side: the tree has no paths".into());
        return verdict;
    }
    let failures = &mut verdict.failures;
    let mut tally = Tally::default();
    let mechanics = exemptions(&typer, failures);
    for (&path, &node) in &generated {
        match node.target {
            Some(target) if node.children.is_empty() => {
                compare_command(path, node, target, &typer, &mut tally, failures);
            }
            _ => compare_group(path, node, &typer, &mut tally, failures),
        }
    }
    let manifest = typer_only(&typer, &generated, failures);
    verdict.flags = flags(&tally, manifest, &mechanics);
    verdict.compared = tally.compared();
    verdict
}

fn dump() -> Value {
    let path = PathBuf::from(env!("CARGO_MANIFEST_DIR")).join(DUMP);
    let text = fs::read_to_string(&path)
        .unwrap_or_else(|e| panic!("cannot read the Typer dump {}: {e}", path.display()));
    serde_json::from_str(&text).unwrap()
}

/// The array at JSON pointer `pointer` of the dump, to mutate.
fn array<'v>(dump: &'v mut Value, pointer: &str) -> &'v mut Vec<Value> {
    dump.pointer_mut(pointer)
        .and_then(Value::as_array_mut)
        .unwrap_or_else(|| panic!("no array at {pointer} in the dump"))
}

/// Sets the field `key` of the object `value`.
fn set(value: &mut Value, key: &str, new: Value) {
    value.as_object_mut().unwrap().insert(key.to_string(), new);
}

/// The dump row for `path` under `key` (`commands` or `groups`), to mutate.
fn row<'v>(dump: &'v mut Value, key: &str, path: &str) -> &'v mut Value {
    array(dump, &format!("/{key}"))
        .iter_mut()
        .find(|r| r.get("path").and_then(Value::as_str) == Some(path))
        .unwrap_or_else(|| panic!("no {key} `{path}` in the dump"))
}

fn row_parameters<'v>(dump: &'v mut Value, key: &str, path: &str) -> &'v mut Vec<Value> {
    row(dump, key, path)
        .get_mut("parameters")
        .and_then(Value::as_array_mut)
        .unwrap()
}

fn parameter<'v>(dump: &'v mut Value, path: &str, name: &str) -> &'v mut Value {
    row_parameters(dump, "commands", path)
        .iter_mut()
        .find(|p| p.get("name").and_then(Value::as_str) == Some(name))
        .unwrap_or_else(|| panic!("`{path}` has no parameter `{name}` in the dump"))
}

fn remove_parameter(dump: &mut Value, path: &str, name: &str) {
    row_parameters(dump, "commands", path)
        .retain(|p| p.get("name").and_then(Value::as_str) != Some(name));
}

fn option(name: &str, opts: &[&str]) -> Value {
    json!({"name": name, "kind": "option", "opts": opts, "secondary_opts": [], "hidden": false})
}

fn argument(name: &str) -> Value {
    json!({"name": name, "kind": "argument", "opts": [], "secondary_opts": [], "hidden": false})
}

fn command(path: &str, parameters: &[Value]) -> Value {
    json!({"path": path, "hidden": false, "parameters": parameters,
           "allow_extra_args": false, "ignore_unknown_options": false})
}

/// A change planted in the dump.
type Plant = fn(&mut Value);

/// `diff` after `plant` changed the dump: it must fail.
fn planted(plant: impl FnOnce(&mut Value)) -> Verdict {
    let mut dump = dump();
    plant(&mut dump);
    let verdict = diff(&dump, catalog::tree());
    assert!(
        !verdict.passed(),
        "the planted difference passed:\n{verdict}"
    );
    verdict
}

fn count_targets(node: &Node) -> usize {
    usize::from(node.target.is_some()) + node.children.iter().map(count_targets).sum::<usize>()
}

#[test]
fn the_generated_tree_has_typers_commands_arguments_and_flags() {
    let verdict = diff(&dump(), catalog::tree());
    eprintln!("{verdict}");
    assert!(verdict.passed(), "{verdict}");
    assert_eq!(verdict.flag_names(), EXPECTED_FLAGS, "{verdict}");
    let first = verdict.to_string();
    let first = first.lines().next().unwrap();
    for flag in EXPECTED_FLAGS {
        assert!(
            first.contains(flag),
            "flag {flag} is not on the first line: {first}"
        );
    }
    // Every command path the catalog projects was compared, so the pass is not vacuous.
    let paths: usize = catalog::operations()
        .iter()
        .filter_map(|op| op.cli.as_ref())
        .map(|cli| 1 + cli.aliases.len())
        .sum();
    assert_eq!(count_targets(catalog::tree()), paths);
    assert!(
        verdict
            .compared
            .starts_with(&format!("{} commands", paths - 1)),
        "{verdict}"
    );
}

#[test]
fn a_flag_on_one_side_only_fails() {
    // In the generated tree only: Typer loses `--json`.
    let verdict = planted(|d| remove_parameter(d, "work claim", "as_json"));
    assert!(
        verdict.mentions(&["`work claim`", "`as_json`", "generated tree only"]),
        "{verdict}"
    );
    // In Typer only.
    let verdict = planted(|d| {
        row_parameters(d, "commands", "work claim").push(option("frobnicate", &["--frobnicate"]));
    });
    assert!(
        verdict.mentions(&["`work claim`", "`--frobnicate`", "Typer only"]),
        "{verdict}"
    );
    // On a group callback that is no operation and no transport mechanic.
    let verdict = planted(|d| row_parameters(d, "groups", "work").push(option("x", &["--x"])));
    assert!(
        verdict.mentions(&["`work`", "`--x`", "Typer only"]),
        "{verdict}"
    );
    // On the root, once the root is not a declared transport mechanic.
    let verdict = planted(|d| {
        let list = d
            .get_mut("transport_mechanics")
            .unwrap()
            .as_array_mut()
            .unwrap();
        list.retain(|m| m != "<root>");
    });
    assert!(
        verdict.mentions(&["root", "`--version/-V`", "Typer only"]),
        "{verdict}"
    );
}

#[test]
fn an_argument_on_one_side_only_fails() {
    let verdict = planted(|d| remove_parameter(d, "work claim", "bead"));
    assert!(
        verdict.mentions(&["`work claim`", "`bead`", "generated tree only"]),
        "{verdict}"
    );
    let verdict = planted(|d| row_parameters(d, "commands", "work claim").push(argument("extra")));
    assert!(
        verdict.mentions(&["`work claim`", "argument `extra`", "Typer only"]),
        "{verdict}"
    );
    // The same parameters in another order: positional order is the parse.
    let verdict = planted(|d| row_parameters(d, "commands", "hive policy").swap(0, 1));
    assert!(
        verdict.mentions(&["`hive policy`", "different order"]),
        "{verdict}"
    );
}

#[test]
fn a_command_or_group_on_one_side_only_fails() {
    let verdict = planted(|d| {
        array(d, "/commands").retain(|r| r.get("path").and_then(Value::as_str) != Some("wt add"));
    });
    assert!(
        verdict.mentions(&["`wt add`", "generated tree only"]),
        "{verdict}"
    );
    let verdict = planted(|d| {
        array(d, "/commands").push(command("work frobnicate", &[]));
    });
    assert!(
        verdict.mentions(&["`work frobnicate`", "Typer only"]),
        "{verdict}"
    );
    let verdict = planted(|d| {
        array(d, "/groups").push(json!({"path": "work extra", "hidden": false, "parameters": []}));
    });
    assert!(
        verdict.mentions(&["`work extra`", "group in Typer only"]),
        "{verdict}"
    );
    // A command Typer has as a group.
    let verdict = planted(|d| {
        let rows = array(d, "/commands");
        rows.retain(|r| r.get("path").and_then(Value::as_str) != Some("work claim"));
        array(d, "/groups").push(json!({"path": "work claim", "hidden": false, "parameters": []}));
    });
    assert!(
        verdict.mentions(&["`work claim`", "a group in Typer"]),
        "{verdict}"
    );
}

#[test]
fn a_hidden_state_that_differs_fails() {
    let verdict = planted(|d| {
        set(row(d, "commands", "work claim"), "hidden", json!(true));
    });
    assert!(
        verdict.mentions(&["`work claim`", "hidden false in the generated tree"]),
        "{verdict}"
    );
    let verdict = planted(|d| set(row(d, "groups", "wt"), "hidden", json!(false)));
    assert!(
        verdict.mentions(&["`wt`", "hidden true in the generated tree"]),
        "{verdict}"
    );
    // A hidden parameter is something the catalog cannot say at all.
    let verdict = planted(|d| set(parameter(d, "work claim", "as_json"), "hidden", json!(true)));
    assert!(
        verdict.mentions(&["`work claim`", "cannot say a parameter is hidden"]),
        "{verdict}"
    );
}

#[test]
fn a_flag_spelled_against_the_catalog_fails() {
    let verdict = planted(|d| {
        set(
            parameter(d, "work claim", "as_json"),
            "opts",
            json!(["--as-json"]),
        );
    });
    assert!(
        verdict.mentions(&["`work claim`", "lacks `--json`"]),
        "{verdict}"
    );
    let verdict = planted(|d| {
        set(
            parameter(d, "work claim", "hive"),
            "opts",
            json!(["--hive", "-H"]),
        );
    });
    assert!(
        verdict.mentions(&["`work claim`", "`-H`", "has none"]),
        "{verdict}"
    );
    let verdict = planted(|d| {
        set(
            parameter(d, "worktree rm", "force"),
            "opts",
            json!(["--force", "-x"]),
        );
    });
    assert!(
        verdict.mentions(&["`worktree rm`", "`-x`", "spells `-f`"]),
        "{verdict}"
    );
}

#[test]
fn a_passthrough_that_differs_fails() {
    let verdict = planted(|d| set(row(d, "commands", "bd"), "allow_extra_args", json!(false)));
    assert!(
        verdict.mentions(&["`bd`", "passthrough differs"]),
        "{verdict}"
    );
    let verdict = planted(|d| {
        set(
            row(d, "commands", "work claim"),
            "ignore_unknown_options",
            json!(true),
        );
    });
    assert!(
        verdict.mentions(&["`work claim`", "passthrough differs"]),
        "{verdict}"
    );
}

#[test]
fn a_stale_exemption_fails() {
    let verdict = planted(|d| {
        array(d, "/plugin_manifest/commands").push(json!("plugin gone"));
    });
    assert!(
        verdict.mentions(&["plugin manifest command `plugin gone`"]),
        "{verdict}"
    );
    let verdict = planted(|d| {
        array(d, "/transport_mechanics").push(json!("gone"));
    });
    assert!(
        verdict.mentions(&["transport mechanic `gone`"]),
        "{verdict}"
    );
}

#[test]
fn a_side_that_cannot_be_enumerated_fails() {
    static EMPTY: Node = Node {
        word: "",
        path: "",
        hidden: false,
        target: None,
        children: &[],
    };
    let plants: [Plant; 5] = [
        |d| set(d, "format", json!(2)),
        |d| set(d, "commands", json!([])),
        |d| set(d, "groups", json!([])),
        |d| *d = json!(null),
        |d| {
            set(
                d.pointer_mut("/commands/0/parameters/0").unwrap(),
                "kind",
                json!("flag"),
            );
        },
    ];
    for plant in plants {
        let verdict = planted(plant);
        assert!(
            verdict.mentions(&["cannot enumerate the Typer side"]),
            "{verdict}"
        );
    }
    let verdict = diff(&dump(), &EMPTY);
    assert!(
        verdict.mentions(&["cannot enumerate the generated side"]),
        "{verdict}"
    );
}
