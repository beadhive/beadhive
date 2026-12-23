# GH1: the first signed phase-2 run

> **Status: complete** (bh-dc5ova). Every command below is exact. Overview and limits:
> [VALIDATION-ROUTING.md](../VALIDATION-ROUTING.md).

GH1 is the entry criterion for `gh-actions` phase 2 (trust ADR,
[`remote-verdict-trust-adr.md`](../design/remote-verdict-trust-adr.md) section 8). Until it is
recorded on the implementation molecule, no `work.validation_trust` entry of type `gh-actions`
may leave `mode: off`. GH1 asks for one phase-2 run:

- dispatched on `main` with the two-checkout shape of section 4 (tooling at
  `github.workflow_sha`, the candidate by its `sha` input);
- signed by its `attest` job;
- whose bundle passes the section 5 offline verifier with the production pins;
- and whose verifier rejects the same attestation against another tree.

## What exists

- `.github/workflows/validate-dispatch.yml`: dispatch-only (`workflow_dispatch`). Its inputs are
  `sha` (C), `wrapper` (W), `bead`, `corr` (a lowercase UUID), `backend` (the routing entry's
  name, written into every verdict and collect document), `sign` (default `false`) and `purpose`
  (`gate` or `shadow`, default `gate`). The concurrency group is
  `bh-validate-dispatch-<purpose>-<backend>-<bead>`, so a gate run and a shadow never cancel each
  other. Every job checks out the validator at
  `github.workflow_sha` into `tooling/` and runs every script from there. The candidate is
  checked out by sha into `candidate/` and only tested. The `attest` job writes one
  `remote-attestation-v1` per key
  (`python -m beadhive.bootstrap.remote_attestation_writer attestation`). It signs only when
  `sign` is true. It is the only job with `id-token: write` and `attestations: write`.
- `GhActionsBackend.submit` (push W to `refs/heads/bh/validate/<bead>-<short-sha>`, under the
  effective `ref_base`; `refs/heads/validate/` before bh-am7yv4) and
  `remote_backend_gh.dispatch_main_with_input` (dispatch on `main`, then the run lookup).
- The offline verifier (`KeylessVerifier`, bh-wdeg2j), the trust seam (bh-1f99cy) and the router
  (bh-71xzhx), which dispatches phase 2 inside `bh work submit` and `merge`. There is no
  standalone `bh` verb that dispatches one run, so GH1 uses two small scripts that call the same
  client and verifier the gate does: `scripts/gh1_push_wrapper.py` (step 2) and
  `scripts/gh1_verify.py` (steps 5 and 7).

## The two-checkout proof (done, unsigned)

The workflow cannot run before it is on `origin/main`: a dispatch-only file on no default
branch is never registered (`bh-dv4eo` E7). The isolation was shown first with an unsigned
push-trigger **twin** on one validate ref, which was deleted afterwards:

- C' = the branch tip plus a planted `scripts/validate_runner.py` whose `run` claims a pass
  without running the key; W = C' plus a request for key `docs`; T = W's child carrying the
  branch's own tooling, the twin workflow (`on: push` to that one ref, inputs inlined, no
  `id-token` or `attestations` grant, signing step off) and no `validate.yml`.
- Run <https://github.com/beadhive/beadhive/actions/runs/49194599714> (2026-12-14, green, ref
  deleted): the shard ran the validator's runner (blob `d575ac98`), not the candidate's planted one
  (blob `7041ca88`). The real `docs` key ran and linted 402 files, and the plant's marker never
  printed. The `attest` job wrote `attestation-docs.json` (outcome `pass`, fence `unfenced`,
  unsigned) with validator digest `4711efce…`, which recomputes locally at the twin commit. The
  full record is in the bead notes of bh-rvl3a7.

## GH1 procedure (after the release that puts the workflow on `origin/main`)

1. Check that the workflow is registered on `main`:

   ```sh
   gh workflow view validate-dispatch.yml -R beadhive/beadhive
   ```

2. Push the wrapper W for a candidate C, from a clone that has C and a git identity. It builds W
   (C plus the request file, message `[skip ci]`, so the push starts no phase-1 workflow), checks
   it, pushes exactly one ref and prints the run reference. Record `ref`, `head_sha` (= W) and
   `commit` (= C):

   ```sh
   C="$(git rev-parse HEAD)"; BEAD=bh-6l46wa
   OUT="$(uv run python scripts/gh1_push_wrapper.py --repository beadhive/beadhive \
     --bead "$BEAD" --commit "$C" --key docs)" || exit 1
   printf '%s\n' "$OUT"
   W="$(printf '%s' "$OUT" | jq -r .head_sha)"
   ```

   To rehearse without GitHub, add `--remote /path/to/bare.git`. The ref is pushed under
   `refs/heads/bh/validate/` (the `ref_base` default); `--ref-base refs/heads/<namespace>/`
   names another, under the same hard limits. The push must be within the operator's standing
   push grant, which bh-am7yv4 asks to restate for the new base (it was worded for
   `refs/heads/validate/*`).

