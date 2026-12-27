"""One workspace-bound Beads ``/v0`` session over the generated ``bd_api_v0_client``.

The session deliberately has no delete or sweep entry point. Callers select CLI
compatibility explicitly for operations whose HTTP semantics are not approved.
"""

from __future__ import annotations

import copy
import json
import re
import subprocess
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from functools import cache
from importlib.resources import files
from pathlib import Path
from typing import Any, TypeVar
from urllib.parse import urlsplit

import attrs
import httpx

from bd_api_v0_client.api.default import (
    add_comment,
    add_dependencies,
    advance_molecule,
    apply_batch,
    batch_get_issues,
    claim_issue,
    claim_next_issue,
    close_issue,
    compare_and_set_metadata,
    create_issue,
    get_issue,
    get_setting,
    health,
    heartbeat_issue,
    list_blocked_issues,
    list_dependencies,
    list_issues,
    list_ready_work,
    list_settings,
    reclaim_issues,
    release_issue,
    remove_dependency,
    reopen_issue,
    update_issue,
)
from bd_api_v0_client.client import AuthenticatedClient
from bd_api_v0_client.models import (
    AddCommentRequest,
    AddDependenciesRequest,
    AddDependenciesResponse,
    AdvanceMoleculeRequest,
    AdvanceMoleculeResponse,
    ApplyBatchRequest,
    ApplyBatchResponse,
    BatchGetIssuesRequest,
    BatchGetIssuesResult,
    BlockedPage,
    ClaimNextRequest,
    ClaimNextResponse,
    ClaimRequest,
    ClaimResponse,
    CloseIssueRequest,
    CloseIssueResponse,
    Comment,
    CompareAndSetMetadataRequest,
    CompareAndSetMetadataResponse,
    ContextResponse,
    CreateIssueRequest,
    DependencyEdges,
    HeartbeatIssueRequest,
    HeartbeatIssueResponse,
    Issue,
    IssueDetails,
    IssuesPage,
    ListIssuesSort,
    Problem,
    ReadyPage,
    ReclaimIssuesRequest,
    ReclaimIssuesResult,
    ReleaseIssueRequest,
    ReleaseIssueResponse,
    RemoveDependencyRequest,
    RemoveDependencyResponse,
    ReopenIssueRequest,
    ReopenIssueResponse,
    Setting,
    SettingsPage,
    UpdateIssueRequest,
    UpdateIssueResponse,
)
from bd_api_v0_client.types import UNSET, Response

T = TypeVar("T")
#: The ``ContextResponse.wire_revision`` the pinned (bd 1.4.0) spec, and so this generated client,
#: decodes. Sent on every request as ``Bd-Wire-Revision``; a server whose
#: ``min_client_wire_revision`` is above it refuses us, and so do we.
CLIENT_WIRE_REVISION = 2
#: The revision a pre-signal server (bd 1.3.x: no ``wire_revision`` member at all) serves. The
#: spec retires ``0`` and ``1`` as sent values, so the inference never collides with a real one.
PRE_SIGNAL_WIRE_REVISION = 1
_WIRE_REVISION_MEMBERS = ("wire_revision", "min_client_wire_revision")
#: The behaviour a server advertises when its issue listing takes ``defer_before`` (bd 1.4.0+).
_LIST_FILTERS = "issues.list.filters"
#: How far past our own clock the readiness read looks for an expired defer. The service compares
#: with the store's clock: looking too far only costs one ready read, looking too short would
#: leave a bead that is due still ``deferred``.
_DEFER_CLOCK_MARGIN = timedelta(seconds=60)
#: Request inputs the pinned spec added after bd 1.3.0 that carry a spec ``default``, keyed by
#: generated operation module (query parameters) and generated model class (body members). The
#: generator always sends a defaulted input, and a bd 1.3.x server refuses a parameter or body
#: member it does not know (``400``), so the session omits each one while it still holds its
#: default: an omitted input and its default mean the same on every server. A non-default value
#: is a caller asking for post-1.3 behaviour, and is sent. ``test_session`` pins this table
#: against every defaulted input the generated client has.
_POST_1_3_DEFAULTED_PARAMS: dict[str, frozenset[str]] = {
    "count_issues": frozenset({"include_ephemeral", "no_parent"}),
    "list_blocking_annotations": frozenset({"is_blocked"}),
    "list_issues": frozenset(
        {
            "deferred",
            "empty_description",
            "no_assignee",
            "no_labels",
            "no_parent",
            "no_pinned",
            "overdue",
            "pinned",
        }
    ),
}
_POST_1_3_DEFAULTED_MEMBERS: dict[str, frozenset[str]] = {
    "AdvanceMoleculeRequest": frozenset({"auto_claim"}),
    "ApplyUpdateItem": frozenset({"force_notes_overwrite"}),
    "BatchCloseRequest": frozenset({"auto_close_molecule"}),
    "CloseIssueRequest": frozenset({"auto_close_molecule"}),
    "SweepRequest": frozenset({"protect_live_dependents", "retain_ids"}),
    "UpdateIssueRequest": frozenset({"allow_template", "claim", "force_notes_overwrite"}),
}
_BASE_CAPABILITIES = frozenset({"project.enforce", "issues.get", "issues.list", "ready.list"})


