"""Detect more than one ``bh`` on PATH and say which wins (bh-ej1845).

The native routes (standalone archive, Homebrew) are primary. A uv tool env, where the wheel's
``bh`` is the Rust front door on the three platform-wheel targets and the Python console script
everywhere else, is no longer the path forward (bh-xl9udo, superseding ADR A12 on this point). A
host can carry several of these at once, and PATH order alone decides which one runs, so
``bh setup check`` and ``bh doctor`` surface it.

The core, :func:`detect`, is PURE over an ordered candidate list plus injected :class:`Probes`.
Nothing here reads the real PATH or the real home directory unless the caller asks for the
:func:`real_probes` / :func:`path_candidates` conveniences, so tests plant fake files in tmp dirs.
"""

from __future__ import annotations

import os
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path, PurePath

#: Channels, in the A12 vocabulary. The two shim channels are the expected ones.
WHEEL_RUST = "wheel-rust"  # uv tool env, ELF/Mach-O: a platform wheel's Rust `bh`
WHEEL_PYTHON = "wheel-python"  # uv tool env, script: the pure wheel's Python `bh`
STANDALONE_SHIM = "standalone-shim"  # a native binary outside any tool env (archive)
HOMEBREW_SHIM = "homebrew-shim"  # a native binary under a Homebrew prefix/Cellar
PYTHON_PACKAGE = "python-package"  # a pipx or pip environment's platform-wheel or script `bh`
OTHER = "other"  # a stray script, or anything unrecognised

WHEEL_CHANNELS = frozenset({WHEEL_RUST, WHEEL_PYTHON})
EXPECTED_CHANNELS = frozenset({STANDALONE_SHIM, HOMEBREW_SHIM})

_LABEL = {
    WHEEL_RUST: "the wheel's Rust bh (uv tool env)",
    WHEEL_PYTHON: "the wheel's Python bh (uv tool env)",
    STANDALONE_SHIM: "a standalone shim binary",
    HOMEBREW_SHIM: "the Homebrew shim",
    PYTHON_PACKAGE: "a pipx or pip install",
    OTHER: "another bh",
}

#: Said before any uninstall command: removing a copy a host still runs breaks the host.
HOST_CAVEAT = (
    "first: NEVER `uv tool uninstall` on a host that adopted the release pointer "
    "(`ls -l ~/.local/bin/bh*` shows links into .beadhive): uv deletes those links. "
    "Elsewhere do not uninstall while a daemon, frame or beadhive unit, drop-in or link still "
    "depends on that copy (`grep -rn 'uv/tools/beadhive' /etc/systemd/system "
    "~/.config/systemd/user`; macOS: ~/Library/LaunchAgents), "
    "or while you need the github or xtdb extra or a --with plugin package"
)

_NATIVE_MAGIC = (
    b"\x7fELF",
    b"\xfe\xed\xfa\xce",
    b"\xfe\xed\xfa\xcf",
    b"\xce\xfa\xed\xfe",
    b"\xcf\xfa\xed\xfe",
    b"\xca\xfe\xba\xbe",
)

KIND_BINARY = "binary"
KIND_SCRIPT = "script"
KIND_UNKNOWN = "unknown"


@dataclass(frozen=True)
class Probes:
    """The injected facts about one candidate. Every probe takes the PATH entry as found."""

    #: A stable identity: two entries with the same identity are one file (symlink or copy path).
    identity: Callable[[Path], str]
    #: ``binary`` (ELF/Mach-O), ``script`` (shebang) or ``unknown``.
    kind: Callable[[Path], str]
    #: Whether the resolved file lives in a uv tool env (its env root holds ``uv-receipt.toml``).
    tool_env: Callable[[Path], bool]
    #: The installed version for a candidate of the given channel, or None. It must never execute
    #: a native ``bh``: a cold shim would run a first-run payload install (bh-ej1845 review D2).
    version: Callable[[Path, str], str | None]
    #: Whether a pipx or pip environment owns the resolved file.
    package_env: Callable[[Path], bool] = lambda _p: False


@dataclass(frozen=True)
class Candidate:
    path: Path
    identity: str
    kind: str
    channel: str
    version: str | None


