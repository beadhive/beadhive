//! The build's catalog checks (bh-sywt02): `build.rs` refuses a deprecated `latest` and a
//! catalog that fails its schema, and the generated tree covers every operation of the
//! release it ships.
//!
//! The refusals are tested on the modules `build.rs` itself runs (`buildscript/*.rs`,
//! compiled here by `#[path]`): `build.rs` propagates each of their errors out of `main`,
//! which fails the build. The inputs are the crate's vendored copies of the wire release,
//! mutated in memory; nothing is written.
#![allow(clippy::unwrap_used, clippy::expect_used, clippy::panic)]

#[path = "../buildscript/audit.rs"]
#[allow(dead_code, unreachable_pub)]
mod audit;
#[path = "../buildscript/codegen.rs"]
#[allow(dead_code, unreachable_pub)]
mod codegen;
#[path = "../buildscript/hint.rs"]
#[allow(dead_code, unreachable_pub)]
mod hint;
#[path = "../buildscript/schema.rs"]
#[allow(dead_code, unreachable_pub)]
mod schema;
#[path = "../buildscript/wire.rs"]
#[allow(dead_code, unreachable_pub)]
mod wire;

use std::collections::BTreeSet;
use std::fs;
use std::path::PathBuf;

use beadhive::catalog;
use serde_json::{json, Value};

fn vendored(rel: &str) -> Value {
    let path = PathBuf::from(env!("CARGO_MANIFEST_DIR"))
        .join("vendor")
        .join(rel);
    serde_json::from_str(&fs::read_to_string(&path).unwrap()).unwrap()
}

fn index() -> Value {
    vendored("wire/index.json")
}

fn latest() -> String {
    wire::latest_release(&index()).unwrap()
}

fn catalog_json() -> Value {
    vendored(&format!("wire/v{}/operation-catalog-v1.json", latest()))
}

fn schema_json() -> Value {
    vendored(&format!(
        "wire/v{}/operation-catalog-v1.schema.json",
        latest()
    ))
}

/// The value at JSON pointer `pointer`.
fn at<'v>(value: &'v Value, pointer: &str) -> &'v Value {
    value
        .pointer(pointer)
        .unwrap_or_else(|| panic!("no {pointer}"))
}

/// The value at JSON pointer `pointer`, to mutate.
fn at_mut<'v>(value: &'v mut Value, pointer: &str) -> &'v mut Value {
    value
        .pointer_mut(pointer)
        .unwrap_or_else(|| panic!("no {pointer}"))
}

/// Sets the field `key` of the object at `pointer`.
fn set(value: &mut Value, pointer: &str, key: &str, new: Value) {
    at_mut(value, pointer)
        .as_object_mut()
        .unwrap()
        .insert(key.to_string(), new);
}

fn text<'v>(value: &'v Value, pointer: &str) -> &'v str {
    at(value, pointer).as_str().unwrap()
}

fn array<'v>(value: &'v Value, pointer: &str) -> &'v [Value] {
    at(value, pointer).as_array().unwrap()
}

/// The first operation, and its CLI projection.
const OP: &str = "/operations/0";
const CLI: &str = "/operations/0/surfaces/cli";

// --- a deprecated `latest` -----------------------------------------------------------

#[test]
fn the_shipped_latest_is_not_deprecated_and_is_compiled_in() {
    assert_eq!(latest(), beadhive::WIRE_RELEASE);
}

#[test]
fn a_deprecated_latest_fails_the_build() {
    let mut index = index();
    let latest = latest();
    let entry = at_mut(&mut index, "/releases")
        .as_array_mut()
        .unwrap()
        .iter_mut()
        .find(|r| r.get("version") == Some(&json!(latest)))
        .unwrap();
    set(entry, "", "deprecated", Value::Bool(true));
    let err = wire::latest_release(&index).unwrap_err();
    assert!(
        err.contains(&format!("`latest` {latest} is deprecated")),
        "{err}"
    );
    assert!(wire::deprecated_releases(&index).unwrap().contains(&latest));
}

