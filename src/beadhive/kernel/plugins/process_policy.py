"""Policy and composition for out-of-process plugins (bh-icjn2i): off by default, fail closed.

A composition root asks :func:`process_owner` which provider ``plugin_kernel.capability_owners``
names for its slot. Absent, or ``native`` / the built-in id, nothing here runs and the root
binds its in-process provider exactly as before. A named third-party owner is a process plugin,
and it loads only when both gates are open:

* ``plugin_kernel.allow_external_entry_points`` is true (the existing, default-off host switch);
* ``plugin_kernel.enabled.<plugin id>`` is explicitly true (the per-plugin opt-in; unlike a
  built-in plugin, a process plugin is never on by default).

A refused gate, an uninstalled or invalid plugin, a duplicate owner or a failed handshake raises
:class:`ProcessSelectionError`. It never falls back to the in-process provider: the operator
asked for that plugin. Plugins are installed one directory each below the plugin roots
(``$BH_PLUGIN_PATH``, a path list; default ``~/.beadhive/plugins``), see
:class:`~beadhive.kernel.plugins.process.ProcessManifestSource`.
"""

from __future__ import annotations

import atexit
import importlib.metadata
import json
import os
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from beadhive_plugins.contracts import (
    CapabilityRef,
    DiagnosticSeverity,
    DiscoveryResult,
    ManifestSource,
    Version,
)

from .discovery import discover_plugins, parse_kernel_config
from .process import (
    HostIdentity,
    PortSpec,
    ProcessManifestSource,
    ProcessPlugin,
    ProcessPluginPool,
    port_proxy,
    probe_executable_versions,
)
from .versions import BEADHIVE_COMPATIBILITY_VERSION, PLUGIN_KERNEL_VERSION, PLUGIN_WIRE_RELEASE

#: The owner value that names an in-process provider rather than a plugin process.
IN_PROCESS_OWNERS = frozenset({"native"})
PLUGIN_PATH_ENV = "BH_PLUGIN_PATH"

POOL = ProcessPluginPool()
_REGISTERED = False


class ProcessSelectionError(RuntimeError):
    """The configured process plugin cannot be used; the message says why and how to fix it."""


def plugin_roots(environ: Mapping[str, str] | None = None) -> tuple[Path, ...]:
    environ = os.environ if environ is None else environ
    raw = environ.get(PLUGIN_PATH_ENV)
    if raw:
        return tuple(Path(item) for item in raw.split(os.pathsep) if item)
    return (Path.home() / ".beadhive" / "plugins",)


def _kernel_section(cfg: Any) -> Mapping[str, Any]:
    section = cfg.get("plugin_kernel") if isinstance(cfg, Mapping) else None
    return section if isinstance(section, Mapping) else {}


def process_owner(cfg: Any, capability: CapabilityRef) -> str | None:
    """The third-party owner ``plugin_kernel.capability_owners`` names for ``capability``.

    ``None`` when none is named or it names an in-process owner. A cheap read of the config
    mapping that imports and discovers nothing, so a root can ask it on every call.
    """
    owners = _kernel_section(cfg).get("capability_owners")
    if not isinstance(owners, Mapping):
        return None
    owner = owners.get(f"{capability.capability_id}@{capability.api_version}")
    if not isinstance(owner, str) or owner in IN_PROCESS_OWNERS:
        return None
    return owner


def host_identity() -> HostIdentity:
    try:
        version = importlib.metadata.version("beadhive")
    except importlib.metadata.PackageNotFoundError:
        version = BEADHIVE_COMPATIBILITY_VERSION
    return HostIdentity(version, PLUGIN_KERNEL_VERSION, PLUGIN_WIRE_RELEASE)


