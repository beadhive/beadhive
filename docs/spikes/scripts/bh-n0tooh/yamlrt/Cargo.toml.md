# `yamlrt/Cargo.toml` (bh-n0tooh spike prototype source)

Stored as markdown because the native impact map owns only `.py`, `.md` and `.json`;
`materialize.py` extracts the fenced block.

```toml
[package]
name = "yamlrt"
version = "0.0.0"
edition = "2021"
publish = false
description = "bh-n0tooh spike: comment-preserving YAML edit candidates under bh config-set edits"

[workspace]

[dependencies]
yaml-edit = "=0.3.6"
nondestructive = "=0.0.30"
yamlpatch = "=1.33.1"
yamlpath = "=1.33.1"
yaml_serde = "=0.10.7"
indexmap = "2"
serde_json = "1"
```
