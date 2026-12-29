"""ws setup — post-installation dependency gate.

Probes for the tools ws delegates to (git-workspace, gh, bd, dolt, plus the
container runtime matching ``dolt.backend`` — colima/docker/podman, none for
backends that need no runtime), records the result in ~/.ws/setup-state.json
on success, and surfaces the gate
check that ``_root`` in cli.py uses to guard every verb except
setup / config / doctor / --version / --help.

Cache schema (``~/.ws/setup-state.json``)::

    {
      "setup": true,
      "checked_at": "<iso8601>",
      "os": "<Darwin|Linux|…>",
      "backend": "<dolt|jsonl>",
      "image": {"tag": "<str>", "target": "<str>", "build_sha": "<str>"},   # in-image only
      "tools": {
        "<name>": {"found": <bool>, "version": "<str | null>"}
      }
    }

The OS + backend tag lets later OS/backend variants extend the probe table
without changing the gate contract.

Inside a Beadhive image the components are already known: the build writes
``/etc/beadhive/image-manifest.json`` naming every component, its version, and the
image tag + build SHA that validated them together.  ``run_check`` prefers that
manifest over live probing, so the in-container gate is instant and reports the
*validated* set rather than whatever happens to be on PATH.  With no manifest —
every non-container host — the probe path below runs exactly as before.
"""

from __future__ import annotations

import json
import platform
import re
import shutil
import subprocess
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import typer

from . import bd_version, config, deps, dolt_health, jsonout, path_duplicates, store_locator
from .run import run

# ---- probe table ---------------------------------------------------------------

# DERIVED, not declared (bh-hsus.3). `deps.DEPS` is the ONE table these two views project
# from; editing a row there is what changes what `bh setup check` probes. Both keep their
# historical ``(name, which_binary, version_cmd)`` shape and their historical ORDER, because
# `bh setup check` prints in table order and callers unpack the triple.
#
# ``which_binary`` is the basename looked up via ``shutil.which``; ``version_cmd`` is the argv
# list used to get a version string (best-effort). The two genuinely differ — git-workspace's
# binary is ``git-workspace`` but its version comes from ``git workspace --version``.


def probe_row(dep: deps.Dep) -> tuple[str, str, list[str]]:
    """One dep as the ``(name, which_binary, version_cmd)`` triple this module has always used —
    the argv `probe_one` takes, so any caller needing an ad-hoc probe looks the ROW up instead of
    re-typing it (see `doctor._bd_dolt_fix_warnings`)."""
    return (dep.name, dep.binary, list(dep.version_cmd))


#: Required unconditionally: ``[d for d in deps.DEPS if d.required == "always"]``.
PROBE_TABLE: list[tuple[str, str, list[str]]] = [probe_row(d) for d in deps.always_required()]

# The container runtime is NOT universal — it follows ``dolt.backend`` in config, which is the
# ``store-runtime`` group's selector. colima is a macOS affordance (VM to get a docker daemon);
# a Linux seat uses native docker, and a seat that never hosts the dolt sql-server (sync over
# git+ssh) sets ``backend: none`` and needs no runtime at all. Keyed by the selector VALUE,
# which for this group is the dep name.
RUNTIME_PROBES: dict[str, tuple[str, str, list[str]]] = {
    d.name: probe_row(d) for d in deps.group_members("store-runtime")
}


# ---- bd/dolt version floor (bh-gnqc) -------------------------------------------

# Which tagged bd releases embed a dolt WITHOUT the #4770 fix, which landed in dolt v2.2.0
# (2026-07-15). Verified from go.mod at each tag, not from release notes (bh-zl3br, 2026-11-28,
# repeating bh-bmsg's method for the 1.1 line):
#   v1.1.0, v1.1.1, v1.1.2, v1.2.2   pin 1bf533220ab0, 168 commits behind dolt v2.2.0
#   v1.2.0, v1.2.1, v1.3.0           pin a6690826d767, which IS dolt v2.2.0
#   v1.3.1 through v1.3.4            pin 796d07497741, 159 commits ahead of it
# The last release of the unbroken affected line:
BD_LAST_RELEASE_WITHOUT_DOLT_FIX = (1, 1, 2)
# And the affected ones after it: v1.2.2 is upstream's recovery release, the v1.1.2 code under a
# higher number. Any release not listed is presumed fixed.
BD_LATER_RELEASES_WITHOUT_DOLT_FIX = frozenset({(1, 2, 2)})
DOLT_FIX_VERSION = "2.2.0"
# The Dolt version Beadhive supports and recommends, and so the only one a message may tell a
# user to run. Mirrors the toolchain pin in `flake.nix`; tests/test_flake_toolchain.py fails on
# drift. `DOLT_FIX_VERSION` above only says where the fix landed: it is not a floor to install from.
SUPPORTED_DOLT_VERSION = "2.7.7"
# The previous pin, still accepted but best effort since bh-e11pm (docs/DOLT.md): never offered
# as a version to install.
BEST_EFFORT_DOLT_VERSION = "2.3.5"


