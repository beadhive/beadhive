"""The isolation port's pure parts: arguments, profiles, the environment allow-list, the scratch
root, adapter selection, the bwrap argv (bh-q41n0z, bh-6lzzdj, epic bh-6wwwg3).

No process is started here (the scratch tests make directories under ``tmp_path`` only). The live
behaviour of every adapter, through the front door and the
hermetic.sh shim, is the contract kit's (``tests/test_isolation_contract.py``); this module pins
the decisions the kit cannot reach cheaply: every fail-closed branch of the selection and the
profile schema, and the bwrap argv hermetic.sh used to build, flag for flag and in order, against
an injected host. The front door's interpreter fallback (``scripts/isolate``'s re-exec under a
Python >= 3.11) is pinned the same way, with an injected version, ``uv`` and ``execv``.
"""

from __future__ import annotations

import ast
import importlib.machinery
import importlib.util
import os
import subprocess
from pathlib import Path

import pytest
from scripts import isolation
from scripts.isolation import (
    BwrapRunner,
    IsolationConflict,
    IsolationProfile,
    IsolationProfileError,
    IsolationScratchUnwritable,
    IsolationSpec,
    IsolationUnavailable,
    IsolationUsageError,
    LiveBwrapHost,
    NoneRunner,
    UnknownIsolationAdapter,
    UnknownIsolationProfile,
)

FRONT_DOOR_PATH = Path(__file__).resolve().parents[1] / "scripts" / "isolate"
_loader = importlib.machinery.SourceFileLoader("isolate_front_door", str(FRONT_DOOR_PATH))
_front_spec = importlib.util.spec_from_loader(_loader.name, _loader)
assert _front_spec is not None
front_door = importlib.util.module_from_spec(_front_spec)
_loader.exec_module(front_door)

GATE_TOML = """\
schema = 1

[profiles.gate]
description = "test gate"
network = "loopback"
pass_env = ["PATH", "HOME"]
pass_env_prefixes = ["BH_", "GIT_"]
unset_env = ["BH_VALIDATION_FAIL_FAST"]
readonly_checkout_state = [".git", ".beads"]
toolchain_home_dirs = [".local/bin", ".local/share/uv/python"]
"""

GATE = IsolationProfile(
    name="gate",
    description="test gate",
    network="loopback",
    pass_env=("PATH", "HOME"),
    pass_env_prefixes=("BH_", "GIT_"),
    unset_env=("BH_VALIDATION_FAIL_FAST",),
    readonly_checkout_state=(".git", ".beads"),
    toolchain_home_dirs=(".local/bin", ".local/share/uv/python"),
)


def _write(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "profiles.toml"
    path.write_text(text)
    return path


# ---- arguments --------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("argv", "expected"),
    [
        (["--profile", "gate", "--", "uv", "run", "x"], ("gate", ("uv", "run", "x"))),
        (["--profile=gate", "--", "true"], ("gate", ("true",))),
        (["--profile", "gate", "--", "--", "x"], ("gate", ("--", "x"))),
    ],
)
def test_parse_args_accepts_profile_then_separator_then_command(argv, expected):
    assert isolation.parse_args(argv) == expected


@pytest.mark.parametrize(
    "argv",
    [
        [],
        ["--", "true"],
        ["--profile", "gate", "true"],
        ["--profile", "gate", "--"],
        ["--profile", "--", "true"],
        ["--profile=", "--", "true"],
        ["--bogus", "--profile", "gate", "--", "true"],
    ],
)
def test_parse_args_fails_closed_by_name(argv):
    with pytest.raises(IsolationUsageError):
        isolation.parse_args(argv)


# ---- profiles ---------------------------------------------------------------------------------


def test_a_valid_profile_file_loads(tmp_path):
    assert isolation.load_profiles(_write(tmp_path, GATE_TOML)) == {"gate": GATE}


@pytest.mark.parametrize(
    ("edit", "message"),
    [
        (lambda t: t.replace("schema = 1", "schema = 2"), "schema must be 1"),
        (lambda t: "extra = 1\n" + t, "unknown top-level keys"),
        (lambda t: t + 'surprise = "x"\n', "unknown fields ['surprise']"),
        (lambda t: t.replace('network = "loopback"\n', ""), "missing fields ['network']"),
        (lambda t: t.replace('"loopback"', '"host"'), "is not supported"),
        (lambda t: t.replace('description = "test gate"', "description = 1"), "must be a str"),
        (lambda t: t.replace('[".git", ".beads"]', '["/etc"]'), "plain relative path"),
        (lambda t: t.replace('[".git", ".beads"]', '["../x"]'), "plain relative path"),
        (lambda t: t.replace('".local/bin"', '".local//bin"'), "plain relative path"),
        (lambda t: t.replace('"BH_VALIDATION_FAIL_FAST"', '"NOT A NAME"'), "variable name"),
        (lambda t: t.replace('["PATH", "HOME"]', '["PATH", 1]'), "pass_env: every entry"),
        (lambda t: t.replace('["BH_", "GIT_"]', '["BH_", ""]'), "pass_env_prefixes: every"),
        (lambda t: t.replace('pass_env = ["PATH", "HOME"]\n', ""), "missing fields ['pass_env']"),
        (lambda t: t.replace('["BH_", "GIT_"]', '"BH_"'), "pass_env_prefixes must be a list"),
        (lambda t: t.replace("[profiles.gate]", "[nothing]"), "unknown top-level keys"),
        (lambda t: "schema = 1\n", "no [profiles.<name>] tables"),
        (lambda t: t + "[[", "is not valid TOML"),
    ],
)
def test_a_malformed_profile_file_fails_closed_by_name(tmp_path, edit, message):
    with pytest.raises(IsolationProfileError, match=message.replace("[", r"\[")):
        isolation.load_profiles(_write(tmp_path, edit(GATE_TOML)))


def test_a_missing_profile_file_or_profile_fails_closed_by_name(tmp_path):
    with pytest.raises(IsolationProfileError, match="cannot read"):
        isolation.load_profiles(tmp_path / "absent.toml")
    with pytest.raises(UnknownIsolationProfile, match="known: gate"):
        isolation.profile_named(_write(tmp_path, GATE_TOML), "lane-nobody-defined")


