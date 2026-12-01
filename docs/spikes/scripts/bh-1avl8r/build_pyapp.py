# ruff: noqa: E501, E701, E702
"""Build the PyApp prototypes (bh-1avl8r). Usage: build_pyapp.py <online|offline>

PyApp 0.31.0 (Apache-2.0 OR MIT) is fetched as a crate from crates.io and unpacked under
work/pyapp-src; every artefact stays under work/ and target/ (both gitignored).
"""

import os
import pathlib
import shutil
import subprocess
import sys
import tarfile
import urllib.request

HERE = pathlib.Path(__file__).resolve().parent
WORK = HERE / "work"
SRC = WORK / "pyapp-src"
VER = os.environ.get("PKG_VERSION", "0.42.5")
PYVER = "3.12"


def fetch():
    if (SRC / "pyapp-0.31.0").exists():
        return SRC / "pyapp-0.31.0"
    SRC.mkdir(parents=True, exist_ok=True)
    tgz = SRC / "pyapp.crate"
    urllib.request.urlretrieve("https://static.crates.io/crates/pyapp/pyapp-0.31.0.crate", tgz)
    with tarfile.open(tgz) as t:
        t.extractall(SRC)
    return SRC / "pyapp-0.31.0"


def prebuilt_dist():
    """python-build-standalone from the uv cache + every dependency (not beadhive) preinstalled."""
    out = WORK / "pyapp-dist.tar.gz"
    if out.exists():
        return out
    stage = WORK / "dist-stage"
    if stage.exists():
        shutil.rmtree(stage)
    stage.mkdir()
    py = next(pathlib.Path.home().glob(".local/share/uv/python/cpython-3.12.*-linux-x86_64-gnu"))
    shutil.copytree(py.resolve(), stage / "python", symlinks=True)
    (stage / "python/lib/python3.12/EXTERNALLY-MANAGED").unlink(
        missing_ok=True
    )  # uv marks its own pythons PEP 668
    sp = stage / "python/lib/python3.12/site-packages"
    # offline: deps come from the local wheelhouse; beadhive itself is installed by PyApp at first run
    reqs = WORK / "deps-only.txt"
    frozen = subprocess.run(
        ["uv", "pip", "freeze", "--python", str(WORK / "home-online/payload" / VER / "bin/python")],
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    reqs.write_text(
        "".join(
            ln + "\n"
            for ln in frozen.splitlines()
            if ln and not ln.lower().startswith("beadhive==")
        )
    )
    subprocess.run(
        [
            "uv",
            "pip",
            "install",
            "-q",
            "--target",
            str(sp),
            "--no-index",
            "--find-links",
            str(WORK / "wheelhouse"),
            "-r",
            str(reqs),
        ],
        check=True,
    )
    with tarfile.open(out, "w:gz") as t:
        t.add(stage / "python", arcname="python")
    shutil.rmtree(stage)
    return out


def main():
    mode = sys.argv[1]
    crate = fetch()
    env = dict(os.environ)
    env["PATH"] = str(pathlib.Path.home() / ".cargo/bin") + ":" + env["PATH"]
    env["CARGO_TARGET_DIR"] = str(HERE / "target/pyapp")
    env.update(
        PYAPP_PROJECT_NAME="beadhive",
        PYAPP_PROJECT_VERSION=VER,
        PYAPP_EXEC_SPEC=os.environ.get("EXEC_SPEC", "beadhive.bootstrap.cli:main"),
        PYAPP_PYTHON_VERSION=PYVER,
    )
    if mode == "online":
        env.update(PYAPP_UV_ENABLED="1")
    else:
        env.update(
            PYAPP_PROJECT_PATH=str(WORK / "wheelhouse" / f"beadhive-{VER}-py3-none-any.whl"),
            PYAPP_DISTRIBUTION_PATH=str(prebuilt_dist()),
            PYAPP_DISTRIBUTION_FORMAT="tar|gzip",
            PYAPP_DISTRIBUTION_PYTHON_PATH="python/bin/python3",
            PYAPP_DISTRIBUTION_SITE_PACKAGES_PATH="python/lib/python3.12/site-packages",
            PYAPP_DISTRIBUTION_PIP_AVAILABLE="1",
            PYAPP_PIP_EXTRA_ARGS="--no-index",
            PYAPP_FULL_ISOLATION="1",
        )
    subprocess.run(
        ["cargo", "build", "--release", "-j", "4", "--manifest-path", str(crate / "Cargo.toml")],
        env=env,
        check=True,
    )
    dest = WORK / "bin" / f"bin-pyapp-{mode}-{os.environ.get('TAG', VER)}"
    shutil.copy(HERE / "target/pyapp/release/pyapp", dest)
    print(dest, dest.stat().st_size)


main()
