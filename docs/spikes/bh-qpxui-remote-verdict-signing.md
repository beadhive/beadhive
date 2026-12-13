# Spike `bh-qpxui` — can a signed remote verdict be bound to tree, key and workflow identity?

**Bead:** `bh-qpxui` · **Seat:** `dev/verdictsig` · **Type:** research-only (no product code)
**Feeds decision on:** `bh-buazy` (ADR: cross-host verdict trust, amending Attested Green
Decision 6) and, through it, `bh-9isos` (DECISION: remote attest-key offload), under epic
`bh-wjscr`. The runner-capability spike `bh-q442v` supplies the shard steps reused here.

Results are **advisory**. The operator chose the fast path: an advisory GitHub Actions backend
first, whose verdicts satisfy no gate. The Verdict below is this spike's finding on verdict
*signing and verification* only. It is not the epic's GO/NO-GO, which belongs to `bh-9isos`.

## Question

Can a verdict produced on a remote runner carry a trust claim strong enough that a local
verifier could, in principle, accept it in place of a local run? Concretely:

1. Can a GitHub Actions run sign a verdict JSON (tree, commit, key, `cmd_hash`, rc, JUnit
   digest, fence state, runner image, workflow sha) so that a verifier **offline** accepts the
   genuine verdict and **rejects** a tampered verdict, a verdict for another tree, and a verdict
   signed by any workflow other than the pinned default-branch one?
2. What are the exact verifier pins, and which of them are load-bearing?
3. Threat model: who can dispatch; can candidate code influence the signed verdict; is the
   validator pinned so a candidate cannot rewrite it; fork and PR exposure; what the public
   transparency log discloses.
4. What trust root fits each backend type: `gh-actions`, `gitea-act` (no usable OIDC issuer in
   the released Gitea) and `local`?

What this spike does **not** ask:

- Whether remote verdicts should satisfy any gate. That is `bh-buazy`'s ADR, then `bh-9isos`.
- Runner capability (`bh-q442v`), round-trip walls (`bh-dv4eo`) or Gitea compatibility
  (`bh-uf4cd`). It reuses `bh-q442v`'s scripts and does not edit them.
- It changes no product code, no tests, no config and no workflow on `main`.

## Method

**Phases.** The push grant for this run covers one scratch branch, `spike/gha-probe`, with
read-only repository contents. Signing with GitHub artifact attestations also needs the OIDC
token and attestation write permissions on the signing job, and it writes a permanent public
Rekor entry and a repository attestation record. That grant was requested (RUNLOG, 2026-12-13
00:15Z "DECISION ASK"), so the work split in two:

- **Phase A (local only, nothing uploaded):** desk research, the verdict schema, the workflow
  design, a key-based sign-then-verify prototype, and a keyless verifier-pin transcript run
  against a REAL third-party GitHub attestation.
- **Phase B (after the grant below):** one run of the workflow on `spike/gha-probe`, then
  beadhive's own signed verdict and bundle verified offline with the same verifier. See E12.

### Phase B grant

- **Who and when:** the operator, relayed by the planner, 2026-12-13 ~01:30Z (GOAL
  `overnight-2026-12-13`, Hold section).
- **Scope:** `bh-qpxui` phase B only. The OIDC token and attestation write permissions may be
  added at **job level** on the **aggregate** job of the probe workflow, on `spike/gha-probe`
  **only**. Every other job and the workflow level stay at read-only contents. No repository
  secrets; push-triggered on that branch; GitHub-hosted runners only.
- **Never on `main`:** those permissions must not appear in any file that lands on `main`. So
  the artifact copy [`qpxui-verdict-sign.yaml`](artifacts/bh-qpxui/qpxui-verdict-sign.yaml) in
  this tree is read-only everywhere and cannot sign as written. The spike-branch copy, at
  `.github/workflows/qpxui-verdict-sign.yaml` in commit `ff2ef8f26` on `spike/gha-probe`,
  differs from it only in its header comment and in adding the OIDC token and attestation write
  permissions on the aggregate job. This document describes that delta in prose on purpose; it
  is a record, not a workflow to copy.
- **Consequence, accepted by the grant:** the run wrote a permanent public Rekor entry and a
  repository attestation record (E12).

**Artifacts** (all under [`artifacts/bh-qpxui/`](artifacts/bh-qpxui/), stdlib Python only):