def test_the_env_policy_passes_only_the_allow_list_minus_unset_env():
    """Planted dummies only. A listed name and a name under a listed prefix pass; an unset name
    under a passed prefix, an unlisted name, and a name that merely starts like a prefix do not."""
    env = {
        "PATH": "/bin",
        "BH_ISOLATE_PLANTED_ALLOWED": "dummy-not-a-secret",
        "GIT_AUTHOR_NAME": "dummy",
        "BH_VALIDATION_FAIL_FAST": "1",
        "ISOLATE_PLANTED_DUMMY_TOKEN": "dummy-not-a-secret",
        "AWS_SECRET_ACCESS_KEY": "dummy-not-a-secret",
        "BH": "no-underscore",
        "GITHUB_TOKEN": "dummy-not-a-secret",
    }

    assert sorted(isolation.apply_env_policy(GATE, env)) == [
        "BH_ISOLATE_PLANTED_ALLOWED",
        "GIT_AUTHOR_NAME",
        "PATH",
    ]


# ---- the scratch root and the fence variables -------------------------------------------------


def test_the_scratch_root_is_a_fresh_writable_dir_under_the_callers_tmpdir(tmp_path):
    scratch = Path(isolation.create_scratch(str(tmp_path)))

    assert scratch.parent == tmp_path and scratch.name.startswith(isolation.SCRATCH_PREFIX)
    assert scratch.is_dir() and list(scratch.iterdir()) == [], "the write check was left behind"
    assert isolation.create_scratch(str(tmp_path)) != str(scratch)


@pytest.mark.skipif(os.geteuid() == 0, reason="root writes through a 0o500 directory")
def test_an_unwritable_tmpdir_fails_closed_by_name_naming_the_path(tmp_path):
    """The CI runner's read-only ``/var/tmp``, simulated with a 0o500 directory."""
    readonly = tmp_path / "readonly-tmp"
    readonly.mkdir()
    readonly.chmod(0o500)
    try:
        with pytest.raises(IsolationScratchUnwritable, match=f"TMPDIR={readonly}"):
            isolation.create_scratch(str(readonly))
        assert list(readonly.iterdir()) == []
    finally:
        readonly.chmod(0o700)


def test_a_missing_tmpdir_fails_closed_by_name(tmp_path):
    with pytest.raises(IsolationScratchUnwritable, match=f"TMPDIR={tmp_path / 'absent'}"):
        isolation.create_scratch(str(tmp_path / "absent"))


def test_the_fence_variables_are_home_and_the_scratch_for_tmpdir_and_xdg_runtime_dir():
    scratch = "/tmp/bh-hermetic-x"
    assert isolation.fence_variables({"HOME": "/home/u", "TMPDIR": "/host"}, scratch) == {
        "HOME": "/home/u",
        "TMPDIR": scratch,
        "XDG_RUNTIME_DIR": scratch,
    }
    assert "HOME" not in isolation.fence_variables({}, scratch)


# ---- selection --------------------------------------------------------------------------------


def _found(name, env):
    return "/usr/bin/bwrap"


def _missing(name, env):
    return None


@pytest.mark.parametrize(
    ("env", "which", "runner", "warning"),
    [
        ({}, _found, BwrapRunner, None),
        ({"BH_ISOLATION": ""}, _found, BwrapRunner, None),
        ({"BH_ISOLATION": "bwrap"}, _found, BwrapRunner, None),
        ({}, _missing, NoneRunner, "bubblewrap (bwrap) is not on PATH — running UNFENCED."),
        ({"BH_HERMETIC": "0"}, _found, NoneRunner, "DISABLED by BH_HERMETIC=0"),
        ({"BH_HERMETIC": "0", "BH_ISOLATION": "none"}, _found, NoneRunner, "BH_HERMETIC=0"),
        ({"BH_HERMETIC": "1"}, _found, BwrapRunner, None),
        ({"BH_ISOLATION": "none"}, _found, NoneRunner, "DISABLED by BH_ISOLATION=none"),
        ({"BH_ISOLATION": "none"}, _missing, NoneRunner, "DISABLED by BH_ISOLATION=none"),
    ],
)
def test_selection(env, which, runner, warning):
    selected = isolation.select_runner(env, "/repo", which=which)

    assert isinstance(selected, runner)
    if warning is not None:
        assert warning in selected.warning
    if runner is NoneRunner and "DISABLED" in (warning or ""):
        assert selected.warning.endswith("this run may write outside /repo")


@pytest.mark.parametrize(
    ("env", "which", "error"),
    [
        ({"BH_ISOLATION": "docker"}, _found, UnknownIsolationAdapter),
        ({"BH_ISOLATION": "BWRAP"}, _found, UnknownIsolationAdapter),
        ({"BH_ISOLATION": "container"}, _found, IsolationUnavailable),
        ({"BH_ISOLATION": "bwrap"}, _missing, IsolationUnavailable),
        ({"BH_HERMETIC": "0", "BH_ISOLATION": "bwrap"}, _found, IsolationConflict),
        ({"BH_HERMETIC": "0", "BH_ISOLATION": "container"}, _found, IsolationConflict),
        ({"BH_HERMETIC": "0", "BH_ISOLATION": "nope"}, _found, UnknownIsolationAdapter),
    ],
)
def test_selection_fails_closed_by_name(env, which, error):
    with pytest.raises(error):
        isolation.select_runner(env, "/repo", which=which)


def test_the_g19_warning_text_is_hermetic_sh_verbatim():
    assert isolation.MISSING_BWRAP_WARNING.splitlines() == [
        "⚠ hermetic: bubblewrap (bwrap) is not on PATH — running UNFENCED.",
        "  bwrap is Linux-only. On this platform the suite CAN write to your real HOME,",
        "  git config and hive state; see bh-njdxk for what that cost last time.",
        "  There is NO CI safety net: this repo's workflows are release-only and run no",
        "  tests, so an unfenced run here is the only run there is.",
    ]


