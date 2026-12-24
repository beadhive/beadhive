#!/usr/bin/env python3
"""The logic behind `.github/workflows/install-matrix.yml` (bh-62jgil, epic bh-bwn2ka).

Three install routes (the verified shell installer, Homebrew, `cargo binstall --git`) are run
on each native target against ONE published release tag.  Every leg is the same four stages:

    install   the route's own install (the installer route also fetches and attestation-verifies)
    version   `bh --version` equals the tag's version
    payload   the first payload fetch: `bh config path` installs the exact-version Python payload
              with uv (the shim downloads its pinned uv when none is on PATH, or uses brew's).
              It first waits, on the leg's own runner, for PyPI to list the version in the form
              uv asks for; a stale index is reported as `pypi-version-absent-on-leg` (bh-c6aurh)
    smoke     a scratch hive: `bh config init`, `bh config validate`, then `bh hive ready` in a
              scratch git repo under the scratch workspace.  A fresh, un-onboarded hive is
              reported "not ready for AGF" (exit 1) by design: the stage passes when the verdict
              line names the scratch hive and nothing crashed, because that is the smallest
              check that needs the payload, the config schema and the hive probes but no
              credentials and no tracker.

Subcommands: `formula` waits, with a bound, for the Homebrew tap's formula to name the tag's
version and exits 1 with a named reason and its cause when it does not (bh-ge7tmv); `leg` runs one
(route, target) and writes `<out>/<route>--<target>.json`; `summary` renders each leg's
latest-attempt JSON under a directory as a markdown table and exits 1 if any leg is red.  Pure
logic, injected runner, fetcher, GitHub API and clock: tests/test_install_matrix.py drives it with
fakes.

The formula is bumped by a run in the tap repo (`bump.yml`, started by the release's
`repository_dispatch`).  Its display title does not carry the version, so the run is found by
TIME CORRELATION only: the newest `repository_dispatch` run created at or after the GitHub
release was published.  A later release's run would be taken instead of an older one's.  Nothing
here re-runs or writes anything.

Secrets: only `GH_TOKEN` (the workflow's default GITHUB_TOKEN, for `gh`) reaches the install
stage; every `bh` runs in a constructed environment (`PATH`, `HOME`, `BH_HOME`, `LANG`, ...) and
never sees the runner's environment.  The scripts print stage names and exit codes, never an
environment.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path

REPO = "beadhive/beadhive"
TAP_FORMULA = "beadhive/tap/beadhive"
TARGETS = ("x86_64-unknown-linux-gnu", "aarch64-unknown-linux-gnu", "aarch64-apple-darwin")
ROUTES = ("installer", "brew", "binstall")
STAGES = ("install", "version", "payload", "smoke")

#: cargo-binstall's own release, pinned like every other tool the workflows fetch: version plus
#: the sha256 of each target's archive (taken from the release's published asset digests).
BINSTALL_VERSION = "v1.30.0"
BINSTALL_ASSETS: Mapping[str, tuple[str, str]] = {
    "x86_64-unknown-linux-gnu": (
        "cargo-binstall-x86_64-unknown-linux-musl.tgz",
        "228d7123924318c2c1d86dbdac773660d8234e2c3de72f3f364de470b1f79467",
    ),
    "aarch64-unknown-linux-gnu": (
        "cargo-binstall-aarch64-unknown-linux-musl.tgz",
        "a6ecf6ba095275c13bf859566a541e820c699346250c57ea8d17b222050aaef7",
    ),
    "aarch64-apple-darwin": (
        "cargo-binstall-aarch64-apple-darwin.zip",
        "8314c340c0fa8c14e86cc3f7201dbb06b6be9a6a734a40b1dbf0e2f8260594c4",
    ),
}

#: The index request uv 0.12.1 makes (observed against a local index).  PyPI answers
#: `Vary: Accept, Accept-Encoding`, so another pair of headers reads another CDN cache object.
INDEX_URL = "https://pypi.org/simple/beadhive/"
UV_ACCEPT = (
    "application/vnd.pypi.simple.v1+json, application/vnd.pypi.simple.v1+html;q=0.2, "
    "text/html;q=0.01"
)
UV_ACCEPT_ENCODING = "gzip, deflate, zstd"
ABSENT_ON_LEG = "pypi-version-absent-on-leg"
UNREACHABLE_ON_LEG = "pypi-index-unreachable-on-leg"

TAP_REPO = "beadhive/homebrew-tap"
FORMULA_PATH = f"repos/{TAP_REPO}/contents/Formula/beadhive.rb"
BUMP_PAGE = f"https://github.com/{TAP_REPO}/actions/workflows/bump.yml"
#: GitHub's annotation on a job that was cancelled because no hosted runner ever took it.
NOT_ACQUIRED = "The job was not acquired by Runner of type hosted even after multiple attempts"
FORMULA_BEHIND = "homebrew-formula-behind"
FORMULA_UNREADABLE = "homebrew-formula-unreadable"
FORMULA_AHEAD = "homebrew-formula-ahead"
#: The class's own release `url` (two spaces): a `resource` url is indented further.
_FORMULA_URL = re.compile(
    rf'^  url "https://github\.com/{REPO}/releases/download/v(\d+\.\d+\.\d+)/', re.MULTILINE
)
_REAL_FAILURES = ("failure", "timed_out")

_TAG = re.compile(r"v\d+\.\d+\.\d+")
_NOT_READY = re.compile(r"hive '[^']+' (?:not ready|ready)\b")


def version_of(tag: str) -> str:
    if not _TAG.fullmatch(tag):
        raise ValueError(f"not a release tag (want vX.Y.Z): {tag!r}")
    return tag[1:]


@dataclass(frozen=True)
class Result:
    rc: int
    out: str = ""


#: Runs argv with exactly this environment; returns the exit code and the (bounded) output.
Runner = Callable[[Sequence[str], Mapping[str, str], Path | None], Result]


def subprocess_runner(
    argv: Sequence[str], env: Mapping[str, str], cwd: Path | None = None
) -> Result:
    proc = subprocess.run(  # noqa: S603 - argv is built by this module, never from a shell string
        list(argv),
        env=dict(env),
        cwd=cwd,
        capture_output=True,
        text=True,
        check=False,
        timeout=1500,
    )
    return Result(proc.returncode, (proc.stdout + proc.stderr)[-4000:])


def curl_index() -> str:
    """The simple index as uv asks for it; raises OSError when it cannot be read."""
    argv = ["curl", "-fsSL", "--compressed", "--max-time", "30"]
    argv += ["-H", f"Accept: {UV_ACCEPT}", "-H", f"Accept-Encoding: {UV_ACCEPT_ENCODING}"]
    try:
        proc = subprocess.run(  # noqa: S603 - fixed argv, no shell
            [*argv, INDEX_URL], capture_output=True, text=True, check=False, timeout=60
        )
    except subprocess.TimeoutExpired as exc:
        raise OSError("curl timed out") from exc
    if proc.returncode != 0:
        raise OSError(f"curl exit {proc.returncode}")
    return proc.stdout


@dataclass(frozen=True)
class PyPIWait:
    """The bound on waiting for the index (the workflow's PYPI_WAIT_* settings)."""

    timeout: int
    interval: int
    fetch: Callable[[], str] = curl_index
    clock: Callable[[], float] = time.monotonic
    sleep: Callable[[float], None] = time.sleep


#: Reads one GitHub API path and returns the body; raises OSError when it cannot be read.
ApiGet = Callable[[str], str]


def gh_api(env: Mapping[str, str]) -> ApiGet:
    """The GitHub API through `gh` (the formula comes raw, not from the CDN's raw URL)."""

    def get(path: str) -> str:
        argv = ["gh", "api", path]
        if "/contents/" in path:
            argv += ["-H", "Accept: application/vnd.github.raw+json"]
        try:
            proc = subprocess.run(  # noqa: S603 - argv is built by this module, no shell
                argv, env=dict(env), capture_output=True, text=True, check=False, timeout=60
            )
        except subprocess.TimeoutExpired as exc:
            raise OSError("gh api timed out") from exc
        if proc.returncode != 0:
            raise OSError(f"gh api exit {proc.returncode}")
        return proc.stdout

    return get


def no_api(path: str) -> str:
    raise OSError("no GitHub API configured")


@dataclass(frozen=True)
class FormulaWait:
    """The bound on waiting for the formula (the workflow's FORMULA_WAIT_* settings)."""

    timeout: int
    interval: int
    clock: Callable[[], float] = time.monotonic
    sleep: Callable[[float], None] = time.sleep


@dataclass(frozen=True)
class FormulaCheck:
    reason: str | None  # None: the formula names the version
    message: str


def _numbers(version: str) -> tuple[int, ...]:
    return tuple(int(part) for part in version.split("."))


def formula_version(api: ApiGet) -> str | None:
    """The version the formula installs, or None when it cannot be read."""
    try:
        found = _FORMULA_URL.search(api(FORMULA_PATH))
    except OSError:
        return None
    return found.group(1) if found else None


@dataclass(frozen=True)
class BumpRun:
    state: str  # found | none | unreadable
    id: int = 0
    status: str = ""
    conclusion: str = ""

    @property
    def url(self) -> str:
        return f"https://github.com/{TAP_REPO}/actions/runs/{self.id}" if self.id else BUMP_PAGE

    @property
    def unsuccessful(self) -> bool:
        return self.status == "completed" and self.conclusion != "success"


def find_bump_run(api: ApiGet, tag: str) -> BumpRun:
    """The bump run of this release, by time correlation (see the module docstring)."""
    try:
        published = json.loads(api(f"repos/{REPO}/releases/tags/{tag}"))["published_at"]
        listed = json.loads(
            api(
                f"repos/{TAP_REPO}/actions/workflows/bump.yml/runs"
                "?event=repository_dispatch&per_page=20"
            )
        )["workflow_runs"]
        # Both are the API's UTC `YYYY-MM-DDTHH:MM:SSZ`, so the text order is the time order.
        since = [run for run in listed if run["created_at"] >= published]
        if not since:
            return BumpRun("none")
        run = max(since, key=lambda r: r["created_at"])
        return BumpRun("found", int(run["id"]), str(run["status"]), str(run["conclusion"] or ""))
    except (OSError, ValueError, KeyError, TypeError):
        return BumpRun("unreadable")


def _no_runner_note(api: ApiGet, job_id: int) -> str:
    try:
        notes = json.loads(api(f"repos/{TAP_REPO}/check-runs/{job_id}/annotations"))
        confirmed = any(NOT_ACQUIRED in str(note["message"]) for note in notes)
    except (OSError, ValueError, KeyError, TypeError):
        return "no runner assigned (annotation unreadable)"
    if confirmed:
        return "no runner assigned"
    return "cancelled before any step ran (not confirmed: the annotation does not say no runner)"


def bump_cause(api: ApiGet, run: BumpRun) -> tuple[str, str]:
    """(why the formula did not move, what a person does next)."""
    again = "then re-run the failed jobs of this install-matrix run"
    look = f"open the bump run and find why, {again}"
    rerun = (
        f"re-run the failed jobs of the bump run (`gh run rerun {run.id} --repo {TAP_REPO} "
        f"--failed`), {again}"
    )
    if run.state == "none":
        return (
            "no bump run was found for this release",
            f"check the release run's `homebrew-tap` job (the dispatch) and the bump workflow, "
            f"{again}",
        )
    unreadable = (
        "the bump run could not be read",
        f"open the bump workflow, find this release's run, fix or re-run it as its jobs show, "
        f"{again}",
    )
    if run.state == "unreadable":
        return unreadable
    try:
        jobs = json.loads(api(f"repos/{TAP_REPO}/actions/runs/{run.id}/jobs?per_page=100"))["jobs"]
        failed = [str(j["name"]) for j in jobs if j["conclusion"] in _REAL_FAILURES]
        cancelled = [j for j in jobs if j["conclusion"] == "cancelled"]
        unassigned = [j for j in cancelled if not j["runner_id"] and not j["steps"]]
        # A really failed job wins: the pour matrix is fail-fast, so it can cancel a sibling.
        if failed:
            named = ", ".join(f"`{name}`" for name in failed)
            if any(name.startswith("pour") for name in failed):
                return (
                    f"the pour test failed in {named}",
                    "fix the formula or bottle in the tap (do not just re-run), land it, " + again,
                )
            fix = f"fix the cause in the job log before any re-run, {again}"
            return (f"job {named} failed", fix)
        if run.status != "completed":
            return (
                "the bump run is still queued or running",
                f"wait for it to finish, {again}",
            )
        if run.conclusion == "success":
            return (
                "the bump run succeeded but the formula is still behind",
                f"check Formula/beadhive.rb and the run's commit in {TAP_REPO}, {again}",
            )
        if unassigned and len(unassigned) == len(cancelled):
            said = [f"`{j['name']}`: {_no_runner_note(api, int(j['id']))}" for j in unassigned]
            confirmed = all(text.endswith("no runner assigned") for text in said)
            return ("; ".join(said), rerun if confirmed else look)
        if cancelled:
            named = ", ".join(f"`{j['name']}`" for j in cancelled)
            return (f"job {named} was cancelled", look)
    except (OSError, ValueError, KeyError, TypeError):
        return unreadable
    return (f"the bump run concluded {run.conclusion}", look)


def formula_verdict(api: ApiGet, tag: str, seen: str | None, run: BumpRun) -> FormulaCheck:
    """The judgement on the formula as last seen; the bump run explains a red one."""
    version = version_of(tag)
    if seen is not None and _numbers(seen) == _numbers(version):
        return FormulaCheck(None, f"the formula names {version}")
    if seen is not None and _numbers(seen) > _numbers(version):
        return FormulaCheck(
            FORMULA_AHEAD,
            f"the formula names {seen}, newer than {version}: brew cannot install {version}",
        )
    cause, next_step = bump_cause(api, run)
    if seen is None:
        reason = FORMULA_UNREADABLE
        says = f"the formula was never read, so whether it names {version} is unknown"
    else:
        reason = FORMULA_BEHIND
        says = f"Homebrew is behind {version}: the formula names {seen}"
    return FormulaCheck(reason, f"{says}. Cause: {cause}. Bump run: {run.url}. Next: {next_step}.")


def check_formula(tag: str, api: ApiGet, wait: FormulaWait) -> FormulaCheck:
    """Wait for the formula to name the tag's version.

    Ends on what is observed: the formula names it (or a newer one), this release's bump run
    concluded unsuccessfully (the formula is read once more first), or the deadline.
    """
    version = version_of(tag)
    deadline = wait.clock() + wait.timeout
    seen: str | None = None

    def reached() -> bool:
        return seen is not None and _numbers(seen) >= _numbers(version)

    while True:
        seen = formula_version(api) or seen
        if reached():
            return formula_verdict(api, tag, seen, BumpRun("none"))
        run = find_bump_run(api, tag)
        if run.unsuccessful:
            seen = formula_version(api) or seen
            return formula_verdict(api, tag, seen, run)
        if wait.clock() + wait.interval > deadline:
            return formula_verdict(api, tag, seen, run)
        wait.sleep(wait.interval)


def _command_data(text: str) -> str:
    """Escape for a workflow command: job names come from another repo."""
    return text.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")


def index_lists(body: str, version: str) -> bool:
    """True when the JSON simple index holds an unyanked file of this version."""
    name = re.compile(rf"beadhive-{re.escape(version)}(-|\.tar\.gz$)")
    files = json.loads(body)["files"]
    return any(name.match(f["filename"]) and not f.get("yanked") for f in files)


def is_index_miss(output: str, version: str) -> bool:
    """True when uv says the index it read does not have the pinned payload at all.

    Any other resolver failure (a dependency, the platform, a yank) is a real one.  uv wraps
    its message and draws a tree beside it, so both are folded away before matching.
    """
    text = " ".join(re.sub(r"[│╰├─▶]", " ", output).split())
    pin = rf"beadhive=={re.escape(version)}(?![\w.+])"
    return re.search(rf"there is no version of {pin}", text) is not None


@dataclass
class StageRecord:
    name: str
    result: str  # pass | fail | formula-behind | formula-ahead | skipped
    seconds: float = 0.0
    detail: str = ""


@dataclass
class Leg:
    route: str
    target: str
    tag: str
    stages: list[StageRecord] = field(default_factory=list)
    attempt: int = 1

    @property
    def result(self) -> str:
        if not self.stages:
            return "fail"
        return next((s.result for s in self.stages if s.result not in ("pass", "skipped")), "pass")

    @property
    def seconds(self) -> float:
        return round(sum(s.seconds for s in self.stages), 1)

    def to_json(self) -> dict[str, object]:
        return {
            "route": self.route,
            "target": self.target,
            "tag": self.tag,
            "attempt": self.attempt,
            "result": self.result,
            "seconds": self.seconds,
            "stages": [vars(s) for s in self.stages],
        }


class StageFailure(Exception):
    def __init__(self, detail: str, result: str = "fail") -> None:
        super().__init__(detail)
        self.result = result


@dataclass(frozen=True)
class Context:
    route: str
    target: str
    tag: str
    scratch: Path  # HOME for every bh run
    work: Path  # downloads and the scratch hive
    runner: Runner
    gh_env: Mapping[str, str]  # PATH + GH_TOKEN for the fetch stages (nothing else)
    wait: PyPIWait
    attempt: int = 1  # the workflow's run attempt
    base_path: str = "/usr/bin:/bin"
    api: ApiGet = no_api  # the brew leg's formula read

    @property
    def version(self) -> str:
        return version_of(self.tag)

    @property
    def bh_home(self) -> Path:
        return self.scratch / ".beadhive"

    def bh_path(self, brew_prefix: str = "") -> Path:
        if self.route == "installer":
            return self.bh_home / "bin" / "bh"
        if self.route == "binstall":
            return self.scratch / "bin" / "bh"
        return Path(brew_prefix) / "bin" / "bh"

    def bh_env(self, extra_path: str = "") -> dict[str, str]:
        path = f"{extra_path}:{self.base_path}" if extra_path else self.base_path
        return {
            "PATH": path,
            "HOME": str(self.scratch),
            "BH_HOME": str(self.bh_home),
            "GIT_WORKSPACE": str(self.bh_home / "ws"),
            "BH_SKIP_SETUP_CHECK": "1",
            "LANG": "C.UTF-8",
        }


def _must(res: Result, what: str) -> Result:
    if res.rc != 0:
        raise StageFailure(f"{what}: exit {res.rc}: {res.out.strip()[-600:]}")
    return res


def install_installer(ctx: Context) -> str:
    ctx.work.mkdir(parents=True, exist_ok=True)
    run = ctx.runner
    _must(
        run(
            [
                "gh",
                "release",
                "download",
                ctx.tag,
                "--repo",
                REPO,
                "-p",
                "beadhive-installer.sh",
                "--dir",
                str(ctx.work),
                "--clobber",
            ],
            ctx.gh_env,
            None,
        ),
        "gh release download",
    )
    installer = ctx.work / "beadhive-installer.sh"
    _must(
        run(["gh", "attestation", "verify", str(installer), "--repo", REPO], ctx.gh_env, None),
        "gh attestation verify",
    )
    env = {
        "PATH": ctx.base_path,
        "HOME": str(ctx.scratch),
        "BEADHIVE_NO_MODIFY_PATH": "1",
    }
    _must(run(["sh", str(installer)], env, None), "beadhive-installer.sh")
    return "attestation verified; installer ran"


def require_formula(ctx: Context) -> None:
    """One read, no wait: fail apart from an install failure when brew would get another version.

    An unreadable formula decides nothing; the install and the version check do.
    """
    seen = formula_version(ctx.api)
    if seen is None or seen == ctx.version:
        return
    behind = _numbers(seen) < _numbers(ctx.version)
    run = find_bump_run(ctx.api, ctx.tag) if behind else BumpRun("none")
    verdict = formula_verdict(ctx.api, ctx.tag, seen, run)
    result = "formula-behind" if behind else "formula-ahead"
    raise StageFailure(f"{verdict.reason}: {verdict.message}", result)


def install_brew(ctx: Context) -> str:
    require_formula(ctx)
    brew_env = dict(ctx.gh_env)
    brew_env.update(
        {
            "HOMEBREW_NO_AUTO_UPDATE": "1",
            "HOMEBREW_NO_ANALYTICS": "1",
            "HOMEBREW_NO_INSTALL_CLEANUP": "1",
        }
    )
    _must(ctx.runner(["brew", "install", TAP_FORMULA], brew_env, None), "brew install")
    return "brew install " + TAP_FORMULA


def install_binstall(ctx: Context) -> str:
    asset, sha = BINSTALL_ASSETS[ctx.target]
    tools = ctx.work / "binstall-tool"
    tools.mkdir(parents=True, exist_ok=True)
    archive = tools / asset
    url = (
        f"https://github.com/cargo-bins/cargo-binstall/releases/download/{BINSTALL_VERSION}/{asset}"
    )
    run = ctx.runner
    _must(
        run(
            ["curl", "--proto", "=https", "--tlsv1.2", "-fsSL", "-o", str(archive), url],
            ctx.gh_env,
            None,
        ),
        "fetch cargo-binstall",
    )
    got = run(
        [
            "python3",
            "-I",
            "-c",
            "import hashlib,sys;print(hashlib.sha256(open(sys.argv[1],'rb').read()).hexdigest())",
            str(archive),
        ],
        ctx.gh_env,
        None,
    )
    _must(got, "hash cargo-binstall")
    if got.out.strip() != sha:
        raise StageFailure(f"cargo-binstall archive sha256 {got.out.strip()} != pinned {sha}")
    unpack = (
        ["unzip", "-oq", str(archive), "-d", str(tools)]
        if asset.endswith(".zip")
        else ["tar", "-xzf", str(archive), "-C", str(tools)]
    )
    _must(run(unpack, ctx.gh_env, None), "unpack cargo-binstall")
    bindir = ctx.scratch / "bin"
    bindir.mkdir(parents=True, exist_ok=True)
    env = {**ctx.gh_env, "HOME": str(ctx.scratch)}
    _must(
        run(
            [
                str(tools / "cargo-binstall"),
                "--no-confirm",
                "--git",
                f"https://github.com/{REPO}",
                "--tag",
                ctx.tag,
                "--install-path",
                str(bindir),
                "--disable-strategies",
                "compile",
                "beadhive",
            ],
            env,
            None,
        ),
        "cargo binstall",
    )
    return f"cargo binstall --git --tag {ctx.tag}"


INSTALLERS: Mapping[str, Callable[[Context], str]] = {
    "installer": install_installer,
    "brew": install_brew,
    "binstall": install_binstall,
}


def locate_bh(ctx: Context) -> tuple[Path, str]:
    """The `bh` the route installed, plus the PATH entry its payload step may use (brew's bin)."""
    if ctx.route != "brew":
        return ctx.bh_path(), ""
    prefix = _must(ctx.runner(["brew", "--prefix"], ctx.gh_env, None), "brew --prefix").out.strip()
    return ctx.bh_path(prefix), f"{prefix}/bin"


def stage_version(ctx: Context, bh: Path, extra: str) -> str:
    got = _must(ctx.runner([str(bh), "--version"], ctx.bh_env(extra), None), "bh --version").out
    got = got.strip()
    if got != ctx.version:
        raise StageFailure(f"bh --version reports {got!r}, not {ctx.version!r}")
    return got


def _await_listing(ctx: Context, deadline: float, last_miss: str) -> None:
    """Wait until this runner's index lists the version; no sleep when it already does."""
    wait = ctx.wait
    reachable = False
    while True:
        try:
            listed = index_lists(wait.fetch(), ctx.version)
            reachable = True
        except (OSError, ValueError, KeyError, TypeError):
            listed = False
        if listed:
            return
        if wait.clock() + wait.interval > deadline:
            break
        wait.sleep(wait.interval)
    if reachable or last_miss:
        why = f"{ABSENT_ON_LEG}: beadhive {ctx.version} was not listed at {INDEX_URL}"
    else:
        why = f"{UNREACHABLE_ON_LEG}: {INDEX_URL} was unreadable on every poll"
    said = f"; uv said: {last_miss}" if last_miss else ""
    raise StageFailure(f"{why} within {wait.timeout}s{said}")


def stage_payload(ctx: Context, bh: Path, extra: str) -> str:
    # No uv cache: uv keeps a "no version" index answer for its max-age, so a second install
    # would not ask PyPI again.
    env = {**ctx.bh_env(extra), "UV_NO_CACHE": "1"}
    wait = ctx.wait
    deadline = wait.clock() + wait.timeout  # one bound for every wait and install below
    miss = ""
    while True:
        _await_listing(ctx, deadline, miss)
        res = ctx.runner([str(bh), "config", "path"], env, None)
        if res.rc == 0 or not is_index_miss(res.out, ctx.version):
            _must(res, "bh config path (payload fetch)")
            break
        # The CDN node uv reached is behind the one the poll reached.
        miss = res.out.strip()[-600:]
        if wait.clock() + wait.interval > deadline:
            raise StageFailure(
                f"{ABSENT_ON_LEG}: the index lists beadhive {ctx.version}, but uv still did not "
                f"see it within {wait.timeout}s; uv said: {miss}"
            )
        wait.sleep(wait.interval)
    python = ctx.bh_home / "payload" / ctx.version / "bin" / "python"
    if not python.exists():
        raise StageFailure(f"the payload for {ctx.version} is not at {python}")
    return f"payload {ctx.version} installed"


def stage_smoke(ctx: Context, bh: Path, extra: str) -> str:
    env = ctx.bh_env(extra)
    run = ctx.runner
    _must(run([str(bh), "config", "init"], env, None), "bh config init")
    _must(run([str(bh), "config", "validate"], env, None), "bh config validate")
    hive = ctx.bh_home / "ws" / "github" / "acme" / "scratch"
    hive.mkdir(parents=True, exist_ok=True)
    git_env = {
        **env,
        "GIT_AUTHOR_NAME": "x",
        "GIT_AUTHOR_EMAIL": "x@example.invalid",
        "GIT_COMMITTER_NAME": "x",
        "GIT_COMMITTER_EMAIL": "x@example.invalid",
    }
    _must(run(["git", "init", "-q", "."], git_env, hive), "git init")
    _must(run(["git", "commit", "-q", "--allow-empty", "-m", "init"], git_env, hive), "git commit")
    res = run([str(bh), "hive", "ready"], env, hive)
    if "Traceback" in res.out or not _NOT_READY.search(res.out):
        raise StageFailure(
            f"bh hive ready gave no hive verdict (exit {res.rc}): {res.out.strip()[-400:]}"
        )
    return "hive ready: " + res.out.strip().splitlines()[-1][:120]


def run_leg(ctx: Context, clock: Callable[[], float] = time.monotonic) -> Leg:
    leg = Leg(ctx.route, ctx.target, ctx.tag, attempt=ctx.attempt)
    state: dict[str, object] = {}

    def install() -> str:
        detail = INSTALLERS[ctx.route](ctx)
        state["bh"] = locate_bh(ctx)
        return detail

    def with_bh(fn: Callable[[Context, Path, str], str]) -> Callable[[], str]:
        def go() -> str:
            bh, extra = state["bh"]  # type: ignore[misc]
            return fn(ctx, bh, extra)

        return go

    steps: list[tuple[str, Callable[[], str]]] = [
        ("install", install),
        ("version", with_bh(stage_version)),
        ("payload", with_bh(stage_payload)),
        ("smoke", with_bh(stage_smoke)),
    ]
    failed = False
    for name, fn in steps:
        if failed:
            leg.stages.append(StageRecord(name, "skipped"))
            continue
        start = clock()
        try:
            detail = fn()
            leg.stages.append(StageRecord(name, "pass", round(clock() - start, 1), detail))
        except StageFailure as exc:
            leg.stages.append(StageRecord(name, exc.result, round(clock() - start, 1), str(exc)))
            failed = True
    return leg


def render_summary(legs: Sequence[Mapping[str, object]], tag: str) -> str:
    by = {(str(leg["route"]), str(leg["target"])): leg for leg in legs}
    lines = [
        f"## Install matrix against `{tag}`",
        "",
        "| route | target | result | total s | " + " | ".join(f"{s} s" for s in STAGES) + " |",
        "|---|---|---|---|" + "---|" * len(STAGES),
    ]
    red: list[str] = []
    for route in ROUTES:
        for target in TARGETS:
            leg = by.get((route, target))
            if leg is None:
                lines.append(f"| {route} | {target} | **missing** | - |" + " - |" * len(STAGES))
                red.append(f"{route} / {target}: no result (the leg never reported)")
                continue
            stages = {str(s["name"]): s for s in leg["stages"]}  # type: ignore[attr-defined]
            cells = []
            for name in STAGES:
                st = stages.get(name)
                cells.append(
                    "-"
                    if st is None
                    else f"{st['result']} {st['seconds']}"
                    if st["result"] != "skipped"
                    else "skipped"
                )
            lines.append(
                f"| {route} | {target} | **{leg['result']}** | {leg['seconds']} | "
                + " | ".join(cells)
                + " |"
            )
            for name in STAGES:
                st = stages.get(name)
                if st is not None and st["result"] not in ("pass", "skipped"):
                    red.append(f"{route} / {target}: stage `{name}`: {st['detail']}")
    lines.append("")
    if red:
        lines.append("### Red legs")
        lines.extend(f"- {r}" for r in red)
    else:
        lines.append("All nine legs are green.")
    return "\n".join(lines) + "\n"


def load_legs(directory: Path, tag: str) -> list[dict[str, object]]:
    """Each leg's result for `tag` from its latest run attempt.

    A partial re-run leaves the legs it did not repeat with only an earlier attempt's result,
    which still counts.  Artifact ids do not order attempts; the recorded attempt does.
    """
    latest: dict[tuple[str, str], dict[str, object]] = {}
    for path in sorted(directory.rglob("*--*.json")):
        leg = json.loads(path.read_text())
        if leg["tag"] != tag:
            continue
        key = (leg["route"], leg["target"])
        if key not in latest or leg["attempt"] > latest[key]["attempt"]:
            latest[key] = leg
    return list(latest.values())


def _gh_env() -> dict[str, str]:
    env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": os.environ.get("HOME", "")}
    if os.environ.get("GH_TOKEN"):
        env["GH_TOKEN"] = os.environ["GH_TOKEN"]
    return env


def _step_summary(text: str) -> None:
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as fh:
            fh.write(text)


def _cmd_formula(args: argparse.Namespace) -> int:
    wait = FormulaWait(args.wait_timeout, args.wait_interval)
    check = check_formula(args.tag, gh_api(_gh_env()), wait)
    if check.reason is None:
        text = f"Homebrew formula: {check.message}.\n"
        print(text)
    else:
        level = "warning" if check.reason == FORMULA_AHEAD else "error"
        print(f"::{level} title={check.reason}::{_command_data(check.message)}")
        text = f"### {check.reason}: `{args.tag}`\n\n{check.message}\n"
    _step_summary(text)
    return 0 if check.reason in (None, FORMULA_AHEAD) else 1


def _cmd_leg(args: argparse.Namespace) -> int:
    version_of(args.tag)
    scratch = Path(args.scratch)
    scratch.mkdir(parents=True, exist_ok=True)
    gh_env = _gh_env()
    ctx = Context(
        args.route,
        args.target,
        args.tag,
        scratch,
        scratch.parent / (scratch.name + "-work"),
        subprocess_runner,
        gh_env,
        PyPIWait(args.pypi_wait_timeout, args.pypi_wait_interval),
        args.attempt,
        api=gh_api(gh_env),
    )
    leg = run_leg(ctx)
    for stage in leg.stages:
        for reason in (ABSENT_ON_LEG, UNREACHABLE_ON_LEG, FORMULA_BEHIND, FORMULA_AHEAD):
            if stage.detail.startswith(reason):
                print(f"::error title={reason}::{_command_data(' '.join(stage.detail.split()))}")
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    (out / f"{leg.route}--{leg.target}.json").write_text(json.dumps(leg.to_json(), indent=2) + "\n")
    text = render_summary([leg.to_json()], args.tag)
    print(text)
    _step_summary(text)
    return 0 if leg.result == "pass" else 1


def _cmd_summary(args: argparse.Namespace) -> int:
    legs = load_legs(Path(args.dir), args.tag)
    text = render_summary(legs, args.tag)
    print(text)
    if args.markdown_out:
        Path(args.markdown_out).write_text(text)
    _step_summary(text)
    bad = len(legs) != len(ROUTES) * len(TARGETS) or any(leg["result"] != "pass" for leg in legs)
    return 1 if bad else 0


def _whole_seconds(text: str) -> int:
    if not text.isdigit():
        raise argparse.ArgumentTypeError(f"want whole seconds: {text!r}")
    return int(text)


def _interval(text: str) -> int:
    seconds = _whole_seconds(text)
    if seconds == 0:
        raise argparse.ArgumentTypeError("poll interval must be > 0")
    return seconds


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    formula = sub.add_parser("formula", help="wait for the Homebrew formula to name the tag")
    formula.add_argument("--tag", required=True)
    formula.add_argument("--wait-timeout", type=_whole_seconds, required=True)
    formula.add_argument("--wait-interval", type=_interval, required=True)
    formula.set_defaults(fn=_cmd_formula)
    leg = sub.add_parser("leg", help="run one (route, target) leg")
    leg.add_argument("--route", choices=ROUTES, required=True)
    leg.add_argument("--target", choices=TARGETS, required=True)
    leg.add_argument("--tag", required=True)
    leg.add_argument("--scratch", required=True, help="scratch HOME for every bh run")
    leg.add_argument("--out", required=True)
    leg.add_argument("--attempt", type=int, required=True, help="the workflow run attempt")
    leg.add_argument("--pypi-wait-timeout", type=_whole_seconds, required=True)
    leg.add_argument("--pypi-wait-interval", type=_interval, required=True)
    leg.set_defaults(fn=_cmd_leg)
    summ = sub.add_parser("summary", help="aggregate leg JSONs; exit 1 unless all nine are green")
    summ.add_argument("--dir", required=True)
    summ.add_argument("--tag", required=True)
    summ.add_argument("--markdown-out")
    summ.set_defaults(fn=_cmd_summary)
    args = ap.parse_args(argv)
    return int(args.fn(args))


if __name__ == "__main__":
    sys.exit(main())
