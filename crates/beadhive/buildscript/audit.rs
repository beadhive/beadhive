//! The native-ownership switch audit log (Rust ADR Decision 9 rule 8; bh-fplzbl).
//!
//! `tests/oracle/native-audit.ndjson` (vendored as `vendor/native-audit.ndjson`) sits
//! beside the ownership table `native-owned.json`. Every move of an operation between
//! Python and Rust appends one line, in the same commit as the table change:
//!
//! ```json
//! {"operation":"config.get","direction":"to-rust","release":"0.47.0","bead":"bh-xxxxxx","corpus_verdict":"pass","approver":"operator"}
//! ```
//!
//! The log is NDJSON: one JSON object per line, exactly these six string fields, a line
//! feed after every line, no blank lines. `direction` is `to-rust` or `to-python`;
//! `corpus_verdict` is `pass`, `drift` or `not-applicable`, and a `to-rust` switch needs
//! `pass` (ADR rule 3: the corpus is the arbiter of a port).
//!
//! **What the build checks** (a check that cannot run fails, rule 4): the log parses
//! strictly, every entry is well-formed, the entries replay (no `to-rust` of an operation
//! that is already native, no `to-python` of one that is not), and the replayed set
//! equals the ownership table exactly. So a table change without its entry fails here, in
//! both directions, with no git and no network, in a fresh clone and in the `cargo
//! package` tarball alike.
//!
//! **What the build cannot check** is that an old line was left alone: a rewritten
//! history that is still self-consistent replays. That is
//! `scripts/check_native_audit.py`'s job (it compares the file with every committed
//! version of itself), run in a pytest lane.
//!
//! Shared by `build.rs`, `buildscript/codegen.rs` and `tests/catalog_build.rs`.

use std::collections::{BTreeMap, BTreeSet};
use std::fmt;

use serde::de::{Deserialize, Deserializer, Error as _, MapAccess, Visitor};
use serde_json::Value;

const FIELDS: [&str; 6] = [
    "operation",
    "direction",
    "release",
    "bead",
    "corpus_verdict",
    "approver",
];
const DIRECTIONS: [&str; 2] = ["to-rust", "to-python"];
const VERDICTS: [&str; 3] = ["pass", "drift", "not-applicable"];

/// One audit line's top-level object, with every key unique. `serde_json` keeps the last
/// of a repeated key, so a duplicate is invisible in a parsed `Value`; this visitor sees
/// each key after the parser has unescaped it (`"b\u0065ad"` is `bead`), so neither
/// whitespace around the colon nor an escape can hide a repeat.
struct UniqueKeys(BTreeMap<String, Value>);

impl<'de> Deserialize<'de> for UniqueKeys {
    fn deserialize<D: Deserializer<'de>>(deserializer: D) -> Result<Self, D::Error> {
        deserializer.deserialize_map(UniqueKeysVisitor)
    }
}

struct UniqueKeysVisitor;

impl<'de> Visitor<'de> for UniqueKeysVisitor {
    type Value = UniqueKeys;

    fn expecting(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str("a JSON object")
    }

    fn visit_map<A: MapAccess<'de>>(self, mut map: A) -> Result<UniqueKeys, A::Error> {
        let mut object = BTreeMap::new();
        while let Some(key) = map.next_key::<String>()? {
            if object.contains_key(&key) {
                return Err(A::Error::custom(format_args!("duplicate key `{key}`")));
            }
            let value = map.next_value::<Value>()?;
            object.insert(key, value);
        }
        Ok(UniqueKeys(object))
    }
}

/// One audit line.
#[derive(Debug)]
pub(crate) struct Entry {
    pub(crate) operation: String,
    pub(crate) to_rust: bool,
}

