#!/usr/bin/env bash
# THROWAWAY spike artifact (bh-q442v). Not product code; nothing on main calls it.
#
# Run ONE attest key exactly as the local gate does (`just attest-<key>`, the recipe
# check-all-native loops over), timed, with a JUnit drop zone (BH_TEST_REPORT_DIR, as the local
# validation run root sets it) and a 15 s memory/disk sampler, then fold the reports into a
# pass / fail / vacuous verdict. Exits with the key's own rc.
#
# Usage: run-key.sh <key>   (from the checkout root, after install-toolchain.sh and fence.sh)
set -uo pipefail
key="${1:?usage: run-key.sh <key>}"
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
out="${RUNNER_TEMP:-/tmp}/bh-q442v"
reports="$out/reports-$key"
mkdir -p "$reports" "$out/tmp"
export BH_TEST_REPORT_DIR="$reports"
export TMPDIR="$out/tmp"

sampler() {
    while :; do
        printf '%s mem_used_mib=%s disk_used_kib=%s\n' "$(date +%s)" \
            "$(free -m | awk '/^Mem:/ {print $3}')" "$(df -k --output=used / | tail -1 | tr -d ' ')"
        sleep 15
    done
}
sampler >"$out/$key.samples" &
sampler_pid=$!

start=$(date +%s)
just "attest-$key" 2>&1 | tee "$out/$key.log"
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
