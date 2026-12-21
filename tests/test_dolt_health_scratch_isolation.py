"""bh-nzprm1: the local-bd schema scratch probe runs bd ISOLATED from the host's shared-server
setup, is bounded, reports failures instead of hanging, and can never create a database on a
server.

Every bd/dolt here is a FAKE script on PATH. The fake bd fails loudly (it never blocks) when it
sees a server-selecting env name, a global bd config under HOME/XDG, or a server flag — so a
regression of the isolation turns the probe red instead of reaching a real server. The poisoned
environment uses planted dummy values only. No real sleeps: the hang case injects the bounded
runner's own timeout exception.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

from beadhive import dolt_health
from beadhive.run import ChildTimeout

#: Server-selecting names a host can carry (from bd's own help and this repo's usage). Values are
#: planted dummies.
_POISON_ENV = {
    "BEADS_DOLT_SHARED_SERVER": "1",
    "BEADS_DOLT_SERVER_HOST": "192.0.2.1",
    "BEADS_DOLT_SERVER_PORT": "3308",
    "BEADS_DOLT_SERVER_SOCKET": "/nonexistent/planted.sock",
    "BEADS_DOLT_SERVER_USER": "planted-user",
    "BEADS_DOLT_PASSWORD": "planted-dummy-password",
    "BEADS_DOLT_SERVER_MODE": "1",
    "BEADS_DOLT_SERVER_DATABASE": "planted_db",
    "BEADS_DIR": "/nonexistent/planted/.beads",
    "BEADS_SHARED_SERVER_DIR": "/nonexistent/planted/shared",
    "BEADS_CREDENTIALS_FILE": "/nonexistent/planted/creds",
    "BD_NON_INTERACTIVE": "1",
    "DOLT_ROOT_PATH": "/nonexistent/planted/dolt",
}

_FAKE_BD = """#!{python}
import json, os, sys
from pathlib import Path

LOG = {log!r}
MODE = Path({mode!r}).read_text().strip()
SERVER_FLAGS = {server_flags!r}
argv = sys.argv[1:]
with open(LOG, "a") as fh:
    fh.write(json.dumps({{
        "tool": "bd", "argv": argv, "env_names": sorted(os.environ),
        "HOME": os.environ.get("HOME"), "XDG_CONFIG_HOME": os.environ.get("XDG_CONFIG_HOME"),
        "cwd": os.getcwd(),
    }}) + "\\n")
leaked = sorted(k for k in os.environ if k.startswith(("BEADS_", "BD_", "DOLT_")))
if leaked:
    print("fake bd: server env seen: " + ",".join(leaked), file=sys.stderr)
    sys.exit(97)
home = Path(os.environ.get("HOME", "/"))
xdg = Path(os.environ.get("XDG_CONFIG_HOME", str(home / ".config")))
for cfg in (home / ".beads", home / ".config" / "bd", xdg / "bd"):
    if cfg.exists():
        print("fake bd: global bd config seen: " + str(cfg), file=sys.stderr)
        sys.exit(98)
for arg in argv:
    flag = arg.split("=", 1)[0]
    if flag in SERVER_FLAGS or flag.startswith(("--server-", "--proxied-server")):
        print("fake bd: server flag seen: " + flag, file=sys.stderr)
        sys.exit(96)
if argv[:1] != ["init"]:
    print("fake bd: only `init` is expected, got " + " ".join(argv), file=sys.stderr)
    sys.exit(2)
if MODE == "fail":
    print("Warning: harmless advisory", file=sys.stderr)
    print("Error: planted init failure", file=sys.stderr)
    sys.exit(1)
prefix = argv[argv.index("--prefix") + 1]
beads = Path.cwd() / ".beads"
(beads / "embeddeddolt" / prefix / ".dolt").mkdir(parents=True)
mode = "server" if MODE == "server" else "embedded"
(beads / "metadata.json").write_text(json.dumps({{"dolt_mode": mode, "dolt_database": prefix}}))
"""

_FAKE_DOLT = """#!{python}
import json, os, sys

