# Native `bh`: what the Rust shim answers itself

The `bh` shim answers some commands without starting the Python payload (Rust ADR Decisions 4
and 9). A command is answered natively only when the shim can prove that the payload, started
with the same environment in the same directory, would print the same bytes and exit with the
same status. Otherwise the shim delegates: it hands the invocation to the payload untouched, and
nothing has been printed yet. `BH_NATIVE=0` (or any value other than empty) sends every command
to the payload.

On a trusted `hq.route: api` host the shim can also answer from the payload's own cache of the
effective config: the schema-2 entry ([HQ.md](HQ.md#config-cache-schema-2), option (b) of
[the native fleet options spike](spikes/bh-bevbqq-native-fleet-options.md)). This page records
the audit of that path (bh-6f57nv): what each native op reads of a merged payload, how each row
of the spike's section 6 behaves on both sides, how a native answer is written, what is still
not closed, and how to measure the factory's real hit rate.

## Per-op audit {#per-op-audit}

On an HQ host the hives come from the fleet (`managed_repos` is fleet-only), so every value a port
reads may come from a merged payload. A verified entry waives where the config came from, never
its shape: the payload with its `hq` section set aside must be a document the strict native
subset admits (`crates/beadhive/src/native/config/subset.rs`, `payload_refusal`). The subset lists
each key with a shape at least as strict as Python's: names are ASCII `[A-Za-z0-9._-]`, prefixes
`[a-z0-9-]`, commands printable ASCII, integers in range and never booleans or floats, no nulls,
no other section, no duplicate hive. `hq` is the one free section, and only `config get` prints
from it.

| Op (catalog name) | Reads | Answers when | Delegates on (reason) |
|---|---|---|---|
| `config get` (`config.get`) | Any key of the effective config (the host layer, or a verified entry's merged payload); `hives.<id>.<key>` through `managed_repos` (`prefix`, `provider`, `org`, `repo`, flexible match). | The payload (its `hq` aside) is in the subset, and the value is a boolean, text (any character; a CSI sequence is stripped as it is written off a terminal, as `click.echo` does), an integer, `null`, or a list or mapping (`json.dumps`: float `repr`, ASCII escapes). | `an effective config outside the native subset (its hq section aside)`; `a non-integer number` (a float scalar); `a payload integer wider than 64 bits`; a key that is not set; `--scope fleet`; `--scope host` on a hit; a `plugins` or `backfill` key with `--hive`; text outside ASCII under a locale that is not UTF-8. |
| `worktree path` (`worktree.path`) | `managed_repos` (`provider`, `org`, `repo`, `prefix`); `BH_WORKTREES`; without `--hive`, git's top level. | The payload is in the subset and the hive's fields are plain path segments; the payload's refusals (no hive, no managed worktree) are answered in its words. | `an effective config outside the native subset (its hq section aside)`; no `BH_WORKTREES`; without `--hive`: a `GIT_*` variable outside the allowed few, a git that may trace, a locale that is not UTF-8 (all before git runs). |
| `hive context` (`hive.context`) | `managed_repos` (`provider`, `org`, `repo`, `prefix`, `kind`); git's top level under `GIT_WORKSPACE`. | The payload is in the subset; an entry without `kind` or `prefix` is Python's swallowed `KeyError` (silent exit 0), and so is any git failure. | `an effective config outside the native subset (its hq section aside)`; a `GIT_*` variable or a git that may trace; a text answer under a locale that is not UTF-8 (before git runs). |
| `work brief` (`work.brief`) | Off a hit: `managed_repos`, `work.validate_cmd` (hive, then host). On a hit: nothing. | Off a hit, as Python prints it (`str()` of a number, boolean or `None`; a CSI sequence stripped as written). | On a hit, before any process: `a bd read on a verified entry hit (a bd read is not free of effects: only the payload runs it)`. Off a hit: a locale that is not UTF-8 or a git that may trace (before git runs). |
| `work issue`, `work list`, `work ready` (`work.issue`, `work.list`, `work.ready`) | Off a hit: `managed_repos`. On a hit: nothing. | Off a hit, written as Python's buffers write a forward ([below](#writing)). | On a hit, before any process: the `bd` read reason above. Off a hit, before git: a locale that is not UTF-8, a git that may trace, an interpreter whose buffering is not measured. |
| `work show` (`work.show`) | Nothing. | Never: not native-owned. | `not native-owned` |
| `bh bd` passthrough (`bd`), routed or not | The host layer only (`passthrough.bd_enabled`, `managed_repos` for routing), never an entry. | A host the native loader reads itself. | On every HQ host: `the fleet layer may take part (an HQ checkout exists)` (or the subset's refusal of the `hq` section). |
| `config set`, `config unset` (`config.set`, `config.unset`) | The host layer only, never an entry. | A host the native loader reads itself. | On every HQ host, as the passthrough. |
| `bh --version` (no catalog operation) | Nothing. | Always: the embedded lockstep version, which is what the payload prints on an HQ host too. | (never) |

The table is checked: `crates/beadhive/tests/native_effective_entry.rs` names every native-owned
operation of `tests/oracle/native-owned.json` (and `--version`) against this table, and holds each
row to Python in planted worlds:

- `every_op_reads_a_merged_payload_as_python_does_or_delegates`: an `hq` section holding text
  with non-ASCII, quotes, a backslash, a newline, a tab and a control character, a float, a
  large float, a null, a boolean and nested mappings; every read answers Python's served bytes
  (split and with both streams merged) or delegates for the reason above;
- `a_payload_value_outside_its_shape_delegates_every_read_port`, and the `hive_match`, `kind: hq`
  and wide-integer worlds: one out-of-shape value per world (a hive name with a space and a
  non-ASCII letter, a validation command with a tab, a null `kind`), each written into a real
  answerable entry by Python, and every op delegates.

## Section 6, row by row {#section-6}

`every_section_6_row_answers_as_python_serves_or_delegates` writes one real entry with Python,
then for each row puts the world back, changes it as the row says, and asks both sides. "Python
hits" means Python serves the entry; "reads live" means it would read HQ instead. A native answer
is always Python's served bytes; where native delegates while Python hits, native is stricter.

| Row | Python | Native |
|---|---|---|
| baseline | hits | answers |
| fleet published from another host, inside the window | hits (both stale, by design) | answers |
| fleet published from another host, after the window | reads live | delegates: `outside the entry's validity window` |
| a clock behind the entry's fetch | reads live | delegates: `outside the entry's validity window` |
| host config edited (a comment) | hits | delegates: `HOST file bytes that are not the entry's` (stricter) |
| restore floor rewritten | reads live | delegates: `a restore floor that moved` |
| restore floor open to others | reads live | delegates: `a restore floor that is not an owner-only regular file` |
| learned fleet default changed | hits | delegates: `a fleet state input that changed` (stricter) |
| `BH_HQ_AUTHORITY_MODE=signed` | reads live | delegates: `a BH_* variable the native ports do not implement` |
| `BH_HQ_ROUTE` set | hits | delegates: the same (stricter) |
| `BH_HQ_CONFIG_CACHE=off` | reads live | delegates: the same |
| another `BH_CONFIG` (same bytes) | hits | delegates: `an entry written under another selecting environment` (stricter) |
| same-host config write (entries dropped) | reads live | delegates: `no entry in the entry directory` |
| entry unparsable | reads live | delegates: `an entry that does not parse as a JSON object` |
| entry open to others | reads live | delegates: `an entry that is not an owner-only regular file` |
| entry a symbolic link | reads live | delegates: the same |
| entry directory open to others | hits | delegates: `an entry directory that is not this uid's, a symlink, or open to others` (stricter) |
| stale entry | hits (Python ignores the native fields) | delegates: `a stale entry` |
| editable payload | hits | delegates: `an entry an editable payload wrote` |
| startup nudges recorded | hits | delegates: `an entry whose writer printed, or has not counted, config diagnostics` |
| payload digest mismatch | reads live | delegates: `a payload that does not match its digest` |
| schema 1 entry | reads live | delegates: `an entry of another schema` |
| payload release changed | not run (another release's payload) | delegates: `an entry another payload derived` |
| `BH_NATIVE=0` (the fallback) | hits | delegates: `BH_NATIVE forces the Python payload` |

## How a native answer is written {#writing}

`crates/beadhive/src/native/pyio.rs` models what CPython does with the payload's writes, so the
order a reader of both streams sees (a terminal, `2>&1`, an agent's capture) and the end of a
command whose stream cannot be written match the payload's:

- An echo (`typer.echo`) writes and flushes, after stripping `ESC [ [;?0-9]* <letter>` when the
  stream is not a terminal. The authority banner is a flushed `print` (no strip).
- A `bd` forward (`work issue`, `list`, `ready`) is `sys.stdout.write` and `sys.stderr.write`:
  the text layer holds under 8192 bytes, `sys.stderr` and a terminal's `sys.stdout` flush at a
  newline, and the buffer below holds up to its size (`st_blksize`, a pipe's 4096, on 3.11 and
  3.12; `max(min(st_blksize, 8 MiB), 128 KiB)` on 3.14). At exit the payload's logging flushes
  stderr first (`logging.shutdown`), then the interpreter flushes stdout, then stderr. So a
  small forwarded stdout comes after all of bd's stderr and the `work ready` hint, and 8192
  bytes or more (128 KiB on 3.14) come first.
- A write that fails inside the verb (a closed pipe) ends it: click exits 1 and nothing after it
  is written (the `layer: config` line of `config get --hive` included). A forwarded stdout that
  cannot be flushed at exit exits 120 with the interpreter's own two lines on stderr (their
  wording differs between 3.13 and 3.14).

These rules were measured on CPython 3.11, 3.12 and 3.14. A forward needs the payload's
interpreter version, read from its `site-packages` path (or a dev checkout's `.venv`) before
`bd` starts; any other version, or no payload found, delegates there. Echo answers do not depend
on the version.

`off_a_hit_a_bd_forward_is_written_as_pythons_buffers_write_it` and
`off_a_hit_an_echoed_answer_or_refusal_is_pythons` hold 30 reads to the payload, split, merged,
with stderr closed and with stdout closed. Their tables (`OFFHIT_FORWARDS`, `OFFHIT_ECHOES`)
include `worktree path` without `--hive` inside a hive, outside one and in a managed worktree;
`hive context` in a hive, outside one and in an unregistered repository; and `config get`'s
refusals (`--hive` with `--scope`, a bad `--scope`). The replay corpus (`tests/oracle/corpus`)
was not re-recorded for them: recording builds its hive fixtures with the installed `bd`.

## Decided before `bd` runs, and what is still open {#residuals}

A `bd` read is not free of effects (bd 1.3.4's `list`, `ready` and `show` without `--json` may
print a tip and record it as shown), and the payload, handed a delegation, runs `bd` again. So
every delegation of the `bd` reads is decided before `bd` starts: the locale, a git that may
trace, the interpreter, `--claim` and the API route of `work ready`, the forward marker. Once
`bd` has run, the port answers what Python would print: universal newlines for a carriage
return, `(-N) & 0xff` for a signal, the engine's timeout result (status 124,
`bd <args> timed out after 120s`, no stdout) past the 120 s bound, `✗ no such bead` for a brief
whose `bd show --json` failed or printed what `json.loads` refuses. Likewise every delegation a
git query cannot change is made before git runs, and `hive context` answers every git failure as
Python's silent exit 0. The `git` query of the hive resolution is bounded (2 minutes), as `hive
context`'s already was.

What is not closed, and why:

| Residual | What happens | Why it stays |
|---|---|---|
| `bd` output that is not UTF-8 | Native delegates after `bd` ran; the payload runs `bd` again, then its decode raises (a traceback). | The traceback names the payload's files and lines; it cannot be reproduced. bd writes Go strings from a utf8mb4 store, so this needs a corrupt store. |
| A brief field that is a list or a mapping | Native delegates after `bd show --json` ran. | Python prints `repr()`. `--json` prints no tip, so the second run costs time only. |
| A non-ASCII digit in `work ready`'s truncation notice | Native delegates after `bd` ran. | Python's `\d` matches any decimal digit; bd prints ASCII. |
| A `git` query past its 2-minute bound | Native delegates; the payload runs the query again and waits. | The payload has no bound; the shim must not hang forever. |
| Git tracing set in a git config file (`trace2.*Target` in `~/.gitconfig`, `GIT_CONFIG_GLOBAL`, the system or repo config) | A delegation after a git query (a forward marker, a worktree probe that raises, a git past its bound, a top level that is not UTF-8) records the query twice; a native brief records one query fewer than the payload (its `_bead_kind` runs `git show-ref`). | The shim does not read git's configuration; tracing through the environment (`GIT_TRACE*`, `GIT_CONFIG_PARAMETERS`, `GIT_CONFIG_COUNT`) delegates before git. |
| A write error other than `EPIPE` (`ENOSPC` on `/dev/full`) | Native exits as for a closed pipe (1 inside the verb, 120 at exit). | Python raises out of click's handler and prints a traceback. |
| A forwarding port on an interpreter other than 3.11, 3.12 or 3.14 | Delegates before `bd`. | Unmeasured buffering and exit wording. |

## Measuring the factory's hit cost and hit rate {#measure}

This is an operator procedure, read-only apart from the counter's own marker and log. No test
runs it, and nothing here should be run against the live factory from CI or an agent's check.

The evidence is the fallback counter (bh-fveysw, `crates/beadhive/src/native/counter.rs`,
[CONFIGURATION.md](CONFIGURATION.md)): one tab-separated line per `bh` invocation in
`<BH_HOME>/native/invocations.log` (`1`, Unix seconds, `native` or `delegated`, the operation,
the delegation reason or `-`).

1. **Switch the counter on** for the factory's home, for every process that shares it:
   `touch "$BH_HOME/native/counter.on"` (create `native/` first if it is missing). Note the time.
2. **Let a representative window run** (a working day), then copy the log aside:
   `cp "$BH_HOME/native/invocations.log" /some/scratch/` (and `invocations.log.1` if it rotated).
3. **Hit rate.** On an HQ host the strict host layer is always refused (it has an `hq` section),
   so every `native` line of `config.get`, `worktree.path` and `hive.context` is a verified entry
   hit. The reasons of the `delegated` lines say why the others missed. The per-operation
   shares, then the reasons by count:

   ```sh
   python3 scripts/native-fallback-share.py --log /some/scratch/invocations.log
   awk -F'\t' '$3 == "delegated" {print $4 "\t" $5}' /some/scratch/invocations.log \
     | sort | uniq -c | sort -rn
   ```

   The entry's own misses are the reader's refusals (the native column of
   [Section 6](#section-6): `outside the entry's validity window`, `no entry in the entry
   directory`, `HOST file bytes that are not the entry's`, ...); `a bd read on a verified entry
   hit ...`, `a BH_* variable the native ports do not implement` and the setup gate are
   delegations of the op, not misses of the entry. The hit rate of an op is its `native` count
   over `native` plus its entry misses.
4. **Per-call cost of a hit.** In a hive checkout on the factory, with a fresh entry (the window
   is 30 s, so refresh it with one payload run first), time a batch of native calls, check the
   log says they were all `native`, and compare a batch the payload answers:

   ```sh
   BH_NATIVE=0 bh config get work.max_commits >/dev/null   # the payload refreshes the entry
   time (for i in $(seq 20); do bh config get work.max_commits >/dev/null; done)
   tail -n 20 "$BH_HOME/native/invocations.log" | cut -f3 | sort | uniq -c   # expect 20 native
   time (for i in $(seq 20); do BH_NATIVE=0 bh config get work.max_commits >/dev/null; done)
   ```

   Divide each total by 20. Repeat a few times at different hours; a batch that straddled the
   window's end shows `delegated` lines (`outside the entry's validity window`) and is discarded.
5. **Switch the counter off**: `rm "$BH_HOME/native/counter.on"`.

The spike measured about 2.7 ms per hit on a planted world; the factory numbers replace that
estimate.
