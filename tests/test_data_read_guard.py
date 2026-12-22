"""The data-read guard plugin (bh-063kta): modes, spawn rule, fixture closure, report.

The end-to-end cases run a real pytest over a small project in a CHILD interpreter: an audit
hook can never be removed, so an in-process run would leave one installed in this worker. The
classification helpers are pure and are tested in-process.
"""

from __future__ import annotations

import builtins
import dataclasses
import json
import os
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

from harness import data_read_guard as guard

TESTS_DIR = Path(guard.__file__).resolve().parents[1]

PYTEST_INI = """[pytest]
testpaths = tests
pythonpath = packages/demo/src src
markers =
    reads_repo(paths): x
    reads_host(kinds): x
"""

BASE_FILES = {
    "pytest.ini": PYTEST_INI,
    "docs/a.md": "doc\n",
    "src/pkg/__init__.py": "",
    "src/pkg/mod.py": "X = 1\n",
    "src/pkg/other.py": "Y = 2\n",
    "tests/fixtures/f.txt": "fixture\n",
    "scripts/x.sh": "#!/bin/sh\nexit 0\n",
    "packages/demo/src/demo/__init__.py": "",
    "packages/demo/src/demo/data.json": "{}\n",
    "packages/demo/src/demo/res.py": (
        "from pathlib import Path\n"
        "HERE = Path(__file__).parent\n"
        "def resource():\n    return (HERE / 'data.json').read_text()\n"
        "def doc():\n    return (HERE.parents[3] / 'docs' / 'a.md').read_text()\n"
    ),
}

HEADER = """import inspect, linecache, os, subprocess, sys, pathlib, pytest
from harness.data_read_guard import reads_repo_fixture
ROOT = pathlib.Path(__file__).resolve().parents[1]

def spawn(argv, cwd=None, **kw):
    try:
        subprocess.run(argv, cwd=cwd or ROOT, capture_output=True, **kw)
    except FileNotFoundError:
        pass  # the audit event fired before the exec failed
"""


def _line(source: str, needle: str, nth: int = 1) -> int:
    """1-based line of the ``nth`` line of ``source`` containing ``needle``."""
    hits = [i for i, line in enumerate(source.splitlines(), start=1) if needle in line]
    return hits[nth - 1]


def _project(tmp_path: Path, files: dict[str, str]) -> Path:
    root = tmp_path / "proj"
    for rel, text in {**BASE_FILES, **files}.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    (root / "scripts" / "x.sh").chmod(0o755)
    return root


def _run(
    root: Path, mode: str | None, *args: str, report: Path | None = None, **env: str
) -> subprocess.CompletedProcess[str]:
    environ = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith(("PYTEST_", "BH_DATA_READ_GUARD", "BH_TEST_REPORT_DIR"))
    }
    environ["PYTHONPATH"] = os.pathsep.join([str(TESTS_DIR), environ.get("PYTHONPATH", "")])
    if mode is not None:
        environ[guard.MODE_ENV] = mode
    if report is not None:
        environ[guard.REPORT_ENV] = str(report)
    environ.update(env)
    return subprocess.run(
        [sys.executable, "-m", "pytest", "-p", "harness.data_read_guard"]
        + ["-p", "no:cacheprovider", "-rA", f"--basetemp={root.parent / 'bt'}", *args],
        cwd=root,
        env=environ,
        capture_output=True,
        text=True,
        timeout=300,
        check=False,
    )


# --------------------------------------------------------------------------- mode off


def test_mode_off_installs_no_hook_and_changes_nothing(tmp_path: Path) -> None:
    root = _project(
        tmp_path,
        {
            "tests/test_off.py": HEADER
            + "def test_reads_and_spawns():\n"
            + "    (ROOT / 'docs' / 'a.md').read_text()\n"
            + "    spawn(['git', 'rev-parse', 'HEAD'])\n"
            + "    import harness.data_read_guard as g\n"
            + "    assert not g.hook_installed()\n"
            + "def test_plugin_not_registered(pytestconfig):\n"
            + "    assert pytestconfig.pluginmanager.get_plugin('data-read-guard') is None\n"
        },
    )
    report = tmp_path / "report.json"
    result = _run(root, None, report=report)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "2 passed" in result.stdout
    assert "data-read guard" not in result.stdout
    assert not report.exists()
    explicit_off = _run(root, "off", report=report)
    assert explicit_off.returncode == 0 and not report.exists()


def test_an_unknown_mode_is_a_usage_error(tmp_path: Path) -> None:
    root = _project(tmp_path, {"tests/test_ok.py": "def test_ok():\n    pass\n"})
    result = _run(root, "loud")
    assert result.returncode != 0
    assert "BH_DATA_READ_GUARD='loud'" in result.stderr


# --------------------------------------------------------------------------- report mode

REPORT_MODULE = (
    HEADER
    + "IMPORT_TIME = (ROOT / 'docs' / 'a.md').read_text()\n"
    + "def test_unmarked_reader():\n"
    + "    (ROOT / 'docs' / 'a.md').read_text()\n"
    + "@pytest.mark.reads_repo(paths=['src/**'])\n"
    + "def test_out_of_glob():\n"
    + "    (ROOT / 'docs' / 'a.md').read_text()\n"
    + "@pytest.mark.reads_repo(paths=['docs/**'])\n"
    + "def test_marked_in_glob():\n"
    + "    (ROOT / 'docs' / 'a.md').read_text()\n"
    + "def test_fixtures_are_exempt():\n"
    + "    (ROOT / 'tests' / 'fixtures' / 'f.txt').read_text()\n"
    + "def test_product_resource_is_exempt():\n"
    + "    import demo.res\n"
    + "    demo.res.resource()\n"
    + "def test_product_reads_the_checkout():\n"
    + "    import demo.res\n"
    + "    demo.res.doc()\n"
    + "def test_host_read_is_a_warning():\n"
    + "    open('/etc/hosts').read()\n"
    + "@pytest.mark.reads_repo(paths=['docs/**'])\n"
    + "def test_marked_reads_nothing():\n"
    + "    pass\n"
)


