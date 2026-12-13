//! Editing a host config document the way the Python payload's ruamel.yaml round trip
//! would, or refusing to (`bh config set` / `unset`, bh-ijbztw).
//!
//! Python loads the document, changes the tree and dumps the whole tree back; comments,
//! quotes, flow style and blank lines survive because ruamel keeps them. A native port
//! must write the same BYTES, and the ADR forbids bh writing its own YAML editor, so the
//! edit itself is `yaml-edit` (pinned exactly in `Cargo.toml`), a lossless editor. What
//! this module adds is the proof obligation, as refusals. Every function here returns a
//! refusal rather than a guess, and the caller delegates to Python on any of them:
//!
//! - **The input is a ruamel fixed point** ([`canonical`]): ruamel re-dumps every line it
//!   was given, so a document it would re-indent or re-space (a four-space mapping
//!   indent, a sequence not offset by two, extra spaces after a colon, trailing spaces)
//!   comes back different from what a lossless editor leaves. Only documents whose lines
//!   follow ruamel's own layout are edited here (checked against ruamel by
//!   `tests/native_config_edit.rs`).
//! - **The edit is a shape the differential proves** (`tests/native_config_edit.rs`, the
//!   bh-n0tooh `yaml_roundtrip.py` edit set run against ruamel): `set` of a boolean, an
//!   integer, a plain-safe string or a non-empty list of them, on a path of block
//!   mappings, over an absent key, a scalar or a flow list; `unset` of a key that exists,
//!   pruning the mappings it empties. Flow mappings, anchors, tags, block scalars, list
//!   items, a scalar the new value would have to be quoted as, and the one spike edit
//!   that differs (a new key inside a flow-mapping hive entry) are all refused.
//! - **The output is canonical too**, so a layout yaml-edit chose that ruamel would not
//!   have is refused after the fact, and the caller re-reads the output and requires the
//!   value it expects.
//!
//! This module only transforms text; reading and writing the file is the op's.

use std::str::FromStr;

use serde_json::Value;
use yaml_edit::path::YamlPath;
use yaml_edit::{Document, YamlValue};

/// Why an edit is not made natively.
pub(crate) type Refusal = &'static str;

/// A change to make.
#[derive(Debug, Clone, Copy)]
pub enum Change<'a> {
    /// `bh config set`: put `value` at `path`, creating the mappings it needs.
    Set {
        /// The key path (already split on `.`).
        path: &'a [&'a str],
        /// The new value.
        value: &'a Value,
    },
    /// `bh config unset`: delete `path`, then every mapping that leaves empty (but never
    /// the document).
    Unset {
        /// The key path.
        path: &'a [&'a str],
    },
}

/// The words YAML 1.1 and 1.2 resolve to something other than a string, or a reader
/// might (lower case). A new string equal to one is refused, as it would need quotes.
const RESERVED: [&str; 12] = [
    "y", "n", "yes", "no", "on", "off", "true", "false", "null", "inf", "nan", "infinity",
];

/// Whether `text` is a string ruamel writes as a plain scalar and every reader reads back
/// as that string: an ASCII letter, then letters, digits, `_ . / + : = -` and single
/// inner spaces, no `: `, not a reserved word, and short.
pub(crate) fn plain_safe(text: &str) -> bool {
    let mut chars = text.chars();
    let Some(first) = chars.next() else {
        return false;
    };
    first.is_ascii_alphabetic()
        && text.len() <= 200
        && !text.ends_with([' ', ':'])
        && !text.contains(": ")
        && !text.contains("  ")
        && text.chars().all(|c| {
            c.is_ascii_alphanumeric() || matches!(c, '_' | '.' | '/' | '+' | ':' | '=' | '-' | ' ')
        })
        && !RESERVED.contains(&text.to_ascii_lowercase().as_str())
}

/// Whether `key` may be one segment of an edited path: a letter or `_`, then letters,
/// digits, `_` and `-`. The path syntax of the editor reserves `.`, `[` and the rest.
fn key_ok(key: &str) -> bool {
    key.starts_with(|c: char| c.is_ascii_alphabetic() || c == '_')
        && key
            .chars()
            .all(|c| c.is_ascii_alphanumeric() || matches!(c, '_' | '-'))
}

