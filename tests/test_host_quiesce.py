"""Host quiet mode (bh-d1d87j): ``bh host quiesce on|off|status`` and the one guard that
``bh work check|submit|merge|finish``, ``just attest`` and ``just remote-attest`` run first.

Every case passes the state file's path (or an isolated ``BH_HOME``) and, where a timestamp is
asserted, an injected clock: nothing here sleeps or reads the real clock.

| Case | Outcome |
|---|---|
| quiet on, a new check/submit/merge/finish | refused, reason and who set it, exit 77 |
| quiet on, a run already in flight | completes; status shows it draining |
| adopt or switch | holds quiet for its duration, puts the state file back after |
| quiet off | the verb runs as today |
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest
from typer.testing import CliRunner

from beadhive import host_cli, host_runtime_adopt, work, work_merge, work_submission
from beadhive.modules.work.application import host_quiesce

_AT = datetime(2026, 12, 21, 18, 30, tzinfo=UTC)


def _clock() -> datetime:
    return _AT


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "bh-home"
    path.mkdir()
    monkeypatch.setenv("BH_HOME", str(path))
    monkeypatch.delenv("WS_HOME", raising=False)
    return path


def _state(home: Path) -> host_quiesce.QuietState:
    return host_quiesce.read_state(host_quiesce.state_path(home))


def _quiet(home: Path, reason: str = "installing 0.55", who: str = "op/release") -> None:
    host_quiesce.set_quiet(host_quiesce.state_path(home), reason=reason, set_by=who, clock=_clock)


# ---------------------------------------------------------------- the state file


def test_no_state_file_is_quiet_off_and_the_guard_passes(tmp_path: Path) -> None:
    path = tmp_path / host_quiesce.STATE_FILE
    assert host_quiesce.read_state(path).quiet is False
    assert host_quiesce.check("bh work submit", path) is None
    assert not path.exists()  # the guard only reads


def test_on_records_reason_who_and_when_and_the_guard_names_them(tmp_path: Path) -> None:
    path = tmp_path / host_quiesce.STATE_FILE
    before, after = host_quiesce.set_quiet(
        path, reason="installing 0.55", set_by="op/release", clock=_clock
    )

    assert before.quiet is False
    assert after.quiet is True
    assert host_quiesce.read_state(path) == after
    message = host_quiesce.check("bh work submit", path)
    assert message is not None
    assert "`bh work submit` refused (exit 77)" in message
    assert "reason: installing 0.55" in message
    assert "set by: op/release at 2026-12-21T18:30:00+00:00" in message


def test_off_clears_and_keeps_the_last_quiet_for_status(tmp_path: Path) -> None:
    path = tmp_path / host_quiesce.STATE_FILE
    host_quiesce.set_quiet(path, reason="installing", set_by="op/a", clock=_clock)

    before, cleared = host_quiesce.clear(path, cleared_by="op/b", clock=_clock)

    assert before.quiet and cleared
    state = host_quiesce.read_state(path)
    assert state.quiet is False
    assert (state.reason, state.set_by, state.cleared_by) == ("installing", "op/a", "op/b")
    assert host_quiesce.check("bh work check", path) is None
    # Off again is a no-op that writes nothing.
    mtime = path.stat().st_mtime_ns
    assert host_quiesce.clear(path, cleared_by="op/b")[1] is False
    assert path.stat().st_mtime_ns == mtime


def test_a_token_clear_leaves_someone_elses_quiet_on(tmp_path: Path) -> None:
    path = tmp_path / host_quiesce.STATE_FILE
    _, first = host_quiesce.set_quiet(path, reason="adopt", set_by="adopt", clock=_clock)
    host_quiesce.set_quiet(path, reason="mine now", set_by="op/release", clock=_clock)

    _, cleared = host_quiesce.clear(path, cleared_by="adopt", token=first.token)

    assert cleared is False
    assert host_quiesce.read_state(path).reason == "mine now"


@pytest.mark.parametrize("text", ["{not json", "[]", '{"quiet": "yes"}'])
def test_an_unreadable_state_file_is_quiet_and_off_rewrites_it(tmp_path: Path, text: str) -> None:
    path = tmp_path / host_quiesce.STATE_FILE
    path.write_text(text, encoding="utf-8")

    message = host_quiesce.check("bh work merge", path)
    assert message is not None and "unreadable" in message

    assert host_quiesce.clear(path, cleared_by="op")[1] is True
    assert host_quiesce.check("bh work merge", path) is None


# ---------------------------------------------------------------- held (adopt, switch)


def test_held_sets_quiet_for_the_body_and_leaves_no_file_behind(tmp_path: Path) -> None:
    path = tmp_path / host_quiesce.STATE_FILE
    with host_quiesce.held("host runtime adopt", path, clock=_clock) as owned:
        assert owned is not None
        message = host_quiesce.check("bh work submit", path)
        assert message is not None and "host runtime adopt in progress" in message
    assert not path.exists()
    assert sorted(p.name for p in tmp_path.iterdir()) == []


def test_held_restores_an_earlier_quiets_record_exactly(tmp_path: Path) -> None:
    path = tmp_path / host_quiesce.STATE_FILE
    host_quiesce.set_quiet(path, reason="earlier", set_by="op", clock=_clock)
    host_quiesce.clear(path, cleared_by="op", clock=_clock)
    before = path.read_bytes()

    with host_quiesce.held("host runtime switch", path, clock=_clock):
        assert host_quiesce.read_state(path).quiet

    assert path.read_bytes() == before


def test_held_restores_even_when_the_body_raises(tmp_path: Path) -> None:
    path = tmp_path / host_quiesce.STATE_FILE
    with pytest.raises(RuntimeError), host_quiesce.held("host runtime adopt", path):
        raise RuntimeError("adopt failed")
    assert host_quiesce.read_state(path).quiet is False


def test_held_under_an_operators_quiet_leaves_it_on(tmp_path: Path) -> None:
    path = tmp_path / host_quiesce.STATE_FILE
    host_quiesce.set_quiet(path, reason="maintenance", set_by="op", clock=_clock)
    before = path.read_bytes()

    with host_quiesce.held("host runtime adopt", path) as owned:
        assert owned is None

    assert path.read_bytes() == before


def test_an_on_during_held_takes_ownership_and_stays_on(tmp_path: Path) -> None:
    path = tmp_path / host_quiesce.STATE_FILE
    with host_quiesce.held("host runtime switch", path):
        host_quiesce.set_quiet(path, reason="keep it quiet", set_by="op", clock=_clock)
    state = host_quiesce.read_state(path)
    assert state.quiet and state.reason == "keep it quiet"


# ---------------------------------------------------------------- in flight / draining


def _run(run_id: str, *, host: str = "h1", pid: int = 100, bead: str = "bh-a") -> dict:
    return {
        "run_id": run_id,
        "bead": bead,
        "phase": "submit",
        "owner": {"host": host, "pid": pid},
        "started_at": "2026-12-21T18:00:00Z",
    }


def test_in_flight_lists_this_hosts_running_runs_and_marks_dead_owners() -> None:
    ledgers = {
        Path("/hives/bh"): [_run("run-1", pid=100), _run("run-2", host="h2")],
        Path("/hives/bx"): [_run("run-3", pid=200, bead="bx-b")],
        Path("/hives/broken"): RuntimeError("unreadable ledger"),
    }

    def running(hive_dir: Path) -> list[dict]:
        value = ledgers[hive_dir]
        if isinstance(value, Exception):
            raise value
        return value

    rows = host_quiesce.in_flight(
        [("bh", Path("/hives/bh")), ("bx", Path("/hives/bx")), ("br", Path("/hives/broken"))],
        host_id="h1",
        running=running,
        pid_alive=lambda pid: pid == 100,
    )

    assert [(r["hive"], r["run_id"], r["owner_alive"]) for r in rows] == [
        ("bh", "run-1", True),
        ("bx", "run-3", False),
    ]
    quiet = host_quiesce.QuietState(quiet=True, reason="r", set_by="op")
    payload = host_quiesce.status_payload(quiet, rows)
    assert payload["draining"] is True
    lines = host_quiesce.status_lines(payload)
    assert "draining: 1 validation run(s) in flight" in lines
    assert any("run-3" in line and "owner gone" in line for line in lines)
    # Only dead owners left: drained, not draining.
    assert host_quiesce.status_payload(quiet, rows[1:])["draining"] is False
    off = host_quiesce.status_payload(host_quiesce.QuietState(quiet=False), rows)
    assert off["draining"] is False


# ---------------------------------------------------------------- the lifecycle verbs


_VERBS = [
    (["check", "bh-x"], work_submission, "impl_check", "bh work check"),
    (["submit", "bh-x"], work_submission, "impl_submit", "bh work submit"),
    (["merge", "bh-x"], work_merge, "impl_merge", "bh work merge"),
    (["finish", "bh-x"], work_merge, "impl_finish", "bh work finish"),
]


@pytest.mark.parametrize(("argv", "module", "impl", "verb"), _VERBS, ids=lambda v: str(v))
def test_quiet_on_refuses_a_new_lifecycle_verb_with_reason_who_and_exit_77(
    home: Path, monkeypatch: pytest.MonkeyPatch, argv, module, impl, verb
) -> None:
    started: list[str] = []
    monkeypatch.setattr(module, impl, lambda *a, **k: started.append(impl))
    _quiet(home)

    result = CliRunner().invoke(work.app, argv)

    assert result.exit_code == host_quiesce.EXIT_QUIESCED == 77
    assert f"`{verb}` refused" in result.output
    assert "reason: installing 0.55" in result.output
    assert "set by: op/release" in result.output
    assert started == []


@pytest.mark.parametrize(("argv", "module", "impl", "verb"), _VERBS, ids=lambda v: str(v))
def test_quiet_off_runs_the_verb_as_today(
    home: Path, monkeypatch: pytest.MonkeyPatch, argv, module, impl, verb
) -> None:
    started: list[str] = []
    monkeypatch.setattr(module, impl, lambda *a, **k: started.append(impl))
    _quiet(home)
    host_quiesce.clear(host_quiesce.state_path(home), cleared_by="op")

    result = CliRunner().invoke(work.app, argv)

    assert result.exit_code == 0, result.output
    assert started == [impl]
    assert "quiet" not in result.output


def test_a_check_already_running_when_quiet_goes_on_completes(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def run_check(*_args, **_kwargs) -> None:
        _quiet(home, reason="install mid-run")  # the operator quiets the host mid-run

    monkeypatch.setattr(work_submission, "impl_check", run_check)
    runner = CliRunner()

    in_flight = runner.invoke(work.app, ["check", "bh-x"])
    assert in_flight.exit_code == 0, in_flight.output

    next_one = runner.invoke(work.app, ["check", "bh-x"])
    assert next_one.exit_code == 77
    assert "install mid-run" in next_one.output


# ---------------------------------------------------------------- bh host quiesce


def test_quiesce_on_status_off_round_trip(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        host_cli,
        "_quiesce_in_flight",
        lambda: [{**_run("run-1"), "hive": "bh", "pid": 100, "owner_alive": True}],
    )
    runner = CliRunner()

    on = runner.invoke(
        host_cli.app, ["quiesce", "on", "--reason", "installing 0.55", "--as", "op/release"]
    )
    assert on.exit_code == 0, on.output
    assert "quiet: on" in on.output and "set by: op/release" in on.output

    status = runner.invoke(host_cli.app, ["quiesce", "status", "--json"])
    payload = json.loads(status.stdout)
    assert payload["quiet"] is True and payload["draining"] is True
    assert payload["reason"] == "installing 0.55"
    assert [run["run_id"] for run in payload["in_flight"]] == ["run-1"]
    assert "token" not in payload

    again = runner.invoke(host_cli.app, ["quiesce", "on", "--reason", "still", "--as", "op/b"])
    assert "quiet was already on (set by op/release); now owned by op/b" in again.output

    off = runner.invoke(host_cli.app, ["quiesce", "off", "--as", "op/b"])
    assert off.exit_code == 0, off.output
    assert "quiet: off" in off.output
    assert _state(home).quiet is False

    off_again = runner.invoke(host_cli.app, ["quiesce", "off"])
    assert off_again.exit_code == 0 and "quiet was already off" in off_again.output


def test_quiesce_on_needs_a_reason(home: Path) -> None:
    result = CliRunner().invoke(host_cli.app, ["quiesce", "on"])
    assert result.exit_code == 2
    assert _state(home).quiet is False


# ---------------------------------------------------------------- adopt and switch hold quiet


def test_switch_holds_quiet_for_its_duration_and_restores(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[str | None] = []

    def delegate(subcommand, args, *, target=None):
        seen.append(host_quiesce.check("bh work submit", host_quiesce.state_path(home)))
        raise host_cli.typer.Exit(0)

    monkeypatch.setattr(host_cli, "_runtime_delegate", delegate)

    result = CliRunner().invoke(host_cli.app, ["runtime", "switch", "2.0.0"])

    assert result.exit_code == 0, result.output
    (message,) = seen
    assert message is not None and "host runtime switch in progress" in message
    assert not host_quiesce.state_path(home).exists()


class _Adopted:
    action = "adopted"
    release = "2.0.0"
    unit = "bh-host-daemon"
    notes: list[str] = []

    def as_dict(self) -> dict:
        return {"action": self.action}


@pytest.mark.parametrize("outcome", ["adopted", "refused"])
def test_adopt_holds_quiet_for_its_duration_and_restores_however_it_ends(
    home: Path, monkeypatch: pytest.MonkeyPatch, outcome: str
) -> None:
    seen: list[bool] = []

    def adopt(*_args, **_kwargs):
        seen.append(_state(home).quiet)
        if outcome == "refused":
            raise host_runtime_adopt.AdoptRefused("no")
        return _Adopted()

    monkeypatch.setattr(host_runtime_adopt, "default_seams", lambda home, wheel=None: object())
    monkeypatch.setattr(host_runtime_adopt, "adopt", adopt)

    result = CliRunner().invoke(host_cli.app, ["runtime", "adopt", "--json"])

    assert result.exit_code == (0 if outcome == "adopted" else 1), result.output
    assert seen == [True]
    assert not host_quiesce.state_path(home).exists()


def test_adopt_under_an_operators_quiet_leaves_it_on(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _quiet(home, reason="operator install")
    monkeypatch.setattr(host_runtime_adopt, "default_seams", lambda home, wheel=None: object())
    monkeypatch.setattr(host_runtime_adopt, "adopt", lambda *a, **k: _Adopted())

    result = CliRunner().invoke(host_cli.app, ["runtime", "adopt", "--json"])

    assert result.exit_code == 0, result.output
    state = _state(home)
    assert state.quiet and state.reason == "operator install"


# ---------------------------------------------------------------- the attest recipes' guard


def test_the_guard_entry_exits_0_off_and_77_quiet(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / host_quiesce.STATE_FILE
    argv = ["guard", "--verb", "just attest", "--state", str(path)]
    assert host_quiesce.main(argv) == 0

    host_quiesce.set_quiet(path, reason="installing", set_by="op", clock=_clock)
    assert host_quiesce.main(argv) == 77
    assert "`just attest` refused" in capsys.readouterr().err


@pytest.mark.reads_repo(paths=["justfile"])
@pytest.mark.parametrize("recipe", ["attest", "remote-attest"])
def test_the_attest_recipes_run_the_guard_first(recipe: str) -> None:
    text = (Path(__file__).resolve().parents[1] / "justfile").read_text(encoding="utf-8")
    body = text.split(f"\n{recipe}:\n", 1)[1]
    first = body.splitlines()[0].strip()
    assert first == (
        "@uv run --locked python -m beadhive.modules.work.application.host_quiesce"
        f' guard --verb "just {recipe}"'
    )
