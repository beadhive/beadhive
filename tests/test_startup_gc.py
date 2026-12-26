"""The collector is paused only while the ``bh`` command line loads (bh-f5v5o4).

Each case runs the real entry point, ``beadhive.bootstrap.cli.main``, in a child interpreter with
its own empty ``HOME``. The child records what the collector was doing while the command tree was
imported, inside the command and after the entry returned: whether it was on, and how many objects
had been frozen since the child started.
Nothing here measures time.
"""

from __future__ import annotations

import gc
import json
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from beadhive import backfill_history, cli_entrypoint
from beadhive.kernel import startup_gc
from beadhive_plugins import outside_code

#: ``argv[1]``: a JSON spec; ``argv[2:]``: the ``bh`` arguments. One JSON line on fd 3 (a file).
CHILD = """
import gc, json, os, sys

spec = json.loads(sys.argv[1])
START = gc.get_freeze_count()  # not zero in a fresh interpreter
seen = {"loading": None, "inside": None}


def state():
    return [gc.isenabled(), gc.get_freeze_count() - START]


class Watch:
    def find_spec(self, name, path=None, target=None):
        if name == "beadhive.cli_root" and seen["loading"] is None:
            seen["loading"] = state()
            if spec.get("fail"):
                raise {"ImportError": ImportError, "KeyboardInterrupt": KeyboardInterrupt}[
                    spec["fail"]
                ]("planted")
        return None


if spec.get("user_disabled"):
    gc.disable()
if spec.get("reclaim"):
    import beadhive.worktree_local_reclaim as reclaim

    def reclaim_main(*args, **kwargs):
        seen["inside"] = state()
        return 0

    reclaim.main = reclaim_main


def load_plugin(plugin):
    from importlib.metadata import EntryPoint

    if not plugin["loader"]:
        return
    if plugin["path"]:
        sys.path.insert(0, plugin["path"])

    def entry_points(group):
        return [EntryPoint(name="planted", value=plugin["target"], group=group)]

    if plugin["loader"] == "runtime":
        from beadhive.modules.config.domain import runtime_names

        runtime_names.load_entry_point("planted", entry_points=entry_points)
    else:
        from beadhive.modules.config.application import plugin_settings

        assert plugin_settings._load_check("planted", entry_points) is not None


if spec.get("plugin"):
    import atexit

    # Registered first, so it runs last: what bh or a loader registered has already run.
    def report():
        if spec["out"]:
            seen["frozen_at_exit"] = gc.get_freeze_count()
            with open(spec["out"], "w") as out:
                json.dump(seen, out)

    atexit.register(report)
    if not spec["plugin"].get("late"):
        load_plugin(spec["plugin"])
if spec.get("probe"):
    import beadhive.cli_root as root

    real = root._announce_authority_enforcement

    def probe(ctx):
        seen["inside"] = state()
        real(ctx)
        if spec.get("plugin", {}).get("late"):
            load_plugin(spec["plugin"])

    root._announce_authority_enforcement = probe
else:
    sys.meta_path.insert(0, Watch())
sys.argv = ["bh", *sys.argv[2:]]
from beadhive.bootstrap.cli import main

code = 0
try:
    main()
except SystemExit as exit_:
    code = exit_.code
except BaseException as error:
    code = type(error).__name__
seen["after"] = state()
seen["code"] = code
with open(spec["out"], "w") as out:
    json.dump(seen, out)
if spec.get("fork"):
    child = os.fork()
    if child == 0:
        spec["out"] = None  # the parent reports
        sys.exit(0)  # a forked child that shuts the interpreter down normally
    os.waitpid(child, 0)
"""


def _run(tmp_path: Path, *argv: str, switch: str | None = None, **spec):
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    out = tmp_path / "seen.json"
    out.unlink(missing_ok=True)
    env = {
        "HOME": str(home),
        "BH_HOME": str(home / ".beadhive"),
        "GIT_WORKSPACE": str(home / "ws"),
        "BH_SKIP_SETUP_CHECK": "1",
        "PATH": "/usr/bin:/bin",
        "LANG": "C.UTF-8",
    }
    if switch is not None:
        env[startup_gc.ENV] = switch
    result = subprocess.run(
        [sys.executable, "-c", CHILD, json.dumps({**spec, "out": str(out)}), *argv],
        env=env,
        cwd=home,
        capture_output=True,
        text=True,
    )
    assert out.exists(), result.stderr
    return json.loads(out.read_text()), result


