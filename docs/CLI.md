# CLI

The command surface (module: `cli.py`, a Typer app extended by `work.py` / `plan.py`). `bh` (or
any group) with no args prints help. The naming/flag conventions this surface follows are the
decided ADR: [`design/cli-mcp-naming-conventions-adr.md`](design/cli-mcp-naming-conventions-adr.md).

## Help panels

`bh --help` groups commands into **6 panels** reflecting the plane model, ordered by lifecycle:

| Panel | Groups |
|---|---|
| **Planning plane** | `plan` |
| **Integration plane** | `work`, `worktree` (alias `wt`) |
| **Hive** | `hive`, `label`, `backfill` (+ flat `backfill-complexity`) |
| **Fleet / HQ** | `hq`, `host`, `sync`, `role`, `report`, `report-target`, `escalate` |
| **Admin / infra** | `doctor`, `backup`, `setup`, `config`, `mcp`, `plugin` |
| **Passthrough** | `bd`, `git` |

Panels are set via Typer's `rich_help_panel`. `otel` and `dolt` are `hidden` (deprecation-track):
they still run (`bh otel …`, `bh dolt …`) but appear in no panel and are omitted from `--help`.
`hub` (→ `hq`) and `statusline` are likewise hidden.

## Global routing flags

`-a/--all` and `--hive <id>` are **root** options, placed **before** the subcommand. `--hive` is
long-only (no short — `-h` is help; the old `-r` short is dropped):

```sh
bh -a git status              # run in every registered hive
bh --hive ag-infra bd dolt push   # run in one hive
```

They're captured by the root callback into `ctx.obj` and consumed only by the **passthrough**
commands (`bd`, `git`). Guards (all enforced):

- using them on any other command (`bh -a doctor`) → error;
- using them with `bh git workspace …` (which runs centrally) → error;
- placing them *after* the subcommand (`bh git -a …`) → a hint to move them before.

`-a/--all` and `--hive` are mutually exclusive on any invocation: `--hive` is "which one",
`--all` is "all of them at once" (passthrough / aggregate-read only). Full semantics:
[PASSTHROUGH](PASSTHROUGH.md). Routing requires the git-workspace integration enabled
([INTEGRATIONS.md](INTEGRATIONS.md)).

## Per-command `--hive` and the default hive

Hive-scoped commands (`work *`, `plan *`, `worktree *`, and the hive-scoped `hive` verbs) take
their **own** `--hive <id>` option (also long-only) to target one hive. You rarely need it:
inside any managed hive — a real clone under `$GIT_WORKSPACE` **or** a `bh`-managed worktree — the
hive is resolved from cwd by the shared `registry.current_hive` resolver (identity triplet →
shadow-root reverse-map → synthesized triplet). Pass `--hive` only when cwd is **outside** the
workspace or you're targeting a **different** hive; otherwise the single failure mode is
"cwd belongs to no hive".

## Stream bead state as NDJSON

`bh stream` is the snapshot-first process boundary for consumers that need bead state and
changes without calling `bd` directly. Select exactly one scope for the lifetime of the command:

```sh
bh stream --scope hive                              # current hive
bh stream --scope hive --hive github/acme/widget   # explicit registered hive
bh stream --scope hub                               # derived cross-hive aggregate
bh stream --scope factory                           # registered factory view
```

The command is long-running. Its first stdout line is always a complete `snapshot`; later lines
are `delta` frames, with a `resync` control frame followed by a replacement snapshot when
continuity is lost. Every stdout line is one flushed JSON object, while diagnostics go only to
stderr, so ordinary pipelines are safe:

```sh
bh stream --scope hive --format ndjson | jq -c '{frame, revision, partial}'
```

Treat each frame's `revision` as an opaque, scope-local token. A reconnect may pass it back
verbatim, but must not parse, compare, or reuse it for another scope:

```sh
bh stream --scope hive --since "$revision"
```

`--since` never weakens snapshot-first startup. An unknown or expired token simply starts from
the current full snapshot. Snapshots and deltas also carry the operator collections for work
dependencies, gates, epic schedules, and assignments; unavailable inputs are reported with
`partial: true` instead of being presented as authoritative empty state. Stop the stream with
`Ctrl-C` or by closing the pipe. Both reap the backend process tree; a closed consumer pipe exits
zero, while `Ctrl-C` preserves the native interrupt status.

