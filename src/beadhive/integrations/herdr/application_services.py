# ruff: noqa: E501
"""Named Herdr application services retained behind the typed CLI boundary.

New provider effects live behind ``beadhive.integrations.herdr.HerdrAgentSessionPort`` and
transport/topology modules. This module retains the historical use-case implementation and
monkeypatch points while callers migrate. ``bh`` remains the authority for managed worktrees and
branches, and Herdr is only an interactive execution surface.

Removal ledger: ``herdr_views`` may use only the named public presentation hooks below. The
remaining private test seams are frozen in
``docs/design/agent-launch-boundary-characterization.md``. Remove this facade after launch,
roster, lifecycle, and CLI snapshot consumers use the integration/application boundary for one
full compatibility release.
"""

from __future__ import annotations

import hashlib
import inspect
import json
import os
import platform
import re
import shlex
import shutil
import socket
import subprocess
import sys
import threading
import tomllib
import uuid
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import UTC, datetime
from functools import wraps
from pathlib import Path
from typing import Any

from beadhive.modules.agents.application import (
    AbortLaunchService,
    CommitLaunchService,
    ObserveLaunchService,
    PrepareLaunchService,
    RecoverLaunchService,
    TeardownLaunchService,
)
from beadhive.modules.agents.contracts import OperationKey, StoredOperation
from beadhive.modules.agents.domain import (
    AbortLaunchRequest,
    AgentLaunchProfile,
    AgentObservationV1,
    CommitLaunchRequest,
    LaunchReceiptV1,
    PrepareLaunchRequest,
    RecoverLaunchRequest,
    TeardownLaunchRequest,
    WorkspaceBindingV1,
    WorkspaceTargetV1,
    resolve_agent_launch_profile,
)
from beadhive.modules.agents.domain import (
    AgentLaunchReceipt as CoreAgentLaunchReceipt,
)
from beadhive.modules.agents.domain.transaction import ObserveLaunchRequest
from beadhive_worktrees import WorktreeHandle, WorktreeLifecycleService

from . import application_runtime as runtime
from .agent_adapter import (
    HerdrAgentSessionPort,
    HerdrCommitCommand,
    HerdrCommitEvidence,
    HerdrObservationEvidence,
    HerdrRecoveryEvidence,
    HerdrTeardownEvidence,
    herdr_bound_workspace,
)
from .application_contracts import (
    AddRequest,
    AddResult,
    ApplicationError,
    AttachRequest,
    AttachResult,
    DispatchRequest,
    DispatchResult,
    IntegrateRequest,
    IntegrateResult,
    LaunchRequest,
    LaunchResult,
    PsRequest,
    PsResult,
    ReapRequest,
    ReapResult,
    SpawnRequest,
    SpawnResult,
    StatusRequest,
    StatusResult,
    WatchRequest,
    WatchResult,
)
from .identity import (
    collect_tokens,
    validate_generation,
    validate_live_identity,
)
from .identity import (
    resolve_session as resolve_herdr_session,
)
from .production_runtime import HerdrProductionRuntime
from .topology import agent_records, join_snapshot_records, parse_snapshot
from .transport import (
    FailureCode,
    HerdrClient,
    decode_legacy,
    decode_protocol,
    invoke_command,
)
from .transport_types import HerdrResult
from .workspace_binding import DELETED_SUFFIX, PRESENTER, HerdrWorkspaceBinding

_LEGACY_DEPENDENCY_NAMES = frozenset(
    {
        "AgentLaunchReceipt",
        "HerdrAgentLaunchProfile",
        "HerdrPaneCreateTarget",
        "bd",
        "build_herdr_launch_receipt",
        "config",
        "guard",
        "host",
        "host_adopt",
        "host_lease",
        "hq_control_plane",
        "hosts",
        "identity",
        "jsonout",
        "launch_spec_digest",
        "operator_actions",
        "operator_agents",
        "registry",
        "resolve_herdr_launch_profile",
        "run",
        "store_locator",
        "validate_herdr_observation",
        "work",
        "work_group",
        "worktree",
    }
)
_legacy_dependencies: dict[str, object] | None = globals().get("_legacy_dependencies")

# These names are composition ports, not imports. The compatibility facade installs all of them
# atomically before the CLI adapter projects any command.
if _legacy_dependencies is None:
    AgentLaunchReceipt: Any = None
    HerdrAgentLaunchProfile: Any = None
    HerdrPaneCreateTarget: Any = None
    bd: Any = None
    build_herdr_launch_receipt: Any = None
    config: Any = None
    guard: Any = None
    host: Any = None
    host_adopt: Any = None
    host_lease: Any = None
    hq_control_plane: Any = None
    hosts: Any = None
    identity: Any = None
    jsonout: Any = None
    launch_spec_digest: Any = None
    operator_actions: Any = None
    operator_agents: Any = None
    registry: Any = None
    resolve_herdr_launch_profile: Any = None
    run: Any = None
    store_locator: Any = None
    validate_herdr_observation: Any = None
    work: Any = None
    work_group: Any = None
    worktree: Any = None
else:  # importlib.reload(beadhive.herdr_plugin) keeps the immutable composition snapshot
    globals().update(_legacy_dependencies)


def configure_legacy_dependencies(**dependencies: object) -> None:
    """Install the exact compatibility ports supplied by the top-level composition facade."""

    global _legacy_dependencies
    if set(dependencies) != _LEGACY_DEPENDENCY_NAMES:
        missing = sorted(_LEGACY_DEPENDENCY_NAMES - set(dependencies))
        extra = sorted(set(dependencies) - _LEGACY_DEPENDENCY_NAMES)
        raise RuntimeError(
            f"invalid Herdr compatibility composition: missing={missing} extra={extra}"
        )
    if _legacy_dependencies is not None:
        if all(_legacy_dependencies[name] is dependencies[name] for name in dependencies):
            return
        raise RuntimeError("Herdr compatibility dependencies are already configured differently")
    globals().update(dependencies)
    _legacy_dependencies = dict(dependencies)


_DEFAULT_SESSION = "default"
_RESERVED_RECOVERY_SESSION = "bh-supervisor"
# Kept as the module's canonical default spelling for callers/tests that import the private
# constant.  Recovery policy must use _RESERVED_RECOVERY_SESSION explicitly.
_SESSION = _DEFAULT_SESSION
_CURRENT_SESSION_SENTINELS = frozenset({"current", "active"})
_SESSION_NAME_RE = re.compile(r"^[A-Za-z0-9._-]+$")
_MAX_SESSION_NAME_BYTES = 128
_SESSION_OPTION_HELP = (
    "exact Herdr session, or current/active inside Herdr; flag > BH_HERDR_SESSION > default"
)
_SESSION_CONTEXT: ContextVar[_SessionSelection] = ContextVar("herdr_session_selection")
_AGENT_SESSION_CONTEXT: ContextVar[HerdrAgentSessionPort] = ContextVar("herdr_agent_session")
_WARMUP_TOKEN = "BH_HERDR_WARMUP_OK"
_LAUNCH_SCHEMA = 1
_LIFECYCLE_SCHEMA = 1
_MAX_PROMPT_BYTES = 1024 * 1024
_ROSTER_SCHEMA = 1
_OWNERSHIP_MARKER = "bh.plugin.herdr/v1"
_METADATA_SOURCE = "beadhive"
_TOKEN_OWNER = "bh_owner"
_TOKEN_HIVE = "bh_hive_id"
_TOKEN_BEAD = "bh_bead_id"
_TOKEN_SESSION_CHECKOUT = "bh_session_checkout_id"
_TOKEN_TARGET = "bh_target"
_TOKEN_SCHEMA = "bh_schema"
_HERDR_NAME_RE = re.compile(r"^[a-z][a-z0-9_-]{0,31}$")
_OPERATION_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")
_PACKAGE_ID = "beadhive.herdr"
_PACKAGE_REPOSITORY = "beadhive/herdr-plugin"
_PACKAGE_MANIFEST = "herdr-plugin.toml"
_MANAGED_REF_RE = re.compile(r"^[^\s\x00-\x1f\x7f]{1,255}$")


class _RegistrationError(RuntimeError):
    """One actionable refusal at the Herdr package-registry boundary."""

    def __init__(self, code: str, message: str, *, exit_code: int = 1):
        super().__init__(message)
        self.code = code
        self.exit_code = exit_code


class _SpawnReadinessError(RuntimeError):
    """A created/reused target exists but cannot accept the caller's first dispatch."""

    def __init__(self, message: str, *, lifecycle_state: str = "unknown"):
        super().__init__(message)
        self.lifecycle_state = lifecycle_state


@dataclass(frozen=True)
class _SessionSelection:
    """One exact Herdr session chosen at the CLI boundary."""

    name: str
    requested: str
    current: bool = False


@dataclass(frozen=True)
class _SessionState:
    name: str
    running: bool


@contextmanager
def agent_session_scope(port: HerdrAgentSessionPort):
    """Bind the production typed capability for exactly one projected CLI action."""

    token = _AGENT_SESSION_CONTEXT.set(port)
    try:
        yield
    finally:
        _AGENT_SESSION_CONTEXT.reset(token)


def _agent_session() -> HerdrAgentSessionPort:
    try:
        return _AGENT_SESSION_CONTEXT.get()
    except LookupError as exc:  # pragma: no cover - every production Typer path binds it
        raise RuntimeError("Herdr agent.session@1 capability is not bound") from exc


class _ActionLedger:
    """One command-scoped replay ledger; portable terminal evidence remains the durable boundary."""

    def __init__(self) -> None:
        self._mutex = threading.RLock()
        self._operations: dict[OperationKey, StoredOperation] = {}
        self._terminals: dict[str, object] = {}

    @contextmanager
    def lock(self, _launch_id: str):
        with self._mutex:
            yield

    def get_operation(self, key: OperationKey):
        return self._operations.get(key)

    def record_operation(self, operation: StoredOperation):
        return self._operations.setdefault(operation.key, operation)

    def get_terminal(self, launch_id: str):
        return self._terminals.get(launch_id)

    def record_terminal(self, receipt):
        return self._terminals.setdefault(receipt.launch_id, receipt)


class _ActionWorkspaceBinder:
    def __init__(
        self,
        binding: WorkspaceBindingV1,
        runtime,
        *,
        target: str,
        generation: int,
        action: str,
    ) -> None:
        self._binding = binding
        self._runtime = runtime
        self._target = target
        self._generation = generation
        self._action = action

    def bind(self, target, _profile, *, launch_id):
        del target, launch_id
        return herdr_bound_workspace(
            self._binding,
            self._runtime,
            target=self._target,
            generation=self._generation,
            action=self._action,
        )


def _commit_provider_action(
    *,
    profile: AgentLaunchProfile,
    target: WorkspaceTargetV1,
    binding: WorkspaceBindingV1,
    runtime,
    provider_target: str,
    generation: int,
    action: str,
    launch_id: str,
    operation_id: str,
):
    """Run provider allocation through prepare→typed adapter commit→core commit/abort."""

    ledger = _ActionLedger()
    prepared = PrepareLaunchService(
        _ActionWorkspaceBinder(
            binding,
            runtime,
            target=provider_target,
            generation=generation,
            action=action,
        ),
        ledger,
    ).execute(
        PrepareLaunchRequest(
            profile=profile,
            target=target,
            launch_id=launch_id,
            operation_id=f"{operation_id}:prepare",
            adapter_kind="herdr",
        )
    )
    committed = CommitLaunchService(_agent_session(), ledger).execute(
        CommitLaunchRequest(prepared=prepared, operation_id=operation_id)
    )
    if committed.receipt is None:
        AbortLaunchService(_agent_session(), ledger).execute(
            AbortLaunchRequest(
                prepared=prepared,
                operation_id=f"{operation_id}:abort",
                reason_code=committed.adapter_result.error_code or "herdr_commit_failed",
                failed_result=committed.adapter_result,
                failed_operation_id=operation_id,
            )
        )
    return committed


def _runtime_observe(receipt: LaunchReceiptV1) -> HerdrResult[HerdrObservationEvidence]:
    """Observe one durable allocation without consulting work authority."""

    allocation = receipt.allocation_id
    snapshot = _session_snapshot()
    if snapshot is None:
        return HerdrResult.fail(FailureCode.UNAVAILABLE, "Herdr session is unavailable")
    live = any(
        _record_pane_id(record) == allocation and _agent_identity(record)[3] in _LIVE_AGENT_STATES
        for record in _snapshot_agent_records(snapshot)
    )
    return HerdrResult.ok(
        HerdrObservationEvidence(
            receipt.launch_id,
            allocation,
            receipt.generation,
            "live" if live else "missing",
        )
    )


def _runtime_recover(request) -> HerdrResult[HerdrRecoveryEvidence]:
    """Adopt a still-live durable allocation; missing allocations fail before effects."""

    receipt = request.receipt
    observed = _runtime_observe(receipt)
    if observed.failure is not None:
        return HerdrResult(failure=observed.failure)
    if observed.unwrap().status != "live":
        return HerdrResult.fail(
            FailureCode.REFUSED,
            "durable Herdr allocation is absent; explicit launch recovery is required",
        )
    return HerdrResult.ok(
        HerdrRecoveryEvidence(
            receipt.launch_id,
            request.operation_id,
            receipt.allocation_id,
            receipt.generation,
            receipt.generation,
            "adopted",
        )
    )


def _runtime_teardown(request) -> HerdrResult[HerdrTeardownEvidence]:
    """Close only the exact portable allocation named by the typed receipt."""

    receipt = request.receipt
    if receipt.allocation_id is None:
        return HerdrResult.ok(
            HerdrTeardownEvidence(
                receipt.launch_id,
                request.operation_id,
                None,
                receipt.generation,
                "already_absent",
            )
        )
    snapshot = _session_snapshot()
    if snapshot is None:
        return HerdrResult.fail(FailureCode.UNAVAILABLE, "Herdr session is unavailable")
    allocation_present = any(
        _record_pane_id(record) == receipt.allocation_id
        for record in _snapshot_agent_records(snapshot)
    )
    if not allocation_present:
        return HerdrResult.ok(
            HerdrTeardownEvidence(
                receipt.launch_id,
                request.operation_id,
                receipt.allocation_id,
                receipt.generation,
                "already_absent",
            )
        )
    closed = _command("pane", "close", receipt.allocation_id)
    if closed is None or closed.returncode != 0:
        return HerdrResult.fail(
            FailureCode.RETRYABLE,
            _output(closed) or "Herdr did not close the proven pane",
        )
    return HerdrResult.ok(
        HerdrTeardownEvidence(
            receipt.launch_id,
            request.operation_id,
            receipt.allocation_id,
            receipt.generation,
            "torn_down",
        )
    )


def production_runtime(
    *, commit=None, observe=None, recover=None, teardown=None
) -> HerdrProductionRuntime:
    """Compose provider effects for one command without any work-authority mutation."""

    def commit_unavailable(_command):
        return HerdrResult.fail(
            FailureCode.REFUSED,
            "this reconstructed runtime cannot allocate without an explicit launch action",
        )

    return HerdrProductionRuntime(
        commit=commit or commit_unavailable,
        observe=observe or _runtime_observe,
        recover=recover or _runtime_recover,
        teardown=teardown or _runtime_teardown,
    )


def production_runtime_for_receipt(_receipt: LaunchReceiptV1) -> HerdrProductionRuntime:
    """Rehydrate only the exact session/topology/generation named by portable evidence."""

    provider = _receipt_provider_identity(_receipt)

    def exact_record(receipt: LaunchReceiptV1):
        snapshot = _session_snapshot_for(provider["session"])
        if snapshot is None:
            return None, "session_unavailable"
        records = [
            record
            for record in _snapshot_agent_records(snapshot)
            if _record_pane_id(record) == receipt.allocation_id
        ]
        if not records:
            return None, "missing"
        matches = [
            record
            for record in records
            if _agent_identity(record)[0] == provider["target"]
            and (
                provider["workspace_id"] == "legacy"
                or _snapshot_value(record, "workspace_id") == provider["workspace_id"]
            )
            and (
                not provider["generation_fenced"]
                or _metadata_tokens(record).get(_TOKEN_GENERATION) == str(receipt.generation)
            )
        ]
        if len(matches) != 1:
            return None, "identity_conflict"
        return matches[0], "live"

    def observe(receipt: LaunchReceiptV1):
        _validate_receipt_provider_correlation(receipt, provider)
        _record, status = exact_record(receipt)
        if status == "session_unavailable":
            return HerdrResult.fail(FailureCode.UNAVAILABLE, "receipt session is unavailable")
        return HerdrResult.ok(
            HerdrObservationEvidence(
                receipt.launch_id,
                receipt.allocation_id,
                receipt.generation,
                "live" if status == "live" else "missing" if status == "missing" else "stale",
            )
        )

    def recover(request):
        observed = observe(request.receipt)
        if observed.failure is not None:
            return HerdrResult(failure=observed.failure)
        status = observed.unwrap().status
        if status == "stale":
            return HerdrResult.fail(
                FailureCode.STALE,
                "receipt topology or generation no longer identifies one live agent",
            )
        if status == "missing":
            return HerdrResult.ok(
                HerdrRecoveryEvidence(
                    request.receipt.launch_id,
                    request.operation_id,
                    None,
                    request.receipt.generation,
                    (request.receipt.generation or 0) + 1,
                    "relaunched",
                )
            )
        return HerdrResult.ok(
            HerdrRecoveryEvidence(
                request.receipt.launch_id,
                request.operation_id,
                request.receipt.allocation_id,
                request.receipt.generation,
                request.receipt.generation,
                "adopted",
            )
        )

    def teardown(request):
        receipt = request.receipt
        _validate_receipt_provider_correlation(receipt, provider)
        _record, status = exact_record(receipt)
        if status == "missing":
            return HerdrResult.ok(
                HerdrTeardownEvidence(
                    receipt.launch_id,
                    request.operation_id,
                    receipt.allocation_id,
                    receipt.generation,
                    "already_absent",
                )
            )
        if status != "live":
            return HerdrResult.fail(
                FailureCode.STALE,
                "receipt topology or generation does not own the requested pane",
            )
        closed = (
            _command("pane", "close", receipt.allocation_id)
            if receipt.adapter_receipt is not None
            and receipt.adapter_receipt.get("compatibility_action") is True
            and provider["session"] == _active_session().name
            else _invoke(
                [
                    "herdr",
                    "--session",
                    provider["session"],
                    "pane",
                    "close",
                    receipt.allocation_id,
                ]
            )
        )
        if closed is None or closed.returncode != 0:
            return HerdrResult.fail(
                FailureCode.RETRYABLE,
                _output(closed) or "Herdr did not close the receipt-owned pane",
            )
        return HerdrResult.ok(
            HerdrTeardownEvidence(
                receipt.launch_id,
                request.operation_id,
                receipt.allocation_id,
                receipt.generation,
                "torn_down",
            )
        )

    return production_runtime(observe=observe, recover=recover, teardown=teardown)


def _receipt_provider_identity(receipt: LaunchReceiptV1) -> dict[str, str | int]:
    provider = receipt.adapter_receipt
    required = {
        "type": "beadhive.herdr-adapter",
        "version": "1",
        "session": str,
        "target": str,
        "workspace_id": str,
        "source_revision": str,
        "generation": int,
        "generation_fenced": bool,
    }
    if not isinstance(provider, dict):
        raise ValueError("Herdr receipt lacks portable provider identity")
    for name, expected in required.items():
        value = provider.get(name, False if name == "generation_fenced" else None)
        if isinstance(expected, str):
            if value != expected:
                raise ValueError(f"Herdr receipt has invalid {name}")
        elif not isinstance(value, expected) or (expected is int and isinstance(value, bool)):
            raise ValueError(f"Herdr receipt has invalid {name}")
        elif expected is str and not value.strip():
            raise ValueError(f"Herdr receipt has invalid {name}")
    identity = {
        name: provider.get(name, False if name == "generation_fenced" else None)
        for name in required
    }
    _validate_receipt_provider_correlation(receipt, identity)
    return identity