def test_report_mode_lists_unmarked_readers_and_never_fails(tmp_path: Path) -> None:
    root = _project(tmp_path, {"tests/test_r.py": REPORT_MODULE})
    report = tmp_path / "report.json"
    result = _run(root, "report", report=report)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "8 passed" in result.stdout
    assert "data-read guard (report): 8 tests checked" in result.stdout
    assert f"report: {report}" in result.stdout

    data = json.loads(report.read_text())
    assert data["schema"] == guard.SCHEMA and data["mode"] == "report"
    tests = data["tests"]
    unmarked = tests["tests/test_r.py::test_unmarked_reader"]
    assert unmarked["marked"] is False
    assert unmarked["violations"] == [
        {
            "path": "docs/a.md",
            "site": f"tests/test_r.py:{_line(REPORT_MODULE, 'docs', 2)}",
            "via": f"tests/test_r.py:{_line(REPORT_MODULE, 'docs', 2)}",
            "reader": "test",
            "phase": "call",
        }
    ]
    outside = tests["tests/test_r.py::test_out_of_glob"]
    assert outside["marked"] is True and outside["globs"] == ["src/**"]
    assert outside["violations"][0]["site"] == f"tests/test_r.py:{_line(REPORT_MODULE, 'docs', 3)}"
    product = tests["tests/test_r.py::test_product_reads_the_checkout"]["violations"][0]
    assert product["reader"] == "product" and product["path"] == "docs/a.md"
    assert product["site"].startswith("packages/demo/src/demo/res.py:")
    assert product["via"].startswith("tests/test_r.py:")
    host = tests["tests/test_r.py::test_host_read_is_a_warning"]
    assert host["host"][0]["kind"] == "etc" and "violations" not in host
    for clean in ("test_marked_in_glob", "test_fixtures_are_exempt", "test_product_resource"):
        assert not any(clean in nodeid for nodeid in tests), clean
    assert data["marked_without_read"] == ["tests/test_r.py::test_marked_reads_nothing"]
    imported = data["import_time"]["tests/test_r.py"]
    assert imported["marked"] is False
    assert imported["violations"][0]["path"] == "docs/a.md"
    assert imported["violations"][0]["site"] == f"tests/test_r.py:{_line(REPORT_MODULE, 'docs')}"

    summary = data["summary"]
    assert summary["unmarked_checkout_readers"] == 2
    assert summary["unmarked_checkout_modules"] == 1
    assert summary["out_of_glob_tests"] == 1
    assert summary["import_time_violation_modules"] == 1
    assert summary["unmarked_host_readers"] == 1
    assert data["modules"]["tests/test_r.py"]["unmarked_tests"] == 2


def test_report_merges_across_xdist_workers(tmp_path: Path) -> None:
    readers = "".join(
        f"def test_reader_{i}():\n    (ROOT / 'docs' / 'a.md').read_text()\n" for i in range(6)
    )
    root = _project(tmp_path, {"tests/test_a.py": HEADER + readers, "tests/test_b.py": readers})
    (root / "tests" / "test_b.py").write_text(HEADER + readers)
    report = tmp_path / "report.json"
    result = _run(root, "report", "-n", "2", report=report)
    assert result.returncode == 0, result.stdout + result.stderr
    data = json.loads(report.read_text())
    assert data["summary"]["tests_run"] == 12
    assert data["summary"]["unmarked_checkout_readers"] == 12
    assert data["summary"]["unmarked_checkout_modules"] == 2


def test_a_nested_in_process_session_leaves_the_outer_guard_recording(tmp_path: Path) -> None:
    nested = (
        "pytest_plugins = ['pytester']\n"
        "def test_a_nested(pytester):\n"
        "    pytester.makeconftest('pytest_plugins = [\"harness.data_read_guard\"]')\n"
        "    pytester.makepyfile(test_inner='def test_i():\\n    pass\\n')\n"
        "    assert pytester.inline_run('-p', 'no:cacheprovider').ret == 0\n"
    )
    reader = HEADER + "def test_b_reader():\n    (ROOT / 'docs' / 'a.md').read_text()\n"
    root = _project(tmp_path, {"tests/test_a_nested.py": nested, "tests/test_b.py": reader})
    report = tmp_path / "report.json"
    result = _run(root, "report", report=report)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "tests/test_b.py::test_b_reader" in json.loads(report.read_text())["tests"]


IMPORT_OPEN_MODULE = (
    "import json, os, pathlib\n"
    "import pkg.mod\n"
    "ROOT = pathlib.Path(__file__).resolve().parents[1]\n"
    "A = open(ROOT / 'docs' / 'a.md').read()\n"
    "with (ROOT / 'docs' / 'b.md').open() as fh:\n"
    "    B = fh.read()\n"
    "C = json.load(open(ROOT / 'docs' / 'c.json'))\n"
    "D = os.listdir(ROOT / 'docs' / 'd')\n"
    "E = sorted((ROOT / 'docs' / 'e').iterdir())\n"
    "def test_x():\n"
    "    pass\n"
    "def test_imports_a_reading_module_lazily():\n"
    "    import pkg.lazy\n"
    "    assert pkg.lazy.DOC\n"
)
LAZY_MODULE = (
    "import pathlib\n"
    "DOC = (pathlib.Path(__file__).resolve().parents[2] / 'docs' / 'a.md').read_text()\n"
)


