"""The ``worktree.manager@1`` slot served by an out-of-process plugin (bh-icjn2i).

:data:`WORKTREE_MANAGER_PORT` is the one description of the port's payload types. The wire
generator publishes ``port.worktree-manager:1`` from it and the host builds its typed proxy from
it. :func:`process_worktree_manager` is the composition root's off-by-default branch: it returns
``None`` unless ``plugin_kernel.capability_owners`` names an out-of-process owner for the slot.
"""

from __future__ import annotations

from typing import Any

from beadhive.kernel.plugins.process import PluginCallError, PluginProcessError
from beadhive.kernel.plugins.process_policy import process_owner, select_process_plugin
from beadhive_plugin_sdk.ports import PortSpec
from beadhive_plugins.binding import bind_application_port
from beadhive_plugins.contracts import ProviderBinding, ProviderKey
from beadhive_plugins.worktree_slots import (
    WORKTREE_MANAGER,
    HandleT,
    RemovedT_co,
    SpecT_contra,
    WorktreeManager,
)
from beadhive_worktrees import WORKTREE_MANAGER_KEY
from beadhive_worktrees.domain import (
    WorktreeHandle,
    WorktreeManagerCapabilities,
    WorktreeManagerError,
    WorktreeRemoved,
    WorktreeSpec,
)

#: A worktree spec whose path is in bytes form (not valid UTF-8) must name its identity:
#: ``WorktreeHandle.of(spec)`` would derive an empty identity from the path's non-UTF-8 name,
#: which has no wire form after the worktree already exists (bh-352g4t).
SPEC_IDENTITY_FOR_BYTES_PATH = {
    "description": (
        "When `path` is in bytes form (not valid UTF-8), `identity` must be non-empty: the "
        "handle would otherwise derive it from the path's name, which has no wire form. A "
        "receiver refuses such a spec with -32602 before running the provider."
    ),
    "if": {"required": ["path"], "properties": {"path": {"type": "object"}}},
    "then": {"required": ["identity"], "properties": {"identity": {"minLength": 1}}},
}

WORKTREE_MANAGER_PORT = PortSpec(
    capability=WORKTREE_MANAGER.capability_id,
    api_version=WORKTREE_MANAGER.api_version,
    protocol=WorktreeManager,
    bindings={
        SpecT_contra: WorktreeSpec,
        HandleT: WorktreeHandle,
        RemovedT_co: WorktreeRemoved,
    },
    attributes=WorktreeManagerCapabilities,
    errors=(WorktreeManagerError,),
    refinements={"WorktreeSpec": SPEC_IDENTITY_FOR_BYTES_PATH},
)


class _FailClosedManager:
    """The process proxy, with a failed plugin reported as the port's own error.

    A plugin that exits, hangs past its deadline or sends garbage raises ``PluginProcessError``
    naming the plugin; every worktree caller already turns ``WorktreeManagerError`` into
    ``\u2717 <message>`` and a non-zero exit, so the failure surfaces the same way as a failed
    ``git``. A refusal the plugin reports itself (an invalid spec, -32602) arrives as
    ``PluginCallError`` and is reported the same way, with its code. Nothing falls back.
    """

    def __init__(self, inner: Any) -> None:
        self._inner = inner

    @property
    def binds(self) -> tuple[str, ...]:
        return self._inner.binds

    @property
    def remove_releases_bindings(self) -> bool:
        return self._inner.remove_releases_bindings

    def _guard(self, method: str, subject: Any, *args: Any) -> Any:
        try:
            return getattr(self._inner, method)(subject, *args)
        except (PluginProcessError, PluginCallError) as exc:
            raise WorktreeManagerError(subject.path, 1, str(exc)) from exc

    def create(self, spec: WorktreeSpec) -> WorktreeHandle:
        return self._guard("create", spec)

    def attach(self, spec: WorktreeSpec) -> WorktreeHandle:
        return self._guard("attach", spec)

    def remove(self, handle: WorktreeHandle, force: bool) -> WorktreeRemoved:
        return self._guard("remove", handle, force)


def process_worktree_manager(cfg: Any) -> Any | None:
    """The ``worktree.manager`` port served by the out-of-process owner config selects.

    ``None`` when ``plugin_kernel.capability_owners`` names no third-party owner for the slot:
    the caller binds the built-in native manager, with no discovery and no process. Otherwise
    the owner must pass both gates and start (an invalid spec or a missing identity for a
    bytes path comes back as ``-32602`` and is reported as a ``WorktreeManagerError``). A
    failure to select or start raises
    :class:`~beadhive.kernel.plugins.process_policy.ProcessSelectionError` and never falls back.
    """
    owner = process_owner(cfg, WORKTREE_MANAGER)
    if owner is None:
        return None
    discovery, _plugin, proxy = select_process_plugin(
        cfg, WORKTREE_MANAGER, WORKTREE_MANAGER_PORT, owner
    )
    return bind_application_port(
        WORKTREE_MANAGER_KEY,
        discovery,
        [ProviderBinding(ProviderKey(owner, WORKTREE_MANAGER), _FailClosedManager(proxy))],
    )
