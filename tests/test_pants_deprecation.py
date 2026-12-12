from __future__ import annotations

from beadhive.bootstrap.pants_deprecation import (
    SANDBOX_ENV,
    build_verify_skip_reason,
    pants_deprecation_warnings,
)
from beadhive.config_work_settings import attest_config
from beadhive.modules.config.contracts import AttestConfig


def test_default_config_has_no_warning_and_stays_native_full() -> None:
    attest = AttestConfig()
    assert pants_deprecation_warnings(attest, {}, {}) == []
    assert attest.impact.backend == "native-full"


def test_backend_pants_warns_once_naming_key_and_replacement() -> None:
    cfg = {"work": {"attest": {"impact": {"backend": "pants"}}}}
    attest = attest_config(cfg, None)
    (warning,) = pants_deprecation_warnings(attest, cfg, {})
    assert "work.attest.impact.backend" in warning
    assert "native-full" in warning


def test_selector_plugin_and_env_each_warn() -> None:
    cfg = {
        "work": {
            "attest": {
                "keys": [{"name": "stateful", "cmd": "true", "selectors": {"pants": "attest:x"}}]
            }
        },
        "plugins": {"pants": {"enabled": True}},
    }
    attest = attest_config(cfg, None)
    warnings = pants_deprecation_warnings(attest, cfg, {SANDBOX_ENV: "/planted/path"})
    assert len(warnings) == 3
    joined = "\n".join(warnings)
    assert "selectors.pants" in joined
    assert "plugins.pants" in joined
    assert SANDBOX_ENV in joined
    assert "/planted/path" not in joined
    assert all("native-full" in w for w in warnings)


def test_plugin_kernel_enablement_warns() -> None:
    cfg = {"plugin_kernel": {"enabled": {"pants": True}}}
    assert len(pants_deprecation_warnings(AttestConfig(), cfg, {})) == 1


def test_skip_reason_only_without_toml_and_selection(tmp_path) -> None:
    assert build_verify_skip_reason(tmp_path, AttestConfig()) is not None
    (tmp_path / "pants.toml").write_text("")
    assert build_verify_skip_reason(tmp_path, AttestConfig()) is None


def test_pants_backend_still_degrades_to_native_full(tmp_path) -> None:
    from beadhive.bootstrap.impact import impact_resolver

    attest = attest_config({"work": {"attest": {"impact": {"backend": "pants"}}}}, None)
    resolver = impact_resolver(attest, backends={})
    assert type(resolver).__name__ == "NativeFullResolver"