| File | Role |
|---|---|
| `qpxui-verdict-sign.yaml` | the workflow: `resolve` → `shard` (candidate code, no id-token) → `aggregate` (never runs candidate code; signs with `attest-build-provenance`, the verdict file as subject). This copy is read-only everywhere; only the spike-branch copy gives `aggregate` the signing permissions (see "Phase B grant") |
| `write_verdict.py` | the aggregate job's verdict writer: resolves the tree from git objects itself, merges shard JUnit (refusing DTDs), writes `verdict.json` + `merged-junit.xml` |
| `verify_verdict.py` | the offline verifier, fail closed. `gh` mode: Sigstore keyless via `gh attestation verify --bundle` with exact pins, then re-checks the certificate and cross-checks the verdict against it. `cosign-key` mode: a pinned public key. Both then apply the same verdict policy |
| `local_sign_demo.py` | phase A: throwaway cosign key pair, sign the verdict offline, verify 11 cases |
| `reference_bundle_transcript.py` | phase A: 13 verifier-pin cases against a real cli/cli attestation |
| `phase_b_transcript.py` | phase B: 8 cases against beadhive's own signed verdict (E12) |

The workflow's `.py` and `.yaml` layout follows `bh-q442v`: the path-ownership selectors own
`docs/spikes/*.py` and `*.yaml`, not `*.sh` or `*.yml`.

**Safety.** Every `cosign` and `gh attestation verify` call ran inside `unshare -rn` (a new
network namespace with no interfaces), so no call could reach Rekor, Fulcio, TUF or GitHub; the
scripts refuse to run if `unshare` is missing. Downloads went into their own empty directories
under the scratch tree and were checked against a pinned sha256 before use. The throwaway
private keys used a planted dummy password and were deleted at the end of the demo; only public
keys remain, in scratch, never committed.

**Downloads and their pins:**

| Item | Version | sha256 | Source of the pin |
|---|---|---|---|
| `cosign-linux-amd64` | v3.1.6 | `318a99ade4156a0c4113aa983b46c0a0830fa7896a096c63121ee47b610a94c6` | equal in the release's `cosign_checksums.txt` and the GitHub release asset digest |
| `gh_2.107.0_linux_amd64.tar.gz` (reference subject) | cli/cli v2.107.0 | `3ff57ee1d323cf8ccb836f8fa4e59b9490aec0ebf596478e90f2ddd796bbb270` | GitHub release asset digest |
| `ref.slsa.bundle.json` (its SLSA provenance) | Rekor log index 4338296210 | `b0964f1f63b8ac13ca4abf029767b21b32e5aa2c8f5f253b8e59e66bb209d143` | `gh attestation download`, line 2 of 2 |
| `trusted_root.jsonl` | snapshot 2026-12-13 | `b751601b8a079b8cbacff365715fa4f4dd769f90aed105cf517debc3903fcd91` | `gh attestation trusted-root` (TUF), once, online |

The verifier binary is the host's `gh` 2.97.0 (nixpkgs). Desk sources: GitHub docs at
`github/docs@9fb65586`, the `action.yml` of each pinned action at its commit, Fulcio's
identity config at `sigstore/fulcio@47982a1e6b`, Gitea at `go-gitea/gitea@a4908d4af4` and tag
`v28.4.0`, and this tree's `src/beadhive/` and `docs/design/`.

## Evidence

**E1. The verdict schema and where each field comes from.** `write_verdict.py` writes
`beadhive.spike.validation-verdict/v0`. The aggregate job knows some fields first-hand and only
relays others; a verifier must treat the relayed ones as the candidate's own claims.

| Field | Source | First-hand or relayed |
|---|---|---|
| `candidate.commit`, `candidate.tree` | `git cat-file -t` + `git rev-parse <sha>^{tree}` on fetched objects | first-hand: a shard cannot change which tree the verdict names |
| `key`, `command`, `cmd_hash` | workflow env; `cmd_hash` = `sha256(command)[:16]`, the same as `validation_ledger.cmd_hash` (`src/beadhive/validation_ledger.py:266-268`) | first-hand |
| `rc`, `result`, `problems` | all shards `rc == 0`, no JUnit failures or errors, expected shard count, no refused reports; else `fail`; zero tests or all skipped is `vacuous` | derived from relayed data |
| `junit.sha256` + counts | digest of `merged-junit.xml`, which the aggregate job wrote | first-hand digest over relayed content |
| `fence.state`, `shards[].fence_*` | each shard's `shard.json` (from `bh-q442v`'s `run_key.py`); `mixed` if shards disagree | relayed |
| `runner.*` | `RUNNER_ENVIRONMENT`, `RUNNER_OS`, `RUNNER_ARCH`, `ImageOS`, `ImageVersion` of the aggregate runner; each shard reports its own image | first-hand for the aggregate runner, relayed for shards |
| `workflow.ref`, `sha`, `event`, `source_ref`, `run_id`, `run_attempt` | `GITHUB_WORKFLOW_REF`, `GITHUB_WORKFLOW_SHA`, `GITHUB_EVENT_NAME`, `GITHUB_REF`, `GITHUB_RUN_ID`, `GITHUB_RUN_ATTEMPT` | first-hand, and cross-checked against the certificate (E3) |

