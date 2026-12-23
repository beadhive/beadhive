"""The clean-checkout key runner every gate hands the attest-key evaluator (bh-qhrl6).

:class:`CheckoutKeyRunner` is a drop-in for the ``lambda key_cmd: worktree.clean_checkout(entry,
ref, key_cmd, **kwargs)`` each lifecycle boundary used to pass to
:func:`beadhive.selective_validation.run`: calling it does exactly that, with exactly the caller's
keyword arguments, so under engine ``slots`` nothing changes.

It can also run a gate's pending keys side by side (:meth:`CheckoutKeyRunner.run_group`), which
the evaluator does only under engine ``local``. Then the keys share one clean checkout of the
tree, created when the first grant arrives:

* in the granted execution root (``Grant.root``): a ``run_directory`` there, whose ``TMPDIR``
  every key's hermetic fence puts its scratch under;
* without roots: one ``verify-*`` worktree, today's clean-checkout location.

Its per-tree setup job runs once, under that first grant: the hive's verify init rules (what each
key's own checkout ran before) and then ``work.validation_broker.setup`` (by default
``uv sync --all-packages --inexact``, so no key's own ``uv sync --inexact`` changes the shared
``.venv`` under a reader). A failing setup command sends the gate's keys back to the sequential
slots path. Each key then runs through the same :func:`worktree.clean_checkout`, with
``shared=`` naming the checkout and its environment, so it records the same run record and the
same ledger verdict under the same ``cmd_hash``; its environment is :func:`key_environ` (the
grant reaches the key only there, never its command).

**The key environment (bh-07a74z).** Every step of a key that runs outside the isolation fence
(its recipe shell, ``cargo``, ``ruff``) and each ``work.validation_broker.setup`` command of the
setup job (by default ``uv sync --all-packages --inexact``) gets the isolation port's ``gate``
allow-list, read from the checkout's own ``scripts/isolation-profiles.toml``
(:func:`gate_allow_list`), the same file and profile ``scripts/isolate`` applies to the fenced
command. There is no second list here. The verify init rules that open the setup job are not
filtered: :func:`worktree.run_init` runs them with the parent's whole environment. When that file
is missing, unreadable or lacks the profile, :class:`KeyEnvironmentUnavailable` (a
:class:`SetupFailed`) fails the shared checkout before the setup job starts, its verify init rules
included: neither the setup job nor any key runs on the local engine, and the gate's keys go to
the sequential slots path, loudly, as for any failed setup.
"""

from __future__ import annotations

import os
import secrets
import shlex
import subprocess
import tomllib
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path

import typer

from beadhive_validation_broker import BrokerPort, Grant, current_owner

from . import otel, validation_broker_engine, validation_run_root, validation_side_by_side
from .validation_reservations import grant_environ
from .validation_side_by_side import GroupKey, GroupResult, KeyOutcome

__all__ = [
    "GATE_PROFILE",
    "PROFILES_FILE",
    "CheckoutKeyRunner",
    "EnvAllowList",
    "KeyEnvironmentUnavailable",
    "SetupFailed",
    "SetupRunner",
    "gate_allow_list",
    "key_environ",
    "run_setup",
    "subprocess_setup",
]

#: Runs one setup command in a checkout with an environment; returns its exit code.
SetupRunner = Callable[[str, Path, Mapping[str, str]], int]


class SetupFailed(RuntimeError):
    """A per-tree setup command failed: the gate's keys fall back to the slots path."""


def subprocess_setup(command: str, cwd: Path, env: Mapping[str, str]) -> int:
    """:data:`SetupRunner` over a real subprocess (output streams to this process's)."""
    try:
        return subprocess.run(shlex.split(command), cwd=cwd, env=dict(env), check=False).returncode
    except OSError as exc:
        typer.echo(f"✗ setup `{command}` could not run: {exc}", err=True)
        return 127


def run_setup(
    commands: Sequence[str], cwd: Path, env: Mapping[str, str], runner: SetupRunner
) -> None:
    """Run each setup command in order; raise :class:`SetupFailed` at the first that fails."""
    for command in commands:
        typer.echo(f"  → side-by-side setup in {cwd}: {command}")
        rc = runner(command, cwd, env)
        if rc != 0:
            raise SetupFailed(f"setup `{command}` exited {rc}")


class KeyEnvironmentUnavailable(SetupFailed):
    """The checkout's ``gate`` profile cannot be read, so no key environment can be built.

    Fail closed: it is raised before the setup job starts, its verify init rules included, so
    neither the setup job nor any key runs on the local engine. Like any :class:`SetupFailed`, it
    sends the gate's keys to the slots path."""


