"""The read-only host runtime reader (bh-3tjjct) against the Rust pointer primitive's contract.

``docs/schemas/host-runtime/reconcile-cases.json`` is the shared table: the Rust test
``every_shared_reconcile_case_classifies_as_the_file_says`` builds each case's tree and checks
``status``'s row against it, and these tests build the same trees and check the Python reader
against the same rows. When a built ``bh`` is available (``BH_HOST_LAUNCH_BIN``)
the cases are also run through the real ``bh-host-launch status --json``.
No clock, no sleeps: repair is exercised through an injected runner.
"""

from __future__ import annotations

import json
import logging
import os
import subprocess
from pathlib import Path
from typing import Any

import pytest

from beadhive import host_runtime_reader as reader

pytestmark = pytest.mark.reads_repo(
    paths=[
        "docs/schemas/host-runtime/examples/invalid/**",
        "docs/schemas/host-runtime/examples/valid/**",
        "docs/schemas/host-runtime/reconcile-cases.json",
        "docs/schemas/host-runtime/runtime-v1.schema.json",
        "src/beadhive/**",
    ]
)

_REPO = Path(__file__).resolve().parents[1]
_DIR = _REPO / "docs" / "schemas" / "host-runtime"
_CASES = json.loads((_DIR / "reconcile-cases.json").read_text(encoding="utf-8"))["cases"]


def _build(home: Path, case: dict[str, Any]) -> None:
    home.mkdir(parents=True, exist_ok=True)
    if "switch_text" in case:
        (home / "switch.json").write_text(case["switch_text"], encoding="utf-8")
    elif case.get("switch_dir"):
        (home / "switch.json").mkdir()
    elif "switch" in case:
        (home / "switch.json").write_text(json.dumps(case["switch"]), encoding="utf-8")
    for which in ("current", "previous"):
        want = case[which]
        if want is None:
            continue
        if isinstance(want, str):
            os.symlink(f"releases/{want}", home / which)
        elif want["other"] == "not a symlink":
            (home / which).write_text("", encoding="utf-8")
        else:
            os.symlink(want["other"], home / which)


def _tree(root: Path) -> dict[str, str]:
    """Every entry under *root*, with file bytes and link targets, to prove nothing changed."""
    out: dict[str, str] = {}
    for path in sorted(root.rglob("*")):
        rel = str(path.relative_to(root))
        if path.is_symlink():
            out[rel] = f"-> {os.readlink(path)}"
        elif path.is_file():
            out[rel] = path.read_text(encoding="utf-8", errors="replace")
        else:
            out[rel] = "dir"
    return out


def _case_id(case: dict[str, Any]) -> str:
    return case["name"]


def _live_binary() -> Path | None:
    """A built ``bh`` named by ``BH_HOST_LAUNCH_BIN`` only: a stale ``target/`` is never used."""
    candidate = os.environ.get("BH_HOST_LAUNCH_BIN")
    return Path(candidate) if candidate and os.access(candidate, os.X_OK) else None


def test_the_cases_cover_every_row_of_the_table() -> None:
    assert {c["row"] for c in _CASES} == {
        reader.NO_RECORD,
        reader.UNREADABLE,
        reader.IN_PROGRESS,
        reader.SETTLED,
        reader.SET_CURRENT,
        reader.SET_PREVIOUS,
        reader.ABORTED,
        reader.UNRECORDED_ROLLBACK,
        reader.INCONSISTENT,
    }


@pytest.mark.parametrize("case", _CASES, ids=_case_id)
def test_python_classifies_every_shared_case_as_the_table_says(
    case: dict[str, Any], tmp_path: Path
) -> None:
    _build(tmp_path, case)
    before = _tree(tmp_path)

    got = reader.classify(tmp_path)

    assert got.row == case["row"]
    assert got.unconfirmed is case["unconfirmed"]
    assert got.frozen is case["unconfirmed"]
    assert got.locked is False  # no switch.lock in a fixture tree: read unlocked
    assert got.needs_repair is (
        case["row"] in {"set-current", "set-previous", "aborted", "unrecorded-rollback"}
    )
    assert _tree(tmp_path) == before, "classify wrote something"


