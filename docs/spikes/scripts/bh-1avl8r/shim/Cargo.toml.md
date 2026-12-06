# `shim/Cargo.toml` (bh-1avl8r spike shim source)

Stored as markdown because the native impact map owns only `.py`, `.md` and `.json`;
`materialize_shim.py` extracts the fenced block into `work/shim/Cargo.toml`.

```toml
[package]
name = "bhshim"
version = "0.42.5"
edition = "2021"
publish = false
description = "bh-1avl8r spike: minimal bootstrapper for an exact-version Python payload on uv"

[workspace]

[dependencies]
sha2 = "0.10"
flate2 = { version = "1", default-features = false, features = ["rust_backend"] }
tar = { version = "0.4", default-features = false }

[target.'cfg(unix)'.dependencies]
libc = "0.2"

[build-dependencies]
serde_json = "1"

[profile.release]
opt-level = "z"
lto = true
codegen-units = 1
panic = "abort"
strip = true
```