def test_direct_module_level_reads_at_import_are_seen(tmp_path: Path) -> None:
    """S1: a module's own open()/Path.open()/os.listdir at import is not import machinery.

    Its caller is the import machinery (``exec_module``), but that sits OUTSIDE the module's
    checkout frame, so FP5 must not drop the read; the import of ``pkg.mod`` (machinery inside
    the checkout frame) still must.
    """
    root = _project(
        tmp_path,
        {
            "tests/test_imp_open.py": IMPORT_OPEN_MODULE,
            "src/pkg/lazy.py": LAZY_MODULE,
            "docs/b.md": "b\n",
            "docs/c.json": "{}\n",
            "docs/d/x": "",
            "docs/e/y": "",
        },
    )
    report = tmp_path / "report.json"
    result = _run(root, "report", report=report)
    assert result.returncode == 0, result.stdout + result.stderr
    data = json.loads(report.read_text())
    imported = data["import_time"]["tests/test_imp_open.py"]
    sites = {r["path"]: r["site"] for r in imported["violations"]}
    module = "tests/test_imp_open.py"
    assert sites == {
        "docs/a.md": f"{module}:{_line(IMPORT_OPEN_MODULE, 'a.md')}",
        "docs/b.md": f"{module}:{_line(IMPORT_OPEN_MODULE, 'b.md')}",
        "docs/c.json": f"{module}:{_line(IMPORT_OPEN_MODULE, 'c.json')}",
        "docs/d": f"{module}:{_line(IMPORT_OPEN_MODULE, 'listdir')}",
        "docs/e": f"{module}:{_line(IMPORT_OPEN_MODULE, 'iterdir')}",
    }
    # A checkout module first imported during a test: the read is that module's import-time
    # read, not the importing test's, so it cannot depend on which test imported it first.
    lazy = data["import_time"]["src/pkg/lazy.py"]["violations"]
    assert [(r["path"], r["site"], r["phase"]) for r in lazy] == [
        ("docs/a.md", "src/pkg/lazy.py:2", "import")
    ]
    assert lazy[0]["via"] == f"{module}:{_line(IMPORT_OPEN_MODULE, 'import pkg.lazy')}"
    assert "tests/test_imp_open.py::test_imports_a_reading_module_lazily" not in data["tests"]
    assert data["summary"]["import_time_violation_modules"] == 1
    assert data["summary"]["import_time_other_modules"] == 1
    assert list(data["modules"]) == ["tests/test_imp_open.py"]


def test_the_hook_path_uses_the_captured_os_helpers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """N1: a test that patches getcwd/abspath/realpath/isfile/open does not blind the hook.

    With the live functions, the static import closure that exempts a ``linecache`` read of an
    imported module's source would come out empty, and the sys.path test behind FP3 would miss.
    (An end-to-end run cannot show this: pytest's own ``linecache`` read of the test module at
    collection computes and caches the closure before any test patches anything.)
    """
    repo = tmp_path / "repo"
    (repo / "src" / "pkg").mkdir(parents=True)
    (repo / "src" / "pkg" / "__init__.py").write_text("")
    (repo / "src" / "pkg" / "mod.py").write_text("X = 1\n")
    (repo / "tests").mkdir()
    module = repo / "tests" / "test_m.py"
    module.write_text("import pkg.mod\n")
    closure = guard.ImportClosure(guard.Checkout(roots=(str(repo),)))
    real_open = builtins.open

    def no_py(path, *args, **kwargs):
        if str(path).endswith(".py"):
            raise OSError("patched")
        return real_open(path, *args, **kwargs)

    monkeypatch.setattr(sys, "path", [str(repo / "src"), ""])
    monkeypatch.setattr(builtins, "open", no_py)
    monkeypatch.setattr(os.path, "isfile", lambda p: False)
    monkeypatch.setattr(os.path, "abspath", lambda p: "/nonexistent")
    monkeypatch.setattr(os.path, "realpath", lambda p, **kw: "/nonexistent")
    monkeypatch.setattr(os, "getcwd", lambda: "/nonexistent")
    try:
        found = closure.closure(str(module))
        on_sys_path = guard.Guard._is_sys_path(None, str(repo / "src"))  # type: ignore[arg-type]
    finally:
        monkeypatch.undo()
    assert str(repo / "src" / "pkg" / "mod.py") in found
    assert str(repo / "src" / "pkg" / "__init__.py") in found
    assert on_sys_path


def test_report_mode_never_fails_a_test_when_recording_breaks(tmp_path: Path) -> None:
    """N3: an exception while building a test's payload is reported, never a test failure."""
    module = (
        HEADER
        + "import harness.data_read_guard as g\n"
        + "def _boom(self, item, bucket):\n"
        + "    raise RuntimeError('boom')\n"
        + "g.Guard._payload = _boom\n"
        + "def test_reader():\n"
        + "    (ROOT / 'docs' / 'a.md').read_text()\n"
    )
    root = _project(tmp_path, {"tests/test_boom.py": module})
    report = tmp_path / "report.json"
    result = _run(root, "report", report=report)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "1 passed" in result.stdout
    assert "guard errors (recording only, no test failed): 1" in result.stdout
    data = json.loads(report.read_text())
    assert data["summary"]["guard_errors"] == 1
    assert "boom" in data["errors"]["tests/test_boom.py::test_reader"]


