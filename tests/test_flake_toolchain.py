"""flake.nix's toolchain vs `deps.py` — the drift gate the `# PROBE_TABLE` comments only
pretended to be (bh-hsus.2 Q4).

`flake.nix` is the LOCAL-INSTALL toolchain: on a Linux host nobody is sitting at, it is what
puts every unconditionally-required tool on the `PATH` that `shutil.which()` searches. A dep
added to `deps.py` and forgotten here fails at provisioning time as `✗ missing: <name>` — loud,
but only for whoever runs the install next.

Deliberately NOT codegen (see `flake.nix`'s own comment): deriving the list works, but trades a
hand-mirrored flake for a hand-mirrored generated file plus a codegen step, and the
name → nix-attribute map stays manual either way. So: keep the hand-written list, and make
drift a red test. Pure Python — this needs no `nix`, and so runs on macOS too.
"""

from __future__ import annotations

import json
import re
from importlib.resources import files
from pathlib import Path

import pytest
from ruamel.yaml import YAML

from beadhive import deps
from beadhive.setup import BEST_EFFORT_DOLT_VERSION, SUPPORTED_DOLT_VERSION, dolt_fix_advisory

pytestmark = pytest.mark.reads_repo(
    paths=[
        "INSTALL.md",
        "docker/toolchain-metadata.json",
        "docs/DOLT.md",
        "flake.nix",
        "justfile",
        "src/beadhive/setup.py",
        "src/beadhive/templates/**",
    ]
)

FLAKE = Path(__file__).resolve().parent.parent / "flake.nix"
METADATA = FLAKE.parent / "docker" / "toolchain-metadata.json"

#: dep name -> the nix attribute or override that supplies it. Hand-written on purpose: `bd`
#: is a `beadsReleaseFor` archive derivation, not `pkgs.bd`, so no derivation
#: reproduces this map.
NIX_ATTR: dict[str, str] = {
    "git-workspace": "pkgs.git-workspace",
    "gh": "pkgs.gh",
    "bd": "(beadsReleaseFor beadsChannel.${channel} pkgs)",
    "dolt": "(doltRelease pkgs)",
    # `ps` (bh-x2yy0). Present in `toolchainFor` because it is a HOST requirement, and filtered
    # back out of `imageToolchainFor` for exactly git's reason: GPL, and the image's apt layer
    # already supplies it. See the delta comment block in flake.nix.
    "procps": "pkgs.procps",
}


def _toolchain_block() -> str:
    """The body of `toolchainFor`, comments stripped — the list of packages it actually supplies."""
    text = FLAKE.read_text()
    match = re.search(r"toolchainFor = channel: pkgs: \[(.*?)\n      \];", text, re.DOTALL)
    assert match, "could not locate `toolchainFor` in flake.nix"
    return "\n".join(line.split("#")[0] for line in match.group(1).splitlines())


def test_every_always_required_dep_is_supplied_by_the_flake():
    block = _toolchain_block()
    for dep in deps.always_required():
        attr = NIX_ATTR.get(dep.name)
        assert attr, (
            f"{dep.name} is required always but has no nix attribute mapped here — add it to "
            f"flake.nix's toolchainFor and to NIX_ATTR, or it is invisible on a Linux host."
        )
        assert attr in block, f"flake.nix's toolchainFor does not supply {dep.name} ({attr})"


def test_the_attribute_map_covers_exactly_the_always_required_rows():
    """Both directions: a row dropped from `deps.py` should not leave a stale mapping behind."""
    assert set(NIX_ATTR) == {d.name for d in deps.always_required()}


def test_the_flake_points_at_deps_py_rather_than_annotating_each_line():
    """The per-package `# PROBE_TABLE` annotations were the eighth hand-mirrored registry, and
    they now name a DERIVATION rather than a source. One pointer to `deps.py` replaces them."""
    text = FLAKE.read_text()
    assert "deps.py" in text
    match = re.search(r"toolchainFor = channel: pkgs: \[(.*?)\n      \];", text, re.DOTALL)
    assert match
    assert "PROBE_TABLE" not in match.group(1)


#: Each bd release the flake carries: version -> (release commit, {platform: SRI hash}).
BEADS_RELEASES = {
    "1.3.4": (
        "7ef2fd05eb0cd3bdbde051f93cfc14ccf270cdde",
        {
            "linux_amd64": "sha256-F1wmkEveP/kWjSKC/2tW8XsX9gwi+lrLPazJ+zRlMDo=",
            "linux_arm64": "sha256-9O5us+x5uy1+udcXxz77y2+nY8xw9ya00FW3Kv3WitU=",
            "darwin_arm64": "sha256-sIqcFb/4DEIjXzKUb5SmVmp9kJRP6K/kXz/S81BZbNs=",
        },
    ),
    "1.4.0": (
        "98652e20e06d6e1f5d20c54533dd5640119f6bc2",
        {
            "linux_amd64": "sha256-qhXtBkWtVszM+xUtY2yIh3o7hxXFwMSlF9py2rC4HF0=",
            "linux_arm64": "sha256-rus63zvsXW2FpoLW5F20L2dND4dOTdF7jMdQR90jOtA=",
            "darwin_arm64": "sha256-K7aMZbpEdnySyJWK11+qs2sFhtoAglQwx/sK8lJyADk=",
        },
    ),
}