/// What a scalar token is, for the layout check.
fn token_ok(token: &str) -> bool {
    if let Some(rest) = token.strip_prefix('\'') {
        // Single quotes: `''` is the only escape.
        let mut chars = rest.chars().peekable();
        while let Some(c) = chars.next() {
            if c == '\'' {
                if chars.peek() == Some(&'\'') {
                    chars.next();
                    continue;
                }
                return chars.next().is_none();
            }
        }
        return false;
    }
    if let Some(rest) = token.strip_prefix('"') {
        return rest
            .strip_suffix('"')
            .is_some_and(|inner| !inner.contains(['"', '\\']));
    }
    !token.is_empty()
        && !token.starts_with(|c: char| "[]{},&*!|>%@`#'\"?:- ".contains(c))
        && !token.ends_with(' ')
        && !token.contains(": ")
        && !token.contains(" #")
        && !token.ends_with(':')
}

/// A value after `key:` or `- `: a scalar token, or a flow list of them, optionally
/// followed by a comment. `Some(true)` when the value is empty (a nested block follows).
fn value_ok(rest: &str) -> Option<bool> {
    if rest.is_empty() {
        return Some(true);
    }
    let body = rest.strip_prefix(' ')?;
    if body.starts_with(' ') {
        return None;
    }
    // The comment, if any: for a quoted token, after its closing quote.
    let (value, comment) = split_comment(body);
    if let Some(comment) = comment {
        if !comment.starts_with('#') {
            return None;
        }
    }
    if matches!(value, "{}" | "[]") {
        return Some(false);
    }
    if let Some(items) = value.strip_prefix('[').and_then(|v| v.strip_suffix(']')) {
        let ok = !items.is_empty()
            && items
                .split(", ")
                .all(|item| token_ok(item) && !item.contains([',', '[', ']', '{', '}']));
        return ok.then_some(false);
    }
    token_ok(value).then_some(false)
}

/// Splits `body` into its value and the comment after it (the `#` onward, the spaces
/// before it dropped), honouring quotes. A comment must be set off by a space.
fn split_comment(body: &str) -> (&str, Option<&str>) {
    let end = if body.starts_with(['\'', '"']) {
        let bytes = body.as_bytes();
        let quote = bytes.first().copied().unwrap_or(b'\'');
        let mut i = 1;
        let mut end = body.len();
        while i < bytes.len() {
            if bytes.get(i) == Some(&quote) {
                if quote == b'\'' && bytes.get(i + 1) == Some(&b'\'') {
                    i += 2;
                    continue;
                }
                end = i + 1;
                break;
            }
            i += 1;
        }
        end
    } else {
        body.find(" #").unwrap_or(body.len())
    };
    let (value, _) = body.split_at(end);
    let value = if body.starts_with(['\'', '"']) {
        value
    } else {
        value.trim_end_matches(' ')
    };
    let rest = body.get(value.len()..).unwrap_or_default();
    let trimmed = rest.trim_start_matches(' ');
    if trimmed.is_empty() {
        (value, None)
    } else if rest.len() == trimmed.len() {
        // Nothing separates the value from what follows it: not a comment.
        (body, None)
    } else {
        (value, Some(trimmed))
    }
}

/// Whether `text` is laid out exactly as ruamel (`indent(mapping=2, sequence=4,
/// offset=2)`, `preserve_quotes`) would write it back, for the narrow grammar of the
/// native config subset: block mappings two columns apart, block lists whose dash sits
/// two columns in from their key, `key: value` with one space, flow lists as `[a, b]`,
/// quoted scalars as written, comments and blank lines anywhere, and a final newline.
/// Everything else (a tab, a trailing space, a `---`, a four-space indent, `key:  value`)
/// is not.
#[doc(hidden)]
#[must_use]
pub fn canonical(text: &str) -> bool {
    first_violation(text).is_none()
}