def test_capabilities_are_the_declared_guarantee_ids():
    assert BwrapRunner("/usr/bin/bwrap").capabilities() == isolation.BWRAP_GUARANTEES
    assert NoneRunner("w").capabilities() == {"G9", "G15", "G16", "G17"}
    assert isolation.BWRAP_GUARANTEES | isolation.SELECTION_GUARANTEES == set(
        isolation.GUARANTEE_IDS
    )


def test_main_reports_front_door_errors_by_name_and_exits_125(tmp_path, capsys):
    (tmp_path / "scripts").mkdir()
    (tmp_path / isolation.PROFILES_FILE).write_text(GATE_TOML)

    argv = ["--profile", "gate", "--", "true"]
    code = isolation.main(argv, checkout=str(tmp_path), env={"BH_ISOLATION": "container"})

    assert code == isolation.FRONT_DOOR_EXIT == 125
    assert "isolate: IsolationUnavailable: BH_ISOLATION=container" in capsys.readouterr().err
    assert isolation.main(["--help"], checkout=str(tmp_path), env={}) == 0


@pytest.mark.skipif(os.geteuid() == 0, reason="root writes through a 0o500 directory")
def test_main_fails_an_unwritable_scratch_root_by_name_before_the_command_starts(tmp_path, capsys):
    """In process, with the none adapter: the command would create *marker*; the scratch check
    fails first, so no process is ever spawned (the live check, every adapter, is the kit's).
    The test profile does not pass TMPDIR: the scratch root follows the caller's TMPDIR anyway."""
    (tmp_path / "scripts").mkdir()
    (tmp_path / isolation.PROFILES_FILE).write_text(GATE_TOML)
    readonly = tmp_path / "readonly-tmp"
    readonly.mkdir()
    readonly.chmod(0o500)
    marker = tmp_path / "ran"
    env = {"BH_ISOLATION": "none", "TMPDIR": str(readonly), "PATH": os.defpath}
    try:
        argv = ["--profile", "gate", "--", "touch", str(marker)]
        code = isolation.main(argv, checkout=str(tmp_path), env=env)
    finally:
        readonly.chmod(0o700)

    assert code == isolation.FRONT_DOOR_EXIT
    err = capsys.readouterr().err
    assert "isolate: IsolationScratchUnwritable: cannot create the scratch root" in err
    assert f"TMPDIR={readonly}" in err
    assert not marker.exists()


# ---- the bwrap argv ---------------------------------------------------------------------------


class FakeHost(LiveBwrapHost):
    """Only *dirs* and *files* exist; git and cache locality answer what the test says."""

    def __init__(self, dirs=(), files=(), common="", cache=(), executable=True):
        self.dirs, self.files = set(dirs), set(files)
        self.common, self.cache, self.exec = common, list(cache), executable
        self.cache_calls: list[tuple] = []

    def exists(self, path):
        return path in self.dirs or path in self.files

    def isdir(self, path):
        return path in self.dirs

    def isfile(self, path):
        return path in self.files

    def executable(self, path):
        return self.exec

    def realpath(self, path):
        return path.replace("/link/", "/real/")

    def which(self, name, env):
        return f"/usr/bin/{name}"

    def git_common_dir(self, checkout, env):
        return self.common

    def cache_locality(self, python, application, checkout, target, env):
        self.cache_calls.append((python, application, checkout, target))
        return self.cache


SCRATCH = "/tmp/run/bh-hermetic-abc123"


def _plan(command=("true",), env=None, host=None, profile=GATE):
    env = {"HOME": "/home/u", **(env or {})}
    spec = IsolationSpec(tuple(command), "/repo", profile, env)
    return BwrapRunner("/usr/bin/bwrap", host=host or FakeHost()).plan(spec, SCRATCH)


BASE = [
    "--ro-bind", "/", "/",
    "--dev", "/dev",
    "--proc", "/proc",
    "--tmpfs", "/tmp",
    "--tmpfs", "/home/u",
    "--bind", SCRATCH, SCRATCH,
    "--bind", "/repo", "/repo",
    "--unshare-all",
    "--die-with-parent",
    "--setenv", "HOME", "/home/u",
    "--setenv", "TMPDIR", SCRATCH,
    "--setenv", "XDG_RUNTIME_DIR", SCRATCH,
    "--setenv", "BH_HERMETIC_FENCE", "1",
    "--chdir", "/repo",
]  # fmt: skip


def test_a_bare_host_gets_exactly_hermetic_sh_base_arguments():
    plan = _plan()
    assert list(plan.args) == BASE
    assert plan.warnings == ()


def test_every_optional_bind_in_hermetic_sh_order():
    """Report dir, then checkout state, the linked worktree's common dir, the toolchain, rust,
    and the uv cache: the order hermetic.sh appended them in. Pants caches are never bound."""
    home = "/home/u"
    host = FakeHost(
        dirs={
            "/link/reports",
            "/repo/.beads",
            "/repo/../main/.git",
            f"{home}/.local/share/uv/python",
            "/opt/rustup",
            f"{home}/.cargo/bin",
            f"{home}/.cache/nce",
            f"{home}/.cache/beadhive/pants",
        },
        files={"/repo/.git", f"{home}/.local/bin", f"{home}/.cache/uv"},
        common="../main/.git",
    )
    env = {"BH_TEST_REPORT_DIR": "/link/reports", "RUSTUP_HOME": "/opt/rustup"}

    plan = _plan(env=env, host=host)

    assert list(plan.args) == BASE + [
        "--dir", "/real",
        "--dir", "/real/reports",
        "--bind", "/real/reports", "/real/reports",
        "--ro-bind", "/repo/.git", "/repo/.git",
        "--ro-bind", "/repo/.beads", "/repo/.beads",
        "--ro-bind", "/repo/../main/.git", "/repo/../main/.git",
        "--ro-bind", f"{home}/.local/bin", f"{home}/.local/bin",
        "--ro-bind", f"{home}/.local/share/uv/python", f"{home}/.local/share/uv/python",
        "--ro-bind", "/opt/rustup", "/opt/rustup",
        "--ro-bind", f"{home}/.cargo/bin", f"{home}/.cargo/bin",
        "--bind", f"{home}/.cache/uv", f"{home}/.cache/uv",
    ]  # fmt: skip
    assert ".cache/nce" not in " ".join(plan.args)
    assert ".cache/beadhive/pants" not in " ".join(plan.args)


