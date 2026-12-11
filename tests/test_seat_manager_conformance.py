"""A runtime that only passes ``schedule()`` inputs through to the seat manager passes the strict
conformance kit (bh-gp4mf): every static check, the crash checks, and the loop probe.

``_PassThrough`` is what an outside runtime's adapter amounts to. ``schedule()`` builds
:func:`beadhive.runtime.manager.command` from its own arguments and starts it as its host would
(here: a process in its own session, standing in for a Gas City session), and ``observe()`` is
:func:`beadhive.runtime.manager.observe`. The kit's stand-in seat only prints, so every terminal
answer the kit accepts is one the manager recorded.

On the hermetic :class:`FileHive` the manager keeps the result local (``publish=none``) and
``observe()`` publishes it through the kit's sink. On a real scratch bd store the manager writes
``bh.outcome.<session_id>`` itself through the outcome sink, which is what
``no-lifecycle-writes`` diffs: its only bead write.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess

import pytest

from beadhive import outcome
from beadhive.runtime import RoleHandle, manager
from beadhive.runtime.conformance import (
    LOOP_CHECKS,
    BdHive,
    FileHive,
    RuntimeConformanceSuite,
    RuntimeEnv,
    run_conformance,
    verdict,
)
from beadhive.runtime.conformance.bdhive import scrubbed_env
from beadhive.runtime.conformance.checks import CHECKS
from harness.integration_templates import shared_bd_hive

needs_bd = pytest.mark.skipif(shutil.which("bd") is None, reason="bd not installed")
HANG_GUARD = 60.0


def _cli_config(root) -> dict[str, str]:
    """The environment a manager needs to write through ``bd`` into the kit's scratch store:
    a throwaway bh config on the ``cli`` beads route, and no shared-server variables."""
    from beadhive.modules.config.contracts import SCHEMA_VERSION

    root.mkdir(parents=True, exist_ok=True)
    cfg = root / "config.yaml"
    cfg.write_text(
        f"schema_version: {SCHEMA_VERSION}\nproviders: [github]\nmanaged_repos: []\n"
        "work:\n  beads:\n    route: cli\n",
        encoding="utf-8",
    )
    return {"BH_HOME": str(root), "BH_CONFIG": str(cfg)}


class _PassThrough:
    """schedule() inputs, straight to the manager; observe() is the manager's reader."""

    name = "managed"

    def __init__(self, env: RuntimeEnv):
        self.env = env
        self.state_dir = env.workspace.parent / "manager-state"
        self.on_bd = isinstance(env.hive, BdHive)
        self._procs: list[subprocess.Popen] = []
        self._child_env = dict(scrubbed_env() if self.on_bd else os.environ)
        if self.on_bd:
            self._child_env.update(_cli_config(env.workspace.parent / "manager-bh"))

    def schedule(
        self, bead_id, role, *, workspace, instructions, session_id, model=None, decision=None
    ):
        argv = manager.command(
            bead_id,
            role,
            workspace=workspace,
            instructions=instructions,
            session_id=session_id,
            model=model,
            decision=decision,
            # Host configuration, not processing: the kit's seat, and where results go.
            seat_command=self.env.seat_command,
            bundle="",
            state_dir=self.state_dir,
            hive_dir=self.env.hive.store if self.on_bd else None,
            publish=manager.PUBLISH_BEAD if self.on_bd else manager.PUBLISH_NONE,
            actor="dev/managed",
        )
        self._procs.append(
            subprocess.Popen(
                argv,
                cwd=self.env.workspace.parent,  # never the checkout (bh-xma5bg)
                env=self._child_env,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
        )
        return RoleHandle(bead_id=bead_id, session_id=session_id)

    def _publish(self, record: dict) -> bool:
        self.env.hive.record_outcome(
            record["bead_id"], record["session_id"], json.dumps(record["document"])
        )
        return True  # written now, or already there: the sink is write-once

    def _read(self, bead_id: str, session_id: str):
        metadata = self.env.hive.snapshot(bead_id).metadata
        return outcome.from_metadata(metadata, session_id, bead_id=bead_id)

    def observe(self, handle):
        return manager.observe(
            handle, state_dir=self.state_dir, publisher=self._publish, read_bead=self._read
        )

    def on_gate_resolved(self, resolution):
        pass

    def close(self):
        """Every manager this runtime started exits once its turn is recorded; wait for that."""
        for proc in self._procs:
            proc.wait(timeout=HANG_GUARD)


@pytest.mark.reads_repo(paths=["**"])
class TestManagedRuntimeConformance(RuntimeConformanceSuite):
    """Hermetic: the JSON FileHive (the result reaches it through observe's publish)."""

    def make_hive(self, root):
        return FileHive(root / "hive")

    def make_runtime(self, env):
        return _PassThrough(env)


@pytest.fixture(scope="session")
def bd_hive(tmp_path_factory):
    """This worker's scratch bd store, shared with test_runtime_conformance."""
    hive = shared_bd_hive(tmp_path_factory)
    yield hive
    hive.close()


@pytest.mark.integration
@needs_bd
class TestManagedRuntimeConformanceOnBd(RuntimeConformanceSuite):
    """A real scratch bd store, where the manager writes the outcome record itself. Opts in to
    the loop probe."""

    close_hive = False
    loop_probe = True

    @pytest.fixture(autouse=True)
    def _shared(self, bd_hive):
        self._hive = bd_hive

    def make_hive(self, root):
        return self._hive

    def make_runtime(self, env):
        return _PassThrough(env)


@pytest.mark.integration
@needs_bd
def test_the_pass_through_runtime_is_go_with_the_loop_probe(bd_hive):
    results = run_conformance(_PassThrough, hive=bd_hive, timeout=HANG_GUARD, loop=True)
    assert [r.check for r in results] == [*CHECKS, *LOOP_CHECKS]
    assert [r.check for r in results if not r.passed] == []
    assert verdict(results).startswith("GO: ")
