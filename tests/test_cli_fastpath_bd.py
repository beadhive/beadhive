"""``bh bd <verb>`` composes only the passthrough's own path (bh-zlsng).

The fast tree is the root callback plus the one ``bd`` command the full tree registers too
(:mod:`beadhive.bd_passthrough_cli`), so every guard lives in shared code. These tests pin that
structure and compare the two trees over the same inputs (refusals included): exit codes, output,
the argv / cwd / timeout / environment the bd child gets, and whether it runs at all. Nothing here
measures time; the process-level checks only look at which modules a real process loaded.
"""

from __future__ import annotations

import inspect
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from typer.main import get_command
from typer.testing import CliRunner

from beadhive import (
    bd,
    bd_passthrough_cli,
    cli,
    cli_entrypoint,
    cli_fastpath,
    cli_root,
    engine,
    frame_eligibility,
    guard,
    route,
)

ROOT = Path(__file__).resolve().parents[1]

#: Modules of the unrelated command tree a ``bh bd`` process must not load.
UNRELATED = (
    "beadhive.cli",
    "beadhive.work",
    "beadhive.alerts",
    "beadhive.doctor",
    "beadhive.hitch_plugin",
    "beadhive.run_journal",
    "beadhive.host_cli",
    "beadhive.backfill_cli",
    "beadhive.plan",
    "beadhive.release",
    "beadhive.worktree",
)

# ---- selection -------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("argv", "selected"),
    [
        (["bd", "show", "bh-1"], True),
        (["bd", "list"], True),
        (["bd", "list", "--json", "--status", "open"], True),
        (["bd", "ready", "--claim"], True),  # a write flag: still the shared guard's call
        (["bd", "update", "bh-1", "--claim"], True),
        (["bd", "create", "--json", "-"], True),
        (["bd", "dolt", "push"], True),
        (["bd", "mol", "squash", "bh-1"], True),
        (["bd", "github", "push"], True),
        (["bd", "-C", "/elsewhere", "show", "bh-1"], True),
        (["bd", "-qCdir", "show", "bh-1"], True),
        (["bd", "--actor", "ops/a", "update", "bh-1"], True),
        (["bd", "--actor=ops/a", "update", "bh-1"], True),
        # a global flag that takes a value: its value is not the verb (the guard's parser)
        (["bd", "--mem-profile", "show", "update", "bh-1"], True),
        (["bd", "list", "--hive", "x"], True),  # after the verb it is bd's argv on both trees
        # everything below composes the full tree
        (["bd"], False),
        (["bd", "--json"], False),  # global flags only: no verb
        (["bd", "--frobnicate", "show", "bh-1"], False),  # not a bd global flag
        (["bd", "-x", "show", "bh-1"], False),
        (["bd", "-a", "list"], False),
        (["bd", "frobnicate"], False),  # not a verb the fast path recognises
        (["bd", "compact"], False),
        (["bd", "flatten"], False),
        (["bd", "sql", "select 1"], False),
        (["bd", "help"], False),
        (["bd", "help", "show"], False),
        (["bd", "completion", "bash"], False),
        (["bd", "__complete", "sh"], False),
        (["bd", "--help"], False),
        (["bd", "-h"], False),
        (["bd", "show", "--help"], False),
        (["bd", "show", "-h"], False),
        (["bd", "--help=true", "show"], False),
        (["bd", "--", "show", "bh-1"], False),
        (["bd", "show", "--", "bh-1"], False),
        (["--hive", "x", "bd", "list"], False),  # a root option
        (["-a", "bd", "list"], False),
        (["--all", "bd", "list"], False),
        (["--version", "bd", "list"], False),
        (["git", "status"], False),
        (["hq", "bd", "ready"], False),
        (["hub", "bd", "ready"], False),
        ([], False),
    ],
)
def test_selection(argv, selected):
    assert cli_fastpath.selects_bd(argv) is selected
    app = cli_fastpath.app_for(argv)
    if selected:
        assert app is not None
        assert [info.name for info in app.registered_commands] == ["bd"]
    else:
        assert app is None or [info.name for info in app.registered_commands] != ["bd"]


def test_selection_reads_the_verb_with_the_guards_own_parser(monkeypatch):
    """No second bd-argv parser: what the fast path calls the verb is ``guard.bd_verb``."""
    seen = []
    monkeypatch.setattr(guard, "bd_verb", lambda args: seen.append(list(args)) or "show")
    assert cli_fastpath.selects_bd(["bd", "--whatever", "x"]) is True
    assert seen == [["--whatever", "x"]]