def test_the_collector_is_off_while_loading(tmp_path):
    seen, result = _run(tmp_path, "config", "path")
    assert seen["code"] == 0, result.stderr
    assert seen["loading"] == [False, 0]


def test_inside_a_command_it_is_on_again_and_what_loading_built_is_frozen(tmp_path):
    seen, result = _run(tmp_path, "config", "path", probe=True)
    assert seen["code"] == 0, result.stderr
    enabled, frozen = seen["inside"]
    assert enabled and frozen > 10_000  # the command tree's objects


@pytest.mark.parametrize("value", ["off", "0", "false", "no", " OFF "])
def test_the_switch_keeps_the_collector_on_throughout(tmp_path, value):
    seen, _ = _run(tmp_path, "config", "path", switch=value)
    assert seen["loading"] == [True, 0] and seen["after"] == [True, 0]
    inside, _ = _run(tmp_path, "config", "path", switch=value, probe=True)
    assert inside["inside"] == [True, 0]


def test_a_collector_the_user_switched_off_stays_off(tmp_path):
    seen, _ = _run(tmp_path, "config", "path", user_disabled=True)
    assert seen["loading"] == [False, 0] and seen["after"] == [False, 0]


@pytest.mark.parametrize("failure", ["ImportError", "KeyboardInterrupt"])
def test_it_comes_back_on_when_loading_fails_or_is_interrupted(tmp_path, failure):
    seen, _ = _run(tmp_path, "config", "path", fail=failure)
    assert seen["loading"] == [False, 0]
    assert seen["code"] != 0 and seen["after"][0] is True


@pytest.mark.parametrize("argv", [("--help",), ("--version",), ("no-such-verb",)])
def test_it_comes_back_on_when_no_command_runs(tmp_path, argv):
    seen, _ = _run(tmp_path, *argv)
    assert seen["after"][0] is True


@pytest.mark.parametrize("argv", [("mcp", "--help"), ("host", "--help")])
def test_a_service_verb_loads_collected_and_freezes_nothing(tmp_path, argv):
    seen, result = _run(tmp_path, *argv)
    assert seen["code"] == 0, result.stderr
    assert seen["loading"] == [True, 0] and seen["after"] == [True, 0]


def test_a_generated_service_unit_is_not_paused_or_frozen(tmp_path):
    seen, _ = _run(tmp_path, "_service", "no-such-service")
    assert seen["after"] == [True, 0]


def test_in_process_callers_are_unaffected(monkeypatch, capsys):
    monkeypatch.setattr(cli_entrypoint.sys, "argv", ["bh", "--version"])
    before = (gc.isenabled(), gc.get_freeze_count())
    cli_entrypoint.main()
    startup_gc.resume()  # nothing was paused: it must not freeze the caller's objects
    startup_gc.cancel()
    assert (gc.isenabled(), gc.get_freeze_count()) == before
    assert capsys.readouterr().out.strip()


@pytest.mark.parametrize(
    "argv",
    [("--help",), ("--version",), ("config", "path"), ("work", "--help"), ("no-such-verb",)],
    ids=" ".join,
)
def test_output_and_exit_status_are_the_same_either_way(tmp_path, argv):
    paused, with_pause = _run(tmp_path, *argv)
    kept, without = _run(tmp_path, *argv, switch="off")
    assert paused["code"] == kept["code"]
    assert (with_pause.stdout, with_pause.stderr) == (without.stdout, without.stderr)


@pytest.mark.parametrize(
    "argv",
    [
        ("worktree", "local-reclaim"),
        ("worktree", "status", "--local-safe"),
        ("wt", "prune", "--local-safe"),
    ],
    ids=" ".join,
)
def test_local_reclaim_runs_with_the_collector_on_again(tmp_path, argv):
    seen, result = _run(tmp_path, *argv, reclaim=True)
    assert seen["code"] == 0, result.stderr
    enabled, frozen = seen["inside"]
    assert enabled and frozen > 0


