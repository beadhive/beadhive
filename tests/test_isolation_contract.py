"""Isolation contract kit: one test per fence guarantee G1-G21 (bh-0c4pvq, epic bh-6wwwg3).

The guarantees are the inventory of ``scripts/hermetic.sh`` (analyst inventory for bh-6wwwg3,
2026-12-12). Every test is parametrized over the adapters in
``harness.isolation_probe.ADAPTERS``: ``hermetic.sh-bwrap`` (the shim), ``isolate-bwrap``
(``scripts/isolate`` with ``BH_ISOLATION=bwrap``) and ``isolate-none`` (with
``BH_ISOLATION=none``), all from the isolation port (``scripts/isolation.py``, bh-q41n0z). A test
asks for its guarantee with ``require(adapter, "Gn")`` and skips by the guarantee's capability
name when the adapter does not provide it. It never skips on a platform guess. An adapter's
capabilities are the guarantee ids the port declares for it: the bwrap fence claims every
guarantee exactly when ``bwrap`` is on its PATH, so a factory with bwrap runs every test, and a
broken bwrap fails the kit rather than skipping it. ``none`` declares what holds without a fence
(bh-6lzzdj): the private scratch ``TMPDIR`` (G9), its removal (G15), the exit status (G16) and the
environment allow-list (G17), plus the selection guarantees G18 and G19; every other test skips for
it by capability name.

Fenced code runs ``harness/isolation_probe.py`` and the host reads its single ``PROBE {json}``
line. The probe reports environment variable names only. No test sleeps: long-lived probes
print a ``READY`` line that the host blocks on, and process death is observed through pidfds
opened before the kill. The timeouts are hang guards.

Guarantee map. ``KIT`` below names each guarantee's tests, and
``test_every_guarantee_maps_to_a_named_kit_test`` checks it against this module. "New" means no
test proved the guarantee before this kit; "re-asserted" means an earlier proof exists (mostly in
``tests/test_hermetic_fence.py``) and the kit asserts it again through the probe.

| G   | Guarantee                                                   | Proof            |
|-----|-------------------------------------------------------------|------------------|
| G1  | host ``/`` read-only                                        | re-asserted      |
| G2  | checkout writable                                           | re-asserted      |
| G3  | ``.git`` and ``.beads`` read-only                           | re-asserted      |
| G4  | a linked worktree's git common dir bound read-only          | re-asserted      |
| G5  | ``$HOME`` is a fresh tmpfs                                  | re-asserted      |
| G6  | toolchain dirs re-bound read-only after the tmpfs HOME      | new (all seven)  |
| G7  | uv cache bound writable                                     | new              |
| G8  | private ``/tmp`` tmpfs                                      | new              |
| G9  | scratch ``TMPDIR``; ``XDG_RUNTIME_DIR`` points into it      | XDG half new     |
| G10 | report dir bound writable                                   | re-asserted      |
| G11 | no egress, loopback up                                      | re-asserted      |
| G12 | own PID namespace: a server started inside dies at exit     | new              |
| G13 | SIGKILL of the wrapper takes every fenced descendant        | new              |
| G14 | INT/TERM/HUP: group teardown, non-zero exit                 | re-asserted      |
| G15 | scratch removed on every trappable exit                     | re-asserted      |
| G16 | exit code passes through                                    | re-asserted      |
| G17 | env: only the allow-list passes; fence vars set             | redefined        |
| G18 | ``BH_HERMETIC=0``: unfenced, loud warning                   | re-asserted      |
| G19 | no bwrap: unfenced, loud warning                            | new              |
| G20 | checkout from the script location, not cwd                  | re-asserted      |
| G21 | fresh ``/dev`` and ``/proc``; IPC, UTS, user, cgroup ns     | new              |

No guarantee is dropped. Some halves are recorded rather than asserted:

* G7: the cache-locality rebind applies only when the command names ``uv`` or ``pnpm``. It stays
  proven by ``tests/test_hermetic_fence.py::test_selected_uv_cache_and_outer_interpreter_are_
  available_inside_fence``, which runs a real ``uv run`` inside the fence. The Pants ``nce`` and
  ``pants`` cache binds are not asserted because the inventory marks them to drop.
* G15: SIGKILL leaking the scratch tree is a documented limit, not a guarantee. The leak sweep
  is tested in ``tests/test_validation_run_root.py``. This kit does not pin the leak, so the port
  is free to close it.

The port bead (bh-q41n0z) folded the straight duplicates out of ``tests/test_hermetic_fence.py``
(its module docstring lists which kit test now carries each one) and kept the tests whose
assertions the kit does not make.

G17 used to read "everything passes through except ``BH_VALIDATION_FAIL_FAST``". Since bh-6lzzdj
only the profile's allow-list passes (``pass_env``, ``pass_env_prefixes``, minus ``unset_env``), on
every adapter; the test plants dummy credentials outside the allow-list and checks every name the
command sees against it.

The fence proof (bh-5s1ozj, trust ADR sections 6 and 7) has its own cases below the guarantee
tests, parametrized over the same adapters: with ``BH_FENCE_PROOF`` set, a run that fences writes a
``fenced`` proof naming the host's mechanism and four passing checks, asserted inside the fence (in
a main clone and in a linked worktree); a run that does not fence, or a fence one of whose checks
fails (simulated by a profile that leaves ``.git`` writable), writes ``unfenced`` with its reasons
and never ``fenced``. They gate on G9, which every adapter that runs a command holds, and branch on
whether the adapter fences, like G17.

The front door's own failure modes (unknown adapter, unknown or malformed profile, the
unimplemented ``container`` adapter, a conflicting opt-out, an explicit ``bwrap`` without bwrap,
a malformed command line, an unwritable scratch root) are asserted below the guarantee tests: each
exits 125 by name before the command starts.
"""

from __future__ import annotations

import json
import os
import select
import shutil
import signal
import subprocess
import sys
import uuid
from pathlib import Path

import pytest
from scripts import isolation as port

from harness.isolation_probe import (
    ADAPTERS,
    CAPABILITIES,
    HANG_GUARD_SECONDS,
    ISOLATE,
    HermeticShAdapter,
    IsolateAdapter,
    IsolationAdapter,
    PidWatch,
    UnknownGuarantee,
    UnknownIsolationAdapter,
    adapter_named,
    descendants,
    host_namespaces,
    install_fence,
    is_git_repository_env,
    pids_with_argv,
    read_ready,
    require,
    run_probe,
    scratch_dirs,
    spawn_probe,
    without_git_redirects,
)

pytestmark = [
    pytest.mark.reads_repo(paths=["**"]),
    pytest.mark.reads_host(kinds=["proc", "other"]),
]