The complete frame and extension contracts are
[`design/beadhive-stream-v1-contract.md`](design/beadhive-stream-v1-contract.md) and
[`design/beadhive-stream-operator-entities-v1-contract.md`](design/beadhive-stream-operator-entities-v1-contract.md).

## Passthrough command pattern

`bd`, `git`, and the `hub bd` / `hub intake` / `hq bd` / `hq intake` commands are
passthroughs: Typer `context_settings`
use `allow_extra_args + ignore_unknown_options` and `add_help_option=False`, so all args after
the subcommand are forwarded verbatim to the underlying tool. (`bh bd --help` shows beads' help;
`bh git workspace --help` is rerouted to the `git-workspace` binary.) `bh hub` and `bh hq` are
NOT aliases — they read two different stores: the derived cross-hive aggregate and HQ's own
authoritative beads respectively. See [HQ — Hub vs HQ](HQ.md#hub-vs-hq).

## Full surface

```text
bh plan file|adopt|check|verify|approve|show|status|repair   planning plane (PLANNING-PLANE.md)
bh work brief|ready|issue|list|intake|accept|reject|reroute|promote   bead reads + triage (WORK.md)
bh work assign|claim|next|schedule|check|submit|approve|start|finish|merge|resume|abandon|show|review|refine|backup
                              bead lifecycle driver (WORK.md); next is the atomic
                              pick-claim-provision entry point for external schedulers
bh worktree add|list|path|init|rm|status|prune   bh-managed worktrees, alias wt (WORKTREES.md)
bh worktree local-reclaim   HQ-independent, fail-closed space reclaim (partial degradation)
bh hive init|add|rm|retire|onboard|list|status|migrate|ready|survey|classify|prefix|enable|disable|policy
                              onboard/inspect hives (HIVES.md); archive list|prune
bh label validate|sync|report|allowed|docs   registry ops (LABELS.md)
bh backfill complexity|export|inspect|verify|apply   BeadLog backfill passes, archives and
                              plan apply (BACKFILL.md); backfill-complexity is the flat alias
bh hq init|bd|intake          Factory HQ store + cross-hive views (HUB.md)
bh hq why <hive>              which layer refused a write and the one command that fixes it (HQ.md)
bh hq placement show|seed|place|release|check|policy
                              the director placement CAS over a hive's placement row; dry
                              run unless --confirm (design/hq-placement-runbook.md). Under
                              the open/trusted trust profiles a frame self-places with
                              `bh host lease adopt <hive>` instead (HQ.md#self-placement)
bh hq publish-registration [--dry-run]
                              publish ONLY this host's registration to HQ (the fix
                              for an adopt refused bound_registration_required); no
                              workspace update, bead sync or adopt (HQ.md)
bh host init|identity|list|show|remove|adopt|release|packup
                              this host's manifest + the host lease in Factory HQ
                              (multi-host-model-adr.md); list --lease-hive adds lease state;
                              list also flags stale/likely-dead manifests; remove drops one
                              (gated on live leases + self-removal); identity fills this
                              host's git name/email/signing-key GAPS from bh's own config
                              and never overwrites an existing value (WORK.md)
bh host release-check <version|digest> [--digest D] [--json]
                              read-only: would this frame's grant admit that release; exit
                              0 admitted, 1 refused, 2 usage, 3 undetermined
                              (FRAME-FLEET-MEMBERSHIP.md#ask-before-switching-bh-host-release-check)
bh host quiesce on --reason R | off | status   [--as WHO] [--json]
                              host quiet mode: while on, new `bh work check|submit|merge|
                              finish` and `just attest`/`remote-attest` refuse (exit 77) with
                              the reason and who set it; runs in flight finish and status
                              shows them draining; state in $BH_HOME/quiesce.json, no config
                              key; runtime adopt/switch hold it while they run (WORK.md#quiet-mode)
bh host runtime stage <version> [--extra E]... [--wheel W] [--json]
                              build $BH_HOME/releases/<version> in place with uv, verify it
                              against the catalog and seal it; exit 0 staged (or already
                              staged), 1 refused (HOST-RUNTIME.md#operator-verbs)
bh host runtime status|switch <version>|confirm|rollback|prune
                              thin wrappers over $BH_HOME/launcher/bh-host-launch: the
                              release pointer's own --json and exit codes pass through
                              (0 done, 1 refused, 3 conflict, 4 rollback refused, 5 frame
                              host, 74 file error). The host daemon's health gate confirms,
                              holds or rolls back an unconfirmed switch on its own through
                              the same subcommands (HOST-RUNTIME.md#the-health-gate)
bh host runtime launcher-restore [--json]
                              put launcher/bh-host-launch.previous back as the launcher and
                              record the switch's nonce in launcher/promoted (Python, for a
                              launcher that cannot start); exit 0 restored, 1 refused
                              (HOST-RUNTIME.md#the-launcher)
bh host runtime adopt [--allow-unverified-launcher] [--wheel W] [--json]
                              move this host onto the release pointer: current (staging the
                              running version if needed), the launcher, <bin> and
                              ~/.local/bin links, and the daemon unit run by the launcher with
                              Restart=always / KeepAlive: true; idempotent (repairs a unit an
                              older bh overwrote); a frame refuses until per-artifact catalog
                              rows exist; every re-run counts as a repair and reloads and
                              restarts the daemon; exit 0 adopted, 1 refused
                              (HOST-RUNTIME.md#adoption)
bh host runtime unadopt [--force] [--json]
                              restore the pre-adopt daemon unit and links exactly; refuses,
                              naming them, when the pre-adopt unit's program or a link target
                              is gone (--force restores anyway); keeps current, releases/ and
                              launcher/; exit 0 done, 1 refused
bh sync                       build/refresh the hub, the cross-hive aggregate (HUB.md)
bh role [name]                launch claude in a seat role
bh report <hive> <title>      file intake into a hive we own (REPORT-CHANNEL.md)
bh report-target              emit bh's own report-channel descriptor
bh escalate <title>           fire-and-forget escalation to HQ; without one, files nothing and
                              exits 1 (HQ.md#escalate-without-hq)
bh bd <args> | bh git <args>  passthrough (+ root -a/--all, --hive) (PASSTHROUGH.md)
bh doctor [--json]            status + diagnostics (DIAGNOSTICS.md); --json emits the same
                              payload the beadhive://doctor MCP resource serves
bh alerts show [--json]       normalized active alerts for agent/operator steering (ALERTS.md)
bh backup export|usage|reclaim   JSONL export mirror; disk-usage + retention across all three
                              backup roots (backup-retention-boundary-adr.md)
bh setup check|show           post-install dependency gate (`check --json` for the
                              schema-versioned per-tool state + remedies)
bh setup guide [--wizard]     export the bundled setup Guide to ~/.beadhive/guides/setup/
                              and hand it to your harness — or walk it here
bh setup toolchain            install the pinned toolchain (bd/dolt/gh/git-workspace) via nix
bh config path|show|init|get|set|unset   config management (CONFIGURATION.md); host-scope
                              set/unset refuse while a release switch is pending or held
                              (HOST-RUNTIME.md#the-config-freeze)
bh mcp serve|install          FastMCP server (MCP.md)
bh plugin git-workspace|orca|observaloop …   external-tool integrations (INTEGRATIONS.md)

hidden (still runnable, off all panels): bh otel … · bh dolt … · bh hub · bh statusline
```

### Provider-qualified headless roles

`bh role <seat> --task … --harness claude|codex` treats the harness as an explicit provider
request. A BAML launch resolves only `bh-<seat>-<provider>` and its adjacent
`*.manifest.json`; it validates the BAML-owned artifact digest, bake/provenance, runnable state,
provider-native authority, framing, and live-event mechanism before resolving or claiming a bead
worktree. The provider-unspecified `bh-<seat>` compatibility alias is never considered for an
explicit provider request.

`--baml-required` makes this selection mandatory. A missing/unqualified/mismatched artifact or
unsupported provider is a refusal; direct Hitch is not a fallback. Without the flag, a missing
qualified artifact may use a matching direct Hitch profile, which is reported as a distinct
driver. A present but invalid qualified artifact is always refused rather than bypassed.

This is intentionally stricter than the in-progress producer draft: an artifact manifest that
still labels the provider executable as the execution driver, omits runnable/native-authority or
profile/packs-digest evidence, or reports no live-event mechanism is not yet an integration-ready
BAML artifact. Beadhive refuses it until the sibling baml-harness contract supplies those facts;
it does not weaken validation or silently relabel that run.

For an accepted BAML launch, `bh role` mints one outer attempt id and a separate provider
continuation id. It propagates the run-journal context through the `BH_RUN_*` environment and the
packed-seat correlation arguments without placing task text or credential values in either.

`bh role <seat> --explain` (also `--dry-run`) prints a versioned `role explain` JSON document and
exits without claiming `--bead`, creating a journal or dispatch artifact, or starting any process.
The plan reports a runnable/refused decision and reason codes; the normalized request; truthful
driver/provider and BAML facts; qualified artifact, manifest, digest, provenance, authority, and
ambient-inheritance evidence; proposed outer/provider identities and Assignment linkage; state,
runtime, OperatorEvent, and activity channels; pre-exit live-evidence capability; and planned
argv. Task/instructions and packed run-context arguments are redacted, configured command
arguments are not repeated, permission rules are reduced to counts, and only the fixed
`BH_RUN_*` environment names are emitted—never their values. Config-reference content is also
reduced to declared/count metadata; refused manifests contribute only request-derived paths and
content hashes, never unvalidated scalar fields.

For example, `bh role developer --harness codex --bead bh-example.1 --baml-required --explain`
either describes the validated `bh-developer-codex` path or reports a machine-readable refusal.
Proposed paths and identities are informational: explain performs no lifecycle or launch writes.

### Stable agent launch-profile extension seam

The harness-independent contract lives in `beadhive.agent_launch_profile`. A validated explicit
profile launch exports a versioned, redacted `BH_AGENT_LAUNCH_RECEIPT` to the child process. The
receipt records the exact bead binding, initial/current/available seats, harness, and effective
model/effort; it never contains argv, environment values, or presentation-host fields. Consumers
must parse it with `AgentLaunchReceipt` (or `agent_launch_receipt_from_env`): no receipt means an
externally opened, unmanaged harness, while malformed evidence is refused rather than downgraded.

Optional presentation hosts extend the contract by composition. They keep the independently
valid core receipt in a typed `core` member and use a distinct `receipt_type`; core code does not
import, recognize, or ignore host fields. Herdr's extension is implemented in
`beadhive.herdr_launch_profile` and adds only exact session, Space revision, and pane correlation.
Shape parsing is not proof that those facts remain current: Herdr consumers use
`consume_herdr_launch_receipt(payload, snapshot)` to compare all four correlation facts with an
authoritative observation. A stale revision or missing, ambiguous, cross-session, or cross-Space
target is refused rather than classified as managed.

Canonical verb vocabulary is reused everywhere (`add` / `rm` / `list` / `show` / `status` /
`init`); "many" is a `list` verb (+ mode flags) or `--all`, never a pluralized command name.
`--json` (bound to `as_json`) is the machine-output flag on every command that has one, and
`--force` carries a `-f` short wherever it exists.

## Exit codes

Single-target runs propagate the child command's exit code. Multiplexed (`-a`) runs continue
past failures, print an `N ok / M failed / K skipped` summary, and exit non-zero if any
target failed. `bh label validate` exits non-zero on violations unless `--advisory`.

### `bh config validate`

Scripted callers (the host launcher checking a config before a rollback) distinguish a bad config
from an unreachable one by exit code:

| Exit | Meaning |
|---|---|
| 0 | the config loaded and passes the schema (warnings alone still exit 0) |
| 1 | schema refusal only: the config was read and its content is refused (any error-level problem), on every route (file, Git, SQL, api) |
| 75 | inconclusive, nothing validated: the config could not be loaded (HQ or SQL config outage or verification refusal, I/O error) or no config file exists |
| 70 | inconclusive: an unexpected internal error |

A missing config file is 75, not 1: there is no config to refuse, and the caller must not read it
as a verdict on a config it never saw. Messages on 70/75 never include values or exception text.
Other commands keep their existing exit codes.

A fleet-layer schema refusal is exit 1 on every route. On the SQL route this includes content
verdicts on the committed documents: schema, syntax, host-only values, and secrets or credential
URIs in committed config, and a document path this release does not recognize (the allow-list is
release-dependent). Storage and integrity refusals of the SQL reader (rollback, fork, digest or
witness mismatch, identity or version disagreement, size bound, duplicate or wrong-typed documents,
empty sets) say nothing about the config's content and are 75, as are trust refusals of the api
route. The 70/75 message names the failing layer and the exception class, plus an errno name for
an I/O error or the allow-listed refusal code for a refused call, for example
`(HQ plane: HqPlaneRefused: authority_unbound)`.
