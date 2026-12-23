//! The post-1.3 omission tables cannot drift from the pinned spec: every request input
//! the spec gives a `default` is either one bd 1.3.x already knew or one the session's
//! omission tables name ([`POST_1_3_DEFAULTED_PARAMS`], [`POST_1_3_DEFAULTED_MEMBERS`]).
//! A spec bump that adds a defaulted input fails here until it is classified, because bd
//! 1.3.x refuses an input it does not know with `400 unknown_parameter`. Mirrors the
//! Python `test_every_post_1_3_defaulted_input_is_omitted_at_its_default`
//! (packages/beadhive-beads-client/tests/test_session.py), whose known set this is, keyed
//! the way the Rust tables are: `Schema.member` for body members, `operationId.param`
//! (the wire name) for query and path parameters.
#![allow(clippy::unwrap_used, clippy::expect_used, clippy::panic)]

use std::collections::BTreeSet;
use std::path::Path;

use beadhive::bd_api_v0::session::{POST_1_3_DEFAULTED_MEMBERS, POST_1_3_DEFAULTED_PARAMS};
use serde_json::Value;

/// Every defaulted request input the bd 1.3.0 spec already had. A 1.3.x server knows
/// each, so sending it at its default is safe; anything defaulted beyond this set must be
/// in an omission table. The Python `_DEFAULTED_INPUTS_KNOWN_TO_1_3`.
const DEFAULTED_INPUTS_KNOWN_TO_1_3: &[&str] = &[
    "ApplyBatchRequest.force_id_prefix",
    "ApplyBatchRequest.skip_per_edge_cycle_check",
    "ApplyCloseItem.force",
    "ApplyCreateItem.ephemeral",
    "ApplyCreateItem.no_history",
    "ApplyUpdateItem.force_assignee_transfer",
    "ApplyUpdateItem.force_close_policy",
    "BatchCloseRequest.force",
    "CloseIssueRequest.force",
    "CreateIssueDependency.reverse",
    "CreateIssueRequest.ephemeral",
    "CreateIssueRequest.force_id_prefix",
    "CreateIssueRequest.inherit_labels_from_parent",
    "CreateIssueRequest.no_history",
    "DeleteIssuesRequest.cascade",
    "DeleteIssuesRequest.dry_run",
    "DeleteIssuesRequest.force",
    "ReleaseIssueRequest.force",
    "SweepRequest.dry_run",
    "SweepRequest.protect_referenced",
    "UpdateIssueRequest.force_assignee_transfer",
    "UpdateIssueRequest.force_close_policy",
    "claimNextIssue.include_deferred",
    "claimNextIssue.include_ephemeral",
    "claimNextIssue.sort",
    "countIssues.empty_description",
    "countIssues.include_infra",
    "countIssues.no_assignee",
    "countIssues.no_labels",
    "countReadyWork.include_deferred",
    "countReadyWork.include_ephemeral",
    "getDependencyTree.direction",
    "getDependencyTree.max_depth",
    "getIssue.brief_deps",
    "getIssue.include_comments",
    "getIssue.include_dependents",
    "getStats.skip_blocked",
    "listEvents.limit",
    "listIssues.all",
    "listIssues.brief",
    "listIssues.include_ephemeral",
    "listIssues.include_gates",
    "listIssues.include_infra",
    "listIssues.include_templates",
    "listIssues.limit",
    "listIssues.sort",
    "listReadyWork.brief",
    "listReadyWork.include_deferred",
    "listReadyWork.include_ephemeral",
    "listReadyWork.limit",
    "listReadyWork.sort",
    "queryIssues.all",
    "queryIssues.limit",
    "queryIssues.reverse",
];

const METHODS: [&str; 5] = ["get", "post", "put", "patch", "delete"];

/// The pinned spec the generated code is built from (the drift check pins its digest).
fn spec() -> Value {
    let path = Path::new(env!("CARGO_MANIFEST_DIR"))
        .join("../../packages/beadhive-beads-client/spec/openapi.v0.yaml");
    let text = std::fs::read_to_string(&path).unwrap();
    serde_saphyr::from_str(&text).unwrap()
}

