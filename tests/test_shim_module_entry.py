"""The payload's module entry points, as the Rust ``bh`` runs them (ADR A12; bh-jvgomt.3).

The shim never executes a console script: for each name it answers to it runs
``<python> -P -m <module>`` (``ENTRIES`` in ``crates/beadhive/src/lib.rs``). These tests hold
that table to ``[project.scripts]`` and prove a module run looks like the console script's:
the same callable, ``sys.argv[0]`` the path the shim was started as, the program name in help,
and nothing imported from the working directory.
"""

from __future__ import annotations

import importlib.metadata
import importlib.util
import os
import re
import subprocess
import sys
import tomllib
import types
from pathlib import Path

import pytest

from beadhive import bootstrap

ROOT = Path(__file__).resolve().parents[1]


def _shim_entries() -> dict[str, str]:
    """``ENTRIES`` from the shim's source: name -> payload module."""
    lib = (ROOT / "crates" / "beadhive" / "src" / "lib.rs").read_text(encoding="utf-8")
    block = re.search(r"pub const ENTRIES: \[\(&str, &str\); 5\] = \[(.*?)\];", lib, re.DOTALL)
    assert block is not None, "ENTRIES not found in lib.rs"
    return dict(re.findall(r'\("([^"]+)",\s*"([^"]+)"\)', block.group(1)))


def _console_scripts() -> dict[str, str]:
    return tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"][
        "scripts"
    ]


#: The one native name the shim answers to outside ``ENTRIES`` (host runtime ADR Decision 5,
#: "The launcher"): ``bh-host-launch`` runs the release pointer and the launcher itself, never a
#: payload module, so it has no ``[project.scripts]`` entry and no module to hold it to.
_NATIVE_EXCEPTIONS = {"bh-host-launch"}


@pytest.mark.reads_repo(paths=["crates/beadhive/src/lib.rs", "pyproject.toml"])
def test_the_launcher_is_the_one_named_exception_outside_entries() -> None:
    lib = (ROOT / "crates" / "beadhive" / "src" / "lib.rs").read_text(encoding="utf-8")
    native = set(re.findall(r'pub const LAUNCHER_NAME: &str = "([^"]+)";', lib))
    assert native == _NATIVE_EXCEPTIONS
    assert not native & set(_shim_entries()), "the launcher is not a payload entry point"
    assert not native & set(_console_scripts()), "and not a console script either"
    # It is dispatched by argv[0] BEFORE the ENTRIES lookup, so no entry can shadow it.
    run = lib[lib.index("pub fn run(") :]
    assert run.index("is_launcher(&argv0)") < run.index("entry_point(&argv0)")


@pytest.mark.reads_repo(paths=["crates/beadhive/src/lib.rs"])
def test_the_argv0_variable_is_the_shims() -> None:
    lib = (ROOT / "crates" / "beadhive" / "src" / "lib.rs").read_text(encoding="utf-8")
    assert f'pub const ARGV0_VAR: &str = "{bootstrap.SHIM_ARGV0}";' in lib


@pytest.mark.reads_repo(
    paths=[
        "crates/beadhive/src/lib.rs",
        "packages/beadlog-sources/src/beadlog_sources/cli.py",
        "pyproject.toml",
        "src/beadhive/__main__.py",
        "src/beadhive/bootstrap/**",
    ]
)
def test_every_console_script_has_a_module_that_runs_its_callable() -> None:
    entries = _shim_entries()
    scripts = _console_scripts()
    assert set(entries) == set(scripts)
    for name, module in entries.items():
        spec = importlib.util.find_spec(module)
        assert spec is not None and spec.origin, module
        # `-m <package>` runs the package's __main__; `-m <module>` the module itself.
        source = Path(spec.origin)
        if spec.submodule_search_locations is not None:
            source = source.with_name("__main__.py")
        text = source.read_text(encoding="utf-8")
        assert 'if __name__ == "__main__":' in text, module
        if module == "beadhive":
            target_module, _, attr = scripts[name].partition(":")
            assert f"from {target_module} import {attr} as console_script_main" in text
            assert f'run_as_console_script("{name}", console_script_main)' in text
        elif module.startswith("beadhive."):
            # A bootstrap root runs its own `main`.
            assert scripts[name] == f"{module}:main"
            assert f'run_as_console_script("{name}", main)' in text, module
        else:
            # beadlog_sources is a library of its own; its runner calls its own `main`.
            assert scripts[name] == f"{module}:main"
            assert "_cli.run_as_console_script()" in text


