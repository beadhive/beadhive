#!/usr/bin/env python3
"""THROWAWAY spike artifact (bh-q442v): Probe, enable and prove the bubblewrap fence on a runner.

Not product code; nothing on main imports or calls it. The probe is a bash script; it is carried in
a Python file only so the tree's path-ownership map (docs/spikes/*.py) covers it. Running this
file runs the bash body below unchanged, with this file's path as $0 and the arguments after it.
"""

# ruff: noqa: E501

import os
import sys

SCRIPT = r"""# THROWAWAY spike artifact (bh-q442v). Not product code; nothing on main calls it.
#
# Probe, then (optionally) enable, the bubblewrap fence scripts/hermetic.sh needs on a GitHub-hosted
# Ubuntu 24.04 runner, and report the ACTUAL fence state. hermetic.sh runs UNFENCED (loudly) when
# bwrap is missing, and FAILS when bwrap is present but cannot create a user namespace, so a
# capability claim has to come from inside the fence, not from "the job passed".
#
# Usage: fence.py <mechanism>   (run from the checkout root)
#   none      install bwrap, change nothing else
#   sysctl    sudo sysctl -w kernel.apparmor_restrict_unprivileged_userns=0
#   apparmor  load an AppArmor profile granting `userns` to /usr/bin/bwrap; sysctl stays 1
# Prints `FENCE_STATE=fenced|unfenced` and `FENCE_MECHANISM=<mechanism>` and appends both to
# $GITHUB_ENV when set. Exit 0 whatever the state: callers decide what unfenced means.
set -uo pipefail
mechanism="${1:?usage: fence.py none|sysctl|apparmor}"

sysval() { cat "$1" 2>/dev/null || echo absent; }
echo "== host (bh-q442v fence probe)"
echo "kernel: $(uname -r) $(uname -m)"
grep -E '^(PRETTY_NAME|VERSION_ID)=' /etc/os-release
echo "apparmor_restrict_unprivileged_userns: $(sysval /proc/sys/kernel/apparmor_restrict_unprivileged_userns)"
echo "unprivileged_userns_clone: $(sysval /proc/sys/kernel/unprivileged_userns_clone)"
echo "max_user_namespaces: $(sysval /proc/sys/user/max_user_namespaces)"
echo "apparmor profiles naming bwrap: $(find /etc/apparmor.d -maxdepth 1 -iname '*bwrap*' -printf '%f ' 2>/dev/null)"
echo "bwrap preinstalled: $(command -v bwrap || echo no)"

if ! command -v bwrap >/dev/null 2>&1; then
    sudo apt-get update -qq >/dev/null
    sudo DEBIAN_FRONTEND=noninteractive apt-get install -y -qq bubblewrap >/dev/null
fi
echo "bwrap: $(bwrap --version 2>&1) ($(dpkg-query -W -f='${Version}' bubblewrap 2>/dev/null))"

raw_probe() {
    bwrap --ro-bind / / --dev /dev --proc /proc --unshare-all --die-with-parent true 2>&1
}
out="$(raw_probe)"; rc=$?
echo "raw bwrap --unshare-all BEFORE: rc=$rc ${out}"

case "$mechanism" in
    none) ;;
    sysctl)
        sudo sysctl -w kernel.apparmor_restrict_unprivileged_userns=0
        ;;
    apparmor)
        sudo tee /etc/apparmor.d/bh-q442v-bwrap >/dev/null <<'PROFILE'
abi <abi/4.0>,
include <tunables/global>

profile bh-q442v-bwrap /usr/bin/bwrap flags=(unconfined) {
  userns,
}
PROFILE
        sudo apparmor_parser -r /etc/apparmor.d/bh-q442v-bwrap
        ;;
    *) echo "fence.py: unknown mechanism $mechanism" >&2; exit 2 ;;
esac
echo "apparmor_restrict_unprivileged_userns AFTER: $(sysval /proc/sys/kernel/apparmor_restrict_unprivileged_userns)"
out="$(raw_probe)"; rc=$?
echo "raw bwrap --unshare-all AFTER: rc=$rc ${out}"

# The real fence, through the repo's own wrapper: inside it BH_HERMETIC_FENCE=1, $HOME is a fresh
# tmpfs (a marker planted in the host $HOME must be invisible), the checkout's .git is read-only
# and the network namespace has only loopback.
marker="$HOME/.bh-q442v-host-marker"
touch "$marker"
# shellcheck disable=SC2016  # expanded INSIDE the fence, on purpose
inner="$(./scripts/hermetic.sh bash -c '
    echo "BH_HERMETIC_FENCE=${BH_HERMETIC_FENCE:-0}"
    if [ -e "$HOME/.bh-q442v-host-marker" ]; then echo host_home=visible; else echo host_home=hidden; fi
    if touch .git/bh-q442v-probe 2>/dev/null; then echo git_dir=writable; rm -f .git/bh-q442v-probe; else echo git_dir=readonly; fi
    if curl -sS -m 5 -o /dev/null https://github.com 2>/dev/null; then echo network=open; else echo network=closed; fi
' 2>&1)"; rc=$?
rm -f "$marker"
echo "hermetic.sh probe: rc=$rc"
while IFS= read -r line; do echo "  $line"; done <<<"$inner"

state=unfenced
if [ "$rc" -eq 0 ] && grep -qx 'BH_HERMETIC_FENCE=1' <<<"$inner" && grep -qx 'host_home=hidden' <<<"$inner" \
    && grep -qx 'git_dir=readonly' <<<"$inner" && grep -qx 'network=closed' <<<"$inner"; then
    state=fenced
fi
echo "FENCE_STATE=$state"
echo "FENCE_MECHANISM=$mechanism"
if [ -n "${GITHUB_ENV:-}" ]; then
    { echo "FENCE_STATE=$state"; echo "FENCE_MECHANISM=$mechanism"; } >>"$GITHUB_ENV"
fi
"""

if __name__ == "__main__":
    os.execvp("bash", ["bash", "-c", SCRIPT, os.path.abspath(__file__), *sys.argv[1:]])