#[test]
fn a_latest_without_a_release_entry_fails_the_build() {
    let mut index = index();
    set(&mut index, "", "latest", json!("99.0.0"));
    let err = wire::latest_release(&index).unwrap_err();
    assert!(err.contains("the deprecation check cannot run"), "{err}");
}

// --- a schema-invalid catalog --------------------------------------------------------

#[test]
fn the_shipped_catalog_satisfies_its_schema() {
    schema::validate(&schema_json(), &catalog_json()).unwrap();
}

/// Each mutation breaks one schema rule; each must be refused with its instance path.
#[test]
fn a_schema_invalid_catalog_fails_the_build() {
    type Mutation = fn(&mut Value);
    let cases: &[(&str, Mutation, &str)] = &[
        (
            "unknown kind",
            |c| set(c, OP, "kind", json!("teleport")),
            "/operations/0/kind",
        ),
        (
            "missing privilege",
            |c| {
                at_mut(c, OP).as_object_mut().unwrap().remove("privilege");
            },
            "missing required property `privilege`",
        ),
        (
            "extra property",
            |c| set(c, OP, "sneaky", json!(1)),
            "property `sneaky` is not allowed",
        ),
        (
            "bad name pattern",
            |c| set(c, OP, "name", json!("Work Claim")),
            "does not match",
        ),
        (
            "wrong type",
            |c| set(c, "/operations/0/constraints", "hq_write", json!("no")),
            "is not of type boolean",
        ),
        (
            "wrong format_version",
            |c| set(c, "", "format_version", json!(2)),
            "/format_version",
        ),
        (
            "empty surfaces",
            |c| set(c, OP, "surfaces", json!({})),
            "minProperties",
        ),
        // An if/then/else rule: `fine` granularity must carry a null reason.
        (
            "conditional rule",
            |c| {
                let granularity = json!({"mode": "fine", "reason": "because"});
                set(c, CLI, "granularity", granularity);
            },
            "/granularity/reason",
        ),
        // An anyOf rule: an MCP projection needs a tool or a resource.
        (
            "anyOf rule",
            |c| {
                let ops = at_mut(c, "/operations").as_array_mut().unwrap();
                let mcp = ops
                    .iter_mut()
                    .find_map(|op| op.pointer_mut("/surfaces/mcp"))
                    .unwrap();
                let mcp = mcp.as_object_mut().unwrap();
                mcp.remove("tool");
                mcp.remove("resource");
            },
            "matches none of `anyOf`",
        ),
    ];
    let schema = schema_json();
    for (name, mutate, expected) in cases {
        let mut catalog = catalog_json();
        mutate(&mut catalog);
        let err = schema::validate(&schema, &catalog)
            .err()
            .unwrap_or_else(|| panic!("{name}: a schema-invalid catalog passed"));
        assert!(err.contains(expected), "{name}: {err}");
    }
}

#[test]
fn a_schema_the_validator_cannot_apply_fails_instead_of_passing() {
    let catalog = catalog_json();
    let mut schema = schema_json();
    set(
        &mut schema,
        "/$defs/Operation",
        "dependentRequired",
        json!({"name": ["kind"]}),
    );
    let err = schema::validate(&schema, &catalog).unwrap_err();
    assert!(
        err.contains("`dependentRequired` is not supported"),
        "{err}"
    );

    let mut schema = schema_json();
    set(&mut schema, "/$defs/Operation", "required", json!("name"));
    let err = schema::validate(&schema, &catalog).unwrap_err();
    assert!(err.contains("malformed `required`"), "{err}");

    let mut schema = schema_json();
    set(&mut schema, "/$defs/Operation", "type", json!("dict"));
    let err = schema::validate(&schema, &catalog).unwrap_err();
    assert!(err.contains("malformed `type`"), "{err}");

    let mut schema = schema_json();
    set(
        &mut schema,
        "/properties/operations",
        "items",
        json!({"$ref": "other.json#/x"}),
    );
    let err = schema::validate(&schema, &catalog).unwrap_err();
    assert!(err.contains("only a local"), "{err}");

    let mut schema = schema_json();
    set(
        &mut schema,
        "/properties/operations",
        "items",
        json!({"$ref": "#/$defs/Nope"}),
    );
    let err = schema::validate(&schema, &catalog).unwrap_err();
    assert!(err.contains("resolves to nothing"), "{err}");
}

