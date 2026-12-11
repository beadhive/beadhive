//! The wire types: Rust for the `--json` results a native command produces (Rust ADR
//! Decision 3, items 2 and 3; bh-j2yucg).
//!
//! A native `--json` result is held to three published facts: the wire schema the catalog
//! names as the operation's `result_schema`, the `jsonout.py` envelope, and the bytes the
//! Python payload prints for the same invocation (the replay oracle compares stdout
//! exactly). This module is the Rust side of all three.
//!
//! - **The schemas** ([`Schema`]). Every M3 operation's result schema in the compiled-in
//!   catalog is `json-value:1`, the catalog's "no narrower contract yet" schema: any JSON
//!   value. Its Rust type is [`serde_json::Value`] with the crate's `preserve_order`
//!   feature, so an object keeps its keys in document order, as a Python `dict` does.
//!   [`Schema::for_urn`] names the schemas this crate has a type for; a wire release that
//!   narrows an operation's result needs a type here before that operation can go native.
//! - **The bytes** ([`Dumps`]). Python's `json.dumps` and `serde_json` disagree on almost
//!   everything but the grammar: separators, `ensure_ascii`, float notation. [`Dumps`] is
//!   a `serde_json` formatter that writes what `json.dumps(obj, indent=...,
//!   ensure_ascii=...)` writes, so a parsed payload re-emits byte for byte ([`parse`]
//!   then [`Dumps::dumps`]).
//! - **The envelope** ([`envelope`], [`emit`]): `schema_version` and `command` first,
//!   merged flat, `indent=2`, the `jsonout.envelope` / `jsonout.emit` pair.
//!
//! **What [`parse`] refuses**, rather than re-emitting something else:
//! - an integer outside 64 bits (`serde_json` would read it as a float, and Python wrote
//!   it as an exact integer);
//! - `NaN`, `Infinity` and `-Infinity` (Python's `allow_nan` extension, not JSON);
//! - a lone UTF-16 surrogate escape, and nesting deeper than `serde_json`'s 128 levels.
//!
//! The conformance evidence is `tests/wire_conformance.rs`: every `--json` case of the M3
//! replay corpus (`tests/oracle/corpus`, recorded from the Python commands) round-trips
//! byte for byte, and so do Python-produced edge cases
//! (`tests/fixtures/wire_conformance.py`, the real `json.dumps` and `beadhive.jsonout`).

mod envelope;
mod pyjson;

pub use envelope::{emit, envelope};
pub use pyjson::{py_float_repr, Dumps};
use serde_json::Value;

/// The URN of `json-value:1`, the schema of every M3 operation's result.
pub const JSON_VALUE_V1: &str = "urn:beadhive:wire-schema:json-value:1";

/// A wire schema this crate has a Rust type for.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Schema {
    /// `urn:beadhive:wire-schema:json-value:1`: any JSON value. Its Rust type is
    /// [`serde_json::Value`] (insertion-ordered objects).
    JsonValue,
}

impl Schema {
    /// Every schema with a Rust type, in URN order.
    pub const ALL: [Schema; 1] = [Schema::JsonValue];

    /// The schema whose URN is `urn`, if this crate has a type for it.
    #[must_use]
    pub fn for_urn(urn: &str) -> Option<Self> {
        Self::ALL.into_iter().find(|s| s.urn() == urn)
    }

    /// The schema's URN, as the catalog's `result_schema` spells it.
    #[must_use]
    pub fn urn(self) -> &'static str {
        match self {
            Self::JsonValue => JSON_VALUE_V1,
        }
    }

    /// `text` read as an instance of this schema.
    ///
    /// # Errors
    ///
    /// [`ParseError`] when `text` is not one JSON document [`parse`] accepts, or is not
    /// an instance of the schema.
    pub fn parse(self, text: &str) -> Result<Value, ParseError> {
        match self {
            // `json-value:1` admits every JSON type, so any document is an instance.
            Self::JsonValue => parse(text),
        }
    }
}

/// Why a document was refused.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum ParseError {
    /// Not one JSON document (`serde_json`'s message).
    Json(String),
    /// An integer token `serde_json` would read as a float, losing the exact value.
    WideInteger(String),
}

impl std::fmt::Display for ParseError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        match self {
            Self::Json(e) => write!(f, "not one JSON document: {e}"),
            Self::WideInteger(t) => write!(f, "the integer {t} does not fit in 64 bits"),
        }
    }
}

impl std::error::Error for ParseError {}

/// `text` as one JSON value, objects in document order.
///
/// # Errors
///
/// [`ParseError::Json`] for anything `serde_json` refuses (trailing data, `NaN`, a lone
/// surrogate, nesting past 128); [`ParseError::WideInteger`] for an integer outside
/// `i64`/`u64`.
pub fn parse(text: &str) -> Result<Value, ParseError> {
    let value = serde_json::from_str(text).map_err(|e| ParseError::Json(e.to_string()))?;
    if let Some(token) = wide_integer(text) {
        return Err(ParseError::WideInteger(token.to_string()));
    }
    Ok(value)
}

/// The first integer token of `text` (valid JSON) that fits neither `i64` nor `u64`.
fn wide_integer(text: &str) -> Option<&str> {
    let bytes = text.as_bytes();
    let mut i = 0;
    while let Some(&b) = bytes.get(i) {
        match b {
            b'"' => {
                // Skip the string: a backslash escapes the next byte; the input is valid JSON.
                i += 1;
                while let Some(&c) = bytes.get(i) {
                    i += if c == b'\\' { 2 } else { 1 };
                    if c == b'"' {
                        break;
                    }
                }
            }
            b'-' | b'0'..=b'9' => {
                let start = i;
                while bytes
                    .get(i)
                    .is_some_and(|c| matches!(c, b'-' | b'+' | b'.' | b'e' | b'E' | b'0'..=b'9'))
                {
                    i += 1;
                }
                let token = text.get(start..i)?;
                let integral = !token.contains(['.', 'e', 'E']);
                if integral && token.parse::<i64>().is_err() && token.parse::<u64>().is_err() {
                    return Some(token);
                }
            }
            _ => i += 1,
        }
    }
    None
}

#[cfg(test)]
mod tests;
