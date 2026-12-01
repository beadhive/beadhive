# `beadsgen/Cargo.toml` (bh-n0tooh spike prototype source)

Stored as markdown because the native impact map owns only `.py`, `.md` and `.json`;
`materialize.py` extracts the fenced block.

```toml
[package]
name = "beadsgen"
version = "0.0.0"
edition = "2021"
publish = false
description = "bh-n0tooh spike: generate the Beads v1.3 client from its OpenAPI 3.0.3 spec with progenitor"

[workspace]

[dependencies]
progenitor = "=0.17.0"
progenitor-client = "0.17"
reqwest = { version = "0.13", features = ["json", "stream", "query"] }
serde = { version = "1", features = ["derive"] }
serde_json = "1"
chrono = { version = "0.4", features = ["serde"] }
uuid = { version = "1", features = ["serde", "v4"] }
futures = "0.3"
regress = "0.10"
# For src/bin/gen.rs: write the generated source out so it can be counted and read.
openapiv3 = "2"
yaml_serde = "0.10"
syn = { version = "2", features = ["full"] }
prettyplease = "0.2"
```
