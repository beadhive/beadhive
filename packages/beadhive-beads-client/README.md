# bd `/v0` Python client

`bd_api_v0_client` is generated from the official bd 1.4.0 HTTP OpenAPI document
(`/v0`, OpenAPI 3.0.3) at tag `v1.4.0`, commit
[`98652e20e06d6e1f5d20c54533dd5640119f6bc2`](https://github.com/gastownhall/beads/blob/98652e20e06d6e1f5d20c54533dd5640119f6bc2/internal/httpapi/spec/openapi.v0.yaml).
It replaced the module generated from the bd 1.3.0 spec (bh-o6qb6s). The name follows the
endpoint, not a bd release: the `/v0` API and this client are temporary until BDP and its native
clients land.

The pinned source is shared by every generator in this repository (the Python client here and
the Rust `bd_api_v0` module of `crates/beadhive`):

| Item | Value |
|---|---|
| Spec | `packages/beadhive-beads-client/spec/openapi.v0.yaml` (645,395 bytes) |
| Digest pin | `packages/beadhive-beads-client/spec/SHA256` |
| SHA-256 | `98a306c8bd63b1734488f539ddfe2ae58e9f720b422c3a70cd39ba580e40c203` |
| Upstream | `gastownhall/beads` `internal/httpapi/spec/openapi.v0.yaml` at `v1.4.0` (`98652e20e06d`) |
| Python module | `bd_api_v0_client` |

The 1.4.0 spec is additive over 1.3.0 except for the context handshake: `ContextResponse` gains
the REQUIRED `wire_revision` and `min_client_wire_revision`, which a bd 1.3.x server omits. The
session, not the spec, absorbs that difference (see below).

The generator is exactly `openapi-python-client==0.29.1` in the workspace lock.
It runs with `--meta none`, leaving Hatchling and uv as the package owners.
After `uv sync --locked`, regenerate or check offline:

```sh
uv run --locked --offline python packages/beadhive-beads-client/regenerate.py --write
uv run --locked --offline python packages/beadhive-beads-client/regenerate.py
```

The second command compares every generated Python file and fails on drift. The
spec digest check fails before generation if the pinned source changes. A cold
machine needs one ordinary `uv sync --locked` to populate its wheel cache;
subsequent regeneration uses only local inputs and the cache.

The generated package is the wire authority: issue summaries, details, request
bodies, pagination, context, capabilities and RFC 9457 problems come from the
OpenAPI source. Handwritten session policy lives in a separate import package.

## Session composition

`beadhive_beads_client.BeadsSession` accepts either `RemoteEndpoint(url, token)`
or `LocalEndpoint(repo_root, fixed_port, bd_executable, token_file)`, plus an
`ExpectedContext(project_id, database)`. A remote endpoint must use HTTPS and
a bearer token unless it is explicitly loopback. A local endpoint starts
`bd serve` on the requested fixed loopback port and terminates it on exit.
The service has a bounded startup and request deadline.

Startup probes `/healthz`, authenticates `/v0/beads/context`, compares the
`v0` API and a bd release in `>=1.3.4,<2` and project/database identity, requires the
declared capabilities, stamps `Bd-Project-Id`, then reads the store to prove
database readiness. A wrong context fails before any work read.

That read must also wake any expired defer, which only a ready read does. A
server advertising `issues.list.filters` (bd 1.4.0+) is first asked for one
deferred row whose `defer_until` is due (a UTC `defer_before`, a minute past the
client's clock), and gets `ready?limit=1` only if there is one. A server without
it (bd 1.3.x) gets `ready?limit=1` every time.

Every request declares `Bd-Wire-Revision: 2` (`CLIENT_WIRE_REVISION`, the revision the
pinned spec decodes); `Bd-Project-Id` follows the handshake, where the id is learned. Wire
revision negotiation tolerates both server generations:

| Server | Context | Session |
|---|---|---|
| bd 1.3.x (pre-signal) | no `wire_revision` / `min_client_wire_revision` | decodes them as the spec's retired `0`; `server_wire_revision` is `None`, `wire_revision` infers `1` |
| bd 1.4.x | both members present | `server_wire_revision` is the server's; refused if `min_client_wire_revision > 2` |
| any | `400` `wire_revision_unsupported` | `WireRevisionUnsupported` (keeps the problem, never retried) |
| any | only one of the two members | `IncompatibleService` |

The 1.4.0 spec also adds request inputs WITH a default to operations 1.3.x already serves
(`listIssues` `no_assignee`/`pinned`/... , `UpdateIssueRequest.claim`/`allow_template`/
`force_notes_overwrite`, `CloseIssueRequest.auto_close_molecule`, ...). The generator always
sends a defaulted input, and a bd 1.3.4 server refuses each one as `400 unknown_parameter`
(measured on a scratch 1.3.4 store: `listIssues` on `deferred`, `updateIssue` on
`allow_template`, `closeIssue` on `auto_close_molecule`). The session therefore omits every
post-1.3 defaulted input while it still holds its default (`_POST_1_3_DEFAULTED_PARAMS` /
`_POST_1_3_DEFAULTED_MEMBERS`); omission and the default mean the same on every server, and a
non-default value is sent. `test_session` pins that table against every defaulted input the
generated client has, so a regeneration that adds one fails until it is classified.

Operations new in 1.4.0 are capability-gated session methods (bh-ubbsc9). Each checks its
capability first; a server that does not advertise it (every bd 1.3.x) gets
`CliCompatibilityRequired` (`.capability` set, message naming the matrix rows) and no request:

| Method | Capability | Request | Returns | Kind |
|---|---|---|---|---|
| `list_blocked(parent=, label=, label_any=, exclude_label=)` | `blocked.list` | `GET /v0/beads/blocked` | `BlockedPage` (refused if `has_more`) | read |
| `batch_get_issues(ids)` | `issues.batchGet` | `POST /v0/beads/issues:batchGet` | `BatchGetIssuesResult` (`issues` + `missing`) | read, max `BATCH_GET_MAX_IDS` (1000) |
| `heartbeat_issue(id, HeartbeatIssueRequest)` | `issues.heartbeat` | `POST /v0/beads/issues/{id}:heartbeat` | `HeartbeatIssueResponse` | write |
| `reclaim_issues(ReclaimIssuesRequest)` | `issues.reclaim` | `POST /v0/beads/issues:reclaim` | `ReclaimIssuesResult` | write |
| `advance_molecule(id, AdvanceMoleculeRequest)` | `issues.advanceMolecule` | `POST /v0/beads/issues/{id}:advanceMolecule` | `AdvanceMoleculeResponse` | write |

A read times out as `SessionTimeout`; a write's lost response is `IndeterminateWrite`.

The session returns generated models. `ServiceProblem.problem` retains the
generated RFC 9457 payload. A read deadline raises `SessionTimeout`; a write
transport failure raises `IndeterminateWrite` and requires reconciliation by
reading the affected issue before any retry. `require_cli` names only approved
compatibility or administrative operations. It never retries an HTTP write
through `bd`. Delete and sweep are absent from the session surface.

The installed `operation_matrix_v1.json` is the routing authority for the
filed `bh-bwnys.1` and `bh-sy36q.2/.3/.5` consumers. Its `beads_release` is the
supported range `>=1.3.0,<1.5.0`. Each named operation is
exactly one of `api-ready`, `cli-compatibility`, `administrative`, or `denied`.
Every API-ready row names its `BeadsSession` method and real-service evidence;
every compatibility or administrative row is accepted by `require_cli`. A
`cli-compatibility` row may add `api_ready_when` (`capability`, `session_method`,
`since`, `evidence`): the API route on a server advertising that capability
(`capability_gated_operations()` lists them; `beadhive_core.RoutingTable.select`
resolves the route per server).
Dedicated HTTP routes are supported for comments, claim release, and metadata
compare-and-set, while guarded issue update owns label changes.

The stored-settings plane is read-only here: `list_settings()` (`config.list`)
and `get_setting(key)` (`config.get`), the rows `bd config list` / `bd config
get` read (`work.config.list` / `work.config.get`, bh-6jtufc). The service
withholds a setting whose key names a credential (`token`, `secret`,
`password`, an API-key spelling) as `redacted` with no `value`; a caller that
needs `bd`'s answer must not read that as unset.

Beads v1.3 has no gate lookup, create, or resolve route. Generic issue creation
cannot set `await_type` or atomically reproduce `bd gate create --blocks`, and
generic close is not a proven gate resolution. Review and kickoff gate
operations therefore remain named CLI compatibility routes. The same applies
to merge-slot coordination, Beadhive state dimensions, and the unproved batch
and partial-failure variants; renewable lease heartbeat and reclaim stay CLI
routes on 1.3.x and are capability-gated to the API on 1.4.0.