def test_dispatch_survives_a_missing_caller_frame(monkeypatch: pytest.MonkeyPatch) -> None:
    """N2: ``sys._getframe(1)`` failing inside the audit hook never breaks the audited call."""
    seen = []

    class Stub:
        records = True

        def on_event(self, event, args, frame):
            seen.append((event, args[0], frame))

    def no_frame(depth=0):
        raise ValueError("call stack is not deep enough")

    sentinel = "/nonexistent/guard-n2-sentinel"
    monkeypatch.setattr(guard, "_ACTIVE", Stub())
    monkeypatch.setattr(sys, "_getframe", no_frame)
    guard._dispatch("open", (sentinel, "r", 0))
    monkeypatch.undo()
    assert ("open", sentinel, None) in seen


def test_report_path_falls_back_to_the_validation_drop_zone(tmp_path: Path) -> None:
    assert guard.report_path({}) is None
    assert guard.report_path({guard.REPORT_ENV: str(tmp_path / "x.json")}) == tmp_path / "x.json"
    assert guard.report_path({guard.REPORT_DIR_ENV: str(tmp_path)}) == tmp_path / guard.REPORT_NAME
    assert guard.report_path({guard.REPORT_DIR_ENV: str(tmp_path / "missing")}) is None


# --------------------------------------------------------------------------- enforce mode

ENFORCE_MODULE = (
    HEADER
    + "def test_unmarked_reader():\n"
    + "    (ROOT / 'docs' / 'a.md').read_text()\n"
    + "@pytest.mark.reads_repo(paths=['src/**'])\n"
    + "def test_out_of_glob():\n"
    + "    (ROOT / 'docs' / 'a.md').read_text()\n"
    + "@pytest.mark.reads_repo(paths=['docs/**'])\n"
    + "def test_marked_in_glob():\n"
    + "    (ROOT / 'docs' / 'a.md').read_text()\n"
    + "def test_fixture_tree_is_exempt():\n"
    + "    (ROOT / 'tests' / 'fixtures' / 'f.txt').read_text()\n"
    + "def test_getsource_of_an_imported_module_is_exempt():\n"
    + "    import pkg.mod\n"
    + "    assert 'X = 1' in inspect.getsource(pkg.mod)\n"
    + "def test_linecache_of_a_module_outside_the_closure_counts():\n"
    + "    linecache.getlines(str(ROOT / 'src' / 'pkg' / 'other.py'))\n"
    + "def test_host_read_only_warns():\n"
    + "    open('/etc/hosts').read()\n"
)

SPAWN_MODULE = (
    HEADER
    + "def test_git_on_the_checkout_counts():\n"
    + "    spawn(['git', 'rev-parse', 'HEAD'])\n"
    + "def test_git_exemptions_do_not_count(tmp_path):\n"
    + "    spawn(['git', '--version'])\n"
    + "    spawn(['git', 'check-ref-format', 'refs/heads/x'])\n"
    + "    home = {**os.environ, 'HOME': str(tmp_path)}\n"
    + "    spawn(['git', 'config', '--global', '--list'], env=home)\n"
    + "    spawn(['git', 'config', '--file', str(tmp_path / 'c'), '--list'])\n"
    + "    spawn(['git', 'workspace', 'list'])\n"
    + "    spawn(['git', '-C', str(tmp_path), 'status'])\n"
    + "def test_bh_in_the_checkout_counts():\n"
    + "    spawn(['/nonexistent/bh', '--version'])\n"
    + "def test_bh_elsewhere_does_not_count(tmp_path):\n"
    + "    spawn(['/nonexistent/bh', '--version'], cwd=tmp_path)\n"
    + "def test_bh_in_the_basetemp_does_not_count():\n"
    + "    spawn(['/nonexistent/bh', '--version'], cwd=ROOT / 'bt-in-tree')\n"
    + "def test_just_in_the_checkout_counts():\n"
    + "    spawn(['/nonexistent/just', '--dry-run'])\n"
    + "@pytest.mark.reads_repo(paths=['justfile'])\n"
    + "def test_just_list_reads_only_the_justfile():\n"
    + "    spawn(['/nonexistent/just', '--list'])\n"
    + "def test_python_m_beadhive_in_the_checkout_counts():\n"
    + "    spawn([sys.executable, '-m', 'beadhive.__guard_probe__'])\n"
    + "def test_repo_script_counts():\n"
    + "    spawn(['./scripts/x.sh'])\n"
    + "@pytest.mark.reads_repo(paths=['scripts/x.sh'])\n"
    + "def test_repo_script_elsewhere_reads_the_whole_tree(tmp_path):\n"
    + "    spawn([str(ROOT / 'scripts' / 'x.sh')], cwd=tmp_path)\n"
    + "def test_fixture_script_is_exempt():\n"
    + "    spawn([str(ROOT / 'tests' / 'fixtures' / 'f.sh')])\n"
    + "@pytest.mark.reads_repo(paths=['git:HEAD'])\n"
    + "def test_declared_git_passes():\n"
    + "    spawn(['git', 'rev-parse', 'HEAD'])\n"
)

