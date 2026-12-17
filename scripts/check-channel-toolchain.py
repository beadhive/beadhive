#!/usr/bin/env python3
"""Refuse a release channel target whose Nix toolchain is below policy."""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import tomllib
from pathlib import Path

Version = tuple[int, int, int]

#: Each channel's bd range, ``(minimum inclusive, maximum exclusive or None)``, applied to a
#: release that carries the channel bundles (ADR docs/design/release-channels-adr.md Decision 2;
#: bh-evydg6): `stable` ships bd 1.3.4 and never takes 1.4.0, `latest` ships bd 1.4.0.
CHANNEL_RANGES: dict[str, tuple[Version, Version | None]] = {
    "stable": ((1, 3, 4), (1, 4, 0)),
    "latest": ((1, 4, 0), None),
}
#: A tag from before the channel bundles has ONE toolchain (the legacy single derivation). It is
#: held to the stable range when promoted to `stable`, and to today's 1.3.0 floor on `latest`, so
#: the operator can still seed `stable` at v0.49.8 and an old tag is not refused for lacking a
#: bundle it never had.
LEGACY_RANGES: dict[str, tuple[Version, Version | None]] = {
    "stable": CHANNEL_RANGES["stable"],
    "latest": ((1, 3, 0), None),
}
_RELEASE = re.compile(r"^(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)$")
_BEADS_DERIVATION = re.compile(
    r'beadsRelease\s*=\s*pkgs:.*?pname\s*=\s*"beads";\s*version\s*=\s*"([^"]+)";'
    r"(?P<body>.*?)(?=\n\s*doltReleaseCommit\s*=)",
    re.DOTALL,
)
_CHANNEL_BUNDLES = re.compile(r"beadsChannel\s*=\s*\{(?P<body>.*?)\};", re.DOTALL)
_BEADS_RELEASES = re.compile(r"beadsReleases\s*=\s*\{(?P<body>.*?)\n      \};", re.DOTALL)
_BEADS_RELEASE_KEY = re.compile(r'\n\s*"([^"]+)"\s*=\s*\{')
_BEADS_FOR = re.compile(
    r"beadsReleaseFor\s*=\s*version:\s*pkgs:.*?pname\s*=\s*\"beads\";\s*inherit version;"
    r"(?P<body>.*?)(?=\n\s*doltReleaseCommit\s*=)",
    re.DOTALL,
)
_BEADS_ASSETS = re.compile(
    r"beadsReleaseAssets\s*=\s*\{(?P<body>.*?)};\s*beadsRelease\s*=", re.DOTALL
)
_TOOLCHAIN = re.compile(r"toolchainFor\s*=\s*pkgs:\s*\[(?P<body>.*?)\n\s*\];", re.DOTALL)
_CHANNEL_TOOLCHAIN = re.compile(
    r"toolchainFor\s*=\s*channel:\s*pkgs:\s*\[(?P<body>.*?)\n\s*\];", re.DOTALL
)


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


def _in_range(
    label: str, text: str, version: Version, bounds: tuple[Version, Version | None], channel: str
) -> None:
    lowest, ceiling = bounds
    if version < lowest:
        minimum = ".".join(map(str, lowest))
        raise ValueError(f"{label}: Beads {text} is below channel minimum {minimum} ({channel})")
    if ceiling is not None and version >= ceiling:
        maximum = ".".join(map(str, ceiling))
        raise ValueError(
            f"{label}: Beads {text} is at or above the channel ceiling {maximum} ({channel}); "
            "`stable` is the bd 1.3.x refuge and never takes the next minor"
        )


def _metadata_bd(root: Path, ref: str | None, label: str) -> tuple[str, Version]:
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
    text = beads[0].get("version")
    return text, _version(text, source=f"{label}: bd metadata version")


