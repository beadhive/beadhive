"""The build.impact and build.verify capabilities, and bootstrap backend collection."""

from __future__ import annotations

import ast
import json
from dataclasses import dataclass
from pathlib import Path

import pytest

import beadhive.selective_validation as selective_validation_module
from beadhive.bootstrap import impact as bootstrap_impact
from beadhive.bootstrap.impact import (
    BUILD_IMPACT_PORT,
    BUILTIN_IMPACT_PROVIDERS,
    ImpactBackendProvider,
    attest_keys,
    collect_impact_backends,
    impact_resolver,
)
from beadhive.bootstrap.removed_impact_backends import (
    removed_backend_notice,
    removed_backend_warnings,
)
from beadhive.kernel.plugins import (
    BUILD_IMPACT,
    BUILD_VERIFY,
    BuildVerifier,
    BuiltInManifestSource,
    DiagnosticCode,
    DiagnosticSeverity,
    ManifestDocument,
    ManifestProvenance,
    PluginDiagnostic,
    builtin_manifest_source,
    discover_plugins,
)
from beadhive.modules.config.contracts import AttestConfig
from beadhive.modules.work.application.impact import (
    FailClosedResolver,
    NativeFullResolver,
    select_resolver,
)
from beadhive.modules.work.contracts.impact import ImpactBackend
from beadhive.modules.work.domain.impact import AttestKey, BackendImpact, ChangedPath

KEYS = (AttestKey("unit", "just unit", selectors={"turbo": "attest:unit"}),)


class Trees:
    def tree_of(self, repo: str, rev: str) -> str:
        return f"{rev}-tree"

    def changed_paths(self, repo: str, base_tree: str, head_tree: str):
        return (ChangedPath("src/a.py"),)


@dataclass
class FakeBackend:
    name: str
    version: str = "1"

    def analyze(self, request) -> BackendImpact:
        return BackendImpact(backend_version=self.version)


def _impact_manifest(plugin_id: str) -> ManifestDocument:
    """A plugin manifest that provides ``build.impact``; none ships built in."""
    raw = {
        "capabilities": {"provides": [{"api_version": 1, "id": "build.impact"}]},
        "compatibility": {
            "beadhive": {"maximum_exclusive": "1.0.0", "minimum_inclusive": "0.15.0"},
            "plugin_kernel": {"maximum_exclusive": "2.0.0", "minimum_inclusive": "1.0.0"},
        },
        "configuration": {
            "legacy_namespaces": [],
            "namespace": f"plugins.{plugin_id}",
            "schema_artifact": None,
        },
        "lifecycle": {"subscriptions": []},
        "manifest_version": 1,
        "plugin_id": plugin_id,
        "plugin_version": "1.0.0",
        "presentation": {"cli": []},
        "security": {"credentials": [], "executables": [], "permissions": []},
    }
    return ManifestDocument(
        ManifestProvenance("built-in", f"{plugin_id}.json"), json.dumps(raw).encode()
    )


def _sources(*plugin_ids: str):
    return (BuiltInManifestSource(tuple(_impact_manifest(pid) for pid in plugin_ids)),)


def _providers(loaded: list[str], *plugin_ids: str):
    def load(plugin_id: str):
        def build(repo: str):
            loaded.append(plugin_id)
            return FakeBackend(plugin_id)

        return build

    return tuple(
        ImpactBackendProvider(pid, pid, "", "", load(pid)) for pid in (plugin_ids or ("turbo",))
    )


def test_build_capabilities_are_versioned_kernel_declarations():
    assert BUILD_IMPACT.render() == "build.impact@1"
    assert BUILD_VERIFY.render() == "build.verify@1"
    assert BUILD_IMPACT_PORT.capability == BUILD_IMPACT
    assert BUILD_IMPACT_PORT.port_type is ImpactBackend

    class Healthy:
        def verify(self, repo: str) -> tuple[PluginDiagnostic, ...]:
            return ()

    assert isinstance(Healthy(), BuildVerifier)
    assert not isinstance(object(), BuildVerifier)


def test_no_builtin_manifest_provides_build_impact_or_build_verify():
    """The Pants provider was removed (bh-l9c12c): no built-in owns either build capability."""
    result = discover_plugins(
        [builtin_manifest_source()],
        config=None,
        beadhive_version="0.15.1",
        kernel_version="1.0.0",
    )

    assert result.errors == ()
    assert result.owner_of(BUILD_IMPACT) is None
    assert result.owner_of(BUILD_VERIFY) is None
    assert BUILTIN_IMPACT_PROVIDERS == ()
    assert collect_impact_backends("/r").backends == {}


