#!/usr/bin/env bash
# Runs every scenario of planted_effective_config.py in a fresh scratch world, one process each
# (so the cross-process cache is what carries state). Banner/warning stderr is kept separate.
set -u
HERE="$(cd "$(dirname "$0")" && pwd)"
PY="${PY:-python}"
W="$(mktemp -d)"
run() { echo "--- $1"; "$PY" "$HERE/planted_effective_config.py" "$@" "$W" 2>"$W/stderr.$1" ; echo "stderr lines: $(wc -l <"$W/stderr.$1")"; sed 's/^/  stderr> /' "$W/stderr.$1"; }
run seed; run reuse; run checkout; run host-edit; run reuse; run floor; run reuse; run expiry; run signed
rm -rf "$W"
