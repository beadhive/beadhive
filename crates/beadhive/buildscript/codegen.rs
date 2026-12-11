//! Generates the Rust command tree and the native-ownership table from the operation
//! catalog (Rust ADR Decision 3; bh-sywt02). The output is Rust source that
//! `src/catalog.rs` includes, so the catalog is compiled in and never read at runtime.
//!
//! The catalog must already have passed its schema (`schema.rs`); this module adds the
//! cross-reference checks a schema cannot express, each of which fails the build:
//!
//! - operation names and command paths (aliases included) are unique, and so are group
//!   paths;
//! - every proper prefix of a command path is a `cli_parents` group or a command;
//! - every CLI parameter maps to an operation parameter (through `parameter_map`), and
//!   every alias default names one;
//! - every ownership-table entry is an operation of this release, listed once.
//!
//! Shared by `build.rs` and `tests/catalog_build.rs` (by `#[path]`).

use std::collections::{BTreeMap, BTreeSet};
use std::fmt::Write as _;

use serde_json::{Map, Value};

/// What the build embeds.
#[derive(Debug)]
pub(crate) struct Generated {
    /// Rust source for `$OUT_DIR/catalog.rs`.
    pub(crate) source: String,
    /// Operations in the catalog.
    pub(crate) operations: usize,
}

/// A node of the command trie while it is built.
#[derive(Debug, Default)]
struct Trie {
    children: BTreeMap<String, Trie>,
    /// `(operation index, alias index, effective_hidden)` of the command at this path.
    target: Option<(usize, Option<usize>, bool)>,
    /// `effective_hidden` of the `cli_parents` group at this path.
    group: Option<bool>,
}

/// Generates the catalog module's data from a schema-valid `catalog` and the ownership
/// table's `native` list.
///
/// # Errors
///
/// A field of the wrong shape, or a failed cross-reference check (see the module docs).
pub(crate) fn generate(catalog: &Value, native: &[String]) -> Result<Generated, String> {
    let mut operations: Vec<&Value> = list(catalog, "operations", "catalog")?.iter().collect();
    let mut named = Vec::with_capacity(operations.len());
    for op in &operations {
        named.push(text(op, "name", "operation")?);
    }
    let mut seen = BTreeSet::new();
    if let Some(dup) = named.iter().find(|n| !seen.insert(**n)) {
        return Err(format!("operation catalog lists `{dup}` more than once"));
    }
    if operations.is_empty() {
        return Err("operation catalog lists no operations".into());
    }
    // Binary search in `catalog::operation` needs name order.
    operations.sort_by_key(|op| op.get("name").and_then(Value::as_str).unwrap_or_default());

    let mut out = String::new();
    let mut trie = Trie::default();
    for (i, op) in operations.iter().enumerate() {
        operation(&mut out, &mut trie, i, op)?;
    }

    let groups = groups(catalog, &mut trie)?;
    check_prefixes(&trie, "")?;

    out.push_str("/// Every operation of the release, in name order.\n");
    out.push_str("static OPERATIONS: &[&Operation] = &[");
    for i in 0..operations.len() {
        write!(out, "&OP_{i}, ").map_err(|e| e.to_string())?;
    }
    out.push_str("];\n\n/// The `cli_parents` groups, in path order.\n");
    writeln!(out, "static GROUPS: &[Group] = &[{groups}];\n").map_err(|e| e.to_string())?;
    out.push_str("/// The command tree's root: the bare `bh`.\nstatic TREE: Node = ");
    node(&mut out, "", "", &trie)?;
    out.push_str(";\n\n");

    let catalog_version = text(catalog, "catalog_version", "catalog")?;
    writeln!(
        out,
        "/// `catalog_version` of the compiled-in catalog.\n\
         pub const CATALOG_VERSION: &str = {catalog_version:?};\n"
    )
    .map_err(|e| e.to_string())?;

    ownership(&mut out, &named, native)?;
    Ok(Generated {
        source: out,
        operations: operations.len(),
    })
}

