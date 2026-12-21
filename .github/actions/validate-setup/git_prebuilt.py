#!/usr/bin/env python3
"""The validator's git, built once by a main-only producer and restored read-only (bh-atzrge).

validate-setup used to build git (scripts/toolchain.toml ``[tools.git]``, the oracle corpus's
exact version) from source on every job, about 56 s of every job's setup (bh-64mw8a E2).  Now
one workflow, ``.github/workflows/validate-git.yml``, builds it from the same pinned source
tarball with the same installer, ONLY on ``refs/heads/main``, and uploads the install root as
an artifact named by its exact key.  Every validate job restores that artifact read-only, before
any candidate code runs, and falls back to the from-source build on any miss or doubt.

Subcommands (all take ``--manifest`` and ``--root``; stdlib only, runs under ``python3 -I``):

    key                print the exact key for this runner (ImageOS and the CPU architecture)
    pack --out DIR     pack the installed root into DIR/git.tar.gz + DIR/manifest.json and print
                       the key (the producer; refuses a root whose git is not the pinned version)
    restore            find, verify and unpack the main-built artifact into an empty ``--root``;
                       exit 0 when restored and verified, 1 otherwise (the reason on stderr, the
                       root removed again), so the caller builds from source
    check              require ``<root>/bin/git --version`` to print exactly the pinned version

The key is ``bh-git-<version>-<ImageOS>-<arch>-<recipe>``, where ``<recipe>`` digests the whole
``[tools.git]`` entry (version, source url and sha256, make flags, apt build deps), the install
root (git compiles its prefix in), the installer that builds it (scripts/install_toolchain.py)
and the producer workflow file itself.  Any change to how git is built, where it lives or who
builds it is a new key, so an artifact is restored only when it was built by exactly the recipe,
installer and producer this validator checkout pins.

What ``restore`` accepts, and why candidate code cannot have written it:

- the run is a SUCCESSFUL run of the producer workflow file (``path``), on ``head_branch`` main,
  from a trusted event (push, schedule or workflow_dispatch), in this repository (never a fork);
  the producer checks out main's own tree, takes no input and runs no candidate code;
- the artifact belongs to that run (its ``workflow_run`` names the run, main and the repository).
  A job's runtime token uploads only into its own run, and a validate job's token cannot
  dispatch a workflow or push main, so no validate job can create an artifact in such a run;
- the downloaded zip matches GitHub's recorded ``digest`` of the artifact (when GitHub records
  one), and the zip holds exactly ``manifest.json`` and ``git.tar.gz`` whose sha256, key and
  version match;
- the tarball unpacks under the ``data`` extraction filter (no absolute paths, no ``..``, no
  links out of the root, no devices, no setuid bits) into an empty root, and the unpacked
  ``bin/git --version`` is exactly the pinned version with every shared library resolved.

Network: three GitHub REST calls (the producer's runs, the run's artifacts by name, the zip) with
the job token from ``BH_GIT_PREBUILT_TOKEN`` (needs ``actions: read``), the repository from
``GITHUB_REPOSITORY`` and the API from ``GITHUB_API_URL``.  The token is sent to the API host only,
never to the storage host the zip redirects to, and never printed.  No retries: a failed lookup
just builds from source.
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import tarfile
import tomllib
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from collections.abc import Callable, Mapping
from pathlib import Path

#: The producer workflow, repo-relative (also its run objects' ``path``).
PRODUCER_PATH = ".github/workflows/validate-git.yml"
#: The default producer file: this checkout's copy (``<repo>/.github/actions/validate-setup/``).
DEFAULT_PRODUCER = Path(__file__).resolve().parents[3] / PRODUCER_PATH
#: The only branch whose producer runs are trusted.
PRODUCER_BRANCH = "main"
#: Events that run the producer from main's own file with no candidate input.
PRODUCER_EVENTS = frozenset({"push", "schedule", "workflow_dispatch"})
#: How many of the producer's newest successful runs to look in for the key.
RUNS_EXAMINED = 3
#: Bumped when the pack layout changes; part of the key.
PACK_FORMAT = 1
TARBALL = "git.tar.gz"
MANIFEST = "manifest.json"
#: An artifact larger than this is refused unread (a git install root is tens of MB).
MAX_ARTIFACT_BYTES = 256 * 1024 * 1024
#: Files every restored root must hold; each one's shared libraries must all resolve.
REQUIRED_FILES = ("bin/git", "libexec/git-core/git-remote-https")
TOKEN_ENV = "BH_GIT_PREBUILT_TOKEN"
_IMAGE_OS = re.compile(r"[a-z0-9]{1,32}")

#: ``http_get(url, token) -> (body, headers)``; injectable so tests need no network.
HttpGet = Callable[[str, str | None], tuple[bytes, Mapping[str, str]]]
#: ``libs(path) -> ldd output``; injectable so tests need no real binaries.
LibraryProbe = Callable[[Path], str]


class Unavailable(Exception):
    """No usable main-built git: the caller builds from source."""


def git_tool(manifest_path: Path) -> dict:
    with manifest_path.open("rb") as handle:
        manifest = tomllib.load(handle)
    tool = manifest.get("tools", {}).get("git")
    if not tool or tool.get("kind") != "git-source":
        raise Unavailable(f"{manifest_path}: no git-source [tools.git] entry")
    return tool


def detect_arch(machine: str | None = None) -> str:
    machine = machine or platform.machine()
    return {"amd64": "x86_64", "arm64": "aarch64"}.get(machine, machine)


def image_os(env: Mapping[str, str]) -> str:
    value = env.get("ImageOS", "")
    if not _IMAGE_OS.fullmatch(value):
        raise Unavailable("no GitHub runner image (ImageOS) to key the build by")
    return value


def recipe_digest(tool: dict, root: Path, installer: bytes, producer: bytes) -> str:
    """sha256 over everything that decides the bytes of the build (module docstring)."""
    recipe = {
        "format": PACK_FORMAT,
        "tool": tool,
        "root": str(root),
        "installer_sha256": hashlib.sha256(installer).hexdigest(),
        "producer_sha256": hashlib.sha256(producer).hexdigest(),
    }
    return hashlib.sha256(json.dumps(recipe, sort_keys=True).encode()).hexdigest()


def git_key(
    tool: dict, root: Path, installer: bytes, producer: bytes, image: str, arch: str
) -> str:
    recipe = recipe_digest(tool, root, installer, producer)[:16]
    return f"bh-git-{tool['version']}-{image}-{arch}-{recipe}"


# ---- the producer side ------------------------------------------------------------------------


def _ldd(path: Path) -> str:
    done = subprocess.run(["ldd", str(path)], capture_output=True, text=True, check=False)
    return done.stdout + done.stderr


def check_root(root: Path, version: str, libs: LibraryProbe = _ldd) -> str:
    """Require the pinned git in ``root``: the files, every library, the exact version line."""
    for name in REQUIRED_FILES:
        path = root / name
        if not path.is_file():
            raise Unavailable(f"{path} is missing")
        if "not found" in libs(path):
            raise Unavailable(f"{path} has an unresolved shared library")
    done = subprocess.run(
        [str(root / "bin" / "git"), "--version"],
        capture_output=True,
        text=True,
        check=False,
        cwd=root,
        env={"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "LC_ALL": "C"},
    )
    line = done.stdout.strip()
    if done.returncode != 0 or line != f"git version {version}":
        raise Unavailable(f"{root / 'bin' / 'git'} reports {line[:80]!r}, not git {version}")
    return line


def _normalized(info: tarfile.TarInfo) -> tarfile.TarInfo:
    info.uid = info.gid = 0
    info.uname = info.gname = ""
    return info


def pack(
    tool: dict, root: Path, key: str, out: Path, env: Mapping[str, str], libs: LibraryProbe = _ldd
) -> dict:
    """Pack the installed ``root`` into ``out``; returns the manifest written beside it."""
    check_root(root, tool["version"], libs)
    out.mkdir(parents=True, exist_ok=True)
    tarball = out / TARBALL
    with tarfile.open(tarball, "w:gz") as tar:
        for child in sorted(root.iterdir()):
            tar.add(child, arcname=child.name, filter=_normalized)
    manifest = {
        "format": PACK_FORMAT,
        "key": key,
        "version": tool["version"],
        "sha256": hashlib.sha256(tarball.read_bytes()).hexdigest(),
        "image_version": env.get("ImageVersion", ""),
    }
    (out / MANIFEST).write_text(json.dumps(manifest, sort_keys=True) + "\n", encoding="utf-8")
    return manifest


# ---- the consumer side ------------------------------------------------------------------------


def http_get(url: str, token: str | None) -> tuple[bytes, Mapping[str, str]]:
    request = urllib.request.Request(  # noqa: S310 - https only, checked by the caller
        url,
        headers={
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "beadhive-validate-setup",
        },
    )
    if token:
        # Unredirected: the zip endpoint redirects to a storage host that must not see it.
        request.add_unredirected_header("Authorization", f"Bearer {token}")
    with urllib.request.urlopen(request, timeout=60) as response:  # noqa: S310
        body = response.read(MAX_ARTIFACT_BYTES + 1)
        headers = dict(response.headers.items())
    if len(body) > MAX_ARTIFACT_BYTES:
        raise Unavailable(f"{urllib.parse.urlsplit(url).path}: response over the size limit")
    return body, headers


def _json(http: HttpGet, url: str, token: str) -> dict:
    try:
        body, headers = http(url, token)
    except urllib.error.HTTPError as exc:
        raise Unavailable(f"GET {urllib.parse.urlsplit(url).path}: HTTP {exc.code}") from None
    except (urllib.error.URLError, OSError) as exc:
        raise Unavailable(f"GET {urllib.parse.urlsplit(url).path}: {exc}") from None
    remaining = {k.lower(): v for k, v in headers.items()}.get("x-ratelimit-remaining")
    if remaining is not None:
        print(f"git-prebuilt: API rate limit remaining {remaining}", file=sys.stderr)
    try:
        document = json.loads(body)
    except ValueError:
        raise Unavailable(f"GET {urllib.parse.urlsplit(url).path}: not JSON") from None
    if not isinstance(document, dict):
        raise Unavailable(f"GET {urllib.parse.urlsplit(url).path}: not a JSON object")
    return document


def trusted_run(run: object, repository: str) -> bool:
    """A successful run of the producer file on main, from a trusted event, never a fork."""
    if not isinstance(run, dict):
        return False
    repo = run.get("repository") or {}
    head = run.get("head_repository") or {}
    return (
        run.get("path") == PRODUCER_PATH
        and run.get("head_branch") == PRODUCER_BRANCH
        and run.get("event") in PRODUCER_EVENTS
        and run.get("status") == "completed"
        and run.get("conclusion") == "success"
        and isinstance(run.get("id"), int)
        and repo.get("full_name") == repository
        and head.get("full_name") == repository
        and isinstance(repo.get("id"), int)
        and head.get("id") == repo.get("id")
    )


def artifact_of_run(artifact: object, run: dict, key: str) -> bool:
    """The artifact is the key's, unexpired, and belongs to ``run`` on main in its repository."""
    if not isinstance(artifact, dict):
        return False
    origin = artifact.get("workflow_run") or {}
    return (
        artifact.get("name") == key
        and artifact.get("expired") is False
        and isinstance(artifact.get("id"), int)
        and isinstance(artifact.get("size_in_bytes"), int)
        and 0 < artifact["size_in_bytes"] <= MAX_ARTIFACT_BYTES
        and origin.get("id") == run["id"]
        and origin.get("head_branch") == PRODUCER_BRANCH
        and origin.get("repository_id") == run["repository"]["id"]
        and origin.get("head_repository_id") == run["repository"]["id"]
    )


