# Spike `bh-uf4cd` — will the GitHub validate workflow run on Gitea Actions with Gitea's runner?

**Bead:** `bh-uf4cd` · **Seat:** `dev/giteaact` · **Type:** research-only (no product code)
**Feeds decision on:** `bh-9isos` (DECISION: remote attest-key offload), under epic `bh-wjscr`.
**Read by:** the `/bh:replan` that files the `gitea-act` adapter; `bh-c93ba` (the routing ADR),
which needs the workflow deltas, the compatibility matrix and Recommendation items 1-2; and
`bh-buazy` (the trust ADR), which needs the OIDC finding (E8), the patched actions (E3) and
Recommendation item 4. `bh-qpxui` (trust root per backend type) merged before this spike; its
own Gitea finding (its E11) agrees with E8.

Results are **advisory**. The Verdict below is this spike's compatibility finding only. It is
not the epic's GO/NO-GO, which belongs to `bh-9isos`; this spike does not touch that bead.

The GitHub workflow compared against is `bh-q442v`'s probe,
`docs/spikes/artifacts/bh-q442v/gha-probe.yaml`, with its findings in
`docs/spikes/bh-q442v-gh-runner-capability.md`. Both are on the epic container
`wt/bead/epic/bh-wjscr`, merged at `acc990bc3` (`chore(merge): bead bh-q442v`), and were not yet
on `main` when this was written.

**`act_runner` is now `gitea-runner`.** The runner was renamed at its v1.0.0 (2026-05-05): the
repository moved from `gitea.com/gitea/act_runner` to `gitea.com/gitea/runner` (the old URL
redirects) and the binary from `act_runner` to `gitea-runner`. CLI flags, subcommands and config
keys did not change. This doc says "the runner" for it. Versions the claims apply to:

| Component | Version | Released |
|---|---|---|
| Gitea | 28.4.0 (latest stable; the scheme jumped from 1.27.x to 28.0.0 on 2026-09-29) | 2026-11-15 |
| gitea-runner | 6.2.0 (latest); it requires Gitea 1.26.2 or newer | 2026-12-05 |
| Forgejo | 17.0.3 (latest); 15.0.13 on the older line | 2026-12-10 |
| forgejo-runner | 13.3.0 (latest) | 2026-12-01 |

## Question

Can the GitHub validate workflow (`gha-probe.yaml`: 11 attest keys, the `scripts/hermetic.sh`
bubblewrap fence, a pinned toolchain, JUnit uploaded as artifacts) run on an operator's
self-hosted Gitea Actions with Gitea's runner? What would a `gitea-act` backend adapter need?
In particular:

1. **Artifacts.** Which artifact actions work: stock `actions/upload-artifact` /
   `download-artifact` v4 (historically refused as "GHES"), the `christopherhx/gitea-*` forks,
   or v3?
2. **Dispatch.** Does `POST .../actions/workflows/{id}/dispatches` return a run id? Which
   run-status and artifact endpoints exist?
3. **Polling.** How does the runner get work, and how does a caller follow a run?
4. **Labels and privileges.** `runs-on` labels with `docker://` versus `host`, and the
   privileges each gives the bwrap fence.
5. **Cache.** The runner's cache server.
6. **OIDC.** Is it absent, and what does that do to the trust root?
7. **Forgejo.** Briefly, how Forgejo and `forgejo-runner` differ.

What this spike does **not** ask:

- Whether remote walls or costs are competitive (`bh-dv4eo`).
- Whether a remote verdict can count as an attestation, or which trust root each backend gets
  (`bh-qpxui`, `bh-buazy`). This spike reports only the OIDC facts those beads need.
- The epic's GO/NO-GO (`bh-9isos`).
- It runs no attest key, starts no Gitea server, and changes no product code, test, config or
  workflow on `main`.

## Method

**Scope set by the operator (2026-12-13):** desk research plus a local runner probe only. No new
host, and no Gitea server or other container left running. A throwaway local Gitea server
needs the operator's agreement, so none was started; it is a recommended follow-up
(Recommendation, item 6).

**What VERIFIED means here.** A matrix row is **VERIFIED** only when it was run locally with
`gitea-runner exec`, as described below. `exec` runs a workflow **without a Gitea server**. It
plans the jobs itself and serves its own artifact and cache endpoints on this host
(`internal/app/cmd/exec.go:527-574` at v6.2.0). So a VERIFIED row proves the runner side and
the action side: the job container, the fence, the runner's action patch, and the
upload/download protocol against the runner's implementation. It does not prove Gitea's server
side. Everything else is **UNVERIFIED** and cites the source read: upstream docs, the
generated OpenAPI file, or source code at a named tag. A claim read from source code is still
UNVERIFIED.

### Desk research

All retrieved on 2026-12-13.

