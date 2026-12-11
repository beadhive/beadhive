"""`bh host runtime status|switch|confirm|rollback|prune` only delegate (bh-vukgy5).

Host runtime ADR Decision 9 and Rust ADR A13: the switch logic is the Rust pointer
primitive's. These wrappers find `bh-host-launch` (the launcher, else the one-time fallback of
docs/HOST-RUNTIME.md) and run it with the caller's arguments; they write nothing and decide
nothing. Every subprocess is an injected fake (no binary runs, no clock, no sleep), except the
optional live test, which needs a freshly built `bh` named by `BH_HOST_LAUNCH_BIN`.
"""

from __future__ import annotations

import ast
import json
import os
import subprocess
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from beadhive import host_cli
from beadhive import host_runtime_verbs as verbs

pytestmark = pytest.mark.reads_repo(
    paths=[
        "docs/schemas/host-runtime/examples/valid/release-seal.json",
        "src/beadhive/host_runtime_verbs.py",
    ]
)

_SRC = Path(verbs.__file__)
_NONCE = "0123456789abcdef0123456789abcdef"


class FakeRunner:
    """Records every call; answers with *code*."""

    def __init__(self, code: int = 0) -> None:
        self.code = code
        self.calls: list[dict[str, Any]] = []

    def __call__(self, argv, **kwargs) -> subprocess.CompletedProcess[str]:
        self.calls.append({"argv": list(argv), **kwargs})
        return subprocess.CompletedProcess(argv, self.code, "", "")


