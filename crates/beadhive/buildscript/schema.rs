//! A JSON Schema (draft 2020-12) validator for the keyword subset the published wire
//! schemas use, so the build can hold the operation catalog to its own schema
//! (`operation-catalog-v1.schema.json`, Rust ADR Decision 3) without a full validator
//! crate.
//!
//! It interprets the schema document; nothing about the catalog is hard-coded here. A
//! schema that uses a keyword outside the subset, or a `$ref` that is not a local JSON
//! pointer, is refused before any instance is checked: a check that cannot run fails
//! (Decision 9 rule 4), it never passes by ignoring what it does not understand.
//!
//! Applicators: `$ref` (local), `allOf`, `anyOf`, `oneOf`, `not`, `if`/`then`/`else`,
//! `properties`, `additionalProperties`, `items`. Assertions: `type`, `const`, `enum`,
//! `required`, `minProperties`, `maxProperties`, `minItems`, `maxItems`, `uniqueItems`,
//! `minLength`, `maxLength`, `pattern`. Annotations (ignored): `$id`, `$schema`,
//! `$comment`, `$defs`, `title`, `description`, `default`, `examples`.
//!
//! Shared by `build.rs` and `tests/catalog_build.rs` (by `#[path]`).

use std::collections::HashMap;
use std::fmt::Write as _;

use regex::Regex;
use serde_json::{Map, Value};

/// Keywords that never change a verdict.
const ANNOTATIONS: &[&str] = &[
    "$id",
    "$schema",
    "$comment",
    "$defs",
    "title",
    "description",
    "default",
    "examples",
];

/// Keywords whose value is one subschema.
const SCHEMA_VALUED: &[&str] = &["additionalProperties", "items", "not", "if", "then", "else"];

/// Keywords whose value is an array of subschemas.
const SCHEMA_ARRAYS: &[&str] = &["allOf", "anyOf", "oneOf"];

/// Keywords whose value is a map of subschemas.
const SCHEMA_MAPS: &[&str] = &["properties", "$defs"];

/// Assertions with a non-schema value.
const ASSERTIONS: &[&str] = &[
    "$ref",
    "type",
    "const",
    "enum",
    "required",
    "minProperties",
    "maxProperties",
    "minItems",
    "maxItems",
    "uniqueItems",
    "minLength",
    "maxLength",
    "pattern",
];

/// The JSON Schema type names.
const TYPES: &[&str] = &[
    "null", "boolean", "object", "array", "string", "number", "integer",
];

/// At most this many violations are reported.
const MAX_REPORTED: usize = 20;

/// Validates `instance` against `schema`.
///
/// # Errors
///
/// The violations found (instance path and reason, one per line, at most 20), or why the
/// schema itself cannot be applied: an unsupported keyword, a non-local or dangling
/// `$ref`, a malformed keyword value or an invalid `pattern`.
pub(crate) fn validate(schema: &Value, instance: &Value) -> Result<(), String> {
    let mut validator = Validator {
        root: schema,
        patterns: HashMap::new(),
    };
    validator.check_schema(schema, "#")?;
    let mut errors = Vec::new();
    validator.apply(schema, instance, "", &mut errors)?;
    if errors.is_empty() {
        return Ok(());
    }
    let total = errors.len();
    errors.truncate(MAX_REPORTED);
    let mut report = errors.join("\n");
    if total > MAX_REPORTED {
        write!(report, "\n... and {} more", total - MAX_REPORTED).map_err(|e| e.to_string())?;
    }
    Err(report)
}

struct Validator<'s> {
    root: &'s Value,
    patterns: HashMap<String, Regex>,
}

