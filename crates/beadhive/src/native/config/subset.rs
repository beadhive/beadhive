//! The host documents a native port may read: a strict subset of what the payload
//! accepts.
//!
//! The payload validates the host document on every command (a JSON Schema generated from
//! its Pydantic contract plus cross-field validators, `hq_document_validation.py`) and
//! warns at startup about stale schema versions, legacy keys, out-of-range literals and
//! retired settings. A native port cannot reproduce all of that, so it reads only
//! documents it can prove valid and quiet: every key below is listed with a shape at
//! least as strict as the payload's, and a document with anything else (another section,
//! an unknown key, a null, a value outside its shape, a duplicate hive) is refused, and
//! the command delegates. Refusing more than the payload does is always safe; accepting
//! more never is.
//!
//! What the table leaves out is deliberate: `hq` (the central HQ route, the signed fleet
//! layer's authority and the trust banner), `otel`/`observaloop`/`log` (telemetry and log
//! records), `plugins` (plugin mounts), `orca` (a retired-setting warning),
//! `git_workspace` (a legacy-key migration and the hive matching mode) and every other
//! section a port has not needed yet. Adding a key means adding its shape here; the
//! parity test (`tests/native_config_parity.rs`) then has the payload validate a document
//! holding every shape's sample values and compares both answers.
//!
//! The same table gates the effective config of a verified schema-2 entry
//! ([`payload_refusal`], bh-rl4txx): the merged payload must be a document this subset
//! admits once its `hq` section and the audited sections (bh-col6v0) are set aside. `hq`
//! is what makes the host an HQ host at all, and no read port consults it beyond `config
//! get` printing it; the audited ones are listed with the reasons in `docs/NATIVE.md`.
//! Every other section stays out for the reason above (`git_workspace.hive_match` would
//! change how a hive id resolves, an `otel` section starts telemetry), so a payload
//! holding one delegates.

use std::collections::BTreeSet;

use serde_json::{Map, Value};

/// The shape a value must have.
#[derive(Debug)]
pub enum Shape {
    /// `true` or `false`.
    Bool,
    /// An integer in `min..=max` (never a boolean).
    Int {
        /// The smallest accepted.
        min: i64,
        /// The largest accepted.
        max: i64,
    },
    /// A string of the given character class.
    Text(Chars),
    /// One of these strings.
    OneOf(&'static [&'static str]),
    /// A list of values of one shape.
    List(&'static Shape),
    /// A mapping of exactly these keys (each optional unless `required`).
    Map {
        /// The keys it may hold.
        fields: &'static [Field],
        /// The keys it must hold.
        required: &'static [&'static str],
    },
}

/// One key of a [`Shape::Map`].
#[derive(Debug)]
pub struct Field {
    /// The key.
    pub key: &'static str,
    /// Its value's shape.
    pub shape: Shape,
}

/// A string's character class. Each is narrower than what the payload accepts.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Chars {
    /// A name: ASCII letters, digits, `.`, `_` and `-`, starting with a letter or digit;
    /// at most 100 characters.
    Name,
    /// A hive prefix: lower-case ASCII letters and digits, `-` between them, starting
    /// with a letter; at most 20 characters.
    Prefix,
    /// A command line: printable ASCII, not empty, not starting or ending with a space;
    /// at most 1000 characters.
    Command,
    /// A git branch: a [`Chars::Name`] that may also hold single `/` between parts and
    /// does not end with `.lock`.
    Branch,
}

impl Chars {
    /// Whether `text` is of this class.
    #[must_use]
    pub fn admits(self, text: &str) -> bool {
        let name = |part: &str| {
            !part.is_empty()
                && part.len() <= 100
                && part.starts_with(|c: char| c.is_ascii_alphanumeric())
                && part
                    .chars()
                    .all(|c| c.is_ascii_alphanumeric() || matches!(c, '.' | '_' | '-'))
        };
        match self {
            Chars::Name => name(text),
            Chars::Prefix => {
                text.len() <= 20
                    && text.starts_with(|c: char| c.is_ascii_lowercase())
                    && text.split('-').all(|part| {
                        !part.is_empty()
                            && part
                                .chars()
                                .all(|c| c.is_ascii_lowercase() || c.is_ascii_digit())
                    })
            }
            Chars::Command => {
                !text.is_empty()
                    && text.len() <= 1000
                    && !text.starts_with(' ')
                    && !text.ends_with(' ')
                    && text.chars().all(|c| (' '..='~').contains(&c))
            }
            Chars::Branch => {
                text.len() <= 200
                    && text.strip_suffix(".lock").is_none()
                    && !text.contains("..")
                    && text.split('/').all(name)
            }
        }
    }

