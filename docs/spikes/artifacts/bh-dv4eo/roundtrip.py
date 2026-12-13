#!/usr/bin/env python3
"""THROWAWAY spike artifact (bh-dv4eo): the client half of the round trip, as one shell function.

Not product code; nothing on main imports or calls it. The function is bash carried in a Python file
only so the tree's path-ownership map (docs/spikes/*.py) covers it. Running this file defines
``bh_gha_validate`` and calls it with the arguments after it.
"""

# ruff: noqa: E501

import os
import sys

SCRIPT = r"""# THROWAWAY spike artifact (bh-dv4eo). Not product code; nothing on main calls it.
#
# bh_gha_validate <commit> <trigger> <mode> <keys> [shards] [max_parallel]
#
#   function in:  a commit already in the local repo, the attest keys, cold|warm, shard spec;
#   verdict out:  <out>/<corr>/verdicts/*/verdict.json, checked against the commit's own tree,
#                 plus <out>/<corr>/client.json with the client-side phase timings.
#
# Phases, each timed on the client:
#   push      `git push origin <commit>:refs/heads/<branch>` (fast-forward only, no --force, the
#             pre-push hook runs). Skipped with DV4EO_PUSH=0 (the commit is already there).
#   dispatch  trigger=dispatch: `gh workflow run <wf> --ref <branch> -f corr=<id> ...`;
#             trigger=push: the push itself started the run (no separate call).
#   discover  the run id. First from the dispatch output (gh prints the run URL when the API
#             returns it), else by polling `gh run list` for the run whose name carries the
#             correlation id (dispatch) or whose head sha is the commit (push).
#   wait      poll `gh run view <id> --json status` every DV4EO_POLL seconds (default 15), bounded
#             by DV4EO_TIMEOUT (default 5400 s); fail closed on timeout.
#   fetch     `gh run download <id> -p 'verdict-*'`: only the small verdict artifacts. JUnit
#             (`junit-*`) is fetched separately and only when needed.
#   verify    every verdict's commit and tree equal the commit's (git rev-parse <c>^{tree}), its
#             corr and run id match, and there is one verdict per job of the run. Fail closed.
#
# Env: DV4EO_REPO (beadhive/beadhive), DV4EO_BRANCH (spike/gha-probe), DV4EO_WORKFLOW
# (dv4eo-roundtrip.yaml), DV4EO_OUT (./dv4eo-out), DV4EO_PUSH (1), DV4EO_POLL, DV4EO_TIMEOUT.
# Split use (an agent shell cannot block for an hour): DV4EO_UNTIL=discover returns after the run
# id is known; a second call with DV4EO_RESUME=<corr>:<run_id> skips push/dispatch/discover and
# picks up at wait. Every phase boundary is also written as an epoch time to <dir>/events.tsv, so
# the end-to-end span survives the split.
set -uo pipefail

bh_gha_validate() {
    local sha trigger mode keys shards max_parallel
    sha="$(git rev-parse --verify "${1:?commit}^{commit}")" || return 2
    trigger="${2:?trigger: push|dispatch}"
    mode="${3:?mode: cold|warm}"
    keys="${4:-}"
    shards="${5:-}"
    max_parallel="${6:-20}"
    local repo="${DV4EO_REPO:-beadhive/beadhive}" branch="${DV4EO_BRANCH:-spike/gha-probe}"
    local wf="${DV4EO_WORKFLOW:-dv4eo-roundtrip.yaml}" poll="${DV4EO_POLL:-15}" timeout="${DV4EO_TIMEOUT:-5400}"
    local tree corr dir run_id="" t_push t_dispatch t_discover t_wait t_fetch t_verify t0 polls=0
    tree="$(git rev-parse "$sha^{tree}")"
    corr="dv4eo-$(date -u +%Y%m%dT%H%M%SZ)-${sha:0:9}"
    local resume="${DV4EO_RESUME:-}"
    if [ -n "$resume" ]; then
        corr="${resume%%:*}"
        run_id="${resume##*:}"
    fi
    dir="${DV4EO_OUT:-$PWD/dv4eo-out}/$corr"
    mkdir -p "$dir"
    now() { date +%s.%N; }
    since() { awk -v a="$(now)" -v b="$1" 'BEGIN { printf "%.2f", a - b }'; }
    event() { printf '%s\t%s\n' "$1" "$(now)" >>"$dir/events.tsv"; }
    echo "bh_gha_validate: corr=$corr commit=$sha tree=$tree trigger=$trigger mode=$mode"
    t_push=0 t_dispatch=0 t_discover=0
    local discovered_by=resumed
    if [ -z "$resume" ]; then
    event start

    # push ---------------------------------------------------------------------------------------
    t0=$(now)
    if [ "${DV4EO_PUSH:-1}" = 1 ]; then
        git push origin "$sha:refs/heads/$branch" 2>&1 | tee "$dir/push.txt" || return 1
    fi
    t_push=$(since "$t0")
    event pushed

    # dispatch -----------------------------------------------------------------------------------
    t0=$(now)
    if [ "$trigger" = dispatch ]; then
        gh workflow run "$wf" -R "$repo" --ref "$branch" -f corr="$corr" -f mode="$mode" \
            -f keys="$keys" -f shards="$shards" -f max_parallel="$max_parallel" -f sha="$sha" \
            2>&1 | tee "$dir/dispatch.txt" || return 1
        run_id="$(grep -Eo 'actions/runs/[0-9]+' "$dir/dispatch.txt" | head -1 | cut -d/ -f3)"
    fi
    t_dispatch=$(since "$t0")
    event dispatched

    # discover -----------------------------------------------------------------------------------
    t0=$(now)
    discovered_by=dispatch-output
    if [ -z "$run_id" ]; then
        discovered_by=run-list-poll
        local deadline=$(( $(date +%s) + 300 ))
        while [ -z "$run_id" ] && [ "$(date +%s)" -lt "$deadline" ]; do
            if [ "$trigger" = dispatch ]; then
                run_id="$(gh run list -R "$repo" --workflow "$wf" --event workflow_dispatch -L 30 \
                    --json databaseId,displayTitle \
                    | python3 -I -c 'import json,sys; c=sys.argv[1]; print(next((str(r["databaseId"]) for r in json.load(sys.stdin) if c in r["displayTitle"]), ""))' "$corr")"
            else
                run_id="$(gh run list -R "$repo" --workflow "$wf" --event push --commit "$sha" -L 5 \
                    --json databaseId --jq '.[0].databaseId // empty')"
            fi
            polls=$((polls + 1))
            [ -n "$run_id" ] || sleep 3
        done
        [ -n "$run_id" ] || { echo "bh_gha_validate: no run found for $corr" >&2; return 1; }
    fi
    t_discover=$(since "$t0")
    event discovered
    echo "bh_gha_validate: run https://github.com/$repo/actions/runs/$run_id ($discovered_by, $polls list polls)"
    printf '{"corr": "%s", "run_id": "%s", "discovered_by": "%s", "list_polls": %s, "seconds": {"push": %s, "dispatch": %s, "discover": %s}}\n' \
        "$corr" "$run_id" "$discovered_by" "$polls" "$t_push" "$t_dispatch" "$t_discover" >"$dir/client-start.json"
    echo "bh_gha_validate: resume with DV4EO_RESUME=$corr:$run_id"
    [ "${DV4EO_UNTIL:-}" = discover ] && return 0
    fi

    # wait ---------------------------------------------------------------------------------------
    t0=$(now)
    local status="" conclusion="" deadline=$(( $(date +%s) + timeout )) waits=0
    while :; do
        read -r status conclusion < <(gh run view "$run_id" -R "$repo" --json status,conclusion \
            --jq '"\(.status) \(.conclusion // "-")"')
        waits=$((waits + 1))
        [ "$status" = completed ] && break
        if [ "$(date +%s)" -ge "$deadline" ]; then
            echo "bh_gha_validate: run $run_id still $status after ${timeout}s; failing closed" >&2
            return 1
        fi
        sleep "$poll"
    done
    t_wait=$(since "$t0")
    event completed-seen

    # fetch --------------------------------------------------------------------------------------
    t0=$(now)
    gh run download "$run_id" -R "$repo" -p 'verdict-*' -D "$dir/verdicts" || return 1
    t_fetch=$(since "$t0")
    event fetched

    # verify -------------------------------------------------------------------------------------
    t0=$(now)
    local jobs_json="$dir/jobs.json"
    gh api "repos/$repo/actions/runs/$run_id/jobs?per_page=100" >"$jobs_json"
    python3 -I - "$dir/verdicts" "$jobs_json" "$sha" "$tree" "$corr" "$run_id" "$trigger" >"$dir/verify.txt" <<'PY'
import json, pathlib, sys
vdir, jobs_json, sha, tree, corr, run_id, trigger = sys.argv[1:]
verdicts = [json.loads(p.read_text()) for p in sorted(pathlib.Path(vdir).glob("*/verdict.json"))]
jobs = [j for j in json.loads(pathlib.Path(jobs_json).read_text())["jobs"] if j["name"] != "plan"]
problems = []
if len(verdicts) != len(jobs):
    problems.append(f"{len(verdicts)} verdicts for {len(jobs)} key jobs")
for v in verdicts:
    who = v.get("label") or v["key"]
    if v["commit"] != sha:
        problems.append(f"{who}: commit {v['commit']} != {sha}")
    if v["tree"] != tree:
        problems.append(f"{who}: tree {v['tree']} != {tree}")
    if v["run"]["id"] != run_id:
        problems.append(f"{who}: run {v['run']['id']} != {run_id}")
    if trigger == "dispatch" and v.get("corr") != corr:
        problems.append(f"{who}: corr {v.get('corr')} != {corr}")
for v in sorted(verdicts, key=lambda v: v.get("label") or v["key"]):
    print(f"{(v.get('label') or v['key']):28} {v['result']:8} rc={v['rc']:<3} wall={v['wall_s']:>8}s fence={v['fence']['state']}")
print("VERIFY", "OK" if not problems else "FAILED")
for p in problems:
    print("  -", p)
sys.exit(1 if problems else 0)
PY
    local vrc=$?
    cat "$dir/verify.txt"
    t_verify=$(since "$t0")
    event verified

    cat >"$dir/client.json" <<JSON
{"corr": "$corr", "run_id": "$run_id", "commit": "$sha", "tree": "$tree", "trigger": "$trigger",
 "mode": "$mode", "discovered_by": "$discovered_by", "list_polls": $polls, "status_polls": $waits,
 "conclusion": "$conclusion", "verify_rc": $vrc,
 "seconds": {"push": $t_push, "dispatch": $t_dispatch, "discover": $t_discover, "wait": $t_wait,
             "fetch_verdicts": $t_fetch, "verify": $t_verify}}
JSON
    cat "$dir/client.json"
    return "$vrc"
}

bh_gha_validate "$@"
"""

if __name__ == "__main__":
    os.execvp("bash", ["bash", "-c", SCRIPT, os.path.abspath(__file__), *sys.argv[1:]])
