"""The artifact set one beadhive release publishes (ADR A12, bh-3f1xw5).

A pure function of the version: no network, no filesystem. `bh release preview` prints it, and
the wheel-build bead's smoke checks (bh-lnjw6p) can compare a built `dist/` against it.

ASSUMPTIONS, each of which a later bead may tighten:

* Platform wheels are named `beadhive-<v>-py3-none-<platform tag>.whl`. The Linux platform tag
  is NOT pinned here (maturin and a hatch hook choose different manylinux levels, and the
  mechanism is bh-jvgomt.3's decision), so each artifact carries an `fnmatch` pattern, not an
  exact filename; `matches` is the comparison.
* The sdist is the pure-Python `beadhive-<v>.tar.gz` (A12: "the sdist stays pure Python").
* Standalone shim archives follow cargo-dist's `<crate>-<target>.tar.xz` (no version in the
  name, per the bh-jq2kyn dry run).
* The GitHub Release also carries cargo-dist's shell installer `<crate>-installer.sh` and its
  unified checksum list `sha256.sum` (bh-lnjw6p). The release workflow attests, verifies and
  publishes exactly this set (`scripts/release-assets.py check`).
* It also carries one Homebrew bottle per target, `<crate>-<v>.<tag>.bottle.tar.gz`, repacked
  from that target's archive (`scripts/brew-bottle.py`, bh-3tjsnq); the tap's formula pours them
  from the release.
"""

from __future__ import annotations

import fnmatch
from dataclasses import dataclass

#: ADR A2 / A12: the supported targets. Intel macOS and Windows are deliberately absent.
TARGETS: tuple[str, ...] = (
    "x86_64-unknown-linux-gnu",
    "aarch64-unknown-linux-gnu",
    "aarch64-apple-darwin",
)

# Target triple -> wheel platform-tag glob (see the module note on manylinux levels).
_WHEEL_PLATFORM = {
    "x86_64-unknown-linux-gnu": "manylinux*_x86_64*",
    "aarch64-unknown-linux-gnu": "manylinux*_aarch64*",
    "aarch64-apple-darwin": "macosx_*_arm64",
}


#: Target triple -> Homebrew bottle tag (scripts/brew-bottle.py `TARGETS` holds the same table;
#: tests/test_brew_bottle.py keeps the two equal). One macOS tag: Homebrew pours it on that
#: release and every later one.
BOTTLE_TAGS = {
    "x86_64-unknown-linux-gnu": "x86_64_linux",
    "aarch64-unknown-linux-gnu": "arm64_linux",
    "aarch64-apple-darwin": "arm64_sonoma",
}


@dataclass(frozen=True)
class Artifact:
    # "wheel", "wheel-pure", "sdist", "shim-archive", "shim-installer", "shim-checksums",
    # "shim-bottle"
    kind: str
    target: str  # a TARGETS triple, or "" for the target-independent artifacts
    pattern: str  # fnmatch pattern for the file name

    def matches(self, filename: str) -> bool:
        return fnmatch.fnmatchcase(filename, self.pattern)


def expected_artifacts(version: str, project: str = "beadhive") -> tuple[Artifact, ...]:
    """Every file a release of `version` must publish, in a stable order."""
    dist = project.replace("-", "_")
    return (
        Artifact("wheel-pure", "", f"{dist}-{version}-py3-none-any.whl"),
        *(
            Artifact("wheel", target, f"{dist}-{version}-py3-none-{_WHEEL_PLATFORM[target]}.whl")
            for target in TARGETS
        ),
        Artifact("sdist", "", f"{project}-{version}.tar.gz"),
        *(Artifact("shim-archive", target, f"{project}-{target}.tar.xz") for target in TARGETS),
        Artifact("shim-installer", "", f"{project}-installer.sh"),
        Artifact("shim-checksums", "", "sha256.sum"),
        *(
            Artifact(
                "shim-bottle", target, f"{project}-{version}.{BOTTLE_TAGS[target]}.bottle.tar.gz"
            )
            for target in TARGETS
        ),
    )