/// The 1-based line of `text` that makes it not [`canonical`] (0 for the text as a
/// whole).
#[doc(hidden)]
#[must_use]
pub fn first_violation(text: &str) -> Option<usize> {
    if !text.ends_with('\n') || text.trim().is_empty() {
        return Some(0);
    }
    // The indents a content line may start at: the enclosing block contexts.
    let mut stack: Vec<usize> = vec![0];
    // The indent the next content line must take when the previous line opened a block.
    let mut opened: Option<usize> = None;
    for (number, line) in text.trim_end_matches('\n').split('\n').enumerate() {
        let number = number + 1;
        if line.is_empty() {
            continue;
        }
        if line.ends_with(' ') || line.contains(['\t', '\r']) {
            return Some(number);
        }
        let indent = line.len() - line.trim_start_matches(' ').len();
        let body = line.get(indent..).unwrap_or_default();
        if body.starts_with('#') {
            continue;
        }
        if body == "---" || body == "..." || body.starts_with("--- ") {
            return Some(number);
        }
        if let Some(want) = opened.take() {
            if indent != want {
                return Some(number);
            }
            stack.push(indent);
        } else {
            while stack.last().is_some_and(|top| *top > indent) {
                stack.pop();
            }
            if stack.last() != Some(&indent) {
                return Some(number);
            }
        }
        // `- ` items; a mapping item continues its keys at the dash column plus two.
        let (mut here, mut body) = (indent, body);
        if let Some(item) = body.strip_prefix("- ") {
            here += 2;
            body = item;
            if body.starts_with(' ') {
                return Some(number);
            }
            stack.push(here);
            if !body.contains(": ") && !body.ends_with(':') {
                // A scalar item.
                match value_ok(&format!(" {body}")) {
                    Some(false) => continue,
                    _ => return Some(number),
                }
            }
        }
        let Some((key, rest)) = body.split_once(':') else {
            return Some(number);
        };
        if key.is_empty()
            || !key
                .chars()
                .all(|c| c.is_ascii_alphanumeric() || matches!(c, '_' | '-' | '.' | '/'))
        {
            return Some(number);
        }
        match value_ok(rest) {
            // A block follows: a mapping two columns in, or a list whose dash is two
            // columns in (offset 2).
            Some(true) => opened = Some(here + 2),
            Some(false) => {}
            None => return Some(number),
        }
    }
    opened.map(|_| 0)
}

/// `bh config set` / `unset` applied to `text`, or why not natively.
///
/// # Errors
///
/// A refusal when the text, the change or the result is outside what is proven.
pub fn apply(text: &str, change: &Change<'_>) -> Result<String, Refusal> {
    if !canonical(text) {
        return Err("a document ruamel would lay out differently");
    }
    let (Change::Set { path, .. } | Change::Unset { path }) = change;
    if path.is_empty() || !path.iter().all(|key| key_ok(key)) {
        return Err("a key the editor's path syntax cannot name exactly");
    }
    let doc = Document::from_str(text).map_err(|_| "YAML the editor does not parse")?;
    match change {
        Change::Set { path, value } => set(&doc, text, path, value)?,
        Change::Unset { path } => unset(&doc, text, path)?,
    }
    let out = doc.to_string();
    if !canonical(&out) {
        return Err("an edit the editor laid out differently from ruamel");
    }
    Ok(out)
}

/// The dotted path string the editor takes.
fn dotted(path: &[&str]) -> String {
    path.join(".")
}

/// The block mapping at `path`, `Ok(None)` when absent, a refusal when it is anything
/// but a block mapping.
fn block_mapping(doc: &Document, path: &[&str]) -> Result<Option<()>, Refusal> {
    if path.is_empty() {
        return Ok(Some(()));
    }
    match doc.try_get_path(&dotted(path)) {
        Ok(node) => {
            let map = node
                .as_mapping()
                .ok_or("a path that crosses a non-mapping")?;
            if map.is_flow_style() {
                return Err("a flow mapping on the path");
            }
            Ok(Some(()))
        }
        Err(yaml_edit::path::PathError::NotFound { .. }) => Ok(None),
        Err(_) => Err("a path the editor cannot walk"),
    }
}

/// Checks that every ancestor of `path` is a block mapping or absent (the first absent
/// one ends the check: the editor creates the rest).
fn check_parents(doc: &Document, path: &[&str]) -> Result<(), Refusal> {
    for end in 0..path.len().saturating_sub(1) {
        if block_mapping(doc, path.get(..=end).unwrap_or_default())?.is_none() {
            break;
        }
    }
    Ok(())
}