def test_fast_verbs_include_every_guarded_read_but_help():
    assert guard.BD_READ_VERBS - {"help"} <= cli_fastpath.bd_verbs()
    assert "help" not in cli_fastpath.bd_verbs()
    assert guard.UNPARSED_VERB not in cli_fastpath.bd_verbs()
    assert "" not in cli_fastpath.bd_verbs()


def test_shell_completion_never_takes_the_bd_fast_path(monkeypatch):
    ran: list[str] = []
    monkeypatch.setenv("_BH_COMPLETE", "bash_complete")
    monkeypatch.setattr(cli, "main", lambda: ran.append("full"))
    monkeypatch.setattr(cli_root, "run", lambda app: ran.append("fast"))
    monkeypatch.setattr(cli_entrypoint.sys, "argv", ["bh", "bd", "show", "bh-1"])

    cli_entrypoint.main()

    assert ran == ["full"]
    monkeypatch.delenv("_BH_COMPLETE")
    cli_entrypoint.main()
    assert ran == ["full", "fast"]


# ---- the two trees carry one command ---------------------------------------------------------


def _bd_leaf(app):
    return get_command(app).commands["bd"]


def test_both_trees_bind_one_bd_command_the_same_way():
    fast, full = _bd_leaf(cli_fastpath.build_bd_app()), _bd_leaf(cli.app)

    assert inspect.unwrap(fast.callback) is inspect.unwrap(full.callback)
    assert inspect.unwrap(fast.callback) is bd_passthrough_cli.bd_passthrough
    assert cli.bd_passthrough is bd_passthrough_cli.bd_passthrough
    assert fast.context_settings == full.context_settings
    assert fast.context_settings["allow_extra_args"] is True
    assert fast.context_settings["ignore_unknown_options"] is True
    assert fast.add_help_option is full.add_help_option is False
    assert [p.name for p in fast.params] == [p.name for p in full.params]
    assert (fast.hidden, fast.help) == (full.hidden, full.help)


def test_both_trees_share_one_root_callback_and_its_options():
    fast, full = get_command(cli_fastpath.build_bd_app()), get_command(cli.app)

    assert cli_fastpath.build_bd_app().registered_callback.callback is cli_root._root
    assert [p.opts for p in fast.params] == [p.opts for p in full.params]


# ---- parity over the same inputs -------------------------------------------------------------

TREES = ("full", "fast")


def _app(tree: str):
    return cli.app if tree == "full" else cli_fastpath.build_bd_app()


MINIMAL_CONFIG = (
    "schema_version: 1\nproviders: [github]\nmanaged_repos: []\notel:\n  enabled: false\n"
)


@pytest.fixture
def host(tmp_path, monkeypatch):
    """A minimally configured host (no hives, no HQ) with the passthrough on and a recorded bd
    child."""
    home = tmp_path / "home" / ".beadhive"
    home.mkdir(parents=True)
    (home / "config.yaml").write_text(MINIMAL_CONFIG)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("BH_HOME", str(home))
    monkeypatch.setenv("BH_SKIP_SETUP_CHECK", "1")
    monkeypatch.setenv("BH_BD_PASS_ENABLED", "1")
    for name in (
        "BH_DEBUG",
        "WS_DEBUG",
        "BEADS_FSCK_TIMEOUT",
        "BH_STATE_TIMEOUT_CAP",
        "BH_CONFIG",
        "WS_CONFIG",
        "BH_HQ",
        "WS_HQ",
        "BH_HQ_OPERATOR_SETTINGS",
    ):
        monkeypatch.delenv(name, raising=False)
    hive = tmp_path / "hive"
    hive.mkdir()
    monkeypatch.chdir(hive)
    child = SimpleNamespace(calls=[], rc=0, stdout="", raises=None, responses={})

    def fake_run(cmd, **kw):
        child.calls.append(
            {
                "cmd": list(cmd),
                "cwd": kw.get("cwd"),
                "timeout": kw.get("timeout"),
                "fsck": (kw.get("env") or {}).get("BEADS_FSCK_TIMEOUT"),
            }
        )
        if child.raises is not None:
            raise child.raises
        key = " ".join(cmd[1:])
        stdout = child.responses.get(key, child.stdout)
        return subprocess.CompletedProcess(cmd, child.rc, stdout, "")

    monkeypatch.setattr(bd, "_run", fake_run)
    return child


