"""One definition of a git that never runs background maintenance in a test fixture repo.

Every ``git commit`` / ``fetch`` / ``merge`` otherwise may spawn a detached ``git gc --auto`` or
``git maintenance run --auto`` that rewrites ``.git/objects`` and holds ``maintenance.lock`` for a
few hundred ms. A fixture that then copies or removes the repo races it (``shutil.copytree`` of
``.git/objects`` failing mid-copy, ``rmtree`` hitting ``maintenance.lock``; bh-55z75u, bh-at497f).
Turn it off at the source: fixtures put these settings in their isolated global git config.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path

#: The settings, as git config keys and values.
QUIET_GIT_SETTINGS: Mapping[str, str] = {
    "gc.auto": "0",
    "maintenance.auto": "false",
    "gc.autoDetach": "false",
}

#: The same settings as a global-config fragment, to append to a fixture's ``GIT_CONFIG_GLOBAL``.
QUIET_GIT_CONFIG = "[gc]\n\tauto = 0\n\tautoDetach = false\n[maintenance]\n\tauto = false\n"


def quiet_git_env() -> dict[str, str]:
    """The settings as ``GIT_CONFIG_COUNT`` environment entries, for a fixture whose global config
    is ``/dev/null``."""
    env = {"GIT_CONFIG_COUNT": str(len(QUIET_GIT_SETTINGS))}
    for index, (key, value) in enumerate(QUIET_GIT_SETTINGS.items()):
        env[f"GIT_CONFIG_KEY_{index}"] = key
        env[f"GIT_CONFIG_VALUE_{index}"] = value
    return env


def in_flight_maintenance(root: Path) -> list[Path]:
    """Lock files showing git maintenance running under ``root``."""
    return sorted(
        p for name in ("gc.pid", "maintenance.lock") for p in Path(root).rglob(name) if p.is_file()
    )