def test_the_flake_carries_both_bd_releases_as_immutable_archives():
    """F1, F2 (bh-evydg6): bd 1.3.4 (stable) and 1.4.0 (latest), each with its release commit and
    the SRI hash GitHub publishes for every asset, fetched by URL from its own release tag."""
    text = FLAKE.read_text()
    for version, (commit, assets) in BEADS_RELEASES.items():
        assert f'commit = "{commit}";' in text, version
        for platform, hash_ in assets.items():
            asset = f"beads_{version}_{platform}.tar.gz"
            assert f'asset = "{asset}";' in text, asset
            assert f'hash = "{hash_}";' in text, asset
    # one derivation function builds either, fetching the release named by its version
    assert "github.com/gastownhall/beads/releases/download/v${version}/${release.asset}" in text
    assert "inherit version;" in text
    assert text.count('pname = "beads";') == 1
    assert "fetchFromGitHub" not in text
    assert "vendorHash" not in text
    assert "1.4.0-rc" not in text
    assert "beadsRc" not in text


def test_each_channel_is_mapped_to_its_bd_and_default_follows_stable():
    """F1-F3: `stable` ships 1.3.4, `latest` ships 1.4.0, and `default` and `beads` are the
    stable toolchain, so upgrading an existing profile never delivers the one-way 1.4.0. Each
    channel bundle (bh-6wfosk.3) is built on its own channel's toolchain."""
    text = FLAKE.read_text()
    channel = re.search(r"beadsChannel = \{(.*?)\};", text, re.DOTALL)
    assert channel
    assert re.findall(r'(\w+) = "([^"]+)";', channel.group(1)) == [
        ("stable", "1.3.4"),
        ("latest", "1.4.0"),
    ]
    assert "beadsRelease = beadsReleaseFor beadsChannel.stable;" in text
    outputs = text[text.index("packages = forAll") :]
    assert 'stable = channelBundleFor "stable" (toolchainFor "stable" pkgs) pkgs;' in outputs
    assert 'latest = channelBundleFor "latest" (toolchainFor "latest" pkgs) pkgs;' in outputs
    assert 'default = toolchainEnv "stable" pkgs;' in outputs
    assert "beads = beadsRelease pkgs;" in outputs
    assert "devShells" in text and 'packages = toolchainFor "stable" pkgs;' in text


def test_the_image_and_its_metadata_follow_latest():
    """F4: the Docker image is built from the latest toolchain, so its metadata names bd 1.4.0."""
    text = FLAKE.read_text()
    assert '(toolchainFor "latest" pkgs)' in text
    rows = {row["name"]: row for row in json.loads(METADATA.read_text())}
    assert rows["bd"]["version"] == "1.4.0"


def test_dolt_is_the_immutable_277_release_archive():
    """bh-e11pm: the pin is the official v2.7.7 release. Each hash is the SRI form of the
    sha256 GitHub publishes for that asset (re-checked against the downloaded archive); the tag
    v2.7.7 points at the release commit below."""
    text = FLAKE.read_text()
    assert 'version = "2.7.7";' in text
    assert 'doltReleaseCommit = "069721216544fb00c75ea2093c61b1c3ef857bd0";' in text
    assert "github.com/dolthub/dolt/releases/download/v2.7.7/" in text
    for old in ("2.3.1", "dolt231", "download/v2.3.5/", 'version = "2.3.5";', "ad65af6cc937"):
        assert old not in text, old
    for asset, hash_ in {
        "dolt-linux-amd64.tar.gz": "sha256-CH07yk+M3mEoG+5FH2AYv1L1Z0VPV4oUkznvkfRmvZI=",
        "dolt-linux-arm64.tar.gz": "sha256-FftFgm8+32Sq0GJ4ngUfV2n4oErCSpU29Nac1mZbGdI=",
        "dolt-darwin-arm64.tar.gz": "sha256-TAU8llFxflFB/JQCdRCmW/kFP2TFtHV9OStYZEEip1w=",
    }.items():
        assert f'asset = "{asset}";' in text
        assert f'hash = "{hash_}";' in text


def test_toolchain_uses_release_asset_derivations_and_metadata_matches():
    text = FLAKE.read_text()
    assert text.count("pkgs.stdenvNoCC.mkDerivation {") >= 2
    assert text.count("src = pkgs.fetchurl {") >= 2
    assert "pkgs.beads.overrideAttrs" not in text
    assert "pkgs.dolt.overrideAttrs" not in text

    rows = {row["name"]: row for row in json.loads(METADATA.read_text())}
    assert rows["bd"]["package"] == "beads"
    assert rows["dolt"]["package"] == "dolt"
    assert rows["dolt"]["version"] == "2.7.7"


def _toolchain_dolt_pin() -> str:
    """The Dolt version the toolchain pins, read from the metadata the test above holds in step
    with `flake.nix`."""
    rows = {row["name"]: row for row in json.loads(METADATA.read_text())}
    return rows["dolt"]["version"]


