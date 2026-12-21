# The seed workflow: the leg cache's signed seed

[`validate-seed.yml`](../../.github/workflows/validate-seed.yml) (bh-17yfzl, molecule
bh-00n4zk) builds the rust key's compile cache from `main`'s own tree, saves it under the legs'
exact key, and has a separate job sign a manifest of it. It is the seeding run that condition 9 of
the [remote-verdict trust ADR](../design/remote-verdict-trust-adr.md) presupposes and Amendment
LC, LC.1, defines:

> Only a run of the seed workflow, dispatched on `refs/heads/main` with no candidate input,
> building the tree it checked out, may produce a seed. Its build job holds no `id-token`; a
> separate signing job that checks out and runs nothing signs a manifest `{cache_key,
> content_digest, tree, toolchain_digest, lock_digest}` under `seed_identity` and the seed
> predicate type. `seed_identity` equal to `identity` stays refused. The seed workflow is the only
> workflow that declares `cache-mode: write`.

A seed counts for nothing on its own. A leg's verified exact-key restore (LC.2) and the verifier
change (LC.3) are other beads of bh-00n4zk; until they land, and until the operator publishes
`seed_identity`, every leg runs cold and records `none`, as before.

## What a run does

| Job | Holds | Does |
|---|---|---|
| `guard` | `contents: read` | Runs only for a dispatch on `main` (every job's `if:` checks the ref and the event). `scripts/validate_seed.py guard` refuses any other ref, any event but `workflow_dispatch`, any input in the event payload, a commit that is not the workflow's own and a workflow file that is not `validate-seed.yml`. |
| `build` (rust-lint, rust-test) | `contents: read`, `actions: read`, `cache-mode: write`; **no `id-token`** | Checks out `main`'s commit as `tooling/` and `candidate/` (the legs' layout, so cargo records the legs' paths), finds the leg that runs the leaf (the legs' own rule), computes that leg's exact key (`validate_runner.py cache-key`). If no entry holds the key yet, it runs that leg exactly as a candidate's run would (`validate_runner.py leg`), refuses a red leg, computes the content digest of the cache paths with the validator's own script (`validate_runner.py content-digest`), saves them under the key, checks the save made exactly that one entry, and uploads the manifest as data. |
| `sign` (lint, test) | `id-token: write`, `attestations: write`; `cache-mode: none` | Checks out nothing, builds nothing, runs nothing from the tree. Downloads the manifest **by the id** the build job bound to its own output, checks its shape, its canonical form and that its `tree` is this run's commit's (through the API, with `gh` and `jq`), and signs it with GitHub's attestation action. |

The attestation: subject name = the cache key, subject digest = `sha256:<content_digest>`,
predicate type `https://beadhive.ai/attestation/validation-seed/v1` (its own, never the verdicts'
SLSA provenance), predicate = the manifest. It is stored in the repository's attestations (found
by the content digest) and uploaded with the manifest as the run's `seed-lint` / `seed-test`
artifacts. `manifest_sha256` is the sha256 of the manifest's canonical bytes (sorted keys, no
whitespace, no trailing newline), which is also the file's sha256.

The **content digest** covers the four cache paths in order (`candidate/target`,
`~/.cargo/registry/index`, `~/.cargo/registry/cache`, `~/.cargo/git/db`): per path, whether it is
absent or a directory, then every entry sorted by relative path, with a regular file's executable
bit, size, mtime in whole seconds and content sha256, a symlink's link text and every directory.
The mtime is content because cargo's freshness reads it. A leg recomputes it with the same
script after a restore (LC.2), so the two sides cannot disagree on the rule.

## Cadence: after each release push

A dispatch on `main` builds GitHub's `main`, so a seed reflects the last **pushed** `main`. With
pushes held until a release, refresh the seed **after each release push**, once `just release`
has pushed the bump commit and its tag:

```sh
gh workflow run validate-seed.yml --ref main
```

Nothing else may dispatch it, and never with an input (it declares none; GitHub refuses one). The
key changes when `Cargo.lock` or the toolchain does, which in practice is the release's bump
commit, so a seed taken at the push matches every candidate until the next local bump; candidates
between a local bump and its push miss the key and run cold, which is valid. A re-dispatch with
an unchanged key finds the entry and builds, saves and signs nothing (an entry is immutable). To
reseed a key, delete its entry first (`gh cache delete <key> --ref refs/heads/main`).

