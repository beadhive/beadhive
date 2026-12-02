"""The cheap front door to out-of-process plugin discovery (bh-icjn2i).

Importing this module imports nothing of the process host. :func:`discover_for_root` is
``discover_plugins`` and, only when ``plugin_kernel.allow_external_entry_points`` is on, loads
:mod:`beadhive.kernel.plugins.process_policy` to add the process manifest source. A root that
binds no process plugin uses it so a configured process owner is not reported as missing.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from beadhive_plugins.contracts import DiscoveryResult, ManifestSource

from .discovery import discover_plugins


def gate_open(config: Any) -> bool:
    if isinstance(config, Mapping):
        return config.get("allow_external_entry_points") is True
    return bool(getattr(config, "allow_external_entry_points", False))


def discover_for_root(
    sources: Sequence[ManifestSource],
    *,
    config: Any,
    beadhive_version: str,
    kernel_version: str,
    host_executables: Mapping[str, str] | None = None,
) -> DiscoveryResult:
    if gate_open(config):
        from .process_policy import discover_with_process_plugins

        return discover_with_process_plugins(
            sources,
            config=config,
            beadhive_version=beadhive_version,
            kernel_version=kernel_version,
            host_executables=host_executables,
        )
    return discover_plugins(
        sources,
        config=config,
        beadhive_version=beadhive_version,
        kernel_version=kernel_version,
        host_executables=host_executables,
    )
