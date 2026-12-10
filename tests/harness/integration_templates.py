"""Integration-lane templates that are built once, not once per module visit (bh-tx6h9q).

LPT packing (``harness.duration_order``) interleaves modules on every xdist worker, and pytest
tears a module-scoped fixture down each time a worker moves to another module. The expensive
module fixtures of the integration lane were therefore rebuilt over and over (spike bh-dbq2fi,
E6: ~494 worker-seconds). Each one here is acquired by a SESSION-scoped fixture in its consuming
modules and is built once:

* :func:`intake_store_template` -- the initialised intake store (``git init`` + embedded
  ``bd init`` with the intake scope's operational prefix) that the six ``test_intake_*_int``
  modules used to build separately. Built ONCE PER RUN across workers
  (:func:`harness.shared_build.build_tree_once`); every test copies it (copy-on-acquire) and
  never writes into it.
* :func:`shared_bd_hive` -- the real-``bd`` conformance store (:class:`BdHive`, server mode) that
  ``test_runtime_conformance`` and ``test_seat_manager_conformance`` share. Built ONCE PER WORKER
  (:func:`harness.shared_build.once_per_worker`): it is a live store with a running sql-server,
  so it cannot be shared across processes. It is shared, not copied, exactly as it was within a
  module before: every conformance case creates its own bead and reads only that bead and its
  own gate. It carries its own disposable ``bd serve`` (:class:`harness.bd_serve.ApiBdHive`,
  bh-1q9kbi), started with it and stopped by pid at its close, so the hive's own bead CRUD takes
  the Beads API route; the gate stays ``bd``.

The signed-HQ ``_prepared_hqs`` pool lives with its builder in ``test_hq_authority_backend``.
"""

from __future__ import annotations

from pathlib import Path

#: ``harness.shared_build`` name of the run-wide intake store template.
INTAKE_TEMPLATE = "intake-store-template"
#: ``harness.shared_build.once_per_worker`` key of the shared conformance ``BdHive``.
BD_HIVE = "conformance-bd-hive"


def _build_intake_store(root: Path) -> None:
    from beadhive.testing.intake import SCOPE
    from harness.beads import init_embedded
    from harness.world import git

    git("init", "-q", "-b", "main", cwd=root)
    init_embedded(root, SCOPE.operational_prefix)


def intake_store_template(tmp_path_factory) -> Path:
    """The run-wide initialised intake store. Copy it (``shutil.copytree``); never write into it."""
    from harness.shared_build import build_tree_once

    return build_tree_once(tmp_path_factory, INTAKE_TEMPLATE, _build_intake_store)


def shared_bd_hive(tmp_path_factory):
    """This worker's scratch real-``bd`` conformance store and its ``bd serve``, built on first
    use.

    The caller's session fixture closes it at session end (``BdHive.close`` is idempotent, so
    every consuming module's fixture may)."""
    from harness.bd_serve import ApiBdHive
    from harness.shared_build import once_per_worker

    return once_per_worker(BD_HIVE, lambda: ApiBdHive(tmp_path_factory.mktemp("bdhive")))
