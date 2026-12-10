"""Guard: per-test sandbox directories are allocated in O(1) (bh-hqjpo3).

pytest's numbered ``mktemp`` ``scandir``s the whole per-worker basetemp on every call, so each of
the nine sandbox fixtures got slower the more tests a worker had already run.  This counts the
``os.scandir`` calls on the basetemp (never time) while the sandbox fixtures run against a
basetemp of growing size.  The real guard is that the scandir count is 0 per sandbox (the old
numbered ``mktemp`` scanned once per call); constancy across sizes alone would also pass on the
old code, so both asserts matter.

This test is coupled to private pytest API: ``TempPathFactory(..., _ispytest=True)`` and
``FixtureFunctionDefinition._get_wrapped_function``.  A pytest upgrade that changes either fails
loudly here (TypeError/AttributeError) rather than silently passing; fix the shim then.
"""

from __future__ import annotations

import inspect
import os
from pathlib import Path

import pytest
from _pytest.tmpdir import TempPathFactory

import stateful_fixtures

SANDBOX_FIXTURES = (
    "_sandbox_bh_home",
    "_sandbox_claude_home",
    "_sandbox_codex_home",
    "_sandbox_global_git_config",
    "_sandbox_workspace_root",
    "_sandbox_validation_host",
    "_sandbox_shared_server",
    "_sandbox_dolt_root",
)


def _body(definition):
    getter = getattr(definition, "_get_wrapped_function", None)
    return getter() if getter else definition.__wrapped__


def _conftest_fixture(config, name):
    for plugin in config.pluginmanager.get_plugins():
        if hasattr(plugin, name):
            return getattr(plugin, name)
    raise AssertionError(f"no conftest provides {name}")


def _factory(base: Path) -> TempPathFactory:
    return TempPathFactory(None, 3, "all", lambda *a, **k: None, basetemp=base, _ispytest=True)


def _run_sandboxes(factory, bodies) -> None:
    with pytest.MonkeyPatch.context() as mp:
        for body in bodies:
            params = inspect.signature(body).parameters
            available = {"tmp_path_factory": factory, "monkeypatch": mp}
            result = body(**{name: available[name] for name in params})
            if inspect.isgenerator(result):
                for _ in result:
                    pass


def _basetemp_scans(tmp_path: Path, entries: int, bodies) -> int:
    base = tmp_path / f"base-{entries}"
    base.mkdir()
    for i in range(entries):
        (base / f"seed-{i}").mkdir()
    factory = _factory(base)
    scans: list[str] = []
    real = os.scandir

    def counting(path=".", *a, **k):
        if Path(os.fspath(path)) == base:
            scans.append(os.fspath(path))
        return real(path, *a, **k)

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(os, "scandir", counting)
        _run_sandboxes(factory, bodies)
    return len(scans)


def test_sandbox_allocation_does_not_scan_a_growing_basetemp(tmp_path, request):
    bodies = [_body(getattr(stateful_fixtures, n)) for n in SANDBOX_FIXTURES]
    bodies.append(_body(_conftest_fixture(request.config, "_no_host_process_version_scan")))
    counts = {n: _basetemp_scans(tmp_path, n, bodies) for n in (0, 25, 200)}
    assert len(set(counts.values())) == 1, counts
    assert counts[0] == 0, counts


def test_sandbox_dirs_are_distinct_per_call(tmp_path):
    factory = _factory(tmp_path)
    dirs = {stateful_fixtures.sandbox_dir(factory, "bh-home") for _ in range(20)}
    assert len(dirs) == 20
    assert all(d.is_dir() and d.parent == tmp_path for d in dirs)