def _bd_release_tuple(version_line: str | None) -> tuple[int, ...] | None:
    """The ``(major, minor, patch)`` of a TAGGED bd release, or ``None`` when the version is
    not a plain tag — a HEAD build, a dev build, or unparseable.

    ``None`` deliberately means "cannot judge", never "bad". The one parsing rule lives in
    :func:`beadhive.bd_version.tagged_release` (shared with :mod:`beadhive.bd_floor`; bh-1drz,
    bh-5traf), so the two callers cannot drift. A between-tags build may well carry the fix and
    its version string cannot say either way, so treating unparseable as suspect would warn
    without evidence. That is a reason to stay silent about one, not to recommend one."""
    return bd_version.tagged_release(version_line)


def version_advice(name: str) -> str:
    """Which version to install, for a tool bh tells the user to install by hand — ``""`` for
    a tool it states no version for (bh-zl3br)."""
    if name == "bd":
        return bd_version.RELEASED_BD_ADVICE
    if name == "dolt":
        return f"Dolt {SUPPORTED_DOLT_VERSION}, the supported version"
    return ""


def dolt_fix_advisory(bd_version: str | None) -> str | None:
    """A one-paragraph warning when `bd_version` is a tagged release whose EMBEDDED dolt
    predates the #4770 fix — else ``None``.

    Why this exists (bh-gnqc): dolt is statically compiled into bd, so the dolt version is
    frozen at bd build time and is NOT visible from ``bd version``. On an affected build
    ``bd dolt pull`` can hang INDEFINITELY on a large store (measured: 170s then killed, vs
    3.2s on a fixed build) — and bh's multi-host sync runs exactly that. Nothing else in bh
    states a bd version requirement, so without this an operator meets the bug as an
    unexplained hang.

    Advisory, never blocking: the hang needs a large store to bite, so a small or new hive may
    never see it, and hard-failing setup over a probabilistic issue would be worse than the
    issue. Server mode is offered as the second escape because it moves the dolt version out
    of bd entirely — the engine that does the transport is then the one the operator runs. It
    does not lift the claim floor (`bd_floor`), which every affected release is below, so the
    message says that too."""
    release = _bd_release_tuple(bd_version)
    if release is None or (
        release > BD_LAST_RELEASE_WITHOUT_DOLT_FIX
        and release not in BD_LATER_RELEASES_WITHOUT_DOLT_FIX
    ):
        return None
    shown = ".".join(str(n) for n in release)
    return (
        f"⚠ bd {shown} embeds dolt < {DOLT_FIX_VERSION} — `bd dolt pull` can hang indefinitely\n"
        f"    on a large store (upstream beads#4770). {config.BINARY_ALIAS}'s multi-host sync "
        f"runs that pull.\n"
        f"    dolt is compiled into bd, so upgrading the standalone dolt CLI does NOT help.\n"
        f"    Escapes: upgrade to {version_advice('bd')}. The pinned toolchain "
        f"includes\n"
        f"    one (`{config.BINARY_ALIAS} setup toolchain`, needs nix); an already installed "
        f"toolchain does not\n"
        f"    move by itself (docs/UPGRADING.md). Upgrading bd can migrate a store's schema, so "
        f"first push\n"
        f"    and back up with your current bd, and read bd's 1.3.0 upgrade notes. Or run bd "
        f"against an\n"
        f"    external dolt sql-server running Dolt {SUPPORTED_DOLT_VERSION} (`bd init --server`), "
        f"which takes\n"
        f"    the dolt version out of bd's release cadence entirely. That escape does not let an "
        f"older bd\n"
        f"    claim beads.\n"
        f"    Beadhive supports Dolt {SUPPORTED_DOLT_VERSION}, the version its toolchain pins, "
        f"and recommends it.\n"
        f"    It was qualified on x86_64 Linux only: on arm64 Linux and on macOS on Apple "
        f"silicon the\n"
        f"    toolchain installs {SUPPORTED_DOLT_VERSION}, but nothing was run there.\n"
        f"    Dolt {BEST_EFFORT_DOLT_VERSION}, the previous pin, is best effort: bh still "
        f"accepts it, but it is no\n"
        f"    longer the version Beadhive is qualified on. Other versions are not supported. "
        f"Do not use\n"
        f"    Dolt 2.4.0 through 2.4.2."
    )


# ---- supported-version advisories (bh-66ul27) -----------------------------------
# Warnings only, never a gate: they add entries to `advisories[]` and change neither `satisfied`
# nor the exit code. The ranges are the existing ones: `bd_version.MIN_ATOMIC_CLAIM_BD` for bd,
# and the exact Dolt versions of docs/DOLT.md for dolt. A missing tool is left to the
# missing-tool report.

_BARE_VERSION = re.compile(r"\d+\.\d+\.\d+\S*")
_DOLT_VERSION_LINE = re.compile(r"^dolt version (\d+\.\d+\.\d+\S*)\s*$")


def _unchecked_version(name: str, command: str, line: str | None) -> dict[str, str]:
    seen = f"printed {line[:80]!r}" if line else "gave no output"
    return {
        "id": f"{name}-version-unknown",
        "message": (
            f"⚠ could not check the {name} version: `{command}` {seen}, which does not name a "
            "released version."
        ),
    }


