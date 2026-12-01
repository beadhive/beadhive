# `shim/build.rs` (bh-1avl8r spike shim source)

Stored as markdown because the native impact map owns only `.py`, `.md` and `.json`;
`materialize_shim.py` extracts the fenced block into `work/shim/build.rs`.

```rust
// Embeds the wire release version from docs/schemas/wire/index.json and refuses to build a shim
// from a tree whose `latest` is deprecated (ADR Decision 6). Optionally embeds an offline bundle.
use std::{env, fs, path::PathBuf};

fn main() {
    let root = PathBuf::from(env::var("CARGO_MANIFEST_DIR").unwrap());
    let index = env::var("BHSHIM_WIRE_INDEX")
        .map(PathBuf::from)
        .unwrap_or_else(|_| root.join("../../../../schemas/wire/index.json"));
    println!("cargo:rerun-if-changed={}", index.display());
    println!("cargo:rerun-if-env-changed=BHSHIM_WIRE_INDEX");
    println!("cargo:rerun-if-env-changed=BHSHIM_PKG_VERSION");
    println!("cargo:rerun-if-env-changed=BHSHIM_BUNDLE");
    let v: serde_json::Value = serde_json::from_str(&fs::read_to_string(&index).unwrap()).unwrap();
    let latest = v["latest"].as_str().unwrap().to_string();
    let mut deprecated = vec![];
    for r in v["releases"].as_array().unwrap() {
        if r["deprecated"].as_bool().unwrap_or(false) {
            deprecated.push(r["version"].as_str().unwrap().to_string());
        }
    }
    if deprecated.contains(&latest) {
        panic!("wire index `latest` {latest} is deprecated: refusing to build a shim");
    }
    let pkg = env::var("BHSHIM_PKG_VERSION").unwrap_or_else(|_| env::var("CARGO_PKG_VERSION").unwrap());
    let bundle = match env::var("BHSHIM_BUNDLE") {
        Ok(p) => {
            println!("cargo:rerun-if-changed={p}");
            format!("Some(include_bytes!({p:?}))")
        }
        Err(_) => "None".to_string(),
    };
    let dep = deprecated.iter().map(|d| format!("{d:?}")).collect::<Vec<_>>().join(",");
    let out = PathBuf::from(env::var("OUT_DIR").unwrap()).join("embedded.rs");
    fs::write(
        out,
        format!(
            "pub const PKG_VERSION: &str = {pkg:?};\npub const WIRE_VERSION: &str = {latest:?};\n\
             pub const DEPRECATED_WIRE: &[&str] = &[{dep}];\n\
             pub static BUNDLE: Option<&[u8]> = {bundle};\n"
        ),
    )
    .unwrap();
}
```