def _check_bundles(root: Path, ref: str | None, label: str, channel: str, flake: str) -> str:
    """A release that carries the channel bundles: ``beadsChannel`` names each channel's bd, and
    ONE derivation function builds either. The image (and so the metadata) follows `latest`."""
    channels = _CHANNEL_BUNDLES.search(flake)
    versions = dict(
        re.findall(r'(\w+)\s*=\s*"([^"]+)";', channels.group("body") if channels else "")
    )
    if set(versions) != set(CHANNEL_RANGES):
        raise ValueError(f"{label}: beadsChannel must name exactly {sorted(CHANNEL_RANGES)}")
    for name, text in versions.items():
        _version(text, source=f"{label}: beadsChannel {name}")
    metadata_text, metadata_version = _metadata_bd(root, ref, label)
    if metadata_version != _version(versions["latest"], source=f"{label}: latest"):
        raise ValueError(
            f"{label}: flake Beads {versions['latest']} (latest, the image) disagrees with "
            f"toolchain metadata {metadata_text}"
        )
    text = versions[channel]
    _in_range(
        label, text, _version(text, source=f"{label}: {channel}"), CHANNEL_RANGES[channel], channel
    )

    releases = _BEADS_RELEASES.search(flake)
    chunks = _BEADS_RELEASE_KEY.split("\n" + releases.group("body")) if releases else []
    pinned = dict(zip(chunks[1::2], chunks[2::2], strict=False))
    for name, version in versions.items():
        if version not in pinned:
            raise ValueError(f"{label}: Beads {version} ({name}) has no entry in beadsReleases")
    for version, body in pinned.items():
        assets = re.findall(r'asset\s*=\s*"([^"]+)";', body)
        if not assets or any(not asset.startswith(f"beads_{version}_") for asset in assets):
            raise ValueError(f"{label}: Beads assets are not all bound to release v{version}")

    derivation = _BEADS_FOR.search(flake)
    fetch_url = re.search(
        r'src\s*=\s*pkgs\.fetchurl\s*\{.*?url\s*=\s*"([^"]+)";',
        derivation.group("body") if derivation else "",
        re.DOTALL,
    )
    expected = "https://github.com/gastownhall/beads/releases/download/v${version}/${release.asset}"
    if fetch_url is None or fetch_url.group(1) != expected:
        raise ValueError(f"{label}: Beads derivation URL is not bound to release v${{version}}")

    toolchain_match = _CHANNEL_TOOLCHAIN.search(flake)
    toolchain = toolchain_match.group("body") if toolchain_match else ""
    if toolchain.count("(beadsReleaseFor beadsChannel.${channel} pkgs)") != 1:
        raise ValueError(
            f"{label}: toolchain must install exactly one beadsReleaseFor derivation, "
            "chosen by channel"
        )
    return text


def _check_legacy(root: Path, ref: str | None, label: str, channel: str, flake: str) -> str:
    """A tag from before the channel bundles: the single derivation, as before."""
    metadata_text, metadata_version = _metadata_bd(root, ref, label)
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
    _in_range(label, flake_text, flake_version, LEGACY_RANGES[channel], channel)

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


def check(root: Path, ref: str | None = None, channel: str = "latest") -> str:
    """The channel's bd version, or ``ValueError`` naming why the target is not eligible."""
    if channel not in CHANNEL_RANGES:
        raise ValueError(f"unknown channel {channel!r}; expected one of {sorted(CHANNEL_RANGES)}")
    label = ref or str(root)
    flake = _nix_code(_read(root, ref, "flake.nix"))
    if _CHANNEL_BUNDLES.search(flake):
        return _check_bundles(root, ref, label, channel, flake)
    return _check_legacy(root, ref, label, channel, flake)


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
        choices=sorted(CHANNEL_RANGES),
        default="latest",
        help="channel whose Beads range applies (default: latest)",
    )
    parser.add_argument(
        "--verify-bh", action="store_true", help="build tagged packages.bh and verify its version"
    )
    args = parser.parse_args()
    try:
        version = check(args.root.resolve(), args.ref, args.channel)
        if args.verify_bh:
            if not args.ref:
                raise ValueError("--verify-bh requires --ref")
            verify_bh(args.root.resolve(), args.ref)
    except (OSError, ValueError, subprocess.CalledProcessError, KeyError) as exc:
        print(f"channel toolchain refused: {exc}", file=sys.stderr)
        return 1
    print(f"channel toolchain eligible: {args.channel} Beads {version}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