    /// Sample values, all admitted, for the parity test.
    #[must_use]
    pub fn samples(self) -> &'static [&'static str] {
        match self {
            Chars::Name => &["github", "Org.Name_9", "r"],
            Chars::Prefix => &["fx", "ab-c9", "q"],
            Chars::Command => &["true", "just check --fast", "uv run pytest -k 'a and b'"],
            Chars::Branch => &["main", "release/1.x", "dev_2"],
        }
    }
}

/// The review gates `bh work submit` knows (`WorkConfig.review_gate`'s description).
const REVIEW_GATES: &[&str] = &["human", "timer", "gh:run", "gh:pr"];

/// `work`: the fields a port may read, at the host level and per hive.
const WORK: &[Field] = &[
    Field {
        key: "validate_cmd",
        shape: Shape::Text(Chars::Command),
    },
    Field {
        key: "review_gate",
        shape: Shape::OneOf(REVIEW_GATES),
    },
    Field {
        key: "max_commits",
        shape: Shape::Int { min: 1, max: 1000 },
    },
    Field {
        key: "integration_branch",
        shape: Shape::Text(Chars::Branch),
    },
    Field {
        key: "beads",
        shape: Shape::Map {
            fields: &[Field {
                key: "route",
                shape: Shape::OneOf(&["api", "api+cli-fallback", "cli"]),
            }],
            required: &[],
        },
    },
];

/// One `managed_repos` entry: a hive (the hive layer). `kind: hq` (the Factory HQ
/// singleton) and the fork kind are not admitted.
const HIVE: &[Field] = &[
    Field {
        key: "provider",
        shape: Shape::Text(Chars::Name),
    },
    Field {
        key: "org",
        shape: Shape::Text(Chars::Name),
    },
    Field {
        key: "repo",
        shape: Shape::Text(Chars::Name),
    },
    Field {
        key: "prefix",
        shape: Shape::Text(Chars::Prefix),
    },
    Field {
        key: "kind",
        // Not the fork kind: a fork carries `upstream`, which this subset leaves out.
        shape: Shape::OneOf(&["org-native", "personal", "prototype", "external"]),
    },
    Field {
        key: "work",
        shape: Shape::Map {
            fields: WORK,
            required: &[],
        },
    },
];

/// The current host schema version (`modules/config/contracts.py` `SCHEMA_VERSION`). A
/// document without it, or with another, makes the payload warn or refuse.
pub const SCHEMA_VERSION: i64 = 1;

/// The host document.
pub static HOST: Shape = Shape::Map {
    fields: &[
        Field {
            key: "schema_version",
            shape: Shape::Int {
                min: SCHEMA_VERSION,
                max: SCHEMA_VERSION,
            },
        },
        Field {
            key: "providers",
            shape: Shape::List(&Shape::Text(Chars::Name)),
        },
        Field {
            key: "passthrough",
            shape: Shape::Map {
                fields: &[
                    Field {
                        key: "bd_enabled",
                        shape: Shape::Bool,
                    },
                    Field {
                        key: "git_enabled",
                        shape: Shape::Bool,
                    },
                ],
                required: &[],
            },
        },
        Field {
            key: "work",
            shape: Shape::Map {
                fields: WORK,
                required: &[],
            },
        },
        Field {
            key: "managed_repos",
            shape: Shape::List(&Shape::Map {
                fields: HIVE,
                required: &["provider", "org", "repo", "prefix"],
            }),
        },
    ],
    required: &["schema_version"],
};

