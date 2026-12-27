"""The first-run documents and the setup guide's main path send nobody to an HQ (bh-73dtoo).

A user following INSTALL.md was told to register with an HQ. None of these texts may name an HQ or
host command, the HQ service or a gateway. Naming the HQ to say none is needed is allowed.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
import yaml

pytestmark = pytest.mark.reads_repo(
    paths=["INSTALL.md", "README.md", "src/beadhive/assets/guides/setup/**"]
)

_ROOT = Path(__file__).resolve().parents[1]
_GUIDE = _ROOT / "src" / "beadhive" / "assets" / "guides" / "setup"
_FORBIDDEN = re.compile(r"\bbh\s+hq\b|\bbh\s+host\b|hq-service|gateway", re.I)


def _main_path_steps() -> list[Path]:
    """Every step a run takes on its way to the finish: the first hive and all it requires,
    plus the rescue guide those steps recover into."""
    by_id = {}
    for path in (_GUIDE / "steps").glob("*.md"):
        step = yaml.safe_load(path.read_text(encoding="utf-8").split("---\n")[1])["step"]
        by_id[step["id"]] = (path, step.get("requires", []))
    wanted, seen = ["first-hive"], set()
    while wanted:
        step_id = wanted.pop()
        if step_id not in seen:
            seen.add(step_id)
            wanted += by_id[step_id][1]
    return sorted(by_id[step_id][0] for step_id in seen)


def _documents() -> list[Path]:
    return [
        _ROOT / "INSTALL.md",
        _ROOT / "README.md",
        _GUIDE / "GUIDE.md",
        _GUIDE / "SKILL.md",
        *_main_path_steps(),
        *sorted((_GUIDE / "guides").rglob("*.md")),
    ]


def test_the_main_path_is_the_walk_to_the_first_hive():
    names = [path.name for path in _main_path_steps()]
    assert "010-preflight.md" in names and "080-first-hive.md" in names
    assert not [name for name in names if "hq" in name or name >= "085"]


@pytest.mark.parametrize("path", _documents(), ids=lambda p: str(p.relative_to(_ROOT)))
def test_no_first_run_text_names_an_hq_command_or_service(path):
    found = [
        f"{number}: {line.strip()}"
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1)
        if _FORBIDDEN.search(line)
    ]
    assert not found, found


def test_install_md_opens_by_saying_no_hq_is_needed():
    body = (_ROOT / "INSTALL.md").read_text(encoding="utf-8").split("\n# Install Beadhive\n")[1]
    opening = " ".join(body.strip().split("\n\n")[0].split())
    for sentence in (
        "You do not need an HQ.",
        "do not set up, join or register with an HQ unless the user says",
        '"I\'m joining an existing HQ as a bead frame"',
        '"I\'m setting up an HQ"',
        "Never guess an HQ address.",
        "Beadhive's own HQ is private and is not for users.",
    ):
        assert sentence in opening, sentence