def _invoke(tree, argv, child, monkeypatch):
    child.calls.clear()
    monkeypatch.setattr(sys, "argv", ["bh", *argv])
    result = CliRunner().invoke(_app(tree), argv, prog_name="bh")
    if result.exception is not None and not isinstance(result.exception, SystemExit):
        raise result.exception
    return {
        "exit": result.exit_code,
        "stdout": _untimed(result.stdout),
        "stderr": _untimed(result.stderr),
        "calls": [dict(call) for call in child.calls],
    }


_TIMESTAMP = re.compile(r'"timestamp": "[^"]*"')


def _untimed(text: str) -> str:
    """*text* with structured-log timestamps blanked: two runs never share one."""
    return _TIMESTAMP.sub('"timestamp": "-"', text)


def _both(argv, child, monkeypatch):
    if argv and argv[0] == "bd":
        assert cli_fastpath.selects_bd(argv), "the case must exercise the fast path"
    full = _invoke("full", argv, child, monkeypatch)
    fast = _invoke("fast", argv, child, monkeypatch)
    assert fast == full
    return fast


@pytest.mark.parametrize(
    "argv",
    [
        ["bd", "show", "bh-1"],
        ["bd", "list", "--json", "--status", "open"],
        ["bd", "-C", "/elsewhere", "show", "bh-1"],
        ["bd", "--actor=ops/a", "comments", "bh-1"],
        ["bd", "list", "--hive", "x"],
        ["bd", "version"],
    ],
    ids=" ".join,
)
def test_reads_forward_the_same_argv_cwd_and_timeout(host, monkeypatch, argv):
    host.stdout = "row\n"
    outcome = _both(argv, host, monkeypatch)

    assert outcome["exit"] == 0
    assert [call["cmd"] for call in outcome["calls"]] == [["bd", *argv[1:]]]
    assert outcome["calls"][0]["timeout"] == engine.STATE_TIMEOUT
    assert outcome["calls"][0]["fsck"] is None


@pytest.mark.parametrize("rc", [1, 2, 3, 124])
def test_the_bd_exit_code_propagates(host, monkeypatch, rc):
    host.rc = rc
    assert _both(["bd", "show", "bh-1"], host, monkeypatch)["exit"] == rc


def test_a_timed_out_child_exits_124_on_both(host, monkeypatch):
    host.raises = subprocess.TimeoutExpired(["bd"], 1.0)
    assert _both(["bd", "list"], host, monkeypatch)["exit"] == 124


@pytest.mark.parametrize(
    ("env", "argv"),
    [
        ({}, ["bd", "dolt", "push"]),
        ({}, ["bd", "dolt", "pull"]),
        ({"BEADS_FSCK_TIMEOUT": "10m"}, ["bd", "dolt", "push"]),
        ({"BH_STATE_TIMEOUT_CAP": "1h"}, ["bd", "dolt", "pull"]),
    ],
)
def test_store_transfers_get_the_same_store_sized_timeout(host, monkeypatch, env, argv):
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(guard, "writer_state", lambda **kw: None)
    monkeypatch.setattr(frame_eligibility, "require_intake", lambda **kw: None)
    monkeypatch.setattr(guard, "primary_state", lambda **kw: None)
    outcome = _both(argv, host, monkeypatch)

    expected = engine.transfer_timeout(argv[1:], Path.cwd())
    assert outcome["exit"] == 0
    assert outcome["calls"][0]["timeout"] == expected.seconds > engine.STATE_TIMEOUT
    assert outcome["calls"][0]["fsck"] == os.environ.get(
        "BEADS_FSCK_TIMEOUT", str(int(expected.fsck))
    )


def test_create_is_labelled_the_same_way(host, monkeypatch):
    monkeypatch.setattr(bd, "workspace_identity", lambda cwd=None: ("github", "org", "repo"))
    monkeypatch.setattr(bd, "new_bead_problems", lambda *a, **k: [])
    outcome = _both(["bd", "create", "Fix login", "-p", "1"], host, monkeypatch)

    assert outcome["exit"] == 0
    assert outcome["calls"][-1]["cmd"][-2:] == ["-l", "provider:github,org:org,repo:repo"]


# ---- refusals --------------------------------------------------------------------------------


def test_disabled_passthrough_is_refused_the_same_way(host, monkeypatch):
    monkeypatch.delenv("BH_BD_PASS_ENABLED")
    outcome = _both(["bd", "show", "bh-1"], host, monkeypatch)

    assert outcome["exit"] == 1
    assert "passthrough is disabled" in outcome["stderr"]
    assert outcome["calls"] == []