FIXTURE_MODULE = (
    HEADER
    + "@pytest.fixture(scope='session')\n"
    + "@reads_repo_fixture(paths=['docs/**'])\n"
    + "def declared_docs():\n"
    + "    return (ROOT / 'docs' / 'a.md').read_text()\n"
    + "@reads_repo_fixture(paths=['docs/**'])\n"
    + "@pytest.fixture(scope='session')\n"
    + "def declared_outside():\n"
    + "    return (ROOT / 'docs' / 'a.md').read_text()\n"
    + "@pytest.fixture(scope='session')\n"
    + "def undeclared_docs():\n"
    + "    return (ROOT / 'docs' / 'a.md').read_text()\n"
    + "def test_declared_first(declared_docs, request):\n"
    + "    assert request.node.get_closest_marker('reads_repo') is not None\n"
    + "def test_declared_second(declared_docs, request):\n"
    + "    assert request.node.get_closest_marker('reads_repo') is not None\n"
    + "def test_declared_outer_decorator(declared_outside, request):\n"
    + "    assert request.node.get_closest_marker('reads_repo') is not None\n"
    + "def test_undeclared_first(undeclared_docs):\n"
    + "    pass\n"
    + "def test_undeclared_second(undeclared_docs):\n"
    + "    pass\n"
)


def _errors(stdout: str) -> dict[str, str]:
    """Teardown-failure messages by test name, from the -rA short summary."""
    out = {}
    for line in stdout.splitlines():
        if line.startswith("data-read guard: tests/"):
            nodeid = line.split()[2]
            out[nodeid.split("::")[-1]] = line
    return out


def test_enforce_fails_unmarked_and_out_of_glob_reads_with_the_s2_message(
    tmp_path: Path,
) -> None:
    root = _project(tmp_path, {"tests/test_e.py": ENFORCE_MODULE})
    result = _run(root, "enforce")
    errors = _errors(result.stdout)
    assert result.returncode == 1, result.stdout
    unmarked_line = _line(ENFORCE_MODULE, "docs")
    outside_line = _line(ENFORCE_MODULE, "docs", 2)
    assert errors["test_unmarked_reader"] == (
        "data-read guard: tests/test_e.py::test_unmarked_reader read docs/a.md "
        f"(tests/test_e.py:{unmarked_line}) without @pytest.mark.reads_repo; declare the paths "
        "or stop reading the checkout"
    )
    assert errors["test_out_of_glob"] == (
        "data-read guard: tests/test_e.py::test_out_of_glob read docs/a.md "
        f"(tests/test_e.py:{outside_line}) "
        "outside declared paths ['src/**']; widen @pytest.mark.reads_repo(paths=...) or stop "
        "reading the checkout"
    )
    assert "src/pkg/other.py" in errors["test_linecache_of_a_module_outside_the_closure_counts"]
    assert set(errors) == {
        "test_unmarked_reader",
        "test_out_of_glob",
        "test_linecache_of_a_module_outside_the_closure_counts",
    }
    assert "7 passed, 3 errors" in result.stdout


HOST_ONLY_MODULE = (
    HEADER
    + "def test_unmarked_host_read():\n"
    + "    open('/etc/hosts').read()\n"
    + "@pytest.mark.reads_host(kinds=['etc'])\n"
    + "def test_disclosed_host_read():\n"
    + "    open('/etc/hosts').read()\n"
    + "@pytest.mark.reads_host(kinds=['proc'])\n"
    + "def test_host_read_of_an_undisclosed_kind():\n"
    + "    open('/etc/hosts').read()\n"
    + "@pytest.mark.reads_host\n"
    + "def test_bare_disclosure():\n"
    + "    open('/etc/hosts').read()\n"
)


def test_reads_host_is_disclosure_only_and_never_fails_a_test_in_enforce(tmp_path: Path) -> None:
    root = _project(tmp_path, {"tests/test_h.py": HOST_ONLY_MODULE})
    report = tmp_path / "report.json"
    result = _run(root, "enforce", report=report)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "4 passed" in result.stdout and not _errors(result.stdout)
    data = json.loads(report.read_text())
    assert data["summary"]["unmarked_checkout_readers"] == 0
    assert all("violations" not in t for t in data["tests"].values())
    # Disclosure still works: only the unmarked and wrong-kind readers carry a host entry.
    disclosed = {n.split("::")[-1] for n, t in data["tests"].items() if t.get("host")}
    assert disclosed == {"test_unmarked_host_read", "test_host_read_of_an_undisclosed_kind"}


SQLITE_MODULE = (
    HEADER
    + "import sqlite3, urllib.parse\n"
    + "CHECKOUT_DB = ROOT / 'docs' / 'a.sqlite3'\n"
    + "def test_uri_under_the_tmp_dir_is_not_a_checkout_read(tmp_path):\n"
    + "    db = tmp_path / 'validation' / 'runs.sqlite3'\n"
    + "    db.parent.mkdir()\n"
    + "    sqlite3.connect(db).close()\n"
    + "    sqlite3.connect(f'file:{db}?mode=ro', uri=True).close()\n"
    + "    sqlite3.connect(f'file://localhost{db}?mode=ro#f', uri=True).close()\n"
    + "def test_memory_uris_name_no_file():\n"
    + "    sqlite3.connect('file::memory:?cache=shared', uri=True).close()\n"
    + "    sqlite3.connect('file:scratch?mode=memory&cache=shared', uri=True).close()\n"
    + "def test_absolute_uri_into_the_checkout_counts():\n"
    + "    sqlite3.connect(f'file:{CHECKOUT_DB}?mode=ro', uri=True).close()\n"
    + "def test_relative_uri_into_the_checkout_counts():\n"
    + "    sqlite3.connect('file:docs/a.sqlite3?mode=ro', uri=True).close()\n"
    + "def test_escaped_localhost_uri_into_the_checkout_counts():\n"
    + "    path = urllib.parse.quote(str(ROOT / 'docs' / 'a b.sqlite3'))\n"
    + "    sqlite3.connect(f'file://localhost{path}?mode=ro', uri=True).close()\n"
    + "@pytest.mark.reads_repo(paths=['docs/**'])\n"
    + "def test_declared_uri_read_passes():\n"
    + "    sqlite3.connect(f'file:{CHECKOUT_DB}?mode=ro', uri=True).close()\n"
)