fn entry(line_no: usize, line: &str) -> Result<Entry, String> {
    let at = format!("native-audit.ndjson line {line_no}");
    // A wrong type at the top level reads "invalid type: ..., expected a JSON object".
    let UniqueKeys(object) =
        serde_json::from_str(line).map_err(|e| format!("{at}: not a valid JSON object: {e}"))?;
    if let Some(extra) = object.keys().find(|k| !FIELDS.contains(&k.as_str())) {
        return Err(format!("{at}: unknown field `{extra}`"));
    }
    let mut fields = Vec::with_capacity(FIELDS.len());
    for key in FIELDS {
        let text = object
            .get(key)
            .and_then(Value::as_str)
            .ok_or_else(|| format!("{at}: `{key}` is missing or not a string"))?;
        if text.trim().is_empty() || text.trim() != text {
            return Err(format!(
                "{at}: `{key}` is empty or has surrounding whitespace"
            ));
        }
        fields.push(text);
    }
    let [operation, direction, _release, _bead, verdict, _approver] = fields[..] else {
        return Err(format!("{at}: wrong field count"));
    };
    if !DIRECTIONS.contains(&direction) {
        return Err(format!(
            "{at}: `direction` is `{direction}`, expected `to-rust` or `to-python`"
        ));
    }
    if !VERDICTS.contains(&verdict) {
        return Err(format!(
            "{at}: `corpus_verdict` is `{verdict}`, expected `pass`, `drift` or `not-applicable`"
        ));
    }
    if direction == "to-rust" && verdict != "pass" {
        return Err(format!(
            "{at}: a `to-rust` switch of `{operation}` needs corpus_verdict `pass`, not `{verdict}`"
        ));
    }
    Ok(Entry {
        operation: operation.to_string(),
        to_rust: direction == "to-rust",
    })
}

/// Parses the log strictly.
///
/// # Errors
///
/// A line that is blank, has a CRLF ending or a repeated key, is not a JSON object, has a
/// missing, empty or unknown field or a value outside the vocabulary, or a log that does
/// not end in a line feed.
pub(crate) fn parse(text: &str) -> Result<Vec<Entry>, String> {
    if !text.is_empty() && !text.ends_with('\n') {
        return Err("native-audit.ndjson does not end in a line feed".into());
    }
    // `str::lines` strips a trailing `\r`, so a CRLF log would pass unseen: refuse it.
    if let Some(i) = text.split('\n').position(|line| line.ends_with('\r')) {
        return Err(format!(
            "native-audit.ndjson line {}: carriage return (CRLF line ending)",
            i + 1
        ));
    }
    text.lines()
        .enumerate()
        .map(|(i, line)| entry(i + 1, line))
        .collect()
}

/// Checks the log against the ownership table.
///
/// # Errors
///
/// A malformed log (see [`parse`]), an entry that cannot follow the ones before it, or a
/// replayed set that differs from `native`, naming each operation that has no entry (or
/// whose entry says it is not native).
pub(crate) fn check(text: &str, native: &[String]) -> Result<(), String> {
    let mut replayed = BTreeSet::new();
    for (i, e) in parse(text)?.into_iter().enumerate() {
        let line = i + 1;
        if e.to_rust && !replayed.insert(e.operation.clone()) {
            return Err(format!(
                "native-audit.ndjson line {line}: `{}` is switched to Rust twice without a switch back",
                e.operation
            ));
        }
        if !e.to_rust && !replayed.remove(&e.operation) {
            return Err(format!(
                "native-audit.ndjson line {line}: `{}` is switched back to Python but was never native",
                e.operation
            ));
        }
    }
    let table: BTreeSet<&str> = native.iter().map(String::as_str).collect();
    let missing: Vec<&str> = table
        .iter()
        .filter(|op| !replayed.contains(**op))
        .copied()
        .collect();
    if !missing.is_empty() {
        return Err(format!(
            "native-owned.json lists {missing:?} with no `to-rust` audit entry in native-audit.ndjson; \
             append the entry in the same change"
        ));
    }
    let stale: Vec<&str> = replayed
        .iter()
        .filter(|op| !table.contains(op.as_str()))
        .map(String::as_str)
        .collect();
    if !stale.is_empty() {
        return Err(format!(
            "native-audit.ndjson says {stale:?} is native but native-owned.json does not list it; \
             removing an operation needs a `to-python` entry"
        ));
    }
    Ok(())
}
