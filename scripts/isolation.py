"""The isolation-runner port: profiles, adapter selection, and the ``bwrap`` and ``none`` adapters.

Epic bh-6wwwg3, bead bh-q41n0z. Every fenced validation run goes through one front door,
``scripts/isolate --profile <lane> -- cmd...``, which loads a profile from
``scripts/isolation-profiles.toml``, picks an adapter, and runs the command through it.
``scripts/hermetic.sh`` is now a thin shim over that front door with the ``gate`` profile, and the
adapters reproduce what hermetic.sh did flag for flag, minus the Pants binds (the guarantee
inventory G1-G21 and its proofs live in ``tests/test_isolation_contract.py`` and
``tests/harness/isolation_probe.py``).

**Stdlib only, and loaded by path.** The front door runs before ``uv`` and without an installed
``bh``, so this module imports nothing outside the standard library and ``scripts/isolate`` loads
it from the checkout by file path. It needs Python 3.11 or newer (``tomllib``).

**Placement (decision, bh-q41n0z).** The port lives in ``scripts/``, not in
``packages/beadhive-validation-broker`` as the analyst suggested. Two reasons:

* Impact selection. Every native attest key that runs through the fence (stateful, integration,
  demos, packages, bd-cli, hq-storage, root-composition) selects ``scripts/*``, which is how a
  hermetic.sh change re-proves all of them today. A module under
  ``packages/beadhive-validation-broker/*`` selects only ``packages`` and ``root-composition``,
  so a fence change there would skip the stateful, integration, demo, bd-cli and hq-storage
  lanes it changes: a fail-open selective gate. Keeping the port beside the shim keeps the
  impact identical without a hive config change.
* Import churn. ``scripts/`` is not part of the root ``beadhive`` import graph or any package,
  so the port adds no import-boundary exception and no root import cycle. Tests import it as
  ``scripts.isolation``.

The cost: root runtime code (``src/beadhive``) cannot import it, because ``scripts/`` is not
shipped in the wheel. Nothing needs to today; the fence applies its own policy at run time.

**Selection** (:func:`select_runner`), from the environment, failing closed:

========================  =================================================================
``BH_ISOLATION``          ``bwrap`` | ``container`` | ``none``; empty or unset = default.
                          Any other value is :class:`UnknownIsolationAdapter`.
``BH_HERMETIC=0``         alias for ``none`` (kept during migration), with the loud
                          ``DISABLED by BH_HERMETIC=0`` warning. Combined with
                          ``BH_ISOLATION=bwrap|container`` it is :class:`IsolationConflict`.
default                   ``bwrap`` when it is on ``PATH``; otherwise ``none`` with the loud
                          "bubblewrap (bwrap) is not on PATH" warning (macOS, G19).
``BH_ISOLATION=bwrap``    ``bwrap``; :class:`IsolationUnavailable` when it is not on ``PATH``
                          (an explicit request never degrades).
``BH_ISOLATION=container``  :class:`IsolationUnavailable`: the container adapter belongs to
                          spike bh-5okai.
========================  =================================================================

Every front-door error (usage, profile, selection, scratch) exits :data:`FRONT_DOOR_EXIT` (125)
before the command starts, printing ``isolate: <ErrorName>: <reason>``.

**The environment and the scratch root belong to the port (decision, bh-6lzzdj).** Every adapter
runs the command in the same environment, built here and nowhere else:

1. *The allow-list* (:func:`apply_env_policy`). Only the names in the profile's ``pass_env`` and
   the names under its ``pass_env_prefixes`` reach the command, minus its ``unset_env``. The
   policy lives in the profile file, which this stdlib module reads. It is the only copy: under
   the local validation engine, ``beadhive.validation_key_runner.key_environ`` applies the same
   profile, read from the same file of the checkout, to a key's unfenced steps (bh-07a74z), and
   keeps no list of its own. Before bh-6lzzdj the fence applied no allow-list, so the slots
   engine handed the whole host environment to the fence, credentials included.
   ``tests/test_validation_key_runner.py`` pins the ``gate`` allow-list as a superset of what a
   local-engine key used to receive, and proves a planted dummy credential invisible inside the
   fence on both engines.
2. *The front door's own marker.* ``scripts/isolate`` removes ``BH_ISOLATE_TRIED_PYTHONS`` (its
   interpreter re-exec record) before this module runs, so the command never sees it.
3. *The scratch root* (:func:`create_scratch`). One private ``bh-hermetic-*`` directory under the
   caller's ``TMPDIR`` (``/tmp`` when unset), created and write-checked before the command starts.
   When that fails (a CI runner's read-only ``/var/tmp``, a ``TMPDIR`` that does not exist) the
   run fails closed with :class:`IsolationScratchUnwritable` naming the path. It is removed once,
   on every trappable exit.
4. *The fence variables* (:func:`fence_variables`): ``HOME`` (the caller's), and ``TMPDIR`` and
   ``XDG_RUNTIME_DIR`` pointing at the scratch root. The ``bwrap`` adapter also sets the fence
   marker ``BH_HERMETIC_FENCE=1`` and the cache-locality variables.

The ``none`` adapter applies all four. It used to ``exec`` the command, which left nothing to
remove a scratch root, so it now supervises the command the way ``bwrap`` is supervised (its own
process group, INT/TERM/HUP tear the group down, the exit status passes through) and declares
G9 and G15 as well. It still sets no fence marker: the command is not fenced.

**The fence proof (bh-5s1ozj, trust ADR sections 6 and 7).** When ``BH_FENCE_PROOF`` names a
file, the adapter writes the run's proof there before the command starts: ``{state, mechanism,
checks: {flag, home_hidden, git_readonly, network_closed}, reasons, adapters, runs}``. The
``bwrap`` adapter runs the four checks INSIDE a fence built from the very arguments the command
runs under (:meth:`BwrapRunner.prove`): the fence marker is set, a marker planted in the real
``HOME`` is invisible, no file can be created in the repository's git dir, and the network
namespace holds only loopback. The state is ``fenced`` only when all four hold and the host names
a mechanism (:func:`fence_mechanism_of`: ``sysctl`` or ``apparmor`` on a GitHub runner); anything
else is ``unfenced`` with its reasons. It is asserted, never inferred from the setup's
``FENCE_STATE`` line or from bwrap having started. The ``none`` adapter runs no check and writes
``unfenced``. The legs of one key run merge into one proof under a lock
(:func:`record_fence_proof`): one unfenced leg makes the key unfenced. The variable is removed
from the command's environment, so a nested front door never writes the proof. A proof that
cannot be written is a warning, not a failure: a missing proof already reads as unfenced. A proof
path inside one of the fence's writable binds is refused before the command starts
(:class:`IsolationUsageError`): the command could rewrite it after the checks.

**The remote validator's fence (bh-08gx1e).** ``scripts/validate_runner.py fence`` loads THIS
module from the validator's own checkout and builds its fence around the checkout under test, so
the proof is the validator's, never the candidate's. It sets five :class:`IsolationSpec` fields:
no cache-locality helper, the container-runtime sockets masked, a private ``/run`` (no host unix
socket under it, the user's session bus included, is reachable), a new session, and (for the
setup's download-only containment) the host network kept.

**The front door hides ``/run`` too (bh-jye5h0).** A local ``scripts/isolate`` run sets three of
those five: the container-runtime sockets masked (:data:`CONTAINER_RUNTIME_SOCKETS`), a private
``/run`` and a new session. Without them a fenced local run could ``connect()`` to the user's
session bus or systemd manager (``systemd-run --user`` runs a command OUTSIDE the fence as the
host user) or to the docker socket, and push input into the caller's terminal. It is not a
profile field: no lane needs the host's runtime sockets, and a switch would only turn the fence
off. It keeps the cache-locality helper and the closed network, as before.

**Guarantees.** Adapters declare the guarantee ids (``G1``..``G21``) they provide. The capability
names, the wording and the one test per guarantee are the contract kit's
(``tests/harness/isolation_probe.py``); the kit skips a guarantee by its capability name when an
adapter does not declare it. G18 and G19 (the loud unfenced paths) are properties of the
selection, so the front door provides them whichever adapter is asked for
(:data:`SELECTION_GUARANTEES`).

**Deliberately not ported.** hermetic.sh bound ``~/.cache/nce`` and ``~/.cache/beadhive/pants``
writable for Pants (bh-1j3ei.2). Pants is being retired (bh-7a0ig0), so those two binds are
dropped here; a fenced Pants invocation now starts without its host bootstrap cache.

**Known behaviour delta: PEP 538 locale coercion.** The fenced environment starts from the front
door's own ``os.environ``. When the caller's locale is ``C`` or unset, the Python interpreter
running the front door coerces it at start-up and adds ``LC_CTYPE`` (``C.UTF-8`` or similar) to
its environment, so the fenced command can see an ``LC_CTYPE`` that hermetic.sh (bash) never set.
It is kept: ``LC_*`` is on the allow-list, and a UTF-8 ``LC_CTYPE`` is what the coercion is for.
"""

