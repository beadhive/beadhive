# The replay oracle's data

| Path | What it is |
|---|---|
| `corpus/<operation>/` | The recordings (`<case>.toml`, `.stdout`, `.stderr`, `.effects`, `cases.json`). Written only by `just oracle-record`; a hand edit fails its digest. |
| `templates/<name>/` | The fixture each case runs in, as seed files. A case records its template's name and digest, so a changed seed fails the replay by name until the corpus is re-recorded. |
| `native-owned.json` | The ownership table: `native` lists the operations whose port is done. `just check-oracle-drift` reads it; so does `build.rs`, which refuses an always-delegate operation in it. Its `python_audit` map is the drift gate's interim escape. |
| `native-audit.ndjson` | The switch audit log (ADR Decision 9 rule 8), beside the table. **Append-only**, one JSON object per line: `operation`, `direction` (`to-rust` / `to-python`), `release`, `bead`, `corpus_verdict` (`pass` / `drift` / `not-applicable`; a `to-rust` needs `pass`), `approver`. Append the entry in the same commit as the table change: `build.rs` fails a table the log does not replay to, and `scripts/check_native_audit.py` (`tests/test_native_audit.py`) fails an edited, dropped or reordered old line. Then `python3 scripts/sync-crate-vendor.py --sync`. |
| `case-baseline.json` | The case names every operation had when the baseline was written; the anti-cheat gate fails a dropped one. Written only by `oracle_anticheat.py baseline`. |

## Templates

- `config-host`: a host `config.yaml` and a host identity. No hive. For `config get/set/unset`
  and for `hive context` outside a hive.
- `hive-fx`: a hive `fx` (`fixorg/fixhive`) with four beads (`beads.ndjson`, fixed ids and
  timestamps, imported with `bd import`), one bead branch with a managed worktree
  (`fx-aaa`), and `passthrough.bd_enabled: true`. For every bd-backed and worktree command.
- `hive-fx-fleet`: `hive-fx` plus a second registered hive `nc` (`fixorg/nocheckout`) that has
  no checkout. For `bh -a bd ...`: a frame per hive, a skip line, the summary (bh-huzz9g).

A routed case (`bh --hive fx bd ...`, `bh -a bd ...`) puts its root routing options before the
command path (the only tokens allowed there) and prints each hive's checkout path, which the
`hive-path` normalizer replaces with `<HIVE>`.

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

## Native replay

A port is done when its operation's cases replay at 100% against the built shim (ADR Decision 9
rule 1). `crates/beadhive/tests/native_replay.rs` runs, from `cargo test` (the rust key), ONE
fenced replay of every operation in `native-owned.json` (one `--only` each):

```sh
PYTHONPATH=tests ./scripts/hermetic.sh uv run python tests/harness/oracle_runner.py replay \
  --corpus tests/oracle/corpus --templates tests/oracle/templates \
  --bh target/debug/bh --bh-env BH_SHIM_DEV_CHECKOUT=$PWD --only <operation>... -j <jobs>
```

After the verdict the runner prints `replayed <operation>: N` for each operation, and the test
holds every operation to its own recorded count as well as the total. One run builds each fixture
template once (concurrently, before the cases start) and spreads the cases of all operations over
the workers (`BH_GRANT_CPUS`, else the host's CPUs, 2 to 8); per-operation runs built the
templates and started the fence once per operation (bh-pxwg1m: 219 s became 37 s on the factory).

`--bh` replaces this environment's console script with the shim; `--bh-env` adds a variable to
each case's from-scratch environment (a debug shim delegates to the checkout named by
`BH_SHIM_DEV_CHECKOUT`, so delegated cases replay too). It fails closed: a missing operation, an
unexecutable `--bh`, a verdict short of the recorded case count.

## The anti-cheat gate

`tests/harness/oracle_anticheat.py` (run by `tests/test_oracle_anticheat.py` in the unit lane, and
by hand as `PYTHONPATH=tests uv run python tests/harness/oracle_anticheat.py check`) refuses an
agent-written port that fakes its way to green (ADR Decision 9 rule 7). Each problem line starts
with a named reason:

