"""INSTALL.md must UPGRADE a machine that already has `bh`, not silently no-op (bh-6x5xj).

Measured on macOS 2026-08-06, minutes after the v0.8.0 release: `uv tool install
'beadhive[otel]'` run verbatim on a box carrying 0.7.1 printed "Installed 2 executables: bh,
bh-mcp", exited 0, and left `bh --version` at 0.7.1. Only `--force` produced 0.8.0. The control
case — the same command on a host with no bh at all — installed 0.8.0 correctly, so the defect
is exclusively the already-installed case, which is precisely the population the managed path's
upgrade posture targets.

The failure shape is the bad one: a command that succeeds, appears to complete the migration,
and leaves a version-skewed machine. It is INVISIBLE without checking the version afterwards —
which is why it needs a test rather than a careful reader.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
import yaml

pytestmark = pytest.mark.reads_repo(paths=["INSTALL.md", "README.md", "docs/**"])

INSTALL_MD = Path(__file__).resolve().parents[1] / "INSTALL.md"

# installer -> the flag that makes it replace an existing install instead of no-opping.
UPGRADE_SAFE = {
    "uv tool install": "--force",
    "pipx install": "--force",
    "pip install": "--upgrade",
}


def _frontmatter() -> dict:
    text = INSTALL_MD.read_text()
    assert text.startswith("---\n"), "INSTALL.md must open with YAML frontmatter"
    return yaml.safe_load(text.split("---\n", 2)[1])


def _install_commands() -> list[str]:
    """Every command string in the `install:` methods, plus every shell line in the prose —
    the two routes a reader can take, which bh-vmdq.2 requires to reach the same posture."""
    cmds = [str(m.get("command", "")) for m in _frontmatter()["install"]["methods"]]
    for block in re.findall(r"```sh\n(.*?)```", INSTALL_MD.read_text(), re.S):
        cmds.extend(line.split("#")[0].strip() for line in block.splitlines())
    return [c for c in cmds if c]


@pytest.mark.parametrize("installer,flag", sorted(UPGRADE_SAFE.items()))
def test_every_install_command_replaces_an_existing_bh(installer, flag):
    offenders = [
        c for c in _install_commands() if installer in c and flag not in c and "bh " not in c
    ]
    assert not offenders, (
        f"`{installer}` without `{flag}` no-ops on a machine that already has bh and still "
        f"exits 0, leaving it version-skewed (bh-6x5xj): {offenders}"
    )


def test_the_prose_tells_the_reader_to_verify_the_version_not_the_exit_code():
    """The acceptance bar is "ends on the released version, verified by `bh --version` rather
    than by the command exiting 0" — so the prose has to actually say to run it."""
    body = INSTALL_MD.read_text().split("---\n", 2)[2]
    assert body.count("bh --version") >= 2, "each install route must end in a version check"


def test_neither_the_frontmatter_nor_the_prose_installs_from_pypi():
    """bh-xl9udo: uv tool, pipx and pip are no longer the path forward. An agent following the
    frontmatter and a human following the prose must reach the same posture."""
    methods = _frontmatter()["install"]["methods"]
    assert not {m.get("manager") for m in methods} & {"uv", "pipx", "pip"}
    for command in _install_commands():
        for installer in UPGRADE_SAFE:
            assert installer not in command


@pytest.mark.parametrize("rel", ["README.md", "INSTALL.md"])
def test_the_first_run_docs_point_at_the_move_off_notice(rel):
    """The details are operator material and live in UPGRADING (bh-73dtoo)."""
    flat = " ".join((INSTALL_MD.parent / rel).read_text().split())
    for phrase in (
        "STRONGLY recommended: move off immediately",
        "no longer the path forward",
        "docs/UPGRADING.md#moving-off-uv-tool-pipx-or-pip",
        "before you uninstall anything",
    ):
        assert phrase in flat, f"{rel}: {phrase}"


def test_the_move_off_notice_says_everything_an_existing_user_needs():
    flat = " ".join((INSTALL_MD.parent / "docs/UPGRADING.md").read_text().split())
    for phrase in (
        "STRONGLY recommended: move off immediately",
        "no longer the path forward",
        "uv tool uninstall beadhive",
        "pipx uninstall beadhive",
        "bh host runtime stage",
        "Keep `uv` itself",
        "Never `uv tool uninstall` on a host that has adopted the release pointer",
        "~/Library/LaunchAgents",
    ):
        assert phrase in flat, f"UPGRADING.md: {phrase}"
    assert flat.index("Install natively first") < flat.index("Nix flake (`nix profile add")


def test_the_readme_summary_line_is_visible_while_collapsed():
    text = (INSTALL_MD.parent / "README.md").read_text()
    summary = re.search(r"<details>\n<summary>(.*?uv tool install.*?)</summary>", text)
    assert summary, "the notice must be a collapsed <details> with its summary naming uv tool"
    for word in ("pipx", "pip", "Move off"):
        assert word in summary.group(1)


# bh-b2uvm1: the native routes and the release pointer lead; `uv tool install` is only the
# labelled best-effort fallback (or the one way to add a Python extra, said with the reason).
_REPO = INSTALL_MD.parent
_FALLBACK_LABEL = re.compile(r"best-effort fallback|uv fallback|fallback", re.I)


def test_extras_docs_label_uv_as_the_fallback_not_the_default():
    docs = [
        "docs/MCP.md",
        "docs/OBSERVABILITY.md",
        "docs/XTDB-STORE.md",
        "docs/HQ.md",
        "docs/CONFIGURATION.md",
        "docs/RUNTIME-INTEGRATION.md",
    ]
    for rel in docs:
        text = (_REPO / rel).read_text()
        hits = [m.start() for m in re.finditer(r"uv tool install (?=--force|')", text)]
        assert hits, f"{rel} lost its extra-install command"
        for pos in hits:
            window = text[max(0, pos - 400) : pos + 400]
            assert _FALLBACK_LABEL.search(window), f"{rel}: unlabelled `uv tool install`"
            assert text.startswith("uv tool install --force", pos), f"{rel}: needs --force"


def test_upgrading_and_host_runtime_name_the_release_pointer_for_hosts():
    for rel in ("docs/UPGRADING.md", "docs/HOST-RUNTIME.md"):
        text = (_REPO / rel).read_text()
        for verb in ("bh host runtime stage", "bh host runtime switch", "bh host runtime confirm"):
            assert verb in text, f"{rel} must name `{verb}` as the host upgrade path"
    assert "no sudo after adopt" in (_REPO / "docs/HOST-RUNTIME.md").read_text()


def test_the_binary_channel_prose_does_not_call_the_wheel_primary():
    body = INSTALL_MD.read_text()
    assert "the PyPI wheel is the primary binary channel" not in body
    assert "The native routes are primary" in body


def test_onboarding_has_no_stale_current_install_path_text():
    text = (_REPO / "docs/ONBOARDING.md").read_text()
    assert "The current install path" not in text
    assert "planned as a separate release track" not in text