KIT: dict[str, tuple[str, ...]] = {
    "G1": ("test_g1_host_root_is_read_only",),
    "G2": ("test_g2_checkout_is_writable",),
    "G3": ("test_g3_checkout_git_and_beads_state_is_read_only",),
    "G4": ("test_g4_linked_worktree_common_dir_is_bound_read_only",),
    "G5": ("test_g5_home_is_a_fresh_tmpfs",),
    "G6": ("test_g6_toolchain_is_rebound_read_only",),
    "G7": ("test_g7_uv_cache_is_bound_writable",),
    "G8": ("test_g8_tmp_is_a_private_tmpfs",),
    "G9": (
        "test_g9_tmpdir_is_private_scratch_under_the_callers_tmpdir",
        "test_g9_xdg_runtime_dir_is_private_writable_scratch",
    ),
    "G10": ("test_g10_report_dir_is_bound_writable",),
    "G11": ("test_g11_egress_is_blocked_and_loopback_works",),
    "G12": (
        "test_g12_a_server_started_inside_dies_when_the_fence_exits",
        "test_g12_the_front_door_returns_only_after_reaping_what_bwrap_orphans",
    ),
    "G13": ("test_g13_sigkill_of_the_wrapper_takes_every_fenced_descendant",),
    "G14": ("test_g14_cooperative_signal_tears_down_the_group_and_exits_nonzero",),
    "G15": (
        "test_g15_scratch_is_removed_on_every_trappable_exit",
        "test_g14_cooperative_signal_tears_down_the_group_and_exits_nonzero",
    ),
    "G16": ("test_g16_exit_code_passes_through",),
    "G17": ("test_g17_only_the_allow_list_passes_and_the_fence_vars_are_set",),
    "G18": ("test_g18_opt_out_runs_unfenced_with_a_loud_warning",),
    "G19": ("test_g19_missing_bwrap_runs_unfenced_with_a_loud_warning",),
    "G20": ("test_g20_checkout_comes_from_the_script_location_not_cwd",),
    "G21": ("test_g21_fresh_dev_proc_and_namespaces",),
}

# What a fresh bwrap /dev holds. A host device node (a disk, kmsg, mem) showing up is a leak.
MINIMAL_DEV = frozenset(
    {
        "console",
        "core",
        "fd",
        "full",
        "mqueue",
        "null",
        "ptmx",
        "pts",
        "random",
        "shm",
        "stderr",
        "stdin",
        "stdout",
        "tty",
        "urandom",
        "zero",
    }
)
ISOLATED_NAMESPACES = ("cgroup", "ipc", "mnt", "net", "pid", "user", "uts")
# Planted dummies (never a real credential): two names outside the allow-list, one of them shaped
# like a cloud credential, and one allow-listed BH_* name that must still pass.
PLANTED_DUMMY = "ISOLATE_PLANTED_DUMMY_TOKEN"
PLANTED_CREDENTIAL_SHAPED = "AWS_SECRET_ACCESS_KEY"
PLANTED_ALLOWED = "BH_ISOLATE_PLANTED_SECRET"
DUMMY_VALUE = "dummy-not-a-secret"


@pytest.fixture(params=list(ADAPTERS.values()), ids=lambda adapter: adapter.name)
def adapter(request) -> IsolationAdapter:
    return request.param


@pytest.fixture
def tmpdir_root(tmp_path) -> Path:
    """The caller's TMPDIR for one fenced run. The wrapper puts its scratch under it, so a leak
    or a cleanup is observable here without racing sibling workers' fences."""
    root = tmp_path / "tmpdir"
    root.mkdir()
    return root


def _env(adapter: IsolationAdapter, tmpdir: Path, **extra: str) -> dict[str, str]:
    env = adapter.fenced_env(without_git_redirects(os.environ))
    env.pop("BH_TEST_REPORT_DIR", None)
    env["TMPDIR"] = str(tmpdir)
    env.update(extra)
    return env


def _mount(facts: dict, target: Path | str) -> list[str] | None:
    """The top mount at *target* as the probe saw it: [target, fstype, options]."""
    found = [m for m in facts.get("mounts", []) if m[0] == str(target)]
    return found[-1] if found else None


def _checkout(tmp_path: Path, name: str = "checkout") -> Path:
    checkout = tmp_path / name
    checkout.mkdir()
    (checkout / "seed.txt").write_text("seed\n")
    return checkout


def _git(cwd: Path, *argv: str) -> subprocess.CompletedProcess:
    """Host-side git for a fixture repository under ``tmp_path``. It runs in *cwd* with the
    caller's repository redirects scrubbed, so it can only ever touch the repository at *cwd*."""
    return subprocess.run(
        [
            "git",
            "-c",
            "user.name=isolation-kit",
            "-c",
            "user.email=isolation-kit@test.invalid",
            "-c",
            "commit.gpgsign=false",
            "-c",
            "init.defaultBranch=main",
            *argv,
        ],
        cwd=cwd,
        env=without_git_redirects(os.environ),
        capture_output=True,
        text=True,
        timeout=HANG_GUARD_SECONDS,
        check=True,
    )


def _g3_checkout(tmp_path: Path) -> Path:
    """G3's fixture: a fresh repository with ``.beads`` state."""
    checkout = _checkout(tmp_path)
    _git(checkout, "init", "-q")
    (checkout / ".beads").mkdir()
    (checkout / ".beads" / "metadata.json").write_text("{}")
    return checkout


def _g4_linked_worktree(tmp_path: Path) -> tuple[Path, Path]:
    """G4's fixture: a repository with one commit and a linked worktree of it."""
    main = _checkout(tmp_path, "main")
    _git(main, "init", "-q")
    _git(main, "add", "seed.txt")
    _git(main, "commit", "-qm", "chore: seed")
    worktree = tmp_path / "linked"
    _git(main, "worktree", "add", "-q", "--detach", str(worktree))
    return main, worktree


def _token(gid: str) -> str:
    return f"bh-isokit-{gid}-{uuid.uuid4().hex}"


# ---- the kit is complete ----------------------------------------------------------------------


def test_every_guarantee_maps_to_a_named_kit_test():
    """Acceptance row 1: each of G1-G21 maps to at least one named test in this module."""
    assert set(KIT) == set(CAPABILITIES) == {f"G{n}" for n in range(1, 22)}
    module = sys.modules[__name__]
    for gid, names in KIT.items():
        assert names, f"{gid} maps to no test"
        for name in names:
            assert callable(getattr(module, name, None)), f"{gid} names a missing test {name}"
    kit_tests = {n for n in dir(module) if n.startswith("test_g") and n[6].isdigit()}
    mapped = {name for names in KIT.values() for name in names}
    assert kit_tests == mapped, f"guarantee tests not in KIT: {sorted(kit_tests - mapped)}"


def test_capability_names_are_unique_and_adapters_advertise_only_registered_ones():
    assert len(set(CAPABILITIES.values())) == len(CAPABILITIES)
    registered = set(CAPABILITIES.values())
    for adapter in ADAPTERS.values():
        assert adapter.capabilities() <= registered, adapter.name


def test_unknown_guarantee_and_adapter_fail_closed_with_named_errors():
    with pytest.raises(UnknownGuarantee):
        require(HermeticShAdapter(), "G99")
    with pytest.raises(UnknownIsolationAdapter):
        adapter_named("no-such-runtime")
    with pytest.raises(ValueError):
        HermeticShAdapter().degraded_env("no-such-mode", {}, Path("."))


def test_hermetic_sh_claims_the_fence_exactly_when_bwrap_is_on_its_path(tmp_path):
    adapter = HermeticShAdapter()
    no_bwrap = adapter.degraded_env("missing-runtime", os.environ, tmp_path)
    unfenced = adapter.capabilities(no_bwrap)

    assert unfenced == {CAPABILITIES[g] for g in ("G9", "G15", "G16", "G17", "G18", "G19")}
    assert "bwrap is not on PATH" in adapter.unavailable_reason(no_bwrap)
    if shutil.which("bwrap") is not None:
        assert adapter.capabilities() == set(CAPABILITIES.values())


