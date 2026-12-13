"""Pants deprecation notices and the explicit build-verify skip rule (Pants phase A).

The Pants backend is deprecated; it keeps degrading to ``native-full``. A hive that still
selects it gets one notice per setting, naming the setting and the replacement. The notices are
pure functions of the resolved config and an explicit environment mapping, so callers (doctor,
hive-ready) own where the process environment is read.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path

from ..modules.config.contracts import AttestConfig

REPLACEMENT = "native-full"
SANDBOX_ENV = "BH_PANTS_SANDBOX_ROOT"
_PREFIX = "Pants is deprecated"


def _truthy_enabled(block: object) -> bool:
    return isinstance(block, Mapping) and block.get("enabled") is True


def selects_pants(attest: AttestConfig) -> bool:
    """True when the resolved ``work.attest`` selects Pants (backend or a per-key selector)."""
    return attest.impact.backend == "pants" or any(
        key.enabled and "pants" in key.selectors for key in attest.keys
    )


def pants_deprecation_warnings(
    attest: AttestConfig,
    cfg: Mapping[str, object] | None = None,
    env: Mapping[str, str] | None = None,
) -> list[str]:
    """One warning per deprecated Pants setting in use; empty for a default config."""
    warnings: list[str] = []
    if attest.impact.backend == "pants":
        warnings.append(
            f"{_PREFIX}: work.attest.impact.backend = 'pants' still degrades to "
            f"{REPLACEMENT}; set it to {REPLACEMENT} (the default)"
        )
    for key in attest.keys:
        if "pants" in key.selectors:
            warnings.append(
                f"{_PREFIX}: work.attest.keys[{key.name}].selectors.pants is ignored by "
                f"{REPLACEMENT} selection; remove it"
            )
    cfg = cfg or {}
    plugins = cfg.get("plugins")
    kernel = cfg.get("plugin_kernel")
    kernel_enabled = kernel.get("enabled") if isinstance(kernel, Mapping) else None
    if (isinstance(plugins, Mapping) and _truthy_enabled(plugins.get("pants"))) or (
        isinstance(kernel_enabled, Mapping) and kernel_enabled.get("pants") is True
    ):
        warnings.append(
            f"{_PREFIX}: plugins.pants is enabled; its backend degrades to {REPLACEMENT}, "
            "so disable it and use the native lanes"
        )
    if env is not None and env.get(SANDBOX_ENV):
        warnings.append(
            f"{_PREFIX}: {SANDBOX_ENV} is set but only the Pants backend reads it; unset it "
            f"(selection is {REPLACEMENT})"
        )
    return warnings


def build_verify_skip_reason(repo: str | Path, attest: AttestConfig) -> str | None:
    """Why build verification is skipped for ``repo``, or ``None`` when it must run.

    It runs when ``pants.toml`` exists OR the hive selects Pants: a selecting hive whose
    ``pants.toml`` was deleted gets the verifier's loud failure instead of a silent skip.
    """
    if (Path(repo) / "pants.toml").is_file() or selects_pants(attest):
        return None
    return "no pants.toml and the hive does not select Pants (backend/selectors): nothing to verify"