@pytest.mark.parametrize("case", _CASES, ids=_case_id)
def test_the_built_rust_primitive_agrees_on_every_shared_case(
    case: dict[str, Any], tmp_path: Path
) -> None:
    binary = _live_binary()
    if binary is None:
        pytest.skip("no built bh (set BH_HOST_LAUNCH_BIN to a freshly built bh)")
    launcher = tmp_path / "bin" / "bh-host-launch"  # the shim dispatches on argv[0]
    launcher.parent.mkdir()
    launcher.symlink_to(binary)
    home = tmp_path / "home"
    _build(home, case)
    env = {"PATH": os.environ.get("PATH", ""), "BH_HOME": str(home), "HOME": str(tmp_path)}
    done = subprocess.run(
        [str(launcher), "status", "--json"], env=env, capture_output=True, text=True, check=False
    )
    assert done.returncode == 0, done.stderr
    status = json.loads(done.stdout)
    got = reader.classify(home)

    assert status["reconcile"]["row"] == got.row == case["row"]
    assert status["unconfirmed"] is got.unconfirmed
    assert status["reconcile"]["needs_repair"] is got.needs_repair
    assert status["record_status"] == got.record_status


def _examples(prefix: str, kind: str) -> list[Path]:
    return sorted((_DIR / "examples" / kind).glob(f"{prefix}*.json"))


@pytest.mark.parametrize("path", _examples("switch-", "valid"), ids=lambda p: p.name)
def test_every_valid_switch_example_is_readable(path: Path, tmp_path: Path) -> None:
    (tmp_path / "switch.json").write_text(path.read_text(encoding="utf-8"), encoding="utf-8")
    assert reader.read_record(tmp_path).kind == "record"


@pytest.mark.parametrize("path", _examples("switch-", "invalid"), ids=lambda p: p.name)
def test_every_invalid_switch_example_is_unreadable_and_frozen(path: Path, tmp_path: Path) -> None:
    (tmp_path / "switch.json").write_text(path.read_text(encoding="utf-8"), encoding="utf-8")
    got = reader.classify(tmp_path)
    assert got.row == reader.UNREADABLE
    assert got.frozen


def test_a_switch_json_that_cannot_be_read_fails_closed(tmp_path: Path) -> None:
    (tmp_path / "switch.json").mkdir()  # reading a directory fails with EISDIR
    got = reader.classify(tmp_path)
    assert got.row == reader.UNREADABLE
    assert got.frozen


def test_a_missing_record_is_not_unreadable_or_frozen(tmp_path: Path) -> None:
    got = reader.classify(tmp_path)
    assert (got.row, got.record_status, got.frozen) == (reader.NO_RECORD, "absent", False)


# ---------------------------------------------------------------- repair