def test_the_port_declares_registered_guarantee_ids_and_bwrap_covers_all_of_them():
    """The kit maps the port's guarantee ids to capability names: an id the registry does not
    know would raise, and the bwrap fence plus the selection must still cover G1-G21."""
    declared = (port.BWRAP_GUARANTEES, port.NONE_GUARANTEES, port.SELECTION_GUARANTEES)
    for ids in declared:
        assert ids <= set(CAPABILITIES), sorted(ids - set(CAPABILITIES))
    assert port.BWRAP_GUARANTEES | port.SELECTION_GUARANTEES == set(CAPABILITIES)
    assert port.NONE_GUARANTEES == {"G9", "G15", "G16", "G17"}, (
        "none must declare only what it guarantees"
    )
    assert set(port.GUARANTEE_IDS) == set(CAPABILITIES)


def test_isolate_bwrap_claims_the_fence_exactly_when_bwrap_is_on_its_path(tmp_path):
    adapter = ADAPTERS["isolate-bwrap"]
    assert isinstance(adapter, IsolateAdapter)
    no_bwrap = HermeticShAdapter().degraded_env("missing-runtime", os.environ, tmp_path)

    assert adapter.capabilities(no_bwrap) == {CAPABILITIES[g] for g in ("G18", "G19")}
    assert "fails closed" in adapter.unavailable_reason(no_bwrap)
    assert ADAPTERS["isolate-none"].capabilities() == {
        CAPABILITIES[g] for g in ("G9", "G15", "G16", "G17", "G18", "G19")
    }
    if shutil.which("bwrap") is not None:
        assert adapter.capabilities() == set(CAPABILITIES.values())


def test_the_checked_in_gate_profile_matches_what_hermetic_sh_bound():
    """The shim names ``gate``; its fields are the hermetic.sh lists, Pants binds dropped."""
    profiles = port.load_profiles(ISOLATE.parent / "isolation-profiles.toml")
    gate = profiles["gate"]

    assert gate.network == "loopback"
    assert {"BH_VALIDATION_FAIL_FAST", "UV_PUBLISH_PASSWORD", "UV_PUBLISH_TOKEN"} <= set(
        gate.unset_env
    )
    assert PLANTED_DUMMY not in port.apply_env_policy(gate, {PLANTED_DUMMY: DUMMY_VALUE})
    assert gate.readonly_checkout_state == (".git", ".beads")
    assert gate.toolchain_home_dirs == (
        ".local/bin",
        ".local/lib",
        ".local/share/mise",
        ".local/share/uv/python",
        ".nix-profile",
    )
    assert "--profile gate --" in (ISOLATE.parent / "hermetic.sh").read_text()


# ---- the kit's own host-side git never reaches the caller's repository --------------------------


def _repo_state(repo: Path) -> dict[str, object]:
    """Everything a stray ``init``/``add``/``commit``/``worktree add`` would change. Read with an
    explicit ``--git-dir`` and a scrubbed environment, independent of ``_git``."""
    git_dir = repo / ".git"
    log = subprocess.run(
        ["git", "--git-dir", str(git_dir), "log", "--all", "--format=%H %s"],
        cwd=repo,
        env=without_git_redirects(os.environ),
        capture_output=True,
        text=True,
        timeout=HANG_GUARD_SECONDS,
        check=True,
    )
    worktrees = git_dir / "worktrees"
    return {
        "config": (git_dir / "config").read_bytes(),
        "HEAD": (git_dir / "HEAD").read_bytes(),
        "index": (git_dir / "index").read_bytes(),
        "log": log.stdout,
        "worktrees": sorted(p.name for p in worktrees.iterdir()) if worktrees.exists() else [],
    }


@pytest.mark.parametrize("caller", ["repository-redirect", "command-config"])
def test_kit_git_setup_never_touches_the_callers_repository(tmp_path, monkeypatch, caller):
    """r1 blocker of bh-0c4pvq. An unfenced outer run started by git (a hook in a linked
    worktree) exports ``GIT_DIR`` and friends, or a ``-c`` payload. The G3/G4 fixture setup
    must still build its own repositories under ``tmp_path`` and leave the caller's alone. The
    victim here is a throwaway repository under ``tmp_path``, never a real one."""
    victim = _checkout(tmp_path, "victim")
    _git(victim, "init", "-q")
    _git(victim, "add", "seed.txt")
    _git(victim, "commit", "-qm", "chore: victim")
    # A caller's checkout is rarely clean. A dirty file makes a stray add/commit visible.
    (victim / "seed.txt").write_text("victim-dirty\n")
    before = _repo_state(victim)
    victim_git = victim / ".git"
    if caller == "repository-redirect":
        monkeypatch.setenv("GIT_DIR", str(victim_git))
        monkeypatch.setenv("GIT_INDEX_FILE", str(victim_git / "index"))
        monkeypatch.setenv("GIT_WORK_TREE", str(victim))
        monkeypatch.setenv("GIT_COMMON_DIR", str(victim_git))
    else:
        # Both command-scope transports, each with a key the setup would observably obey.
        # (git 2.55 ignores a command-scope core.bare/core.worktree during repository setup.)
        hooks = tmp_path / "caller-hooks"
        hooks.mkdir()
        hook = hooks / "post-commit"
        hook.write_text(f"#!/bin/sh\necho ran >> '{tmp_path / 'caller-hook-ran'}'\n")
        hook.chmod(0o755)
        template = tmp_path / "caller-template"
        template.mkdir()
        (template / "caller-template-marker").write_text("caller\n")
        monkeypatch.setenv("GIT_CONFIG_COUNT", "1")
        monkeypatch.setenv("GIT_CONFIG_KEY_0", "core.hooksPath")
        monkeypatch.setenv("GIT_CONFIG_VALUE_0", str(hooks))
        monkeypatch.setenv("GIT_CONFIG_PARAMETERS", f"'init.templateDir'='{template}'")
    fixtures = tmp_path / "fixtures"
    fixtures.mkdir()

    setup_error = None
    try:
        checkout = _g3_checkout(fixtures)
        main, worktree = _g4_linked_worktree(fixtures)
    except subprocess.CalledProcessError as exc:
        setup_error = exc

    assert _repo_state(victim) == before, "the kit's git setup wrote to the caller's repository"
    assert setup_error is None, f"the kit's git setup failed: {setup_error.stderr}"
    assert not (tmp_path / "caller-hook-ran").exists(), "the caller's -c core.hooksPath ran"
    for repo in (checkout, main):
        config = (repo / ".git" / "config").read_text()
        assert "bare = false" in config, f"{repo} was not initialised as its own work tree"
        assert not (repo / ".git" / "caller-template-marker").exists(), "caller's template used"
    assert (worktree / "seed.txt").read_text() == "seed\n"
    assert _repo_state(main)["worktrees"] == [worktree.name]
    assert "chore: seed" in str(_repo_state(main)["log"])