/// Where a node sits in a canonical document: its lines, and the blank and comment-only
/// lines after it that ruamel hands to the node (they are its trailing comment, so they
/// move or vanish with it, which a lossless editor does not do).
#[derive(Debug, Clone, Copy)]
struct Span {
    /// The line of its key.
    start: usize,
    /// One past its last content line.
    content_end: usize,
    /// One past the blank and comment-only lines that follow it, before the next content
    /// line.
    end: usize,
}

fn is_filler(line: &str) -> bool {
    let trimmed = line.trim_start_matches(' ');
    trimmed.is_empty() || trimmed.starts_with('#')
}

fn indent_of(line: &str) -> usize {
    line.len() - line.trim_start_matches(' ').len()
}

/// The span of the mapping entry at `path` in a canonical document (every key of the path
/// in a block mapping), `None` when a key is absent.
fn span_of(lines: &[&str], path: &[&str]) -> Option<Span> {
    let (mut lo, mut hi, mut indent) = (0, lines.len(), 0);
    let mut span = None;
    for key in path {
        let head = format!("{}{key}:", " ".repeat(indent));
        let start = (lo..hi).find(|&i| {
            lines.get(i).is_some_and(|line| {
                line.strip_prefix(&head)
                    .is_some_and(|rest| rest.is_empty() || rest.starts_with(' '))
            })
        })?;
        let mut end = start + 1;
        while end < hi
            && lines
                .get(end)
                .is_some_and(|line| is_filler(line) || indent_of(line) > indent)
        {
            end += 1;
        }
        let mut content_end = end;
        while content_end > start + 1 && lines.get(content_end - 1).is_some_and(|l| is_filler(l)) {
            content_end -= 1;
        }
        span = Some(Span {
            start,
            content_end,
            end,
        });
        lo = start + 1;
        hi = end;
        indent += 2;
    }
    span
}

/// Refuses a node ruamel would treat differently because of the comments and blank lines
/// in and after it.
fn check_surroundings(span: Span, lines: &[&str]) -> Result<(), Refusal> {
    let inner = lines.get(span.start..span.content_end).unwrap_or_default();
    if inner.iter().skip(1).any(|line| is_filler(line)) || span.end != span.content_end {
        return Err("comments or blank lines around a node ruamel moves with it");
    }
    Ok(())
}

/// Whether the scalar at `path` can be replaced: not quoted (ruamel keeps an old scalar's
/// quote style for a new string), and a trailing comment is kept where ruamel keeps it
/// only while the value's width does not change (ruamel keeps the comment's column, the
/// editor its distance from the value).
fn check_replacement(
    lines: &[&str],
    path: &[&str],
    old: &str,
    value: &Value,
) -> Result<(), Refusal> {
    if old.starts_with(['\'', '"']) {
        return Err("a quoted scalar, whose style ruamel keeps for the new value");
    }
    let (Some(span), Some(key)) = (span_of(lines, path), path.last()) else {
        return Err("a key the line scan cannot find");
    };
    let line = lines.get(span.start).copied().unwrap_or_default();
    let after = line
        .trim_start_matches(' ')
        .strip_prefix(&format!("{key}:"))
        .unwrap_or_default();
    let (token, comment) = split_comment(after.strip_prefix(' ').unwrap_or(after));
    if comment.is_none() {
        return Ok(());
    }
    let width = match value {
        Value::Bool(true) => 4,
        Value::Bool(false) => 5,
        Value::Number(n) => n.to_string().len(),
        Value::String(s) => s.len(),
        _ => return Err("a value with no width"),
    };
    if token.len() == width {
        Ok(())
    } else {
        Err("a value with a trailing comment whose width changes")
    }
}

/// A new key goes at the end of its parent mapping; ruamel puts it after the parent's
/// trailing comments and blank lines, the editor before them.
fn check_creation(lines: &[&str], path: &[&str], text: &str) -> Result<(), Refusal> {
    let parent = (1..path.len())
        .rev()
        .find_map(|depth| span_of(lines, path.get(..depth)?));
    match parent {
        Some(span) if span.end != span.content_end => {
            Err("a parent mapping followed by comments or blank lines")
        }
        None if text.ends_with("\n\n") => Err("a document that ends in blank lines"),
        _ => Ok(()),
    }
}