#: The isolation port's profile file, relative to the checkout under test, and the profile every
#: validation lane runs under. ``scripts/isolation.py`` reads the same file and profile.
PROFILES_FILE = "scripts/isolation-profiles.toml"
GATE_PROFILE = "gate"
_PROFILE_SCHEMA = 1
_ALLOW_LIST_FIELDS = ("pass_env", "pass_env_prefixes", "unset_env")


@dataclass(frozen=True)
class EnvAllowList:
    """The ``gate`` profile's environment allow-list, as read from one checkout's profile file."""

    pass_env: frozenset[str]
    pass_env_prefixes: tuple[str, ...]
    unset_env: frozenset[str]
    source: Path

    def apply(self, env: Mapping[str, str]) -> dict[str, str]:
        """The part of *env* the allow-list passes: a name in ``pass_env`` or under one of
        ``pass_env_prefixes``, never one in ``unset_env``. The same rule as the port's
        ``apply_env_policy``."""
        return {
            name: value
            for name, value in env.items()
            if (name in self.pass_env or name.startswith(self.pass_env_prefixes))
            and name not in self.unset_env
        }


def gate_allow_list(checkout: Path) -> EnvAllowList:
    """The ``gate`` profile's allow-list from *checkout*'s ``scripts/isolation-profiles.toml``.

    Reads only the three environment fields and checks them as strictly as the port does (every
    entry a variable name, so an empty prefix, which would pass everything, is refused); the
    port checks the rest of the profile at its own front door. Any failure raises
    :class:`KeyEnvironmentUnavailable` naming the file: never a fallback to the parent's whole
    environment."""
    path = Path(checkout) / PROFILES_FILE
    try:
        with path.open("rb") as handle:
            document = tomllib.load(handle)
    except (OSError, tomllib.TOMLDecodeError, UnicodeDecodeError) as exc:
        raise KeyEnvironmentUnavailable(
            f"cannot read the isolation profiles {path}: {exc}"
        ) from None
    if document.get("schema") != _PROFILE_SCHEMA:
        raise KeyEnvironmentUnavailable(f"{path}: schema must be {_PROFILE_SCHEMA}")
    profiles = document.get("profiles")
    table = profiles.get(GATE_PROFILE) if isinstance(profiles, dict) else None
    if not isinstance(table, dict):
        raise KeyEnvironmentUnavailable(f"{path}: no [profiles.{GATE_PROFILE}] table")
    fields: dict[str, list[str]] = {}
    for name in _ALLOW_LIST_FIELDS:
        value = table.get(name)
        if not isinstance(value, list) or not all(
            isinstance(entry, str) and entry.isidentifier() for entry in value
        ):
            raise KeyEnvironmentUnavailable(
                f"{path}: profiles.{GATE_PROFILE}.{name} must be a list of variable names"
            )
        fields[name] = value
    return EnvAllowList(
        pass_env=frozenset(fields["pass_env"]),
        pass_env_prefixes=tuple(fields["pass_env_prefixes"]),
        unset_env=frozenset(fields["unset_env"]),
        source=path,
    )


#: Never reach a key: keys do not choose an engine, and a nested ``check-all-native`` must not
#: recurse into the local runner.
_KEY_DROPPED_NAMES = frozenset({validation_broker_engine.ENGINE_ENV})


def key_environ(
    grant: Grant, allow_list: EnvAllowList, overlay: Mapping[str, str] | None = None
) -> dict[str, str]:
    """A key's environment on the local engine, for every step outside the fence (bh-07a74z).

    The setup job's ``work.validation_broker.setup`` commands get it too; its verify init rules
    do not.

    The parent's environment filtered by *allow_list* (the isolation port's ``gate`` profile:
    ``pass_env`` and ``pass_env_prefixes``, minus ``unset_env``); then the grant
    (:func:`grant_environ`: ``BH_GRANT_*`` and ``BH_VALIDATION_LEASE`` come only from the grant,
    never the parent); without ``BH_VALIDATION_BROKER_ENGINE`` (no key chooses an engine); then
    the run directory's overlay (``TMPDIR``), with the telemetry and colour neutrality every
    validation child gets (``OTEL_SDK_DISABLED=true``, ``NO_COLOR=1``).

    *allow_list* is required: there is no unfiltered key environment. The fenced command is
    filtered again by the port, from the same file."""
    from . import worktree_verify

    parent = otel.telemetry_neutral_env()
    env = grant_environ(grant, base=allow_list.apply(parent))
    for name in _KEY_DROPPED_NAMES:
        env.pop(name, None)
    env.update(overlay or {})
    env["OTEL_SDK_DISABLED"] = "true"
    return worktree_verify.impl__color_neutral_env(env)