def _bd_version_advisory(line: str | None) -> dict[str, str] | None:
    release = _bd_release_tuple(line)
    if release is None:
        return _unchecked_version("bd", "bd --version", line)
    if release >= bd_version.MIN_ATOMIC_CLAIM_BD:
        return None
    shown = ".".join(str(n) for n in release)
    floor = ".".join(str(n) for n in bd_version.MIN_ATOMIC_CLAIM_BD)
    return {
        "id": "bd-below-floor",
        "message": (
            f"⚠ bd {shown} is below the floor: bh supports bd {floor} or newer and refuses to "
            f"claim beads on an older one. Upgrade to {version_advice('bd')}. Upgrading bd can "
            "migrate a store's schema (one way): push and back up first (docs/UPGRADING.md)."
        ),
    }


def _dolt_version_advisory(line: str | None) -> dict[str, str] | None:
    match = _DOLT_VERSION_LINE.match(line or "")
    if match is None:
        return _unchecked_version("dolt", "dolt version", line)
    found = match.group(1)
    if found == SUPPORTED_DOLT_VERSION:
        return None
    if found == BEST_EFFORT_DOLT_VERSION:
        return {
            "id": "dolt-best-effort",
            "message": (
                f"note: dolt {found} is best effort: bh still accepts it, but Beadhive is "
                f"qualified on Dolt {SUPPORTED_DOLT_VERSION}. An HQ server stays on {found} "
                "for now (docs/DOLT.md)."
            ),
        }
    return {
        "id": "dolt-unsupported",
        "message": (
            f"⚠ dolt {found} is not a supported Dolt version: Beadhive supports Dolt "
            f"{SUPPORTED_DOLT_VERSION} (docs/DOLT.md)."
        ),
    }


def version_advisories(
    tools: dict[str, dict[str, Any]], *, from_manifest: bool = False
) -> list[dict[str, str]]:
    """The bd and dolt version warnings for *tools* (``probe_tools``' shape).

    An image manifest records bare versions (``1.3.4``), a probe the tool's own first line
    (``bd version 1.3.4``); *from_manifest* reads the former as the latter."""
    advisories = []
    # A mapping, not pairs: a literal sequence starting with "bd" reads as raw bd argv
    # (tests/test_bd_cli_boundary.py).
    judges = {"bd": _bd_version_advisory, "dolt": _dolt_version_advisory}
    for name, judge in judges.items():
        tool = tools.get(name)
        if not tool or not tool.get("found"):
            continue
        line = tool.get("version")
        if from_manifest and line and _BARE_VERSION.fullmatch(line):
            line = f"{name} version {line}"
        if (advisory := judge(line)) is not None:
            advisories.append(advisory)
    return advisories


# ---- dolt server liveness (bh-areg.3) -------------------------------------------

# "Nothing in bh knows a store engine can be DOWN" — embedded mode has no liveness question at
# all (in-process engine); mode (a) — bd's shared `dolt sql-server` — can be down, wedged, or on
# the wrong port. Advisory only, copying `dolt_fix_advisory`'s shape exactly (informs without
# blocking): `setup check` probes for BINARIES, not a moving operational fact, so a down server
# must never fail the gate the way a missing tool does. Silent (returns None) when the current
# directory isn't inside a bd-managed hive, or that hive is embedded — an unmigrated hive (the
# common case today) sees byte-identical `setup check` output (bh-areg.3's own acceptance bar).


def dolt_server_advisory(cwd=None) -> str | None:
    """A warning (never a gate failure) when the hive at *cwd* (default: CWD) is mode-(a)
    server-mode and its shared dolt sql-server is unreachable, or its persisted `dolt_mode`
    has drifted from what's actually active this run. See `dolt_health` for the probe/mismatch
    mechanics — this is purely the advisory-message shape, matching `dolt_fix_advisory`."""
    res = run(["git", "rev-parse", "--show-toplevel"], check=False, capture=True, cwd=cwd)
    if res.returncode != 0:
        return None
    root = Path(res.stdout.strip())
    mismatch = dolt_health.mismatch_reason(root)
    if mismatch:
        return f"⚠ {mismatch}"
    if store_locator.dolt_mode(root) != "server":
        return None
    probe = dolt_health.probe_shared_server()
    if probe.reachable:
        return None
    return (
        f"⚠ dolt shared server unreachable: {probe.detail}\n"
        "    bd verbs against this hive will hard-fail until it's back — start it with "
        "`bd dolt start` (bh does not auto-start it or fall back to embedded)."
    )


def store_upgrade_advisory(bd_line: str | None, cwd=None) -> str | None:
    """A warning (never a gate failure) when the hive at *cwd* (default: CWD) has a store the
    local bd cannot use until it is upgraded (:func:`beadhive.dolt_health.store_upgrade_advice`)."""
    release = _bd_release_tuple(bd_line)
    if release is None or release < bd_version.MIN_BD_FOR_MIGRATED_STORE:
        return None
    res = run(["git", "rev-parse", "--show-toplevel"], check=False, capture=True, cwd=cwd)
    if res.returncode != 0:
        return None
    advice = dolt_health.store_upgrade_advice(Path(res.stdout.strip()), bd_line)
    return f"⚠ {advice}" if advice else None