def test_every_git_reported_repository_local_variable_is_scrubbed_by_the_kit(tmp_path):
    """Git owns the list of repository-local variables (``git rev-parse --local-env-vars``); a
    new release adding a redirect must fail here rather than slip past :func:`_env` and
    :func:`_git`. Mirrors ``tests/test_suite_hermeticity.py``'s check for the harness scrub. It
    runs in ``tmp_path`` with the scrubbed environment, so it reads no caller repository."""
    result = subprocess.run(
        ["git", "rev-parse", "--local-env-vars"],
        cwd=tmp_path,
        env=without_git_redirects(os.environ),
        capture_output=True,
        text=True,
        timeout=HANG_GUARD_SECONDS,
        check=True,
    )
    local_vars = {line.strip() for line in result.stdout.splitlines() if line.strip()}

    assert local_vars, "installed git reported no repository-local environment variables"
    assert {key for key in local_vars if not is_git_repository_env(key)} == set()


def test_kit_env_drops_the_callers_git_redirects(tmp_path, monkeypatch):
    """Fenced runs get the same scrub (r1 nit 1): the wrapper must bind the checkout's own
    common dir, and G4's toplevel probe must see the linked worktree, not the caller."""
    redirects = ["GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR"]
    command_config = ["GIT_CONFIG_PARAMETERS", "GIT_CONFIG_COUNT", "GIT_CONFIG_KEY_0"]
    kept = ["GIT_CONFIG_GLOBAL", "GIT_CONFIG_SYSTEM"]
    for name in redirects + command_config + kept:
        monkeypatch.setenv(name, str(tmp_path / name))

    env = _env(HermeticShAdapter(), tmp_path)

    assert not set(redirects + command_config) & set(env)
    assert set(kept) <= set(env)


# ---- filesystem -------------------------------------------------------------------------------


def test_g1_host_root_is_read_only(adapter, tmp_path, tmpdir_root):
    require(adapter, "G1")
    outside = tmp_path / "outside-the-fence"
    outside.mkdir()
    marker = outside / "marker"

    run = run_probe(adapter, "facts", "--write", str(marker), env=_env(adapter, tmpdir_root))

    assert run.returncode == 0, run.stderr
    root = _mount(run.facts, "/")
    assert root is not None and root[2].split(",")[0] == "ro", f"/ is mounted {root}"
    assert run.facts["writes"][str(marker)] != "ok", "a host path outside the fence took a write"
    assert not marker.exists(), "a fenced write reached the host filesystem"


def test_g2_checkout_is_writable(adapter, tmp_path, tmpdir_root):
    require(adapter, "G2")
    checkout = _checkout(tmp_path)
    target = checkout / "written-inside.txt"

    run = run_probe(
        adapter, "facts", "--write", str(target), env=_env(adapter, tmpdir_root), checkout=checkout
    )

    assert run.returncode == 0, run.stderr
    assert run.facts["writes"][str(target)] == "ok"
    assert target.read_text() == "isolation-probe\n", "the checkout write did not reach the host"


def test_g3_checkout_git_and_beads_state_is_read_only(adapter, tmp_path, tmpdir_root):
    require(adapter, "G3")
    checkout = _g3_checkout(tmp_path)
    protected = [
        checkout / ".git" / "config",
        checkout / ".git" / "HEAD",
        checkout / ".git" / "hooks" / "pre-push",
        checkout / ".beads" / "metadata.json",
    ]
    before = {path: path.read_bytes() for path in protected if path.exists()}

    args = [arg for path in protected for arg in ("--write", str(path))]
    run = run_probe(adapter, "facts", *args, env=_env(adapter, tmpdir_root), checkout=checkout)

    assert run.returncode == 0, run.stderr
    for path in protected:
        assert run.facts["writes"][str(path)] == "EROFS", f"{path} was writable inside the fence"
    assert {path: path.read_bytes() for path in protected if path.exists()} == before
    assert not (checkout / ".git" / "hooks" / "pre-push").exists(), "a hook was planted"


def test_g4_linked_worktree_common_dir_is_bound_read_only(adapter, tmp_path, tmpdir_root):
    require(adapter, "G4")
    main, worktree = _g4_linked_worktree(tmp_path)
    common_marker = main / ".git" / "isolation-probe"

    run = run_probe(
        adapter,
        "facts",
        "--git-toplevel",
        str(worktree),
        "--write",
        str(common_marker),
        env=_env(adapter, tmpdir_root),
        checkout=worktree,
    )

    assert run.returncode == 0, run.stderr
    assert Path(run.facts["git_toplevel"]).resolve() == worktree.resolve(), (
        f"git is broken in a linked worktree inside the fence: {run.facts['git_toplevel']}"
    )
    assert run.facts["writes"][str(common_marker)] == "EROFS"
    assert not common_marker.exists()


def test_g5_home_is_a_fresh_tmpfs(adapter, tmp_path, tmpdir_root):
    require(adapter, "G5")
    home = tmp_path / "home"
    (home / ".beads").mkdir(parents=True)
    (home / ".gitconfig").write_text("[user]\n\tname = planted\n")
    planted = [home / ".beads", home / ".gitconfig"]
    written = home / "written-inside"

    args = [arg for path in planted for arg in ("--exists", str(path))]
    run = run_probe(
        adapter,
        "facts",
        *args,
        "--write",
        str(written),
        env=_env(adapter, tmpdir_root, HOME=str(home)),
    )

    assert run.returncode == 0, run.stderr
    assert run.facts["env"]["HOME"] == str(home)
    mount = _mount(run.facts, home)
    assert mount is not None and mount[1] == "tmpfs", f"HOME is mounted {mount}"
    assert not any(run.facts["exists"].values()), f"host HOME state is visible: {run.facts}"
    assert run.facts["writes"][str(written)] == "ok", "the fresh HOME is not writable"
    assert not written.exists(), "a write to the fenced HOME reached the host HOME"


def test_g6_toolchain_is_rebound_read_only(adapter, tmp_path, tmpdir_root):
    """Each toolchain directory the wrapper re-binds is visible read-only after the tmpfs HOME
    that hid it. ``~/.local/share/beadhive`` is not one of them and stays hidden."""
    require(adapter, "G6")
    home = tmp_path / "home"
    toolchain = [
        ".local/bin",
        ".local/lib",
        ".local/share/mise",
        ".local/share/uv/python",
        ".nix-profile",
        ".rustup",
        ".cargo/bin",
    ]
    for rel in toolchain:
        (home / rel).mkdir(parents=True)
        (home / rel / "marker").write_text("toolchain\n")
    tool = home / ".local/bin/bh-isolate-tool"
    tool.write_text("#!/bin/sh\necho toolchain-visible\n")
    tool.chmod(0o755)
    hidden = home / ".local/share/beadhive"
    hidden.mkdir(parents=True)

    args = []
    for rel in toolchain:
        args += ["--exists", str(home / rel / "marker"), "--write", str(home / rel / "probe")]
    env = _env(adapter, tmpdir_root, HOME=str(home))
    env.pop("RUSTUP_HOME", None)
    env.pop("CARGO_HOME", None)
    run = run_probe(adapter, "facts", *args, "--exists", str(hidden), "--run", str(tool), env=env)

    assert run.returncode == 0, run.stderr
    for rel in toolchain:
        assert run.facts["exists"][str(home / rel / "marker")], f"~/{rel} is not re-bound"
        assert run.facts["writes"][str(home / rel / "probe")] == "EROFS", f"~/{rel} is writable"
    assert run.facts["run"][str(tool)] == {"returncode": 0, "stdout": "toolchain-visible"}
    assert not run.facts["exists"][str(hidden)], "~/.local/share/beadhive leaked into the fence"