def test_bootstrap_collects_the_selected_provider_backend(tmp_path):
    loaded: list[str] = []
    collected = collect_impact_backends(
        str(tmp_path), sources=_sources("turbo"), providers=_providers(loaded)
    )

    assert list(collected.backends) == ["turbo"]
    assert loaded == ["turbo"]
    assert collected.diagnostics == ()


def test_backend_that_cannot_be_built_for_this_checkout_is_not_available(tmp_path):
    def unbuildable(repo: str):
        raise OSError("no build config")

    provider = ImpactBackendProvider("turbo", "turbo", "", "", unbuildable)
    collected = collect_impact_backends(
        str(tmp_path), sources=_sources("turbo"), providers=(provider,)
    )

    assert dict(collected.backends) == {}
    reason = (
        select_resolver("turbo", tree_diff=Trees(), backends=collected.backends)
        .resolve("/r", "b", "h", KEYS)
        .fallback_reason
    )
    assert reason == "turbo: backend not available"


def test_absent_plugin_package_degrades_with_an_install_hint_not_a_crash(tmp_path):
    """A provider package is an optional extra (bh-mxjoy): a checkout that selects its manifest
    but never installed the package must degrade to no backend + an actionable diagnostic, not
    raise ``ModuleNotFoundError`` out of ``collect_impact_backends``."""

    def missing(repo: str):
        raise ModuleNotFoundError("No module named 'beadhive_turbo'", name="beadhive_turbo")

    provider = ImpactBackendProvider("turbo", "turbo", "", "", missing)
    collected = collect_impact_backends(
        str(tmp_path), sources=_sources("turbo"), providers=(provider,)
    )

    assert dict(collected.backends) == {}
    (diagnostic,) = collected.diagnostics
    assert diagnostic.code is DiagnosticCode.BUILD_ATTEST_TAGS
    assert diagnostic.severity is DiagnosticSeverity.WARNING
    assert diagnostic.plugin_id == "turbo"
    assert diagnostic.capability == BUILD_IMPACT
    assert "not installed" in diagnostic.detail
    assert "beadhive[turbo]" in diagnostic.detail
    reason = (
        select_resolver("turbo", tree_diff=Trees(), backends=collected.backends)
        .resolve("/r", "b", "h", KEYS)
        .fallback_reason
    )
    assert reason == "turbo: backend not available"


def test_two_build_impact_providers_without_owner_selection_fail_closed(tmp_path):
    loaded: list[str] = []
    collected = collect_impact_backends(
        str(tmp_path),
        sources=_sources("pivot", "turbo"),
        providers=_providers(loaded, "pivot", "turbo"),
    )

    (conflict,) = collected.diagnostics
    assert conflict.code is DiagnosticCode.DUPLICATE_CAPABILITY
    assert conflict.severity is DiagnosticSeverity.ERROR
    assert conflict.capability == BUILD_IMPACT
    assert conflict.render() == (
        "plugin-kernel[duplicate-capability] severity=error plugin=? "
        "capability=build.impact@1: multiple providers ['pivot', 'turbo']; "
        "configure plugin_kernel.capability_owners.build.impact@1"
    )
    assert dict(collected.backends) == {}
    assert loaded == []  # neither implementation is loaded when ownership is ambiguous
    receipt = select_resolver("turbo", tree_diff=Trees(), backends=collected.backends).resolve(
        "/r", "b", "h", KEYS
    )
    assert receipt.fallback_reason == "turbo: backend not available"


def test_capability_owner_selection_resolves_the_conflict(tmp_path):
    loaded: list[str] = []
    collected = collect_impact_backends(
        str(tmp_path),
        plugin_kernel={"capability_owners": {"build.impact@1": "turbo"}},
        sources=_sources("pivot", "turbo"),
        providers=_providers(loaded, "pivot", "turbo"),
    )

    assert collected.diagnostics == ()
    assert list(collected.backends) == ["turbo"]
    assert loaded == ["turbo"]


def test_disabled_plugin_provides_no_backend(tmp_path):
    loaded: list[str] = []
    collected = collect_impact_backends(
        str(tmp_path),
        plugin_kernel={"enabled": {"turbo": False}},
        sources=_sources("turbo"),
        providers=_providers(loaded),
    )

    assert dict(collected.backends) == {}
    assert loaded == []