def find_artifact(http: HttpGet, api: str, repository: str, token: str, key: str) -> dict:
    """The newest main-built artifact named ``key`` (module docstring)."""
    base = f"{api}/repos/{repository}/actions"
    query = urllib.parse.urlencode({"branch": PRODUCER_BRANCH, "status": "success", "per_page": 20})
    runs = _json(http, f"{base}/workflows/{Path(PRODUCER_PATH).name}/runs?{query}", token)
    examined = 0
    for run in runs.get("workflow_runs") or []:
        if examined == RUNS_EXAMINED:
            break
        if not trusted_run(run, repository):
            continue
        examined += 1
        query = urllib.parse.urlencode({"name": key, "per_page": 10})
        listing = _json(http, f"{base}/runs/{run['id']}/artifacts?{query}", token)
        for artifact in listing.get("artifacts") or []:
            if artifact_of_run(artifact, run, key):
                return artifact | {"_run": run}
    raise Unavailable(f"no artifact {key} in the newest trusted producer runs on main")


def _unpack(blob: bytes, artifact: dict, key: str, version: str) -> tuple[bytes, dict]:
    digest = artifact.get("digest")
    if digest is not None:
        if not isinstance(digest, str) or digest != f"sha256:{hashlib.sha256(blob).hexdigest()}":
            raise Unavailable("the artifact zip does not match GitHub's recorded digest")
    try:
        with zipfile.ZipFile(io.BytesIO(blob)) as archive:
            if sorted(archive.namelist()) != sorted((MANIFEST, TARBALL)):
                raise Unavailable(f"the artifact holds {sorted(archive.namelist())}")
            manifest = json.loads(archive.read(MANIFEST))
            tarball = archive.read(TARBALL)
    except (zipfile.BadZipFile, ValueError) as exc:
        raise Unavailable(f"the artifact is not a valid pack: {exc}") from None
    expected = {
        "format": PACK_FORMAT,
        "key": key,
        "version": version,
        "sha256": hashlib.sha256(tarball).hexdigest(),
    }
    if not isinstance(manifest, dict) or {k: manifest.get(k) for k in expected} != expected:
        raise Unavailable("the artifact's manifest does not match its key, version or tarball")
    return tarball, manifest