class _Runner:
    """A recording stand-in for ``subprocess.run`` that may "repair" the tree."""

    def __init__(self, fix: Any = None, returncode: int = 0) -> None:
        self.calls: list[tuple[list[str], dict[str, Any]]] = []
        self.fix = fix
        self.returncode = returncode

    def __call__(self, argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        self.calls.append((argv, kwargs))
        if self.fix is not None:
            self.fix()
        return subprocess.CompletedProcess(argv, self.returncode, "", "")


def _stale(tmp_path: Path) -> dict[str, Any]:
    case = next(c for c in _CASES if c["name"] == "pending n=0, current=from")
    _build(tmp_path, case)
    return case


def _rolled_back(tmp_path: Path) -> None:
    """What ``bh-host-launch reconcile`` writes for the ``aborted`` row (the test's stand-in)."""
    path = tmp_path / "switch.json"
    record = json.loads(path.read_text(encoding="utf-8"))
    record.update(state="rolled-back", reason="aborted")
    path.write_text(json.dumps(record), encoding="utf-8")


def test_a_stale_record_is_repaired_by_the_launcher_and_reread(tmp_path: Path) -> None:
    _stale(tmp_path)
    launcher = tmp_path / "launcher" / "bh-host-launch"
    launcher.parent.mkdir()
    launcher.write_text("")
    runner = _Runner(fix=lambda: _rolled_back(tmp_path))

    got = reader.read(tmp_path, runner=runner)

    argv, kwargs = runner.calls[0]
    assert argv == ["bh-host-launch", "reconcile"]
    assert kwargs["executable"] == str(launcher)
    assert kwargs["env"]["BH_HOME"] == str(tmp_path)
    assert got.repair is not None
    assert got.repair.returncode == 0
    assert (got.classification.row, got.classification.frozen) == (reader.SETTLED, False)


def _sealed_bh(home: Path, version: str) -> Path:
    bh = home / "releases" / version / "bin" / "bh"
    bh.parent.mkdir(parents=True)
    bh.write_text("")
    seal = json.loads((_DIR / "examples" / "valid" / "release-seal.json").read_text())
    (bh.parent.parent / ".bh-release").write_text(json.dumps({**seal, "version": version}))
    return bh


def test_without_a_launcher_the_currents_bin_runs_as_bh_host_launch(tmp_path: Path) -> None:
    _stale(tmp_path)
    bh = _sealed_bh(tmp_path, "1.0.0")
    runner = _Runner()

    reader.read(tmp_path, runner=runner)

    argv, kwargs = runner.calls[0]
    assert argv == ["bh-host-launch", "reconcile"]
    assert kwargs["executable"] == str(bh)


def test_with_no_current_the_switch_targets_bin_is_the_fallback(tmp_path: Path) -> None:
    (tmp_path / "switch.json").write_text(
        json.dumps(next(c for c in _CASES if c["name"] == "pending, current=to")["switch"])
    )
    bh = _sealed_bh(tmp_path, "2.0.0")
    assert reader.launcher_command(tmp_path) == (str(bh), "bh-host-launch")


def test_an_unsealed_release_is_never_the_fallback(tmp_path: Path) -> None:
    os.symlink("releases/1.0.0", tmp_path / "current")
    bh = _sealed_bh(tmp_path, "1.0.0")
    (bh.parent.parent / ".bh-release").unlink()
    assert reader.launcher_command(tmp_path) is None
    (bh.parent.parent / ".bh-release").write_text('{"format": 1, "version": "9.9.9"}')
    assert reader.launcher_command(tmp_path) is None
    assert reader.launcher_command(tmp_path, target="1.0.0") is None


def test_no_launcher_and_no_release_repairs_nothing_and_never_raises(tmp_path: Path) -> None:
    _stale(tmp_path)
    runner = _Runner()
    got = reader.read(tmp_path, runner=runner)
    assert runner.calls == []
    assert got.repair is not None and not got.repair.ran
    assert got.classification.row == reader.ABORTED
    assert got.classification.frozen, "a still-stale pending record stays frozen"


def test_an_unsearchable_releases_directory_repairs_nothing_and_never_raises(
    tmp_path: Path,
) -> None:
    _stale(tmp_path)
    releases = tmp_path / "releases"
    releases.mkdir()
    releases.chmod(0)
    try:
        if os.access(releases, os.X_OK):
            pytest.skip("directory permissions are not enforced here (root)")
        runner = _Runner()
        got = reader.read(tmp_path, runner=runner)
        assert runner.calls == []
        assert got.repair is not None and not got.repair.ran
        assert got.classification.row == reader.ABORTED
    finally:
        releases.chmod(0o700)


def test_a_failing_or_missing_launcher_is_reported_not_raised(tmp_path: Path) -> None:
    _stale(tmp_path)
    launcher = tmp_path / "launcher" / "bh-host-launch"
    launcher.parent.mkdir()
    launcher.write_text("")

    def boom(*_: Any, **__: Any) -> Any:
        raise FileNotFoundError("exec format error")

    got = reader.read(tmp_path, runner=boom)
    assert got.repair is not None and got.repair.returncode is None
    assert "FileNotFoundError" in got.repair.output
    assert got.classification.row == reader.ABORTED


@pytest.mark.parametrize(
    "name",
    [
        "no record, no pointers",
        "pending, current=to",
        "rolled-back, current=from",
        "pending, current neither",
        "unreadable: not JSON",
    ],
)
def test_rows_that_need_no_repair_never_run_the_launcher(name: str, tmp_path: Path) -> None:
    _build(tmp_path, next(c for c in _CASES if c["name"] == name))
    runner = _Runner()
    got = reader.read(tmp_path, runner=runner)
    assert runner.calls == []
    assert got.repair is None


def test_the_reader_holds_a_shared_lock_only_when_one_exists(tmp_path: Path) -> None:
    (tmp_path / "switch.lock").write_text("")
    assert reader.classify(tmp_path).row == reader.NO_RECORD
    assert [p.name for p in tmp_path.iterdir()] == ["switch.lock"]


# ---------------------------------------------------------------- runtime.json

_DEFAULTS = reader.RuntimeSettings()


def test_defaults_match_the_schema() -> None:
    schema = json.loads((_DIR / "runtime-v1.schema.json").read_text(encoding="utf-8"))
    props = schema["properties"]
    assert _DEFAULTS.keep == props["keep"]["default"]
    assert _DEFAULTS.gate_s == props["gate_s"]["default"]
    assert _DEFAULTS.ready_timeout_s == props["ready_timeout_s"]["default"]
    assert _DEFAULTS.max_failures == props["max_failures"]["default"]
    assert _DEFAULTS.held_max == props["held_max"]["default"]
    assert (
        _DEFAULTS.frame_evidence_in_process
        is props["frame_evidence"]["properties"]["in_process"]["default"]
    )
    assert _DEFAULTS.rollout_pull is props["rollout"]["properties"]["pull"]["default"]
    assert (
        _DEFAULTS.rollout_max_unavailable
        == props["rollout"]["properties"]["max_unavailable"]["default"]
    )
    launcher = props["launcher"]["properties"]
    assert set(launcher) == set(reader._LAUNCHER_KNOBS)
    for key in reader._LAUNCHER_KNOBS:
        assert getattr(_DEFAULTS, f"launcher_{key}") == launcher[key]["default"], key


@pytest.mark.parametrize("text", [None, "", "  \n", "{}", '{"format": 1}'])
def test_an_absent_or_empty_runtime_file_is_all_defaults(text: str | None) -> None:
    got = reader.parse_runtime(text)
    assert got == _DEFAULTS
    assert got.warnings == ()


def test_known_keys_are_read_and_unknown_keys_ignored() -> None:
    text = json.dumps(
        {
            "keep": 5,
            "gate_s": 30.0,
            "held_max": 7,
            "future_knob": {"x": 1},
            "frame_evidence": {"in_process": True},
            "rollout": {"pull": True, "max_unavailable": 2},
            "launcher": {
                "poll_s": 2,
                "backoff_max_s": 60,
                "burst_window_s": 30,
                "burst_threshold": 4,
                "burst_backoff_s": 5,
                "burst_backoff_max_s": 90,
                "future": 1,
            },
        }
    )
    got = reader.parse_runtime(text)
    assert (got.launcher_poll_s, got.launcher_backoff_max_s) == (2, 60)
    assert (
        got.launcher_burst_window_s,
        got.launcher_burst_threshold,
        got.launcher_burst_backoff_s,
        got.launcher_burst_backoff_max_s,
    ) == (30, 4, 5, 90)
    assert (got.launcher_stop_grace_s, got.launcher_backoff_s) == (10, 2)
    assert (got.keep, got.gate_s, got.held_max) == (5, 30, 7)
    assert (got.ready_timeout_s, got.max_failures) == (120, 3)
    assert got.frame_evidence_in_process is True
    assert (got.rollout_pull, got.rollout_max_unavailable) == (True, 2)
    assert got.warnings == ()


@pytest.mark.parametrize(
    ("body", "key"),
    [
        ({"keep": "3"}, "keep"),
        ({"keep": -1}, "keep"),
        ({"keep": True}, "keep"),
        ({"keep": 1.5}, "keep"),
        ({"gate_s": 0}, "gate_s"),
        ({"max_failures": None}, "max_failures"),
        ({"frame_evidence": {"in_process": "yes"}}, "frame_evidence.in_process"),
        ({"frame_evidence": []}, "frame_evidence"),
        ({"rollout": {"max_unavailable": 0}}, "rollout.max_unavailable"),
        ({"rollout": {"pull": 1}}, "rollout.pull"),
        ({"launcher": {"stop_grace_s": 0}}, "launcher.stop_grace_s"),
        ({"launcher": {"backoff_s": "2"}}, "launcher.backoff_s"),
        ({"launcher": {"burst_window_s": 0}}, "launcher.burst_window_s"),
        ({"launcher": {"burst_threshold": 1.5}}, "launcher.burst_threshold"),
        ({"launcher": {"burst_backoff_s": None}}, "launcher.burst_backoff_s"),
        ({"launcher": {"burst_backoff_max_s": -3}}, "launcher.burst_backoff_max_s"),
        ({"launcher": 5}, "launcher"),
    ],
)
def test_a_bad_value_falls_back_to_its_default_and_is_named(body: dict[str, Any], key: str) -> None:
    got = reader.parse_runtime(json.dumps({"held_max": 9, **body}))
    assert got == reader.RuntimeSettings(held_max=9)
    assert len(got.warnings) == 1
    assert f"`{key}`" in got.warnings[0]


@pytest.mark.parametrize(
    "text", ["{", "[]", '"x"', '{"format": 2}', '{"format": "1"}', '{"keep": NaN}']
)
def test_a_bad_file_is_ignored_whole(text: str) -> None:
    got = reader.parse_runtime(text)
    assert got == _DEFAULTS
    assert len(got.warnings) == 1
    assert "every setting is its default" in got.warnings[0]


def test_launcher_maximums_match_the_rust_reader() -> None:
    top = 2**64 - 1
    # The unbounded keys take any value; the backoff and burst seconds stop at one day.
    got = reader.parse_runtime(
        json.dumps({"launcher": {"poll_s": top, "burst_threshold": top, "burst_backoff_s": 86400}})
    )
    assert (got.launcher_poll_s, got.launcher_burst_threshold) == (top, top)
    assert (got.launcher_burst_backoff_s, got.warnings) == (86400, ())
    for key in sorted(reader._BOUNDED_LAUNCHER_KNOBS):
        got = reader.parse_runtime(json.dumps({"launcher": {key: 86401}}))
        assert getattr(got, f"launcher_{key}") == getattr(_DEFAULTS, f"launcher_{key}")
        assert got.warnings == (
            f"runtime.json: `launcher.{key}` must be an integer from 1 to 86400; "
            f"using the default {getattr(_DEFAULTS, f'launcher_{key}')}",
        )
    props = json.loads((_DIR / "runtime-v1.schema.json").read_text())["properties"]
    for key, prop in props["launcher"]["properties"].items():
        bounded = key in reader._BOUNDED_LAUNCHER_KNOBS
        assert prop.get("maximum") == (reader.MAX_BACKOFF_S if bounded else None), key


def _without_known_home_entries(text: str) -> str:
    """*text* without doctor's ``_KNOWN_HOME_ENTRIES`` literal: a read-only name list that
    classifies the home layout and writes nothing."""
    start = text.find("_KNOWN_HOME_ENTRIES = frozenset(")
    if start < 0:
        return text
    end = text.index("\n)\n", start)
    return text[:start] + text[end:]


_WRITE_PRIMITIVES = (
    "write_text",
    "write_bytes",
    "os.replace",
    "os.rename",
    ".rename(",
    "unlink",
    "open(",
    "os.open",
    "mkstemp",
    "NamedTemporaryFile",
)


def test_python_never_writes_the_start_history() -> None:
    # The launcher's start history is bh-host-launch's alone. Only two Python modules name it:
    # doctor's read-only list of known home entries (it must not report the file as drift),
    # and the daemon's runtime alerts, which read it for `crash-looping` (bh-7r6859.4) and
    # hold no write primitive at all.
    src = Path(reader.__file__).resolve().parent
    for path in src.rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        if path.name == "doctor.py":
            assert '"start-history.json",' in text
            text = _without_known_home_entries(text)
        if path.name == "host_runtime_alerts.py":
            assert 'START_HISTORY = "start-history.json"' in text
            for primitive in _WRITE_PRIMITIVES:
                assert primitive not in text, primitive
            continue
        assert "start-history" not in text, path
        # Nor through the constant: no other module can name the file by START_HISTORY.
        assert "START_HISTORY" not in text, path


@pytest.mark.parametrize("path", _examples("runtime-", "valid"), ids=lambda p: p.name)
def test_valid_runtime_examples_have_no_warnings(path: Path) -> None:
    assert reader.parse_runtime(path.read_text(encoding="utf-8")).warnings == ()


@pytest.mark.parametrize("path", _examples("runtime-", "invalid"), ids=lambda p: p.name)
def test_invalid_runtime_examples_warn_and_never_block(path: Path) -> None:
    assert reader.parse_runtime(path.read_text(encoding="utf-8")).warnings


def test_each_read_logs_each_warning(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    (tmp_path / "runtime.json").write_text('{"keep": "x", "gate_s": 0}')
    with caplog.at_level(logging.WARNING, logger=reader.__name__):
        reader.read_runtime(tmp_path)
        reader.read_runtime(tmp_path)
    assert [r.getMessage().count("`keep`") for r in caplog.records] == [1, 0, 1, 0]
    assert len(caplog.records) == 4


def test_a_missing_or_unreadable_runtime_file_is_defaults(tmp_path: Path) -> None:
    assert reader.read_runtime(tmp_path) == _DEFAULTS
    (tmp_path / "runtime.json").mkdir()
    got = reader.read_runtime(tmp_path)
    assert got == _DEFAULTS
    assert "cannot be read" in got.warnings[0]


def test_default_home_follows_bh_home() -> None:
    assert reader.default_home({"BH_HOME": "/srv/bh"}) == Path("/srv/bh")


def test_default_home_follows_ws_home_and_skips_empty_values() -> None:
    assert reader.default_home({"WS_HOME": "/srv/ws"}) == Path("/srv/ws")
    assert reader.default_home({"BH_HOME": "/a", "WS_HOME": "/b"}) == Path("/a")
    assert reader.default_home({"BH_HOME": "", "WS_HOME": "/b"}) == Path("/b")
    assert reader.default_home({}) == Path("~/.beadhive").expanduser()


def test_runtime_whitespace_is_rusts_not_pythons() -> None:
    # \x1c is whitespace to str.strip but not to Rust's trim: it is content, so not "empty".
    assert reader.parse_runtime("\x1c").warnings
    assert reader.parse_runtime("\u00a0\n").warnings == ()


def test_deep_nesting_never_raises_from_runtime_parsing() -> None:
    got = reader.parse_runtime("[" * 200000)
    assert got == _DEFAULTS
    assert got.warnings


def test_an_unreadable_pointer_is_unreadable_and_frozen_never_an_exception(
    tmp_path: Path,
) -> None:
    (tmp_path / "current").write_text("")  # not a symlink
    assert reader.read_pointer(tmp_path / "current") == reader.Pointer("other", "not a symlink")
    locked = tmp_path / "locked"
    locked.mkdir()
    os.symlink("releases/1.0.0", locked / "current")
    locked.chmod(0)
    try:
        if os.access(locked, os.R_OK | os.X_OK):
            pytest.skip("directory permissions are not enforced here (root)")
        with pytest.raises(OSError):
            reader.read_pointer(locked / "current")  # the pointer reader itself stays strict
        got = reader.classify(locked)
        assert (got.row, got.frozen) == (reader.UNREADABLE, True)
        assert not reader.repair(locked, runner=_Runner()).ran
        assert reader.read(locked, runner=_Runner()).classification.frozen
    finally:
        locked.chmod(0o700)


def test_the_shared_lock_wait_is_bounded_by_the_injected_clock(tmp_path: Path) -> None:
    import fcntl

    (tmp_path / "switch.lock").write_text("")
    holder = os.open(tmp_path / "switch.lock", os.O_RDWR)
    fcntl.flock(holder, fcntl.LOCK_EX)
    ticks = iter(range(100))
    slept: list[float] = []
    try:
        got = reader.classify(
            tmp_path, clock=lambda: float(next(ticks)), sleep=slept.append, wait_s=3.0
        )
    finally:
        os.close(holder)
    assert got.row == reader.NO_RECORD
    assert got.locked is False
    assert len(slept) == 2, "polled until the injected clock passed the deadline, then read"


def test_live_read_repairs_a_stale_tree_through_the_real_reconcile(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    binary = _live_binary()
    if binary is None:
        pytest.skip("no built bh (set BH_HOST_LAUNCH_BIN to a freshly built bh)")
    home = tmp_path / "home"
    case = next(c for c in _CASES if c["name"] == "pending n=0, current=from")
    _build(home, case)
    for version in ("1.0.0", "2.0.0"):
        release = home / "releases" / version
        (release / "bin").mkdir(parents=True)
        (release / "bin" / "bh").write_text("")
        (release / ".inuse").write_text("")
        seal = {
            "format": 1, "version": version, "wire_release": "2.39.0",
            "measured_digest": "1" * 64, "artifact_sha256": "1" * 64,
            "target": "x86_64-unknown-linux-gnu", "artifact_verified": False,
            "extras": [], "catalog_row": None, "sealed_at": "2026-12-04T19:30:00Z",
        }  # fmt: skip
        (release / ".bh-release").write_text(json.dumps(seal))
    launcher = home / "launcher" / "bh-host-launch"
    launcher.parent.mkdir()
    launcher.symlink_to(binary)  # argv[0] names the multicall entry

    monkeypatch.setenv("HOME", str(tmp_path))  # the launcher never sees the real HOME
    got = reader.read(home)

    assert got.repair is not None and got.repair.returncode == 0, got.repair
    assert got.classification.row == reader.SETTLED
    assert json.loads((home / "switch.json").read_text())["reason"] == "aborted"


def test_a_free_lock_reads_locked(tmp_path: Path) -> None:
    (tmp_path / "switch.lock").write_text("")
    assert reader.classify(tmp_path).locked is True
