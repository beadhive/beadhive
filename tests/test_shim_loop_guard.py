"""The payload drops the Rust shim's loop guard at startup (bh-dtlxfa; F2 from bh-42b8ob).

The shim sets ``BH_SHIM_EXEC_PID`` to its own pid just before it execs the payload, and refuses
to run if it ever finds its own pid there. Left in the payload's environment, the variable
would reach every child, so a ``bh`` re-exec'd in the same process, or started as the same pid
in a new pid namespace, would be refused as a shim that exec'd itself. Every installed entry
point therefore unsets it first (``beadlog``, a separate library, is covered by its own tests).
"""

from __future__ import annotations

import importlib
import os
import sys
from pathlib import Path

import pytest

from beadhive import bootstrap

GUARD = "BH_SHIM_EXEC_PID"


@pytest.mark.reads_repo(paths=["crates/beadhive/src/guard.rs"])
def test_the_guard_name_is_the_shims() -> None:
    lib = Path(__file__).resolve().parents[1] / "crates" / "beadhive" / "src" / "guard.rs"
    assert bootstrap.SHIM_LOOP_GUARD == GUARD
    assert f'pub const LOOP_GUARD_VAR: &str = "{GUARD}";' in lib.read_text(encoding="utf-8")


@pytest.mark.parametrize(
    ("module", "target", "attr"),
    [
        ("beadhive.bootstrap.cli", "beadhive.cli_entrypoint", "main"),
        ("beadhive.bootstrap.mcp", "beadhive.mcp", "main"),
        ("beadhive.bootstrap.host", "beadhive.host_daemon_entrypoint", "main"),
        ("beadhive.bootstrap.frame_bridge", "beadhive.frame_bridge_runtime", "main"),
    ],
)
def test_each_beadhive_entry_point_drops_the_guard_before_it_starts(
    module: str, target: str, attr: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = importlib.import_module(module)
    seen: list[str | None] = []
    monkeypatch.setattr(
        importlib.import_module(target), attr, lambda: seen.append(os.environ.get(GUARD))
    )
    monkeypatch.setattr(sys, "argv", [module])
    monkeypatch.setenv(GUARD, "4242")
    root.main()
    assert seen == [None]
    assert GUARD not in os.environ


def test_a_child_of_the_payload_does_not_inherit_the_guard(monkeypatch: pytest.MonkeyPatch) -> None:
    import subprocess

    monkeypatch.setenv(GUARD, "4242")
    bootstrap.drop_shim_loop_guard()
    out = subprocess.run(
        [sys.executable, "-c", f"import os; print(os.environ.get({GUARD!r}))"],
        check=True,
        capture_output=True,
        text=True,
    )
    assert out.stdout.strip() == "None"