def test_a_main_clone_binds_no_common_dir_and_a_missing_one_is_skipped():
    host = FakeHost(dirs={"/repo/.git"}, common="/elsewhere/.git")
    assert "/elsewhere/.git" not in _plan(host=host).args  # .git is a directory: a main clone
    host = FakeHost(files={"/repo/.git"}, common="/gone/.git")
    assert "/gone/.git" not in _plan(host=host).args  # pointer to a common dir that is not there


@pytest.mark.parametrize(
    ("command", "application", "target"),
    [
        (("uv", "run", "pytest"), "uv", "/repo/.venv"),
        (("pnpm", "install"), "pnpm", "/repo/node_modules"),
        (("sh", "-c", "uv run x && pnpm i"), "pnpm", "/repo/node_modules"),  # pnpm wins
        (("sh", "-c", "uv run x"), "uv", "/repo/.venv"),  # a bare word in the joined argv
    ],
)
def test_cache_locality_is_asked_for_the_commands_framework(command, application, target):
    host = FakeHost()
    _plan(command=command, host=host)
    assert host.cache_calls == [("/repo/.venv/bin/python", application, "/repo", target)]


def test_cache_locality_is_not_asked_for_other_commands_and_falls_back_to_python3():
    host = FakeHost()
    _plan(command=("uvx", "thing"), host=host)
    assert host.cache_calls == []
    host = FakeHost(executable=False)
    _plan(command=("uv", "sync"), host=host)
    assert host.cache_calls[0][0] == "/usr/bin/python3"


def test_a_selected_cache_is_rebound_after_the_overlays_and_replaces_the_uv_cache_bind():
    cache = "/tmp/bh-cache/u/uv"
    host = FakeHost(dirs={cache}, files={"/home/u/.cache/uv"}, cache=[cache, "hardlink"])

    plan = _plan(command=("uv", "run", "x"), host=host)

    assert list(plan.args) == BASE + [
        "--dir", "/tmp", "--dir", "/tmp/bh-cache", "--dir", "/tmp/bh-cache/u", "--dir", cache,
        "--bind", cache, cache,
        "--setenv", "UV_CACHE_DIR", cache, "--setenv", "UV_LINK_MODE", "hardlink",
    ]  # fmt: skip
    assert plan.warnings == ()


def test_cache_locality_warnings_are_hermetic_sh_verbatim():
    host = FakeHost(cache=["/nowhere", "copy"])
    plan = _plan(command=("uv", "run"), host=host)
    assert plan.warnings == (
        "⚠ cache locality: selected cache path does not exist: /nowhere",
        "⚠ cache locality: copy fallback selected",
    )
    host = FakeHost(dirs={"/c"}, cache=["/c", "hardlink", "cross-device fallback: native"])
    assert _plan(command=("pnpm", "i"), host=host).warnings == (
        "⚠ cache locality: cross-device fallback: native",
    )


def test_a_missing_home_fails_closed_by_name():
    spec = IsolationSpec(("true",), "/repo", GATE, {})
    with pytest.raises(IsolationUnavailable, match="HOME is not set"):
        BwrapRunner("/usr/bin/bwrap", host=FakeHost()).plan(spec, SCRATCH)


# ---- the front door's interpreter fallback ---------------------------------------------------

OLD = (3, 9, 6)
ARGV = ["scripts/isolate", "--profile", "gate", "--", "true"]


class Exec(Exception):
    """Raised by the fake ``execv``: a real one never returns."""


def _python(path: Path) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("#!/bin/sh\n")
    path.chmod(0o755)
    return str(path)


def _no_uv(name, environ):
    return None


def _forbidden_run(*args, **kwargs):
    raise AssertionError("uv was consulted although an earlier candidate was usable")


def _uv(stdout: str, returncode: int = 0, calls: list | None = None):
    def run(cmd, **kwargs):
        if calls is not None:
            calls.append((cmd, kwargs))
        return subprocess.CompletedProcess(cmd, returncode, stdout=stdout)

    return run


def _ensure(checkout: Path, environ: dict, *, executable: str, which=_no_uv, run=_forbidden_run):
    execs: list = []

    def execv(path, argv):
        execs.append((path, argv))
        raise Exec(path)

    try:
        front_door.ensure_python(
            str(checkout),
            version=OLD,
            environ=environ,
            executable=executable,
            argv=ARGV,
            which=which,
            run=run,
            execv=execv,
        )
    except Exec:
        pass
    return execs


def test_a_supported_interpreter_runs_in_place_and_drops_the_tried_marker(tmp_path):
    environ = {front_door.TRIED_ENV: "/somewhere/python3.9", "KEEP": "1"}

    def execv(path, argv):
        raise AssertionError("a supported interpreter must not re-exec")

    front_door.ensure_python(
        str(tmp_path),
        version=(3, 11, 0),
        environ=environ,
        executable="/usr/bin/python3",
        argv=ARGV,
        which=_no_uv,
        run=_forbidden_run,
        execv=execv,
    )

    assert environ == {"KEEP": "1"}, "the marker must not reach the fenced command"


def test_an_old_interpreter_reexecs_under_the_checkouts_venv_first(tmp_path):
    old = _python(tmp_path / "host" / "python3")
    venv = _python(tmp_path / ".venv" / "bin" / "python")
    environ: dict = {}

    execs = _ensure(tmp_path, environ, executable=old, which=lambda *a: "/bin/uv")

    assert execs == [(venv, [venv, "-I", "-S", *ARGV])], "same argv, so the same checkout and pid"
    assert environ[front_door.TRIED_ENV].split(os.pathsep) == [
        os.path.realpath(old),
        os.path.realpath(venv),
    ]


