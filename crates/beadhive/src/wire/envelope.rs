//! The `jsonout.py` envelope (Rust ADR Decision 3, item 3).

use serde_json::{Map, Value};

use super::Dumps;

/// `payload` with the version envelope merged in front of it: `jsonout.envelope`.
///
/// `schema_version` and `command` come first, then the payload's keys in order. A payload
/// key of the same name wins its value but keeps the envelope's position, as
/// `{"schema_version": v, "command": c, **payload}` does in Python.
#[must_use]
pub fn envelope(command: &str, schema_version: u64, payload: Map<String, Value>) -> Value {
    let mut out = Map::new();
    out.insert("schema_version".into(), Value::from(schema_version));
    out.insert("command".into(), Value::from(command));
    for (k, v) in payload {
        out.insert(k, v);
    }
    Value::Object(out)
}

/// The stdout of `jsonout.emit(payload)`: `json.dumps(payload, indent=2)` and a newline.
///
/// # Errors
///
/// Only if serialization fails, which a [`Value`] does not.
pub fn emit(payload: &Value) -> Result<String, serde_json::Error> {
    let mut text = Dumps::JSONOUT.dumps(payload)?;
    text.push('\n');
    Ok(text)
}
