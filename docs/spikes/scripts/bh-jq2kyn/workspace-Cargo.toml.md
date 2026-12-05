# `Cargo.toml (workspace root)` (bh-jq2kyn spike, throwaway branch copy)

Stored as markdown because the native impact map owns only `.py`, `.md` and `.json`.
`materialize_dryrun.py` extracts the fenced block back to its real path on a throwaway
branch. Never merge it to main.

```toml
[workspace]
resolver = "2"
members = ["crates/bhshim"]

[profile.release]
opt-level = "z"
lto = true
codegen-units = 1
panic = "abort"
strip = true

# cargo-dist builds with the `dist` profile (bh-jq2kyn spike).
[profile.dist]
inherits = "release"
```
