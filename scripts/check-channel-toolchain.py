#!/usr/bin/env python3
"""Refuse a release channel target whose Nix toolchain is outside its channel's policy.

Release-channels ADR (docs/design/release-channels-adr.md), Decisions 2 and 3: each channel has
its own bd floors, and the caller names the channel (`--channel`). `release.yml`'s `latest` job
passes `latest`; `promote-stable.yml` passes `stable`.

| Channel | Refused |
|---|---|
| `stable` | bd below 1.3.4, and bd 1.4.0 or newer (`stable` never takes bd 1.4.x) |
| `latest` | bd below 1.3.4 (the global floor, OD5); the 1.4.0 rules are `bh-6u4a3q`'s |

Every tag so far has ONE bd derivation (no per-channel bundles yet, `bh-n2g8zj`), and is checked
in that legacy single-derivation form against the named channel's floors. A flake with more than
one Beads derivation is refused, not guessed at, until the bundle form is taught here.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import tomllib
from pathlib import Path

#: The global bd floor (release-channels ADR, OD5): no channel ships a bd below it.
MINIMUM_BEADS_VERSION = (1, 3, 4)
#: Per channel: (lowest bd allowed, first bd refused or None). `stable` never takes bd 1.4.x.
CHANNEL_FLOORS: dict[str, tuple[tuple[int, int, int], tuple[int, int, int] | None]] = {
    "stable": (MINIMUM_BEADS_VERSION, (1, 4, 0)),
    "latest": (MINIMUM_BEADS_VERSION, None),
}
_RELEASE = re.compile(r"^(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)$")
_BEADS_DERIVATION = re.compile(
    r'beadsRelease\s*=\s*pkgs:.*?pname\s*=\s*"beads";\s*version\s*=\s*"([^"]+)";'
    r"(?P<body>.*?)(?=\n\s*doltReleaseCommit\s*=)",
    re.DOTALL,
)
_BEADS_ASSETS = re.compile(
    r"beadsReleaseAssets\s*=\s*\{(?P<body>.*?)};\s*beadsRelease\s*=", re.DOTALL
)
_TOOLCHAIN = re.compile(r"toolchainFor\s*=\s*pkgs:\s*\[(?P<body>.*?)\n\s*\];", re.DOTALL)


def _nix_code(text: str) -> str:
    """Remove Nix comments and indented-string bodies before structural checks."""
    output: list[str] = []
    index = 0
    block_depth = 0
    state = "code"
    while index < len(text):
        pair = text[index : index + 2]
        char = text[index]
        if state == "line":
            if char == "\n":
                output.append(char)
                state = "code"
            else:
                output.append(" ")
            index += 1
        elif state == "block":
            if pair == "/*":
                output.extend("  ")
                block_depth += 1
                index += 2
            elif pair == "*/":
                output.extend("  ")
                block_depth -= 1
                index += 2
                if block_depth == 0:
                    state = "code"
            else:
                output.append("\n" if char == "\n" else " ")
                index += 1
        elif state == "double":
            output.append(char)
            index += 1
            if char == "\\" and index < len(text):
                output.append(text[index])
                index += 1
            elif char == '"':
                state = "code"
        elif state == "indented":
            if pair == "''":
                output.extend("  ")
                index += 2
                state = "code"
            else:
                output.append("\n" if char == "\n" else " ")
                index += 1
        elif char == "#":
            output.append(" ")
            index += 1
            state = "line"
        elif pair == "/*":
            output.extend("  ")
            index += 2
            block_depth = 1
            state = "block"
        elif pair == "''":
            output.extend("  ")
            index += 2
            state = "indented"
        else:
            output.append(char)
            index += 1
            if char == '"':
                state = "double"
    if state == "block":
        raise ValueError("flake.nix contains an unterminated block comment")
    if state in {"double", "indented"}:
        raise ValueError("flake.nix contains an unterminated string")
    return "".join(output)


def _version(value: object, *, source: str) -> tuple[int, int, int]:
    match = _RELEASE.fullmatch(value) if isinstance(value, str) else None
    if match is None:
        raise ValueError(f"{source} must be a final MAJOR.MINOR.PATCH release, got {value!r}")
    return tuple(int(part) for part in match.groups())  # type: ignore[return-value]


def _read(root: Path, ref: str | None, relative: str) -> str:
    if ref is None:
        return (root / relative).read_text()
    result = subprocess.run(
        ["git", "-C", str(root), "show", f"{ref}:{relative}"],
        check=False,
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        detail = result.stderr.strip() or "path is absent from the target"
        raise ValueError(f"cannot read {relative} from {ref}: {detail}")
    return result.stdout


def _dotted(version: tuple[int, int, int]) -> str:
    return ".".join(map(str, version))


def check(root: Path, ref: str | None = None, *, channel: str) -> str:
    if channel not in CHANNEL_FLOORS:
        known = ", ".join(sorted(CHANNEL_FLOORS))
        raise ValueError(f"unknown release channel {channel!r}; expected one of {known}")
    label = ref or str(root)
    try:
        rows = json.loads(_read(root, ref, "docker/toolchain-metadata.json"))
    except json.JSONDecodeError as exc:
        raise ValueError(f"{label}: toolchain metadata is not valid JSON: {exc}") from exc
    if not isinstance(rows, list):
        raise ValueError(f"{label}: toolchain metadata must be a list")

    beads = [row for row in rows if isinstance(row, dict) and row.get("name") == "bd"]
    if len(beads) != 1:
        raise ValueError(f"{label}: expected exactly one bd toolchain row, found {len(beads)}")
    if beads[0].get("package") != "beads":
        raise ValueError(f"{label}: bd toolchain row must come from the beads package")
    metadata_text = beads[0].get("version")
    metadata_version = _version(metadata_text, source=f"{label}: bd metadata version")

    flake = _nix_code(_read(root, ref, "flake.nix"))
    matches = list(_BEADS_DERIVATION.finditer(flake))
    if len(matches) != 1:
        raise ValueError(
            f"{label}: expected exactly one Beads release derivation, found {len(matches)}"
        )
    flake_text = matches[0].group(1)
    flake_version = _version(flake_text, source=f"{label}: flake Beads version")
    if flake_version != metadata_version:
        raise ValueError(
            f"{label}: flake Beads {flake_text} disagrees with toolchain metadata {metadata_text}"
        )
    minimum, ceiling = CHANNEL_FLOORS[channel]
    if flake_version < minimum:
        raise ValueError(
            f"{label}: Beads {flake_text} is below the {channel} channel minimum {_dotted(minimum)}"
        )
    if ceiling is not None and flake_version >= ceiling:
        raise ValueError(
            f"{label}: Beads {flake_text} is not allowed on the {channel} channel "
            f"(it takes bd below {_dotted(ceiling)})"
        )

    derivation = matches[0].group("body")
    expected_url = (
        f'url = "https://github.com/gastownhall/beads/releases/download/'
        f'v{flake_text}/${{release.asset}}";'
    )
    fetch_url = re.search(
        r'src\s*=\s*pkgs\.fetchurl\s*\{.*?url\s*=\s*"([^"]+)";', derivation, re.DOTALL
    )
    if fetch_url is None or fetch_url.group(1) != expected_url.removeprefix('url = "').removesuffix(
        '";'
    ):
        raise ValueError(f"{label}: Beads derivation URL is not bound to release v{flake_text}")

    assets_match = _BEADS_ASSETS.search(flake)
    assets = re.findall(
        r'asset\s*=\s*"([^"]+)";', assets_match.group("body") if assets_match else ""
    )
    expected_prefix = f"beads_{flake_text}_"
    if not assets or any(not asset.startswith(expected_prefix) for asset in assets):
        raise ValueError(f"{label}: Beads assets are not all bound to release v{flake_text}")

    toolchain_match = _TOOLCHAIN.search(flake)
    toolchain = toolchain_match.group("body") if toolchain_match else ""
    if toolchain.count("(beadsRelease pkgs)") != 1:
        raise ValueError(f"{label}: toolchain must install exactly one beadsRelease derivation")

    return flake_text


def verify_bh(root: Path, ref: str) -> str:
    """Build the tagged Nix app and compare its executable with tagged project metadata."""
    project = tomllib.loads(_read(root, ref, "pyproject.toml"))
    expected = project["project"]["version"]
    _version(expected, source=f"{ref}: project version")
    commit = subprocess.run(
        ["git", "-C", str(root), "rev-parse", "--verify", f"{ref}^{{commit}}"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    url = f"git+file://{root}?rev={commit}#bh"
    built = subprocess.run(
        ["nix", "build", "--no-link", "--print-out-paths", url],
        capture_output=True,
        text=True,
        check=True,
    )
    paths = built.stdout.strip().splitlines()
    if len(paths) != 1:
        raise ValueError(f"{ref}: expected one packages.bh output, got {paths!r}")
    package = Path(paths[0])
    for script in ("bh", "bh-host-daemon", "beadhive-frame-bridge"):
        if not (package / "bin" / script).is_file():
            raise ValueError(f"{ref}: packages.bh omits {script}")
    version = subprocess.run(
        [str(package / "bin" / "bh"), "--version"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    if version != expected:
        raise ValueError(f"{ref}: packages.bh reports {version!r}, expected {expected!r}")
    return version


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--ref", help="Git tree/tag to inspect instead of the working tree")
    parser.add_argument(
        "--channel",
        required=True,
        choices=sorted(CHANNEL_FLOORS),
        help="the release channel whose bd floors apply",
    )
    parser.add_argument(
        "--verify-bh", action="store_true", help="build tagged packages.bh and verify its version"
    )
    args = parser.parse_args()
    try:
        version = check(args.root.resolve(), args.ref, channel=args.channel)
        if args.verify_bh:
            if not args.ref:
                raise ValueError("--verify-bh requires --ref")
            verify_bh(args.root.resolve(), args.ref)
    except (OSError, ValueError, subprocess.CalledProcessError, KeyError) as exc:
        print(f"channel toolchain refused: {exc}", file=sys.stderr)
        return 1
    minimum, ceiling = CHANNEL_FLOORS[args.channel]
    bounds = f">= {_dotted(minimum)}" + (f", < {_dotted(ceiling)}" if ceiling else "")
    print(f"{args.channel} channel toolchain eligible: Beads {version} ({bounds})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
