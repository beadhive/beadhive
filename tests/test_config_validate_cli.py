"""`bh config validate` (cli.config_validate) — the user-facing entry point over the schema
validator (bh-5cgm.5).

Covers the acceptance: exit 0 on a clean current config, nonzero + printed problems on a
stale/ws-era config, and clear `config init` guidance (no traceback) when no config exists.

Note: the CLI root callback auto-migrates the two rig→hive keys (bh-41rh) before any
subcommand runs, so a config carrying ONLY those keys self-heals; the durable ws-era signal
`validate` surfaces is a missing `schema_version`. The rename-table rendering is exercised
with that auto-migration neutralised so the renamed keys reach the validator.
"""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest
from typer.testing import CliRunner

from beadhive import config
from beadhive.cli import app

runner = CliRunner()


@pytest.fixture
def cfg_at(tmp_path, monkeypatch):
    """Point `config.load()` at a temp config.yaml via $BH_CONFIG; return a writer for it."""
    p = tmp_path / "config.yaml"
    monkeypatch.setenv("BH_CONFIG", str(p))

    def _write(text: str) -> Path:
        p.write_text(text)
        return p

    return _write


@pytest.mark.reads_repo(paths=["src/beadhive/templates/config.example.yaml"])
def test_clean_current_config_exits_zero(cfg_at):
    dst = cfg_at("")
    shutil.copy(config.template("config.example.yaml"), dst)
    result = runner.invoke(app, ["config", "validate"])
    assert result.exit_code == 0, result.output
    assert "valid" in result.output


def test_stale_ws_era_config_exits_nonzero_and_prints_problems(cfg_at):
    # a ported ws-era config predates schema versioning (no schema_version) and points at the
    # old home — the durable staleness the validator gates on.
    cfg_at("providers:\n  - github\nworktrees:\n  path: ~/.ws/wt\n")
    result = runner.invoke(app, ["config", "validate"])
    assert result.exit_code == 1, result.output
    assert "schema_version" in result.output


def test_renamed_keys_render_the_ws_to_bh_table(cfg_at, monkeypatch):
    # neutralise the unrelated bh-41rh auto-migration so the rig keys reach `validate`.
    monkeypatch.setattr(config, "migrate_hive_keys_if_needed", lambda: None)
    cfg_at("schema_version: 1\notel:\n  rig: my-hive\ngit_workspace:\n  rig_match: prefix\n")
    result = runner.invoke(app, ["config", "validate"])
    assert result.exit_code == 1, result.output
    assert "otel.hive" in result.output
    assert "hive_match" in result.output
    assert "ws → bh renames" in result.output


def test_unknown_key_typo_surfaces_a_did_you_mean(cfg_at):
    # a typo of a known key (`providers`) is a gating error that now carries a did-you-mean
    # suggestion via config_schema.suggest_key (the helper .4 added).
    cfg_at("schema_version: 1\nprovidrs:\n  - github\n")
    result = runner.invoke(app, ["config", "validate"])
    assert result.exit_code == 1, result.output
    assert "providrs" in result.output
    assert "did you mean `providers`" in result.output


def test_malformed_host_yaml_has_value_free_diagnostic(cfg_at):
    cfg_at("schema_version: [secret-canary\n")

    result = runner.invoke(app, ["config", "validate"])

    assert result.exit_code == 1
    assert "host configuration YAML syntax invalid" in result.output
    assert "secret-canary" not in result.output


def test_malformed_fleet_yaml_has_value_free_diagnostic(cfg_at):
    cfg_at("schema_version: 1\n")
    fleet = config.fleet_path()
    fleet.parent.mkdir(parents=True, exist_ok=True)
    fleet.write_text("schema_version: [fleet-secret-canary\n")

    result = runner.invoke(app, ["config", "validate"])

    assert result.exit_code == 1
    assert "fleet configuration YAML syntax invalid" in result.output
    assert "fleet-secret-canary" not in result.output


def test_missing_config_gives_guidance_not_traceback(tmp_path, monkeypatch):
    monkeypatch.setenv("BH_CONFIG", str(tmp_path / "does-not-exist.yaml"))
    result = runner.invoke(app, ["config", "validate"])
    assert result.exit_code == 75  # inconclusive: no config to refuse
    assert "config init" in result.output
    assert result.exception is None or isinstance(result.exception, SystemExit)
    assert "Traceback" not in result.output


def test_disabled_attest_key_prints_warning_and_exits_zero(cfg_at):
    cfg_at(
        "schema_version: 1\n"
        "work:\n"
        "  attest:\n"
        "    keys:\n"
        "      - name: stateful\n"
        "        cmd: just stateful\n"
        "        enabled: false\n"
        "        disabled_reason: bounded maintenance\n"
    )

    result = runner.invoke(app, ["config", "validate"])
    assert result.exit_code == 0, result.output
    assert "stateful" in result.output
    assert "DISABLED" in result.output


def _raising_load(exc):
    def _load(*_a, **_k):
        raise exc

    return _load


def test_hq_unavailable_on_api_route_exits_75(monkeypatch):
    from beadhive.hq_control_plane import HqPlaneUnavailable

    monkeypatch.setattr(config, "load", _raising_load(HqPlaneUnavailable("BH_PLANTED_DUMMY-leak")))
    result = runner.invoke(app, ["config", "validate"])
    assert result.exit_code == 75
    assert "BH_PLANTED_DUMMY-leak" not in result.output
    assert "HqPlaneUnavailable" in result.output


