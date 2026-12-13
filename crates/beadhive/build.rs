//! Build-time facts the shim embeds (ADR Decision 9 rule 5).
//!
//! The static fallback share is the share of operations that are NOT native-owned, over
//! all operations: `1 - owned / total`. `total` is the operation count of the wire
//! release this tree ships (`docs/schemas/wire/index.json` `latest`); `owned` is the
//! length of the `native` list in `tests/oracle/native-owned.json` (its switch audit log
//! is `tests/oracle/native-audit.ndjson`). In M1 nothing is
//! native, so the share is 100%. The build reports it as a cargo warning and embeds it
//! for the crate to expose.
//!
//! A check that cannot run fails (rule 4): an unreadable index, catalog, schema or
//! ownership table or switch audit log, an empty catalog, an owned operation the catalog
//! does not know, an always-delegate operation in the table (Decision 5), or a table the
//! audit log does not replay to (Decision 9 rule 8; `buildscript/audit.rs`) fails the
//! build.
//!
//! **The catalog is compiled in** (ADR Decision 3; bh-sywt02). The build refuses a
//! `latest` the index marks deprecated (`buildscript/wire.rs`), validates the latest
//! release's `operation-catalog-v1.json` against that release's
//! `operation-catalog-v1.schema.json` (`buildscript/schema.rs`), and generates the
//! command tree and the native-ownership table (`buildscript/codegen.rs`) into
//! `$OUT_DIR/catalog.rs`, which `src/catalog.rs` includes. The shim never opens a catalog
//! file at runtime. `tests/catalog_build.rs` drives the same three modules, so each
//! refusal has a test.
//!
//! It also embeds the facts the payload version check compares against (ADR Decision 6):
//! the payload package version (`CARGO_PKG_VERSION`, kept equal to `pyproject.toml`'s
//! `[project] version` by `scripts/sync-shim-version.py`), the wire
//! release (`latest`) and the wire releases the index marks deprecated.
//!
//! The wire index, the latest release's operation catalog and its schema, and the
//! ownership table and its audit log are read from the crate's own `vendor/` directory
//! (so `cargo package` / `cargo publish` build from the tarball alone, bh-ajspqt),
//! falling back to the repo copies when `vendor/` lacks one.
//! `scripts/sync-crate-vendor.py --check` (in the gate) proves the vendored copies equal
//! the repo sources; `--sync` refreshes them.
//!
//! The AGF steering text `hive.context` prints (`src/beadhive/assets/AGF-hint.md`,
//! bh-26q57x) is compiled in the same way: read from `vendor/assets/AGF-hint.md` (repo
//! fallback), stripped of its `<!--` marker lines and surrounding white space as
//! `hive.agf_context` does, and written to `$OUT_DIR/agf_hint.txt` for the crate to
//! `include_str!`. A missing or empty asset fails the build, as does one with a character
//! Python's `splitlines()`/`strip()` and Rust's `lines()`/`trim()` read differently
//! (`buildscript/hint.rs`).
//!
//! And the uv pin (`uv-pin.json`, bh-7yc7wi): the uv version and, per target, the archive
//! name and sha256 the shim downloads on first run. A malformed pin fails the build, as
//! does a sha256 that is not 64 lower-case hex digits.

use std::error::Error;
use std::fmt::Write as _;
use std::path::{Path, PathBuf};
use std::{env, fs};

use serde_json::Value;

#[path = "buildscript/audit.rs"]
mod audit;
#[path = "buildscript/codegen.rs"]
mod codegen;
#[path = "buildscript/hint.rs"]
mod hint;
#[path = "buildscript/schema.rs"]
mod schema;
#[path = "buildscript/wire.rs"]
mod wire;

type Res<T> = Result<T, Box<dyn Error>>;

fn read_json(path: &PathBuf) -> Res<Value> {
    println!("cargo:rerun-if-changed={}", path.display());
    let text =
        fs::read_to_string(path).map_err(|e| format!("cannot read {}: {e}", path.display()))?;
    Ok(serde_json::from_str(&text).map_err(|e| format!("cannot parse {}: {e}", path.display()))?)
}

/// The in-crate copy `vendor/<rel>` when it exists, else the repo source
/// `<root>/<fallback>`.
fn input(manifest: &Path, root: &Path, rel: &str, fallback: &str) -> PathBuf {
    let vendored = manifest.join("vendor").join(rel);
    if vendored.is_file() {
        vendored
    } else {
        root.join(fallback)
    }
}

/// Renders the uv pin as Rust constants: `UV_VERSION`, `UV_BASE_URL`, `UV_PINS` and
/// `TARGET`.
fn uv_pin(path: &PathBuf) -> Res<String> {
    let pin = read_json(path)?;
    let text = |value: &Value, key: &str| -> Res<String> {
        Ok(value
            .get(key)
            .and_then(Value::as_str)
            .filter(|s| !s.is_empty())
            .ok_or_else(|| format!("{}: missing string `{key}`", path.display()))?
            .to_string())
    };
    let version = text(&pin, "version")?;
    let base_url = text(&pin, "base_url")?;
    let targets = pin
        .get("targets")
        .and_then(Value::as_object)
        .filter(|t| !t.is_empty())
        .ok_or_else(|| format!("{}: no `targets`", path.display()))?;
    let mut rows = String::new();
    for (target, entry) in targets {
        let archive = text(entry, "archive")?;
        let sha256 = text(entry, "sha256")?;
        if sha256.len() != 64
            || !sha256
                .bytes()
                .all(|b| matches!(b, b'0'..=b'9' | b'a'..=b'f'))
        {
            return Err(format!(
                "{}: {target}: sha256 is not 64 lower-case hex digits",
                path.display()
            )
            .into());
        }
        if archive.contains('/') || archive.contains('\\') {
            return Err(format!("{}: {target}: archive is not a file name", path.display()).into());
        }
        writeln!(rows, "    ({target:?}, {archive:?}, {sha256:?}),")?;
    }
    Ok(format!(
        "/// The uv version the shim downloads (and accepts on `PATH`): `uv-pin.json`.\n\
         pub const UV_VERSION: &str = {version:?};\n\
         /// Where uv archives are downloaded from, before `<version>/<archive>`.\n\
         pub const UV_BASE_URL: &str = {base_url:?};\n\
         /// `(target, archive file name, sha256)` for every target with a pinned uv.\n\
         pub const UV_PINS: &[(&str, &str, &str)] = &[\n{rows}];\n\
         /// The target this shim was built for.\n\
         pub const TARGET: &str = {:?};\n",
        env::var("TARGET")?
    ))
}