def test_selected_manifest_without_runtime_binding_provides_no_backend(tmp_path):
    collected = collect_impact_backends(str(tmp_path), sources=_sources("turbo"), providers=())

    assert dict(collected.backends) == {}
    assert collected.diagnostics == ()


def test_impact_resolver_binds_a_provided_backend():
    attest = AttestConfig.model_validate({"impact": {"backend": "turbo", "timeout_seconds": 7}})
    resolver = impact_resolver(attest, backends={"turbo": FakeBackend("turbo")}, tree_diff=Trees())

    assert isinstance(resolver, FailClosedResolver)
    assert resolver.backend.name == "turbo"


def test_native_full_needs_no_discovery(monkeypatch, tmp_path):
    def refuse(*_args, **_kwargs):
        raise AssertionError("native-full must not collect backends")

    monkeypatch.setattr(bootstrap_impact, "collect_impact_backends", refuse)

    assert isinstance(
        impact_resolver(AttestConfig(), repo=str(tmp_path), tree_diff=Trees()), NativeFullResolver
    )


@pytest.mark.parametrize("explicit", [{}, {"turbo": FakeBackend("turbo")}])
def test_explicit_backends_are_used_as_given(monkeypatch, tmp_path, explicit):
    monkeypatch.setattr(
        bootstrap_impact,
        "collect_impact_backends",
        lambda *_a, **_k: pytest.fail("explicit backends must not be replaced"),
    )
    attest = AttestConfig.model_validate({"impact": {"backend": "turbo"}})

    resolver = impact_resolver(attest, backends=explicit, repo=str(tmp_path), tree_diff=Trees())

    assert isinstance(resolver, FailClosedResolver if explicit else NativeFullResolver)


@pytest.mark.reads_repo(paths=["src/beadhive/selective_validation.py"])
def test_selective_validation_neither_imports_nor_constructs_a_backend():
    tree = ast.parse(Path(selective_validation_module.__file__).read_text(encoding="utf-8"))
    imported = {
        node.module or "" for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)
    } | {
        alias.name
        for node in ast.walk(tree)
        if isinstance(node, ast.Import)
        for alias in node.names
    }
    names = {node.id for node in ast.walk(tree) if isinstance(node, ast.Name)}
    attributes = {node.attr for node in ast.walk(tree) if isinstance(node, ast.Attribute)}

    assert not any(module.startswith("beadhive_") for module in imported)
    assert not {"PantsImpactBackend", "TurboImpactBackend"} & (names | attributes)


PLANTED_PANTS_CONFIG = {
    "keys": [
        {"name": "unit", "cmd": "just attest-unit", "selectors": {"pants": "attest:unit"}},
    ],
    "impact": {"backend": "pants"},
}


def test_config_still_selecting_pants_names_the_removal_and_falls_back_to_native_full(
    tmp_path,
):
    """Planted dummy config (bh-l9c12c): never a silent drop of the removed backend."""
    attest = AttestConfig.model_validate(PLANTED_PANTS_CONFIG)

    resolver = impact_resolver(attest, repo=str(tmp_path), tree_diff=Trees())
    receipt = resolver.resolve("/r", "b", "h", attest_keys(attest))

    assert isinstance(resolver, NativeFullResolver)
    assert receipt.backend == "native-full"
    assert "Pants backend and its beadhive-pants plugin were removed" in receipt.fallback_reason
    assert "falls back to native-full" in receipt.fallback_reason
    assert receipt.invalidated_keys == ("unit",)  # every key runs: today's full gate


def test_removed_backend_notices_cover_backend_selector_and_enabled_plugin():
    attest = AttestConfig.model_validate(PLANTED_PANTS_CONFIG)
    cfg = {"plugins": {"pants": {"enabled": True}}, "plugin_kernel": {"enabled": {"pants": True}}}

    warnings = removed_backend_warnings(attest, cfg)

    assert len(warnings) == 3
    assert "work.attest.impact.backend = 'pants'" in warnings[0]
    assert "selectors.pants is ignored" in warnings[1]
    assert all("removed" in warning for warning in warnings)
    assert removed_backend_warnings(AttestConfig(), {}) == []
    assert removed_backend_notice("native-full") is None


def test_a_bound_backend_named_like_a_removed_one_is_still_honoured():
    attest = AttestConfig.model_validate({"impact": {"backend": "pants"}})

    resolver = impact_resolver(attest, backends={"pants": FakeBackend("pants")}, tree_diff=Trees())

    assert isinstance(resolver, FailClosedResolver)
