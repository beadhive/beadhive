# Diagnostics — `bh doctor`

`bh doctor` prints a status view of the whole workspace and warns about config drift and
stray folders (module: `doctor.py`). It's **informational** — always exits 0.

```sh
bh doctor
```

## Choosing sections

Plain `bh doctor` runs every section. `doctor.skip_sections` (default `[]`) names sections to
skip on a plain run, for example `[warnings, writer_fence]` on a host where they are too slow.
Every skip is named, never silent: text prints `skipped (... use --full)` and `--json` / the
`beadhive://doctor` MCP resource carry a `skipped_sections` map (name -> reason); a skipped
section is empty in that case, which is not a clean result. The `warnings` and `writer_fence`
sections share one writer-fence probe per hive (a fetch plus a history read per cut-over hive),
fanned out across hives. While `writer_fence` is in the skip list, its per-hive findings
(writer fence, unmerged orphans, adopt incomplete) are left out of `warnings` too.

- `bh doctor --section NAME` (repeatable) runs only the named sections, e.g.
  `bh doctor --section warnings` for the full warning list, writer-fence findings included.
- `bh doctor --full` runs every section.
- `doctor.skip_sections: [NAME, ...]` skips those sections on a plain run.

Plain `bh doctor` always refreshes the per-hive bd schema records that `bh hive ready` reads,
even when `warnings` is configured into the skip list.

### bd schema probe {#bd-schema-probe}

`bh doctor` (schema-skew warnings) and `bh hive ready` (the `bd schema version` row) compare each
hive's recorded schema version with what this host's bd supports. bd reports that number only by
creating a store, so bh runs a throwaway `bd init` once per bd binary and caches the result in
`<cache>/bd-schema-version.json`, keyed by the exact `bd --version` output.

That `bd init` is isolated from the host's bd setup, so it never touches a dolt server:

- **Environment.** bd and dolt run with a constructed environment: only `PATH`, `LANG`, `LC_*`,
  `TZ`, `USER` and `LOGNAME` come from the caller. Every `BEADS_*`, `BD_*` and `DOLT_*` name is
  dropped, including `BEADS_DOLT_SHARED_SERVER`, `BEADS_DOLT_SERVER_HOST`/`_PORT`/`_SOCKET` and
  the server credentials.
- **Config.** `HOME`, `XDG_CONFIG_HOME`, `XDG_DATA_HOME`, `XDG_STATE_HOME`, `XDG_CACHE_HOME`,
  `XDG_RUNTIME_DIR` and `TMPDIR` point inside the scratch directory, so no global bd config
  (`~/.beads/...`, `$XDG_CONFIG_HOME/bd/...`) or operator git/dolt config applies. Git reads no
  system config and does not look above the scratch directory.
- **Mode.** The argv is `bd init --prefix schemaprobe<hex> --non-interactive` with no server
  flag. With no flag, env var or config selecting a server, bd uses its embedded engine. bh
  checks the argv and environment before spawning and refuses to run if a server flag or name is
  present. If the new store still records `dolt_mode: "server"`, the probe reports a failure and
  does not query it.
- **Bound.** One 30 s budget covers `bd init` and the read. bd runs in its own process group,
  which is reaped on expiry.

