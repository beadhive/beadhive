# Spike `bh-h4a82k.8`: a read that wakes an expired defer, on a non-writer bd 1.4.0 replica

**Bead:** `bh-h4a82k.8` · **Seat:** `dev/defer` · **Molecule:** `bh-h4a82k` (bd 1.4.0 on the
/v0 HTTP API)
**Feeds decision on:** `bh-sdm68x` (GO/NO-GO on migrating the real bd to 1.4.0). A pre-GO item.
**Raised by:** [`bh-wu4iq3`](bh-wu4iq3-bd-1-4-0-migration-rehearsal.md), section 5, "Reads can
write".
**Test lane reused:** [`bh-2jtgy2`](bh-2jtgy2-bd-1-4-0-test-lane.md).

Run on 2026-12-16 on the x86_64 Linux factory. Production stays on bd 1.3.4; no pin moved. bd
1.4.0 ran only as the test binary `/home/bees/.local/lib/beadhive/bd-test-1.4.0/bd` (`bd version
1.4.0 (98652e20e)`), never on `PATH`, and only against fresh scratch stores inside the isolation
fence.

## Verdict

**No bh read fails on a non-writer replica. Nothing needs containing. GO on this item.** On a
replica whose `bh_local_ident` is not the hive's `bh_writer`, a bd 1.4.0 ready-front read tries to
wake the expired defer, the write guard refuses the UPDATE, bd rolls it back, prints one warning
line on stderr and answers the read with exit 0. The answer is the one bd 1.3.4 gives on the same
data (its CLI): the expired-defer bead stays out of the ready list until the writer wakes it. The
replica's head, working set and rows do not move. The writer still wakes the bead on its own
ready-front reads (CLI and API route). A forwarded checkout reads on the primary, so its ready read
wakes the bead there.

**Found on the way: this is not new in 1.4.0 for the API route.** `bd serve`'s `GET
/v0/beads/ready` already wakes expired defers on bd **1.3.4**, the production pin, and the default
`work.beads.route` (`api`) sends `bh work ready --json -n 0` there. So today's writers already
commit `bd: wake N expired defer(s)` on API ready reads, and today's non-writer replicas already
have that wake refused by the guard, logged only in the service's `serve.log`. Nothing failed
before and nothing fails now. 1.4.0 adds the same sweep to the CLI reads (`bd ready`, `bd list
--ready`), which is what the rehearsal saw.

| Check (acceptance) | Result |
|---|---|
| Matrix | every bh read path on a non-writer replica with an expired defer: recorded below |
| bh reads | none fail on a non-writer replica (exit 0 everywhere, replica unchanged) |
| Writer | the wake still happens on the writer: CLI and API route on 1.4.0, API route on 1.3.4 (tested) |
| Live stores | untouched (see [below](#live-stores-untouched)) |

## Question

bd 1.4.0 changed defer semantics (CHANGELOG: *"expired dated defers now AUTO-WAKE on ready-front
reads and claims (#5386)"*). A defer with a date is a snooze: once the date passes, the next
ready-front read returns the bead to `open` and commits `bd: wake N expired defer(s)`. The
rehearsal saw that commit on real data. On a cut-over hive only the writer may write `main`; every
other replica's triggers refuse (`bh-guard: this replica is not the bh_writer for main`). What
does each read bh drives do on such a replica: fail, succeed without waking, or wake and get
refused?

## Method

The test is [`tests/test_bd_read_wake_int.py`](../../tests/test_bd_read_wake_int.py) (marked
`integration` and `dolt_server`). It runs on whichever bd the run uses, and asserts the 1.3.4
answer or the 1.4.0 answer by the binary's version. It is added to the bd test lane's
`INTEGRATION_CORE`, so `just test-bd-next integration` runs it on the test binary.

- **The stores.** One `harness.writer_fencing.Cluster` of two server-mode bd frames, each with
  its own HOME, Dolt root and `dolt sql-server`, sharing a `git+file://` remote, all under the
  fence's private scratch directory. `w` gets the product fence (`fence_data.FenceNode.install`,
  44 triggers) and `bh_local_ident = w`. On `w`: an open bead, an epic with one child, and two
  beads deferred to 2020-01-01 (`bd defer <id> --until 2020-01-01`: bd warns that the date is in
  the past and keeps it). `w` commits and pushes; `r` pulls and provisions `bh_local_ident = r`.
  A write on `r` is refused by the guard (checked by the fixture). In the 1.4.0 run every store
  is created by bd 1.4.0, so `r` is the non-writer **v74** replica (the test asserts the schema).
  Nothing is migrated.