// --- the generated tree's cross-reference checks ---------------------------------------

#[test]
fn the_shipped_catalog_generates() {
    let generated = codegen::generate(&catalog_json(), &[], "").unwrap();
    assert_eq!(
        generated.operations,
        array(&catalog_json(), "/operations").len()
    );
}

#[test]
fn a_duplicate_command_path_fails_the_build() {
    let mut catalog = catalog_json();
    let path = at(&catalog, "/operations/1/surfaces/cli/path").clone();
    set(&mut catalog, CLI, "path", path);
    let err = codegen::generate(&catalog, &[], "").unwrap_err();
    assert!(err.contains("is defined more than once"), "{err}");
}

#[test]
fn an_unmapped_cli_parameter_fails_the_build() {
    let mut catalog = catalog_json();
    let parameters = at_mut(&mut catalog, "/operations/0/surfaces/cli/parameters");
    parameters.as_array_mut().unwrap().push(json!("phantom"));
    let err = codegen::generate(&catalog, &[], "").unwrap_err();
    assert!(err.contains("`phantom`"), "{err}");
}

#[test]
fn a_subcommand_under_no_group_fails_the_build() {
    let mut catalog = catalog_json();
    set(&mut catalog, CLI, "path", json!("orphan group verb"));
    let err = codegen::generate(&catalog, &[], "").unwrap_err();
    assert!(
        err.contains("neither a `cli_parents` group nor a command"),
        "{err}"
    );
}

#[test]
fn an_unknown_or_repeated_owned_operation_fails_the_build() {
    let catalog = catalog_json();
    let err = codegen::generate(&catalog, &["no.such-op".into()], "").unwrap_err();
    assert!(err.contains("does not define"), "{err}");
    let twice = vec!["work.claim".to_string(), "work.claim".to_string()];
    let err = codegen::generate(&catalog, &twice, "").unwrap_err();
    assert!(err.contains("more than once"), "{err}");
}

// --- the ownership table and its switch audit log (bh-fplzbl) --------------------------

/// One well-formed audit line.
fn line(operation: &str, direction: &str) -> String {
    format!(
        "{{\"operation\":\"{operation}\",\"direction\":\"{direction}\",\"release\":\"0.47.0\",\"bead\":\"bh-test01\",\"corpus_verdict\":\"pass\",\"approver\":\"operator\"}}\n"
    )
}

fn owned(names: &[&str]) -> Vec<String> {
    names.iter().map(|n| (*n).to_string()).collect()
}

/// The first operation of the catalog that is eligible to be native-owned.
fn eligible(catalog: &Value) -> String {
    array(catalog, "/operations")
        .iter()
        .find(|op| {
            text(op, "/privilege") != "privileged"
                && ["hq_write", "interactive", "secret_material"]
                    .iter()
                    .all(|k| !at(op, &format!("/constraints/{k}")).as_bool().unwrap())
        })
        .map(|op| text(op, "/name").to_string())
        .unwrap()
}

#[test]
fn the_shipped_table_and_log_agree() {
    let table = vendored("native-owned.json");
    let native: Vec<String> = array(&table, "/native")
        .iter()
        .map(|op| op.as_str().unwrap().to_string())
        .collect();
    let log = fs::read_to_string(
        PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("vendor/native-audit.ndjson"),
    )
    .unwrap();
    audit::check(&log, &native).unwrap();
    assert_eq!(catalog::native_owned(), native);
    // Every entry is a whole line (the log is append-only NDJSON).
    assert!(log.is_empty() || log.ends_with('\n'));
}

