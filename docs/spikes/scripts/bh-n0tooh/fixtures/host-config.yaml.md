# `fixtures/host-config.yaml` (bh-n0tooh synthetic host config)

Stored as markdown because the native impact map owns only `.py`, `.md` and `.json`;
`materialize.py` extracts the fenced block. Synthetic: it copies the **shape** of a real
`~/.beadhive/config.yaml` written by ruamel (a column-0 comment block inside the `dolt`
mapping, blank lines, a single-quoted sequence item, deep nesting, a flow `{}`), never its
values.

```yaml
orgs: {}
dolt:
  backend: embedded

# Dolt server lifecycle example (see docs/CONFIGURATION.md). Uncomment to run a
# shared sql-server per host. `bh` (host) is the only process that starts it.
# dolt:
#   server: on

# Remotes — credential sources for push/pull (per-remote; secrets by reference).
# source: fnox resolves via the broker (fnox/file) or the environment (env).
# Field order below is the order `bh config init` writes.
  remote_credentials:
    example:
      source: fnox
      access_key_id:
        config_path: /home/example/.config/fnox/fnox.toml
        profile: default
        key: EXAMPLE_ACCESS_KEY_ID
      secret_access_key:
        config_path: /home/example/.config/fnox/fnox.toml
        profile: default
        key: EXAMPLE_SECRET_ACCESS_KEY
      s3_checksums: when_required
  server_credentials: {}
hq:
  remote: git@example.invalid:example/hq.git
  sql:
    enabled: true
    port: 3306   # the hq-service SQL port
    reader:
      host: hq.example.invalid
      tls_mode: required
      user: reader
work:
  validation_slots: 4
  identity:
    name: Example Operator
    email: operator@example.invalid
  validation_broker:
    engine: native
    budget:
      cpu: 8
host:
  daemon:
    enabled: true
  frame_id: frame-example
worktrees:
  allow_tmpfs: false
  ephemeral: true
plugins:
  tracker-github:
    enabled: true
    write:
      labels:
        owned_prefixes:
          - 'bh:'
        enabled: true
      comment:
        enabled: false
intake:
  external:
    enabled: true
    labels:
      enabled: true
      overrides:
        component/cli:
          description: "Command-line surface: verbs, flags, output"
    needs_info:
      enabled: true
    milestones:
      draft_on_release: false
# trailing note: keep this comment last
```
