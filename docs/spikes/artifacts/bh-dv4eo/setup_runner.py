#!/usr/bin/env python3
"""THROWAWAY spike artifact (bh-dv4eo): install the pinned attest-key toolchain, cache-aware.

Not product code; nothing on main imports or calls it. The script is bash carried in a Python file
only so the tree's path-ownership map (docs/spikes/*.py) covers it. Running this file runs the bash
body below unchanged, with this file's path as $0 and the arguments after it.
"""

# ruff: noqa: E501

import os
import sys

SCRIPT = r"""# THROWAWAY spike artifact (bh-dv4eo). Not product code; nothing on main calls it.
#
# The same pins as bh-q442v's install_toolchain.py + pin_git.py (sha256 for every download), plus
# bubblewrap, all made CACHE-AWARE so a warm job skips the network and the git build:
#   $DV4EO_CACHE/dl         release tarballs, re-verified against the pinned sha256 on every use
#   $DV4EO_CACHE/deb        the bubblewrap .deb (no apt-get update when present)
#   $DV4EO_CACHE/npm        npm's cache for markdownlint-cli2 (registry integrity still checked)
#   $DV4EO_CACHE/git-stage  `make install DESTDIR=` of git 2.55.0, copied into /usr/local
# The workflow restores these with actions/cache in warm mode only. A digest mismatch on a cached
# file deletes it and downloads again; it never installs an unverified file.
# Writes one line per phase to $RUNNER_TEMP/dv4eo/setup.tsv: <phase> <seconds> <cache:hit|miss>.
#
# Usage: setup_runner.py [--rust]
set -euo pipefail
cache="${DV4EO_CACHE:?DV4EO_CACHE must be set}"
out="${RUNNER_TEMP:-/tmp}/dv4eo"
mkdir -p "$cache/dl" "$cache/deb" "$cache/npm" "$out"
tsv="$out/setup.tsv"
: >"$tsv"
now() { date +%s.%N; }
phase() { awk -v n="$1" -v a="$(now)" -v b="$2" -v h="$3" 'BEGIN { printf "%s\t%.1f\t%s\n", n, a - b, h }' | tee -a "$tsv"; }

case "$(uname -m)" in
    x86_64) deb=amd64; tri=x86_64 ;;
    aarch64) deb=arm64; tri=aarch64 ;;
    *) echo "setup_runner: unsupported arch $(uname -m)" >&2; exit 1 ;;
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
    [git-src]=457fdb04dc8728e007d4688695e6912e6f680727920f2a40bf11eacc17505357
    [pytest-split]=899d7c0f5730da91e2daf283860eb73b503259cb416851a65599368849c7f382
)

work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT
downloads=0

# fetch <url> <sha256> <name>: use the cached copy when its digest matches, else download; then
# refuse anything whose digest differs. The file lands in $cache/dl/<name>.
fetch() {
    local file="$cache/dl/$3"
    if [ -f "$file" ] && echo "$2  $file" | sha256sum -c --quiet - 2>/dev/null; then
        return 0
    fi
    rm -f "$file"
    curl -fsSL --retry 3 -o "$file" "$1"
    downloads=$((downloads + 1))
    echo "$2  $file" | sha256sum -c --quiet -
}

# --- bubblewrap (the fence) -----------------------------------------------------------------
t=$(now)
debs=("$cache"/deb/bubblewrap_*.deb)
if [ -f "${debs[0]}" ]; then
    hit=hit
else
    hit=miss
    sudo apt-get update -qq >/dev/null
    (cd "$cache/deb" && apt-get download bubblewrap >/dev/null)
    debs=("$cache"/deb/bubblewrap_*.deb)
fi
sudo dpkg -i "${debs[0]}" >/dev/null
phase bubblewrap "$t" "$hit"

# --- release binaries -------------------------------------------------------------------------
t=$(now)
fetch "https://github.com/gastownhall/beads/releases/download/v1.3.4/beads_1.3.4_linux_${deb}.tar.gz" "${SHA[bd-$deb]}" "bd-$deb.tgz"
tar -xzf "$cache/dl/bd-$deb.tgz" -C "$work" bd
sudo install -m755 "$work/bd" /usr/local/bin/bd
fetch "https://github.com/dolthub/dolt/releases/download/v2.7.7/dolt-linux-${deb}.tar.gz" "${SHA[dolt-$deb]}" "dolt-$deb.tgz"
tar -xzf "$cache/dl/dolt-$deb.tgz" -C "$work"
sudo install -m755 "$work/dolt-linux-${deb}/bin/dolt" /usr/local/bin/dolt
fetch "https://github.com/astral-sh/uv/releases/download/0.12.1/uv-${tri}-unknown-linux-gnu.tar.gz" "${SHA[uv-$tri]}" "uv-$tri.tgz"
tar -xzf "$cache/dl/uv-$tri.tgz" -C "$work"
sudo install -m755 "$work/uv-${tri}-unknown-linux-gnu/uv" "$work/uv-${tri}-unknown-linux-gnu/uvx" /usr/local/bin/
fetch "https://github.com/casey/just/releases/download/1.54.0/just-1.54.0-${tri}-unknown-linux-musl.tar.gz" "${SHA[just-$tri]}" "just-$tri.tgz"
tar -xzf "$cache/dl/just-$tri.tgz" -C "$work" just
sudo install -m755 "$work/just" /usr/local/bin/just
fetch "https://github.com/google/osv-scanner/releases/download/v2.3.3/osv-scanner_linux_${deb}" "${SHA[osv-$deb]}" "osv-scanner-$deb"
sudo install -m755 "$cache/dl/osv-scanner-$deb" /usr/local/bin/osv-scanner
# Probe-only, as in bh-q442v (E7): the launcher binary clears a Pants collection error; never run.
fetch "https://github.com/pantsbuild/scie-pants/releases/download/v0.13.2/scie-pants-linux-${tri}" "${SHA[pants-$tri]}" "scie-pants-$tri"
sudo install -m755 "$cache/dl/scie-pants-$tri" /usr/local/bin/scie-pants
# pytest-split 0.11.0 (MIT), for the sharded jobs only. The PACKAGE is unpacked into
# /opt/bh-dv4eo/pyextra WITHOUT its dist-info, so it registers no pytest11 entry point: it loads
# only where run_key.py passes `-p pytest_split.plugin` on the lane's own command line, nested
# pytest runs inside the suite never see it, and the collection prefilter's installed-plugin
# digest (tests/harness/collection_prefilter.py) is unchanged.
fetch "https://files.pythonhosted.org/packages/ae/a1/d4423657caaa8be9b31e491592b49cebdcfd434d3e74512ce71f6ec39905/pytest_split-0.11.0-py3-none-any.whl" "${SHA[pytest-split]}" pytest-split.whl
rm -rf /opt/bh-dv4eo/pyextra
mkdir -p /opt/bh-dv4eo/pyextra
python3 -I -m zipfile -e "$cache/dl/pytest-split.whl" "$work/ps"
cp -r "$work/ps/pytest_split" /opt/bh-dv4eo/pyextra/
if [ "$downloads" -eq 0 ]; then hit=hit; else hit="miss($downloads)"; fi
phase binaries "$t" "$hit"

t=$(now)
# npm checks the registry's sha512 integrity for the pinned version on install, cache or not.
sudo npm install -g --no-fund --no-audit --prefer-offline --cache "$cache/npm" markdownlint-cli2@0.23.2 >/dev/null
sudo chown -R "$(id -u):$(id -g)" "$cache/npm"
phase markdownlint "$t" "${DV4EO_HIT_TOOLS:+hit}"

# --- git 2.55.0 (oracle-corpus parity, bh-q442v E5d) ------------------------------------------
t=$(now)
stage="$cache/git-stage"
if [ -x "$stage/usr/local/bin/git" ] && [ "$("$stage/usr/local/bin/git" --version 2>/dev/null)" = "git version 2.55.0" ]; then
    hit=hit
else
    hit=miss
    rm -rf "$stage"
    sudo apt-get update -qq >/dev/null
    sudo DEBIAN_FRONTEND=noninteractive apt-get install -y -qq \
        libcurl4-openssl-dev libexpat1-dev libssl-dev zlib1g-dev gettext >/dev/null
    fetch "https://www.kernel.org/pub/software/scm/git/git-2.55.0.tar.xz" "${SHA[git-src]}" git-2.55.0.tar.xz
    tar -xJf "$cache/dl/git-2.55.0.tar.xz" -C "$work"
    make -C "$work/git-2.55.0" -j"$(nproc)" prefix=/usr/local NO_TCLTK=1 all >/dev/null
    make -C "$work/git-2.55.0" prefix=/usr/local NO_TCLTK=1 DESTDIR="$stage" install >/dev/null
fi
sudo cp -a "$stage/usr/local/." /usr/local/
hash -r
echo "git: $(git --version) ($(command -v git))"
phase git "$t" "$hit"

# --- rust key only ----------------------------------------------------------------------------
if [ "${1:-}" = "--rust" ]; then
    t=$(now)
    fetch "https://github.com/EmbarkStudios/cargo-deny/releases/download/0.22.2/cargo-deny-0.22.2-${tri}-unknown-linux-musl.tar.gz" "${SHA[deny-$tri]}" "deny-$tri.tgz"
    tar -xzf "$cache/dl/deny-$tri.tgz" -C "$work"
    sudo install -m755 "$work/cargo-deny-0.22.2-${tri}-unknown-linux-musl/cargo-deny" /usr/local/bin/
    date="$(sed -n 's/^date *= *"\(.*\)"/\1/p' rustfmt-nightly.toml)"
    rustup toolchain install "nightly-$date" --profile minimal --component rustfmt
    # The rust-toolchain.toml channel (1.97.1 + rustfmt + clippy), installed here rather than on
    # the key's first cargo call, so setup and test time stay separate.
    rustup toolchain install || rustup show
    rustup show active-toolchain
    phase rust-toolchain "$t" "${DV4EO_HIT_RUST:-n/a}"
fi

set +eo pipefail
echo "== toolchain (bh-dv4eo)"
first() { "$@" 2>/dev/null | head -1; }
for tool in bd dolt uv just osv-scanner markdownlint-cli2 git bwrap cargo rustc cargo-deny; do
    path="$(command -v "$tool")"
    [ -z "$path" ] && { echo "$tool: absent"; continue; }
    case "$tool" in
        bd | dolt) ver="$(first "$tool" version)" ;;
        markdownlint-cli2) ver="$(first "$tool" --help)" ;;
        *) ver="$(first "$tool" --version)" ;;
    esac
    echo "$tool: $ver ($path)"
done
exit 0
"""

if __name__ == "__main__":
    os.execvp("bash", ["bash", "-c", SCRIPT, os.path.abspath(__file__), *sys.argv[1:]])
