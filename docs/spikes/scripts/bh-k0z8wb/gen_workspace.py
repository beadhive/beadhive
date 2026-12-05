#!/usr/bin/env python3
"""Generate the throwaway Cargo workspace the bh-k0z8wb spike measures.

The workspace is written to a scratch directory chosen by the caller (never committed). It
carries the conventions of ADR Decision 10: pinned toolchain, date-pinned nightly rustfmt,
workspace lints, cargo-deny, and the justfile sccache wiring from beadhive-app.

Usage: gen_workspace.py DEST [--heavy] [--lazy]
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

RUST_PIN = "1.97.1"
NIGHTLY_DATE = "2026-08-01"

ROOT_CARGO = """\
[workspace]
resolver = "2"
members = ["crates/bh-wire", "crates/bh-catalog", "crates/bh-shim"]

[workspace.package]
version = "0.0.0"
edition = "2021"
publish = false

[workspace.dependencies]
bh-wire = { path = "crates/bh-wire" }
bh-catalog = { path = "crates/bh-catalog" }
clap = { version = "4", features = ["derive"] }
semver = "1"
serde = { version = "1", features = ["derive"] }
serde_json = "1"
sha2 = "0.10"
thiserror = "2"
toml = "0.8"
%(heavy_deps)s
[workspace.lints.rust]
unsafe_code = "forbid"
missing_debug_implementations = "warn"
rust_2018_idioms = { level = "warn", priority = -1 }
unreachable_pub = "warn"

[workspace.lints.clippy]
pedantic = { level = "warn", priority = -1 }
unwrap_used = "deny"
expect_used = "deny"
panic = "deny"
indexing_slicing = "deny"
todo = "deny"
unimplemented = "deny"
missing_errors_doc = "warn"
missing_panics_doc = "warn"
"""

TOOLCHAIN = f"""\
[toolchain]
channel = "{RUST_PIN}"
components = ["rustfmt", "clippy"]
profile = "minimal"
"""

RUSTFMT = """\
unstable_features = true
edition = "2021"
max_width = 100
group_imports = "StdExternalCrate"
imports_granularity = "Module"
wrap_comments = true
comment_width = 90
"""

RUSTFMT_NIGHTLY = f"""\
[toolchain]
date = "{NIGHTLY_DATE}"
"""

DENY = """\
[graph]
all-features = false

[advisories]
version = 2
yanked = "deny"
unmaintained = "workspace"
ignore = []

[licenses]
version = 2
confidence-threshold = 0.9
private = { ignore = true }
allow = [
  "MIT", "Apache-2.0", "Apache-2.0 WITH LLVM-exception", "0BSD", "BSD-2-Clause",
  "BSD-3-Clause", "ISC", "Unicode-3.0", "Zlib", "MPL-2.0", "CC0-1.0", "CDLA-Permissive-2.0",
]

[bans]
multiple-versions = "warn"
wildcards = "deny"
allow-wildcard-paths = true
deny = []

[sources]
unknown-registry = "deny"
unknown-git = "deny"
allow-registry = ["https://github.com/rust-lang/crates.io-index"]
"""

MISE = """\
[tools]
sccache = "0.17.0"
"aqua:EmbarkStudios/cargo-deny" = "0.22.2"
"""

# The justfile wiring, copied from beadhive-app Justfile lines 16-100 and trimmed to the
# recipes the gate would run. Backticks are the eager-evaluation cost measured in the spike.
JUSTFILE = """\
export RUSTC_WRAPPER := `command -v sccache 2>/dev/null || mise which sccache 2>/dev/null || true`
export CARGO_INCREMENTAL := if RUSTC_WRAPPER == "" { "" } else { "0" }
export SCCACHE_CACHE_SIZE := env("SCCACHE_CACHE_SIZE", "30G")
export SCCACHE_BASEDIRS := if RUSTC_WRAPPER == "" { "" } else { justfile_directory() }
export CARGO_BUILD_JOBS := env("CARGO_BUILD_JOBS", "4")

default:
    @just --list

cache-stats:
    @if [ -n "${RUSTC_WRAPPER:-}" ]; then "$RUSTC_WRAPPER" --show-stats; else echo "sccache off"; fi

_rustfmt-date:
    @sed -n 's/^date *= *"\\(.*\\)"/\\1/p' rustfmt-nightly.toml

rust-fmt-check:
    cargo "+nightly-$(just _rustfmt-date)" fmt --all -- --check

rust-lint:
    cargo clippy --workspace --all-targets -- -D warnings

rust-build:
    cargo build --workspace --all-targets

rust-test:
    cargo test --workspace

rust-deny:
    cargo deny check

rust-check: rust-fmt-check rust-lint rust-test rust-deny
"""

# The recommended shape: no backticks at the root, so a Python-only `just` call evaluates
# nothing Rust. The wiring is sourced inside the Rust recipes only.
LAZY_JUSTFILE = """\
default:
    @just --list

