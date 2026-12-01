# ruff: noqa: E501, E701, E702
"""Builds the PyApp prototypes sequentially (bh and bh-mcp entry points, online and offline).
Usage: build_all_pyapp.py [online-bh online-mcp offline-bh offline-mcp]   (default: all four)"""

import os
import pathlib
import subprocess
import sys

here = pathlib.Path(__file__).resolve().parent
ALL = {
    "online-bh": ("online", "beadhive.bootstrap.cli:main", "bh"),
    "online-mcp": ("online", "beadhive.bootstrap.mcp:main", "mcp"),
    "offline-bh": ("offline", "beadhive.bootstrap.cli:main", "bh"),
    "offline-mcp": ("offline", "beadhive.bootstrap.mcp:main", "mcp"),
}
for key in sys.argv[1:] or ALL:
    mode, spec, tag = ALL[key]
    subprocess.run(
        [sys.executable, str(here / "build_pyapp.py"), mode],
        env={**os.environ, "EXEC_SPEC": spec, "TAG": "0.42.5-" + tag},
        check=True,
    )
