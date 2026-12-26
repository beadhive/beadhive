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

import pytest

from beadhive import cli_entrypoint
from beadhive.kernel import startup_gc

#: ``argv[1]``: a JSON spec; ``argv[2:]``: the ``bh`` arguments. One JSON line on fd 3 (a file).
CHILD = """
import gc, json, sys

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
if spec.get("probe"):
    import beadhive.cli_root as root

    real = root._announce_authority_enforcement

    def probe(ctx):
        seen["inside"] = state()
        real(ctx)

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
