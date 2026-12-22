# Beadhive wire schemas

This directory is the versioned, language-neutral release point for Beadhive wire contracts.
Consumers pin a release from `index.json`; they do not resolve schemas from a hosted registry at
runtime. Stable `urn:beadhive:wire-schema:*` identifiers are independent of repository paths.

## Supported releases and deprecation

Release 1.5.0 is the supported baseline. It was cut from the tree as it stood on 2026-09-26 and
carries the live operation catalog. Every release below it (1.0.0–1.4.0) is **deprecated**. Each
one has `"deprecated": true` in its `index.json` entry and in its `release.json`. The files stay
for history and are otherwise unchanged, but no test, script, or `just` recipe compares against
them. They carried unreconciled drift: verbs were appended in place to 1.2.0, while 1.3.0 and
1.4.0 shipped an older catalog. The operator dropped compatibility with them on 2026-09-26
because no consumer used them (bh-bwnys.5). Pin 1.5.0 or later.

Supported release directories (1.5.0 and later) are immutable. A compatible change within major
version 1 is published in a new semver directory and added to `index.json`. A breaking change
requires a new major. `just wire-schema-compat` compares the candidate tree with the target branch
(override it with `BH_WIRE_SCHEMA_BASE_REF`) and enforces both directions of compatibility.
Optional properties may be added only to open objects (whose `additionalProperties` is not
`false`); removing or retyping properties, changing requiredness, or changing the members of an
enum marked `x-beadhive-closed-union` is rejected within a major.
Operation-catalog data is matched by operation name, so a new operation may land anywhere in the
name-sorted list; CLI parent groups (`cli_parents`) are matched by `path` the same way, so a
new group such as `work outbox` may land anywhere. Removing, renaming, or changing a published
operation or parent group fails.

## Add a CLI verb

The live operation catalog always tracks the release `index.json` names as `latest`
(`uv run python scripts/render_operation_catalog.py --check`, part of `just check-native`).
Adding a verb therefore publishes the next minor release:

1. Implement the Typer command and register its operation in the authoritative declaration,
   `beadhive.kernel.operations` (the `_CLI_ROWS` entry, plus any parent, MCP, or read-path rows
   it needs).
2. Run `just wire-publish`. It cuts the next minor release (for example 1.5.0 → 1.6.0) by copying
   the latest release directory, rendering the live catalog into it, bumping `release_version` in
   its `release.json` and `conformance.json`, and appending it to `index.json` as `latest`. It
   then regenerates everything derived from the catalog: the package contract bundle, the
   contract compatibility report, and the closeout digests. The transport projection inventory
   is not committed; `tests/test_transport_inventory.py` renders and validates it fresh.
3. Regenerate the Typer tree dump the Rust tree diff reads,
   `uv run python scripts/render_typer_tree.py` (`crates/beadhive/tests/fixtures/typer-tree.json`).
   It is not derived from the catalog, so `just wire-publish` does not write it.
4. Commit the new release directory and the regenerated artifacts with the verb, then run
   `bh work check`.

`just wire-publish` is idempotent on a branch. A release the branch has already cut is absent
from the integration base's `index.json`, so re-running the command refreshes that unpublished
release in place instead of cutting another minor. When a rebase finds that the base published the
same version in the meantime, drop your release directory and its `index.json` entry, keep the
base's, and re-run `just wire-publish` to cut the next minor.

Changing an existing published operation shape is a breaking catalog change. After reviewing that
compatibility decision, run `uv run python scripts/publish_wire_release.py --major`, followed by
the remaining derived-artifact generators in `just wire-publish`. The new major carries the live
catalog while every earlier release directory remains unchanged.

Do not edit a published release by hand. `just wire-schema-compat` rejects any in-place change to
a 1.5.0-or-later release. It also rejects a new release that removes or changes an operation, an
artifact, or a schema constraint that the previous supported release published.

The operator approved one amendment to the unpublished v2 draft on 2026-09-30:
[host provision publication decision](../../design/host-provision-push-compatibility-decision.md).
The checker permits only its exact optional `push` tail on `host.provision` and its matching
CLI projection in the existing v2.1.0 catalog. Other in-place edits and operation changes
remain rejected; this does not change the general optional parameter compatibility policy.

