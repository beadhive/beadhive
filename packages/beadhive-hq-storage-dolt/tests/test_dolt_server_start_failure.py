"""A :class:`DoltSqlServer` that fails to become ready leaves nothing running (bh-swbesr).

The child is a planted ``dolt`` script, so no Dolt binary, server or port traffic is involved."""

from __future__ import annotations

import os
import selectors
import shlex
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest

from beadhive_hq_storage_dolt import contract

_NEVER_READY = f"exec {shlex.quote(sys.executable)} -c 'import signal; signal.pause()'"
_EXITS_FIRST = "echo planted dolt gives up\nexit 3"


class _Interrupted(selectors.DefaultSelector):
    def select(self, timeout: float | None = None) -> list:
        raise KeyboardInterrupt("planted interruption")


def _alive(pid: int) -> bool:
    """Whether ``pid`` still names a process, a running one or an unreaped one."""
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


@pytest.mark.parametrize(
    ("script", "budget", "selector", "error", "message"),
    [
        (_NEVER_READY, 0.0, None, RuntimeError, "not ready within"),
        (_NEVER_READY, None, _Interrupted, KeyboardInterrupt, "planted interruption"),
        (_EXITS_FIRST, None, None, RuntimeError, "exited before it was ready.*\n.*gives up"),
    ],
    ids=["never-ready", "interrupted", "exits-first"],
)
def test_a_failed_start_reaps_the_child_before_it_releases_the_slot(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    script: str,
    budget: float | None,
    selector: type[selectors.BaseSelector] | None,
    error: type[BaseException],
    message: str,
) -> None:
    planted = tmp_path / "dolt"
    planted.write_text(f"#!/bin/sh\n{script}\n")
    planted.chmod(0o755)
    monkeypatch.setattr(contract.shutil, "which", lambda _name: str(planted))
    if budget is not None:
        monkeypatch.setattr(contract, "_START_BUDGET_S", budget)
    if selector is not None:
        monkeypatch.setattr(contract.selectors, "DefaultSelector", selector)

    logs: list[Any] = []
    open_path = Path.open

    def recording_open(path: Path, *args: Any, **kwargs: Any) -> Any:
        handle = open_path(path, *args, **kwargs)
        if path.name == "server.log":
            logs.append(handle)
        return handle

    monkeypatch.setattr(Path, "open", recording_open)
    server = contract.DoltSqlServer(tmp_path / "server", driver=lambda **_kwargs: None)
    at_release: list[dict[str, bool]] = []

    @contextmanager
    def slot() -> Iterator[int]:
        try:
            yield 0
        finally:
            process = server._process
            assert process is not None and process.stdout is not None
            at_release.append(
                {
                    "child alive": _alive(process.pid),
                    "pipe closed": process.stdout.closed,
                    "log closed": all(log.closed for log in logs),
                }
            )

    monkeypatch.setattr(contract, "_dolt_slot", slot)
    try:
        with pytest.raises(error, match=message):
            server.__enter__()
        assert len(logs) == 1
        assert at_release == [{"child alive": False, "pipe closed": True, "log closed": True}]
    finally:
        # Only reached with a live child when the code under test leaked it.
        if server._process is not None and server._process.returncode is None:
            server._process.kill()
            server._process.wait()
