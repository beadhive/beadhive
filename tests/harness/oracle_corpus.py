"""The M3 oracle corpus: per-operation fixture templates, their factory and the record command
(bh-m53a0u; S5 of the bh-0clmey review).

WHAT IS HERE. ``tests/oracle/corpus/`` holds the recordings of the M3 commands; ``CASES`` below is
the ONE list of what is recorded and how; ``record`` is the one command that writes the corpus
(``just oracle-record``). The case FORMAT, normalizers, error kinds and effect dumpers are the
sibling ``oracle_*`` modules and are only called.

THE FIXTURE TEMPLATE IS PART OF THE CORPUS (ADR Decision 9 rule 1: effects in a fixture hive). Each
case records ``fixture = {template, digest, cwd, effects}`` in its ``cases.json`` entry, so the
case digest covers it and the drift CLI builds, per case, the fixture the case was recorded in:
a case recorded under a non-empty config no longer reads as DRIFT under an empty one.

* A TEMPLATE is a folder of SEED files under ``tests/oracle/templates/<name>/``
  (``template.json``, ``config.yaml``, ``host.yaml``, and ``beads.ndjson`` for a hive). Its digest
  (``template_digest``) is a sha256 over the builder version, the name and every seed file, so
  editing a seed, or the builder, invalidates every case recorded under it until it is re-recorded.
* Seeds, not built trees, are checked in: a ``.git`` directory cannot live in this repository, a
  linked worktree's ``.git`` file is refused by ``copy_template`` on purpose, and bd's Dolt store is
  git-ignored. The BUILT template is made once per process (``TemplateCache``) and every case
  receives a private ``copy_template`` of it, plus its own per-case steps (``git worktree add``).
* Determinism comes from the seeds: ``bd import`` of ``beads.ndjson`` (fixed ids and timestamps),
  fixed git author and commit dates, a fixed host identity. Nothing is read from the host: the
  command's environment is built from scratch (``world_env``), so no host variable, token or config
  value can reach a recording.

ROOTS. A case world is ONE directory (``<case_dir>/world``) holding ``bh-home``, ``home``,
``tmp`` (a per-case ``TMPDIR``), ``worktrees``, ``workspace`` (the hive's main clone and its bd
store), ``config.yaml`` and ``gitconfig``; every one of them is claimed as a root, and the runner
refuses a fixture whose root resolves outside the case directory. Isolation is only as strong as
what is claimed: bd runs EMBEDDED (no Dolt server, no port), so nothing else needs a claim.

Usage, inside the fence::

    PYTHONPATH=tests ./scripts/hermetic.sh uv run python tests/harness/oracle_corpus.py record
"""

from __future__ import annotations

import argparse
import atexit
import functools
import hashlib
import inspect
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from harness import oracle_cases as oc
from harness import oracle_effects as fx
from harness import oracle_runner as rn
from harness.oracle_errors import OracleError

_REPO = Path(__file__).resolve().parents[2]
TEMPLATES_ROOT = _REPO / "tests" / "oracle" / "templates"
CORPUS_ROOT = _REPO / "tests" / "oracle" / "corpus"

FIXED_DATE = "2026-01-01T00:00:00Z"
FIXTURE_KEYS = ("template", "digest", "cwd", "effects", "tools")
CWDS = ("hive", "world")
EFFECTS = ("none", "config", "config-bytes", "hive")
_BEAD_BRANCH = "wt/bead/issue/{}"


class TemplateError(OracleError):
    """A template is missing, changed since the recording, or cannot be built."""


# --- templates -----------------------------------------------------------------------------------


def builder_digest() -> str:
    """sha256 over everything that decides what a template and its per-case world contain: the
    SOURCE of the build functions (including the per-case worktree step in ``build_case_fixture``)
    and the constants they use. Changing any of them changes every template digest (and needs a
    re-record) with no hand-bumped version."""
    parts = [
        inspect.getsource(fn)
        for fn in (
            world_env,
            _commit_env,
            _run,
            hive_main,
            load_spec,
            build_template,
            _build_hive,
            build_case_fixture,
            rn.copy_template,
            TemplateCache.get,
        )
    ]
    parts += [f"FIXED_DATE={FIXED_DATE!r}", f"_BEAD_BRANCH={_BEAD_BRANCH!r}"]
    return hashlib.sha256("\0".join(parts).encode()).hexdigest()