impl Shape {
    /// Whether `value` has this shape.
    #[must_use]
    pub fn admits(&self, value: &Value) -> bool {
        match (self, value) {
            (Shape::Bool, Value::Bool(_)) => true,
            (Shape::Int { min, max }, Value::Number(n)) => {
                n.as_i64().is_some_and(|i| (*min..=*max).contains(&i))
            }
            (Shape::Text(chars), Value::String(s)) => chars.admits(s),
            (Shape::OneOf(choices), Value::String(s)) => choices.contains(&s.as_str()),
            (Shape::List(item), Value::Array(items)) => items.iter().all(|v| item.admits(v)),
            (Shape::Map { fields, required }, Value::Object(map)) => {
                required.iter().all(|k| map.contains_key(*k))
                    && map.iter().all(|(k, v)| {
                        fields
                            .iter()
                            .find(|f| f.key == k)
                            .is_some_and(|f| f.shape.admits(v))
                    })
            }
            _ => false,
        }
    }

    /// Sample `k` of this shape: every key of a mapping (only the required ones for every
    /// fourth sample), lists of zero, one and two items. The parity test builds documents
    /// from these.
    #[must_use]
    pub fn sample(&self, k: usize) -> Value {
        match self {
            Shape::Bool => Value::Bool(k.is_multiple_of(2)),
            Shape::Int { min, max } => {
                let picks = [*min, *max, min + (max - min) / 2];
                Value::from(picks.get(k % picks.len()).copied().unwrap_or(*min))
            }
            Shape::Text(chars) => {
                let all = chars.samples();
                Value::from(all.get(k % all.len()).copied().unwrap_or_default())
            }
            Shape::OneOf(choices) => {
                Value::from(choices.get(k % choices.len()).copied().unwrap_or_default())
            }
            Shape::List(item) => Value::Array(match k % 3 {
                0 => Vec::new(),
                1 => vec![item.sample(k)],
                _ => vec![item.sample(k), item.sample(k + 1)],
            }),
            Shape::Map { fields, required } => {
                let only_required = k % 4 == 3;
                let map: Map<String, Value> = fields
                    .iter()
                    .filter(|f| !only_required || required.contains(&f.key))
                    .map(|f| (f.key.to_string(), f.shape.sample(k)))
                    .collect();
                Value::Object(map)
            }
        }
    }
}

/// Why `doc` is not a host document a native port reads, or `None` when it is.
pub(crate) fn refusal(doc: &Value) -> Option<&'static str> {
    if !HOST.admits(doc) {
        return Some("a host config outside the native subset");
    }
    let hives = doc
        .get("managed_repos")
        .and_then(Value::as_array)
        .map_or(&[][..], Vec::as_slice);
    let mut prefixes = BTreeSet::new();
    let mut triplets = BTreeSet::new();
    for hive in hives {
        let field = |k: &str| hive.get(k).and_then(Value::as_str).unwrap_or_default();
        if !prefixes.insert(field("prefix"))
            || !triplets.insert((field("provider"), field("org"), field("repo")))
        {
            return Some("two hives with one prefix or one provider/org/repo");
        }
    }
    None
}

/// Sections of an entry's effective config that were audited (bh-col6v0; the table and
/// the reasons are in `docs/NATIVE.md`): no read port answers differently for their
/// presence, whatever they hold, and `config get` prints them from the same JSON Python
/// loads. Python validated them before it wrote the entry, so no shape is held here.
/// The host document ([`HOST`]) admits none of them: a port reads and edits that file
/// itself.
pub const AUDITED_TOP: [&str; 10] = [
    "delimiter",
    "dimensions",
    "dolt",
    "exclude",
    "host",
    "intake",
    "orgs",
    "plugins",
    "release",
    "worktrees",
];

/// The audited keys of the `work` section.
pub const AUDITED_WORK: [&str; 8] = [
    "dispatch",
    "enforce_signing",
    "identity",
    "routing",
    "validation",
    "validation_broker",
    "validation_slots",
    "validation_trust",
];

