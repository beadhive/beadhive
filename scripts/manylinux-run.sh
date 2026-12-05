#!/usr/bin/env bash
# Run a command in a pinned manylinux image with this checkout and the HOST's Rust toolchain
# mounted in (bh-lnjw6p, ADR amendment A12).
#
#     scripts/manylinux-run.sh quay.io/pypa/manylinux_2_34_x86_64@sha256:<digest> \
#         dist build --artifacts=local --target=x86_64-unknown-linux-gnu
#
# WHY. A manylinux_2_34 platform wheel promises glibc 2.34, so its `bh` must be BUILT against
# glibc <= 2.34: a host build on a newer glibc picks up newer symbol versions (Rust std's pidfd
# support needs GLIBC_2.39 on a 2.39 host), and scripts/platform-wheel.py refuses the dishonest
# tag. The pypa manylinux_2_34 images are AlmaLinux 9 with glibc 2.34, and ship auditwheel.
#
# WHAT COMES FROM WHERE. The image supplies only the C toolchain, the glibc and auditwheel. The
# host supplies rustup and the toolchain rust-toolchain.toml pins (rustup's release binaries need
# glibc 2.17, so they run unchanged inside), and any extra tool placed in $CARGO_HOME/bin (the
# release workflow puts cargo-dist's static musl build there). So the container installs nothing
# and the toolchain is the one every other gate uses.
#
# MOUNTS. The checkout at its own path (paths dist prints stay valid on the host), RUSTUP_HOME
# read-only, CARGO_HOME read-write (cargo's registry cache), and CARGO_TARGET_DIR when it is set.
# The command runs as the caller's uid:gid, so nothing it writes is root-owned on the host.
set -euo pipefail

if [ "$#" -lt 2 ]; then
    echo "usage: scripts/manylinux-run.sh <image@sha256:digest> <command> [args...]" >&2
    exit 2
fi
image="$1"
shift
case "$image" in
    *@sha256:*) ;;
    *)
        echo "manylinux-run: pin the image by digest (name@sha256:...), not $image" >&2
        exit 2
        ;;
esac

src="$(pwd -P)"
rustup_home="${RUSTUP_HOME:-$HOME/.rustup}"
cargo_home="${CARGO_HOME:-$HOME/.cargo}"
for dir in "$rustup_home" "$cargo_home/bin"; do
    if [ ! -d "$dir" ]; then
        echo "manylinux-run: $dir is missing; install rustup and the pinned toolchain first" >&2
        exit 2
    fi
done

args=(
    --rm
    --user "$(id -u):$(id -g)"
    --volume "$src:$src"
    --workdir "$src"
    --volume "$rustup_home:/opt/rustup:ro"
    --volume "$cargo_home:/opt/cargo"
    --env RUSTUP_HOME=/opt/rustup
    --env CARGO_HOME=/opt/cargo
    --env HOME=/tmp
    --env "CARGO_BUILD_JOBS=${CARGO_BUILD_JOBS:-4}"
)
if [ -n "${CARGO_TARGET_DIR:-}" ]; then
    mkdir -p "$CARGO_TARGET_DIR"
    target="$(cd "$CARGO_TARGET_DIR" && pwd -P)"
    args+=(--volume "$target:$target" --env "CARGO_TARGET_DIR=$target")
fi

# The image's own PATH (its gcc toolset first) is kept; the host's cargo bin goes in front.
# shellcheck disable=SC2016 # $PATH is expanded inside the container, on purpose.
exec docker run "${args[@]}" "$image" \
    bash -c 'export PATH="/opt/cargo/bin:$PATH"; exec "$@"' manylinux-run "$@"
