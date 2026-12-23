"""Where the conformance kit's real-``bd`` hive gets its Dolt server (bh-nivsty).

:class:`beadhive.runtime.conformance.BdHive` creates its scratch store itself (``bd init
--server``, in :meth:`~beadhive.runtime.conformance.BdHive._init_store`), so the store was outside
:mod:`harness.server_store`'s backend choice (isolation-fence retirement ADR, section 1). This
module brings it onto it WITHOUT changing the kit: only the step that provides the server differs.

* **Host backend** (inside the fence marker): nothing here acts; the kit runs its own ``bd init
  --server`` and its own :meth:`~beadhive.runtime.conformance.BdHive.close` stops that server.
* **Container backend** (unfenced): the store is a database in this worker's Dolt container
  (:func:`harness.server_store.init_server`, ``bd init --server --external``, auto-start off), and
  :func:`release` drops it. Every ``bd -C <store>`` call (the kit's, a runtime's under test, the
  loop probe's, ``bd serve``'s) follows the store's ``metadata.json`` there.

Two entry points: :class:`harness.bd_serve.ApiBdHive` (the shared conformance hive) calls
:func:`init_store` / :func:`release` itself; a test that drives the kit's own default hive
(:func:`beadhive.runtime.conformance.default_hive`, which builds a plain ``BdHive``) uses the
:func:`default_hive_on_backend` context.
"""

from __future__ import annotations

import contextlib
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from harness import server_store


def on_container() -> bool:
    """Whether this run serves its stores from containers (:func:`harness.server_store.backend`)."""
    return server_store.backend() == server_store.CONTAINER


def init_store(store: Path) -> None:
    """Create the kit's scratch store at ``store`` as a database in this worker's container (the
    kit's own prefix, so its bead ids are unchanged). Container backend only; skips the test with
    the reason when Docker is missing (:mod:`harness.server_store`)."""
    from beadhive.runtime.conformance.bdhive import PREFIX

    server_store.init_server(store, PREFIX)


def release(store: Path) -> None:
    """Drop ``store``'s container database. Idempotent, and nothing for a store the container
    backend does not hold (a host store is stopped by the kit's own ``close``)."""
    from harness import dolt_containers

    if dolt_containers.holds(store):
        server_store.stop_server(store)


@contextlib.contextmanager
def default_hive_on_backend(monkeypatch: Any) -> Iterator[list[Path]]:
    """For the context's duration every plain ``BdHive`` the kit builds (its
    :func:`~beadhive.runtime.conformance.default_hive`) gets its store from this run's backend;
    at exit each such store is released. Yields the stores provided here (none on the host
    backend, where the kit's own ``bd init --server`` runs unchanged)."""
    from beadhive.runtime.conformance.bdhive import BdHive

    provided: list[Path] = []
    if on_container():

        def _init_store(hive: BdHive) -> None:
            init_store(hive.store)
            provided.append(hive.store)

        monkeypatch.setattr(BdHive, "_init_store", _init_store)
    try:
        yield provided
    finally:
        for store in provided:
            release(store)
