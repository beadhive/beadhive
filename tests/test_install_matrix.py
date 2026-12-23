"""scripts/install_matrix.py: the install-matrix legs and their summary (bh-62jgil).

A fake runner stands in for gh, brew, curl, cargo-binstall and bh, so every stage, every failure
path and the summary are proved locally without the network or a real install.
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import re
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.reads_repo(
    paths=["scripts/install_matrix.py", ".github/workflows/install-matrix.yml"]
)

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "install_matrix.py"
WORKFLOW = Path(__file__).resolve().parents[1] / ".github" / "workflows" / "install-matrix.yml"
_spec = importlib.util.spec_from_file_location("install_matrix", SCRIPT)
assert _spec and _spec.loader
im = importlib.util.module_from_spec(_spec)
sys.modules["install_matrix"] = im
_spec.loader.exec_module(im)

TAG = "v9.9.9"
VERSION = "9.9.9"


class FakeHost:
    """Records every argv and answers like a healthy host unless told to fail."""

    def __init__(
        self,
        tmp: Path,
        *,
        fail: str | None = None,
        version: str = VERSION,
        payload: bool = True,
        hive_out: str = "x hive 'scratch' not ready for AGF",
    ) -> None:
        self.tmp, self.fail, self.version, self.payload, self.hive_out = (
            tmp,
            fail,
            version,
            payload,
            hive_out,
        )
        self.calls: list[tuple[list[str], dict[str, str]]] = []

    def __call__(self, argv, env, cwd):  # noqa: ANN001
        argv = list(argv)
        self.calls.append((argv, dict(env)))
        head = argv[0]
        key = " ".join(argv[:2])
        if self.fail and self.fail in " ".join(argv):
            return im.Result(3, "boom")
        if head == "python3":
            return im.Result(0, self._sha(argv[-1]) + "\n")
        if head == "curl":
            Path(argv[argv.index("-o") + 1]).write_bytes(b"archive")
            return im.Result(0)
        if head == "brew" and argv[1] == "--prefix":
            return im.Result(0, str(self.tmp / "brewprefix") + "\n")
        if key == "gh release":
            (self.tmp / "work").mkdir(parents=True, exist_ok=True)
            return im.Result(0)
        if head.endswith("bh"):
            sub = argv[1:]
            if sub == ["--version"]:
                return im.Result(0, self.version + "\n")
            if sub == ["config", "path"]:
                if self.payload:
                    py = Path(env["BH_HOME"]) / "payload" / VERSION / "bin" / "python"
                    py.parent.mkdir(parents=True, exist_ok=True)
                    py.write_text("")
                return im.Result(0, "cfg\n")
            if sub == ["hive", "ready"]:
                return im.Result(1, self.hive_out + "\n")
            return im.Result(0)
        return im.Result(0)

    @staticmethod
    def _sha(path: str) -> str:
        return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _ctx(tmp: Path, route: str, target: str, host: FakeHost) -> object:
    return im.Context(
        route,
        target,
        TAG,
        tmp / "home",
        tmp / "work",
        host,
        {"PATH": "/usr/bin", "GH_TOKEN": "planted-dummy"},
    )


@pytest.fixture(autouse=True)
def _pin_matches_fake(monkeypatch: pytest.MonkeyPatch) -> None:
    sha = hashlib.sha256(b"archive").hexdigest()
    monkeypatch.setattr(
        im, "BINSTALL_ASSETS", {t: (a, sha) for t, (a, _) in im.BINSTALL_ASSETS.items()}
    )


@pytest.mark.parametrize("route", im.ROUTES)
@pytest.mark.parametrize("target", im.TARGETS)
def test_every_route_and_target_goes_green(tmp_path: Path, route: str, target: str) -> None:
    leg = im.run_leg(
        im.Context(
            route,
            target,
            TAG,
            tmp_path / "h",
            tmp_path / "w",
            host := FakeHost(tmp_path),
            {"PATH": "/usr/bin", "GH_TOKEN": "d"},
        ),
        clock=iter(range(100)).__next__,
    )
    assert leg.result == "pass", leg.to_json()
    assert [s.name for s in leg.stages] == list(im.STAGES)
    assert all(s.seconds == 1 for s in leg.stages)
    argvs = [" ".join(a) for a, _ in host.calls]
    expect = {
        "installer": "gh attestation verify",
        "brew": "brew install beadhive/tap/beadhive",
        "binstall": "--git https://github.com/beadhive/beadhive --tag v9.9.9",
    }[route]
    assert any(expect in a for a in argvs)


def test_installer_verifies_before_it_installs(tmp_path: Path) -> None:
    host = FakeHost(tmp_path)
    im.run_leg(_ctx(tmp_path, "installer", im.TARGETS[0], host))
    heads = [" ".join(a[:2]) for a, _ in host.calls]
    assert heads.index("gh attestation") < heads.index(
        "sh " + str(tmp_path / "work" / "beadhive-installer.sh")
    )


def test_attestation_failure_stops_the_leg_and_names_the_stage(tmp_path: Path) -> None:
    leg = im.run_leg(
        _ctx(tmp_path, "installer", im.TARGETS[0], FakeHost(tmp_path, fail="gh attestation"))
    )
    assert leg.result == "fail"
    assert [(s.name, s.result) for s in leg.stages] == [
        ("install", "fail"),
        ("version", "skipped"),
        ("payload", "skipped"),
        ("smoke", "skipped"),
    ]
    assert "gh attestation verify" in leg.stages[0].detail


def test_wrong_version_is_red(tmp_path: Path) -> None:
    leg = im.run_leg(_ctx(tmp_path, "brew", im.TARGETS[2], FakeHost(tmp_path, version="9.9.8")))
    assert [s.result for s in leg.stages] == ["pass", "fail", "skipped", "skipped"]
    assert "'9.9.8'" in leg.stages[1].detail


def test_missing_payload_is_red(tmp_path: Path) -> None:
    leg = im.run_leg(_ctx(tmp_path, "binstall", im.TARGETS[1], FakeHost(tmp_path, payload=False)))
    assert [s.result for s in leg.stages] == ["pass", "pass", "fail", "skipped"]


def test_smoke_needs_a_hive_verdict(tmp_path: Path) -> None:
    leg = im.run_leg(
        _ctx(tmp_path, "binstall", im.TARGETS[0], FakeHost(tmp_path, hive_out="Traceback ..."))
    )
    assert leg.stages[3].result == "fail"
    ok = im.run_leg(
        _ctx(
            tmp_path / "ok",
            "binstall",
            im.TARGETS[0],
            FakeHost(tmp_path / "ok", hive_out="v hive 'scratch' ready for AGF"),
        )
    )
    assert ok.result == "pass"


def test_binstall_refuses_an_unpinned_archive(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        im, "BINSTALL_ASSETS", {t: (a, "0" * 64) for t, (a, _) in im.BINSTALL_ASSETS.items()}
    )
    leg = im.run_leg(_ctx(tmp_path, "binstall", im.TARGETS[0], FakeHost(tmp_path)))
    assert leg.stages[0].result == "fail" and "pinned" in leg.stages[0].detail


def test_bh_never_sees_the_token_or_the_runner_env(tmp_path: Path) -> None:
    host = FakeHost(tmp_path)
    im.run_leg(_ctx(tmp_path, "installer", im.TARGETS[0], host))
    for argv, env in host.calls:
        if argv[0].endswith("/bh"):
            assert "GH_TOKEN" not in env
            assert set(env) == {
                "PATH",
                "HOME",
                "BH_HOME",
                "GIT_WORKSPACE",
                "BH_SKIP_SETUP_CHECK",
                "LANG",
            }
    installer = [e for a, e in host.calls if a[0] == "sh"][0]
    assert "GH_TOKEN" not in installer


def test_summary_and_exit_code(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    for route in im.ROUTES:
        for target in im.TARGETS:
            host = FakeHost(
                tmp_path / route / target,
                fail="gh attestation" if (route, target) == ("installer", im.TARGETS[1]) else None,
            )
            leg = im.run_leg(
                im.Context(
                    route,
                    target,
                    TAG,
                    tmp_path / route / target / "h",
                    tmp_path / route / target / "w",
                    host,
                    {"PATH": "/usr/bin"},
                )
            )
            (tmp_path / f"{route}--{target}.json").write_text(json.dumps(leg.to_json()))
    assert im.main(["summary", "--dir", str(tmp_path), "--tag", TAG]) == 1
    out = capsys.readouterr().out
    assert "### Red legs" in out and "installer / aarch64-unknown-linux-gnu: stage `install`" in out
    (tmp_path / "installer--aarch64-unknown-linux-gnu.json").unlink()
    im.main(["summary", "--dir", str(tmp_path), "--tag", TAG])
    assert "**missing**" in capsys.readouterr().out


def test_all_green_summary(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    for route in im.ROUTES:
        for target in im.TARGETS:
            sub = tmp_path / "x" / route / target
            leg = im.run_leg(
                im.Context(
                    route, target, TAG, sub / "h", sub / "w", FakeHost(sub), {"PATH": "/usr/bin"}
                )
            )
            (tmp_path / f"{route}--{target}.json").write_text(json.dumps(leg.to_json()))
    assert im.main(["summary", "--dir", str(tmp_path), "--tag", TAG]) == 0
    assert "All nine legs are green." in capsys.readouterr().out


def test_tag_must_be_a_release_tag() -> None:
    with pytest.raises(ValueError):
        im.version_of("latest")


def test_pins_are_wellformed() -> None:
    assert set(im.BINSTALL_ASSETS) == set(im.TARGETS)
    for _, sha in im.BINSTALL_ASSETS.values():
        assert re.fullmatch(r"[0-9a-f]{64}", sha)


def test_workflow_matches_the_matrix_and_pins_actions() -> None:
    text = WORKFLOW.read_text()
    for target in im.TARGETS:
        assert target in text
    for route in im.ROUTES:
        assert route in text
    for line in text.splitlines():
        m = re.search(r"uses:\s*(\S+)", line)
        if m:
            assert re.search(r"@[0-9a-f]{40}$", m.group(1)), line
    assert "pull_request" not in text.split("permissions:")[0]
    assert "secrets." not in text


def test_resolve_waits_for_the_pypi_index_before_legs() -> None:
    text = WORKFLOW.read_text()
    resolve = text.split("\n  resolve:\n", 1)[1].split("\n  leg:\n", 1)[0]
    assert "needs: resolve" in text.split("\n  leg:\n", 1)[1]
    # the wait step follows tag resolution, inside resolve (so legs start only after it passes)
    assert resolve.index("id: tag") < resolve.index("Wait for the PyPI simple index")
    wait = resolve.split("Wait for the PyPI simple index", 1)[1]
    assert "https://pypi.org/simple/" in wait
    # bounded, with a named failure reason
    assert "attempts=" in wait and "seq 1" in wait
    assert "pypi-version-absent" in wait and "pypi-index-unreachable" in wait
    # the page is captured before grep -q reads it, so pipefail cannot turn a hit into a miss
    assert not re.search(r"curl[^\n]*\|\s*grep", wait)
    assert re.search(r"page=.*curl", wait) and "<<<" in wait
    # configurable: workflow-level defaults, overridable by dispatch inputs
    head = text.split("\njobs:\n", 1)[0]
    for key in ("PYPI_WAIT_TIMEOUT_SECONDS", "PYPI_WAIT_INTERVAL_SECONDS"):
        assert re.search(rf"^  {key}: \"\d+\"", head, re.M)
    assert "pypi_wait_timeout_seconds" in head and "pypi_wait_interval_seconds" in head
    # the already-served path never sleeps before its first poll
    assert wait.index("curl -fsSL") < wait.index("then sleep")
    m = re.search(r"timeout-minutes:\s*(\d+)", resolve)
    assert m and int(m.group(1)) * 60 > 900