- **The bh reads.** The real `bh` CLI in process (`typer.testing.CliRunner`), with the registry
  pointed at the frame's checkout and every bd it spawns pointed at that frame's server. The
  hive's Beads route (`work.beads.route`) is `cli` for the CLI-route reads and `api` (the default)
  for the API-route reads, which go to a `bd serve` started on the frame's own store.
- **The forwarded case.** The `tls_hive` / `operator_replica` fixtures of
  `tests/test_hive_forward_int.py`: a TLS primary `p` with the fence installed, an operator
  checkout whose own replica names `p` as writer, pointed at `p` (`hive_forward.repoint`)
  through a narrow `fwd-op` forwarder login.

### Commands run

```sh
# the test, on the 1.4.0 test binary and on the pinned 1.3.4 (control), fenced, one slot
export TMPDIR=/home/bees/scratch-builds/h4a82k8/tmp
light-lane bash -c '
  BH_TEST_BD=/home/bees/.local/lib/beadhive/bd-test-1.4.0/bd ./scripts/isolate --profile gate -- \
      uv run --no-sync pytest tests/test_bd_read_wake_int.py -n 0 -s -q
  ./scripts/isolate --profile gate -- uv run --no-sync pytest tests/test_bd_read_wake_int.py -n 0 -s -q'
```

Result: **11 passed on bd 1.4.0** and **11 passed on bd 1.3.4** (about 94 s each), each
printing the `matrix:` lines the tables below are taken from. An exploratory probe (the same
two-frame cluster driven by raw bd and a raw Beads session, run the same way on both versions)
came first; the test replaced it and is the reproducible artifact.

## The matrix

### bh reads on the non-writer replica `r`

Fixture: `r` is a 1.4.0 store at schema **v74** in the 1.4.0 run (v66 in the 1.3.4 control).
"Unchanged" means `r`'s `HEAD`, its `dolt_status` (empty) and both deferred rows (`deferred`,
`defer_until` 2020-01-01) are byte-for-byte what they were before the read. Every row below holds
on both versions unless the 1.4.0 column says otherwise.

| bh read | Route | What bd runs | bd 1.4.0 | bd 1.3.4 (control) |
|---|---|---|---|---|
| `bh work ready` | CLI | `bd ready` | exit 0, expired beads not listed, `r` unchanged; **bd's wake warning passed through on stderr** | exit 0, not listed, unchanged, silent |
| `bh work ready --json` (capped) | CLI | `bd ready --json` | same as above; stdout is clean JSON | same as above, silent |
| `bh work ready --json -n 0` | CLI (`work.beads.route=cli`) | `bd ready --json -n 0` | same as above | silent |
| `bh work ready --json -n 0` | API (`work.ready.list`, the default route) | `GET /v0/beads/ready?limit=0` on `r`'s `bd serve` | exit 0, not listed, `r` unchanged, nothing on stderr; the refusal is in `serve.log` | **the same, also on 1.3.4**: its service tries the wake too |
| `bh work list --json` | CLI | `bd list --json` | exit 0, rows `deferred`; no wake tried | same |
| `bh work issue <id> --json` | CLI | `bd show <id> --json` | exit 0, `deferred`; no wake tried | same |
| `bh work readiness <epic> --json` | CLI | `bd show <epic> --children --json`, `bd ready --include-ephemeral [--explain] --limit 0 --json` | exit 0, `r` unchanged; bh parses stdout only, so bd's warning is not shown | same, silent |
| `bh work schedule <epic> --json` | CLI | `bd list --parent <epic> --limit 0 --json` | exit 0, `r` unchanged; bh parses stdout only | same |
| `bh work schedule <epic> --json` | API (`work.issue.list`) | `GET /v0/beads/issues?parent=<epic>` | exit 0, `r` unchanged | same |

