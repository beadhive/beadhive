//! The `[package.metadata.binstall]` template against the real release asset names
//! (bh-8icinn).
//!
//! `cargo binstall --git https://github.com/beadhive/beadhive beadhive` reads
//! `crates/beadhive/Cargo.toml`, renders `pkg-url` and `bin-dir` for the host target and
//! downloads that archive. cargo-dist names each archive `beadhive-<target>.tar.xz` with
//! one top directory `beadhive-<target>/` holding `bh`. This test renders the templates
//! the way binstall does (repo, version, target, bin and binary-ext placeholders) for the
//! three published targets and pins the result to those names, so a rename in the
//! metadata or in cargo-dist's archive layout fails here instead of at a user's install.

#![allow(clippy::unwrap_used, clippy::expect_used, clippy::panic)]

const MANIFEST: &str = include_str!("../Cargo.toml");

/// The targets the release workflow publishes, with the unix `binary-ext` (empty).
const TARGETS: [&str; 3] = [
    "x86_64-unknown-linux-gnu",
    "aarch64-unknown-linux-gnu",
    "aarch64-apple-darwin",
];

/// The value of `key = "..."` inside the `[package.metadata.binstall]` table.
fn binstall_value(key: &str) -> String {
    let table = MANIFEST
        .split("[package.metadata.binstall]")
        .nth(1)
        .expect("the binstall table exists")
        .split("\n[")
        .next()
        .expect("table body");
    for line in table.lines() {
        if let Some(rest) = line.strip_prefix(key) {
            if let Some(rest) = rest.trim_start().strip_prefix('=') {
                return rest.trim().trim_matches('"').to_string();
            }
        }
    }
    panic!("binstall key {key} is missing");
}

/// binstall's template rendering: `{ name }` with optional inner spaces.
fn render(template: &str, target: &str) -> String {
    let vars = [
        ("repo", env!("CARGO_PKG_REPOSITORY")),
        ("version", env!("CARGO_PKG_VERSION")),
        ("target", target),
        ("bin", "bh"),
        ("binary-ext", ""),
    ];
    let mut out = template.to_string();
    for (name, value) in vars {
        out = out.replace(&format!("{{ {name} }}"), value);
        out = out.replace(&format!("{{{name}}}"), value);
    }
    assert!(!out.contains('{'), "unrendered placeholder in {out}");
    out
}

#[test]
fn pkg_url_renders_to_the_real_release_asset_for_each_target() {
    let template = binstall_value("pkg-url");
    for target in TARGETS {
        let expected = format!(
            "https://github.com/beadhive/beadhive/releases/download/v{}/beadhive-{target}.tar.xz",
            env!("CARGO_PKG_VERSION")
        );
        assert_eq!(render(&template, target), expected, "target {target}");
    }
}

#[test]
fn bin_dir_renders_to_bh_inside_the_cargo_dist_archive() {
    let template = binstall_value("bin-dir");
    for target in TARGETS {
        assert_eq!(
            render(&template, target),
            format!("beadhive-{target}/bh"),
            "target {target}"
        );
    }
}

#[test]
fn archive_format_is_txz() {
    assert_eq!(binstall_value("pkg-fmt"), "txz");
}