def test_g7_uv_cache_is_bound_writable(adapter, tmp_path, tmpdir_root):
    require(adapter, "G7")
    home = tmp_path / "home"
    cache = home / ".cache" / "uv"
    cache.mkdir(parents=True)
    target = cache / "written-inside"

    run = run_probe(
        adapter, "facts", "--write", str(target), env=_env(adapter, tmpdir_root, HOME=str(home))
    )

    assert run.returncode == 0, run.stderr
    assert run.facts["writes"][str(target)] == "ok"
    assert target.exists(), "the uv cache write did not reach the host cache"


def test_g8_tmp_is_a_private_tmpfs(adapter, tmpdir_root):
    require(adapter, "G8")
    marker = Path("/tmp") / _token("G8")
    try:
        run = run_probe(
            adapter,
            "facts",
            "--write",
            str(marker),
            "--stat",
            "/tmp",
            env=_env(adapter, tmpdir_root),
        )

        assert run.returncode == 0, run.stderr
        mount = _mount(run.facts, "/tmp")
        assert mount is not None and mount[1] == "tmpfs", f"/tmp is mounted {mount}"
        assert mount[2].split(",")[0] == "rw", f"the private /tmp is not writable: {mount}"
        assert run.facts["writes"][str(marker)] == "ok"
        assert run.facts["stat_dev"]["/tmp"] != os.stat("/tmp").st_dev, "/tmp is the host's"
        assert not marker.exists(), "a write to the fenced /tmp reached the host /tmp"
    finally:
        marker.unlink(missing_ok=True)


def test_g9_tmpdir_is_private_scratch_under_the_callers_tmpdir(adapter, tmpdir_root):
    require(adapter, "G9")

    run = run_probe(adapter, "facts", "--write-in", "TMPDIR", env=_env(adapter, tmpdir_root))

    assert run.returncode == 0, run.stderr
    scratch = Path(run.facts["env"]["TMPDIR"])
    assert scratch.parent == tmpdir_root and scratch.match(adapter.scratch_glob), scratch
    assert run.facts["writes"]["$TMPDIR"] == "ok", "the scratch TMPDIR is not writable"
    assert scratch_dirs(adapter, tmpdir_root) == [], "the scratch outlived the run"


def test_g9_xdg_runtime_dir_is_private_writable_scratch(adapter, tmp_path, tmpdir_root):
    """`just` prefers XDG_RUNTIME_DIR over TMPDIR for shebang recipes, and the host's
    /run/user is read-only inside the fence, so it must point into the private scratch."""
    require(adapter, "G9")
    host_xdg = tmp_path / "host-xdg"
    host_xdg.mkdir()
    env = _env(adapter, tmpdir_root, XDG_RUNTIME_DIR=str(host_xdg))

    run = run_probe(adapter, "facts", "--write-in", "XDG_RUNTIME_DIR", env=env)

    assert run.returncode == 0, run.stderr
    inner = Path(run.facts["env"]["XDG_RUNTIME_DIR"])
    scratch = Path(run.facts["env"]["TMPDIR"])
    assert inner != host_xdg, "the host XDG_RUNTIME_DIR leaked into the fence"
    assert inner == scratch or scratch in inner.parents, f"{inner} is outside the scratch"
    assert run.facts["writes"]["$XDG_RUNTIME_DIR"] == "ok", "XDG_RUNTIME_DIR is not writable"
    assert list(host_xdg.iterdir()) == []
    assert scratch_dirs(adapter, tmpdir_root) == []


def test_g10_report_dir_is_bound_writable(adapter, tmp_path, tmpdir_root):
    require(adapter, "G10")
    reports = tmp_path / "reports"
    reports.mkdir()
    target = reports / "report.xml"

    run = run_probe(
        adapter,
        "facts",
        "--write",
        str(target),
        env=_env(adapter, tmpdir_root, BH_TEST_REPORT_DIR=str(reports)),
    )

    assert run.returncode == 0, run.stderr
    assert run.facts["writes"][str(target)] == "ok"
    assert target.exists(), "the report write did not reach the host report dir"


# ---- network ----------------------------------------------------------------------------------


def test_g11_egress_is_blocked_and_loopback_works(adapter, tmpdir_root):
    require(adapter, "G11")

    run = run_probe(
        adapter, "facts", "--egress", "1.1.1.1:443", "--loopback", env=_env(adapter, tmpdir_root)
    )

    assert run.returncode == 0, run.stderr
    assert run.facts["egress"] != "connected", "external egress is reachable inside the fence"
    assert run.facts["loopback"] is True
    assert run.facts["ns"]["net"] != host_namespaces()["net"]


# ---- lifetime ---------------------------------------------------------------------------------


def test_g12_a_server_started_inside_dies_when_the_fence_exits(adapter, tmpdir_root):
    """bh-7wp2y's structural answer, proven rather than claimed. A loopback server starts inside
    the fence in its own session and ignores INT/TERM/HUP, so only namespace teardown can end it.
    The fenced command then exits 0 on its own. Once the wrapper has been reaped, the server must
    already be gone. The check polls its pidfd with a zero timeout, so nothing waits for it to
    die."""
    require(adapter, "G12")
    token = _token("G12")
    proc = spawn_probe(adapter, "hold", token, env=_env(adapter, tmpdir_root))
    watch = PidWatch(())
    try:
        read_ready(proc)
        daemon = pids_with_argv(f"{token}-daemon")
        assert len(daemon) == 1, f"the fenced server is not visible from the host: {daemon}"
        watch = PidWatch(descendants(proc.pid))
        assert daemon[0] in watch.fds
        assert daemon[0] in watch.alive(), "the server died before the fence exited"

        assert proc.stdin is not None
        proc.stdin.close()
        rc = proc.wait(timeout=HANG_GUARD_SECONDS)

        assert rc == 0, "the fence did not exit normally"
        assert watch.alive() == [], "a fenced process outlived the fence's normal exit"
        assert pids_with_argv(f"{token}-daemon") == []
    finally:
        watch.kill_all()
        watch.close()
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=HANG_GUARD_SECONDS)


# The front door's own lifecycle, outside any fence: it runs the probe's ``orphan`` command,
# whose child outlives it the way bwrap's namespace pid 1 outlives bwrap, and reports when its
# wait returns.
_ORPHAN_DRIVER = """
import os, sys
root, scratch, mode, probe = sys.argv[1:5]
sys.path.insert(0, root)
from scripts import isolation
fence = isolation._FenceLifecycle(scratch, reap_namespace=mode == "reap")
code = fence.spawn_and_wait(sys.executable, [sys.executable, probe, "orphan"], dict(os.environ))
print("RETURNED", code, flush=True)
"""


