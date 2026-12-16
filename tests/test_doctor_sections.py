"""`bh doctor` section selection: default skip list, `--section`, `--full` (bh-d6vmbm).

Every assertion counts calls to a stubbed section builder; none depends on elapsed time.
"""

from __future__ import annotations

import json

import pytest
from typer.testing import CliRunner

from beadhive import cli, config, doctor
from test_work import (  # noqa: F401 — fixtures resolved by name
    fake_build_verifier,
    fakebd,
    hive,
)

pytestmark = [
    pytest.mark.usefixtures("fake_build_verifier"),
    pytest.mark.reads_host(kinds=["proc", "git-global"]),
]


@pytest.fixture
def counted(monkeypatch):
    """Replace the two slow builders and the shared scan with call counters."""
    calls = {"warnings": 0, "writer_fence": 0, "scan": 0}
    real_scan = doctor._scan

    def warnings(*a, **k):
        calls["warnings"] += 1
        return ["w1"]

    def fence(*a, **k):
        calls["writer_fence"] += 1
        return []

    def scan(*a, **k):
        calls["scan"] += 1
        return real_scan(*a, **k)

    monkeypatch.setattr(doctor, "_data_warnings", warnings)
    monkeypatch.setattr(doctor, "_data_writer_fence", fence)
    monkeypatch.setattr(doctor, "_scan", scan)
    return calls


def _cfg(skip=None):
    cfg = dict(config.load())
    if skip is not None:
        cfg["doctor"] = {"skip_sections": skip}
    return cfg


def test_default_runs_every_section(hive, fakebd, counted):  # noqa: F811
    """bh-6kjvwd + bh-uk7zw2: the default skip list is empty, so both former slow sections run."""
    payload = doctor._collect(_cfg())
    assert counted["warnings"] == 1
    assert counted["writer_fence"] == 1
    assert payload["skipped_sections"] == {}
    assert "w1" in payload["warnings"]


def test_configured_skip_is_reported(hive, fakebd, counted):  # noqa: F811
    payload = doctor._collect(_cfg(skip=["warnings", "writer_fence"]))
    assert (counted["warnings"], counted["writer_fence"]) == (0, 0)
    assert set(payload["skipped_sections"]) == {"warnings", "writer_fence"}
    assert payload["writer_fence"] == []
    for reason in payload["skipped_sections"].values():
        assert reason.startswith("skipped (") and "--full" in reason


def test_full_runs_every_section(hive, fakebd, counted):  # noqa: F811
    payload = doctor._collect(_cfg(), full=True)
    assert counted["warnings"] == 1
    assert counted["writer_fence"] == 1
    assert payload["skipped_sections"] == {}
    assert "w1" in payload["warnings"]


def test_empty_skip_list_runs_everything_by_default(hive, fakebd, counted):  # noqa: F811
    payload = doctor._collect(_cfg(skip=[]))
    assert (counted["warnings"], counted["writer_fence"]) == (1, 1)
    assert payload["skipped_sections"] == {}


def test_section_runs_only_that_section(hive, fakebd, counted):  # noqa: F811
    payload = doctor._collect(_cfg(), sections=["validation_routing"])
    assert set(payload) - {"timings", "skipped_sections"} == {"validation_routing"}
    assert counted == {"warnings": 0, "writer_fence": 0, "scan": 0}
    assert "inventory" in payload["skipped_sections"]


def test_section_selects_warnings_alone(hive, fakebd, counted):  # noqa: F811
    payload = doctor._collect(_cfg(), sections=["warnings"])
    assert counted["warnings"] == 1 and counted["writer_fence"] == 0
    assert "warnings" in payload and "warnings" not in payload["skipped_sections"]


def test_unknown_section_is_refused(hive, fakebd):  # noqa: F811
    with pytest.raises(doctor.UnknownSectionError):
        doctor._collect(_cfg(), sections=["nope"])
    result = CliRunner().invoke(cli.app, ["doctor", "--section", "nope"])
    assert result.exit_code == 2


def test_cli_text_and_json_report_skips(hive, fakebd, counted, monkeypatch):  # noqa: F811
    text = CliRunner().invoke(cli.app, ["doctor"])
    assert text.exit_code == 0
    as_json = CliRunner().invoke(cli.app, ["doctor", "--json"])
    payload = json.loads(as_json.stdout)
    assert payload["skipped_sections"] == {}
    assert counted["warnings"] == 2 and counted["writer_fence"] == 2
    monkeypatch.setattr(doctor, "DEFAULT_SKIP_SECTIONS", ("warnings", "writer_fence"))
    skipping = CliRunner().invoke(cli.app, ["doctor"])
    assert skipping.output.count("skipped (") >= 2 and "--full" in skipping.output
    as_json = CliRunner().invoke(cli.app, ["doctor", "--json"])
    assert set(json.loads(as_json.stdout)["skipped_sections"]) == {"warnings", "writer_fence"}
    assert counted["warnings"] == 2 and counted["writer_fence"] == 2
    full = CliRunner().invoke(cli.app, ["doctor", "--json", "--full"])
    assert json.loads(full.stdout)["skipped_sections"] == {}
    assert counted["warnings"] == 3 and counted["writer_fence"] == 3


def test_warning_messages_still_runs_the_warnings_builder(hive, fakebd, counted):  # noqa: F811
    """`warning_messages` (the alerts source) is not subject to the doctor skip list."""
    assert "w1" in doctor.warning_messages(_cfg())
    assert counted["warnings"] == 1


def test_default_skip_list_matches_config_default():
    from beadhive.modules.config.contracts import DoctorConfig

    assert tuple(DoctorConfig().skip_sections) == doctor.DEFAULT_SKIP_SECTIONS


def test_plain_doctor_still_refreshes_schema_records(hive, fakebd, counted, monkeypatch):  # noqa: F811
    """`bh doctor` with the warnings section in the skip list still runs the per-hive bd schema
    refresh `bh hive ready` depends on (counted calls); `--section` of another name does not."""
    refreshes: list[int] = []
    monkeypatch.setattr(
        doctor, "_bd_schema_skew_warnings", lambda cfg, hives, root: refreshes.append(1) or []
    )
    payload = doctor._collect(_cfg(skip=["warnings", "writer_fence"]))
    assert "warnings" in payload["skipped_sections"] and counted["warnings"] == 0
    assert refreshes == [1]
    doctor._collect(_cfg(), sections=["config"])
    assert refreshes == [1]
