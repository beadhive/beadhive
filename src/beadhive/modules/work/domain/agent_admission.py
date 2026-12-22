"""Opt-in memory admission policy for ``bh work claim`` / ``assign`` (bh-1v6c71).

Validation runs already wait for a ``MemAvailable`` floor (``beadhive.validation_memory``); agent
work did not, so parallel dispatchers, their developers and leaked tmpfs scratch could drive a
swapless host into the OOM killer.  This is the same floor applied at claim/assign time, but it
refuses instead of waiting.  Off unless ``work.agent_admission.enabled``.

The policy is pure: the caller injects the meminfo mapping (the validation reader) and the size
parser/formatter of the validation memory module, so nothing here reads the host.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass

SizeParser = Callable[[object, "int | None"], "int | None"]
SizeFormatter = Callable[[object], str]

_TRUE = {"1", "true", "yes", "on"}


@dataclass(frozen=True)
class AdmissionSettings:
    enabled: bool = False
    floor: str = "10%"
    tmpfs_max: str = "none"


def settings(cfg: object) -> AdmissionSettings:
    """Resolve host-owned ``work.agent_admission`` from a loaded config mapping."""
    work = cfg.get("work") if isinstance(cfg, dict) else None
    raw = work.get("agent_admission") if isinstance(work, dict) else None
    if not isinstance(raw, dict):
        return AdmissionSettings()
    defaults = AdmissionSettings()
    enabled = raw.get("enabled", False)
    return AdmissionSettings(
        enabled=enabled if isinstance(enabled, bool) else str(enabled).strip().lower() in _TRUE,
        floor=str(raw.get("floor", defaults.floor)),
        tmpfs_max=str(raw.get("tmpfs_max", defaults.tmpfs_max)),
    )


def refusal(
    policy: AdmissionSettings,
    info: Callable[[], Mapping[str, int]],
    parse_size: SizeParser,
    human: SizeFormatter,
) -> str | None:
    """The refusal text (with the numbers) when the host is short of memory, else ``None``.

    ``info`` is only called when enabled.  An unreadable meminfo (non-Linux host) never refuses.
    """
    if not policy.enabled:
        return None
    meminfo = info()
    total = meminfo.get("MemTotal")
    problems: list[str] = []
    floor = parse_size(policy.floor, total)
    available = meminfo.get("MemAvailable")
    if floor and available is not None and available < floor:
        problems.append(
            f"MemAvailable {human(available)} is below the {human(floor)} floor "
            "(work.agent_admission.floor)"
        )
    cap = parse_size(policy.tmpfs_max, total)
    shmem = meminfo.get("Shmem")
    if cap and shmem is not None and shmem > cap:
        problems.append(
            f"tmpfs/shared memory {human(shmem)} exceeds the {human(cap)} cap "
            "(work.agent_admission.tmpfs_max)"
        )
    if not problems:
        return None
    return (
        "host memory admission refused: "
        + "; ".join(problems)
        + f" [MemTotal {human(total)}]. Wait for running work to finish or free scratch, "
        "or set work.agent_admission.enabled to false."
    )
