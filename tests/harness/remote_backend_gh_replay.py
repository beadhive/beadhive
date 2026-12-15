"""Recorded-API replay for the ``gh-actions`` RemoteBackend (bh-ggzzgt.5): no network, no real git.

A fixture is a directory under ``tests/fixtures/remote_backend_gh/`` recorded from a real run on
GitHub Actions (``README.md`` there says which and how):

* ``run.json``: ``ref`` (the RunRef's fields before the run is found), ``request`` (the request
  file W carries), ``steps`` (each the JSON body ``gh run list`` printed and the one ``gh run
  view --json ...,jobs`` printed -- ``null`` before the run existed -- at one moment of the
  run, oldest first; job ``steps`` trimmed), and ``git`` (every git call the backend made:
  arguments, stdin, return code, stdout).
* ``artifacts/<artifact name>/<file>``: the files ``gh run download`` wrote.  A ``*.xml.gz``
  file is a JUnit report stored compressed (and stripped to its test cases, see the README);
  it is downloaded as ``*.xml``.

:class:`ReplayGh` answers ``gh run list`` / ``view`` / ``download`` from the current step;
:meth:`ReplayGh.advance` moves to the next one (the conformance kit's ``advance``).
:class:`ReplayGit` answers exactly the recorded git calls and refuses any other.  The
``Recording*`` wrappers produce both while a real run is driven.
"""

from __future__ import annotations

import copy
import fnmatch
import gzip
import json
import shutil
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path

from beadhive.modules.work.application.remote_backend_gh import GhResult, GhRunner
from beadhive.modules.work.application.remote_push import GitResult, GitRunner

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "remote_backend_gh"

__all__ = [
    "FIXTURES",
    "Fixture",
    "RecordingGh",
    "RecordingGit",
    "ReplayGh",
    "ReplayGit",
    "load_fixture",
]


@dataclass
class Fixture:
    """One recorded run (``run.json`` plus its artifact folder), safe to mutate per test."""

    path: Path
    ref: dict
    request: dict
    steps: list[dict]
    git: list[dict]
    artifacts: Path

    @property
    def final_view(self) -> dict:
        return self.steps[-1]["view"]


def load_fixture(name: str, *, root: Path = FIXTURES) -> Fixture:
    path = root / name
    data = json.loads((path / "run.json").read_text(encoding="utf-8"))
    return Fixture(
        path=path,
        ref=data["ref"],
        request=data["request"],
        steps=copy.deepcopy(data["steps"]),
        git=copy.deepcopy(data["git"]),
        artifacts=path / "artifacts",
    )


def _flag(args: Sequence[str], name: str) -> str | None:
    return args[args.index(name) + 1] if name in args else None


def _flags(args: Sequence[str], name: str) -> list[str]:
    return [args[i + 1] for i, arg in enumerate(args) if arg == name]


