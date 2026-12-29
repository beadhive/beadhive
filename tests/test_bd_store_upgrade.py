"""A bd 1.4.x on a store that was not upgraded is named by bh (bh-63drij).

The refusals are RECORDED from bd 1.4.0 and 1.4.2 (both print these) on stores made by bd 1.3.4;
no real bd runs here. ``test_bd_floor_real_store_int.py`` runs the same probe on a real store.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest
import typer

from beadhive import bd_version, dolt_health, hive_ready, setup, work_lifecycle

NEW = "bd version 1.4.0 (98652e20e)"
OLD = "bd version 1.3.4 (7ef2fd05e)"

# `bd sql --json`, a store with no remote (stderr)
SQL_REFUSAL = """{
  "error": "database schema is at v66; this bd requires v74 (8 pending migration(s)), and bd no \
longer migrates a database without explicit consent",
  "schema_version": 1
}"""
# `bd sql --json`, a store with a remote; 1.4.x puts its own notices before the JSON
REMOTE_REFUSAL = """Smart gate (BD_SMART_GATE): auto-applying 8 pending deterministic schema \
migrations to a remote-backed database (v66, remote at same version).
{
  "error": "refusing to auto-apply 8 pending schema migrations to a remote-backed database (v66 \
-\\u003e v74): migrating clones independently forks the schema (#4259)",
  "schema_version": 1
}"""
READ_REFUSAL = (
    "Error: failed to open database: schema version mismatch: database is at v66, binary expects "
    "v74; bd does not migrate a database without explicit consent"
)
WRITE_REFUSAL = "This database is at schema v66; this bd release uses schema v74."
UNREADABLE = "Error: failed to open database: Dolt server unreachable at 127.0.0.1:1"


def _no_probe(_hive):
    raise AssertionError("the store must not be probed here")


@pytest.fixture
def hive(tmp_path):
    (tmp_path / ".beads").mkdir()
    (tmp_path / ".beads" / "metadata.json").write_text('{"dolt_mode": "server"}')
    return tmp_path


def _bd_answers(monkeypatch, *, stdout="", stderr="", returncode=1):
    calls = []

    def run(argv, **_kw):
        calls.append(argv)
        return SimpleNamespace(stdout=stdout, stderr=stderr, returncode=returncode)

    monkeypatch.setattr(dolt_health, "run", run)
    return calls


@pytest.mark.parametrize(
    ("bd", "schema", "fit"),
    [
        ((1, 3, 4), 66, bd_version.StoreFit.OK),
        ((1, 3, 4), 74, bd_version.StoreFit.BD_TOO_OLD),
        ((1, 4, 0), 74, bd_version.StoreFit.OK),
        ((1, 4, 2), 66, bd_version.StoreFit.STORE_NOT_UPGRADED),
        (None, 66, bd_version.StoreFit.UNKNOWN),
        ((1, 4, 0), None, bd_version.StoreFit.UNKNOWN),
    ],
)
def test_store_fit(bd, schema, fit):
    assert bd_version.store_fit(bd, schema) is fit


@pytest.mark.parametrize("refusal", [SQL_REFUSAL, REMOTE_REFUSAL, READ_REFUSAL, WRITE_REFUSAL])
def test_each_recorded_refusal_gives_the_advice(monkeypatch, hive, refusal):
    calls = _bd_answers(monkeypatch, stderr=refusal)

    advice = dolt_health.store_upgrade_advice(hive, NEW)

    assert "schema v66" in advice and "one way" in advice
    assert "Push and back up first" in advice
    assert f"bd -C {hive} migrate schema" in advice
    assert dolt_health.UPGRADE_GUIDE_URL in advice
    assert len(calls) == 1 and "migrate" not in calls[0]  # one read, never an upgrade


def test_the_recording_probe_still_cannot_read_a_store_this_bd_cannot_open(monkeypatch, hive):
    """Doctor, backup and migration keep "unknown": only the advice asks for the old schema."""
    _bd_answers(monkeypatch, stderr=SQL_REFUSAL)
    assert dolt_health.probe_server_schema_version(hive).version is None


@pytest.mark.parametrize(
    "answer",
    [
        {"stderr": UNREADABLE},
        {"stderr": "database is at v74, binary knows up to v66"},
        {"stdout": '[{"max_version": 74}]', "returncode": 0},
        {"stdout": "not json", "returncode": 0},
    ],
)
def test_an_upgraded_or_unreadable_store_gets_no_advice(monkeypatch, hive, answer):
    _bd_answers(monkeypatch, **answer)
    assert dolt_health.store_upgrade_advice(hive, NEW) is None


@pytest.mark.parametrize("line", [OLD, "bd version 1.4.0 (dev)", ""])
def test_no_probe_under_an_older_or_untagged_bd(hive, line):
    assert dolt_health.store_upgrade_advice(hive, line, store_schema=_no_probe) is None


def test_no_bd_call_where_there_is_no_store(monkeypatch, tmp_path):
    calls = _bd_answers(monkeypatch, stderr=SQL_REFUSAL)
    assert dolt_health.store_upgrade_advice(tmp_path, NEW) is None
    assert calls == []


def test_setup_check_names_the_case_for_the_hive_at_cwd(monkeypatch, hive):
    _bd_answers(monkeypatch, stderr=SQL_REFUSAL)
    monkeypatch.setattr(
        setup, "run", lambda *a, **k: SimpleNamespace(returncode=0, stdout=f"{hive}\n")
    )
    assert "needs an upgrade" in setup.store_upgrade_advisory(NEW)
    assert setup.store_upgrade_advisory(OLD) is None


def test_hive_ready_warns_and_says_so_without_verbose(monkeypatch, hive):
    monkeypatch.setattr(dolt_health, "store_upgrade_advice", lambda root: "the advice")
    check = hive_ready._store_upgrade_check(hive)
    assert (check.required, check.state, check.detail) == (False, "warn", "the advice")

    result = hive_ready.ReadinessResult(
        True, "zf", (hive_ready.ReadinessCheck(*check),), diagnostics=()
    )
    payload = hive_ready._readiness_payload(result, verbose=False)
    assert "the advice" in payload["text"]
    assert payload["exit_code"] == 0  # a warning: the exit code is what it was


@pytest.fixture
def claim_world(monkeypatch, hive):
    monkeypatch.setattr(
        work_lifecycle,
        "_work",
        lambda: SimpleNamespace(
            worktree=SimpleNamespace(locate=lambda *a: (None, hive, None, None)),
        ),
    )
    asked = []

    def advise(main):
        asked.append(main)
        return "the advice"

    monkeypatch.setattr(dolt_health, "store_upgrade_advice", advise)
    return asked


def test_a_failed_claim_adds_the_advice_and_keeps_the_exit(claim_world, capsys):
    def refused(*_a):
        raise typer.Exit(1)

    with pytest.raises(typer.Exit) as caught:
        work_lifecycle._naming_unupgraded_store(refused)({}, "", "zf-1,zf-2", "dev/x")

    assert caught.value.exit_code == 1
    assert "the advice" in capsys.readouterr().err


def test_a_claim_that_works_checks_nothing(claim_world, capsys):
    work_lifecycle._naming_unupgraded_store(lambda *_a: None)({}, "", "zf-1", "dev/x")
    assert claim_world == [] and capsys.readouterr().err == ""


def test_an_embedded_store_is_read_without_a_server(monkeypatch, hive):
    (hive / ".beads" / "metadata.json").write_text('{"dolt_mode": "embedded"}')
    _bd_answers(monkeypatch, stderr=UNREADABLE)
    monkeypatch.setattr(
        dolt_health,
        "probe_raw_schema_version",
        lambda *_a, **_k: dolt_health.SchemaProbeResult(66, "raw"),
    )
    assert "schema v66" in dolt_health.store_upgrade_advice(hive, NEW)


def test_a_notice_beside_an_answer_that_succeeded_is_not_a_refusal(monkeypatch, hive):
    _bd_answers(monkeypatch, stdout="not json", stderr=REMOTE_REFUSAL, returncode=0)
    assert dolt_health.store_upgrade_advice(hive, NEW) is None


def test_the_printed_command_quotes_a_path_with_a_space(monkeypatch, tmp_path):
    (tmp_path / "a b" / ".beads").mkdir(parents=True)
    advice = dolt_health.store_upgrade_advice(tmp_path / "a b", NEW, store_schema=lambda _h: 66)
    assert f"bd -C '{tmp_path}/a b' migrate schema" in advice


@pytest.mark.parametrize("kind", ["single", "group", "collapse"])
def test_every_kind_of_claim_adds_the_advice_when_it_fails(monkeypatch, hive, capsys, kind):
    def refused(*_a, **_k):
        raise typer.Exit(1)

    work = SimpleNamespace(
        work_logic=SimpleNamespace(opt_str=lambda value: value),
        guard=SimpleNamespace(guard_capability=lambda *a, **k: None),
        work_intake=SimpleNamespace(load_hooks=refused if kind == "single" else lambda _c: None),
        work_group=SimpleNamespace(claim_group=refused, claim_collapsed=refused),
        worktree=SimpleNamespace(locate=lambda *a: (None, hive, None, None)),
    )
    monkeypatch.setattr(work_lifecycle, "_work", lambda: work)
    monkeypatch.setattr(work_lifecycle, "admit_memory", lambda _c: None)
    monkeypatch.setattr(dolt_health, "store_upgrade_advice", lambda main: "the advice")

    with pytest.raises(typer.Exit):
        if kind == "single":
            work_lifecycle.claim_single_bead({}, "", "zf-1", "dev/x")
        else:
            work_lifecycle.claim(
                bead="",
                as_="dev/x",
                group="zf-1,zf-2" if kind == "group" else "",
                collapse="zf-9" if kind == "collapse" else "",
                hive="",
                preview=False,
                as_json=False,
            )

    assert "the advice" in capsys.readouterr().err


def test_a_claim_on_a_hive_that_does_not_exist_says_so_once(monkeypatch, capsys):
    def locate(*_a):
        typer.echo("✗ no hive matching 'nosuch'", err=True)
        raise typer.Exit(1)

    monkeypatch.setattr(
        work_lifecycle,
        "_work",
        lambda: SimpleNamespace(worktree=SimpleNamespace(locate=locate)),
    )
    with pytest.raises(typer.Exit):
        work_lifecycle._naming_unupgraded_store(locate)({}, "nosuch", "zf-1", "dev/x")

    assert capsys.readouterr().err.count("no hive matching") == 1
