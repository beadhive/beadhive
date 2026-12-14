# bh-qpxui E12: beadhive's own signed verdict (run 49051258569)

`tests/test_keyless_verifier.py` verifies these offline with the keyless adapter
(`modules/work/application/keyless_verifier.py`). They are the files of the spike's phase B
(`docs/spikes/bh-qpxui-remote-verdict-signing.md`, E12), byte for byte.

| File | sha256 | What it is |
|---|---|---|
| `verdict.json` | `6fd4cb651576b3798b80df85c902d3be36aa12c17effa1e76d9d04f2601aa674` | the spike's signed verdict (`beadhive.spike.validation-verdict/v0`), the signed subject; from the run's `signed-verdict` artifact |
| `verdict.sigstore.jsonl` | `7ddd6f254b23b0f191d47de49dd2fe020781bf9a9aad68228443b5a76b8cb682` | its v0.3 Sigstore bundle: Fulcio leaf, Rekor entry 4372623764 (integrated 2026-12-13T01:30:57Z) |
| `trusted_root.jsonl` | `b751601b8a079b8cbacff365715fa4f4dd769f90aed105cf517debc3903fcd91` | the trusted-root snapshot the spike pinned (`gh attestation trusted-root`, 2026-12-13): public-good Sigstore and GitHub's instance |

Everything here is already public and permanent: the run, the Rekor entry and repository
attestation 80436599 (E7, E12). No private key, token or secret is in any file. The signing
certificate names `.github/workflows/qpxui-verdict-sign.yaml@refs/heads/spike/gha-probe`,
trigger `push`, repository id 1297186619 and commit `ff2ef8f268f1a16d273efe9e2cb4ab4c5a9c23a5`:
the spike's scratch shape, which the production pins (`@refs/heads/main`, `workflow_dispatch`)
refuse by design (E12 B3).

Never edit these files: a single changed byte is the "tampered" case, and the tests assert the
digests above before they use them.