#: A plugin module: it keeps an unclosed file in a global that refers back to itself, so only the
#: collector at shutdown can finalize it.
PLANTED = """
CACHE = {}
CACHE["self"] = CACHE
CACHE["file"] = open(__file__ + ".log", "a")
CACHE["file"].write("kept;")
SCHEMA = {"type": "object"}
def make(cfg, entry):
    return None
"""


@pytest.mark.parametrize("fork", [False, True], ids=["exit", "exit after a forked child"])
@pytest.mark.parametrize("when", ["while loading", "inside the command"])
@pytest.mark.parametrize("loader", ["runtime", "settings"])
def test_an_outside_plugin_is_finalized_at_exit(tmp_path, loader, when, fork):
    target = "planted_plugin:" + ("make" if loader == "runtime" else "SCHEMA")
    plugin = {"loader": loader, "target": target, "late": when == "inside the command"}
    seen, _ = _run(tmp_path, "config", "path", plugin={"path": None, "loader": None})
    assert seen["frozen_at_exit"] > 10_000  # nothing loaded: the freeze stays
    folder = tmp_path / "plugin"
    folder.mkdir()
    (folder / "planted_plugin.py").write_text(PLANTED)
    seen, result = _run(
        tmp_path, "config", "path", fork=fork, probe=True, plugin={"path": str(folder), **plugin}
    )
    assert seen["code"] == 0, result.stderr
    assert seen["inside"][1] > 10_000  # frozen while the command runs
    assert seen["frozen_at_exit"] == 0
    assert "kept;" in (folder / "planted_plugin.py.log").read_text()


@pytest.mark.parametrize(
    "loader,target",
    [
        ("runtime", "beadhive.runtime:_local_factory"),
        ("settings", "beadhive.kernel.startup_gc:ENV"),
    ],
)
def test_bhs_own_plugins_leave_the_freeze_through_exit(tmp_path, loader, target):
    seen, result = _run(
        tmp_path,
        "config",
        "path",
        probe=True,
        plugin={"path": None, "loader": loader, "target": target, "late": True},
    )
    assert seen["code"] == 0, result.stderr
    assert seen["frozen_at_exit"] > 10_000


@pytest.mark.reads_repo(paths=["packages/**"])
def test_every_distribution_of_this_repo_counts_as_bhs_own():
    packages = Path(__file__).parents[1] / "packages"
    modules = {
        init.parent.name
        for init in packages.glob("*/src/*/__init__.py")
        if init.parents[2].name != "_template"
    }
    assert modules | {"beadhive"} == outside_code.OWN


#: Note ``argv[1]`` twice in a fresh interpreter and print what was registered to run at exit.
NOTE = """
import atexit, gc, sys
from beadhive_plugins.outside_code import note_import

registered = []
atexit.register = registered.append
note_import(sys.argv[1])
note_import(sys.argv[1])
assert all(handler is gc.unfreeze for handler in registered)
print(len(registered))
"""


@pytest.mark.parametrize(
    "target,registrations",
    [
        ("beadlog_sources.git_reader:GitReader", 0),
        ("beadhive", 0),
        ("beadhive_extra.reader:Reader", 1),
        ("vendor.beadhive:Reader", 1),
        ("", 1),
    ],
)
def test_note_import_decides_by_the_top_level_module(target, registrations):
    result = subprocess.run([sys.executable, "-c", NOTE, target], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    assert int(result.stdout) == registrations


def test_the_backfill_reader_loader_notes_its_target_first(monkeypatch):
    calls = []
    monkeypatch.setattr(backfill_history, "note_import", calls.append)

    def load(registration):
        calls.append("loaded")
        raise LookupError

    monkeypatch.setattr(backfill_history, "load_reader", load)
    registration = SimpleNamespace(target="vendor.reader:Reader")
    with pytest.raises(LookupError):
        backfill_history.read_sources(Path("."), [("v", registration)], None, [])
    assert calls == ["vendor.reader:Reader", "loaded"]
