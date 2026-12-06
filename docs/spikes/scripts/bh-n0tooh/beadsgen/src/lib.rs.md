# `beadsgen/src/lib.rs` (bh-n0tooh spike prototype source)

Stored as markdown because the native impact map owns only `.py`, `.md` and `.json`;
`materialize.py` extracts the fenced block.

```rust
//! bh-n0tooh spike: the Beads v1.3 client generated at compile time from the checked-in spec.
progenitor::generate_api!(spec = "openapi.v0.yaml", interface = Builder, tags = Merged);
```