The operator approved one visibility exemption on 2026-10-10:
[`bh hq placement` visibility decision](../../design/hq-placement-visibility-compatibility-decision.md).
The checker permits only `hq.placement`'s CLI `declared_hidden` and `effective_hidden` moving
together from `true` to `false`; every other operation change, including un-hiding any other
verb, remains rejected.

## The wire release an installed payload implements

This directory is not shipped in the wheel. The wheel build instead stamps
`beadhive/wire_release.json` from `latest` in `index.json` **at build time** (hatch hook
`scripts/hatch_build.py`; nothing hard-codes a release), so an installed payload can report which wire
release it implements independently of its package version (ADR Decision 6, "Gap M1 must
close"). Two documented, machine-readable paths return the same object:

- `python -m beadhive.wire_release` prints it as one JSON line. The module is stdlib-only and is
  not imported by `bh --version`.
- The file `beadhive/wire_release.json` in the installed package, readable with no Python
  start-up.

```json
{"deprecated": false, "format_version": 1, "index_sha256": "<sha256 of index.json>", "wire_release": "2.38.0"}
```

`wire_release` is the release version (not the catalog's `catalog_version`), `deprecated` is that
release's flag in the index, and `index_sha256` identifies the exact index the wheel was built
from. In a source checkout (no stamped file) the same record is derived from this directory's
`index.json`. `scripts/release-extras-smoke.py` checks the built wheel's value against `latest`.

## Artifacts by release

The artifacts below were introduced in releases that are now deprecated. Release 1.5.0 carries
all of them forward; only its operation catalog was re-rendered from the live declaration.

The v1 command schemas describe the JSON emitted by `bh hive status --json`,
`bh hive survey --json`, `bh hive onboard --json`, and `bh hive ready --json`. They intentionally
do not redesign the established status/survey emitters. The lifecycle schemas preserve bh's own
human text alongside structured state. The control-plane schemas preserve the current
`@beadhive/factory-contract` field spellings and publish shared version-first decoder fixtures in
`conformance.json`.

Release 1.2.0 introduces `operation-catalog-v1.json`, generated from
`beadhive.operation_catalog`, the authoritative declaration beside the application/core layer.
The catalog instance (`urn:beadhive:wire-catalog:operations:1`) and its validation schema
(`urn:beadhive:wire-schema:operation-catalog:1`) are distinct manifest artifacts. The declaration
records operation shape and projection policy only: it contains no handler references and is never
a runtime service locator. Every CLI/MCP projection declares its granularity, progress transport,
and interactivity policy; prompt-capable CLI projections name both the live prompt seam and their
non-interactive guard, while MCP projections never prompt. Publish catalog changes with
`just wire-publish` (see [Add a CLI verb](#add-a-cli-verb)); catalog drift is checked in tests.

Release 1.3.0 introduces `plugin-manifest-v1.schema.json`, the language-neutral contract for
declarative plugin identity, compatibility, capability ownership, lifecycle observation,
configuration ownership, CLI presentation, and security prerequisites. Plugin manifests declare
credential references and executable requirements, never credential values or executable command
lines. The policy and discovery semantics are ratified in the
[Plugin kernel v1 ADR](../../design/plugin-kernel-v1-adr.md).

Release 1.4.0 registers `config-v1.schema.json`, deterministically generated from the canonical
models in `beadhive.modules.config.contracts`. Generate it with
`uv run python scripts/generate_config_schema.py`; check drift with the same command plus
`--check`. The existing `bh config schema --json` list remains the explicitly versioned legacy
row projection rather than changing shape in place.

Release 1.5.0 is the supported baseline described above. It adds no new artifacts; its catalog
is the live catalog at the time of the cut.

## bh-plugin/1 (release 2.39.0)

Release 2.39.0 publishes the out-of-process plugin boundary chosen by the
[Rust front-end ADR](../../design/rust-front-end-python-payload-adr.md) (Decision 3 and
amendment A7) and prototyped by [`bh-jq2d7v`](../../spikes/bh-jq2d7v-plugin-boundary.md). It
moves nothing by default: no host speaks the protocol yet, and every plugin still loads in
process.

| Artifact | File | Source |
|---|---|---|
| `plugin-protocol:1` | `plugin-protocol-v1.schema.json` | Hand-written from the spike's draft. JSON-RPC 2.0 messages, one JSON object per line on the plugin's stdio. |
| `port.worktree-manager:1` | `port-worktree-manager-v1.schema.json` | Generated from the `worktree.manager@1` port `Protocol` and the frozen dataclasses of its in-process provider. |
| `bdlg-evidence:1` | `bdlg-evidence-v1.schema.json` | The packaged `beadlog_sources` schema of reader output, promoted under a wire URN. |
| `bh-judge:1` | `bh-judge-v1.schema.json` | The packaged `bh-judge/1` envelope, the payload of the reverse `host/judge` call, promoted the same way. |
| `plugin-conformance:1` (`urn:beadhive:wire-fixtures:`) | `plugin-conformance-v1.json` | Recorded by `scripts/record_plugin_conformance.py` from today's Python providers (bh-352g4t); see [Conformance fixtures](#conformance-fixtures). |

There is one payload artifact per capability port major, named
`urn:beadhive:wire-schema:port.<capability>:<major>`. Its root validates the params of one
`capability/call` request. Its `$defs` follow a naming convention:

- `<method>.params` is the call's `args`;
- `<method>.result` is the result `value`;
- `attributes` holds the constant port attributes from `initialize`;
- `error.<kind>` is the `data` of a typed port error.

`scripts/generate_plugin_wire_schemas.py` owns the port and promoted artifacts. With `--check`,
which `just wire-schema-compat` runs, it fails when the latest release no longer matches the
code. `tests/test_plugin_wire_schemas.py` holds the same line. A port type change is therefore a
wire change. Run the generator without `--check` only while the latest release is unpublished on
your branch. To add a port, register it in the script's `ports()`.

`plugin-manifest:1` gains an optional `runtime` member,
`{"protocol": "bh-plugin/<major>", "executable": "<basename>"}`. The executable is resolved
inside the plugin's own install directory and is never an argv. Every existing manifest stays
valid. The member is an optional property on a closed object, which the general rule above
rejects. `scripts/check_wire_schema_compat.py` therefore exempts exactly this member, on the
release that adds it (bh-id160a, under the accepted ADR). The plugin kernel parses the member
into `PluginManifest.runtime`, and discovery never starts the plugin. A bh built before this
release refuses a manifest that declares `runtime`. That is the intended fail-closed outcome,
because such a host cannot spawn the plugin anyway.

### Three protocol rules settled by bh-352g4t

The spike left three questions open (`bh-jq2d7v`, open questions 1, 2 and 6). Release 2.39.0
answers them in `plugin-protocol-v1.schema.json`, where each rule is stated in the descriptions
of the definitions named below. `tests/test_plugin_conformance.py` tests each rule against the
reference plugin in `scripts/record_plugin_conformance.py` and the product host in
`beadhive.kernel.plugins.process`.

All three rest on one transport rule: **both sides are full duplex.** Each side reads its input
independently of its writes, with a reader thread or asynchronous I/O, so a pending write never
stops it reading. A side that reads only between its own writes can deadlock over real pipes:
both block writing into full pipe buffers and neither reads. The reference plugin and the product
host read through a thread (`ReadAhead`, `beadhive_plugin_sdk.wire`). A Python plugin gets the
plugin side from the stdlib-only `beadhive-plugin-sdk` package, which keeps all three rules.

**1. Reverse calls (`host/judge`).** A beadlog strategy calls its `JudgmentPort` synchronously,
in the middle of a host request, so the plugin has to ask the host and wait.

- Each side numbers its own requests. A response is matched against the receiver's own
  outstanding requests, so a reverse id may equal a host id without ambiguity. This is
  JSON-RPC 2.0 used in both directions, as LSP does for server-to-client requests.
- The host lists the reverse methods it serves in `initialize` (`host_methods`, today only
  `host/judge`). A plugin sends a reverse request only while a host request is outstanding, and
  names that request in `params.request` (`HostJudgeParams`). `query` is a `bh-judge:1` request
  envelope and the result is a `bh-judge:1` response (`HostJudgeResult`).
- While its own request is outstanding, the host keeps reading the plugin's stdout and answers
  reverse requests. It never sends the plugin a new request while it is serving one. The
  spike's prototype host waited only for its own response, and that host would deadlock here.
- While it waits for the host's answer, the plugin keeps reading stdin, so `$/cancel` of the
  carrying request still applies. The host refuses a reverse call it did not offer with -32601,
  and a malformed query or a `request` that is not outstanding with -32602.

Why `host_methods` and `request`: a host that cannot judge (for example the first Rust host)
refuses up front instead of failing mid-call. Naming the carrying request lets the host apply
cancellation to the right call. It also keeps concurrent host requests possible later without
changing the message shape.

**2. Backpressure for `reader/items`: a credit window, not pull paging.**

- `reader/read` takes `window` (default 8) and `batch` (default 256). The plugin starts with
  `window` credits and spends one per `reader/items` notification.
- With no credit left, the plugin sends nothing more for that request until the host's
  `reader/credit` notification (`CreditParams`) returns some. Under the full-duplex rule it
  applies credit and `$/cancel` as they arrive, whether or not its window is spent. The final
  `ReadResult` costs no credit.
- The host returns credit as it consumes batches, coalesced: one `reader/credit` once it has
  consumed at least `ceil(window / 2)` batches since the last. That is at most two credit
  notifications per window, and the plugin can never starve, because a spent window means the
  host holds a full window of unreturned credit. Credit for a finished stream is ignored.
- Only `reader/items` costs credit. `$/log` notifications cost none, and a host may drop or
  rate-limit them.

Why both the full-duplex rule and coalescing: review found the first draft, with a plugin that
read stdin only once its window was spent and a host that returned one credit per batch,
deadlocks over real pipes at schema-legal windows. One credit notification is about 77 bytes,
so above roughly 850 unreturned credits a 64 KiB pipe buffer fills. The host then blocks
writing credit and stops reading, and the plugin blocks writing items. Windows of 1,000 and
1,024 stalled; 960 and below completed. The full-duplex rule removes the cause, and coalescing
bounds the credit traffic as a second defence. `test_a_full_window_streams_over_real_pipes`
runs window 1,024, batch 1 and more than twice the window over stdio.

Why a window: rule 1 means the host must keep reading the plugin's stdout at all times, so the
pipe's own blocking can no longer bound the host's memory. The window does, at `window x batch`
items per stream. The default is 2,048 items, about 2 MB at the `git` reader's measured size of
4.8 MB per 4,851 records.

Why not pull paging: the spike measured the `git` reader's plugin-side encode at 1,264 ms and
the host's decode and id re-verification at 1,809 ms, "partly overlapped". A window keeps that
overlap. Pull paging adds a round trip per page and makes the plugin hold a suspended iterator
between requests. `window: 1` *is* pull paging, so a host that wants it can have it. The same
two members carry over to future streams such as `beadlog.store` exports.

**3. Paths that are not valid UTF-8.** Every filesystem path is a `Path`:

- `ReadParams.root`, and every `Path` field of a port payload. The generator copies the
  protocol's definition into each port artifact, and the test holds the copies equal.
- Take the path's OS bytes: the raw bytes on POSIX, or the WTF-8 form of the UTF-16 path on
  Windows (Rust's `OsStr` representation, and what Python's `os.fsencode` gives under PEP 529).
- When the bytes are valid UTF-8, the path is that JSON string. Only otherwise is it
  `{"bytes": "<canonical padded RFC 4648 base64>"}`.
- A receiver refuses, with -32602, a bytes form whose bytes are valid UTF-8, an empty path, and
  a path containing NUL. The form is canonical, so fixtures compare byte for byte.
- No string in a message carries a lone surrogate escape: Python's `surrogateescape` form of a
  non-UTF-8 path is exactly what the bytes form replaces.
- A reply whose non-path string is not valid Unicode has no wire form and fails closed with
  -32603. Such a reply may follow an effect, so a port must refuse up front whatever would
  produce one. For `worktree.manager@1` that is a spec whose `path` is in bytes form and whose
  `identity` is empty: `WorktreeHandle.of(spec)` would derive the identity from the path's
  non-UTF-8 name. `port.worktree-manager:1` requires the identity in that case (an `if`/`then`
  on `WorktreeSpec`). A receiver refuses the spec with -32602 before the provider runs, so no
  worktree or branch is left behind (`test_a_non_utf8_worktree_path_crosses_the_boundary`,
  Linux only).

Why a tagged object:

- RFC 8259 section 8.2 calls strings with unpaired surrogates unpredictable. `serde_json`
  1.0.154 (`src/read.rs`, lines 959-964) refuses a lone surrogate when it parses into a
  `String`, though a byte-string target accepts one.
- Percent-escaping inside the string would change every path that contains `%`, and a receiver
  that forgot to decode would silently open the wrong path.
- A receiver that does not know the object form fails on a type mismatch instead.

The common case is unchanged. macOS refuses non-UTF-8 names on APFS, so in practice this is a
Linux and legacy-filesystem concern. The rule covers `Path`-typed fields only. Evidence text in
`bdlg-evidence:1` records that merely mentions a file stays text under its own schema.

### Conformance fixtures

`plugin-conformance-v1.json` (`urn:beadhive:wire-fixtures:plugin-conformance:1`, a data
artifact) holds bh-plugin/1 sessions recorded from today's in-process Python providers:

| Session | Provider |
|---|---|
| `worktree-manager-native` | `NativeGitWorktreeManager` behind `worktree.manager@1`: create, a typed `WorktreeManagerError`, remove, attach, invalid params, an unknown method |
| `beadlog-reader-docs` | the `docs` reader: header options, one read with `batch: 1, window: 2` |
| `beadlog-reader-git` | the `git` reader: header options, one read with `batch: 1, window: 4`, credit coalesced two batches at a time |
| `host-judge-deterministic` | the reverse call, answered by `DeterministicJudge` on the host side; the plugin side is a probe capability |

Each session's `setup` rebuilds it. It holds the exact manifest bytes (their sha256 is in
`initialize`) and a git repository recipe with a fixed author and dates. The scripted host's
identity is a fixture constant.

`exchange` lists the messages in the order the host sent and received them. To replay:

1. Send each host message once you have received every plugin message recorded before it.
2. Compare what you receive after the case's named normalizers:
   - `root` stands for the scratch directory;
   - `error-text` blanks error messages, because errors match by `code` and `data.kind`, never by
     text (ADR Decision 9 rule 2).

`path_cases` pin the escape rule. Each case is either a pair of OS bytes and wire JSON, or a
wire value with the reason a receiver refuses it. `recorded_with` names the Python minor
version.

`scripts/record_plugin_conformance.py` records the file. `--check` records twice, refuses any
difference between the two runs, and refuses drift from the published file. Run it without
`--check` only while the release is unpublished on your branch, as with the port generator.

`scripts/check_wire_schema_compat.py` validates the fixtures against the release's own schemas:

- every message against `plugin-protocol:1`;
- each answered `capability/call` against the port artifact's `<method>.params` and
  `<method>.result`, or `error.<kind>`;
- `host/judge` against `bh-judge:1`;
- reader items against `bdlg-evidence:1`.

A call the plugin refused with -32602 must also be invalid under the payload schema, unless the
Path codec explains the refusal: a non-canonical bytes form or a NUL, which JSON Schema cannot
express. Each message must come from the side allowed to send it, for example `host/judge`
only from the plugin and `reader/credit` only from the host. Within a
major, a published case may not be dropped, because fewer cases would weaken the check (ADR
Decision 9 rule 7).
