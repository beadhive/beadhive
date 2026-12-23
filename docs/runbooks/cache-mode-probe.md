# The cache-mode probe

`validate-dispatch.yml` declares `cache-mode: read` at workflow level (bh-jai6x3), so no job of
a validation run, and in particular no job that runs a candidate's code, holds a cache token that
can save into the default branch's cache scope. Amendment LC of the
[remote-verdict trust ADR](../design/remote-verdict-trust-adr.md) (LC.2) relies on GitHub
refusing that save **server-side**: a candidate holds the job's `ACTIONS_RUNTIME_TOKEN`
(`bh-qpxui` E10 row 2) and can call the cache service directly, so a client setting such as
`SCCACHE_GHA_RW_MODE` proves nothing. GitHub documents the refusal (`cache write denied:`, spike
`bh-64mw8a` E13); this probe is what shows it happens.

**Tested once** (2026-12-21, run `50733598103`, recorded on bh-jai6x3): GitHub accepted the
workflow-level key (`Cache mode: read` in the probe job), the seed entry restored under `read`,
and both the `actions/cache/save` attempt and the direct save were refused at `CreateCacheEntry`
with `cache write denied: token has no writable scopes` (the service answers HTTP 200 with
`ok: false`), leaving no entry. Re-run the probe when the cache action pins or GitHub's cache
service change.

The probe lives in [`.github/probes/cache-mode/`](../../.github/probes/cache-mode/), outside
`.github/workflows/` so it never runs on `main`: `probe-workflow.yml` (three jobs, described in
its header), a JavaScript action (`action.yml`, `index.js`) that runs `cache_write_probe.py` with
the job's own credential, and the script itself (`tests/test_validate_dispatch_cache_mode.py`
covers it with a fake cache service).

It proves four things:

| Check | Pass means |
|---|---|
| workflow-level key | the run starts at all with `cache-mode: read` at workflow level (job-level `none` was already seen accepted, E13), and the probe job's "Set up job" log prints `Cache mode: read` |
| restore still works | the probe job, under `read`, restores the `seed` job's entry by its exact key with validate-dispatch's own `actions/cache/restore` pin, and the nonce matches |
| direct save refused | `cache_write_probe.py save` exits 0: the service refused the save with `cache write denied:` and no entry was finalized; its one-line JSON summary is the `cache-mode-probe-direct-save` artifact |
| no entry created | the `verify` job's listing has neither probe key (the direct save, the `actions/cache/save` attempt) and does have the seed key |

## Before you start

- GitHub Actions must be **cleared for use** by the coordinator. The probe pushes one ref and
  runs one workflow; nothing else.
- Use only a `refs/heads/bh/validate/*` ref, and delete it afterwards with every cache entry it
  made. Change no repository setting, variable, secret, trusted pin, allow-list or fleet config.
- The run writes only into the probe ref's own cache scope: a push run on a non-default branch
  can never save into `main`'s scope.

## Steps

Run from a scratch worktree of the commit that carries this runbook (`$BASE`, usually `main`
once bh-jai6x3 has landed, or the bead branch before). Never from a bead's own worktree.

```sh
REF=refs/heads/bh/validate/cache-mode-probe-bh-jai6x3
REPO="$PWD"                         # the clone you start from
SCRATCH="$(mktemp -d)"
git worktree add --detach "$SCRATCH/probe" "$BASE"
cd "$SCRATCH/probe"
cp .github/probes/cache-mode/probe-workflow.yml .github/workflows/validate.yml
git commit -qam 'chore(probe): cache-mode read probe (bh-jai6x3), throwaway'
git push origin "HEAD:$REF"
```

The push starts the run (the probe file is `validate.yml`'s push trigger narrowed to
`bh/validate/cache-mode-probe-**`). Find and follow it:

```sh
RUN_ID="$(gh run list --branch "${REF#refs/heads/}" --workflow validate.yml --limit 1 \
  --json databaseId --jq '.[0].databaseId')"
gh run watch "$RUN_ID" --exit-status
gh run view "$RUN_ID" --log --job "$(gh run view "$RUN_ID" --json jobs \
  --jq '.jobs[] | select(.name == "probe") | .databaseId')" | grep -E 'Cache mode|cache write denied'
gh run download "$RUN_ID" -n cache-mode-probe-direct-save -D "$SCRATCH/out"
cat "$SCRATCH/out/direct-save.json"
```

A green run is the pass. Record on bh-jai6x3, through a file (never bead text in a
double-quoted shell string): the run id, the probe commit, the `Cache mode: read` log line, and
`direct-save.json` (stage, status and the scrubbed message; it never holds the token).

If the run is red, the job that failed says which check: `probe` step (1) is the restore,
step (3) the direct save (`save got through` is the finding LC.2 must not rely on: record it
and stop), and `verify` the listing.

## Cleanup (always, green or red)

```sh
gh cache delete --all --ref "$REF"
gh cache list --ref "$REF"          # expect nothing
git push origin --delete "$REF"
git -C "$REPO" worktree remove --force "$SCRATCH/probe"
rm -rf "$SCRATCH"
```

Then record the cleanup on the bead: the ref and the entries deleted, the artifact left to its
one-day retention (or `gh api -X DELETE repos/{owner}/{repo}/actions/artifacts/<id>`).

## The validator digest

The workflow-level `cache-mode: read` is a change to `validate-dispatch.yml`, a validator path,
so it rotates the validator digest. Allow-list the new digest from the release tag that carries
it, per the [allow-list runbook](validator-digest-allow-list.md); compute it at that tag, not
from a bead branch.
