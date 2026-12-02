//! Build-time facts the shim embeds (ADR Decision 9 rule 5).
//!
//! The static fallback share is the share of operations that are NOT native-owned, over
//! all operations: `1 - owned / total`. `total` is the operation count of the wire
//! release this tree ships (`docs/schemas/wire/index.json` `latest`); `owned` is the
//! length of the `native` list in `tests/oracle/native-owned.json`. In M1 nothing is
//! native, so the share is 100%. The build reports it as a cargo warning and embeds it
//! for the crate to expose.
//!
//! A check that cannot run fails (rule 4): an unreadable index, catalog or ownership
//! table, an empty catalog, or an owned operation the catalog does not know fails the
//! build.

use std::error::Error;
use std::path::PathBuf;
use std::{env, fs};

use serde_json::Value;

type Res<T> = Result<T, Box<dyn Error>>;

fn read_json(path: &PathBuf) -> Res<Value> {
    println!("cargo:rerun-if-changed={}", path.display());
    let text =
        fs::read_to_string(path).map_err(|e| format!("cannot read {}: {e}", path.display()))?;
    Ok(serde_json::from_str(&text).map_err(|e| format!("cannot parse {}: {e}", path.display()))?)
}

fn main() -> Res<()> {
    println!("cargo:rerun-if-changed=build.rs");
    let manifest = PathBuf::from(env::var("CARGO_MANIFEST_DIR")?);
    let root = manifest.join("..").join("..");

    let index = read_json(
        &root
            .join("docs")
            .join("schemas")
            .join("wire")
            .join("index.json"),
    )?;
    let latest = index
        .get("latest")
        .and_then(Value::as_str)
        .ok_or("wire index has no string `latest`")?
        .to_string();
    let release = index
        .get("releases")
        .and_then(Value::as_array)
        .into_iter()
        .flatten()
        .find(|r| r.get("version").and_then(Value::as_str) == Some(latest.as_str()))
        .ok_or_else(|| format!("wire index has no `releases` entry for `latest` {latest}; the deprecation check cannot run"))?;
    let deprecated = release.get("deprecated").and_then(Value::as_bool) == Some(true);
    if deprecated {
        return Err(
            format!("wire index `latest` {latest} is deprecated: refusing to build").into(),
        );
    }

    let catalog = read_json(
        &root
            .join("docs")
            .join("schemas")
            .join("wire")
            .join(format!("v{latest}"))
            .join("operation-catalog-v1.json"),
    )?;
    let names: Vec<&str> = catalog
        .get("operations")
        .and_then(Value::as_array)
        .ok_or("operation catalog has no `operations` array")?
        .iter()
        .filter_map(|op| op.get("name").and_then(Value::as_str))
        .collect();
    if names.is_empty() {
        return Err("operation catalog lists no operations".into());
    }

    let table = read_json(&root.join("tests").join("oracle").join("native-owned.json"))?;
    let native: Vec<&str> = table
        .get("native")
        .and_then(Value::as_array)
        .ok_or("native-owned.json has no `native` array")?
        .iter()
        .map(|v| v.as_str().ok_or("`native` holds a non-string entry"))
        .collect::<Result<_, _>>()?;
    if let Some(unknown) = native.iter().find(|n| !names.contains(n)) {
        return Err(format!(
            "native-owned.json lists `{unknown}`, which wire release {latest} does not define"
        )
        .into());
    }

    let mut seen = std::collections::BTreeSet::new();
    if let Some(dup) = native.iter().find(|n| !seen.insert(**n)) {
        return Err(format!("native-owned.json lists `{dup}` more than once").into());
    }

    let total = names.len();
    let owned = native.len();
    let fallback = total
        .checked_sub(owned)
        .ok_or("more native-owned operations than the catalog has")?;
    // Integer arithmetic: tenths of a percent, rounded down, with no float casts.
    let tenths = fallback * 1000 / total;
    println!(
        "cargo:warning=static fallback share (wire {latest}): {fallback}/{total} operations fall back to Python ({}.{}%), {owned} native-owned",
        tenths / 10,
        tenths % 10
    );

    let out = PathBuf::from(env::var("OUT_DIR")?).join("static_share.rs");
    fs::write(
        out,
        format!(
            "/// The wire release whose catalog the static share was computed from.\n\
             pub const WIRE_RELEASE: &str = {latest:?};\n\
             /// Operations in that release's catalog.\n\
             pub const OPERATIONS_TOTAL: usize = {total};\n\
             /// Operations the ownership table lists as native-owned.\n\
             pub const OPERATIONS_NATIVE: usize = {owned};\n"
        ),
    )?;
    Ok(())
}
