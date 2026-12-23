# MCP — `bh mcp serve` / `bh-mcp`

`bh` exposes a FastMCP server over stdio for MCP clients. It is an **optional extra** — the
core CLI works without it.

## CLI vs MCP

Use MCP tools only when structured I/O is the advantage — passing a typed spec in and getting
structured results back, with no temp-file marshalling or CLI-string scraping. Simple and bulk
commands offer no such advantage; they stay CLI-only.

**Token-efficiency policy:** the MCP tool surface is intentionally minimal. Agents running
simple commands (`bh sync`, `bh doctor`, `bd …`) should call the CLI directly. MCP tool
docstrings point to the CLI for everything not on the exposed list.

## Install

FastMCP ships as a core dependency of `bh`, so the MCP server is available from a plain
install. Add the `[otel]` extra so the server can also export OpenTelemetry signals (see
[OBSERVABILITY.md](OBSERVABILITY.md)). Only a broken install (fastmcp somehow missing)
makes `bh mcp serve` and `bh-mcp` print a friendly error and exit 1; the observaloop
integration then reports unavailable.

The native routes ([INSTALL.md](../INSTALL.md): the installer script, Homebrew or cargo binstall)
put the core `bh` on the host, and the MCP server is part of it. The `[otel]` extra is a Python
extra and **needs the legacy uv fallback** today
(no longer the path forward), because the native routes install the
core payload only and give you no way to add an extra to it:

```sh
uv tool install --force 'beadhive[otel]'   # legacy fallback, for this extra only; or: pip install --upgrade 'beadhive[otel]'
```

