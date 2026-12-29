"""The store-aware claim refusal against REAL stores and REAL bd binaries (bh-evydg6).

The unit rows in ``test_bd_floor.py`` inject the schema; here the schema is read from a real
server-mode store, by the real ``bd sql`` probe of a real 1.3.x bd:

* a store made by bd 1.3.x is at schema v66: a 1.3.x bd may claim on it (outcome rows 1, 2);
* a store made by the bd 1.4.0 TEST binary is at v74: the 1.3.x bd cannot even open it
  (``schema version mismatch: database is at v74, binary knows up to v66``), so the probe reads
  the store's schema out of that refusal, and bh refuses the 1.3.x bd BY NAME before bd's own
  error (rows 3, 4, 11).

Both bds are needed: the 1.3.x one is the ``bd`` on PATH (the stable toolchain's), the 1.4.0 one
is the test binary of ``[tools.bd-test]`` (``BH_TEST_BD`` or the lane's own install prefix, never
on PATH). Under the ``just test-bd-next`` lane ``BH_TEST_BD`` makes the 1.4.0 binary the ``bd`` on
PATH, so the 1.3.x one is found by :func:`harness.bd_binary.production_bd` (PATH minus the test
binary) and put first on PATH for the test (bh-qnsuoj). Either missing skips; the first non-test
``bd`` that :func:`production_bd` returns is taken as the 1.3.x one (its version is not checked
here): a store is only created
here, never migrated, and only ever under ``tmp_path``.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

from beadhive import bd_floor, bd_version, dolt_health
from harness import bd_binary, server_store
from harness.beads import own_store_env

_TEST_BD = Path(
    os.environ.get("BH_TEST_BD")
    or Path.home() / ".local" / "lib" / "beadhive" / "bd-test-1.4.2" / "bd"
)


def _version(binary: str | Path) -> tuple[int, int, int] | None:
    done = subprocess.run(
        [str(binary), "--version"], capture_output=True, text=True, check=False, timeout=60
    )
    return bd_version.tagged_release(done.stdout)


_OLD_BD = bd_binary.production_bd()


def _have_both() -> bool:
    on_path = _OLD_BD
    if on_path is None or not _TEST_BD.is_file() or not os.access(_TEST_BD, os.X_OK):
        return False
    old, new = _version(on_path), _version(_TEST_BD)
    return old is not None and old[:2] == (1, 3) and new is not None and new >= (1, 4, 0)


pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not _have_both(), reason="needs a 1.3.x bd on PATH and the 1.4.0 test bd"),
]


def _init_store(repo: Path, binary: str) -> None:
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True, timeout=60)
    subprocess.run(
        [binary, "init", "--server", "--prefix", "t", "--non-interactive", "--quiet"],
        cwd=str(repo),
        check=True,
        capture_output=True,
        text=True,
        timeout=server_store.INIT_TIMEOUT,
        env=own_store_env(),
    )


@pytest.fixture
def own_env(monkeypatch, tmp_path):
    """The probe runs ``bd`` with the process environment: point it at the store's own server,
    and make the 1.3.x bd the ``bd`` on PATH (in the test-bd-next lane the 1.4.0 one is)."""
    shim = tmp_path / "old-bd-shim"
    shim.mkdir()
    (shim / "bd").symlink_to(Path(_OLD_BD).resolve())
    monkeypatch.setenv("PATH", f"{shim}{os.pathsep}{os.environ.get('PATH', '')}")
    for key, value in own_store_env().items():
        monkeypatch.setenv(key, value)
    for key in ("BEADS_DOLT_SHARED_SERVER", "BEADS_SHARED_SERVER_DIR", "BEADS_DOLT_SERVER_PORT"):
        monkeypatch.delenv(key, raising=False)


def test_the_1_4_bd_names_an_unupgraded_store_and_leaves_it_unupgraded(
    tmp_path, own_env, monkeypatch
):
    """bh-63drij: the advice reads the real 1.4.x refusal, and reading it upgrades nothing."""
    v66 = tmp_path / "v66"
    _init_store(v66, "bd")
    shim = tmp_path / "new-bd-shim"
    shim.mkdir()
    (shim / "bd").symlink_to(_TEST_BD.resolve())
    try:
        with monkeypatch.context() as newer:
            newer.setenv("PATH", f"{shim}{os.pathsep}{os.environ['PATH']}")
            version = subprocess.run(["bd", "--version"], capture_output=True, text=True).stdout
            advice = dolt_health.store_upgrade_advice(v66, version.strip())
        assert advice is not None and "schema v66" in advice
        assert bd_floor._store_schema(v66) == 66  # read back by the 1.3.x bd
    finally:
        server_store.stop_server(v66)


def test_a_1_3_bd_claims_on_a_v66_store_and_is_refused_by_name_on_a_v74_one(tmp_path, own_env):
    assert shutil.which("bd") == str(tmp_path / "old-bd-shim" / "bd")
    old_line = subprocess.run(["bd", "--version"], capture_output=True, text=True).stdout.strip()
    v66, v74 = tmp_path / "v66", tmp_path / "v74"
    _init_store(v66, "bd")  # made by the 1.3.x bd: schema v66
    _init_store(v74, str(_TEST_BD))  # made by the 1.4.0 test bd: schema v74
    try:
        # rows 1, 2: nothing to refuse on an unmigrated store
        assert bd_floor._store_schema(v66) == 66
        bd_floor.require_atomic_claim(old_line, v66)

        # row 7: the 1.4.0 bd on the unmigrated v66 store is bd's own refusal (it never migrates
        # without explicit consent), and bh does not add one: no version comparison for 1.4.x
        opened = subprocess.run(
            [str(_TEST_BD), "-C", str(v66), "list", "--json"],
            capture_output=True,
            text=True,
            env=own_store_env(),
            timeout=server_store.INIT_TIMEOUT,
        )
        assert opened.returncode != 0
        assert "database is at v66, binary expects v74" in opened.stdout + opened.stderr
        bd_floor.require_atomic_claim("bd version 1.4.0 (98652e20e)", v66, store_schema=None)

        # rows 3, 4, 11: the 1.3.x bd cannot open this store, yet its schema is read and named
        assert bd_floor._store_schema(v74) == bd_floor.MIGRATED_STORE_SCHEMA
        with pytest.raises(bd_floor.BdTooOldError) as caught:
            bd_floor.require_atomic_claim(old_line, v74)
        message = str(caught.value)
        assert "schema v74" in message
        assert "minimum bd for this store is 1.4.0" in message
        assert message.endswith("Upgrade to bd 1.4.0 or newer.")
        assert old_line.split()[2] in message

        # row 5: the 1.4.0 bd claims on the v74 store (it is not even probed)
        bd_floor.require_atomic_claim("bd version 1.4.0 (98652e20e)", v74, store_schema=None)
    finally:
        server_store.stop_server(v66)
        server_store.stop_server(v74)
