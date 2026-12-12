//! Reading a config document as the Python payload's ruamel.yaml would, or refusing to.
//!
//! The value is read with serde-saphyr (the operator's pick for typed YAML reads, ADR
//! A8). The two parsers agree on YAML's grammar, not on every plain scalar: ruamel's
//! resolver reads `012` as octal, `2001-12-14` as a timestamp and `yes` as a string,
//! while serde-saphyr reads `yes` as `true` unless told otherwise, and each has its own
//! float, radix and underscore rules. So before the value is trusted, [`audit`] walks the
//! same text's events (the parser serde-saphyr itself uses, re-exported as
//! `serde_saphyr::granit_parser`) and refuses every construct whose meaning could differ:
//!
//! - anchors, aliases, tags, directives, more than one document, block scalars (`|`,
//!   `>`), scalars spanning lines, double-quoted scalars with an escape, and non-scalar
//!   or non-string mapping keys;
//! - every plain scalar outside four unambiguous classes: a decimal integer in 64 bits
//!   (`0`, `42`, `-7`), the six YAML 1.2 booleans, the four null spellings and the empty
//!   value, and a plain string that does not start like a number (a digit, `+`, `-`, `.`)
//!   and is not one of the YAML 1.1 words (`yes`, `off`, ...), `inf`/`nan`, `<<` or `=`.
//!
//! Then the value serde-saphyr built is held to the audit's census: the same number of
//! integers, booleans, nulls and strings, and nothing else. A refusal is not an error:
//! the caller delegates and Python reads the file.

use serde_json::Value;
use serde_saphyr::granit_parser::{Event, Parser, ScalarStyle};
use serde_saphyr::options::{DuplicateKeyPolicy, MergeKeyPolicy};

/// Why a document is not read natively.
pub(crate) type Refusal = &'static str;

/// How many values of each kind a document holds (mapping keys excluded).
#[derive(Debug, Default, Clone, Copy, PartialEq, Eq)]
struct Census {
    ints: usize,
    bools: usize,
    nulls: usize,
    strings: usize,
}

/// What an unquoted scalar means to both parsers.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum Plain {
    Int,
    Bool,
    Null,
    Str,
}

/// Reads `text` as one YAML document, or refuses.
pub(crate) fn read(text: &str) -> Result<Value, Refusal> {
    let census = audit(text)?;
    let options = serde_saphyr::options! {
        strict_booleans: true,
        duplicate_keys: DuplicateKeyPolicy::Error,
        merge_keys: MergeKeyPolicy::Error,
        reject_unsupported_tags: true,
    };
    let value: Value = serde_saphyr::from_str_with_options(text, options)
        .map_err(|_| "YAML the native reader does not accept")?;
    let mut found = Census::default();
    if !count(&value, &mut found) || found != census {
        return Err("the YAML parser read a scalar differently from the audit");
    }
    Ok(value)
}

/// Counts `value`'s scalars; `false` for anything a document of the audited classes
/// cannot hold (a float).
fn count(value: &Value, census: &mut Census) -> bool {
    match value {
        Value::Null => census.nulls += 1,
        Value::Bool(_) => census.bools += 1,
        Value::String(_) => census.strings += 1,
        Value::Number(n) => {
            if n.as_i64().is_none() {
                return false;
            }
            census.ints += 1;
        }
        Value::Array(items) => return items.iter().all(|v| count(v, census)),
        Value::Object(map) => return map.values().all(|v| count(v, census)),
    }
    true
}

/// The resolution both parsers give an unquoted scalar, or `None` when they might differ.
fn plain(text: &str) -> Option<Plain> {
    if matches!(text, "" | "~" | "null" | "Null" | "NULL") {
        return Some(Plain::Null);
    }
    if matches!(text, "true" | "True" | "TRUE" | "false" | "False" | "FALSE") {
        return Some(Plain::Bool);
    }
    if decimal_i64(text) {
        return Some(Plain::Int);
    }
    let first = text.chars().next()?;
    if first.is_ascii_digit() || matches!(first, '+' | '-' | '.') {
        return None;
    }
    let lower = text.to_ascii_lowercase();
    let yaml11 = [
        "y", "n", "yes", "no", "on", "off", "inf", "nan", "infinity", "<<", "=",
    ];
    if yaml11.contains(&lower.as_str()) {
        return None;
    }
    Some(Plain::Str)
}

/// `0`, or an optional `-` then a non-zero digit and digits, that fits in an `i64`.
fn decimal_i64(text: &str) -> bool {
    let digits = text.strip_prefix('-').unwrap_or(text);
    let canonical = digits == "0"
        || (digits.starts_with(|c: char| ('1'..='9').contains(&c))
            && digits.chars().all(|c| c.is_ascii_digit()));
    canonical && text != "-0" && text.parse::<i64>().is_ok()
}

/// One open collection while walking the events.
enum Frame {
    Sequence,
    /// A mapping, and whether its next node is a key.
    Mapping {
        key_next: bool,
    },
}