fn set(doc: &Document, text: &str, path: &[&str], value: &Value) -> Result<(), Refusal> {
    let new_is_list = matches!(value, Value::Array(_));
    let rendered = match value {
        Value::Bool(b) => YamlValue::scalar(*b),
        Value::Number(n) => YamlValue::scalar(n.as_i64().ok_or("a number that is not an i64")?),
        Value::String(s) if plain_safe(s) => YamlValue::scalar(s.as_str()),
        Value::Array(items) if !items.is_empty() => YamlValue::Sequence(
            items
                .iter()
                .map(|item| match item {
                    Value::String(s) if plain_safe(s) => Ok(YamlValue::scalar(s.as_str())),
                    _ => Err("a list item that is not a plain-safe string"),
                })
                .collect::<Result<Vec<_>, _>>()?,
        ),
        _ => return Err("a value the editor does not render"),
    };
    check_parents(doc, path)?;
    let lines: Vec<&str> = text.lines().collect();
    match doc.try_get_path(&dotted(path)) {
        Ok(node) => {
            if new_is_list {
                // Only a flow list is replaced: ruamel writes a new block list for it.
                if !node
                    .as_sequence()
                    .is_some_and(yaml_edit::Sequence::is_flow_style)
                {
                    return Err("a key that holds another kind of value");
                }
            } else if node.is_scalar() {
                check_replacement(&lines, path, &node.to_string(), value)?;
            } else {
                return Err("a key that holds another kind of value");
            }
        }
        Err(yaml_edit::path::PathError::NotFound { .. }) => check_creation(&lines, path, text)?,
        Err(_) => return Err("a path the editor cannot walk"),
    }
    doc.try_set_path(&dotted(path), rendered)
        .map_err(|_| "an edit the editor refused")
}

