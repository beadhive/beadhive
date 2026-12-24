"""How THIS bh got installed, and therefore how it is upgraded (bh-jmw0).

Every plane installs bh with `uv tool install` — that is not the distinction. What differs is
what an upgrade CONSISTS OF, and a hint naming only the `uv` half is wrong in ways the operator
cannot see:

  PROVISIONED   two steps. `just local-install` runs `nix profile install .#default` (the
                TOOLCHAIN: bd, dolt, gh, git-workspace) and then
                `uv tool install "beadhive[otel]==$(scripts/release-pin.sh)"` (bh). Those pins
                move INDEPENDENTLY — flake.lock carries one, the release pin the other — so
                upgrading bh alone can leave a host whose bh expects a newer bd than its profile
                has. bh-65kh is exactly that (bh wanting a bd whose embedded dolt is >= 2.2.0).
  CONTAINER     rebuild. The image installs bh from a wheel at BUILD time, so a runtime
                `uv tool install --force` is discarded by the next `docker compose up` — the
                same disappearing-act as bh-h5if's runtime-installed harness.
  EDITABLE      nothing, or `just install`. A source checkout is always current by construction.
  RELEASE_POINTER  stage, switch, confirm (bh-h530od). An adopted host runs bh from
                $BH_HOME/releases/<v> through the `current` pointer, which only the launcher moves:
                `bh host runtime stage <v>`, `switch <v>`, then `confirm` once the new daemon is
                healthy. `uv tool upgrade` there upgrades a uv env nothing runs. A frame switches
                only in a declared rollout, through the launcher with `--rollout`
                (docs/runbooks/adopt-release-pointer.md 8.3), so its advice names that path.
  NATIVE        the release Rust `bh` (installer, Homebrew, cargo binstall) running its payload
                from $BH_HOME/payload/<v>. Upgraded by running the same route again.
  FLAKE         a Nix flake bundle (the running package is in the Nix store). Upgraded by
                `nix profile list`, then `nix profile upgrade <name>` (bh-ccrnkn: adding the
                output again keeps the old version and exits 0).
  PYPI          MOVE OFF (bh-xl9udo) — `uv tool install`, pipx and pip are no longer the path
                forward, so the advice is how to leave, never `uv tool upgrade`. It
                installs bh and nothing else: bd, dolt, gh and git-workspace are whatever the
                machine happens to carry. `uv` itself stays: the native bh fetches its Python
                payload with it.

WHY A VERSION IS NEVER SPELLED HERE. `scripts/release-pin.sh` derives the pin from the checkout
so that "the tag names the PyPI release" holds by construction rather than by discipline; its
header argues that a second place to type a version is a second place for it to be wrong. This
module is not going to become that second place — the caller passes the pin in, or gets a command
without one.

DETECTION PREFERS AN EXPLICIT SIGNAL, following the rule `compose.py` already settled for the
container marker: /.dockerenv and /proc/1/cgroup differ across docker, podman, containerd and
nerdctl, so a detector built on them goes quietly wrong on whichever runtime nobody tested. Where
no explicit signal exists, this returns UNKNOWN rather than guessing — a wrong guess the operator
cannot see is the whole defect being removed.
"""

from __future__ import annotations

import shlex
import sys
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

CONTAINER = "container"
PROVISIONED = "provisioned"
EDITABLE = "editable"
RELEASE_POINTER = "release-pointer"
PYPI = "pypi"
NATIVE = "native"
FLAKE = "flake"
UNKNOWN = "unknown"

#: The runbook every release-pointer hint cites: section 5 (switch), 6 (rollback), 8.3 (a frame).
RUNBOOK = "docs/runbooks/adopt-release-pointer.md"

#: Directory `just local-install` step 1 installs the toolchain into, and the one
#: `doctor._devshell_only_warnings` already treats as "the PATH that survives leaving the
#: devshell". Its presence is what distinguishes a provisioned host from an ad-hoc PyPI install.
_NIX_PROFILE_BIN = Path.home() / ".nix-profile" / "bin"

#: Where a flake bundle's package resolves.
_NIX_STORE = Path("/nix/store")