def test_without_a_venv_the_interpreter_uv_finds_is_used_and_never_downloaded(tmp_path):
    old = _python(tmp_path / "host" / "python3")
    found = _python(tmp_path / "uv-python" / "bin" / "python3.12")
    calls: list = []
    environ = {"UV_PYTHON_DOWNLOADS": "automatic", "PATH": "/bin"}

    execs = _ensure(
        tmp_path,
        environ,
        executable=old,
        which=lambda name, env: "/bin/uv" if name == "uv" else None,
        run=_uv(found + "\n", calls=calls),
    )

    assert execs == [(found, [found, "-I", "-S", *ARGV])]
    [(cmd, kwargs)] = calls
    assert cmd[0] == "/bin/uv" and cmd[1:3] == ["python", "find"]
    assert {"--no-python-downloads", "--offline"} <= set(cmd) and cmd[-1] == ">=3.11"
    assert kwargs["env"]["UV_PYTHON_DOWNLOADS"] == "never"
    assert kwargs["env"]["UV_OFFLINE"] == "1"
    assert kwargs["stdin"] is subprocess.DEVNULL
    assert environ["UV_PYTHON_DOWNLOADS"] == "automatic", "the caller's env is not rewritten"


def _uv_raising(exc):
    def run(cmd, **kwargs):
        raise exc

    return run


@pytest.mark.parametrize(
    "run",
    [
        pytest.param(None, id="no-uv"),
        pytest.param(_uv("", returncode=2), id="uv-finds-nothing"),
        pytest.param(_uv("python3.12\n"), id="relative-path"),
        pytest.param(_uv("/does/not/exist/python3\n"), id="missing-path"),
        pytest.param(_uv_raising(OSError(8, "Exec format error")), id="uv-unrunnable"),
        pytest.param(_uv_raising(subprocess.TimeoutExpired("uv", 1)), id="uv-hangs"),
    ],
)
def test_with_no_venv_and_no_usable_uv_python_the_front_door_fails_closed_by_name(
    tmp_path, capsys, run
):
    old = _python(tmp_path / "host" / "python3")
    which = _no_uv if run is None else (lambda *a: "/bin/uv")

    with pytest.raises(SystemExit) as exit_info:
        _ensure(tmp_path, {}, executable=old, which=which, run=run or _forbidden_run)

    assert exit_info.value.code == front_door.FRONT_DOOR_EXIT == 125
    err = capsys.readouterr().err
    assert err.startswith("isolate: IsolationUnavailable: scripts/isolate needs Python >= 3.11")
    assert f"{old} is 3.9.6" in err and ".venv/bin/python" in err and "uv python find" in err


def test_a_non_executable_venv_python_is_skipped(tmp_path):
    old = _python(tmp_path / "host" / "python3")
    venv = tmp_path / ".venv" / "bin" / "python"
    venv.parent.mkdir(parents=True)
    venv.write_text("")
    found = _python(tmp_path / "uv-python" / "python3.13")

    execs = _ensure(tmp_path, {}, executable=old, which=lambda *a: "/bin/uv", run=_uv(found))

    assert [path for path, _ in execs] == [found]


def test_a_tried_interpreter_is_never_chosen_again(tmp_path):
    old = _python(tmp_path / "host" / "python3")
    venv = _python(tmp_path / ".venv" / "bin" / "python")
    found = _python(tmp_path / "uv-python" / "python3.12")
    uv = {"which": lambda *a: "/bin/uv", "run": _uv(found)}

    tried_venv = {front_door.TRIED_ENV: os.path.realpath(venv)}
    assert [p for p, _ in _ensure(tmp_path, tried_venv, executable=old, **uv)] == [found]

    both = {front_door.TRIED_ENV: os.pathsep.join([venv, found])}
    with pytest.raises(SystemExit) as exit_info:
        _ensure(tmp_path, both, executable=old, **uv)
    assert exit_info.value.code == 125


def test_a_venv_python_that_is_the_old_interpreter_itself_is_skipped(tmp_path):
    old = _python(tmp_path / "host" / "python3")
    venv = tmp_path / ".venv" / "bin" / "python"
    venv.parent.mkdir(parents=True)
    venv.symlink_to(old)

    with pytest.raises(SystemExit) as exit_info:
        _ensure(tmp_path, {}, executable=old)
    assert exit_info.value.code == 125


def test_the_reexec_chain_ends_when_every_candidate_is_still_too_old(tmp_path, capsys):
    """Every candidate turns out older than 3.11: each re-exec runs the check again under the
    next interpreter, and the chain stops after the candidates run out instead of looping."""
    host = _python(tmp_path / "host" / "python3")
    venv = _python(tmp_path / ".venv" / "bin" / "python")
    found = _python(tmp_path / "uv-python" / "python3.10")
    environ: dict = {}
    executable = host
    chain = [host]
    for _ in range(5):
        try:
            execs = _ensure(
                tmp_path,
                environ,
                executable=executable,
                which=lambda *a: "/bin/uv",
                run=_uv(found),
            )
        except SystemExit as exited:
            assert exited.code == 125
            break
        [(executable, _argv)] = execs
        chain.append(executable)
    else:
        pytest.fail(f"the re-exec chain did not end: {chain}")

    assert chain == [host, venv, found]
    assert environ[front_door.TRIED_ENV].split(os.pathsep) == [
        os.path.realpath(path) for path in chain
    ], "each interpreter is recorded once"
    assert front_door.TRIED_ENV in capsys.readouterr().err


def test_a_failed_reexec_fails_closed_by_name(tmp_path, capsys):
    old = _python(tmp_path / "host" / "python3")
    venv = _python(tmp_path / ".venv" / "bin" / "python")

    def execv(path, argv):
        raise PermissionError(13, "Permission denied")

    with pytest.raises(SystemExit) as exit_info:
        front_door.ensure_python(
            str(tmp_path),
            version=OLD,
            environ={},
            executable=old,
            argv=ARGV,
            which=_no_uv,
            run=_forbidden_run,
            execv=execv,
        )

    assert exit_info.value.code == 125
    assert f"cannot re-execute scripts/isolate under {venv}" in capsys.readouterr().err