#[test]
fn a_table_entry_without_an_audit_entry_fails_the_build() {
    let catalog = catalog_json();
    let op = eligible(&catalog);
    let err = codegen::generate(&catalog, std::slice::from_ref(&op), "").unwrap_err();
    assert!(err.contains("no `to-rust` audit entry"), "{err}");
    assert!(err.contains(&op), "{err}");
    // An entry for a different operation does not cover it.
    let other = line("some.other-op", "to-rust");
    let err = codegen::generate(&catalog, &[op], &other).unwrap_err();
    assert!(err.contains("no `to-rust` audit entry"), "{err}");
}

#[test]
fn an_audited_table_entry_builds_and_is_compiled_in_order() {
    let catalog = catalog_json();
    let op = eligible(&catalog);
    let log = line(&op, "to-rust");
    let generated = codegen::generate(&catalog, std::slice::from_ref(&op), &log).unwrap();
    assert!(generated.source.contains(&format!("{:?}", [op.as_str()])));
}

#[test]
fn an_audit_entry_the_table_does_not_reflect_fails_the_build() {
    let catalog = catalog_json();
    let op = eligible(&catalog);
    // Removing a native operation without a `to-python` entry.
    let err = codegen::generate(&catalog, &[], &line(&op, "to-rust")).unwrap_err();
    assert!(err.contains("`to-python` entry"), "{err}");
    // With the entry, the table may be empty again.
    let log = format!("{}{}", line(&op, "to-rust"), line(&op, "to-python"));
    codegen::generate(&catalog, &[], &log).unwrap();
}

#[test]
fn an_audit_log_that_cannot_replay_fails() {
    let twice = format!("{}{}", line("a.b", "to-rust"), line("a.b", "to-rust"));
    assert!(audit::check(&twice, &owned(&["a.b"]))
        .unwrap_err()
        .contains("twice"));
    let never = line("a.b", "to-python");
    assert!(audit::check(&never, &[])
        .unwrap_err()
        .contains("never native"));
}

#[test]
fn a_malformed_audit_log_fails_closed() {
    let good = line("a.b", "to-rust");
    let cases: Vec<(String, &str)> = vec![
        (good.trim_end().to_string(), "line feed"),
        (format!("{good}\n"), "not a valid JSON object"),
        ("[]\n".into(), "expected a JSON object"),
        ("\"bead\"\n".into(), "expected a JSON object"),
        ("{not json}\n".into(), "not a valid JSON object"),
        (good.replace("\"bead\":\"bh-test01\",", ""), "`bead`"),
        (good.replace("bh-test01", ""), "empty"),
        (good.replace("bh-test01", " bh-test01"), "whitespace"),
        (good.replace("to-rust", "sideways"), "`direction`"),
        (good.replace("\"pass\"", "\"maybe\""), "`corpus_verdict`"),
        (
            good.replace("\"pass\"", "\"drift\""),
            "needs corpus_verdict",
        ),
        (
            good.replace("\"bead\"", "\"extra\":\"x\",\"bead\""),
            "unknown field",
        ),
        (good.replace("\"bh-test01\"", "7"), "not a string"),
        (good.replace("\"bh-test01\"", "{}"), "not a string"),
        (good.replace('\n', "\r\n"), "CRLF"),
    ];
    // A repeated key, however it is spelled: the parser compares keys after unescaping,
    // and whitespace around the colon (space, TAB, a bare CR) is not part of a key.
    let bead = "duplicate key `bead`";
    let dup = |first: &str| good.replace("\"bead\"", &format!("{first}\"bh-test02\",\"bead\""));
    let duplicates = [
        (dup("\"bead\":"), bead),
        (dup("\"bead\" :"), bead),
        (dup("\"bead\"\t:"), bead),
        (dup("\"bead\"\r:"), bead),
        (dup("\"bead\": "), bead),
        (dup("\"b\\u0065ad\":"), bead),
        (dup("\"\\u0062\\u0065\\u0061\\u0064\":"), bead),
        (dup("\"\\u0062e\\u0061d\" \t:\t"), bead),
        // The escaped spelling second, with the same value as the first.
        (
            good.replace("\"bead\"", "\"bead\":\"bh-test01\",\"b\\u0065ad\""),
            bead,
        ),
        (
            good.replace(
                "\"operation\":\"a.b\"",
                "\"operation\":\"a.b\",\"operation\":\"a.b\"",
            ),
            "duplicate key `operation`",
        ),
        // A nested object (the format has none: every value is a string) cannot hide a
        // repeated key either: it fails as a non-string value or an unknown field.
        (
            good.replace("\"bh-test01\"", "{\"bead\":\"x\",\"bead\":\"y\"}"),
            "not a string",
        ),
        (
            good.replace("\"bead\"", "\"extra\":{\"bead\":\"x\"},\"bead\""),
            "unknown field",
        ),
    ];
    for (log, want) in cases.into_iter().chain(duplicates) {
        let err = audit::check(&log, &owned(&["a.b"])).unwrap_err();
        assert!(err.contains(want), "{want}: {err}");
    }
}