3. Dispatch with signing on, and keep the correlation id:

   ```sh
   corr="$(python3 -c 'import uuid; print(uuid.uuid4())')"
   gh workflow run validate-dispatch.yml -R beadhive/beadhive --ref main \
     -f sha="$C" -f wrapper="$W" -f bead="$BEAD" -f corr="$corr" \
     -f backend=gh-actions -f sign=true
   ```

   `dispatch_main_with_input(ref, corr=..., backend="gh-actions", sign=True)` is the same call
   from Python. It returns the run id and `workflow_sha`. Find the run:

   ```sh
   RUN_ID="$(gh run list -R beadhive/beadhive --workflow validate-dispatch.yml \
     --event workflow_dispatch --branch main --limit 1 --json databaseId --jq '.[0].databaseId')"
   ```

4. Wait, then download the attestations and the bundle:

   ```sh
   gh run watch "$RUN_ID" -R beadhive/beadhive --exit-status
   gh run download "$RUN_ID" -R beadhive/beadhive -n attestation -D gh1/
   ```

5. Install the production pins, then verify offline.

   The trusted root is a file you install. Fetch it once, online, and name it by its sha256; the
   pin in config is that digest, and a missing or different file fails every verification:

   ```sh
   gh attestation trusted-root > trusted_root.jsonl
   PIN="$(sha256sum trusted_root.jsonl | cut -d' ' -f1)"
   mkdir -p "${BH_HOME:-$HOME/.beadhive}/validation/trusted-roots"
   install -m 0644 trusted_root.jsonl \
     "${BH_HOME:-$HOME/.beadhive}/validation/trusted-roots/$PIN.jsonl"
   ```

   Set the trust entry for `gh-actions` in the fleet (global) layer. `mode` stays `off`: GH1 is
   the entry criterion for `shadow`, so it must not need it. Every pin is required, and the
   numeric repository id comes from GitHub:

   ```sh
   RID="$(gh api repos/beadhive/beadhive --jq .id)"
   ID="https://github.com/beadhive/beadhive/.github/workflows/validate-dispatch.yml@refs/heads/main"
   bh config set --scope fleet work.validation_trust.gh-actions.type gh-actions
   bh config set --scope fleet work.validation_trust.gh-actions.pins.identity "$ID"
   bh config set --scope fleet work.validation_trust.gh-actions.pins.source_ref refs/heads/main
   bh config set --scope fleet work.validation_trust.gh-actions.pins.repository_id "$RID"
   bh config set --scope fleet work.validation_trust.gh-actions.pins.trusted_root_sha256 "$PIN"
   ```

   Verify the artifacts from step 4 with the production verifier. The first run, with
   `validator_digests` still empty, passes every earlier check and then refuses with
   `validator-digest-unknown`; that refusal is expected (step 6 and the
   [allow-list runbook](validator-digest-allow-list.md) add the digest, and a second run must say
   `verified`):

   ```sh
   TREE="$(git rev-parse "$C^{tree}")"
   CMD_HASH="$(jq -r .cmd_hash gh1/attestation-docs.json)"
   uv run python scripts/gh1_verify.py --entry gh-actions \
     --attestation gh1/attestation-docs.json --bundle gh1/attestation.sigstore.jsonl \
     --tree "$TREE" --key docs --cmd-hash "$CMD_HASH" --repo . --integration-branch main
   ```

   Exit 0 prints `verified: signed at ...` and the validator digest. Exit 1 prints
   `refused: <code>: <detail>`. Exit 2 means the tool could not run (a missing trusted root names
   the path it wanted).

   As a cross-check, GitHub's own CLI can verify the same bundle against the same pins:

   ```sh
   gh attestation verify gh1/attestation-docs.json \
     --bundle gh1/attestation.sigstore.jsonl \
     --custom-trusted-root "${BH_HOME:-$HOME/.beadhive}/validation/trusted-roots/$PIN.jsonl" \
     --repo beadhive/beadhive --cert-identity "$ID" \
     --cert-oidc-issuer https://token.actions.githubusercontent.com \
     --source-ref refs/heads/main --predicate-type https://slsa.dev/provenance/v1 \
     --deny-self-hosted-runners --format json
   ```

6. Recompute the validator digest from local git at the run's `workflow.sha`. It must equal the
   attestation's `validator.digest`:

   ```sh
   WF_SHA="$(jq -r .workflow.sha gh1/attestation-docs.json)"
   uv run python -c "from beadhive.modules.work.application.validator_digest import validator_digest; print(validator_digest('$WF_SHA', workflow='.github/workflows/validate-dispatch.yml').digest)"
   ```

   Then add the digest it printed to the allow-list
   ([runbook](validator-digest-allow-list.md)) and re-run step 5's verify command: it must now
   exit 0.

