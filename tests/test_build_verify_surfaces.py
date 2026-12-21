from __future__ import annotations

import json

from beadhive import doctor, hive_ready
from beadhive.bootstrap import build_verify
from beadhive.bootstrap.build_verify import BuildVerifierProvider
from beadhive.kernel.plugins import (
    BUILD_VERIFY,
    BuiltInManifestSource,
    DiagnosticCode,
    DiagnosticSeverity,
    ManifestDocument,
    ManifestProvenance,
    PluginDiagnostic,
)
from beadhive.modules.config.contracts import AttestConfig


def _diagnostics():
    return (
        PluginDiagnostic(
            DiagnosticCode.BUILD_OWNERSHIP,
            DiagnosticSeverity.ERROR,
            "FAILED: unowned.py",
            plugin_id="turbo",
            capability=BUILD_VERIFY,
        ),
        PluginDiagnostic(
            DiagnosticCode.BUILD_PROVEN_MANIFEST,
            DiagnosticSeverity.INFO,
            "OK: manifest current",
            plugin_id="turbo",
            capability=BUILD_VERIFY,
        ),
    )


def _verify_manifest(plugin_id: str) -> ManifestDocument:
    """A plugin manifest providing ``build.verify``; none ships built in."""
    raw = {
        "capabilities": {"provides": [{"api_version": 1, "id": "build.verify"}]},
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


def test_absent_verifier_package_degrades_with_an_install_hint_not_a_crash(tmp_path) -> None:
    """A verifier package is an optional extra (bh-mxjoy): a checkout that selects its
    build.verify manifest but never installed the package must degrade to a warning diagnostic,
    not raise ``ModuleNotFoundError`` out of ``collect_build_verify_diagnostics``."""

    def missing(selectors):
        raise ModuleNotFoundError("No module named 'beadhive_turbo'", name="beadhive_turbo")

    diagnostics = build_verify.collect_build_verify_diagnostics(
        str(tmp_path),
        AttestConfig(),
        sources=(BuiltInManifestSource((_verify_manifest("turbo"),)),),
        providers=(BuildVerifierProvider("turbo", missing),),
    )

    (diagnostic,) = diagnostics
    assert diagnostic.code is DiagnosticCode.BUILD_ATTEST_TAGS
    assert diagnostic.severity is DiagnosticSeverity.WARNING
    assert diagnostic.plugin_id == "turbo"
    assert diagnostic.capability == BUILD_VERIFY
    assert "not installed" in diagnostic.detail
    assert "beadhive[turbo]" in diagnostic.detail


def test_no_builtin_verifier_ships_and_collection_is_empty(tmp_path) -> None:
    assert build_verify.BUILTIN_BUILD_VERIFIER_PROVIDERS == ()
    assert build_verify.collect_build_verify_diagnostics(str(tmp_path), AttestConfig()) == ()


def test_hive_ready_lists_named_build_verify_results(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(
        hive_ready, "collect_build_verify_diagnostics", lambda *_a, **_k: _diagnostics()
    )

    checks = hive_ready._build_verify_checks({}, None, tmp_path)

    assert [(check.label, check.state) for check in checks] == [
        ("turbo build-ownership", "missing"),
        ("turbo build-proven-manifest", "ok"),
    ]


def test_doctor_lists_named_build_verify_results(tmp_path, monkeypatch, capsys) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(doctor.registry, "current_hive", lambda _cfg: None)
    monkeypatch.setattr(
        doctor, "collect_build_verify_diagnostics", lambda *_a, **_k: _diagnostics()
    )

    data = doctor._data_build_verify({})
    doctor._render_build_verify(data)

    output = capsys.readouterr().out
    assert "turbo build-ownership: FAILED: unowned.py" in output
    assert "turbo build-proven-manifest: OK: manifest current" in output


def test_no_bound_verifier_skips_explicitly_not_silently(tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(doctor.registry, "current_hive", lambda _cfg: None)

    checks = hive_ready._build_verify_checks({}, None, tmp_path)
    data = doctor._data_build_verify({})

    assert [(c.label, c.required, c.state) for c in checks] == [("build verify", False, "off")]
    assert "skipped: no build verifier is bound" in checks[0].detail
    assert data[0]["code"] == "skipped"


def test_a_hive_selecting_removed_pants_is_told_in_hive_ready_and_doctor(tmp_path) -> None:
    """Planted dummy config: the removal is named, never silently dropped."""
    cfg = {
        "work": {"attest": {"impact": {"backend": "pants"}}},
        "plugins": {"pants": {"enabled": True}},
    }

    ready = hive_ready._removed_backend_checks(cfg, None)
    warnings = doctor._removed_backend_doctor_warnings(cfg, [])

    assert [(c.label, c.state) for c in ready] == [("removed backend", "warn")] * 2
    assert "Pants backend and its beadhive-pants plugin were removed" in ready[0].detail
    assert len(warnings) == 2
    assert warnings[0].startswith("global work policy: work.attest.impact.backend = 'pants'")
    assert hive_ready._removed_backend_checks({}, None) == []
    assert doctor._removed_backend_doctor_warnings({}, []) == []