rust-cache-stats:
    #!/usr/bin/env bash
    set -euo pipefail
    . scripts/rust-env.sh
    if [ -n "${RUSTC_WRAPPER:-}" ]; then "$RUSTC_WRAPPER" --show-stats; else echo "sccache off"; fi

rust-fmt-check:
    #!/usr/bin/env bash
    set -euo pipefail
    . scripts/rust-env.sh
    date="$(sed -n 's/^date *= *"\\(.*\\)"/\\1/p' rustfmt-nightly.toml)"
    cargo "+nightly-$date" fmt --all -- --check

rust-lint:
    #!/usr/bin/env bash
    set -euo pipefail
    . scripts/rust-env.sh
    cargo clippy --workspace --all-targets -- -D warnings

rust-test:
    #!/usr/bin/env bash
    set -euo pipefail
    . scripts/rust-env.sh
    cargo test --workspace

rust-deny:
    #!/usr/bin/env bash
    set -euo pipefail
    . scripts/rust-env.sh
    cargo deny check

attest-rust: rust-fmt-check rust-lint rust-test rust-deny
"""

RUST_ENV_SH = """\
# Sourced by the Rust recipes only. Opt-in by presence: with no sccache every variable below
# stays unset (an EMPTY CARGO_INCREMENTAL is not unset, it disables incremental builds).
wrapper="$(command -v sccache 2>/dev/null || mise which sccache 2>/dev/null || true)"
if [ -n "$wrapper" ]; then
    export RUSTC_WRAPPER="$wrapper"
    export CARGO_INCREMENTAL=0
    export SCCACHE_CACHE_SIZE="${SCCACHE_CACHE_SIZE:-30G}"
    export SCCACHE_BASEDIRS="$(pwd -P)"
fi
export CARGO_BUILD_JOBS="${CARGO_BUILD_JOBS:-4}"
"""

HEAVY_DEPS = """\
tokio = { version = "1", features = ["rt-multi-thread", "macros", "process", "signal", "fs"] }
tracing = "0.1"
tracing-subscriber = { version = "0.3", features = ["env-filter", "json"] }
reqwest = { version = "0.12", default-features = false, features = ["rustls-tls", "json"] }
"""

WIRE_TOML = """\
[package]
name = "bh-wire"
version.workspace = true
edition.workspace = true
publish.workspace = true

[dependencies]
semver.workspace = true
serde.workspace = true
serde_json.workspace = true
sha2.workspace = true
thiserror.workspace = true

[lints]
workspace = true
"""

WIRE_RS = """\
//! Wire types: the published operation catalog and its version identity.

use serde::Deserialize;
use sha2::{Digest, Sha256};
use thiserror::Error;

/// Why a catalog could not be used.
#[derive(Debug, Error)]
pub enum WireError {
    /// The catalog text is not valid JSON of the expected shape.
    #[error("catalog is not valid JSON: {0}")]
    Json(#[from] serde_json::Error),
    /// The catalog version is not semver.
    #[error("version {0:?} is not semver: {1}")]
    Version(String, semver::Error),
}

/// One catalogued operation.
#[derive(Debug, Clone, Deserialize, PartialEq, Eq)]
pub struct Operation {
    /// CLI path, for example `["work", "brief"]`.
    pub path: Vec<String>,
    /// The operation kind.
    pub kind: String,
    /// The privilege class.
    pub privilege: String,
    /// Writes HQ state.
    #[serde(default)]
    pub hq_write: bool,
    /// Needs a terminal.
    #[serde(default)]
    pub interactive: bool,
    /// Touches secret material.
    #[serde(default)]
    pub secret_material: bool,
}

/// A decoded catalog release.
#[derive(Debug, Clone, Deserialize)]
pub struct Catalog {
    /// The wire release version.
    pub version: String,
    /// Every operation.
    pub operations: Vec<Operation>,
}

/// Decode a catalog release.
///
/// # Errors
///
/// Returns [`WireError::Json`] when the text does not decode.
pub fn parse_catalog(text: &str) -> Result<Catalog, WireError> {
    Ok(serde_json::from_str(text)?)
}

impl Catalog {
    /// The release version as semver.
    ///
    /// # Errors
    ///
    /// Returns [`WireError::Version`] when the version is not semver.
    pub fn semver(&self) -> Result<semver::Version, WireError> {
        semver::Version::parse(&self.version)
            .map_err(|err| WireError::Version(self.version.clone(), err))
    }
}

/// Hex SHA-256 of a catalog text, the lockstep identity.
#[must_use]
pub fn digest(text: &str) -> String {
    let sum = Sha256::digest(text.as_bytes());
    format!("{sum:x}")
}

#[cfg(test)]
mod tests {
    #![allow(clippy::unwrap_used, clippy::expect_used, clippy::panic)]