def _validate_receipt_provider_correlation(
    receipt: LaunchReceiptV1,
    provider: dict[str, str | int],
) -> None:
    if receipt.adapter_kind != "herdr":
        raise ValueError("portable provider receipt is not Herdr")
    if provider["generation"] != receipt.generation:
        raise ValueError("Herdr receipt generation conflicts with provider identity")
    if receipt.allocation_id is None:
        raise ValueError("Herdr receipt lacks an exact allocation")


def _portable_provider_receipt(
    *,
    launch_id: str,
    operation_id: str,
    allocation_id: str,
    generation: int,
    target: str,
    source_revision: str,
) -> LaunchReceiptV1:
    """Build minimal portable evidence for an already-owned legacy provider allocation."""

    profile = AgentLaunchProfile(
        managed_bead=False,
        initial_seat="planner",
        harness="codex",
    )
    resolved = resolve_agent_launch_profile(profile)
    binding = WorkspaceBindingV1(
        hive_id="herdr",
        binding_kind="shared_checkout",
        branch=f"herdr/{launch_id}",
        worktree_id=f"sha256:{hashlib.sha256(launch_id.encode()).hexdigest()}",
    )
    snapshot = _session_snapshot()
    matching = [
        record
        for record in _snapshot_agent_records(snapshot or {})
        if _record_pane_id(record) == allocation_id and _agent_identity(record)[0] == target
    ]
    workspace_id = (
        _snapshot_value(matching[0], "workspace_id") if len(matching) == 1 else None
    ) or "legacy"
    return LaunchReceiptV1(
        launch_id=launch_id,
        prepare_operation_id=f"{operation_id}:prepare",
        commit_operation_id=f"{operation_id}:commit",
        profile_receipt=CoreAgentLaunchReceipt.from_resolved(resolved),
        workspace_binding=binding,
        adapter_kind="herdr",
        adapter_receipt={
            "type": "beadhive.herdr-adapter",
            "version": "1",
            "disposition": "reused",
            "session": _active_session().name,
            "target": target,
            "workspace_id": workspace_id,
            "source_revision": source_revision,
            "generation": generation,
            "generation_fenced": False,
            "compatibility_action": True,
        },
        allocation_id=allocation_id,
        generation=generation,
    )


def _active_session() -> _SessionSelection:
    """Return the command-scoped selection, or the normal Herdr default."""
    try:
        return _SESSION_CONTEXT.get()
    except LookupError:
        return _SessionSelection(_SESSION, _SESSION)


def _current_session_name() -> str:
    """Resolve Herdr's injected caller session without consulting focused UI state."""
    try:
        return resolve_herdr_session("current", environment=os.environ).name
    except ValueError as exc:
        raise ValueError(
            "--session current requires a Herdr-managed pane (HERDR_ENV=1 and "
            "HERDR_PANE_ID); pass an exact session name outside Herdr"
        ) from exc


def _session_selection(value: str, *, source: str = "--session") -> _SessionSelection:
    """Compatibility projection of the provider-neutral session selection."""
    try:
        selected = resolve_herdr_session(value, environment=os.environ)
    except ValueError as exc:
        message = str(exc)
        if "session must not be empty" in message:
            raise ValueError(f"{source} must not be empty") from exc
        if "current Herdr session" in message:
            raise ValueError(
                f"{source} current requires a Herdr-managed pane (HERDR_ENV=1 and HERDR_PANE_ID)"
            ) from exc
        raise ValueError(
            f"{source} must be a Herdr session name (ASCII letters, digits, dot, underscore, "
            "or dash; at most 128 bytes), or `current`/`active`"
        ) from exc
    return _SessionSelection(selected.name, selected.requested, current=selected.current)


def _resolve_session(explicit: str | None) -> _SessionSelection:
    """Resolve flag > Beadhive environment override > normal default."""
    if explicit is not None:
        return _session_selection(explicit, source="--session")
    return _session_selection(
        os.environ.get("BH_HERDR_SESSION", _DEFAULT_SESSION),
        source="BH_HERDR_SESSION" if "BH_HERDR_SESSION" in os.environ else "default session",
    )


def _session_scoped(fn):
    """Resolve/reset the per-command session while retaining Typer's original signature."""
    signature = inspect.signature(fn)

    @wraps(fn)
    def wrapped(*args, **kwargs):
        bound = signature.bind_partial(*args, **kwargs)
        explicit = bound.arguments.get("session")
        try:
            selection = _resolve_session(None if explicit is None else str(explicit))
        except ValueError as exc:
            source = "--session" if explicit is not None else "BH_HERDR_SESSION"
            raise runtime.InvalidInput(str(exc), param_hint=source) from exc
        token = _SESSION_CONTEXT.set(selection)
        try:
            return fn(*args, **kwargs)
        finally:
            _SESSION_CONTEXT.reset(token)

    return wrapped


def active_session_name() -> str:
    """Return the command-scoped Herdr session for presentation adapters."""

    return _active_session().name


def session_scoped(fn):
    """Public compatibility decorator for Herdr presentation commands."""

    return _session_scoped(fn)


def _operation_id(value: str) -> str:
    """Validate a caller correlation ID or mint one without consulting durable state."""
    if not value:
        return f"op-{uuid.uuid4().hex}"
    if _OPERATION_ID_RE.fullmatch(value) is None:
        raise ValueError(
            "--operation-id must be 1-128 ASCII letters, digits, dot, underscore, colon, or dash"
        )
    return value


def _observed_at() -> str:
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


def _semantic_envelope(command: str, schema_version: int, payload: dict) -> dict:
    """Return structured command data without serializing or writing it."""

    return {"schema_version": schema_version, "command": command, **payload}


def _lifecycle_payload(
    operation: str,
    disposition: str,
    *,
    operation_id: str,
    outcome: str = "succeeded",
    hive: str | None = None,
    bead: str | None = None,
    target: str | None = None,
    workspace: str | None = None,
    pane: str | None = None,
    worktree_path: str | None = None,
    capabilities: list[str] | None = None,
    warnings: list[str] | None = None,
    retained_resources: list[dict] | None = None,
    error: dict | None = None,
    **result,
) -> dict:
    """Build the shared additive v1 lifecycle receipt.

    Prompt and transcript content are intentionally not accepted by this builder.  Keeping the
    receipt vocabulary explicit makes it difficult for a future caller to accidentally serialize
    either one into stdout or an activity log.
    """
    payload = {
        "operation_id": operation_id,
        "operation": operation,
        "outcome": outcome,
        "disposition": disposition,
        "observed_at": _observed_at(),
        "hive": hive,
        "bead": bead,
        "target": target,
        "session": _active_session().name,
        "workspace": workspace,
        "pane": pane,
        "worktree": worktree_path,
        "capabilities": capabilities or [],
        "warnings": warnings or [],
        "retained_resources": retained_resources or [],
        **result,
    }
    if error is not None:
        payload["error"] = error
    command = "add" if operation == "register" else operation
    return _semantic_envelope(f"plugin herdr {command}", _LIFECYCLE_SCHEMA, payload)


def _emit_lifecycle(operation: str, disposition: str, *, operation_id: str, **fields) -> None:
    runtime.emit_payload(
        _lifecycle_payload(operation, disposition, operation_id=operation_id, **fields)
    )


def _lifecycle_failure(
    operation: str,
    *,
    operation_id: str,
    code: str,
    message: str,
    subsystem: str = "herdr",
    retryable: bool = False,
    disposition: str = "failed",
    exit_code: int = 1,
    **fields,
) -> None:
    """Emit one stable machine failure and preserve the caller-visible exit category."""
    _emit_lifecycle(
        operation,
        disposition,
        operation_id=operation_id,
        outcome="refused" if disposition == "refused" else "failed",
        error={
            "code": code,
            "message": message,
            "subsystem": subsystem,
            "retryable": retryable,
            "details": {},
        },
        **fields,
    )
    raise runtime.Stop(exit_code)


def _has_cli() -> bool:
    """Whether the herdr executable is available without raising."""
    try:
        return shutil.which("herdr") is not None
    except Exception:  # noqa: BLE001 - optional integration availability probe
        return False


def cli_available() -> bool:
    """Return whether the optional provider executable is available."""

    return _has_cli()


def _invoke(argv: list[str], *, timeout: float | None = None):
    """Run a read-only herdr probe, returning ``None`` for every failure."""
    return invoke_command(argv, runner=run.run, timeout=timeout)


def server_up() -> bool:
    """True exactly when ``herdr status`` can reach a running server.

    The status command is herdr's authority for server health.  Its output is
    intentionally not reimplemented or parsed here, keeping this wrapper stable
    across herdr versions.
    """
    if not _has_cli():
        return False
    selection = _active_session()
    result = (
        _invoke(["herdr", "status"])
        if selection.name == _DEFAULT_SESSION and selection.requested == _DEFAULT_SESSION
        else _command("status")
    )
    return result is not None and result.returncode == 0


def _output(result) -> str:
    """Best-effort text from a captured subprocess result."""
    return str(getattr(result, "stdout", "") or getattr(result, "stderr", "") or "").strip()


def _registry_plugins() -> tuple[list[dict] | None, str]:
    """Read Herdr's global per-user plugin registry without consulting server state."""
    result = _invoke(["herdr", "plugin", "list", "--json"])
    if result is None or result.returncode != 0:
        return None, _output(result) if result is not None else "plugin registry unavailable"
    try:
        payload = json.loads(str(result.stdout or ""))
    except (TypeError, ValueError):
        return None, "plugin list returned invalid JSON"
    body = payload.get("result", payload) if isinstance(payload, dict) else None
    rows = body.get("plugins") if isinstance(body, dict) else None
    if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
        return None, "plugin list response did not contain a plugins array"
    return rows, ""


def _package_row(rows: list[dict]) -> dict | None:
    """The one registered Beadhive package row, if present."""
    for row in rows:
        if str(row.get("plugin_id") or row.get("id") or "") == _PACKAGE_ID:
            return row
    return None


def _source_facts(row: dict) -> dict[str, str | None]:
    """Normalize source facts while retaining uncertainty as ``None`` (never guess)."""
    source = row.get("source") if isinstance(row.get("source"), dict) else {}
    kind = str(source.get("kind") or "unknown")
    root = (
        row.get("plugin_root")
        or source.get("path")
        or source.get("root")
        or source.get("managed_path")
    )
    owner = source.get("owner")
    repo = source.get("repo")
    repository = (
        source.get("repository")
        or source.get("slug")
        or row.get("repository")
        or (f"{owner}/{repo}" if owner and repo else None)
    )
    ref = (
        source.get("ref")
        or source.get("reference")
        or source.get("requested_ref")
        or row.get("ref")
    )
    return {
        "kind": kind,
        "path": str(root) if root else None,
        "repository": str(repository) if repository else None,
        "ref": str(ref) if ref else None,
    }


def _platform_name() -> str:
    return {"Linux": "linux", "Darwin": "macos"}.get(platform.system(), platform.system().lower())


def _is_git_checkout(root: Path) -> bool:
    """Ask git itself; do not infer repository ownership from hidden-file paths."""
    result = run.run(
        ["git", "-C", str(root), "rev-parse", "--show-toplevel"], check=False, capture=True
    )
    if result.returncode != 0:
        return False
    try:
        return Path(str(result.stdout or "").strip()).resolve() == root
    except OSError:
        return False


def _validate_local_package(path: Path) -> dict:
    """Validate the known Beadhive package before allowing Herdr to execute its build hooks."""
    root = path.expanduser().resolve()
    if not root.is_dir():
        raise _RegistrationError(
            "local_checkout_missing",
            f"local Herdr package checkout does not exist: {root}",
            exit_code=2,
        )
    if not _is_git_checkout(root):
        raise _RegistrationError(
            "local_checkout_invalid",
            f"local Herdr package is not a git checkout: {root}",
            exit_code=2,
        )
    manifest_path = root / _PACKAGE_MANIFEST
    try:
        manifest = tomllib.loads(manifest_path.read_text())
    except FileNotFoundError as exc:
        raise _RegistrationError(
            "manifest_missing",
            f"local Herdr package has no {_PACKAGE_MANIFEST}: {root}",
            exit_code=2,
        ) from exc
    except (OSError, UnicodeError, tomllib.TOMLDecodeError) as exc:
        raise _RegistrationError(
            "manifest_invalid", f"cannot read a valid {manifest_path}: {exc}", exit_code=2
        ) from exc
    plugin_id = str(manifest.get("id") or "")
    if plugin_id != _PACKAGE_ID:
        raise _RegistrationError(
            "manifest_incompatible",
            f"expected plugin id {_PACKAGE_ID!r}, found {plugin_id!r} in {manifest_path}",
            exit_code=2,
        )
    platforms = manifest.get("platforms")
    current_platform = _platform_name()
    if not isinstance(platforms, list) or current_platform not in platforms:
        raise _RegistrationError(
            "manifest_incompatible",
            f"plugin {_PACKAGE_ID} does not declare support for {current_platform}",
            exit_code=2,
        )
    return {
        "plugin_id": _PACKAGE_ID,
        "source": "local",
        "path": str(root),
        "repository": None,
        "ref": None,
        "version": str(manifest.get("version") or "unknown"),
    }


def _managed_package(ref: str) -> dict:
    ref = ref.strip()
    if _MANAGED_REF_RE.fullmatch(ref) is None:
        raise _RegistrationError(
            "managed_ref_invalid",
            "--managed-ref must be a non-empty Git ref without whitespace or control characters",
            exit_code=2,
        )
    return {
        "plugin_id": _PACKAGE_ID,
        "source": "managed",
        "path": None,
        "repository": _PACKAGE_REPOSITORY,
        "ref": ref,
        "version": None,
    }


def _registration_matches(row: dict, desired: dict) -> bool:
    source = _source_facts(row)
    if desired["source"] == "local":
        if source["kind"] != "local" or not source["path"]:
            return False
        try:
            return Path(str(source["path"])).expanduser().resolve() == Path(desired["path"])
        except OSError:
            return False
    return (
        source["kind"] in {"github", "managed"}
        and source["repository"] == desired["repository"]
        and source["ref"] == desired["ref"]
    )


def _describe_registration(row: dict) -> str:
    source = _source_facts(row)
    if source["kind"] == "local":
        return f"local path={source['path'] or 'unknown'}"
    return (
        f"{source['kind']} repository={source['repository'] or 'unknown'} "
        f"ref={source['ref'] or 'unknown'}"
    )


def _converge_package(
    *, local: Path | None = None, managed_ref: str = "", yes: bool = False, dry_run: bool = False
) -> dict:
    """Converge exactly one known package source, or refuse without changing the registry."""
    if not _has_cli():
        raise _RegistrationError(
            "herdr_cli_unavailable", "Herdr CLI is not on PATH; install Herdr and retry"
        )
    if (local is None) == (not bool(managed_ref.strip())):
        raise _RegistrationError(
            "source_selection_invalid",
            "choose exactly one source: --local PATH or --managed-ref REF",
            exit_code=2,
        )
    desired = _validate_local_package(local) if local is not None else _managed_package(managed_ref)
    if desired["source"] == "managed" and not yes and not dry_run:
        raise _RegistrationError(
            "consent_required",
            "managed installation requires --yes after reviewing the source and ref",
            exit_code=2,
        )

    rows, detail = _registry_plugins()
    if rows is None:
        raise _RegistrationError(
            "plugin_registry_unavailable", f"cannot read Herdr plugin registry: {detail}"
        )
    current = _package_row(rows)
    if current is not None:
        if _registration_matches(current, desired):
            return {**desired, "disposition": "already_current"}
        raise _RegistrationError(
            "source_conflict",
            f"refusing to replace {_PACKAGE_ID} registration ({_describe_registration(current)}); "
            "uninstall or unlink that source explicitly first",
        )
    if dry_run:
        return {**desired, "disposition": "planned"}

    if desired["source"] == "local":
        argv = ["herdr", "plugin", "link", str(desired["path"]), "--enabled"]
        success_disposition = "linked"
    else:
        argv = [
            "herdr",
            "plugin",
            "install",
            _PACKAGE_REPOSITORY,
            "--ref",
            str(desired["ref"]),
            "--yes",
        ]
        success_disposition = "installed"
    result = _invoke(argv)
    if result is None or result.returncode != 0:
        native = _output(result) if result is not None else "Herdr command unavailable"
        raise _RegistrationError(
            "registration_failed",
            f"Herdr could not register {_PACKAGE_ID} from {desired['source']}: {native}",
        )

    after, detail = _registry_plugins()
    registered = _package_row(after) if after is not None else None
    if registered is None or not _registration_matches(registered, desired):
        observed = _describe_registration(registered) if registered is not None else "absent"
        raise _RegistrationError(
            "partial_installation",
            f"Herdr returned success but persistent registration is {observed}; inspect "
            f"`herdr plugin list --plugin {_PACKAGE_ID} --json` before retrying",
        )
    return {**desired, "disposition": success_disposition}


def _package_status() -> tuple[dict, str]:
    """Status projection for the external Herdr package, separate from server and hooks."""
    if not _has_cli():
        return {"state": "unavailable", "plugin_id": _PACKAGE_ID}, "Herdr CLI is not on PATH."
    rows, detail = _registry_plugins()
    if rows is None:
        return {"state": "unknown", "plugin_id": _PACKAGE_ID}, detail
    row = _package_row(rows)
    if row is None:
        return {"state": "absent", "plugin_id": _PACKAGE_ID}, ""
    source = _source_facts(row)
    return {
        "state": "registered",
        "plugin_id": _PACKAGE_ID,
        "enabled": bool(row.get("enabled", False)),
        "version": row.get("version"),
        "source": source,
    }, ""


def _local_package_checkout() -> Path:
    """Find one unambiguous private-development checkout under the configured workspace."""
    root = Path(identity.workspace_root())
    candidates = sorted(path for path in root.glob("*/beadhive/herdr-plugin") if path.is_dir())
    if not candidates:
        raise _RegistrationError(
            "local_checkout_missing",
            f"no local {_PACKAGE_REPOSITORY} checkout found under {root}; clone it or run "
            "`bh plugin herdr add --managed-ref REF --yes` after a public release",
        )
    if len(candidates) > 1:
        shown = ", ".join(str(path) for path in candidates)
        raise _RegistrationError(
            "local_checkout_ambiguous",
            f"multiple local {_PACKAGE_REPOSITORY} checkouts found: {shown}; run "
            "`bh plugin herdr add --local PATH` explicitly",
        )
    return candidates[0]


def _on_onboard(ctx) -> None:
    """Explicit ``--plugin herdr`` consent links the private-development package once."""
    result = _converge_package(local=_local_package_checkout())
    runtime.notice(
        f"✓ plugin {_PACKAGE_ID}: {result['disposition']} source=local path={result['path']}"
    )


def _command(*args: str, timeout: float | None = None):
    """Run one session-scoped herdr command, fencing every external failure."""
    return _invoke(["herdr", "--session", _active_session().name, *args], timeout=timeout)


def _session_socket_path() -> tuple[Path | None, str]:
    """Ask Herdr for the dedicated session socket without deriving private paths."""
    status = _invoke(["herdr", "--session", _active_session().name, "status", "--json"])
    if status is None or status.returncode != 0:
        return None, _output(status) if status is not None else "status unavailable"
    decoded = decode_protocol(str(status.stdout or ""))
    if not decoded.is_ok:
        return None, "status returned invalid JSON"
    payload = decoded.value
    if isinstance(payload, dict) and isinstance(payload.get("result"), dict):
        payload = payload["result"]
    server = payload.get("server") if isinstance(payload, dict) else None
    path = server.get("socket") if isinstance(server, dict) else None
    if not isinstance(path, str) or not path:
        return None, "status response did not include the session socket"
    if server.get("running") is False:
        return None, f"the {_active_session().name} session is not running"
    return Path(path), ""