@pytest.mark.reads_repo(paths=["scripts/isolate"])
def test_the_front_door_parses_on_python_3_9():
    """The version check is the first thing the front door runs, so the whole file has to parse
    on the old interpreters it re-executes away from. This pins the parse (3.9 grammar) and the
    ``__future__`` import its annotations need; it does not run the file under 3.9."""
    source = FRONT_DOOR_PATH.read_text()
    tree = ast.parse(source, feature_version=(3, 9))
    future = [n for n in tree.body if isinstance(n, ast.ImportFrom) and n.module == "__future__"]
    assert any(alias.name == "annotations" for n in future for alias in n.names), (
        "`X | None` annotations need `from __future__ import annotations` on 3.9"
    )


def test_a_hung_bwrap_probe_is_not_usable(monkeypatch):
    """The capability probe fails closed: a probe that times out means no usable fence."""
    monkeypatch.setattr(isolation.sys, "platform", "linux")
    monkeypatch.setattr(isolation.shutil, "which", lambda *_a, **_k: "/fake/bwrap")
    seen = {}

    def hang(argv, **kwargs):
        seen.update(kwargs)
        raise subprocess.TimeoutExpired(argv, kwargs["timeout"])

    monkeypatch.setattr(isolation.subprocess, "run", hang)

    assert isolation.bwrap_usable({"PATH": "/fake"}) is False
    assert seen["timeout"] == isolation.BWRAP_PROBE_TIMEOUT_SECONDS


# ---- the fence proof (bh-5s1ozj) --------------------------------------------------------------

ALL_PASS = "flag=pass\nhome_hidden=pass\ngit_readonly=pass\nnetwork_closed=pass\n"


@pytest.mark.parametrize(
    ("setuid_root", "restrict", "mechanism"),
    [
        (True, "1", "setuid"),
        (False, None, "userns"),
        (False, "0", "sysctl"),
        (False, "1", "apparmor"),
        (False, "", None),  # the switch exists but could not be read
        (False, "2", None),
    ],
)
def test_the_fence_mechanism_is_named_from_the_host(setuid_root, restrict, mechanism):
    assert isolation.fence_mechanism_of(setuid_root, restrict) == mechanism


def test_probe_output_reports_each_check_and_anything_else_is_not_asserted():
    out = "noise\nflag=pass\nhome_hidden=fail\ngit_readonly=skip\nnetwork_closed=maybe\n"
    assert isolation.parse_probe_output(out) == {
        "flag": True,
        "home_hidden": False,
        "git_readonly": None,
        "network_closed": None,
    }
    assert isolation.parse_probe_output("") == dict.fromkeys(isolation.FENCE_CHECKS)


def test_a_proof_is_fenced_with_a_mechanism_and_four_passing_checks():
    proof = isolation.fence_proof("bwrap", "sysctl", isolation.parse_probe_output(ALL_PASS))

    assert proof == {
        "schema": isolation.FENCE_PROOF_SCHEMA,
        "state": "fenced",
        "mechanism": "sysctl",
        "checks": dict.fromkeys(isolation.FENCE_CHECKS, True),
        "reasons": [],
        "adapters": ["bwrap"],
        "runs": 1,
    }


@pytest.mark.parametrize("check", isolation.FENCE_CHECKS)
@pytest.mark.parametrize(("result", "reason"), [("fail", "failed"), ("skip", "was not asserted")])
def test_any_check_not_holding_keeps_the_proof_unfenced_with_its_reason(check, result, reason):
    out = ALL_PASS.replace(f"{check}=pass", f"{check}={result}")
    proof = isolation.fence_proof("bwrap", "sysctl", isolation.parse_probe_output(out))

    assert proof["state"] == "unfenced"
    assert proof["reasons"] == [f"check {check} {reason}"]


@pytest.mark.parametrize("mechanism", [None, "", "not a name", "-leading-dash"])
def test_a_proof_without_a_named_mechanism_is_never_fenced(mechanism):
    proof = isolation.fence_proof("bwrap", mechanism, isolation.parse_probe_output(ALL_PASS))

    assert proof["state"] == "unfenced"
    assert proof["mechanism"] is None
    assert proof["reasons"] == ["no fence mechanism"]


def test_any_other_reason_keeps_the_proof_unfenced():
    checks = isolation.parse_probe_output(ALL_PASS)
    proof = isolation.fence_proof("bwrap", "userns", checks, ["the fence probe exited 1"])
    assert proof["state"] == "unfenced"
    assert proof["reasons"] == ["the fence probe exited 1"]


def test_the_none_adapter_proof_is_unfenced_with_reasons():
    proof = isolation.fence_proof("none", None, {}, ["no fence"])

    assert proof["state"] == "unfenced"
    assert proof["checks"] == dict.fromkeys(isolation.FENCE_CHECKS)
    assert proof["reasons"][0] == "no fence"
    assert "no fence mechanism" in proof["reasons"]


def _fenced(mechanism="sysctl"):
    return isolation.fence_proof("bwrap", mechanism, isolation.parse_probe_output(ALL_PASS))


def test_legs_merge_fenced_only_when_every_leg_is_fenced_under_one_mechanism():
    both = isolation.merge_fence_proofs(_fenced(), _fenced())
    assert (both["state"], both["mechanism"], both["runs"]) == ("fenced", "sysctl", 2)

    failing = isolation.fence_proof(
        "bwrap", "sysctl", isolation.parse_probe_output(ALL_PASS.replace("flag=pass", "flag=fail"))
    )
    for merged in (
        isolation.merge_fence_proofs(_fenced(), failing),
        isolation.merge_fence_proofs(failing, _fenced()),
    ):
        assert merged["state"] == "unfenced"
        assert merged["checks"]["flag"] is False
        assert merged["reasons"] == ["check flag failed"]

    unfenced = isolation.fence_proof("none", None, {}, ["no fence"])
    merged = isolation.merge_fence_proofs(_fenced(), unfenced)
    assert merged["state"] == "unfenced"
    assert merged["adapters"] == ["bwrap", "none"]
    assert merged["checks"] == dict.fromkeys(isolation.FENCE_CHECKS)

    mixed = isolation.merge_fence_proofs(_fenced("sysctl"), _fenced("apparmor"))
    assert mixed["state"] == "unfenced" and mixed["mechanism"] is None
    assert mixed["reasons"][0] == "the legs disagree on the mechanism: sysctl, apparmor"


