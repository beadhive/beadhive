#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")/.."

version=${1:?expected version is required}
if [ -n "${UV_EXEC:-}" ]; then
    "${UV_EXEC}" version --no-sync "${version}"
else
    uv version --no-sync "${version}"
fi

# Commitizen includes these tracked registry/client versions in the same bump commit.
uv run --no-sync python scripts/sync-mcp-version.py

# One version for the wheel and the crate (bh-vhh6cu): commitizen's version_files already moved
# Cargo.toml's [workspace.package] version; refresh Cargo.lock to it offline and re-verify, so
# the tag covers a lock that matches. A tree without a Cargo workspace has nothing to refresh.
if [ -f Cargo.toml ]; then
    PATH="${CARGO_HOME:-$HOME/.cargo}/bin:$PATH"
    uv run --no-sync python scripts/sync-shim-version.py --tag "v${version}"
fi