from __future__ import annotations

import json
import os
import secrets
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Protocol

__all__ = [
    "ADAPTER_NAMES",
    "BWRAP_GUARANTEES",
    "FENCE_CHECKS",
    "FENCE_MARKER",
    "FENCE_PROOF_ENV",
    "FENCE_PROOF_SCHEMA",
    "FRONT_DOOR_EXIT",
    "GUARANTEE_IDS",
    "MISSING_BWRAP_WARNING",
    "NONE_GUARANTEES",
    "PROFILES_FILE",
    "SCRATCH_PREFIX",
    "SELECTION_GUARANTEES",
    "BwrapHost",
    "BwrapPlan",
    "BwrapRunner",
    "IsolationConflict",
    "IsolationError",
    "IsolationProfile",
    "IsolationProfileError",
    "IsolationRunner",
    "IsolationScratchUnwritable",
    "IsolationSpec",
    "IsolationUnavailable",
    "IsolationUsageError",
    "LiveBwrapHost",
    "NoneRunner",
    "UnknownIsolationAdapter",
    "UnknownIsolationProfile",
    "apply_env_policy",
    "bwrap_usable",
    "create_scratch",
    "fence_mechanism_of",
    "fence_proof",
    "fence_variables",
    "inside_fence",
    "load_profiles",
    "main",
    "merge_fence_proofs",
    "opt_out_warning",
    "parse_args",
    "parse_probe_output",
    "profile_named",
    "record_fence_proof",
    "select_runner",
]

# The checked-in profile file, relative to the checkout.
PROFILES_FILE = "scripts/isolation-profiles.toml"
# The scratch directory prefix. ``beadhive.validation_run_root`` sweeps leaked ``bh-hermetic-*``
# directories, so the name is part of the contract, not a profile setting.
SCRATCH_PREFIX = "bh-hermetic-"
# Set inside the bwrap fence. The historical name is kept as the alias every caller reads today.
FENCE_MARKER = ("BH_HERMETIC_FENCE", "1")


def inside_fence(env: Mapping[str, str] | None = None) -> bool:
    """True iff ``env`` (default: this process) carries the fence marker the bwrap adapter sets.

    The one capability check callers use instead of spelling the historical marker variable. It
    reads the marker ONLY: it cannot tell a real fence from a leaked ``BH_HERMETIC_FENCE=1``.
    Today only the bwrap adapter sets the marker; an adapter that is added later and provides a
    fresh HOME has to set it (or this helper has to learn its marker) so that callers keep working.
    """
    name, value = FENCE_MARKER
    return (os.environ if env is None else env).get(name) == value


# A hang guard on the capability probe, not a tuning knob: a healthy probe returns at once.
BWRAP_PROBE_TIMEOUT_SECONDS = 30