def restore(
    tool: dict,
    root: Path,
    key: str,
    env: Mapping[str, str],
    http: HttpGet = http_get,
    libs: LibraryProbe = _ldd,
) -> str:
    """Restore the main-built git into an empty ``root``; raises :class:`Unavailable`."""
    token = env.get(TOKEN_ENV, "")
    repository = env.get("GITHUB_REPOSITORY", "")
    api = env.get("GITHUB_API_URL", "https://api.github.com").rstrip("/")
    if not token or not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repository):
        raise Unavailable("no job token or repository to look the artifact up with")
    if not api.startswith("https://"):
        raise Unavailable(f"the API url is not https: {api}")
    if root.exists() and any(root.iterdir()):
        raise Unavailable(f"{root} is not empty")
    artifact = find_artifact(http, api, repository, token, key)
    url = f"{api}/repos/{repository}/actions/artifacts/{artifact['id']}/zip"
    try:
        blob, _ = http(url, token)
    except (urllib.error.URLError, OSError) as exc:
        raise Unavailable(f"downloading artifact {artifact['id']}: {exc}") from None
    tarball, manifest = _unpack(blob, artifact, key, tool["version"])
    root.mkdir(parents=True, exist_ok=True)
    try:
        with tarfile.open(fileobj=io.BytesIO(tarball), mode="r:gz") as tar:
            tar.extractall(root, filter="data")
        line = check_root(root, tool["version"], libs)
    except (tarfile.TarError, OSError, Unavailable) as exc:
        shutil.rmtree(root, ignore_errors=True)
        raise Unavailable(f"the artifact did not unpack to the pinned git: {exc}") from None
    run = artifact["_run"]
    return (
        f"{line} from artifact {artifact['id']} of producer run {run['id']} "
        f"({run['event']}, main at {run.get('head_sha', '?')}, built on image "
        f"{manifest.get('image_version') or '?'}; this job's image {env.get('ImageVersion', '?')})"
    )


