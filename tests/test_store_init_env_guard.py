"""Guard: every test helper that runs ``bd init --server`` hands bd a store-owning environment.

bd 1.4.0 reads a sandbox ``BEADS_DOLT_SERVER_PORT`` as an external server, so a helper that
inherits the host environment fails there (bh-h4a82k.9). Each ``bd init --server`` call must
pass ``env=`` within its own argument list.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

pytestmark = pytest.mark.reads_repo(paths=["**"])

_ROOT = Path(__file__).resolve().parents[1]
_SCAN = ("tests", "packages/*/tests", "scripts")
_INIT = re.compile(r'"bd",\s*"init",\s*"--server"|"init",\s*"--server"')
_EXTERNAL = re.compile(r'"--external"')


def _call_source(text: str, start: int) -> str:
    """The text of the enclosing call: from ``start`` to its closing paren, brackets balanced."""
    depth = 0
    opened = False
    for i in range(start, len(text)):
        ch = text[i]
        if ch in "([{":
            depth += 1
            opened = True
        elif ch in ")]}":
            depth -= 1
            if opened and depth < -1:
                return text[start:i]
    return text[start:]


def _offenders() -> list[str]:
    bad = []
    for pattern in _SCAN:
        for path in sorted(_ROOT.glob(f"{pattern}/**/*.py")):
            if path.name == Path(__file__).name:
                continue
            text = path.read_text()
            for match in _INIT.finditer(text):
                call = _call_source(text, match.start())
                if "env=" not in call and not _EXTERNAL.search(call):
                    line = text.count("\n", 0, match.start()) + 1
                    bad.append(f"{path.relative_to(_ROOT)}:{line}")
    return bad


def test_every_bd_init_server_helper_passes_an_env() -> None:
    assert _offenders() == []


def test_guard_detects_a_helper_without_env() -> None:
    text = 'subprocess.run(["bd", "init", "--server", "--prefix", "x"], cwd=p, check=True)\n'
    match = _INIT.search(text)
    assert match is not None
    assert "env=" not in _call_source(text, match.start())