def probe_one(name: str, which_binary: str, version_cmd: list[str]) -> dict[str, Any]:
    """Probe a single tool: check presence via ``shutil.which``, then fetch version.

    Returns ``{"found": bool, "version": str | None}``.

    Presence is determined by ``shutil.which(which_binary)`` — a missing binary
    immediately returns ``found=False``.  When found, ``version_cmd`` is run to
    get the first line of stdout/stderr; a failure there still returns ``found=True``
    with ``version=None``.

    Probe helpers are intentionally importable from this module so doctor.py can
    reuse them without duplicating the subprocess logic.
    """
    if shutil.which(which_binary) is None:
        return {"found": False, "version": None}

    try:
        result = subprocess.run(
            version_cmd,
            check=False,
            capture_output=True,
            text=True,
            # A tool that prints undecodable bytes is an unreadable version, not a crash.
            errors="replace",
            timeout=5,
        )
        out = (result.stdout or result.stderr or "").strip()
        version = out.splitlines()[0] if out else None
        return {"found": True, "version": version}
    except (OSError, subprocess.TimeoutExpired):
        return {"found": True, "version": None}


def probe_tools() -> dict[str, dict[str, Any]]:
    """Run every entry in PROBE_TABLE, plus the runtime probe for the configured
    ``dolt.backend`` (colima/docker/podman; ``none``/jsonl skip it).

    Importable by doctor.py or any other module that needs to surface tool
    availability without reimplementing the probe logic.
    """
    table = list(PROBE_TABLE)
    runtime = RUNTIME_PROBES.get(_backend_tag())
    if runtime:
        table.append(runtime)
    return {name: probe_one(name, which_bin, vcmd) for name, which_bin, vcmd in table}


# ---- image manifest ------------------------------------------------------------

# Written by the image build (see docker/write-manifest.sh). Only ever present inside a
# Beadhive image; ``BH_IMAGE_MANIFEST`` relocates it for tests and for a non-standard image.
IMAGE_MANIFEST_PATH = Path("/etc/beadhive/image-manifest.json")


def image_manifest_path() -> Path:
    """Path to the image component manifest (``BH_IMAGE_MANIFEST`` overrides)."""
    override = config.image_manifest_override()
    return Path(override).expanduser() if override else IMAGE_MANIFEST_PATH


def read_image_manifest() -> dict[str, Any] | None:
    """Read the image component manifest, or ``None`` when absent/unusable.

    Returning ``None`` is the "not in an image" signal that keeps the probe path the
    default: a missing, unreadable, malformed, or component-less manifest all fall back
    rather than half-report.
    """
    p = image_manifest_path()
    if not p.exists():
        return None
    try:
        manifest = json.loads(p.read_text())
    except Exception:
        return None
    if not isinstance(manifest, dict) or not isinstance(manifest.get("components"), list):
        return None
    return manifest


def tools_from_manifest(manifest: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Project a manifest's components onto the same ``tools`` dict ``probe_tools`` returns.

    The manifest is the build's assertion that these versions shipped together, so every
    entry is ``found`` — verifying it would mean re-probing, which is the whole point of
    having the manifest.
    """
    return {
        c["name"]: {"found": True, "version": c.get("version")}
        for c in manifest["components"]
        if isinstance(c, dict) and c.get("name")
    }


def image_block(manifest: dict[str, Any] | None) -> dict[str, Any] | None:
    """The manifest's ``image`` block (tag / target / build SHA) for the cache, or ``None``."""
    if not manifest:
        return None
    image = manifest.get("image")
    return image if isinstance(image, dict) else None


def image_ref(cache: dict[str, Any] | None) -> str | None:
    """Render a cached image block as ``<tag> (<build_sha>)`` for display."""
    image = (cache or {}).get("image")
    if not isinstance(image, dict) or not image.get("tag"):
        return None
    sha = image.get("build_sha")
    return f"{image['tag']} ({sha})" if sha else str(image["tag"])


# ---- cache I/O -----------------------------------------------------------------


def setup_state_path() -> Path:
    """Path to the setup cache file (``~/.ws/setup-state.json``)."""
    return config.home() / "setup-state.json"


def _backend_tag(cfg: dict | None = None) -> str:
    """The ``dolt.backend`` value, which is both the cache's ``backend`` tag and the
    ``store-runtime`` group's selector — one derivation, not two (bh-hsus.3)."""
    return deps.GROUPS["store-runtime"].select(cfg)


def read_cache() -> dict[str, Any] | None:
    """Read and parse the setup cache. Returns ``None`` when absent or unreadable."""
    p = setup_state_path()
    if not p.exists():
        return None
    try:
        return json.loads(p.read_text())
    except Exception:
        return None


def _write_cache(
    tools: dict[str, dict[str, Any]],
    success: bool,
    image: dict[str, Any] | None = None,
    plat: dict[str, Any] | None = None,
) -> None:
    """Write the setup-state cache, creating ``~/.ws/`` if needed.

    ``image`` tags the cache with the manifest's image block so ``bh setup show`` can name
    which image validated this combination; it is absent on a non-container host.
    """
    state: dict[str, Any] = {
        "setup": success,
        "checked_at": datetime.now(tz=UTC).isoformat(),
        "os": platform.system(),
        "backend": _backend_tag(),
        "tools": tools,
    }
    if image:
        state["image"] = image
    if plat is not None:
        state["platform"] = plat
    p = setup_state_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(state, indent=2))


# ---- gate helper ---------------------------------------------------------------