/// Emits `OP_<i>` (and its aliases) and puts its command paths in the trie.
fn operation(out: &mut String, trie: &mut Trie, i: usize, op: &Value) -> Result<(), String> {
    let name = text(op, "name", "operation")?;
    let at = format!("operation `{name}`");
    let kind = match text(op, "kind", &at)? {
        "action" => "Action",
        "read-resource" => "ReadResource",
        other => return Err(format!("{at}: unknown kind `{other}`")),
    };
    let privilege = match text(op, "privilege", &at)? {
        "unprivileged-read" => "UnprivilegedRead",
        "ordinary-mutation" => "OrdinaryMutation",
        "privileged" => "Privileged",
        other => return Err(format!("{at}: unknown privilege `{other}`")),
    };
    let constraints = field(op, "constraints", &at)?;
    let mut parameters = String::new();
    let mut parameter_names = BTreeSet::new();
    for parameter in list(op, "parameters", &at)? {
        let pname = text(parameter, "name", &at)?;
        parameter_names.insert(pname);
        let value = value_type(field(parameter, "schema", &at)?, &format!("{at} `{pname}`"))?;
        let binding = match text(parameter, "privilege", &at)? {
            "inherited" => "Inherited",
            "privileged-override" => "PrivilegedOverride",
            other => return Err(format!("{at} `{pname}`: unknown privilege `{other}`")),
        };
        write!(
            parameters,
            "Parameter {{ name: {pname:?}, value: ValueType::{value}, required: {}, \
             privilege: ParameterPrivilege::{binding} }}, ",
            flag(parameter, "required", &at)?
        )
        .map_err(|e| e.to_string())?;
    }

    let surfaces = field(op, "surfaces", &at)?;
    let cli = match surfaces.get("cli") {
        None => "None".to_string(),
        Some(cli) => {
            let path = text(cli, "path", &at)?;
            let hidden = flag(cli, "effective_hidden", &at)?;
            insert(trie, path, (i, None, hidden))?;
            let params = cli_parameters(cli, &parameter_names, &at)?;
            let mut aliases = String::new();
            for (j, alias) in list(cli, "aliases", &at)?.iter().enumerate() {
                let alias_path = text(alias, "path", &at)?;
                let alias_hidden = flag(alias, "effective_hidden", &at)?;
                insert(trie, alias_path, (i, Some(j), alias_hidden))?;
                let alias_at = format!("{at} alias `{alias_path}`");
                let alias_params = cli_parameters(alias, &parameter_names, &alias_at)?;
                let mut defaults = String::new();
                for (key, value) in object(alias, "parameter_defaults", &alias_at)? {
                    if !parameter_names.contains(key.as_str()) {
                        return Err(format!("{alias_at}: default for unknown parameter `{key}`"));
                    }
                    write!(defaults, "({key:?}, {:?}), ", value.to_string())
                        .map_err(|e| e.to_string())?;
                }
                writeln!(
                    out,
                    "static OP_{i}_ALIAS_{j}: Alias = Alias {{ path: {alias_path:?}, hidden: \
                     {alias_hidden}, parameters: &[{alias_params}], defaults: &[{defaults}] }};"
                )
                .map_err(|e| e.to_string())?;
                write!(aliases, "&OP_{i}_ALIAS_{j}, ").map_err(|e| e.to_string())?;
            }
            format!(
                "Some(Command {{ path: {path:?}, hidden: {hidden}, passthrough: {}, parameters: \
                 &[{params}], aliases: &[{aliases}] }})",
                cli.get("passthrough").is_some()
            )
        }
    };
    let mcp = match surfaces.get("mcp") {
        None => "None".to_string(),
        Some(mcp) => format!(
            "Some(Mcp {{ tool: {}, resource: {} }})",
            option(optional_text(mcp, "tool", &at)?),
            option(optional_text(mcp, "resource", &at)?)
        ),
    };
    writeln!(
        out,
        "static OP_{i}: Operation = Operation {{ name: {name:?}, kind: Kind::{kind}, \
         privilege: Privilege::{privilege}, constraints: Constraints {{ interactive: {}, \
         hq_write: {}, secret_material: {}, override_parameters: &{:?} }}, parameters: \
         &[{parameters}], result_schema: {:?}, alias_of: {}, cli: {cli}, mcp: {mcp} }};\n",
        flag(constraints, "interactive", &at)?,
        flag(constraints, "hq_write", &at)?,
        flag(constraints, "secret_material", &at)?,
        strings(constraints, "override_parameters", &at)?,
        text(op, "result_schema", &at)?,
        option(optional_text(op, "alias_of", &at)?),
    )
    .map_err(|e| e.to_string())
}