/// The AGF hint text `hive.context` prints: the asset without its `<!--` marker lines,
/// stripped (`hive.agf_context`). An unreadable or empty asset fails the build.
fn agf_hint(manifest: &Path, root: &Path) -> Res<String> {
    let path = input(
        manifest,
        root,
        "assets/AGF-hint.md",
        "src/beadhive/assets/AGF-hint.md",
    );
    println!("cargo:rerun-if-changed={}", path.display());
    let asset =
        fs::read_to_string(&path).map_err(|e| format!("cannot read {}: {e}", path.display()))?;
    Ok(hint::body(&asset).map_err(|e| format!("{}: {e}", path.display()))?)
}

fn main() -> Res<()> {
    println!("cargo:rerun-if-changed=build.rs");
    let manifest = PathBuf::from(env::var("CARGO_MANIFEST_DIR")?);
    let uv = uv_pin(&manifest.join("uv-pin.json"))?;
    let root = manifest.join("..").join("..");

    let index = read_json(&input(
        &manifest,
        &root,
        "wire/index.json",
        "docs/schemas/wire/index.json",
    ))?;
    let latest = wire::latest_release(&index)?;
    let deprecated = wire::deprecated_releases(&index)?;

    // The crate builds from its own manifest. `scripts/sync-shim-version.py --check` (run in
    // the gate) proves this equals the wheel's `[project] version` in `pyproject.toml`,
    // so the payload the shim installs and accepts is always the wheel it shipped in (ADR
    // Decision 6).
    let package = env::var("CARGO_PKG_VERSION")?;

    let catalog_path = input(
        &manifest,
        &root,
        &format!("wire/v{latest}/operation-catalog-v1.json"),
        &format!("docs/schemas/wire/v{latest}/operation-catalog-v1.json"),
    );
    let catalog = read_json(&catalog_path)?;
    let schema = read_json(&input(
        &manifest,
        &root,
        &format!("wire/v{latest}/operation-catalog-v1.schema.json"),
        &format!("docs/schemas/wire/v{latest}/operation-catalog-v1.schema.json"),
    ))?;
    schema::validate(&schema, &catalog).map_err(|violations| {
        format!(
            "{} does not satisfy its schema, refusing to build:\n{violations}",
            catalog_path.display()
        )
    })?;

    let table = read_json(&input(
        &manifest,
        &root,
        "native-owned.json",
        "tests/oracle/native-owned.json",
    ))?;
    let native: Vec<String> = table
        .get("native")
        .and_then(Value::as_array)
        .ok_or("native-owned.json has no `native` array")?
        .iter()
        .map(|v| {
            v.as_str()
                .map(str::to_string)
                .ok_or("`native` holds a non-string entry")
        })
        .collect::<Result<_, _>>()?;

    // The switch audit log (Decision 9 rule 8). A missing or unreadable one fails the build.
    let audit_path = input(
        &manifest,
        &root,
        "native-audit.ndjson",
        "tests/oracle/native-audit.ndjson",
    );
    println!("cargo:rerun-if-changed={}", audit_path.display());
    let audit = fs::read_to_string(&audit_path)
        .map_err(|e| format!("cannot read {}: {e}", audit_path.display()))?;

    let hint_body = agf_hint(&manifest, &root)?;

    let generated = codegen::generate(&catalog, &native, &audit)?;
    let out_dir = PathBuf::from(env::var("OUT_DIR")?);
    fs::write(out_dir.join("catalog.rs"), &generated.source)?;
    fs::write(out_dir.join("agf_hint.txt"), hint_body)?;

    let total = generated.operations;
    let owned = native.len();
    let fallback = total
        .checked_sub(owned)
        .ok_or("more native-owned operations than the catalog has")?;
    // Integer arithmetic: tenths of a percent, rounded half up (as the reader's `.1%`
    // does), with no float casts.
    let tenths = (fallback * 1000 + total / 2) / total;
    println!(
        "cargo:warning=static fallback share (wire {latest}): {fallback}/{total} operations fall back to Python ({}.{}%), {owned} native-owned",
        tenths / 10,
        tenths % 10
    );

    fs::write(
        out_dir.join("static_share.rs"),
        format!(
            "/// The wire release whose catalog the static share was computed from.\n\
             pub const WIRE_RELEASE: &str = {latest:?};\n\
             /// Operations in that release's catalog.\n\
             pub const OPERATIONS_TOTAL: usize = {total};\n\
             /// Operations the ownership table lists as native-owned.\n\
             pub const OPERATIONS_NATIVE: usize = {owned};\n\
             /// The payload package version this shim installs and accepts.\n\
             pub const PACKAGE_VERSION: &str = {package:?};\n\
             /// Wire releases the embedded index marks deprecated (refusal 3).\n\
             pub const DEPRECATED_WIRE_RELEASES: &[&str] = &{deprecated:?};\n{uv}"
        ),
    )?;
    Ok(())
}
