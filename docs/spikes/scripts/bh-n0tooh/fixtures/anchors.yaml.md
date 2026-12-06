# `fixtures/anchors.yaml` (bh-n0tooh synthetic anchors document)

Stored as markdown because the native impact map owns only `.py`, `.md` and `.json`;
`materialize.py` extracts the fenced block. No bh config uses anchors today (none in the real
host or fleet documents); this fixture checks that an editor does not destroy them if an
operator adds some by hand.

```yaml
defaults: &defaults   # shared work defaults
  validate_cmd: just check
  max_commits: 6
hives:
  alpha:
    <<: *defaults
    prefix: al
  beta:
    <<: *defaults
    prefix: be
    max_commits: 9   # beta overrides the merged default
shared_list: &owners
  - 'bh:'
  - "ops:"
mirror: *owners
```
