"""The validation launcher: scheduling priority and memory bounds for one validation command.

Split out of :mod:`beadhive.validation_admission` (bh-62a5yj) so that module is only the flock
adapter of the validation-admission port.  Nothing here admits, queues or locks: it only builds
the argv a run is launched with, and the auditable policy records for its manifest.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

from . import validation_memory


def _priority_bool(value: object, *, source: str) -> bool:
    if isinstance(value, bool):
        return value
    normalized = str(value).strip().lower()
    if normalized in {"1", "true", "yes", "on"}:
        return True
    if normalized in {"0", "false", "no", "off"}:
        return False
    raise ValueError(f"{source} must be a boolean")


def _priority_int(value: object, *, name: str, minimum: int, maximum: int) -> int:
    if isinstance(value, bool):
        raise ValueError(f"{name} must be an integer from {minimum} to {maximum}")
    try:
        parsed = int(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{name} must be an integer from {minimum} to {maximum}") from exc
    if not minimum <= parsed <= maximum:
        raise ValueError(f"{name} must be an integer from {minimum} to {maximum}")
    return parsed


def _priority_settings(cfg: dict) -> tuple[bool, int, int, int]:
    work = cfg.get("work") if isinstance(cfg, dict) else None
    raw = work.get("validation_priority", {}) if isinstance(work, dict) else {}
    if raw is None:
        raw = {}
    if not isinstance(raw, dict):
        raise ValueError("work.validation_priority must be a mapping")
    unknown = set(raw) - {"enabled", "nice", "ionice_class", "ionice_priority"}
    if unknown:
        raise ValueError(
            "unknown work.validation_priority setting(s): " + ", ".join(sorted(unknown))
        )
    enabled = _priority_bool(raw.get("enabled", True), source="validation priority enabled")
    override = os.environ.get("BH_VALIDATION_PRIORITY")
    if override is not None:
        enabled = _priority_bool(override, source="BH_VALIDATION_PRIORITY")
    nice_level = _priority_int(raw.get("nice", 10), name="validation nice", minimum=0, maximum=19)
    ionice_class = _priority_int(
        raw.get("ionice_class", 2), name="validation ionice class", minimum=2, maximum=3
    )
    ionice_priority = _priority_int(
        raw.get("ionice_priority", 7),
        name="validation ionice priority",
        minimum=0,
        maximum=7,
    )
    return enabled, nice_level, ionice_class, ionice_priority


def _current_nice() -> int | None:
    """Read inherited process niceness when the host exposes the POSIX priority API."""
    try:
        return os.getpriority(os.PRIO_PROCESS, 0)
    except (AttributeError, OSError):
        return None


def _priority_prefix_available(prefix: list[str]) -> bool:
    """Return whether a scheduling prefix can launch a harmless child on this host."""
    try:
        probe = subprocess.run(
            [*prefix, sys.executable, "-c", "pass"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            check=False,
            timeout=2,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return probe.returncode == 0


def _priority_prefix(cfg: dict) -> tuple[list[str], dict, list[str]]:
    """The nice/ionice launcher prefix, the auditable priority policy, and applied layers."""
    enabled, nice_level, ionice_class, ionice_priority = _priority_settings(cfg)
    inherited_nice = _current_nice()
    nice_increment = max(0, nice_level - inherited_nice) if inherited_nice is not None else None
    policy = {
        "enabled": enabled,
        "applied": False,
        "mechanism": "disabled" if not enabled else "unavailable",
        # Keep `nice` as the configured value for manifest compatibility while making the
        # request, inherited state, and expected result explicit.
        "nice": nice_level,
        "requested_nice": nice_level,
        "inherited_nice": inherited_nice,
        "effective_nice": inherited_nice,
        "nice_increment": nice_increment,
        "ionice_class": ionice_class,
        "ionice_priority": ionice_priority,
        "cpu_weight": 20,
        "io_weight": 20,
    }
    if not enabled:
        return [], policy, []

    nice = shutil.which("nice")
    ionice = shutil.which("ionice")
    prefix: list[str] = []
    layers = []
    if nice and nice_increment:
        nice_argv = [nice, "-n", str(nice_increment)]
        if _priority_prefix_available(nice_argv):
            prefix = [*nice_argv, *prefix]
            layers.append("nice")
            policy["effective_nice"] = nice_level
    if ionice:
        ionice_argv = [ionice, f"-c{ionice_class}"]
        if ionice_class == 2:
            ionice_argv.append(f"-n{ionice_priority}")
        if _priority_prefix_available(ionice_argv):
            prefix = [*ionice_argv, *prefix]
            layers.append("ionice")
    return prefix, policy, layers


_PRIORITY_SCOPE_PROPERTIES = ("--property=CPUWeight=20", "--property=IOWeight=20")


def _user_scope_prefix(properties: list[str]) -> list[str] | None:
    """A ``systemd-run --user --scope`` prefix carrying ``properties``, or None if unusable.

    A user manager is often absent in CI and containers even when systemd-run is installed.
    Probe only local session evidence and keep the command path non-blocking.
    """
    systemd_run = shutil.which("systemd-run")
    true_executable = shutil.which("true")
    runtime = os.environ.get("XDG_RUNTIME_DIR")
    bus_address = os.environ.get("DBUS_SESSION_BUS_ADDRESS", "")
    bus_available = bool(
        (runtime and (Path(runtime) / "bus").exists()) or bus_address.startswith("unix:path=")
    )
    if not (systemd_run and true_executable and bus_available):
        return None
    prefix = [systemd_run, "--user", "--scope", "--quiet", *properties, "--"]
    try:
        probe = subprocess.run(
            [*prefix, true_executable],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            check=False,
            timeout=2,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return prefix if probe.returncode == 0 else None


def priority_command(cfg: dict, command: list[str]) -> tuple[list[str], dict]:
    """Return the validation launcher and an auditable summary of its scheduling policy.

    The controls are best-effort.  `BH_VALIDATION_PRIORITY` is the host emergency override;
    otherwise the host-level `work.validation_priority` setting defaults to enabled.
    """
    prefix, policy, layers = _priority_prefix(cfg)
    if not policy["enabled"]:
        return command, policy
    launcher = [*prefix, *command]
    scope = _user_scope_prefix(list(_PRIORITY_SCOPE_PROPERTIES))
    if scope is not None:
        launcher = [*scope, *launcher]
        layers.insert(0, "systemd-user-scope")

    if layers:
        policy["applied"] = True
        policy["mechanism"] = "+".join(layers)
    return launcher, policy


def guarded_command(
    cfg: dict,
    command: list[str],
    *,
    report_path: Path | None = None,
    policy: validation_memory.MemorySettings | None = None,
) -> tuple[list[str], dict, dict]:
    """The full validation launcher: one user scope with priority weights and memory bounds.

    Returns ``(argv, priority_policy, memory_record)``.  The scope (when available) carries the
    CPU/IO weights of ``work.validation_priority`` and the MemoryHigh/MemoryMax/MemorySwapMax of
    ``work.validation_memory`` so the kernel OOM-kills *inside the scope*.  With a
    ``report_path`` the innermost layer is :mod:`beadhive.validation_memory_exec`, which records
    the run's memory peak (and scope OOM kills) for the manifest.  Each part degrades
    independently: a host without a usable user manager or memory controller still gets
    nice/ionice and a peak measurement, with the skipped bound named in ``memory_record``.
    """
    prefix, priority_policy, layers = _priority_prefix(cfg)
    memory_policy = validation_memory.settings(cfg) if policy is None else policy
    memory_properties, memory_record = validation_memory.scope_properties(memory_policy)
    properties = [
        *(_PRIORITY_SCOPE_PROPERTIES if priority_policy["enabled"] else ()),
        *memory_properties,
    ]
    scope = _user_scope_prefix(properties) if properties else None
    if scope is None and memory_properties:
        memory_record["note"] = (
            "systemd-run --user scope with memory properties is unavailable; memory bounds skipped"
        )
        if priority_policy["enabled"]:
            # The weights alone may still be honoured where the memory properties are not.
            scope = _user_scope_prefix(list(_PRIORITY_SCOPE_PROPERTIES))
            memory_properties = []
    elif scope is not None and memory_properties:
        memory_record["applied"] = True
        memory_record["mechanism"] = "systemd-user-scope"
    if scope is not None and priority_policy["enabled"]:
        layers.insert(0, "systemd-user-scope")
    if not priority_policy["enabled"]:
        prefix = []
    elif layers:
        priority_policy["applied"] = True
        priority_policy["mechanism"] = "+".join(layers)
    inner = (
        validation_memory.exec_prefix(report_path, scoped=scope is not None)
        if report_path is not None
        else []
    )
    launcher = [*(scope or []), *prefix, *inner, *command]
    return launcher, priority_policy, memory_record