@cache
def load_operation_matrix() -> dict[str, Any]:
    """Load the installed routing evidence consumed by downstream core code."""
    payload = files("beadhive_beads_client").joinpath("operation_matrix_v1.json").read_text()
    return json.loads(payload)


def cli_compatibility_operations() -> frozenset[str]:
    """Return every explicitly approved CLI or administrative operation name."""
    return frozenset(
        row["name"]
        for row in load_operation_matrix()["operations"]
        if row["classification"] in {"cli-compatibility", "administrative"}
    )


def capability_gated_operations() -> dict[str, tuple[str, ...]]:
    """Each capability that upgrades a ``cli-compatibility`` row to an API route, mapped to the
    row names it upgrades (the rows' ``api_ready_when.capability``), in matrix order."""
    gated: dict[str, list[str]] = {}
    for row in load_operation_matrix()["operations"]:
        gate = row.get("api_ready_when")
        if gate is not None:
            gated.setdefault(str(gate["capability"]), []).append(str(row["name"]))
    return {capability: tuple(names) for capability, names in gated.items()}


#: ``BatchGetIssuesRequest.ids`` ``maxItems``: the cap is on the request, counted before the
#: server collapses duplicates. A caller with more ids splits them (each request is its own
#: snapshot).
BATCH_GET_MAX_IDS = 1000

#: Supported bd releases: at least this version, any later 1.x.y (major version is the cap).
#: 1.3.4 is the global bd floor (release-channels ADR OD5; bh-6wfosk.3), the same on every
#: channel and in the Rust client (`crates/beadhive/src/bd_api_v0/session.rs`).
MIN_BD_VERSION = (1, 3, 4)
MAX_BD_MAJOR = 1
_BD_VERSION_CORE = re.compile(r"^v?(\d+)\.(\d+)\.(\d+)")


def _bd_version_supported(version: str | None) -> bool:
    """Whether ``version`` is ``>=1.3.4,<2``. Only the numeric ``major.minor.patch`` core is
    compared (a ``-rc1``/``-dev`` suffix is ignored); an unparseable version is unsupported."""
    match = _BD_VERSION_CORE.match(version or "")
    if not match:
        return False
    core = tuple(int(g) for g in match.groups())
    return core >= MIN_BD_VERSION and core[0] <= MAX_BD_MAJOR


def _omit_post_1_3_defaults(value: T) -> T:
    """``value`` with each post-1.3 defaulted body member still at its default set to ``UNSET``,
    through nested models and lists. The caller's object is never mutated (a changed model is a
    shallow copy)."""
    if isinstance(value, list):
        items = [_omit_post_1_3_defaults(item) for item in value]
        changed = any(new is not old for new, old in zip(items, value, strict=True))
        return items if changed else value  # type: ignore[return-value]
    if not attrs.has(type(value)):
        return value
    omit = _POST_1_3_DEFAULTED_MEMBERS.get(type(value).__name__, frozenset())
    changes: dict[str, object] = {}
    for member in attrs.fields(type(value)):
        current = getattr(value, member.name)
        if (
            member.name in omit
            and type(current) is type(member.default)
            and current == member.default
        ):
            changes[member.name] = UNSET
            continue
        scrubbed = _omit_post_1_3_defaults(current)
        if scrubbed is not current:
            changes[member.name] = scrubbed
    if not changes:
        return value
    clone = copy.copy(value)
    for name, new in changes.items():
        setattr(clone, name, new)
    return clone


class IncompatibleService(RuntimeError):
    """The service identity or wire contract differs from the pinned ``/v0`` contract."""


class CapabilityMissing(IncompatibleService):
    """The negotiated service does not advertise a required operation."""


class WireRevisionUnsupported(IncompatibleService):
    """The service no longer answers this client's ``CLIENT_WIRE_REVISION`` correctly.

    Raised from the context floor or from a ``wire_revision_unsupported`` refusal; never
    retryable (``__cause__`` is not a ``ServiceProblem``), the refusal is kept on ``problem``.
    """

    def __init__(self, message: str, problem: Problem | None = None) -> None:
        self.problem = problem
        super().__init__(message)


class SessionTimeout(RuntimeError):
    """A read exceeded its request deadline."""


class IndeterminateWrite(RuntimeError):
    """A write may have committed; reconcile by reading before deciding what to do."""


class CliCompatibilityRequired(RuntimeError):
    """A named operation must be performed through an explicitly selected CLI path.

    Raised by :meth:`BeadsSession.require_cli` for a row with no API route at all, and — before
    any request is sent — by a capability-gated session method whose capability the negotiated
    server does not advertise (``capability`` names it; a bd 1.3.x server advertises none of the
    1.4.0 operations). Deliberately NOT an :class:`IncompatibleService`: the session is capable,
    only this one operation takes its named ``bd`` route on this server, so a caller selects that
    route for the operation instead of treating the whole session as unavailable.
    """

    def __init__(self, message: str, *, capability: str | None = None) -> None:
        self.capability = capability
        super().__init__(message)


