#!/usr/bin/env bash
# Remove the Microsoft apt source from the runner before ANY apt step (bh-5res9t, bh-91h1jw).
# The validate setup needs nothing from packages.microsoft.com, and it answers 403 ("is no
# longer signed"), which fails every `apt-get update` that still reads the source.  Run once, as
# the first step of validate-setup; scripts/install_toolchain.py repeats it in Python before its
# own update.  APT_SOURCES_DIR and DROP_APT_SUDO exist so the test can run this against a scratch
# directory without sudo.
set -euo pipefail
dir="${APT_SOURCES_DIR:-/etc/apt/sources.list.d}"
as_root="${DROP_APT_SUDO-sudo}"
# shellcheck disable=SC2086 # $as_root is empty or the single word `sudo`
$as_root rm -f "$dir/microsoft-prod.list" "$dir/microsoft-prod.sources"