    use super::*;

    const SAMPLE: &str = r#"{"version":"2.38.0","operations":[
        {"path":["work","brief"],"kind":"read","privilege":"normal"}]}"#;

    #[test]
    fn decodes_and_versions() {
        let catalog = parse_catalog(SAMPLE).unwrap();
        assert_eq!(catalog.operations.len(), 1);
        assert_eq!(catalog.semver().unwrap().major, 2);
    }

    #[test]
    fn rejects_garbage() {
        assert!(parse_catalog("not json").is_err());
    }

    #[test]
    fn digest_is_stable() {
        assert_eq!(digest("x").len(), 64);
        assert_eq!(digest("x"), digest("x"));
    }
}
"""

CATALOG_TOML = """\
[package]
name = "bh-catalog"
version.workspace = true
edition.workspace = true
publish.workspace = true

[dependencies]
bh-wire.workspace = true
serde.workspace = true
toml.workspace = true

[lints]
workspace = true
"""

CATALOG_RS = """\
//! Recognise-or-delegate routing over a decoded catalog.

use bh_wire::{Catalog, Operation};
use serde::Deserialize;

/// Where an invocation goes.
#[derive(Debug, PartialEq, Eq)]
pub enum Route {
    /// Run natively, with the matched operation path.
    Native(Vec<String>),
    /// Hand to the Python payload unchanged, with the reason.
    Delegate(&'static str),
}

/// Routing policy read from TOML.
#[derive(Debug, Deserialize)]
pub struct Policy {
    /// Operations that always delegate, as dotted paths.
    #[serde(default)]
    pub always_delegate: Vec<String>,
}

/// Parse a routing policy.
///
/// # Errors
///
/// Returns the TOML decode error.
pub fn parse_policy(text: &str) -> Result<Policy, toml::de::Error> {
    toml::from_str(text)
}

/// Whether an operation may run natively at all.
#[must_use]
pub fn eligible(op: &Operation) -> bool {
    !op.hq_write && !op.interactive && !op.secret_material && op.privilege != "privileged"
}

/// A router bound to one catalog and policy.
#[derive(Debug)]
pub struct Router<'a> {
    catalog: &'a Catalog,
    policy: &'a Policy,
}

impl<'a> Router<'a> {
    /// Bind a router.
    #[must_use]
    pub fn new(catalog: &'a Catalog, policy: &'a Policy) -> Self {
        Self { catalog, policy }
    }

    /// Route one argv.
    #[must_use]
    pub fn route(&self, argv: &[String]) -> Route {
        let words: Vec<&str> = argv
            .iter()
            .map(String::as_str)
            .take_while(|word| !word.starts_with('-'))
            .collect();
        let dotted = words.join(".");
        if self.policy.always_delegate.contains(&dotted) {
            return Route::Delegate("policy");
        }
        let found = self
            .catalog
            .operations
            .iter()
            .find(|op| op.path.iter().map(String::as_str).eq(words.iter().copied()));
        match found {
            Some(op) if eligible(op) => Route::Native(op.path.clone()),
            Some(_) => Route::Delegate("ineligible"),
            None => Route::Delegate("unknown"),
        }
    }
}

#[cfg(test)]
mod tests {
    #![allow(clippy::unwrap_used, clippy::expect_used, clippy::panic)]

    use bh_wire::parse_catalog;

    use super::*;

    fn argv(words: &[&str]) -> Vec<String> {
        words.iter().map(|word| (*word).to_owned()).collect()
    }

    #[test]
    fn routes_by_eligibility() {
        let catalog = parse_catalog(
            r#"{"version":"1.0.0","operations":[
              {"path":["a"],"kind":"read","privilege":"normal"},
              {"path":["b"],"kind":"write","privilege":"normal","hq_write":true}]}"#,
        )
        .unwrap();
        let policy = parse_policy("always_delegate = []").unwrap();
        let router = Router::new(&catalog, &policy);
        assert_eq!(router.route(&argv(&["a"])), Route::Native(argv(&["a"])));
        assert_eq!(router.route(&argv(&["b"])), Route::Delegate("ineligible"));
        assert_eq!(router.route(&argv(&["z"])), Route::Delegate("unknown"));
    }
}
"""

SHIM_TOML = """\
[package]
name = "bh-shim"
version.workspace = true
edition.workspace = true
publish.workspace = true

[dependencies]
bh-catalog.workspace = true
bh-wire.workspace = true
clap.workspace = true
%(heavy_shim)s
[lints]
workspace = true
"""

SHIM_RS = """\
//! The front-end shim: route one argv, report the decision.

use std::process::ExitCode;