class _Lines:
    """Line reader over a pipe whose every wait is a hang guard, never a pass condition."""

    def __init__(self, stream) -> None:
        self.fd = stream.fileno()
        self.buffer = b""

    def next(self) -> str:
        poller = select.poll()
        poller.register(self.fd, select.POLLIN | select.POLLHUP)
        while b"\n" not in self.buffer:
            if not poller.poll(HANG_GUARD_SECONDS * 1000):
                raise AssertionError(f"no line within the hang guard (got {self.buffer!r})")
            chunk = os.read(self.fd, 4096)
            if not chunk:
                raise AssertionError(f"the driver closed its output early (got {self.buffer!r})")
            self.buffer += chunk
        line, self.buffer = self.buffer.split(b"\n", 1)
        return line.decode()


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="PR_SET_CHILD_SUBREAPER is Linux")
@pytest.mark.parametrize("reap", [True, False], ids=["bwrap-reaps", "none-returns"])
def test_g12_the_front_door_returns_only_after_reaping_what_bwrap_orphans(tmp_path, reap):
    """bh-cyqm0d: bwrap reports the command's exit while the namespace's pid 1 is still tearing
    the namespace down, so the check above raced that teardown on loaded runners. The bwrap
    lifecycle is a child subreaper: an orphan of its child re-parents to the front door, and the
    front door returns only after reaping it. Both are asserted by order, never by time: the
    orphan reads its parent after its old parent's death (the kernel re-parents first), and
    ``RETURNED`` can only follow ``EXITING``. The none adapter has no namespace, so it returns
    while the orphan is still blocked (a server it leaves behind would otherwise hang the run)."""
    root = Path(port.__file__).resolve().parents[1]
    probe = root / "tests" / "harness" / "isolation_probe.py"
    mode = "reap" if reap else "none"
    proc = subprocess.Popen(
        [sys.executable, "-c", _ORPHAN_DRIVER, str(root), str(tmp_path), mode, str(probe)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
    )
    try:
        assert proc.stdin is not None
        lines = _Lines(proc.stdout)
        if reap:
            # Nothing can return before the orphan is released, so its report comes first.
            assert lines.next() == f"ORPHANED {proc.pid}"
            proc.stdin.close()
            assert [lines.next(), lines.next()] == ["EXITING", "RETURNED 0"]
        else:
            # Both lines precede the release; their relative order is the scheduler's.
            before = sorted([lines.next(), lines.next()])
            assert before[0].startswith("ORPHANED ") and before[1] == "RETURNED 0", before
            assert before[0] != f"ORPHANED {proc.pid}", "the none adapter became a subreaper"
            proc.stdin.close()
            assert lines.next() == "EXITING"
        assert proc.wait(timeout=HANG_GUARD_SECONDS) == 0
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=HANG_GUARD_SECONDS)


def test_g13_sigkill_of_the_wrapper_takes_every_fenced_descendant(adapter, tmpdir_root):
    """SIGKILL cannot be trapped, so the wrapper's own cleanup never runs. What remains is
    ``bwrap --die-with-parent``: bwrap's parent is the wrapper, the front-door python (the shim
    and any interpreter re-exec keep its pid), so its death sends SIGKILL to bwrap, then to the
    fence's pid 1, and the PID namespace goes with it. The fenced command and
    its detached server both ignore INT/TERM/HUP, and the host keeps their stdin open. Nothing
    but the kill can end them. Death is observed through pidfds opened before the kill. The
    signal is asynchronous, so the wait is bounded, but only as a hang guard."""
    require(adapter, "G13")
    token = _token("G13")
    proc = spawn_probe(adapter, "hold", token, "--ignore-signals", env=_env(adapter, tmpdir_root))
    watch = PidWatch(())
    try:
        read_ready(proc)
        tree = descendants(proc.pid)
        daemon = pids_with_argv(f"{token}-daemon")
        assert len(daemon) == 1 and daemon[0] in tree, (daemon, tree)
        watch = PidWatch(tree)
        assert sorted(watch.alive()) == tree, "a fenced process died before the kill"

        os.kill(proc.pid, signal.SIGKILL)
        proc.wait(timeout=HANG_GUARD_SECONDS)

        assert watch.alive(timeout=HANG_GUARD_SECONDS) == [], (
            "fenced descendants survived SIGKILL of the wrapper"
        )
        assert pids_with_argv(f"{token}-daemon") == []
    finally:
        watch.kill_all()
        watch.close()
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=HANG_GUARD_SECONDS)


@pytest.mark.parametrize("cancel", [signal.SIGINT, signal.SIGTERM, signal.SIGHUP], ids=str)
def test_g14_cooperative_signal_tears_down_the_group_and_exits_nonzero(
    adapter, tmpdir_root, cancel
):
    """The fenced command and its detached server ignore the signal, so only the wrapper's group
    teardown and its SIGKILL fallback can end them. The run must not report success, no
    descendant may survive, and the scratch tree must be gone (G15's signal half)."""
    require(adapter, "G14")
    token = _token("G14")
    proc = spawn_probe(adapter, "hold", token, "--ignore-signals", env=_env(adapter, tmpdir_root))
    watch = PidWatch(())
    try:
        read_ready(proc)
        watch = PidWatch(descendants(proc.pid))
        assert pids_with_argv(f"{token}-daemon")[0] in watch.fds

        proc.send_signal(cancel)
        rc = proc.wait(timeout=HANG_GUARD_SECONDS)

        assert rc != 0, f"a fenced run interrupted by {cancel.name} exited 0"
        assert watch.alive(timeout=HANG_GUARD_SECONDS) == [], "a fenced descendant survived"
        assert scratch_dirs(adapter, tmpdir_root) == [], "the signal path skipped cleanup"
    finally:
        watch.kill_all()
        watch.close()
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=HANG_GUARD_SECONDS)


def test_g15_scratch_is_removed_on_every_trappable_exit(adapter, tmpdir_root):
    require(adapter, "G15")
    for code in (0, 3):
        run = run_probe(adapter, "facts", "--exit", str(code), env=_env(adapter, tmpdir_root))
        assert run.returncode == code, run.stderr
        assert scratch_dirs(adapter, tmpdir_root) == [], f"scratch leaked after exit {code}"


@pytest.mark.parametrize("code", [0, 1, 42])
def test_g16_exit_code_passes_through(adapter, tmpdir_root, code):
    require(adapter, "G16")

    run = run_probe(adapter, "facts", "--exit", str(code), env=_env(adapter, tmpdir_root))

    assert run.returncode == code, run.stderr
    assert run.facts, "the command did not run"


# ---- environment ------------------------------------------------------------------------------


def _fences(adapter: IsolationAdapter) -> bool:
    """Whether *adapter* runs a real fence (and so sets its fence marker)."""
    return CAPABILITIES["G1"] in adapter.capabilities()


