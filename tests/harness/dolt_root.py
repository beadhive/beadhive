"""Private, identity-seeded Dolt roots for tests (bh-m3bp1q). Dependency-free on purpose."""

from __future__ import annotations

import atexit
import functools
import json
import shutil
import tempfile
from pathlib import Path


def seed_dolt_root(root: Path) -> Path:
    """Make *root* a private Dolt root with an identity already in its global config.

    bd and dolt keep that config at ``$DOLT_ROOT_PATH/.dolt/config_global.json`` (default
    ``$HOME``). A seeded file already carries ``user.name``, so bd has nothing to write into it
    (bh-m3bp1q)."""
    (root / ".dolt").mkdir(parents=True, exist_ok=True)
    (root / ".dolt" / "config_global.json").write_text(
        json.dumps({"user.email": "beads@localhost", "user.name": "beads"})
    )
    return root


@functools.cache
def process_dolt_root() -> Path:
    """One seeded private Dolt root per Python process (so per xdist worker).

    For environments built at import time (`SubprocessBd(env=embedded_env())` at module scope),
    which run before any per-test fixture can point ``DOLT_ROOT_PATH`` anywhere. Outside the
    fenced `$HOME`, removed at exit."""
    root = Path(tempfile.mkdtemp(prefix="bh-dolt-root-"))
    atexit.register(shutil.rmtree, root, ignore_errors=True)
    return seed_dolt_root(root)
