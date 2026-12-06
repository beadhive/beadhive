# `dist-workspace.toml` (bh-jq2kyn spike, throwaway branch copy)

Stored as markdown because the native impact map owns only `.py`, `.md` and `.json`.
`materialize_dryrun.py` extracts the fenced block back to its real path on a throwaway
branch. Never merge it to main.

```toml
[workspace]
members = ["cargo:."]

# Config for cargo-dist (bh-jq2kyn spike)
[dist]
cargo-dist-version = "0.34.0"
ci = "github"
installers = ["shell", "homebrew"]
tap = "beadhive/homebrew-tap"
targets = ["aarch64-apple-darwin", "aarch64-unknown-linux-gnu", "x86_64-apple-darwin", "x86_64-unknown-linux-gnu"]
github-attestations = true
allow-dirty = ["ci"]
```
