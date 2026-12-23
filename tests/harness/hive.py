"""Hive builder: a real main clone under $GIT_WORKSPACE with bd + a filesystem
git remote and a filesystem dolt remote, registered in the ws config.

Identity + signing are written **repo-local** so ws-driven git ops (which scrub
GIT_CONFIG_GLOBAL) still see them; the supervised modality inherits this human identity.

The store is embedded by default. A hive built with ``stores=`` (bh-9u3pu8) is a SERVER-MODE
hive instead: its ``.beads`` is a copy of a sealed run-wide template
(:func:`server_beads_template`), it runs its own ``dolt sql-server`` and its own disposable
``bd serve`` at the place the product resolves a registered hive's service
(``$BH_HOME/run/beads-serve/<hive>``, the World's sandbox), and the hive selects
``work.beads.route: api``, so the migrated cohorts' bead CRUD takes the Beads API route and
fails closed rather than silently falling back to ``bd``. ``stores`` (a
:class:`harness.server_store.Stores`) stops the service and the server by pid at teardown.

The service is LAZY: it starts on the product's first resolution of THIS hive's Beads session
(:func:`_serve_on_first_session`), so a test whose verbs never take the API route never pays
for it, and a hive whose ``work`` block selects ``work.beads.route: cli`` (a deliberate
CLI-route case) never starts one at all. A test that needs no Beads store whatsoever (pure git,
e.g. ``bh work show`` / ``refine``) passes ``beads_store=False``: no ``.beads``, so any ``bd``
call it makes fails loudly instead of being paid for silently.
"""

from __future__ import annotations

import contextlib
import hashlib
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path

from beadhive import beads_routing, config, host_beads, registry

from . import beads
from .server_store import ServerStore, Stores, clone_beads, server_template
from .server_store import stores as held_stores
from .world import World, git

#: Embedded scratch hives have no Beads service, so they opt into the bd CLI route explicitly
#: (``work.beads.route``, bh-m36pc); the default ``api`` route would fail closed. A server-mode
#: hive (``stores=``) runs its own service and takes the default ``api`` route instead.
_DEFAULT_WORK = {
    "validate_cmd": "true",
    "review_gate": "human",
    "integration_branch": "main",
    "beads": {"route": "api+cli-fallback"},
}
_SERVER_BEADS = {"route": "api"}


@dataclass
class Hive:
    world: World
    org: str
    repo: str
    prefix: str
    main: Path
    git_remote: Path  # bare git repo (branch push target)
    dolt_remote: Path  # file:// dolt remote dir (bead-state target)


def _enable_batch_writes(beads_dir: Path) -> None:
    with (beads_dir / "config.yaml").open("a") as stream:
        stream.write('\ndolt.auto-commit: "batch"\n')


def server_beads_template(
    tmp_path_factory, prefix: str = "mr", *, batch_writes: bool = False
) -> Path:
    """The ``.beads`` of one sealed, empty server-mode store with ``prefix`` for the whole run
    (``bd init --server`` once, :func:`harness.server_store.server_template`). Pass it to
    :func:`make_hive` as ``beads_template`` together with ``stores``; never write into it."""
    from .server_store import init_server

    def build(root: Path) -> None:
        init_server(root, prefix)
        if batch_writes:
            _enable_batch_writes(root / ".beads")

    name = f"hive-beads-{prefix}" + ("-batch" if batch_writes else "")
    return server_template(tmp_path_factory, name, build) / ".beads"


def template_digest(template: Path) -> str:
    """Content identity used to prove matrix cases never mutate their shared template."""
    digest = hashlib.sha256()
    for path in sorted(item for item in template.rglob("*") if item.is_file()):
        digest.update(str(path.relative_to(template)).encode())
        digest.update(path.read_bytes())
    return digest.hexdigest()


def _clone_beads_template(template: Path, destination: Path) -> None:
    # The metadata project id is the database's identity and must move with its cloned storage.
    # Each destination is a private deep copy and runs its own server, never a shared one; on
    # the container backend (bh-ry0i0n) its own database in the worker's container.
    clone_beads(template, destination)


def _configure_human_identity(main: Path, world: World) -> None:
    """Write the fixed fixture identity in one immutable setup write.

    Six separate ``git config`` processes previously rewrote this same repo-local file before
    any workflow command could observe it. Git's own parser remains the consumer and every
    history/signature assertion below proves the resulting configuration.
    """
    human = world.human
    with (main / ".git" / "config").open("a") as stream:
        stream.write(
            "[user]\n"
            f"\tname = {human.name}\n"
            f"\temail = {human.email}\n"
            f"\tsigningkey = {human.key}\n"
            "[gpg]\n"
            "\tformat = ssh\n"
            "[commit]\n"
            "\tgpgsign = true\n"
            '[gpg "ssh"]\n'
            f"\tallowedSignersFile = {world.allowed}\n"
        )


def _serve(world: World, stores: Stores, entry: dict) -> None:
    """Own the server-mode hive's store, start its own server and pin the World's ambient
    ``BEADS_DOLT_SERVER_PORT`` to it (product ``bd`` calls inherit it; the World's shared-server
    port would be refused). Its ``bd serve`` is lazy (:func:`_serve_on_first_session`), and is
    never wired for a hive on the CLI route."""
    main = Path(registry.hive_dir(entry))
    store = stores.adopt(main)
    store.pin_ambient_port(world._monkeypatch)  # ``bd dolt start``: the store's own server
    if beads_routing.route(entry) != beads_routing.ROUTE_CLI:
        _serve_on_first_session(world, store, registry.hive_key(entry))


