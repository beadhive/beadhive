"""A planted ``gate`` isolation profile for tests that drive the local engine's key runner.

Under the local validation engine the key runner reads the ``gate`` profile's environment
allow-list from the checkout under test (``scripts/isolation-profiles.toml``, bh-07a74z) and
fails closed without it. A test checkout that is not this repository gets this small SYNTHETIC
profile instead: deliberately not the real list (a test that needs the real list copies the
repository's file and declares ``reads_repo``), so a key environment built from it shows exactly
which names the profile passed.
"""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path

PROFILES_FILE = "scripts/isolation-profiles.toml"

#: The synthetic profile's defaults: enough for a key runner test (PATH, HOME, the BH_ namespace,
#: which carries the grant, and XDG_, whose XDG_RUNTIME_DIR lets a launched validation command's
#: ``systemd-run --user`` scope reach the user bus) and nothing else of the real allow-list.
PASS_ENV = ("HOME", "PATH")
PASS_ENV_PREFIXES = ("BH_", "XDG_")
UNSET_ENV = ("BH_VALIDATION_FAIL_FAST",)


def _names(values: Sequence[str]) -> str:
    return "[" + ", ".join(f'"{value}"' for value in values) + "]"


def write_gate_profile(
    checkout: Path,
    *,
    pass_env: Sequence[str] = PASS_ENV,
    pass_env_prefixes: Sequence[str] = PASS_ENV_PREFIXES,
    unset_env: Sequence[str] = UNSET_ENV,
) -> Path:
    """Write a valid ``schema = 1`` profile file with a ``gate`` profile under *checkout*."""
    path = Path(checkout) / PROFILES_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "schema = 1\n\n"
        "[profiles.gate]\n"
        'description = "planted by tests/harness/gate_profile.py"\n'
        'network = "loopback"\n'
        f"pass_env = {_names(pass_env)}\n"
        f"pass_env_prefixes = {_names(pass_env_prefixes)}\n"
        f"unset_env = {_names(unset_env)}\n"
        "readonly_checkout_state = []\n"
        "toolchain_home_dirs = []\n"
    )
    return path
