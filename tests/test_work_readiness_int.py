"""Real-bd regressions for blocker-correct molecule readiness (bh-a74aa.1).

The M4 regression cannot be proved by a fake: it is specifically a disagreement between two bd
query paths over a mixed persistent/ephemeral graph.  These tests build that graph in a disposable
server-mode hive (a copy of a run-wide template, bh-9u3pu8) and exercise the bh payload producer
against the installed bd binary.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest

from beadhive import work
from harness.beads import bd, skip_if_no_bd
from harness.server_store import Stores, store_template, stores

pytestmark = [pytest.mark.integration, skip_if_no_bd]


@pytest.fixture
def server_stores(tmp_path: Path) -> Iterator[Stores]:
    """Every server-mode store this test copies, stopped by pid at teardown (bh-9u3pu8)."""
    with stores(tmp_path) as held:
        yield held


def _create(hive, title, *, ephemeral=False, parent="") -> str:
    args = ["create", title, "--type", "task", "--silent"]
    if ephemeral:
        args.append("--ephemeral")
    if parent:
        args.extend(["--parent", parent])
    res = bd(*args, cwd=hive, capture=True)
    return (res.stdout or "").strip().splitlines()[-1]


def _molecule(hive, title, *, ephemeral=False) -> str:
    args = ["create", title, "--type", "epic", "--silent"]
    if ephemeral:
        args.append("--ephemeral")
    res = bd(*args, cwd=hive, capture=True)
    return (res.stdout or "").strip().splitlines()[-1]


@pytest.fixture
def make_hive(tmp_path_factory, server_stores: Stores, monkeypatch):
    """A fresh server-mode store with ``prefix``. The product's ``bd`` calls inherit the test's
    environment, so its sandbox port is pinned to the store's own server."""

    def make(prefix: str) -> Path:
        store = server_stores.copy(store_template(tmp_path_factory, prefix), "hive")
        store.pin_ambient_port(monkeypatch)
        return store.path

    return make


def test_m4_open_persistent_gate_blocks_ephemeral_release_step(make_hive):
    """Exact M4 topology: release wisp, three satisfied predecessors, persistent human gate."""
    hive = make_hive("m4ready")
    molecule = _molecule(hive, "release run", ephemeral=True)
    attest = _create(hive, "attest", ephemeral=True, parent=molecule)
    bump = _create(hive, "bump", ephemeral=True, parent=molecule)
    preview = _create(hive, "preview", ephemeral=True, parent=molecule)
    release = _create(hive, "release one-way door", ephemeral=True, parent=molecule)
    bd("dep", "add", bump, "--depends-on", attest, cwd=hive, capture=True)
    bd("dep", "add", preview, "--depends-on", bump, cwd=hive, capture=True)
    bd("dep", "add", release, "--depends-on", preview, cwd=hive, capture=True)
    external = _create(hive, "unrelated consumer")
    # A reverse dependency-tree walk includes this bead even though it is NOT a molecule child.
    # Membership must come from the parent-child edge, not reachability from the molecule root.
    bd("dep", "add", external, "--depends-on", preview, cwd=hive, capture=True)
    for step in (attest, bump, preview):
        bd("close", step, "--reason", "measured complete", cwd=hive, capture=True)
    gate = bd(
        "gate",
        "create",
        "--type",
        "human",
        "--blocks",
        release,
        "--reason",
        "releaser sign-off",
        "--title",
        "Gate: releaser sign-off",
        cwd=hive,
        capture=True,
    )

    payload = work.molecule_readiness_payload(molecule, hive)
    release_row = next(row for row in payload["steps"] if row["id"] == release)

    assert {row["id"] for row in payload["steps"]} == {attest, bump, preview, release}
    assert external not in {row["id"] for row in payload["steps"]}
    assert release_row["readiness"] == "blocked"
    assert len(release_row["blocked_by"]) == 1
    assert release_row["blocked_by"][0]["id"] in (gate.stdout or "")


def test_satisfied_persistent_molecule_step_remains_ready(make_hive):
    """Ordinary all-persistent molecules retain the ready answer users already expect."""
    hive = make_hive("persistready")
    molecule = _molecule(hive, "persistent run")
    predecessor = _create(hive, "done first", parent=molecule)
    step = _create(hive, "ready next", parent=molecule)
    bd("dep", "add", step, "--depends-on", predecessor, cwd=hive, capture=True)
    bd("close", predecessor, "--reason", "done", cwd=hive, capture=True)

    payload = work.molecule_readiness_payload(molecule, hive)
    step_row = next(row for row in payload["steps"] if row["id"] == step)

    assert {row["id"] for row in payload["steps"]} == {predecessor, step}
    assert step_row["readiness"] == "ready"
    assert step_row["blocked_by"] == []
