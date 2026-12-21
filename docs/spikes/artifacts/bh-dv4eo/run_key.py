#!/usr/bin/env python3
"""THROWAWAY spike artifact (bh-dv4eo): run one attest key (or one shard of it) and write a verdict.

Not product code; nothing on main imports or calls it. The script is bash carried in a Python file
only so the tree's path-ownership map (docs/spikes/*.py) covers it. Running this file runs the bash
body below unchanged, with this file's path as $0 and the arguments after it.
"""

# ruff: noqa: E501

import os
import sys

SCRIPT = r"""# THROWAWAY spike artifact (bh-dv4eo). Not product code; nothing on main calls it.
#
# Usage: run_key.py <key> <shards> <group> <run|collect>
#
#   shards == 1, run   `just attest-<key>`, exactly the command check-all-native loops over (the
#                      same command string, so the same cmd_hash, as a local manifest's).
#   shards  > 1, run   the key's recipe lines as `just --dry-run` prints them (dependencies and
#                      `just <recipe>` lines expanded recursively), run in order under `sh -cu`
#                      like just does, with ONE change: the line that runs
#                      scripts/pytest_with_report.py gets
#                        -p pytest_split.plugin --splits <N> --group <G>
#                        --splitting-algorithm least_duration --durations-path <file>
#                      appended. The arguments go on the lane's own command line, not in
#                      PYTEST_ADDOPTS, so the nested pytest runs some tests start do not inherit a
#                      split. xdist still runs inside the shard (-n $BH_GRANT_CPUS).
#   collect            the same expanded lines with `--collect-only -q` appended to the pytest
#                      line (xdist steps aside under --collect-only): the selection's collected
#                      count, which the shard counts must sum to.
#
# The key environment is the LOCAL one (bh-q442v E5a): GITHUB_ACTIONS and CI removed, NO_COLOR=1,
# OTEL_SDK_DISABLED=true. TMPDIR is a short path under /tmp (bh-q442v E5e).
set -uo pipefail
key="${1:?usage: run_key.py <key> <shards> <group> <run|collect>}"
shards="${2:-1}"
group="${3:-1}"
mode="${4:-run}"
here="$(cd "$(dirname "$0")" && pwd)"
out="${RUNNER_TEMP:-/tmp}/dv4eo"
reports="$out/reports"
scratch=/tmp/dv4eo-tmp
mkdir -p "$reports" "$scratch"
export BH_TEST_REPORT_DIR="$reports"
export TMPDIR="$scratch"
# just exports this from the justfile; the expanded lines run outside just, so set it the same way.
export PYTEST_XDIST_AUTO_NUM_WORKERS="${PYTEST_XDIST_AUTO_NUM_WORKERS:-16}"

# expand <recipe>: print the recipe's command lines, recursing into `just <recipe>` lines.
expand() {
    local line
    while IFS= read -r line; do
        case "$line" in
            '' | '#'*) continue ;;
        esac
        if [[ "$line" =~ ^just\ ([A-Za-z0-9_-]+)$ ]]; then
            expand "${BASH_REMATCH[1]}"
        else
            printf '%s\n' "$line"
        fi
    done < <(just --dry-run "$1" 2>&1)
}

durations=/opt/bh-dv4eo/pyextra/durations.json
extra=""
if [ "$mode" = collect ]; then
    extra="--collect-only -q"
elif [ "$shards" -gt 1 ]; then
    python3 "$here/split_durations.py" tests/harness/test_durations.json "$durations" | tee "$out/durations.txt"
    extra="-p pytest_split.plugin --splits $shards --group $group --splitting-algorithm least_duration --durations-path $durations"
    export PYTHONPATH="/opt/bh-dv4eo/pyextra${PYTHONPATH:+:$PYTHONPATH}"
fi

scrub=(env -u GITHUB_ACTIONS -u CI NO_COLOR=1 OTEL_SDK_DISABLED=true)
lines=()
if [ -z "$extra" ]; then
    cmd="just attest-$key"
    lines=("$cmd")
else
    mapfile -t lines < <(expand "attest-$key")
    hits=0
    for i in "${!lines[@]}"; do
        if [[ "${lines[$i]}" == *scripts/pytest_with_report.py* ]]; then
            lines[$i]="${lines[$i]} $extra"
            hits=$((hits + 1))
        fi
    done
    if [ "$hits" -ne 1 ]; then
        # Fail closed: a shard must split exactly one pytest leg, or the counts mean nothing.
        echo "run_key: expected exactly one pytest_with_report.py line in attest-$key, found $hits" >&2
        printf '  %s\n' "${lines[@]}" >&2
        exit 2
    fi
    cmd="$(printf '%s\n' "${lines[@]}")"
fi
printf '== bh-dv4eo command (%s line(s)):\n' "${#lines[@]}"
printf '   %s\n' "${lines[@]}"

printf '%s\n' "${lines[@]}" >"$out/key.log"
start=$(date +%s.%N)
rc=0
if [ -z "$extra" ]; then
    "${scrub[@]}" just "attest-$key" 2>&1 | tee -a "$out/key.log"
    rc=$?
else
    for line in "${lines[@]}"; do
        "${scrub[@]}" sh -cu "$line" 2>&1 | tee -a "$out/key.log"
        rc=$?
        [ "$rc" -eq 0 ] || break
    done
fi
end=$(date +%s.%N)
# The PYTHONPATH addition above is for the lane only; the verdict writer runs plain.
python3 -I "$here/verdict.py" --key "$key" --shards "$shards" --group "$group" --mode "$mode" \
    --rc "$rc" --start "$start" --end "$end" --cmd "$cmd" --reports "$reports" --log "$out/key.log" \
    --setup "$out/setup.tsv" --out "$out"
vrc=$?
if [ -n "${GITHUB_STEP_SUMMARY:-}" ] && [ -f "$out/summary.md" ]; then
    cat "$out/summary.md" >>"$GITHUB_STEP_SUMMARY"
fi
# The job fails when the key failed OR the verdict writer refused (vacuous shard, missing report).
[ "$rc" -ne 0 ] && exit "$rc"
exit "$vrc"
"""

if __name__ == "__main__":
    os.execvp("bash", ["bash", "-c", SCRIPT, os.path.abspath(__file__), *sys.argv[1:]])