def test_a_sqlite_file_uri_is_classified_by_the_path_it_names(tmp_path: Path) -> None:
    """``sqlite3.connect(f"file:{path}?mode=ro", uri=True)`` is a read of ``path``: under the
    pytest tmp dir it is not the checkout, while a URI naming a checkout file (absolute,
    relative or ``%``-escaped with a ``localhost`` authority) still fails an unmarked test."""
    root = _project(tmp_path, {"tests/test_s.py": SQLITE_MODULE})
    for name in ("a.sqlite3", "a b.sqlite3"):
        sqlite3.connect(root / "docs" / name).close()
    result = _run(root, "enforce")
    errors = _errors(result.stdout)
    assert result.returncode == 1, result.stdout + result.stderr
    expected = {
        "test_absolute_uri_into_the_checkout_counts": ("docs/a.sqlite3", "file:{CHECKOUT_DB}"),
        "test_relative_uri_into_the_checkout_counts": ("docs/a.sqlite3", "'file:docs/a.sqlite3"),
        "test_escaped_localhost_uri_into_the_checkout_counts": (
            "docs/a b.sqlite3",
            "localhost{path}",
        ),
    }
    assert set(errors) == set(expected), result.stdout
    for test, (path, needle) in expected.items():
        assert errors[test] == (
            f"data-read guard: tests/test_s.py::{test} read {path} "
            f"(tests/test_s.py:{_line(SQLITE_MODULE, needle)}) without @pytest.mark.reads_repo; "
            "declare the paths or stop reading the checkout"
        )
    assert "3 errors" in result.stdout and "failed" not in result.stdout


@pytest.mark.parametrize(
    ("database", "path"),
    [
        ("/abs/x.db", "/abs/x.db"),
        ("rel.db", "rel.db"),
        (":memory:", ":memory:"),
        ("file:/abs/x.db?mode=ro", "/abs/x.db"),
        ("file:/abs/x.db#frag", "/abs/x.db"),
        ("file:///abs/x.db?mode=ro&cache=private", "/abs/x.db"),
        ("file://localhost/abs/a%20b.db?mode=ro", "/abs/a b.db"),
        ("file:rel/x.db?mode=ro", "rel/x.db"),
        ("file::memory:?cache=shared", ":memory:"),
        ("file:scratch?mode=memory&cache=shared", None),
        ("file:", None),
        ("file://elsewhere/abs/x.db", "file://elsewhere/abs/x.db"),
        (None, None),
    ],
)
def test_sqlite_database_path_decodes_file_uris(database: str | None, path: str | None) -> None:
    assert guard.sqlite_database_path(database) == path


def test_enforce_fails_an_unmarked_import_time_read_at_collection(tmp_path: Path) -> None:
    unmarked = HEADER + "DOC = (ROOT / 'docs' / 'a.md').read_text()\n" + "def test_x():\n    pass\n"
    root = _project(
        tmp_path,
        {
            "tests/test_imp.py": unmarked,
            "tests/test_imp_marked.py": HEADER
            + "pytestmark = pytest.mark.reads_repo(paths=['docs/a.md'])\n"
            + "DOC = (ROOT / 'docs' / 'a.md').read_text()\n"
            + "def test_y():\n    pass\n",
        },
    )
    result = _run(root, "enforce")
    assert result.returncode != 0
    assert (
        "data-read guard: tests/test_imp.py read docs/a.md "
        f"(tests/test_imp.py:{_line(unmarked, 'docs')}) at import "
        "without a module pytestmark = pytest.mark.reads_repo(paths=[...]); declare the paths "
        "or stop reading the checkout"
    ) in result.stdout
    assert "ERROR tests/test_imp.py" in result.stdout
    assert "ERROR tests/test_imp_marked.py" not in result.stdout
    marked_only = _run(root, "enforce", "tests/test_imp_marked.py")
    assert marked_only.returncode == 0, marked_only.stdout


def test_spawn_rule_counts_checkout_tools_and_exempts_the_listed_git_calls(
    tmp_path: Path,
) -> None:
    root = _project(
        tmp_path, {"tests/test_s.py": SPAWN_MODULE, "tests/fixtures/f.sh": "#!/bin/sh\n"}
    )
    (root / "bt-in-tree").mkdir()
    (root / "tests" / "fixtures" / "f.sh").chmod(0o755)
    report = tmp_path / "report.json"
    result = _run(root, "enforce", f"--basetemp={root / 'bt-in-tree'}", report=report)
    errors = _errors(result.stdout)
    assert set(errors) == {
        "test_git_on_the_checkout_counts",
        "test_bh_in_the_checkout_counts",
        "test_just_in_the_checkout_counts",
        "test_python_m_beadhive_in_the_checkout_counts",
        "test_repo_script_counts",
        "test_repo_script_elsewhere_reads_the_whole_tree",
    }, result.stdout
    assert (
        "git:rev-parse (git rev-parse started in the checkout, tests/test_s.py:"
        in (errors["test_git_on_the_checkout_counts"])
    )
    assert "** (bh started in the checkout" in errors["test_bh_in_the_checkout_counts"]
    assert "** (just justfile started in the checkout" in errors["test_just_in_the_checkout_counts"]
    assert "** (script scripts/x.sh started" in errors["test_repo_script_counts"]
    assert (
        "outside declared paths ['scripts/x.sh']"
        in (errors["test_repo_script_elsewhere_reads_the_whole_tree"])
    )
    data = json.loads(report.read_text())
    exempt = data["tests"]["tests/test_s.py::test_git_exemptions_do_not_count"]
    assert "violations" not in exempt
    assert [h["kind"] for h in exempt["host"]] == ["git-global"]