#: The stamp the native shim writes into each payload environment (crates/beadhive/src/stamp.rs).
_PAYLOAD_STAMP = ".bh-stamp"

#: What uv tool and pipx leave at the root of the environments they manage.
_TOOL_ENV_METADATA = ("uv-receipt.toml", "pipx_metadata.json")


@dataclass(frozen=True)
class ReleasePointer:
    """Where a bh running from ``<home>/releases/<release>`` sits in the host runtime.

    ``current`` is the release the ``current`` pointer names, or None when there is no readable
    pointer into ``releases/``. ``sealed`` is whether ``releases/<release>`` carries the seal
    `bh host runtime stage` writes — a release directory without one is never run by the
    launcher, so a bh found inside an unsealed one is not evidence of an adopted host.
    """

    home: Path
    release: str
    current: str | None
    sealed: bool

    @property
    def adopted(self) -> bool:
        """The signal detection acts on: a sealed release AND a `current` pointer into releases/.
        Either alone is a host part-way through staging or adopting, which is UNKNOWN."""
        return self.sealed and self.current is not None


def release_pointer(package_dir: Path) -> ReleasePointer | None:
    """The release-pointer reading of `package_dir`, or None when it is not under ``releases/<v>``.

    PURE over the filesystem it is handed: `package_dir` is the RESOLVED directory of the running
    package — on an adopted host ``$BH_HOME/releases/<v>/lib/python3.X/site-packages/beadhive``,
    which is where ``~/.local/bin/bh -> $BH_HOME/bin/bh -> current/bin/bh`` ends up. The runtime
    reader is imported only once a ``releases`` ancestor is found, so every other plane pays
    nothing for this check.
    """
    for anc in (package_dir, *package_dir.parents):
        if anc.parent.name != "releases" or anc.parent == anc:
            continue
        from . import host_runtime_reader as reader  # lazy: stdlib-only, but off the hot path

        if not reader.is_version(anc.name):
            continue
        home = anc.parent.parent
        return ReleasePointer(
            home=home,
            release=anc.name,
            current=_current_release(home, reader.is_version),
            sealed=reader.read_seal(home, anc.name) is not None,
        )
    return None


def _current_release(home: Path, is_version: Callable[[object], bool]) -> str | None:
    """The release ``<home>/current`` names, when it resolves to a versioned ``releases/<v>``."""
    try:
        target = (home / "current").resolve(strict=True)
        releases = (home / "releases").resolve(strict=True)
    except (OSError, RuntimeError):  # missing, dangling, or a link loop
        return None
    if target.parent != releases or not is_version(target.name):
        return None
    return target.name


def detect(
    *, package_dir: Path | None = None, profile_bin: Path | None = None, prefix: Path | None = None
) -> str:
    """Which plane this bh is running under.

    Order IS the policy, so it is stated rather than left to if/elif accident. A host can satisfy
    several conditions at once — an editable checkout on a provisioned host, a devshell inside a
    container — and the earlier answer is the one that governs how an upgrade must be performed:

      1. CONTAINER first. It is the only fully explicit signal, and it overrides everything: no
         upgrade performed inside the image survives, whatever else is true of the filesystem.
      2. EDITABLE next. A source checkout is upgraded by editing it; how bh was ORIGINALLY put
         there is irrelevant once it runs from source.
      3. RELEASE_POINTER next (bh-h530od): the running package resolves under a sealed
         ``$BH_HOME/releases/<v>`` and ``current`` points into ``releases/``. It must come before
         PROVISIONED, because an adopted host usually still has its nix profile — the factory
         does — and the nix answer there upgrades a uv env nothing runs. Under ``releases/<v>``
         without the seal or the pointer is a host mid-stage or mid-adopt: UNKNOWN, not a guess.
      4. NATIVE and FLAKE next (bh-xl9udo): a stamped ``$BH_HOME/payload/<v>`` environment, or a
         package in the Nix store. Both come before PROVISIONED and PYPI, so a user who has
         already moved is never told to move, or to `uv tool install`.
      5. PROVISIONED vs PYPI last. uv tool or pipx metadata on `sys.prefix` is PYPI whatever
         else is there; otherwise the tell is the nix toolchain profile.

    A source build (`just install`) reads as EDITABLE, and a `sys.prefix` holding uv tool or
    pipx metadata is PYPI even with a nix profile present.

    `package_dir`/`profile_bin`/`prefix` are injected for tests; production passes none.
    """
    from .compose import in_container  # lazy: compose pulls in typer/run

    if in_container():
        return CONTAINER
    if _is_editable(package_dir) or _is_source_build():
        return EDITABLE
    pointer = release_pointer(package_dir or Path(__file__).resolve().parent)
    if pointer is not None:
        return RELEASE_POINTER if pointer.adopted else UNKNOWN
    resolved = package_dir or Path(__file__).resolve().parent
    if _is_native_payload(resolved):
        return NATIVE
    if resolved.is_relative_to(_NIX_STORE):
        return FLAKE
    env = prefix or Path(sys.prefix)
    if any((env / name).is_file() for name in _TOOL_ENV_METADATA):
        return PYPI
    if (profile_bin or _NIX_PROFILE_BIN).is_dir():
        return PROVISIONED
    return PYPI


