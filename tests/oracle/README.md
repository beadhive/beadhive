# The replay oracle's data

| Path | What it is |
|---|---|
| `corpus/<operation>/` | The recordings (`<case>.toml`, `.stdout`, `.stderr`, `.effects`, `cases.json`). Written only by `just oracle-record`; a hand edit fails its digest. |
| `templates/<name>/` | The fixture each case runs in, as seed files. A case records its template's name and digest, so a changed seed fails the replay by name until the corpus is re-recorded. |
| `native-owned.json` | The interim ownership table `just check-oracle-drift` reads. |

## Templates

- `config-host`: a host `config.yaml` and a host identity. No hive. For `config get/set/unset`
  and for `hive context` outside a hive.
- `hive-fx`: a hive `fx` (`fixorg/fixhive`) with four beads (`beads.ndjson`, fixed ids and
  timestamps, imported with `bd import`), one bead branch with a managed worktree
  (`fx-aaa`), and `passthrough.bd_enabled: true`. For every bd-backed and worktree command.

Every value is planted. A command runs with an environment built from scratch
(`oracle_corpus.world_env`), so nothing of the host reaches a recording. bd runs embedded, so a
case needs no server and no port; every root of a case world, including its own `TMPDIR`, is
claimed and checked to lie inside the case directory.

Seeds are checked in, not built trees: a `.git` directory cannot be committed, bd's store is
git-ignored, and a linked worktree's `.git` file is refused by `copy_template` on purpose. The
built template is made once per process and copied per case.

## Not recorded

A non-zero exit that prints no `✗ <Type>:` token and is not a declared bd passthrough has no
error kind yet (`oracle_kinds`), so it cannot be recorded: the free-text refusals of
`config get/set/unset`, `work brief` and `worktree path`, every click usage error (exit 2), and the
`bh bd` "passthrough is disabled" refusal. They wait for a declared `refusal` kind and are
recorded by `bh-3pt7x8.3`. `bh --version` has no catalog operation (the catalog excludes the root
callback), so it is not in the corpus: `bh-ormz3p` checks it directly.