Not run separately, same outcome by construction: the Rust front end's `bh work` read ports
(`crates/beadhive/src/native/ops/work_read.rs`) run the same `bd -C <hive> <args>` argv as the
Python payload and hand stdout and stderr back as captured (any failure delegates to the payload);
the MCP `work.ready` resource (`bd_cli.ready_rows`) and the dispatch state read
(`bd.json(["ready", …])`) keep bd's stdout only. None of them fails on a refused wake, because bd
exits 0.

### Raw bd and the Beads API on `r`

The raw reads are the `parametrize`d test (`test_raw_bd_reads_on_the_replica_…`) plus the
probe. The warning, verbatim (the bead id varies):

```text
warning: defer-wake sweep skipped: wake expired defer fx-21f: Error 1644 (45000): bh-guard: this replica is not the bh_writer for main
```

`bd serve` logs the same refusal through its repository layer, on both versions:
`warning: defer-wake sweep skipped: WakeExpiredDefers: db: IssueSQLRepository.WakeExpiredDefers:
wake expired defer fx-1so: Error 1644 (45000): bh-guard: …`.

| Read on `r` | bd 1.4.0 | bd 1.3.4 |
|---|---|---|
| `bd ready --json` (also `-n 0`) | exit 0, expired beads not listed, **wake tried, refused, warning on stderr**, `r` unchanged | exit 0, not listed, no wake tried |
| `bd list --ready --json` | as `bd ready` | no wake tried |
| `bd --readonly ready --json` | exit 0, same rows, **no wake tried, no warning** | the same |
| `bd count`, `bd count --json` | exit 0, no wake tried | the same |
| `bd list --json` | exit 0, rows `deferred`, no wake tried | the same |
| `bd show <id> --json` | exit 0, `deferred`, no wake tried | the same |
| `GET /v0/beads/ready` (`ready.list`, limit 0 and 100) | 200, not listed, wake tried and refused (in `serve.log`) | **the same** |
| `GET /v0/beads/issues`, `GET /v0/beads/issues/{id}` | 200, `deferred`, `r` unchanged | the same |

A write on `r` (`bd update <id> --notes …`) is refused by the guard on both versions; that is the
fixture's proof that `r` is a non-writer.

### The writer `w`, and a forwarded checkout

| Read | bd 1.4.0 | bd 1.3.4 |
|---|---|---|
| `bh work ready --json` on `w` (CLI route) | exit 0, the expired bead **listed as `open`**, `defer_until` cleared, `w`'s head is `bd: wake 1 expired defer(s)`, no warning | exit 0, bead stays `deferred`, not listed (1.3.4's CLI does not wake) |
| `bh work ready --json -n 0` on `w` (API route) | exit 0, bead listed `open`, head `bd: wake 1 expired defer(s)` | **the same**: 1.3.4's service wakes too |
| forwarded `bh work ready --json` (an operator checkout pointed at primary `p` through the `fwd-op` login) | exit 0, bead listed `open` and open in `p`'s data; bd prints `post-tx dolt commit failed for "bd: wake 1 expired defer(s)" (data already committed; change rides the next dolt commit): … Error 1142 (42000): command denied to user 'fwd-op'@'127.0.0.1'`; `p`'s head does not move, `issues` and `bh_write_mark` wait in its working set; the operator's own replica is not written | exit 0, bead stays `deferred` |

