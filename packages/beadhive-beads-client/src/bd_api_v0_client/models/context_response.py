from __future__ import annotations

from collections.abc import Mapping
from typing import Any, TypeVar, cast

from attrs import define as _attrs_define
from attrs import field as _attrs_field

from ..types import UNSET, Unset

T = TypeVar("T", bound="ContextResponse")


@_attrs_define
class ContextResponse:
    """The server's identity handshake. Every member is a deliberate, permanent choice; the field set is an allowlist
    frozen by a test that checks it against BOTH this document and the generated Go struct, so a field cannot arrive
    here as a side effect of the server's configuration growing one. In particular the workspace's sync remote is
    EXCLUDED, in this and every future version, because remote URLs routinely embed credentials — as are the database
    bind host/port (advertising them invites clients to bypass this API and dial the database directly) and the
    loopback/non-loopback bind mode.

    TWO MEMBERS ARE OPTIONAL, and they are the only two that describe the SERVER's filesystem rather than the
    workspace's logical identity: `beads_dir` and `repo_root`. A client must be able to read them as absent. Everything
    a remote caller identifies a workspace by is elsewhere and stays required — `project_id`, `database`, `backend`,
    `dolt_mode` — and an absolute host path is not something a remote caller can act on in any case: it cannot open it.
    `bd serve` publishes both, so a client reading a `bd serve` today sees no change; what the relaxation buys is that a
    deployment which does not want to disclose its filesystem layout can withhold them and still serve a body that
    conforms to this document.

        Attributes:
            api_version (str): The path major this server serves. `v0` for this document.
            bd_version (str): The release version of the serving binary. The only field a client may compare as a version,
                and only for behavioral changes tied to a release.
            schema_version (int): The shared JSON schema version — the same constant the CLI's stdout JSON envelope reports.
                Diagnostic only: it can move for CLI-only reasons with no HTTP wire change, so clients MUST NOT branch on it.
            backend (str): Storage backend name.
            dolt_mode (str): Which storage mode this workspace is served from.
            database (str): Logical database name (not a host or a DSN).
            project_id (str): Logical project identifier.
            capabilities (list[str]): The tokens this server advertises: the OPERATIONS it implements, derived from its
                route table, and the server-wide BEHAVIORS it enforces. v0's operation vocabulary is `ready.list`,
                `ready.count`, `blocked.list`, `issues.list`, `issues.query`, `issues.count`, `issues.get`, `issues.related`,
                `issues.create`, `issues.addComment`, `issues.batchClose`, `issues.claim`, `issues.claimNext`, `issues.release`,
                `issues.heartbeat`, `issues.close`, `issues.reopen`, `issues.update`, `issues.sweep`, `issues.delete`,
                `issues.batchGet`, `issues.reclaim`, `issues.batchCreate`, `issues.batchApply`, `stats.get`, `config.list`,
                `config.get`, `config.set`, `config.unset`, `dependencies.cycles`, `dependencies.list`, `dependencies.count`,
                `dependencies.blocking`, `dependencies.tree`, `dependencies.add`, `dependencies.remove`, `memories.list`,
                `memories.get`, `memories.remember`, `memories.forget`, `events.list`, `events.watch`, `issues.casMetadata`,
                `issues.advanceMolecule`; the behavior tokens are `project.enforce`, which announces that a `Bd-Project-Id`
                stamp for the wrong workspace is refused here rather than silently ignored, `issues.batchApplyLarge`, which
                announces that `POST /v0/beads/issues:batchApply` accepts the RAISED envelope — up to 1000 items
                (`ApplyBatchRequest.items.maxItems`), a 16 MiB body, and (for a request over 100 items) a run budget that
                EXTENDS to an operator-configured ceiling (`bd serve --large-apply-ceiling`, 5 minutes by default) — rather than
                the original 100-item, 4 MiB bound. The ceiling is a flat whole-run budget, not a value scaled by item count: a
                101-item request and a 1000-item request both get the same extended budget. A request at or under 100 items is
                unaffected either way and keeps the server's ordinary deadline exactly as before. A client that checks for this
                token before sending a plan over 100 items learns whether THIS server accepts it without paying for a round trip
                an older server would refuse anyway, and `issues.list.sort`, which announces that `GET /v0/beads/issues` accepts
                the `sort` query parameter (two closed, pageable total orders — see that parameter) rather than silently
                answering `unknown_parameter`, and `issues.count.scope`, which announces that `GET /v0/beads/issues:count`
                accepts `parent`, `no_parent`, `exclude_type`, and `exclude_status` (see those parameters) rather than silently
                answering `unknown_parameter` for all four, `issues.sweep.wispsPlane`, which announces that `POST
                /v0/beads/issues:sweep` accepts the `wisps-plane` value of `tier` rather than silently answering
                `invalid_value`, `issues.sweep.liveDependents`, which announces that the same operation accepts
                `protect_live_dependents` and answers `skipped.live_dependent` rather than silently answering
                `unknown_parameter`, `issues.sweep.limit`, which announces that it accepts `limit` and answers `remaining`
                rather than silently answering `unknown_parameter`, `issues.sweep.retainIds`, which announces that the same
                operation accepts `retain_ids` and answers `retain_ids` rather than silently answering `unknown_parameter` —
                and, with it, that EVERY create on this surface refuses an id a retaining sweep retired with `410`
                `idempotency_expired` rather than re-creating it, `issues.sweep.retainedTypes`, which announces that the same
                operation holds back every candidate whose issue type the workspace's types.retained setting names unless the
                request sets `retain_ids`, and answers `skipped.retention_required` — an older server deletes those beads
                without retiring their ids, `issues.batchApply.depAddLineage`, which announces that a `dep_add` item on `POST
                /v0/beads/issues:batchApply` accepts `has_spawner` and `thread_id` (see `ApplyDepAddItem`) rather than a `400`
                naming the member unknown, and `issues.update.allowTemplate`, which announces that `PATCH /v0/beads/issues/{id}`
                accepts `allow_template` (see `UpdateIssueRequest`) rather than a `400` naming the member unknown, and
                `issues.update.persistence`, which announces that `PATCH /v0/beads/issues/{id}` accepts a `persistence` member
                in its `patch` (see `IssuePatchBody`), the plane move behind `bd promote`, rather than a `400` naming the member
                unknown, and `issues.create.defaultPriority`, which announces that a create (`POST /v0/beads/issues`,
                `issues:batchCreate` and `issues:batchApply` create items) with no `priority` member stores the default P2
                rather than P0, and `issues.close.autoCloseMolecule`, which announces that `POST /v0/beads/issues/{id}:close`
                and `POST /v0/beads/issues:batchClose` accept `auto_close_molecule` and answer `auto_closed_molecule` and
                `molecule_auto_close_refusal` rather than a `400` naming the member unknown, `issues.list.search`, which
                announces that `GET /v0/beads/issues` accepts `q`, `bd search`'s free text (see that parameter), rather than
                silently answering `unknown_parameter`, `issues.list.noAssignee`, `issues.list.title` and `issues.list.ids`,
                which announce that `GET /v0/beads/issues` accepts `no_assignee`, `title` and the repeatable `id` respectively
                (`bd list --no-assignee`, `--title` and `--id`; see those parameters) rather than answering `unknown_parameter`,
                `dependencies.blocking.isBlocked`, which announces that `GET /v0/beads/dependencies/blocking` accepts
                `is_blocked` and answers each item's stored, transitive `is_blocked` flag (see that parameter) rather than
                silently answering `unknown_parameter`, and `issues.update.claim`, which announces that `PATCH
                /v0/beads/issues/{id}` accepts `claim` (see `UpdateIssueRequest`) and resolves the claimed id on both planes, so
                a wisp is claimable there, rather than a `400` naming the member unknown, and `issues.create.gates`, which
                announces that `POST /v0/beads/issues` and `issues:batchApply` create items accept the gate members
                `await_type`, `await_id`, `timeout` and `waiters` (see `CreateIssueRequest`), and `issues.update.gates`, which
                announces that `PATCH /v0/beads/issues/{id}`'s `patch` and an `issues:batchApply` update item's `patch` accept
                `await_id` and `waiters` (see `IssuePatchBody`), each rather than a `400` naming the member unknown, and
                `issues.list.filters`, which announces that `GET /v0/beads/issues` accepts the rest of `bd list`'s filter
                vocabulary (the updated, closed, defer and due bounds, the priority range, the text, external-ref, label-
                pattern, label-regex and spec matches, and the empty-description, no-labels, no-parent, exclude-type, exclude-
                status, pinned, no-pinned, deferred, overdue, mol-type and wisp-type filters; see those parameters) rather than
                answering `unknown_parameter`, and `issues.arrivalSeq`, which announces that every Issue-shaped schema carries
                `arrival_seq`, the commit-ordered create sequence storage stamps on a wisp-plane record (see
                `Issue.arrival_seq`; build-level like the others — records are stamped only while the workspace journals, which
                `GET /v0/beads/events` reports by answering `409 events_journal_disabled` when it does not), and
                `issues.delete.containmentCascade`, which announces that `issues:delete`'s `cascade` deletes only the named
                beads' parent-child descendants and orphans every other dependent (see `DeleteIssuesRequest.cascade`; a server
                without it deletes every transitive dependent, so a client refuses to send `cascade` to one). One behavior token
                is CONDITIONAL rather than build-level: `policy.external_dependencies` announces that this server's ready,
                blocked-listing, claim, claim-next, close, blocking and dependency-tree operations already apply bd's external-
                dependency policy (an issue blocked by an unsatisfied `external:<project>:<capability>` dependency is neither
                ready, claimable nor closable without force, and the blocked listing lists it with that dependency in its
                `blocked_by`). A server advertises it only when it enforces that policy; a client that sees it must not apply
                the policy again, and a client that does not see it applies the policy itself. The list grows additively, and an
                operation never appears here unless it is fully implemented. This is how a client checks for an operation or a
                behavior — never the version string.

                THIS LIST IS BUILD-LEVEL, NOT WORKSPACE-LEVEL, apart from the conditional `policy.external_dependencies` above,
                which depends on how this server composed its roles rather than on the build. It says which operations this
                binary serves, and for every entry but two that is the whole answer. `events.list` and `events.watch` are the
                exceptions: the durable events journal is a per-workspace setting that is OFF by default, so a server that
                advertises them may still refuse every request to both with 409 `events_journal_disabled` — correctly, because
                the operations exist and the workspace has no journal. A consumer of either MUST treat the capability as "this
                server speaks it" and the 409 as "not on this workspace", and must not read the capability as a promise that
                records will arrive.
            wire_revision (int): A counter bumped on every release whose wire format changed in a way an unaware client
                could MISDECODE: an existing member's JSON type or meaning changed, or a member was removed or renamed. Adding a
                brand-new member to an existing schema, or a brand-new operation, is ADDITIVE and never bumps it — an old client
                simply never asks for the new member and is unaffected. That promise does not extend to a new REQUIRED request
                input (a request-body member or a parameter): it misdecodes nothing, so it bumps nothing, but an old client that
                never sends it is refused. The drift gate below records a new required parameter or body member as an ordinary
                addition and asks for no bump, so keeping old clients working through one is that change's own review's job.

                Revision history, and it only ever grows by appending a row:

                * `0` — every server before 1.3.0. `revision` and
                  `expected_version` were JSON integers, and this field did not
                  exist: an absent `wire_revision` together with a `bd_version`
                  below `1.3.0` IS a `0`.
                * `1` — 1.3.0 up to, but not including, the release that adds this
                  field. `revision` and `expected_version` moved to DECIMAL-STRING
                  tokens (#6053) under the same `api_version: "v0"`, with nothing
                  in the handshake to tell an integer-expecting client the shape
                  had moved underneath it. That silent gap is the whole reason
                  this field exists.
                * `2` — the first release whose `ContextResponse` carries
                  `wire_revision` and `min_client_wire_revision` at all. Still
                  current: S4 widened `SweepRequest.tier`'s enum to add
                  `wisps-plane` and added `protect_live_dependents` and `limit`
                  alongside it, and none of the three bumped this counter.
                  `SweepRequest` is a REQUEST-body-only schema — no response ever
                  carries it — so nothing decodes it out of a server reply; the
                  new enum member and the two new fields are each something only
                  an UPDATED CLIENT chooses to send, behind their own behavior
                  tokens (`issues.sweep.wispsPlane`, `issues.sweep.liveDependents`,
                  `issues.sweep.limit`). An old client that never sends any of the
                  three has nothing to misdecode, which is exactly the additive
                  case this field exists to NOT gate. The wireshape drift gate
                  (`internal/httpapi/wireshape`) tracks, per member, whether it is
                  reachable from a request body, a response, or both, and treats
                  an enum WIDENING as additive only on a request-only member —
                  the identical widening on a response-side (or request+response)
                  member still counts as changed and still demands a bump, since
                  an existing client decoding a response must keep recognizing
                  every value the server might send it.


                PRESENCE, not just value: a generated client whose JSON decoder zero-values a missing integer field cannot tell,
                by looking at a decoded `0` alone, whether the server SENT `0` or sent nothing. This is never actually ambiguous
                in practice, because `0` and `1` are PERMANENTLY RETIRED values — they describe servers that predate this field
                or carried the brief interim string shape, and no server that implements this field (`CurrentWireRevision`
                starts at `2` and only increases) will ever legitimately send a literal `0` or `1`. A decoded `0` can therefore
                only mean "this server omitted the field," and a client inferring from `bd_version` per the paragraph below is
                doing exactly the right thing in that case, never guessing at a value the field could have meant on its own. A
                client that wants presence as a first-class fact rather than an inference anyway should decode `wire_revision`
                into a nullable type, or check for the JSON key's presence directly, instead of relying on this retirement
                guarantee.

                A client talking to a server that omits this member entirely is talking to a pre-signal server. `bd_version` is
                a HINT for that case, never proof: compare it as semver WITH PRE-RELEASE identifiers, and treat `>= 1.3.0-rc.1`
                — not the release cutoff `1.3.0` itself — as a hint toward `1`, anything below as a hint toward `0`. The release
                cutoff is wrong on its own because a `1.3.0-rc.N` pre-release build already carries the `1` shape and sorts
                BELOW `1.3.0`.

                Known exceptions make even that corrected hint unreliable, which is why it is advisory rather than
                authoritative:

                * Builds from `main` up to commit `b3ef65c85` report
                  `bd_version: "1.2.2"` — below the `1.3.0-rc.1` hint cutoff —
                  while already sending the string-typed shape (`1`, not `0`).
                * The bd-enterprise compatibility line at commit `d3ab32773462`
                  reports `bd_version: "1.1.0"` while also sending the
                  string-typed shape.


                Because builds like these exist, a client MUST NOT trust the inferred revision to pick a decoder. Instead it
                MUST do ONE of: accept `revision` and `expected_version` as EITHER a JSON string OR a JSON number whenever
                `wire_revision` is absent, or probe the actual shape directly (for instance by inspecting the JSON type of a
                `revision` value already in hand). A client MUST NEVER refuse a request solely because the inferred revision is
                `0` — `0` here means only "this is an unreliable hint," never a confirmed fact to gate decoding on by itself. A
                client that still cannot cope with either shape after probing must refuse to proceed rather than guess, exactly
                as it would for a `wire_revision` it read directly and does not understand.

                This document's own drift gate is `TestWireShapeDigest` (`internal/httpapi/wireshape`): a golden digest of every
                EXISTING response member AND request body member's (schema, member, type, format, enum, required, nullable),
                plus the item shape of an array member and the value shape of an `additionalProperties` map, recursing through
                `$ref` and through a schema's own `allOf` or `oneOf`. The same digest also covers every operation PARAMETER
                (query, path and header) across every operation, keyed by operationId + location + name rather than by schema,
                recording its type, item shape (for an array parameter), enum, required, style, explode and default — style and
                explode as their effective values, OpenAPI's defaults filled in where the document leaves them unset. It fails
                CI the moment any one of these — member or parameter — changes without this field's Go constant
                (`CurrentWireRevision`, `internal/httpapi/wire_revision.go`) increasing to match. Regenerate the golden with `go
                run ./internal/httpapi/wireshape/cmd/gendigest` after a deliberate, revision-bumped change, and commit the
                result — see that package's doc.go for the exact command. A purely additive member, parameter or operation also
                changes the golden (it is appended to, never frozen in place) but needs no revision bump to pass; the command
                itself refuses to write a changed or removed entry at an unbumped revision, refuses any write at a LOWER
                revision than the golden records, and refuses to create a golden that does not exist yet unless run with
                `-init`. The digest is a boundary, not the whole wire: value constraints such as `maxLength`, `maximum`,
                `pattern` or `maxItems` are outside it, on members and parameters alike, and so is a composition keyword on a
                single member's own value (this document uses none); an object-typed parameter, or one described by `content`
                rather than `schema`, is recorded only as its container. Narrowing a constraint trips no gate, so such a change
                must be weighed against this counter in its own review.

                Every request PARAMETER (query, path or header) and every request BODY MEMBER, added to an EXISTING operation
                after this document, must carry a capability token in its own description, exactly as `capabilities` members do
                above — `TestNewParameterOnExistingOperationHasABehaviorToken` enforces it against two frozen baselines
                (`internal/httpapi/testdata/pretoken_parameters.json` for parameters, `pretoken_request_body_members.json` for
                body members) of every parameter and body member this document already had the day each rule was written. A
                member on its baseline is grandfathered and never needs a token; any member not on it — present now or added
                later, on an operation that already existed when the relevant baseline was frozen — must carry one today. A
                BRAND-NEW operation (one absent from the third frozen file, `pretoken_operations.json`) is exempt entirely: its
                own review decides its capability story, not a baseline written before it existed. The token itself must also be
                one `Capabilities()` actually serves — a backticked string merely shaped like a token proves nothing on its own.
                All three baselines are written once and never regenerated: only a pre-existing, untokened member or operation
                ever belongs on them, a newly tokened member satisfies the rule without needing an entry at all, and
                `TestPretokenBaselinesNeverGrow` pins their sizes so nothing can hand-add a new exemption instead of a token.
                `issues.list.sort` is the first deliberate use of the parameter rule; it also closes the one gap the rule was
                written to catch, since `sort` itself shipped (#5666) with no token at all.
            min_client_wire_revision (int): The OLDEST client `wire_revision` this server still answers correctly. A client
                whose own compiled `wire_revision` is below this number should refuse to dial at all, the same way it refuses an
                unknown `api_version`: nothing it does with a response shaped for this revision is safe to assume.

                A client MAY declare the revision it was built for on every request with the optional `Bd-Wire-Revision` header
                (see the document-level rule above). When it does, and the declared value is below this member, the server
                refuses with `400` / `code: invalid_argument` / `param: "Bd-Wire-Revision"` / `reason:
                "wire_revision_unsupported"` rather than risk serving a body the caller has already said it cannot decode. The
                header is OPTIONAL and an absent one is served exactly as today — this is additive wire surface, not a new
                precondition on requests already in the field, exactly as `Bd-Project-Id` is.
            beads_dir (str | Unset): Absolute path of the served workspace's `.beads` directory, when the server discloses
                it. A host path: `bd serve` publishes it because it is a single-workspace server's most legible workspace-
                identity handshake for the operator reading it, and disclosing it to network peers is part of what that operator
                accepts when binding beyond loopback.

                OPTIONAL, and absent means only that this server does not disclose its filesystem layout — never that it has no
                workspace. A client MUST NOT require it, MUST NOT treat absence as an error, and has no use for the value beyond
                display: it is a path on the SERVER's filesystem, which the client cannot open. Identify the workspace by
                `project_id` and `database`, which are required.
            repo_root (str | Unset): Absolute path of the served repository root, when the server discloses it. OPTIONAL on
                the same terms as `beads_dir`; see it.
    """

    api_version: str
    bd_version: str
    schema_version: int
    backend: str
    dolt_mode: str
    database: str
    project_id: str
    capabilities: list[str]
    wire_revision: int
    min_client_wire_revision: int
    beads_dir: str | Unset = UNSET
    repo_root: str | Unset = UNSET
    additional_properties: dict[str, Any] = _attrs_field(init=False, factory=dict)

    def to_dict(self) -> dict[str, Any]:
        api_version = self.api_version

        bd_version = self.bd_version

        schema_version = self.schema_version

        backend = self.backend

        dolt_mode = self.dolt_mode

        database = self.database

        project_id = self.project_id

        capabilities = self.capabilities

        wire_revision = self.wire_revision

        min_client_wire_revision = self.min_client_wire_revision

        beads_dir = self.beads_dir

        repo_root = self.repo_root

        field_dict: dict[str, Any] = {}
        field_dict.update(self.additional_properties)
        field_dict.update(
            {
                "api_version": api_version,
                "bd_version": bd_version,
                "schema_version": schema_version,
                "backend": backend,
                "dolt_mode": dolt_mode,
                "database": database,
                "project_id": project_id,
                "capabilities": capabilities,
                "wire_revision": wire_revision,
                "min_client_wire_revision": min_client_wire_revision,
            }
        )
        if beads_dir is not UNSET:
            field_dict["beads_dir"] = beads_dir
        if repo_root is not UNSET:
            field_dict["repo_root"] = repo_root

        return field_dict

    @classmethod
    def from_dict(cls: type[T], src_dict: Mapping[str, Any]) -> T:
        d = dict(src_dict)
        api_version = d.pop("api_version")

        bd_version = d.pop("bd_version")

        schema_version = d.pop("schema_version")

        backend = d.pop("backend")

        dolt_mode = d.pop("dolt_mode")

        database = d.pop("database")

        project_id = d.pop("project_id")

        capabilities = cast(list[str], d.pop("capabilities"))

        wire_revision = d.pop("wire_revision")

        min_client_wire_revision = d.pop("min_client_wire_revision")

        beads_dir = d.pop("beads_dir", UNSET)

        repo_root = d.pop("repo_root", UNSET)

        context_response = cls(
            api_version=api_version,
            bd_version=bd_version,
            schema_version=schema_version,
            backend=backend,
            dolt_mode=dolt_mode,
            database=database,
            project_id=project_id,
            capabilities=capabilities,
            wire_revision=wire_revision,
            min_client_wire_revision=min_client_wire_revision,
            beads_dir=beads_dir,
            repo_root=repo_root,
        )

        context_response.additional_properties = d
        return context_response

    @property
    def additional_keys(self) -> list[str]:
        return list(self.additional_properties.keys())

    def __getitem__(self, key: str) -> Any:
        return self.additional_properties[key]

    def __setitem__(self, key: str, value: Any) -> None:
        self.additional_properties[key] = value

    def __delitem__(self, key: str) -> None:
        del self.additional_properties[key]

    def __contains__(self, key: str) -> bool:
        return key in self.additional_properties