/// Walks `text`'s events and counts its values, or refuses (see the module docs).
fn audit(text: &str) -> Result<Census, Refusal> {
    let mut census = Census::default();
    let mut stack: Vec<Frame> = Vec::new();
    let mut documents = 0usize;
    for item in Parser::new_from_str(text) {
        let (event, span) = item.map_err(|_| "YAML the native reader does not accept")?;
        // Whether this event is a node in a mapping's key position; flips the mapping.
        let mut is_key = false;
        if matches!(
            event,
            Event::Scalar { .. }
                | Event::SequenceStart { .. }
                | Event::MappingStart { .. }
                | Event::Alias { .. }
        ) {
            if let Some(Frame::Mapping { key_next }) = stack.last_mut() {
                is_key = *key_next;
                *key_next = !*key_next;
            }
        }
        match event {
            Event::StreamStart { .. } | Event::StreamEnd { .. } | Event::DocumentEnd { .. } => {}
            Event::DocumentStart { version, .. } => {
                documents += 1;
                if documents > 1 || version.is_some() {
                    return Err("a directive or more than one document");
                }
            }
            Event::Scalar {
                value,
                style,
                anchor_id,
                tag,
                ..
            } => {
                if anchor_id != 0 || tag.is_some() {
                    return Err("an anchor or a tag");
                }
                if span.start.line() != span.end.line() {
                    return Err("a scalar spanning lines");
                }
                let resolved = match style {
                    ScalarStyle::Plain { .. } => {
                        plain(&value).ok_or("an ambiguous plain scalar")?
                    }
                    ScalarStyle::SingleQuoted { .. } => Plain::Str,
                    ScalarStyle::DoubleQuoted { .. } => {
                        let raw = span
                            .byte_range()
                            .and_then(|range| text.get(range))
                            .ok_or("a double-quoted scalar the audit cannot see")?;
                        if raw.contains('\\') {
                            return Err("a double-quoted escape");
                        }
                        Plain::Str
                    }
                    _ => return Err("a block scalar"),
                };
                if is_key {
                    if resolved != Plain::Str {
                        return Err("a mapping key that is not a string");
                    }
                } else {
                    match resolved {
                        Plain::Int => census.ints += 1,
                        Plain::Bool => census.bools += 1,
                        Plain::Null => census.nulls += 1,
                        Plain::Str => census.strings += 1,
                    }
                }
            }
            Event::SequenceStart { anchor_id, tag, .. } => {
                if anchor_id != 0 || tag.is_some() {
                    return Err("an anchor or a tag");
                }
                if is_key {
                    return Err("a collection as a mapping key");
                }
                stack.push(Frame::Sequence);
            }
            Event::MappingStart { anchor_id, tag, .. } => {
                if anchor_id != 0 || tag.is_some() {
                    return Err("an anchor or a tag");
                }
                if is_key {
                    return Err("a collection as a mapping key");
                }
                stack.push(Frame::Mapping { key_next: true });
            }
            Event::SequenceEnd { .. } | Event::MappingEnd { .. } => {
                stack.pop();
            }
            _ => return Err("an alias, an anchor or an event the audit does not know"),
        }
    }
    if documents != 1 {
        return Err("not exactly one document");
    }
    Ok(census)
}

#[cfg(test)]
mod tests {
    #![allow(clippy::unwrap_used, clippy::expect_used, clippy::panic)]

    use serde_json::json;

    use super::*;

    #[test]
    fn plain_documents_read_as_json_values_in_order() {
        let doc = "\
# a comment
schema_version: 1
providers: [github, 'gitlab']
work:
  max_commits: -4
  review_gate: \"say hi\"
  empty:
  flag: True
  none: ~
list:
- a: 1
";
        let value = read(doc).unwrap();
        assert_eq!(
            value,
            json!({"schema_version": 1, "providers": ["github", "gitlab"],
                   "work": {"max_commits": -4, "review_gate": "say hi", "empty": null,
                            "flag": true, "none": null},
                   "list": [{"a": 1}]})
        );
        let keys: Vec<&String> = value.as_object().unwrap().keys().collect();
        assert_eq!(keys, ["schema_version", "providers", "work", "list"]);
        // Quoted scalars are strings whatever they look like.
        assert_eq!(
            read("a: '012'\nb: \"yes\"\n").unwrap(),
            json!({"a": "012", "b": "yes"})
        );
    }

    #[test]
    fn anything_the_two_parsers_could_read_differently_is_refused() {
        for doc in [
            "a: 012\n",
            "a: 0x10\n",
            "a: 1_000\n",
            "a: 1.5\n",
            "a: .inf\n",
            "a: inf\n",
            "a: 2001-12-14\n",
            "a: yes\n",
            "a: Off\n",
            "a: +1\n",
            "a: -0\n",
            "a: 99999999999999999999\n",
            "a: &x 1\nb: *x\n",
            "a: !!str 1\n",
            "<<: {a: 1}\n",
            "%YAML 1.2\n---\na: 1\n",
            "a: 1\n---\nb: 2\n",
            "a: |\n  text\n",
            "a: >\n  text\n",
            "a: two\n  lines\n",
            "a: \"esc\\n\"\n",
            "1: a\n",
            "true: a\n",
            "? [a]\n: b\n",
            "a: 1\na: 2\n",
            "",
            "a: [1, 2\n",
        ] {
            assert!(read(doc).is_err(), "{doc:?}");
        }
    }

    #[test]
    fn the_plain_classes() {
        assert_eq!(plain("42"), Some(Plain::Int));
        assert_eq!(plain("-7"), Some(Plain::Int));
        assert_eq!(plain("0"), Some(Plain::Int));
        assert_eq!(plain("FALSE"), Some(Plain::Bool));
        assert_eq!(plain("Null"), Some(Plain::Null));
        assert_eq!(plain("main"), Some(Plain::Str));
        assert_eq!(plain("gh:run"), Some(Plain::Str));
        assert_eq!(plain("00"), None);
        assert_eq!(plain("NaN"), None);
        assert_eq!(plain("-x"), None);
    }
}