def _is_source_build() -> bool:
    """True for a non-editable install built from a directory: `just install` from a checkout.

    PEP 610 records `dir_info` for a directory and `archive_info` for a downloaded wheel.
    """
    import importlib.metadata as md
    import json

    try:
        info = json.loads(md.distribution("beadhive").read_text("direct_url.json") or "{}")
        return "dir_info" in info and not info["dir_info"].get("editable")
    except Exception:  # noqa: BLE001 - absent or malformed metadata is "not a source build"
        return False


def _is_native_payload(package_dir: Path) -> bool:
    """True when `package_dir` is inside a stamped ``payload/<v>`` environment."""
    return any(
        anc.parent.name == "payload" and (anc / _PAYLOAD_STAMP).is_file()
        for anc in package_dir.parents
    )


def _is_editable(package_dir: Path | None = None) -> bool:
    """True when bh runs from a source checkout rather than an installed snapshot.

    PEP 610 first: pip and uv both record `direct_url.json` with `dir_info.editable` on an
    editable install, which is a STANDARD rather than a path heuristic. Falls back to asking
    whether the running package sits under a `src/` layout, which is what a checkout looks like
    and an installed wheel never does — site-packages has no `src` parent.
    """
    import importlib.metadata as md

    try:
        raw = md.distribution("beadhive").read_text("direct_url.json")
    except Exception:  # noqa: BLE001 - absent metadata is a normal answer, not an error
        raw = None
    if raw:
        import json

        try:
            if json.loads(raw).get("dir_info", {}).get("editable"):
                return True
        except (ValueError, AttributeError):
            pass  # malformed metadata: fall through to the layout tell rather than crash

    pkg = package_dir or Path(__file__).resolve().parent
    return pkg.parent.name == "src"


def upgrade_steps(
    plane: str, *, pin: str = "", frame: bool = False, home: Path | None = None
) -> list[str]:
    """The commands that upgrade bh on `plane`, in order — empty when there is nothing to run.

    `pin` is the version to preserve (``scripts/release-pin.sh``'s output). Passed in, never
    derived here: see the module docstring on why this file does not become a second place a
    version is written down. Without it the provisioned command is emitted UNPINNED, which is
    honest — bh cannot preserve a pin it was not told. On the release pointer a version is not
    optional (stage and switch take one), so without a pin the command carries ``<version>``.

    `frame` and `home` matter only on RELEASE_POINTER: a frame's switch goes through the launcher
    with ``--rollout`` (`bh host runtime switch` exits 5 there, by design), spelled against
    `home` when it is known and ``$BH_HOME`` when it is not.
    """
    spec = f"'beadhive[otel]=={pin}'" if pin else "'beadhive[otel]'"
    if plane == RELEASE_POINTER:
        version = pin or "<version>"
        if frame:
            switch = f"{_launcher(home)} switch {version} --rollout"
        else:
            switch = f"bh host runtime switch {version}"
        return [f"bh host runtime stage {version}", switch, "bh host runtime confirm"]
    if plane == CONTAINER:
        return []  # rebuilt, not reinstalled — see `describe`
    if plane == EDITABLE:
        return ["just install"]
    if plane == PROVISIONED:
        # BOTH halves. flake.lock and the release pin move independently, so naming only the uv
        # step leaves the toolchain behind — silently, until a verb wants a bd the profile lacks.
        return ["nix profile upgrade --all", f"uv tool install --force {spec}"]
    if plane == NATIVE:
        return ["brew upgrade beadhive"]
    if plane == FLAKE:
        return ["nix profile list", "nix profile upgrade <name>"]
    if plane == PYPI:
        # Leaving, not upgrading. No uninstall step here: removing the old copy is destructive
        # on a host that still depends on it, so only MOVE_OFF_PYPI names it, after the caveat.
        return ["brew install beadhive/tap/beadhive"]
    return []