def tool_versions() -> str:
    """The first line of ``bd --version`` and ``git --version``, as one string. Recorded per case:
    a host bd or git upgrade can change bd/git output and must fail by name, not read as drift."""
    found = []
    for tool in ("bd", "git"):
        done = subprocess.run(
            [tool, "--version"],
            env={"PATH": os.environ.get("PATH", ""), "HOME": "/nonexistent"},
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
        first = done.stdout.strip().splitlines()[:1]
        if done.returncode != 0 or not first:
            raise TemplateError(f"cannot read '{tool} --version'")
        found.append(f"{tool}: {first[0]}")
    return "; ".join(found)


def corpus_for_installed_bd(corpus: Path, bd_line: str | None = None) -> Path:
    """The recording that matches the ``bd`` on PATH (bh-evydg6, two toolchains).

    bd's own output differs between releases (1.4.0 adds fields to list and search JSON), and the
    stable and latest toolchains ship different bds, so the corpus holds one recording per bd:
    ``corpus`` is the primary (the stable toolchain's bd), and a sibling ``<corpus>-bd-X.Y.Z``
    holds the recording made with that tagged release. The installed bd's tag selects the sibling
    when it exists; any other bd gets the primary, whose ``tools`` check then names the mismatch.
    """
    try:
        line = bd_line if bd_line is not None else tool_versions().split("; ", 1)[0]
    except (
        TemplateError,
        OSError,
    ):  # no readable bd: the primary, whose replay then names the missing tool
        return corpus
    match = re.search(r"bd version (\d+\.\d+\.\d+)(?!\S)", line)
    if match:
        sibling = corpus.with_name(f"{corpus.name}-bd-{match.group(1)}")
        if sibling.is_dir():
            return sibling
    return corpus


def template_digest(templates_root: Path, name: str) -> str:
    """sha256 over the builder version, the template name and every seed file (name, length,
    bytes). ``cases.json`` records it per case, so a changed seed fails the replay by name."""
    folder = templates_root / name
    if not folder.is_dir():
        raise TemplateError(f"fixture template {name!r} is not a folder under {templates_root}")
    digest = hashlib.sha256(f"oracle-template/{builder_digest()}\n{name}\n".encode())
    for path in sorted(p for p in folder.rglob("*") if p.is_file()):
        data = path.read_bytes()
        digest.update(f"{path.relative_to(folder).as_posix()}:{len(data)}\n".encode())
        digest.update(data)
    return digest.hexdigest()


def load_spec(templates_root: Path, name: str) -> dict[str, Any]:
    path = templates_root / name / "template.json"
    try:
        spec = json.loads(path.read_text())
    except (OSError, json.JSONDecodeError) as exc:
        raise TemplateError(f"{name}: cannot read template.json: {exc}") from exc
    if not isinstance(spec, dict) or spec.get("kind") not in ("config", "hive"):
        raise TemplateError(f"{name}: template.json needs kind 'config' or 'hive'")
    return spec


# NOTE (bh-1e1b9k): ``world_env`` still spells the fence marker's name literally, on purpose. Its
# source is part of ``builder_digest`` below, so any edit to it changes every template digest and
# forces a full corpus re-record. The name is the port's alias (scripts/isolation.py FENCE_MARKER).
def world_env(world: Path) -> dict[str, str]:
    """The WHOLE environment of every command run in a case world: built from scratch, so nothing
    of the host (no token, no ``BEADS_*``, no real config path) can reach a recording. ``PATH`` is
    the one value taken from the host (to find ``bd``, ``git`` and ``dolt``)."""
    return {
        "PATH": os.environ.get("PATH", ""),
        "HOME": str(world / "home"),
        "XDG_CONFIG_HOME": str(world / "home" / ".config"),
        "TMPDIR": str(world / "tmp"),
        "BH_HOME": str(world / "bh-home"),
        "BH_CONFIG": str(world / "config.yaml"),
        "BH_WORKTREES": str(world / "worktrees"),
        "GIT_WORKSPACE": str(world / "workspace"),
        "GIT_CONFIG_GLOBAL": str(world / "gitconfig"),
        "GIT_CONFIG_SYSTEM": os.devnull,
        "PAGER": "cat",
        "GIT_PAGER": "cat",
        "GIT_TERMINAL_PROMPT": "0",
        "BD_NON_INTERACTIVE": "1",
        "BD_DISABLE_METRICS": "1",
        "NO_COLOR": "1",
        "BH_SKIP_SETUP_CHECK": "1",
        "TZ": "UTC",
        "LANG": "C.UTF-8",
        "BH_HERMETIC_FENCE": os.environ.get("BH_HERMETIC_FENCE", ""),
    }


def _commit_env(world: Path) -> dict[str, str]:
    return {
        **world_env(world),
        "GIT_AUTHOR_NAME": "Fixture",
        "GIT_AUTHOR_EMAIL": "fixture@example.invalid",
        "GIT_COMMITTER_NAME": "Fixture",
        "GIT_COMMITTER_EMAIL": "fixture@example.invalid",
        "GIT_AUTHOR_DATE": FIXED_DATE,
        "GIT_COMMITTER_DATE": FIXED_DATE,
    }


def _run(cmd: Sequence[str], env: Mapping[str, str], cwd: Path) -> str:
    oc.require_fence()
    done = subprocess.run(
        list(cmd),
        cwd=cwd,
        env=dict(env),
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=180,
        check=False,
    )
    if done.returncode != 0:
        raise TemplateError(
            f"{' '.join(cmd)} in {cwd.name}: exit {done.returncode}: {done.stderr.strip()[:400]}"
        )
    return done.stdout


def hive_main(world: Path, spec: Mapping[str, Any]) -> Path:
    return world / "workspace" / "github" / spec["org"] / spec["repo"]


def build_template(templates_root: Path, name: str, dest: Path) -> Path:
    """Build template ``name`` into ``dest`` (which must not exist) from its seed files."""
    oc.require_fence()
    templates_root = templates_root.resolve()  # commands run in other directories
    spec = load_spec(templates_root, name)
    seeds = templates_root / name
    env = _commit_env(dest)
    for sub in ("bh-home", "home", "tmp", "worktrees", "workspace"):
        (dest / sub).mkdir(parents=True)
    (dest / "gitconfig").write_text(
        "[core]\n\texcludesFile = /dev/null\n[init]\n\tdefaultBranch = main\n"
    )
    shutil.copy(seeds / "host.yaml", dest / "bh-home" / "host.yaml")
    shutil.copy(seeds / "config.yaml", dest / "config.yaml")
    if spec["kind"] == "hive":
        _build_hive(seeds, dest, spec, env)
    return dest


def _build_hive(seeds: Path, world: Path, spec: Mapping[str, Any], env: Mapping[str, str]) -> None:
    main = hive_main(world, spec)
    main.mkdir(parents=True)
    git = ["git", "-c", "commit.gpgsign=false"]
    _run(["git", "init", "-q", "-b", "main"], env, main)
    _run(["git", "config", "user.name", "Fixture"], env, main)
    _run(["git", "config", "user.email", "fixture@example.invalid"], env, main)
    (main / "README.md").write_text("# fixture hive\n")
    # bd init drops AGENTS.md, CLAUDE.md and tool folders next to .beads: ignore them as a hive does
    (main / ".gitignore").write_text(
        ".beads/\n.beads.gate.lock\nAGENTS.md\nCLAUDE.md\n.codex/\n.agents/\n.claude/\n.cursor/\n"
    )
    _run([*git, "add", "-A"], env, main)
    _run([*git, "commit", "-q", "-m", "chore: init"], env, main)
    for bead in spec.get("bead_branches", []):
        _run(["git", "switch", "-q", "-c", _BEAD_BRANCH.format(bead)], env, main)
        (main / f"{bead}.txt").write_text(f"work for {bead}\n")
        _run([*git, "add", "-A"], env, main)
        _run([*git, "commit", "-q", "-m", f"feat(fixture): work for {bead}"], env, main)
        _run(["git", "switch", "-q", "main"], env, main)
    # EMBEDDED bd: no Dolt server and no port, so a copy of the tree is a whole independent store.
    _run(["bd", "init", "--prefix", spec["prefix"], "--quiet"], env, main)
    # the seed is .ndjson, not .jsonl: this repository git-ignores *.jsonl (bead exports)
    _run(["bd", "import", str(seeds / "beads.ndjson")], env, main)
    # bd init points core.hooksPath at an ABSOLUTE path inside the tree it was built in; a copy
    # would still run the template's hooks (shared state) and the path would leak into every dump.
    _run(["git", "config", "--unset", "core.hooksPath"], env, main)


class TemplateCache:
    """Builds each template once per process, under a lock, into a scratch folder that is removed
    at exit. Cases copy from it and never write to it."""

    def __init__(self, templates_root: Path, scratch: Path | None = None) -> None:
        self.templates_root = templates_root
        self._scratch = scratch
        self._built: dict[str, Path] = {}
        self._lock = threading.Lock()

    def get(self, name: str) -> Path:
        with self._lock:
            if name not in self._built:
                if self._scratch is None:
                    self._scratch = Path(tempfile.mkdtemp(prefix="oracle-templates-"))
                    atexit.register(shutil.rmtree, self._scratch, ignore_errors=True)
                dest = self._scratch / name
                try:
                    self._built[name] = build_template(self.templates_root, name, dest)
                except BaseException:
                    shutil.rmtree(dest, ignore_errors=True)  # a half-built template is never reused
                    raise
            return self._built[name]

    def prewarm(self, names: Sequence[str], jobs: int) -> None:
        """Build the templates ``names`` CONCURRENTLY (bh-pxwg1m), each exactly as ``get`` builds
        it, so parallel cases do not queue behind one ``get`` lock while every template is built
        in turn. Call it before the cases start: a ``get`` of the same name racing it would build
        into the same folder. A template that fails to build is left unbuilt (and its half-built
        tree removed): the cases that need it then fail by name through ``get``."""
        with self._lock:
            todo = sorted(set(names) - set(self._built))
            if not todo:
                return
            if self._scratch is None:
                self._scratch = Path(tempfile.mkdtemp(prefix="oracle-templates-"))
                atexit.register(shutil.rmtree, self._scratch, ignore_errors=True)
            scratch = self._scratch

        def one(name: str) -> None:
            dest = scratch / name
            try:
                built = build_template(self.templates_root, name, dest)
            except Exception:
                shutil.rmtree(dest, ignore_errors=True)
                return
            with self._lock:
                self._built.setdefault(name, built)

        with ThreadPoolExecutor(max_workers=max(1, min(jobs, len(todo)))) as pool:
            list(pool.map(one, todo))


# --- fixtures ------------------------------------------------------------------------------------


@dataclass
class Built:
    """A case fixture and what the recorder needs beyond it."""

    fixture: rn.CaseFixture
    world: Path
    main: Path | None
    reset: Callable[[], None] = field(default=lambda: None)


def _bd_reader(world: Path, main: Path) -> Callable[..., Any]:
    """``bd ... --json`` run with the WORLD's environment (never the process one)."""
    env = world_env(world)

    def read(*args: str) -> Any:
        oc.require_fence()
        done = subprocess.run(
            ["bd", "-C", str(main), *args, "--json"],
            env=env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )
        if done.returncode != 0:
            return None
        text = done.stdout.strip()
        if text in ("", "null"):
            return []
        try:
            return json.loads(text)
        except json.JSONDecodeError:
            return None

    return read


def _scrub(world: Path) -> dict[str, str]:
    return {str(p): "<WORLD>" for p in {world, world.resolve()}}


def config_bytes_dump(world: Path, scrub: Mapping[str, str]) -> fx.Dumper:
    """The host ``config.yaml`` as its RAW BYTES (text), with the world path scrubbed: a port that
    drops a comment, reorders keys or changes quoting differs (bh-ijbztw wants the file bytes). The
    only loosening is the scrub label. A missing file dumps as ``<absent>``."""
    path = world / "config.yaml"

    def dump() -> str:
        text = path.read_text(encoding="utf-8") if path.is_file() else "<absent>\n"
        for literal, label in sorted(scrub.items(), key=lambda kv: -len(kv[0])):
            text = text.replace(literal, label)
        return f"== host config.yaml ==\n{text}"

    return fx.Dumper(dump, fx._scrub_loosenings(scrub))


def effects_dumper(kind: str, world: Path, main: Path | None) -> oc.EffectsDumper | None:
    """The dumper a case was recorded with. ``config``: the host and fleet layers as parsed data.
    ``hive``: the bd store, the git state and the config layers. ``none``: no effects."""
    if kind == "none":
        return None
    scrub = _scrub(world)
    layers = {"host": world / "config.yaml", "fleet": world / "bh-home" / "hq" / "fleet.yaml"}
    config = fx.config_layers_dump(layers, normalize=(), scrub=scrub)
    if kind == "config":
        return config
    if kind == "config-bytes":
        return config_bytes_dump(world, scrub)
    if kind == "hive" and main is not None:
        return fx.compose(
            beads=fx.beads_dump(
                main,
                read=_bd_reader(world, main),
                normalize=(),
                scrub=scrub,
                alias_ids=False,
            ),
            git=fx.git_dump(main, scrub=scrub, env=world_env(world)),
            config=config,
        )
    raise OracleError(f"unknown effects kind {kind!r} (or a hive dump with no hive)")


def build_case_fixture(
    case_dir: Path,
    built_template: Path,
    spec: Mapping[str, Any],
    *,
    cwd: str,
    effects: str,
    argv0: Sequence[str],
) -> Built:
    """One case's private world: ``copy_template`` of the built template, its per-case steps, a
    runner with the world's own environment, and every root claimed."""
    if cwd not in CWDS or effects not in EFFECTS:
        raise OracleError(f"bad fixture declaration cwd={cwd!r} effects={effects!r}")
    world = rn.copy_template(built_template, case_dir / "world")
    env = world_env(world)
    main: Path | None = None
    roots = {
        rn.REQUIRED_ROOT: world / "bh-home",
        "home": world / "home",
        "tmp": world / "tmp",
        "worktrees": world / "worktrees",
        "workspace": world / "workspace",
        "config": world / "config.yaml",
        "gitconfig": world / "gitconfig",
    }
    if spec["kind"] == "hive":
        main = hive_main(world, spec)
        roots["hive"] = main
        roots["store"] = main / ".beads"
        for bead in spec.get("worktrees", []):
            target = world / "worktrees" / "github" / spec["org"] / spec["repo"] / bead
            target.parent.mkdir(parents=True, exist_ok=True)
            _run(
                ["git", "worktree", "add", "-q", str(target), _BEAD_BRANCH.format(bead)], env, main
            )
            roots[f"worktree:{bead}"] = target
    elif cwd == "hive":
        raise OracleError("a case in the 'hive' cwd needs a hive template")
    cwd_path = main if (cwd == "hive" and main is not None) else world
    runner = oc.subprocess_runner(list(argv0), env=env, cwd=cwd_path)
    original = (world / "config.yaml").read_text()

    def reset() -> None:
        (world / "config.yaml").write_text(original)

    return Built(
        rn.CaseFixture(runner, roots, effects_dumper(effects, world, main)), world, main, reset
    )


def recorded_templates(corpus: Path, operations: Sequence[str] | None = None) -> set[str]:
    """The fixture templates the cases of ``corpus`` (or of ``operations``) record. An unreadable
    entry contributes nothing here: the replay itself fails that case by name."""
    names: set[str] = set()
    if not corpus.is_dir():
        return names
    for folder in sorted(p for p in corpus.iterdir() if p.is_dir()):
        if operations is not None and folder.name not in operations:
            continue
        try:
            cases = oc._read_index(folder).get("cases", {})
        except (OSError, ValueError, AttributeError):
            continue
        for entry in cases.values() if isinstance(cases, dict) else ():
            fixture = entry.get("fixture") if isinstance(entry, dict) else None
            if isinstance(fixture, dict) and isinstance(fixture.get("template"), str):
                names.add(fixture["template"])
    return names


def corpus_fixture_factory(
    corpus: Path,
    templates_root: Path,
    argv0: Sequence[str],
    *,
    fallback_template: Path | None = None,
    cache: TemplateCache | None = None,
) -> rn.FixtureFactory:
    """The drift CLI's factory: for each case, the fixture ITS ENTRY names (template, cwd, effects).

    The template digest is re-computed first and a changed template fails the case by name (the
    seeds were edited, or the builder was, since the recording). A case with no ``fixture`` entry
    falls back to the plain config world (``fallback_template``), as before this bead.
    """
    shared = cache or TemplateCache(templates_root)
    fallback = rn.config_fixture_factory(list(argv0), fallback_template)
    # Read once per factory (bh-pxwg1m: it was two processes per case); every case of the run
    # still compares its recorded tools against it.
    installed_tools = functools.cache(tool_versions)

    def build(case_dir: Path, operation: str, name: str) -> rn.CaseFixture:
        recorded = oc.load_case(corpus / operation, name).fixture
        if not recorded:
            return fallback(case_dir, operation, name)
        template = recorded["template"]
        actual = template_digest(templates_root, template)
        if actual != recorded["digest"]:
            raise TemplateError(
                f"{operation}/{name}: fixture template {template!r} changed since the recording "
                f"(digest {actual[:12]}, recorded {recorded['digest'][:12]}); re-record the corpus"
            )
        installed = installed_tools()
        if installed != recorded.get("tools"):
            raise TemplateError(
                f"{operation}/{name}: tool versions changed since the recording "
                f"(installed {installed!r}, recorded {recorded.get('tools')!r}); this is a host "
                "upgrade, not Python drift: re-record the corpus"
            )
        spec = load_spec(templates_root, template)
        built = build_case_fixture(
            case_dir,
            shared.get(template),
            spec,
            cwd=recorded.get("cwd", "world"),
            effects=recorded.get("effects", "none"),
            argv0=argv0,
        )
        return built.fixture

    return build


# --- the cases -----------------------------------------------------------------------------------


@dataclass(frozen=True)
class CaseSpec:
    operation: str
    name: str
    args: tuple[str, ...]
    template: str = "hive-fx"
    cwd: str = "hive"
    effects: str = "hive"
    normalizers: tuple[str, ...] = ()
    #: bd's own non-zero exit and text (opaque-argv operations; recorded as ``bd-passthrough``).
    bd_passthrough: bool = False
    #: a free-text refusal or click usage error with no class to name (declared ``refusal``).
    refusal: bool = False
    #: the command rewrites the fixture, so the second run needs a reset (the config file).
    mutates: bool = False
    expect_json: bool | None = None


def _c(operation: str, name: str, *args: str, **kw: Any) -> CaseSpec:
    return CaseSpec(operation, name, tuple(args), **kw)


_WT = ("worktree-path",)
_REV = ("bd-revision",)
_HOOK = {"expect_json": True}
_CFG = {"template": "config-host", "cwd": "world", "effects": "config"}
_SET = {**_CFG, "effects": "config-bytes", "mutates": True}
_PASS = {"bd_passthrough": True}
_REFUSE = {"refusal": True}
_REFUSE_SET = {**_CFG, "effects": "config-bytes", **_REFUSE}  # the file must stay untouched
_HIVE = ("hive-path",)
_ROUTED = {"cwd": "world", "normalizers": _HIVE}  # a routed bd: frames name the hive's checkout
_FLEET = {**_ROUTED, "template": "hive-fx-fleet"}
_FLEET_REV = {**_FLEET, "normalizers": (*_HIVE, *_REV)}  # `bd show --json` carries a revision
_ROUTED_REFUSE = {**_ROUTED, **_REFUSE}
_TEXT = {"expect_json": False}  # `--json` with frames around bd's JSON: not one document
_TRIPLET = "github/fixorg/fixhive"

CASES: tuple[CaseSpec, ...] = (
    # --- hive context: the SessionStart hook output (G2) is JSON and non-empty in a hive --------
    _c("hive.context", "hook-json-in-hive", "hive", "context", "--hook-json", **_HOOK),
    _c("hive.context", "text-in-hive", "hive", "context"),
    _c("hive.context", "hook-json-outside-a-hive", "hive", "context", "--hook-json", **_CFG),
    _c("hive.context", "text-outside-a-hive", "hive", "context", **_CFG),
    # --- bd: the read verbs of the allow-list (bh-wr0cn5) ---------------------------------------
    _c("bd", "show", "bd", "show", "fx-aaa"),
    _c("bd", "show-json", "bd", "show", "fx-aaa", "--json", normalizers=_REV),
    _c("bd", "show-closed", "bd", "show", "fx-ccc"),
    _c("bd", "show-not-found", "bd", "show", "fx-nope", **_PASS),
    _c("bd", "show-without-an-id", "bd", "show", **_PASS),
    _c("bd", "comments", "bd", "comments", "fx-aaa"),
    _c("bd", "comments-json", "bd", "comments", "fx-aaa", "--json"),
    _c("bd", "comments-none", "bd", "comments", "fx-bbb"),
    _c("bd", "comments-not-found", "bd", "comments", "fx-nope", **_PASS),
    _c("bd", "list", "bd", "list"),
    _c("bd", "list-json", "bd", "list", "--json"),
    _c("bd", "list-all", "bd", "list", "--all"),
    _c("bd", "list-status-closed", "bd", "list", "--status", "closed"),
    _c("bd", "list-bad-status", "bd", "list", "--status", "bogus", **_PASS),
    _c("bd", "search", "bd", "search", "Fixture"),
    _c("bd", "search-json", "bd", "search", "Fixture", "--json"),
    _c("bd", "search-no-match", "bd", "search", "zzz-no-such-text"),
    _c("bd", "search-bad-flag", "bd", "search", "Fixture", "--bogus", **_PASS),
    # bh's own refusal text (not bd's): the host config has passthrough.bd_enabled off
    _c("bd", "passthrough-disabled", "bd", "show", "fx-aaa", **_CFG, **_REFUSE),
    # --- bd: hive routing through the root options (bh-huzz9g), run from OUTSIDE the hive -------
    _c("bd", "routed-show", "--hive", "fx", "bd", "show", "fx-aaa", **_ROUTED),
    _c("bd", "routed-list-json", "--hive=fx", "bd", "list", "--json", **_ROUTED, **_TEXT),
    _c("bd", "routed-by-triplet", "--hive", _TRIPLET, "bd", "search", "Fixture", **_ROUTED),
    _c("bd", "routed-comments", "--hive", "fixhive", "bd", "comments", "fx-aaa", **_ROUTED),
    _c("bd", "routed-not-found", "--hive", "fx", "bd", "show", "fx-nope", **_ROUTED, **_PASS),
    _c("bd", "all-list", "-a", "bd", "list", **_ROUTED),
    _c("bd", "all-in-the-hive", "--all", "bd", "list", "--status", "closed", normalizers=_HIVE),
    # two registered hives, one without a checkout: a frame each, a skip line, a summary
    _c("bd", "all-fleet", "--all", "bd", "list", **_FLEET),
    _c("bd", "all-fleet-json", "-a", "bd", "show", "fx-aaa", "--json", **_FLEET_REV, **_TEXT),
    # the payload's refusals: an unknown hive, a routing option after `bd`
    _c("bd", "routed-unknown-hive", "--hive", "nope", "bd", "show", "fx-aaa", **_ROUTED_REFUSE),
    _c("bd", "routed-unknown-triplet", "--hive", "github/o/nope", "bd", "list", **_ROUTED_REFUSE),
    _c("bd", "routing-flag-after-bd", "bd", "--hive", "fx", "show", "fx-aaa", **_REFUSE),
    # --- work issue / list / ready: bd passthrough with first-class names -----------------------
    _c("work.issue", "show", "work", "issue", "fx-aaa"),
    _c("work.issue", "show-json", "work", "issue", "fx-aaa", "--json", normalizers=_REV),
    _c("work.issue", "show-with-a-dependency", "work", "issue", "fx-bbb"),
    _c("work.issue", "not-found", "work", "issue", "fx-nope", **_PASS),
    # click rejects the argv before bh runs: the rich Error box is the contract (exit 2)
    _c("work.issue", "usage-error-no-id", "work", "issue", **_REFUSE),
    _c("work.list", "list", "work", "list"),
    _c("work.list", "list-json", "work", "list", "--json"),
    _c("work.list", "list-status-open", "work", "list", "--status", "open"),
    _c("work.list", "bad-status", "work", "list", "--status", "bogus", **_PASS),
    # the root callback refuses hive routing on any verb but `bd` / `git` (bh-huzz9g)
    _c("work.list", "routing-refused", "--hive", "fx", "work", "list", **_REFUSE),
    _c("work.ready", "ready", "work", "ready"),
    _c("work.ready", "ready-json", "work", "ready", "--json"),
    _c("work.ready", "bad-flag", "work", "ready", "--bogus", **_PASS),
    # --- work brief / show ------------------------------------------------------------------------
    _c("work.brief", "brief", "work", "brief", "fx-aaa"),
    _c("work.brief", "brief-without-acceptance", "work", "brief", "fx-bbb"),
    _c("work.brief", "brief-for-a-hive", "work", "brief", "fx-aaa", "--hive", "fx"),
    _c("work.brief", "missing-bead", "work", "brief", "fx-nope", **_REFUSE),
    _c("work.show", "log", "work", "show", "fx-aaa"),
    _c("work.show", "log-and-stat", "work", "show", "fx-aaa", "--view", "log", "--view", "stat"),
    _c("work.show", "json", "work", "show", "fx-aaa", "--json"),
    _c("work.show", "branch-not-found", "work", "show", "fx-nope"),
    # --- worktree path ----------------------------------------------------------------------------
    _c("worktree.path", "by-bead", "worktree", "path", "--bead", "fx-aaa", normalizers=_WT),
    _c(
        "worktree.path",
        "no-managed-worktree",
        "worktree",
        "path",
        "--bead",
        "fx-nope",
        normalizers=_WT,
        **_REFUSE,
    ),  # fmt: skip
    _c("worktree.path", "by-ref", "worktree", "path", "fx-aaa", normalizers=_WT),
    # --- config get: host and hive layers, never the fleet layer (HQ is out until M4) ------------
    _c("config.get", "int", "config", "get", "work.max_commits", **_CFG),
    _c("config.get", "string", "config", "get", "work.review_gate", **_CFG),
    _c("config.get", "map", "config", "get", "work", **_CFG),
    _c("config.get", "list", "config", "get", "providers", **_CFG),
    _c("config.get", "scope-host", "config", "get", "--scope", "host", "work.max_commits", **_CFG),
    _c("config.get", "as-a-hive-sees-it", "config", "get", "--hive", "fx", "providers"),
    _c("config.get", "missing-key", "config", "get", "nope.key", **_CFG, **_REFUSE),
    # --- config set / unset: host level only, with the file as the effect -------------------------
    _c("config.set", "int", "config", "set", "work.max_commits", "9", **_SET),
    _c("config.set", "string", "config", "set", "work.review_gate", "agent", **_SET),
    _c("config.set", "bool", "config", "set", "passthrough.bd_enabled", "true", **_SET),
    _c(
        "config.set",
        "json-list",
        "config",
        "set",
        "--json",
        "providers",
        '["github", "gitlab"]',
        expect_json=False,
        **_SET,
    ),  # --json here parses the VALUE
    _c(
        "config.set",
        "scope-host",
        "config",
        "set",
        "--scope",
        "host",
        "work.max_commits",
        "7",
        **_SET,
    ),
    _c(
        "config.set",
        "schema-violation",
        "config",
        "set",
        "work.max_commits",
        "notanint",
        **_REFUSE_SET,
    ),  # fmt: skip
    _c("config.unset", "missing-key", "config", "unset", "nope.key", **_REFUSE_SET),
    _c("config.unset", "key", "config", "unset", "work.validate_cmd", **_SET),
    _c(
        "config.unset",
        "scope-host",
        "config",
        "unset",
        "--scope",
        "host",
        "work.review_gate",
        **_SET,
    ),
    _c("config.unset", "whole-section", "config", "unset", "work", **_SET),
)


def argv0() -> list[str]:
    return rn._default_argv0()


def record(
    only: Sequence[str] = (),
    *,
    corpus: Path = CORPUS_ROOT,
    templates_root: Path = TEMPLATES_ROOT,
    cases: Sequence[CaseSpec] = CASES,
    work_dir: Path | None = None,
) -> list[oc.Case]:
    """The record command: run each case twice in a fresh fixture and write it with its digest.

    With no ``only`` (operations) the whole corpus is wiped first, so a case dropped from ``CASES``
    leaves no stale recording; with ``only`` just those operations are rewritten.
    """
    oc.require_fence()
    wanted = [c for c in cases if not only or c.operation in only]
    if not wanted:
        raise OracleError(f"no case matches {list(only)!r}")
    if not only and corpus.exists():
        shutil.rmtree(corpus)
    for operation in only:
        shutil.rmtree(corpus / operation, ignore_errors=True)
    cache = TemplateCache(templates_root)
    written: list[oc.Case] = []
    holder = tempfile.TemporaryDirectory(prefix="oracle-record-") if work_dir is None else None
    base = Path(holder.name) if holder is not None else work_dir
    assert base is not None
    try:
        for index, spec in enumerate(wanted):
            template_spec = load_spec(templates_root, spec.template)
            built = build_case_fixture(
                base / f"{index:04d}",
                cache.get(spec.template),
                template_spec,
                cwd=spec.cwd,
                effects=spec.effects,
                argv0=argv0(),
            )
            rn.check_isolation(base / f"{index:04d}", built.fixture.roots)
            case = oc.record_case(
                corpus,
                name=spec.name,
                operation=spec.operation,
                args=spec.args,
                runner=built.fixture.runner,
                expect_json=spec.expect_json,
                normalizers=spec.normalizers,
                reset=built.reset if spec.mutates else None,
                effects_dumper=built.fixture.dumper,
                bd_passthrough=spec.bd_passthrough,
                refusal=spec.refusal,
                fixture={
                    "template": spec.template,
                    "digest": template_digest(templates_root, spec.template),
                    "cwd": spec.cwd,
                    "effects": spec.effects,
                    "tools": tool_versions(),
                },
            )
            written.append(case)
            print(f"recorded {spec.operation}/{spec.name} (exit {case.status})", flush=True)
    finally:
        if holder is not None:
            holder.cleanup()
    return written


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Record the M3 oracle corpus (run in the fence).")
    sub = parser.add_subparsers(dest="command", required=True)
    rec = sub.add_parser("record")
    rec.add_argument("--only", action="append", default=[], metavar="OPERATION")
    rec.add_argument(
        "--corpus",
        type=Path,
        default=CORPUS_ROOT,
        help="write here (the sibling <corpus>-bd-X.Y.Z records another bd's output)",
    )
    args = parser.parse_args(list(sys.argv[1:] if argv is None else argv))
    try:
        record(args.only, corpus=args.corpus)
    except OracleError as exc:
        print(f"FAILED: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