LOG = {log!r}
argv = sys.argv[1:]
with open(LOG, "a") as fh:
    fh.write(json.dumps({{"tool": "dolt", "argv": argv, "env_names": sorted(os.environ),
                         "HOME": os.environ.get("HOME")}}) + "\\n")
leaked = sorted(k for k in os.environ if k.startswith(("BEADS_", "BD_", "DOLT_")))
if leaked or "sql-server" in argv or "--data-dir" not in argv:
    print("fake dolt: refused", file=sys.stderr)
    sys.exit(97)
print(json.dumps({{"rows": [{{"max_version": 74}}]}}))
"""


class FakeTools:
    def __init__(self, root: Path) -> None:
        self.bin = root / "fakebin"
        self.bin.mkdir()
        self.log = root / "calls.jsonl"
        self.mode_file = root / "mode"
        self.set_mode("ok")
        fields = {
            "python": sys.executable,
            "log": str(self.log),
            "mode": str(self.mode_file),
            "server_flags": list(dolt_health.SERVER_INIT_FLAGS),
        }
        for name, template in (("bd", _FAKE_BD), ("dolt", _FAKE_DOLT)):
            path = self.bin / name
            path.write_text(template.format(**fields))
            path.chmod(0o755)

    def set_mode(self, mode: str) -> None:
        self.mode_file.write_text(mode)

    def calls(self) -> list[dict]:
        if not self.log.exists():
            return []
        return [json.loads(line) for line in self.log.read_text().splitlines()]


@pytest.fixture
def poisoned_host(tmp_path, monkeypatch):
    """A host whose environment AND global config both select the shared server, with the fake
    bd/dolt first on PATH and the OS temp dir under tmp_path (so cleanup is observable)."""
    tools = FakeTools(tmp_path)
    home = tmp_path / "operator-home"
    (home / ".beads").mkdir(parents=True)
    (home / ".beads" / "config.yaml").write_text("dolt:\n  shared-server: true\n")
    (home / ".config" / "bd").mkdir(parents=True)
    (home / ".config" / "bd" / "config.yaml").write_text("dolt:\n  shared-server: true\n")
    for name, value in _POISON_ENV.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(home / ".config"))
    monkeypatch.setenv("PATH", f"{tools.bin}{os.pathsep}{os.environ.get('PATH', '')}")
    systmp = tmp_path / "systmp"
    systmp.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(systmp))
    tools.home = home
    tools.systmp = systmp
    return tools


def _assert_isolated_call(call: dict, operator_home: Path) -> None:
    assert not [n for n in call["env_names"] if n.startswith(("BEADS_", "BD_", "DOLT_"))]
    assert call["HOME"] and Path(call["HOME"]) != operator_home
    assert not Path(call["HOME"]).is_relative_to(operator_home)


# ---- the fake is a real detector (control) ---------------------------------------------------


def test_fake_bd_fails_on_server_env_and_on_global_config(poisoned_host, tmp_path):
    """Control: run the fake bd directly with the poisoned host's env — it must refuse. Without
    this, a fake that never checked anything would make every isolation test vacuous."""
    bd = str(poisoned_host.bin / "bd")
    work = tmp_path / "w"
    work.mkdir()
    argv = [bd, *dolt_health.scratch_init_args("x")]
    res = subprocess.run(argv, cwd=work, env=dict(os.environ), capture_output=True, text=True)
    assert res.returncode == 97
    clean = {k: v for k, v in os.environ.items() if not k.startswith(("BEADS_", "BD_", "DOLT_"))}
    res = subprocess.run(argv, cwd=work, env=clean, capture_output=True, text=True)
    assert res.returncode == 98  # operator HOME's global bd config


# ---- acceptance: host env/config selects the shared server -> bd sees none of it ------------


def test_probe_hides_server_env_and_global_config(poisoned_host):
    result = dolt_health._scratch_probe_local_version(30.0)

    assert result.version == 74
    assert result.reason_code is None
    assert "measured" in result.detail
    calls = poisoned_host.calls()
    assert [c["tool"] for c in calls] == ["bd", "dolt"]
    for call in calls:
        _assert_isolated_call(call, poisoned_host.home)
    bd_call = calls[0]
    assert bd_call["argv"][:1] == ["init"]
    assert bd_call["XDG_CONFIG_HOME"].startswith(str(Path(bd_call["HOME"]).parent))
    assert Path(bd_call["cwd"]).is_relative_to(Path(bd_call["HOME"]).parent)
    assert list(poisoned_host.systmp.iterdir()) == []  # the scratch dir is gone afterwards


def test_scratch_env_is_an_allowlist(tmp_path):
    base = {
        **_POISON_ENV,
        "PATH": "/x/bin",
        "LANG": "C.UTF-8",
        "LC_CTYPE": "C.UTF-8",
        "GIT_DIR": "/elsewhere/.git",
        "UNRELATED_TOKEN_NAME": "planted",
        "HOME": "/operator",
    }
    env = dolt_health.scratch_probe_env(tmp_path, base)
    assert env["PATH"] == "/x/bin"
    assert env["LC_CTYPE"] == "C.UTF-8"
    assert not [k for k in env if k.startswith(dolt_health.SERVER_ENV_PREFIXES)]
    assert "GIT_DIR" not in env and "UNRELATED_TOKEN_NAME" not in env
    for name in ("HOME", "XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_RUNTIME_DIR", "TMPDIR"):
        assert Path(env[name]).is_relative_to(tmp_path)
        assert Path(env[name]).is_dir()


# ---- acceptance: bd hangs anyway -> bounded, "probe failed" with the reason ------------------


def test_hung_bd_is_bounded_and_reported(poisoned_host, monkeypatch):
    seen = {}

    def hung(cmd, **kw):
        seen.update(kw)
        raise ChildTimeout("bd init exceeded 7s and was TERMINATED")

    monkeypatch.setattr(dolt_health, "bounded", hung)
    result = dolt_health._scratch_probe_local_version(7.0)

    assert seen["timeout"] == 7.0
    assert seen["exact_env"] is True
    assert result.version is None
    assert result.reason_code == dolt_health.REASON_PROBE_TIMEOUT
    assert result.detail.startswith("probe failed:")
    assert "7s" in result.detail


def test_hung_dolt_read_is_reported_not_raised(poisoned_host, monkeypatch):
    def hung_run(cmd, **kw):
        raise subprocess.TimeoutExpired(cmd, kw.get("timeout"))

    monkeypatch.setattr(dolt_health, "run", hung_run)
    result = dolt_health._scratch_probe_local_version(30.0)
    assert result.version is None
    assert result.reason_code == dolt_health.REASON_PROBE_TIMEOUT


def test_failed_init_reports_reason(poisoned_host):
    poisoned_host.set_mode("fail")
    result = dolt_health._scratch_probe_local_version(30.0)
    assert result.version is None
    assert result.reason_code == dolt_health.REASON_PROBE_FAILED
    assert result.detail.startswith("probe failed:")
    assert "planted init failure" in result.detail


def test_bounded_runner_reaps_and_raises(monkeypatch):
    """The runner the probe uses converts an expiry into ChildTimeout after reaping — exercised
    with a fake Popen whose communicate() times out (no real sleep)."""
    from beadhive import run as run_mod

    reaped = []

    class _Proc:
        pid = 4242

        def communicate(self, timeout):
            raise subprocess.TimeoutExpired("bd", timeout)

    monkeypatch.setattr(run_mod.subprocess, "Popen", lambda *a, **k: _Proc())
    monkeypatch.setattr(run_mod, "_reap_group", reaped.append)
    with pytest.raises(ChildTimeout):
        run_mod.bounded(
            ["bd", "init"], timeout=1.0, capture=True, env={"PATH": "/x"}, exact_env=True
        )
    assert len(reaped) == 1


def test_bounded_exact_env_launches_exactly_that_env(monkeypatch):
    from beadhive import run as run_mod

    seen = {}

    class _Proc:
        pid = 1
        returncode = 0

        def communicate(self, timeout):
            return "", ""

    def fake_popen(cmd, **kw):
        seen.update(kw)
        return _Proc()

    monkeypatch.setattr(run_mod.subprocess, "Popen", fake_popen)
    run_mod.bounded(["bd"], timeout=1.0, capture=True, env={"PATH": "/x"}, exact_env=True)
    assert seen["env"] == {"PATH": "/x"}
    with pytest.raises(ValueError):
        run_mod.bounded(["bd"], timeout=1.0, exact_env=True)


# ---- acceptance: server safety -- no code path can create a database on a server -------------


@pytest.mark.parametrize("mode", ["ok", "fail", "server"])
def test_no_code_path_reaches_a_server(poisoned_host, monkeypatch, mode):
    """Every launch the probe makes, on every outcome, is either an embedded `bd init` with no
    server flag or a `dolt --data-dir <scratch>` read — each with no server env and a scratch
    HOME. Nothing else is ever spawned (no `bd sql`, `bd dolt`, `dolt sql-server`)."""
    poisoned_host.set_mode(mode)
    launches = []
    real_bounded, real_run = dolt_health.bounded, dolt_health.run

    def spy_bounded(cmd, **kw):
        launches.append(("bounded", list(cmd), kw))
        return real_bounded(cmd, **kw)

    def spy_run(cmd, **kw):
        launches.append(("run", list(cmd), kw))
        return real_run(cmd, **kw)

    monkeypatch.setattr(dolt_health, "bounded", spy_bounded)
    monkeypatch.setattr(dolt_health, "run", spy_run)
    result = dolt_health._scratch_probe_local_version(30.0)

    for seam, cmd, kw in launches:
        assert kw.get("exact_env") is True, (seam, cmd)
        env = kw["env"]
        assert not [k for k in env if k.startswith(dolt_health.SERVER_ENV_PREFIXES)]
        assert not Path(env["HOME"]).is_relative_to(poisoned_host.home)
        if cmd[0] == "bd":
            assert seam == "bounded"
            assert cmd[:2] == ["bd", "init"]
            flags = {a.split("=", 1)[0] for a in cmd if a.startswith("-")}
            assert flags == {"--prefix", "--non-interactive"}
        else:
            assert cmd[0] == "dolt"
            assert cmd[1] == "--data-dir"
            assert Path(cmd[2]).is_relative_to(Path(env["HOME"]).parent)
            assert "sql-server" not in cmd
    for call in poisoned_host.calls():
        _assert_isolated_call(call, poisoned_host.home)

    if mode == "ok":
        assert result.version == 74
    else:
        assert result.version is None
        assert result.reason_code == dolt_health.REASON_PROBE_FAILED
    if mode == "server":
        # bd claimed server mode: reported, and the "store" is never queried.
        assert [c["tool"] for c in poisoned_host.calls()] == ["bd"]
        assert "server" in result.detail


@pytest.mark.parametrize(
    "extra",
    [
        ["--server"],
        ["--shared-server"],
        ["--server-host", "192.0.2.1"],
        ["--server-port=3308"],
        ["--external"],
        ["--global"],
        ["--database", "x"],
        ["--remote", "file:///nowhere"],
        ["--proxied-server"],
        ["--recreate-missing"],
    ],
)
def test_isolation_guard_refuses_server_flags_before_spawning(poisoned_host, monkeypatch, extra):
    monkeypatch.setattr(
        dolt_health, "scratch_init_args", lambda prefix: ["init", "--prefix", prefix, *extra]
    )
    monkeypatch.setattr(
        dolt_health, "bounded", lambda *a, **k: pytest.fail("bd spawned despite a server flag")
    )
    result = dolt_health._scratch_probe_local_version(30.0)
    assert result.version is None
    assert result.reason_code == dolt_health.REASON_PROBE_FAILED
    assert "refused" in result.detail
    assert poisoned_host.calls() == []


def test_isolation_guard_refuses_server_env_and_foreign_home(tmp_path):
    env = dolt_health.scratch_probe_env(tmp_path, {"PATH": "/x"})
    argv = dolt_health.scratch_init_args("p")
    dolt_health._assert_scratch_isolated(argv, env, tmp_path)  # the real shape passes
    with pytest.raises(dolt_health.ScratchIsolationError):
        dolt_health._assert_scratch_isolated(
            argv, {**env, "BEADS_DOLT_SHARED_SERVER": "1"}, tmp_path
        )
    with pytest.raises(dolt_health.ScratchIsolationError):
        dolt_health._assert_scratch_isolated(argv, {**env, "HOME": "/operator"}, tmp_path)


# ---- acceptance: cache keyed by `bd --version`; fallback labelled, never cached --------------


def _version_string(monkeypatch, value: str) -> None:
    monkeypatch.setattr(dolt_health, "_local_bd_version_string", lambda: value)


def test_measured_value_is_cached_under_the_version_string(poisoned_host, tmp_path, monkeypatch):
    cache_dir = tmp_path / "cache"
    monkeypatch.setattr(dolt_health.config, "cache_dir", lambda: cache_dir)
    _version_string(monkeypatch, "bd version 1.4.0 (planted)")
    result = dolt_health.local_bd_schema_version()
    assert result.version == 74
    cached = json.loads((cache_dir / "bd-schema-version.json").read_text())
    assert cached["bd version 1.4.0 (planted)"]["version"] == 74


def test_failure_is_not_cached_and_fallback_off_by_default(poisoned_host, tmp_path, monkeypatch):
    cache_dir = tmp_path / "cache"
    monkeypatch.setattr(dolt_health.config, "cache_dir", lambda: cache_dir)
    monkeypatch.delenv(dolt_health.ENV_SCHEMA_FALLBACK, raising=False)
    _version_string(monkeypatch, "bd version 1.4.0 (planted)")
    poisoned_host.set_mode("fail")
    result = dolt_health.local_bd_schema_version()
    assert result.version is None
    assert result.reason_code == dolt_health.REASON_PROBE_FAILED
    assert not (cache_dir / "bd-schema-version.json").exists()


@pytest.mark.parametrize(
    ("version_string", "expected"),
    [("bd version 1.3.0 (a)", 66), ("bd version 1.3.4 (b)", 66), ("bd version 1.4.0 (c)", 74)],
)
def test_fallback_is_labelled_and_not_cached(
    poisoned_host, tmp_path, monkeypatch, version_string, expected
):
    cache_dir = tmp_path / "cache"
    monkeypatch.setattr(dolt_health.config, "cache_dir", lambda: cache_dir)
    monkeypatch.setenv(dolt_health.ENV_SCHEMA_FALLBACK, "1")
    _version_string(monkeypatch, version_string)
    poisoned_host.set_mode("fail")
    result = dolt_health.local_bd_schema_version()
    assert result.version == expected
    assert result.reason_code == dolt_health.REASON_FALLBACK
    assert result.detail.startswith("fallback:")
    assert "not measured" in result.detail
    assert not (cache_dir / "bd-schema-version.json").exists()


def test_fallback_unknown_release_stays_a_probe_failure(poisoned_host, tmp_path, monkeypatch):
    monkeypatch.setattr(dolt_health.config, "cache_dir", lambda: tmp_path / "cache")
    monkeypatch.setenv(dolt_health.ENV_SCHEMA_FALLBACK, "1")
    _version_string(monkeypatch, "bd version 9.9.9 (unknown)")
    poisoned_host.set_mode("fail")
    result = dolt_health.local_bd_schema_version()
    assert result.version is None
    assert result.reason_code == dolt_health.REASON_PROBE_FAILED
