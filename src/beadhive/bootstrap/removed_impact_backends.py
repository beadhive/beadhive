"""Notices for impact backends that were removed from the product (Pants, bh-l9c12c).

A hive whose config still selects a removed backend is never dropped silently: the resolver
falls back to ``native-full`` carrying the notice as its ``fallback_reason``, and doctor /
hive-ready render the same text. The notices are pure functions of the resolved config so the
callers own where anything else is read.
"""

from __future__ import annotations

from collections.abc import Mapping
from types import MappingProxyType

from ..modules.config.contracts import AttestConfig

REPLACEMENT = "native-full"

#: Removed backend name -> what happened to it. Selecting one falls back to ``native-full``.
REMOVED_IMPACT_BACKENDS: Mapping[str, str] = MappingProxyType(
    {"pants": "the Pants backend and its beadhive-pants plugin were removed"}
)


def removed_backend_notice(backend: str) -> str | None:
    """The fallback notice for a removed backend name, or ``None`` for any other name."""
    removed = REMOVED_IMPACT_BACKENDS.get(backend)
    if removed is None:
        return None
    return (
        f"work.attest.impact.backend = '{backend}': {removed}; impact falls back to "
        f"{REPLACEMENT} — set it to {REPLACEMENT} (the default)"
    )


def _truthy_enabled(block: object) -> bool:
    return isinstance(block, Mapping) and block.get("enabled") is True


def removed_backend_warnings(
    attest: AttestConfig, cfg: Mapping[str, object] | None = None
) -> list[str]:
    """One warning per setting that still names a removed backend; empty for a clean config."""
    warnings: list[str] = []
    notice = removed_backend_notice(attest.impact.backend)
    if notice is not None:
        warnings.append(notice)
    for key in attest.keys:
        for name, removed in REMOVED_IMPACT_BACKENDS.items():
            if name in key.selectors:
                warnings.append(
                    f"work.attest.keys[{key.name}].selectors.{name} is ignored: {removed}; "
                    "remove it"
                )
    cfg = cfg or {}
    plugins = cfg.get("plugins")
    kernel = cfg.get("plugin_kernel")
    kernel_enabled = kernel.get("enabled") if isinstance(kernel, Mapping) else None
    for name, removed in REMOVED_IMPACT_BACKENDS.items():
        if (isinstance(plugins, Mapping) and _truthy_enabled(plugins.get(name))) or (
            isinstance(kernel_enabled, Mapping) and kernel_enabled.get(name) is True
        ):
            warnings.append(f"plugins.{name} is enabled but has no effect: {removed}; disable it")
    return warnings


__all__ = [
    "REMOVED_IMPACT_BACKENDS",
    "REPLACEMENT",
    "removed_backend_notice",
    "removed_backend_warnings",
]
