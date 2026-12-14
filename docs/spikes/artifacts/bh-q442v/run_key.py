#!/usr/bin/env python3
"""THROWAWAY spike artifact (bh-q442v): Run one attest key timed and fold its JUnit into a verdict.

Not product code; nothing on main imports or calls it. The probe is a bash script; it is carried in
a Python file only so the tree's path-ownership map (docs/spikes/*.py) covers it. Running this
file runs the bash body below unchanged, with this file's path as $0 and the arguments after it.
"""

# ruff: noqa: E501

import os
import sys

SCRIPT = r"""# THROWAWAY spike artifact (bh-q442v). Not product code; nothing on main calls it.
#
# Run ONE attest key exactly as the local gate does (`just attest-<key>`, the recipe
# check-all-native loops over), timed, with a JUnit drop zone (BH_TEST_REPORT_DIR, as the local
# validation run root sets it) and a 15 s memory/disk sampler, then fold the reports into a
# pass / fail / vacuous verdict. Exits with the key's own rc.
#
# The key runs with the environment a LOCAL key gets, not the raw runner's: GITHUB_ACTIONS and CI
# are removed (typer forces a rich terminal when GITHUB_ACTIONS is set, so `--help` output carries
# ANSI codes and substring assertions on it fail), and NO_COLOR=1 / OTEL_SDK_DISABLED=true are
# set as beadhive.validation_key_runner.key_environ sets them. PROBE_RAW_ENV=1 skips the scrub.
#
# Pseudo-key `architecture-contracts-residual`: the architecture-contracts leaf list MINUS
# check_native_impact_map.py, which needs a managed hive and the fleet's live attest catalog in
# ~/.beadhive/config.yaml (not a function of the tree), so the other checks are still measured.
#
# Usage: run_key.py <key>   (from the checkout root, after install_toolchain.py and fence.py)
set -uo pipefail
key="${1:?usage: run_key.py <key>}"
here="$(cd "$(dirname "$0")" && pwd)"
out="${RUNNER_TEMP:-/tmp}/bh-q442v"
reports="$out/reports-$key"
# TMPDIR must lie OUTSIDE $HOME (on a runner RUNNER_TEMP is under /home/runner, and
# test_internal_default_derives_from_bh_home_not_tilde asserts a tmp_path is not under $HOME)
# and must stay writable inside the fence: the test watchdog creates its diagnostics directory
# under TMPDIR from inside it, and only $HOME and /tmp are fresh tmpfs there (the rest of / is
# read-only; /var/tmp failed with EROFS in run 5). /tmp on a runner is the root disk, not RAM.
scratch="${PROBE_TMPDIR:-/tmp/bh-q442v-tmp}"
mkdir -p "$reports" "$scratch"
export BH_TEST_REPORT_DIR="$reports"
export TMPDIR="$scratch"

sampler() {
    while :; do
        printf '%s mem_used_mib=%s disk_used_kib=%s\n' "$(date +%s)" \
            "$(free -m | awk '/^Mem:/ {print $3}')" "$(df -k --output=used / | tail -1 | tr -d ' ')"
        sleep 15
    done
}
sampler >"$out/$key.samples" &
sampler_pid=$!

scrub=(env -u GITHUB_ACTIONS -u CI NO_COLOR=1 OTEL_SDK_DISABLED=true)
[ "${PROBE_RAW_ENV:-0}" = "1" ] && scrub=(env)
if [ "$key" = architecture-contracts-residual ]; then
    mapfile -t checks < <(just --show architecture-structural-check | sed -n 's/^ *"\(uv run .*\)" *\\\{0,1\}$/\1/p' \
        | grep -v check_native_impact_map)
    echo "residual architecture checks: ${#checks[@]}"
    cmd=(uv run python scripts/run_checks_concurrently.py --jobs 4 "${checks[@]}")
else
    cmd=(just "attest-$key")
fi
start=$(date +%s)
"${scrub[@]}" "${cmd[@]}" 2>&1 | tee "$out/$key.log"
rc=$?
wall=$(( $(date +%s) - start ))
kill "$sampler_pid" 2>/dev/null
wait "$sampler_pid" 2>/dev/null

fence_state="${FENCE_STATE:-unknown}"
unfenced="$(grep -c -E 'running UNFENCED|hermetic: DISABLED' "$out/$key.log")"
fenced_legs="$(grep -c 'hermetic.sh' "$out/$key.log")"
if [ "$unfenced" -gt 0 ]; then
    fence_state=unfenced
elif [ "$fenced_legs" -eq 0 ]; then
    fence_state="n/a(no-hermetic-leg)"
fi
echo "== bh-q442v key=$key rc=$rc wall_s=$wall fence=$fence_state unfenced_warnings=$unfenced hermetic_lines=$fenced_legs"
echo "peak mem_used_mib=$(awk -F'mem_used_mib=' '{split($2,a," "); if (a[1]>m) m=a[1]} END {print m}' "$out/$key.samples")"
echo "peak disk_used_kib=$(awk -F'disk_used_kib=' '{if ($2>m) m=$2} END {print m}' "$out/$key.samples")"
python3 "$here/summarize_junit.py" "$key" "$rc" "$wall" "$fence_state" "${FENCE_MECHANISM:-none}" "$reports"
if [ -n "${GITHUB_STEP_SUMMARY:-}" ]; then
    cat "$out/$key.summary.md" >>"$GITHUB_STEP_SUMMARY"
fi
exit "$rc"
"""

if __name__ == "__main__":
    os.execvp("bash", ["bash", "-c", SCRIPT, os.path.abspath(__file__), *sys.argv[1:]])