fn unset(doc: &Document, text: &str, path: &[&str]) -> Result<(), Refusal> {
    check_parents(doc, path)?;
    let node = doc
        .try_get_path(&dotted(path))
        .map_err(|_| "a key that is not there")?;
    if node
        .as_mapping()
        .is_some_and(yaml_edit::Mapping::is_flow_style)
    {
        return Err("a flow mapping");
    }
    // The highest node that goes: the key, and every parent it leaves empty. Its lines and
    // the comments after it must be plain.
    let mut top = path.len();
    while top > 1 {
        let parent = doc
            .try_get_path(&dotted(path.get(..top - 1).unwrap_or_default()))
            .ok();
        let only_child = parent
            .and_then(|n| n.as_mapping().map(yaml_edit::Mapping::len))
            .is_some_and(|len| len == 1);
        if !only_child {
            break;
        }
        top -= 1;
    }
    let lines: Vec<&str> = text.lines().collect();
    let span = span_of(&lines, path.get(..top).unwrap_or_default())
        .ok_or("a key the line scan cannot find")?;
    check_surroundings(span, &lines)?;
    doc.try_remove_path(&dotted(path))
        .map_err(|_| "an edit the editor refused")?;
    // The mappings that leave empty go too (`config_edit._unset_in`), but never the root.
    for depth in (1..path.len()).rev() {
        let parent = dotted(path.get(..depth).unwrap_or_default());
        let empty = doc
            .try_get_path(&parent)
            .ok()
            .and_then(|n| n.as_mapping().map(yaml_edit::Mapping::is_empty))
            .unwrap_or(false);
        if !empty {
            break;
        }
        doc.try_remove_path(&parent)
            .map_err(|_| "an edit the editor refused")?;
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    #![allow(clippy::unwrap_used, clippy::expect_used, clippy::panic)]

    use serde_json::json;

    use super::*;

    const DOC: &str = "# Fixture\nschema_version: 1\nproviders: [github]\nwork:\n  max_commits: 4\n  review_gate: human   # planted\n  validate_cmd: 'true'\npassthrough:\n  bd_enabled: true\n";

    fn set_to(text: &str, path: &[&str], value: &Value) -> Result<String, Refusal> {
        apply(text, &Change::Set { path, value })
    }

    #[test]
    fn a_scalar_is_replaced_in_place_and_comments_survive() {
        let out = set_to(DOC, &["work", "max_commits"], &json!(9)).unwrap();
        assert!(out.contains("  max_commits: 9\n") && out.contains("# planted"));
        let out = set_to(DOC, &["work", "review_gate"], &json!("agent")).unwrap();
        assert!(out.contains("review_gate: agent   # planted\n"));
        // A different width under a comment is left to the payload.
        assert!(set_to(DOC, &["work", "review_gate"], &json!("gh:run")).is_err());
        // ruamel keeps a quoted scalar's quotes for the new value; the editor does not.
        assert!(set_to(DOC, &["work", "validate_cmd"], &json!("just ci")).is_err());
        let out = set_to(DOC, &["work", "demo_cmd"], &json!("just ci")).unwrap();
        assert!(out.contains("  demo_cmd: just ci\npassthrough:"));
    }

    #[test]
    fn a_flow_list_becomes_a_block_list_and_new_keys_are_appended() {
        let out = set_to(DOC, &["providers"], &json!(["github", "gitlab"])).unwrap();
        assert!(out.contains("providers:\n  - github\n  - gitlab\nwork:"));
        let out = set_to(DOC, &["work", "integration_branch"], &json!("main")).unwrap();
        assert!(out.contains("  validate_cmd: 'true'\n  integration_branch: main\npassthrough:"));
        let out = set_to(DOC, &["extra", "deeper"], &json!(true)).unwrap();
        assert!(out.ends_with("  bd_enabled: true\nextra:\n  deeper: true\n"));
    }

    #[test]
    fn unset_removes_a_key_and_prunes_the_mappings_it_empties() {
        let out = apply(
            DOC,
            &Change::Unset {
                path: &["work", "validate_cmd"],
            },
        )
        .unwrap();
        assert!(!out.contains("validate_cmd") && out.contains("review_gate"));
        let out = apply(
            DOC,
            &Change::Unset {
                path: &["passthrough", "bd_enabled"],
            },
        )
        .unwrap();
        assert!(!out.contains("passthrough"));
        let out = apply(DOC, &Change::Unset { path: &["work"] }).unwrap();
        assert!(!out.contains("work") && out.contains("providers"));
        assert!(apply(
            DOC,
            &Change::Unset {
                path: &["nope", "key"]
            }
        )
        .is_err());
        assert!(apply(
            DOC,
            &Change::Unset {
                path: &["work", "nope"]
            }
        )
        .is_err());
    }

    #[test]
    fn what_ruamel_would_lay_out_differently_is_refused() {
        for text in [
            "a:\n    b: 1\n",
            "a:   1\n",
            "a: 1 \n",
            "a: 1",
            "---\na: 1\n",
            "a:\n- x\n",
            "a: {b: 1}\n",
            "a:\n  b:\n\tc: 1\n",
        ] {
            assert!(!canonical(text), "{text:?}");
        }
        for text in [
            DOC,
            "a: 1\n\n# c\nb:\n  - x\n  - 'y z'\n",
            "- a: 1\n  b: 2\n",
        ] {
            assert!(canonical(text), "{text:?}");
        }
    }

    #[test]
    fn values_the_editor_would_have_to_quote_or_cannot_render_are_refused() {
        for value in [
            json!("true"),
            json!("12"),
            json!("a: b"),
            json!("a #b"),
            json!(""),
            json!(1.5),
            json!(null),
            json!({"a": 1}),
            json!([]),
            json!([1]),
            json!("héllo"),
        ] {
            assert!(
                set_to(DOC, &["work", "max_commits"], &value).is_err(),
                "{value}"
            );
        }
        for key in ["a.b", "a[0]", "0", "", "a b", "é"] {
            assert!(set_to(DOC, &[key], &json!(1)).is_err(), "{key:?}");
        }
    }

    #[test]
    fn a_flow_mapping_or_a_scalar_on_the_path_is_refused() {
        let flow = "schema_version: 1\nwork: {max_commits: 4}\n";
        // The flow mapping is not even a canonical layout; the walk refuses it too.
        assert!(set_to(flow, &["work", "max_commits"], &json!(5)).is_err());
        assert!(set_to(DOC, &["schema_version", "x"], &json!(5)).is_err());
        assert!(set_to(DOC, &["work", "max_commits", "x"], &json!(5)).is_err());
        // A scalar replaced by a list, a list by a scalar, a mapping by anything.
        assert!(set_to(DOC, &["work", "max_commits"], &json!(["a"])).is_err());
        assert!(set_to(DOC, &["providers"], &json!("x")).is_err());
        assert!(set_to(DOC, &["work"], &json!(1)).is_err());
    }
}
