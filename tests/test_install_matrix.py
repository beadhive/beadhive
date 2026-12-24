"""scripts/install_matrix.py: the install-matrix legs and their summary (bh-62jgil).

A fake runner stands in for gh, brew, curl, cargo-binstall and bh, so every stage, every failure
path and the summary are proved locally without the network or a real install.
"""

from __future__ import annotations

import dataclasses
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


def _index(*versions: str, yanked: bool = False) -> str:
    names = [f"beadhive-{v}-py3-none-any.whl" for v in versions]
    return json.dumps({"files": [{"filename": n, "yanked": yanked} for n in names]})


class Clock:
    """Injected time: `sleep` is the only thing that moves it."""

    def __init__(self) -> None:
        self.now = 0.0
        self.slept: list[float] = []

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        self.now += seconds


class Index:
    """Answers the polls in order, repeating the last answer; an exception is raised."""

    def __init__(self, *answers: str | Exception) -> None:
        self.answers = list(answers) or [_index(VERSION)]
        self.polls = 0

    def __call__(self) -> str:
        answer = self.answers[min(self.polls, len(self.answers) - 1)]
        self.polls += 1
        if isinstance(answer, Exception):
            raise answer
        return answer


def _wait(index: Index | None = None, clock: Clock | None = None, timeout: int = 60):
    clock = clock or Clock()
    return im.PyPIWait(timeout, 20, index or Index(), clock, clock.sleep)