/// The audited keys of a `managed_repos` entry (`hive`, `kind` and `furnish` have rules
/// of their own).
pub const AUDITED_HIVE: [&str; 7] = [
    "dolt_remote",
    "frame_policy",
    "observaloop",
    "orca",
    "stores",
    "upstream",
    "worktree_init",
];

/// The audited keys of a `managed_repos` entry's `work` section.
pub const AUDITED_HIVE_WORK: [&str; 11] = [
    "attest",
    "demo_cmd",
    "dispatch",
    "gate",
    "state_push",
    "validate",
    "validation",
    "validation_broker",
    "validation_bypass",
    "validation_remote",
    "validation_routing",
];

/// Takes the `audited` keys out of `map`.
fn set_aside(map: &mut Map<String, Value>, audited: &[&str]) {
    map.retain(|key, _| !audited.contains(&key.as_str()));
}

/// Takes a `hive` section holding only `sync` out of `map`. Its one effect on a read is
/// the unpublished-state line, which the entry reader settles
/// ([`super::unpublished`]).
fn set_aside_hive_sync(map: &mut Map<String, Value>) {
    let only_sync = map
        .get("hive")
        .and_then(Value::as_object)
        .is_some_and(|hive| hive.keys().all(|key| key == "sync"));
    if only_sync {
        map.remove("hive");
    }
}

/// Takes what was audited out of one `managed_repos` entry. `furnish` goes only with a
/// value the ports implement. `kind` is present, not interpreted: Python validated its
/// value before it wrote the entry, so any string goes, and each op that reads it answers
/// only for the kinds it names (`hive_context::footprint_of`). Anything but a string
/// stays, and refuses.
fn set_aside_in_hive(hive: &mut Map<String, Value>) {
    set_aside(hive, &AUDITED_HIVE);
    set_aside_hive_sync(hive);
    if let Some("full" | "none") = hive.get("furnish").and_then(Value::as_str) {
        hive.remove("furnish");
    }
    if hive.get("kind").is_some_and(Value::is_string) {
        hive.remove("kind");
    }
    if let Some(work) = hive.get_mut("work").and_then(Value::as_object_mut) {
        set_aside(work, &AUDITED_HIVE_WORK);
    }
}

/// Why the effective config `doc` of a verified schema-2 entry is not one a native read
/// port answers from, or `None` when it is: `doc` without its `hq` section and without
/// what was audited ([`AUDITED_TOP`] and the lists after it) must be a document
/// [`refusal`] admits. The `hq` section itself is Python's to validate (it did, before it
/// wrote the entry); its values reach an answer only through `config get`, which prints
/// them as Python does or delegates.
pub(crate) fn payload_refusal(doc: &Value) -> Option<&'static str> {
    let Value::Object(map) = doc else {
        return Some(PAYLOAD_OUTSIDE);
    };
    let mut rest = map.clone();
    rest.remove("hq");
    set_aside(&mut rest, &AUDITED_TOP);
    set_aside_hive_sync(&mut rest);
    if let Some(work) = rest.get_mut("work").and_then(Value::as_object_mut) {
        set_aside(work, &AUDITED_WORK);
    }
    if let Some(hives) = rest.get_mut("managed_repos").and_then(Value::as_array_mut) {
        hives
            .iter_mut()
            .filter_map(Value::as_object_mut)
            .for_each(set_aside_in_hive);
    }
    refusal(&Value::Object(rest)).map(|_| PAYLOAD_OUTSIDE)
}

/// Why an entry's effective config is outside what a native read port answers from.
pub const PAYLOAD_OUTSIDE: &str =
    "an effective config outside the native subset (its hq section aside)";

/// Host documents built from every shape's samples: what the parity test hands to both
/// the payload and the shim.
#[doc(hidden)]
#[must_use]
pub fn sample_documents() -> Vec<Value> {
    (0..6).map(|k| HOST.sample(k)).collect()
}

#[cfg(test)]
mod tests {
    #![allow(clippy::unwrap_used, clippy::expect_used, clippy::panic)]

    use serde_json::json;

    use super::*;