So the wake still happens where it should: on the writer, by the writer's reads (both routes on
1.4.0; the API route on 1.3.4 already), and by a forwarded read, which is a read on the writer.

## What this means for the cutover

1. **Nothing fails, and the data is safe.** The guard does what it was built for: the replica's
   wake is refused and rolled back, so a non-writer never commits a wake and never diverges from
   the writer. A refused wake leaves no working-set change behind.
2. **The replica's ready view lags the writer's, as it does for any write.** Until the writer
   runs a ready-front read (and the replica pulls), an expired-defer bead is still `deferred` on
   every other replica and is not in their ready lists. That is what a non-writer shows today on
   1.3.4 (its CLI never wakes; its service's wake is refused), so nothing regresses. Note for
   `bh-sdm68x`: the wake needs a ready-front read on the writer (or through a forwarded checkout).
   A dispatcher that runs `bh work ready` on the writer's frame, or forwards to it, does that on
   its own.
3. **One stderr line per ready-front read on a non-writer.** `bh work ready` (human and `--json`,
   CLI route) passes bd's stderr through, so the operator or an agent sees
   `warning: defer-wake sweep skipped: wake expired defer <id>: Error 1644 (45000): bh-guard: this
   replica is not the bh_writer for main` while the exit is 0 and stdout is clean JSON. `bh work
   readiness` and `bh work schedule` parse stdout only and show nothing; on the API route the line
   goes to the service's own `serve.log`. It names the guard, which can read as an error. If that
   is judged noise, bd already has the switch: `bd --readonly ready` skips the sweep silently and
   answers the same rows (measured on 1.4.0; 1.3.4 accepts the flag with the same rows). Not
   applied here: it changes the argv of every bh ready read, which the byte-for-byte route
   contracts pin, and it would also stop the wake on the writer if applied without a writer
   check. A follow-up can add it for non-writer replicas only, if the operator wants it.
4. **A forwarded ready read wakes on the primary, and the commit waits.** The forwarder login has
   no `DOLT_COMMIT` right by design (option A), so bd prints `post-tx dolt commit failed for "bd:
   wake 1 expired defer(s)" (data already committed; change rides the next dolt commit)` and the
   wake sits in the primary's working set until the primary's next commit, exactly like every
   other forwarded write. The read answers 0 with the woken bead in it.
5. **`bd count` never wakes.** The rehearsal named "a read (`count` or `ready`)"; here `count`,
   `list` and `show` never try on the replica (no warning, `r` unchanged). The sweep runs on
   `ready`, `list --ready` and `GET /v0/beads/ready` (measured) and, per the CHANGELOG, on claims.
   The rehearsal's `count` commit most likely came from the `ready` read run next to it.

## Upstream-style note (for the decision, not filed)

bd offers an option (`--readonly`), so no upstream change is needed for bh. For the record, the
note a bd user without bh's guard would want:

> **bd 1.4.0: a ready-front read on a store that refuses writes warns on every call.** When the
> defer-wake sweep's UPDATE is refused (a read-only replica, a trigger, a missing privilege), bd
> prints `warning: defer-wake sweep skipped: …` on stderr on every `bd ready` / `bd list --ready`
> and retries on the next read. The read itself is correct. Asks: a config key to turn the
> auto-wake off per workspace (today only the global `--readonly` flag skips it, and that also
> blocks every other write of the invocation), and a quieter report once the same refusal repeats.

## Live stores: untouched

- Every command that opened a store ran inside `scripts/isolate --profile gate` (tmpfs `HOME`,
  the live data dir read-only, no route to `127.0.0.1:3308`), against stores the test or probe
  created under `/home/bees/scratch-builds/h4a82k8/tmp`.
- No live server, live store, real `~/.beadhive` config or running `bd serve` was opened. Nothing
  was migrated: the 1.4.0 lane's stores are created by 1.4.0 (`bd init`), never migrated.
- No credentials were used. The forward fixture's password is the fixture's own planted dummy.
