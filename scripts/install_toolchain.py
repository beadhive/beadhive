#!/usr/bin/env python3
"""Install the pinned, checksummed toolchain from scripts/toolchain.toml (bh-pyti0i).

Runs on a stock ubuntu-24.04 runner with only python3 (>= 3.11; the from-source git build needs
>= 3.11.4 for tarfile extraction filters, stdlib) and network. Every
downloaded artifact is verified against the manifest digest BEFORE anything is extracted or
installed; a mismatch aborts that tool with exit status 1 and installs nothing for it.

Usage:
    python3 scripts/install_toolchain.py [--prefix DIR] [--tool NAME ...] [--all]
                                         [--manifest FILE] [--arch x86_64|aarch64]
                                         [--no-version-check] [--list]

    --prefix DIR        directory the binaries are installed into (default /usr/local/bin). It is
                        created if missing; when it is not writable and the caller is not root,
                        files are placed with `sudo install`. Keep it OUTSIDE $HOME if a
                        later step runs under scripts/isolate (it replaces $HOME).
    --tool NAME         install only NAME (repeatable). Default: every manifest tool marked
                        `default = true` (all but cargo-deny and the from-source git).
    --all               install every tool, including the non-default ones, but never a
                        test binary (a tool with `own_prefix`; name it with --tool).
    --manifest FILE     manifest to read (default: scripts/toolchain.toml next to this file).
    --arch ARCH         override the detected CPU architecture (x86_64 or aarch64).
    --no-version-check  skip running each tool's `version_cmd` after installing it.
    --list              print the planned tools and versions, then exit without downloading.

A downloaded artifact that fails its pinned digest (a truncated or corrupted transfer) is deleted
and re-downloaded up to DOWNLOAD_ATTEMPTS times with backoff, the pinned digest verified on every
attempt; a persistent mismatch still fails with the same error. `apt-get update`/`install` of the
git build deps retry APT_ATTEMPTS times with backoff, then fail.

Exit status: 0 = everything requested was installed and reported its pinned version; 1 = a digest
mismatch, a download failure, or a version mismatch (the failing tool is named on stderr).

markdownlint-cli2 is an npm package that needs Node >= 22 and npm on PATH (the hosted runner's
node or actions/setup-node; the installer does not install Node). The git build uses
`make -j$TOOLCHAIN_MAKE_JOBS` (default: the CPU count). npm tools and the from-source
git build install into the root that PREFIX implies: `<root>/bin` when PREFIX ends in `bin` (so
/usr/local/bin -> /usr/local), else PREFIX/bin.
A tool with ``own_prefix = "<dir>"`` (the bd 1.4.0 test binary, bh-2jtgy2) installs into
PREFIX/<dir>/ instead of PREFIX, so it never lands on PATH beside the pinned tool it would shadow,
and only when named with --tool.
Pins live in scripts/toolchain.toml; scripts/check_toolchain_manifest.py keeps them consistent with
.mise.toml and flake.nix. There is deliberately no Pants entry.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import os
import platform
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
import tomllib
import urllib.request
from collections.abc import Callable, Sequence
from pathlib import Path

DEFAULT_MANIFEST = Path(__file__).resolve().with_name("toolchain.toml")
DEFAULT_PREFIX = Path("/usr/local/bin")
ARCHES = ("x86_64", "aarch64")

#: ``fetch(url, dest)`` downloads ``url`` to the file ``dest``; injectable so tests need no network.
Fetcher = Callable[[str, Path], None]

#: ``sleep(seconds)``; injectable so tests need no real waiting (bh-6l46wa.4).
Sleeper = Callable[[float], None]

#: Bounded network-level retries (a truncated download, a flaky apt mirror); never test retries.
DOWNLOAD_ATTEMPTS = 3
APT_ATTEMPTS = 4
BACKOFF_BASE_SECONDS = 2.0


class ToolchainError(Exception):
    """A tool could not be installed as pinned."""


class DigestMismatch(ToolchainError):
    """A downloaded artifact does not match its manifest digest."""


def http_fetch(url: str, dest: Path) -> None:
    request = urllib.request.Request(url, headers={"User-Agent": "beadhive-install-toolchain"})
    with urllib.request.urlopen(request, timeout=120) as response, dest.open("wb") as out:  # noqa: S310
        shutil.copyfileobj(response, out)


def backoff_seconds(attempt: int) -> float:
    """Delay after failed attempt number ``attempt`` (1-based): 2s, 4s, 8s, ..."""
    return BACKOFF_BASE_SECONDS * 2 ** (attempt - 1)


#: The Microsoft apt source answers 403 ("is no longer signed") and fails every `apt-get update`
#: that reads it; the toolchain needs nothing from it (bh-5res9t).
APT_SOURCES_DIR = Path("/etc/apt/sources.list.d")
MICROSOFT_APT_SOURCES = ("microsoft-prod.list", "microsoft-prod.sources")


def drop_microsoft_apt_source(
    sources_dir: Path = APT_SOURCES_DIR, *, sudo: Sequence[str] | None = None
) -> None:
    """Remove the Microsoft apt source files; idempotent, a missing file is fine."""
    if sudo is None:
        sudo = [] if os.geteuid() == 0 else ["sudo", "-E"]
    subprocess.run(
        [*sudo, "rm", "-f", *(str(sources_dir / n) for n in MICROSOFT_APT_SOURCES)], check=True
    )


def apt_with_retry(
    cmd: list[str],
    *,
    env: dict[str, str] | None = None,
    attempts: int = APT_ATTEMPTS,
    sleep: Sleeper = time.sleep,
    run: Callable[..., object] = subprocess.run,
) -> None:
    """Run an apt-get command, retrying a bounded number of times with backoff; then raise."""
    for attempt in range(1, attempts + 1):
        try:
            run(cmd, check=True, env=env)
            return
        except subprocess.CalledProcessError as exc:
            if attempt == attempts:
                raise ToolchainError(
                    f"`{' '.join(cmd)}` failed after {attempts} attempts (exit {exc.returncode})"
                ) from exc
            delay = backoff_seconds(attempt)
            print(
                f"install-toolchain: `{' '.join(cmd)}` failed (exit {exc.returncode}), "
                f"retry {attempt}/{attempts - 1} in {delay:g}s",
                file=sys.stderr,
            )
            sleep(delay)


def load_manifest(path: Path) -> dict:
    with path.open("rb") as handle:
        manifest = tomllib.load(handle)
    if manifest.get("schema") != 1:
        raise ToolchainError(f"{path}: unsupported manifest schema {manifest.get('schema')!r}")
    return manifest


def detect_arch(machine: str | None = None) -> str:
    machine = machine or platform.machine()
    if machine in ("x86_64", "amd64"):
        return "x86_64"
    if machine in ("aarch64", "arm64"):
        return "aarch64"
    raise ToolchainError(f"unsupported architecture {machine!r} (supported: {', '.join(ARCHES)})")


def select_tools(manifest: dict, names: Sequence[str], every: bool) -> list[str]:
    tools = manifest["tools"]
    if names:
        unknown = [n for n in names if n not in tools]
        if unknown:
            raise ToolchainError(f"unknown tool(s): {', '.join(unknown)}")
        return list(dict.fromkeys(names))
    return [
        n
        for n, t in tools.items()
        if not t.get("own_prefix") and (every or t.get("default", False))
    ]


def tool_prefix(tool: dict, prefix: Path) -> Path:
    """Where ``tool`` installs: ``prefix``, or ``prefix/<own_prefix>`` for a test binary."""
    own = tool.get("own_prefix")
    if not own:
        return prefix
    if Path(own).is_absolute() or len(Path(own).parts) != 1 or own in (".", ".."):
        raise ToolchainError(f"own_prefix {own!r} must be one plain directory name")
    return prefix / own


def platform_entry(name: str, tool: dict, arch: str) -> dict:
    platforms = tool["platforms"]
    entry = platforms.get(f"linux-{arch}") or platforms.get("any")
    if entry is None:
        raise ToolchainError(f"{name}: no linux-{arch} entry in the manifest")
    return entry


def verify_digest(path: Path, entry: dict, what: str) -> None:
    """Refuse ``path`` unless it matches the entry's sha256 (or npm sha512 integrity)."""
    data = path.read_bytes()
    if "sha256" in entry:
        actual, expected = hashlib.sha256(data).hexdigest(), entry["sha256"].lower()
        label = "sha256"
    elif entry.get("integrity", "").startswith("sha512-"):
        actual = "sha512-" + base64.b64encode(hashlib.sha512(data).digest()).decode()
        expected, label = entry["integrity"], "integrity"
    else:
        raise DigestMismatch(f"{what}: the manifest entry carries no digest; refusing to install")
    if actual != expected:
        raise DigestMismatch(f"{what}: {label} mismatch, expected {expected}, got {actual}")