@pytest.mark.parametrize(
    "argv",
    [
        ["bd", "update", "bh-1", "--claim"],
        ["bd", "ready", "--claim"],
        ["bd", "comments", "add", "bh-1", "text"],
        ["bd", "dep", "add", "bh-1", "bh-2"],
        ["bd", "close", "bh-1"],
        ["bd", "dolt", "push"],
        # a global flag whose value reads like a read verb must not make the write a read
        ["bd", "--mem-profile", "show", "update", "bh-1", "--claim"],
        ["bd", "--actor", "show", "update", "bh-1"],
        ["bd", "-C", "show", "close", "bh-1"],
        ["bd", "--db=x", "close", "bh-1"],
    ],
    ids=" ".join,
)
def test_writes_on_an_ineligible_frame_are_refused_the_same_way(host, monkeypatch, argv):
    monkeypatch.setattr(guard, "writer_state", lambda **kw: None)

    def refuse(**kwargs):
        raise frame_eligibility.EligibilityError("frame ineligible: quarantined")

    monkeypatch.setattr(frame_eligibility, "require_intake", refuse)
    outcome = _both(argv, host, monkeypatch)

    assert outcome["exit"] == 1
    assert "frame ineligible: quarantined" in outcome["stderr"]
    assert outcome["calls"] == []


@pytest.mark.parametrize(
    "argv",
    [["bd", "update", "bh-1", "--status", "open"], ["bd", "create", "x", "--parent", "bh-1"]],
    ids=" ".join,
)
def test_writes_on_a_cut_over_hive_are_fenced_the_same_way(host, monkeypatch, argv):
    writer = SimpleNamespace(frame="frame-b", epoch=7)
    monkeypatch.setattr(guard, "writer_state", lambda **kw: ("bh", "frame-a", writer))
    monkeypatch.setattr(guard, "_holder_status", lambda prefix, holder: "")
    outcome = _both(argv, host, monkeypatch)

    assert outcome["exit"] == 1
    assert guard.PRIMARY_REFUSAL_MARKER in outcome["stderr"]
    assert outcome["calls"] == []


def test_a_read_on_a_cut_over_hive_still_runs(host, monkeypatch):
    writer = SimpleNamespace(frame="frame-b", epoch=7)
    monkeypatch.setattr(guard, "writer_state", lambda **kw: ("bh", "frame-a", writer))
    outcome = _both(["bd", "show", "bh-1"], host, monkeypatch)

    assert outcome["exit"] == 0
    assert len(outcome["calls"]) == 1


def test_github_publish_is_refused_the_same_way(host, monkeypatch):
    monkeypatch.setenv("BH_DEV", "dev/someone")
    outcome = _both(["bd", "github", "push"], host, monkeypatch)

    assert outcome["exit"] == 1
    assert outcome["stderr"].startswith("✗")
    assert outcome["calls"] == []


def test_destructive_wisp_cleanup_is_refused_the_same_way(host, monkeypatch):
    monkeypatch.setattr(guard, "writer_state", lambda **kw: None)
    monkeypatch.setattr(frame_eligibility, "require_intake", lambda **kw: None)
    monkeypatch.setattr(guard, "primary_state", lambda **kw: None)
    rows = [{"id": "bh-w1", "type": "molecule", "status": "open", "title": "live"}]
    host.responses["mol wisp list --all --json"] = json.dumps(rows)
    outcome = _both(["bd", "mol", "squash", "bh-w1"], host, monkeypatch)

    assert outcome["exit"] == 1
    assert "refusing destructive wisp cleanup" in outcome["stderr"]
    assert [call["cmd"][1:] for call in outcome["calls"]] == [bd._WISP_MOLECULE_QUERY]


@pytest.mark.parametrize("flag", sorted(route._INLINE_FLAGS))
def test_inline_routing_flags_take_the_full_tree_and_its_refusal(host, monkeypatch, flag):
    """``bh bd --hive x list`` puts a root routing flag after the verb: the full tree refuses it
    (``route.reject_inline_flags``), and the fast path never sees it, since ``--hive`` is not one
    of bd's global flags."""
    argv = ["bd", flag, "beadhive", "list"]
    assert not cli_fastpath.selects_bd(argv)
    outcome = _invoke("full", argv, host, monkeypatch)

    assert outcome["exit"] == 1
    assert "routing flags go before the subcommand" in outcome["stderr"]
    assert outcome["calls"] == []


