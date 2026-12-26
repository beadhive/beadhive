# Prototype plan for `bh-moy9m0`: native `approve`

**Option A was run** (results in the spike document); option B was not built. The costs below are
the estimates made before.

## What it can and cannot decide

It can measure how long `approve` takes with no Python, which no one has measured. It cannot
show a saving larger than the Python runtime of `approve` (about 3 s a call), so it does not by
itself change the NO-GO in the spike document.

## Scope

The common case only: one open human review gate, `review:pending`, an actor that is not a
warden or releaser, `work.beads.route: api`. Calls, in Python's order: `bd serve` session,
`get_issue`, `bd gate list`, `bd gate resolve`, `get_issue`, guarded label removal, output.

**Faked:** config and hive resolution (path, prefix and route are arguments), actor (`--as`),
write policy and forwarding (assumed off), self-review policy (default), telemetry, the root
callback's warnings. Each faked part makes the prototype faster than a real port would be.

**Disposable hive:** own `HOME` and `BH_HOME` on disk (not `/tmp`), server-mode store,
loopback-only network namespace, planted dummy values. No HQ.

**Measured:** wall and CPU seconds, ten interleaved runs a side on fresh beads, with load;
stdout, stderr and exit status; store changes by diffing `bd export` and `bd history`. Python
side: the installed `bh`, plus a second set from a tree with `bh-yhopnq`, or one ready request
(measured) subtracted and said so.

## Two ways, cheapest first

| | A. Script floor | B. Rust binary |
|---|---|---|
| What | A throwaway script makes the same HTTP and `bd` calls | About 200 to 300 lines outside the tree, using `crates/beadhive`'s `bd_api_v0` by path |
| Gives | The floor: time in `bd`, `bd serve` and Dolt | The same, plus a real native client and output parity |
| Build | None | Cold build 3 to 8 min at 4 jobs; `target/` 1 to 2 GB (other worktrees hold 0.8 to 2.0 GB) |
| Disk | Under 0.5 GB | Under 0.5 GB plus the `target/` above |
| Memory | Under 1 GB (two servers) | 2 to 4 GB while building |
| My time, without waiting | About 10 min | About 25 min |
| Run time | About 10 min | About 10 min |
| Test slot | Not needed | Should hold one: cargo belongs inside the validation slot |

**Proposal:** run A if a measured floor is wanted. Run B only if the operator wants to reopen
the verdict, and only when the host has a free slot and at least 4 GB of memory available.