def test_a_shared_fixtures_reads_apply_to_every_item_in_its_closure(tmp_path: Path) -> None:
    root = _project(tmp_path, {"tests/test_f.py": FIXTURE_MODULE})
    result = _run(root, "enforce")
    errors = _errors(result.stdout)
    assert set(errors) == {"test_undeclared_first", "test_undeclared_second"}, result.stdout
    assert "(fixture undeclared_docs@session" in errors["test_undeclared_second"]
    selected = _run(root, None, "-m", "reads_repo", "--collect-only", "-q")
    assert "test_declared_first" in selected.stdout
    assert "test_declared_second" in selected.stdout
    assert "test_declared_outer_decorator" in selected.stdout
    assert "test_undeclared_first" not in selected.stdout


# --------------------------------------------------------------------------- pure helpers


@pytest.mark.parametrize(
    ("globs", "path", "covered"),
    [
        (["docs/**"], "docs/a/b.md", True),
        (["docs/**"], "docs", True),
        (["docs/*.md"], "docs/a/b.md", False),
        (["docs"], "docs/a.md", True),
        (["pyproject.toml"], "pyproject.toml", True),
        (["src/**"], "docs/a.md", False),
        (["**"], "git:HEAD", True),
        (["git:HEAD"], "git:rev-parse", True),
        (["git:HEAD"], "docs/a.md", False),
        (["docs/**"], "git:index", False),
        (["**/*.json"], "docs/schemas/x.json", True),
    ],
)
def test_globs_cover_reads(globs: list[str], path: str, covered: bool) -> None:
    assert guard.covers(globs, path) is covered


def _checkout(tmp_path: Path) -> guard.Checkout:
    root = tmp_path / "repo"
    (root / "scripts").mkdir(parents=True)
    (root / "scripts" / "x.sh").write_text("#!/bin/sh\n")
    return guard.Checkout(
        roots=(str(root),),
        gitdirs=(str(tmp_path / "common.git"),),
        home=str(tmp_path / "home"),
        bh_homes=(str(tmp_path / "home" / ".beadhive"),),
        excluded=(str(root / ".venv") + "/",),
    )


def _spawn(argv, cwd, checkout, env=None):
    return guard.classify_spawn("subprocess.Popen", ("x", argv, cwd, env), checkout)


def test_spawn_classification(tmp_path: Path) -> None:
    co = _checkout(tmp_path)
    repo, out = co.roots[0], str(tmp_path / "elsewhere")
    assert _spawn(["git", "rev-parse", "HEAD"], repo, co) == guard.Spawn(
        "git rev-parse", "git:rev-parse"
    )
    assert _spawn(["git", "-C", out, "log"], repo, co).path is None
    assert _spawn(["git", "-C", repo, "log"], out, co).path == "git:log"
    assert _spawn(["git", "status"], out, co, env={"GIT_DIR": repo + "/.git"}).path == "git:status"
    assert _spawn(["git", "--version"], repo, co).path is None
    assert _spawn(["git", "check-ref-format", "x"], repo, co).path is None
    assert _spawn(["git", "workspace", "list"], repo, co).path is None
    assert _spawn(["git", "config", "--global", "user.name"], repo, co).host == "git-global"
    assert _spawn(["git", "config", "--file", out + "/c", "-l"], repo, co).path is None
    assert _spawn(["git", "config", "-f", "pyproject.toml", "-l"], repo, co).path == (
        "pyproject.toml"
    )
    assert _spawn(["git", "clone", repo, out], out, co).path == "git:clone"
    assert _spawn(["git", "init", out], repo, co).path is None
    assert _spawn(["just", "--dry-run"], repo, co) == guard.Spawn("just", "**", source="justfile")
    assert _spawn(["just", "check"], repo, co).path == "**"
    assert _spawn(["just", "--list"], repo, co) == guard.Spawn("just", "justfile")
    assert _spawn(["just", "--justfile", out + "/j"], repo, co) is None
    assert _spawn(["just", "-f", repo + "/justfile", "--summary"], out, co).path == "justfile"
    assert _spawn(["just", "-f", repo + "/justfile", "-d", out, "x"], out, co).path == "**"
    assert _spawn(["bh", "work", "show"], repo, co) == guard.Spawn("bh", "**")
    assert _spawn(["bh", "work", "show"], out, co) is None
    assert _spawn([sys.executable, "-m", "beadhive"], repo, co).path == "**"
    assert _spawn([sys.executable, "-m", "pytest"], repo, co) is None
    assert _spawn([sys.executable, "scripts/x.sh"], repo, co) == guard.Spawn(
        "script", "**", source="scripts/x.sh"
    )
    assert _spawn(["./scripts/x.sh"], repo, co).path == "**"
    assert _spawn(["bash", "scripts/x.sh"], repo, co).path == "**"
    # S3: a repo script is fail-closed whatever its cwd; a script outside the checkout is not.
    assert _spawn([repo + "/scripts/x.sh"], out, co).path == "**"
    assert _spawn(["sh", out + "/x.sh"], repo, co) is None
    assert _spawn(["sh", "-c", "git status"], repo, co).path == "git:status"
    assert _spawn(["uv", "run", "--offline", "bh", "x"], repo, co).path == "**"
    assert _spawn(["env", "A=1", "just", "x"], repo, co).path == "**"
    assert guard.classify_spawn("os.system", ("git log",), co, cwd=repo).path == "git:log"