def bwrap_usable(env: Mapping[str, str] | None = None) -> bool:
    """True iff a bwrap fence can be created from here: bwrap is on PATH and a mount-namespace probe
    succeeds. False when it is absent (macOS) or an outer sandbox denies the namespaces, which is
    how a test that nests a fence (inside a fence, or under another sandbox) skips by capability.
    """
    bwrap = shutil.which("bwrap", path=(os.environ if env is None else env).get("PATH", os.defpath))
    if sys.platform != "linux" or not bwrap:
        return False
    try:
        probe = subprocess.run(
            [bwrap, "--ro-bind", "/", "/", "--", "true"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
            timeout=BWRAP_PROBE_TIMEOUT_SECONDS,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False  # fail closed: a hung probe means no usable fence, never a hang here
    return probe.returncode == 0


# Exit status of every front-door failure (usage, profile, selection): the command never ran.
FRONT_DOOR_EXIT = 125
ADAPTER_NAMES = ("bwrap", "container", "none")
ISOLATION_ENV = "BH_ISOLATION"
HERMETIC_ENV = "BH_HERMETIC"

GUARANTEE_IDS = tuple(f"G{n}" for n in range(1, 22))
# Provided by the front door's selection, whichever adapter is asked for: the loud opt-out
# (G18) and the loud missing-runtime fallback (G19).
SELECTION_GUARANTEES = frozenset({"G18", "G19"})
# The bwrap adapter: every fence guarantee hermetic.sh provided.
BWRAP_GUARANTEES = frozenset(GUARANTEE_IDS) - SELECTION_GUARANTEES
# The none adapter runs the command unfenced, in the caller's working directory (no G20), under
# the port's environment (G17) with a private scratch TMPDIR (G9) that it removes on every
# trappable exit (G15); the exit status passes through (G16). Its process group is torn down on
# INT/TERM/HUP, but a descendant that starts its own session escapes that without a PID namespace,
# so it does not claim G14.
NONE_GUARANTEES = frozenset({"G9", "G15", "G16", "G17"})

MISSING_BWRAP_WARNING = (
    "⚠ hermetic: bubblewrap (bwrap) is not on PATH — running UNFENCED.\n"
    "  bwrap is Linux-only. On this platform the suite CAN write to your real HOME,\n"
    "  git config and hive state; see bh-njdxk for what that cost last time.\n"
    "  There is NO CI safety net: this repo's workflows are release-only and run no\n"
    "  tests, so an unfenced run here is the only run there is."
)

_FENCE_SIGNALS = (
    (signal.SIGINT, 2),
    (signal.SIGTERM, 15),
    (signal.SIGHUP, 1),
)
# hermetic.sh's bounded escalation: up to 20 x 50 ms for cooperative shutdown, then SIGKILL.
_TEARDOWN_POLLS = 20
_TEARDOWN_POLL_SECONDS = 0.05
#: ``prctl`` option (linux/prctl.h): orphaned descendants re-parent to this process, not init.
_PR_SET_CHILD_SUBREAPER = 36

USAGE = "usage: scripts/isolate --profile <name> -- <command> [args...]"


# ---- errors -----------------------------------------------------------------------------------


class IsolationError(Exception):
    """A front-door failure. The command did not start."""


class IsolationUsageError(IsolationError):
    """The front door was called without ``--profile <name> -- <command>``."""


class UnknownIsolationAdapter(IsolationError):
    """``BH_ISOLATION`` names no adapter."""


class UnknownIsolationProfile(IsolationError):
    """``--profile`` names no profile in the profile file."""


class IsolationProfileError(IsolationError):
    """The profile file is missing, unreadable, or does not match the schema."""


class IsolationUnavailable(IsolationError):
    """The requested adapter cannot run on this host or is not implemented."""


class IsolationConflict(IsolationError):
    """``BH_HERMETIC=0`` together with a fencing ``BH_ISOLATION``."""


class IsolationScratchUnwritable(IsolationError):
    """The private scratch root could not be created, or written, under the caller's TMPDIR."""


# ---- profiles ---------------------------------------------------------------------------------

_PROFILE_SCHEMA = 1
_NETWORKS = ("loopback",)


@dataclass(frozen=True)
class IsolationProfile:
    """One lane's isolation policy. Field meanings are documented in the profile file."""

    name: str
    description: str
    network: str
    pass_env: tuple[str, ...]
    pass_env_prefixes: tuple[str, ...]
    unset_env: tuple[str, ...]
    readonly_checkout_state: tuple[str, ...]
    toolchain_home_dirs: tuple[str, ...]


_PROFILE_FIELDS = {
    "description": str,
    "network": str,
    "pass_env": list,
    "pass_env_prefixes": list,
    "unset_env": list,
    "readonly_checkout_state": list,
    "toolchain_home_dirs": list,
}


def _relative_paths(where: str, key: str, values: list) -> tuple[str, ...]:
    paths = []
    for value in values:
        if not isinstance(value, str) or not value:
            raise IsolationProfileError(f"{where}.{key}: every entry must be a non-empty string")
        parts = value.split("/")
        if value.startswith("/") or ".." in parts or "" in parts:
            raise IsolationProfileError(
                f"{where}.{key}: {value!r} must be a plain relative path (no '/', '..', '//')"
            )
        paths.append(value)
    return tuple(paths)


def _profile(name: str, table: object) -> IsolationProfile:
    where = f"profiles.{name}"
    if not isinstance(table, dict):
        raise IsolationProfileError(f"{where} must be a table")
    missing = sorted(set(_PROFILE_FIELDS) - set(table))
    unknown = sorted(set(table) - set(_PROFILE_FIELDS))
    if missing or unknown:
        raise IsolationProfileError(f"{where}: missing fields {missing}, unknown fields {unknown}")
    for key, kind in _PROFILE_FIELDS.items():
        if not isinstance(table[key], kind):
            raise IsolationProfileError(f"{where}.{key} must be a {kind.__name__}")
    if table["network"] not in _NETWORKS:
        raise IsolationProfileError(
            f"{where}.network: {table['network']!r} is not supported (supported: {_NETWORKS})"
        )
    for key in ("pass_env", "pass_env_prefixes", "unset_env"):
        # A prefix is checked like a name, so "" (which would pass everything) is refused too.
        if not all(isinstance(n, str) and n.isidentifier() for n in table[key]):
            raise IsolationProfileError(f"{where}.{key}: every entry must be a variable name")
    return IsolationProfile(
        name=name,
        description=table["description"],
        network=table["network"],
        pass_env=tuple(table["pass_env"]),
        pass_env_prefixes=tuple(table["pass_env_prefixes"]),
        unset_env=tuple(table["unset_env"]),
        readonly_checkout_state=_relative_paths(
            where, "readonly_checkout_state", table["readonly_checkout_state"]
        ),
        toolchain_home_dirs=_relative_paths(
            where, "toolchain_home_dirs", table["toolchain_home_dirs"]
        ),
    )


def load_profiles(path: str | os.PathLike[str]) -> dict[str, IsolationProfile]:
    """Every profile in *path*, validated. Unknown or missing fields fail closed."""
    import tomllib

    try:
        with open(path, "rb") as handle:
            document = tomllib.load(handle)
    except OSError as exc:
        raise IsolationProfileError(f"cannot read {path}: {exc.strerror or exc}") from None
    except tomllib.TOMLDecodeError as exc:
        raise IsolationProfileError(f"{path} is not valid TOML: {exc}") from None
    unknown = sorted(set(document) - {"schema", "profiles"})
    if unknown:
        raise IsolationProfileError(f"{path}: unknown top-level keys {unknown}")
    if document.get("schema") != _PROFILE_SCHEMA:
        raise IsolationProfileError(f"{path}: schema must be {_PROFILE_SCHEMA}")
    profiles = document.get("profiles")
    if not isinstance(profiles, dict) or not profiles:
        raise IsolationProfileError(f"{path}: no [profiles.<name>] tables")
    return {name: _profile(name, table) for name, table in profiles.items()}


def profile_named(path: str | os.PathLike[str], name: str) -> IsolationProfile:
    profiles = load_profiles(path)
    try:
        return profiles[name]
    except KeyError:
        known = ", ".join(sorted(profiles))
        raise UnknownIsolationProfile(f"no isolation profile {name!r} (known: {known})") from None


def apply_env_policy(profile: IsolationProfile, env: Mapping[str, str]) -> dict[str, str]:
    """The part of *env* the profile's allow-list passes: names in ``pass_env`` or under one of
    ``pass_env_prefixes``, never one in ``unset_env`` (bh-c23lc: the caller's validation policy is
    not part of the tree under test). Applied before every exit path, fenced or not (bh-6lzzdj)."""
    prefixes = profile.pass_env_prefixes
    return {
        name: value
        for name, value in env.items()
        if (name in profile.pass_env or name.startswith(prefixes)) and name not in profile.unset_env
    }


# ---- the scratch root and the fence variables ------------------------------------------------

_WRITE_CHECK = ".isolate-write-check"


def create_scratch(tmpdir: str) -> str:
    """A fresh private ``bh-hermetic-*`` directory under *tmpdir*, the caller's ``TMPDIR``
    (``/tmp`` when empty), proven writable, or :class:`IsolationScratchUnwritable` naming the path.
    The caller removes it. It lives outside any tmpfs ``$HOME``: pytest's tmp tree is far too big
    for RAM."""
    root = tmpdir or "/tmp"
    try:
        scratch = tempfile.mkdtemp(prefix=SCRATCH_PREFIX, dir=root)
    except OSError as exc:
        raise IsolationScratchUnwritable(
            f"cannot create the scratch root under TMPDIR={root}: {exc.strerror or exc}"
        ) from None
    probe = os.path.join(scratch, _WRITE_CHECK)
    try:
        with open(probe, "w") as handle:
            handle.write("isolate\n")
        os.unlink(probe)
    except OSError as exc:
        shutil.rmtree(scratch, ignore_errors=True)
        raise IsolationScratchUnwritable(
            f"the scratch root {scratch} is not writable: {exc.strerror or exc}"
        ) from None
    return scratch


def fence_variables(env: Mapping[str, str], scratch: str) -> dict[str, str]:
    """What every adapter sets after the allow-list: the caller's ``HOME``, and ``TMPDIR`` and
    ``XDG_RUNTIME_DIR`` on the scratch root. ``just`` chooses ``XDG_RUNTIME_DIR`` ahead of
    ``TMPDIR`` for shebang recipe scripts, and the host's ``/run/user`` is read-only in a fence."""
    variables = {"TMPDIR": scratch, "XDG_RUNTIME_DIR": scratch}
    if env.get("HOME"):
        variables["HOME"] = env["HOME"]
    return variables


# ---- the fence proof (bh-5s1ozj) --------------------------------------------------------------

# The run's fence proof goes to the file this variable names, when it is set (opt-in: unset, no
# check runs and nothing is written). The front door reads it before the allow-list and removes it
# from the command's environment, so a nested front door never sees it.
FENCE_PROOF_ENV = "BH_FENCE_PROOF"
FENCE_PROOF_SCHEMA = "beadhive.fence-proof/v1"
# The four checks of the trust ADR, section 6 (bh-q442v's fence.py), in its order.
FENCE_CHECKS = ("flag", "home_hidden", "git_readonly", "network_closed")
# A hang guard on the in-fence probe, not a tuning knob: a healthy probe returns at once.
FENCE_PROBE_TIMEOUT_SECONDS = 60
# Ubuntu's switch for unprivileged user namespaces (bh-q442v). Absent on kernels without it.
APPARMOR_USERNS_SYSCTL = "/proc/sys/kernel/apparmor_restrict_unprivileged_userns"
_PROBE_FILE_PREFIX = ".bh-fence-proof-"
_CHECK_RESULTS = {"pass": True, "fail": False}

# Runs INSIDE the fence: ``sh -c <this> fence-proof <token> <home marker> <git dir>...``. POSIX sh
# and shell builtins only, so it needs nothing from the checkout or the host toolchain. One
# ``<check>=pass|fail|skip`` line per check; ``skip`` (and anything unparsable) means not asserted.
#
# * flag: the fence marker is set.
# * home_hidden: a marker the port planted in the real HOME, just before, is not visible.
# * git_readonly: no file can be created in any of the repository's git dirs, each visible as a
#   directory (a hidden one is not asserted).
# * network_closed: the network namespace holds no interface but loopback, so there is no route
#   out and every outbound connection is refused (ENETUNREACH) without a packet or a timeout.
_FENCE_PROBE_SCRIPT = (
    """
token=$1; home_marker=$2; shift 2
if [ "${@MARKER@:-}" = "@VALUE@" ]; then echo flag=pass; else echo flag=fail; fi
if [ -z "$home_marker" ]; then echo home_hidden=skip
elif [ -e "$home_marker" ]; then echo home_hidden=fail
else echo home_hidden=pass; fi
if [ "$#" -eq 0 ]; then git=skip; else git=pass; fi
for dir in "$@"; do
    if [ ! -d "$dir" ]; then [ "$git" = fail ] || git=skip; continue; fi
    if ( : >"$dir/@PREFIX@$token" ) 2>/dev/null; then rm -f "$dir/@PREFIX@$token"; git=fail; fi
done
echo "git_readonly=$git"
if [ -r /proc/net/dev ]; then
    net=pass; n=0
    while IFS= read -r line; do
        n=$((n + 1)); [ "$n" -le 2 ] && continue
        name=${line%%:*}; name=${name##* }
        [ "$name" = lo ] || net=fail
    done </proc/net/dev
    echo "network_closed=$net"
else
    echo network_closed=skip
fi
""".replace("@MARKER@", FENCE_MARKER[0])
    .replace("@VALUE@", FENCE_MARKER[1])
    .replace("@PREFIX@", _PROBE_FILE_PREFIX)
)


def fence_mechanism_of(setuid_root: bool, restrict_userns: str | None) -> str | None:
    """The name of what lets bwrap create its namespaces on this host, or None when unknown.

    *setuid_root* is whether the bwrap binary is setuid root; *restrict_userns* is the content of
    :data:`APPARMOR_USERNS_SYSCTL` (None when the file does not exist, ``""`` when it could not be
    read). ``setuid`` wins; otherwise ``userns`` (no AppArmor restriction on this kernel),
    ``sysctl`` (the restriction is switched off, as the GitHub runner setup does) or ``apparmor``
    (the restriction holds, so a profile grants bwrap ``userns``). The name is only half the
    proof: the fence counts only when the four checks hold inside it as well.
    """
    if setuid_root:
        return "setuid"
    return {None: "userns", "0": "sysctl", "1": "apparmor"}.get(restrict_userns)


def parse_probe_output(stdout: str) -> dict[str, bool | None]:
    """``{check: True | False | None}`` from the probe's lines; a check not reported is None."""
    checks: dict[str, bool | None] = dict.fromkeys(FENCE_CHECKS)
    for line in stdout.splitlines():
        name, _, result = line.strip().partition("=")
        if name in checks:
            checks[name] = _CHECK_RESULTS.get(result)
    return checks


def _unique(items: Iterable[str]) -> list[str]:
    return list(dict.fromkeys(items))


def _is_name(value: object) -> bool:
    return (
        isinstance(value, str)
        and 0 < len(value) <= 128
        and value[0].isalnum()
        and value.isascii()
        and all(ch.isalnum() or ch in "._-" for ch in value)
    )


def _proof(
    adapters: Sequence[str],
    mechanism: str | None,
    checks: Mapping[str, object],
    reasons: Iterable[str],
    runs: int,
) -> dict:
    """The proof document. ``fenced`` only when a mechanism is named, all four checks hold and
    nothing else gave a reason; otherwise ``unfenced``, with every reason."""
    checks = {
        name: value if isinstance(value, bool) else None
        for name, value in ((name, checks.get(name)) for name in FENCE_CHECKS)
    }
    mechanism = mechanism if _is_name(mechanism) else None
    derived = list(reasons)
    if mechanism is None:
        derived.append("no fence mechanism")
    for name, value in checks.items():
        if value is False:
            derived.append(f"check {name} failed")
        elif value is None:
            derived.append(f"check {name} was not asserted")
    derived = _unique(derived)
    return {
        "schema": FENCE_PROOF_SCHEMA,
        "state": "unfenced" if derived else "fenced",
        "mechanism": mechanism,
        "checks": checks,
        "reasons": derived,
        "adapters": _unique(adapters),
        "runs": runs,
    }


def fence_proof(
    adapter: str,
    mechanism: str | None,
    checks: Mapping[str, object],
    reasons: Iterable[str] = (),
) -> dict:
    """One run's proof: *adapter*'s *mechanism* and the *checks* asserted inside its fence."""
    return _proof([adapter], mechanism, checks, reasons, 1)


def _combine(earlier: object, later: object) -> bool | None:
    if earlier is False or later is False:
        return False
    return True if earlier is True and later is True else None


def merge_fence_proofs(earlier: Mapping, later: Mapping) -> dict:
    """The proof of a key run whose fenced legs gave *earlier* and then *later*: fenced only when
    every leg was, under one mechanism. A failed check in any leg fails it for the run."""
    first, second = earlier.get("mechanism"), later.get("mechanism")
    reasons = [*earlier.get("reasons", []), *later.get("reasons", [])]
    mechanism = first
    if first != second:
        mechanism = None
        reasons.append(f"the legs disagree on the mechanism: {first or 'none'}, {second or 'none'}")
    checks = {
        name: _combine(earlier.get("checks", {}).get(name), later.get("checks", {}).get(name))
        for name in FENCE_CHECKS
    }
    adapters = [*earlier.get("adapters", []), *later.get("adapters", [])]
    runs = earlier.get("runs", 1) + later.get("runs", 1)
    return _proof(adapters, mechanism, checks, reasons, runs)


def _recorded(text: str, path: str) -> dict:
    """An earlier leg's proof read back, or an unfenced stand-in when it does not parse."""
    try:
        document = json.loads(text)
    except ValueError:
        document = None
    valid = (
        isinstance(document, dict)
        and document.get("schema") == FENCE_PROOF_SCHEMA
        and isinstance(document.get("checks"), dict)
        and isinstance(document.get("reasons"), list)
        and all(isinstance(reason, str) for reason in document["reasons"])
        and isinstance(document.get("adapters"), list)
        and all(isinstance(adapter, str) for adapter in document["adapters"])
        and isinstance(document.get("runs"), int)
        and not isinstance(document.get("runs"), bool)
        and document["runs"] >= 1
    )
    if not valid:
        return _proof([], None, {}, [f"an earlier fence proof in {path} is unreadable"], 1)
    return _proof(
        document["adapters"],
        document.get("mechanism"),
        document["checks"],
        document["reasons"],
        document["runs"],
    )


def record_fence_proof(path: str, proof: Mapping) -> dict:
    """Write *proof* to *path*, merged with the proof an earlier leg of the same key run left
    there, under an exclusive lock so concurrent legs cannot lose each other's results. Returns
    what was written. Raises OSError when *path* cannot be written."""
    import fcntl

    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o644)
    # errors="replace": an earlier file that is not UTF-8 reads as unreadable JSON, never a crash.
    with os.fdopen(fd, "r+", encoding="utf-8", errors="replace") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        earlier = handle.read()
        merged = merge_fence_proofs(_recorded(earlier, path), proof) if earlier.strip() else proof
        handle.seek(0)
        handle.truncate()
        handle.write(json.dumps(merged, indent=2, sort_keys=True) + "\n")
        handle.flush()
    return dict(merged)


def _report_fence_proof(path: str, proof: Mapping) -> None:
    """Record *proof* in *path*; a proof that cannot be written is a warning, never a failed run:
    a missing proof already reads as unfenced."""
    try:
        written = record_fence_proof(path, proof)
    except OSError as exc:
        print(
            f"isolate: cannot record the fence proof in {path}: {exc.strerror or exc}",
            file=sys.stderr,
            flush=True,
        )
        return
    if written["state"] != "fenced":
        reasons = "; ".join(written["reasons"])
        print(f"⚠ isolate: fence proof: unfenced ({reasons})", file=sys.stderr, flush=True)


# ---- the port ---------------------------------------------------------------------------------


@dataclass(frozen=True)
class IsolationSpec:
    """What to run and under which policy.

    ``checkout`` is the checkout under test as the caller named it (a logical path, symlinks
    kept, like hermetic.sh's ``pwd``). ``env`` is the caller's environment after the profile's
    allow-list (:func:`apply_env_policy`). The adapter derives every bind (reports, caches,
    toolchain) from these three, creates the scratch root (:func:`create_scratch`) under
    ``tmpdir``, the caller's ``TMPDIR`` taken before the allow-list (empty means ``/tmp``), and
    sets the fence variables (:func:`fence_variables`) before the command starts.

    ``proof`` is the absolute path the run's fence proof goes to (:data:`FENCE_PROOF_ENV`), or
    empty for no proof. The adapter records it before the command starts
    (:func:`record_fence_proof`).

    The last five fields came with the remote validator's own fence (bh-08gx1e,
    ``scripts/validate_runner.py fence``), which sets all five; the front door (:func:`main`)
    sets ``masked``, ``private_run`` and ``new_session`` (bh-jye5h0). ``cache_locality``
    False skips the cache-locality helper, which runs Python from the checkout under test
    OUTSIDE the fence (the validator never runs candidate code unfenced). ``share_network`` True
    keeps the host network: a containment for a step that must download (the setup's
    ``uv sync``), never a fence a proof can call fenced (its ``network_closed`` check fails).
    ``masked`` names host paths hidden behind ``/dev/null`` when they exist: the container
    runtime sockets, which would otherwise hand a fenced process the host. ``private_run`` True
    lays a tmpfs over ``/run`` (and so ``/var/run``): a read-only bind still lets a process
    ``connect()`` to every host unix socket under it -- the user's session bus and systemd
    manager (``systemd-run --user`` runs a command OUTSIDE the fence as the host user), the
    system bus, the gpg agent -- so both fences hide them all, and re-bind only the
    resolver file ``/etc/resolv.conf`` points into, read-only, so a download containment keeps
    DNS. ``new_session`` True detaches the command from the caller's terminal (``setsid``), so
    it cannot push input into it (``TIOCSTI``).
    """

    command: tuple[str, ...]
    checkout: str
    profile: IsolationProfile
    env: Mapping[str, str]
    tmpdir: str = ""
    proof: str = ""
    cache_locality: bool = True
    share_network: bool = False
    masked: tuple[str, ...] = ()
    private_run: bool = False
    new_session: bool = False


class IsolationRunner(Protocol):
    """An isolation adapter."""

    name: str

    def capabilities(self) -> frozenset[str]:
        """The guarantee ids (``G1``..``G21``) this adapter provides."""
        ...

    def run(self, spec: IsolationSpec) -> int:
        """Run ``spec.command`` isolated; return its exit status (or exec it)."""
        ...


# ---- the none adapter -------------------------------------------------------------------------


def opt_out_warning(source: str, checkout: str) -> str:
    return f"⚠ hermetic: DISABLED by {source} — this run may write outside {checkout}"


@dataclass(frozen=True)
class NoneRunner:
    """No isolation: warn loudly, then run the command unfenced in the caller's cwd.

    hermetic.sh's two unfenced paths ran ``exec "$@"``. This adapter keeps their cwd and their
    loud warning, but applies the port's environment (the allow-list and the fence variables, no
    fence marker) and a private scratch ``TMPDIR`` (bh-6lzzdj), so it supervises the command to
    remove that scratch root afterwards: its own process group, INT/TERM/HUP teardown, the exit
    status passed through (``128 + n`` for a signal). 127/126 when the command cannot start.
    """

    warning: str
    name: str = "none"

    def capabilities(self) -> frozenset[str]:
        return NONE_GUARANTEES

    def run(self, spec: IsolationSpec) -> int:
        scratch = create_scratch(spec.tmpdir)
        fence = _FenceLifecycle(scratch)
        fence.install()
        try:
            print(self.warning, file=sys.stderr, flush=True)
            if spec.proof:
                # Nothing is fenced, so nothing is asserted: no check runs (none would touch the
                # real HOME or .git for a foregone answer), and the proof is unfenced.
                reason = f"the {self.name} adapter runs the command without a fence"
                _report_fence_proof(spec.proof, fence_proof(self.name, None, {}, [reason]))
            env = {**spec.env, **fence_variables(spec.env, scratch)}
            program = spec.command[0]
            path = program if "/" in program else shutil.which(program, path=env.get("PATH"))
            if path is None:
                print(f"isolate: {program}: No such file or directory", file=sys.stderr)
                return 127
            try:
                return fence.spawn_and_wait(path, list(spec.command), env)
            except OSError as exc:
                print(f"isolate: {program}: {exc.strerror or exc}", file=sys.stderr)
                return 127 if isinstance(exc, FileNotFoundError) else 126
        finally:
            fence.close()


# ---- the bwrap adapter ------------------------------------------------------------------------


class BwrapHost(Protocol):
    """The host facts the bwrap argv depends on. Injected so the argv is testable."""

    def exists(self, path: str) -> bool: ...

    def isdir(self, path: str) -> bool: ...

    def isfile(self, path: str) -> bool: ...

    def executable(self, path: str) -> bool: ...

    def realpath(self, path: str) -> str: ...

    def which(self, name: str, env: Mapping[str, str]) -> str | None: ...

    def git_common_dir(self, checkout: str, env: Mapping[str, str]) -> str: ...

    def cache_locality(
        self, python: str, application: str, checkout: str, target: str, env: Mapping[str, str]
    ) -> list[str]: ...

    def fence_mechanism(self, bwrap: str) -> str | None: ...

    def run_fence_probe(self, argv: Sequence[str], env: Mapping[str, str]) -> tuple[int, str]: ...


class LiveBwrapHost:
    """The real host."""

    def exists(self, path: str) -> bool:
        return os.path.exists(path)

    def isdir(self, path: str) -> bool:
        return os.path.isdir(path)

    def isfile(self, path: str) -> bool:
        return os.path.isfile(path)

    def executable(self, path: str) -> bool:
        return os.access(path, os.X_OK)

    def realpath(self, path: str) -> str:
        return os.path.realpath(path)

    def which(self, name: str, env: Mapping[str, str]) -> str | None:
        return shutil.which(name, path=env.get("PATH", os.defpath))

    def git_common_dir(self, checkout: str, env: Mapping[str, str]) -> str:
        try:
            result = subprocess.run(
                ["git", "rev-parse", "--git-common-dir"],
                cwd=checkout,
                env=dict(env),
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                check=False,
            )
        except OSError:
            return ""
        return result.stdout.decode(errors="surrogateescape").rstrip("\n")

    def cache_locality(
        self, python: str, application: str, checkout: str, target: str, env: Mapping[str, str]
    ) -> list[str]:
        pythonpath = f"{checkout}/src"
        if env.get("PYTHONPATH"):
            pythonpath += f":{env['PYTHONPATH']}"
        argv = [python, "-m", "beadhive.cache_locality", application, checkout]
        argv += ["--target", target, "--format", "lines"]
        try:
            result = subprocess.run(
                argv,
                env={**env, "PYTHONPATH": pythonpath},
                stdout=subprocess.PIPE,
                check=False,
            )
        except OSError:
            return []
        # bash `mapfile -t`: one element per line, a final partial line included.
        lines = result.stdout.decode(errors="surrogateescape").split("\n")
        if lines and lines[-1] == "":
            lines.pop()
        return lines

    def fence_mechanism(self, bwrap: str) -> str | None:
        try:
            info = os.stat(bwrap)
        except OSError:
            return None
        setuid_root = bool(info.st_mode & 0o4000) and info.st_uid == 0
        try:
            with open(APPARMOR_USERNS_SYSCTL, encoding="ascii") as handle:
                restrict: str | None = handle.read().strip()
        except FileNotFoundError:
            restrict = None
        except (OSError, ValueError):
            restrict = ""
        return fence_mechanism_of(setuid_root, restrict)

    def run_fence_probe(self, argv: Sequence[str], env: Mapping[str, str]) -> tuple[int, str]:
        """Run the probe; (exit status, stdout). A probe that cannot start or hangs is
        ``(-1, "")``: nothing asserted."""
        try:
            result = subprocess.run(
                list(argv),
                env=dict(env),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                timeout=FENCE_PROBE_TIMEOUT_SECONDS,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            return -1, ""
        return result.returncode, result.stdout.decode(errors="replace")


@dataclass(frozen=True)
class BwrapPlan:
    """The bwrap arguments (without the command) and the warnings to print before spawning."""

    args: tuple[str, ...]
    warnings: tuple[str, ...]


def _dirs(path: str) -> list[str]:
    """``--dir`` for every component of absolute *path*, in order: recreates a destination the
    tmpfs ``/tmp`` or ``$HOME`` overlay hid, ahead of a later bind onto it."""
    args, dest = [], ""
    for component in path.removeprefix("/").split("/"):
        if component:
            dest = f"{dest}/{component}"
            args += ["--dir", dest]
    return args


def _writable_binds(args: Sequence[str]) -> list[str]:
    """The destination of every writable ``--bind`` in a bwrap argv (``--ro-bind`` excluded)."""
    return [args[i + 2] for i, arg in enumerate(args[:-2]) if arg == "--bind"]


def _within(path: str, root: str) -> bool:
    """Whether absolute *path* is *root* or under it (both already resolved)."""
    return path == root or path.startswith(root.rstrip("/") + "/")


#: The host's runtime directory, hidden by a ``private_run`` fence's tmpfs.
RUN_DIR = "/run"
#: The resolver configuration, the one file a ``private_run`` fence re-binds from under ``/run``.
RESOLV_CONF = "/etc/resolv.conf"


def _private_run(host: BwrapHost) -> list[str]:
    """A tmpfs ``/run`` (no host socket under it stays reachable), then the file
    ``/etc/resolv.conf`` resolves to, read-only, when it lives there (systemd-resolved's stub)."""
    args = ["--tmpfs", RUN_DIR]
    resolver = host.realpath(RESOLV_CONF)
    if _within(resolver, RUN_DIR) and host.exists(resolver):
        args += ["--ro-bind", resolver, resolver]
    return args


def _cache_application(command: Sequence[str]) -> tuple[str, str] | None:
    """hermetic.sh's ``case " $* "``: pnpm wins over uv; a bare word match on the joined argv."""
    joined = " " + " ".join(command) + " "
    if " pnpm " in joined:
        return "pnpm", "node_modules"
    if " uv " in joined:
        return "uv", ".venv"
    return None


@dataclass(frozen=True)
class BwrapRunner:
    """bubblewrap, exactly as hermetic.sh ran it.

    Read-only host root, writable checkout and scratch, ``.git``/``.beads`` and a linked
    worktree's common dir read-only, tmpfs ``$HOME`` and ``/tmp``, fresh ``/dev`` and ``/proc``,
    every namespace unshared (loopback up, no egress), ``--die-with-parent``. bwrap runs in its
    own process group; INT/TERM/HUP tear the group down (bounded escalation to SIGKILL), the
    scratch tree is removed exactly once on every trappable exit, and the exit status passes
    through (``128 + n`` for a signal).
    """

    bwrap: str
    host: BwrapHost = field(default_factory=LiveBwrapHost)
    name: str = "bwrap"

    def capabilities(self) -> frozenset[str]:
        return BWRAP_GUARANTEES

    def plan(self, spec: IsolationSpec, scratch: str) -> BwrapPlan:
        host, env, repo = self.host, spec.env, spec.checkout
        home = env.get("HOME")
        if not home:
            raise IsolationUnavailable("HOME is not set; the bwrap fence overlays it with a tmpfs")
        fenced = fence_variables(env, scratch)
        warnings: list[str] = []
        # fmt: off
        args = [
            "--ro-bind", "/", "/",
            "--dev", "/dev",
            "--proc", "/proc",
            "--tmpfs", "/tmp",
            # The validator's fence (bh-08gx1e): every host socket under /run hidden, ahead of
            # the binds below so none of them is hidden with it.
            *(_private_run(host) if spec.private_run else []),
            "--tmpfs", home,
            "--bind", scratch, scratch,
            "--bind", repo, repo,
            "--unshare-all",  # network = "loopback": every namespace, loopback up, no egress
            "--die-with-parent",
            *(["--new-session"] if spec.new_session else []),
            # The fence variables (fence_variables): HOME, then TMPDIR and XDG_RUNTIME_DIR on the
            # writable private scratch.
            "--setenv", "HOME", fenced["HOME"],
            "--setenv", "TMPDIR", fenced["TMPDIR"],
            "--setenv", "XDG_RUNTIME_DIR", fenced["XDG_RUNTIME_DIR"],
            "--setenv", *FENCE_MARKER,
            "--chdir", repo,
        ]
        # fmt: on

        # The validation runner's report drop zone: recreated after the /tmp and $HOME overlays,
        # then bound writable.
        reports = env.get("BH_TEST_REPORT_DIR", "")
        if reports and host.isdir(reports):
            real = host.realpath(reports)
            args += _dirs(real) + ["--bind", real, real]

        # Cache locality: resolved before the overlays hide the host cache, rebound after them.
        selected = _cache_application(spec.command) if spec.cache_locality else None
        lines: list[str] = []
        if selected is not None:
            application, target_dir = selected
            python = f"{repo}/.venv/bin/python"
            if not host.executable(python):
                python = host.which("python3", env) or ""
            if python:
                target = f"{repo}/{target_dir}"
                lines = host.cache_locality(python, application, repo, target, env)
        if len(lines) >= 2:
            cache, link_mode = lines[0], lines[1]
            if host.isdir(cache):
                args += _dirs(cache) + ["--bind", cache, cache]
                if selected is not None and selected[0] == "uv":
                    args += [
                        "--setenv",
                        "UV_CACHE_DIR",
                        cache,
                        "--setenv",
                        "UV_LINK_MODE",
                        link_mode,
                    ]
                else:
                    args += ["--setenv", "PNPM_CONFIG_STORE_DIR", cache]
                    args += ["--setenv", "PNPM_CONFIG_PACKAGE_IMPORT_METHOD", link_mode]
                    args += ["--setenv", "npm_config_store_dir", cache]
                    args += ["--setenv", "npm_config_package_import_method", link_mode]
            else:
                warnings.append(f"⚠ cache locality: selected cache path does not exist: {cache}")
            detail = lines[2] if len(lines) > 2 else ""
            if link_mode == "copy" or "fallback" in detail:
                warnings.append(f"⚠ cache locality: {detail or 'copy fallback selected'}")

        # The checkout's own git and bead state is read-only (bh-njdxk): the suite may write in
        # the checkout, never its history, config, hooks or bead store.
        for state in spec.profile.readonly_checkout_state:
            path = f"{repo}/{state}"
            if host.exists(path):
                args += ["--ro-bind", path, path]

        # A linked worktree's `.git` is a gitdir pointer into the main clone's common dir, which
        # the tmpfs $HOME may hide: bind it read-only too (bh-gsg8x).
        common = self._linked_common_dir(spec)
        if common:
            args += ["--ro-bind", common, common]

        # The toolchain, re-bound read-only after the tmpfs $HOME hid it (never all of ~/.local:
        # ~/.local/share/beadhive holds real bh and bd state).
        for rel in spec.profile.toolchain_home_dirs:
            path = f"{home}/{rel}"
            if host.exists(path):
                args += ["--ro-bind", path, path]

        # rustup's toolchains and the cargo proxy binaries, read-only (bh-3aosny).
        rustup = env.get("RUSTUP_HOME") or f"{home}/.rustup"
        cargo = env.get("CARGO_HOME") or f"{home}/.cargo"
        for path in (rustup, f"{cargo}/bin"):
            if host.isdir(path):
                args += ["--ro-bind", path, path]

        # uv's download cache stays writable (uv locks it on every run) unless cache locality
        # already rebound a cache for a uv or pnpm command.
        uv_cache = f"{home}/.cache/uv"
        if (selected is None or selected[0] == "uv") and len(lines) < 2 and host.exists(uv_cache):
            args += ["--bind", uv_cache, uv_cache]

        # The remote validator's own fence (bh-08gx1e): the host paths it hides, last, so no
        # earlier bind re-exposes them, and the host network for a download-only containment.
        for path in _unique(host.realpath(path) for path in spec.masked if host.exists(path)):
            if not (spec.private_run and _within(path, RUN_DIR)):  # already hidden by the tmpfs
                args += ["--ro-bind", "/dev/null", path]
        if spec.share_network:
            args += ["--share-net"]

        return BwrapPlan(tuple(args), tuple(warnings))

    def _linked_common_dir(self, spec: IsolationSpec) -> str:
        """A linked worktree's git common dir (real path), or "" for a main clone or none."""
        host, repo = self.host, spec.checkout
        if not host.isfile(f"{repo}/.git"):
            return ""
        common = host.git_common_dir(repo, spec.env)
        if common and not common.startswith("/"):
            common = f"{repo}/{common}"
        return host.realpath(common) if common and host.isdir(common) else ""

    def _git_dirs(self, spec: IsolationSpec) -> list[str]:
        """The repository's git dirs the ``git_readonly`` check writes to: ``.git`` itself, or a
        linked worktree's common dir (its own gitdir lives under it)."""
        dotgit = f"{spec.checkout}/.git"
        if self.host.isdir(dotgit):
            return [dotgit]
        common = self._linked_common_dir(spec)
        return [common] if common else []

    def prove(self, spec: IsolationSpec, plan: BwrapPlan) -> dict:
        """Run the four checks inside a fence built from *plan*, the same arguments the command
        runs under, and return the proof. Asserted from inside, never inferred from bwrap having
        started: a check the probe does not report passing keeps the proof unfenced."""
        token = secrets.token_hex(8)
        reasons: list[str] = []
        home_marker = os.path.join(spec.env["HOME"], f"{_PROBE_FILE_PREFIX}{token}")
        try:
            # Planted in the real HOME; the fence must hide it.
            with open(home_marker, "x", encoding="utf-8") as handle:
                handle.write("planted outside the fence\n")
        except OSError as exc:
            reasons.append(f"cannot plant the home marker: {exc.strerror or exc}")
            home_marker = ""
        try:
            argv = [self.bwrap, *plan.args, "/bin/sh", "-c", _FENCE_PROBE_SCRIPT, "fence-proof"]
            argv += [token, home_marker, *self._git_dirs(spec)]
            status, stdout = self.host.run_fence_probe(argv, spec.env)
        finally:
            if home_marker:
                try:
                    os.unlink(home_marker)
                except OSError:
                    pass
        checks = parse_probe_output(stdout)
        if status != 0:
            # A probe that did not finish cleanly asserted nothing, whatever it printed, so even a
            # reader that looks only at the checks sees an unfenced run.
            reasons.append(f"the fence probe exited {status}")
            checks = {}
        mechanism = self.host.fence_mechanism(self.bwrap)
        return fence_proof(self.name, mechanism, checks, reasons)

    def writable_proof_bind(self, spec: IsolationSpec, plan: BwrapPlan) -> str:
        """The writable bind of *plan* that holds ``spec.proof``, or "" when none does.

        A proof the fenced command could rewrite after the checks proves nothing (bh-08gx1e), so
        :meth:`run` refuses to start one.
        """
        proof = self.host.realpath(spec.proof) if spec.proof else ""
        for dest in _writable_binds(plan.args) if proof else ():
            if _within(proof, self.host.realpath(dest)):
                return dest
        return ""

    def run(self, spec: IsolationSpec) -> int:
        scratch = create_scratch(spec.tmpdir)
        fence = _FenceLifecycle(scratch, reap_namespace=True)
        fence.install()
        try:
            plan = self.plan(spec, scratch)
            exposed = self.writable_proof_bind(spec, plan)
            if exposed:
                raise IsolationUsageError(
                    f"the fence proof {spec.proof} would be writable inside the fence ({exposed}):"
                    " name a path outside the checkout, the scratch root and every cache"
                )
            for warning in plan.warnings:
                print(warning, file=sys.stderr, flush=True)
            if spec.proof:
                _report_fence_proof(spec.proof, self.prove(spec, plan))
            return fence.spawn_and_wait(
                self.bwrap, [self.bwrap, *plan.args, *spec.command], spec.env
            )
        finally:
            fence.close()


class _FenceLifecycle:
    """hermetic.sh's traps, in Python: one process group, signal teardown, cleanup exactly once.

    A signal ignored when the front door started stays ignored and untrapped, as it did for
    bash ("signals ignored upon entry cannot be trapped"), so the fence inherits it.

    ``reap_namespace`` (the bwrap adapter, G12): the front door returns only once the fence's PID
    namespace is gone. bwrap reports the command's exit status as soon as its pid 2 exits, before
    the namespace's pid 1 has exited, and the kernel kills everything left in a PID namespace only
    while that pid 1 exits. So the front door becomes a child subreaper before it starts bwrap:
    when bwrap exits first, the still-running pid 1 is re-parented here, and :meth:`_reap_orphans`
    blocks in ``waitpid`` until it is reaped. The kernel does not let a namespace's pid 1 finish
    exiting until every other process in it has been released, so that reap is the handshake that
    the namespace is empty: no poll, no sleep. The ``none`` adapter has no namespace to wait for,
    and a server it leaves behind would block that wait forever, so it never reaps.
    """

    def __init__(self, scratch: str, *, reap_namespace: bool = False) -> None:
        self.scratch = scratch
        self.pid: int | None = None
        self.cleaned = False
        self.trapped: list[int] = []
        self.reap_namespace = reap_namespace
        self.subreaper = False

    def install(self) -> None:
        for signum, number in _FENCE_SIGNALS:
            if signal.getsignal(signum) == signal.SIG_IGN:
                continue
            signal.signal(signum, self._on_signal(signum, number))
            self.trapped.append(signum)

    def _ignore(self) -> None:
        for signum in self.trapped:
            signal.signal(signum, signal.SIG_IGN)

    def cleanup_once(self) -> None:
        if not self.cleaned:
            self.cleaned = True

            def report(_function: Callable, path: str, exc_info: object) -> None:
                error = exc_info[1] if isinstance(exc_info, tuple) else exc_info
                print(f"isolate: cannot remove {path}: {error}", file=sys.stderr)

            if sys.version_info >= (3, 12):
                shutil.rmtree(self.scratch, onexc=report)
            else:
                shutil.rmtree(self.scratch, onerror=report)

    def spawn_and_wait(self, path: str, argv: list[str], env: Mapping[str, str]) -> int:
        # Own process group (bash `set -m`): the group id is bwrap's pid, inherited by every
        # fenced descendant, so teardown can signal all of them at once. SIGPIPE/SIGXFSZ go back
        # to their defaults (Python ignores both); handlers reset on exec by themselves.
        defaults = [getattr(signal, n) for n in ("SIGPIPE", "SIGXFSZ") if hasattr(signal, n)]
        if self.reap_namespace:
            self.subreaper = _become_subreaper()
        self.pid = os.posix_spawn(path, argv, dict(env), setpgroup=0, setsigdef=defaults)
        _, status = os.waitpid(self.pid, 0)
        self.pid = None
        self._reap_orphans()
        code = os.waitstatus_to_exitcode(status)
        return 128 - code if code < 0 else code

    def _reap_orphans(self) -> None:
        """Block until every process re-parented to this subreaper has exited and been reaped.

        Only the fence's namespace pid 1 can arrive here (everything else in the namespace
        re-parents to that pid 1), and bwrap's ``--die-with-parent`` has already sent it SIGKILL,
        so the wait ends with the kernel's namespace teardown."""
        if not self.subreaper:
            return
        while True:
            try:
                os.waitpid(-1, 0)
            except ChildProcessError:
                return

    def _reaped(self, pid: int) -> bool:
        try:
            done, _ = os.waitpid(pid, os.WNOHANG)
        except ChildProcessError:
            return True
        return done == pid

    @staticmethod
    def _group_alive(pgid: int) -> bool:
        try:
            os.killpg(pgid, 0)
        except ProcessLookupError:
            return False
        except PermissionError:
            return True
        return True

    def terminate(self, signum: int) -> None:
        """Signal the group, wait briefly for a cooperative exit, SIGKILL what is left, reap."""
        pid = self.pid
        if pid is None:
            return
        try:
            os.killpg(pid, signum)
        except (ProcessLookupError, PermissionError):
            pass
        reaped = False
        for _ in range(_TEARDOWN_POLLS):
            reaped = reaped or self._reaped(pid)
            if not self._group_alive(pid):
                break
            time.sleep(_TEARDOWN_POLL_SECONDS)
        if self._group_alive(pid):
            try:
                os.killpg(pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass
        if not reaped:
            try:
                os.waitpid(pid, 0)
            except ChildProcessError:
                pass
        self.pid = None
        self._reap_orphans()

    def _on_signal(self, signum: int, number: int) -> Callable[[int, object], None]:
        def handler(_signum: int, _frame: object) -> None:
            # A second cancellation must not interrupt the first teardown.
            self._ignore()
            self.terminate(signum)
            self.cleanup_once()
            # Die by the same signal, so callers that inspect the status see it; 128 + n is
            # the fallback should the self-signal not terminate us.
            signal.signal(signum, signal.SIG_DFL)
            os.kill(os.getpid(), signum)
            os._exit(128 + number)

        return handler

    def close(self) -> None:
        """The EXIT trap: close the group if still running (an error after launch), clean up."""
        self._ignore()
        self.terminate(signal.SIGTERM)
        self.cleanup_once()


def _become_subreaper() -> bool:
    """Make orphaned descendants re-parent to this process instead of init (Linux only)."""
    if not sys.platform.startswith("linux"):
        return False
    try:
        import ctypes

        libc = ctypes.CDLL(None, use_errno=True)
        return bool(libc.prctl(_PR_SET_CHILD_SUBREAPER, 1, 0, 0, 0) == 0)
    except (OSError, AttributeError):
        return False


# ---- selection and the front door -------------------------------------------------------------


#: The container runtimes' sockets the front door hides behind ``/dev/null`` when they exist: a
#: fenced command that reaches one runs a container as the host. Those under ``/run`` are already
#: hidden by the private ``/run``; the masks cover a host whose ``/var/run`` is not a link to it.
#: The validator keeps its own copy (``scripts/validate_runner.py``'s ``HOST_ESCAPE_SOCKETS``).
CONTAINER_RUNTIME_SOCKETS = (
    "/run/docker.sock",
    "/var/run/docker.sock",
    "/run/containerd/containerd.sock",
    "/var/run/containerd/containerd.sock",
    "/run/podman/podman.sock",
    "/var/run/podman/podman.sock",
    "/run/buildkit/buildkitd.sock",
    "/var/run/buildkit/buildkitd.sock",
)


def container_runtime_sockets(uid: int | None = None) -> tuple[str, ...]:
    """:data:`CONTAINER_RUNTIME_SOCKETS` plus the rootless runtimes' sockets of *uid* (ours)."""
    uid = os.getuid() if uid is None else uid
    rootless = (f"/run/user/{uid}/docker.sock", f"/run/user/{uid}/podman/podman.sock")
    return (*CONTAINER_RUNTIME_SOCKETS, *rootless)


def select_runner(
    env: Mapping[str, str],
    checkout: str,
    *,
    which: Callable[[str, Mapping[str, str]], str | None] | None = None,
) -> IsolationRunner:
    """The adapter for *env*, failing closed (see the module docstring's table)."""
    which = which or LiveBwrapHost().which
    requested = env.get(ISOLATION_ENV, "")
    if requested and requested not in ADAPTER_NAMES:
        raise UnknownIsolationAdapter(
            f"{ISOLATION_ENV}={requested!r} names no adapter (known: {', '.join(ADAPTER_NAMES)})"
        )
    if env.get(HERMETIC_ENV, "1") == "0":
        if requested and requested != "none":
            raise IsolationConflict(
                f"{HERMETIC_ENV}=0 asks for no fence but {ISOLATION_ENV}={requested} asks for one"
            )
        return NoneRunner(opt_out_warning(f"{HERMETIC_ENV}=0", checkout))
    if requested == "none":
        return NoneRunner(opt_out_warning(f"{ISOLATION_ENV}=none", checkout))
    if requested == "container":
        raise IsolationUnavailable(
            f"{ISOLATION_ENV}=container: the container adapter is not implemented yet "
            "(spike bh-5okai)"
        )
    bwrap = which("bwrap", env)
    if bwrap is None:
        if requested == "bwrap":
            raise IsolationUnavailable(f"{ISOLATION_ENV}=bwrap but bwrap is not on PATH")
        return NoneRunner(MISSING_BWRAP_WARNING)
    return BwrapRunner(bwrap)


def parse_args(argv: Sequence[str]) -> tuple[str, tuple[str, ...]]:
    """``--profile <name> -- <command...>`` (or ``--profile=<name>``) -> (profile, command)."""
    rest = list(argv)
    profile = None
    while rest and rest[0] != "--":
        arg = rest.pop(0)
        if arg == "--profile" and rest and rest[0] != "--":
            profile = rest.pop(0)
        elif arg.startswith("--profile="):
            profile = arg.split("=", 1)[1]
        else:
            raise IsolationUsageError(f"unexpected argument {arg!r}; {USAGE}")
    if not profile:
        raise IsolationUsageError(f"--profile is required; {USAGE}")
    if not rest or rest[0] != "--":
        raise IsolationUsageError(f"'--' must separate the command; {USAGE}")
    command = tuple(rest[1:])
    if not command:
        raise IsolationUsageError(f"no command; {USAGE}")
    return profile, command


def main(argv: Iterable[str], *, checkout: str, env: Mapping[str, str] | None = None) -> int:
    """The front door. Every failure before the command starts exits :data:`FRONT_DOOR_EXIT`."""
    argv = list(argv)
    if argv in (["-h"], ["--help"]):
        print(USAGE)
        return 0
    env = dict(os.environ if env is None else env)
    try:
        profile_name, command = parse_args(argv)
        profile = profile_named(os.path.join(checkout, PROFILES_FILE), profile_name)
        tmpdir = env.get("TMPDIR", "")
        proof = env.get(FENCE_PROOF_ENV, "")
        env = apply_env_policy(profile, env)
        env.pop(FENCE_PROOF_ENV, None)  # the proof is this run's; a nested front door writes none
        runner = select_runner(env, checkout)
        spec = IsolationSpec(
            command,
            checkout,
            profile,
            env,
            tmpdir,
            os.path.abspath(proof) if proof else "",
            # bh-jye5h0: no host runtime socket (session bus, systemd, docker) and no terminal.
            masked=container_runtime_sockets(),
            private_run=True,
            new_session=True,
        )
        return runner.run(spec)
    except IsolationError as exc:
        print(f"isolate: {type(exc).__name__}: {exc}", file=sys.stderr)
        return FRONT_DOOR_EXIT
