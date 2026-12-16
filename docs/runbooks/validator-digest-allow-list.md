# The validator-digest allow-list

A signed attestation names a **validator digest**: a hash over the files the verdict workflow ran
(the workflow file and the validator modules, at the commit the run executed). The verifier
recomputes it from your local git and accepts the attestation only when it is in
`work.validation_trust.<entry>.validator_digests`. An empty list refuses `accept` mode, and in
`shadow` a digest that is not listed makes every pair `unverified` (the refusal is
`validator-digest-unknown`).

The digest changes whenever `.github/workflows/validate-dispatch.yml` or a validator file
changes, so **every such change on `main` needs a new entry before its runs verify**. That
includes bh-gbbdbz, which made the workflow pass `--backend` and keyed its concurrency group by
purpose and entry (known limits 1 and 3 in the
[overview](../VALIDATION-ROUTING.md#known-limits)).

Adding a digest is a trust decision: you are saying that code is allowed to sign verdicts. Review
the validator paths between the old and new commit first.

## Steps

1. Get the commit the run executed, and the digest it signed, from a downloaded attestation
   (`gh run download "$RUN_ID" -R beadhive/beadhive -n attestation -D gh1/`):

   ```sh
   WF_SHA="$(jq -r .workflow.sha gh1/attestation-docs.json)"
   SIGNED="$(jq -r .validator.digest gh1/attestation-docs.json)"
   ```

2. Make that commit available locally and reachable from the hive's integration branch (the
   verifier refuses `validator-commit-missing` and `validator-commit-unreachable` otherwise):

   ```sh
   git fetch origin main
   git merge-base --is-ancestor "$WF_SHA" main && echo reachable
   ```

3. Recompute the digest from local git. It must equal `$SIGNED`; if not, do not add either:

   ```sh
   uv run python -c "from beadhive.modules.work.application.validator_digest import validator_digest; print(validator_digest('$WF_SHA', workflow='.github/workflows/validate-dispatch.yml').digest)"
   echo "$SIGNED"
   ```

4. Review what the digest covers, against the commit of the digest you already trust
   (`$OLD_SHA`):

   ```sh
   jq -r '.validator.paths[]' gh1/attestation-docs.json | xargs git diff "$OLD_SHA" "$WF_SHA" --
   ```

5. Add it. The list is replaced whole, so restate the entries you keep (read them first):

   ```sh
   bh config get work.validation_trust.gh-actions.validator_digests --scope fleet
   bh config set --scope fleet work.validation_trust.gh-actions.validator_digests \
     '["<old digest>","<new digest>"]' --json
   ```

6. Confirm (`TREE` and `CMD_HASH` are set as in step 5 of the
   [GH1 runbook](gh1-validate-dispatch.md)). The verifier must now say `verified`, and doctor
   counts the digests:

   ```sh
   uv run python scripts/gh1_verify.py --entry gh-actions \
     --attestation gh1/attestation-docs.json --bundle gh1/attestation.sigstore.jsonl \
     --tree "$TREE" --key docs --cmd-hash "$CMD_HASH" --repo . --integration-branch main
   bh doctor --json | jq '.validation_routing.scopes[].backends[].trust.validator_digests'
   ```

## Before the first run: a validator change on a bead branch

A bead that changes a validator file (the workflow, or any path in
`modules.work.domain.validator_digest.VALIDATOR_TOOLING_PATHS`) rotates the digest before any run
has signed it. The digest depends only on the files' blob ids, so the bead's tip already names the
digest that `main` will carry once it lands. Record it then, so the operator can review it
before the first signed run:

1. Recompute it at the bead's tip, as in step 3 (`$TIP` is the tip commit of `wt/bead/<id>`):

   ```sh
   uv run python -c "from beadhive.modules.work.application.validator_digest import validator_digest; print(validator_digest('$TIP', workflow='.github/workflows/validate-dispatch.yml').digest)"
   ```

2. Review the validator paths it covers against the last trusted commit, as in step 4.
3. Record the digest, the tip and the paths added or removed in the bead's NOTES field.
4. After the land, steps 1 to 6 still apply: the first signed run must name the same digest,
   and only the operator adds it to `validator_digests`.

## Removing a digest

Drop it from the list with the same `bh config set` as step 5. An attested record is re-verified
at every use against the allow-list configured **now**, so a record signed under a removed digest
stops counting at its next use, with no other change.