/// `CliParameter` literals for a CLI projection (a command or an alias).
fn cli_parameters(
    projection: &Value,
    operation_parameters: &BTreeSet<&str>,
    at: &str,
) -> Result<String, String> {
    let map = object(projection, "parameter_map", at)?;
    let mut rendered = String::new();
    for cli_name in strings(projection, "parameters", at)? {
        let parameter = match map.get(cli_name) {
            None => cli_name,
            Some(mapped) => mapped
                .as_str()
                .ok_or_else(|| format!("{at}: `parameter_map.{cli_name}` is not a string"))?,
        };
        if !operation_parameters.contains(parameter) {
            return Err(format!(
                "{at}: CLI parameter `{cli_name}` maps to `{parameter}`, which the operation \
                 does not declare"
            ));
        }
        write!(
            rendered,
            "CliParameter {{ name: {cli_name:?}, parameter: {parameter:?} }}, "
        )
        .map_err(|e| e.to_string())?;
    }
    Ok(rendered)
}

/// The `ValueType` variant for a parameter's schema.
fn value_type(schema: &Value, at: &str) -> Result<&'static str, String> {
    Ok(match schema.get("type") {
        None => "Any",
        Some(Value::String(name)) => match name.as_str() {
            "string" => "String",
            "boolean" => "Boolean",
            "integer" => "Integer",
            "number" => "Number",
            "array" => "Array",
            "object" => "Object",
            other => return Err(format!("{at}: unsupported parameter type `{other}`")),
        },
        Some(other) => return Err(format!("{at}: unsupported parameter type {other}")),
    })
}

fn insert(trie: &mut Trie, path: &str, target: (usize, Option<usize>, bool)) -> Result<(), String> {
    let mut node = trie;
    for word in words(path)? {
        node = node.children.entry(word.to_string()).or_default();
    }
    if node.target.is_some() {
        return Err(format!("command path `{path}` is defined more than once"));
    }
    node.target = Some(target);
    Ok(())
}

/// Marks the `cli_parents` groups in the trie and renders `GROUPS`.
fn groups(catalog: &Value, trie: &mut Trie) -> Result<String, String> {
    let mut rows = BTreeMap::new();
    for parent in list(catalog, "cli_parents", "catalog")? {
        let path = text(parent, "path", "cli_parents")?;
        let at = format!("group `{path}`");
        let hidden = flag(parent, "effective_hidden", &at)?;
        let mut node = &mut *trie;
        for word in words(path)? {
            node = node.children.entry(word.to_string()).or_default();
        }
        if node.group.replace(hidden).is_some() {
            return Err(format!("{at} is listed more than once in `cli_parents`"));
        }
        rows.insert(
            path,
            format!(
                "Group {{ path: {path:?}, hidden: {hidden}, panel: {}, alias_of: {} }}, ",
                option(optional_text(parent, "effective_panel", &at)?),
                option(optional_text(parent, "alias_of", &at)?)
            ),
        );
    }
    Ok(rows.into_values().collect())
}

/// Every proper prefix of a command path is a group or a command.
fn check_prefixes(trie: &Trie, path: &str) -> Result<(), String> {
    for (word, child) in &trie.children {
        let here = if path.is_empty() {
            word.clone()
        } else {
            format!("{path} {word}")
        };
        if !child.children.is_empty() && child.group.is_none() && child.target.is_none() {
            return Err(format!(
                "`{here}` has subcommands but is neither a `cli_parents` group nor a command"
            ));
        }
        check_prefixes(child, &here)?;
    }
    Ok(())
}