class _ExecutableRecorder(dict):  # type: ignore[type-arg]
    """A ``host_executables`` mapping that records the names discovery asks for.

    Discovery asks only about executables of manifests it has already parsed and validated, so
    the recorded names are schema-valid basenames. Nothing is looked up for a manifest that
    discovery refused. It relies on discovery calling ``.get`` on the mapping and on the mapping
    being truthy (discovery replaces an empty one with ``{}``); the test
    ``test_the_executable_recorder_sees_what_discovery_asks`` pins both.
    """

    def __init__(self) -> None:
        super().__init__()
        self.asked: set[str] = set()

    def __bool__(self) -> bool:  # discovery replaces an empty mapping with its own
        return True

    def get(self, name: str, default: Any = None) -> Any:  # type: ignore[override]
        self.asked.add(name)
        return default


def _manifest_executables(source: ProcessManifestSource) -> set[str]:
    """The executable names the source's installed manifests declare (read, never run)."""
    names: set[str] = set()
    for installed in source.installed.values():
        try:
            names.update(
                item["name"] for item in json.loads(installed.manifest)["security"]["executables"]
            )
        except (KeyError, TypeError, ValueError):
            continue
    return names


def discovery_beadhive_version() -> str:
    """The version out-of-process manifests are checked against: the running host's own."""
    version = host_identity().beadhive
    try:
        Version.parse(version)
    except (TypeError, ValueError):
        return BEADHIVE_COMPATIBILITY_VERSION
    return version


def process_sources(kernel: Any) -> tuple[ProcessManifestSource, ...]:
    """The process manifest source for a root's discovery; empty unless the gate is on.

    ``kernel`` is the ``plugin_kernel`` section or a parsed ``PluginKernelConfig``. With
    ``plugin_kernel.allow_external_entry_points`` off this is empty, so a root's discovery is
    unchanged. The source only reads manifest files and starts nothing.
    """
    if isinstance(kernel, Mapping):
        allowed = kernel.get("allow_external_entry_points") is True
        enabled = kernel.get("enabled")
    else:
        allowed = bool(getattr(kernel, "allow_external_entry_points", False))
        enabled = getattr(kernel, "enabled", None)
    if not allowed:
        return ()
    opted = (
        frozenset(k for k, v in enabled.items() if v is True)
        if isinstance(enabled, Mapping)
        else frozenset()
    )
    return (ProcessManifestSource(plugin_roots(), opted),)


def discover_with_process_plugins(
    sources: Sequence[ManifestSource],
    *,
    config: Any,
    beadhive_version: str,
    kernel_version: str,
    host_executables: Mapping[str, str] | None = None,
) -> DiscoveryResult:
    """:func:`discover_plugins`, plus out-of-process manifests when the gate is on.

    A root that binds no process plugin still must not report a configured process owner as
    missing (``bh doctor``, build-verify). With the gate off this is exactly ``discover_plugins``.
    With it on, process manifests are read (never started) and checked against the running
    host's version, with their executables probed only after discovery validated them.
    """
    extra = process_sources(config)
    if not extra:
        return discover_plugins(
            sources,
            config=config,
            beadhive_version=beadhive_version,
            kernel_version=kernel_version,
            host_executables=host_executables,
        )
    everything = [*sources, *extra]
    known = dict(host_executables or {})

    def run(executables: Mapping[str, str]) -> DiscoveryResult:
        return discover_plugins(
            everything,
            config=config,
            beadhive_version=discovery_beadhive_version(),
            kernel_version=kernel_version,
            host_executables=executables,
        )

    # Probe only what a process plugin's manifest declares AND discovery validated and asked
    # about. Built-in manifests keep today's behaviour: no probe, and their optional-executable
    # diagnostics as before.
    recorder = _ExecutableRecorder()
    run(recorder)
    declared = _manifest_executables(extra[0])
    probed = probe_executable_versions((recorder.asked & declared) - set(known))
    return run({**probed, **known})


def _env_seconds(name: str, default: float | None) -> float | None:
    raw = os.environ.get(name)
    if not raw:
        return default
    try:
        value = float(raw)
    except ValueError:
        raise ProcessSelectionError(f"{name} must be a number of seconds, got {raw!r}") from None
    return value if value > 0 else None