# ---- CLI --------------------------------------------------------------------------------------


def main(
    argv: list[str] | None = None,
    env: Mapping[str, str] | None = None,
    *,
    http: HttpGet | None = None,
    libs: LibraryProbe | None = None,
) -> int:
    env = os.environ if env is None else env
    http, libs = http or http_get, libs or _ldd
    parser = argparse.ArgumentParser(prog="git_prebuilt", description=__doc__.splitlines()[0])
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--producer", type=Path, default=DEFAULT_PRODUCER)
    parser.add_argument("--installer", type=Path, default=None, help="default: beside --manifest")
    parser.add_argument("--arch", default=None)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("key")
    packer = sub.add_parser("pack")
    packer.add_argument("--out", type=Path, required=True)
    sub.add_parser("restore")
    sub.add_parser("check")
    args = parser.parse_args(argv)
    root = Path(os.path.abspath(args.root))
    try:
        tool = git_tool(args.manifest)
        if args.command == "check":
            print(check_root(root, tool["version"], libs))
            return 0
        installer = (args.installer or args.manifest.parent / "install_toolchain.py").read_bytes()
        producer = args.producer.read_bytes()
        key = git_key(tool, root, installer, producer, image_os(env), detect_arch(args.arch))
        if args.command == "key":
            print(key)
        elif args.command == "pack":
            pack(tool, root, key, args.out, env, libs)
            print(key)
        else:
            print(f"git-prebuilt: {restore(tool, root, key, env, http, libs)}", file=sys.stderr)
    except (Unavailable, OSError) as exc:
        print(f"git-prebuilt: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