// --- always-delegate operations cannot be native-owned (ADR Decision 5, A13) -----------

/// Marks the operation `name` as carrying `constraint` or the privileged privilege.
fn tainted(catalog: &Value, name: &str, how: &str) -> Value {
    let mut catalog = catalog.clone();
    let index = array(&catalog, "/operations")
        .iter()
        .position(|op| text(op, "/name") == name)
        .unwrap();
    let op = format!("/operations/{index}");
    if how == "privileged" {
        set(&mut catalog, &op, "privilege", json!("privileged"));
    } else {
        set(
            &mut catalog,
            &format!("{op}/constraints"),
            how,
            Value::Bool(true),
        );
    }
    catalog
}

#[test]
fn an_always_delegate_operation_cannot_enter_the_table() {
    let catalog = catalog_json();
    let op = eligible(&catalog);
    let log = line(&op, "to-rust");
    codegen::generate(&catalog, std::slice::from_ref(&op), &log).unwrap();
    for how in ["hq_write", "interactive", "secret_material", "privileged"] {
        // Even with a well-formed audit entry, the table is refused.
        let err = codegen::generate(
            &tainted(&catalog, &op, how),
            std::slice::from_ref(&op),
            &log,
        )
        .unwrap_err();
        assert!(err.contains("always delegates"), "{how}: {err}");
        assert!(err.contains(&op), "{how}: {err}");
    }
}

#[test]
fn the_shipped_catalog_refuses_every_always_delegate_operation() {
    let catalog = catalog_json();
    let mut refused = 0;
    for op in array(&catalog, "/operations") {
        let name = text(op, "/name");
        let flagged = ["hq_write", "interactive", "secret_material"]
            .iter()
            .any(|k| at(op, &format!("/constraints/{k}")).as_bool().unwrap())
            || (text(op, "/privilege") == "privileged"
                && !codegen::PRIVILEGED_EXEMPT.contains(&name));
        if flagged {
            let err = codegen::generate(&catalog, &[name.to_string()], &line(name, "to-rust"))
                .unwrap_err();
            assert!(err.contains("always delegates"), "{name}: {err}");
            refused += 1;
        }
    }
    assert!(refused > 0);
}