## The operator's config: `seed_identity`

The fleet publish is the operator's. The shape, under the existing `gh-actions` trust entry's
pins:

```yaml
work:
  validation_trust:
    gh-actions:
      pins:
        seed_identity: https://github.com/beadhive/beadhive/.github/workflows/validate-seed.yml@refs/heads/main
```

`bh config validate` refuses a `seed_identity` equal to `pins.identity` (the verdict signer's) or
not ending `@refs/heads/main`. Publish it only after `validate-seed.yml` is on `main` (a release)
and a seed has been shown; an empty value (the default) means only cache `none` qualifies.

**Rollback (LC.5):** stop dispatching the seed workflow, or remove `seed_identity`. Every leg then
runs cold and records `none`.

## The validator digest

`validate_runner.py` gained `content-digest` and two `cache-key` outputs, and it is in the
validator path set, so this change rotates the validator digest. Allow-list the new digest from
the release tag that carries it, per the [allow-list runbook](validator-digest-allow-list.md);
compute it at that tag, not from a bead branch. The seed workflow and `validate_seed.py` are not
in the set: the seed's trust is `seed_identity`, a workflow on `main`.

## The guard probe

The seed workflow cannot be dispatched anywhere until it is on `main`, and **must never be
dispatched on `main` to test it**. Its guards are tested by `tests/test_validate_seed.py` and by
this probe, which runs two copies of it on a throwaway ref and shows both guards refuse them:

| Run | How | Pass means |
|---|---|---|
| push | the copy written over `validate.yml`, whose push trigger covers `bh/validate/**`, narrowed to `bh/validate/seed-guard-probe-**` | the `probe` job is green: `guard`, `build` and `sign` were skipped by the workflow-level guard, the guard script refused the run naming the ref (and the event), and the ref has no cache entry |
| dispatch | the copy written over `shim-fidelity.yml` (a default-branch workflow whose dispatch trigger also takes no input: a dispatch needs the file on the default branch and runs the ref's copy), dispatched with `--ref` the probe ref | the same, with the event right and the ref (and workflow path) wrong |
| input | the same dispatch with an input | GitHub answers HTTP 422 and starts no run; a run it does start must be green like the others, its guard naming the input |

[`.github/probes/validate-seed/make_probe.py`](../../.github/probes/validate-seed/make_probe.py)
writes both copies: every seed job byte for byte, plus
[`probe-job.yml`](../../.github/probes/validate-seed/probe-job.yml). Use only a
`refs/heads/bh/validate/seed-guard-probe-*` ref; change no repository setting, variable, secret,
environment, trusted pin, allow-list or fleet config. Run it from a scratch worktree of the commit
that carries this runbook (`$BASE`), never from a bead's own worktree:

```sh
REF=refs/heads/bh/validate/seed-guard-probe-bh-17yfzl
BRANCH="${REF#refs/heads/}"
REPO="$PWD"
SCRATCH="$(mktemp -d)"
git worktree add --detach "$SCRATCH/probe" "$BASE"
cd "$SCRATCH/probe"
uv run python .github/probes/validate-seed/make_probe.py \
  --push .github/workflows/validate.yml --dispatch .github/workflows/shim-fidelity.yml
git commit -qam 'chore(probe): validate-seed guard probe (bh-17yfzl), throwaway'
git push origin "HEAD:$REF"                      # starts the push run
gh workflow run shim-fidelity.yml --ref "$BRANCH"      # the dispatch run
gh api -X POST "repos/{owner}/{repo}/actions/workflows/shim-fidelity.yml/dispatches" \
  -f ref="$BRANCH" -f "inputs[sha]=$(git rev-parse HEAD)"   # expect HTTP 422
gh run list --branch "$BRANCH" --json databaseId,event,conclusion,name
```

Both runs must conclude `success` (the `probe` job green, every seed job skipped). The probe
job's log prints the guard's refusal reasons (ref, event and workflow names only). Record the run
ids on the bead through a file, never bead text in a double-quoted shell string.

### Cleanup (always, green or red)

```sh
gh cache delete --all --ref "$REF"       # expect none to delete
gh cache list --ref "$REF"               # expect nothing
git push origin --delete "$REF"
git -C "$REPO" worktree remove --force "$SCRATCH/probe"
rm -rf "$SCRATCH"
```
