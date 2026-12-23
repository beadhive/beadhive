# Lazy wiring for the Rust recipes. SOURCE this from a shebang recipe (`. scripts/rust-env.sh`);
# it is not executable and sets nothing for Python-only work, because `just` evaluates every
# top-level assignment on every call and that cost ~34 ms (rust-front-end-python-payload-adr A4).
#
# - CARGO_BUILD_JOBS follows the broker grant (BH_GRANT_CPUS, as the other key recipes) FIRST, then
#   an inherited CARGO_BUILD_JOBS, else the `rust` key's cpu_max of 4, so cargo cannot
#   oversubscribe the grant even when the caller's shell exports its own value.
# - cargo comes from PATH, else rustup's proxy directory (${CARGO_HOME:-$HOME/.cargo}/bin), which
#   a non-login agent shell, and so a bh verify checkout, often lacks. cargo-deny comes from
#   `mise which cargo-deny` (.mise.toml pins it) ahead of PATH: its directory is prepended, but
#   `just rust-deny` calls the resolved cargo-deny directly, because `cargo deny` looks in
#   $CARGO_HOME/bin before PATH and could pick up an older copy there.
# - RUSTC_WRAPPER comes from PATH, then `mise which sccache` (.mise.toml pins it). With neither it
#   is left UNSET: cargo treats that as "no wrapper", a true no-op.
# - CARGO_INCREMENTAL=0 is set ONLY when a wrapper resolved (incremental output is not
#   content-addressable, so the cache would just miss). Otherwise it is left UNSET, never empty:
#   an empty value is not unset and disables incremental builds (bh-app-6h0e).
# - SCCACHE_CACHE_SIZE is always bounded so the cache cannot relocate the disk-exhaustion bug.
# - SCCACHE_BASEDIRS (the checkout) lets sccache >= 0.21 hit across worktrees at different paths;
#   SCCACHE_BASEDIRS_VERBATIM_ENV_DEPS keeps CARGO_MANIFEST_DIR/PATH keyed per checkout. A running
#   shared server reads BASEDIRS per compile from 0.21, so no restart is needed for those; the
#   server binary itself is only replaced when it is restarted (`sccache --stop-server`, by the
#   operator). The cache dir is unchanged: the existing ~/.cache/sccache is reused, and entries
#   written by 0.17.0 stay valid but Rust keys now hash differently, so they miss once and refill.
# - CARGO_TARGET_DIR moves OFF a memory-backed (tmpfs/ramfs) checkout root, so target/ never spends
#   RAM (bh-k0z8wb recommendation 6). It goes to a per-checkout directory (the flattened path plus
#   a short hash of it, so /a_b and /a/b differ) under
#   ${BH_CARGO_TARGET_BASE:-${XDG_CACHE_HOME:-$HOME/.cache}/beadhive/cargo-target}. Nothing reclaims
#   those directories yet; that sweep belongs to bh-c5b0t. An inherited CARGO_TARGET_DIR wins.

export CARGO_BUILD_JOBS="${BH_GRANT_CPUS:-${CARGO_BUILD_JOBS:-4}}"

if ! command -v cargo >/dev/null 2>&1; then
    _rust_bin="${CARGO_HOME:-${HOME:-}/.cargo}/bin"
    if [ -x "$_rust_bin/cargo" ]; then
        export PATH="$_rust_bin:$PATH"
    fi
    unset _rust_bin
fi
# The mise pin comes FIRST: a cargo-deny already on PATH (an older `cargo install` in
# ~/.cargo/bin, say) would otherwise win silently, and its version can change the verdict.
_rust_deny="$(mise which cargo-deny 2>/dev/null || true)"
if [ -n "$_rust_deny" ]; then
    export PATH="${_rust_deny%/*}:$PATH"
fi
unset _rust_deny

if [ -n "${RUSTC_WRAPPER:-}" ]; then
    _rust_wrapper="$RUSTC_WRAPPER"
else
    _rust_wrapper="$(command -v sccache 2>/dev/null || mise which sccache 2>/dev/null || true)"
fi

if [ -n "$_rust_wrapper" ]; then
    export RUSTC_WRAPPER="$_rust_wrapper" CARGO_INCREMENTAL=0
    export SCCACHE_CACHE_SIZE="${SCCACHE_CACHE_SIZE:-30G}"
    if [ -z "${SCCACHE_BASEDIRS:-}" ]; then
        _rust_here="$(pwd -P)"
        export SCCACHE_BASEDIRS="$_rust_here"
        unset _rust_here
    fi
    # With basedirs a library that bakes env!("CARGO_MANIFEST_DIR") could hit from another checkout
    # and carry that checkout's path, so key those two per checkout (sccache >= 0.21; bh-v0ztsf).
    export SCCACHE_BASEDIRS_VERBATIM_ENV_DEPS="${SCCACHE_BASEDIRS_VERBATIM_ENV_DEPS:-CARGO_MANIFEST_DIR,CARGO_MANIFEST_PATH}"
else
    # An inherited EMPTY value must not survive as "set but empty".
    [ -n "${RUSTC_WRAPPER:-}" ] || unset RUSTC_WRAPPER
    [ -n "${CARGO_INCREMENTAL:-}" ] || unset CARGO_INCREMENTAL
fi
unset _rust_wrapper

# A short, pure-bash djb2 hash (32-bit, hex) of $1: no external tool, so it works on any host.
_rust_path_hash() {
    local s="$1" h=5381 i c
    for ((i = 0; i < ${#s}; i++)); do
        printf -v c '%d' "'${s:i:1}"
        h=$(((h * 33 + c) & 0xffffffff))
    done
    printf '%08x' "$h"
}

# `stat -f -c %T` is GNU (Linux) statfs; elsewhere it fails or prints something else, and the
# path counts as disk, as beadhive.config_paths.statfs_type does off Linux. Like that function, a
# path not created yet is judged by its nearest existing ancestor.
_rust_memory_backed() {
    local probe="$1"
    while [ ! -e "$probe" ] && [ -n "$probe" ] && [ "$probe" != / ]; do
        probe="${probe%/*}"
    done
    case "$(stat -f -c %T "${probe:-/}" 2>/dev/null || true)" in
        tmpfs | ramfs) return 0 ;;
        *) return 1 ;;
    esac
}
if [ -z "${CARGO_TARGET_DIR:-}" ]; then
    _rust_root="$(pwd -P)"
    if _rust_memory_backed "$_rust_root"; then
        _rust_base="${BH_CARGO_TARGET_BASE:-${XDG_CACHE_HOME:-${HOME:-}/.cache}/beadhive/cargo-target}"
        _rust_leaf="${_rust_root//\//_}-$(_rust_path_hash "$_rust_root")"
        export CARGO_TARGET_DIR="$_rust_base/$_rust_leaf"
        echo "rust-env: $_rust_root is memory-backed; CARGO_TARGET_DIR=$CARGO_TARGET_DIR" >&2
        if _rust_memory_backed "$_rust_base"; then
            echo "rust-env: warning: $_rust_base is memory-backed too; set BH_CARGO_TARGET_BASE" >&2
        fi
        unset _rust_base _rust_leaf
    fi
    unset _rust_root
fi
unset -f _rust_memory_backed _rust_path_hash