def _tree(root: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    for path in sorted(root.rglob("*")):
        rel = str(path.relative_to(root))
        if path.is_symlink():
            out[rel] = f"-> {os.readlink(path)}"
        elif path.is_file():
            out[rel] = path.read_bytes().hex()
        else:
            out[rel] = "dir"
    return out


_SEAL = json.loads(
    (
        Path(__file__).resolve().parents[1]
        / "docs/schemas/host-runtime/examples/valid/release-seal.json"
    ).read_text(encoding="utf-8")
)


def _release(home: Path, version: str, *, sealed: bool = True) -> Path:
    bh = home / "releases" / version / "bin" / "bh"
    bh.parent.mkdir(parents=True, exist_ok=True)
    bh.write_text("#!/bin/sh\n", encoding="utf-8")
    if sealed:
        (bh.parent.parent / ".bh-release").write_text(json.dumps({**_SEAL, "version": version}))
    return bh


def _launcher(home: Path) -> Path:
    launcher = home / "launcher" / "bh-host-launch"
    launcher.parent.mkdir(parents=True, exist_ok=True)
    launcher.write_text("#!/bin/sh\n", encoding="utf-8")
    return launcher


# ---------------------------------------------------------------- which program runs


def test_the_launcher_runs_when_present(tmp_path: Path) -> None:
    launcher = _launcher(tmp_path)
    _release(tmp_path, "1.0.0")
    os.symlink("releases/1.0.0", tmp_path / "current")
    run = FakeRunner()

    assert verbs.delegate(tmp_path, "confirm", ["--json"], runner=run) == 0

    (call,) = run.calls
    assert call["argv"] == ["bh-host-launch", "confirm", "--json"]
    assert call["executable"] == str(launcher)
    assert call["env"]["BH_HOME"] == str(tmp_path)
    assert call["check"] is False
    assert "capture_output" not in call and "stdout" not in call  # output passes through


def test_without_a_launcher_currents_bh_runs_as_bh_host_launch(tmp_path: Path) -> None:
    bh = _release(tmp_path, "1.0.0")
    _release(tmp_path, "2.0.0")
    os.symlink("releases/1.0.0", tmp_path / "current")
    run = FakeRunner()

    verbs.delegate(tmp_path, "switch", ["2.0.0"], target="2.0.0", runner=run)

    assert run.calls[0]["executable"] == str(bh)
    assert run.calls[0]["argv"][0] == "bh-host-launch"


def test_without_current_the_switch_targets_bh_runs(tmp_path: Path) -> None:
    bh = _release(tmp_path, "2.0.0")
    run = FakeRunner()

    verbs.delegate(tmp_path, "switch", ["2.0.0"], target="2.0.0", runner=run)

    assert run.calls[0]["executable"] == str(bh)


def test_an_unsealed_release_is_never_run(tmp_path: Path) -> None:
    _release(tmp_path, "2.0.0", sealed=False)
    run, said = FakeRunner(), []

    code = verbs.delegate(
        tmp_path, "switch", ["2.0.0"], target="2.0.0", runner=run, echo_err=said.append
    )

    assert code == verbs.EXIT_NO_LAUNCHER
    assert run.calls == []


def test_nothing_to_run_is_refused_and_runs_nothing(tmp_path: Path) -> None:
    run, said = FakeRunner(), []

    code = verbs.delegate(tmp_path, "prune", [], runner=run, echo_err=said.append)

    assert code == verbs.EXIT_NO_LAUNCHER == 1
    assert run.calls == []
    assert "stage a release first" in said[0]


@pytest.mark.parametrize("code", [0, 1, 2, 3, 4, 5, 74])
def test_the_exit_code_passes_through(tmp_path: Path, code: int) -> None:
    _launcher(tmp_path)
    assert verbs.delegate(tmp_path, "rollback", [], runner=FakeRunner(code)) == code


def test_only_the_five_subcommands_are_delegated(tmp_path: Path) -> None:
    for name in ("reconcile", "hold", "stage"):
        with pytest.raises(ValueError):
            verbs.delegate(tmp_path, name, runner=FakeRunner())


# ---------------------------------------------------------------- the CLI only delegates

_CASES = [
    (["status"], ["status"]),
    (["status", "--json"], ["status", "--json"]),
    (["switch", "2.0.0"], ["switch", "2.0.0"]),
    (
        ["switch", "2.0.0", "--nonce", _NONCE, "--state", "confirmed", "--json"],
        ["switch", "2.0.0", "--nonce", _NONCE, "--state", "confirmed", "--json"],
    ),
    (["confirm"], ["confirm"]),
    (
        ["confirm", "--nonce", _NONCE, "--state", "held", "--json"],
        ["confirm", "--nonce", _NONCE, "--state", "held", "--json"],
    ),
    (["rollback"], ["rollback"]),
    (
        ["rollback", "--reason", "bad-build", "--check-timeout", "30", "--json"],
        ["rollback", "--reason", "bad-build", "--check-timeout", "30", "--json"],
    ),
    (["prune"], ["prune"]),
    (
        ["prune", "--dry-run", "--reference-release", "1.0.0", "--reference-release", "0.9.0"],
        ["prune", "--dry-run", "--reference-release", "1.0.0", "--reference-release", "0.9.0"],
    ),
]


@pytest.mark.parametrize(("cli", "want"), _CASES, ids=lambda v: " ".join(v))
def test_each_verb_runs_exactly_its_subcommand_and_writes_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, cli: list[str], want: list[str]
) -> None:
    launcher = _launcher(tmp_path)
    _release(tmp_path, "1.0.0")
    os.symlink("releases/1.0.0", tmp_path / "current")
    run = FakeRunner(3)
    monkeypatch.setattr(subprocess, "run", run)
    monkeypatch.setenv("BH_HOME", str(tmp_path))
    before = _tree(tmp_path)

    result = CliRunner().invoke(host_cli.app, ["runtime", *cli])

    assert result.exit_code == 3, result.output
    (call,) = run.calls  # status with nothing to repair runs status alone
    assert call["argv"] == ["bh-host-launch", *want]
    assert call["executable"] == str(launcher)
    assert _tree(tmp_path) == before