def _needs_sudo(path: Path) -> bool:
    probe = path
    while not probe.exists():
        probe = probe.parent
    return os.geteuid() != 0 and not os.access(probe, os.W_OK)


def _run(cmd: list[str], *, target: Path, cwd: Path | None = None) -> None:
    if _needs_sudo(target):
        cmd = ["sudo", *cmd]
    subprocess.run(cmd, check=True, cwd=cwd)


def place(src: Path, dest_dir: Path, name: str) -> Path:
    """Install the file ``src`` as ``dest_dir/name`` with mode 0755."""
    dest = dest_dir / name
    _run(["install", "-d", str(dest_dir)], target=dest_dir)
    _run(["install", "-m", "755", str(src), str(dest)], target=dest_dir)
    return dest


def extract_member(archive: Path, member: str, out_dir: Path) -> Path:
    """Copy ONE named regular-file member out; never trusts any other path in the archive."""
    with tarfile.open(archive) as tar:
        try:
            info = tar.getmember(member)
        except KeyError:
            raise ToolchainError(f"{archive.name}: member {member!r} not found") from None
        source = tar.extractfile(info) if info.isfile() else None
        if source is None:
            raise ToolchainError(f"{archive.name}: member {member!r} is not a regular file")
        target = out_dir / Path(member).name
        with source, target.open("wb") as out:
            shutil.copyfileobj(source, out)
        return target