@dataclass
class ReplayGh:
    """A ``GhRunner`` serving one recorded run, one step at a time.

    ``missing`` names artifacts that never appear (a job that died before uploading);
    ``artifacts`` may point at a mutated copy of the fixture's artifact folder.
    """

    fixture: Fixture
    missing: frozenset[str] = frozenset()
    artifacts: Path | None = None
    step: int = 0
    calls: list[list[str]] = field(default_factory=list)
    #: ``gh run cancel`` has been accepted: every later body is the run, cancelled (see ``_body``).
    cancelled: bool = False
    #: A cancel is refused with this stderr (HTTP 409 / not found) instead of accepted.
    cancel_refusal: str | None = None

    def _body(self) -> dict:
        """The current recorded step, with a cancel applied: SYNTHETIC, not recorded.

        GitHub cancels asynchronously; the replay lands it at once: a run not completed becomes
        ``completed`` / ``cancelled`` and so does each of its unfinished jobs.  A run already
        completed is served as recorded.
        """
        current = copy.deepcopy(self.fixture.steps[self.step])
        if not self.cancelled:
            return current
        for entry in [current["view"], *current["list"]]:
            if entry is None or entry.get("status") == "completed":
                continue
            entry["status"], entry["conclusion"] = "completed", "cancelled"
            for job in entry.get("jobs") or ():
                if job.get("status") != "completed":
                    job["status"], job["conclusion"] = "completed", "cancelled"
        return current

    def advance(self) -> None:
        self.step = min(self.step + 1, len(self.fixture.steps) - 1)

    def __call__(self, args: Sequence[str]) -> GhResult:
        args = list(args)
        self.calls.append(args)
        current = self._body()
        if _flag(args, "-R") != self.fixture.ref["repository"]:
            return GhResult(1, "", f"replay: unexpected repository in {args}")
        if args[:2] == ["run", "list"]:
            expected = {
                "--branch": self.fixture.ref["ref"].removeprefix("refs/heads/"),
                "--commit": self.fixture.ref["head_sha"],
                "--event": "push",
            }
            for flag, value in expected.items():
                if _flag(args, flag) != value:
                    return GhResult(0, "[]\n", "")  # GitHub filters: nothing else matches
            return GhResult(0, json.dumps(current["list"]), "")
        view = current["view"]
        if args[:2] == ["run", "view"]:
            if view is None or args[2] != str(view["databaseId"]):
                return GhResult(1, "", f"could not find any workflow run with ID {args[2]}")
            fields = set((_flag(args, "--json") or "").split(","))
            return GhResult(0, json.dumps({k: v for k, v in view.items() if k in fields}), "")
        if args[:2] == ["run", "download"]:
            if view is None or args[2] != str(view["databaseId"]):
                return GhResult(1, "", f"could not find any workflow run with ID {args[2]}")
            return self._download(Path(_flag(args, "-D") or "."), _flags(args, "-p"))
        if args[:2] == ["run", "cancel"]:
            if view is None or args[2] != str(view["databaseId"]):
                return GhResult(1, "", f"could not find any workflow run with ID {args[2]}")
            if self.cancel_refusal is not None:
                return GhResult(1, "", self.cancel_refusal)
            if view["status"] == "completed":
                return GhResult(1, "", "Cannot cancel a workflow run that is completed")
            self.cancelled = True
            return GhResult(0, "", "")
        return GhResult(1, "", f"replay: unrecorded gh call {args}")

    def _download(self, dest: Path, patterns: list[str]) -> GhResult:
        source = self.artifacts or self.fixture.artifacts
        names = sorted(
            path.name
            for path in source.iterdir()
            if path.is_dir()
            and path.name not in self.missing
            and any(fnmatch.fnmatchcase(path.name, pattern) for pattern in patterns)
        )
        if not names:
            return GhResult(1, "", "no artifact matches any of the names or patterns provided")
        for name in names:
            target = dest / name
            target.mkdir(parents=True)
            for item in sorted((source / name).iterdir()):
                if item.name.endswith(".xml.gz"):
                    (target / item.name[: -len(".gz")]).write_bytes(
                        gzip.decompress(item.read_bytes())
                    )
                else:
                    shutil.copyfile(item, target / item.name)
        return GhResult(0, "", "")


@dataclass
class ReplayGit:
    """A ``GitRunner`` answering exactly the recorded calls (stdin checked when recorded)."""

    transcript: list[dict]
    calls: list[list[str]] = field(default_factory=list)

    def __call__(
        self,
        args: Sequence[str],
        *,
        cwd: Path,
        env: Mapping[str, str] | None = None,
        input: str | None = None,
    ) -> GitResult:
        args = list(args)
        self.calls.append(args)
        for entry in self.transcript:
            if entry["args"] == args and entry.get("input") in (None, input):
                return GitResult(entry["returncode"], entry["stdout"], "")
        raise AssertionError(f"replay: unrecorded git call {args}")


# ---- recording (driving a real run) ---------------------------------------------------------


@dataclass
class RecordingGit:
    """Wraps a real ``GitRunner``; keeps every call for ``run.json``'s ``git``."""

    inner: GitRunner
    transcript: list[dict] = field(default_factory=list)

    def __call__(self, args, *, cwd, env=None, input=None) -> GitResult:
        result = self.inner(args, cwd=cwd, env=env, input=input)
        entry = {"args": list(args), "returncode": result.returncode, "stdout": result.stdout}
        if input is not None:
            entry["input"] = input
        if entry not in self.transcript:
            self.transcript.append(entry)
        return result


@dataclass
class RecordingGh:
    """Wraps a real ``GhRunner``; copies every downloaded artifact into ``artifacts``."""

    inner: GhRunner
    artifacts: Path
    calls: list[list[str]] = field(default_factory=list)

    def __call__(self, args: Sequence[str]) -> GhResult:
        result = self.inner(args)
        self.calls.append(list(args))
        if list(args[:2]) == ["run", "download"] and result.returncode == 0:
            dest = Path(_flag(list(args), "-D") or ".")
            for folder in dest.iterdir():
                if folder.is_dir() and not (self.artifacts / folder.name).exists():
                    shutil.copytree(folder, self.artifacts / folder.name)
        return result