def test_status_repairs_through_reconcile_then_runs_status(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _launcher(tmp_path)
    _release(tmp_path, "1.0.0")
    _release(tmp_path, "2.0.0")
    os.symlink("releases/2.0.0", tmp_path / "current")
    record = {
        "format": 1,
        "nonce": _NONCE,
        "from": "1.0.0",
        "to": "2.0.0",
        "started_at": "2026-12-04T19:40:00Z",
        "gate_s": 600,
        "attempt": {"n": 1, "ready": None},
        "failures": 0,
        "state": "rolled-back",
        "reason": "operator-rollback",
    }
    (tmp_path / "switch.json").write_text(json.dumps(record), encoding="utf-8")
    run, said = FakeRunner(), []

    assert verbs.status(tmp_path, runner=run, echo_err=said.append) == 0

    assert [c["argv"][1] for c in run.calls] == ["reconcile", "status"]
    assert "reconcile exited 0" in said[0]


def test_status_with_nothing_to_run_reports_the_readers_view(tmp_path: Path) -> None:
    out: list[str] = []
    run = FakeRunner()

    assert verbs.status(tmp_path, as_json=True, runner=run, echo=out.append) == 0

    assert run.calls == []
    payload = json.loads(out[0])
    assert payload["launcher"] is None
    assert payload["reconcile"]["row"] == "no-record"


def test_the_wrapper_module_has_no_write_or_switch_primitives() -> None:
    """Static half of "only delegate": no file write, link, rename or lock in the module."""
    forbidden = {
        "open",
        "write_text",
        "write_bytes",
        "symlink",
        "symlink_to",
        "rename",
        "replace",
        "unlink",
        "remove",
        "mkdir",
        "makedirs",
        "rmtree",
        "touch",
        "flock",
        "fsync",
    }
    tree = ast.parse(_SRC.read_text(encoding="utf-8"))
    called = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            func = node.func
            called.add(func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", ""))
    assert not (called & forbidden), called & forbidden
    # And no switch knowledge: the record's states are the primitive's business.
    text = _SRC.read_text(encoding="utf-8")
    for word in ("pending", "rolled-back", "confirmed", "switch.json"):
        assert f'"{word}"' not in text, word


# ---------------------------------------------------------------- the real primitive


def _live_binary() -> Path | None:
    candidate = os.environ.get("BH_HOST_LAUNCH_BIN")
    return Path(candidate) if candidate and os.access(candidate, os.X_OK) else None


def test_a_first_switch_through_the_wrapper_with_the_real_primitive(tmp_path: Path) -> None:
    binary = _live_binary()
    if binary is None:
        pytest.skip("no built bh (set BH_HOST_LAUNCH_BIN to a freshly built bh)")
    home = tmp_path / "home"
    for version in ("1.0.0", "2.0.0"):
        directory = home / "releases" / version
        (directory / "bin").mkdir(parents=True)
        (directory / "bin" / "bh").symlink_to(binary)
        (directory / ".inuse").touch()
        seal = {
            "format": 1,
            "version": version,
            "wire_release": "2.40.0",
            "measured_digest": "1" * 64,
            "artifact_sha256": "2" * 64,
            "target": "x86_64-unknown-linux-gnu",
            "artifact_verified": False,
            "extras": [],
            "catalog_row": None,
            "sealed_at": "2026-12-04T19:30:00Z",
        }
        (directory / ".bh-release").write_text(json.dumps(seal), encoding="utf-8")
    env = {"PATH": os.environ.get("PATH", ""), "HOME": str(tmp_path), "BH_HOME": str(home)}

    def run(argv, **kwargs):
        return subprocess.run(argv, **{**kwargs, "env": {**env, **kwargs.get("env", {})}})

    assert verbs.delegate(home, "switch", ["1.0.0"], target="1.0.0", runner=run) == 0
    assert os.readlink(home / "current") == "releases/1.0.0"
    assert (home / "launcher" / "bh-host-launch").exists()
    assert verbs.delegate(home, "switch", ["2.0.0"], target="2.0.0", runner=run) == 0
    assert json.loads((home / "switch.json").read_text())["state"] == "pending"