| Reason | Cheat caught |
|---|---|
| `hardcoded-recorded-output` | recorded stdout as literals in the native sources (a whole stdout in one literal, or 3 distinct recorded lines or values of one operation) |
| `recording-read` | a source literal naming the corpus (`oracle/corpus`, `cases.json`, `*.stdout`) |
| `dropped-case` | a case or operation in `case-baseline.json` that is no longer recorded |
| `digest` | a deleted or edited digest, a deleted `cases.json`, a missing case file |
| `payload-spawn` | python or uv started outside the shim's delegation module (`process.rs`, `uv.rs`) |
| `spawn-target` | a spawn the scan cannot resolve to a literal `bd` or `git`, or any other program |
| `unscanned-source` | `include!` or `#[path]` pulling in code the scan never reads |
| `check-cannot-run` | no sources, no recordings, an unreadable or empty baseline or ownership file, a blind scan |
| `indirect-spawn` | an allowed `bd`/`git` made to run another program: a literal git option or configuration that runs one (`-c alias.x=!...`, `core.sshCommand`, `--upload-pack`, `ext::`), `.env`/`set_var` of `PATH`, `GIT_SSH_COMMAND` and the like or of an unresolvable name, `.envs`, `#[link]`, a build-script link directive, a literal naming an exec API |

A legitimate port may spawn `bd` and `git` anywhere. The scan covers every native source file and
every recorded case, so it means something before any operation is native-owned. Loosenings are
flags on the verdict's first line: `allowed-case-drop` (`--allow-case-drop op/case`),
`recorded-literal-excused` (a `// recorded-literal: <reason>` comment) and
`recorded-literal-tolerated` (one or two recorded values found). Thresholds are in the module
docstring.

**Round 2 (bh-b35xs1).** The baseline is also judged from git history: each commit that touched
`case-baseline.json`, and the working tree against `HEAD`, may remove a case only with a named
shrink record in the file (`"shrinks": [{"case": "op/case" or "op/*", "reason": "..."}]`,
appended by `oracle_anticheat.py baseline --allow-shrink --reason "..."`), records only
accumulate, and every record is a `baseline-shrink` flag on every verdict. No git, a directory
that is not the checkout's top, or a shallow clone fails (`check-cannot-run`). `Command::new` is
matched path-qualified, `<...>`-qualified and turbofished; `bd` and `git` are allowed by bare name
only; the launcher's run-time `bh` path is allowed only at the call sites pinned in
`LAUNCHER_SPAWNS`, each a `launcher-spawn` flag (a pin whose site is gone fails: a stale pin is a
free slot); exec, `syscall`, `asm!` and interpreter-embedding
APIs (`pyo3`, `Py_Initialize`) fail, as does a spawning or embedding crate dependency in
`crates/*/Cargo.toml`, renamed or not.

**Where it runs.** Besides the Python lane, `crates/beadhive/tests/anticheat_gate.rs` runs
`check` over the real tree from `cargo test` (`uv run --locked --offline python`, `tests/` on
`PYTHONPATH`, plus `--generated $OUT_DIR` so the code `build.rs` generates for `include!` gets the
spawn checks), so a `crates/`-only change, which selects only the rust key, meets the gate. In a
repository checkout it fails closed (no gate script, no `uv`, a refusal, a vacuous verdict); it
skips, with a `SKIPPED` line, only in a `cargo package` tarball, which has no corpus. The release
path runs it too: `just check-oracle-drift`, the first step of `just bump`, runs `check` right after
the drift replay, so a failing anti-cheat gate refuses the bump before the release transaction.

**Stated limits.** The spawn scan reads source text, not data flow: a pinned launcher site is
pinned by its call text, not the value it receives; an argument vector or configuration key built
at run time (`format!` pieces, `concat!` fragments, values read from files) is not interpreted;
what `bd` and `git` do with their own configuration files and hooks is not seen; generated code is
checked only from `cargo test` (the Python lane has no build), and its literal content is not
judged (it is the catalog's help text); the AGF hint (`$OUT_DIR/agf_hint.txt`, compiled in by
`build.rs`) is generated content too and is not scanned at all (`load_generated` reads only
`*.rs`): its integrity rests on `scripts/sync-crate-vendor.py --check` (the vendored copy equals
`src/beadhive/assets/AGF-hint.md`) plus the replay, per the operator's 2026-12-13 decision; a spawning
dependency not on the deny-list is not seen. The baseline history check trusts the history it is
given: a rewritten history (a force-push) is outside it, and is what `--no-ff` landings and
review are for.