def test_the_recorded_proof_merges_every_leg_of_the_run(tmp_path):
    path = str(tmp_path / "fence-proof.json")

    assert isolation.record_fence_proof(path, _fenced())["state"] == "fenced"
    second = isolation.record_fence_proof(path, _fenced())
    assert (second["state"], second["runs"]) == ("fenced", 2)
    third = isolation.record_fence_proof(path, isolation.fence_proof("none", None, {}, ["x"]))
    assert third["state"] == "unfenced" and third["runs"] == 3

    import json

    assert json.loads(Path(path).read_text()) == third


@pytest.mark.parametrize(
    "earlier",
    [
        "{not json",
        b"\xff\xfe not utf-8",
        '{"state": "fenced"}',
        '{"schema": "beadhive.fence-proof/v1", "state": "fenced", "checks": {}, "reasons": [],'
        ' "adapters": [], "runs": true}',
    ],
)
def test_an_unreadable_earlier_proof_makes_the_run_unfenced(tmp_path, earlier):
    path = tmp_path / "fence-proof.json"
    path.write_bytes(earlier if isinstance(earlier, bytes) else earlier.encode())

    written = isolation.record_fence_proof(str(path), _fenced())

    assert written["state"] == "unfenced"
    assert f"an earlier fence proof in {path} is unreadable" in written["reasons"]


def test_an_unwritable_proof_is_a_warning_not_a_failure(tmp_path, capsys):
    path = str(tmp_path / "absent-dir" / "fence-proof.json")
    isolation._report_fence_proof(path, _fenced())
    assert f"isolate: cannot record the fence proof in {path}" in capsys.readouterr().err


class ProbeHost(FakeHost):
    """A FakeHost whose probe answers *stdout* and records what it was asked to run."""

    def __init__(self, stdout=ALL_PASS, status=0, mechanism="sysctl", **kwargs):
        super().__init__(**kwargs)
        self.stdout, self.status, self.mechanism = stdout, status, mechanism
        self.probes: list[tuple[list[str], dict, bool]] = []

    def fence_mechanism(self, bwrap):
        return self.mechanism

    def run_fence_probe(self, argv, env):
        home_marker = argv[argv.index("fence-proof") + 2]
        planted = bool(home_marker) and os.path.exists(home_marker)
        self.probes.append((list(argv), dict(env), planted))
        return self.status, self.stdout


def _prove(host, home, checkout="/repo"):
    spec = IsolationSpec(("true",), checkout, GATE, {"HOME": str(home)})
    runner = BwrapRunner("/usr/bin/bwrap", host=host)
    plan = runner.plan(spec, SCRATCH)
    return runner.prove(spec, plan), plan


def test_the_checks_run_inside_a_fence_built_from_the_commands_own_arguments(tmp_path):
    host = ProbeHost(dirs={"/repo/.git"})

    proof, plan = _prove(host, tmp_path)

    assert proof["state"] == "fenced" and proof["mechanism"] == "sysctl"
    argv, env, planted = host.probes[0]
    assert argv[: 1 + len(plan.args)] == ["/usr/bin/bwrap", *plan.args]
    tail = argv[1 + len(plan.args) :]
    assert tail[:2] == ["/bin/sh", "-c"] and tail[3] == "fence-proof"
    token, home_marker, git_dirs = tail[4], tail[5], tail[6:]
    assert home_marker == str(tmp_path / f".bh-fence-proof-{token}")
    assert planted, "the home marker was not planted in the real HOME before the probe"
    assert not os.path.exists(home_marker), "the home marker was left in the real HOME"
    assert git_dirs == ["/repo/.git"]
    assert env == {"HOME": str(tmp_path)}


def test_a_linked_worktree_checks_its_common_dir(tmp_path):
    host = ProbeHost(files={"/repo/.git"}, dirs={"/main/.git"}, common="/main/.git")
    _prove(host, tmp_path)
    assert host.probes[0][0][-1] == "/main/.git"


def test_a_failing_probe_or_check_is_unfenced(tmp_path):
    proof, _ = _prove(ProbeHost(dirs={"/repo/.git"}, status=1), tmp_path)
    assert proof["state"] == "unfenced"
    assert "the fence probe exited 1" in proof["reasons"]
    assert proof["checks"] == dict.fromkeys(isolation.FENCE_CHECKS), "a failed probe asserted"

    out = ALL_PASS.replace("network_closed=pass", "network_closed=fail")
    proof, _ = _prove(ProbeHost(dirs={"/repo/.git"}, stdout=out), tmp_path)
    assert proof["state"] == "unfenced"
    assert proof["reasons"] == ["check network_closed failed"]


def test_an_unplantable_home_marker_is_not_asserted(tmp_path):
    host = ProbeHost(dirs={"/repo/.git"}, stdout=ALL_PASS)
    proof, _ = _prove(host, tmp_path / "absent-home")
    argv = host.probes[0][0]
    assert argv[argv.index("fence-proof") + 2] == ""
    assert proof["state"] == "unfenced"
    assert proof["reasons"][0].startswith("cannot plant the home marker")


def test_the_front_door_hands_the_proof_path_to_the_adapter_never_to_the_command(
    tmp_path, monkeypatch
):
    (tmp_path / "scripts").mkdir()
    (tmp_path / isolation.PROFILES_FILE).write_text(GATE_TOML)
    seen = []

    class Recorder:
        name = "recorder"

        def capabilities(self):
            return frozenset()

        def run(self, spec):
            seen.append(spec)
            return 0

    monkeypatch.setattr(isolation, "select_runner", lambda env, checkout: Recorder())
    monkeypatch.chdir(tmp_path)
    env = {"PATH": os.defpath, "BH_FENCE_PROOF": "out/fence-proof.json"}

    assert isolation.main(["--profile", "gate", "--", "true"], checkout=str(tmp_path), env=env) == 0
    assert seen[0].proof == str(tmp_path / "out" / "fence-proof.json")
    assert isolation.FENCE_PROOF_ENV not in seen[0].env

    seen.clear()
    isolation.main(["--profile", "gate", "--", "true"], checkout=str(tmp_path), env={})
    assert seen[0].proof == ""


# ---- the remote validator's own fence (bh-08gx1e) ---------------------------------------------


