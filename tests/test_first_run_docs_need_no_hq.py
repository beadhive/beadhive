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

# The same advice in plain words: `hq init` without `bh`, or a verb of doing near "HQ".
_VERB = (
    r"\b(?:set(?:s|ting)?[ -]up|initiali[sz]\w*|stand(?:s|ing)?[ -]up|regist\w+|join\w*"
    r"|connect\w*|creat\w*)\b"
)
_NEAR = r"[^.!?]{0,60}?"
_PLAIN_ADVICE = re.compile(rf"\bhq\s+init\b|{_VERB}{_NEAR}\bHQ\b|\bHQ\b{_NEAR}{_VERB}", re.I)

#: The only places a first-run text may put those words together: saying not to, and where to go
#: when the user has asked. Exact wording, so any new sentence is looked at.
_ALLOWED = (
    "do not set one up, join one or register with one unless the user asks.",
    "an agent should not set one up, join one or register with one unless you ask.",
    "Do not set up, join or register with an HQ unless the user says "
    '"I\'m joining an existing HQ as a bead frame" or "I\'m setting up an HQ".',
    "do not set one up, join one or register with one.",
    "To join an HQ someone else runs, see",
    "No HQ is set up unless the user asks.",
    "JOIN-HQ.md",  # the name of the opt-in page
)


def _plain_advice(text: str) -> list[str]:
    """Each place *text* tells a reader to do something about an HQ, paragraph by paragraph."""
    found = []
    for paragraph in re.split(r"\n\s*\n", text):
        flat = " ".join(line.strip().removeprefix("# ") for line in paragraph.splitlines())
        for allowed in _ALLOWED:
            flat = flat.replace(allowed, "")
        found += [match.group(0) for match in _PLAIN_ADVICE.finditer(flat)]
    return found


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


@pytest.mark.parametrize("path", _documents(), ids=lambda p: str(p.relative_to(_ROOT)))
def test_no_first_run_text_says_in_plain_words_to_get_an_hq(path):
    text = path.read_text(encoding="utf-8")
    if path.name == "INSTALL.md":
        head, body = text.split("\n# Install Beadhive\n", 1)
        text = head + "\n\n" + body.strip().split("\n\n", 1)[1]  # the opening is pinned below
    assert not _plain_advice(text)


@pytest.mark.parametrize(
    "sentence",
    [
        "`bh config init` scaffolds and nothing more. It does not wire MCP, initialise HQ, or "
        "onboard a\nrepo — those are the next three steps, and each is separately declinable.",
        "Now set up your HQ: run `hq init`",
        "stand up Factory HQ and register with it",
        "Next, connect this machine to Factory HQ.",
        "Create an HQ for your fleet.",
    ],
    ids=["the old step 050", "set up and hq init", "stand up and register", "connect", "create"],
)
def test_the_plain_words_check_catches(sentence):
    assert _plain_advice(sentence)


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
