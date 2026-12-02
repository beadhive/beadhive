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

## Error cases

A non-zero exit needs a declared error kind (`oracle_kinds`); the recorder picks it per case:

- `exception:<Type>`: a typed `✗ <Type>:` line; the stderr text is loosened (`errors-by-kind`).
- `bd-passthrough`: bd's own text, on the bd operations only; stderr compared exactly.
- `refusal` (`CaseSpec(refusal=True)`): a message that is the contract and names no class. Exit
  status plus EXACT stderr (after the recorded normalizers), so a port with different wording
  fails. It is refused at record time if a `✗ <Type>:` token is present or the case is a
  bd-passthrough, it is digest-covered, re-derived on verify, and named `declared-refusal` on the
  verdict's first line. Recorded: `config get/set/unset` rejections, `work brief` and `worktree
  path` misses, the `bh bd` "passthrough is disabled" refusal (bh text), and a click usage error
  (`work issue` with no id, exit 2, the rich `Error` box exactly as printed).

## Not recorded

Nothing with a catalog operation. `bh --version` has no catalog operation (the catalog excludes
the root callback), so it is not in the corpus: `bh-ormz3p` checks it directly.
