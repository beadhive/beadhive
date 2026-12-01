# `schemacheck/Cargo.toml` (bh-n0tooh spike prototype source)

Stored as markdown because the native impact map owns only `.py`, `.md` and `.json`;
`materialize.py` extracts the fenced block.

```toml
[package]
name = "schemacheck"
version = "0.0.0"
edition = "2021"
publish = false
description = "bh-n0tooh spike: compile every bh JSON Schema with the jsonschema crate"

[workspace]

[dependencies]
# resolve-file: our schemas $ref sibling files; no HTTP resolution (offline, like the gate).
jsonschema = { version = "=0.64.0", default-features = false, features = ["resolve-file"] }
serde_json = "1"
```