def _launcher(home: Path | None) -> str:
    """The launcher invocation a frame's manual switch and rollback use (runbook 8.3 step 3)."""
    if home is None:
        return '"$BH_HOME"/launcher/bh-host-launch'
    quoted = shlex.quote(str(home))
    return f"BH_HOME={quoted} {shlex.quote(str(home / 'launcher' / 'bh-host-launch'))}"


#: When each plane applies — what UNKNOWN prints beside its candidates, so the operator can pick.
CONDITIONS = {
    RELEASE_POINTER: (
        "if bh resolves under $BH_HOME/releases/<v> through `current` (an adopted host; "
        f"a frame switches with --rollout, {RUNBOOK} 8.3)"
    ),
    PROVISIONED: (
        "if it has a ~/.nix-profile toolchain and bh is not a uv tool or pipx install (those "
        "read as pypi, `just local-install` from PyPI included)"
    ),
    PYPI: (
        "if it came from `uv tool install`, pipx or pip: move off, it is no longer the path "
        "forward (never `uv tool uninstall` on a host that adopted the release pointer, nor "
        "while a unit or link depends on it)"
    ),
    EDITABLE: "if bh runs from a source checkout",
}


def _describe_release_pointer(
    steps: list[str], *, frame: bool | None, home: Path | None, frame_switch: str
) -> list[str]:
    """Release-pointer advice: stage, switch, confirm, and the way back, frame-aware.

    `frame` None means bh could not tell whether this host is a frame: both switch forms are
    given with their condition rather than one guessed.
    """
    pad = "           "
    if frame:
        launcher = _launcher(home)
        return [
            f"upgrade (release pointer, on a frame — a frame switches only in a declared rollout, "
            f"{RUNBOOK} 8.3):",
            f"{pad}{steps[0]}",
            f"{pad}# take the frame out of service: bh host cordon, drain, park",
            f"{pad}{steps[1]}",
            f"{pad}# restart the daemon unit so the launcher starts the new release",
            f"{pad}{steps[2]}",
            f"         rollback: {launcher} rollback --rollout --reason operator-rollback,",
            "         then restart the unit (`bh host runtime switch`/`rollback` exit 5 here).",
        ]
    lines = [
        "upgrade (release pointer — stage, switch, then confirm once the new daemon is healthy):",
        *(f"{pad}{s}" for s in steps),
        "         rollback: before confirm `bh host runtime rollback`; after confirm",
        f"         `bh host runtime switch <previous>` then confirm ({RUNBOOK} 6).",
    ]
    if frame is None:
        lines.append(
            f"         if this host is a frame, switch with `{frame_switch}` instead "
            f"({RUNBOOK} 8.3)."
        )
    return lines


#: The advice on the PyPI plane: leave it. The one place this text is written.
MOVE_OFF_PYPI = (
    "move off: this bh came from uv tool, pipx or pip, which is no longer the path forward.",
    "         STRONGLY recommended: move to the native install now.",
    "           1. brew install beadhive/tap/beadhive",
    "              (or the attested installer script, or the Nix flake; see INSTALL.md)",
    "              installer and cargo binstall ship no bh-mcp; add it next to bh:",
    "              ln -sf bh ~/.beadhive/bin/bh-mcp",
    "           2. NEVER uv tool uninstall on a host that adopted the release pointer",
    "              (`ls -l ~/.local/bin/bh*` shows links into .beadhive): uv deletes them.",
    "              do NOT uninstall yet on another daemon, frame or beadhive-unit host",
    "              while a unit, drop-in or link depends on this copy. Check:",
    "              grep -rn 'uv/tools/beadhive' /etc/systemd/system ~/.config/systemd/user",
    "              (macOS: ~/Library/LaunchAgents)",
    "              nor while you need the github or xtdb extra or a --with plugin package.",
    "           3. otherwise: uv tool uninstall beadhive",
    "              (or: pipx uninstall / pip uninstall beadhive)",
    "         hosts: `bh host runtime adopt` (non-frame; may need --allow-unverified-launcher),",
    "         then `stage`, `switch`, `confirm`; see docs/HOST-RUNTIME.md.",
    "         keep `uv` itself: the native bh uses it to fetch its Python payload.",
)