def _prompt_over_socket(target: str, prompt: str, *, timeout_ms: int = 60_000):
    """Submit sensitive prompt text over Herdr's local NDJSON socket.

    The ordinary CLI requires prompt text as a positional argument.  That is convenient for
    humans but exposes the text through process listings.  Safe stdin/file dispatch therefore
    uses Herdr's documented raw ``agent.prompt`` method.  No subprocess argv, environment,
    receipt, or error contains the prompt body.
    """
    path, detail = _session_socket_path()
    argv = ["herdr", "<local-socket>", "agent.prompt", target]
    if path is None:
        return subprocess.CompletedProcess(argv, 1, stdout="", stderr=detail)
    request = {
        "id": f"bh_prompt_{uuid.uuid4().hex}",
        "method": "agent.prompt",
        "params": {
            "target": target,
            "text": prompt,
            "wait": {"until": ["idle", "done", "blocked"], "timeout_ms": timeout_ms},
        },
    }
    transport = HerdrClient(
        session=_active_session().name,
        socket_factory=socket.socket,
    )
    typed = transport.socket_request(
        path,
        "agent.prompt",
        request["params"],
        timeout=(timeout_ms / 1000) + 5,
        request_id=request["id"],
    )
    if not typed.is_ok:
        failure = typed.failure
        if failure is not None and failure.code == FailureCode.CONFLICT:
            message = "Herdr returned a mismatched agent.prompt response"
        elif failure is not None and failure.code == FailureCode.RETRYABLE:
            message = f"timed out after {timeout_ms / 1000:g}s"
        elif failure is not None and failure.code == FailureCode.REFUSED:
            message = "Herdr refused the agent.prompt request"
        else:
            message = "Herdr returned an empty or malformed response"
        status = 124 if failure is not None and failure.code == FailureCode.RETRYABLE else 1
        return subprocess.CompletedProcess(argv, status, stdout="", stderr=message)
    result = typed.value
    if (
        not isinstance(result, dict)
        or result.get("type") != "agent_prompt"
        or result.get("agent_status") not in {"idle", "done", "blocked"}
    ):
        return subprocess.CompletedProcess(
            argv, 1, stdout="", stderr="Herdr returned an invalid agent.prompt response"
        )
    return subprocess.CompletedProcess(
        argv,
        0,
        stdout=json.dumps({"id": request["id"], "result": result}),
        stderr="",
    )


def _prompt_input(
    positional: str | None, *, from_stdin: bool, prompt_file: str
) -> tuple[str, str, bool]:
    """Read exactly one prompt source and report whether it uses the safe transport."""
    selected = int(positional is not None) + int(from_stdin) + int(bool(prompt_file))
    if selected != 1:
        raise ValueError("provide exactly one of PROMPT, --stdin, or --prompt-file PATH")
    if from_stdin:
        binary_stdin = getattr(sys.stdin, "buffer", None)
        if binary_stdin is not None:
            prompt = _decode_prompt_bytes(binary_stdin.read(_MAX_PROMPT_BYTES + 1))
        else:
            prompt = sys.stdin.read(_MAX_PROMPT_BYTES + 1)
        source = "stdin"
        safe = True
    elif prompt_file:
        try:
            with Path(prompt_file).open("rb") as stream:
                prompt = _decode_prompt_bytes(stream.read(_MAX_PROMPT_BYTES + 1))
        except OSError as exc:
            raise ValueError(f"could not read --prompt-file: {exc}") from exc
        source = "file"
        safe = True
    else:
        prompt = positional or ""
        source = "argument"
        safe = False
    if not prompt:
        raise ValueError("prompt input must not be empty")
    try:
        encoded = prompt.encode("utf-8")
    except UnicodeEncodeError as exc:
        raise ValueError("prompt input must be valid UTF-8") from exc
    if len(encoded) > _MAX_PROMPT_BYTES:
        raise ValueError(f"prompt input exceeds the {_MAX_PROMPT_BYTES}-byte limit")
    return prompt, source, safe


def _decode_prompt_bytes(raw: bytes) -> str:
    """Decode at most one bounded prompt, rejecting invalid UTF-8 without replacement."""
    if len(raw) > _MAX_PROMPT_BYTES:
        raise ValueError(f"prompt input exceeds the {_MAX_PROMPT_BYTES}-byte limit")
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ValueError("prompt input must be valid UTF-8") from exc


def _require(result, action: str):
    """Return successful output or turn an optional-tool failure into a clear CLI error."""
    if result is None or result.returncode != 0:
        detail = _output(result) if result is not None else "herdr did not start"
        runtime.notice(f"✗ herdr {action} failed: {detail or 'server unavailable'}", err=True)
        raise runtime.Stop(1)
    return _output(result)


def _decoded(result):
    """Decode one Herdr JSON response, retaining legacy plain-text output."""
    return decode_legacy(_output(result))


def _response_error(action: str, field: str) -> None:
    """Report a successful but unusable Herdr response without leaking a traceback."""
    runtime.notice(f"✗ herdr {action} failed: response missing {field}", err=True)
    raise runtime.Stop(1)


def _result_payload(value):
    """Unwrap Herdr's ``{id, result}`` protocol envelope when present."""
    if isinstance(value, dict) and isinstance(value.get("result"), dict):
        return value["result"]
    return value


def _string_field(value, *keys: str) -> str | None:
    """Read the first non-empty string field from one response record."""
    if not isinstance(value, dict):
        return None
    for key in keys:
        item = value.get(key)
        if isinstance(item, str) and item.strip():
            return item
    return None


def _required_id(result, action: str, record: str, *keys: str) -> str:
    """Extract an ID from a structured Herdr response or a legacy bare-ID response."""
    value = _decoded(result)
    if isinstance(value, str) and value:
        return value
    payload = _result_payload(value)
    candidate = payload.get(record) if isinstance(payload, dict) else None
    identifier = _string_field(candidate, *keys)
    if identifier is None:
        _response_error(action, keys[0])
    return identifier


def _bound_workspace_from_snapshot(workspace_id: str, path: Path) -> tuple[str, str] | None:
    """Prove a *stored* binding reference is still live for exactly ``path``, and find its pane.

    Workspace ids are reused after a close, so the stored id only counts when Herdr's own record
    for it is bound to this exact checkout and is not an orphaned ``(deleted)`` workspace (E31).
    Anything short of that returns ``None`` and the caller re-binds with ``open --path``.
    """
    result = _command("api", "snapshot")
    if result is None or result.returncode != 0:
        return None
    data = _result_payload(_decoded(result))
    if isinstance(data, dict) and isinstance(data.get("snapshot"), dict):
        data = data["snapshot"]
    if not isinstance(data, dict):
        return None
    workspaces = data.get("workspaces")
    if not isinstance(workspaces, list):
        return None
    workspace = next(
        (
            item
            for item in workspaces
            if isinstance(item, dict) and _string_field(item, "workspace_id", "id") == workspace_id
        ),
        None,
    )
    if workspace is None or str(workspace.get("label") or "").endswith(DELETED_SUFFIX):
        return None
    bound = workspace.get("worktree")
    checkout = _string_field(bound, "checkout_path")
    if checkout is None or not _same_path(checkout, path):
        return None

    pane_id = _string_field(workspace, "root_pane_id", "focused_pane_id", "pane_id")
    layouts = data.get("layouts")
    if pane_id is None and isinstance(layouts, list):
        layout = next(
            (
                item
                for item in layouts
                if isinstance(item, dict) and item.get("workspace_id") == workspace_id
            ),
            None,
        )
        pane_id = _string_field(layout, "focused_pane_id", "root_pane_id", "pane_id")
    panes = data.get("panes")
    if pane_id is None and isinstance(panes, list):
        pane = next(
            (
                item
                for item in panes
                if isinstance(item, dict) and item.get("workspace_id") == workspace_id
            ),
            None,
        )
        pane_id = _string_field(pane, "pane_id", "id")
    return (workspace_id, pane_id) if pane_id is not None else None


def _binding_store():
    """The durable per-worktree binding record, reached through the ``worktree`` composition
    port (``beadhive.worktree_bindings.STORE``); a monkeypatch seam for tests."""
    return worktree.binding_store()


def _herdr_binding(hive: str) -> HerdrWorkspaceBinding:
    """The Herdr ``workspace.binding`` for the active session, labelled ``bh:<hive>``."""
    return HerdrWorkspaceBinding(lambda *args: _command(*args), label=f"bh:{hive}")


def _binding_service(binding: HerdrWorkspaceBinding) -> WorktreeLifecycleService:
    """Compose the Herdr binding against the ONE selected manager by the ADR rule.

    The binding is dropped when the manager already binds Herdr itself (``binds`` contains
    ``"herdr"``); for the native manager it is always composed.
    """
    manager = worktree._selected_worktree_manager(config.load())
    return WorktreeLifecycleService(manager=manager, bindings=(binding,))


class HerdrBindingGap(RuntimeError):
    """Herdr could not bind a managed worktree; the claim and worktree are retained (E33)."""


def _workspace(hive: str, cwd: Path, main: Path | None = None) -> tuple[str, str]:
    """Bind the exact worktree ``cwd`` to a Herdr workspace and return ``(workspace, pane)``.

    Stored binding first: the workspace id recorded for this worktree is reused when Herdr still
    holds it bound to exactly this checkout. Otherwise the worktree is (re-)bound with the one
    reconciliation primitive, ``herdr worktree open --path <exact>`` (E48) — idempotent, so a
    crash between create and bind, a stale id, or a lost record all converge on the same bound
    workspace (E34, E35). The bind intent is recorded *before* the open so an outage leaves a
    visible, repairable gap rather than silence; a failure raises :class:`HerdrBindingGap` and
    never touches the native claim (E33). No path here issues ``workspace create --cwd``.
    """
    store = _binding_store()
    session = _active_session().name
    record = store.read(cwd).get(PRESENTER)
    if record is not None and record.reference and record.session == session:
        if live := _bound_workspace_from_snapshot(record.reference, cwd):
            return live
    binding = _herdr_binding(hive)
    service = _binding_service(binding)
    if service.binding(PRESENTER) is None:
        # The selected manager binds Herdr itself (``binds`` contains "herdr"): its own
        # reference is the only binding; never compose a second, redundant one.
        raise HerdrBindingGap(f"the worktree manager left {cwd} without a live Herdr binding")
    store.record_intent(cwd, PRESENTER, session)
    main = main or store.main_checkout(cwd) or cwd
    bound = service.bind(WorktreeHandle(cwd.name, main, cwd, ""))
    opened = binding.last_opened
    if bound.gaps or opened is None:
        detail = bound.gaps[0].detail if bound.gaps else "worktree open returned no workspace"
        raise HerdrBindingGap(
            f"binding gap: {detail}; the claim and worktree {cwd} are retained unbound — the "
            f"next launch re-binds it, or repair now with `bh worktree rebind --hive {hive}`"
        )
    store.record(cwd, PRESENTER, session, opened.workspace_id)
    return opened.workspace_id, opened.root_pane_id


class _ManagedWorktreeRefusal(ValueError):
    """A requested bead does not prove one authoritative claimed worktree."""


def _batch_groups(issue: dict) -> list[str]:
    """Return distinct non-empty ``batch:`` groups, preserving their declared order."""
    groups: dict[str, None] = {}
    for label in issue.get("labels", []) or []:
        text = str(label)
        if text.startswith("batch:") and text.removeprefix("batch:"):
            groups.setdefault(text.removeprefix("batch:"), None)
    return list(groups)


def _managed_worktree_location(
    hive: str, bead: str, cfg=None, *, require_claim: bool = False
) -> tuple[dict, Path, Path, str]:
    """Resolve a bead's authoritative native worktree without provisioning it.

    A batch member retains its requested child identity while resolving to the group's single
    ``wt/batch/<group>`` checkout.  Resolution is intentionally scoped to the requested hive: it
    never scans another hive or guesses from a same-named worktree leaf.
    """
    cfg = cfg if cfg is not None else config.load()
    entry, main, target, branch = worktree.locate(cfg, hive, bead)
    issue = bd.show(bead, main, strict=True)
    if not issue:
        raise _ManagedWorktreeRefusal(f"{bead} does not exist in {hive}")
    groups = _batch_groups(issue)
    if len(groups) > 1:
        raise _ManagedWorktreeRefusal(f"{bead} has ambiguous batch membership: {', '.join(groups)}")
    if require_claim and (
        str(issue.get("status") or "").lower() != "in_progress"
        or not str(issue.get("assignee") or "").strip()
    ):
        raise _ManagedWorktreeRefusal(f"{bead} is not actively claimed")
    if groups:
        entry, main, target, branch = worktree.locate(
            cfg, hive, branch=f"{work_group.BATCH_PREFIX}{groups[0]}"
        )
    return entry, main, target, branch


def _managed_worktree(hive: str, bead: str, cfg=None) -> tuple[dict, Path]:
    """Resolve, but never provision, the exact actively claimed worktree for ``bead``."""
    try:
        entry, _main, target, branch = _managed_worktree_location(
            hive, bead, cfg, require_claim=True
        )
    except (OSError, RuntimeError, TypeError, ValueError, runtime.Stop):
        runtime.notice(f"✗ no managed bh worktree for {bead} in {hive} — claim it first", err=True)
        raise runtime.Stop(1) from None
    if not target.is_dir() or not (target / ".git").exists():
        runtime.notice(f"✗ no managed bh worktree for {bead} in {hive} — claim it first", err=True)
        raise runtime.Stop(1)
    if worktree.current_branch(target) != branch:
        runtime.notice(
            f"✗ no managed bh worktree for {bead} in {hive} — expected branch {branch}", err=True
        )
        raise runtime.Stop(1)
    return entry, target


def _close_pane(pane: str) -> None:
    """Best-effort cleanup for a failed spawn; never mask the original failure."""
    _command("pane", "close", pane)


def _hive_id(entry: dict) -> str:
    """The stable registry identity used in launch output and Herdr workspace labels."""
    return "/".join(str(entry[key]) for key in ("provider", "org", "repo"))


def _launch_target(bead: str) -> str:
    """Return one deterministic, Herdr-valid name for every Beads ID.

    Keep the established ``bh-<bead>`` spelling whenever Herdr accepts it. Dotted child IDs
    and long IDs need encoding; their readable stem is paired with a digest of the *original*
    value so normalization and truncation cannot collide.
    """
    legacy = f"bh-{bead}"
    if _HERDR_NAME_RE.fullmatch(legacy):
        return legacy
    digest = hashlib.sha256(bead.encode()).hexdigest()[:16]
    stem = re.sub(r"[^a-z0-9_-]+", "-", bead.lower()).strip("-_") or "bead"
    room = 32 - len("bh--") - len(digest)
    return f"bh-{stem[:room]}-{digest}"


def _integration_ready(kind: str) -> tuple[bool, str]:
    """Read Herdr's integration status without installing or changing anything."""
    result = _invoke(["herdr", "integration", "status"])
    if result is None or result.returncode != 0:
        return False, _output(result) if result is not None else "status unavailable"
    for line in _output(result).splitlines():
        name, separator, state = line.partition(":")
        if separator and name.strip() == kind:
            status = state.strip().lower()
            return ("not installed" not in status), state.strip()
    return False, f"{kind} was not reported"


def integration_ready(kind: str) -> tuple[bool, str]:
    """Return the provider integration readiness projection for one kind."""

    return _integration_ready(kind)


def _readiness(cfg, entry) -> tuple[str, str]:
    """Keep adapter, package registration, and per-agent hooks visibly separate."""
    package, warning = _package_status()
    kind = config.herdr_kind(cfg, entry) or config.harness_name(cfg, entry)
    integrated, integration_detail = _integration_ready(kind)
    package_state = str(package.get("state") or "unknown")
    detail = (
        f"adapter=available; package={package_state} plugin_id={_PACKAGE_ID}; "
        f"agent-integration[{kind}]={integration_detail or 'unknown'}"
    )
    if warning:
        detail = f"{detail}; package-status={warning}"
    return ("ok" if package_state == "registered" and integrated else "warn", detail)


def _session_snapshot():
    """Read the selected session noninteractively and return its snapshot."""
    result = _command("api", "snapshot")
    if result is None or result.returncode != 0:
        return None
    data = _result_payload(_decoded(result))
    if isinstance(data, dict) and isinstance(data.get("snapshot"), dict):
        data = data["snapshot"]
    if not isinstance(data, dict):
        return None
    versioned = isinstance(data.get("session", data.get("session_name")), str) and isinstance(
        data.get("revision"), str
    )
    if not versioned and not _is_neutral_unversioned_startup(data):
        return None
    parsed = parse_snapshot(data)
    if not parsed.is_ok:
        # Older Herdr servers return an empty startup observation before they attach the
        # authoritative session/revision.  It contains no identity-bearing topology to trust;
        # retain that compatibility shape while rejecting every unversioned non-empty snapshot.
        if (
            parsed.failure is not None
            and parsed.failure.message == "Herdr snapshot lacks session or revision"
        ):
            compatibility = dict(data)
            compatibility.setdefault("session", _active_session().name)
            compatibility.setdefault("revision", "unversioned")
            checked = parse_snapshot(compatibility)
            if checked.is_ok:
                return data
        return None
    return parsed.value.raw


def _session_snapshot_for(session: str) -> dict | None:
    """Read one exact durable session without consulting the ambient command context."""

    if session == _active_session().name:
        return _session_snapshot()
    result = _invoke(["herdr", "--session", session, "api", "snapshot"])
    if result is None or result.returncode != 0:
        return None
    data = _result_payload(_decoded(result))
    if isinstance(data, dict) and isinstance(data.get("snapshot"), dict):
        data = data["snapshot"]
    if not isinstance(data, dict):
        return None
    parsed = parse_snapshot(data)
    if not parsed.is_ok or parsed.value.session != session:
        return None
    return parsed.value.raw


def session_snapshot() -> dict | None:
    """Return one authoritative provider snapshot for presentation consumers."""

    return _session_snapshot()


def _is_neutral_unversioned_startup(data: dict) -> bool:
    """Allow only canonical empty collection shells before Herdr supplies identity."""
    empty_collections = {"spaces", "workspaces", "tabs", "panes", "agents", "layouts"}
    return all(key in empty_collections and value in ([], {}) for key, value in data.items())


def _session_states() -> tuple[dict[str, _SessionState] | None, str]:
    """Read Herdr's public session inventory without guessing private runtime paths."""
    result = _invoke(["herdr", "session", "list", "--json"])
    if result is None or result.returncode != 0:
        return None, _output(result) if result is not None else "session list unavailable"
    try:
        payload = json.loads(str(result.stdout or ""))
    except (TypeError, ValueError):
        return None, "session list returned invalid JSON"
    rows = payload.get("sessions") if isinstance(payload, dict) else None
    if not isinstance(rows, list):
        return None, "session list response did not include sessions"
    states: dict[str, _SessionState] = {}
    for row in rows:
        if not isinstance(row, dict):
            return None, "session list included an invalid record"
        name, running = row.get("name"), row.get("running")
        if not isinstance(name, str) or not name or not isinstance(running, bool):
            return None, "session list included an incompatible record"
        states[name] = _SessionState(name, running)
    return states, ""


def _session_recovery(name: str) -> str:
    return (
        f"run `herdr session delete {shlex.quote(name)}` after confirming it is safe, then retry "
        f"with `--session {shlex.quote(name)}`"
    )