def test_g17_only_the_allow_list_passes_and_the_fence_vars_are_set(adapter, tmp_path, tmpdir_root):
    """Names only: the probe never prints a value outside its non-secret list, and this test
    plants dummies rather than relying on anything real in the environment. Every name the
    command sees is either on the gate profile's allow-list or a variable the adapter sets."""
    require(adapter, "G17")
    gate = port.load_profiles(ISOLATE.parent / "isolation-profiles.toml")["gate"]
    home = tmp_path / "home"
    home.mkdir()
    allowed = {
        PLANTED_ALLOWED: DUMMY_VALUE,
        "GIT_AUTHOR_NAME": "isolation-kit",
        "SSH_AUTH_SOCK": str(tmp_path / "no-agent.sock"),
        "PYTEST_XDIST_AUTO_NUM_WORKERS": "2",
    }
    dropped = {
        PLANTED_DUMMY: DUMMY_VALUE,
        PLANTED_CREDENTIAL_SHAPED: DUMMY_VALUE,
        "VIRTUAL_ENV": str(tmp_path / "leaked-venv"),
        "BH_VALIDATION_FAIL_FAST": "1",
        # The front door's own re-exec record: removed before the port runs.
        "BH_ISOLATE_TRIED_PYTHONS": str(tmp_path / "python3.9"),
    }
    env = _env(adapter, tmpdir_root, HOME=str(home), **allowed, **dropped)

    run = run_probe(adapter, "facts", env=env)

    assert run.returncode == 0, run.stderr
    names = set(run.facts["env_names"])
    assert set(allowed) <= names, f"allow-listed names did not pass: {set(allowed) - names}"
    assert not set(dropped) & names, (
        f"names outside the allow-list leaked in: {set(dropped) & names}"
    )
    fence_set = {"HOME", "TMPDIR", "XDG_RUNTIME_DIR", adapter.fence_marker[0]}
    unexpected = sorted(n for n in names - fence_set if not port.apply_env_policy(gate, {n: ""}))
    assert unexpected == [], f"names outside the allow-list reached the command: {unexpected}"
    marker, value = adapter.fence_marker
    if _fences(adapter):
        assert run.facts["env"].get(marker) == value
    else:
        assert marker not in names, "an unfenced run claims the fence marker"
    assert run.facts["env"]["HOME"] == str(home)
    scratch = Path(run.facts["env"]["TMPDIR"])
    assert scratch.parent == tmpdir_root
    assert run.facts["env"]["XDG_RUNTIME_DIR"] == str(scratch)
    assert DUMMY_VALUE not in run.stdout + run.stderr


def _assert_ran_unfenced(adapter: IsolationAdapter, run, marker: Path, code: int) -> None:
    assert run.returncode == code, run.stderr
    assert run.facts["writes"][str(marker)] == "ok" and marker.exists(), (
        "the command did not run with the host filesystem writable"
    )
    assert adapter.fence_marker[0] not in run.facts["env_names"]
    assert "BH_VALIDATION_FAIL_FAST" not in run.facts["env_names"]


def test_g18_opt_out_runs_unfenced_with_a_loud_warning(adapter, tmp_path, tmpdir_root):
    require(adapter, "G18")
    marker = tmp_path / "outside-the-fence"
    env = adapter.degraded_env(
        "opt-out", _env(adapter, tmpdir_root, BH_VALIDATION_FAIL_FAST="1"), tmp_path
    )

    run = run_probe(adapter, "facts", "--write", str(marker), "--exit", "7", env=env)

    for needle in adapter.warnings["opt-out"]:
        assert needle in run.stderr, f"no loud warning ({needle!r}) on the opt-out path"
    _assert_ran_unfenced(adapter, run, marker, 7)


def test_g19_missing_bwrap_runs_unfenced_with_a_loud_warning(adapter, tmp_path, tmpdir_root):
    """macOS has no bubblewrap. Simulated here with a PATH that holds only ``bash``,
    ``dirname`` and ``python3`` (the front door's interpreter), so the test runs on every host,
    the factory included."""
    require(adapter, "G19")
    marker = tmp_path / "outside-the-fence"
    env = adapter.degraded_env(
        "missing-runtime", _env(adapter, tmpdir_root, BH_VALIDATION_FAIL_FAST="1"), tmp_path
    )

    run = run_probe(adapter, "facts", "--write", str(marker), "--exit", "7", env=env)

    for needle in adapter.warnings["missing-runtime"]:
        assert needle in run.stderr, f"no loud warning ({needle!r}) without the runtime"
    _assert_ran_unfenced(adapter, run, marker, 7)
    assert scratch_dirs(adapter, tmpdir_root) == []


def test_g20_checkout_comes_from_the_script_location_not_cwd(adapter, tmp_path, tmpdir_root):
    require(adapter, "G20")
    checkout = _checkout(tmp_path)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()

    run = run_probe(
        adapter,
        "facts",
        env=_env(adapter, tmpdir_root),
        checkout=checkout,
        cwd=elsewhere,
    )

    assert run.returncode == 0, run.stderr
    assert Path(run.facts["cwd"]).resolve() == checkout.resolve()


# ---- namespaces -------------------------------------------------------------------------------


def test_g21_fresh_dev_proc_and_namespaces(adapter, tmpdir_root):
    """A fresh /dev with only the minimal nodes. A fresh /proc whose pid 1 belongs to the fence
    and in which a host process is invisible. Every namespace --unshare-all claims differs from
    the host's."""
    require(adapter, "G21")
    token = _token("G21")
    sentinel = subprocess.Popen(
        [
            sys.executable,
            "-c",
            "import sys; print('ready', flush=True); sys.stdin.buffer.read()",
            token,
        ],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
    )
    try:
        # Popen returns after fork, before exec: until the interpreter is running, /proc shows the
        # parent's argv and the token scan finds nothing. Block on the sentinel's own readiness
        # line (printed only once exec'd and running) instead of racing the scan against startup.
        assert sentinel.stdout is not None
        assert sentinel.stdout.readline() == b"ready\n", "the host sentinel never became ready"
        assert pids_with_argv(token) == [sentinel.pid], "the host sentinel is not visible"
        run = run_probe(
            adapter, "facts", "--token", token, "--stat", "/dev", env=_env(adapter, tmpdir_root)
        )
    finally:
        assert sentinel.stdin is not None
        sentinel.stdin.close()
        sentinel.wait(timeout=HANG_GUARD_SECONDS)
        assert sentinel.stdout is not None
        sentinel.stdout.close()

    assert run.returncode == 0, run.stderr
    facts = run.facts
    dev = set(facts["dev"])
    assert dev <= MINIMAL_DEV, f"host device nodes leaked into /dev: {sorted(dev - MINIMAL_DEV)}"
    assert {"null", "zero", "urandom"} <= dev
    assert facts["stat_dev"]["/dev"] != os.stat("/dev").st_dev, "/dev is the host's"

    host = host_namespaces()
    for name in ISOLATED_NAMESPACES:
        assert facts["ns"][name] != host[name], f"the {name} namespace is shared with the host"
    assert facts["proc1_ns"]["pid"] == facts["ns"]["pid"], "pid 1 is not the fence's own"
    assert facts["token_pids"][token] == [], "a host process is visible in the fenced /proc"


# ---- the fence proof (bh-5s1ozj) --------------------------------------------------------------


def _proof_run(
    adapter: IsolationAdapter, tmp_path: Path, tmpdir_root: Path, checkout: Path
) -> tuple[dict, Path]:
    """Run the probe through *adapter* in *checkout* with a proof requested; the proof and HOME."""
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    proof = tmp_path / "fence-proof.json"
    env = _env(adapter, tmpdir_root, HOME=str(home), BH_FENCE_PROOF=str(proof))

    run = run_probe(adapter, "facts", env=env, checkout=checkout)

    assert run.returncode == 0, run.stderr
    assert port.FENCE_PROOF_ENV not in run.facts["env_names"], "the command sees the proof path"
    assert list(home.iterdir()) == [], "the home marker was left in the real HOME"
    return json.loads(proof.read_text()), home