use bh_catalog::{parse_policy, Route, Router};
use bh_wire::parse_catalog;
use clap::Parser;

const CATALOG: &str = include_str!("catalog.json");

#[derive(Debug, Parser)]
#[command(name = "bh-shim", about = "Spike shim")]
struct Cli {
    /// The argv to route.
    #[arg(trailing_var_arg = true, allow_hyphen_values = true)]
    argv: Vec<String>,
}

fn run(argv: &[String]) -> Result<Route, String> {
    let catalog = parse_catalog(CATALOG).map_err(|err| err.to_string())?;
    let policy = parse_policy("always_delegate = []").map_err(|err| err.to_string())?;
    Ok(Router::new(&catalog, &policy).route(argv))
}

fn main() -> ExitCode {
    let cli = Cli::parse();
    match run(&cli.argv) {
        Ok(Route::Native(path)) => {
            println!("native {}", path.join(" "));
            ExitCode::SUCCESS
        }
        Ok(Route::Delegate(reason)) => {
            println!("delegate {reason}");
            ExitCode::from(3)
        }
        Err(message) => {
            eprintln!("error: {message}");
            ExitCode::FAILURE
        }
    }
}
"""

SHIM_TEST = """\
#![allow(clippy::unwrap_used, clippy::expect_used, clippy::panic)]

use std::process::Command;

fn run(args: &[&str]) -> (i32, String) {
    let out = Command::new(env!("CARGO_BIN_EXE_bh-shim")).args(args).output().unwrap();
    (out.status.code().unwrap(), String::from_utf8(out.stdout).unwrap())
}

#[test]
fn known_read_is_native() {
    let (code, out) = run(&["work", "op0"]);
    assert_eq!(code, 0);
    assert!(out.starts_with("native"));
}

#[test]
fn unknown_delegates() {
    let (code, out) = run(&["nope"]);
    assert_eq!(code, 3);
    assert_eq!(out.trim(), "delegate unknown");
}

#[test]
fn hq_write_delegates() {
    let (code, out) = run(&["work", "op1"]);
    assert_eq!(code, 3);
    assert_eq!(out.trim(), "delegate ineligible");
}
"""


def write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def catalog_json() -> str:
    ops = []
    for i in range(300):
        ops.append(
            {
                "path": ["work", f"op{i}"],
                "kind": "read",
                "privilege": "normal",
                "hq_write": i % 3 == 1,
                "interactive": False,
                "secret_material": False,
            }
        )
    return json.dumps({"version": "2.38.0", "operations": ops})


def main(argv: list[str]) -> int:
    if not argv:
        print(__doc__, file=sys.stderr)
        return 2
    dest = Path(argv[0])
    heavy = "--heavy" in argv
    lazy = "--lazy" in argv
    write(
        dest / "Cargo.toml",
        ROOT_CARGO % {"heavy_deps": HEAVY_DEPS if heavy else ""},
    )
    write(dest / "rust-toolchain.toml", TOOLCHAIN)
    write(dest / "rustfmt.toml", RUSTFMT)
    write(dest / "rustfmt-nightly.toml", RUSTFMT_NIGHTLY)
    write(dest / "deny.toml", DENY)
    write(dest / ".mise.toml", MISE)
    write(dest / "justfile", LAZY_JUSTFILE if lazy else JUSTFILE)
    if lazy:
        write(dest / "scripts/rust-env.sh", RUST_ENV_SH)
    write(dest / ".gitignore", "target/\n")
    write(dest / "crates/bh-wire/Cargo.toml", WIRE_TOML)
    write(dest / "crates/bh-wire/src/lib.rs", WIRE_RS)
    write(dest / "crates/bh-catalog/Cargo.toml", CATALOG_TOML)
    write(dest / "crates/bh-catalog/src/lib.rs", CATALOG_RS)
    heavy_shim = (
        "tokio.workspace = true\ntracing.workspace = true\n"
        "tracing-subscriber.workspace = true\nreqwest.workspace = true\n"
        if heavy
        else ""
    )
    write(dest / "crates/bh-shim/Cargo.toml", SHIM_TOML % {"heavy_shim": heavy_shim})
    write(dest / "crates/bh-shim/src/main.rs", SHIM_RS)
    write(dest / "crates/bh-shim/src/catalog.json", catalog_json())
    write(dest / "crates/bh-shim/tests/cli.rs", SHIM_TEST)
    # The sources are written unformatted; the pinned nightly rustfmt normalises them so a first
    # `just rust-fmt-check` is green. Skipped quietly when that toolchain is not installed.
    fmt = subprocess.run(
        ["cargo", f"+nightly-{NIGHTLY_DATE}", "fmt", "--all"],
        cwd=dest,
        capture_output=True,
        check=False,
    )
    print(f"workspace written to {dest} (heavy={heavy}, fmt rc={fmt.returncode})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
