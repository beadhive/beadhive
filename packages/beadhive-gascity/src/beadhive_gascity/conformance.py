"""The conformance kit's factory for this runtime, against a real city:

    BH_GASCITY_CITY=/path/to/city python -m beadhive.runtime.conformance \\
        beadhive_gascity.conformance:make_runtime [--loop]

Each runtime the kit builds starts its seats as sessions of that city, with the kit's stand-in
seat and the kit's scratch store as the hive. The city must already be running and carry the
template (see README.md). Run it only against a disposable city.
"""

from __future__ import annotations

import os
from pathlib import Path

from .runtime import GasCityRuntime
from .settings import DEFAULTS

__all__ = ["CITY_ENV", "SPOOL_ENV", "TEMPLATE_ENV", "make_runtime"]

CITY_ENV = "BH_GASCITY_CITY"
TEMPLATE_ENV = "BH_GASCITY_TEMPLATE"
#: The provider command's --spool, when it is not the default.
SPOOL_ENV = "BH_GASCITY_SPOOL"


def make_runtime(env) -> GasCityRuntime:
    city = os.environ.get(CITY_ENV)
    if not city:
        raise ValueError(f"set {CITY_ENV} to the city directory")
    hive = env.hive
    store = getattr(hive, "store", None) or getattr(hive, "root", None) or env.workspace
    root = Path(getattr(hive, "root", env.workspace)) / "gascity"
    return GasCityRuntime(
        city_path=city,
        hive_dir=str(store),
        template=os.environ.get(TEMPLATE_ENV) or str(DEFAULTS["template"]),
        state_dir=root / "seat-manager",
        spool_dir=os.environ.get(SPOOL_ENV) or None,
        seat_command=env.seat_command,
        clock=env.clock,
        sleep=env.sleep,
    )