    #[test]
    fn the_samples_are_admitted_and_distinct() {
        let docs = sample_documents();
        for doc in &docs {
            assert_eq!(refusal(doc), None, "{doc}");
        }
        let distinct: BTreeSet<String> = docs.iter().map(Value::to_string).collect();
        assert_eq!(distinct.len(), docs.len());
        for chars in [Chars::Name, Chars::Prefix, Chars::Command, Chars::Branch] {
            assert!(chars.samples().iter().all(|s| chars.admits(s)), "{chars:?}");
        }
    }

    #[test]
    fn anything_else_is_refused() {
        let base = json!({"schema_version": 1});
        assert_eq!(refusal(&base), None);
        for doc in [
            json!({}),
            json!({"schema_version": 2}),
            json!({"schema_version": true}),
            json!({"schema_version": 1, "hq": {}}),
            json!({"schema_version": 1, "work": {"max_commits": 0}}),
            json!({"schema_version": 1, "work": {"review_gate": "robot"}}),
            json!({"schema_version": 1, "work": {"nope": 1}}),
            json!({"schema_version": 1, "work": null}),
            json!({"schema_version": 1, "providers": "github"}),
            json!({"schema_version": 1, "managed_repos": [{"provider": "g", "org": "o"}]}),
            json!({"schema_version": 1, "managed_repos": [
                {"provider": "g", "org": "o", "repo": "r", "prefix": "fx", "kind": "hq"}]}),
            json!({"schema_version": 1, "managed_repos": [
                {"provider": "g", "org": "o", "repo": "r", "prefix": "fx"},
                {"provider": "g", "org": "o", "repo": "s", "prefix": "fx"}]}),
            json!({"schema_version": 1, "work": {"validate_cmd": "a\tb"}}),
            json!({"schema_version": 1, "work": {"integration_branch": "a..b"}}),
        ] {
            assert!(refusal(&doc).is_some(), "{doc}");
        }
    }

    #[test]
    fn an_entry_payload_is_held_to_the_subset_with_only_its_hq_section_aside() {
        let hive = json!({"provider": "github", "org": "o", "repo": "r", "prefix": "wd"});
        for doc in [
            json!({"schema_version": 1}),
            json!({"schema_version": 1, "hq": {"route": "api", "mode": "dolt-server",
                   "api": {"url": "https://hq.test", "timeout": 2.5}}}),
            json!({"schema_version": 1, "hq": null, "work": {"max_commits": 3},
                   "managed_repos": [hive.clone()]}),
        ] {
            assert_eq!(payload_refusal(&doc), None, "{doc}");
        }
        let hq = json!({"route": "api"});
        for doc in [
            json!([]),
            json!({"hq": hq}),
            // `git_workspace.hive_match` changes how a hive id resolves.
            json!({"schema_version": 1, "hq": hq, "git_workspace": {"hive_match": "triplet"}}),
            json!({"schema_version": 1, "hq": hq, "git_workspace": {"hive_match": "flexible"}}),
            // A kind that is no string, a footprint Python does not know, an unknown hive
            // key.
            json!({"schema_version": 1, "hq": hq, "managed_repos": [
                {"provider": "g", "org": "o", "repo": "r", "prefix": "wd", "kind": 1}]}),
            json!({"schema_version": 1, "hq": hq, "managed_repos": [
                {"provider": "g", "org": "o", "repo": "r", "prefix": "wd", "kind": null}]}),
            json!({"schema_version": 1, "hq": hq, "managed_repos": [
                {"provider": "g", "org": "o", "repo": "r", "prefix": "wd", "kind": ["hq"]}]}),
            json!({"schema_version": 1, "hq": hq, "managed_repos": [
                {"provider": "g", "org": "o", "repo": "r", "prefix": "wd", "furnish": "some"}]}),
            json!({"schema_version": 1, "hq": hq, "managed_repos": [
                {"provider": "g", "org": "o", "repo": "r", "prefix": "wd", "big": 1}]}),
            // Numbers out of shape, other sections, a duplicate hive.
            json!({"schema_version": 1, "hq": hq, "work": {"max_commits": 1.0}}),
            json!({"schema_version": 1, "hq": hq, "work": {"max_commits": 18_446_744_073_709_551_615_u64}}),
            json!({"schema_version": 1, "hq": hq, "otel": {"enabled": false}}),
            json!({"schema_version": 1, "hq": hq, "managed_repos": [hive.clone(), hive]}),
        ] {
            assert_eq!(payload_refusal(&doc), Some(PAYLOAD_OUTSIDE), "{doc}");
        }
    }