| Source | What was read |
|---|---|
| [gitea/runner v6.2.0 `README.md`](https://gitea.com/gitea/runner/src/tag/v6.2.0/README.md) | prerequisites (`:7-18`), labels (`:146-174`), Run with docker (`:89-108`), caching and cache service v2 (`:245-298`) |
| [gitea/runner v6.2.0 `docs/host-mode.md`](https://gitea.com/gitea/runner/src/tag/v6.2.0/docs/host-mode.md) | host jobs' workspace, capabilities and process cleanup |
| [gitea/runner v6.2.0 `config.example.yaml`](https://gitea.com/gitea/runner/src/tag/v6.2.0/internal/pkg/config/config.example.yaml) | `runner.timeout` (`:35-38`), fetch interval (`:53-61`), labels (`:131-147`), cache (`:178-241`), `container.privileged` / `options` (`:260-271`) |
| gitea/runner v6.2.0 source (release tarball) | `internal/app/cmd/exec.go`, `act/runner/patch_actions.go`, `internal/app/run/runner.go`, `internal/pkg/config/config.go` |
| [gitea/runner release notes](https://gitea.com/gitea/runner/releases), v0.2.12 to v6.2.0 | rename (v1.0.0), cache v2 + toolkit patch (v3.0.0), `GHESNotSupportedError` fix (v3.3.0), artifacts to Gitea directly (v3.5.0), exec v4 artifact API (v5.2.4), `builtin:checkout` removed (v6.0.0) |
| [Gitea v28.4.0 generated OpenAPI](https://github.com/go-gitea/gitea/blob/v28.4.0/templates/swagger/v1-swagger.generated.json) | every `/repos/{owner}/{repo}/actions/*` path; the same file at v1.24.0, v1.25.0, v1.26.0, v1.27.0 and v28.0.0 to date `return_run_details` |
| Gitea v28.4.0 source (release tarball) | `services/actions/workflow.go`, `services/actions/permission_parser.go`, `modules/setting/actions.go`, `custom/conf/app.example.ini`, `routers/api/actions/artifactsv4.go`, `modules/webhook/type.go`, `modules/actions/github.go`, `services/actions/notifier.go`, `services/actions/notifier_helper.go`, `services/repository/push.go`, `services/mirror/mirror_pull.go` |
| docs.gitea.com (latest; the version picker's newest stable is 28.4.0): [Compared to GitHub Actions](https://docs.gitea.com/usage/actions/comparison/), [Artifacts](https://docs.gitea.com/usage/actions/artifacts/), [Gitea Runner](https://docs.gitea.com/usage/actions/runner/), [FAQ](https://docs.gitea.com/usage/actions/faq/) | documented differences from GitHub, runner levels, label matching |
| forgejo.org docs (latest = v17.0): [runner configuration](https://forgejo.org/docs/latest/admin/actions/configuration/), [advanced features](https://forgejo.org/docs/latest/user/actions/advanced-features/), [reference](https://forgejo.org/docs/latest/user/actions/reference/), [OpenID Connect](https://forgejo.org/docs/latest/user/actions/security-openid-connect/) (also probed at `/docs/v11.0` to `/docs/v17.0`); [Forgejo v17.0.3 OpenAPI](https://codeberg.org/forgejo/forgejo/src/tag/v17.0.3/templates/swagger/v1_json.tmpl) | labels, artifacts, OIDC, dispatch |
| GitHub API | the tags of `actions/upload-artifact`, `download-artifact` and `cache` (for the pins); the branches of `ChristopherHX/gitea-upload-artifact` and `gitea-download-artifact` |

### Local probe

**Files** (in [`artifacts/bh-uf4cd/`](artifacts/bh-uf4cd/)):

| File | Role |
|---|---|
| `gitea-act-probe.yaml` | a trimmed copy of `gha-probe.yaml`. The `fence` job keeps that workflow's fence proof inline, without sudo, sysctl or AppArmor. `artifact-upload` → `artifact-download` round-trips stock v4 and the newest majors; `cache-save` → `cache-restore` tests `actions/cache` |
| `run_exec_probe.py` | the driver: it builds a scratch git repo outside the checkout (the workflow under `.gitea/workflows/`, plus this tree's `scripts/hermetic.sh`, unchanged), enforces the load gate, runs one bounded `exec` per variant, and cleans up by exact id |

**Binary.** `gitea-runner` v6.2.0, `linux-amd64`, from the release assets:

- `gitea-runner-6.2.0-linux-amd64.xz` has sha256 `719db7aeb760b297c23087ebc2cc39270b5f2cbc941cbdcb47451bb12e7808d5`;
- the unpacked binary has sha256 `716b7496e02ab2ae394eeb2e5fe303bea2c69beaa50d00f8472941eea6b1103e`.

Both equal the lines in the release's `checksums.txt`. The detached `checksums.txt.sig` was not
checked, because no signing key is pinned. The binary, the release tarballs and the desk
downloads each went into their own new directory under
`/data/bees/beadhive/scratch-builds/disp-gha/uf4cd/`. The driver lives in this tree, not
there.

**Job image.** `ubuntu:24.04` pinned by digest:
`ubuntu@sha256:168a88cc61bdd95c8f871e3903d4e0a525e340c2b28a70dadd6d1503ecc7c391`, 29.8 MB. The
job installs `bubblewrap` 0.9.0, `curl` and `ca-certificates` with apt, as root in its own
container.

**Host.** The factory:

- Debian 13, kernel `6.12.111+deb13-cloud-amd64`;
- Docker 29.7.1, rootful, with the AppArmor and seccomp security options;
- `kernel.unprivileged_userns_clone=1`; the Ubuntu-only `apparmor_restrict_unprivileged_userns`
  sysctl does not exist on this kernel;
- `bwrap` 0.11.2 on the host. Docker access is through the `docker` group; nothing needed sudo.

**Every run:**

- this command, plus the variant's flags:

  ```sh
  timeout --kill-after=30 600 gitea-runner exec -C <scratch repo> -W .gitea/workflows/ \
    -E workflow_dispatch -j <job>
  ```

- `--container-daemon-socket -`, so job containers never get the host's Docker socket.
  Otherwise `exec` mounts it by default (`exec.go:653`);
- `--artifact-server-path <scratch>`, so the artifact store is inspectable;
- before each variant, the driver read field 2 of `/proc/loadavg` and refused above 12;
- it snapshotted the docker container, network, volume and image ids around the run. Afterwards
  it removed, by exact id, only what was new **and** carried the runner's `GITEA-ACTIONS-TASK-`
  or `gitea-runner-` name. Every run reported nothing else new.

**Variants.** The first column is a variant of `run_exec_probe.py`:

| Variant | `exec` flags | Stands for, on a real runner |
|---|---|---|
| `docker-default` | `--image <ubuntu digest>` | a `docker://` label with the runner's defaults (`container.privileged: false`, no `container.options`) |
| `docker-seccomp-only` / `docker-apparmor-only` / `docker-seccomp-apparmor` | `--container-opts '--security-opt …'` | runner-level `container.options` with one or two of the relaxations |
| `docker-unconfined` | `--container-opts '--security-opt seccomp=unconfined --security-opt apparmor=unconfined --security-opt systempaths=unconfined'` | the same, with all three |
| `docker-privileged` | `--privileged` | `container.privileged: true` |
| `host` | `--image -self-hosted` | a `:host` label |
| `artifacts` / `artifacts-gitea-url` | as `docker-default`; the second adds `--gitea-instance https://gitea.invalid` | the artifact round trip, with the server URL not `github.com` (the "GHES" path) |
| `cache` | as `docker-default` | `actions/cache` against the runner's built-in cache server |

**Runs.** Run 1 debugged the driver. In run 2 the `fence` step died at the first failing
command: the runner runs `shell: bash` as `bash -e -o pipefail` (E2), so the probe now turns
`-e` off. In run 3, `upload-artifact` needed `GITHUB_REPOSITORY`, which `exec` derives from the
origin URL, so the scratch repo got an `owner/repo` origin on the reserved `.invalid` domain.
Run 4 added the least-privilege variants. **Run 5 is the reference run.** It ran the committed
driver and workflow, every variant, at load5 9.5 to 10.4.

The transcripts (one `.log` per variant, plus `summary.json`) are in
`/data/bees/beadhive/scratch-builds/disp-gha/uf4cd/transcripts/run5/`. They are scratch and are
not committed.

**Cleanup.** The evidence is in `…/transcripts/cleanup.log` (2026-12-13T00:39:04Z):

- After each variant the driver removed the runner's per-run Node.js volume,
  `gitea-runner-node-v24.22.3`, by name, which is its id. Container and per-job network teardown
  was done by `exec` itself, and the driver found no container or network left.
- At the end:
  - `docker image rm sha256:168a88cc…` (`Untagged: ubuntu:24.04`, `Deleted: sha256:168a88cc…`);
  - the two directories `exec` creates in the invoking user's home were removed:
    `~/.cache/act` (action clones and the Node.js download) and `~/.cache/actcache` (the cache
    server's database and secret). Both were born during this probe, at 00:31:38Z and 00:28:14Z.
- Afterwards, `docker ps -a --filter name=GITEA-ACTIONS-TASK`,
  `docker network ls --filter name=GITEA-ACTIONS-TASK`, a volume listing for `gitea-runner-*` /
  `GITEA-ACTIONS-TASK*`, `docker images ubuntu` and a process listing for `gitea-runne*` all
  printed nothing.
- No Gitea server, container or runner daemon was started. Nothing was pushed, and no GitHub
  workflow ran.

## Evidence

### E1. The bwrap fence in each execution mode (VERIFIED, run 5)

| Variant | Seccomp / AppArmor / CapEff in the job | Raw `bwrap --unshare-all` | `hermetic.sh` probe | Fence |
|---|---|---|---|---|
| `docker-default` | 2 (filter) / `docker-default (enforce)` / `a80425fb` | rc 1: `No permissions to create new namespace` | rc 1 | **unfenced**, job fails |
| `docker-seccomp-only` | 0 / `docker-default (enforce)` / `a80425fb` | rc 1: `Failed to make / slave: Permission denied` | rc 1 | **unfenced** |
| `docker-apparmor-only` | 2 / `unconfined` / `a80425fb` | rc 1: `No permissions to create new namespace` | rc 1 | **unfenced** |
| `docker-seccomp-apparmor` | 0 / `unconfined` / `a80425fb` | rc 1: `Can't mount proc on /newroot/proc: Operation not permitted` | rc 1 | **unfenced** |
| `docker-unconfined` (all three) | 0 / `unconfined` / `a80425fb` | rc 0 | rc 0, all four checks hold | **fenced** |
| `docker-privileged` | 0 / `unconfined` / `1ffffffffff` (all) | rc 0 | rc 0, all four checks hold | **fenced** |
| `host` | 0 / `unconfined` / `0` | rc 0 | rc 0, all four checks hold | **fenced** |

"All four checks" are those of `bh-q442v`'s `fence.py`, kept in the `fence` job:
`BH_HERMETIC_FENCE=1`; a host-`$HOME` entry is invisible; the checkout's `.git` is read-only; and
`curl https://github.com` fails.

- **A default `docker://` job cannot fence.** Docker's default seccomp profile refuses the user
  namespace. Its AppArmor profile then blocks the mount propagation change. Its masked `/proc`
  paths block the new `/proc` mount. Each relaxation clears one error and exposes the next.
  Of the six proper subsets of the three relaxations, **the three tested ones fail**
  (seccomp-only, apparmor-only, seccomp+apparmor; table above). **The other three**
  (systempaths-only, seccomp+systempaths, apparmor+systempaths) **were not run; that they fail
  is inferred from the error chain**: without unconfined seccomp the namespace is still refused,
  and without unconfined AppArmor the mount propagation change still is. Only all three together
  (`seccomp=unconfined`, `apparmor=unconfined`, `systempaths=unconfined`) was run and fenced.
  `--privileged` also works, but it hands the job every capability.
- **The job cannot ask for these itself (UNVERIFIED, desk; not run with `exec`).** With
  `container.privileged` off, the runner ignores options that could escape the container
  (`--security-opt`, `--device`, `--cap-add`, `--pid`, …) in a workflow's `container.options`.
  In the runner's own `container.options` they keep working (`config.example.yaml:267-268`;
  runner v3.0.0 release note, "Container options that reach the host now require privileged
  mode"). The probe set the relaxations only through `exec --container-opts`, which stands for
  the runner's config; no variant put them in a workflow's `container.options`. If the source
  holds, the fence's privileges are the **runner operator's** decision, made per runner and per
  label, not part of the workflow.
- **Host mode inherits the host's userns policy.** Here, Debian 13 allows unprivileged user
  namespaces, so the fence works with no capability at all (`CapEff 0`).

  On an Ubuntu 24.04 host the same AppArmor restriction `bh-q442v` measured on GitHub's images
  would apply (`bh-q442v` E2). The operator would then need its `sysctl` or the `bwrap` AppArmor
  profile on the runner host. That last point is inferred from `bh-q442v`, not run here.
- **A host job sees the runner user's real `$HOME`.** The probe printed `HOME=/home/bees` and
  `uid=8335`. Outside the fence, a host job has that user's full access. Steps get no ambient
  capabilities: v6.2.0 dropped `CAP_SYS_ADMIN` from host steps (release note), and `CapEff` was
  0. Process cleanup at job end is per `docs/host-mode.md`.
- **The fence must be asserted, not assumed.** Without `bwrap` on `PATH`, `hermetic.sh` runs the
  command **unfenced** and exits 0 after a stderr warning (`scripts/hermetic.sh:54-66`). A
  `docker://` image without `bwrap` would therefore pass a fenced key silently. The probe's
  `fence` job fails unless `FENCE_STATE=fenced`, as `bh-q442v`'s `run_key.py` checks per key.

### E2. Workflow semantics `exec` showed (VERIFIED, run 5)

- `shell: bash` runs as `bash --noprofile --norc -e -o pipefail {0}`, the same as GitHub.
- `actions/checkout` (pinned v4.2.2) is **skipped** by `exec`, which copies the working
  directory into the job instead (`--no-skip-checkout` exists). On a server-backed runner it
  runs. v6.0.0 removed `builtin:checkout` and recommends `actions/checkout` (release note).
- JavaScript actions run on a Node.js 24.22.3 that the runner downloads itself and mounts
  read-only from the docker volume `gitea-runner-node-v24.22.3`. The plain `ubuntu:24.04` image
  needed no Node. Actions are cloned from `github.com` into `~/.cache/act`.
- The job environment carries the CI marker names `ACT`, `ACT_EXEC`, `CI`, `GITEA_ACTIONS` and
  `GITHUB_ACTIONS`. Only the names were printed. `ACT_EXEC` is set by `exec` only
  (`exec.go:565`).

### E3. Artifacts (stock v4 and newer VERIFIED at the runner level; server side UNVERIFIED)

- **Stock v4 and the newest majors work with no fork (VERIFIED, run 5, both artifact
  variants).** In the job, `GITHUB_SERVER_URL` was not `https://github.com` (`server-url=other`).
  That is the path on which `@actions/artifact` throws `GHESNotSupportedError`. Even so:
  - `actions/upload-artifact` v4.6.2 (`ea165f8d`, the `gha-probe.yaml` pin) and v7.0.2
    (`cf430e03`) both uploaded;
  - `actions/download-artifact` v4.3.0 (`d3f86a10`) and v8.0.2 (`9000827c`) both downloaded
    them into a later job (`needs:`) with matching SHA-256 digests;
  - the files compared equal (`ARTIFACT_ROUNDTRIP=ok`).

  The store held the v4 layout: `v4/<run>/<artifact>/{blob,content-type,meta.json}`.
- **Why it works: the runner patches the actions.** Before a job runs, the runner edits its
  copy of each action's bundled JavaScript (`act/runner/patch_actions.go:20-37`):
  - it neuters the `isGhes()` host test in the `@actions` toolkit, which is what makes
    `upload-artifact` refuse on anything but `github.com`;
  - it points the cache client at the runner's cache server.

  The patch is on by default; `runner.patch_actions: false` turns it off, "at the price of the
  artifact actions refusing" (`config.go:95`). It landed in runner v3.0.0 ("so
  `actions/upload-artifact` and `actions/download-artifact` v4.4.0 and newer work as published
  and the `gitea-upload-artifact` fork can be dropped"). v3.3.0 fixed a failed step disabling it.
  Artifact calls go through the cache server, so jobs must reach it (`README.md:296-298`). v3.5.0
  added a direct upload to Gitea when they cannot.

  **Consequence for trust:** an action pinned by SHA does not run byte-identical on Gitea. The
  runner verifies the pinned SHA (v6.1.0) and then runs a patched copy.
- **Gitea server side (UNVERIFIED).** Gitea 28.4.0 serves the v4 artifact protocol at
  `/twirp/github.actions.results.api.v1.ArtifactService`
  (`routers/api/actions/artifactsv4.go:124`) and the v1 to v3 one in `artifacts.go`. Artifacts
  are kept `ARTIFACT_RETENTION_DAYS` (default 90; a workflow may ask for less, down to 1 day;
  `app.example.ini:3085-3088`).
- **`ChristopherHX/gitea-upload-artifact` and `gitea-download-artifact`** still exist on GitHub,
  not archived, last pushed 2026-04-13. They publish **branches only** (`v4`, `v6`, `v7`, and
  `v8` for download), with no tags or releases, so they can be pinned only to a commit SHA of a
  moving branch. Since runner v3.0.0 they are unnecessary. Not run here.
- **v3** (`upload-artifact@v3`) uses the older protocol, which Gitea still serves (`artifacts.go`).
  It is not usable on `github.com`, which retired v3, so it cannot serve a workflow shared by
  both backends. Not run here.

### E4. Dispatch, run status and artifact endpoints (UNVERIFIED, from Gitea 28.4.0's OpenAPI)

| Need | Gitea endpoint (`/api/v1`) | Notes |
|---|---|---|
| dispatch | `POST /repos/{owner}/{repo}/actions/workflows/{workflow_id}/dispatches`, body `{ref, inputs}` | **returns the run id** when called with the query parameter `return_run_details=true`: `200` with `RunDetails {workflow_run_id, run_url, html_url}`. Without it, `204`. Present since **Gitea 1.26.0** (absent in 1.24.0 and 1.25.0, present in 1.26.0, 1.27.0, 28.0.0 and 28.4.0). `workflow_id` is the workflow file name |
| run status | `GET /repos/{o}/{r}/actions/runs/{run}`; also `…/runs/{run}/attempts/{attempt}` | `ActionWorkflowRun` has GitHub's shape (`status`, `conclusion`, `head_sha`, `path`, `run_attempt`, `jobs_url`, `artifacts_url`, …) |
| run list / filter | `GET /repos/{o}/{r}/actions/runs?event=&branch=&status=&actor=&head_sha=`, `GET …/actions/workflows/{workflow_id}/runs` | status values: `requested, pending, queued, in_progress, failure, success, skipped` |
| jobs | `GET …/actions/runs/{run}/jobs`, `GET …/actions/jobs/{job_id}`, `GET …/actions/jobs/{job_id}/logs`, `GET …/actions/runs/{run}/logs` | per-job status and logs |
| artifacts | `GET …/actions/runs/{run}/artifacts`, `GET …/actions/artifacts/{artifact_id}`, `GET …/actions/artifacts/{artifact_id}/zip` | the zip answers **`302` to the blob**, so a client must follow redirects |
| control | `POST …/runs/{run}/cancel`, `…/force-cancel`, `…/rerun`, `…/rerun-failed-jobs`, `…/approve` | |

- **Dispatch reads the workflow from the requested ref.** `DispatchActionWorkflow` resolves the
  ref's commit and loads the workflow content from it
  (`services/actions/workflow.go:99-138`). So a workflow that exists only on a scratch branch can
  be dispatched. `bh-q442v` needed a `push:` trigger instead, because GitHub's `workflow_dispatch`
  only finds files on the default branch. The workflow must declare `on: workflow_dispatch`
  (`:151-156`).
- **The workflow directory is chosen per commit: the first entry of `WORKFLOW_DIRS` that exists
  in that commit's tree.** The default list is `.gitea/workflows`, then `.github/workflows`
  (`modules/setting/actions.go:52`, `app.example.ini:3101-3103`; the per-commit lookup is
  `ListWorkflows` in `modules/actions/workflows.go:75-93`). Consequences:
  - A commit with no `.gitea/workflows/` has its `.github/workflows` read, including
    `release.yml` (on `v*` tags), and Gitea would try to run it.
  - A commit with a `.gitea/workflows/` has `.github/` ignored. That protects **only the commits
    that contain the directory**.
  - So if the adapter keeps `.gitea/workflows/validate.yaml` only on `validate/*` refs, then
    `main` and the `v*` tags on a Gitea mirror still have no `.gitea/workflows/`, and pushing
    them would run `.github/workflows/release.yml` and its siblings. That fails open.
  - **Each ref is read at its own commit, not at `main`.** Every pushed tag fires its own push
    notification (`services/repository/push.go:97-136`). A `push` event reads workflows from the
    pushed ref's commit; only the events `IsDefaultBranchWorkflow` names fall back to the
    default branch (`services/actions/notifier_helper.go:155-176`,
    `modules/actions/github.go:29`), and `push` is not one of them. A pull mirror goes the same
    way: it fetches with `--tags` (`services/mirror/mirror_pull.go:124-130`) and sends each new
    ref as a push (`mirror_pull.go:333-353`, `services/actions/notifier.go:618-643`). This repo
    has 144 `v*` tags today, none of which contains `.gitea/workflows/`; a Gitea repository
    receiving them with Actions on would run `release.yml` once per tag.
  - **Mitigations that work on their own.** The instance sets
    `WORKFLOW_DIRS = .gitea/workflows`, dropping `.github/workflows` from the list
    (`app.example.ini:3101-3103`), so a commit without `.gitea/workflows/` runs nothing; this
    is instance-wide. Or Actions stays disabled on the mirror for good (last item below).
  - Landing `.gitea/workflows/` on `main` protects **only the commits and tags made after it
    lands**. The existing tags and older branches still lack it. Pair it with one of: the
    `WORKFLOW_DIRS` setting above; Actions kept disabled on that Gitea repository until the
    existing refs are already in it (*my inference from the code above*: enabling Actions later
    does not replay their push events; not run); or old tags and branches left out of it, which
    needs a push-fed repository, because a pull mirror fetches every tag.
  - Keeping Actions disabled on the mirror for good means the validate runs happen in **a
    different Gitea repository** than the mirror: one with Actions on that
    receives only refs that carry `.gitea/workflows/`. The adapter's `{owner}/{repo}` names
    that repository, not the mirror.
- **Scoped workflows are a separate path.** Gitea 28.4.0 also reads `SCOPED_WORKFLOW_DIRS`
  (default `.gitea/scoped_workflows`, `modules/setting/actions.go:53`) in source repositories
  configured at user, organization or instance level
  (`routers/web/shared/actions/scoped_workflows.go`). The dispatch endpoint takes
  `scoped_workflow_source_repo_id` to run one (`routers/api/v1/repo/action.go:1158-1160`); left
  absent or 0, the dispatch is repo-level, which is what the adapter wants. Not needed here;
  noted so the adapter does not set it by accident.

### E5. Polling (UNVERIFIED)

- **Runner to Gitea.** The runner only dials out. It polls Gitea for a task every
  `fetch_interval` (default 2 s), backing off while idle to `fetch_interval_max` (default 5 s),
  with each fetch capped at 60 s (`config.example.yaml:53-61`). Gitea needs no inbound route to
  the runner.
- **Caller to Gitea.** Poll `GET …/actions/runs/{run}` (E4) with the id that dispatch returned.
  Alternatively, Gitea can push `workflow_run` and `workflow_job` webhooks
  (`modules/webhook/type.go:41-42`).
- **Server-side limits that bite long keys.** A task running longer than
  `ENDLESS_TASK_TIMEOUT` (default **3 h**) is stopped. One that stops updating for
  `ZOMBIE_TASK_TIMEOUT` (default 10 min) is stopped too (`app.example.ini:3093-3096`). The
  runner's own `runner.timeout` also defaults to 3 h (`config.example.yaml:35-38`).

### E6. Labels (docker vs host VERIFIED; label syntax and matching UNVERIFIED)

- **Syntax** is `<name>[:<schema>[:<args>]]`, with schema `docker://<image>`,
  `kubernetes://<image>` or `host` (the default). An example from the README is
  `ubuntu-latest:docker://docker.gitea.com/runner-images:ubuntu-latest,macos:host`
  (`README.md:146-164`). New runners register with `ubuntu-latest`, `ubuntu-26.04`,
  `ubuntu-24.04` and `ubuntu-22.04` mapped to `docker.gitea.com/runner-images` tags
  (`config.example.yaml:136-140`).
  - Labels come from `daemon --labels` / `GITEA_RUNNER_LABELS`, then `runner.labels`, then the
    `.runner` file, and are re-sent to Gitea on every start (`README.md:166-174`).
  - A job matching no label runs in `runner.default_image`, or on the host when Docker is
    unavailable (`README.md:162`).
  - `runs-on: [a, b]` needs a runner with all of the labels, and the first one decides how the
    job runs (docs FAQ).
- **`exec` does not test label matching.** It sends every job to `--image`
  (`exec.go:456-458`), so the matching rules above are desk claims only. What `exec` did show
  is the behaviour behind each schema: `docker://` and `host` (E1).

### E7. Cache (VERIFIED at the runner level)

- **`actions/cache` works (VERIFIED, run 5).** `actions/cache/save` and `actions/cache/restore`
  v4.3.0 (`0057852b`) round-tripped a directory between two jobs through `exec`'s built-in cache
  server (`cache-hit=true`, `CACHE_ROUNDTRIP=ok`).
- **The server side (UNVERIFIED, desk).**
  - Each runner runs its own cache server by default. A shared one is
    `gitea-runner cache-server` with an `external_secret`. An S3-compatible bucket also works
    without a server (`README.md:245-298`).
  - Eviction is after `cache.retention` (default 168 h), with an LRU over
    `cache.repo_size_limit` (default 10 GB per repository).
  - Caches restore from the job's ref, its pull request's base, and the default branch, as on
    GitHub. Since v6.2.0, only the job that reserved an entry can upload it, and saved entries
    cannot be overwritten (release note).
- **`exec` also writes outside its scratch.** Its cache server keeps a database and a secret in
  `~/.cache/actcache` (removed after the probe, Method).

### E8. OIDC is absent in released Gitea (UNVERIFIED: read from source, not run)

- **Released Gitea (≤ 28.4.0) has no Actions ID-token issuer.** 28.4.0's permission parser lists
  `id-token` among "Scopes github supports but gitea does not" and ignores it
  (`services/actions/permission_parser.go:116-120`). No Go file in the 28.4.0 tree mentions
  `actions_id_token`, the task-context key the runner reads. The docs' comparison page says the
  same: "GitHub-only scopes like statuses, checks, deployments, **id-token**, … are not
  supported".
- **Gitea `main` has one, unreleased.** Actions OIDC workload identity landed on `main` on
  2026-10-18 (`go-gitea/gitea@a4908d4af4`, PR #39052). The compare of `main` against `v28.4.0`
  is `diverged`, so 28.4.0 does not contain it; it is expected in a later release. This agrees
  with `bh-qpxui`'s E11 (`docs/spikes/bh-qpxui-remote-verdict-signing.md`, on the epic
  container), which read the same commit. Not read or run here beyond that.
- **The runner is already ready.** It exports `ACTIONS_ID_TOKEN_REQUEST_URL` / `_TOKEN` whenever
  Gitea sends `actions_id_token_request_*` in the task context
  (`internal/app/run/runner.go:545-548`, since v0.2.12). Released Gitea never does. Once a
  release carries the `main` issuer, nothing should be needed on the runner side.
- **Public Sigstore trusts no Gitea issuer.** Fulcio's public-good identity config lists GitHub's
  `https://token.actions.githubusercontent.com` but no Gitea issuer (per `bh-qpxui` E11, which
  read `sigstore/fulcio@47982a1e6b`; not re-read here). An operator's private Gitea would not be
  added, so even a released Gitea issuer does not give public keyless signing.
- **Effect on the trust root.** This is input for `bh-buazy`; nothing is decided here.
  - A job on released Gitea cannot get an OIDC identity token. So there is no keyless Sigstore
    signing and no GitHub-style artifact attestation, which need an OIDC issuer the signer
    trusts. A future Gitea issuer could be verified by the factory's own service, but not by
    public Fulcio.
  - A `gitea-act` verdict therefore cannot use the trust root a `gh-actions` one could. It needs
    either a key the operator provisions to the runner, or verification by the factory over
    the authenticated Gitea API. `bh-qpxui`'s trust-root table (`gitea-act` row) governs the
    choice: an operator signing service holding the key off the runners is preferred; a
    runner-held key is a weaker fallback, only on a dedicated signing-only label, and advisory
    only (Recommendation item 4).
  - In the second case the trust is in the operator's own Gitea instance and runner host, both
    self-hosted. The binding is `head_sha` and `path` on the run (E4), plus the run's workflow
    commit.
  - Either way, E3's patched actions mean the code that ran is not byte-identical to the pinned
    action. *My assessment.*

### E9. Forgejo and forgejo-runner, briefly (UNVERIFIED)

Forgejo is a hard fork of Gitea. It has its own runner, forked from an earlier act_runner. The
differences that matter here:

| Topic | Gitea 28.4.0 + gitea-runner 6.2.0 | Forgejo 17.0 + forgejo-runner 13.3 |
|---|---|---|
| Labels | `docker://`, `kubernetes://`, `host` | `docker://`, `lxc://` (LXC containers that can nest Docker, LXC or KVM), `host` ([configuration](https://forgejo.org/docs/latest/admin/actions/configuration/)) |
| Stock artifact v4 | works, through the runner's toolkit patch (E3) | docs: "you must use v3 or patched v4", meaning the mirrors at `code.forgejo.org/actions/upload-artifact` / `download-artifact` ([advanced features](https://forgejo.org/docs/latest/user/actions/advanced-features/)) |
| Dispatch returns the run | query `return_run_details=true` → `200 {workflow_run_id, run_url, html_url}` | body field `return_run_info: true` → `201 {id, run_number, jobs}`; path `…/workflows/{workflowfilename}/dispatches` (v17.0.3 OpenAPI) |
| Run and artifact API | `/actions/runs/{run}`, `…/jobs`, `…/artifacts`, `/actions/artifacts/{id}/zip` (302) | the same shape: `/actions/runs/{run_id}`, `…/jobs`, `…/artifacts`, `/actions/artifacts/{id}/zip` (200) |
| OIDC | **none** in released Gitea (≤ 28.4.0); on `main`, unreleased (E8) | **yes**: `enable-openid-connect: true` at workflow or job level gives `ACTIONS_ID_TOKEN_REQUEST_URL` / `_TOKEN`, not for fork pull requests. The OIDC page exists from the `v15.0` docs onwards (404 at `v11.0` to `v14.0`) |
| Workflow directory | `.gitea/workflows`, then `.github/workflows` | `.forgejo/workflows` (admin guide) |
| Default actions source | `github.com` (`DEFAULT_ACTIONS_URL = github`) | `https://data.forgejo.org` in the admin guide's `DEFAULT_ACTIONS_URL` example |

A Forgejo issuer would still have to be trusted by whatever verifies a signature. Public
Sigstore (Fulcio) lists no Forgejo or Codeberg issuer either (per `bh-qpxui` E11; not re-read
here). For the trust root itself, see Recommendation item 4.

## Compatibility matrix

Gitea 28.4.0 with gitea-runner 6.2.0, against `gha-probe.yaml`. VERIFIED = run locally with
`gitea-runner exec` (Method); "runner level" means without a Gitea server.

| Row | Status | Finding |
|---|---|---|
| **Artifacts**: stock `upload-artifact` / `download-artifact` v4 | **VERIFIED** (runner level, run 5) | v4.6.2 / v4.3.0 and v7.0.2 / v8.0.2 round-trip with equal digests, on the "GHES" path, through the runner's toolkit patch. No fork is needed (E3) |
| **Artifacts**: Gitea server storage and REST download | UNVERIFIED | v4 protocol served at `artifactsv4.go:124`; `GET …/artifacts/{id}/zip` returns 302 (E3, E4) |
| **Artifacts**: `christopherhx/gitea-*` forks, v3 | UNVERIFIED | the forks are branch-only (no tags) and unnecessary since runner v3.0.0; v3 is unusable on `github.com` (E3) |
| **Dispatch** | UNVERIFIED | `POST …/workflows/{file}/dispatches?return_run_details=true` returns `workflow_run_id` (Gitea ≥ 1.26.0); the workflow is read from the dispatched ref (E4) |
| **Polling** (run status) | UNVERIFIED | `GET …/actions/runs/{run}`, `…/jobs`, `…/artifacts`; or `workflow_run` / `workflow_job` webhooks; the 3 h `ENDLESS_TASK_TIMEOUT` (E4, E5) |
| **Polling** (runner to Gitea) | UNVERIFIED | outbound-only fetch every 2 to 5 s (E5) |
| **Labels**: `docker://` vs `host` execution | **VERIFIED** (run 5) | `docker://` = a fresh root container with Docker's default confinement; `host` = the runner user on the host with its real `$HOME` (E1) |
| **Labels**: syntax and `runs-on` matching | UNVERIFIED | `<name>[:docker://<image>\|:host\|:kubernetes://<image>]`; `exec` ignores `runs-on` (E6) |
| **Privileges**: bwrap fence, `docker://` default | **VERIFIED** (run 5) | **unfenced**: `bwrap` cannot create the user namespace (E1) |
| **Privileges**: bwrap fence, `docker://` relaxed | **VERIFIED** (run 5), except as noted | **fenced** with all of seccomp, AppArmor and systempaths unconfined, or with `--privileged`. The three tested subsets fail (seccomp-only, apparmor-only, seccomp+apparmor); the other three are inferred from the error chain, not run. UNVERIFIED (desk): a workflow cannot request the relaxations itself, only runner-level `container.options` can (`config.example.yaml:267-268`, runner v3.0.0 release note) (E1) |
| **Privileges**: bwrap fence, `host` | **VERIFIED** (run 5, Debian 13 host) | **fenced** with no capability, where the host allows unprivileged userns; on Ubuntu 24.04 hosts, inferred to need the operator's sysctl or AppArmor profile, as in `bh-q442v` (E1) |
| **Cache**: `actions/cache` | **VERIFIED** (runner level, run 5) | save → restore across jobs with `cache-hit=true` (E7) |
| **Cache**: shared / external cache server, eviction | UNVERIFIED | `gitea-runner cache-server` + secret, or S3; 168 h retention, 10 GB per repository (E7) |
| **OIDC** | UNVERIFIED (source read) | **absent** in released Gitea (≤ 28.4.0): `id-token` is ignored and the server never sends `actions_id_token_*`. On Gitea `main` since 2026-10-18 (`a4908d4af4`), unreleased; the runner already forwards it. Public Fulcio trusts no Gitea issuer, so no public keyless signing on this backend either way (E8) |

## Workflow deltas versus `gha-probe.yaml`

What a Gitea validate workflow, and its runner, must change relative to `bh-q442v`'s
`gha-probe.yaml`. "Runner config" means operator configuration, not the workflow file.

1. **File location: `.gitea/workflows/`.** For each commit, Gitea uses the first of
   `.gitea/workflows` and `.github/workflows` that exists in that commit (E4). Placing the
   workflow there stops Gitea from running `.github/workflows/release.yml` and its siblings
   **only on commits that contain `.gitea/workflows/`**. If the directory lives only on
   `validate/*` refs, `main` and `v*` tags on a Gitea mirror would still run `release.yml`.
   Each pushed or mirrored ref is read at its own commit, so this includes the 144 existing
   `v*` tags (E4). Setting the instance's `WORKFLOW_DIRS = .gitea/workflows` closes it on its
   own. Landing `.gitea/workflows/` on `main` protects only commits and tags made after it
   lands, so it must be combined with that setting, with Actions kept disabled until the
   existing refs are in the repository (inferred, not run), or with old tags left out of it.
   Keeping Actions disabled on the mirror for good means validating in a separate Gitea
   repository (Recommendation item 5).
2. **Trigger: `on: workflow_dispatch` with inputs** (for example the tree SHA and the key
   list), instead of `push: branches: [spike/gha-probe]`. Gitea dispatches from any ref, and the
   adapter gets the run id from `return_run_details=true` (E4).
3. **`runs-on`.** Replace `ubuntu-24.04` / `ubuntu-24.04-arm` with an operator label dedicated to
   validation (for example `bh-validate`). The runner maps it to a digest-pinned image or to
   `host`. Do not rely on the default `ubuntu-*` labels: they map to
   `docker.gitea.com/runner-images` tags, not to GitHub's images. Keep the arm64 rows only if the
   operator registers an arm64 runner (E6).
4. **Fence enablement moves out of the workflow.** `fence.py sysctl` (`sudo sysctl` /
   AppArmor) has no equivalent a `docker://` job may run.
   - Either the runner config sets `container.options: --security-opt seccomp=unconfined
     --security-opt apparmor=unconfined --security-opt systempaths=unconfined`, the least
     found to work, or `container.privileged: true`;
   - or the label is `:host` on a dedicated host that allows unprivileged user namespaces.

   The workflow keeps a step that **fails unless `FENCE_STATE=fenced`** (E1). This is interim,
   like `bh-q442v`'s: the bwrap fence is due to be retired for container isolation.
5. **No `sudo` in container jobs.** `install_toolchain.py` (`sudo install …`, `sudo npm`),
   `pin_git.py` (`sudo apt-get`, `sudo make install`) and `fence.py` (`sudo apt-get`) call
   `sudo`. The `ubuntu:24.04` job image has none, and a `docker://` job already runs as root.
   Prefer a **prebuilt, digest-pinned job image** carrying `bwrap`, `bd`, `dolt`, `uv`, `just`,
   `osv-scanner`, `markdownlint-cli2`, `cargo-deny`, git 2.55.0, Python 3.12 and rustup.

   That is unlike `bh-q442v`'s finding that an image is optional on GitHub. GitHub's hosted image
   preinstalls what Gitea's does not, and the operator chooses the Gitea image anyway. Installing
   in every job also costs the git source build each time (`bh-q442v` E8).
6. **Actions source.** `uses: actions/checkout@<sha>`, `upload-artifact` and `cache` resolve
   against `github.com` unless the instance sets `DEFAULT_ACTIONS_URL = self` or the runner sets
   `runner.action_replacements` to a mirror (`README.md:306-319`). Keep the SHA pins, and keep
   the runner's default `patch_actions: true`, or the artifact actions refuse (E3).
7. **Artifact upload: no change** to the `actions/upload-artifact@ea165f8d… # v4.6.2` step. Jobs
   must reach the runner's cache server, so leave `container.network` empty or user-defined, not
   `bridge` (runner v4.0.0 release note). The adapter downloads with
   `GET …/artifacts/{id}/zip`, following the 302 (E4).
8. **Key environment.** The runner sets `GITHUB_ACTIONS`, `CI`, `GITEA_ACTIONS`, `ACT` and
   `ACT_EXEC` (E2). Keep `run_key.py`'s removal of `GITHUB_ACTIONS` and `CI` (`bh-q442v` E5a).
   Removing `GITEA_ACTIONS` and `ACT` as well matches the factory, which sets none of them.
9. **Timeouts.** `timeout-minutes: 340` exceeds Gitea's 3 h `ENDLESS_TASK_TIMEOUT` and the
   runner's 3 h `runner.timeout` (E5). Either keep every key job under 3 h (at 4 CPUs,
   integration took 31-38 min, `bh-q442v` E4), or raise both settings on the instance and the
   runner.
10. **`permissions:`.** `contents: read` is honoured and clamps `GITEA_TOKEN` (docs comparison).
    Do not add `id-token: write`: released Gitea (≤ 28.4.0) ignores it (E8). A signing step
    that needs OIDC has no equivalent on released Gitea, and none through public Fulcio even
    after Gitea's issuer ships (E8).
11. **Caching the toolchain and uv.** `actions/cache` works (E7). It is per runner unless the
    operator sets up an external cache server or S3. A long-lived host-mode runner could keep a
    warm `UV_CACHE_DIR` instead, but that is shared state across jobs, which the fence exists to
    distrust.
12. **Unchanged, as far as checked:** `persist-credentials: false`, `fail-fast: false` matrices,
    `if: always()`, `$GITHUB_ENV` (fixed in runner v6.0.1), `${{ runner.temp }}`, and
    `TMPDIR=/tmp/...` (container `/tmp` is the container's disk). Only `shell: bash` semantics
    and `needs:` were run here (E2, E3).

## Verdict — **GO** (compatibility, advisory)

This is the **compatibility finding only**. It is **advisory** and **not the epic's GO/NO-GO**,
which belongs to `bh-9isos`; this spike does not touch that bead.

The GitHub validate workflow can run on Gitea 28.4.0 with gitea-runner 6.2.0, given the deltas
above. They are workflow-file edits plus runner configuration, and none needs a change to the
product. The two points that looked like blockers are not:

- **Stock artifact actions** work unmodified through the runner's toolkit patch, verified for
  v4 and the newest majors.
- **The bwrap fence works** under a runner whose operator grants the three relaxations, or
  privileged mode, to a `docker://` label, or under a `:host` label on a host that allows
  unprivileged user namespaces. All three paths were verified.

The REST surface an adapter needs is all present in the 28.4.0 API, including a dispatch that
returns the run id (Gitea ≥ 1.26.0).

Two caveats bound this GO:

1. The server-side rows (dispatch, run polling, server artifact storage and download, label
   matching) are UNVERIFIED. They come from the OpenAPI file and source, because no Gitea server
   was started.
2. **Released Gitea (≤ 28.4.0) has no Actions OIDC**, and public Fulcio trusts no Gitea issuer,
   so a `gitea-act` verdict cannot share the `gh-actions` trust root (E8). Gitea `main` has an
   issuer, unreleased.

## Recommendation

For the replan that files the `gitea-act` adapter, for `bh-c93ba` (items 1-2) and for `bh-buazy`
(item 4). This spike files nothing.

1. **Adapter contract.**
   - Dispatch with `POST /api/v1/repos/{o}/{r}/actions/workflows/{file}/dispatches?return_run_details=true`
     and read `workflow_run_id`. Require Gitea ≥ 1.26.0, or 1.26.2 for runner v6.
   - Poll `GET …/actions/runs/{id}` until `status` is terminal, then list
     `…/runs/{id}/artifacts` and fetch `…/artifacts/{aid}/zip`, following the redirect.
   - Bind the verdict to the run's `head_sha` and `path`.
   - For Forgejo, the same flow uses `return_run_info` in the body and `201 {id}`. Make it a
     variant of the same adapter, not a second adapter.
2. **Runner profile for validation** (operator configuration; the operator decides):
   - a dedicated runner with one label, for example `bh-validate`, mapped to a digest-pinned
     toolchain image;
   - `container.options` with the three `--security-opt` relaxations rather than
     `container.privileged`, which also grants every capability;
   - the Docker socket not given to jobs;
   - `container.network` left default;
   - `runner.timeout` and the instance's `ENDLESS_TASK_TIMEOUT` sized to the longest key.

   A `:host` label is the alternative, but only on a dedicated VM and as a dedicated user. A host
   job sees that user's real `$HOME` and has its full access outside the fence (E1). Never use
   the factory's own user.
3. **Fence direction.** For the planned replacement of the bwrap fence (operator direction,
   2026-12-12; `bh-6wwwg3`): on Gitea, each `docker://` job is already a fresh container.
   - Container isolation could be the job container itself, *if* the runner config gives it what
     the fence's four checks demand: no host `$HOME`, a read-only `.git`, no network for the key
     step, and no Docker socket.
   - The no-network check conflicts with the job's need to reach the cache and artifact servers.
     So it would have to be applied per step, not per container.

   Worth a look when that molecule designs its Gitea proof. *My suggestion*, not measured.
4. **Trust (`bh-buazy`).** Plan the `gitea-act` trust root without OIDC on released Gitea
   (≤ 28.4.0): either a runner-provisioned signing key, or the factory verifying over the
   authenticated Gitea API against a self-hosted instance. This defers to the `gitea-act` row
   of `bh-qpxui`'s trust-root table (its Recommendation): an operator signing service that holds
   the key off the runners is preferred; a runner-held key is a weaker fallback, only on a
   dedicated signing-only runner label, and advisory only. Account for the runner patching
   pinned actions (E3). If OIDC-based signing is required on a self-hosted backend, Forgejo
   (≥ v15 docs) has an ID-token issuer today, and Gitea's is on `main` but unreleased (E8, E9).
   Neither is trusted by public Fulcio, so either issuer would be verified by the factory's own
   service, not by public keyless signing.
5. **The workflow file.** Ship it as `.gitea/workflows/validate.yaml` with the deltas above.
   Gitea picks the workflow directory per commit, so `.gitea/workflows/` protects only commits
   that contain it (E4). If the adapter keeps the file only on `validate/*` refs, `main` and the
   `v*` tags on a Gitea mirror would still run `.github/workflows/release.yml`, once per tag:
   each pushed or mirrored ref is read at its own commit, not at `main` (E4). Before a Gitea
   repository holding this repo's history enables Actions, do one of:
   - set the instance's `WORKFLOW_DIRS = .gitea/workflows` (`app.example.ini:3101-3103`);
     this closes it on its own, for every ref;
   - land `.gitea/workflows/` on `main`, which protects only commits and tags made after it
     lands, **and** cover the 144 existing `v*` tags and older branches with one of: the
     `WORKFLOW_DIRS` setting; Actions kept disabled until those refs are already in the
     repository (inferred, not run); or old tags and branches left out of it (a push-fed
     repository; a pull mirror fetches every tag);
   - or keep Actions disabled on the mirror for good, and run validation in a **separate Gitea
     repository** with Actions on that receives only refs carrying `.gitea/workflows/`. The
     adapter then dispatches to that repository, not to the mirror.
6. **Recommended follow-up: a server-backed lab, which needs the operator's agreement.** One
   throwaway Gitea 28.4.0 container plus one runner registration, bounded and on a host with
   memory to spare, to turn the UNVERIFIED rows into VERIFIED ones:
   - dispatch with `return_run_details`;
   - run polling to a terminal status;
   - server-side artifact storage and the `zip` 302;
   - `runs-on` label matching;
   - `ENDLESS_TASK_TIMEOUT`.

   `run_exec_probe.py` and `gitea-act-probe.yaml` carry over, except that its `fence` job needs a
   runner label per variant. Run the runner, and any `exec`, under a **planted temporary
   `HOME`** holding only a dummy entry, so the fence's host-`$HOME` check and the scratch logs
   never touch or print a real home directory's contents (this probe's host-mode log printed the
   first entry of the real one). Not started here, by the operator's scope.
