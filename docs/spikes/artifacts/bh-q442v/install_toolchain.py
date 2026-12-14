#!/usr/bin/env python3
"""THROWAWAY spike artifact (bh-q442v): Install the sha256-pinned attest-key toolchain on a runner.

Not product code; nothing on main imports or calls it. The probe is a bash script; it is carried in
a Python file only so the tree's path-ownership map (docs/spikes/*.py) covers it. Running this
file runs the bash body below unchanged, with this file's path as $0 and the arguments after it.
"""

# ruff: noqa: E501

import os
import sys

SCRIPT = r"""# THROWAWAY spike artifact (bh-q442v). Not product code; nothing on main calls it.
#
# Install the attest-key toolchain on a GitHub-hosted Ubuntu 24.04 runner (x86_64 or aarch64).
# Every binary is pinned by version AND sha256 and goes to /usr/local/bin, OUTSIDE $HOME:
# scripts/hermetic.sh replaces $HOME with an empty tmpfs inside the fence, so anything installed
# under ~/.local/bin or ~/.cargo/bin would vanish for the fenced half of a key.
#
# Pin sources (checked 2026-12-12):
#   bd 1.3.4, dolt 2.7.7  flake.nix beadsReleaseAssets / doltReleaseAssets (SRI hashes decoded to
#                         hex; they equal upstream checksums.txt and the GitHub asset digests)
#   uv 0.12.1             the factory's `uv --version`; .mise.toml says "latest"; upstream .sha256
#   just 1.54.0           .mise.toml pin; upstream SHA256SUMS
#   osv-scanner 2.3.3     the factory's version (license-check); upstream osv-scanner_SHA256SUMS
#   cargo-deny 0.22.2     .mise.toml pin (rust key only); upstream .sha256
#   markdownlint-cli2     0.23.2, the factory's version (docs key); npm registry integrity
#   scie-pants 0.13.2     .mise.toml pin; upstream .sha256. NOT to run Pants: the stateful lane
#                         imports tests/test_beadhive_pants_artifacts.py, which resolves a launcher
#                         binary at import time and errors at collection without one
#
# Usage: install_toolchain.py [--rust]
set -euo pipefail

case "$(uname -m)" in
    x86_64) deb=amd64; tri=x86_64 ;;
    aarch64) deb=arm64; tri=aarch64 ;;
    *) echo "install-toolchain: unsupported arch $(uname -m)" >&2; exit 1 ;;
esac

declare -A SHA=(
    [bd-amd64]=175c26904bde3ff9168d2282ff6b56f17b17f60c22fa5acb3dacc9fb3465303a
    [bd-arm64]=f4ee6eb3ec79bb2d7eb9d717c73efbcb6fa763cc70f726b4d055b72afdd68ad5
    [dolt-amd64]=087d3bca4f8cde61281bee451f6018bf52f567454f578a149339ef91f466bd92
    [dolt-arm64]=15fb45826f3edf64aad062789e051f5769f8a04ac24a9536f4d69cd6665b19d2
    [uv-x86_64]=90b2f223fb69d19db49e117da601f64978593417988530aa733d456141b4bcbb
    [uv-aarch64]=769d373e146692c639b5fbaae33b331c297a32e03d30448772051902df52bbf4
    [just-x86_64]=193e2b04bac8ff3568ff81cf62f8c9db08f8083e16665e28d400dd35bac47ffd
    [just-aarch64]=2162accb54d087c6fbd165c1baedccb0f93b4953af7f00309b8f928016c49cae
    [osv-amd64]=777b4bb7ddd10bdcc8a1aa398d37d05e91e866e7586f9cff3fca2f72b8153033
    [osv-arm64]=0a503893df39863edc65edef01fd6d82b45c6e47fa9132538593d5a2d33f2616
    [deny-x86_64]=9f831cfb5d03a5093c0810091a7bd3b5e4724a1288cbe5718d8ce8cef2590adf
    [deny-aarch64]=e35a08517fd126a360361b316af76fbbbb55e608ce765010a9b5a537851b80fd
    [pants-x86_64]=74a1e53bc50d6ef6ce1bc67bd9f7b48e549505e0a2453ad4d5ccbc72b0bea874
    [pants-aarch64]=b40b60e50e9cb69e13029e100be995fbfdb3b3799ef1ccff60a81177f78e6b82
)

work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT

# fetch <url> <sha256> <file>: download, then refuse anything whose digest differs.
fetch() {
    curl -fsSL --retry 3 -o "$work/$3" "$1"
    echo "$2  $work/$3" | sha256sum -c --quiet -
}

fetch "https://github.com/gastownhall/beads/releases/download/v1.3.4/beads_1.3.4_linux_${deb}.tar.gz" \
    "${SHA[bd-$deb]}" bd.tgz
tar -xzf "$work/bd.tgz" -C "$work" bd
sudo install -m755 "$work/bd" /usr/local/bin/bd

fetch "https://github.com/dolthub/dolt/releases/download/v2.7.7/dolt-linux-${deb}.tar.gz" \
    "${SHA[dolt-$deb]}" dolt.tgz
tar -xzf "$work/dolt.tgz" -C "$work"
sudo install -m755 "$work/dolt-linux-${deb}/bin/dolt" /usr/local/bin/dolt

fetch "https://github.com/astral-sh/uv/releases/download/0.12.1/uv-${tri}-unknown-linux-gnu.tar.gz" \
    "${SHA[uv-$tri]}" uv.tgz
tar -xzf "$work/uv.tgz" -C "$work"
sudo install -m755 "$work/uv-${tri}-unknown-linux-gnu/uv" "$work/uv-${tri}-unknown-linux-gnu/uvx" \
    /usr/local/bin/

fetch "https://github.com/casey/just/releases/download/1.54.0/just-1.54.0-${tri}-unknown-linux-musl.tar.gz" \
    "${SHA[just-$tri]}" just.tgz
tar -xzf "$work/just.tgz" -C "$work" just
sudo install -m755 "$work/just" /usr/local/bin/just

fetch "https://github.com/google/osv-scanner/releases/download/v2.3.3/osv-scanner_linux_${deb}" \
    "${SHA[osv-$deb]}" osv-scanner
sudo install -m755 "$work/osv-scanner" /usr/local/bin/osv-scanner

fetch "https://github.com/pantsbuild/scie-pants/releases/download/v0.13.2/scie-pants-linux-${tri}" \
    "${SHA[pants-$tri]}" scie-pants
sudo install -m755 "$work/scie-pants" /usr/local/bin/scie-pants

# npm checks the registry's sha512 integrity for the pinned version on install.
sudo npm install -g --no-fund --no-audit markdownlint-cli2@0.23.2 >/dev/null

if [ "${1:-}" = "--rust" ]; then
    fetch "https://github.com/EmbarkStudios/cargo-deny/releases/download/0.22.2/cargo-deny-0.22.2-${tri}-unknown-linux-musl.tar.gz" \
        "${SHA[deny-$tri]}" deny.tgz
    tar -xzf "$work/deny.tgz" -C "$work"
    sudo install -m755 "$work/cargo-deny-0.22.2-${tri}-unknown-linux-musl/cargo-deny" /usr/local/bin/
    # rust-toolchain.toml (1.97.1 + rustfmt + clippy) installs itself on the first cargo call;
    # the date-pinned formatting nightly does not.
    date="$(sed -n 's/^date *= *"\(.*\)"/\1/p' rustfmt-nightly.toml)"
    rustup toolchain install "nightly-$date" --profile minimal --component rustfmt
    rustup show active-toolchain || true
fi

# Report only from here: `<tool> --version | head -1` can SIGPIPE the producer, so no pipefail.
set +eo pipefail
echo "== toolchain (bh-q442v)"
first() { "$@" 2>/dev/null | head -1; }
for tool in bd dolt uv just osv-scanner markdownlint-cli2 jq git node npm bwrap cargo rustc cargo-deny scie-pants pants; do
    path="$(command -v "$tool")"
    if [ -z "$path" ]; then
        echo "$tool: absent"
        continue
    fi
    case "$tool" in
        bd | dolt) ver="$(first "$tool" version)" ;;
        scie-pants) ver="present (launcher only; never run here)" ;;
        markdownlint-cli2) ver="$(first "$tool" --help)" ;;
        *) ver="$(first "$tool" --version)" ;;
    esac
    echo "$tool: $ver ($path)"
done
exit 0
"""

if __name__ == "__main__":
    os.execvp("bash", ["bash", "-c", SCRIPT, os.path.abspath(__file__), *sys.argv[1:]])
