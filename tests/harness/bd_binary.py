"""Which ``bd`` the real-bd tests run: the production one on PATH, or a TEST binary (bh-2jtgy2).

``BH_TEST_BD=/abs/path/to/bd`` names a test binary (the bd 1.4.0 test lane, ``just test-bd-next``,
installs one into its own prefix with ``scripts/install_toolchain.py --tool bd-test``; it is never
on PATH). Unset, every helper here answers with the ``bd`` on PATH, exactly as before.

:func:`activate` makes the test binary the ``bd`` of the whole test process: it puts a one-entry
shim directory (``bd`` -> the test binary) first on ``PATH``, so the fixtures, the product code
under test, ``bd serve`` and every ``bh`` child they spawn resolve the same binary. The root
``conftest`` calls it at configure time; xdist workers inherit the shimmed ``PATH`` and find it
already active. A set-but-unusable value is refused, never silently replaced by the production
``bd``: a lane that meant to test 1.4.0 must not pass on 1.3.4.
"""

from __future__ import annotations

import atexit
import os
import shutil
import tempfile
from collections.abc import MutableMapping
from pathlib import Path

#: The variable naming the test ``bd`` binary (an absolute path to an executable file).
TEST_BD_ENV = "BH_TEST_BD"


class BdTestBinaryUnusable(RuntimeError):
    """``BH_TEST_BD`` is set but does not name an absolute, executable file."""


def configured(environ: MutableMapping[str, str] | None = None) -> Path | None:
    """The configured test binary, or ``None`` when ``BH_TEST_BD`` is unset or empty."""
    raw = (os.environ if environ is None else environ).get(TEST_BD_ENV, "")
    if not raw:
        return None
    path = Path(raw)
    if not path.is_absolute():
        raise BdTestBinaryUnusable(f"{TEST_BD_ENV}={raw!r} is not an absolute path")
    if not path.is_file() or not os.access(path, os.X_OK):
        raise BdTestBinaryUnusable(f"{TEST_BD_ENV}={raw!r} is not an executable file")
    return path


def bd_executable(environ: MutableMapping[str, str] | None = None) -> str | None:
    """The ``bd`` a fixture should run: ``BH_TEST_BD`` when set, else ``bd`` on PATH (or None)."""
    env = os.environ if environ is None else environ
    binary = configured(env)
    if binary is not None:
        return str(binary)
    return shutil.which("bd", path=env.get("PATH"))


def activate(environ: MutableMapping[str, str] | None = None) -> Path | None:
    """Put ``BH_TEST_BD`` first on ``PATH`` (via a shim directory) and return it; a no-op that
    returns ``None`` when it is unset, and returns it unchanged when ``bd`` on PATH already is it.
    """
    env = os.environ if environ is None else environ
    binary = configured(env)
    if binary is None:
        return None
    current = shutil.which("bd", path=env.get("PATH"))
    if current is not None and Path(current).resolve() == binary.resolve():
        return binary
    shim = Path(tempfile.mkdtemp(prefix="bh-test-bd-"))
    atexit.register(shutil.rmtree, shim, True)
    (shim / "bd").symlink_to(binary.resolve())
    env["PATH"] = f"{shim}{os.pathsep}{env.get('PATH', '')}"
    return binary


def production_bd(environ: MutableMapping[str, str] | None = None) -> str | None:
    """The first ``bd`` on PATH that is NOT the ``BH_TEST_BD`` binary (bh-qnsuoj), or ``None``.

    In the bd test lane the test binary is first on PATH, so ``shutil.which("bd")`` answers 1.4.0;
    a test that needs the production 1.3.x bd as well (the store-aware refusal) walks past it.
    Unset ``BH_TEST_BD``, this is plain ``shutil.which``."""
    env = os.environ if environ is None else environ
    test = configured(env)
    skip = test.resolve() if test is not None else None
    for directory in env.get("PATH", "").split(os.pathsep):
        candidate = Path(directory or ".") / "bd"
        if candidate.is_file() and os.access(candidate, os.X_OK):
            if skip is None or candidate.resolve() != skip:
                return str(candidate)
    return None
