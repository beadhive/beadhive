# hq-service contract fixtures (bh-21vpt)

Pinned to hq-service v0.1.0 (commit 4e0fc6b, which includes the bh-hq-91a molecule).
`tests/test_hq_service_contract.py` uses them.

- `admission_v1/`, `operator_v1/` and `http_v1/`: conformance cases and registries copied
  verbatim from hq-service `conformance/admission/v1`, `conformance/operator/v1` and
  `conformance/http/v1` at v0.1.0 (with each `refusal-codes.json`). The admission cases carry the
  exact request of POST /incarnations, PUT and DELETE /manifests/{host_id}, POST
  /admissions/{frame} and GET /release-catalog/{catalog} (list and verify); the operator cases
  carry each plan request body and the plan's record. Recopy to refresh, do not edit.
- `operator_v1/manifest-publish-apply-signed.json` and
  `operator_v1/manifest-publish-already-published.json` (bh-hb75g): copied verbatim from
  hq-service `conformance/operator/v1/cases` at v0.1.3 (commit 5723c1a, the signed manifest
  publication of bh-hq-0ci). The rest of `operator_v1/` stays at v0.1.0. Recopy to refresh, do
  not edit.
- `admission_v1/admission-open-planned-over-signed-authority.json`,
  `admission_v1/admission-open-planned-trusted.json`,
  `admission_v1/admission-open-refused-unsigned-over-signed-authority.json`,
  `operator_v1/rebind-can-sign-trusted.json` and
  `operator_v1/manifest-publish-can-sign-trusted.json` (bh-j7pdz): copied verbatim from
  hq-service `conformance/{admission,operator}/v1/cases` at v0.1.4 (tag v0.1.4 = 83c62c2, the
  operator signature kept in trusted mode and the signed admission of bh-hq-gr9). The registries
  stay at their earlier copies. Recopy to refresh, do not edit.
- `operator_v1/rebind-frame-carries-route.json`,
  `operator_v1/rebind-frame-repairs-orphaned-route.json`,
  `operator_v1/rebind-frame-inbox-route.json` and `operator_v1/refusal-codes.json` (bh-vjfwrc):
  copied verbatim from hq-service `conformance/operator/v1` at tag v0.1.8 (6acff66, the release
  carrying bh-hq-c9s: a frame rebind carries the frame's registry route to its new principal;
  `routes_carried`, `rebind_would_orphan_route`). The `refusal-codes.json` recopy also brings in
  v0.1.7's registry changes (bh-hq-mcc), which are in the released corpus too: the
  `rebind_policy_ambiguous` message now reads "the managed hives that admit the frame ..." and
  `_comment` lists the `POST /manifests/{host_id}/publish/{plan,apply}` routes. No status or
  retryable flag changed. Recopy from a later tag, do not edit.
- `operator_v1/rebind-frame-keeps-principal.json`,
  `operator_v1/rebind-frame-candidate-keeps-principal.json` and
  `operator_v1/rebind-frame-keeps-carried-principal.json` (bh-fkuzyn): copied verbatim from
  hq-service `conformance/operator/v1/cases` at tag v0.1.9 (42b670f, the release carrying
  bh-hq-2n6v: a frame rebind keeps the principal its incarnation was registered under and lists
  it as `principals_kept`). `refusal-codes.json` stays at v0.1.8 (v0.1.9 drops
  `rebind_would_orphan_route`, which a v0.1.8 service still answers and the fake still serves).
  Recopy from a later tag, do not edit.
- `reads_v0.1.0.json`: hand-built from hq-service `store/reads.go` (the JSON tags of
  `ConfigRead`, `HistoryRead`, `EligibilityRead`, `Liveness`, `ReleaseRead`, `HiveLeaseRead`) and
  `docs/DESIGN.md` "Reads"; the config document digest is `ordered_documents_digest` of the
  documents. hq-service has no corpus for these reads, so they are re-derived by hand when
  `store/reads.go` changes.
- Caller binding (hq-service 6fc3ec8) and the attested history query (44ce49a, `target_sha256`)
  are Gateway-side: the adapter sends the same request, so no body fixture changes with them.
- `responses.json` (f69779c) keeps the authority, submission and error-body shapes of the first
  four routes; `session_v1/` has its own PROVENANCE.md.
- `release_eligibility_v1/` (bh-jwymz): every case of hq-service `conformance/release-eligibility/v1`
  at v0.1.0, copied verbatim (the corpus has no `refusal-codes.json`). Python is its reference:
  `tests/test_hq_release_eligibility_conformance.py` decides each case with
  `release_policy.catalog_row_for` and `admits`. Recopy to refresh, do not edit.
- The conformance runners (`test_hq_admission_conformance.py`, `test_hq_operator_conformance.py`,
  `test_hq_release_eligibility_conformance.py`) read the full corpora in place when
  `BH_HQ_SERVICE_CONFORMANCE` names an hq-service export root; without it the admission runner
  replays the pinned `admission_v1/` subset and the eligibility runner the pinned copy above.
- `registration_v0.1.6.json` (bh-igd1m): one recorded run of bh's own api-route client
  (`ApiControlPlane.publish_registration` / `publish_hive_lease`, `HqServiceAdapter`) against the
  real hq-service v0.1.6 (tag v0.1.6 = 0b95216) `api.Handler` and `store.Store` on a throwaway
  Dolt server, seeded from `conformance/hive-lease/v1/go-only/service-route-v2-adopt-without-registration.json`
  plus the host's committed manifest and `beadyard.json`. Only the POST exchanges are kept: the
  request body bh sent, the status and body the service answered. The harness (a Go test in an
  export of v0.1.6 and a fenced bh client over a pipe) is not part of this repository; the frame
  key is the corpus test key for `frame-a`. Regenerate from a new run, do not edit.
  `tests/test_hq_api_registration.py` uses it.

## `config_publish_v0.1.14/` (bh-ww127d)

Every `config-publish-*.json` of `conformance/operator/v1/cases`, copied verbatim from
hq-service at tag v0.1.14 (commit aa5cd25). `tests/test_hq_config_publish_conformance.py` runs
each one through the api route: its stub takes the status, code, `retryable` and reason of every
refusal, and the plan's body fields, from the case. Recopy from a later tag, do not edit.