def install_root(prefix: Path) -> Path:
    """The ``--prefix`` for npm/make: parent of a ``bin`` prefix, else the prefix itself."""
    return prefix.parent if prefix.name == "bin" else prefix


def _install_npm(tool_name: str, tarball: Path, prefix: Path, work: Path) -> None:
    root = install_root(prefix)
    # Name the verified file by its real package filename so npm treats it as a local tarball.
    local = work / f"{tool_name}.tgz"
    shutil.copyfile(tarball, local)
    _run(
        ["npm", "install", "-g", "--no-fund", "--no-audit", "--prefix", str(root), str(local)],
        target=root,
    )


def _install_git(
    tool: dict, tarball: Path, prefix: Path, work: Path, sleep: Sleeper = time.sleep
) -> None:
    root = install_root(prefix)
    deps = tool.get("apt_build_deps", [])
    if deps and shutil.which("apt-get"):
        env = {"DEBIAN_FRONTEND": "noninteractive", **os.environ}
        sudo = [] if os.geteuid() == 0 else ["sudo", "-E"]
        drop_microsoft_apt_source(sudo=sudo)
        apt_with_retry([*sudo, "apt-get", "update", "-qq"], env=env, sleep=sleep)
        apt_with_retry([*sudo, "apt-get", "install", "-y", "-qq", *deps], env=env, sleep=sleep)
    with tarfile.open(tarball) as tar:
        try:
            tar.extractall(work, filter="data")
        except TypeError:
            raise ToolchainError(
                "git source build needs Python >= 3.11.4 (tarfile extraction filters)"
            ) from None
    src = work / f"git-{tool['version']}"
    jobs = os.environ.get("TOOLCHAIN_MAKE_JOBS") or str(os.cpu_count() or 2)
    # git >= 2.55 builds a Rust component by default; NO_RUST keeps the build to gcc + make.
    flags = [f"prefix={root}", "NO_TCLTK=1", "NO_RUST=YesPlease"]
    subprocess.run(["make", "-C", str(src), f"-j{jobs}", *flags, "all"], check=True)
    _run(["make", "-C", str(src), *flags, "install"], target=root)


def version_in(text: str, version: str) -> bool:
    """True when ``version`` appears as a whole dotted version ("1.3.4" is not in "1.3.40")."""
    return re.search(rf"(?<![\d.]){re.escape(version)}(?!\d|\.\d)", text) is not None


