#!/usr/bin/env bash
# The offline release smoke (bh-mxjoy, bh-l3b2y8, bh-3rag90.3): build the ROOT distribution and
# prove the wheel installs standalone, every Requires-Dist satisfied, the package imports and its
# CLI runs, without touching the network.  `just release-smoke-check` runs it on this checkout;
# tests/test_release_smoke_offline.py runs it on planted broken projects.
#
#   scripts/release-smoke.sh <project-dir> <out-dir> <import-module> <cli> [cli-args...]
#
# WHY NOT `uv run --isolated --with <wheel>` (bh-3rag90.3).  That resolves the wheel's
# Requires-Dist against the package index, which offline means uv's cached index pages.  A cold
# validator runner has none: its `uv sync --locked` downloads the locked wheels by URL and never
# reads an index page, so the isolated resolve failed ("pymysql was not found in the cache") with
# the fence closed, while the same command passed on any host whose cache happened to be warm.
# This smoke installs from the lock instead, which the locked sync already cached on every host:
#
#   1. build: `uv build --no-build-isolation --offline`, the synced env's backend, root only (no
#      `--all-packages`, exactly like the release job);
#   2. a throwaway venv in <out-dir> holding the lock's runtime closure of the root: no dependency
#      groups, and NO workspace member, the root included (`--no-install-workspace`);
#   3. the built wheel into it, `--no-deps`;
#   4. `uv pip check`: every Requires-Dist of the wheel must be met by what step 2 installed.  A
#      dependency on a workspace member (the v0.18.0 `beadhive-pants` leak) or on anything the
#      lock does not resolve for the root is reported as not installed;
#   5. `import <module>` and `<cli> [cli-args...]` from the throwaway venv.
#
# The fence stays closed: every step is --offline and reads only the uv cache and the checkout.
# The interpreter is UV_PYTHON when set (`uv python find` itself ignores UV_PYTHON, so it is passed
# to it as the request), else the one `uv python find` names for the project (its synced venv), so
# the throwaway venv never needs a Python download.
set -euo pipefail

if [ "$#" -lt 4 ]; then
    echo "usage: $0 <project-dir> <out-dir> <import-module> <cli> [cli-args...]" >&2
    exit 2
fi
project="$1"
out="$2"
module="$3"
shift 3

cd "$project"
case "$out" in
    "" | / | . | .. | "$HOME" | "$project" | "$(pwd)")
        echo "release-smoke: refusing to clear unsafe out-dir '$out'" >&2
        exit 2
        ;;
esac
rm -rf "$out"
mkdir -p "$out"
out="$(cd "$out" && pwd)"
python="$(uv python find --offline ${UV_PYTHON:+"$UV_PYTHON"})"

echo "release-smoke: build (offline, no build isolation, $python)" >&2
uv build --no-build-isolation --offline --python "$python" --out-dir "$out"
shopt -s nullglob
wheels=("$out"/*.whl)
shopt -u nullglob
if [ "${#wheels[@]}" -ne 1 ]; then
    echo "release-smoke: expected exactly one wheel in $out, found ${#wheels[@]}" >&2
    exit 1
fi
wheel="${wheels[0]}"

venv="$out/venv"
echo "release-smoke: runtime closure from the lock (no groups, no workspace members)" >&2
UV_PROJECT_ENVIRONMENT="$venv" uv sync --locked --offline --python "$python" \
    --no-default-groups --no-install-workspace -q

echo "release-smoke: install $(basename "$wheel") --no-deps" >&2
uv pip install --offline --no-deps --python "$venv/bin/python" -q "$wheel"

echo "release-smoke: every Requires-Dist met (uv pip check)" >&2
uv pip check --offline --python "$venv/bin/python"

# From <out-dir>, and isolated (-I): never the checkout's source tree on sys.path in its place.
cd "$out"
echo "release-smoke: import $module" >&2
"$venv/bin/python" -I -c "import $module"

echo "release-smoke: $*" >&2
cli="$1"
shift
"$venv/bin/$cli" "$@"