#[test]
fn the_four_local_release_pointer_operations_are_exempt_from_the_privileged_clause() {
    // The list itself is pinned: ADR A13 names exactly these four.
    assert_eq!(
        codegen::PRIVILEGED_EXEMPT,
        [
            "host.runtime.prune",
            "host.runtime.rollback",
            "host.runtime.status",
            "host.runtime.switch",
        ]
    );
    let catalog = catalog_json();
    for name in codegen::PRIVILEGED_EXEMPT {
        let op = array(&catalog, "/operations")
            .iter()
            .find(|op| text(op, "/name") == name)
            .unwrap_or_else(|| panic!("{name} is not in the catalog"));
        assert_eq!(text(op, "/privilege"), "privileged", "{name}");
        codegen::generate(&catalog, &[name.to_string()], &line(name, "to-rust")).unwrap();
        // The exemption covers the privileged clause only: a constraint still refuses.
        for how in ["hq_write", "interactive", "secret_material"] {
            let err = codegen::generate(
                &tainted(&catalog, name, how),
                &[name.to_string()],
                &line(name, "to-rust"),
            )
            .unwrap_err();
            assert!(err.contains("always delegates"), "{name} {how}: {err}");
        }
    }
    // The list is closed: the other `host.runtime` operations still delegate.
    for name in [
        "host.runtime.stage",
        "host.runtime.confirm",
        "host.runtime.adopt",
        "host.runtime.unadopt",
        "host.runtime.launcher-restore",
        "host.release-upgrade",
    ] {
        let err =
            codegen::generate(&catalog, &[name.to_string()], &line(name, "to-rust")).unwrap_err();
        assert!(err.contains("always delegates"), "{name}: {err}");
    }
}

// --- coverage: the compiled-in tree against the release it was built from -------------

/// Every operation of the release is compiled in, with its facts, and every CLI path
/// (aliases included) resolves through the tree to it. The count is the release's own,
/// not a constant.
#[test]
fn the_generated_tree_covers_every_operation_of_the_release() {
    let catalog = catalog_json();
    let operations = array(&catalog, "/operations");
    assert_eq!(catalog::operations().len(), operations.len());
    assert_eq!(beadhive::OPERATIONS_TOTAL, operations.len());

    let mut paths = 0;
    for op in operations {
        let name = text(op, "/name");
        let compiled = catalog::operation(name).unwrap_or_else(|| panic!("{name} missing"));
        assert_eq!(compiled.parameters.len(), array(op, "/parameters").len());
        let kind = match compiled.kind {
            catalog::Kind::Action => "action",
            catalog::Kind::ReadResource => "read-resource",
        };
        assert_eq!(kind, text(op, "/kind"), "{name}");
        let privilege = match compiled.privilege {
            catalog::Privilege::UnprivilegedRead => "unprivileged-read",
            catalog::Privilege::OrdinaryMutation => "ordinary-mutation",
            catalog::Privilege::Privileged => "privileged",
        };
        assert_eq!(privilege, text(op, "/privilege"), "{name}");
        let flag = |pointer: &str| at(op, pointer).as_bool().unwrap();
        let constraints = &compiled.constraints;
        assert_eq!(
            constraints.interactive,
            flag("/constraints/interactive"),
            "{name}"
        );
        assert_eq!(
            constraints.hq_write,
            flag("/constraints/hq_write"),
            "{name}"
        );
        assert_eq!(
            constraints.secret_material,
            flag("/constraints/secret_material"),
            "{name}"
        );
        assert_eq!(
            compiled.mcp.is_some(),
            op.pointer("/surfaces/mcp").is_some(),
            "{name}"
        );

        let Some(cli) = op.pointer("/surfaces/cli") else {
            assert!(compiled.cli.is_none(), "{name}");
            continue;
        };
        let command = compiled.cli.as_ref().unwrap();
        let mut projections = vec![(cli, None)];
        for alias in array(cli, "/aliases") {
            projections.push((alias, Some(text(alias, "/path"))));
        }
        assert_eq!(command.aliases.len(), projections.len() - 1, "{name}");
        for (projection, alias) in projections {
            let path = text(projection, "/path");
            let target = catalog::command(path).unwrap_or_else(|| panic!("`{path}` missing"));
            assert_eq!(target.operation.name, name, "{path}");
            assert_eq!(target.alias.map(|a| a.path), alias, "{path}");
            let cli_names: Vec<&str> = array(projection, "/parameters")
                .iter()
                .map(|p| p.as_str().unwrap())
                .collect();
            let compiled_names: Vec<&str> = target.parameters().iter().map(|p| p.name).collect();
            assert_eq!(compiled_names, cli_names, "{path}");
            let hidden = at(projection, "/effective_hidden").as_bool().unwrap();
            assert_eq!(target.hidden(), hidden, "{path}");
            paths += 1;
        }
    }
    assert_eq!(count_targets(catalog::tree()), paths);

    let groups: BTreeSet<&str> = array(&catalog, "/cli_parents")
        .iter()
        .map(|g| text(g, "/path"))
        .collect();
    let compiled: BTreeSet<&str> = catalog::groups().iter().map(|g| g.path).collect();
    assert_eq!(compiled, groups);
}

