# `schemacheck/src/main.rs` (bh-n0tooh spike prototype source)

Stored as markdown because the native impact map owns only `.py`, `.md` and `.json`;
`materialize.py` extracts the fenced block.

```rust
//! bh-n0tooh spike: meta-validate and compile JSON Schemas with the `jsonschema` crate.
//!
//! Reads schema paths (one per line) on stdin; prints one JSON line per schema:
//! `{"path", "meta_ok", "compile_ok", "error"}`. Offline: only `file://` references resolve.

use std::io::{BufRead, Write};

use serde_json::{json, Value};

fn check(path: &str) -> Value {
    let text = match std::fs::read_to_string(path) {
        Ok(t) => t,
        Err(e) => return json!({"path": path, "meta_ok": false, "compile_ok": false, "error": e.to_string()}),
    };
    let schema: Value = match serde_json::from_str(&text) {
        Ok(v) => v,
        Err(e) => return json!({"path": path, "meta_ok": false, "compile_ok": false, "error": e.to_string()}),
    };
    let meta = jsonschema::meta::validate(&schema).err().map(|e| e.to_string());
    let base = format!("file://{}", std::fs::canonicalize(path).unwrap().display());
    let compiled = jsonschema::options().with_base_uri(base).build(&schema).err().map(|e| e.to_string());
    json!({
        "path": path,
        "meta_ok": meta.is_none(),
        "compile_ok": compiled.is_none(),
        "error": meta.or(compiled),
    })
}

fn main() {
    let stdout = std::io::stdout();
    let mut out = stdout.lock();
    for line in std::io::stdin().lock().lines() {
        let path = line.expect("stdin");
        if !path.trim().is_empty() {
            writeln!(out, "{}", check(path.trim())).expect("stdout");
        }
    }
}
```
