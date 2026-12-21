#!/usr/bin/env python3
"""Fail when .mise.toml or flake.nix disagrees with scripts/toolchain.toml (bh-pyti0i).

The manifest is the one pinned, checksummed toolchain list CI, mise and container images install
from. This check keeps the other two declarations of the same pins honest:

* a manifest tool with ``mise = "<key>"`` must match .mise.toml's ``[tools]`` entry exactly; the
  mise value ``latest`` is accepted only for an npm tool the manifest marks
  ``mise_floating = true``;
* a manifest tool with ``flake = "beads" | "dolt"`` must match flake.nix's release version AND the
  SRI hash of each linux asset, decoded to hex, for every platform the manifest lists;
* every digest is well formed and every url names the pinned version;
* a tool that installs a name another tool also installs (the bd 1.4.0 TEST binary beside the
  pinned bd, bh-2jtgy2) carries ``own_prefix``, so it lands in its own directory and never
  shadows the pin on PATH; at most one tool per installed name may go without it;
* no Pants entry (scie-pants / pants) in the manifest. (.mise.toml's own Pants pin is removed by
  the Pants-removal work, not policed here.)

Usage: python scripts/check_toolchain_manifest.py [--root DIR]
"""

from __future__ import annotations

import argparse
import base64
import re
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MANIFEST = "scripts/toolchain.toml"
SHA256 = re.compile(r"[0-9a-f]{64}")
SRI512 = re.compile(r"sha512-[A-Za-z0-9+/]{86}==")
_PLATFORM_ARCH = {"amd64": "linux-x86_64", "arm64": "linux-aarch64"}
_BEADS = re.compile(
    r'asset = "beads_([\d.]+)_linux_(amd64|arm64)\.tar\.gz";\s*hash = "sha256-([^"]+)"'
)
_BEADS_CHANNEL = re.compile(r"beadsChannel = \{(.*?)\};", re.DOTALL)
_DOLT = re.compile(r'asset = "dolt-linux-(amd64|arm64)\.tar\.gz";\s*hash = "sha256-([^"]+)"')
_DOLT_VERSION = re.compile(r"dolthub/dolt/releases/download/v([\d.]+)/\$\{release\.asset\}")


def _hex(sri_b64: str) -> str:
    return base64.b64decode(sri_b64).hex()


def flake_pins(flake_text: str) -> dict[str, dict]:
    """``{"beads"|"dolt": {"version": str, "platforms": {linux-ARCH: hex}}}`` from flake.nix."""
    pins: dict[str, dict] = {}
    # flake.nix carries one bd release per channel (bh-evydg6). ``beads`` is the STABLE toolchain's
    # (`packages.beads`, what [tools.bd] pins); the latest toolchain's is ``beads-latest``.
    by_version: dict[str, dict[str, str]] = {}
    for version, arch, b64 in _BEADS.findall(flake_text):
        by_version.setdefault(version, {})[_PLATFORM_ARCH[arch]] = _hex(b64)
    for key, channel in (("beads", "stable"), ("beads-latest", "latest")):
        chosen = _BEADS_CHANNEL.search(flake_text)
        version = re.search(rf'{channel} = "([\d.]+)";', chosen.group(1)) if chosen else None
        if version and version.group(1) in by_version:
            pins[key] = {"version": version.group(1), "platforms": by_version[version.group(1)]}
    dolt_version = _DOLT_VERSION.search(flake_text)
    for arch, b64 in _DOLT.findall(flake_text):
        pin = pins.setdefault(
            "dolt", {"version": dolt_version.group(1) if dolt_version else "", "platforms": {}}
        )
        pin["platforms"][_PLATFORM_ARCH[arch]] = _hex(b64)
    return pins


def installed_names(name: str, tool: dict) -> set[str]:
    """The file names ``tool`` puts in its install directory (any platform)."""
    names: set[str] = set()
    for entry in tool.get("platforms", {}).values():
        names.update(Path(member).name for member in entry.get("extract", []))
        if entry.get("install_as"):
            names.add(entry["install_as"])
    if tool.get("kind") in ("npm", "git-source"):
        names.add(name)
    return names