fn count_targets(node: &catalog::Node) -> usize {
    usize::from(node.target.is_some()) + node.children.iter().map(count_targets).sum::<usize>()
}

// --- bh-tprdxv: passthrough settings and the conventional flag spellings ---------------

/// The index of the first operation whose CLI command is a passthrough.
fn first_passthrough(catalog: &Value) -> usize {
    array(catalog, "/operations")
        .iter()
        .position(|op| op.pointer("/surfaces/cli/passthrough").is_some())
        .unwrap()
}

#[test]
fn a_passthrough_mode_the_build_does_not_know_fails_the_build() {
    let mut catalog = catalog_json();
    let pointer = format!(
        "/operations/{}/surfaces/cli/passthrough",
        first_passthrough(&catalog)
    );
    set(&mut catalog, &pointer, "mode", json!("rewrite-argv"));
    let err = codegen::generate(&catalog, &[], "").unwrap_err();
    assert!(err.contains("unknown mode `rewrite-argv`"), "{err}");
}

/// `policy` is an open object in the schema, so the build checks the spellings' shape
/// itself and refuses anything it would otherwise drop or misread.
#[test]
fn a_malformed_conventional_spelling_fails_the_build() {
    const TABLE: &str = "/policy/naming/parameters";
    type Plant = fn(&mut Value);
    let cases: [(&str, Plant); 7] = [
        ("unknown key `alias`", |c| {
            set(c, &format!("{TABLE}/force"), "alias", json!("--overwrite"));
        }),
        ("is not a long flag", |c| {
            set(c, &format!("{TABLE}/force"), "flag", json!("-force"));
        }),
        ("is not a short flag", |c| {
            set(c, &format!("{TABLE}/force"), "short", json!("--f"));
        }),
        ("is not a short flag", |c| {
            set(c, &format!("{TABLE}/force"), "short", json!(true));
        }),
        ("no `name`", |c| {
            at_mut(c, &format!("{TABLE}/force"))
                .as_object_mut()
                .unwrap()
                .remove("name");
        }),
        ("`force` is spelled more than once", |c| {
            set(
                c,
                TABLE,
                "overwrite",
                json!({"name": "force", "flag": "--overwrite"}),
            );
        }),
        ("policy.naming.parameters is empty", |c| {
            set(c, "/policy/naming", "parameters", json!({}));
        }),
    ];
    for (expected, plant) in cases {
        let mut catalog = catalog_json();
        plant(&mut catalog);
        let err = codegen::generate(&catalog, &[], "").unwrap_err();
        assert!(err.contains(expected), "{expected}: {err}");
    }
}