def test_an_unhandled_error_takes_the_same_boundary(host, monkeypatch, capsys):
    host.raises = RuntimeError("boom")
    seen = {}
    for tree in TREES:
        monkeypatch.setattr(sys, "argv", ["bh", "bd", "show", "bh-1"])
        with pytest.raises(SystemExit) as exc:
            cli_root.run(_app(tree))
        seen[tree] = (exc.value.code, _untimed(capsys.readouterr().err))

    assert seen["fast"] == seen["full"]
    assert seen["fast"][0] == 1
    assert "✗ RuntimeError: boom" in seen["fast"][1]


# ---- a real process --------------------------------------------------------------------------

_PROCESS = """
import json, sys
sys.argv = ["bh", *{argv!r}]
code = None
try:
    if {full!r}:  # the entry point's full-tree branch, forced
        from beadhive import config_store
        with config_store.process_load_memo():
            from beadhive.cli_entrypoint import _full_tree
            _full_tree().main()
    else:
        from beadhive.cli_entrypoint import main
        main()
except SystemExit as exc:
    code = exc.code
except BaseException as exc:  # escaped main: the interpreter would print a traceback, exit 1
    import traceback
    traceback.print_exc()
    code = "uncaught:" + type(exc).__name__
loaded = sorted(m for m in {unrelated!r} if m in sys.modules)
sys.stdout.flush()
print("\\n" + json.dumps({{"code": code, "loaded": loaded}}))
"""


