"""Composition root for plugin-provided build-system verification."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field

from beadhive_plugins.contracts import (
    BUILD_VERIFY,
    BuildVerifier,
    ManifestSource,
    PluginDiagnostic,
    PluginKernelConfig,
)

from ..kernel.plugins import (
    BEADHIVE_COMPATIBILITY_VERSION,
    PLUGIN_KERNEL_VERSION,
    builtin_manifest_source,
    discover_plugins,
)
from ..modules.config.contracts import AttestConfig


def _external_gate_open(kernel: object) -> bool:
    if isinstance(kernel, Mapping):
        return kernel.get("allow_external_entry_points") is True
    return bool(getattr(kernel, "allow_external_entry_points", False))


@dataclass(frozen=True)
class BuildVerifierProvider:
    plugin_id: str
    loader: Callable[[Mapping[str, str]], BuildVerifier] = field(repr=False, compare=False)


#: The explicit "nothing to verify" line doctor / hive-ready render when no verifier is bound.
BUILD_VERIFY_NONE_BOUND = "no build verifier is bound (none ships built in): nothing to verify"

#: No built-in build verifier ships today (the Pants verifier was removed, bh-l9c12c).
BUILTIN_BUILD_VERIFIER_PROVIDERS: tuple[BuildVerifierProvider, ...] = ()


def collect_build_verify_diagnostics(
    repo: str,
    attest: AttestConfig,
    *,
    plugin_kernel: Mapping[str, object] | PluginKernelConfig | None = None,
    sources: Sequence[ManifestSource] | None = None,
    providers: Sequence[BuildVerifierProvider] = BUILTIN_BUILD_VERIFIER_PROVIDERS,
) -> tuple[PluginDiagnostic, ...]:
    """Discover the selected verifier and return its stable diagnostics."""
    discover = discover_plugins
    if _external_gate_open(plugin_kernel):  # gate on: also read process manifests
        from ..kernel.plugins.process_gate import discover_for_root as discover
    discovery = discover(
        tuple(sources) if sources is not None else (builtin_manifest_source(),),
        config=plugin_kernel,
        beadhive_version=BEADHIVE_COMPATIBILITY_VERSION,
        kernel_version=PLUGIN_KERNEL_VERSION,
    )
    owner = discovery.owner_of(BUILD_VERIFY)
    provider = next((item for item in providers if item.plugin_id == owner), None)
    if provider is None:
        return discovery.errors
    selectors = {
        key.name: selector
        for key in attest.keys
        if key.enabled and (selector := key.selectors.get(provider.plugin_id))
    }
    try:
        verifier = provider.loader(selectors)
        return (*discovery.errors, *verifier.verify(repo))
    except ModuleNotFoundError as exc:
        from beadhive_plugins.contracts import DiagnosticCode, DiagnosticSeverity

        # The verifier's plugin package is an optional extra (bh-mxjoy): a selected manifest
        # can outlive the package it names when the extra was never installed. A warning, not
        # an ERROR like the branch below — this is "not installed", not "installed but broken".
        return (
            *discovery.errors,
            PluginDiagnostic(
                DiagnosticCode.BUILD_ATTEST_TAGS,
                DiagnosticSeverity.WARNING,
                f"{provider.plugin_id}: build.impact plugin package is not installed ({exc}); "
                f"install 'beadhive[{provider.plugin_id}]' to enable it",
                plugin_id=provider.plugin_id,
                capability=BUILD_VERIFY,
            ),
        )
    except (OSError, RuntimeError, ValueError) as exc:
        from beadhive_plugins.contracts import DiagnosticCode, DiagnosticSeverity

        return (
            *discovery.errors,
            PluginDiagnostic(
                DiagnosticCode.BUILD_ATTEST_TAGS,
                DiagnosticSeverity.ERROR,
                f"FAILED: verifier unavailable: {exc}",
                plugin_id=provider.plugin_id,
                capability=BUILD_VERIFY,
            ),
        )


__all__ = [
    "BUILD_VERIFY_NONE_BOUND",
    "BUILTIN_BUILD_VERIFIER_PROVIDERS",
    "BuildVerifierProvider",
    "collect_build_verify_diagnostics",
]