impl<'s> Validator<'s> {
    /// Refuses a schema this validator cannot apply in full, wherever the unsupported
    /// part sits (a branch no instance reaches still fails).
    fn check_schema(&mut self, schema: &'s Value, at: &str) -> Result<(), String> {
        let map = match schema {
            Value::Bool(_) => return Ok(()),
            Value::Object(map) => map,
            _ => return Err(format!("schema {at}: is neither an object nor a boolean")),
        };
        for (keyword, value) in map {
            let here = format!("{at}/{keyword}");
            if SCHEMA_VALUED.contains(&keyword.as_str()) {
                self.check_schema(value, &here)?;
            } else if SCHEMA_ARRAYS.contains(&keyword.as_str()) {
                let items = value
                    .as_array()
                    .filter(|a| !a.is_empty())
                    .ok_or_else(|| format!("schema {here}: is not a non-empty array"))?;
                for (i, sub) in items.iter().enumerate() {
                    self.check_schema(sub, &format!("{here}/{i}"))?;
                }
            } else if SCHEMA_MAPS.contains(&keyword.as_str()) {
                let subs = value
                    .as_object()
                    .ok_or_else(|| format!("schema {here}: is not an object"))?;
                for (name, sub) in subs {
                    self.check_schema(sub, &format!("{here}/{name}"))?;
                }
            } else if keyword == "$ref" {
                self.resolve(value, &here)?;
            } else if keyword == "pattern" {
                let pattern = value
                    .as_str()
                    .ok_or_else(|| format!("schema {here}: is not a string"))?;
                self.pattern(pattern, &here)?;
            } else if ASSERTIONS.contains(&keyword.as_str()) {
                check_assertion(keyword, value, &here)?;
            } else if !ANNOTATIONS.contains(&keyword.as_str()) {
                return Err(format!(
                    "schema {here}: keyword `{keyword}` is not supported by the build's \
                     validator; extend crates/beadhive/buildscript/schema.rs"
                ));
            }
        }
        Ok(())
    }

