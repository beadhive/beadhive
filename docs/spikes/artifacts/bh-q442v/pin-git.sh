#!/usr/bin/env bash
# THROWAWAY spike artifact (bh-q442v). Not product code; nothing on main calls it.
#
# Build and install git 2.55.0 (the factory's version) into /usr/local/bin, ahead of the image's
# /usr/bin/git. Needed for parity, not for function: tests/test_oracle_corpus.py refuses to
# replay a recording made under a different git ("tool versions changed since the recording ...
# this is a host upgrade, not Python drift"), and the corpus was recorded with git 2.55.0, while
# the ubuntu-24.04 image ships a newer git. Source tarball pinned by the sha256 kernel.org
# publishes in https://www.kernel.org/pub/software/scm/git/sha256sums.asc.
set -euo pipefail
version=2.55.0
sha=457fdb04dc8728e007d4688695e6912e6f680727920f2a40bf11eacc17505357
work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT
sudo apt-get update -qq >/dev/null
sudo DEBIAN_FRONTEND=noninteractive apt-get install -y -qq \
    libcurl4-openssl-dev libexpat1-dev libssl-dev zlib1g-dev gettext >/dev/null
curl -fsSL --retry 3 -o "$work/git.tar.xz" \
    "https://www.kernel.org/pub/software/scm/git/git-${version}.tar.xz"
echo "$sha  $work/git.tar.xz" | sha256sum -c --quiet -
tar -xJf "$work/git.tar.xz" -C "$work"
make -C "$work/git-${version}" -j"$(nproc)" prefix=/usr/local NO_TCLTK=1 all >/dev/null
sudo make -C "$work/git-${version}" prefix=/usr/local NO_TCLTK=1 install >/dev/null
hash -r
echo "git: $(git --version) ($(command -v git))"
