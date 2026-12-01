# ruff: noqa: E501, E701, E702
"""Builds the offline bundle the custom shim embeds: uv + a standalone CPython + the wheelhouse."""

import pathlib
import shutil
import tarfile

here = pathlib.Path(__file__).resolve().parent
work = here / "work"
py = next(
    pathlib.Path.home().glob(".local/share/uv/python/cpython-3.12.*-linux-x86_64-gnu")
).resolve()
out = work / "offline-bundle.tar.gz"
with tarfile.open(out, "w:gz", compresslevel=6) as t:
    t.add(pathlib.Path(shutil.which("uv")).resolve(), arcname="uv")
    t.add(py, arcname="python")
    t.add(work / "wheelhouse", arcname="wheelhouse")
print(out, out.stat().st_size)