def _prepare_selected_session() -> tuple[dict | None, str]:
    """Ensure launch/spawn can use the selected session without seizing foreign state.

    A live or absent exact session is handled by Herdr's normal get-or-create snapshot request.
    A stopped session is a tombstone: only bh's reserved legacy recovery session may be deleted
    automatically.  The ordinary ``default`` session remains operator-owned.
    The retry after delete deliberately accepts a concurrent creator's winning live session.
    """
    if not _has_cli():
        return None, "Herdr CLI is not on PATH"
    snapshot = _session_snapshot()
    if snapshot is not None:
        return snapshot, ""
    selection = _active_session()
    states, detail = _session_states()
    if states is None:
        return None, f"could not inspect Herdr sessions ({detail})"
    state = states.get(selection.name)
    if state is None:
        return None, (
            f"could not create or reach session {selection.name!r}; run "
            f"`herdr --session {shlex.quote(selection.name)} status --json` and retry"
        )
    if state.running:
        return None, f"session {selection.name!r} is running but its snapshot is unavailable"
    if selection.name != _RESERVED_RECOVERY_SESSION:
        return None, f"session {selection.name!r} is stopped; {_session_recovery(selection.name)}"

    deleted = _invoke(["herdr", "session", "delete", selection.name, "--json"])
    if deleted is not None and deleted.returncode == 0:
        snapshot = _session_snapshot()
        if snapshot is not None:
            return snapshot, ""
        return None, (
            f"recreated reserved session {selection.name!r} but its snapshot is unavailable; "
            f"run `herdr --session {selection.name} status --json`"
        )

    # Another launcher may have deleted and recreated the same reserved tombstone first.
    snapshot = _session_snapshot()
    if snapshot is not None:
        return snapshot, ""
    return None, (
        f"could not recover stopped reserved session {selection.name!r}: "
        f"{_output(deleted) or 'session delete failed'}; {_session_recovery(selection.name)}"
    )


def _snapshot_agent_records(snapshot: dict) -> list[dict]:
    """Join snapshot agent, pane, and workspace facts for strict reuse proof."""
    return join_snapshot_records(snapshot)


def _metadata_tokens(record: dict) -> dict[str, str]:
    """Return Herdr's effective metadata tokens for a joined live record."""
    return collect_tokens(record)


def _tag_ownership(
    workspace: str,
    pane: str,
    hive: str,
    bead: str | None,
    target: str,
    *,
    session_checkout_id: str | None = None,
    launch_tokens: dict[str, str] | None = None,
) -> None:
    """Persist explicit live correlation in Herdr-owned presentation metadata.

    The target remains opaque and length-bounded.  These tokens are the reversible association;
    the roster never attempts to decode a hashed target name.
    """
    workspace_result = _command(
        "workspace",
        "report-metadata",
        workspace,
        "--source",
        _METADATA_SOURCE,
        "--token",
        f"{_TOKEN_OWNER}={_OWNERSHIP_MARKER}",
        "--token",
        f"{_TOKEN_HIVE}={hive}",
        "--token",
        f"{_TOKEN_SCHEMA}={_ROSTER_SCHEMA}",
    )
    _require(workspace_result, "workspace ownership metadata")
    extra_tokens: list[str] = []
    for key, value in sorted((launch_tokens or {}).items()):
        extra_tokens.extend(("--token", f"{key}={value}"))
    scope_tokens: list[str] = []
    if bead is not None:
        scope_tokens.extend(("--token", f"{_TOKEN_BEAD}={bead}"))
    if session_checkout_id is not None:
        scope_tokens.extend(("--token", f"{_TOKEN_SESSION_CHECKOUT}={session_checkout_id}"))
    pane_result = _command(
        "pane",
        "report-metadata",
        pane,
        "--source",
        _METADATA_SOURCE,
        "--token",
        f"{_TOKEN_OWNER}={_OWNERSHIP_MARKER}",
        "--token",
        f"{_TOKEN_HIVE}={hive}",
        *scope_tokens,
        "--token",
        f"{_TOKEN_TARGET}={target}",
        "--token",
        f"{_TOKEN_SCHEMA}={_ROSTER_SCHEMA}",
        *extra_tokens,
    )
    _require(pane_result, "pane ownership metadata")


def _value(record: dict, *keys: str) -> str | None:
    for key in keys:
        value = record.get(key)
        if isinstance(value, str) and value.strip():
            return value
    return None


def _agent_harness(record: dict) -> str | None:
    """Return one canonical harness only when Herdr's receipts agree.

    Herdr currently exposes the live harness as ``agent`` while older and nested
    response shapes may call it ``kind``, ``agent_kind``, or ``harness``.  These
    are authority-bearing receipts, not preference fields: an unknown value or
    disagreement must remain unknown instead of selecting the first value or
    falling back to Bead metadata.
    """
    allowed = {
        item.value
        for item in operator_agents.AgentHarness
        if item is not operator_agents.AgentHarness.UNKNOWN
    }
    receipts: set[str] = set()
    for key in ("agent", "kind", "agent_kind", "harness"):
        if key not in record or record[key] is None:
            continue
        value = record[key]
        # A versioned response may wrap the complete agent record under this
        # key.  _snapshot_agent_records already joins that mapping; it is not a
        # harness receipt itself.
        if key == "agent" and isinstance(value, dict):
            continue
        if not isinstance(value, str) or not value.strip():
            return None
        canonical = value.strip().lower()
        if canonical not in allowed:
            return None
        receipts.add(canonical)
    return next(iter(receipts)) if len(receipts) == 1 else None


def _same_path(left: str | None, right: Path) -> bool:
    if not left:
        return False
    try:
        return Path(left).resolve() == right.resolve()
    except OSError:
        return left == str(right)


def _action_capabilities(
    ownership_state: str, lifecycle_state: str, reason: str
) -> dict[str, dict[str, str]]:
    """Advertise only operations that the ownership gates can safely target."""
    availability, _reason_code, detail = operator_actions.agent_action_availability(
        ownership_state, lifecycle_state, reason
    )
    # This pre-existing compatibility field has a two-state vocabulary.  Rich
    # policy facts live in advertised_actions below.
    legacy_availability = "allowed" if availability == "allowed" else "unavailable"
    return {
        action: {
            "availability": legacy_availability,
            "reason": detail,
        }
        for action in ("attach", "dispatch", "watch", "reap")
    }


def _roster_agent(
    record: dict,
    cfg: dict,
    target_count: dict[str, int],
    pane_count: dict[str, int],
    managed_paths: dict[str, str],
    *,
    advertised_at: int,
) -> dict:
    """Project one joined Herdr record into the versioned correlation contract."""
    target = _value(record, "name", "agent_name", "target") or ""
    state = (
        _value(record, "state", "status", "agent_status", "lifecycle", "lifecycle_state")
        or "unknown"
    ).lower()
    pane_id = _record_pane_id(record)
    pane_name = _snapshot_value(record, "pane_name", "pane_label", "label", "title")
    workspace_id = _snapshot_value(record, "workspace_id")
    workspace_label = _snapshot_value(record, "workspace_label")
    if workspace_label is None and isinstance(record.get("workspace_record"), dict):
        workspace_label = _string_field(record["workspace_record"], "label", "name")
    cwd = _snapshot_value(record, "cwd", "working_directory", "current_dir", "foreground_cwd")
    tab_id = _snapshot_value(record, "tab_id")
    tokens = _metadata_tokens(record)

    marker = tokens.get(_TOKEN_OWNER)
    hive = tokens.get(_TOKEN_HIVE)
    bead = tokens.get(_TOKEN_BEAD)
    association = "metadata" if marker == _OWNERSHIP_MARKER else "none"
    if association == "none":
        match = _LEGACY_TARGET_RE.fullmatch(target)
        if match and isinstance(workspace_label, str) and workspace_label.startswith("bh:"):
            bead = match.group("bead")
            hive = workspace_label[3:]
            marker = "legacy-target-v0"
            association = "legacy"

    reason = "pane is not marked as bh-managed"
    ownership_state = "foreign"
    worktree_state = "unknown"
    branch = None
    main: Path | None = None
    expected: Path | None = None
    if association != "none" and hive and bead:
        try:
            _entry, main, expected, branch = _managed_worktree_location(hive, bead, cfg)
        except (KeyError, OSError, RuntimeError, TypeError, ValueError, runtime.Stop):
            reason = "ownership metadata names an unknown or ambiguous hive"
        else:
            expected_key = str(expected.resolve())
            inventory_branch = managed_paths.get(expected_key)
            exists = expected.is_dir() and inventory_branch is not None
            if inventory_branch is not None:
                branch = inventory_branch
            worktree_state = "available" if exists else "missing"
            launch_id = tokens.get(_TOKEN_LAUNCH_ID)
            target_identity = f"{bead}-{launch_id}" if launch_id else bead
            exact_target = target == _launch_target(target_identity)
            exact_metadata_target = association == "legacy" or tokens.get(_TOKEN_TARGET) == target
            unique = (
                target_count.get(target, 0) == 1
                and bool(pane_id)
                and pane_count.get(pane_id or "", 0) == 1
            )
            workspace_matches = workspace_label == f"bh:{hive}"
            pane_matches = pane_name == target
            cwd_matches = _same_path(cwd, expected)
            if all(
                (
                    exact_target,
                    exact_metadata_target,
                    unique,
                    workspace_matches,
                    pane_matches,
                    cwd_matches,
                    exists,
                )
            ):
                ownership_state = "owned"
                reason = "explicit bh correlation and live resource identities agree"
            else:
                ownership_state = "stale"
                failed = []
                if not exists:
                    failed.append("managed worktree is missing")
                if not cwd_matches:
                    failed.append("pane cwd does not match the managed worktree")
                if not exact_target or not exact_metadata_target:
                    failed.append("target does not match its bead association")
                if not workspace_matches:
                    failed.append("workspace does not match the canonical hive")
                if not pane_matches:
                    failed.append("visible pane name does not match the target")
                if not unique:
                    failed.append("target or pane identity is ambiguous")
                reason = "; ".join(failed) or "ownership proof is stale"

    live = state in _LIVE_AGENT_STATES
    if ownership_state == "owned" and not live:
        ownership_state = "stale" if state != "unknown" else "unknown"
        reason = f"Herdr lifecycle state is {state}"

    revision_facts = [
        target,
        hive,
        bead,
        state,
        _value(record, "launched_at", "started_at", "created_at", "start_time"),
        _value(record, "active_at", "last_activity_at", "updated_at", "last_seen_at"),
        pane_id,
        pane_name,
        workspace_id,
        workspace_label,
        tab_id,
        ownership_state,
        marker,
        association,
        cwd,
        str(expected) if expected is not None else None,
        worktree_state,
        branch,
    ]
    revision = (
        "sha256:"
        + hashlib.sha256(
            json.dumps(revision_facts, separators=(",", ":"), ensure_ascii=True).encode()
        ).hexdigest()
    )
    target_ref = {"hiveId": hive, "kind": "agent", "id": target}

    return {
        "revision": revision,
        "target": target or None,
        "hive": hive,
        "bead": bead,
        "lifecycle": {
            "state": state,
            "launched_at": _value(record, "launched_at", "started_at", "created_at", "start_time"),
            "active_at": _value(
                record, "active_at", "last_activity_at", "updated_at", "last_seen_at"
            ),
        },
        "worktree": {
            "path": str(expected) if expected is not None else cwd,
            "state": worktree_state,
            "branch": branch,
        },
        "presentation": {
            "session": _active_session().name,
            "workspace": workspace_id,
            "workspace_label": workspace_label,
            "tab": tab_id,
            "pane": pane_id,
        },
        "ownership": {
            "marker": marker,
            "association": association,
            "state": ownership_state,
            "reason": reason,
        },
        "capabilities": _action_capabilities(ownership_state, state, reason),
        "advertised_actions": (
            operator_actions.agent_actions(
                target=target_ref,
                ownership_state=ownership_state,
                lifecycle_state=state,
                reason=reason,
                revision=revision,
                advertised_at=advertised_at,
                max_prompt_bytes=_MAX_PROMPT_BYTES,
            )
            if target
            else []
        ),
        # Internal projection inputs, removed by ``_roster_payload`` before the
        # public record is emitted.  Keeping the already-resolved main avoids a
        # second ambiguous hive lookup when joining Beadhive work facts.
        "_main": str(main) if main is not None else None,
        "_record": record,
    }


def _work_observation(agent: dict) -> dict[str, object]:
    """Join one proven presentation record to Beadhive-owned work facts.

    Explicit semantic fields from a future supervisor take precedence.  The
    current adapter can still provide useful facts from the exact bead record,
    but never infers terminal work from Herdr's terminal/idle presentation.
    """

    raw = agent.get("_record") if isinstance(agent.get("_record"), dict) else {}
    main = agent.get("_main")
    bead = agent.get("bead")
    issue: dict = {}
    if (
        isinstance(main, str)
        and isinstance(bead, str)
        and store_locator.dolt_mode(Path(main)) is not None
    ):
        try:
            issue = bd.show(bead, main, strict=True) or {}
        except (OSError, RuntimeError, TypeError, ValueError, runtime.Stop):
            issue = {}

    labels = [str(value) for value in issue.get("labels") or []]
    assignee = str(issue.get("assignee") or "")
    issue_type = str(issue.get("issue_type") or "").lower()
    role = _value(raw, "beadhive_role", "role")
    if role is None:
        if assignee.startswith("dev/"):
            role = operator_agents.AgentRole.DEVELOPER.value
        elif assignee.startswith("disp/") or issue_type == "epic":
            role = operator_agents.AgentRole.DISPATCHER.value
    elif role == "dev":
        role = operator_agents.AgentRole.DEVELOPER.value
    elif role == "disp":
        role = operator_agents.AgentRole.DISPATCHER.value

    harness = _agent_harness(raw)
    phase = _value(raw, "work_phase", "phase")
    operation = _value(raw, "work_operation", "operation")
    terminal_raw = raw.get("terminal_phase")
    terminal_phase = terminal_raw if isinstance(terminal_raw, bool) else None
    status = str(issue.get("status") or "").lower()
    if phase is None:
        if status == "closed":
            phase = operator_agents.WorkPhase.TERMINAL.value
            operation = operation or operator_agents.WorkOperation.COMPLETE.value
            terminal_phase = True
        elif "review:pending" in labels:
            phase = operator_agents.WorkPhase.REVIEW.value
            operation = operation or operator_agents.WorkOperation.REVIEW.value
            terminal_phase = False
        elif "review:approved" in labels:
            phase = operator_agents.WorkPhase.MERGE.value
            operation = operation or operator_agents.WorkOperation.MERGE.value
            terminal_phase = False
        elif issue_type == "epic":
            phase = operator_agents.WorkPhase.DISPATCH.value
            operation = operation or operator_agents.WorkOperation.DISPATCH.value
            terminal_phase = False
        elif issue:
            phase = operator_agents.WorkPhase.IMPLEMENT.value
            operation = operation or operator_agents.WorkOperation.IMPLEMENT.value
            terminal_phase = False
    operation_for_phase = {
        operator_agents.WorkPhase.IMPLEMENT.value: operator_agents.WorkOperation.IMPLEMENT.value,
        operator_agents.WorkPhase.DISPATCH.value: operator_agents.WorkOperation.DISPATCH.value,
        operator_agents.WorkPhase.SUBMIT.value: operator_agents.WorkOperation.SUBMIT.value,
        operator_agents.WorkPhase.REVIEW.value: operator_agents.WorkOperation.REVIEW.value,
        operator_agents.WorkPhase.MERGE.value: operator_agents.WorkOperation.MERGE.value,
        operator_agents.WorkPhase.TERMINAL.value: operator_agents.WorkOperation.COMPLETE.value,
    }
    operation = operation or operation_for_phase.get(str(phase or "").lower())
    if isinstance(operation, str) and not operation.startswith("work."):
        operation = f"work.{operation}"
    if terminal_phase is None and phase in operation_for_phase:
        terminal_phase = phase == operator_agents.WorkPhase.TERMINAL.value

    lifecycle = agent.get("lifecycle") if isinstance(agent.get("lifecycle"), dict) else {}
    lifecycle_state = str(lifecycle.get("state") or "unknown").lower()
    presence = _value(raw, "beadhive_presence", "presence")
    if presence is None:
        presence = (
            operator_agents.AgentPresence.LIVE.value
            if lifecycle_state in _LIVE_AGENT_STATES
            else operator_agents.AgentPresence.RETAINED.value
        )

    return {
        "target": agent.get("target"),
        "hive": agent.get("hive"),
        "bead": bead,
        "harness": harness,
        "role": role,
        "operation": operation,
        "phase": phase,
        "terminal_phase": terminal_phase,
        "parent_bead": raw.get("parent_bead") or issue.get("parent"),
        "presence": presence,
        "active": True,
        "source_revision": ":".join(
            value
            for value in (str(agent.get("revision") or ""), str(issue.get("updated_at") or ""))
            if value
        ),
    }


def _roster_payload(snapshot: dict, cfg: dict | None = None, *, operation_id: str = "") -> dict:
    """Build one lifecycle receipt containing an atomic authoritative live roster."""
    cfg = cfg if cfg is not None else config.load()
    records = _snapshot_agent_records(snapshot)
    targets = [_value(record, "name", "agent_name", "target") or "" for record in records]
    panes = [_record_pane_id(record) or "" for record in records]
    target_count = {value: targets.count(value) for value in set(targets) if value}
    pane_count = {value: panes.count(value) for value in set(panes) if value}
    try:
        managed_paths = {
            str(Path(path).resolve()): branch for _prefix, path, branch in worktree.managed(cfg)
        }
    except (OSError, TypeError, ValueError):
        managed_paths = {}
    advertised_at = int(datetime.now(UTC).timestamp() * 1000)
    agents = [
        _roster_agent(
            record,
            cfg,
            target_count,
            pane_count,
            managed_paths,
            advertised_at=advertised_at,
        )
        for record in records
    ]
    facts = operator_agents.project_agent_facts([_work_observation(agent) for agent in agents])
    facts_by_target = {
        item["target"]: item for item in facts["agents"] if item.get("target") is not None
    }
    for agent in agents:
        agent["facts"] = facts_by_target.get(agent.get("target"))
        agent.pop("_main", None)
        agent.pop("_record", None)
        revision_input = json.dumps(
            ["bh-agent-v1", agent.get("revision"), agent.get("facts")],
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=True,
        ).encode()
        agent["revision"] = f"sha256:{hashlib.sha256(revision_input).hexdigest()}"
    agents.sort(
        key=lambda agent: (
            str(agent.get("target") or ""),
            str((agent.get("presentation") or {}).get("pane") or ""),
        )
    )
    revision_input = json.dumps(
        ["herdr-roster-v1", _active_session().name, [agent["revision"] for agent in agents]],
        separators=(",", ":"),
        ensure_ascii=True,
    ).encode()
    roster_revision = f"sha256:{hashlib.sha256(revision_input).hexdigest()}"
    # Agent actions are revalidated against this atomic roster revision.  A Crew topology and an
    # exact agent inspector therefore name the same source fact, allowing a reap receipt to prove
    # precisely which pre-removal forest the operator confirmed.
    for agent in agents:
        for action in agent.get("advertised_actions") or []:
            action["sourceRevision"] = roster_revision
            preconditions = action.get("preconditions")
            if isinstance(preconditions, dict):
                preconditions["sourceRevision"] = roster_revision
    payload = _lifecycle_payload(
        "ps",
        "listed" if agents else "empty",
        operation_id=_operation_id(operation_id),
        capabilities=["status", "ps"],
        revision=roster_revision,
        agents=agents,
        count=len(agents),
        authoritative_session=True,
        roster_schema_version=_ROSTER_SCHEMA,
    )
    payload["generated_at"] = payload["observed_at"]
    return payload


def roster_payload(snapshot: dict, cfg: dict | None = None, *, operation_id: str = "") -> dict:
    """Project one provider snapshot through the stable public roster contract."""

    return _roster_payload(snapshot, cfg, operation_id=operation_id)


def _snapshot_value(record: dict, *keys: str):
    """Read a field from an agent, its joined pane, or its joined workspace."""
    for source in (
        record,
        record.get("pane") if isinstance(record.get("pane"), dict) else {},
        record.get("pane_record") if isinstance(record.get("pane_record"), dict) else {},
        record.get("workspace") if isinstance(record.get("workspace"), dict) else {},
        record.get("workspace_record") if isinstance(record.get("workspace_record"), dict) else {},
    ):
        for key in keys:
            value = source.get(key)
            if isinstance(value, str) and value.strip():
                return value
    return None