**E2. Key-based trust root: sign-then-verify transcript (phase A, real, offline).**
`local_sign_demo.py` built two simulated shard outputs, ran `write_verdict.py` against this
tree's commit `6609602d9` (tree `aecb21914a8fe256ccf2f64e60403d42b86833f7`, key `hq-storage`,
`cmd_hash` `a00230144882db2d`), signed `verdict.json` with `cosign sign-blob` under a throwaway
key and a signing config with no Fulcio, Rekor or TSA (`{"rekorTlogConfig":{},"tsaConfig":{}}`),
and verified with `verify_verdict.py cosign-key`. The bundle carries only a public-key hint and
the message signature: no certificate, no log entry, no timestamp. The genuine case in full:

```text
verify cosign-key: verdict.json
  ok   cosign verify-blob (pinned key): rc=0 Verified OK
  ok   verdict is an object
  ok   schema: beadhive.spike.validation-verdict/v0
  ok   tree == expected: aecb21914a8fe256ccf2f64e60403d42b86833f7
  ok   key == expected: hq-storage
  ok   cmd_hash == expected: a00230144882db2d
  ok   rc == 0: 0
  ok   result == pass: pass
  ok   no aggregation problems: []
  ok   fence state accepted: fenced
  ok   junit sha256 == merged junit file: 5a97e8502173329e
RESULT: VERIFIED
```

All 11 cases matched their expectation (three runs, `surprises: 0` each time):

| Case | Expected | Got | Failing check |
|---|---|---|---|
| L1 genuine verdict, pinned key, expected tree/key/`cmd_hash`/JUnit | PASS | PASS | none |
| L2 tampered verdict: tree rewritten to the parent commit's tree | FAIL | FAIL | `cosign verify-blob`: invalid signature |
| L3 genuine verdict, checked against a different local tree | FAIL | FAIL | `tree == expected` |
| L4 genuine verdict, local command drifted (`cmd_hash` differs) | FAIL | FAIL | `cmd_hash == expected` |
| L5 genuine verdict verified with the attacker's public key | FAIL | FAIL | invalid signature |
| L6 forged verdict signed by the attacker's key | FAIL | FAIL | invalid signature |
| L7 bundle signature bytes altered | FAIL | FAIL | invalid signature |
| L8 merged JUnit altered after signing | FAIL | FAIL | `junit sha256 == merged junit file` |
| L9 **validly signed** verdict with the `fence` field removed | FAIL | FAIL | `fence state accepted: None` |
| L10 **validly signed** red verdict (shard rc 1, one failure) | FAIL | FAIL | `rc == 0`, `result == pass` |
| L11 **validly signed** verdict from an unfenced run | FAIL | FAIL | `fence state accepted: unfenced` |

L9-L11 matter as much as the tamper cases: a valid signature is necessary, not sufficient. The
verifier reads every field with an exact type, so a missing field fails rather than defaulting.