    /// A planted payload of the factory's shape: every audited key, dummy values.
    fn audited() -> Value {
        let dummies = |keys: &[&str]| -> Map<String, Value> {
            keys.iter()
                .map(|key| ((*key).to_string(), json!({"dummy": [null, 1.5]})))
                .collect()
        };
        let mut hive = dummies(&AUDITED_HIVE);
        hive.extend(
            json!({"provider": "github", "org": "o", "repo": "r", "prefix": "wd",
                   "kind": "fork", "furnish": "none", "hive": {"sync": {"dummy": 1}}})
            .as_object()
            .unwrap()
            .clone(),
        );
        hive.insert("work".into(), Value::Object(dummies(&AUDITED_HIVE_WORK)));
        let mut doc = dummies(&AUDITED_TOP);
        doc.insert("schema_version".into(), json!(1));
        doc.insert("hq".into(), json!({"route": "api"}));
        doc.insert("hive".into(), json!({"sync": {"dummy": true}}));
        doc.insert("work".into(), Value::Object(dummies(&AUDITED_WORK)));
        doc.insert(
            "managed_repos".into(),
            json!([hive, {"provider": "local", "org": "factory", "repo": "hq",
                          "prefix": "hq", "kind": "hq", "furnish": "full"}]),
        );
        Value::Object(doc)
    }

    /// The value is not judged here: the ops that read it do that.
    #[test]
    fn any_string_kind_is_admitted_on_an_entry_and_not_on_a_host_document() {
        for kind in ["fork", "hq", "", "spoon"] {
            let doc = json!({"schema_version": 1, "managed_repos": [
                {"provider": "g", "org": "o", "repo": "r", "prefix": "wd", "kind": kind}]});
            assert_eq!(payload_refusal(&doc), None, "{kind:?}");
            assert!(refusal(&doc).is_some(), "{kind:?}");
        }
    }

    #[test]
    fn the_audited_sections_are_admitted_on_an_entry_and_nowhere_else() {
        let doc = audited();
        assert_eq!(payload_refusal(&doc), None, "{doc}");
        // The host document, which ports read and edit, admits none of them.
        for key in AUDITED_TOP {
            let host = json!({"schema_version": 1, key: {}});
            assert!(refusal(&host).is_some(), "{key}");
        }
        for key in AUDITED_WORK {
            let host = json!({"schema_version": 1, "work": {key: {}}});
            assert!(refusal(&host).is_some(), "{key}");
        }
    }

    #[test]
    fn a_section_nobody_audited_is_refused_at_every_level() {
        for at in [
            "",
            "/work",
            "/hive",
            "/managed_repos/0",
            "/managed_repos/0/work",
            "/managed_repos/0/hive",
        ] {
            for key in ["unaudited", "log", "otel", "git_workspace", "orca_new"] {
                let mut doc = audited();
                doc.pointer_mut(at)
                    .unwrap()
                    .as_object_mut()
                    .unwrap()
                    .insert(key.into(), json!({}));
                assert_eq!(payload_refusal(&doc), Some(PAYLOAD_OUTSIDE), "{at} {key}");
            }
        }
        // An audited key is audited where it was found, not everywhere.
        for (at, key) in [
            ("", "identity"),
            ("/work", "plugins"),
            ("/managed_repos/0", "intake"),
        ] {
            let mut doc = audited();
            doc.pointer_mut(at)
                .unwrap()
                .as_object_mut()
                .unwrap()
                .insert(key.into(), json!({}));
            assert_eq!(payload_refusal(&doc), Some(PAYLOAD_OUTSIDE), "{at} {key}");
        }
    }
}