def _strict_live_target(target: str, hive: str, cwd: Path) -> tuple[str, str] | None:
    """Prove exact live target ownership, refusing ambiguous or conflicting records."""
    snapshot = _session_snapshot()
    if snapshot is None:
        raise RuntimeError(f"the {_active_session().name} session became unavailable")
    matches = [
        record
        for record in _snapshot_agent_records(snapshot)
        if _agent_identity(record)[0] == target
    ]
    if not matches:
        return None
    if len(matches) != 1:
        raise RuntimeError(f"target {target!r} is ambiguous ({len(matches)} live records)")
    record = matches[0]
    proof = validate_live_identity(
        record,
        target=target,
        hive=hive,
        cwd=cwd,
        live_states=set(_LIVE_AGENT_STATES),
    )
    if not proof.is_ok:
        raise RuntimeError(
            f"target {target!r} exists but does not prove the requested live pane, "
            "workspace, and worktree ownership"
        )
    return proof.value


def _validate_managed_generation(target: str, profile, resolved) -> None:
    """Fence reuse to the exact launch operation, profile, and generation metadata."""

    snapshot = _session_snapshot()
    if snapshot is None:
        raise RuntimeError("selected Herdr session became unavailable during generation fence")
    matches = [
        record
        for record in _snapshot_agent_records(snapshot)
        if _agent_identity(record)[0] == target
    ]
    if len(matches) != 1:
        raise RuntimeError("managed Agent generation correlation is missing or ambiguous")
    expected = {
        _TOKEN_GENERATION: str(profile.generation),
        _TOKEN_LAUNCH_SPEC: launch_spec_digest(resolved),
        _TOKEN_SEAT_CONTRACT: resolved.seat_contract_digest,
    }
    if profile.launch_id is not None:
        expected[_TOKEN_LAUNCH_ID] = profile.launch_id
        expected[_TOKEN_OPERATION_ID] = profile.operation_id
    proof = validate_generation(_metadata_tokens(matches[0]), expected)
    if not proof.is_ok:
        conflicts = [
            key for key, value in expected.items() if _metadata_tokens(matches[0]).get(key) != value
        ]
        raise RuntimeError(
            "managed Agent conflicts with requested operation/profile/generation: "
            + ", ".join(conflicts)
        )


def _recover_managed_generation(profile, resolved, snapshot: dict, after_pane_id: str):
    """Plan the one allowed transition after authoritative Herdr Agent loss.

    A stopped/crashed Herdr server owns the provider process, so absence is not work
    completion.  Recovery preserves the exact launch authority and worktree binding while
    advancing the lifecycle generation and targeting a newly-created pane.  Repeating the
    same recovery request may adopt only the already-live successor generation.
    """
    if profile.launch_id is None or profile.operation_id is None:
        raise RuntimeError("managed recovery requires launch_id and operation_id")
    revision = snapshot.get("revision")
    if not isinstance(revision, str) or not revision:
        raise RuntimeError("recovery observation has no authoritative Herdr revision")
    next_generation = profile.generation + 1
    recovered = profile.model_copy(
        update={
            "space_revision": revision,
            "pane_id": None,
            "pane_create": HerdrPaneCreateTarget(
                herdr_session=profile.herdr_session,
                space_id=profile.space_id,
                after_pane_id=after_pane_id,
                direction=(profile.pane_create.direction if profile.pane_create else "right"),
                focus=(profile.pane_create.focus if profile.pane_create else False),
            ),
            "generation": next_generation,
            "operation_id": f"{profile.operation_id}:recovery:{next_generation}",
        }
    )
    recovered_resolved, _ = resolve_herdr_launch_profile(recovered)
    target = _launch_target(f"{profile.bead}-{profile.launch_id}")
    matches = [
        record
        for record in _snapshot_agent_records(snapshot)
        if _agent_identity(record)[0] == target
    ]
    if not matches:
        return recovered, recovered_resolved
    if len(matches) != 1:
        raise RuntimeError("recovery target is ambiguous; no generation was advanced")
    expected = {
        _TOKEN_LAUNCH_ID: recovered.launch_id,
        _TOKEN_OPERATION_ID: recovered.operation_id,
        _TOKEN_GENERATION: str(recovered.generation),
        _TOKEN_LAUNCH_SPEC: launch_spec_digest(recovered_resolved),
        _TOKEN_SEAT_CONTRACT: recovered_resolved.seat_contract_digest,
    }
    tokens = _metadata_tokens(matches[0])
    if any(tokens.get(key) != value for key, value in expected.items()):
        raise RuntimeError(
            "previous or conflicting managed generation is still live; recovery refused"
        )
    return recovered, recovered_resolved


def _recover_profile_through_port(
    profile,
    resolved,
    snapshot: dict,
    after_pane_id: str,
    *,
    hive_id: str,
):
    """Authorize one fresh generation through the bound provider-neutral recovery service."""

    if profile.launch_id is None or profile.operation_id is None or profile.pane_id is None:
        raise RuntimeError("managed recovery requires launch, operation, and prior pane identity")
    core_profile = AgentLaunchProfile(
        managed_bead=profile.bead is not None,
        bead=profile.bead,
        initial_seat="developer",
        harness=profile.harness,
    )
    core_resolved = resolve_agent_launch_profile(core_profile)
    binding = WorkspaceBindingV1(
        hive_id=hive_id,
        binding_kind="managed_bead" if profile.bead is not None else "shared_checkout",
        requested_bead=profile.bead,
        branch=f"herdr/recovery/{profile.launch_id}",
        worktree_id=(
            "sha256:"
            + hashlib.sha256(
                f"{hive_id}:{profile.launch_id}:{profile.generation}".encode()
            ).hexdigest()
        ),
    )
    target = _launch_target(f"{profile.bead}-{profile.launch_id}")
    receipt = LaunchReceiptV1(
        launch_id=profile.launch_id,
        prepare_operation_id=f"{profile.operation_id}:prepare",
        commit_operation_id=profile.operation_id,
        profile_receipt=CoreAgentLaunchReceipt.from_resolved(core_resolved),
        workspace_binding=binding,
        adapter_kind="herdr",
        adapter_receipt={
            "type": "beadhive.herdr-adapter",
            "version": "1",
            "session": profile.herdr_session,
            "target": target,
            "workspace_id": profile.space_id,
            "source_revision": profile.space_revision,
            "generation": profile.generation,
            "generation_fenced": True,
        },
        allocation_id=profile.pane_id,
        generation=profile.generation,
    )
    observation = ObserveLaunchService(_agent_session()).execute(
        ObserveLaunchRequest(receipt=receipt)
    )
    operation_id = f"{profile.operation_id}:recovery:{profile.generation + 1}"
    recovered = RecoverLaunchService(_agent_session(), _ActionLedger()).execute(
        RecoverLaunchRequest(
            receipt=receipt,
            observation=AgentObservationV1.model_validate(observation),
            operation_id=operation_id,
        )
    )
    if recovered.disposition != "relaunched" or recovered.generation != profile.generation + 1:
        raise RuntimeError(
            f"bound Herdr recovery refused fresh generation: {recovered.error_code or recovered.disposition}"
        )
    planned, planned_resolved = _recover_managed_generation(
        profile, resolved, snapshot, after_pane_id
    )
    if planned.generation != recovered.generation or planned.operation_id != operation_id:
        raise RuntimeError("bound recovery result conflicts with planned Herdr generation")
    return planned, planned_resolved


@dataclass(frozen=True)
class _LaunchResult:
    disposition: str
    hive: str
    bead: str | None
    kind: str
    worktree: Path
    workspace: str
    pane: str
    target: str

    def payload(self) -> dict:
        return _semantic_envelope(
            "plugin herdr launch",
            _LAUNCH_SCHEMA,
            {
                "status": "ready",
                "disposition": self.disposition,
                "session": _active_session().name,
                "hive": self.hive,
                "bead": self.bead,
                "kind": self.kind,
                "worktree": str(self.worktree),
                "workspace": self.workspace,
                "pane": self.pane,
                "target": self.target,
            },
        )


def _launch_provider_effect(
    *,
    existing,
    exact_profile,
    resolved_profile,
    resolved_hive: str,
    bead: str | None,
    resolved_kind: str,
    claim,
    target: str,
    direction: str,
    focus: bool,
    launch_receipt_env: str | None,
    lifecycle_launch_id: str,
    lifecycle_operation_id: str,
    generation: int,
) -> _LaunchResult:
    """Allocate or reuse only Herdr resources after native work authority is prepared."""

    if existing is not None:
        return _LaunchResult(
            "reused",
            resolved_hive,
            bead,
            resolved_kind,
            claim.worktree,
            existing[0],
            existing[1],
            target,
        )

    if exact_profile is not None:
        create = exact_profile.pane_create
        if create is None:
            _launch_fail("reuse", "exact reuse target disappeared", claim=claim)
        workspace = exact_profile.space_id
        root_pane = create.after_pane_id
    else:
        try:
            workspace, root_pane = _workspace(
                resolved_hive, claim.worktree, getattr(claim, "main", None)
            )
        except Exception as exc:  # noqa: BLE001 - optional provider failure is stage-labelled
            _launch_fail("workspace", str(exc) or "workspace unavailable", claim=claim)

    pane = ""
    split = _command(
        "pane",
        "split",
        "--pane",
        root_pane,
        "--direction",
        direction,
        "--cwd",
        str(claim.worktree),
        *(
            (
                "--env",
                f"BH_AGENT_LAUNCH_RECEIPT={launch_receipt_env}",
                "--env",
                f"BH_ROLE={resolved_profile.current_seat}",
            )
            if exact_profile is not None
            else ()
        ),
        "--focus" if focus else "--no-focus",
    )
    if split is None or split.returncode != 0:
        _launch_fail("pane", _output(split) or "pane split unavailable", claim=claim, target=target)
    try:
        pane = _required_id(split, "pane split", "pane", "pane_id", "id")
    except runtime.Stop:
        _launch_fail("pane", "response missing pane_id", claim=claim, target=target)

    start_args = ["agent", "start", target, "--kind", resolved_kind, "--pane", pane]
    if exact_profile is not None:
        start_args.extend(("--", *resolved_profile.argv[1:]))
    start = _command(*start_args)
    if start is None or start.returncode != 0:
        detail = _output(start) or "agent start unavailable"
        duplicate = any(word in detail.lower() for word in ("duplicate", "already", "unique"))
        winner = None
        if duplicate:
            try:
                winner = _strict_live_target(target, resolved_hive, claim.worktree)
            except RuntimeError:
                winner = None
        if winner is not None and winner[1] != pane:
            _close_pane(pane)
            if exact_profile is not None:
                try:
                    _validate_managed_generation(target, exact_profile, resolved_profile)
                except RuntimeError as exc:
                    _launch_fail("reuse", str(exc), claim=claim, target=target)
            return _LaunchResult(
                "reused",
                resolved_hive,
                bead,
                resolved_kind,
                claim.worktree,
                winner[0],
                winner[1],
                target,
            )
        _close_pane(pane)
        _launch_fail("startup", detail, claim=claim, target=target)

    rename = _command("pane", "rename", pane, target)
    if rename is None or rename.returncode != 0:
        _close_pane(pane)
        _launch_fail(
            "startup",
            f"pane rename: {_output(rename) or 'server unavailable'}",
            claim=claim,
            target=target,
        )
    try:
        launch_tokens = None
        if exact_profile is not None:
            launch_tokens = {
                _TOKEN_GENERATION: str(exact_profile.generation),
                _TOKEN_LAUNCH_SPEC: launch_spec_digest(resolved_profile),
                _TOKEN_SEAT_CONTRACT: resolved_profile.seat_contract_digest,
            }
            if exact_profile.launch_id is not None:
                launch_tokens[_TOKEN_LAUNCH_ID] = exact_profile.launch_id
                launch_tokens[_TOKEN_OPERATION_ID] = exact_profile.operation_id or ""
        else:
            launch_tokens = {
                _TOKEN_LAUNCH_ID: lifecycle_launch_id,
                _TOKEN_OPERATION_ID: lifecycle_operation_id,
                _TOKEN_GENERATION: str(generation),
            }
        _tag_ownership(
            workspace,
            pane,
            resolved_hive,
            bead,
            target,
            session_checkout_id=(
                exact_profile.session_checkout_id
                if exact_profile is not None and exact_profile.launch_target == "planner_session"
                else None
            ),
            launch_tokens=launch_tokens,
        )
    except runtime.Stop:
        _close_pane(pane)
        _launch_fail(
            "startup",
            "could not record reversible bh ownership metadata",
            claim=claim,
            target=target,
        )
    warm, detail = _launch_warm(target)
    if not warm:
        _close_pane(pane)
        _launch_fail("warmup", detail, claim=claim, target=target)
    return _LaunchResult(
        "created",
        resolved_hive,
        bead,
        resolved_kind,
        claim.worktree,
        workspace,
        pane,
        target,
    )


def _launch_fail(stage: str, detail: str, *, claim=None, target: str = "") -> None:
    """Render one actionable failure, retaining native claim/worktree resources."""
    runtime.notice(f"✗ herdr launch failed stage={stage}: {detail}", err=True)
    if claim is not None:
        runtime.notice(
            f"  retained: bead={claim.bead.get('id', '')} claim={claim.disposition} "
            f"worktree={claim.worktree}",
            err=True,
        )
        runtime.notice(f"  status: bh work issue {claim.bead.get('id', '')} --json", err=True)
        if target:
            runtime.notice(
                f"  attach: bh plugin herdr attach {target} --session {_active_session().name}",
                err=True,
            )
        runtime.notice(
            f"  retry: bh plugin herdr launch {claim.bead.get('id', '')} "
            f"--session {_active_session().name}",
            err=True,
        )
    raise runtime.Stop(1)


def _launch_warm(target: str) -> tuple[bool, str]:
    """Warm one newly-created target using spawn's established read-back proof."""
    prompt = _command(
        "agent",
        "prompt",
        target,
        f"Reply with exactly {_WARMUP_TOKEN}.",
        "--wait",
        "--timeout",
        "60000",
    )
    if prompt is None or prompt.returncode != 0:
        return False, f"agent warm-up: {_output(prompt) or 'server unavailable'}"
    read = _command("agent", "read", target, "--source", "visible", "--lines", "80")
    if read is None or read.returncode != 0:
        return False, f"agent read: {_output(read) or 'server unavailable'}"
    visible = _output(read)
    if _WARMUP_TOKEN in visible:
        return True, ""
    dismiss = _command("agent", "send-keys", target, "esc")
    if dismiss is None or dismiss.returncode != 0:
        return False, f"agent warm-up dismiss: {_output(dismiss) or 'server unavailable'}"
    retry = _command(
        "agent",
        "prompt",
        target,
        f"Reply with exactly {_WARMUP_TOKEN}.",
        "--wait",
        "--timeout",
        "60000",
    )
    if retry is None or retry.returncode != 0:
        return False, f"agent warm-up retry: {_output(retry) or 'server unavailable'}"
    read = _command("agent", "read", target, "--source", "visible", "--lines", "80")
    if read is None or read.returncode != 0:
        return False, f"agent read: {_output(read) or 'server unavailable'}"
    if _WARMUP_TOKEN not in _output(read):
        return False, "warm-up did not reach an idle agent prompt"
    return True, ""


def _launch_kind(explicit: str | None, cfg, entry) -> str:
    """Resolve launch kind with stage-labelled failures and no external mutation."""
    kinds = supported_kinds()
    if not kinds:
        _launch_fail(
            "kind",
            "could not discover supported kinds; run `herdr agent start --help`",
        )
    configured = config.herdr_kind(cfg, entry)
    if explicit is not None:
        candidate, remedy = explicit, "pass a supported --kind value"
    elif configured is not None:
        candidate, remedy = configured, "change herdr.kind or pass --kind"
    else:
        harness = config.harness_name(cfg, entry)
        if harness in kinds:
            return harness
        if "claude" in kinds:
            return "claude"
        _launch_fail(
            "kind",
            f"no deterministic default; supported kinds: {', '.join(kinds)}; "
            "pass --kind KIND or configure herdr.kind",
        )
    if candidate not in kinds:
        _launch_fail(
            "kind",
            f"unsupported kind {candidate!r}; supported kinds: {', '.join(kinds)}; {remedy}",
        )
    return candidate


def _launch_lease(cfg, entry: dict, hive: str, adopt_expired: bool) -> None:
    """Apply launch's explicit, never-forced host-lease policy before claiming."""
    state = guard.primary_state(hive, cfg=cfg, entry=entry)
    if state is None:
        return
    _prefix, this_host, lease = state
    if lease.held_by(this_host):
        return
    if not lease.is_expired():
        _launch_fail(
            "lease",
            f"active foreign host lease: {lease.describe()}; ask its holder to release it or "
            f"use the separate dangerous `bh host lease adopt {hive} --force` operation",
        )
    if not adopt_expired:
        _launch_fail(
            "lease",
            f"host lease is {lease.describe()}; retry with --adopt-expired to use the normal "
            "non-forced adoption path",
        )
    try:
        _adopt_expired_lease(cfg, entry)
    except Exception as exc:  # noqa: BLE001 - primitive has several typed refusal classes
        _launch_fail("lease", f"non-forced adoption failed: {exc}")


def _adopt_expired_lease(cfg, entry: dict):
    """Invoke the normal fence-then-lease adoption core without a force escape hatch."""
    hq_dir = config.hq_dir()
    host_id = host.host_id()
    if config.fleet_sql_selected():
        plane = hq_control_plane.control_plane(hq_dir)
        status = plane.authority_status()
        if not status.get("authority_ready"):
            raise RuntimeError("AUTHORITY_NOT_READY: SQL runtime binding unavailable")
        manifest = plane.load_host_manifest(host_id)
    else:
        git_probe = run.run(
            ["git", "-C", str(hq_dir), "rev-parse", "--git-dir"], check=False, capture=True
        )
        if git_probe.returncode != 0:
            raise RuntimeError(
                f"no Factory HQ clone at {hq_dir}; run `bh hq init` or `bh hq clone` first"
            )
        manifest = hosts.load(hq_dir, host_id)
    ttl = host_lease.ttl_for_role(manifest.role, config.host_lease_ttl(cfg))
    return host_adopt.adopt(
        prefix=str(entry["prefix"]),
        hive_remote="origin",
        hq_remote="origin",
        hive_cwd=registry.hive_dir(entry),
        hq_cwd=hq_dir,
        host_id=host_id,
        label=manifest.label,
        ttl=ttl,
        force=False,
    )


