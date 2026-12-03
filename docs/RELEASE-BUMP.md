# Choosing the version with `just bump`

`just bump` is the local, reversible half of a release (signed release commit, changelog, tag).
`just release` stays the one-way step. The version is chosen one of three mutually exclusive ways:

| Form | Meaning |
|---|---|
| `just bump` | Commitizen computes the version from the commits. |
| `just bump --increment PATCH` | Commitizen computes it under your `cz bump` flags. The same flags go to the prediction (`scripts/next-version.sh --get-next`) and to the real `cz bump --changelog --gpg-sign`, so what is predicted is what is cut. |
| `just bump 0.28.2` | An exact version, passed to cz as its manual version. |

A version together with flags is refused. The resolved version and any operator overrides are
printed before anything changes (`cz overrides (operator): --increment PATCH`).
`just bump-preview [flags]` shows the same prediction read-only.

## Exact-version rule

The version must be an immediate successor of the current version (PEP 440, as the repo's
`version_scheme`). No escape hatch: skipping a range is out of scope.

- From a final `X.Y.Z`: the next patch, minor or major, or the first pre-release (`a0`, `b0`,
  `rc0`) of one of those.
- From a pre-release: its base final release, the next number of the same kind, or the first of a
  later kind (`a` then `b` then `rc`).
- Refused, listing the allowed successors: equal or lower versions, skipped versions, malformed or
  non-canonical versions, a `v` prefix, and a version whose local tag already exists.

## Refused cz flags

Flags that skip or change the single signed release commit, the changelog, the tag or the
release-files check: `--dry-run`, `--files-only`, `--version-files-only`, `--no-verify`,
`--changelog-to-stdout`, `--get-next`, `--tag-format`, `-h/--help` (also by unambiguous prefix),
and any bare positional (a manual version) among the flags.

## One version for the wheel and the crate

The release commit moves four version carriers together: `pyproject.toml` (the wheel), the Cargo
workspace version in `Cargo.toml` (commitizen `version_files`), `Cargo.lock` (refreshed offline
by the `pre_bump_hooks` script, `cargo update -p beadhive --offline`) and `uv.lock`. The crate
embeds `CARGO_PKG_VERSION` as the payload version it installs and accepts, so it builds from its
own manifest. `scripts/sync-shim-version.py --check` runs in `just architecture-structural-check`
(attest key `architecture-contracts`) and fails if pyproject, Cargo.toml, Cargo.lock or a `v*`
tag on HEAD disagree, or if the wire index `latest` is deprecated, has no catalog, or differs from
the wire release a built crate embeds (`--embedded-wire`).

## Cargo workspace and artifacts (bh-3f1xw5)

`bh release preview` reads `[project] version` and the Cargo `[workspace.package]` version and
reports both. A mismatch is the one thing the preview refuses (exit 1, after every line is
printed); a tree with no Cargo workspace reports "pyproject only". It also lists the files a
release of that version publishes (ADR A12): the pure wheel, one platform wheel per target
(x86_64 and aarch64 Linux manylinux, aarch64 macOS), the sdist and the standalone shim archives.
`release_artifacts.expected_artifacts(version)` is that list. `bh release recover` and the
release-metadata carry-forward both treat `Cargo.toml` and `Cargo.lock` as release files, and
the carry-forward only when the bump moved nothing but the version in them.