def test_the_central_server_template_runs_the_toolchain_dolt_pin():
    """`bh dolt up` runs whatever this template names, so a floating tag such as `latest` can
    start a Dolt that Beadhive does not support (bh-ya8hk)."""
    source = files("beadhive.templates") / "docker-compose.yml"
    template = YAML(typ="safe").load(source.read_text())

    assert template["services"]["beads-db"]["image"] == (
        f"dolthub/dolt-sql-server:{_toolchain_dolt_pin()}"
    )


def test_the_dolt_advisory_sends_users_only_to_the_toolchain_dolt_pin():
    """An open-ended floor such as `>= 2.2.0` also admits unsupported releases (bh-ya8hk). The
    external server the advisory suggests is the pinned one, with the same support statement the
    docs publish."""
    pin = _toolchain_dolt_pin()
    assert pin == SUPPORTED_DOLT_VERSION
    statement = (
        f"Beadhive supports Dolt {pin}, the version its toolchain pins, and recommends it. "
        "It was qualified on x86_64 Linux only: on arm64 Linux and on macOS on Apple silicon "
        f"the toolchain installs {pin}, but nothing was run there. "
        f"Dolt {BEST_EFFORT_DOLT_VERSION}, the previous pin, is best effort: bh still accepts "
        "it, but it is no longer the version Beadhive is qualified on. Other versions are not "
        "supported. Do not use Dolt 2.4.0 through 2.4.2."
    )
    advisory = dolt_fix_advisory("bd version 1.1.2")
    assert advisory is not None
    words = " ".join(advisory.split())

    assert f"external dolt sql-server running Dolt {pin} (`bd init --server`)" in words
    assert statement in words
    assert ">=" not in words
    for doc in ("INSTALL.md", "docs/DOLT.md"):
        assert statement in " ".join((FLAKE.parent / doc).read_text().split()), doc


def test_no_group_member_is_supplied_by_the_flake():
    """A container runtime is an operator-supplied prerequisite (bh-q160.1) and an agent harness
    is a licence decision (`harness.py`) — neither belongs in the local-install toolchain, and
    both would be quietly wrong rather than loudly wrong."""
    block = _toolchain_block()
    for group in deps.GROUPS:
        for dep in deps.group_members(group):
            assert f"pkgs.{dep.name}" not in block, f"{dep.name} must not be in toolchainFor"


def test_the_justfile_and_bh_agree_on_the_toolchain_env_name():
    """TWO ENTRY POINTS, ONE DERIVATION (bh-vmdq.7). `just local-install` step 1 installs the
    toolchain from a CHECKOUT (`.#default`); `bh setup toolchain` installs it from a TAG ref for
    a machine with no checkout. They cannot share code — step 1 runs before step 2 installs bh,
    so the justfile cannot call bh — but they must agree on the buildEnv name, which is the
    idempotence probe BOTH use to decide "already installed".

    A drift gate rather than a comment asking people to remember, matching the argument this
    file's other tests already make."""
    from pathlib import Path

    from beadhive import setup

    justfile = Path(__file__).parents[1] / "justfile"
    assert setup.TOOLCHAIN_ENV_NAME in justfile.read_text(), (
        f"justfile's step-1 guard no longer greps {setup.TOOLCHAIN_ENV_NAME!r} — "
        "the two provisioning paths would disagree about what 'already installed' means"
    )


def test_the_toolchain_flake_ref_is_a_tag_and_carries_no_version_literal():
    """The version is DERIVED from the installed package, never typed here (bh-hqtt). A tag ref,
    not a branch ref: `github:owner/repo` resolves the default branch, measured 31 commits stale
    on 2026-08-06, which would install a toolchain the running bh does not match."""
    from beadhive import setup

    ref = setup.toolchain_flake_ref(version="9.9.9")
    assert ref == "github:beadhive/beadhive/v9.9.9#default"
    assert "#default" in ref

    src = (__import__("pathlib").Path(setup.__file__)).read_text()
    assert "/v0.8.0#default" not in src, "a hardcoded version would be a second place to be wrong"


def test_linux_beads_is_relocated_and_proven_without_nix_ld():
    text = FLAKE.read_text()
    beads = text.split("beadsReleaseFor = version: pkgs:", 1)[1].split("doltReleaseCommit", 1)[0]
    assert "nativeBuildInputs = pkgs.lib.optionals pkgs.stdenv.hostPlatform.isLinux" in beads
    assert "pkgs.autoPatchelfHook" in beads
    assert (
        "buildInputs = pkgs.lib.optionals pkgs.stdenv.hostPlatform.isLinux [ pkgs.glibc ]" in beads
    )
    check = text.split("bh-no-nix-ld =", 1)[1]
    assert "programs.nix-ld.enable = false;" in check
    assert "self.packages.${system}.beads" in check
    assert 'machine.succeed("bd --version")' in check
    assert "bd init --prefix proof --shared-server" in check
    assert "bd -C /tmp/beads-smoke status --json" in check