A failed or timed-out probe is reported, never hung on: `bh hive ready` shows the row as
`warn` with `probe failed: <reason>` and keeps running its other checks; `bh doctor` prints one
`local bd schema version: probe failed: <reason>` warning. Failures are not cached, so the next
run probes again. `BH_BD_SCHEMA_FALLBACK` (opt-in, see
[CONFIGURATION](CONFIGURATION.md#bd-schema-probe-fallback)) answers from a table of
measured versions instead; that value is labelled `fallback` and never cached.

## What it shows

- **Config** — resolved `config.yaml` path, the workspace root, and which
  [git-workspace](INTEGRATIONS.md) `workspace*.toml` sources were found (git-workspace is a
  required dep — no on/off flag any more, just whether sources exist).
- **Providers** — the effective set, tagged by source (`config` / `git-workspace` / `both`).
- **Orgs** — name · code (`explicit` vs `auto`) · policy · source · `[excluded]`.
- **Hives** — `managed_repos` with prefixes.
- **Inventory** (counts) — hives registered, git repos on disk, onboarding candidates,
  excluded, untracked git repos, non-repo folders, unrecognized top-level dirs.
- **Fleet Health** — dirty repos (uncommitted working-tree changes), repos with unpushed
  branches, repos with no `origin` remote, stale clones (last commit older than 365 days),
  and total reclaimable disk bytes (no-origin or stale repos, counted once each).
- **Repo-group auth** — (git-workspace only) a per-group table of the git identity that
  actually applies: effective `user.name`/`user.email`, signing key, any `insteadOf` alias, and
  whether an `includeIf gitdir:` block scopes it. Read-only — `bh` never writes git config. See
  [INTEGRATIONS.md — Per-group auth](INTEGRATIONS.md#per-group-auth).
- **Harness** — (`executor`/`transient` hosts only) whether this host's Claude Code
  `bh@beadhive` plugin — the AGF role skills a seat needs to exist at all — is installed.
  Silent for a `viewer` host or one with no role registered yet, same convention as **Seats**.
- **Validation broker** (`--section validation_broker`) — every live local validation broker
  engine on this host (`work.validation_broker.engine: local`): its keys still queued, each with
  what it needs, how long it has waited and which dimensions are short against the free amounts
  of the engine's last host probe, and its running grants with their owners (job, bead and pid).
  Each engine publishes its queue under the validation slot directory, one file per process;
  `uv run python -m beadhive.validation_broker_engine --queue [--json]` prints the same view.
  When memory is short and a RAM-backed `TMPDIR` holds stale scratch (`bh-hermetic-*`,
  `bh-app-*`, `pytest-of-*/pytest-*` untouched for an hour), it names that as the likely cause
  and points at the sweep (bh-x2g6v, bh-nw73c). A key that waits also prints this to the gate's
  output: after 10 seconds, then every 5 minutes while it still waits.
- **Run-record index** (`--section run_store_index`) — per hive on the `sqlite` run-store
  adapter, whether `<git-private>/validation/index/runs.sqlite3` still matches the manifests: a
  directory listing, plus a bounded deterministic sample of manifests compared with their rows.
  Drift is a warning naming the differing runs and the rebuild command. Silent on the
  `filesystem` adapter or with no index; read only (never creates the index, never writes a
  manifest). See [the how-to](runbooks/run-record-index.md).
- **Warnings** — orgs missing from `config.yaml`, required-org prefix violations, prefix
  collisions, git repos git-workspace isn't tracking, folders with no git repo, unrecognized
  top-level folders, hives missing a local `.beads/`, workspace-lock.toml paths nested deeper
  than `<group>/<org>/<repo>` (which `orca discover_repos` won't find), and repo groups with
  missing or shared auth. Excluded orgs are skipped to keep the signal clean.

## How it works

It diffs three sources:

- a **filesystem scan** under recognized provider dirs (`<provider>/<org>/<repo>`),
- **`git workspace list`** (what git-workspace tracks),
- the **registry** (`managed_repos`).

It degrades gracefully: without any `workspace*.toml` sources, the provider/org sections are
empty; without the `git-workspace` binary itself, the "untracked" detection is skipped. The
filesystem scan, registry checks, and warnings still run. See
[Scope & gating](INTEGRATIONS.md#scope--gating).

## Timings (bh-8nnh7)

`bh doctor --json` always carries a `timings` object: per-section wall-clock cost in
milliseconds from a monotonic clock (`time.monotonic()`), plus a `total`. It's metadata for
attributing doctor's cost, not a substitute for real tracing (see `bh-13spb`) — a dict of
numbers, nothing more. `bh doctor -v`/`--verbose` also prints it under the text report,
sorted worst-first; the default text report is unchanged. The same object backs the
`beadhive://doctor` MCP resource, so all three consumers (text, `--json`, MCP) read one
measurement.

Measured on this host (2026-08-18, 22 hives, warm cache, `bh doctor -v`): total 48.8s, with
`seats` (13.1s), `node_id` (9.0s), `beads_role` (8.6s), `warnings` (6.8s), and
`prefix_mismatches` (5.0s) accounting for the bulk of it — each of those sections calls out
to `bd`/git per hive, so their cost scales with fleet size. `molecules` (3.3s) and `dispatch`
(1.6s) are the next tier down; every remaining section is sub-second. Instrumentation
overhead is negligible: the sum of the `timings` values (48752.5ms) matched an outside
`time.monotonic()` wrapper around the whole call to within noise on both a warm run (48.8s)
and a cold run (62.7s vs the bead's independently-measured 62.6s).

## See also

`bh hive survey` provides a per-repo table with DIFFICULTY ratings for onboarding triage —
complementary to `bh doctor`'s aggregate Fleet Health counts. Run
`bh hive survey --available` to triage the unregistered candidates surfaced by `bh doctor`'s
Inventory section; `bh hive survey --sort difficulty` ranks them easiest-first.
See [HIVES.md — bh hive survey](HIVES.md#bh-hive-survey) for the full column reference and
DIFFICULTY semantics.

## Deferred

- `bh doctor --strict` — non-zero exit on warnings, for CI.