def test_sql_config_unavailable_exits_75(monkeypatch):
    from beadhive.hq_sql_config import SqlConfigUnavailable

    monkeypatch.setattr(config, "load", _raising_load(SqlConfigUnavailable("BH_PLANTED_DUMMY")))
    result = runner.invoke(app, ["config", "validate"])
    assert result.exit_code == 75
    assert "BH_PLANTED_DUMMY" not in result.output


def test_uncaught_exception_exits_70(monkeypatch):
    monkeypatch.setattr(config, "load", _raising_load(RuntimeError("BH_PLANTED_DUMMY")))
    result = runner.invoke(app, ["config", "validate"])
    assert result.exit_code == 70
    assert "BH_PLANTED_DUMMY" not in result.output


@pytest.mark.reads_repo(paths=["src/beadhive/templates/config.example.yaml"])
def test_post_load_check_failure_is_not_a_schema_refusal(cfg_at, monkeypatch):
    from beadhive import config_validate as cv

    shutil.copy(config.template("config.example.yaml"), cfg_at(""))
    monkeypatch.setattr(cv, "validate_config", _raising_load(KeyError("boom")))
    result = runner.invoke(app, ["config", "validate"])
    assert result.exit_code == 70


def _caught(fn):
    """Run *fn* and return the exception it really raised."""
    try:
        fn()
    except Exception as exc:  # noqa: BLE001
        return exc
    raise AssertionError("expected a refusal")


def _fleet_doc(path="fleet.yaml", content="bh_planted_unknown_key: 1\n"):
    from beadhive.hq_sql_config import FleetConfigDocument

    return FleetConfigDocument(path, content)


def _exit_code_for(monkeypatch, exc):
    monkeypatch.setattr(config, "load", _raising_load(exc))
    return runner.invoke(app, ["config", "validate"]).exit_code


def test_sql_fleet_schema_refusal_exits_1_via_real_validator(monkeypatch):
    from beadhive import hq_sql_config as hsc

    exc = _caught(lambda: hsc._validate((_fleet_doc(),)))
    assert isinstance(exc, hsc.SqlConfigDocumentInvalid)
    assert _exit_code_for(monkeypatch, exc) == 1


def test_sql_read_path_schema_refusal_exits_1(monkeypatch):
    """The reader's `_committed` re-raise site, driven with a real stored fleet document."""
    import hashlib

    from beadhive import hq_sql_config as hsc

    content = "bh_planted_unknown_key: 1\n"
    row = (
        "fleet.yaml",
        0,
        hsc._kind("fleet.yaml"),
        content,
        hashlib.sha256(content.encode()).hexdigest(),
    )

    class _Sql:
        def config_meta_at(self, head):
            return [(1, 1, "backend", "gen", 1, "pub", "digest", 1)]

        def config_documents_at(self, head):
            return [row]

    monkeypatch.setattr(hsc, "runtime_statements", lambda cursor: _Sql())
    exc = _caught(lambda: hsc.SqlFleetConfigRevisionStore._committed(object(), "head"))
    assert isinstance(exc, hsc.SqlConfigDocumentInvalid)
    assert _exit_code_for(monkeypatch, exc) == 1


def test_sql_unknown_document_kind_is_a_schema_refusal(monkeypatch):
    from beadhive import hq_sql_config as hsc

    exc = _caught(lambda: hsc._validate((_fleet_doc(), _fleet_doc("future-kind.json", "{}"))))
    assert isinstance(exc, hsc.SqlConfigDocumentInvalid)
    assert _exit_code_for(monkeypatch, exc) == 1


def test_sql_duplicate_and_empty_carriers_stay_inconclusive(monkeypatch):
    from beadhive import hq_sql_config as hsc

    for docs in ((_fleet_doc("fleet.yaml", "a: 1\n"), _fleet_doc("fleet.yaml", "a: 1\n")), ()):
        exc = _caught(lambda docs=docs: hsc._validate(docs))
        assert type(exc) is hsc.SqlConfigError
        assert _exit_code_for(monkeypatch, exc) == 75


def test_sql_integrity_refusal_stays_inconclusive(monkeypatch):
    from beadhive.hq_sql_config import SqlConfigError

    monkeypatch.setattr(config, "load", _raising_load(SqlConfigError("digest mismatch")))
    result = runner.invoke(app, ["config", "validate"])
    assert result.exit_code == 75
    assert "SQL config" in result.output


def test_trust_refusal_prints_code_and_stays_75(monkeypatch):
    from beadhive.hq_control_plane import HqPlaneRefused

    monkeypatch.setattr(
        config, "load", _raising_load(HqPlaneRefused("authority_unbound", "BH_PLANTED_DUMMY"))
    )
    result = runner.invoke(app, ["config", "validate"])
    assert result.exit_code == 75
    assert "HqPlaneRefused: authority_unbound" in result.output
    assert "BH_PLANTED_DUMMY" not in result.output


def test_oserror_reports_errno_name_only(monkeypatch):
    import errno

    monkeypatch.setattr(
        config, "load", _raising_load(OSError(errno.EACCES, "BH_PLANTED_DUMMY path"))
    )
    result = runner.invoke(app, ["config", "validate"])
    assert result.exit_code == 75
    assert "EACCES" in result.output
    assert "BH_PLANTED_DUMMY" not in result.output