def _ctx(tmp: Path, route: str, target: str, host: FakeHost, wait=None) -> object:
    return im.Context(
        route,
        target,
        TAG,
        tmp / "home",
        tmp / "work",
        host,
        {"PATH": "/usr/bin", "GH_TOKEN": "planted-dummy"},
        wait or _wait(),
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
            _wait(),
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
            payload = {"UV_NO_CACHE"} if argv[1:] == ["config", "path"] else set()
            assert set(env) == payload | {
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
                    _wait(),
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
                    route,
                    target,
                    TAG,
                    sub / "h",
                    sub / "w",
                    FakeHost(sub),
                    {"PATH": "/usr/bin"},
                    _wait(),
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


#: uv 0.12.1's output when the index it read lacks the pin, and a newer uv's (Homebrew's).
UV_MISS = (
    "  × No solution found when resolving dependencies:\n"
    f"  ╰─▶ Because there is no version of beadhive=={VERSION} and you require\n"
    f"      beadhive=={VERSION}, we can conclude that your requirements are\n"
    "      unsatisfiable.\n"
)
UV_MISS_NEW = (
    "error: No solution found when resolving dependencies\n"
    f"  cause: Because there is no version of beadhive=={VERSION} and you require "
    f"beadhive=={VERSION}, we can conclude that your requirements are unsatisfiable.\n"
)
UV_WRAPPED = f"  ╰─▶ Because there is no version\n      of\n      beadhive=={VERSION} and you\n"
UV_REAL = (
    "  × No solution found when resolving dependencies:\n"
    "  ╰─▶ Because there is no version of pydantic==99.0 and beadhive=="
    f"{VERSION} depends on pydantic==99.0, we can conclude that beadhive=={VERSION}\n"
    "      cannot be used.\n"
)


class UvHost(FakeHost):
    """A healthy host whose first `len(failures)` payload fetches fail with that output."""

    def __init__(self, tmp: Path, *failures: str) -> None:
        super().__init__(tmp)
        self.failures = list(failures)
        self.fetches = 0

    def __call__(self, argv, env, cwd):  # noqa: ANN001
        if list(argv)[1:] == ["config", "path"]:
            self.fetches += 1
            if self.failures:
                self.calls.append((list(argv), dict(env)))
                return im.Result(69, self.failures.pop(0))
        return super().__call__(argv, env, cwd)


def _payload(tmp: Path, host: FakeHost, wait: object) -> object:
    leg = im.run_leg(_ctx(tmp, "binstall", im.TARGETS[0], host, wait))
    return leg.stages[2]


def test_a_served_version_is_installed_without_sleeping(tmp_path: Path) -> None:
    clock, index, host = Clock(), Index(), UvHost(tmp_path)
    assert _payload(tmp_path, host, _wait(index, clock)).result == "pass"
    assert (clock.slept, index.polls, host.fetches) == ([], 1, 1)
    env = next(e for a, e in host.calls if a[1:] == ["config", "path"])
    assert env["UV_NO_CACHE"] == "1"


def test_the_leg_waits_for_its_own_index_before_uv_runs(tmp_path: Path) -> None:
    clock, host = Clock(), UvHost(tmp_path)
    index = Index(_index("9.9.8"), OSError("reset"), _index("9.9.8", VERSION))
    assert _payload(tmp_path, host, _wait(index, clock)).result == "pass"
    assert (clock.slept, index.polls, host.fetches) == ([20, 20], 3, 1)


@pytest.mark.parametrize("miss", [UV_MISS, UV_MISS_NEW, UV_WRAPPED])
def test_uv_behind_the_polled_index_is_retried_within_the_bound(tmp_path: Path, miss: str) -> None:
    clock, host = Clock(), UvHost(tmp_path, miss)
    assert _payload(tmp_path, host, _wait(clock=clock)).result == "pass"
    assert (clock.slept, host.fetches) == ([20], 2)


def test_a_lasting_stale_index_is_named_and_red(tmp_path: Path) -> None:
    clock, host = Clock(), UvHost(tmp_path, *[UV_MISS] * 9)
    stage = _payload(tmp_path, host, _wait(clock=clock))
    assert stage.result == "fail"
    assert stage.detail.startswith("pypi-version-absent-on-leg: ")
    assert "there is no version of beadhive==9.9.9" in stage.detail
    assert (clock.slept, host.fetches) == ([20, 20, 20], 4)  # 60 s bound, no more


@pytest.mark.parametrize(
    ("index", "reason"),
    [
        (Index(_index("9.9.8")), "pypi-version-absent-on-leg: "),
        (Index(_index(VERSION, yanked=True)), "pypi-version-absent-on-leg: "),
        (Index(OSError("down")), "pypi-index-unreachable-on-leg: "),
        (Index("<html>"), "pypi-index-unreachable-on-leg: "),
    ],
)
def test_a_version_the_leg_never_sees_is_never_installed(
    tmp_path: Path, index: Index, reason: str
) -> None:
    clock, host = Clock(), UvHost(tmp_path)
    stage = _payload(tmp_path, host, _wait(index, clock))
    assert stage.result == "fail" and stage.detail.startswith(reason)
    assert host.fetches == 0 and clock.now == 60


@pytest.mark.parametrize("output", [UV_REAL, "error: connection reset by peer\n"])
def test_a_real_install_failure_is_red_at_once_with_uvs_message(
    tmp_path: Path, output: str
) -> None:
    clock, host = Clock(), UvHost(tmp_path, output)
    stage = _payload(tmp_path, host, _wait(clock=clock))
    assert stage.result == "fail" and "pypi-" not in stage.detail
    assert stage.detail.startswith("bh config path (payload fetch): exit 69: ")
    assert output.strip()[-60:] in stage.detail
    assert (clock.slept, host.fetches) == ([], 1)


def test_the_poll_asks_the_way_uv_does(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[list[str]] = []

    def run(argv, **_):  # noqa: ANN001
        seen.append(argv)
        return im.subprocess.CompletedProcess(argv, 0, _index(VERSION), "")

    monkeypatch.setattr(im.subprocess, "run", run)
    assert im.index_lists(im.curl_index(), VERSION)
    assert (
        f"Accept: {im.UV_ACCEPT}" in seen[0] and "Accept-Encoding: gzip, deflate, zstd" in seen[0]
    )
    assert im.UV_ACCEPT.startswith("application/vnd.pypi.simple.v1+json,")
    assert seen[0][-1] == "https://pypi.org/simple/beadhive/"


def _result(directory: Path, route: str, target: str, attempt: int, result: str, tag: str = TAG):
    """One leg artifact as download-artifact lays it out: a directory per artifact name."""
    out = directory / f"leg-{route}--{target}--attempt-{attempt}"
    out.mkdir(parents=True)
    stages = [{"name": "version", "result": result, "seconds": 1.0, "detail": f"a{attempt}"}]
    leg = im.Leg(route, target, tag, attempt=attempt).to_json()
    leg.update(result=result, stages=stages)
    (out / f"{route}--{target}.json").write_text(json.dumps(leg))


def _summary(directory: Path) -> int:
    return im.main(["summary", "--dir", str(directory), "--tag", TAG])


def _all_but(directory: Path, skip: tuple[str, str]) -> None:
    for route in im.ROUTES:
        for target in im.TARGETS:
            if (route, target) != skip:
                _result(directory, route, target, 1, "pass")


def test_a_partial_rerun_reads_each_legs_latest_attempt(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    rerun = ("brew", im.TARGETS[0])
    _all_but(tmp_path, rerun)  # the legs the re-run did not repeat still count
    _result(tmp_path, *rerun, 1, "fail")
    _result(tmp_path, *rerun, 2, "pass")
    assert _summary(tmp_path) == 0
    assert "All nine legs are green." in capsys.readouterr().out
    _result(tmp_path, *rerun, 10, "fail")  # numeric order, not the directory names'
    assert _summary(tmp_path) == 1
    assert "stage `version`: a10" in capsys.readouterr().out


def test_a_leg_with_no_result_for_this_tag_stays_red(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    absent = ("installer", im.TARGETS[2])
    _all_but(tmp_path, absent)
    assert _summary(tmp_path) == 1
    _result(tmp_path, *absent, 1, "pass", tag="v9.9.8")
    assert _summary(tmp_path) == 1
    assert "no result" in capsys.readouterr().out


def test_workflow_keeps_every_attempt_and_bounds_the_leg_wait() -> None:
    text = WORKFLOW.read_text()
    leg = text.split("\n  leg:\n", 1)[1].split("\n  report:\n", 1)[0]
    report = text.split("\n  report:\n", 1)[1]
    assert (
        "name: leg-${{ matrix.route }}--${{ matrix.target }}--attempt-${{ github.run_attempt }}"
        in leg
    )
    assert "pattern: leg-*" in report and "merge-multiple" not in report
    assert '--attempt "$GITHUB_RUN_ATTEMPT"' in leg
    assert '--pypi-wait-timeout "$TIMEOUT" --pypi-wait-interval "$INTERVAL"' in leg
    for key in ("TIMEOUT", "INTERVAL"):
        assert f"inputs.pypi_wait_{key.lower()}_seconds || env.PYPI_WAIT_{key}_SECONDS" in leg
    job = int(re.search(r"timeout-minutes:\s*(\d+)", leg).group(1)) * 60
    assert job - int(re.search(r'PYPI_WAIT_TIMEOUT_SECONDS: "(\d+)"', text).group(1)) >= 1500


# --- the Homebrew formula behind the release (bh-ge7tmv) ----------------------------------------

PUBLISHED = "2026-12-24T00:42:44Z"
RUN_ID = 51475580836
RUN_URL = f"https://github.com/beadhive/homebrew-tap/actions/runs/{RUN_ID}"
BUMP_PAGE = "https://github.com/beadhive/homebrew-tap/actions/workflows/bump.yml"
NOT_ACQUIRED = "The job was not acquired by Runner of type hosted even after multiple attempts"


def _formula(version: str) -> str:
    root = f"https://github.com/beadhive/beadhive/releases/download/v{version}"
    return (
        "class Beadhive < Formula\n"
        f'  url "{root}/sha256.sum"\n'
        "  on_macos do\n"
        '    resource "shim" do\n'
        '      url "https://github.com/beadhive/beadhive/releases/download/v0.0.1/a.tar.xz"\n'
        "    end\n  end\nend\n"
    )


def _job(name: str, conclusion: str, job_id: int = 1, ran: bool = True) -> dict:
    """A jobs-API entry shaped like the real ones of bump runs 51475580836 and 51252511772."""
    return {
        "id": job_id,
        "name": name,
        "status": "completed",
        "conclusion": conclusion,
        "runner_id": 1000007558 if ran else 0,
        "steps": [{"name": "Set up job"}] if ran else [],
    }


MACOS, LINUX = "pour (macos-26)", "pour (ubuntu-latest, ghcr.io/homebrew/brew:main, --privileged)"
NO_RUNNER_JOBS = [
    _job("render", "success", 1),
    _job(MACOS, "cancelled", 2, ran=False),
    _job(LINUX, "success", 3),
    _job("commit", "skipped", 4, ran=False),
]
POUR_FAILED_JOBS = [_job("render", "success", 1), _job(LINUX, "failure", 3)]
SIBLING_JOBS = [_job(MACOS, "cancelled", 2, ran=False), _job(LINUX, "failure", 3)]


class Tap:
    """Fake GitHub API.  `formula` and `runs` answer in order, repeating the last answer."""

    def __init__(
        self,
        *formula: str | Exception,
        run: str | None = "in_progress",
        jobs: list | None = None,
        notes: str | Exception = NOT_ACQUIRED,
        runs: list | None = None,
    ) -> None:
        self.formula = Index(*(formula or (_formula("9.9.8"),)))
        entry = {
            "id": RUN_ID,
            "created_at": "2026-12-24T00:43:00Z",
            "status": "in_progress" if run == "in_progress" else "completed",
            "conclusion": None if run == "in_progress" else run,
        }
        older = {**entry, "id": 1, "created_at": "2026-12-23T22:10:58Z"}
        older.update(status="completed", conclusion="failure")
        self.runs = runs if runs is not None else ([] if run is None else [entry, older])
        self.jobs, self.notes = jobs if jobs is not None else NO_RUNNER_JOBS, notes
        self.paths: list[str] = []

    def __call__(self, path: str) -> str:
        self.paths.append(path)
        if path.endswith("/contents/Formula/beadhive.rb"):
            return self.formula()
        if path.endswith(f"/releases/tags/{TAG}"):
            return json.dumps({"published_at": PUBLISHED})
        if "/workflows/bump.yml/runs" in path:
            assert "event=repository_dispatch" in path
            return json.dumps({"workflow_runs": self.runs})
        if "/jobs" in path:
            assert f"/actions/runs/{RUN_ID}/" in path
            return json.dumps({"jobs": self.jobs})
        if path.endswith("/annotations"):
            if isinstance(self.notes, Exception):
                raise self.notes
            return json.dumps([{"message": self.notes}])
        raise AssertionError(f"unexpected API path {path}")


def _check(tap: Tap, timeout: int = 1200):
    clock = Clock()
    return im.check_formula(TAG, tap, im.FormulaWait(timeout, 20, clock, clock.sleep)), clock


def test_a_formula_that_already_names_the_version_is_green_at_once() -> None:
    tap = Tap(_formula(VERSION))
    check, clock = _check(tap)
    assert (check.reason, clock.slept, len(tap.paths)) == (None, [], 1)


def test_the_formula_lands_late() -> None:
    tap = Tap(_formula("9.9.8"), _formula("9.9.8"), _formula(VERSION))
    check, clock = _check(tap)
    assert (check.reason, clock.slept) == (None, [20, 20])


def test_the_formula_never_lands() -> None:
    check, clock = _check(Tap(), timeout=60)
    assert check.reason == "homebrew-formula-behind"
    assert clock.now == 60  # the bound, no more
    for text in (VERSION, "the formula names 9.9.8", "still queued or running", RUN_URL):
        assert text in check.message
    assert "re-run the failed jobs of this install-matrix run" in check.message


def test_no_runner_assigned_is_red_at_once_and_says_so() -> None:
    check, clock = _check(Tap(run="cancelled"))
    assert check.reason == "homebrew-formula-behind" and clock.slept == []
    assert "no runner assigned" in check.message and MACOS in check.message
    assert "not confirmed" not in check.message
    assert f"gh run rerun {RUN_ID} --repo beadhive/homebrew-tap --failed" in check.message
    assert RUN_URL in check.message


@pytest.mark.parametrize("jobs", [POUR_FAILED_JOBS, SIBLING_JOBS])
def test_a_real_pour_failure_is_named_and_is_not_a_rerun(jobs: list) -> None:
    check, clock = _check(Tap(run="failure", jobs=jobs))
    assert check.reason == "homebrew-formula-behind" and clock.slept == []
    assert f"the pour test failed in `{LINUX}`" in check.message
    assert "no runner" not in check.message and "gh run rerun" not in check.message
    assert "do not just re-run" in check.message


def test_a_failed_commit_job_is_named() -> None:
    check, _ = _check(Tap(run="failure", jobs=[_job("commit", "failure")]))
    assert "job `commit` failed" in check.message


@pytest.mark.parametrize(
    ("notes", "expect"),
    [(OSError("403"), "annotation unreadable"), ("The operation was canceled.", "not confirmed")],
)
def test_an_unconfirmed_no_runner_is_said_as_such(notes: object, expect: str) -> None:
    check, _ = _check(Tap(run="cancelled", notes=notes))
    assert expect in check.message


def test_a_formula_that_lands_as_the_run_is_seen_failed_is_green() -> None:
    check, _ = _check(Tap(_formula("9.9.8"), _formula(VERSION), run="failure"))
    assert check.reason is None


def _run(run_id: int, created: str, conclusion: str | None = None, **more: object) -> dict:
    status = "completed" if conclusion else "in_progress"
    entry = {"id": run_id, "created_at": created, "status": status, "conclusion": conclusion}
    return {**entry, **more}


OLDER_FAILED = _run(1, "2026-12-23T22:10:58Z", "failure")


class Listings(Tap):
    """A Tap whose bump-run listing changes between polls, repeating the last one."""

    def __init__(self, *listings: list, **kwargs: object) -> None:
        super().__init__(_formula("9.9.8"), _formula("9.9.8"), _formula(VERSION), runs=[], **kwargs)
        self.listings = list(listings)

    def __call__(self, path: str) -> str:
        if "/workflows/bump.yml/runs" in path and self.listings:
            self.runs = self.listings.pop(0) if len(self.listings) > 1 else self.listings[0]
        return super().__call__(path)


def test_an_older_releases_failed_run_does_not_stop_the_wait() -> None:
    ours = _run(RUN_ID, "2026-12-24T00:43:00Z")
    check, clock = _check(Listings([OLDER_FAILED], [ours, OLDER_FAILED]))
    assert (check.reason, clock.slept) == (None, [20, 20])


def test_the_newest_run_since_publishing_wins() -> None:
    first = _run(2, "2026-12-24T00:43:00Z", "failure")
    second = _run(RUN_ID, "2026-12-24T00:50:00Z")
    check, clock = _check(Listings([second, first, OLDER_FAILED]))
    assert (check.reason, clock.slept) == (None, [20, 20])

    # And the other way round: the newest one failed, so it is the one reported.
    first = _run(2, "2026-12-24T00:43:00Z")
    second = _run(RUN_ID, "2026-12-24T00:50:00Z", "failure")
    check, clock = _check(Listings([first, second], jobs=POUR_FAILED_JOBS))
    assert check.reason == "homebrew-formula-behind" and clock.slept == []
    assert RUN_URL in check.message


@pytest.mark.parametrize("status", ["queued", "in_progress"])
def test_a_failed_run_being_re_run_does_not_stop_the_wait(status: str) -> None:
    again = _run(RUN_ID, "2026-12-24T00:43:00Z", status=status, run_attempt=2)
    check, clock = _check(Listings([again, OLDER_FAILED]))
    assert (check.reason, clock.slept) == (None, [20, 20])


@pytest.mark.parametrize(
    ("runner_id", "steps"),
    [(1000007558, [{"name": "Set up job"}]), (0, [{"name": "Set up job"}]), (1000007558, [])],
)
def test_a_cancelled_job_that_had_a_runner_or_a_step_is_not_unassigned(
    runner_id: int, steps: list
) -> None:
    ran = {**_job(MACOS, "cancelled", 2), "runner_id": runner_id, "steps": steps}
    for jobs in ([ran], [ran, _job("pour (other)", "cancelled", 5, ran=False)]):
        check, _ = _check(Tap(run="cancelled", jobs=jobs))
        assert f"`{MACOS}`" in check.message and "was cancelled" in check.message
        assert "no runner" not in check.message and "gh run rerun" not in check.message


@pytest.mark.parametrize("answer", [OSError("503"), "class Beadhive < Formula\nend\n"])
def test_a_formula_never_read_is_unreadable_not_behind(answer: object) -> None:
    check, clock = _check(Tap(answer), timeout=40)
    assert check.reason == "homebrew-formula-unreadable" and clock.now == 40
    assert "behind" not in check.message and "never read" in check.message


def test_a_later_read_failure_does_not_forget_the_formula_was_behind() -> None:
    check, _ = _check(Tap(_formula("9.9.8"), OSError("503")), timeout=40)
    assert check.reason == "homebrew-formula-behind"


def test_a_newer_formula_is_ahead() -> None:
    check, clock = _check(Tap(_formula("9.9.10")))
    assert check.reason == "homebrew-formula-ahead" and clock.slept == []
    assert "9.9.10" in check.message


@pytest.mark.parametrize(
    ("tap", "expect"),
    [
        (Tap(run=None), "no bump run was found"),
        (Tap(run="success"), "succeeded but the formula is still behind"),
        (Tap(run="startup_failure", jobs=[]), "concluded startup_failure"),
    ],
)
def test_other_causes_are_named(tap: Tap, expect: str) -> None:
    check, _ = _check(tap, timeout=40)
    assert check.reason == "homebrew-formula-behind" and expect in check.message


def test_an_unreadable_run_links_the_bump_workflow() -> None:
    class NoRuns(Tap):
        def __call__(self, path: str) -> str:
            if "/actions/" in path:
                raise OSError("403")
            return super().__call__(path)

    check, _ = _check(NoRuns(), timeout=40)
    assert "could not be read" in check.message and BUMP_PAGE in check.message


def test_the_formula_command_annotates_summarises_and_exits(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    summary = tmp_path / "summary.md"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    argv = ["formula", "--tag", TAG, "--wait-timeout", "0", "--wait-interval", "20"]
    monkeypatch.setattr(im, "gh_api", lambda env: Tap(run="cancelled"))
    assert im.main(argv) == 1
    assert "::error title=homebrew-formula-behind::" in capsys.readouterr().out
    assert RUN_URL in summary.read_text()
    monkeypatch.setattr(im, "gh_api", lambda env: Tap(_formula("9.9.10")))
    assert im.main(argv) == 0
    assert "::warning title=homebrew-formula-ahead::" in capsys.readouterr().out
    monkeypatch.setattr(im, "gh_api", lambda env: Tap(_formula(VERSION)))
    assert im.main(argv) == 0


def _brew_leg(tmp: Path, host: FakeHost, tap: Tap):
    ctx = _ctx(tmp, "brew", im.TARGETS[2], host)
    return im.run_leg(dataclasses.replace(ctx, api=tap))


def _installed(host: FakeHost) -> bool:
    return any(a[:2] == ["brew", "install"] for a, _ in host.calls)


@pytest.mark.parametrize(
    ("version", "result"), [("9.9.8", "formula-behind"), ("9.9.10", "formula-ahead")]
)
def test_a_brew_leg_reports_a_wrong_formula_apart_from_a_failed_install(
    tmp_path: Path, version: str, result: str
) -> None:
    host = FakeHost(tmp_path)
    tap = Tap(_formula(version), run="cancelled")
    leg = _brew_leg(tmp_path, host, tap)
    assert leg.result == result and not _installed(host)
    assert [s.result for s in leg.stages] == [result, "skipped", "skipped", "skipped"]
    assert leg.stages[0].detail.startswith(f"homebrew-{result}: ")
    assert tap.formula.polls == 1  # one read, no wait on the runner
    text = im.render_summary([leg.to_json()], TAG)
    assert f"**{result}**" in text and f"stage `install`: homebrew-{result}" in text
    if result == "formula-behind":
        assert "no runner assigned" in leg.stages[0].detail


@pytest.mark.parametrize("formula", [_formula(VERSION), OSError("503")])
def test_a_real_brew_failure_is_a_plain_fail(tmp_path: Path, formula: object) -> None:
    host = FakeHost(tmp_path, fail="brew install")
    leg = _brew_leg(tmp_path, host, Tap(formula))
    assert leg.result == "fail" and leg.stages[0].result == "fail"
    assert "homebrew-formula" not in leg.stages[0].detail


def test_an_unreadable_formula_lets_the_version_check_decide(tmp_path: Path) -> None:
    good = _brew_leg(tmp_path / "a", FakeHost(tmp_path / "a"), Tap(OSError("503")))
    assert good.result == "pass"
    bad = _brew_leg(tmp_path / "b", FakeHost(tmp_path / "b", version="9.9.8"), Tap(OSError("503")))
    assert bad.result == "fail" and bad.stages[1].result == "fail"


def _jobs() -> dict[str, str]:
    body = WORKFLOW.read_text().split("\njobs:\n", 1)[1]
    parts = re.split(r"^  ([a-z]+):\n", body, flags=re.M)
    return dict(zip(parts[1::2], parts[2::2], strict=True))


def test_only_the_brew_legs_wait_on_homebrew() -> None:
    jobs = _jobs()
    assert set(jobs) == {"resolve", "formula", "leg", "brew", "report"}
    assert "route: [installer, binstall]" in jobs["leg"]
    assert "needs: resolve\n" in jobs["leg"] and "formula" not in jobs["leg"]
    assert "needs: resolve\n" in jobs["formula"] and "needs: [resolve, formula]" in jobs["brew"]
    assert "if: ${{ !cancelled() && needs.resolve.result == 'success' }}" in jobs["brew"]
    assert "needs: [resolve, leg, brew]" in jobs["report"]
    assert "name: brew (${{ matrix.target }})" in jobs["brew"]
    assert "name: leg-brew--${{ matrix.target }}--attempt-${{ github.run_attempt }}" in jobs["brew"]
    assert '--attempt "$GITHUB_RUN_ATTEMPT"' in jobs["brew"]
    for target in im.TARGETS:
        assert target in jobs["brew"]


def test_the_formula_job_is_bounded_and_outlives_its_wait() -> None:
    text = WORKFLOW.read_text()
    head, job = text.split("\njobs:\n", 1)[0], _jobs()["formula"]
    bound = int(re.search(r'FORMULA_WAIT_TIMEOUT_SECONDS: "(\d+)"', head).group(1))
    assert bound == 1200
    assert int(re.search(r"timeout-minutes:\s*(\d+)", job).group(1)) * 60 >= bound + 300
    for key in ("TIMEOUT", "INTERVAL"):
        assert f"inputs.formula_wait_{key.lower()}_seconds || env.FORMULA_WAIT_{key}_SECONDS" in job
    assert 'formula --tag "$TAG" --wait-timeout "$TIMEOUT" --wait-interval "$INTERVAL"' in job
    for body in _jobs().values():  # untrusted values reach script text only through env
        for script in re.findall(r"run: \|\n((?:          .*\n|\n)+)", body):
            assert "${{" not in script