    fn resolve(&self, reference: &Value, at: &str) -> Result<&'s Value, String> {
        let pointer = reference
            .as_str()
            .and_then(|r| r.strip_prefix('#'))
            .ok_or_else(|| format!("schema {at}: only a local `#...` $ref is supported"))?;
        self.root
            .pointer(pointer)
            .ok_or_else(|| format!("schema {at}: $ref `#{pointer}` resolves to nothing"))
    }

    fn pattern(&mut self, pattern: &str, at: &str) -> Result<&Regex, String> {
        if !self.patterns.contains_key(pattern) {
            let compiled = Regex::new(pattern)
                .map_err(|e| format!("schema {at}: pattern `{pattern}` does not compile: {e}"))?;
            self.patterns.insert(pattern.to_string(), compiled);
        }
        self.patterns
            .get(pattern)
            .ok_or_else(|| format!("schema {at}: pattern `{pattern}` was not cached"))
    }

    /// Applies `schema` to `instance` (at instance path `path`), pushing every violation
    /// onto `errors`. `Err` only when the schema cannot be applied.
    fn apply(
        &mut self,
        schema: &'s Value,
        instance: &Value,
        path: &str,
        errors: &mut Vec<String>,
    ) -> Result<(), String> {
        let map = match schema {
            Value::Bool(true) => return Ok(()),
            Value::Bool(false) => {
                errors.push(format!("{}: is not allowed here", shown(path)));
                return Ok(());
            }
            Value::Object(map) => map,
            _ => return Err(format!("schema at {}: is not a schema", shown(path))),
        };
        if let Some(reference) = map.get("$ref") {
            let target = self.resolve(reference, path)?;
            self.apply(target, instance, path, errors)?;
        }
        assertions(map, instance, path, errors)?;
        self.combinators(map, instance, path, errors)?;
        match instance {
            Value::Object(object) => self.object(map, object, path, errors)?,
            Value::Array(items) => self.array(map, items, path, errors)?,
            Value::String(text) => self.string(map, text, path, errors)?,
            _ => {}
        }
        Ok(())
    }

    /// `allOf`, `anyOf`, `oneOf`, `not` and `if`/`then`/`else`.
    fn combinators(
        &mut self,
        map: &'s Map<String, Value>,
        instance: &Value,
        path: &str,
        errors: &mut Vec<String>,
    ) -> Result<(), String> {
        for sub in map
            .get("allOf")
            .and_then(Value::as_array)
            .into_iter()
            .flatten()
        {
            self.apply(sub, instance, path, errors)?;
        }
        if let Some(subs) = map.get("anyOf").and_then(Value::as_array) {
            if self.passing(subs, instance, path)? == 0 {
                errors.push(format!("{}: matches none of `anyOf`", shown(path)));
            }
        }
        if let Some(subs) = map.get("oneOf").and_then(Value::as_array) {
            let passing = self.passing(subs, instance, path)?;
            if passing != 1 {
                errors.push(format!(
                    "{}: matches {passing} of `oneOf`, not exactly one",
                    shown(path)
                ));
            }
        }
        if let Some(sub) = map.get("not") {
            if self.passes(sub, instance, path)? {
                errors.push(format!("{}: matches a `not` schema", shown(path)));
            }
        }
        if let Some(condition) = map.get("if") {
            let branch = if self.passes(condition, instance, path)? {
                "then"
            } else {
                "else"
            };
            if let Some(sub) = map.get(branch) {
                self.apply(sub, instance, path, errors)?;
            }
        }
        Ok(())
    }

    fn passes(&mut self, schema: &'s Value, instance: &Value, path: &str) -> Result<bool, String> {
        let mut scratch = Vec::new();
        self.apply(schema, instance, path, &mut scratch)?;
        Ok(scratch.is_empty())
    }

    fn passing(
        &mut self,
        schemas: &'s [Value],
        instance: &Value,
        path: &str,
    ) -> Result<usize, String> {
        let mut count = 0;
        for sub in schemas {
            if self.passes(sub, instance, path)? {
                count += 1;
            }
        }
        Ok(count)
    }

    fn object(
        &mut self,
        map: &'s Map<String, Value>,
        object: &Map<String, Value>,
        path: &str,
        errors: &mut Vec<String>,
    ) -> Result<(), String> {
        for name in map
            .get("required")
            .and_then(Value::as_array)
            .into_iter()
            .flatten()
        {
            let name = name.as_str().ok_or_else(|| {
                format!("schema at {}: `required` holds a non-string", shown(path))
            })?;
            if !object.contains_key(name) {
                errors.push(format!(
                    "{}: missing required property `{name}`",
                    shown(path)
                ));
            }
        }
        bound(
            map,
            "minProperties",
            object.len(),
            path,
            errors,
            |len, min| len >= min,
        )?;
        bound(
            map,
            "maxProperties",
            object.len(),
            path,
            errors,
            |len, max| len <= max,
        )?;
        let properties = map.get("properties").and_then(Value::as_object);
        for (name, value) in object {
            let here = format!("{path}/{}", escape(name));
            match properties.and_then(|p| p.get(name)) {
                Some(sub) => self.apply(sub, value, &here, errors)?,
                None => {
                    if let Some(extra) = map.get("additionalProperties") {
                        if extra == &Value::Bool(false) {
                            errors
                                .push(format!("{}: property `{name}` is not allowed", shown(path)));
                        } else {
                            self.apply(extra, value, &here, errors)?;
                        }
                    }
                }
            }
        }
        Ok(())
    }

    fn array(
        &mut self,
        map: &'s Map<String, Value>,
        items: &[Value],
        path: &str,
        errors: &mut Vec<String>,
    ) -> Result<(), String> {
        bound(map, "minItems", items.len(), path, errors, |len, min| {
            len >= min
        })?;
        bound(map, "maxItems", items.len(), path, errors, |len, max| {
            len <= max
        })?;
        if map.get("uniqueItems") == Some(&Value::Bool(true)) {
            for (i, item) in items.iter().enumerate() {
                if items.iter().skip(i + 1).any(|other| json_eq(item, other)) {
                    errors.push(format!("{}: {} is repeated", shown(path), brief(item)));
                }
            }
        }
        if let Some(sub) = map.get("items") {
            for (i, item) in items.iter().enumerate() {
                self.apply(sub, item, &format!("{path}/{i}"), errors)?;
            }
        }
        Ok(())
    }

    fn string(
        &mut self,
        map: &'s Map<String, Value>,
        text: &str,
        path: &str,
        errors: &mut Vec<String>,
    ) -> Result<(), String> {
        let chars = text.chars().count();
        bound(map, "minLength", chars, path, errors, |len, min| len >= min)?;
        bound(map, "maxLength", chars, path, errors, |len, max| len <= max)?;
        if let Some(pattern) = map.get("pattern").and_then(Value::as_str) {
            if !self.pattern(pattern, path)?.is_match(text) {
                errors.push(format!(
                    "{}: {text:?} does not match `{pattern}`",
                    shown(path)
                ));
            }
        }
        Ok(())
    }
}

