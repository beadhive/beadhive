# `judge/Cargo.toml` (bh-n0tooh spike prototype source)

Stored as markdown because the native impact map owns only `.py`, `.md` and `.json`;
`materialize.py` extracts the fenced block.

```toml
[package]
name = "bh-judge-haiku-rs"
version = "0.0.0"
edition = "2021"
publish = false
description = "bh-n0tooh spike: the bh-judge/1 reference judge (bh-judge-haiku) ported to Rust"

[workspace]

[[bin]]
name = "bh-judge-haiku-rs"
path = "src/main.rs"

[dependencies]
# Default features: rustls TLS, the blocking client for a one-shot command.
reqwest = { version = "=0.13.5", features = ["blocking", "json"] }
# preserve_order: a request's option order is the prompt order and the argmax tie-break.
serde_json = { version = "1", features = ["preserve_order", "float_roundtrip"] }
# Validates the response against the packaged bh-judge/1 schema (draft 2020-12), offline.
jsonschema = { version = "=0.64.0", default-features = false }
```