class ServiceProblem(RuntimeError):
    """A typed RFC 9457 refusal from Beads."""

    def __init__(self, problem: Problem) -> None:
        self.problem = problem
        super().__init__(f"Beads {problem.status} {problem.code} (request {problem.request_id})")


@dataclass(frozen=True)
class ExpectedContext:
    project_id: str
    database: str
    required_capabilities: frozenset[str] = _BASE_CAPABILITIES
    repo_root: Path | None = None


@dataclass(frozen=True)
class RemoteEndpoint:
    url: str
    token: str | None = field(default=None, repr=False)
    timeout_seconds: float = 10.0
    # Deadline for mutating requests. Distinct from ``timeout_seconds`` (the read/probe
    # deadline): a large ``batchApply`` legitimately outlives a 5 s readiness probe.
    write_timeout_seconds: float = 60.0


@dataclass(frozen=True)
class LocalEndpoint:
    repo_root: Path
    port: int
    bd_executable: Path = Path("bd")
    token_file: Path | None = None
    startup_seconds: float = 15.0
    timeout_seconds: float = 10.0
    write_timeout_seconds: float = 60.0

    def __post_init__(self) -> None:
        if not 1 <= self.port <= 65535:
            raise ValueError("local Beads service requires a fixed TCP port")
        if (
            self.startup_seconds <= 0
            or self.timeout_seconds <= 0
            or self.write_timeout_seconds <= 0
        ):
            raise ValueError("Beads service deadlines must be positive")


