# Root ownership is split by change category.  Category tags are consumed by the same Pants
# graph query as attest tags; they are not a parallel path classifier (bh-bsb38.3).
files(
    name="root-build-system",
    sources=[
        ".mise.toml",
        "Brewfile",
        "BUILD",
        "docker-bake.hcl",
        "flake.lock",
        "flake.nix",
        "justfile",
        "lefthook.yml",
        "pants.toml",
        "pyproject.toml",
        "server.json",
        "uv.lock",
    ],
    tags=["category:build-system"],
)

files(
    name="root-config",
    sources=[
        ".env.example",
        ".git-blame-ignore-revs",
        ".gitignore",
        ".markdownlint-cli2.jsonc",
        "docker-compose.yml",
        "osv-scanner.toml",
    ],
    tags=["category:config", "attest:demos"],
)

# Keep INSTALL separate: test_docs_role_vocabulary.py reads it at runtime.  Giving that test
# this exact dependency prevents unrelated root prose (especially README.md) from acquiring a
# reverse dependency on the stateful lane.
files(
    name="root-guide-doc",
    sources=["INSTALL.md"],
    tags=["category:docs", "attest:docs"],
)

files(
    name="root-prose",
    sources=[
        "CHANGELOG.md",
        "CLAUDE.md",
        "CONTRIBUTING.md",
        "LICENSE",
        "README.md",
        "SECURITY.md",
    ],
    tags=["category:docs", "attest:docs"],
)

# The Cargo workspace (ADR Decision 10, bh-k0z8wb recommendation 2). Pants has no Rust backend and
# never orchestrates it: the native `rust` attest key (`just attest-rust`, HQ selectors) is the
# only gate. This target exists so every Rust file has a Pants owner (check_pants_ownership.py has
# no allow-list), and it is INERT: no dependency edges and no `attest:` tag, so no Python target or
# test selection changes. `code` is the closest of the impact backend's fixed change categories
# (beadhive_pants.impact.CHANGE_CATEGORIES); an unknown one would fail a Pants-routed change closed.
files(
    name="rust-workspace",
    sources=[
        "crates/**/*",
        "Cargo.toml",
        "Cargo.lock",
        "rust-toolchain.toml",
        "rustfmt*.toml",
        "deny.toml",
        ".cargo/**/*",
    ],
    tags=["category:code"],
)