@_session_scoped
def _launch_cmd(
    bead: str | None,
    hive: str,
    kind: str | None,
    session: str | None,
    as_: str,
    adopt_expired: bool,
    direction: str,
    focus: bool,
    as_json: bool,
    profile_json: str | None,
    recover_after_pane: str | None,
    session_checkout: Path | None,
) -> None:
    """Launch the one-argument happy path.

    Example: ``bh plugin herdr launch nvhack-lvxi --json``

    The command performs read-only Herdr preflight first, then uses native ``bh work claim``
    ownership to provision the managed worktree. Herdr never creates or removes a worktree.
    Integration installation is explicit (``bh plugin herdr integrate KIND``), session selection
    never falls back to another live session, and an active foreign host lease is never seized.
    ``spawn`` remains the low-level command for callers
    that intentionally prepared the claim and worktree themselves.
    """
    from pydantic import ValidationError

    # Import the lifecycle facade only when launch is actually invoked. The optional plugin is
    # statically reachable from public publish/export code through the plugin registry; making
    # the broad work facade a module dependency would falsely widen that read-only boundary to
    # work's aggregate intake modules even though publishing can never execute this command.
    exact_profile = None
    launch_receipt_env = None
    if recover_after_pane is not None and profile_json is None:
        _launch_fail("profile", "--recover-after-pane requires --profile-json")
    if profile_json is not None:
        try:
            exact_profile = HerdrAgentLaunchProfile.model_validate_json(profile_json)
            resolved_profile, _ = resolve_herdr_launch_profile(exact_profile)
        except (TypeError, ValueError, ValidationError) as exc:
            _launch_fail("profile", f"invalid HerdrAgentLaunchProfile: {exc}")
        if resolved_profile.managed_bead:
            if not bead or resolved_profile.bead != bead:
                _launch_fail("profile", "launch bead must equal the exact managed profile bead")
            if session_checkout is not None:
                _launch_fail("profile", "managed bead launch cannot use --session-checkout")
        elif exact_profile.launch_target == "planner_session":
            if bead is not None:
                _launch_fail("profile", "planner_session is beadless; omit BEAD_ID")
            if session_checkout is None:
                _launch_fail("profile", "planner_session requires --session-checkout")
        if exact_profile.herdr_session != _active_session().name:
            _launch_fail("profile", "profile belongs to a different selected Herdr session")
        if exact_profile.pane_create is not None:
            direction = exact_profile.pane_create.direction
            focus = exact_profile.pane_create.focus
        launch_receipt_env = AgentLaunchReceipt.from_resolved(resolved_profile).model_dump_json()

    if direction not in {"right", "down"}:
        _launch_fail("input", "--direction must be `right` or `down`")
    if not _has_cli():
        _launch_fail("cli", "herdr CLI is not on PATH; install Herdr and retry")

    cfg = config.load()
    if exact_profile is not None and exact_profile.launch_target == "planner_session":
        if not hive:
            _launch_fail("checkout", "planner_session requires an explicit --hive")
        try:
            planner_entry = registry.resolve_hive(cfg, hive)
        except runtime.Stop:
            _launch_fail("checkout", f"hive {hive!r} is not registered")
        resolution = registry.BeadHiveResolution("", planner_entry)
    else:
        if not bead:
            _launch_fail("bead", "BEAD_ID is required unless launching planner_session")
        resolution = registry.resolve_bead_hive(cfg, bead, hive=hive)
    if resolution.ambiguous:
        candidates = ", ".join(_hive_id(entry) for entry in resolution.candidates)
        _launch_fail(
            "bead",
            f"bead {bead!r} is ambiguous across {candidates}; retry with --hive HIVE",
        )
    if not resolution.found or resolution.entry is None:
        suffix = f" in hive {hive!r}" if hive else ""
        _launch_fail(
            "bead", f"bead {bead!r} not found{suffix}; run `bh hive list` and verify the ID"
        )
    entry = resolution.entry
    resolved_hive = _hive_id(entry)
    resolved_kind = _launch_kind(kind, cfg, entry)
    planner_checkout: Path | None = None
    if exact_profile is not None and exact_profile.launch_target == "planner_session":
        assert session_checkout is not None
        planner_checkout = session_checkout.resolve()
        if not planner_checkout.is_dir():
            _launch_fail("checkout", "planner session checkout does not exist")
        top = run.run(
            ["git", "-C", str(planner_checkout), "rev-parse", "--show-toplevel"],
            check=False,
            capture=True,
        )
        if top.returncode != 0 or Path(str(top.stdout).strip()).resolve() != planner_checkout:
            _launch_fail("checkout", "planner session checkout is not its exact git top-level")
    if exact_profile is not None and resolved_kind != exact_profile.harness:
        _launch_fail("profile", "resolved Herdr kind conflicts with profile harness")
    integrated, integration_detail = _integration_ready(resolved_kind)
    if not integrated:
        _launch_fail(
            "integration",
            f"Herdr integration for {resolved_kind!r} is missing ({integration_detail}); "
            f"run `bh plugin herdr integrate {resolved_kind}`",
        )
    _snapshot, session_detail = _prepare_selected_session()
    if _snapshot is None:
        _launch_fail(
            "session",
            session_detail,
        )
    if exact_profile is not None and recover_after_pane is not None:
        try:
            exact_profile, resolved_profile = _recover_profile_through_port(
                exact_profile,
                resolved_profile,
                _snapshot,
                recover_after_pane,
                hive_id=resolved_hive,
            )
            validate_herdr_observation(exact_profile, _snapshot)
        except (RuntimeError, ValueError) as exc:
            _launch_fail("recovery", str(exc))
        direction = exact_profile.pane_create.direction
        focus = exact_profile.pane_create.focus
        launch_receipt_env = AgentLaunchReceipt.from_resolved(resolved_profile).model_dump_json()
    if exact_profile is not None:
        try:
            validate_herdr_observation(exact_profile, _snapshot)
        except ValueError as exc:
            _launch_fail("profile", str(exc))

    # This is the last authoritative exact-target fence before *any* lifecycle
    # lease, native claim, or Herdr mutation.  The earlier snapshot is preflight
    # only: a concurrent winner may advance the Space while hive discovery and
    # integration checks run.
    if exact_profile is not None:
        latest = _session_snapshot()
        try:
            if latest is None:
                raise ValueError("selected Herdr session became unavailable")
            validate_herdr_observation(exact_profile, latest)
        except ValueError as exc:
            _launch_fail("profile", str(exc))

    work.work_intake.load_hooks(cfg)  # before any write (bh-iqqfuu)
    _launch_lease(cfg, entry, resolved_hive, adopt_expired)
    try:
        if exact_profile is not None and exact_profile.launch_target == "planner_session":
            assert planner_checkout is not None
            claim = work.ClaimResult(
                entry=entry,
                main=planner_checkout,
                bead={},
                actor=as_ or "planner",
                disposition="reattached",
                worktree=planner_checkout,
                identity={},
            )
        elif exact_profile is not None and exact_profile.launch_target == "dispatcher_epic":
            assert bead is not None
            work.start(bead, as_, resolved_hive)
            _entry, main, target_path, branch = worktree.locate(
                cfg, resolved_hive, bead, kind="epic"
            )
            claim = work.ClaimResult(
                entry=entry,
                main=main,
                bead=bd.show(bead, main) or {},
                actor=as_,
                disposition="claimed",
                worktree=target_path,
                identity={},
                branch=branch,
            )
        else:
            assert bead is not None
            claim = work._claim_single_bead(cfg, resolved_hive, bead, as_)
    except Exception as exc:  # noqa: BLE001 - lifecycle core maps typed refusals to Typer exits
        detail = "native Beadhive lifecycle refused the launch target"
        if not isinstance(exc, runtime.Stop) and str(exc):
            detail = str(exc)
        _launch_fail("claim", f"{detail}; inspect the exact lifecycle target")

    target_identity = (
        f"{bead or exact_profile.session_checkout_id}-{exact_profile.launch_id}"
        if exact_profile and exact_profile.launch_id
        else (bead or exact_profile.session_checkout_id)
    )
    assert target_identity is not None
    target = _launch_target(target_identity)
    try:
        existing = _strict_live_target(target, resolved_hive, claim.worktree)
    except RuntimeError as exc:
        _launch_fail("reuse", str(exc), claim=claim, target=target)
    if exact_profile is not None and exact_profile.pane_id is not None:
        if existing is None or existing != (exact_profile.space_id, exact_profile.pane_id):
            _launch_fail(
                "reuse",
                "exact profile pane does not contain the correlated live agent",
                claim=claim,
            )
    if existing is not None and exact_profile is not None:
        try:
            _validate_managed_generation(target, exact_profile, resolved_profile)
        except RuntimeError as exc:
            _launch_fail("reuse", str(exc), claim=claim, target=target)
    action = "reuse" if existing is not None else "allocate"
    generation = exact_profile.generation if exact_profile is not None else 1
    lifecycle_launch_id = (
        exact_profile.launch_id
        if exact_profile is not None and exact_profile.launch_id is not None
        else f"legacy:{target}"
    )
    lifecycle_operation_id = (
        exact_profile.operation_id
        if exact_profile is not None and exact_profile.operation_id is not None
        else f"launch:{target}:{generation}"
    )
    profile = exact_profile or AgentLaunchProfile(
        managed_bead=True,
        bead=bead,
        initial_seat="developer",
        harness=resolved_kind,
    )
    binding_kind = "managed_bead"
    if exact_profile is not None and exact_profile.launch_target == "dispatcher_epic":
        binding_kind = "epic_container"
    elif exact_profile is not None and exact_profile.launch_target == "planner_session":
        binding_kind = "shared_checkout"
    workspace_target = WorkspaceTargetV1(
        hive_id=resolved_hive,
        binding_kind=binding_kind,
        requested_bead=bead,
        epic_id=bead if binding_kind == "epic_container" else None,
    )
    workspace_binding = WorkspaceBindingV1(
        **workspace_target.model_dump(exclude={"type", "version"}),
        branch=getattr(claim, "branch", None) or f"herdr/{target}",
        worktree_id=f"sha256:{hashlib.sha256(str(claim.worktree).encode()).hexdigest()}",
    )
    provider_result: list[_LaunchResult] = []

    def commit_effect(command: HerdrCommitCommand):
        result = _launch_provider_effect(
            existing=existing,
            exact_profile=exact_profile,
            resolved_profile=resolved_profile if exact_profile is not None else None,
            resolved_hive=resolved_hive,
            bead=bead,
            resolved_kind=resolved_kind,
            claim=claim,
            target=target,
            direction=direction,
            focus=focus,
            launch_receipt_env=launch_receipt_env,
            lifecycle_launch_id=lifecycle_launch_id,
            lifecycle_operation_id=lifecycle_operation_id,
            generation=generation,
        )
        provider_result.append(result)
        return HerdrResult.ok(
            HerdrCommitEvidence(
                command.launch_id,
                command.operation_id,
                command.target,
                result.pane,
                command.generation,
                "created" if result.disposition == "created" else "reused",
                _active_session().name,
                result.workspace,
                _snapshot.get("revision") if isinstance(_snapshot.get("revision"), str) else None,
                True,
            )
        )

    def observe_effect(receipt: LaunchReceiptV1):
        allocation = provider_result[0].pane if provider_result else receipt.allocation_id
        return HerdrResult.ok(
            HerdrObservationEvidence(
                receipt.launch_id,
                allocation,
                receipt.generation,
                "live",
            )
        )

    lifecycle_runtime = production_runtime(commit=commit_effect, observe=observe_effect)
    committed = _commit_provider_action(
        profile=profile,
        target=workspace_target,
        binding=workspace_binding,
        runtime=lifecycle_runtime,
        provider_target=target,
        generation=generation,
        action=action,
        launch_id=lifecycle_launch_id,
        operation_id=lifecycle_operation_id,
    )
    if committed.receipt is None or not provider_result:
        _launch_fail(
            "provider",
            committed.adapter_result.error_code or "typed Herdr provider commit failed",
            claim=claim,
            target=target,
        )
    ObserveLaunchService(_agent_session()).execute(ObserveLaunchRequest(receipt=committed.receipt))
    result = provider_result[0]

    payload = result.payload()
    if exact_profile is not None:
        post_operation = _session_snapshot()
        try:
            if post_operation is None:
                raise ValueError("selected Herdr session became unavailable")
            payload["agent_launch_receipt"] = build_herdr_launch_receipt(
                resolved_profile,
                exact_profile,
                pane_id=result.pane,
                agent_target=result.target,
                observation=post_operation,
                worktree=claim.worktree,
            ).model_dump(mode="json")
        except ValueError as exc:
            if result.disposition == "created":
                _close_pane(result.pane)
            if claim.disposition == "claimed":
                work._release_claim(claim.main, bead, claim.actor, detail=str(exc))
            _launch_fail("result", str(exc))
    if as_json:
        runtime.emit_payload(payload)
        return
    runtime.notice(
        "herdr ready "
        + " ".join(
            f"{key}={payload[key]}"
            for key in (
                "disposition",
                "session",
                "hive",
                "bead",
                "kind",
                "worktree",
                "workspace",
                "pane",
                "target",
            )
        )
    )


def supported_kinds() -> list[str]:
    """Discover agent kinds from the installed herdr CLI's own help text.

    Herdr owns this vocabulary and it can change independently of bh, so this
    deliberately does not keep a copied list.  Current clap-style help renders
    the values as ``[possible values: ...]``; accepting the older ``supported
    kinds: ...`` wording keeps the wrapper useful across nearby releases.
    """
    result = _invoke(["herdr", "agent", "start", "--help"])
    if result is None or result.returncode != 0:
        return []

    text = "\n".join(
        str(part or "") for part in (getattr(result, "stdout", ""), getattr(result, "stderr", ""))
    )
    values: list[str] = []
    for match in re.finditer(
        r"(?:possible values|supported (?:agent )?kinds?)\s*:\s*([^\n]+)",
        text,
        flags=re.IGNORECASE,
    ):
        values.extend(re.findall(r"[A-Za-z][A-Za-z0-9_-]*", match.group(1)))

    ignored = {"and", "or"}
    return list(dict.fromkeys(value for value in values if value.lower() not in ignored))


def _resolve_kind(explicit: str | None, cfg, entry) -> str:
    """Resolve a Herdr kind without allowing host-dependent guesswork.

    Configuration is intentionally open-ended because Herdr releases kinds
    independently.  Its discovered list is checked here, at the launch
    boundary, rather than during config validation or integration install.
    """
    kinds = supported_kinds()
    if not kinds:
        runtime.notice(
            "herdr: could not determine supported agent kinds from 'herdr agent start --help'",
            err=True,
        )
        raise runtime.Stop(1)

    configured = config.herdr_kind(cfg, entry)
    if explicit is not None:
        candidate, remedy = explicit, "choose a supported --kind value"
    elif configured is not None:
        candidate, remedy = configured, "change herdr.kind or pass --kind"
    else:
        harness = config.harness_name(cfg, entry)
        if harness in kinds:
            return harness
        if "claude" in kinds:
            return "claude"
        runtime.notice(
            "herdr: no deterministic default kind; supported kinds: "
            f"{', '.join(kinds)}; pass --kind KIND or configure herdr.kind",
            err=True,
        )
        raise runtime.Stop(2)

    if candidate not in kinds:
        runtime.notice(
            f"herdr: unsupported agent kind {candidate!r}; supported kinds: {', '.join(kinds)}; "
            f"{remedy}",
            err=True,
        )
        raise runtime.Stop(2)
    return candidate


# ``spawn`` reserves ``bh-<bead-id>``. Since bead ids themselves begin with
# ``bh-``, only the resulting ``bh-bh-*`` values are claimed. Full matching
# keeps names such as ``operator-bh-foo`` user-owned.
_BEAD_RE = re.compile(r"^bh-(?P<bead>bh-[A-Za-z0-9]+(?:\.[A-Za-z0-9]+)*)$")
_LEGACY_TARGET_RE = re.compile(r"^bh-(?P<bead>[a-z][A-Za-z0-9-]*(?:\.[A-Za-z0-9]+)*)$")
_LIVE_AGENT_STATES = frozenset({"idle", "working", "blocked"})
_TOKEN_LAUNCH_ID = "bh_launch_id"
_TOKEN_OPERATION_ID = "bh_operation_id"
_TOKEN_GENERATION = "bh_generation"
_TOKEN_LAUNCH_SPEC = "bh_launch_spec_digest"
_TOKEN_SEAT_CONTRACT = "bh_seat_contract_digest"


def _record_pane_id(record: dict) -> str | None:
    """Extract a pane ID without requiring the optional visible pane label."""
    pane = record.get("pane")
    pane_id = record.get("pane_id")
    if isinstance(pane, str):
        pane_id = pane
    elif isinstance(pane, dict):
        pane_id = pane.get("id") or pane.get("pane_id") or pane_id
        nested = pane.get("pane")
        if not pane_id and isinstance(nested, dict):
            pane_id = nested.get("id") or nested.get("pane_id")
    return pane_id if isinstance(pane_id, str) and pane_id.strip() else None


def _agent_records(
    value, *, unique_by_name: bool = True, include_pane_claims: bool = False
) -> list[dict]:
    """Compatibility forwarding facade for provider-neutral record extraction."""
    return agent_records(
        value,
        unique_by_name=unique_by_name,
        include_pane_claims=include_pane_claims,
    )


def _agent_identity(record: dict) -> tuple[str, str | None, str | None, str]:
    """Return name, hive, bead, and lifecycle state from one herdr record."""
    name = str(record.get("name") or record.get("agent_name") or record.get("target"))
    bead_match = _BEAD_RE.search(name)
    bead = bead_match.group("bead") if bead_match else None
    hive = record.get("hive") or record.get("hive_id")
    if not hive:
        workspace = record.get("workspace") or record.get("workspace_label")
        if isinstance(workspace, dict):
            workspace = workspace.get("label") or workspace.get("name")
        if isinstance(workspace, str) and workspace.startswith("bh:"):
            hive = workspace[3:]
    return (
        name,
        str(hive) if hive else None,
        bead,
        str(
            record.get("state")
            or record.get("status")
            or record.get("agent_status")
            or record.get("lifecycle")
            or record.get("lifecycle_state")
        ),
    )


def _looks_like_agent_list(value) -> bool:
    """Recognize a successful (including empty) ``agent list --json`` payload."""
    if isinstance(value, list):
        return not value or all(isinstance(item, dict) for item in value)
    if not isinstance(value, dict):
        return False
    if isinstance(value.get("agents"), list):
        return True
    result = value.get("result")
    return (
        isinstance(result, dict)
        and result.get("type") == "agent_list"
        and isinstance(result.get("agents"), list)
    )


def _read_agents() -> list[dict] | None:
    """Read live agents, falling back to a snapshot when list is unsupported."""
    for argv in (("agent", "list", "--json"), ("agent", "list"), ("api", "snapshot")):
        result = _command(*argv)
        if result is None or result.returncode != 0:
            continue
        data = _decoded(result)
        if isinstance(data, str):
            continue
        records = _agent_records(data)
        if argv[:2] == ("agent", "list") and _looks_like_agent_list(data):
            return records
        if records or argv[-1] == "snapshot":
            return records
    return None


def _owned_live_agent(target: str) -> dict | None:
    """Return an agent only when the current roster proves live bh ownership."""
    snapshot = _session_snapshot()
    if snapshot is None:
        return None
    roster = _roster_payload(snapshot, config.load())
    matches = [agent for agent in roster["agents"] if agent.get("target") == target]
    if len(matches) != 1:
        return None
    agent = matches[0]
    ownership = agent.get("ownership") or {}
    lifecycle = agent.get("lifecycle") or {}
    if ownership.get("state") != "owned":
        return None
    lifecycle_state = str(lifecycle.get("state") or "unknown").lower()
    availability, _reason_code, _reason = operator_actions.agent_action_availability(
        str(ownership.get("state")), lifecycle_state, str(ownership.get("reason") or "")
    )
    if availability != "allowed":
        return None
    return agent


def _owned_live_pane(target: str) -> str | None:
    """Return the pane locator from the same current proof used by roster actions."""
    agent = _owned_live_agent(target)
    if agent is None:
        return None
    pane = agent.get("presentation") or {}
    pane_id = pane.get("pane")
    return str(pane_id) if pane_id else None


def _owned_live_pane_proof(target: str) -> tuple[str, str] | None:
    """Return one exact pane and the atomic pre-close roster revision."""
    snapshot = _session_snapshot()
    if snapshot is None:
        return None
    roster = _roster_payload(snapshot, config.load())
    matches = [agent for agent in roster["agents"] if agent.get("target") == target]
    if len(matches) != 1:
        return None
    agent = matches[0]
    ownership = agent.get("ownership") or {}
    lifecycle = agent.get("lifecycle") or {}
    lifecycle_state = str(lifecycle.get("state") or "unknown").lower()
    availability, _reason_code, _reason = operator_actions.agent_action_availability(
        str(ownership.get("state")), lifecycle_state, str(ownership.get("reason") or "")
    )
    presentation = agent.get("presentation") or {}
    pane = presentation.get("pane")
    revision = roster.get("revision")
    if (
        ownership.get("state") != "owned"
        or availability != "allowed"
        or not isinstance(pane, str)
        or not pane
        or not isinstance(revision, str)
        or not revision
    ):
        return None
    return pane, revision


@dataclass(frozen=True)
class _SpawnTargetProof:
    """Exact current roster proof captured immediately before spawn reports success."""

    workspace: str
    pane: str
    lifecycle_state: str
    source_revision: str