def _validator_plan(host, **fields):
    spec = IsolationSpec(("uv", "sync"), "/repo", GATE, {"HOME": "/home/u"}, **fields)
    return BwrapRunner("/usr/bin/bwrap", host=host).plan(spec, SCRATCH), spec


def test_the_validator_fence_never_runs_the_checkouts_cache_locality_helper():
    host = FakeHost(dirs={"/home/u/.cache/uv"}, cache=["/c", "hardlink"])
    plan, _ = _validator_plan(host, cache_locality=False)
    assert host.cache_calls == []  # it would run the checkout's Python outside the fence
    assert list(plan.args[-3:]) == ["--bind", "/home/u/.cache/uv", "/home/u/.cache/uv"]


def test_the_validator_fence_hides_the_container_sockets_that_exist_last():
    host = FakeHost(files={"/run/docker.sock", "/var/link/docker.sock"})
    host.realpath = lambda path: path.replace("/var/link/", "/run/")  # /var/run -> /run
    masked = ("/run/docker.sock", "/var/link/docker.sock", "/run/podman/podman.sock")
    plan, _ = _validator_plan(host, masked=masked)
    assert list(plan.args[len(BASE) :]) == ["--ro-bind", "/dev/null", "/run/docker.sock"]


def test_a_download_containment_keeps_the_host_network_and_nothing_else():
    plan, _ = _validator_plan(FakeHost(), share_network=True)
    assert list(plan.args) == [*BASE, "--share-net"]
    assert list(_validator_plan(FakeHost())[0].args) == BASE  # the default stays closed


@pytest.mark.parametrize(
    "proof,exposed",
    [
        ("/repo/fence-proof.json", "/repo"),  # the checkout under test
        (f"{SCRATCH}/p.json", SCRATCH),  # the scratch root
        ("/home/u/.cache/uv/p.json", "/home/u/.cache/uv"),  # the uv cache
        ("/reports/p.json", "/reports"),  # the report drop zone
        ("/runner/fence/p.json", ""),  # outside every writable bind
        ("/repository/p.json", ""),  # a sibling that only shares a prefix
    ],
)
def test_a_proof_the_fenced_command_could_rewrite_is_found(proof, exposed):
    host = FakeHost(dirs={"/home/u/.cache/uv", "/reports"})
    spec = IsolationSpec(
        ("true",), "/repo", GATE, {"HOME": "/home/u", "BH_TEST_REPORT_DIR": "/reports"}, "", proof
    )
    runner = BwrapRunner("/usr/bin/bwrap", host=host)
    assert runner.writable_proof_bind(spec, runner.plan(spec, SCRATCH)) == exposed


def _private_host(resolver="/run/systemd/resolve/stub-resolv.conf", files=()):
    host = FakeHost(files={resolver, *files})
    host.realpath = lambda path: resolver if path == "/etc/resolv.conf" else path
    return host


def test_the_validator_fence_hides_host_run_and_keeps_only_the_resolver_file():
    """A read-only ``/`` still lets the fence ``connect()`` to the host user's session bus
    (``systemd-run --user`` then runs a command outside it): a tmpfs ``/run`` hides every host
    socket there, ahead of every bind, and only the resolver file comes back, read-only."""
    plan, _ = _validator_plan(_private_host(), private_run=True)
    tmpfs_tmp = BASE.index("/tmp") + 1
    resolver = "/run/systemd/resolve/stub-resolv.conf"
    private = ["--tmpfs", "/run", "--ro-bind", resolver, resolver]
    assert list(plan.args) == [*BASE[:tmpfs_tmp], *private, *BASE[tmpfs_tmp:]]


@pytest.mark.parametrize(
    "resolver", ["/etc/resolv.conf.real", "/run/resolvconf/missing.conf"], ids=["outside", "gone"]
)
def test_a_resolver_outside_run_or_missing_is_never_rebound(resolver):
    host = _private_host(resolver)
    if resolver.startswith("/run/"):
        host.files.clear()
    plan, _ = _validator_plan(host, private_run=True)
    tmpfs_tmp = BASE.index("/tmp") + 1
    assert list(plan.args) == [*BASE[:tmpfs_tmp], "--tmpfs", "/run", *BASE[tmpfs_tmp:]]


def test_masks_under_a_private_run_are_dropped_and_the_rest_kept():
    host = _private_host(files={"/run/docker.sock", "/srv/docker.sock"})
    plan, _ = _validator_plan(
        host, private_run=True, masked=("/run/docker.sock", "/srv/docker.sock")
    )
    assert list(plan.args[-3:]) == ["--ro-bind", "/dev/null", "/srv/docker.sock"]
    assert plan.args.count("/dev/null") == 1


def test_a_new_session_detaches_the_validator_fence_from_the_terminal():
    plan, _ = _validator_plan(FakeHost(), new_session=True)
    after = BASE.index("--die-with-parent") + 1
    assert list(plan.args) == [*BASE[:after], "--new-session", *BASE[after:]]


def test_the_front_door_hides_the_host_run_and_detaches_its_session(tmp_path, monkeypatch):
    """bh-jye5h0: a local gate run gets the validator's private ``/run``, container-socket masks
    and new session (the live escape is tests/test_isolate_private_run.py); it keeps the cache
    locality helper and the closed network."""
    (tmp_path / "scripts").mkdir()
    (tmp_path / isolation.PROFILES_FILE).write_text(GATE_TOML)
    seen = []

    class Recorder:
        name = "recorder"

        def capabilities(self):
            return frozenset()

        def run(self, spec):
            seen.append(spec)
            return 0

    monkeypatch.setattr(isolation, "select_runner", lambda env, checkout: Recorder())
    argv = ["--profile", "gate", "--", "true"]
    assert isolation.main(argv, checkout=str(tmp_path), env={"PATH": os.defpath}) == 0

    spec = seen[0]
    assert spec.private_run and spec.new_session
    assert spec.masked == isolation.container_runtime_sockets()
    assert f"/run/user/{os.getuid()}/docker.sock" in spec.masked
    assert {"/run/docker.sock", "/var/run/docker.sock"} <= set(spec.masked)
    assert spec.cache_locality and not spec.share_network
