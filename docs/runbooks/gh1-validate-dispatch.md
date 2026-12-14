# GH1: the first signed phase-2 run (stub)

> **Status: stub** (bh-rvl3a7). Written for the docs-and-runbooks bead of the GitHub Actions
> stage 1 molecule (bh-6l46wa) to finish. The commands below are exact. Every gap left for
> that bead is marked `TODO(report)`.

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
  name) and `sign` (default `false`). Every job checks out the validator at
  `github.workflow_sha` into `tooling/` and runs every script from there. The candidate is
  checked out by sha into `candidate/` and only tested. The `attest` job writes one
  `remote-attestation-v1` per key
  (`python -m beadhive.bootstrap.remote_attestation_writer attestation`). It signs only when
  `sign` is true. It is the only job with `id-token: write` and `attestations: write`.
- `GhActionsBackend.submit` (push W to `refs/heads/validate/<bead>-<short-sha>`) and
  `remote_backend_gh.dispatch_main_with_input` (dispatch on `main`, then the run lookup).
- Not yet: the offline verifier (bh-wdeg2j), the trust seam (bh-1f99cy), a `bh` verb that
  drives a phase-2 dispatch (`TODO(report)`: name it once the router lands, bh-71xzhx).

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

2. Push the wrapper for a candidate C. `TODO(report)`: replace with the `bh` verb. Until then
   the client is `GhActionsBackend.submit`, which prints nothing. Record its `RunRef` (`ref`,
   `head_sha` = W, `commit` = C).

3. Dispatch with signing on, and keep the correlation id:

   ```sh
   corr="$(python3 -c 'import uuid; print(uuid.uuid4())')"
   gh workflow run validate-dispatch.yml -R beadhive/beadhive --ref main \
     -f sha="$C" -f wrapper="$W" -f bead="$BEAD" -f corr="$corr" \
     -f backend=gh-actions -f sign=true
   ```

   `dispatch_main_with_input(ref, corr=..., backend="gh-actions", sign=True)` is the same call
   from Python. It returns the run id and `workflow_sha`.

4. Wait, then download the attestations and the bundle:

   ```sh
   gh run watch "$RUN_ID" -R beadhive/beadhive --exit-status
   gh run download "$RUN_ID" -R beadhive/beadhive -n attestation -D gh1/
   ```

5. Verify offline with the production pins (trust ADR section 5):

   ```sh
   gh attestation verify gh1/attestation-<key>.json \
     --bundle gh1/attestation.sigstore.jsonl \
     --custom-trusted-root trusted_root.jsonl \
     --repo beadhive/beadhive \
     --cert-identity https://github.com/beadhive/beadhive/.github/workflows/validate-dispatch.yml@refs/heads/main \
     --cert-oidc-issuer https://token.actions.githubusercontent.com \
     --source-ref refs/heads/main \
     --predicate-type https://slsa.dev/provenance/v1 \
     --deny-self-hosted-runners --format json
   ```

   `TODO(report)`: name where the pinned `trusted_root.jsonl` and its sha256 come from
   (`pins.trusted_root_sha256`), and replace this step with the bh-wdeg2j verifier once it lands.

6. Recompute the validator digest from local git at the run's `workflow.sha`. It must equal the
   attestation's `validator.digest`:

   ```sh
   uv run python -c "from beadhive.modules.work.application.validator_digest import validator_digest; print(validator_digest('$WORKFLOW_SHA', workflow='.github/workflows/validate-dispatch.yml').digest)"
   ```

7. The negative: the verifier must reject the same attestation against another tree.
   `TODO(report)`: the exact bh-wdeg2j command.

8. Record the run URL, the verifier output and the digest on bh-6l46wa, then delete the
   validate ref:

   ```sh
   git push origin --delete "validate/<bead>-<short-sha>"
   ```

   `TODO(report)`: the allow-list step that adds the digest to `validator_digests`.

## Residuals to carry

- Nothing writes a fence proof yet, so every shard reports `unfenced`, and every attestation is
  advisory under section 7 however it verifies.
- Candidate code in a shard job holds that job's runtime token, so it can forge its own shard
  verdict or upload artifacts. The attest job re-derives the candidate, the command, the merged
  JUnit digest, the workflow identity and the validator itself, and it refuses any shard that
  does not agree. The candidate still decides its own pass or fail (`bh-qpxui` E10 row 2).
- The `attest` and `plan` jobs fetch C and W anonymously (`persist-credentials: false`). That
  works for this public repository. A private one needs an authenticated fetch.
- Phase 2 runs cold: no cache step until a signed seed manifest exists (section 1,
  condition 9).