@dataclass
class Report:
    """The verdict. ``candidates`` is in PATH order, one per distinct file; ``winner`` is first."""

    candidates: list[Candidate] = field(default_factory=list)
    warn: bool = False
    message: str = ""
    fixes: list[str] = field(default_factory=list)

    @property
    def duplicate(self) -> bool:
        return len(self.candidates) > 1

    @property
    def winner(self) -> Candidate | None:
        return self.candidates[0] if self.candidates else None

    def as_dict(self) -> dict:
        return {
            "duplicate": self.duplicate,
            "warn": self.warn,
            "winner": str(self.winner.path) if self.winner else None,
            "candidates": [
                {
                    "path": str(c.path),
                    "channel": c.channel,
                    "kind": c.kind,
                    "version": c.version,
                }
                for c in self.candidates
            ],
            "message": self.message,
            "fixes": list(self.fixes),
        }


def _parts(path: Path) -> tuple[str, ...]:
    return PurePath(str(path)).parts


def classify(resolved: Path, kind: str, in_tool_env: bool, in_package_env: bool = False) -> str:
    """Channel of a candidate from where it really lives and what it is. Pure."""
    if in_tool_env:
        return WHEEL_RUST if kind == KIND_BINARY else WHEEL_PYTHON
    if in_package_env:
        return PYTHON_PACKAGE
    if kind == KIND_BINARY:
        parts = _parts(resolved)
        if any(x in parts for x in ("Cellar", "homebrew", "Homebrew", "linuxbrew")):
            return HOMEBREW_SHIM
        return STANDALONE_SHIM
    return OTHER


def _fix_for(c: Candidate) -> str:
    if c.channel in WHEEL_CHANNELS:
        # `uv tool uninstall` acts on uv's default tool dir; a copy in another tool dir needs
        # UV_TOOL_DIR pointed at its parent (the env root is `<tool dir>/beadhive`).
        env_root = Path(c.identity).parent.parent
        return f"UV_TOOL_DIR={env_root.parent} uv tool uninstall beadhive"
    if _parts(Path(c.identity))[:3] == ("/", "nix", "store"):
        return f"`nix profile remove` the entry that provides {c.path} (see `nix profile list`)"
    if c.channel == HOMEBREW_SHIM:
        return "brew uninstall beadhive"
    if c.channel == STANDALONE_SHIM:
        return f"rm {c.path}"
    if "pipx" in _parts(Path(c.identity)):
        return "pipx uninstall beadhive"
    if c.channel == PYTHON_PACKAGE:
        # A venv has its own python beside `bh`; a `pip --user` or system install does not.
        bin_dir = Path(c.identity).parent
        venv = (bin_dir.parent / "pyvenv.cfg").is_file()
        python = bin_dir / "python" if venv else "python3"
        return f"{python} -m pip uninstall beadhive"
    return f"remove {c.path} (or move its directory after the one you keep on PATH)"


def _vkey(version: str) -> tuple:
    """Sort key for dotted versions: numeric parts compare as numbers, others as text."""
    return tuple((0, int(x), "") if x.isdigit() else (1, 0, x) for x in version.split("."))


def _vtok(version: str | None) -> str | None:
    """The version number out of a ``bh 0.43.0``-style line, or None."""
    if not version:
        return None
    for tok in version.replace(",", " ").split():
        if tok[:1].isdigit():
            return tok
    return None


def detect(paths: Iterable[Path], probes: Probes) -> Report:
    """Classify the ordered PATH candidates and decide whether to warn. Pure over *probes*."""
    seen: dict[str, tuple[Path, str, str]] = {}
    for p in paths:
        ident = probes.identity(p)
        if ident in seen:
            continue
        kind = probes.kind(p)
        resolved = Path(ident)
        channel = classify(resolved, kind, probes.tool_env(resolved), probes.package_env(resolved))
        seen[ident] = (p, kind, channel)
    if len(seen) < 2:
        # Nothing to compare: do not probe versions at all.
        return Report(candidates=[Candidate(p, i, k, ch, None) for i, (p, k, ch) in seen.items()])
    cands = [Candidate(p, i, k, ch, probes.version(p, ch)) for i, (p, k, ch) in seen.items()]
    report = Report(candidates=cands)
    win, rest = cands[0], cands[1:]
    versions = {t for c in cands if (t := _vtok(c.version))}
    stale = len(versions) > 1
    unexpected = win.channel not in EXPECTED_CHANNELS
    report.warn = unexpected or stale

    lines = [
        f"{len(cands)} `bh` binaries are on PATH; {win.path} wins "
        f"({_LABEL[win.channel]}{', ' + win.version if win.version else ''})"
    ]
    for c in rest:
        lines.append(
            f"shadowed: {c.path} ({_LABEL[c.channel]}{', ' + c.version if c.version else ''})"
        )
    if unexpected:
        lines.append(
            "the expected `bh` is a native one (installer, Homebrew, cargo binstall or the Nix "
            "flake); a different one wins, and uv tool / pipx / pip installs should be removed"
        )
    if stale:
        lines.append("the copies report different versions, so one of them is stale")
    report.message = "; ".join(lines)

    # Say how to remove the copies you do NOT want: every non-native copy when a native one is
    # present, else every shadowed copy.
    drop = [c for c in cands if c.channel not in EXPECTED_CHANNELS]
    if not any(c.channel in EXPECTED_CHANNELS for c in cands) or not drop:
        drop = rest
    report.fixes = [f"{c.path}: {_fix_for(c)}" for c in drop]
    if any("uninstall" in f and "brew uninstall" not in f for f in report.fixes):
        report.fixes.insert(0, HOST_CAVEAT)
    return report