@dataclass
class _GateWorkspace:
    runner: CheckoutKeyRunner
    root: str | None
    checkout: Path
    allow_list: EnvAllowList
    overlay: Mapping[str, str] = field(default_factory=dict)

    def execute(
        self, key: GroupKey, grant: Grant, admission: Mapping[str, object] | None = None
    ) -> int:
        from . import worktree_verify

        shared = worktree_verify.SharedCheckout(
            self.checkout, key_environ(grant, self.allow_list, self.overlay), admission
        )
        return self.runner.run_key(key.command, shared)


class CheckoutKeyRunner:
    """``runner(cmd)`` is ``worktree.clean_checkout(entry, ref, cmd, **kwargs)``, unchanged.

    ``worktree`` is the caller's worktree module (or its test double): ``clean_checkout`` is
    looked up on it at call time, exactly as the lambda it replaces did. ``refuse`` names one
    command the runner answers with exit 1 instead of running (the push hook's legacy full gate,
    which only the hook script itself may run).
    """

    def __init__(
        self,
        worktree,
        entry,
        ref: str,
        *,
        refuse: str | None = None,
        setup_runner: SetupRunner = subprocess_setup,
        target_ref: str | None = None,
        **clean_checkout_kwargs,
    ) -> None:
        self.worktree = worktree
        self.entry = entry
        self.ref = ref
        self.refuse = refuse
        self.setup_runner = setup_runner
        self.kwargs = clean_checkout_kwargs
        #: The ref the validated tree lands on or belongs to (trust ADR section 6), passed
        #: explicitly by the caller and handed to ``clean_checkout`` beside ``kwargs``.
        self.target_ref = target_ref

    def __call__(self, cmd: str) -> int:
        return self.run_key(cmd, None)

    def run_key(self, cmd: str, shared) -> int:
        if self.refuse is not None and cmd.strip() == self.refuse.strip():
            return 1
        extra = {"shared": shared} if shared is not None else {}
        if self.target_ref:
            extra["target_ref"] = self.target_ref
        return self.worktree.clean_checkout(self.entry, self.ref, cmd, **self.kwargs, **extra)

    # ---- side by side (engine local) -----------------------------------------------------

    def _cfg(self) -> dict:
        cfg = self.kwargs.get("cfg")
        if cfg is None:
            from .config_work_settings import load

            try:
                cfg = load()
            except FileNotFoundError:
                cfg = {}
        return cfg

    def run_group(
        self,
        engine: BrokerPort,
        keys: Sequence[GroupKey],
        *,
        report: Callable[[KeyOutcome], None],
        fail_fast: bool = False,
        warn: Callable[[str], None],
    ) -> GroupResult:
        """Run ``keys`` side by side in one shared checkout of ``ref`` (module docstring)."""
        from . import registry, worktree

        cfg = self._cfg()
        phase = str(self.kwargs.get("phase", "validation"))
        sha = worktree._branch_sha(self.entry, self.ref) or self.ref
        group = f"{phase}:{sha[:12]}:{os.getpid()}:{secrets.token_hex(3)}"
        settings = validation_broker_engine.broker_settings(cfg, self.entry)
        setup = settings.setup
        main = registry.hive_dir(self.entry)

        @contextmanager
        def workspace(grant: Grant) -> Iterator[_GateWorkspace]:
            with self._checkout(grant, main=main, sha=sha, group=group) as (checkout, overlay):
                allow_list = gate_allow_list(checkout)  # fails closed before anything runs
                worktree.run_init(cfg, self.entry, checkout, verify_only=True)
                env = key_environ(grant, allow_list, overlay)
                run_setup(setup, checkout, env, self.setup_runner)
                yield _GateWorkspace(self, grant.root, checkout, allow_list, overlay)

        return validation_side_by_side.run_group(
            engine,
            keys,
            group=group,
            priority=validation_side_by_side.group_priority(phase, os.environ),
            owner=current_owner(),
            workspace=workspace,
            report=report,
            fail_fast=fail_fast,
            warn=warn,
            laggard_first=settings.packer.laggard_first,
            progress=validation_broker_engine.wait_progress(engine),
            subject=validation_broker_engine.subject_of(self.ref),
        )

    @contextmanager
    def _checkout(
        self, grant: Grant, *, main: Path, sha: str, group: str
    ) -> Iterator[tuple[Path, dict[str, str]]]:
        if grant.root is not None:
            with validation_run_root.run_directory(
                grant.root, source=main, commit=sha, job_id=group
            ) as run:
                yield run.checkout, {"TMPDIR": str(run.tmp)}
            return
        from . import worktree_verify

        with worktree_verify.impl_shared_verify_checkout(
            self.entry, self.ref, f"side-by-side gate {group}"
        ) as checkout:
            yield checkout, {}