def _spawn_target_proof(
    target: str, expected_workspace: str, expected_pane: str
) -> _SpawnTargetProof:
    """Require the exact spawned target to be idle and dispatch-advertised now.

    A warm-up transcript is historical evidence: the agent can become blocked or terminal between
    the read and the receipt. This final atomic roster read is the same ownership/action evidence
    used by ``dispatch`` and prevents a successful spawn receipt for an unusable pane.
    """
    snapshot = _session_snapshot()
    if snapshot is None:
        raise _SpawnReadinessError("the selected Herdr session became unavailable")
    roster = _roster_payload(snapshot, config.load())
    matches = [agent for agent in roster["agents"] if agent.get("target") == target]
    if len(matches) != 1:
        qualifier = "missing" if not matches else f"ambiguous ({len(matches)} records)"
        raise _SpawnReadinessError(f"target {target!r} is {qualifier} in the current roster")
    agent = matches[0]
    lifecycle = agent.get("lifecycle") or {}
    state = str(lifecycle.get("state") or "unknown").lower()
    presentation = agent.get("presentation") or {}
    pane = presentation.get("pane")
    workspace = presentation.get("workspace")
    if workspace != expected_workspace:
        raise _SpawnReadinessError(
            f"target {target!r} moved from workspace {expected_workspace!r} to {workspace!r}",
            lifecycle_state=state,
        )
    if pane != expected_pane:
        raise _SpawnReadinessError(
            f"target {target!r} moved from created pane {expected_pane!r} to {pane!r}",
            lifecycle_state=state,
        )
    if state != "idle":
        raise _SpawnReadinessError(
            f"target {target!r} startup settled in lifecycle state {state!r}, not idle",
            lifecycle_state=state,
        )
    ownership = agent.get("ownership") or {}
    actions = {item.get("id"): item for item in agent.get("advertised_actions") or []}
    dispatch = actions.get("agent.dispatch") or {}
    if ownership.get("state") != "owned" or dispatch.get("availability") != "allowed":
        reason = dispatch.get("reason") or ownership.get("reason") or "ownership is not current"
        raise _SpawnReadinessError(
            f"target {target!r} is not dispatchable: {reason}", lifecycle_state=state
        )
    revision = roster.get("revision")
    if not isinstance(revision, str) or not revision:
        raise _SpawnReadinessError(
            f"target {target!r} has no current roster revision", lifecycle_state=state
        )
    return _SpawnTargetProof(workspace, expected_pane, state, revision)


@dataclass(frozen=True)
class _ReceiptReapProof:
    """Current proof for an exact pane carried by a prior spawn receipt."""

    disposition: str
    source_revision: str
    lifecycle_state: str


def _receipt_reap_proof(target: str, expected_pane: str) -> _ReceiptReapProof | None:
    """Authorize receipt-bound cleanup without relaxing ordinary live ownership.

    Terminal agents are deliberately stale for dispatch. They remain safe to clean only when
    explicit plugin metadata, the exact target, and the exact receipt pane still agree. If both
    identities are absent, cleanup is an idempotent no-op. Any partial or foreign match refuses.
    """
    snapshot = _session_snapshot()
    if snapshot is None:
        return None
    roster = _roster_payload(snapshot, config.load())
    revision = roster.get("revision")
    if not isinstance(revision, str) or not revision:
        return None
    agents = roster.get("agents") or []
    target_matches = [agent for agent in agents if agent.get("target") == target]
    pane_matches = [
        agent for agent in agents if (agent.get("presentation") or {}).get("pane") == expected_pane
    ]
    raw_panes = {
        str(item.get("pane_id") or item.get("id"))
        for item in snapshot.get("panes", [])
        if isinstance(item, dict) and (item.get("pane_id") or item.get("id"))
    }
    if not target_matches and not pane_matches and expected_pane not in raw_panes:
        return _ReceiptReapProof("already_reaped", revision, "absent")
    if (
        len(target_matches) != 1
        or len(pane_matches) != 1
        or target_matches[0] is not pane_matches[0]
    ):
        return None
    agent = target_matches[0]
    ownership = agent.get("ownership") or {}
    lifecycle = agent.get("lifecycle") or {}
    state = str(lifecycle.get("state") or "unknown").lower()
    marker = ownership.get("marker")
    association = ownership.get("association")
    worktree_state = (agent.get("worktree") or {}).get("state")
    currently_owned = ownership.get("state") == "owned" and state in _LIVE_AGENT_STATES
    terminal_owned = (
        state not in _LIVE_AGENT_STATES
        and state != "unknown"
        and marker == _OWNERSHIP_MARKER
        and association == "metadata"
        and worktree_state == "available"
        and ownership.get("reason") == f"Herdr lifecycle state is {state}"
    )
    if not currently_owned and not terminal_owned:
        return None
    return _ReceiptReapProof("present", revision, state)


def _generation_reap_matches(
    target: str, pane: str, generation: int, launch_spec_digest: str
) -> bool:
    """Authorize cleanup only for the exact live generation recorded in Herdr metadata."""

    snapshot = _session_snapshot()
    if snapshot is None:
        return False
    matches = [
        record
        for record in _snapshot_agent_records(snapshot)
        if _agent_identity(record)[0] == target and _record_pane_id(record) == pane
    ]
    if len(matches) != 1:
        return False
    return validate_generation(
        _metadata_tokens(matches[0]),
        {
            _TOKEN_GENERATION: str(generation),
            _TOKEN_LAUNCH_SPEC: launch_spec_digest,
        },
    ).is_ok


def _add_cmd(
    local: Path | None,
    managed_ref: str,
    yes: bool,
    dry_run: bool,
    as_json: bool,
    operation_id: str,
) -> None:
    """Converge one explicit package source without changing agent-hook integrations."""
    try:
        op_id = _operation_id(operation_id)
    except ValueError as exc:
        if as_json:
            _lifecycle_failure(
                "register",
                operation_id="invalid",
                code="invalid_operation_id",
                message=str(exc),
                subsystem="beadhive",
                exit_code=2,
            )
        raise runtime.InvalidInput(str(exc), param_hint="--operation-id") from exc
    try:
        result = _converge_package(local=local, managed_ref=managed_ref, yes=yes, dry_run=dry_run)
    except _RegistrationError as exc:
        if as_json:
            _lifecycle_failure(
                "register",
                operation_id=op_id,
                code=exc.code,
                message=str(exc),
                subsystem="herdr" if exc.code != "source_selection_invalid" else "beadhive",
                disposition="refused",
                exit_code=exc.exit_code,
                package={"plugin_id": _PACKAGE_ID},
            )
        runtime.notice(f"✗ herdr package registration refused [{exc.code}]: {exc}", err=True)
        raise runtime.Stop(exc.exit_code) from exc

    if as_json:
        _emit_lifecycle(
            "register",
            str(result["disposition"]),
            operation_id=op_id,
            capabilities=["status", "add", "integrate"],
            package=result,
        )
        return
    source = (
        f"local path={result['path']}"
        if result["source"] == "local"
        else f"managed repository={result['repository']} ref={result['ref']}"
    )
    prefix = "DRY-RUN " if dry_run else ""
    runtime.notice(
        f"{prefix}herdr package plugin_id={result['plugin_id']} "
        f"disposition={result['disposition']} source={source}"
    )


@_session_scoped
def _status_cmd(
    session: str | None,
    as_json: bool,
    operation_id: str,
) -> None:
    """A safe one-shot health report for herdr and its per-kind hook integrations."""
    try:
        op_id = _operation_id(operation_id)
    except ValueError as exc:
        if as_json:
            _lifecycle_failure(
                "status",
                operation_id="invalid",
                code="invalid_operation_id",
                message=str(exc),
                subsystem="beadhive",
                exit_code=2,
            )
        raise runtime.InvalidInput(str(exc), param_hint="--operation-id") from exc
    if not _has_cli():
        if as_json:
            _emit_lifecycle(
                "status",
                "unavailable",
                operation_id=op_id,
                capabilities=["status"],
                adapter={"state": "available", "command": "bh plugin herdr"},
                package={"state": "unavailable", "plugin_id": _PACKAGE_ID},
                server={"available": False, "reason": "herdr_cli_unavailable"},
                integrations=[],
                warnings=["Herdr CLI is not on PATH."],
            )
            return
        runtime.notice("bh herdr adapter: available")
        runtime.notice(
            f"herdr package: unavailable plugin_id={_PACKAGE_ID} (Herdr CLI not on PATH)"
        )
        runtime.notice("herdr: server=down (herdr CLI not on PATH)")
        runtime.notice("herdr agent integrations: unavailable")
        return

    package, package_warning = _package_status()
    status = _command("status")
    server_available = status is not None and status.returncode == 0
    integrations = _invoke(["herdr", "integration", "status"])
    integration_rows = []
    if integrations is not None and integrations.returncode == 0:
        for line in _output(integrations).splitlines():
            kind, separator, state = line.partition(":")
            integration_rows.append(
                {"kind": kind.strip(), "state": state.strip()}
                if separator
                else {"kind": line.strip(), "state": "unknown"}
            )
    if as_json:
        capabilities = ["status", "add", "integrate"]
        if server_available:
            capabilities.extend(["ps", "spawn", "dispatch", "watch", "attach", "reap"])
        warnings = []
        if package_warning:
            warnings.append(f"Herdr package registry: {package_warning}")
        if integrations is None or integrations.returncode != 0:
            warnings.append("Herdr integration status is unavailable.")
        _emit_lifecycle(
            "status",
            "available" if server_available else "unavailable",
            operation_id=op_id,
            capabilities=capabilities,
            adapter={"state": "available", "command": "bh plugin herdr"},
            package=package,
            server={"available": server_available, "detail": _output(status)},
            integrations=integration_rows,
            warnings=warnings,
        )
        return
    runtime.notice("bh herdr adapter: available")
    if package["state"] == "registered":
        source = package.get("source") or {}
        if source.get("kind") == "local":
            source_text = f"local path={source.get('path') or 'unknown'}"
        else:
            source_text = (
                f"{source.get('kind') or 'unknown'} "
                f"repository={source.get('repository') or 'unknown'} "
                f"ref={source.get('ref') or 'unknown'}"
            )
        runtime.notice(
            f"herdr package: registered plugin_id={_PACKAGE_ID} source={source_text} "
            f"enabled={str(bool(package.get('enabled'))).lower()}"
        )
    else:
        suffix = f" ({package_warning})" if package_warning else ""
        runtime.notice(f"herdr package: {package['state']} plugin_id={_PACKAGE_ID}{suffix}")
    if status is None or status.returncode != 0:
        runtime.notice("herdr: server=down")
    else:
        runtime.notice("herdr: server=up")
        if output := _output(status):
            runtime.notice(output)
    if integrations is None or integrations.returncode != 0:
        runtime.notice("herdr agent integrations: unavailable")
    else:
        runtime.notice("herdr agent integrations:")
        if output := _output(integrations):
            runtime.notice(output)


@_session_scoped
def _ps_cmd(
    session: str | None,
    as_json: bool,
    operation_id: str,
) -> None:
    """Show live agents without maintaining a bh-side identity table."""
    try:
        op_id = _operation_id(operation_id)
    except ValueError as exc:
        if as_json:
            _lifecycle_failure(
                "ps",
                operation_id="invalid",
                code="invalid_operation_id",
                message=str(exc),
                subsystem="beadhive",
                exit_code=2,
            )
        raise runtime.InvalidInput(str(exc), param_hint="--operation-id") from exc
    if not _has_cli():
        if as_json:
            _emit_lifecycle(
                "ps",
                "unavailable",
                operation_id=op_id,
                capabilities=["status"],
                agents=[],
                warnings=["Herdr CLI is not on PATH."],
            )
            return
        runtime.notice("herdr: server=down (herdr CLI not on PATH)")
        return
    if not server_up():
        if as_json:
            _emit_lifecycle(
                "ps",
                "unavailable",
                operation_id=op_id,
                capabilities=["status"],
                agents=[],
                warnings=["Herdr server is down."],
            )
            return
        runtime.notice("herdr: server=down")
        return
    if as_json:
        snapshot = _session_snapshot()
        if snapshot is None:
            _lifecycle_failure(
                "ps",
                operation_id=op_id,
                code="session_snapshot_unavailable",
                message="The authoritative Herdr session snapshot is unavailable.",
                retryable=True,
            )
        runtime.emit_payload(_roster_payload(snapshot, operation_id=op_id))
        return
    records = _read_agents()
    if records is None:
        if as_json:
            _lifecycle_failure(
                "ps",
                operation_id=op_id,
                code="agent_list_unavailable",
                message="Herdr agent list is unavailable.",
                retryable=True,
            )
        runtime.notice("herdr: agent list unavailable", err=True)
        raise runtime.Stop(1)
    agents = []
    for record in records:
        name, hive, bead, state = _agent_identity(record)
        agents.append({"target": name, "hive": hive, "bead": bead, "state": state})
    runtime.notice("name\thive\tbead\tstate")
    for name, hive, bead, state in (
        (item["target"], item["hive"], item["bead"], item["state"]) for item in agents
    ):
        runtime.notice(f"{name}\t{hive or 'unmanaged'}\t{bead or 'unmanaged'}\t{state}")


def _integrate_cmd(kind: str) -> None:
    """Install one explicitly requested herdr integration without hard-coded kinds."""
    if not _has_cli():
        runtime.notice("herdr: cannot install integration — herdr CLI not on PATH", err=True)
        raise runtime.Stop(1)

    kinds = supported_kinds()
    if not kinds:
        runtime.notice(
            "herdr: could not determine supported agent kinds from 'herdr agent start --help'",
            err=True,
        )
        raise runtime.Stop(1)
    if kind not in kinds:
        runtime.notice(
            f"herdr: unsupported agent kind {kind!r}; supported kinds: {', '.join(kinds)}",
            err=True,
        )
        raise runtime.Stop(2)

    result = _invoke(["herdr", "integration", "install", kind])
    if result is None or result.returncode != 0:
        detail = _output(result) if result is not None else ""
        message = f"herdr: failed to install integration for {kind}"
        runtime.notice(f"{message}: {detail}" if detail else message, err=True)
        raise runtime.Stop(1)

    runtime.notice(f"herdr: integration installed for {kind}")
    if output := _output(result):
        runtime.notice(output)


@_session_scoped
def _attach_cmd(
    target: str,
    session: str | None,
    as_json: bool,
    operation_id: str,
) -> None:
    """Print, but never run, the interactive attach command.

    Attaching transfers an operator's terminal.  Keeping this as a copy/paste
    instruction means a ``bh`` invocation cannot focus or take over their TTY.
    """
    argv = ["herdr", "--session", _active_session().name, "agent", "attach", target]
    if as_json:
        try:
            op_id = _operation_id(operation_id)
        except ValueError as exc:
            _lifecycle_failure(
                "attach",
                operation_id="invalid",
                code="invalid_operation_id",
                message=str(exc),
                subsystem="beadhive",
                exit_code=2,
            )
        _emit_lifecycle(
            "attach",
            "instructions",
            operation_id=op_id,
            target=target,
            capabilities=["attach"],
            attach_argv=argv,
        )
        return
    runtime.notice(shlex.join(argv))


@_session_scoped
def _reap_cmd(
    target: str,
    session: str | None,
    pane: str,
    as_json: bool,
    operation_id: str,
    generation: int | None,
    launch_spec_digest: str,
) -> None:
    """Best-effort close of one live, bh-reserved spawned pane.

    Worktrees remain native-bh resources, and a hive workspace may host several
    bead panes, so neither is removed here.  A missing/ambiguous record is a
    refusal rather than a guess that could close an operator-owned pane.
    """
    try:
        op_id = _operation_id(operation_id)
    except ValueError as exc:
        if as_json:
            _lifecycle_failure(
                "reap",
                operation_id="invalid",
                code="invalid_operation_id",
                message=str(exc),
                subsystem="beadhive",
                exit_code=2,
                target=target,
            )
        raise runtime.InvalidInput(str(exc), param_hint="--operation-id") from exc
    if (generation is None) != (not launch_spec_digest):
        raise runtime.InvalidInput(
            "--generation and --launch-spec-digest must be supplied together"
        )
    if launch_spec_digest and not re.fullmatch(r"sha256:[0-9a-f]{64}", launch_spec_digest):
        raise runtime.InvalidInput("--launch-spec-digest must be an exact sha256 digest")
    if not server_up():
        if as_json:
            _lifecycle_failure(
                "reap",
                operation_id=op_id,
                code="herdr_server_unavailable",
                message="Herdr server is down; start Herdr before reaping an agent.",
                retryable=True,
                target=target,
                retained_resources=[{"kind": "target", "id": target}],
            )
        runtime.notice("✗ herdr: server=down (start herdr before reaping an agent)", err=True)
        raise runtime.Stop(1)
    receipt_proof = _receipt_reap_proof(target, pane) if pane else None
    if receipt_proof is not None and receipt_proof.disposition == "already_reaped":
        if as_json:
            _emit_lifecycle(
                "reap",
                "already_reaped",
                operation_id=op_id,
                target=target,
                pane=pane,
                source_revision=receipt_proof.source_revision,
                capabilities=["status", "ps"],
                resulting_state="absent",
            )
            return
        runtime.notice(f"herdr target={target} already reaped pane={pane}")
        return
    if generation is not None and not _generation_reap_matches(
        target, pane, generation, launch_spec_digest
    ):
        if as_json:
            _lifecycle_failure(
                "reap",
                operation_id=op_id,
                code="stale_generation",
                message="The requested generation does not own the exact live Agent.",
                disposition="refused",
                target=target,
                pane=pane or None,
                retained_resources=[{"kind": "target", "id": target}],
            )
        runtime.notice("✗ herdr: refusing stale or conflicting managed generation", err=True)
        raise runtime.Stop(1)
    proof = (
        (pane, receipt_proof.source_revision)
        if receipt_proof is not None
        else _owned_live_pane_proof(target)
        if not pane
        else None
    )
    if proof is None:
        if as_json:
            _lifecycle_failure(
                "reap",
                operation_id=op_id,
                code="ownership_not_proven",
                message="The target is unmanaged, stale, or ambiguous; no pane was closed.",
                disposition="refused",
                target=target,
                pane=pane or None,
                retained_resources=[
                    {"kind": "target", "id": target},
                    *([{"kind": "pane", "id": pane}] if pane else []),
                ],
            )
        runtime.notice(f"✗ herdr: refusing unmanaged or ambiguous target {target!r}", err=True)
        raise runtime.Stop(1)
    pane, source_revision = proof
    portable = _portable_provider_receipt(
        launch_id=f"reap:{target}",
        operation_id=op_id,
        allocation_id=pane,
        generation=generation or 1,
        target=target,
        source_revision=source_revision,
    )
    torn_down = TeardownLaunchService(_agent_session(), _ActionLedger()).execute(
        TeardownLaunchRequest(receipt=portable, operation_id=op_id)
    )
    if torn_down.disposition not in {"torn_down", "already_absent"}:
        if as_json:
            _lifecycle_failure(
                "reap",
                operation_id=op_id,
                code="pane_close_failed",
                message=torn_down.error_code or "Herdr did not close the proven pane.",
                retryable=True,
                target=target,
                pane=pane,
                retained_resources=[
                    {"kind": "target", "id": target},
                    {"kind": "pane", "id": pane},
                ],
            )
        runtime.notice("✗ herdr: pane close failed", err=True)
        raise runtime.Stop(1)
    if as_json:
        _emit_lifecycle(
            "reap",
            "reaped",
            operation_id=op_id,
            target=target,
            pane=pane,
            source_revision=source_revision,
            capabilities=["status", "ps"],
        )
        return
    runtime.notice(f"herdr target={target} reaped pane={pane}")