def unsupported_platform_reason() -> str | None:
    """The cached unsupported-platform reason, or None (supported, or no cache / no record).

    A cached verdict can go stale (the user ran a native arm64 Python after a Rosetta refusal),
    so it only counts while a live :func:`platform_support` still says unsupported; otherwise
    None, and callers fall back to the ordinary "run `bh setup check`" advice.
    """
    cache = read_cache()
    plat = (cache or {}).get("platform")
    if not (isinstance(plat, dict) and plat.get("supported") is False):
        return None
    if platform_support()["supported"]:
        return None
    return str(plat.get("reason") or "unsupported platform")


def is_setup_complete() -> bool:
    """Return True iff the cache exists and ``setup == true``.

    Used by the ``_root`` gate in cli.py — must be cheap (one file read).
    Returns ``False`` on any read/parse error to keep the gate conservative.
    """
    cache = read_cache()
    return bool(cache and cache.get("setup") is True)


# ---- command implementations ---------------------------------------------------


#: The one platform statement (INSTALL.md, README.md and the setup Guide say the same thing).
SUPPORTED_PLATFORMS = "Linux (x86_64, arm64) and macOS on Apple Silicon"


def _running_under_rosetta() -> bool:
    """True when this process is x86_64 code translated by Rosetta 2 on an Apple Silicon Mac."""
    try:
        out = subprocess.run(
            ["sysctl", "-in", "sysctl.proc_translated"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        ).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return False
    return out == "1"


def platform_support(
    system: str | None = None,
    machine: str | None = None,
    translated: bool | None = None,
) -> dict[str, Any]:
    """Is this OS/arch a supported platform? Intel (x86_64) macOS is not (operator, 2026-12-01).

    ``supported`` means "not known to be unsupported": only Darwin with arch ``x86_64`` is
    refused; an unknown or empty arch is not guessed at.

    ``cryptography`` 49+ publishes no Intel-macOS wheels (so the PyPI install builds from source
    and fails) and nixpkgs dropped ``darwin-x86_64`` (so there is no managed path either): no
    route exists, and the check refuses rather than steering to one. Under Rosetta on an Apple
    Silicon Mac an x86_64 interpreter reports ``x86_64`` too and is refused for the same reason,
    but with a distinct reason and remedy (``rosetta`` is true): use a native arm64 Python.
    *system* / *machine* / *translated* default to the host's and exist so tests simulate a
    platform instead of depending on the host. Returns ``{"os", "arch", "supported", "reason",
    "rosetta"}``; ``reason`` is non-null exactly when ``supported`` is false.
    """
    system = platform.system() if system is None else system
    machine = (platform.machine() if machine is None else machine).lower()
    arch = {"arm64": "arm64", "aarch64": "arm64", "x86_64": "x86_64", "amd64": "x86_64"}.get(
        machine, machine
    )
    if system == "Darwin" and arch == "x86_64":
        if translated is None:
            translated = _running_under_rosetta()
        if translated:
            reason = (
                "This Mac is Apple Silicon but bh is running under Rosetta (an x86_64 Python or "
                "shell), which cannot install bh's dependencies. Reinstall bh with a native "
                f"arm64 Python and open a native terminal. Beadhive supports {SUPPORTED_PLATFORMS}."
            )
        else:
            reason = (
                f"Intel macOS ({arch}) is not supported. Beadhive supports "
                f"{SUPPORTED_PLATFORMS} only."
            )
        return {
            "os": system,
            "arch": arch,
            "supported": False,
            "reason": reason,
            "rosetta": bool(translated),
        }
    return {"os": system, "arch": arch, "supported": True, "reason": None, "rosetta": False}


def _missing_remedy(missing: list[str], manifest) -> str:
    """The advice line under ``✗ missing: …`` — which is sharply different inside the image.

    On a host "install them" is right. Inside a Beadhive image it is never right, and for a
    container RUNTIME it is actively harmful (bh-pc2a.33): bh-pc2a.6 established that a container
    does not drive one and the host socket is deliberately NOT mounted, so an operator following
    generic advice is led straight to the one thing the design forbids. This was not theoretical —
    a stale image whose bh predated the manifest reader fell back to probing, reported
    ``✗ missing: docker``, and gated off every ``bh hive`` / ``bh bd`` verb behind that message.

    Reaching the probe path in-image AT ALL means the manifest is absent or unreadable, which is a
    defect in the IMAGE rather than in the operator's setup. Say that instead.
    """
    from .compose import in_container  # lazy: setup is imported early, compose pulls in typer/run

    if not in_container():
        lines = [f"  Install the missing tools and re-run `{config.BINARY_ALIAS} setup check`."]
        lines += [
            f"  For {name}, install {version_advice(name)}."
            for name in missing
            if version_advice(name)
        ]
        return "\n".join(lines)

    lines = ["  This is a Beadhive image — an IMAGE defect, not something to install in here."]
    if manifest is None:
        lines.append(
            f"  No readable component manifest at {image_manifest_path()}, so bh fell back to"
            " probing. The image predates the manifest or was built wrong — rebake it"
            " (`just image-local <target>`) rather than installing anything."
        )
    runtimes = sorted(set(missing) & set(RUNTIME_PROBES))
    if runtimes:
        lines.append(
            f"  Do NOT install {'/'.join(runtimes)} here and do NOT mount the host docker socket:"
            " a container never drives a container runtime (bh-pc2a.6), and mounting the socket"
            " would hand this container host root."
        )
    return "\n".join(lines)


def tool_remedy(name: str, *, manifest: dict[str, Any] | None = None) -> str:
    """What to actually DO about *name* being absent — one line, per tool.

    THE HUMAN RENDER'S REMEDY IS PER-RUN; THIS ONE IS PER-TOOL, and both are needed. The
    ``✗ missing: …`` footer (:func:`_missing_remedy`) answers "you are on a host / you are in a
    broken image", which is a fact about the RUN and is the same sentence whichever tool is
    gone. An agent driving an install is asking the other question — "dolt specifically is not
    here, what command fixes that" — and a payload that only carried the footer would send it
    back to prose, which is the failure `bh setup check --json` exists to end.

    Derived from `deps.DEPS`, never typed here, in three cases:

    * **required always** — the four infra rows. `bh setup toolchain` installs exactly this set
      in ONE pinned nix invocation, and that equivalence is not an assumption:
      `tests/test_flake_toolchain.py` fails if an ``always``-required dep is not in the flake's
      ``toolchainFor``. A new always-required dep therefore either joins the toolchain or turns
      that test red — it cannot silently acquire a wrong remedy here.
    * **a declared install route** — `deps.InstallRoute`. A route with a ``cmd`` is one bh will
      run (`bh dep install <name>`); a route with only a ``note`` is one it knows about but
      will not drive, so the note is the whole remedy. That distinction is the bug family
      `dep_cli._install_cell` documents (five instances), read the same way here.
    * **neither** — the ``store-runtime`` group (colima/docker/podman). bh has no install route
      for these BY DECISION (ADR Decision 5: no platform branching in the table), and the row
      is only required because ``dolt.backend`` selects it — so the remedy names both the
      install and the config escape, because changing the selector is the equally valid fix.

    Inside a Beadhive image every one of those answers is wrong (bh-pc2a.33), so the image's
    own remedy replaces all three rather than being appended to them.
    """
    from .compose import in_container  # lazy: see `_missing_remedy`

    if in_container():
        return _missing_remedy([name], manifest).strip()

    try:
        dep = deps.by_name(name)
    except KeyError:
        # A manifest component with no `deps.DEPS` row: the image build named a tool bh does not
        # track, so bh has nothing true to say about installing it. Silence beats a guess.
        return f"`{name}` is not a tracked bh dependency — nothing to install."

    if dep.required == deps.ALWAYS:
        wanted = f" ({version_advice(name)})" if version_advice(name) else ""
        return (
            f"`{config.BINARY_ALIAS} setup toolchain` installs {name} with the rest of the "
            "pinned toolchain via nix (needs nix; see INSTALL.md's managed path), or install "
            f"{name} yourself{wanted} and re-run `{config.BINARY_ALIAS} setup check`."
        )
    if dep.install and dep.install.cmd:
        note = f" {dep.install.note}" if dep.install.note else ""
        return f"`{config.BINARY_ALIAS} dep install {name}`.{note}".strip()
    if dep.install and dep.install.note:
        return dep.install.note
    if dep.group:
        selector = deps.GROUPS[dep.group].selector
        return (
            f"Install {name} — `{selector}` selects it, so it is required on this host. "
            f"Setting `{selector}` to a backend that needs no container runtime removes the "
            "requirement instead."
        )
    return f"Install {name} and re-run `{config.BINARY_ALIAS} setup check`."


def check_payload(
    manifest: dict[str, Any] | None = None,
    *,
    probed: bool = False,
    daemon_advisories: Callable[[], list[dict[str, str]]] | None = None,
) -> dict:
    """The structured result behind ``bh setup check`` — the ONE object both renderings read.

    Not a second assembly of what :func:`run_check` prints: `run_check` calls this and then
    echoes it, so the two cannot disagree about presence, version, verdict, advisory or remedy
    (`tests/test_machine_json.py` asserts every field of this payload appears in the text
    render). Pure data — no echo, no cache write, no `typer.Exit`.

    Pass *manifest* (with ``probed=True`` to say "I already read it and it was absent") when the
    caller has one in hand; otherwise it is read here. That parameter exists so `run_check` can
    print its progress line BEFORE the probes run — the header names which path is about to be
    taken, and re-reading the manifest to find that out would be two reads of the same file.

    In-image the manifest replaces probing entirely and the zero-subprocess contract
    (`tests/test_setup_manifest.py`) is preserved: no probe, and no live server advisory either.
    """
    if not probed and manifest is None:
        manifest = read_image_manifest()
    tools = tools_from_manifest(manifest) if manifest is not None else probe_tools()

    rows = [
        {
            "name": name,
            "found": bool(result["found"]),
            "version": result["version"],
            # `satisfied` is `found` today and is NOT a duplicate of it: `found` is the probe's
            # observation, `satisfied` is the gate's verdict on it. They diverge the moment a
            # version floor becomes blocking (bh-gnqc's is advisory), and a consumer written
            # against `satisfied` keeps working when that happens.
            "satisfied": bool(result["found"]),
            # Non-null EXACTLY when unsatisfied, mirroring the human render, which prints a
            # remedy only under `✗ missing:`. An agent can act on every non-null remedy it
            # sees without first re-deriving which rows needed one.
            "remedy": None if result["found"] else tool_remedy(name, manifest=manifest),
        }
        for name, result in tools.items()
    ]
    missing = [r["name"] for r in rows if not r["satisfied"]]
    plat = platform_support()

    advisories: list[dict[str, str]] = []
    # Advisory, not a gate (bh-gnqc): an affected bd is PRESENT and functional, so `found` stays
    # true and setup still passes.
    bd_advisory = dolt_fix_advisory((tools.get("bd") or {}).get("version"))
    if bd_advisory:
        advisories.append({"id": "bd-embedded-dolt", "message": bd_advisory})
    advisories.extend(version_advisories(tools, from_manifest=manifest is not None))
    # repowise is optional, but a configured integration must advertise the fork flags it uses.
    # Keep this an advisory: setup's core dependency gate must not make an optional plugin a
    # machine-wide requirement.
    try:
        repowise_enabled = config.repowise_enabled(config.load())
    except FileNotFoundError:
        repowise_enabled = False
    if repowise_enabled:
        from . import repowise_plugin

        if (repowise_error := repowise_plugin.capability_error()) is not None:
            advisories.append({"id": "repowise-capability", "message": repowise_error})
    # Advisory, not a gate (bh-areg.3): a down/unreachable server is an operational fact that
    # changes hour to hour, not a missing binary — `found` stays out of it entirely. Skipped
    # in-image, same as the tool probes above: the manifest path must run ZERO subprocesses
    # (`test_setup_manifest.py`'s own contract), and a baked image is not where an operator
    # would look for THIS hive's server state anyway.
    if manifest is None:
        server_advisory = dolt_server_advisory()
        if server_advisory:
            advisories.append({"id": "dolt-shared-server", "message": server_advisory})
        store_advisory = store_upgrade_advisory((tools.get("bd") or {}).get("version"))
        if store_advisory:
            advisories.append({"id": "bd-store-not-upgraded", "message": store_advisory})
        # Advisory, not a gate (bh-ej1845): more than one `bh` on PATH is a fact about this host,
        # not a missing tool. Which one wins, and how to remove the other, is in the message.
        try:
            dup = path_duplicates.detect_on_path()
        except Exception:  # an advisory must never take the diagnostic down
            dup = path_duplicates.Report()
        if dup.duplicate:
            advisories.append(
                {"id": "duplicate-bh", "message": "\n".join(path_duplicates.render_lines(dup))}
            )
        # Optional to direct CLI/stdio.  Keep structural and moving readiness facts distinct
        # without allowing either to become the core dependency gate.
        if daemon_advisories is not None:
            advisories.extend(daemon_advisories())

    return jsonout.envelope(
        "setup check",
        jsonout.SETUP_CHECK_SCHEMA,
        {
            "source": "image-manifest" if manifest is not None else "probe",
            "os": platform.system(),
            "backend": _backend_tag(),
            "image": image_block(manifest),
            # An unsupported platform fails the check even with every tool present: the gate
            # exists to say "bh can run here", and on Intel macOS it cannot be installed.
            "platform": plat,
            "satisfied": not missing and plat["supported"],
            "tools": rows,
            "missing": missing,
            "remedy": _missing_remedy(missing, manifest).strip() if missing else None,
            "advisories": advisories,
        },
    )


def _cache_tools(payload: dict) -> dict[str, dict[str, Any]]:
    """The payload's tool rows back in the CACHE's historical ``{name: {found, version}}`` shape.

    The cache file is a separate, older contract (this module's docstring documents it, and
    `is_setup_complete` — the gate every bh verb passes through — reads it), so the payload's
    richer row shape is projected down rather than written through. Dict order follows the row
    order, which follows `PROBE_TABLE`, which follows `deps.DEPS`.
    """
    return {r["name"]: {"found": r["found"], "version": r["version"]} for r in payload["tools"]}


def run_check(
    as_json: bool = False,
    *,
    daemon_advisories: Callable[[], list[dict[str, str]]] | None = None,
) -> None:
    """Implement ``bh setup check``: probe all deps, cache the result, report it.

    Inside a Beadhive image the component manifest replaces probing entirely — no
    ``--version`` subprocess runs at all.  Everywhere else this is the unchanged probe path.
    Exits 1 when one or more required deps are missing, or when the platform is unsupported
    (Intel macOS — see :func:`platform_support`; JSON ``platform.supported`` is false and
    ``satisfied`` is false, the cache records setup incomplete).  Re-running refreshes the cache
    even if it was previously passing.

    ``as_json`` renders :func:`check_payload` and nothing else on stdout — same probe, same
    cache write, same exit code, same information. The advisories and the remedies that the
    text render sends to stderr are FIELDS of that payload, not a reduced summary of it.
    """
    manifest = read_image_manifest()
    if not as_json:
        # Printed before the probes so it reads as progress rather than as a summary of work
        # already done — which is why the manifest is read here and handed down.
        if manifest is not None:
            typer.echo(f"Reading image manifest ({image_manifest_path()}) — skipping probes.")
        else:
            typer.echo("Checking post-ws dependencies…")

    payload = check_payload(
        manifest,
        probed=True,
        daemon_advisories=daemon_advisories,
    )
    _write_cache(
        _cache_tools(payload),
        success=payload["satisfied"],
        image=payload["image"],
        plat=payload["platform"],
    )

    if as_json:
        jsonout.emit(payload)
        if not payload["satisfied"]:
            raise typer.Exit(1)
        return

    for row in payload["tools"]:
        status = "✓" if row["found"] else "✗"
        version_note = f"  ({row['version']})" if row["version"] else ""
        typer.echo(f"  {status} {row['name']}{version_note}")

    # After the table so an advisory reads as a note on the line above rather than a failure.
    for advisory in payload["advisories"]:
        typer.echo(f"\n{advisory['message']}", err=True)

    # The platform verdict supersedes the missing-tools remedy: no install fixes an unsupported
    # platform, so it is reported (and exits 1) before "✗ missing: …" advice could mislead.
    if not payload["platform"]["supported"]:
        typer.echo(f"✗ unsupported platform: {payload['platform']['reason']}", err=True)
        raise typer.Exit(1)
    if payload["satisfied"]:
        typer.echo("✓ setup complete — cache updated.")
    else:
        typer.echo(f"✗ missing: {', '.join(payload['missing'])}\n  {payload['remedy']}", err=True)
        raise typer.Exit(1)


def run_show() -> None:
    """Implement ``bh setup show``: report cached status without re-probing."""
    cache = read_cache()
    if cache is None:
        typer.echo(
            f"setup: not checked yet — run `{config.BINARY_ALIAS} setup check` "
            "to probe dependencies.",
            err=True,
        )
        raise typer.Exit(1)

    status = "complete" if cache.get("setup") else "incomplete"
    typer.echo(f"setup: {status}")
    if (reason := unsupported_platform_reason()) is not None:
        typer.echo(f"  unsupported platform: {reason}")
    typer.echo(f"  checked_at: {cache.get('checked_at', '(unknown)')}")
    typer.echo(f"  os:         {cache.get('os', '(unknown)')}")
    typer.echo(f"  backend:    {cache.get('backend', '(unknown)')}")
    ref = image_ref(cache)
    if ref:
        typer.echo(f"  image:      {ref}")
    typer.echo("  tools:")
    for name, result in (cache.get("tools") or {}).items():
        mark = "✓" if result.get("found") else "✗"
        ver = result.get("version") or "(version unknown)"
        typer.echo(f"    {mark} {name}: {ver if result.get('found') else 'not found'}")


# ---- toolchain install (bh-vmdq.7) -------------------------------------------

#: The buildEnv `flake.nix` exposes as `packages.default`. Used as the idempotence probe, the
#: same tell `just local-install` step 1 greps for — one name, checked the same way in both
#: places, so the two provisioning paths cannot disagree about "already installed".
TOOLCHAIN_ENV_NAME = "beadhive-local-install-toolchain"

#: Where the flake lives when there is no checkout. A TAG ref, not a branch: `github:owner/repo`
#: resolves the DEFAULT BRANCH, which was measured 31 commits stale on 2026-08-06 and would
#: silently install a toolchain the running bh does not match.
TOOLCHAIN_FLAKE_REPO = "github:beadhive/beadhive"


def toolchain_flake_ref(version: str = "") -> str:
    """The flake ref this bh's toolchain comes from.

    THE VERSION IS DERIVED, NEVER TYPED. It comes from the installed package version, so the
    toolchain a given bh installs always matches the release that bh came from. A literal here
    would be a second place a version is written down — exactly what bh-hqtt exists to prevent,
    and what `scripts/release-pin.sh` already refuses to become for the PyPI half.

    Falls back to the bare repo ref when the version is unreadable, which is honest: an
    unresolvable version means we cannot name a tag, and a wrong tag is worse than the default
    branch because it fails in a way that looks deliberate.
    """
    if not version:
        try:
            import importlib.metadata

            version = importlib.metadata.version("beadhive")
        except Exception:
            return f"{TOOLCHAIN_FLAKE_REPO}#default"
    return f"{TOOLCHAIN_FLAKE_REPO}/v{version}#default"


def toolchain_install_cmd(version: str = "") -> list[str]:
    """The exact argv `bh setup toolchain` runs. Split out so `--dry-run` prints the real thing
    rather than a re-rendered approximation of it."""
    return ["nix", "profile", "install", toolchain_flake_ref(version)]


def toolchain_installed() -> bool:
    """Whether the toolchain buildEnv is already in the user profile.

    GUARDED RATHER THAN RE-RUN, matching `just local-install`'s reasoning verbatim:
    `nix profile install` on an already-installed ref is not a documented no-op across nix
    versions, whereas the store path in `nix profile list` carries the buildEnv's name in every
    version that prints it.
    """
    try:
        res = subprocess.run(["nix", "profile", "list"], capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.SubprocessError):
        return False
    return TOOLCHAIN_ENV_NAME in (res.stdout or "")


def install_toolchain(cmd: list[str] | None = None) -> int:
    """Install the toolchain via nix. Returns a process-style exit code.

    Deliberately NOT an upgrade: a changed `flake.lock` needs `nix profile upgrade`, which is not
    something an install step should perform behind the operator's back — the same line
    `just local-install` draws.
    """
    if toolchain_installed():
        print(f"toolchain already installed ({TOOLCHAIN_ENV_NAME}) — nothing to do")
        return 0
    cmd = cmd or toolchain_install_cmd()
    print(" ".join(cmd))
    try:
        return subprocess.run(cmd).returncode
    except (OSError, subprocess.SubprocessError) as exc:
        print(f"nix failed: {exc}")
        return 1