7. The negative: the verifier must reject the same attestation against another tree. This is the
   same command with `--tree` set to the parent commit's tree; it must exit 1 with a `tree`
   refusal:

   ```sh
   uv run python scripts/gh1_verify.py --entry gh-actions \
     --attestation gh1/attestation-docs.json --bundle gh1/attestation.sigstore.jsonl \
     --tree "$(git rev-parse "$C~1^{tree}")" --key docs --cmd-hash "$CMD_HASH" \
     --repo . --integration-branch main
   echo "exit $?"    # 1, "refused: tree: ..."
   ```

8. Record the run URL, the verifier output (step 5's `verified` and step 7's `refused: tree`) and
   the digest on bh-6l46wa, then delete the validate ref:

   ```sh
   git push origin --delete "bh/validate/<bead>-<short-sha>"
   ```

   The digest stays in `validator_digests`; it is what `shadow` and `accept` verify against. A
   later change to `validate-dispatch.yml` or the validator files changes the digest, so the
   next change needs a new entry (see the allow-list runbook). The next step is
   [enabling `shadow`](validation-shadow.md).

## After GH1: the finish

GH1 is a stage 1 step and says nothing about the exact-tree `finish` (stage 1b). The column
`finish-exact` stays off until the operator lists it in `shadow_at`, and a finish dispatches its
candidate M through the same signed phase-2 workflow (`bead` = the epic, a per-bead concurrency
group, `cancel-in-progress: true`), so the GH1 run above is also the proof that run depends on.
Adding it, the S1-S8 bar, moving it to `accept_at` and the rollback are in the
[finish-exact runbook](finish-exact.md). Any change to `validate-dispatch.yml` or a validator file
changes the digest: [allow-list it](validator-digest-allow-list.md) before the next shadow, or
every `finish-exact` pair is `unverified`.

## Residuals to carry

- A shard reports `fenced` only from the validator's fence proof: the runner from `tooling/`
  runs the key in its own fence and writes the proof outside the candidate's reach (bh-08gx1e).
  A missing or weaker proof is `unfenced`, and an unfenced or mixed attestation is advisory
  under section 7 however it verifies. The validator's fence nests the candidate's own
  bubblewrap legs inside it; rerun GH1 after bh-08gx1e lands to confirm that nesting on a
  hosted runner.
- The validator's fence lays a tmpfs over `/run`, so no host socket under it is reachable from a
  key (bh-08gx1e: through the runner user's session bus, `systemd-run --user` ran a command
  outside the fence that rewrote the proof). On the GH1 rerun, probe from inside a fenced key
  that `/run/user/1001/bus` (the hosted runner user's bus), `/run/user/1001/systemd/private` and
  `/run/dbus/system_bus_socket` are absent, and from the runner itself whether the bus exists at
  all. Record both on the bead: the live test
  (`tests/test_validator_fence.py::test_the_validator_fence_cannot_reach_the_host_users_runtime_sockets`)
  skips where the host has no such socket, which includes a key running inside the fence.
- Candidate code in a shard job holds that job's runtime token, so it can forge its own shard
  verdict or upload artifacts. The attest job re-derives the candidate, the command, the merged
  JUnit digest, the workflow identity and the validator itself, and it refuses any shard that
  does not agree. The candidate still decides its own pass or fail (`bh-qpxui` E10 row 2).
- A fenced key's verdict counts only as the artifact its own shard job bound (bh-m0ze1f). The
  fenced shards run in the `shard` job and the `not-applicable` keys in `shard-unfenced`. Each
  fenced shard writes its verdict artifact's id to its own `verdict_id_<slot>` output, and the
  attest job downloads the fenced verdicts by those ids. So an unfenced job that uploads under a
  fenced key's name gets that key refused. This relies on GitHub merging a matrix job's outputs
  across its legs, with a non-empty value winning. On the first GH1 rerun after the land, check
  the attest job's `bound` step: its `ids=` must list one id per fenced shard, and the
  `--bound` download must take that many artifacts. Then check that no fenced attestation lists
  a problem saying it was not uploaded by its fenced job.
- A sharded key's collect document counts only as the artifact its partition job bound
  (bh-f0r49c). Each partition leg writes the document's id to its own `collect_id_<slot>`
  output, and the attest job downloads the collect documents by those ids, never by the
  `collect-*` name. On the first GH1 rerun after the land, check that the `bound` step's `ids=`
  also lists one id per sharded key, and that no attestation lists a problem saying no collect
  document is bound to its partition job.
- The `attest` and `plan` jobs fetch C and W anonymously (`persist-credentials: false`). That
  works for this public repository. A private one needs an authenticated fetch.
- Phase 2 runs cold: no cache step until a signed seed manifest exists (section 1,
  condition 9).
