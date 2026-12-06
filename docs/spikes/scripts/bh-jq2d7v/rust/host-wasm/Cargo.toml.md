# `rust/host-wasm/Cargo.toml` (bh-jq2d7v spike source)

Stored as markdown (see `materialize.py`). Option (b): a Rust host embedding wasmtime with the
component model and WASI preview 2, loading the componentize-py guest (`wasm_guest/app.py`).

```toml
[package]
name = "bhplug-wasm-host"
version = "0.1.0"
edition = "2021"
publish = false
description = "bh-jq2d7v spike: option (b), a wasmtime component host for the bh:plugin/port world"

[workspace]

[dependencies]
wasmtime = "51"
wasmtime-wasi = "51"
serde_json = "1"

[profile.release]
opt-level = 3
```