class BeadsSession:
    """Generated SDK composition for one verified Beads workspace.

    ``transport`` is an HTTP test seam. It cannot change the pinned wire types.
    There is intentionally no automatic HTTP-to-CLI retry after a write.
    """

    def __init__(
        self,
        endpoint: RemoteEndpoint | LocalEndpoint,
        expected: ExpectedContext,
        *,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.endpoint = endpoint
        self.expected = expected
        self._transport = transport
        self._process: subprocess.Popen[bytes] | None = None
        self._http: httpx.Client | None = None
        self._sdk: AuthenticatedClient | None = None
        self._http_write: httpx.Client | None = None
        self._sdk_write: AuthenticatedClient | None = None
        self.context: ContextResponse | None = None
        #: The server's own ``wire_revision``, or ``None`` for a pre-signal (bd 1.3.x) server.
        self.server_wire_revision: int | None = None

    @property
    def wire_revision(self) -> int | None:
        """The negotiated wire revision: the server's own, or the pre-signal inference."""
        if self.context is None:
            return None
        if self.server_wire_revision is None:
            return PRE_SIGNAL_WIRE_REVISION
        return self.server_wire_revision

    def __enter__(self) -> BeadsSession:
        self.open()
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()

    def open(self) -> BeadsSession:
        if self._sdk is not None:
            return self
        endpoint = self.endpoint
        if isinstance(endpoint, LocalEndpoint):
            token = self._read_token(endpoint.token_file) if endpoint.token_file else None
            url = f"http://127.0.0.1:{endpoint.port}"
            if self._transport is None:
                argv = [
                    str(endpoint.bd_executable),
                    "-C",
                    str(endpoint.repo_root),
                    "serve",
                    "--addr",
                    f"127.0.0.1:{endpoint.port}",
                ]
                if endpoint.token_file:
                    argv.extend(["--auth-token-file", str(endpoint.token_file)])
                self._process = subprocess.Popen(
                    argv,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    close_fds=True,
                )
            startup_deadline = time.monotonic() + endpoint.startup_seconds
        else:
            url, token = endpoint.url, endpoint.token
            # A blank or whitespace token is no token (as the Rust client), never an
            # unauthenticated request the caller believes is authenticated; a token is trimmed.
            token = token.strip() if token is not None else None
            token = token or None
            loopback = _check_remote_url(url)
            if token is None and not loopback:
                raise ValueError("remote Beads endpoint requires a bearer token")
            startup_deadline = time.monotonic()
        # Bd-Wire-Revision is optional and additive: a pre-signal server ignores it, a 1.4+ server
        # refuses it (wire_revision_unsupported) if it no longer answers this revision correctly.
        headers = {"Bd-Wire-Revision": str(CLIENT_WIRE_REVISION)}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        timeout = httpx.Timeout(endpoint.timeout_seconds)
        self._http = httpx.Client(
            base_url=url,
            headers=headers,
            timeout=timeout,
            transport=self._transport,
            trust_env=False,
        )
        self._sdk = AuthenticatedClient(base_url=url, token=token or "", timeout=timeout)
        self._sdk.set_httpx_client(self._http)
        # Writes get their own deadline on a sibling client (same transport and headers).
        write_timeout = httpx.Timeout(endpoint.write_timeout_seconds)
        self._http_write = httpx.Client(
            base_url=url,
            headers=headers,
            timeout=write_timeout,
            transport=self._transport,
            trust_env=False,
        )
        self._sdk_write = AuthenticatedClient(
            base_url=url, token=token or "", timeout=write_timeout
        )
        self._sdk_write.set_httpx_client(self._http_write)
        try:
            self._negotiate(startup_deadline)
        except Exception:
            self.close()
            raise
        return self

    @staticmethod
    def _read_token(path: Path) -> str:
        token = next((line.strip() for line in path.read_text().splitlines() if line.strip()), "")
        if not token:
            raise ValueError("Beads token file has no token")
        return token

    def _negotiate(self, deadline: float) -> None:
        while True:
            try:
                assert self._sdk is not None
                live = health.sync_detailed(client=self._sdk)
                if live.status_code != 200:
                    raise IncompatibleService(f"Beads health probe returned {live.status_code}")
                context, server_revision = self._fetch_context()
                self._verify_context(context, server_revision)
                self.context = context
                self.server_wire_revision = server_revision
                assert self._http is not None
                self._http.headers["Bd-Project-Id"] = context.project_id
                assert self._http_write is not None
                self._http_write.headers["Bd-Project-Id"] = context.project_id
                self._probe_store()
                return
            except (httpx.ConnectError, httpx.TimeoutException, ServiceProblem) as exc:
                if isinstance(exc, ServiceProblem) and exc.problem.reason == (
                    "wire_revision_unsupported"
                ):
                    raise WireRevisionUnsupported(
                        f"Beads refused client wire revision {CLIENT_WIRE_REVISION} "
                        f"(server floor {exc.problem.min_wire_revision!r}, "
                        f"server revision {exc.problem.wire_revision!r})",
                        exc.problem,
                    ) from None
                if time.monotonic() >= deadline:
                    raise IncompatibleService("Beads service did not become ready") from exc
                if self._process is not None and self._process.poll() is not None:
                    raise IncompatibleService(
                        f"Beads service exited during startup (status {self._process.returncode})"
                    ) from exc
                time.sleep(min(0.1, max(0.0, deadline - time.monotonic())))

    def _probe_store(self) -> None:
        """The readiness read: an authorised, project-stamped query of the store.

        ``healthz`` and ``context`` answer from the service process and never touch the database,
        so this is what proves the store can be read and the project stamp is accepted.

        It must also wake an expired defer (status ``deferred``, ``defer_until`` past): claim,
        resume, abandon, the work loop and intake read ``status`` and rely on it. Only a ready
        read does that, and it computes all ready work before cutting the page. So a server that
        can filter on ``defer_before`` is asked whether any defer is due, over every kind of row,
        and gets the ready read only then. A server that cannot (bd 1.3.x) gets the ready read.
        """
        assert self._sdk is not None and self.context is not None
        if _LIST_FILTERS in self.context.capabilities:
            due = self._unwrap(
                list_issues.sync_detailed(
                    client=self._sdk,
                    limit=1,
                    status=["deferred"],
                    defer_before=datetime.now(UTC) + _DEFER_CLOCK_MARGIN,
                    all_=True,
                    include_gates=True,
                    include_infra=True,
                    include_templates=True,
                    include_ephemeral=True,
                )
            )
            if not due.items:
                return
        self._unwrap(list_ready_work.sync_detailed(client=self._sdk, limit=1))

    def _fetch_context(self) -> tuple[ContextResponse, int | None]:
        """``GET /v0/beads/context``, tolerating a pre-signal server.

        The pinned spec makes ``wire_revision`` and ``min_client_wire_revision`` required, but a
        bd 1.3.x server omits both. Absent members decode as the spec's own zero value (a decoded
        ``0`` can only mean "omitted", since ``0`` and ``1`` are retired as sent values), and the
        second element reports presence: the server's ``wire_revision``, or ``None``.
        """
        assert self._http is not None
        response = self._http.get("/v0/beads/context")
        try:
            payload = response.json()
        except ValueError:
            payload = None
        if response.status_code != 200:
            if isinstance(payload, dict):
                try:
                    problem = Problem.from_dict(payload)
                except (KeyError, TypeError, ValueError):
                    problem = None
                if problem is not None:
                    raise ServiceProblem(problem)
            raise IncompatibleService(f"Beads returned undocumented HTTP {response.status_code}")
        if not isinstance(payload, dict):
            raise IncompatibleService("Beads context response has an unexpected shape")
        present = [name for name in _WIRE_REVISION_MEMBERS if name in payload]
        if len(present) == 1:
            raise IncompatibleService(f"Beads context carries only {present[0]}")
        signal = bool(present)
        if not signal:
            payload = {**payload, **dict.fromkeys(_WIRE_REVISION_MEMBERS, 0)}
        try:
            context = ContextResponse.from_dict(payload)
        except (KeyError, TypeError, ValueError) as exc:
            raise IncompatibleService("Beads context response has an unexpected shape") from exc
        if signal and not (
            type(context.wire_revision) is int and type(context.min_client_wire_revision) is int
        ):
            raise IncompatibleService("Beads context wire revision is not an integer")
        return context, context.wire_revision if signal else None

    def _verify_context(self, context: ContextResponse, server_revision: int | None) -> None:
        if context.api_version != "v0" or not _bd_version_supported(context.bd_version):
            raise IncompatibleService(
                f"Beads API or release version unsupported (need API v0 and bd >=1.3.4,<2; "
                f"got API {context.api_version!r}, bd {context.bd_version!r})"
            )
        if (
            context.project_id != self.expected.project_id
            or context.database != self.expected.database
        ):
            raise IncompatibleService("Beads project or database identity mismatch")
        if self.expected.repo_root is not None and context.repo_root != str(
            self.expected.repo_root
        ):
            raise IncompatibleService("Beads repository identity mismatch")
        if server_revision is not None and context.min_client_wire_revision > CLIENT_WIRE_REVISION:
            raise WireRevisionUnsupported(
                f"Beads no longer answers client wire revision {CLIENT_WIRE_REVISION} "
                f"(server floor {context.min_client_wire_revision}, "
                f"server revision {server_revision})"
            )
        missing = self.expected.required_capabilities.difference(context.capabilities)
        if missing:
            raise CapabilityMissing(f"Beads capability missing: {', '.join(sorted(missing))}")

    def _require(self, capability: str, *, write: bool = False) -> AuthenticatedClient:
        client = self._sdk_write if write else self._sdk
        if self.context is None or client is None:
            raise RuntimeError("Beads session is not open")
        if capability not in self.context.capabilities:
            raise CapabilityMissing(f"Beads capability missing: {capability}")
        return client

    def _require_or_cli(self, capability: str) -> None:
        """Refuse a capability-gated (bd 1.4.0+) operation before any request when the negotiated
        server does not advertise ``capability``: :class:`CliCompatibilityRequired` names the
        matrix rows whose CLI route the caller selects instead (a 1.3.x server), never the
        :class:`CapabilityMissing` that marks the whole session unusable."""
        if self.context is None:
            raise RuntimeError("Beads session is not open")
        if capability in self.context.capabilities:
            return
        rows = capability_gated_operations().get(capability, ())
        raise CliCompatibilityRequired(
            f"{', '.join(rows) or capability}: Beads {self.context.bd_version} does not "
            f"advertise {capability}; select the named CLI compatibility route",
            capability=capability,
        )

    @staticmethod
    def _unwrap(response: Response[T | Problem]) -> T:
        if isinstance(response.parsed, Problem):
            raise ServiceProblem(response.parsed)
        if response.parsed is None or response.status_code >= 400:
            raise IncompatibleService(f"Beads returned undocumented HTTP {response.status_code}")
        return response.parsed

    def _read(self, capability: str, call: object, *args: object, **kwargs: object) -> object:
        client = self._require(capability)
        operation = getattr(call, "__module__", "").rpartition(".")[2]
        for name in _POST_1_3_DEFAULTED_PARAMS.get(operation, frozenset()):
            kwargs.setdefault(name, UNSET)
        try:
            return self._unwrap(call(*args, client=client, **kwargs))  # type: ignore[operator]
        except httpx.TimeoutException as exc:
            raise SessionTimeout(f"Beads read timed out: {capability}") from exc

    def _write(self, capability: str, call: object, *args: object, **kwargs: object) -> object:
        client = self._require(capability, write=True)
        if "body" in kwargs:
            kwargs["body"] = _omit_post_1_3_defaults(kwargs["body"])
        try:
            return self._unwrap(call(*args, client=client, **kwargs))  # type: ignore[operator]
        except (httpx.TimeoutException, httpx.TransportError) as exc:
            raise IndeterminateWrite(f"Beads write outcome unknown: {capability}") from exc

    def get_issue(
        self,
        issue_id: str,
        *,
        include_comments: bool = False,
        include_dependents: bool = False,
    ) -> IssueDetails:
        """``GET /v0/beads/issues/{id}``. ``include_dependents`` (bh-9o12j) fills the row's
        ``dependents`` with the issues that depend on this one, each carrying its edge type — the
        reverse of ``dependencies``, which is always present. Omitted from the request when left
        ``False``, so a caller that does not ask sends exactly what it always did."""
        kwargs: dict[str, object] = {"include_comments": include_comments}
        if include_dependents:
            kwargs["include_dependents"] = True
        return self._read("issues.get", get_issue.sync_detailed, issue_id, **kwargs)  # type: ignore[return-value]

    def list_issues(
        self,
        *,
        limit: int = 100,
        cursor: str | None = None,
        parent: str | None = None,
        sort: str | None = None,
        status: list[str] | None = None,
        all_: bool = False,
        include_infra: bool = False,
        label: list[str] | None = None,
        label_any: list[str] | None = None,
        type_: str | None = None,
        include_gates: bool = False,
        has_metadata_key: str | None = None,
        metadata_field: list[str] | None = None,
        brief: bool = False,
    ) -> IssuesPage:
        """``GET /v0/beads/issues``. ``parent`` restricts to RECURSIVE descendants of the named
        issue (the OpenAPI spec's own wording — not the direct one-level edge ``IssueWithCounts``
        reports on each row); a caller that wants direct children only must narrow the returned
        rows itself (see ``beadhive_core.queue.direct_children``). ``sort`` is the closed
        ``created``/``priority`` vocabulary this operation publishes — absent, it defaults to
        ``created``, NOT ``bd list``'s flagless ``priority`` ordering, so a caller reproducing
        `bd list` output must pass ``sort="priority"`` explicitly.

        ``status`` / ``all_`` / ``include_infra`` (bh-sy36q.5) reproduce ``bd list``'s own
        ``--all`` / ``--include-infra`` override of its default exclusions: with all three left
        at their defaults this operation drops closed/done/frozen-status, template, gate and
        configured-infra rows exactly as `bd list` does unflagged, so a caller that needs a
        molecule's full RESTARTABLE membership — closed children and infra rows (gate/event
        beads) included, the same set ``bd list --parent <epic> --include-infra --all`` returns
        — must ask for them explicitly. ``all_=True`` drops the default status exclusions
        (``bd``'s ``--all``); ``include_infra=True`` admits the configured infrastructure issue
        types (``bd``'s ``--include-infra``); ``status`` is a narrower alternative to ``all_``
        when only specific statuses are wanted, matching this operation's own ``status`` query
        parameter (repeatable, replaces rather than adds to the default exclusions).

        ``label`` (every named label, AND), ``label_any`` (at least one), ``type_``,
        ``include_gates`` (admit gate rows, which the default view drops), ``has_metadata_key``
        (a flat top-level key, its dot part of the name), ``metadata_field`` (``key=value``
        pairs) and ``brief`` (bh-9o12j) pass this operation's own query parameters through
        unchanged; each is omitted from the request when left at its default, so an existing
        caller sends exactly what it always did."""
        kwargs: dict[str, object] = {"limit": limit}
        if cursor is not None:
            kwargs["cursor"] = cursor
        if parent is not None:
            kwargs["parent"] = parent
        if sort is not None:
            kwargs["sort"] = ListIssuesSort(sort)
        if status is not None:
            kwargs["status"] = status
        if all_:
            kwargs["all_"] = True
        if include_infra:
            kwargs["include_infra"] = True
        if label is not None:
            kwargs["label"] = label
        if label_any is not None:
            kwargs["label_any"] = label_any
        if type_ is not None:
            kwargs["type_"] = type_
        if include_gates:
            kwargs["include_gates"] = True
        if has_metadata_key is not None:
            kwargs["has_metadata_key"] = has_metadata_key
        if metadata_field is not None:
            kwargs["metadata_field"] = metadata_field
        if brief:
            kwargs["brief"] = True
        return self._read("issues.list", list_issues.sync_detailed, **kwargs)  # type: ignore[return-value]

    def list_ready(
        self,
        *,
        limit: int = 100,
        assignee: str | None = None,
        unassigned: bool | None = None,
        type_: str | None = None,
        exclude_type: list[str] | None = None,
        label: list[str] | None = None,
        label_any: list[str] | None = None,
        exclude_label: list[str] | None = None,
        priority: int | None = None,
        parent: str | None = None,
        has_metadata_key: str | None = None,
        metadata_field: list[str] | None = None,
    ) -> ReadyPage:
        """``GET /v0/beads/ready``, the same predicate ``bd ready`` and `work.claim-next` share.
        ``parent`` restricts to RECURSIVE descendants of the named issue (the OpenAPI spec's own
        wording), unlike the direct one-level edge ``IssueWithCounts.parent`` reports on each row.
        Every other parameter here is optional and omitted (not sent) when left ``None``, matching
        the generated client's own UNSET-by-default contract."""
        kwargs: dict[str, object] = {"limit": limit}
        if assignee is not None:
            kwargs["assignee"] = assignee
        if unassigned is not None:
            kwargs["unassigned"] = unassigned
        if type_ is not None:
            kwargs["type_"] = type_
        if exclude_type is not None:
            kwargs["exclude_type"] = exclude_type
        if label is not None:
            kwargs["label"] = label
        if label_any is not None:
            kwargs["label_any"] = label_any
        if exclude_label is not None:
            kwargs["exclude_label"] = exclude_label
        if priority is not None:
            kwargs["priority"] = priority
        if parent is not None:
            kwargs["parent"] = parent
        if has_metadata_key is not None:
            kwargs["has_metadata_key"] = has_metadata_key
        if metadata_field is not None:
            kwargs["metadata_field"] = metadata_field
        return self._read("ready.list", list_ready_work.sync_detailed, **kwargs)  # type: ignore[return-value]

    def list_dependencies(self, issue_id: str) -> DependencyEdges:
        return self._read("dependencies.list", list_dependencies.sync_detailed, issue_id=[issue_id])  # type: ignore[return-value]

    def list_settings(self) -> SettingsPage:
        """``GET /v0/beads/config`` (``config.list``): the workspace's STORED settings, the plane
        ``bd config list`` reads, in one page ordered by key. ``kv.`` keys are omitted exactly as
        ``bd config list`` omits them. A key whose NAME marks it as credential-bearing (``token``,
        ``secret``, ``password``, an API-key spelling — measured on 1.3.4: ``bh.probe.key`` too)
        comes back ``redacted`` with no ``value``; a caller that needs ``bd config list``'s
        answer must not read a redacted entry as "unset"."""
        return self._read("config.list", list_settings.sync_detailed)  # type: ignore[return-value]

    def get_setting(self, key: str) -> Setting:
        """``GET /v0/beads/config/{key}`` (``config.get``): one stored setting, key used verbatim.
        There is no 404: an unset key and one stored as ``""`` both answer with ``value`` absent
        (``bd config get`` cannot tell them apart either). Redaction is the same as
        :meth:`list_settings`'."""
        return self._read("config.get", get_setting.sync_detailed, key)  # type: ignore[return-value]

    def create_issue(self, body: CreateIssueRequest) -> Issue:
        return self._write("issues.create", create_issue.sync_detailed, body=body)  # type: ignore[return-value]

    def update_issue(self, issue_id: str, body: UpdateIssueRequest) -> UpdateIssueResponse:
        return self._write("issues.update", update_issue.sync_detailed, issue_id, body=body)  # type: ignore[return-value]

    def claim_issue(self, issue_id: str, body: ClaimRequest) -> ClaimResponse:
        return self._write("issues.claim", claim_issue.sync_detailed, issue_id, body=body)  # type: ignore[return-value]

    def claim_next(self, body: ClaimNextRequest) -> ClaimNextResponse:
        return self._write("issues.claimNext", claim_next_issue.sync_detailed, body=body)  # type: ignore[return-value]

    def release_issue(self, issue_id: str, body: ReleaseIssueRequest) -> ReleaseIssueResponse:
        return self._write("issues.release", release_issue.sync_detailed, issue_id, body=body)  # type: ignore[return-value]

    def close_issue(self, issue_id: str, body: CloseIssueRequest) -> CloseIssueResponse:
        return self._write("issues.close", close_issue.sync_detailed, issue_id, body=body)  # type: ignore[return-value]

    def reopen_issue(self, issue_id: str, body: ReopenIssueRequest) -> ReopenIssueResponse:
        return self._write("issues.reopen", reopen_issue.sync_detailed, issue_id, body=body)  # type: ignore[return-value]

    def add_dependencies(self, body: AddDependenciesRequest) -> AddDependenciesResponse:
        return self._write("dependencies.add", add_dependencies.sync_detailed, body=body)  # type: ignore[return-value]

    def batch_apply(self, body: ApplyBatchRequest) -> ApplyBatchResponse:
        """``POST /v0/beads/issues:batchApply`` — an ordered, all-or-nothing plan of creates and
        dependency edges. See :mod:`beadhive_core.planning` for the pure compiler that builds
        ``body`` from a validated Beadhive molecule spec."""
        return self._write("issues.batchApply", apply_batch.sync_detailed, body=body)  # type: ignore[return-value]

    def remove_dependency(self, body: RemoveDependencyRequest) -> RemoveDependencyResponse:
        return self._write("dependencies.remove", remove_dependency.sync_detailed, body=body)  # type: ignore[return-value]

    def add_comment(self, issue_id: str, body: AddCommentRequest) -> Comment:
        return self._write("issues.addComment", add_comment.sync_detailed, issue_id, body=body)  # type: ignore[return-value]

    def compare_and_set_metadata(
        self, issue_id: str, body: CompareAndSetMetadataRequest
    ) -> CompareAndSetMetadataResponse:
        return self._write(
            "issues.casMetadata", compare_and_set_metadata.sync_detailed, issue_id, body=body
        )  # type: ignore[return-value]

    # ---- capability-gated operations (bd 1.4.0, ``api_ready_when`` matrix rows) ---------------
    # Each checks its capability FIRST and raises ``CliCompatibilityRequired`` without sending
    # anything when the server lacks it; with it, the call behaves like every other session
    # method (``ServiceProblem``, ``SessionTimeout`` for a read, ``IndeterminateWrite`` for a
    # write — never replayed through ``bd``).

    def list_blocked(
        self,
        *,
        parent: str | None = None,
        label: list[str] | None = None,
        label_any: list[str] | None = None,
        exclude_label: list[str] | None = None,
    ) -> BlockedPage:
        """``GET /v0/beads/blocked`` (``blocked.list``): ``bd blocked --json``'s listing, each
        item carrying ``blocked_by``. One response, no limit and no cursor: a page claiming
        ``has_more`` is refused (:class:`IncompatibleService`), as the spec requires, rather than
        read as the whole listing. ``parent`` narrows to direct children (and dotted ids under
        it), like ``bd blocked --parent`` — not ``list_issues``' recursive ``parent``. Filters
        left ``None`` are not sent."""
        self._require_or_cli("blocked.list")
        kwargs: dict[str, object] = {}
        if parent is not None:
            kwargs["parent"] = parent
        if label is not None:
            kwargs["label"] = label
        if label_any is not None:
            kwargs["label_any"] = label_any
        if exclude_label is not None:
            kwargs["exclude_label"] = exclude_label
        page: BlockedPage = self._read(  # type: ignore[assignment]
            "blocked.list", list_blocked_issues.sync_detailed, **kwargs
        )
        if page.has_more:
            raise IncompatibleService(
                "Beads blocked listing is truncated (has_more) with no cursor"
            )
        return page

    def batch_get_issues(self, ids: list[str]) -> BatchGetIssuesResult:
        """``POST /v0/beads/issues:batchGet`` (``issues.batchGet``): many issues in ONE snapshot.
        A read despite the POST (a timeout is :class:`SessionTimeout`). ``issues`` keeps the
        request's first-mention order and each entry carries its ``revision``; an id naming no
        row is listed in ``missing``, never a ``404``. Hydration is labels only (no dependencies,
        dependents or comments — ``get_issue`` has those). At most :data:`BATCH_GET_MAX_IDS` ids
        per call (``ValueError`` before sending); an empty list is legal."""
        self._require_or_cli("issues.batchGet")
        if len(ids) > BATCH_GET_MAX_IDS:
            raise ValueError(f"batch get names {len(ids)} ids; the cap is {BATCH_GET_MAX_IDS}")
        return self._read(  # type: ignore[return-value]
            "issues.batchGet",
            batch_get_issues.sync_detailed,
            body=BatchGetIssuesRequest(ids=list(ids)),
        )

    def heartbeat_issue(self, issue_id: str, body: HeartbeatIssueRequest) -> HeartbeatIssueResponse:
        """``POST /v0/beads/issues/{id}:heartbeat`` (``issues.heartbeat``): ``bd heartbeat``.
        Fenced on the holder (``body.actor``) and the live claim; a refresh writes only the lease
        (``revision`` unchanged), while ``rearmed: true`` reminted ``revision`` — re-read before a
        guarded write. Safe to repeat."""
        self._require_or_cli("issues.heartbeat")
        return self._write(  # type: ignore[return-value]
            "issues.heartbeat", heartbeat_issue.sync_detailed, issue_id, body=body
        )

    def reclaim_issues(self, body: ReclaimIssuesRequest) -> ReclaimIssuesResult:
        """``POST /v0/beads/issues:reclaim`` (``issues.reclaim``): ``bd reclaim``. Reverts every
        stale lease in scope to ``open`` in one transaction; scope members narrow and AND-combine,
        ``any_replica`` widens. An id that is not a stale lease is simply absent from
        ``reclaimed``; each reclaimed entry carries the row's fresh ``revision``."""
        self._require_or_cli("issues.reclaim")
        return self._write("issues.reclaim", reclaim_issues.sync_detailed, body=body)  # type: ignore[return-value]

    def advance_molecule(
        self, issue_id: str, body: AdvanceMoleculeRequest
    ) -> AdvanceMoleculeResponse:
        """``POST /v0/beads/issues/{id}:advanceMolecule`` (``issues.advanceMolecule``): the
        operation behind ``bd close --continue``, for an already-closed step ``issue_id``. Names
        the molecule's next ready step; with ``body.auto_claim`` it also claims it for
        ``body.actor`` (a write, hence :class:`IndeterminateWrite` on a lost response). A step in
        no molecule answers with ``molecule_id`` unset."""
        self._require_or_cli("issues.advanceMolecule")
        return self._write(  # type: ignore[return-value]
            "issues.advanceMolecule", advance_molecule.sync_detailed, issue_id, body=body
        )

    @staticmethod
    def require_cli(operation: str) -> None:
        """Name an unsupported or administrative operation at its call site."""
        row = next(
            (
                candidate
                for candidate in load_operation_matrix()["operations"]
                if candidate["name"] == operation
            ),
            None,
        )
        if row is None or row["classification"] not in {"cli-compatibility", "administrative"}:
            raise ValueError(f"operation has no approved CLI compatibility path: {operation}")
        raise CliCompatibilityRequired(f"{operation}: {row['reason']}")

    def close(self) -> None:
        self.context = None
        self.server_wire_revision = None
        if self._http is not None:
            self._http.close()
            self._http = None
        if self._http_write is not None:
            self._http_write.close()
            self._http_write = None
        self._sdk = None
        self._sdk_write = None
        if self._process is not None:
            process = self._process
            self._process = None
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=22)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=2)