/// `type`, `const` and `enum`.
fn assertions(
    map: &Map<String, Value>,
    instance: &Value,
    path: &str,
    errors: &mut Vec<String>,
) -> Result<(), String> {
    if let Some(expected) = map.get("type") {
        let names: Vec<&str> = match expected {
            Value::String(name) => vec![name.as_str()],
            Value::Array(names) => names.iter().filter_map(Value::as_str).collect(),
            _ => return Err(format!("schema at {}: `type` is malformed", shown(path))),
        };
        if !names.iter().any(|name| is_type(instance, name)) {
            errors.push(format!(
                "{}: {} is not of type {}",
                shown(path),
                brief(instance),
                names.join(" or ")
            ));
        }
    }
    if let Some(constant) = map.get("const") {
        if !json_eq(constant, instance) {
            errors.push(format!(
                "{}: {} is not {constant}",
                shown(path),
                brief(instance)
            ));
        }
    }
    if let Some(options) = map.get("enum") {
        let options = options
            .as_array()
            .ok_or_else(|| format!("schema at {}: `enum` is not an array", shown(path)))?;
        if !options.iter().any(|o| json_eq(o, instance)) {
            errors.push(format!(
                "{}: {} is not one of {}",
                shown(path),
                brief(instance),
                Value::Array(options.clone())
            ));
        }
    }
    Ok(())
}

/// Refuses an assertion whose value is malformed, so it can never be skipped silently.
fn check_assertion(keyword: &str, value: &Value, at: &str) -> Result<(), String> {
    let ok = match keyword {
        "type" => match value {
            Value::String(name) => TYPES.contains(&name.as_str()),
            Value::Array(names) => {
                !names.is_empty()
                    && names
                        .iter()
                        .all(|n| n.as_str().is_some_and(|n| TYPES.contains(&n)))
            }
            _ => false,
        },
        "enum" => value.as_array().is_some_and(|a| !a.is_empty()),
        "required" => value
            .as_array()
            .is_some_and(|a| a.iter().all(Value::is_string)),
        "uniqueItems" => value.is_boolean(),
        "minProperties" | "maxProperties" | "minItems" | "maxItems" | "minLength" | "maxLength" => {
            value.as_u64().is_some()
        }
        // `const` takes any value; `$ref` and `pattern` are checked by the caller.
        _ => true,
    };
    if ok {
        Ok(())
    } else {
        Err(format!("schema {at}: malformed `{keyword}` value {value}"))
    }
}

/// Checks a size keyword (`minItems`, `maxLength`, ...) when the schema has it.
fn bound(
    map: &Map<String, Value>,
    keyword: &str,
    actual: usize,
    path: &str,
    errors: &mut Vec<String>,
    holds: impl Fn(usize, usize) -> bool,
) -> Result<(), String> {
    let Some(limit) = map.get(keyword) else {
        return Ok(());
    };
    let limit = limit
        .as_u64()
        .and_then(|l| usize::try_from(l).ok())
        .ok_or_else(|| format!("schema at {}: `{keyword}` is not a count", shown(path)))?;
    if !holds(actual, limit) {
        errors.push(format!(
            "{}: size {actual} violates `{keyword}: {limit}`",
            shown(path)
        ));
    }
    Ok(())
}

fn is_type(instance: &Value, name: &str) -> bool {
    match name {
        "null" => instance.is_null(),
        "boolean" => instance.is_boolean(),
        "object" => instance.is_object(),
        "array" => instance.is_array(),
        "string" => instance.is_string(),
        "number" => instance.is_number(),
        "integer" => {
            instance.is_i64()
                || instance.is_u64()
                || instance
                    .as_f64()
                    .is_some_and(|f| f.is_finite() && f.fract().abs() < f64::EPSILON)
        }
        _ => false,
    }
}

/// JSON equality: numbers compare by value (`1` equals `1.0`), objects ignore key order.
fn json_eq(left: &Value, right: &Value) -> bool {
    match (left, right) {
        (Value::Number(l), Value::Number(r)) => {
            l == r
                || matches!((l.as_f64(), r.as_f64()),
                    (Some(lf), Some(rf)) if (lf - rf).abs() < f64::EPSILON)
        }
        (Value::Array(l), Value::Array(r)) => {
            l.len() == r.len() && l.iter().zip(r).all(|(li, ri)| json_eq(li, ri))
        }
        (Value::Object(l), Value::Object(r)) => {
            l.len() == r.len()
                && l.iter()
                    .all(|(key, lv)| r.get(key).is_some_and(|rv| json_eq(lv, rv)))
        }
        _ => left == right,
    }
}

/// A JSON pointer token.
fn escape(name: &str) -> String {
    name.replace('~', "~0").replace('/', "~1")
}

fn shown(path: &str) -> &str {
    if path.is_empty() {
        "/"
    } else {
        path
    }
}

/// An instance value, cut short for a message.
fn brief(value: &Value) -> String {
    let text = value.to_string();
    match text.char_indices().nth(60) {
        Some((cut, _)) => format!("{}...", text.get(..cut).unwrap_or_default()),
        None => text,
    }
}