**E3. Keyless trust root: real `gh attestation verify --bundle` pin transcript (phase A, real,
offline).** Before phase B no beadhive verdict existed, so the keyless verifier was first run
against a genuine attestation of the same shape: cli/cli's SLSA v1 provenance for
`gh_2.107.0_linux_amd64.tar.gz`, signed by `.github/workflows/deployment.yml@refs/heads/trunk`
(trunk is cli/cli's default branch), trigger `workflow_dispatch`, `github-hosted`, public-good
Sigstore, Rekor index 4338296210. Its certificate, as verified offline:

```text
buildSignerURI / SAN        https://github.com/cli/cli/.github/workflows/deployment.yml@refs/heads/trunk
buildSignerDigest           402901daf95f1035868ff9b3ca73ed4e5a9c9e5c
buildTrigger                workflow_dispatch
issuer                      https://token.actions.githubusercontent.com
sourceRepositoryRef         refs/heads/trunk
sourceRepositoryIdentifier  212613049
runnerEnvironment           github-hosted
runInvocationURI            https://github.com/cli/cli/actions/runs/48656664694/attempts/1
verifiedTimestamps          [{type: Tlog, uri: https://rekor.sigstore.dev, timestamp: 2026-12-10T22:11:09Z}]
```

`reference_bundle_transcript.py` (R1-R7 through `verify_verdict.py gh --identity-only`, R8-R13
as raw `gh` calls), all 13 cases as expected:

| Case | Expected | Got | Why |
|---|---|---|---|
| R1 genuine, exact pins (identity, issuer, source ref, trigger, repo id, Tlog, TTL 720 h) | PASS | PASS | all checks |
| R2 pin another ref: `@refs/heads/spike/gha-probe` | FAIL | FAIL | gh rejects the identity |
| R3 pin another workflow path: `.github/workflows/other.yml` | FAIL | FAIL | gh rejects the identity |
| R4 tampered subject (one byte appended) | FAIL | FAIL | digest mismatch |
| R5 pin trigger `push` | FAIL | FAIL | `cert trigger == pinned trigger` |
| R6 pin another numeric repository id | FAIL | FAIL | `cert repository id == pinned id` |
| R7 TTL 1 h on a bundle signed 50 h earlier | FAIL | FAIL | `signed within the TTL` |
| R8 exact identity, `--source-ref refs/heads/main` | FAIL | FAIL | `expected SourceRepositoryRef to be refs/heads/main, got refs/heads/trunk` |
| R9 bundle with its Rekor entry stripped | FAIL | FAIL | no verified timestamp |
| R10 offline without `--custom-trusted-root` | FAIL | FAIL | `no valid Sigstore verifiers could be initialized` |
| R11 `--repo beadhive/beadhive` | FAIL | FAIL | repository mismatch |
| R12 `--signer-workflow cli/cli/.github/workflows/deployment.yml` (no ref) | PASS | PASS | no ref was required |
| R13 `--signer-workflow cli/cli/.github/workflows/deploy` (truncated path) | PASS | PASS | prefix match |

For the identity cases, gh's own error is the same uninformative
`verifying with issuer "sigstore.dev"`, also with `GH_DEBUG=1`. The verifier's re-checks of the
parsed certificate are what make a failure diagnosable.

**E4. `--signer-workflow` does not pin the ref, so the verifier never uses it.** R12 passes with
no ref, and R13 passes with a path that is only a prefix of the real one. gh therefore matches
the flag as an anchored prefix of the certificate's SAN, not as an exact identity. A
`--signer-workflow` pin would accept a run of the same workflow path from any branch, and a
sibling file such as `deploy-x.yml`. The verifier pins `--cert-identity` exactly
(`https://github.com/<repo>/<path>@<ref>`) plus `--source-ref`, then re-checks SAN,
`buildSignerURI` and `sourceRepositoryRef` itself (R2, R3, R8).

**E5. The ref pin is load-bearing, because dispatch is not limited to the default branch.**
GitHub docs (`events-that-trigger-workflows.md`, `workflow_dispatch`): the Run button appears
when the workflow is on the default branch, but "once a workflow has run at least once, you can
dispatch it against any branch or tag via the API or GitHub CLI". Anyone with write access can
therefore run a *modified* copy of the workflow from a feature branch. Its certificate says
`@refs/heads/<feature>`, which the exact-identity pin rejects (R2) and a `--signer-workflow`
pin would accept (E4).

**E6. The trigger pin closes the `pull_request_target` hole that the ref pin leaves open.**
A `pull_request_target` run executes the base branch's workflow, so its SAN and source ref can
both read `refs/heads/main` while the job checks out untrusted PR code. The certificate records
the event (`buildTrigger`), and the verifier pins it (R5). The design has no PR triggers at all.
For fork PRs, GitHub downgrades every write permission to read for `pull_request` events
(`workflow-syntax.md`, "Changing the permissions in a forked repository"; `permissions` cannot
grant write to forks), so no OIDC token can be minted there; `pull_request_target` is the
exception and is never used.

**E7. Public transparency log.** GitHub docs (`concepts/security/artifact-attestations.md`):
public repositories sign through the Sigstore public-good instance, and the bundle "is also
written to an immutable transparency log that is publicly readable on the internet"; private
repositories use GitHub's instance, which has no transparency log. beadhive/beadhive is public
(repository id 1297186619, owner id 302386366, default branch `main`). `actions/attest` and
`attest-build-provenance` v4.2.2 have no input to skip the log or the repository attestation
store (`action.yml` at `1e69f48a` and `4d101475`). Each signed verdict is therefore a permanent
public record of the repository, workflow path and ref, commit, run id, trigger and runner
environment (the certificate fields in E3), and the full bundle, verdict digest included, is
readable through the repository's attestations API. The same docs page says not to sign
"frequent builds that are just for automated testing".

**E8. Offline verification needs a pinned trusted root, and the log entry is required.**
Without `--custom-trusted-root`, offline verification cannot start (R10). A bundle without its
Rekor entry fails (R9), and `verify_verdict.py` additionally requires a `Tlog` timestamp. The
docs (`verify-attestations-offline.md`) recommend refreshing `trusted_root.jsonl` whenever new
signed material is imported, and note that offline `-R` compares only names recorded at signing
time, which can be renamed or re-registered. The verifier therefore also pins the numeric
`sourceRepositoryIdentifier` (R6).

**E9. The local verdict MAC that Decision 6 refers to does not exist.** Attested Green
Decision 6 (`docs/design/attested-green-adr.md:182-189` in this tree; the epic cites `:178-185`)
rules cross-host attestation out of scope because sharing "needs a real signing story rather
than the local, host-scoped MAC this design uses". The trust-model section (`:191-205`) says
"the key that **will** produce its integrity check (a MAC over the record)", in the future
tense, and `:282` defers "the MAC record shape" to an implementation bead. In the code:

- `src/beadhive/validation_ledger.py` and `src/beadhive/validation_records.py` contain no
  `hmac`, no key and no signature (`grep -ci hmac` = 0 in both). A run manifest
  (`validation_records.py:285-325`) is plain JSON: `run_id`, `sha`, `tree`, `command_hash`,
  `owner.host`, lifecycle, `verdict`, `exit_code` and similar, written atomically.
- The other `hmac` uses in `src/beadhive/` are daemon authentication (`daemon_auth.py:20`,
  `:559-568`), gateway cursor signing (`gateway_read.py:1085-1111`), daemon local-state
  authentication (`daemon_local_state.py:115-121`), the host daemon's HMAC-authenticated
  control record (`host_daemon.py:347-360`) and a constant-time comparison
  (`daemon_contract.py`). None of them touches a verdict. The control record is the nearest
  in-tree precedent for the record MAC that Decision 6 describes.

So today's local trust root is **process and filesystem trust**: a verdict counts because the
same host's `bh` wrote it under the hive's validation root. Any local writer can forge one;
nothing detects corruption. A signed remote verdict is not being compared with a MAC'd local
one. It is being compared with an unauthenticated file. A signature gives a remote verdict
integrity and signer identity that a local record does not have. What it cannot give is the
local record's implicit guarantee that *this* host ran *this* environment (E10, row 2).

**E10. Threat model.**

| # | Threat | Vector | Mitigation in this design | Residual |
|---|---|---|---|---|
| 1 | Who can dispatch | `workflow_dispatch` and `push` need write access; the API can dispatch on any branch (E5) | verifier pins the exact identity `…/qpxui-verdict-sign.yaml@refs/heads/main`, `--source-ref refs/heads/main` and trigger `workflow_dispatch`; dispatch on another ref fails (R2, R8, R5) | a write-access actor can dispatch on `main` for any candidate sha. That is legitimate: the verdict names that candidate's tree and nothing else |
| 2 | Candidate code influences the verdict | shards run candidate code and can fake their own rc and JUnit (e.g. a `conftest.py` that passes everything), squat shard artifact names with the job's runtime token, or poison a cache in the run's ref scope | shards have no `id-token` and cannot sign; the aggregate job never checks out or runs the candidate, resolves the tree itself, refuses DTD or oversized JUnit, fails closed on a missing shard, and restores no cache | the candidate decides its own pass/fail. This is inherent and identical to a local run: a verdict proves "this tree's own validation said green on a clean runner", not that the tests are honest |
| 3 | Candidate rewrites its validator | the workflow file and `write_verdict.py` come from the candidate's tree if dispatched on the candidate's ref | production dispatches on `main` with the candidate as an input, so the signer is `main`'s copy (`github.workflow_sha` checkout); the identity pin rejects any other ref; optional `--workflow-blob` pins the workflow file's blob at `buildSignerDigest` | a validator change that lands on `main` through the normal gate is trusted from then on. The blob allow-list turns that into an explicit verifier update |
| 4 | Fork and PR exposure | fork PRs; `pull_request_target` running base-branch workflows over PR code | no PR triggers; fork PR tokens are read-only, so no `id-token` (E6); `buildTrigger` pin rejects other events (R5) | adding `pull_request_target` with a PR-head checkout would expose the signing job; the trigger pin still rejects its verdicts |
| 5 | Rekor transparency of a public repo | every signed verdict is a permanent public log entry and attestation record (E7) | the verdict holds only fixed, non-secret fields (no env dump, no host paths); sign only verdicts offered to the broker, not every check | entries cannot be deleted; volume grows with use; GitHub advises against signing routine test builds |
| 6 | Self-hosted or tampered runner | a self-hosted runner keeps state between jobs | `--deny-self-hosted-runners` and the `runnerEnvironment == github-hosted` re-check | trust in GitHub's hosted-runner isolation |
| 7 | Replay or staleness | an old genuine verdict offered later | tree, key and `cmd_hash` pins limit a verdict to exactly the content and command it ran; the Tlog timestamp must fall within a TTL (R7), mirroring Attested Green Decision 3 | the TTL default belongs to `bh-buazy` |
| 8 | Verdict and certificate disagree | a compromised aggregate step writes a verdict claiming another workflow, run or ref | `verify_verdict.py gh` cross-checks `workflow.sha` = `buildSignerDigest`, `workflow.ref`, `source_ref`, `event`, run id and attempt = `runInvocationURI`, runner environment | none beyond row 3 |
| 9 | Stale trusted root | Sigstore key rotation | `trusted_root.jsonl` is pinned by sha256 and refreshed through TUF on a schedule (E8) | a refresh is a trust decision and needs an owner |
| 10 | Repository rename or transfer | offline `-R` compares names only | numeric repository id pinned (R6) | none |

**E11. Self-hosted alternative (desk research).**

- **Released Gitea has no Actions OIDC issuer.** Gitea added "OIDC workload identity support" for
  Actions on `main` on 2026-10-18 (`go-gitea/gitea@a4908d4af4`, PR #39052: issuer at
  `/api/actions/oidc`, GitHub-format claims including `job_workflow_ref`, and an `id-token`
  write permission that is never granted to fork PRs). The latest release, `v28.4.0`
  (2026-11-15), does not contain it: the compare is `diverged` and
  `tests/integration/actions_oidc_test.go` is absent at the tag. It is expected in a later
  release. Not run here; `bh-uf4cd` owns the verified compatibility row.
- **Even with that issuer, Sigstore public good will not certify it.** Fulcio's identity config
  (`sigstore/fulcio@47982a1e6b`, `config/identity/config.yaml`) lists
  `https://token.actions.githubusercontent.com` but no Gitea, Forgejo or Codeberg issuer, and an
  operator's private Gitea would not be added. Keyless signing for `gitea-act` would mean
  running a private Fulcio (and a log or TSA): disproportionate for one fleet.
- **Runner-held cosign key.** This is the shape E2 prototypes. Its weakness is key custody. The
  key sits on a runner host, and on a shared pool the shards run candidate code on the same
  hosts. A candidate that reads the key can sign anything. That is only acceptable if the
  signing job runs on a dedicated runner label that never takes candidate jobs, with the key
  readable only by that runner's service user. There is no log or timestamp, so the TTL must
  rely on a signed `created_at`, which the key holder controls.
- **Operator signing service.** The key stays off every runner. The aggregate job sends the
  unsigned verdict and run reference to a service on an operator host. The service fetches run
  facts from the Gitea API (run, workflow ref and sha, job status), re-derives the tree from git
  itself, and signs with a key in its own custody. Once Gitea's OIDC ships, the job can
  authenticate with an `id-token` whose `job_workflow_ref` the service checks, which is the
  Fulcio pattern without Fulcio. This is more moving parts, but custody and identity are both
  checked by something the candidate cannot run on.

**E12. Phase B: beadhive's own signed verdict (real run, verified offline).** Under the grant,
commit `ff2ef8f26` (fast-forward from `8fd7b6c08`) added the spike-branch copy of the workflow
and this bead's artifact scripts to `spike/gha-probe`. The push ran
[run 49051258569](https://github.com/beadhive/beadhive/actions/runs/49051258569), conclusion
success, wall **2 min 34 s** (created 01:28:27Z, done 01:31:01Z). By job: `resolve` 2 s; one
`shard` running `attest-hq-storage` through `bh-q442v`'s scripts, 1 min 54 s; `aggregate + sign`
13 s, of which the attest step took 2.0 s. The aggregate job wrote a `pass` verdict: tree
`b431eaaa898b728e7cf1972b49902d03d82e1330`, key `hq-storage`, `cmd_hash` `a00230144882db2d`,
rc 0, JUnit 273 tests, 0 failures, 0 errors, 5 skipped, fence `fenced` (sysctl), runner image
`ubuntu24` `20261129.29.1`. It signed the verdict and printed both public records:

- Rekor log index **4372623764** (public-good Sigstore, `rekor.sigstore.dev`, integrated
  2026-12-13T01:30:57Z);
- repository attestation **80436599** (`github.com/beadhive/beadhive/attestations/80436599`).

Both are permanent and public, as E7 predicted and as the grant accepted.

The `signed-verdict` artifact was downloaded read-only into scratch. Its digests equal the ones
the aggregate job logged: `verdict.json` `6fd4cb65…aa674`, `merged-junit.xml` `cef99258…c13c`,
`verdict.sigstore.jsonl` `7ddd6f25…b682`. The certificate, as verified offline:

```text
subjectAlternativeName      https://github.com/beadhive/beadhive/.github/workflows/qpxui-verdict-sign.yaml@refs/heads/spike/gha-probe
buildSignerDigest           ff2ef8f268f1a16d273efe9e2cb4ab4c5a9c23a5
buildTrigger                push
issuer                      https://token.actions.githubusercontent.com
sourceRepositoryRef         refs/heads/spike/gha-probe
sourceRepositoryIdentifier  1297186619
runnerEnvironment           github-hosted
runInvocationURI            https://github.com/beadhive/beadhive/actions/runs/49051258569/attempts/1
verifiedTimestamps          [{type: Tlog, uri: https://rekor.sigstore.dev, timestamp: 2026-12-13T01:30:57Z}]
```

`phase_b_transcript.py` ran every case through `verify_verdict.py gh` (this tree's copy), under
`unshare -rn` with the phase-A `trusted_root.jsonl` (sha256 `b751601b…`). The expected tree and
the workflow blob were resolved from git, never read from the verdict. All 8 cases matched,
`surprises: 0`:

| Case | Expected | Got | Failing check |
|---|---|---|---|
| B1 genuine, pinned to `@refs/heads/spike/gha-probe`, trigger `push`, repo id, Tlog, TTL 720 h | PASS | PASS | none (29 checks) |
| B2 as B1, plus the workflow-blob allow-list (`303f4fa0…` at `buildSignerDigest`) | PASS | PASS | none (30 checks) |
| B3 production pins: `@refs/heads/main`, `--source-ref refs/heads/main`, trigger `workflow_dispatch` | FAIL | FAIL | gh rejects the identity |
| B4 production ref only, trigger `push` | FAIL | FAIL | gh rejects the identity |
| B5 scratch ref, trigger `workflow_dispatch` | FAIL | FAIL | `cert trigger == pinned trigger: push` |
| B6 tampered verdict: tree rewritten to the parent commit's tree | FAIL | FAIL | gh rejects it: the file's sha256 is no longer the signed subject |
| B7 genuine verdict, checked against another tree (the parent's) | FAIL | FAIL | `tree == expected` |
| B8 workflow-blob allow-list holding another blob | FAIL | FAIL | `signer workflow blob == pinned blob` |

As in E3, gh reports the B3, B4 and B6 failures only as `verifying with issuer "sigstore.dev"`.
The verifier's own re-checks are what name a failure.

What this does and does not show:

- **Shown on beadhive's own material:** the keyless signature binds the exact bytes of a verdict
  that names one tree, key and `cmd_hash`. The certificate binds that verdict to the workflow
  path, ref, commit, trigger, run and numeric repository id. The verifier accepts it only under
  pins that match, and offline. All 29 checks in B1, including every verdict-against-certificate
  cross-check of E10 row 8, ran on a real GitHub-signed bundle for the first time.
- **B3 is the non-pinned-workflow case.** This run's workflow came from the candidate's own
  commit on a scratch ref (`buildSignerDigest` = candidate commit), which is exactly the
  "validator chosen by the candidate" case of E10 row 3. The production pins reject it.
- **Not shown:** a production-shape positive, meaning a `workflow_dispatch` run on `main` with a
  separate candidate input. That needs the workflow on the default branch, which the grant
  forbids. Its certificate would differ from B1 only in the ref, trigger and `buildSignerDigest`
  values that B3-B5 already show are checked exactly.
- **Cost note:** the same push also started `bh-q442v`'s probe matrix (run 49051258427), because
  that workflow has no `paths` filter. That run is not part of this spike's evidence.
- During this phase the verifier was hardened so that two absent fields can never agree: each
  verdict-against-certificate comparison now requires the value to be present (`same()` in
  `verify_verdict.py`). The spike-branch copy of `verify_verdict.py` predates that change. It is
  never run on the runner, and the hardened copy produced every result above.

## Verdict — **GO** (advisory; this spike's finding only)

GO: a remote verdict can carry a signed trust claim bound to tree, key, command and workflow
identity, verified offline, and the verifier fails closed on everything it should. Three real
transcripts show it. A key-based signature over the verdict bytes (E2, 11/11). Real GitHub
keyless attestations verified offline with exact pins, first on cli/cli's material (E3, 13/13)
and then on beadhive's own signed verdict from run 49051258569 (E12, 8/8). On beadhive's
verdict the genuine case passes, and the production pins, a tampered verdict, another tree and
another workflow blob all fail. Together with the workflow split (E10, rows 2-3), the pins bind
a verdict to tree, key, `cmd_hash` and a default-branch workflow identity. The enabler is
pinning the exact certificate identity, source ref, trigger and numeric repository id, never
`--signer-workflow`, and cross-checking the verdict against the certificate.

Limits that stay with the decision: the candidate still decides its own pass or fail (E10 row
2); every signed verdict is a permanent public record (E7, E12); and the production-shape
positive (`workflow_dispatch` on `main`) is not exercised, because no signing workflow may land
on `main` (E12). This is advisory input to `bh-buazy`. It is not the epic's GO/NO-GO, which is
`bh-9isos`'s and the operator's.

## Recommendation

**Trust root per backend type** (input to `bh-buazy`):

| Backend type | Trust root | Verifier pins | Strength and limits |
|---|---|---|---|
| `gh-actions` | Sigstore public-good keyless: GitHub Actions OIDC → Fulcio certificate, Rekor entry; `trusted_root.jsonl` pinned by sha256 and refreshed through TUF | see the pin list below | strongest: signer identity is the platform's OIDC claim, not a held key, and every signature is publicly logged. Limits: the candidate still decides its own result (E10, row 2), and every signed verdict is public and permanent (E7) |
| `gitea-act` | an **operator signing service** holding a cosign key (P-256) off the runners; the public key is pinned in fleet config. Once Gitea's Actions OIDC is released, the service also verifies the job's `id-token` (`job_workflow_ref`, `ref`, `event`) before signing | `cosign verify-blob --key <pinned>`, then the same verdict policy; the service, not the runner, attests workflow identity | medium: custody is good, identity is as good as the service's checks, and there is no public log or trusted timestamp, so the TTL rests on the service's clock. The fallback, a runner-held key on a dedicated signing-only runner label, is weaker and acceptable only for advisory use |
| `local` | none today: process and filesystem trust; the Decision 6 MAC is not implemented (E9) | tree, key and `cmd_hash` ledger lookup only | right for a same-host cache. It does not travel: a local verdict must never be exported as an attestation without first gaining one of the roots above. `bh-buazy` should state that remote roots are judged against an unauthenticated local record, not a MAC'd one |

**`gh-actions` verifier pins** (exactly as `verify_verdict.py gh` applies them):

```text
gh attestation verify verdict.json --bundle verdict.sigstore.jsonl \
  --custom-trusted-root trusted_root.jsonl        # pinned sha256, refreshed via TUF
  --repo beadhive/beadhive \
  --cert-identity https://github.com/beadhive/beadhive/.github/workflows/<verdict-workflow>.yaml@refs/heads/main \
  --cert-oidc-issuer https://token.actions.githubusercontent.com \
  --source-ref refs/heads/main \
  --predicate-type https://slsa.dev/provenance/v1 \
  --deny-self-hosted-runners --format json
# then, on the parsed result (fail closed on any missing field):
#   SAN == buildSignerURI == the identity above; issuer; sourceRepositoryRef == refs/heads/main
#   buildTrigger == workflow_dispatch; sourceRepositoryIdentifier == 1297186619
#   runnerEnvironment == github-hosted; >= 1 Tlog timestamp, within the TTL
#   statement subject sha256 == sha256(verdict.json)
#   optional: blob of <workflow> at buildSignerDigest in an allow-list
# and on verdict.json: schema; tree/key/cmd_hash == local; rc 0; result pass; problems [];
#   fence in {fenced, n/a(no-hermetic-leg)}; junit sha256 == merged-junit.xml;
#   workflow.{sha,ref,source_ref,event,run_id,run_attempt} and runner env agree with the cert
```

Never use `--signer-workflow` or `--owner` alone (E4). Never accept a bundle without a log entry
for this backend (R9).

**For the implementation molecule, if `bh-9isos` goes GO:**

1. Run the verdict workflow by `workflow_dispatch` on `main` only, with the candidate sha as a
   validated input. Use no PR triggers and no cache in the signing job, and give the shards no
   `id-token`. Pin actions by commit sha (`attest-build-provenance` v4.2.2 `4d101475d8b2…`,
   which wraps `actions/attest` v4.2.1).
2. Sign only the verdicts the broker will consume, at submit or merge boundaries, not every
   `bh work check`. That bounds the public Rekor volume (E7).
3. Make the verifier a port with two adapters (Sigstore keyless, pinned key) and one shared
   verdict policy. The provenance fields `bh-buazy` must specify are those of E1 plus the
   certificate fields of E3.
4. Give the trusted-root refresh and the workflow-blob allow-list an owner (fleet config,
   operator-approved), since each refresh is a trust decision.
5. Decide in `bh-buazy` whether the local ledger should finally get its MAC (E9). It only
   matters if local verdicts are ever shared across hosts. Otherwise say plainly that local
   trust is same-host process trust.
6. `bh-buazy` can cite E12 as the beadhive-signed transcript. Its first production run, by
   dispatch on `main`, should repeat B1 with the production pins as the missing positive case.
