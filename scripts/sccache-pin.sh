#!/usr/bin/env bash
# Pin the sccache disk cap in the per-user sccache config file, so a server started WITHOUT
# scripts/rust-env.sh (a bare `sccache --show-stats`, an agent's own `cargo` with RUSTC_WRAPPER set)
# still gets the 30G cap instead of the built-in 10 GiB default (bh-rn5oyv).
#
# Only the size is pinned. `basedirs` is also a config key (sccache >= 0.21, top-level
# `basedirs = [...]`), but a prefix is stripped and the rest of the path stays in the cache key, so
# a basedir must be the CHECKOUT ROOT: one static value cannot serve many worktrees, and it is a
# per-user path anyway. rust-env.sh therefore exports SCCACHE_BASEDIRS per checkout, and a running
# server reads it per compile (>= 0.21), so a stray server loses only its cap, never cross-worktree
# hits. Env (SCCACHE_CACHE_SIZE) still overrides the file.
#
# Usage: scripts/sccache-pin.sh            (path: $SCCACHE_CONF, else ${XDG_CONFIG_HOME:-~/.config}/sccache/config.toml)
# Idempotent; never rewrites an existing file, it prints the snippet to add instead. The size of an
# already-running server changes only when it restarts (`sccache --stop-server`, by its owner).
set -euo pipefail

size_bytes=32212254720 # 30 GiB, the rust-env.sh SCCACHE_CACHE_SIZE default
conf="${SCCACHE_CONF:-${XDG_CONFIG_HOME:-${HOME:?HOME unset}/.config}/sccache/config.toml}"
snippet=$'[cache.disk]\nsize = '"$size_bytes"

if [ -e "$conf" ]; then
    if grep -Eq '^[[:space:]]*size[[:space:]]*=' "$conf"; then
        echo "sccache config $conf already pins a size; left unchanged"
    else
        echo "sccache config $conf exists without a size; add this under [cache.disk]:"
        printf '%s\n' "$snippet"
    fi
    exit 0
fi
mkdir -p "$(dirname "$conf")"
printf '%s\n' "$snippet" >"$conf"
echo "wrote $conf (cache cap 30 GiB)"
