# Lazy sccache wiring for the Rust recipes. SOURCE this from a shebang recipe (`. scripts/rust-env.sh`);
# it is not executable and sets nothing for Python-only work, because `just` evaluates every
# top-level assignment on every call and that cost ~34 ms (rust-front-end-python-payload-adr A4).
#
# - RUSTC_WRAPPER comes from PATH, then `mise which sccache` (.mise.toml pins it). With neither it
#   is left UNSET: cargo treats that as "no wrapper", a true no-op.
# - CARGO_INCREMENTAL=0 is set ONLY when a wrapper resolved (incremental output is not
#   content-addressable, so the cache would just miss). Otherwise it is left UNSET, never empty:
#   an empty value is not unset and disables incremental builds (bh-app-6h0e).
# - SCCACHE_CACHE_SIZE is always bounded so the cache cannot relocate the disk-exhaustion bug.
# - CARGO_BUILD_JOBS follows the broker grant (BH_GRANT_CPUS, as the other key recipes), else the
#   `rust` key's cpu_max of 4, so cargo cannot oversubscribe the grant.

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
else
    # An inherited EMPTY value must not survive as "set but empty".
    [ -n "${RUSTC_WRAPPER:-}" ] || unset RUSTC_WRAPPER
    [ -n "${CARGO_INCREMENTAL:-}" ] || unset CARGO_INCREMENTAL
fi
unset _rust_wrapper
export CARGO_BUILD_JOBS="${CARGO_BUILD_JOBS:-${BH_GRANT_CPUS:-4}}"
