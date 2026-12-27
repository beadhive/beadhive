"""`setup.dolt_fix_advisory` — the bd version floor bh never had (bh-gnqc).

dolt is statically compiled into bd, so the dolt version is frozen at bd build time and is NOT
readable from `bd version`. On a build embedding dolt < 2.2.0, `bd dolt pull` can hang
indefinitely on a large store (upstream beads#4770) — and bh's multi-host sync runs exactly that
pull. Before this, nothing in bh stated a bd requirement: no floor, no check, no note, so an
operator met the bug as an unexplained hang on 0.7.0's headline feature.

The two properties that matter, and why:

  * it fires on the tagged releases known to pin old dolt (go.mod at each tag: the 1.1 line
    through v1.1.2, and v1.2.2, which re-released that line; bh-zl3br);
  * it stays SILENT on anything it cannot judge. A between-tags build may carry the fix and its
    version string cannot say, so warning on unparseable input would be a guess.

Silence about a HEAD build is not advice to install one: no message or install doc may tell a
user to (bh-zl3br), because nothing fixes which Dolt or schema upstream's main branch needs.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest
from typer.testing import CliRunner

from beadhive import bd_floor, bd_version, compose, dep_cli
from beadhive import setup as setup_mod
from beadhive.setup import (
    BD_LAST_RELEASE_WITHOUT_DOLT_FIX,
    SUPPORTED_DOLT_VERSION,
    dolt_fix_advisory,
)

ROOT = Path(__file__).resolve().parent.parent

AFFECTED = "bd version 1.1.2 (20e493e56: main@20e493e569c9)"
HEAD_BUILD = "bd version HEAD-af076b6 (Homebrew: HEAD@af076b628984)"
# The nixpkgs HEAD build (bh-1drz). Same KIND of build as HEAD_BUILD above and the same reason
# not to nag — but it reports a version NUMBER plus a marker, where Homebrew reports no number at
# all. Only Homebrew's shape was covered here, so the parser could discard the suffix and judge
# this a tagged 1.1.0 without any test noticing. It is the build the supported Linux toolchain
# installs, so this fired on every provisioned host.
NIX_HEAD_BUILD = "bd version 1.1.0 (dev)"


@pytest.mark.parametrize(
    "version",
    [
        "bd version 1.1.2 (20e493e56: main@20e493e569c9)",
        "bd version 1.1.1",
        "bd version 1.1.0 (abc123)",
        "bd version 1.0.5",
        "bd version 0.63.3",
        "bd version 1.2.2 (6c124203e)",  # the 1.1.2 code under a higher number (bh-zl3br)
    ],
)
def test_warns_on_a_tagged_release_that_pins_old_dolt(version):
    advisory = dolt_fix_advisory(version)

    assert advisory is not None
    assert "beads#4770" in advisory


@pytest.mark.parametrize(
    "version",
    [
        HEAD_BUILD,  # a between-tags build cannot be judged from its version
        NIX_HEAD_BUILD,  # the SAME kind of build, as nixpkgs reports it (bh-1drz)
        "bd version 1.2.0",  # these two pin dolt v2.2.0, unlike 1.2.2
        "bd version 1.2.1",
        "bd version 1.3.0 (f45b249ce)",
        "bd version 1.3.4 (7ef2fd05e)",
        "bd version 1.1.0-rc1",  # a release candidate is not the release
        "bd version 1.1.0.dev0",
        "bd version 1.1.0+20260805",  # build metadata welded to the number
        "bd version 1.1.0 (snapshot)",
        "bd version 1.1.3",  # a future release, presumed fixed until proven otherwise
        "bd version 2.0.0",
        "some unparseable string",
        None,  # probe failed to read a version at all
        "",
    ],
)
def test_silent_when_fixed_or_unjudgeable(version):
    assert dolt_fix_advisory(version) is None


def test_a_commit_hash_suffix_is_still_a_tagged_release():
    """The other side of bh-1drz's fix, and the reason it cannot simply reject every suffix: a
    parenthetical hash is how a TAGGED build identifies itself. Silencing those would trade a
    false warning for a missing one — the costlier direction, since the advisory exists to
    prevent an unexplained indefinite hang."""
    assert dolt_fix_advisory("bd version 1.1.0 (abc123)") is not None
    assert dolt_fix_advisory(AFFECTED) is not None
    # a hash that merely CONTAINS a marker's letters is still a hash
    assert dolt_fix_advisory("bd version 1.1.0 (abc123rc)") is not None


def test_the_floor_is_exclusive_at_the_next_patch():
    """Boundary: the floor is the LAST affected release, so floor+patch must be clean. Encoded
    against the constant rather than a literal, so raising the floor moves this test with it."""
    major, minor, patch = BD_LAST_RELEASE_WITHOUT_DOLT_FIX

    assert dolt_fix_advisory(f"bd version {major}.{minor}.{patch}") is not None
    assert dolt_fix_advisory(f"bd version {major}.{minor}.{patch + 1}") is None


def test_the_advisory_names_both_escapes_and_the_dead_end():
    """The message has to carry the whole diagnosis, because it is the only place a user meets
    this. Upgrading the standalone dolt CLI is the obvious thing to try and it does NOT work
    (dolt is compiled in — verified in bh-p24m by upgrading 2.1.10 -> 2.2.2 and retesting), so
    saying that explicitly saves the reader the same dead end."""
    advisory = dolt_fix_advisory(AFFECTED)

    words = " ".join(advisory.split())
    assert f"upgrade to {bd_version.RELEASED_BD_ADVICE}" in words  # escape 1: a RELEASE
    assert "`bh setup toolchain`" in words  # ... and the pinned way to get one
    assert "HEAD" not in advisory  # never a build from upstream's main branch (bh-zl3br)
    assert "back up with your current bd" in words  # the upgrade can migrate a store
    assert "--server" in advisory  # escape 2: external dolt sql-server
    assert "does not let an older bd claim beads" in words  # ... which keeps the floor
    assert "does NOT help" in advisory  # the dead end, called out
    assert "multi-host sync" in advisory  # why a bh user should care


def test_doctor_warns_too_because_setup_check_is_cached(monkeypatch):
    """`setup check` is a once-then-cached gate, so an operator who passed it BEFORE upgrading
    bd never sees its warning again. The bug presents as bead sync hanging, and `doctor` is what
    people run when something is stuck — so it has to be visible from there independently."""
    from beadhive import doctor

    monkeypatch.setattr(
        "beadhive.setup.probe_one",
        lambda *a, **k: {"found": True, "version": AFFECTED},
    )

    warns = doctor._bd_dolt_fix_warnings()

    assert len(warns) == 1
    assert "beads#4770" in warns[0]
    assert "\n" not in warns[0]  # one line: the section is a flat list


def test_doctor_silent_on_a_fixed_build(monkeypatch):
    from beadhive import doctor

    monkeypatch.setattr(
        "beadhive.setup.probe_one",
        lambda *a, **k: {"found": True, "version": HEAD_BUILD},
    )

    assert doctor._bd_dolt_fix_warnings() == []


def test_setup_check_surfaces_the_advisory(tmp_path, monkeypatch, capsys):
    """End-to-end through the command an operator actually runs. `found` stays true — an
    affected bd is present and works — so setup still PASSES; this is advisory, not a gate."""
    from beadhive import setup as setup_mod

    monkeypatch.chdir(tmp_path)  # `setup check` probes the hive at the cwd (bh-7ztjdv)
    monkeypatch.setattr(
        setup_mod,
        "probe_tools",
        lambda: {"bd": {"found": True, "version": AFFECTED}},
    )
    monkeypatch.setattr(setup_mod, "_write_cache", lambda *a, **k: None)

    setup_mod.run_check()

    out = capsys.readouterr()
    assert "beads#4770" in (out.out + out.err)
    assert "setup complete" in out.out  # advisory did not turn into a failure


# ---- advice about what to install (bh-zl3br) -------------------------------------


@pytest.mark.reads_repo(paths=["docker/toolchain-metadata.json", "flake.nix"])
def test_the_released_bd_advice_covers_the_stable_pin_the_claim_floor_and_the_migrated_store():
    """One phrase tells users which bd to install, and it is channel-neutral (the store decides,
    bh-evydg6): it names a released 1.3.x (the claim floor's own minor line, 1.3.4 or newer as the
    stable toolchain pins) AND says a store migrated to schema v74 needs bd 1.4.0 or newer. Each
    figure is tied to the constant or pin it states."""
    major, minor, _patch = bd_floor.MIN_ATOMIC_CLAIM_BD
    schema = bd_floor.MIGRATED_STORE_SCHEMA
    needed = ".".join(str(n) for n in bd_floor.MIN_BD_FOR_MIGRATED_STORE)
    flake = (ROOT / "flake.nix").read_text()
    advice = bd_version.RELEASED_BD_ADVICE

    assert advice == (
        f"a released bd {major}.{minor}.x, {major}.{minor}.4 or newer; "
        f"a store migrated to schema v{schema} needs bd {needed} or newer"
    )
    # the stable toolchain ships the 1.3 line the advice names, and latest a later 1.4.x patch
    assert f'stable = "{major}.{minor}.4";' in flake
    manifest = json.loads((ROOT / "docker" / "toolchain-metadata.json").read_text())
    latest = next(row["version"] for row in manifest if row["name"] == "bd")
    assert f'latest = "{latest}";' in flake
    assert tuple(int(n) for n in latest.split(".")) >= bd_floor.MIN_BD_FOR_MIGRATED_STORE
    assert dolt_fix_advisory(f"bd version {major}.{minor}.4") is None


@pytest.mark.parametrize(
    ("name", "wanted"),
    [
        ("bd", bd_version.RELEASED_BD_ADVICE),
        ("dolt", f"Dolt {SUPPORTED_DOLT_VERSION}, the supported version"),
    ],
)
def test_every_install_it_yourself_message_says_which_version(name, wanted, monkeypatch):
    monkeypatch.setattr(compose, "in_container", lambda: False)
    runner = CliRunner()

    assert f"install {name} yourself ({wanted})" in setup_mod.tool_remedy(name)
    assert f"For {name}, install {wanted}." in setup_mod._missing_remedy([name], None)
    for verb in ("show", "install"):
        result = runner.invoke(dep_cli.app, [verb, name])
        assert f"Install {wanted}." in result.output, verb


def test_a_tool_with_no_stated_version_gains_no_version_line(monkeypatch):
    monkeypatch.setattr(compose, "in_container", lambda: False)

    assert setup_mod.version_advice("gh") == ""
    assert "gh yourself and re-run" in setup_mod.tool_remedy("gh")
    assert "For gh" not in setup_mod._missing_remedy(["gh"], None)


#: The shapes a HEAD install instruction takes: the brew flag on either side of the formula,
#: the Brewfile argument, and prose.
HEAD_INSTALL_ADVICE = re.compile(
    r"--HEAD\s+beads|\bbeads\s+--HEAD|args:\s*\[\s*[\"']HEAD"
    r"|\binstall\s+`?bd`?(\s+yourself,?)?\s+from\s+HEAD",
)


@pytest.mark.reads_repo(
    paths=["Brewfile", "INSTALL.md", "README.md", "docs/**", "justfile", "src/beadhive/**"]
)
def test_no_message_or_install_doc_tells_a_user_to_install_bd_from_head():
    """CHANGELOG, spike and design records are history and are not scanned. The upgrade note
    quotes the retired Brewfile line to say who it applies to, so that one quote is allowed."""
    paths = [ROOT / name for name in ("README.md", "INSTALL.md", "Brewfile", "justfile")]
    paths += sorted((ROOT / "docs").glob("*.md"))
    paths += sorted((ROOT / "src" / "beadhive").rglob("*.py"))
    paths += sorted((ROOT / "src" / "beadhive" / "assets").rglob("*.md"))
    retired_quote = '(`brew "beads", args: ["HEAD"]` before this change)'

    found = {
        str(path.relative_to(ROOT)): match.group(0)
        for path in paths
        if (match := HEAD_INSTALL_ADVICE.search(path.read_text().replace(retired_quote, "")))
    }

    assert found == {}


@pytest.mark.parametrize(
    "retired",
    [
        "brew install beads --HEAD",
        "brew install --HEAD beads",
        'brew "beads", args: ["HEAD"]',
        "install `bd` yourself, from HEAD",
    ],
)
def test_the_head_advice_pattern_matches_what_was_retired(retired):
    assert HEAD_INSTALL_ADVICE.search(retired)