def check_version(name: str, tool: dict, prefix: Path) -> str:
    """Run the tool's ``version_cmd`` from ``prefix`` and require the pinned version in it."""
    cmd = list(tool["version_cmd"])
    env = {
        **os.environ,
        "PATH": f"{prefix}{os.pathsep}{install_root(prefix) / 'bin'}"
        f"{os.pathsep}{os.environ.get('PATH', '')}",
    }
    # From the install directory, never the caller's cwd: a `bd` started inside a hive checkout
    # reads that hive's .beads (bh-2jtgy2); `bd version` does not open the store, but nothing
    # here should depend on that.
    done = subprocess.run(cmd, capture_output=True, text=True, env=env, check=False, cwd=prefix)
    out = (done.stdout + done.stderr).strip()
    if not version_in(out, tool["version"]):
        raise ToolchainError(
            f"{name}: expected version {tool['version']} from `{' '.join(cmd)}`, got {out[:120]!r}"
        )
    return out.splitlines()[0]


def install_tool(
    name: str,
    tool: dict,
    arch: str,
    prefix: Path,
    work: Path,
    fetch: Fetcher,
    *,
    version_check: bool = True,
    sleep: Sleeper = time.sleep,
    download_attempts: int = DOWNLOAD_ATTEMPTS,
) -> str:
    entry = platform_entry(name, tool, arch)
    prefix = tool_prefix(tool, prefix)
    artifact = work / f"{name}.download"
    what = f"{name} {tool['version']}"
    for attempt in range(1, download_attempts + 1):
        artifact.unlink(missing_ok=True)  # never reuse a bad or partial file
        try:
            fetch(entry["url"], artifact)
            # The pinned digest is checked on EVERY attempt, BEFORE any extract or install.
            verify_digest(artifact, entry, what)
            break
        except DigestMismatch as exc:
            artifact.unlink(missing_ok=True)
            if attempt == download_attempts:
                raise
            delay = backoff_seconds(attempt)
            print(
                f"install-toolchain: {exc}; re-downloading, retry {attempt}/"
                f"{download_attempts - 1} in {delay:g}s",
                file=sys.stderr,
            )
            sleep(delay)
    kind = tool["kind"]
    if kind == "archive":
        for member in entry["extract"]:
            place(extract_member(artifact, member, work), prefix, Path(member).name)
    elif kind == "binary":
        place(artifact, prefix, entry["install_as"])
    elif kind == "npm":
        _install_npm(name, artifact, prefix, work)
    elif kind == "git-source":
        _install_git(tool, artifact, prefix, work, sleep)
    else:
        raise ToolchainError(f"{name}: unknown kind {kind!r}")
    return check_version(name, tool, prefix) if version_check else tool["version"]


def install(
    manifest: dict,
    names: Sequence[str],
    arch: str,
    prefix: Path,
    fetch: Fetcher = http_fetch,
    *,
    version_check: bool = True,
    sleep: Sleeper = time.sleep,
) -> list[str]:
    """Install each tool; returns one report line per tool. Raises on the first failure."""
    report: list[str] = []
    for name in names:
        tool = manifest["tools"][name]
        with tempfile.TemporaryDirectory(prefix="install-toolchain-") as tmp:
            reported = install_tool(
                name, tool, arch, prefix, Path(tmp), fetch, version_check=version_check, sleep=sleep
            )
        report.append(f"{name} {tool['version']}: {reported}")
    return report


def main(argv: Sequence[str] | None = None, *, sleep: Sleeper = time.sleep) -> int:
    parser = argparse.ArgumentParser(
        description="Install the pinned toolchain.", prog="install_toolchain"
    )
    parser.add_argument("--prefix", type=Path, default=DEFAULT_PREFIX)
    parser.add_argument("--tool", action="append", default=[], metavar="NAME")
    parser.add_argument("--all", action="store_true", dest="every")
    parser.add_argument("--manifest", type=Path, default=DEFAULT_MANIFEST)
    parser.add_argument("--arch", choices=ARCHES)
    parser.add_argument("--no-version-check", action="store_true")
    parser.add_argument("--list", action="store_true")
    args = parser.parse_args(argv)
    try:
        manifest = load_manifest(args.manifest)
        arch = args.arch or detect_arch()
        names = select_tools(manifest, args.tool, args.every)
        if args.list:
            for name in names:
                print(f"{name} {manifest['tools'][name]['version']} (linux-{arch})")
            return 0
        for line in install(
            manifest,
            names,
            arch,
            args.prefix.resolve(),
            http_fetch,
            version_check=not args.no_version_check,
            sleep=sleep,
        ):
            print(line)
    except (ToolchainError, subprocess.CalledProcessError, OSError) as exc:
        print(f"install-toolchain: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
