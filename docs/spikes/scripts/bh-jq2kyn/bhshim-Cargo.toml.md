# `crates/bhshim/Cargo.toml` (bh-jq2kyn spike, throwaway branch copy)

Stored as markdown because the native impact map owns only `.py`, `.md` and `.json`.
`materialize_dryrun.py` extracts the fenced block back to its real path on a throwaway
branch. Never merge it to main.

```toml
[package]
name = "bhshim"
version = "0.42.5"
edition = "2021"
license = "MIT"
repository = "https://github.com/beadhive/beadhive"
homepage = "https://github.com/beadhive/beadhive"
description = "bh-1avl8r spike: minimal bootstrapper for an exact-version Python payload on uv"

[dependencies]
sha2 = "0.10"
flate2 = { version = "1", default-features = false, features = ["rust_backend"] }
tar = { version = "0.4", default-features = false }

[target.'cfg(unix)'.dependencies]
libc = "0.2"

[build-dependencies]
serde_json = "1"

# cargo-binstall: resolve cargo-dist's archive naming (`{name}-{target}.tar.xz`, binary inside a
# top-level `{name}-{target}/` directory) instead of binstall's `-v{version}` default.
[package.metadata.binstall]
pkg-url = "{ repo }/releases/download/v{ version }/{ name }-{ target }{ archive-suffix }"
pkg-fmt = "txz"
bin-dir = "{ name }-{ target }/{ bin }{ binary-ext }"
```