/// `value`, with a local `$ref` (`#/components/...`) followed until it is not one.
fn resolve<'a>(spec: &'a Value, mut value: &'a Value) -> &'a Value {
    while let Some(reference) = value.get("$ref").and_then(Value::as_str) {
        let pointer = reference.strip_prefix('#').unwrap();
        value = spec
            .pointer(pointer)
            .unwrap_or_else(|| panic!("unresolved {reference}"));
    }
    value
}

/// `Schema.member` for every component schema property with a `default`, and
/// `operationId.param` for every operation parameter whose schema has one.
fn spec_defaulted_inputs(spec: &Value) -> BTreeSet<String> {
    let mut found = BTreeSet::new();
    let schemas = spec.pointer("/components/schemas").unwrap();
    for (name, schema) in schemas.as_object().unwrap() {
        let schema = resolve(spec, schema);
        let Some(properties) = schema.get("properties").and_then(Value::as_object) else {
            continue;
        };
        for (member, property) in properties {
            if property.get("default").is_some() {
                found.insert(format!("{name}.{member}"));
            }
        }
    }
    for item in spec.get("paths").unwrap().as_object().unwrap().values() {
        let shared = item.get("parameters").and_then(Value::as_array);
        for method in METHODS {
            let Some(operation) = item.get(method) else {
                continue;
            };
            let id = operation.get("operationId").unwrap().as_str().unwrap();
            let own = operation.get("parameters").and_then(Value::as_array);
            for parameter in shared.into_iter().chain(own).flatten() {
                let parameter = resolve(spec, parameter);
                let Some(schema) = parameter.get("schema") else {
                    continue;
                };
                if schema.get("default").is_some() || resolve(spec, schema).get("default").is_some()
                {
                    let name = parameter.get("name").unwrap().as_str().unwrap();
                    found.insert(format!("{id}.{name}"));
                }
            }
        }
    }
    found
}

#[test]
fn every_post_1_3_defaulted_input_is_in_an_omission_table() {
    let omitted: BTreeSet<String> = POST_1_3_DEFAULTED_MEMBERS
        .iter()
        .chain(POST_1_3_DEFAULTED_PARAMS)
        .flat_map(|(owner, names)| names.iter().map(move |name| format!("{owner}.{name}")))
        .collect();
    let known: BTreeSet<String> = DEFAULTED_INPUTS_KNOWN_TO_1_3
        .iter()
        .map(|input| (*input).to_owned())
        .collect();
    assert_eq!(
        known.len(),
        DEFAULTED_INPUTS_KNOWN_TO_1_3.len(),
        "duplicate"
    );
    assert!(
        omitted.is_disjoint(&known),
        "{:?}",
        omitted.intersection(&known).collect::<Vec<_>>()
    );

    let derived = spec_defaulted_inputs(&spec());
    let classified: BTreeSet<String> = omitted.union(&known).cloned().collect();
    assert_eq!(
        derived.difference(&classified).collect::<Vec<_>>(),
        Vec::<&String>::new(),
        "defaulted in the pinned spec but neither known to bd 1.3 nor omitted: add each to \
         POST_1_3_DEFAULTED_PARAMS / POST_1_3_DEFAULTED_MEMBERS (and the Python tables)"
    );
    assert_eq!(
        classified.difference(&derived).collect::<Vec<_>>(),
        Vec::<&String>::new(),
        "classified but not defaulted in the pinned spec: drop it"
    );
}

/// The walk itself finds what it should, so an empty spec walk cannot pass vacuously.
#[test]
fn the_spec_walk_finds_parameters_and_members() {
    let derived = spec_defaulted_inputs(&spec());
    for input in [
        "listIssues.pinned",
        "listIssues.all",
        "UpdateIssueRequest.claim",
    ] {
        assert!(derived.contains(input), "{input}");
    }
}