def test_spawn_argv_parsing_fails_closed(tmp_path: Path) -> None:
    """bh-063kta r2 nits 2-4: argv shapes that used to downgrade or skip a spawn."""
    co = _checkout(tmp_path)
    repo, out = co.roots[0], str(tmp_path / "elsewhere")
    # A flag after the recipe is a recipe argument, not a just option: no downgrade.
    assert _spawn(["just", "recipe", "-l"], repo, co).path == "**"
    assert _spawn(["just", "recipe", "--list"], repo, co).path == "**"
    assert _spawn(["just", "--list"], repo, co).path == "justfile"
    # Value options are skipped, so the option flags that follow still count.
    assert _spawn(["just", "--color", "never", "--list"], repo, co).path == "justfile"
    assert _spawn(["just", "--set", "a", "b", "recipe"], repo, co).path == "**"
    # An outside justfile run with the checkout as cwd reads the checkout.
    for argv in (
        ["just", "-f", out + "/j", "-d", repo, "recipe"],
        ["just", "--justfile", out + "/j", "--working-directory", repo, "recipe"],
        ["just", "--justfile=" + out + "/j", "--working-directory=" + repo, "recipe"],
    ):
        assert _spawn(argv, out, co).path == "**", argv
    assert _spawn(["just", "-f", out + "/j", "-d", out, "recipe"], repo, co) is None
    assert _spawn(["just", "--working-directory=" + repo, "recipe"], out, co).path == "**"
    # python option values are not the script.
    for argv in (
        [sys.executable, "-W", "ignore", "scripts/x.sh"],
        [sys.executable, "-X", "dev", "scripts/x.sh"],
        [sys.executable, "-Wignore", "-X", "dev", "scripts/x.sh"],
    ):
        assert _spawn(argv, repo, co) == guard.Spawn("script", "**", source="scripts/x.sh"), argv
    # ``-m`` after the script is the script's own argument.
    assert _spawn([sys.executable, "scripts/x.sh", "-m", "pytest"], repo, co).path == "**"
    assert _spawn([sys.executable, "-W", "x", "-m", "beadhive"], repo, co).path == "**"


def test_excluded_directories_in_the_checkout_are_not_the_checkout_for_spawns(
    tmp_path: Path,
) -> None:
    """N5: a child started in an in-checkout basetemp or .venv reads scratch, not the repo."""
    co = _checkout(tmp_path)
    repo = co.roots[0]
    co = dataclasses.replace(co, excluded=(*co.excluded, repo + "/bt/"))
    for cwd in (repo + "/bt", repo + "/bt/test_x0", repo + "/.venv"):
        assert _spawn(["bh", "work", "show"], cwd, co) is None, cwd
        assert _spawn(["just", "x"], cwd, co) is None, cwd
        assert _spawn(["git", "status"], cwd, co).path is None, cwd
    assert _spawn(["bh", "work", "show"], repo + "/btx", co).path == "**"


def test_path_classification(tmp_path: Path) -> None:
    co = _checkout(tmp_path)
    repo = co.roots[0]
    assert co.classify(repo + "/docs/a.md") == ("checkout", "docs/a.md")
    assert co.classify(repo + "/.git/HEAD") == ("checkout", "git:HEAD")
    assert co.classify(str(tmp_path / "common.git" / "index")) == ("checkout", "git:index")
    assert co.classify(repo + "/.venv/lib/x.py") is None
    assert co.classify(repo + "/src/__pycache__/a.cpython-312.pyc") is None
    assert co.classify("/proc/meminfo") == ("host", "proc")
    assert co.classify(f"/proc/{os.getpid()}/status") is None
    assert co.classify("/sys/fs/cgroup/cpu.max") == ("host", "sys")
    assert co.classify("/etc/beadhive/x.yaml") == ("host", "etc")
    assert co.classify(str(tmp_path / "home" / ".beadhive" / "c")) == ("host", "bh-home")
    assert co.classify(str(tmp_path / "home" / ".gitconfig")) == ("host", "home")
    assert co.classify("/") is None


def test_a_symlinked_spelling_of_the_checkout_is_the_checkout(tmp_path: Path) -> None:
    real = tmp_path / "real"
    (real / "docs").mkdir(parents=True)
    (real / "docs" / "a.md").write_text("x")
    (real / "tests").mkdir()
    (real / "tests" / "test_x.py").write_text("")
    alias = tmp_path / "alias"
    alias.symlink_to(real)
    co = guard.Checkout(roots=(str(real),))
    assert co.classify(str(alias / "docs" / "a.md")) == ("checkout", "docs/a.md")
    assert co.frame_rel(str(alias / "tests" / "test_x.py")) == "tests/test_x.py"
    assert co.frame_rel("/usr/lib/python3/x.py") is None


def test_root_aliases_come_from_sys_path_spellings_of_the_same_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = tmp_path / "real"
    (real / "src").mkdir(parents=True)
    alias = tmp_path / "alias"
    alias.symlink_to(real)
    monkeypatch.setattr(sys, "path", [str(alias / "src")])
    assert str(alias) in guard._aliases_of(str(real))


def test_marker_parsing() -> None:
    marks = [pytest.mark.reads_repo(paths=["docs/**"]).mark, pytest.mark.reads_repo(["src"]).mark]
    assert guard.marker_globs(marks) == ("docs/**", "src")
    assert guard.marker_globs([pytest.mark.perf.mark]) is None
    assert guard.marker_host_kinds([pytest.mark.reads_host(kinds=["proc"]).mark]) == {"proc"}
    assert guard.marker_host_kinds([pytest.mark.reads_host.mark]) == set(guard.HOST_KINDS)