def _check_remote_url(url: str) -> bool:
    """Validate a remote endpoint URL; return True when it is explicit http loopback.

    The URL is parsed (never prefix-matched). Userinfo, whitespace, control
    characters, backslashes and percent-escapes are refused outright, so the
    host that is checked is the host that is dialled.
    """
    msg = "remote Beads endpoint requires HTTPS or explicit loopback"
    if any(c.isspace() or ord(c) < 0x20 or ord(c) == 0x7F or c == "\\" for c in url):
        raise ValueError(msg)
    try:
        parts = urlsplit(url)
        port = parts.port
        host = parts.hostname
    except ValueError:
        # ``from None``: the chained parse error can echo the URL, userinfo included.
        raise ValueError(msg) from None
    if parts.query or parts.fragment or "?" in url or "#" in url:
        raise ValueError("remote Beads endpoint must not carry a query or a fragment")
    if "@" in parts.netloc:
        raise ValueError("remote Beads endpoint must not contain userinfo")
    if not host or "%" in parts.netloc:
        raise ValueError(msg)
    if parts.scheme == "https":
        return False
    # Port 80 is the scheme default, never an explicit port (the Rust parser drops it).
    if parts.scheme == "http" and host == "127.0.0.1" and port is not None and port != 80:
        return True
    raise ValueError(msg)