/// Renders one `Node` literal, children in word order.
fn node(out: &mut String, word: &str, path: &str, trie: &Trie) -> Result<(), String> {
    let hidden = trie
        .group
        .or(trie.target.map(|(_, _, hidden)| hidden))
        .unwrap_or(false);
    let target = match trie.target {
        None => "None".to_string(),
        Some((i, None, _)) => format!("Some(Target {{ operation: &OP_{i}, alias: None }})"),
        Some((i, Some(j), _)) => {
            format!("Some(Target {{ operation: &OP_{i}, alias: Some(&OP_{i}_ALIAS_{j}) }})")
        }
    };
    write!(
        out,
        "Node {{ word: {word:?}, path: {path:?}, hidden: {hidden}, target: {target}, children: &["
    )
    .map_err(|e| e.to_string())?;
    for (child_word, child) in &trie.children {
        let child_path = if path.is_empty() {
            child_word.clone()
        } else {
            format!("{path} {child_word}")
        };
        node(out, child_word, &child_path, child)?;
        out.push_str(", ");
    }
    out.push_str("] }");
    Ok(())
}

/// Renders the native-ownership table (Rust ADR Decisions 4, 5 and 9 rule 8). Empty until
/// a port lands; bh-fplzbl adds the eligibility refusal and the switch audit log.
fn ownership(out: &mut String, operations: &[&str], native: &[String]) -> Result<(), String> {
    let mut seen = BTreeSet::new();
    for name in native {
        if !operations.contains(&name.as_str()) {
            return Err(format!(
                "native-owned.json lists `{name}`, which the wire release does not define"
            ));
        }
        if !seen.insert(name.as_str()) {
            return Err(format!("native-owned.json lists `{name}` more than once"));
        }
    }
    writeln!(
        out,
        "/// The native-ownership table: operations whose native port is done, in name order.\n\
         static NATIVE_OWNED: &[&str] = &{:?};",
        seen.into_iter().collect::<Vec<_>>()
    )
    .map_err(|e| e.to_string())
}

fn words(path: &str) -> Result<std::str::Split<'_, char>, String> {
    if path.is_empty() || path.split(' ').any(str::is_empty) {
        return Err(format!(
            "command path `{path}` is not single-space separated words"
        ));
    }
    Ok(path.split(' '))
}

fn option(value: Option<&str>) -> String {
    value.map_or_else(|| "None".to_string(), |v| format!("Some({v:?})"))
}

fn field<'v>(value: &'v Value, key: &str, at: &str) -> Result<&'v Value, String> {
    value.get(key).ok_or_else(|| format!("{at}: no `{key}`"))
}

fn text<'v>(value: &'v Value, key: &str, at: &str) -> Result<&'v str, String> {
    field(value, key, at)?
        .as_str()
        .ok_or_else(|| format!("{at}: `{key}` is not a string"))
}

fn optional_text<'v>(value: &'v Value, key: &str, at: &str) -> Result<Option<&'v str>, String> {
    match value.get(key) {
        None | Some(Value::Null) => Ok(None),
        Some(Value::String(s)) => Ok(Some(s)),
        Some(_) => Err(format!("{at}: `{key}` is neither a string nor null")),
    }
}

fn flag(value: &Value, key: &str, at: &str) -> Result<bool, String> {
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

fn object<'v>(value: &'v Value, key: &str, at: &str) -> Result<&'v Map<String, Value>, String> {
    field(value, key, at)?
        .as_object()
        .ok_or_else(|| format!("{at}: `{key}` is not an object"))
}

fn strings<'v>(value: &'v Value, key: &str, at: &str) -> Result<Vec<&'v str>, String> {
    list(value, key, at)?
        .iter()
        .map(|v| {
            v.as_str()
                .ok_or_else(|| format!("{at}: `{key}` holds a non-string"))
        })
        .collect()
}