class _Recorder:
    def __init__(self) -> None:
        self.seen: dict[str, object] = {}

    def __call__(self) -> int:
        main = sys.modules["__main__"]
        self.seen = {
            "argv0": sys.argv[0],
            "var": os.environ.get(bootstrap.SHIM_ARGV0),
            "spec": main.__spec__,
            "package": main.__package__,
        }
        return 3


@pytest.mark.parametrize(
    ("shim_argv0", "want"),
    [
        ("/home/u/.local/bin/bh", "/home/u/.local/bin/bh"),
        ("C:\\env\\Scripts\\bh.exe", "C:\\env\\Scripts\\bh"),
        (None, "bh"),
    ],
)
def test_a_module_run_looks_like_the_console_script(
    shim_argv0: str | None, want: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    recorder = _Recorder()
    fake_main = types.ModuleType("__main__")
    fake_main.__spec__ = importlib.util.find_spec("beadhive")
    fake_main.__package__ = "beadhive"
    monkeypatch.setitem(sys.modules, "__main__", fake_main)
    monkeypatch.setattr(sys, "argv", ["/site-packages/beadhive/__main__.py", "--help"])
    if shim_argv0 is None:
        monkeypatch.delenv(bootstrap.SHIM_ARGV0, raising=False)
    else:
        monkeypatch.setenv(bootstrap.SHIM_ARGV0, shim_argv0)

    with pytest.raises(SystemExit) as exited:
        bootstrap.run_as_console_script("bh", recorder)

    assert exited.value.code == 3
    assert recorder.seen == {"argv0": want, "var": None, "spec": None, "package": None}
    assert sys.argv[1:] == ["--help"]
    assert bootstrap.SHIM_ARGV0 not in os.environ


def _run_module(module: str, *args: str, cwd: Path, home: Path) -> subprocess.CompletedProcess:
    env = dict(os.environ)
    env.update(
        HOME=str(home),
        BH_HOME=str(home / ".beadhive"),
        BH_SHIM_ARGV0=str(home / "bin" / "named-by-the-shim"),
        NO_COLOR="1",
        COLUMNS="100",
    )
    return subprocess.run(
        [sys.executable, "-P", "-m", module, *args],
        cwd=cwd,
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=120,
    )


@pytest.fixture
def shadowing_cwd(tmp_path: Path) -> Path:
    """A working directory whose ``beadhive`` / ``beadlog_sources`` would break the run if
    ``python -m`` imported from it (``-P`` keeps it off ``sys.path``)."""
    cwd = tmp_path / "cwd"
    for package in ("beadhive", "beadlog_sources"):
        (cwd / package).mkdir(parents=True)
        (cwd / package / "__init__.py").write_text("raise SystemExit('imported from cwd')\n")
    return cwd


def test_python_m_beadhive_reports_the_installed_version(
    shadowing_cwd: Path, tmp_path: Path
) -> None:
    out = _run_module("beadhive", "--version", cwd=shadowing_cwd, home=tmp_path)
    assert out.returncode == 0, out.stderr
    assert out.stdout == importlib.metadata.version("beadhive") + "\n"


@pytest.mark.parametrize(
    ("module", "usage"),
    [
        ("beadhive", "Usage: named-by-the-shim [OPTIONS] COMMAND [ARGS]..."),
        ("beadhive.bootstrap.host", "usage: named-by-the-shim [-h]"),
        ("beadhive.bootstrap.frame_bridge", "usage: named-by-the-shim [-h]"),
        ("beadlog_sources.cli", "usage: beadlog [-h]"),
    ],
)
def test_help_names_the_command_not_python_m(
    module: str, usage: str, shadowing_cwd: Path, tmp_path: Path
) -> None:
    out = _run_module(module, "--help", cwd=shadowing_cwd, home=tmp_path)
    assert out.returncode == 0, out.stderr
    assert usage in out.stdout, out.stdout
    assert "python -m" not in out.stdout
