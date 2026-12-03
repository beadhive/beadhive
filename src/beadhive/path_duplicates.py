"""Detect more than one ``bh`` on PATH and say which wins (bh-ej1845).

ADR A12 (docs/design/rust-front-end-python-payload-adr.md) makes the PyPI wheel the primary
binary channel: inside a uv tool env the wheel's ``bh`` is the Rust front door on the three
platform-wheel targets and the Python console script everywhere else. Standalone archives and
Homebrew put the shim elsewhere. A host can carry several of these at once, and PATH order alone
decides which one runs, so ``bh setup check`` and ``bh doctor`` surface it.

The core, :func:`detect`, is PURE over an ordered candidate list plus injected :class:`Probes`.
Nothing here reads the real PATH or the real home directory unless the caller asks for the
:func:`real_probes` / :func:`path_candidates` conveniences, so tests plant fake files in tmp dirs.
"""

from __future__ import annotations

import os
import subprocess
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path, PurePath

#: Channels, in the A12 vocabulary. The first two are the expected primary channel.
WHEEL_RUST = "wheel-rust"  # uv tool env, ELF/Mach-O: a platform wheel's Rust `bh`
WHEEL_PYTHON = "wheel-python"  # uv tool env, script: the pure wheel's Python `bh`
STANDALONE_SHIM = "standalone-shim"  # a native binary outside any tool env (archive)
HOMEBREW_SHIM = "homebrew-shim"  # a native binary under a Homebrew prefix/Cellar
OTHER = "other"  # pipx, pip, a stray script, or anything unrecognised

EXPECTED_CHANNELS = frozenset({WHEEL_RUST, WHEEL_PYTHON})

_LABEL = {
    WHEEL_RUST: "the wheel's Rust bh (uv tool env)",
    WHEEL_PYTHON: "the wheel's Python bh (uv tool env)",
    STANDALONE_SHIM: "a standalone shim binary",
    HOMEBREW_SHIM: "the Homebrew shim",
    OTHER: "another bh",
}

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
    #: First line of ``--version``, or None when it cannot be read.
    version: Callable[[Path], str | None]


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


def classify(resolved: Path, kind: str) -> str:
    """Channel of a candidate from where it really lives and what it is. Pure."""
    parts = _parts(resolved)
    in_uv_tool = any(
        parts[i : i + 2] == ("tools", "beadhive") and "bin" in parts[i + 2 : i + 4]
        for i in range(len(parts))
    )
    if in_uv_tool:
        return WHEEL_RUST if kind == KIND_BINARY else WHEEL_PYTHON
    if kind == KIND_BINARY:
        if "Cellar" in parts or "homebrew" in parts or "Homebrew" in parts or "linuxbrew" in parts:
            return HOMEBREW_SHIM
        return STANDALONE_SHIM
    return OTHER


def _fix_for(c: Candidate) -> str:
    if c.channel in EXPECTED_CHANNELS:
        return "uv tool uninstall beadhive"
    if c.channel == HOMEBREW_SHIM:
        return "brew uninstall beadhive"
    if c.channel == STANDALONE_SHIM:
        return f"rm {c.path}"
    if "pipx" in _parts(Path(c.identity)):
        return "pipx uninstall beadhive"
    return f"remove {c.path} (or move its directory after the one you keep on PATH)"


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
    seen: dict[str, Candidate] = {}
    for p in paths:
        ident = probes.identity(p)
        if ident in seen:
            continue
        kind = probes.kind(p)
        seen[ident] = Candidate(
            path=p,
            identity=ident,
            kind=kind,
            channel=classify(Path(ident), kind),
            version=probes.version(p),
        )
    cands = list(seen.values())
    report = Report(candidates=cands)
    if len(cands) < 2:
        return report

    win, rest = cands[0], cands[1:]
    versions = {t for c in cands if (t := _vtok(c.version))}
    stale = len(versions) > 1
    unexpected = win.channel not in EXPECTED_CHANNELS
    report.warn = unexpected or stale

    lines = [
        f"{len(cands)} `bh` binaries are on PATH; {win.path} wins "
        f"({_LABEL[win.channel]}{', ' + win.version if win.version else ''})."
    ]
    for c in rest:
        lines.append(
            f"shadowed: {c.path} ({_LABEL[c.channel]}{', ' + c.version if c.version else ''})"
        )
    if unexpected:
        lines.append(
            "the expected `bh` is the wheel's, in the uv tool env (`uv tool install beadhive`); "
            "a different one wins"
        )
    if stale:
        lines.append("the copies report different versions, so one of them is stale")
    report.message = "; ".join(lines)

    # Say how to remove the ones you do NOT want: if the wheel is present and the winner is not
    # it, drop the winner; otherwise drop every shadowed copy.
    wheel = next((c for c in cands if c.channel in EXPECTED_CHANNELS), None)
    drop = [win] if unexpected and wheel is not None else rest
    report.fixes = [f"{c.path}: {_fix_for(c)}" for c in drop]
    return report


# ---- real-world conveniences (not used by the pure tests) ---------------------------------


def path_candidates(path_env: str, name: str = "bh") -> list[Path]:
    """Executable files called *name* along *path_env*, in order. Pass the PATH explicitly."""
    out: list[Path] = []
    for d in path_env.split(os.pathsep):
        if not d:
            continue
        p = Path(d) / name
        if p.is_file() and os.access(p, os.X_OK):
            out.append(p)
    return out


def _identity(p: Path) -> str:
    return str(p.resolve())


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


def _version(p: Path) -> str | None:
    try:
        res = subprocess.run(
            [str(p), "--version"], check=False, capture_output=True, text=True, timeout=10
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    out = (res.stdout or res.stderr or "").strip()
    return out.splitlines()[0] if out else None


def real_probes() -> Probes:
    return Probes(identity=_identity, kind=_kind, version=_version)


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