def describe(
    plane: str, *, pin: str = "", frame: bool | None = False, home: Path | None = None
) -> list[str]:
    """Operator-facing lines for `plane`: what to run, or why there is nothing to run.

    UNKNOWN lists the candidates WITH their conditions instead of picking one. An operator knows
    which host they are on; bh guessing wrong on their behalf is what this exists to stop.

    `frame` (True, False, or None for "could not tell") and `home` are read only on
    RELEASE_POINTER; :func:`advice` looks them up, so this stays a pure function of its arguments.
    """
    if plane == RELEASE_POINTER:
        steps = upgrade_steps(plane, pin=pin, frame=bool(frame), home=home)
        frame_switch = upgrade_steps(plane, pin=pin, frame=True, home=home)[1]
        return _describe_release_pointer(steps, frame=frame, home=home, frame_switch=frame_switch)
    if plane == CONTAINER:
        return [
            "upgrade: rebuild the image (`just image core`) — bh is installed from a wheel at",
            "         BUILD time, so reinstalling inside a running container is discarded by the",
            "         next `docker compose up`.",
        ]
    if plane == UNKNOWN:
        lines = ["upgrade: could not determine how this bh was installed. By plane:"]
        for p in (RELEASE_POINTER, PROVISIONED, PYPI, EDITABLE):
            lines.append(f"           {p:<16} {' && '.join(upgrade_steps(p, pin=pin))}")
            lines.append(f"           {'':<16} {CONDITIONS[p]}")
        return lines
    if plane == NATIVE:
        return [
            "upgrade: run the route you installed with again: `brew upgrade beadhive`, or the",
            "         attested installer script or `cargo binstall` for the new release.",
        ]
    if plane == FLAKE:
        listing, upgrade = upgrade_steps(plane)
        return [
            f"upgrade: `{listing}` to find the entry's name, then `{upgrade}`.",
            "         Adding it again is not an upgrade: it exits 0 and keeps the old version.",
            "         An entry added from a release tag or commit does not move: run",
            "         `nix profile remove <name>`, then add the new ref.",
        ]
    steps = upgrade_steps(plane, pin=pin)
    if not steps:
        return []
    if plane == PYPI:
        return list(MOVE_OFF_PYPI)
    if len(steps) == 1:
        return [f"upgrade: {steps[0]}"]
    return ["upgrade (both steps — the toolchain and bh are pinned separately):"] + [
        f"           {s}" for s in steps
    ]


def advice(
    *,
    pin: str = "",
    package_dir: Path | None = None,
    frame: Callable[[], bool | None] | None = None,
) -> list[str]:
    """The upgrade lines for the RUNNING bh: detect its plane, then :func:`describe` it.

    The one entry point every place that prints an upgrade command goes through (doctor's two,
    the MCP install hint, observaloop's broken-install hint), so a new plane lands in all of them
    at once. Host lookups happen only on RELEASE_POINTER — `home` from the running package's
    path, `frame` from the host enrolment — and both are injectable: `package_dir` is the
    running package's resolved directory, `frame` a zero-argument probe returning True, False,
    or None when it cannot tell.
    """
    plane = detect(package_dir=package_dir)
    if plane != RELEASE_POINTER:
        return describe(plane, pin=pin)
    pointer = release_pointer(package_dir or Path(__file__).resolve().parent)
    return describe(
        plane,
        pin=pin,
        frame=(frame or _frame_enrolled)(),
        home=pointer.home if pointer is not None else None,
    )


