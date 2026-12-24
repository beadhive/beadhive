"""Flake upgrade advice must name `nix profile upgrade <name>`, never adding again (bh-ccrnkn).

Measured with nix 2.35.1: a second `nix profile add` of the same output warns `'<name>' is
already added`, exits 0 and keeps the old version, also after the branch has moved. Only
`nix profile upgrade <name>`, with the name `nix profile list` prints, moves the entry. A first
install with `nix profile add` is correct and is not what these tests look for.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from beadhive import install_plane

pytestmark = pytest.mark.reads_repo(
    paths=[
        "INSTALL.md",
        "README.md",
        "docs/**",
        "src/beadhive/**",
        "crates/beadhive/src/wheel.rs",
    ]
)

_REPO = Path(__file__).resolve().parents[1]

_UPGRADE_SURFACES = (
    "docs/UPGRADING.md",
    "docs/ONBOARDING.md",
    "INSTALL.md",
    "README.md",
    "src/beadhive/assets/guides/setup/steps/030-install-bh.md",
)

_WRONG = (
    r"install (the )?(same )?(flake )?output again",
    r"re-?add (the )?previous release",
    r"reinstall from `?#(stable|latest)",
)

#: The exit 70 repair the native ``bh`` prints in a Nix store environment.
_NATIVE_HINT = "crates/beadhive/src/wheel.rs"

#: A release note that reports what a shipped refusal message said. A record, not advice.
_RECORDS = ("says to install the flake output again, not `uv tool install --reinstall`",)


def _flat(text: str) -> str:
    """One line, with comment markers and string-literal joins removed."""
    text = re.sub(r'"\s*\n\s*f?"', "", text)
    return " ".join(text.split())


def _live_files() -> list[Path]:
    package = _REPO / "src" / "beadhive"
    return [
        *(_REPO / rel for rel in _UPGRADE_SURFACES),
        *sorted(package.rglob("*.py")),
        *sorted(p for p in package.rglob("*.md") if p.name != "030-install-bh.md"),
    ]


def test_no_live_text_says_adding_the_output_again_upgrades_it():
    offenders = []
    for path in _live_files():
        text = _flat(path.read_text(encoding="utf-8"))
        for record in _RECORDS:
            text = text.replace(record, "")
        offenders += [
            f"{path.relative_to(_REPO)}: {m.group(0)!r}"
            for pattern in _WRONG
            for m in re.finditer(pattern, text, re.I)
        ]
    assert not offenders, offenders


def test_the_native_refusal_does_not_say_to_add_the_output_again():
    # Only the code before the Rust tests, which quote the wrong wording to forbid it.
    source = (_REPO / _NATIVE_HINT).read_text(encoding="utf-8").split("#[cfg(test)]")[0]
    text = _flat(re.sub(r"\\\n\s*", "", source))

    assert not [p for p in (*_WRONG, r"`nix profile install`") if re.search(p, text, re.I)]
    assert "`nix profile list`" in text
    assert "`nix profile upgrade <name>`" in text


@pytest.mark.parametrize("rel", _UPGRADE_SURFACES)
def test_each_upgrade_surface_gives_list_then_upgrade(rel):
    text = _flat((_REPO / rel).read_text(encoding="utf-8"))

    assert "nix profile list" in text
    assert "`nix profile upgrade <name>`" in text
    assert "keeps the old version" in text


def test_the_flake_plane_advises_list_then_upgrade_of_the_named_entry():
    steps = install_plane.upgrade_steps(install_plane.FLAKE)
    described = " ".join("\n".join(install_plane.describe(install_plane.FLAKE)).split())

    assert steps == ["nix profile list", "nix profile upgrade <name>"]
    assert described.index("nix profile list") < described.index("nix profile upgrade <name>")
    assert "keeps the old version" in described
    assert "nix profile remove <name>" in described


def test_an_unknown_channel_stamp_advises_upgrade_rather_than_reinstall():
    line = install_plane.describe_release_channel(
        {
            "release_channel": None,
            "release_channel_stamp": install_plane.UNKNOWN_STAMP,
            "release_channel_raw": "planted",
        }
    )

    assert "`nix profile list`" in line
    assert "`nix profile upgrade <name>`" in line
    assert "reinstall" not in line