def _serve_on_first_session(world: World, store: ServerStore, hive: str) -> None:
    """Start ``store``'s ``bd serve``, where the product resolves hive ``hive``'s service, the
    first time product code resolves that hive's Beads session.

    Both product seams that open a hive session (``beads_routing``'s session resolution and
    ``work_review.open_session``) call :func:`beadhive.host_beads.resolve_session` by module
    attribute, so wrapping it (for this World only, through its monkeypatch) is the one place a
    first use is seen. The wrapper never changes what the product resolves: it only makes sure
    the service is running, then delegates. Another hive's resolution passes straight through,
    and once the service runs the wrapper does nothing but delegate."""
    resolve = host_beads.resolve_session

    def resolve_session(main, *args, **kwargs):
        if not store.serving:
            spec = None
            with contextlib.suppress(host_beads.HiveNotServable, KeyError, TypeError):
                spec = host_beads.spec_for_dir(
                    main, cfg=kwargs.get("cfg"), entry=kwargs.get("entry")
                )
            if spec is not None and spec.workspace == hive:
                store.serve(spec=spec)
        return resolve(main, *args, **kwargs)

    world._monkeypatch.setattr(host_beads, "resolve_session", resolve_session)


def make_hive(
    world: World,
    *,
    org="myorg",
    repo="myrepo",
    prefix="mr",
    work=None,
    chdir=True,
    with_remotes=False,
    batch_bd_writes=False,
    beads_template: Path | None = None,
    stores: Stores | None = None,
    beads_store: bool = True,
) -> Hive:
    """Build a hive. `with_remotes=True` also wires a bare git remote + a file:// dolt remote
    and publishes to them — needed ONLY by the remote-sandbox modality. The matrix modalities
    work entirely in linked worktrees, so they skip remotes (avoids a per-hive `bd dolt`
    round-trip through the shared dolt sql-server, which is what stalled the suite).

    ``stores`` makes it a server-mode hive (see the module docstring); ``beads_template`` must
    then be a :func:`server_beads_template` (:func:`server_hives` passes one for ``prefix``).
    ``beads_store=False`` builds no Beads store at all (a pure-git test; see the module docstring).
    """
    if stores is not None and beads_template is None:
        raise ValueError("a server-mode hive needs beads_template=server_beads_template(...)")
    if not beads_store and (stores is not None or beads_template is not None or with_remotes):
        raise ValueError("beads_store=False builds no store: no stores, template or remotes")
    main = world.ws_root / "github" / org / repo
    main.mkdir(parents=True)
    git("init", "-q", "-b", "main", cwd=main)

    # repo-local human identity + ssh signing + allowed-signers (inherited by supervised worktrees)
    _configure_human_identity(main, world)

    (main / "README.md").write_text("# hive\n")
    # bd init/bootstrap drop .beads/ + AGENTS.md etc. into the working dir; ignore them like a
    # real hive so a full-clone developer's `git add -A` never commits beads internals.
    (main / ".gitignore").write_text(".beads/\nAGENTS.md\nCLAUDE.md\n.codex/\n")
    git("add", "-A", cwd=main)
    git("commit", "-qm", "chore: init", cwd=main)

    if not beads_store:
        pass  # a pure-git hive: no ``.beads``, so a ``bd`` call against it fails loudly
    elif beads_template is None:
        beads.init_embedded(main, prefix)
    else:
        _clone_beads_template(beads_template, main / ".beads")
    if batch_bd_writes and beads_store and beads_template is None:
        # Every matrix case owns one isolated database and drives it sequentially. Deferring
        # Dolt commits avoids paying a durable commit for every intermediate fixture mutation;
        # the complete working set remains visible to each following real-bd process.
        _enable_batch_writes(main / ".beads")

    git_remote = world.remotes / f"{prefix}.git"
    dolt_remote = world.remotes / f"{prefix}-dolt"
    if with_remotes:
        # -b main so the bare remote's HEAD is a valid default branch; otherwise a clone of a
        # multi-branch remote with HEAD→(nonexistent) master checks out nothing → orphans.
        git("init", "-q", "--bare", "-b", "main", str(git_remote), cwd=world.remotes)
        git("remote", "add", "origin", str(git_remote), cwd=main)
        git("push", "-q", "origin", "main", cwd=main)
        beads.add_file_remote(main, dolt_remote)
        beads.push(main)

    defaults = {**_DEFAULT_WORK, "beads": _SERVER_BEADS} if stores is not None else _DEFAULT_WORK
    entry = {
        "provider": "github",
        "org": org,
        "repo": repo,
        "prefix": prefix,
        "kind": "personal",
        "work": {**defaults, **(work or {})},
    }
    cfg = config.load()
    cfg.setdefault("managed_repos", []).append(entry)
    config.save(cfg)
    if stores is not None:
        _serve(world, stores, entry)

    if chdir:
        world.chdir(main)
    return Hive(world, org, repo, prefix, main, git_remote, dolt_remote)


@contextlib.contextmanager
def server_hives(world: World, tmp_path_factory, root: Path) -> Iterator[Callable[..., Hive]]:
    """``build(**make_hive_kwargs)`` -> a server-mode hive (``stores=``, bh-9u3pu8) on a copy of
    :func:`server_beads_template` for its prefix; every one is stopped by pid on exit."""
    with held_stores(root) as held:

        def build(**kwargs) -> Hive:
            template = server_beads_template(tmp_path_factory, kwargs.get("prefix", "mr"))
            return make_hive(world, beads_template=template, stores=held, **kwargs)

        yield build