A long-running host (daemon, frame) on the release pointer does not use this command to upgrade;
see [HOST-RUNTIME.md](HOST-RUNTIME.md#bootstrap-a-host).

`just install` (the development recipe) installs the `[otel]` extra automatically.

## Run

```sh
bh mcp serve   # bh subcommand (stdio, blocking)
bh-mcp         # standalone console-script (same)
```

Both print a friendly error and exit 1 only if fastmcp is missing (a broken install).

## Distributed via the agf plugin

The `bh` MCP server is bundled with the `agf` Claude Code plugin and registered automatically
at user scope when the plugin is installed. No manual `claude mcp add` step is needed.

```sh
# install the plugin — registers the bh MCP server at user scope
claude plugin marketplace add <path-to-workspace>
claude plugin install agf@workspace --scope user

# confirm registration
/mcp   # bh should appear as "connected"
```

The server uses the `.mcp.json`-at-root convention (Claude Code auto-discovers it):

```json
{
  "mcpServers": {
    "bh": { "command": "bh-mcp", "args": [] }
  }
}
```

The plugin launches the server via the `bh-mcp` console-script entry-point rather than
`bh mcp serve`.  The distinction matters: `bh mcp serve` is gated behind the
`bh setup check` cache and exits 1 before the MCP handshake when that cache is
absent or stale (producing an opaque `-32000` in the client).  `bh-mcp` has no such
gate — it answers `initialize` cleanly regardless of cache state, and fails gracefully
with exit 1 + a reinstall hint only when fastmcp is missing (a broken install).

Because fastmcp is a core dependency, a normal install starts the server; only a broken
install (fastmcp missing) makes `bh-mcp` exit 1 with a friendly error while the plugin
still declares the server. `bh doctor` reports whether fastmcp and the plugin declaration
are in place.

### Enable / disable

| Method | Command / setting |
|---|---|
| Disable in `/mcp` | Toggle the `bh` entry off in the Claude Code MCP panel |
| Disable plugin | `claude plugin disable agf@workspace` (removes all plugin-provided servers) |
| Re-enable | `claude plugin enable agf@workspace` or toggle in `/mcp` |
| Fine-grained | `enabledMcpjsonServers` / `disabledMcpjsonServers` in Claude Code settings |

### CLI vs MCP — when to use each

Prefer the **CLI** for simple, bulk, or fire-and-forget operations — `bh sync`, `bh doctor`,
`bd …`, one-off hive commands. The CLI is always available, needs no server, and produces
human-readable output with no overhead.

Prefer **MCP** when structured I/O is the advantage: passing a typed spec in and getting a
typed result back (no temp-file marshalling, no CLI-string scraping), or reading live state
via MCP resources (`beadhive://work/ready`, `beadhive://doctor`, etc.) in a subscription loop.

The token-efficiency policy above still applies: the MCP surface is intentionally minimal.
Most operations stay CLI-only; only the tools listed below justify the MCP path.

**One exception to "prefer the CLI for simple things": filing beads.** `bd_create` is the
preferred transport for bead prose _regardless_ of how short the bead is, because prose is
markdown and markdown backticks are command substitution in a double-quoted shell argument —
which on 2026-08-16 executed `just push` and `just bump` against this repo. MCP has no shell
anywhere in its path. If MCP is unavailable, use `bh bd create --json` (same schema, one
document); never inline prose in a double-quoted argument. Full rule and fallbacks:
[Filing bead prose](PASSTHROUGH.md#filing-bead-prose--the-transport-rule).

## Exposed tools

These tools are registered. Everything else stays CLI-only.

### Planning / work plane

| Tool | Inputs | Output |
|---|---|---|
| `plan_check` | `spec: dict` | `{valid, problems, warnings, missing_acceptance, stubbed_acceptance, acceptance_problems}` — the acceptance block ({id, field, severity, message} records + id lists) feeds the planner skill's acceptance-drafting modes; `STUB:`-prefixed acceptance is a warning, never an error |
| `plan_file` | `spec: dict`, `hive?: str`, `dry_run?: bool` | `{epic_id, issue_count, root_count}` or dry-run preview |
| `work_refine` | `bead: str`, mode (`squash_plan`/`autosquash`/`since`), `hive?`, `dry_run?` | `{subjects, branch, backup, log, …}` |
| `bd_create` | `issues: list[dict]`, `hive?: str` | `{created, count}` |

### Control plane (custodian)

| Tool | Inputs | Output |
|---|---|---|
| `config_set` | `key: str`, `value`, `type?: str` (`"json"`/`"string"` coercion hint) | `{ok, problems, old, new}` |
| `hive_add` | `provider`, `org`, `repo`, `prefix?`, `kind?`, `upstream?` | `{prefix, kind, registered}` |
| `hive_onboard` | `provider`, `org`, `repo`, `clone_url?`, `furnish?`, `claude?`, `skills?`, `observaloop?` | `{cloned, registered, prefix, synced, warnings[]}` |
| `hive_status` | _(none)_ | `{candidates[], collisions[], violations[], hives[]}` (backs `bh hive status`) |
| `hive_list` | _(none)_ | `{candidates[], registered[]}` (backs `bh hive list --available`) |

`config_set` is **delta-apply**: one dotted key per call (a value-level write, not a
whole-config schema). A `value` that is already a list/map, or a string passed with
`type: "json"`, takes the `--json` round-trip path so structured config keys survive; a plain
string gets the CLI's `true|false`→bool / digits→int coercion (use `type: "string"` to force a
literal). Validation problems come back as `ok: false` + `problems` (writing nothing) rather
than as an error — the structured advantage over the CLI.

**Intentionally CLI-only** (no structured-I/O advantage, or destructive): `config get` (a
single scalar read), `hive rm` (destructive unregister), `bh sync`, `bh doctor`. `hive_status` is
the richer superset of `hive_list` — use `hive_list` when you only need the
`bh hive add` candidates.

Core exceptions (`MoleculeError`, `PlanError`, `WorkError`, and the config/hive failure modes)
map to `ToolError` so the client receives a clean, actionable message instead of a stack trace.

## Exposed resources

Resources expose read-only state over MCP's resource subscription model. All resources return
`application/json` and are **always fresh on read** — there is no caching layer.

| Resource | Description |
|---|---|
| `beadhive://probe/health` | Service health probe; confirms MCP registration. |
| `beadhive://config` | Resolved config dict (full workspace config state). |
| `beadhive://config/{key}` | Single config value by dotted key path. |
| `beadhive://doctor` | Structured workspace diagnostics (config/providers/orgs/hives overview + inventory, disk_usage, fleet_health, worktrees, molecules, mcp, observability, warnings, writer_fence). Every section runs by default; a section listed in `doctor.skip_sections` is empty and a `skipped_sections` map names it as not checked. |
| `beadhive://alerts` | Normalized active agent-steering alerts: severity, code, message, and remediation. |
| `beadhive://hive/status` | Richer workspace status view: candidates (unregistered repos), collisions, violations, and all registered hives. |
| `beadhive://hive/list` | Discoverable-but-unregistered repos; diffs git-workspace's tracked repos against registered hives. |
| `beadhive://hive/survey` | Fleet onboarding table, one row per on-disk repo. |
| `beadhive://label/validation` | Label validation findings: required_violations, per-issue problems, db_ok flag. |
| `beadhive://worktree/list` | Worktree classification status for all managed hives (SAFE/ACTIVE/DIRTY/REVIEW/UNMERGED/LANDED_REBASED/RETAINED/SUPERSEDED/STALE/DETACHED/MERGED_ORPHAN/ABANDONED). |
| `beadhive://work/ready` | Ready (unblocked, dependency-ordered) beads for the current hive. |
| `beadhive://work/intake` | Untriaged intake inbox: rows (open intake beads) and dupes (mechanical duplicate pairs). |
| `beadhive://work/intake/dupes` | Duplicate-pair candidates for intake queue only; subset of mechanical-dedup pairs. |
| `beadhive://work/issue/{id}` | Single bead by id (template resource). |
| `beadhive://work/show/{id}` | Bead branch local history: base commit, max_commits limit, flagged commits for `base..branch`. |
| `beadhive://plan/list` | Swarm list for the current hive (molecule dashboard). |
| `beadhive://plan/{ref}` | Single molecule status by swarm ref. |
| `beadhive://hq/intake` | Fleet-wide untriaged intake inbox, aggregated across the hub. |
| `beadhive://work/schedule/{epic}` | Epic schedule plan: epic kickoff status and bead timing windows. |

### Freshness and subscription

Resources are **dynamic** and always fresh on read. A subscribed client does not cache; instead,
it re-reads when invalidated via `resources/updated` notification.

Mutating MCP tools emit `resources/updated` for the URIs they invalidate:

| Tool | Invalidates |
|---|---|
| `config_set` | `beadhive://config`, `beadhive://config/{key}` |
| `hive_add` / `hive_onboard` | `beadhive://hive/status`, `beadhive://hive/list`, `beadhive://hive/survey` |
| `plan_file` | `beadhive://work/ready`, `beadhive://plan/list` |
| `bd_create` | `beadhive://work/ready`, `beadhive://work/intake` |

When an MCP mutation changes the normalized alert list, it also invalidates
`beadhive://alerts`. The notification is emitted only after a client has read the
resource and established a subscription baseline.

### CLI-change limitation and upgrade path

**Limitation:** notifications fire **only on MCP-driven mutations**. An out-of-process change —
editing `~/.beadhive/config.yaml` by hand, or running `bh hive add` / `bd create` from the CLI — mutates
the same state but does **not** emit a notification, so a subscribed client can go stale until it
re-reads.

**Upgrade path:** a future **mtime-watch** upgrade will watch the backing files (config,
beads DB) and emit `resources/updated` on any change regardless of who made it, eliminating the
CLI-change gap.

### Dual-exposed resources

The tools `hive_status` and `hive_list` are **kept as both tools and resources**:

- **As tools:** structured inputs and complex result shapes (needed for custodians).
- **As resources:** polling clients and subscription patterns get the same payloads without tool
overhead.

Tool-only clients are unaffected; subscription clients prefer the resource interface.

## Availability

```sh
bh doctor   # reports MCP availability under "# MCP"
```

### A stdio server outlives the environment it was launched from

`bh-mcp` is a long-lived process: a client starts it once and keeps it for the whole session,
days if the session is long. The environment underneath it is _not_ similarly stable —
`uv tool install`, `uv sync` and a container rebuild all replace it in place, and a change of
python minor deletes the old `lib/pythonX.Y` tree outright. A process that keeps serving the
code it started with is fine; a process that keeps serving **some** of it is not, and a
**deferred import** is exactly that: code that has not been loaded yet and now never can be.

This is not theoretical (bh-fwhlu). fastmcp imports `fastmcp.server.tasks.routing` lazily inside
`Tool.run` / `Resource.read` / `ResourceTemplate.read` / `Prompt.render` — so when the env under
a server started on 2026-08-08 was rebuilt on a different python, **every tool and every
resource** went down at once with `No module named 'fastmcp.server.tasks.routing'`: all 10 tools,
all 14 resources, all 6 resource templates. `bd_create` was simply the first one anyone called.
It stayed broken for 18 hours because nothing restarts a stdio server mid-session, and agents
fell back to filing beads through the shell — which is how `just push` and `just bump` came to
run (see [Filing bead prose](PASSTHROUGH.md#filing-bead-prose--the-transport-rule)).

`beadhive.mcp._warm_serve_path_imports` closes it: every module the serve path would otherwise
import mid-request is imported at startup, so the server's code is fully resident before it
serves anything. Nothing is caught — a genuinely missing module now raises at startup, where it
is visible, instead of on a tool call hours later. `tests/test_mcp_call_every_tool.py` guards
both halves: it **calls** every registered tool (an import-only smoke test cannot see a tool that
defines cleanly and explodes on invocation), and it reproduces the vanished environment in a
fresh interpreter.

If you do hit a `bh-mcp` behaving unlike the installed `bh`, **restart the MCP client** — that
is the only way to restart the server.
