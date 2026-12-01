# `fixtures/fleet.yaml` (bh-n0tooh synthetic fleet document)

Stored as markdown because the native impact map owns only `.py`, `.md` and `.json`;
`materialize.py` extracts the fenced block. Synthetic: it copies the **shape** of the HQ
`fleet.yaml` (block and flow `managed_repos` entries, comment blocks inside an entry, literal
block scalars for attest selectors, flow sequences, single- and double-quoted strings with
escapes, an empty string), never its values. A hive is a `managed_repos` entry, so
`bh config set --hive` edits land here.

```yaml
schema_version: 3
delimiter: ":"
orgs:
  example:
    code: true
    policy: default
exclude:
  orgs: [archived-org, scratch-org]
  repos: []
dimensions:
  component:
    description: What part of the system a bead touches
  model:
    description: Which model family a seat runs
    values: [opus, sonnet, haiku]
managed_repos:
  - provider: github
    org: example
    repo: alpha
    prefix: al
    kind: library
    work:
      validate_cmd: just check
  - provider: github
    org: example
    repo: beta
    prefix: be
    furnish: true
    kind: service
    # Furnishing note: the beta service needs its fixtures seeded before the first
    # worktree is created, so `bh worktree init` runs the hook below.
    work:
      # The fast gate: `just check-fast` covers unit tests only; the full gate
      # runs before a push (see the beta CONTRIBUTING guide).
      validate_cmd: sh -c 'just check-fast && just lint'
      demo_cmd: "sh -c 'if test -f demo.log; then echo \"demo: ok\"; fi'"
      attest:
        semantic:
          enabled: true
        # Key selectors are newline-separated globs; `*` crosses `/`.
        keys:
          - name: docs
            cmd: just docs
            selectors:
              paths: |
                *.md
                docs/*
          - name: core
            cmd: just check
            selectors:
              paths: |
                src/*
                tests/*
  - {"provider": "github", "org": "example", "repo": "gamma", "prefix": "ga", "kind": "app", "furnish": true}
  - {"provider": "github", "org": "example", "repo": "delta", "prefix": "de", "kind": "app", "furnish": false}
passthrough:
  note: ""
work:
  max_commits: 6
```