@_session_scoped
def _spawn_cmd(
    hive: str,
    bead: str,
    kind: str,
    session: str | None,
    as_json: bool,
    operation_id: str,
) -> None:
    """Create a pane in the exact selected session and prove its first turn is promptable."""
    try:
        op_id = _operation_id(operation_id)
    except ValueError as exc:
        if as_json:
            _lifecycle_failure(
                "spawn",
                operation_id="invalid",
                code="invalid_operation_id",
                message=str(exc),
                subsystem="beadhive",
                exit_code=2,
                hive=hive,
                bead=bead,
            )
        raise runtime.InvalidInput(str(exc), param_hint="--operation-id") from exc
    _snapshot, session_detail = _prepare_selected_session()
    if _snapshot is None:
        if as_json:
            _lifecycle_failure(
                "spawn",
                operation_id=op_id,
                code="herdr_server_unavailable",
                message=session_detail,
                retryable=True,
                hive=hive,
                bead=bead,
            )
        runtime.notice(f"✗ herdr: server=down; session unavailable ({session_detail})", err=True)
        raise runtime.Stop(1)
    pane = ""
    created_pane = False
    proof: _SpawnTargetProof | None = None
    try:
        cfg = config.load()
        entry, cwd = _managed_worktree(hive, bead, cfg)
        canonical_hive = (
            _hive_id(entry) if all(key in entry for key in ("provider", "org", "repo")) else hive
        )
        kind = _resolve_kind(kind, cfg, entry)
        name = _launch_target(bead)
        existing = _strict_live_target(name, canonical_hive, cwd)
        lifecycle_id = f"spawn:{canonical_hive}:{bead}"
        provider_result: list[tuple[str, str, str, _SpawnTargetProof]] = []

        def commit_effect(command: HerdrCommitCommand):
            nonlocal pane, created_pane
            if existing is not None:
                workspace, pane = existing
                local_proof = _spawn_target_proof(name, workspace, pane)
                provider_result.append(("reused", workspace, pane, local_proof))
                return HerdrResult.ok(
                    HerdrCommitEvidence(
                        command.launch_id,
                        command.operation_id,
                        command.target,
                        pane,
                        command.generation,
                        "reused",
                        _active_session().name,
                        workspace,
                        _snapshot.get("revision")
                        if isinstance(_snapshot.get("revision"), str)
                        else None,
                        True,
                    )
                )
            try:
                workspace, root_pane = _workspace(canonical_hive, cwd)
            except HerdrBindingGap as exc:
                runtime.notice(f"✗ herdr {exc}", err=True)
                raise runtime.Stop(1) from None
            split = _command(
                "pane",
                "split",
                "--pane",
                root_pane,
                "--direction",
                "right",
                "--cwd",
                str(cwd),
                "--no-focus",
            )
            _require(split, "pane split")
            pane = _required_id(split, "pane split", "pane", "pane_id", "id")
            created_pane = True
            _require(
                _command("agent", "start", name, "--kind", kind, "--pane", pane),
                "agent start",
            )
            _require(_command("pane", "rename", pane, name), "pane rename")
            _tag_ownership(
                workspace,
                pane,
                canonical_hive,
                bead,
                name,
                launch_tokens={
                    _TOKEN_LAUNCH_ID: lifecycle_id,
                    _TOKEN_OPERATION_ID: op_id,
                    _TOKEN_GENERATION: "1",
                },
            )
            warm, detail = _launch_warm(name)
            if not warm:
                runtime.notice(f"✗ herdr {detail}", err=True)
                raise _SpawnReadinessError(detail, lifecycle_state="unknown")
            local_proof = _spawn_target_proof(name, workspace, pane)
            provider_result.append(("created", workspace, pane, local_proof))
            return HerdrResult.ok(
                HerdrCommitEvidence(
                    command.launch_id,
                    command.operation_id,
                    command.target,
                    pane,
                    command.generation,
                    "created",
                    _active_session().name,
                    workspace,
                    _snapshot.get("revision")
                    if isinstance(_snapshot.get("revision"), str)
                    else None,
                    True,
                )
            )

        def observe_effect(receipt: LaunchReceiptV1):
            allocation = provider_result[0][2] if provider_result else receipt.allocation_id
            return HerdrResult.ok(
                HerdrObservationEvidence(
                    receipt.launch_id,
                    allocation,
                    receipt.generation,
                    "live",
                )
            )

        workspace_target = WorkspaceTargetV1(
            hive_id=canonical_hive,
            binding_kind="managed_bead",
            requested_bead=bead,
        )
        workspace_binding = WorkspaceBindingV1(
            **workspace_target.model_dump(exclude={"type", "version"}),
            branch=f"herdr/{name}",
            worktree_id=f"sha256:{hashlib.sha256(str(cwd).encode()).hexdigest()}",
        )
        profile = AgentLaunchProfile(
            managed_bead=True,
            bead=bead,
            initial_seat="developer",
            harness=kind if kind in {"claude", "codex", "opencode"} else "codex",
        )
        committed = _commit_provider_action(
            profile=profile,
            target=workspace_target,
            binding=workspace_binding,
            runtime=production_runtime(commit=commit_effect, observe=observe_effect),
            provider_target=name,
            generation=1,
            action="reuse" if existing is not None else "allocate",
            launch_id=lifecycle_id,
            operation_id=op_id,
        )
        if committed.receipt is None or not provider_result:
            raise RuntimeError(
                committed.adapter_result.error_code or "typed Herdr provider commit failed"
            )
        ObserveLaunchService(_agent_session()).execute(
            ObserveLaunchRequest(receipt=committed.receipt)
        )
        disposition, workspace, pane, proof = provider_result[0]
    except Exception as exc:
        cleanup_succeeded = False
        cleanup_detail = ""
        if pane and created_pane:
            cleanup = _command("pane", "close", pane)
            cleanup_succeeded = cleanup is not None and cleanup.returncode == 0
            cleanup_detail = _output(cleanup) if cleanup is not None else "Herdr unavailable"
        retained = [{"kind": "worktree", "path": str(locals()["cwd"])}] if "cwd" in locals() else []
        if pane and (not created_pane or not cleanup_succeeded):
            retained.append({"kind": "pane", "id": pane, "target": locals().get("name")})
        if as_json:
            readiness = exc if isinstance(exc, _SpawnReadinessError) else None
            message = (
                str(readiness)
                if readiness is not None
                else "Herdr could not create and warm the requested agent pane."
            )
            _lifecycle_failure(
                "spawn",
                operation_id=op_id,
                code="spawn_not_dispatchable" if readiness is not None else "spawn_failed",
                message=message,
                retryable=False,
                hive=hive,
                bead=bead,
                target=locals().get("name"),
                workspace=locals().get("workspace"),
                pane=pane or None,
                worktree_path=str(locals()["cwd"]) if "cwd" in locals() else None,
                retained_resources=retained,
                resulting_state=(readiness.lifecycle_state if readiness is not None else "unknown"),
                cleanup={
                    "attempted": bool(pane and created_pane),
                    "succeeded": cleanup_succeeded,
                    "detail": cleanup_detail,
                },
            )
        if pane and created_pane and not cleanup_succeeded:
            runtime.notice(f"  retained: pane={pane} target={locals().get('name')}", err=True)
        raise
    if as_json:
        _emit_lifecycle(
            "spawn",
            disposition,
            operation_id=op_id,
            hive=hive,
            bead=bead,
            target=name,
            workspace=workspace,
            pane=pane,
            worktree_path=str(cwd),
            capabilities=["dispatch", "watch", "attach", "reap"],
            kind=kind,
            source_revision=proof.source_revision if proof is not None else None,
            lifecycle_state=proof.lifecycle_state if proof is not None else "unknown",
        )
        return
    runtime.notice(f"herdr target={name} pane={pane} workspace={workspace} bead={bead}")


@_session_scoped
def _dispatch_cmd(
    target: str,
    prompt: str | None,
    from_stdin: bool,
    prompt_file: str,
    session: str | None,
    as_json: bool,
    operation_id: str,
) -> None:
    """Deliver a prompt only when a before/after pane read proves a new real turn.

    Herdr's ``--wait`` observes a lifecycle transition, which can report ``done``
    even when first-run UI consumed the prompt.  A post-dispatch substring check
    alone is not evidence: the same text could be from an older turn.  Capture
    the pane first, then require the requested text to occur more often after the
    dispatch.  This preserves the exact user prompt while making the proof turn-
    specific, including when the user deliberately repeats a prompt.
    """
    try:
        op_id = _operation_id(operation_id)
    except ValueError as exc:
        if as_json:
            _lifecycle_failure(
                "dispatch",
                operation_id="invalid",
                code="invalid_operation_id",
                message=str(exc),
                subsystem="beadhive",
                exit_code=2,
                target=target,
            )
        raise runtime.InvalidInput(str(exc), param_hint="--operation-id") from exc
    try:
        prompt_text, input_source, safe_transport = _prompt_input(
            prompt, from_stdin=from_stdin, prompt_file=prompt_file
        )
    except ValueError as exc:
        if as_json:
            _lifecycle_failure(
                "dispatch",
                operation_id=op_id,
                code="invalid_prompt_input",
                message=str(exc),
                subsystem="beadhive",
                exit_code=2,
                target=target,
            )
        raise runtime.InvalidInput(str(exc)) from exc
    if not server_up():
        if as_json:
            _lifecycle_failure(
                "dispatch",
                operation_id=op_id,
                code="herdr_server_unavailable",
                message="Herdr server is down or its integration is unavailable.",
                retryable=True,
                target=target,
            )
        runtime.notice(
            "✗ herdr: server=down (start herdr and install its agent integration)", err=True
        )
        raise runtime.Stop(1)
    if _owned_live_agent(target) is None:
        if as_json:
            _lifecycle_failure(
                "dispatch",
                operation_id=op_id,
                code="ownership_not_proven",
                message="The target is unmanaged, stale, or ambiguous; no prompt was sent.",
                disposition="refused",
                target=target,
            )
        runtime.notice(f"✗ herdr: refusing unmanaged or ambiguous target {target!r}", err=True)
        raise runtime.Stop(1)
    pre_read = _command("agent", "read", target, "--source", "visible", "--lines", "80")
    if pre_read is None or pre_read.returncode != 0:
        if as_json:
            _lifecycle_failure(
                "dispatch",
                operation_id=op_id,
                code="dispatch_pre_read_failed",
                message=_output(pre_read) or "Herdr could not read the target before dispatch.",
                retryable=True,
                target=target,
            )
        _require(pre_read, "agent dispatch pre-read")
    before = _output(pre_read)
    if safe_transport:
        dispatched = _prompt_over_socket(target, prompt_text)
    else:
        # Compatibility only. The safe stdin/file forms above avoid putting text in child argv.
        dispatched = _command(
            "agent", "prompt", target, prompt_text, "--wait", "--timeout", "60000"
        )
    if dispatched is None or dispatched.returncode != 0:
        if as_json:
            detail = (_output(dispatched) or "Herdr refused the agent prompt.").replace(
                prompt_text, "[redacted]"
            )
            code = (
                "dispatch_timeout"
                if getattr(dispatched, "returncode", None) == 124
                else "dispatch_failed"
            )
            _lifecycle_failure(
                "dispatch",
                operation_id=op_id,
                code=code,
                message=detail,
                retryable=False,
                target=target,
                input_source=input_source,
            )
        _require(dispatched, "agent dispatch")
    post_read = _command("agent", "read", target, "--source", "visible", "--lines", "80")
    if post_read is None or post_read.returncode != 0:
        if as_json:
            _lifecycle_failure(
                "dispatch",
                operation_id=op_id,
                code="dispatch_readback_failed",
                message=_output(post_read) or "Herdr could not verify the target after dispatch.",
                retryable=False,
                target=target,
                input_source=input_source,
            )
        _require(post_read, "agent dispatch read-back")
    visible = _output(post_read)
    # The local socket's successful structured response is the delivery proof for safe input.
    # A full prompt can be far larger than Herdr's bounded visible-pane readback, so requiring
    # the entire body to reappear there would turn successful large dispatches into refusals.
    # Legacy argv transport has no such protocol acknowledgement and retains the stricter
    # before/after visible-turn proof.
    if not safe_transport and visible.count(prompt_text) <= before.count(prompt_text):
        if as_json:
            _lifecycle_failure(
                "dispatch",
                operation_id=op_id,
                code="dispatch_unverified",
                message="The prompt was not proven in a new real agent turn.",
                retryable=False,
                disposition="refused",
                target=target,
                input_source=input_source,
            )
        runtime.notice(
            "✗ herdr dispatch did not reach a new real agent turn; prompt was absent from new pane content",
            err=True,
        )
        raise runtime.Stop(1)
    if as_json:
        warnings = [] if safe_transport else ["Legacy positional prompt transport was used."]
        _emit_lifecycle(
            "dispatch",
            "dispatched",
            operation_id=op_id,
            target=target,
            capabilities=["watch", "attach", "dispatch"],
            warnings=warnings,
            input_source=input_source,
            delivery_verified=True,
        )
        return
    runtime.notice(f"herdr dispatched target={target}")


@_session_scoped
def _watch_cmd(
    target: str,
    session: str | None,
    timeout: float | None,
    as_json: bool,
    operation_id: str,
) -> None:
    """Wait for TARGET's blocked/settled state without polling from bh.

    Herdr owns lifecycle state and its ``agent wait`` command is the source of truth.  The
    wrapper only fences availability and translates bh's seconds-oriented timeout option to
    herdr's millisecond argument; a timed-out wait is reported as a normal command failure.
    """
    try:
        op_id = _operation_id(operation_id)
    except ValueError as exc:
        if as_json:
            _lifecycle_failure(
                "watch",
                operation_id="invalid",
                code="invalid_operation_id",
                message=str(exc),
                subsystem="beadhive",
                exit_code=2,
                target=target,
            )
        raise runtime.InvalidInput(str(exc), param_hint="--operation-id") from exc
    if not _has_cli():
        if as_json:
            _lifecycle_failure(
                "watch",
                operation_id=op_id,
                code="herdr_cli_unavailable",
                message="Herdr CLI is not on PATH.",
                target=target,
            )
        runtime.notice("✗ herdr: cannot watch — herdr CLI not on PATH", err=True)
        raise runtime.Stop(1)
    if not server_up():
        if as_json:
            _lifecycle_failure(
                "watch",
                operation_id=op_id,
                code="herdr_server_unavailable",
                message="Herdr server is down; start Herdr before watching an agent.",
                retryable=True,
                target=target,
            )
        runtime.notice("✗ herdr: server=down (start herdr before watching an agent)", err=True)
        raise runtime.Stop(1)

    wait_args = ["agent", "wait", target, "--until", "blocked"]
    if timeout is not None:
        wait_args.extend(["--timeout", str(int(timeout * 1000))])
    waited = _command(*wait_args, timeout=timeout)
    if waited is None or waited.returncode != 0:
        if as_json:
            timed_out = getattr(waited, "returncode", None) == 124
            _lifecycle_failure(
                "watch",
                operation_id=op_id,
                code="watch_timeout" if timed_out else "watch_failed",
                message=_output(waited) or "Herdr agent wait failed.",
                retryable=True,
                disposition="timed_out" if timed_out else "failed",
                target=target,
            )
        _require(waited, "agent wait")
    output = _output(waited)
    if as_json:
        decoded = _decoded(waited)
        state = None
        if isinstance(decoded, dict):
            data = _result_payload(decoded)
            state = _string_field(data, "agent_status", "status", "state")
        if state is None:
            match = re.search(r"(?:agent_)?status\s*[:=]\s*([A-Za-z_-]+)", output)
            state = match.group(1) if match else None
        _emit_lifecycle(
            "watch",
            "settled",
            operation_id=op_id,
            target=target,
            capabilities=["watch", "attach", "dispatch"],
            resulting_state=state,
        )
        return
    if output:
        runtime.notice(output)
    else:
        runtime.notice(f"herdr target={target} settled")


def _run_application(port, result_type, operation):
    """Execute one use case and return only semantic notices, data, and errors."""

    error = None
    with agent_session_scope(port), runtime.collect() as outcome:
        try:
            operation()
        except runtime.StopApplication as exc:
            error = exc.error
        except BaseException as exc:
            error = ApplicationError(
                "application_exception",
                str(exc),
                1,
                cause=exc,
            )
    return result_type(tuple(outcome.notices), outcome.payload, error)


@dataclass(frozen=True, slots=True)
class LaunchApplication:
    port: HerdrAgentSessionPort

    def execute(self, request: LaunchRequest, /) -> LaunchResult:
        return _run_application(
            self.port,
            LaunchResult,
            lambda: _launch_cmd(
                request.bead,
                request.hive,
                request.kind,
                request.session,
                request.actor,
                request.adopt_expired,
                request.direction,
                request.focus,
                request.as_json,
                request.profile_json,
                request.recover_after_pane,
                request.session_checkout,
            ),
        )


@dataclass(frozen=True, slots=True)
class AddApplication:
    port: HerdrAgentSessionPort

    def execute(self, request: AddRequest, /) -> AddResult:
        return _run_application(
            self.port,
            AddResult,
            lambda: _add_cmd(
                request.local,
                request.managed_ref,
                request.consent,
                request.dry_run,
                request.as_json,
                request.operation_id,
            ),
        )


@dataclass(frozen=True, slots=True)
class StatusApplication:
    port: HerdrAgentSessionPort

    def execute(self, request: StatusRequest, /) -> StatusResult:
        return _run_application(
            self.port,
            StatusResult,
            lambda: _status_cmd(request.session, request.as_json, request.operation_id),
        )


@dataclass(frozen=True, slots=True)
class PsApplication:
    port: HerdrAgentSessionPort

    def execute(self, request: PsRequest, /) -> PsResult:
        return _run_application(
            self.port,
            PsResult,
            lambda: _ps_cmd(request.session, request.as_json, request.operation_id),
        )


@dataclass(frozen=True, slots=True)
class IntegrateApplication:
    port: HerdrAgentSessionPort

    def execute(self, request: IntegrateRequest, /) -> IntegrateResult:
        return _run_application(
            self.port,
            IntegrateResult,
            lambda: _integrate_cmd(request.kind),
        )


@dataclass(frozen=True, slots=True)
class AttachApplication:
    port: HerdrAgentSessionPort

    def execute(self, request: AttachRequest, /) -> AttachResult:
        return _run_application(
            self.port,
            AttachResult,
            lambda: _attach_cmd(
                request.target,
                request.session,
                request.as_json,
                request.operation_id,
            ),
        )


@dataclass(frozen=True, slots=True)
class ReapApplication:
    port: HerdrAgentSessionPort

    def execute(self, request: ReapRequest, /) -> ReapResult:
        return _run_application(
            self.port,
            ReapResult,
            lambda: _reap_cmd(
                request.target,
                request.session,
                request.pane,
                request.as_json,
                request.operation_id,
                request.generation,
                request.launch_spec_digest,
            ),
        )


@dataclass(frozen=True, slots=True)
class SpawnApplication:
    port: HerdrAgentSessionPort

    def execute(self, request: SpawnRequest, /) -> SpawnResult:
        return _run_application(
            self.port,
            SpawnResult,
            lambda: _spawn_cmd(
                request.hive,
                request.bead,
                request.kind,
                request.session,
                request.as_json,
                request.operation_id,
            ),
        )


@dataclass(frozen=True, slots=True)
class DispatchApplication:
    port: HerdrAgentSessionPort

    def execute(self, request: DispatchRequest, /) -> DispatchResult:
        return _run_application(
            self.port,
            DispatchResult,
            lambda: _dispatch_cmd(
                request.target,
                request.prompt,
                request.from_stdin,
                request.prompt_file,
                request.session,
                request.as_json,
                request.operation_id,
            ),
        )


@dataclass(frozen=True, slots=True)
class WatchApplication:
    port: HerdrAgentSessionPort

    def execute(self, request: WatchRequest, /) -> WatchResult:
        return _run_application(
            self.port,
            WatchResult,
            lambda: _watch_cmd(
                request.target,
                request.session,
                request.timeout,
                request.as_json,
                request.operation_id,
            ),
        )