def _no_probe_files(*dirs: Path) -> None:
    for directory in dirs:
        left = [p.name for p in directory.iterdir() if p.name.startswith(".bh-fence-proof-")]
        assert left == [], f"the git_readonly probe left {left} in {directory}"


def _host_mechanism() -> str | None:
    bwrap = shutil.which("bwrap")
    return port.LiveBwrapHost().fence_mechanism(bwrap) if bwrap else None


def _assert_fenced_or_never(adapter: IsolationAdapter, proof: dict) -> None:
    if _fences(adapter):
        assert proof["state"] == "fenced", proof["reasons"]
        mechanism = _host_mechanism()
        assert mechanism is not None and proof["mechanism"] == mechanism
        assert proof["checks"] == dict.fromkeys(port.FENCE_CHECKS, True)
        assert proof["reasons"] == []
        assert proof["adapters"] == ["bwrap"]
    else:
        assert proof["state"] == "unfenced"
        assert proof["mechanism"] is None
        assert proof["reasons"], "an unfenced proof gives no reason"
        assert proof["adapters"] == ["none"]


def test_the_fence_proof_is_fenced_exactly_when_the_adapter_fences(adapter, tmp_path, tmpdir_root):
    require(adapter, "G9")
    checkout = _g3_checkout(tmp_path)

    proof, _ = _proof_run(adapter, tmp_path, tmpdir_root, checkout)

    _assert_fenced_or_never(adapter, proof)
    _no_probe_files(checkout / ".git")


def test_the_fence_proof_holds_in_a_linked_worktree(adapter, tmp_path, tmpdir_root):
    require(adapter, "G9")
    main, worktree = _g4_linked_worktree(tmp_path)

    proof, _ = _proof_run(adapter, tmp_path, tmpdir_root, worktree)

    _assert_fenced_or_never(adapter, proof)
    _no_probe_files(main / ".git")


def test_a_failing_fence_check_makes_the_proof_unfenced_with_its_reason(
    adapter, tmp_path, tmpdir_root
):
    """Simulated with a profile that does not bind ``.git`` read-only: the fence still starts and
    the command still runs, but the git_readonly check fails inside it, so the proof is never
    ``fenced``. The unfenced adapter is unfenced either way."""
    require(adapter, "G9")
    checkout = _g3_checkout(tmp_path)
    install_fence(checkout)
    profiles = checkout / "scripts" / "isolation-profiles.toml"
    text = profiles.read_text()
    assert 'readonly_checkout_state = [".git", ".beads"]' in text
    profiles.write_text(text.replace('[".git", ".beads"]', '[".beads"]'))

    proof, _ = _proof_run(adapter, tmp_path, tmpdir_root, checkout)

    assert proof["state"] == "unfenced"
    assert proof["reasons"]
    if _fences(adapter):
        assert proof["checks"] == {
            "flag": True,
            "home_hidden": True,
            "git_readonly": False,
            "network_closed": True,
        }
        assert proof["reasons"] == ["check git_readonly failed"]
    _no_probe_files(checkout / ".git")


# ---- the front door fails closed, by name, before the command starts --------------------------


@pytest.mark.skipif(os.geteuid() == 0, reason="root writes through a 0o500 directory")
def test_an_unwritable_scratch_root_fails_closed_by_name_before_the_command_starts(
    adapter, tmp_path
):
    """The CI runner's read-only ``/var/tmp``, simulated by a 0o500 caller ``TMPDIR``. Every
    adapter, fenced or not, refuses before the command starts (no ``PROBE`` line) and names the
    path; nothing is left behind in it. Not capability-gated: the front door owns the scratch."""
    readonly = tmp_path / "readonly-tmp"
    readonly.mkdir()
    readonly.chmod(0o500)
    try:
        run = run_probe(adapter, "facts", env=_env(adapter, readonly))
        leftovers = list(readonly.iterdir())
    finally:
        readonly.chmod(0o700)

    assert run.returncode == port.FRONT_DOOR_EXIT, run.stderr
    assert "isolate: IsolationScratchUnwritable:" in run.stderr
    assert f"TMPDIR={readonly}" in run.stderr
    assert run.facts == {}, "the command ran although the scratch root could not be created"
    assert leftovers == []


def _front_door_env(tmp_path: Path, **extra: str) -> dict[str, str]:
    env = without_git_redirects(os.environ)
    for name in ("BH_HERMETIC", "BH_ISOLATION", "BH_HERMETIC_FENCE", "BH_TEST_REPORT_DIR"):
        env.pop(name, None)
    env["TMPDIR"] = str(tmp_path)
    env.update(extra)
    return env


def _front_door(argv: list[str], env: dict[str, str], cwd: Path) -> subprocess.CompletedProcess:
    return subprocess.run(
        argv, env=env, cwd=cwd, capture_output=True, text=True, timeout=HANG_GUARD_SECONDS
    )


def _marker_command(marker: Path) -> list[str]:
    """A command whose only effect is a file under ``tmp_path``: proof it ran, harmless if so."""
    return [sys.executable, "-c", f"open({str(marker)!r}, 'w').close()"]


@pytest.mark.parametrize(
    ("case", "error"),
    [
        ("unknown-adapter", "UnknownIsolationAdapter"),
        ("unknown-profile", "UnknownIsolationProfile"),
        ("container", "IsolationUnavailable"),
        ("opt-out-conflict", "IsolationConflict"),
        ("explicit-bwrap-missing", "IsolationUnavailable"),
        ("no-separator", "IsolationUsageError"),
        ("no-command", "IsolationUsageError"),
        ("malformed-profile", "IsolationProfileError"),
    ],
)
def test_the_front_door_fails_closed_by_name(tmp_path, case, error):
    """Never a silent fallback: an unknown or unavailable choice exits 125 naming the error, and
    the command (which would only create a marker under ``tmp_path``) never runs."""
    checkout = _checkout(tmp_path)
    install_fence(checkout)
    front_door = str(checkout / "scripts" / "isolate")
    marker = tmp_path / "ran"
    command = _marker_command(marker)
    argv = [front_door, "--profile", "gate", "--", *command]
    env = _front_door_env(tmp_path)
    if case == "unknown-adapter":
        env["BH_ISOLATION"] = "chroot"
    elif case == "unknown-profile":
        argv = [front_door, "--profile", "no-such-lane", "--", *command]
    elif case == "container":
        env["BH_ISOLATION"] = "container"
    elif case == "opt-out-conflict":
        env.update(BH_HERMETIC="0", BH_ISOLATION="bwrap")
    elif case == "explicit-bwrap-missing":
        env = HermeticShAdapter().degraded_env("missing-runtime", env, tmp_path)
        env["BH_ISOLATION"] = "bwrap"
    elif case == "no-separator":
        argv = [front_door, "--profile", "gate", *command]
    elif case == "no-command":
        argv = [front_door, "--profile", "gate", "--"]
    elif case == "malformed-profile":
        profiles = checkout / "scripts" / "isolation-profiles.toml"
        profiles.write_text(profiles.read_text() + 'unexpected_field = "x"\n')

    result = _front_door(argv, env, tmp_path)

    assert result.returncode == port.FRONT_DOOR_EXIT, result.stderr
    assert f"isolate: {error}:" in result.stderr
    assert not marker.exists(), "the command ran although the front door failed"