/// The compiled-in spellings and passthrough settings are the release's own.
#[test]
fn the_generated_spellings_and_passthrough_are_the_releases() {
    let catalog = catalog_json();
    let table = at(&catalog, "/policy/naming/parameters")
        .as_object()
        .unwrap();
    assert_eq!(catalog::spellings().len(), table.len());
    for (convention, entry) in table {
        let spelling = catalog::spelling(text(entry, "/name")).unwrap();
        assert_eq!(spelling.convention, convention);
        assert_eq!(spelling.flag, text(entry, "/flag"), "{convention}");
        match (entry.get("short"), spelling.short) {
            (None, catalog::Short::Unspecified)
            | (Some(Value::Null), catalog::Short::Forbidden) => {}
            (Some(Value::String(declared)), catalog::Short::Flag(generated)) => {
                assert_eq!(generated, declared, "{convention}");
            }
            (declared, generated) => panic!("{convention}: {declared:?} against {generated:?}"),
        }
    }

    let mut passthrough = 0;
    for op in array(&catalog, "/operations") {
        let Some(cli) = op.pointer("/surfaces/cli") else {
            continue;
        };
        let name = text(op, "/name");
        let compiled = catalog::operation(name).unwrap().cli.as_ref().unwrap();
        match (cli.get("passthrough"), compiled.passthrough) {
            (None, None) => {}
            (Some(declared), Some(generated)) => {
                assert_eq!(text(declared, "/mode"), "opaque-argv", "{name}");
                assert_eq!(
                    generated.mode,
                    catalog::PassthroughMode::OpaqueArgv,
                    "{name}"
                );
                let flag = |key: &str| declared.get(key).and_then(Value::as_bool).unwrap();
                assert_eq!(
                    generated.allow_extra_args,
                    flag("allow_extra_args"),
                    "{name}"
                );
                assert_eq!(
                    generated.ignore_unknown_options,
                    flag("ignore_unknown_options"),
                    "{name}"
                );
                passthrough += 1;
            }
            (declared, generated) => panic!("{name}: {declared:?} against {generated:?}"),
        }
    }
    assert!(
        passthrough > 0,
        "the release declares no passthrough command"
    );
}

// --- bh-fplzbl: the vendored copies match their repo sources ---------------------------

/// A vendor-only edit selects only the `rust` key, which does not run
/// `sync-crate-vendor.py --check`, so this test byte-compares each vendored ownership
/// input with its `tests/oracle` source. It skips only when the repo copy is absent,
/// which is the `cargo package` tarball (it holds `crates/beadhive` alone).
#[test]
fn the_vendored_ownership_inputs_match_their_oracle_sources() {
    let manifest = PathBuf::from(env!("CARGO_MANIFEST_DIR"));
    let oracle = manifest.join("../../tests/oracle");
    let mut compared = 0;
    for name in ["native-owned.json", "native-audit.ndjson"] {
        let source = oracle.join(name);
        if !source.is_file() {
            eprintln!(
                "skip {name}: {} is absent (the cargo package tarball holds crates/beadhive only)",
                source.display()
            );
            continue;
        }
        let vendor = fs::read(manifest.join("vendor").join(name)).unwrap();
        assert_eq!(
            vendor,
            fs::read(&source).unwrap(),
            "vendor/{name} differs from tests/oracle/{name}; run `python3 scripts/sync-crate-vendor.py --sync`"
        );
        compared += 1;
    }
    assert!(compared == 0 || compared == 2, "partial oracle checkout");
}

// --- the AGF hint asset (bh-26q57x) ----------------------------------------------------

#[test]
fn the_shipped_hint_asset_builds_and_matches_the_vendored_text() {
    let asset = fs::read_to_string(
        PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("vendor/assets/AGF-hint.md"),
    )
    .unwrap();
    let body = hint::body(&asset).unwrap();
    assert!(body.starts_with("## AGF"), "{body}");
}

#[test]
fn the_hint_helper_strips_markers_and_accepts_crlf() {
    assert_eq!(
        hint::body("<!-- marker -->\r\nline one\r\n\nline two\r\n<!-- end -->\n  \n").unwrap(),
        "line one\n\nline two"
    );
    assert!(hint::body("<!-- only -->\n \n")
        .unwrap_err()
        .contains("no hint text"));
}

#[test]
fn a_hint_asset_where_python_and_rust_split_differently_fails_the_build() {
    for bad in [
        "a\rb",
        "a\r",
        "a\x0bb",
        "a\x0cb",
        "a\x1cb",
        "a\x1fb",
        "a\u{85}b",
        "a\u{2028}b",
        "a\u{2029}b",
    ] {
        let err = hint::body(bad).unwrap_err();
        assert!(err.contains("read differently"), "{bad:?}: {err}");
    }
}