def select_process_plugin(
    cfg: Any, capability: CapabilityRef, spec: PortSpec, owner: str
) -> tuple[DiscoveryResult, ProcessPlugin, Any]:
    """Discover ``owner`` and return ``(discovery, its process, the typed proxy of spec)``.

    ``spec`` is the port the capability's slot carries. Raises :class:`ProcessSelectionError`.
    ``BH_PLUGIN_HANDSHAKE_TIMEOUT`` (seconds, default 30, ``0`` for none) bounds the handshake
    and ``BH_PLUGIN_CALL_TIMEOUT`` (default none) bounds each reply wait.
    """
    global _REGISTERED  # noqa: PLW0603 - one process-wide pool, closed once at exit
    try:
        policy = parse_kernel_config(dict(_kernel_section(cfg)))
    except (TypeError, ValueError) as exc:
        raise ProcessSelectionError(f"plugin_kernel is invalid: {exc}") from None
    ref = f"{capability.capability_id}@{capability.api_version}"
    if not policy.allow_external_entry_points:
        raise ProcessSelectionError(
            f"plugin_kernel.capability_owners selects {owner!r} for {ref}, which is an "
            "out-of-process plugin, but plugin_kernel.allow_external_entry_points is false. "
            "Set it to true, or remove the owner to use the built-in provider."
        )
    if policy.enabled.get(owner) is not True:
        raise ProcessSelectionError(
            f"plugin {owner!r} is selected for {ref} but is not opted in: set "
            f"plugin_kernel.enabled.{owner} to true (out-of-process plugins are never on by "
            "default)."
        )
    source = ProcessManifestSource(plugin_roots(), frozenset({owner}))

    def discover(executables: Mapping[str, str]) -> DiscoveryResult:
        return discover_plugins(
            [source],
            config=policy,
            beadhive_version=discovery_beadhive_version(),
            kernel_version=PLUGIN_KERNEL_VERSION,
            host_executables=executables,
        )

    # Probe executable versions only for names discovery itself validated and asked about.
    recorder = _ExecutableRecorder()
    discover(recorder)
    discovery = discover(probe_executable_versions(recorder.asked))
    problems = [
        d.render()
        for d in discovery.diagnostics
        if d.severity is DiagnosticSeverity.ERROR
        and (d.plugin_id == owner or (d.provenance and d.provenance.source_name == owner))
    ]
    if discovery.owner_of(capability) != owner or problems:
        detail = "; ".join(problems) or f"no installed plugin {owner!r} provides {ref}"
        raise ProcessSelectionError(
            f"plugin {owner!r} cannot be used for {ref}: {detail} "
            f"(plugin roots: {', '.join(str(p) for p in plugin_roots())})"
        )
    installed = source.installed[owner]
    plugins = _kernel_plugins(cfg)
    call_timeout = _env_seconds("BH_PLUGIN_CALL_TIMEOUT", None)
    handshake_timeout = _env_seconds("BH_PLUGIN_HANDSHAKE_TIMEOUT", 30.0)
    plugin = POOL.get(
        installed,
        lambda: ProcessPlugin(
            installed,
            host=host_identity(),
            config=plugins.get(owner) or {},
            timeout=call_timeout,
            handshake_timeout=handshake_timeout,
        ),
    )
    if not _REGISTERED:
        atexit.register(POOL.close_all)
        _REGISTERED = True
    try:
        proxy = port_proxy(spec, plugin)
    except Exception as exc:
        plugin.close()
        raise ProcessSelectionError(f"plugin {owner!r} failed to start for {ref}: {exc}") from exc
    return discovery, plugin, proxy


def _kernel_plugins(cfg: Any) -> Mapping[str, Any]:
    section = cfg.get("plugins") if isinstance(cfg, Mapping) else None
    return section if isinstance(section, Mapping) else {}