def collision_errors(tools: dict) -> list[str]:
    """A name installed by two tools must not reach PATH twice: all but one carry own_prefix."""
    errors: list[str] = []
    owners: dict[str, list[str]] = {}
    for name, tool in tools.items():
        own = tool.get("own_prefix")
        if own is not None and (not isinstance(own, str) or "/" in own or own in ("", ".", "..")):
            errors.append(f"{name}: own_prefix must be one plain directory name, got {own!r}")
        for installed in installed_names(name, tool):
            owners.setdefault(installed, []).append(name)
    for installed, names in sorted(owners.items()):
        on_path = [n for n in names if not tools[n].get("own_prefix")]
        if len(names) > 1 and len(on_path) > 1:
            errors.append(
                f"{installed!r} is installed by {', '.join(on_path)}: all but one need own_prefix "
                "so a test binary never shadows the pinned one on PATH"
            )
    return errors


def drift_errors(manifest: dict, mise: dict, flake_text: str) -> list[str]:
    errors: list[str] = []
    tools = manifest.get("tools", {})
    mise_tools = mise.get("tools", {})
    flake = flake_pins(flake_text)

    for key in list(tools) + list(manifest.get("notes", {})):
        if "pants" in key.lower():
            errors.append(f"{key}: Pants has no place in the toolchain manifest")
    errors.extend(collision_errors(tools))

    for name, tool in tools.items():
        version = tool.get("version", "")
        for arch, entry in tool.get("platforms", {}).items():
            where = f"{name} {arch}"
            if "sha256" in entry and not SHA256.fullmatch(entry["sha256"]):
                errors.append(f"{where}: sha256 is not 64 lowercase hex digits")
            if "sha256" not in entry and not SRI512.fullmatch(entry.get("integrity", "")):
                errors.append(f"{where}: no sha256 and no valid sha512 integrity")
            if version not in entry.get("url", ""):
                errors.append(f"{where}: url does not name pinned version {version}")
            if "pants" in entry.get("url", "").lower():
                errors.append(f"{where}: Pants url")
        if not tool.get("source"):
            errors.append(f"{name}: no `source` recording where the pin and digest came from")
        if tool.get("kind") == "git-source":
            flags = tool.get("make_flags")
            if not isinstance(flags, list) or not all(isinstance(f, str) for f in flags):
                errors.append(f"{name}: make_flags must be a list of strings")
            elif any(f.startswith("prefix=") for f in flags):
                errors.append(f"{name}: make_flags must not set prefix= (the installer does)")

        mise_key = tool.get("mise")
        if mise_key:
            pinned = mise_tools.get(mise_key)
            if pinned is None:
                errors.append(f"{name}: .mise.toml has no [tools] entry {mise_key!r}")
            elif pinned == "latest":
                if not (tool.get("mise_floating") and tool.get("kind") == "npm"):
                    errors.append(
                        f"{name}: .mise.toml {mise_key!r} is 'latest' but the manifest pins "
                        f"{version}; pin .mise.toml to {version}"
                    )
            elif pinned != version:
                errors.append(
                    f".mise.toml {mise_key!r} = {pinned!r} but manifest {name} = {version!r}"
                )

        flake_key = tool.get("flake")
        if flake_key:
            pin = flake.get(flake_key)
            if pin is None:
                errors.append(f"{name}: flake.nix declares no {flake_key} release assets")
                continue
            if pin["version"] != version:
                errors.append(
                    f"flake.nix {flake_key} is {pin['version']!r} but manifest {name} = {version!r}"
                )
            for arch, entry in tool.get("platforms", {}).items():
                declared = pin["platforms"].get(arch)
                if declared is None:
                    errors.append(f"{name} {arch}: flake.nix {flake_key} has no such asset")
                elif declared != entry.get("sha256"):
                    errors.append(
                        f"{name} {arch}: manifest sha256 {entry.get('sha256')} != flake.nix "
                        f"{flake_key} hash {declared}"
                    )
    return errors


def check(root: Path) -> list[str]:
    with (root / MANIFEST).open("rb") as handle:
        manifest = tomllib.load(handle)
    with (root / ".mise.toml").open("rb") as handle:
        mise = tomllib.load(handle)
    return drift_errors(manifest, mise, (root / "flake.nix").read_text())


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--root", type=Path, default=ROOT)
    args = parser.parse_args(argv)
    errors = check(args.root)
    if errors:
        print("toolchain-manifest: drift", file=sys.stderr)
        for error in errors:
            print(f"  - {error}", file=sys.stderr)
        return 1
    print("toolchain-manifest: OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