def _process(
    argv: list[str],
    tmp_path: Path,
    rc: int = 0,
    *,
    full: bool = False,
    cwd: Path | None = None,
    env: dict[str, str] | None = None,
    prelude: str = "",
) -> dict:
    """Run ``bh <argv>`` as its own process against a stub ``bd`` that logs its argv. *prelude*
    is code the child runs before ``main`` (a fake below some layer), *env* extra variables."""
    stub_dir = tmp_path / "bin"
    stub_dir.mkdir(parents=True, exist_ok=True)
    stub = stub_dir / "bd"
    stub.write_text('#!/bin/sh\nprintf \'%s\\n\' "$*" >> "$BD_STUB_LOG"\nexit "$BD_STUB_RC"\n')
    stub.chmod(0o755)
    log = tmp_path / "bd.log"
    log.write_text("")
    extra = env or {}
    env = {
        key: value
        for key, value in os.environ.items()
        if not (key.startswith("_") and key.endswith("_COMPLETE"))
    }
    env.update(
        PATH=f"{stub_dir}{os.pathsep}{env.get('PATH', '')}",
        PYTHONPATH=str(ROOT / "src"),
        HOME=str(tmp_path / "home"),
        BH_HOME=str(tmp_path / "home" / ".beadhive"),
        BH_SKIP_SETUP_CHECK="1",
        BH_BD_PASS_ENABLED="1",
        BD_STUB_LOG=str(log),
        BD_STUB_RC=str(rc),
    )
    env.update(extra)
    script = prelude + _PROCESS.format(argv=argv, unrelated=list(UNRELATED), full=full)
    result = subprocess.run(
        [sys.executable, "-c", script],
        cwd=cwd or tmp_path,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    lines = result.stdout.strip().splitlines()
    assert lines, result.stderr
    outcome = json.loads(lines[-1])
    outcome["bd"] = log.read_text().splitlines()
    outcome["stdout"] = "\n".join(lines[:-1])
    outcome["stderr"] = _untimed(result.stderr)
    return outcome


def _without_streams(outcome: dict) -> dict:
    return {k: v for k, v in outcome.items() if k not in ("stdout", "stderr")}


def test_a_bd_read_process_skips_the_command_tree(tmp_path):
    outcome = _process(["bd", "show", "bh-1", "--json"], tmp_path, rc=3)

    assert _without_streams(outcome) == {"code": 3, "loaded": [], "bd": ["show bh-1 --json"]}


@pytest.mark.parametrize(
    ("argv", "rc"),
    [
        (["bd", "show", "bh-1", "--json"], 0),
        (["bd", "list"], 2),
        # a write on this unconfigured host: the write gate's config read fails closed, at the
        # same error boundary, before bd runs
        (["bd", "update", "bh-1", "--claim"], 0),
        (["bd", "--mem-profile", "show", "update", "bh-1"], 0),
    ],
    ids=lambda value: " ".join(value) if isinstance(value, list) else str(value),
)
def test_a_real_process_behaves_the_same_on_both_trees(tmp_path, argv, rc):
    fast = _process(argv, tmp_path / "fast", rc=rc)
    full = _process(argv, tmp_path / "full", rc=rc, full=True)

    assert fast["loaded"] == []
    assert "beadhive.cli" in full["loaded"]
    for key in ("code", "bd", "stdout"):
        assert fast[key] == full[key], key
    assert fast["stderr"].replace(str(tmp_path / "fast"), "<tmp>") == full["stderr"].replace(
        str(tmp_path / "full"), "<tmp>"
    )


@pytest.mark.parametrize(
    "argv",
    [
        ["bd", "--help"],
        ["bd", "show", "--help"],
        ["bd", "help", "show"],
        ["bd", "--", "show", "bh-1"],
    ],
    ids=" ".join,
)
def test_help_and_unrecognised_shapes_still_reach_bd_through_the_full_tree(tmp_path, argv):
    outcome = _process(argv, tmp_path)

    assert outcome["code"] in (0, None)
    assert "beadhive.cli" in outcome["loaded"]
    assert len(outcome["bd"]) == 1


def test_an_unrecognised_verb_is_guarded_on_the_full_tree(tmp_path):
    """A verb outside the fast path's list is still classified, as a write, by the same guard:
    on this unconfigured host the write gate's config read fails closed before bd runs."""
    outcome = _process(["bd", "frobnicate"], tmp_path)

    assert "beadhive.cli" in outcome["loaded"]
    assert outcome["code"] == 1
    assert outcome["bd"] == []


def test_a_root_hive_option_still_composes_the_full_tree(tmp_path):
    outcome = _process(["--hive", "no-such-hive", "bd", "list"], tmp_path)

    assert "beadhive.cli" in outcome["loaded"]
    assert outcome["bd"] == []  # no such hive: the full tree's routing refuses it


# ---- the product in-data fence, in a real process --------------------------------------------

_DOLT_STUB = """#!/bin/sh
printf '%s\\n' "$*" >> "$DOLT_STUB_LOG"
case "$*" in
  *information_schema.tables*) echo '{"rows":[{"n":1}]}' ;;
  *"FROM bh_writer"*) echo '{"rows":[{"frame":"writer-frame","epoch":3,"revision":"r1"}]}' ;;
  *) echo '{"rows":[]}' ;;
esac
"""


def _cut_over_hive(tmp_path: Path) -> tuple[Path, dict[str, str], Path]:
    """An embedded-mode hive ``fx`` under ``$GIT_WORKSPACE`` whose local data (a stub ``dolt``)
    carries ``bh_writer`` naming another frame: cut over, and this frame is not the writer.
    Nothing fakes the resolver: only :func:`beadhive.fence_data.resolve_cut_over`, registered
    by the process entry, turns these files into a fence."""
    hive = tmp_path / "ws" / "github" / "o" / "fx"
    store = hive / ".beads" / "embeddeddolt" / "fx" / ".dolt" / "noms"
    store.mkdir(parents=True)
    (store / "manifest").write_text("m")
    (hive / ".beads" / "metadata.json").write_text(
        json.dumps({"dolt_mode": "embedded", "dolt_database": "fx"})
    )
    subprocess.run(["git", "init", "-q", str(hive)], check=True)
    home = tmp_path / "home" / ".beadhive"
    home.mkdir(parents=True)
    (home / "config.yaml").write_text(MINIMAL_CONFIG)
    stub_dir = tmp_path / "bin"
    stub_dir.mkdir(parents=True, exist_ok=True)
    (stub_dir / "dolt").write_text(_DOLT_STUB)
    (stub_dir / "dolt").chmod(0o755)
    dolt_log = tmp_path / "dolt.log"
    dolt_log.write_text("")
    env = {"GIT_WORKSPACE": str(tmp_path / "ws"), "DOLT_STUB_LOG": str(dolt_log)}
    return hive, env, dolt_log


@pytest.mark.skipif(shutil.which("git") is None, reason="git missing")
@pytest.mark.parametrize("full", [False, True], ids=["fast", "full"])
def test_a_write_on_a_cut_over_hive_meets_the_product_fence_in_a_real_process(tmp_path, full):
    """The process entry registers the product fence resolver on both trees (bh-uz46l): a
    write reaches the writer guard, reads the hive's own ``bh_writer`` and is refused, and bd
    never runs. Fails if the fast branch skips registration, or if registration moves to
    ``beadhive.cli`` import time."""
    hive, env, dolt_log = _cut_over_hive(tmp_path)
    outcome = _process(
        ["bd", "update", "fx-1", "--status", "open"], tmp_path, full=full, cwd=hive, env=env
    )

    assert ("beadhive.cli" in outcome["loaded"]) is full
    assert outcome["code"] == 1
    assert "this host is not the primary for fx" in outcome["stderr"]
    assert "the hive's writer is writer-frame at epoch 3" in outcome["stderr"]
    assert outcome["bd"] == []
    assert any("bh_writer" in line for line in dolt_log.read_text().splitlines())


@pytest.mark.skipif(shutil.which("git") is None, reason="git missing")
def test_a_read_on_a_cut_over_hive_runs_in_a_real_process(tmp_path):
    hive, env, _dolt_log = _cut_over_hive(tmp_path)
    outcome = _process(["bd", "show", "fx-1"], tmp_path, cwd=hive, env=env)

    assert outcome["code"] in (0, None)
    assert (outcome["loaded"], outcome["bd"]) == ([], ["show fx-1"])


# ---- an HQ config outage below the cached fallback (bh-kjxe9) --------------------------------

#: Child prelude: HQ SQL is selected and one verified read warms the owner-only snapshot cache.
#: Then each SQL connection pass (``_load_snapshot_once``, below the retry loop, the cache, the
#: restore floor and the trusted-mode fallback, which all run for real) fails as an outage per
#: ``ZLSNG_FAIL``: ``none``; ``all``; ``first`` (only during the process's first effective
#: config load, then HQ is back); ``after-first`` (everything after the first effective config
#: load, which succeeds). Time is frozen and backoff sleeps return at once.
_OUTAGE_PRELUDE = """
import json, os
from beadhive import config_store, hq_control_plane
from beadhive.hq_sql_config import SqlConfigUnavailable, SqlFleetConfigRevisionStore
from beadhive.modules.config.domain.ports import FleetConfigDocument, FleetConfigSnapshot
_NOW = 1_800_000_000.0
_DOCS = (FleetConfigDocument("fleet.yaml", os.environ["ZLSNG_FLEET"]),)
_STATE = {"armed": False, "started": 0, "current": 0}
def _failing():
    mode = os.environ["ZLSNG_FAIL"]
    if not _STATE["armed"] or mode == "none":
        return False
    if mode == "all":
        return True
    if mode == "first":
        return _STATE["current"] == 1
    return _STATE["started"] >= 2 or (_STATE["current"] == 0 and _STATE["started"] >= 1)
def _once(self, *, revision=None, deadline=None):
    if _failing():
        raise SqlConfigUnavailable("verified HQ config connection unavailable")
    return FleetConfigSnapshot("sql:backend", "a" * 32, "gen", _NOW, _NOW + 300, _DOCS)
def _config_store(self, *, operator_key=None, duration=None, ceiling=None):
    return SqlFleetConfigRevisionStore(
        self.settings, broker=object(), clock=lambda: _NOW, sleep=lambda _s: None
    )
_real_load_sql = config_store._load_sql
def _counted_load_sql(api, host):
    _STATE["started"] += 1
    _STATE["current"] = _STATE["started"]
    try:
        return _real_load_sql(api, host)
    finally:
        _STATE["current"] = 0
SqlFleetConfigRevisionStore._load_snapshot_once = _once
hq_control_plane.SqlControlPlane.config_store = _config_store
config_store._load_sql = _counted_load_sql
hq_control_plane.SqlControlPlane(json.loads(os.environ["ZLSNG_SQL"])).config_store().load_snapshot()
_STATE["armed"] = True
"""

_SQL_FLEET = "schema_version: 1\nproviders: [github]\nmanaged_repos: []\nhq:\n  mode: dolt-server\n"


def _sql_host(tmp_path: Path, fail: str) -> dict[str, str]:
    from beadhive.modules.config.contracts import HqSqlConfig

    home = tmp_path / "home" / ".beadhive"
    home.mkdir(parents=True)
    state = tmp_path / "state"
    state.mkdir(mode=0o700)
    floor = state / "hq-config-floor.json"
    sql = {
        "enabled": True,
        "reader": {
            "host": "hq.invalid",
            "database": "hq",
            "user": "reader",
            "tls_mode": "disabled",
            "credential": {"config_path": str(tmp_path / "fnox.toml"), "profile": "p", "key": "k"},
        },
        "floor_path": str(floor),
        "backend_identity": "backend",
        "generation": "gen",
        "initial_revision": "a" * 32,
        "cache_ttl": 300,
    }
    (home / "config.yaml").write_text(
        json.dumps({"otel": {"enabled": False}, "hq": {"sql": sql}})  # JSON is YAML
    )
    fd = os.open(floor, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as handle:
        json.dump(
            {"backend": "backend", "generation": "gen", "sequence": 2, "head": "a" * 32}, handle
        )
    return {
        "BH_HQ_AUTHORITY_MODE": "trusted",
        "ZLSNG_SQL": json.dumps(HqSqlConfig.model_validate(sql).model_dump(mode="json")),
        "ZLSNG_FLEET": _SQL_FLEET,
        "ZLSNG_FAIL": fail,
    }


_OUTAGE_READ = ["bd", "show", "bh-1"]
_OUTAGE_WRITES = [
    ["bd", "update", "bh-1", "--claim"],
    ["bd", "close", "bh-1"],
    ["bd", "create", "x"],
    ["bd", "dolt", "push"],
    ["bd", "--mem-profile", "show", "update", "bh-1"],
]


def _on_both_trees(tmp_path: Path, argv: list[str], fail: str) -> dict[str, dict]:
    outcomes = {}
    for tree, full in (("fast", False), ("full", True)):
        env = _sql_host(tmp_path / tree, fail)
        outcomes[tree] = _process(
            argv, tmp_path / tree, full=full, env=env, prelude=_OUTAGE_PRELUDE
        )
    return outcomes


@pytest.mark.parametrize("argv", [_OUTAGE_READ, *_OUTAGE_WRITES], ids=" ".join)
def test_with_hq_up_the_sql_host_runs_bd_on_both_trees(tmp_path, argv):
    """The control for the outage cases below: the same SQL-selected host, HQ reachable."""
    for tree, outcome in _on_both_trees(tmp_path, argv, "none").items():
        assert outcome["code"] in (0, None), (tree, outcome["stderr"])
        assert outcome["bd"] == [" ".join(argv[1:])], tree


def test_an_hq_config_outage_fails_a_read_closed_on_both_trees(tmp_path):
    """Trusted mode, a valid cached verified snapshot, every SQL pass failing. ``config.load()``
    never takes the cached fallback (only a hive-local ``load_fleet`` read may), so bd never
    runs. The full tree fails importing ``beadhive.cli`` and the fast tree while it runs, both at
    the shared error boundary with one line (bh-h1gt9d)."""
    fast, full = _on_both_trees(tmp_path, _OUTAGE_READ, "all").values()

    assert fast["bd"] == full["bd"] == []
    assert fast["code"] == full["code"] == 1
    for outcome in (fast, full):
        assert (
            "✗ SqlConfigUnavailable: verified HQ config connection unavailable"
            in (outcome["stderr"])
        )
        assert "Traceback" not in outcome["stderr"]
    # the precondition holds: the cache is valid and a hive-local read did degrade to it
    assert "using the cached verified HQ config" in fast["stderr"]


@pytest.mark.parametrize("fail", ["all", "first", "after-first"])
@pytest.mark.parametrize("argv", _OUTAGE_WRITES, ids=" ".join)
def test_a_write_runs_bd_on_the_fast_tree_only_when_the_full_tree_would(tmp_path, argv, fail):
    """A write makes the full tree's startup config reads before anything else
    (``cli_fastpath.prepare``), so under any of these outages it fails exactly where the full
    tree fails, with the same uncaught error, and runs bd exactly when the full tree does."""
    fast, full = _on_both_trees(tmp_path, argv, fail).values()

    assert fast["bd"] == full["bd"]
    assert fast["code"] == full["code"]
    if fail != "first":
        assert fast["bd"] == []


def test_a_read_after_a_good_first_config_load_differs_by_design(tmp_path):
    """Not a write, so not held to the full tree's startup reads: the fast tree loads the
    effective config once and reuses it for the command (the per-invocation memo, bh-pc9rf),
    where the full tree's second, hive-local load hits the outage. Pinned so a change to it is
    deliberate."""
    fast, full = _on_both_trees(tmp_path, _OUTAGE_READ, "after-first").values()

    assert full["bd"] == [] and full["code"] not in (0, None)
    assert fast["bd"] == ["show bh-1"] and fast["code"] in (0, None)