# ---- real-world conveniences (not used by the pure tests) ---------------------------------


def path_candidates(path_env: str, name: str = "bh") -> list[Path]:
    """Executable files called *name* along *path_env*, in order. Pass the PATH explicitly.

    An unreadable directory or entry is skipped, never raised: this runs inside diagnostics.
    """
    out: list[Path] = []
    for d in path_env.split(os.pathsep):
        if not d:
            continue
        p = Path(d) / name
        try:
            ok = p.is_file() and os.access(p, os.X_OK)
        except OSError:
            continue
        if ok:
            out.append(p)
    return out


def _identity(p: Path) -> str:
    try:
        return str(p.resolve())
    except OSError:
        return str(p)


def _kind(p: Path) -> str:
    try:
        with p.open("rb") as fh:
            head = fh.read(4)
    except OSError:
        return KIND_UNKNOWN
    if head in _NATIVE_MAGIC:
        return KIND_BINARY
    if head[:2] == b"#!":
        return KIND_SCRIPT
    return KIND_UNKNOWN


def _tool_env(resolved: Path) -> bool:
    """A uv tool env root (two levels above ``bin/bh``) holds ``uv-receipt.toml``."""
    try:
        return (resolved.parent.parent / "uv-receipt.toml").is_file()
    except OSError:
        return False


def _package_env(resolved: Path) -> bool:
    """A pipx venv, or an environment whose beadhive dist-info RECORD installed this `bin/bh`.

    A release-pointer release, a payload environment and a Nix store path are wheels installed by
    a native route, so they are not one.
    """
    env = resolved.parent.parent
    try:
        if str(env).startswith("/nix/store/") or (env / ".bh-release").is_file():
            return False
        if (env / ".bh-stamp").is_file():
            return False
        if (env / "pipx_metadata.json").is_file():
            return True
        line = f"../../../{resolved.parent.name}/{resolved.name},"
        records = env.glob("lib/python*/site-packages/beadhive-*.dist-info/RECORD")
        return any(
            row.startswith(line)
            for record in records
            for row in record.read_text(errors="replace").splitlines()
        )
    except OSError:
        return False


def _version(resolved_or_path: Path, channel: str) -> str | None:
    """Read the version WITHOUT executing anything (a cold shim would install a payload)."""
    try:
        resolved = resolved_or_path.resolve()
        if channel == HOMEBREW_SHIM:
            parts = resolved.parts
            if "Cellar" in parts:
                i = parts.index("Cellar")
                return parts[i + 2] if len(parts) > i + 2 else None
            return None
        if channel in WHEEL_CHANNELS or channel == PYTHON_PACKAGE:
            env = resolved.parent.parent
            found = [
                di.name[len("beadhive-") : -len(".dist-info")]
                for di in env.glob("lib/python*/site-packages/beadhive-*.dist-info")
            ]
            return max(found, key=_vkey) if found else None
    except OSError:
        return None
    return None


def real_probes() -> Probes:
    return Probes(
        identity=_identity,
        kind=_kind,
        tool_env=_tool_env,
        version=_version,
        package_env=_package_env,
    )


def detect_on_path(path_env: str | None = None, probes: Probes | None = None) -> Report:
    """Detect against the process PATH (or *path_env*) with real probes unless injected."""
    env = os.environ.get("PATH", "") if path_env is None else path_env
    return detect(path_candidates(env), probes or real_probes())


def render_lines(report: Report) -> list[str]:
    """Human lines for setup check / doctor; empty when there is nothing to say."""
    if not report.duplicate:
        return []
    mark = "⚠" if report.warn else "note:"
    lines = [f"{mark} duplicate bh on PATH — {report.message}"]
    lines += [f"    fix: {f}" for f in report.fixes]
    return lines