def _frame_enrolled() -> bool | None:
    """Whether this host holds a frame enrolment; None when its host config cannot be read.

    None, not True: `host_runtime_stage` fails closed to "frame" because it is about to ACT. Here
    the answer only chooses advice, so an unreadable config prints both switch forms with their
    condition instead of asserting one.
    """
    from . import host  # lazy: host config is read only on the release-pointer plane

    try:
        return bool(host.frame_enrolled())
    except Exception:  # noqa: BLE001 - an unreadable host config is "could not tell"
        return None


def running_from() -> str:
    """Where the running bh lives — the string doctor already renders, kept here so the plane and
    its evidence are read from one place."""
    return str(Path(sys.modules["beadhive"].__file__ or "").resolve().parent)


# ---- the release channel stamp (release-channels ADR, Decision 3; bh-6wfosk.3) ----------------
#
# A different question from the plane above: not HOW bh was installed but WHICH channel's bundle
# it came from. The flake's channel outputs, `packages.<system>.stable` and `.latest`, write one
# word into RELEASE_CHANNEL_STAMP beside this package's `__init__.py` at build time (flake.nix,
# `bhNativeWith`). Every other build carries no stamp: PyPI, `uv tool`, Homebrew, the installer,
# `packages.bh`, `packages.bh-native` and a source checkout are all UNSTAMPED.
#
# NOT CONFIGURABLE, by decision: no config key or environment variable sets or overrides it. An
# override would let a `stable` install claim `latest` and advise a one-way store migration. A
# stamp holding anything but a known channel is UNKNOWN: treated as unstamped, and reported by
# `bh doctor` so the bad build is visible.

#: The stamp's file name inside the installed `beadhive` package directory.
RELEASE_CHANNEL_STAMP = "RELEASE_CHANNEL"
#: The channels a stamp may name.
RELEASE_CHANNELS = ("stable", "latest")
STAMPED = "stamped"
UNSTAMPED = "unstamped"
UNKNOWN_STAMP = "unknown"


def release_channel(package_dir: Path | None = None) -> dict[str, str | None]:
    """The release channel this bh was built for, from the build-time stamp.

    ``{"release_channel": "stable" | "latest" | None, "release_channel_stamp": STAMPED |
    UNSTAMPED | UNKNOWN_STAMP, "release_channel_raw": <the stamp's text> | None}``.
    ``release_channel`` is None unless the stamp names a known channel; ``release_channel_raw``
    carries an unknown stamp's text so doctor can show it. Never raises: an unreadable stamp is
    an unknown one. `package_dir` is injected for tests; production passes none.
    """
    stamp = (package_dir or Path(__file__).resolve().parent) / RELEASE_CHANNEL_STAMP
    try:
        raw = stamp.read_text(encoding="utf-8").strip()
    except FileNotFoundError:
        return {
            "release_channel": None,
            "release_channel_stamp": UNSTAMPED,
            "release_channel_raw": None,
        }
    except (OSError, UnicodeDecodeError) as exc:
        return {
            "release_channel": None,
            "release_channel_stamp": UNKNOWN_STAMP,
            "release_channel_raw": f"<unreadable: {exc.__class__.__name__}>",
        }
    if raw in RELEASE_CHANNELS:
        return {
            "release_channel": raw,
            "release_channel_stamp": STAMPED,
            "release_channel_raw": raw,
        }
    return {
        "release_channel": None,
        "release_channel_stamp": UNKNOWN_STAMP,
        "release_channel_raw": raw,
    }


def describe_release_channel(info: dict[str, str | None]) -> str:
    """One line for `bh doctor`: the channel, ``unstamped``, or the unknown stamp named."""
    if info["release_channel_stamp"] == STAMPED:
        return f"release channel: {info['release_channel']}"
    if info["release_channel_stamp"] == UNKNOWN_STAMP:
        return (
            f"⚠ release channel stamp {info['release_channel_raw']!r} is not one of "
            f"{', '.join(RELEASE_CHANNELS)}: treated as unstamped (a build defect; move to "
            "a fixed build with `nix profile list`, then `nix profile upgrade <name>`)"
        )
    return "release channel: unstamped (not installed from a flake channel bundle)"
