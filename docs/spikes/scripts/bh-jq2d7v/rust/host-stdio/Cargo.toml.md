# `rust/host-stdio/Cargo.toml` (bh-jq2d7v spike source)

Stored as markdown because the native impact map owns only `.py`, `.md` and `.json` under
`docs/spikes/scripts/`; `materialize.py` extracts the fenced block into a buildable project.

```toml
[package]
name = "bhplug-host"
version = "0.1.0"
edition = "2021"
publish = false
description = "bh-jq2d7v spike: a Rust bh-plugin/1 host (and a Rust echo plugin for the transport floor)"

[workspace]

[dependencies]
serde_json = "1"
sha2 = "0.10"

[profile.release]
opt-level = 3
lto = true
codegen-units = 1
```
