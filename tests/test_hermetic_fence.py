"""The bubblewrap fence around the suite (bh-pxoby, fixing bh-njdxk's first contributing factor).

Two halves, because they can fail independently:

* Tests that run ONLY INSIDE the fence (`isolation.inside_fence()`, set by the port's bwrap
  adapter) and
  assert the boundary actually holds — the host is read-only, the operator's HOME state is gone,
  external network is unreachable. These skip outside the fence rather than pretending to pass,
  so a fenced run proves the fence and an unfenced run says so.
* Tests that run ANYWHERE and assert the fence stays WIRED — the wrapper exists, is executable,
  and the gate goes through it. A fence nothing invokes is the failure mode bh-njdxk already had:
  "it happened to work outside GIT_WORKSPACE" is not isolation.

What the fence does NOT claim: the checkout under test is writable, because the suite legitimately
writes there (.venv, .pytest_cache). The boundary is everything else.

Since bh-q41n0z `scripts/hermetic.sh` is a shim over the isolation port (`scripts/isolation.py`,
front door `scripts/isolate`), and `tests/test_isolation_contract.py` proves every fence guarantee
against the shim and both port adapters. Tests that were straight duplicates of a kit test moved
there:

* `test_the_wrapper_degrades_loudly_rather_than_silently_when_disabled` -> G18
  (`test_g18_opt_out_runs_unfenced_with_a_loud_warning[hermetic.sh-bwrap]`);
* `test_the_wrapper_passes_the_command_through_and_preserves_its_exit_code` -> G16
  (`test_g16_exit_code_passes_through`, codes 0, 1 and 42);
* `test_the_wrapper_cleans_up_its_scratch_tree` -> G15 (`test_g15_scratch_is_removed_on_every_
  trappable_exit`, private TMPDIR, zero and non-zero exits);
* `test_the_boundary_properties_are_checked_by_an_ordinary_unfenced_run` -> G1, G5, G11 (root mount
  `ro`, HOME a fresh tmpfs, egress refused; each from an ordinary unfenced run).

Kept here because the kit does not assert the same thing: the in-fence checks of the CURRENT run,
the real `uv run` and report-wrapper runs, the fail-fast pass-through on BOTH paths (the kit does
not check that other variables survive the opt-out), the prompt-teardown bound of the interrupted
run, the live-clone incident (git commands and refs, not only file writes), and the justfile
wiring. The two former text pins on hermetic.sh's bwrap flags now assert the bwrap adapter's argv.
"""

from __future__ import annotations

import ast
import os
import signal
import socket
import subprocess
import time
from pathlib import Path

import pytest
from scripts import isolation
from scripts.check_attest_catalog import native_gate_leaves

import stateful_fixtures
from beadhive import test_report
from harness.isolation_probe import install_fence, without_git_redirects

pytestmark = [pytest.mark.reads_repo(paths=["**"]), pytest.mark.reads_host(kinds=["proc", "other"])]

REPO = Path(__file__).resolve().parent.parent
WRAPPER = REPO / "scripts" / "hermetic.sh"
FRONT_DOOR = REPO / "scripts" / "isolate"

needs_bwrap = pytest.mark.skipif(
    not isolation.bwrap_usable(), reason="no usable bubblewrap here (absent or namespaces denied)"
)
inside_fence = pytest.mark.skipif(
    not isolation.inside_fence(),
    reason="only meaningful inside the bwrap fence — run via scripts/hermetic.sh",
)


def _bwrap_env(adapter: str = "bwrap", **extra: str) -> dict[str, str]:
    """The environment for a NESTED run of the wrapper: the scrubbed git env of the kit, with the
    outer run's BH_HERMETIC / BH_ISOLATION removed so a nested fence never follows the outer
    adapter (a none-adapter outer run would otherwise make these fence tests pass vacuously or
    fail), and the adapter pinned by name. Tests that need a real fence skip on bwrap_usable()."""
    env = without_git_redirects(os.environ)
    for name in ("BH_HERMETIC", "BH_ISOLATION"):
        env.pop(name, None)
    env["BH_ISOLATION"] = adapter
    env.update(extra)
    return env


class _Host(isolation.LiveBwrapHost):
    """A host where only *present* paths exist and cache locality selects *cache*."""

    def __init__(self, present: set[str], cache_lines: list[str]) -> None:
        self.present, self.cache_lines = present, cache_lines

    def exists(self, path: str) -> bool:
        return path in self.present

    def isdir(self, path: str) -> bool:
        return path in self.present

    def isfile(self, path: str) -> bool:
        return False

    def executable(self, path: str) -> bool:
        return True

    def realpath(self, path: str) -> str:
        return path

    def cache_locality(self, python, application, checkout, target, env) -> list[str]:
        return self.cache_lines


def _gate_plan(command: list[str], present: set[str], cache_lines: list[str]) -> list[str]:
    gate = isolation.load_profiles(REPO / isolation.PROFILES_FILE)["gate"]
    spec = isolation.IsolationSpec(tuple(command), "/repo", gate, {"HOME": "/home/u"})
    runner = isolation.BwrapRunner("/usr/bin/bwrap", host=_Host(present, cache_lines))
    return list(runner.plan(spec, "/tmp/scratch/bh-hermetic-x").args)


def _pairs(args: list[str], flag: str) -> list[str]:
    return [args[i + 1] for i, arg in enumerate(args) if arg == flag]


@pytest.mark.parametrize("application", ["uv", "pnpm"])
def test_selected_tmpfs_cache_is_bound_after_private_tmp_with_destination_parent(application):
    """A host tmpfs cache selected by cache locality must be rebound AFTER the private /tmp
    overlay, with every destination component recreated first, or the framework sees an empty
    /tmp inside the fence. Asserted on the bwrap adapter's argv (it was a text pin on
    hermetic.sh's flags)."""
    cache = "/tmp/bh-cache/u/store"
    args = _gate_plan([application, "install"], {cache}, [cache, "hardlink", "native"])

    private_tmp = args.index("/tmp", args.index("--tmpfs"))
    destinations = [i for i, arg in enumerate(args) if arg == "--dir"]
    assert _pairs(args, "--dir") == ["/tmp", "/tmp/bh-cache", "/tmp/bh-cache/u", cache]
    writable_bind = next(
        i for i, arg in enumerate(args) if arg == "--bind" and args[i + 1] == cache
    )
    assert private_tmp < destinations[0] and destinations[-1] < writable_bind
    assert args[writable_bind + 2] == cache
    setenvs = {args[i + 1]: args[i + 2] for i, arg in enumerate(args) if arg == "--setenv"}
    if application == "uv":
        assert setenvs["UV_CACHE_DIR"] == cache and setenvs["UV_LINK_MODE"] == "hardlink"
        assert "/home/u/.cache/uv" not in _pairs(args, "--bind"), "uv cache bound twice"
    else:
        assert setenvs["PNPM_CONFIG_STORE_DIR"] == cache
        assert setenvs["PNPM_CONFIG_PACKAGE_IMPORT_METHOD"] == "hardlink"
        assert setenvs["npm_config_store_dir"] == cache
        assert setenvs["npm_config_package_import_method"] == "hardlink"


@needs_bwrap
def test_selected_uv_cache_and_outer_interpreter_are_available_inside_fence():
    expected = subprocess.run(
        [str(REPO / ".venv/bin/python"), "-c", "import sys; print(sys.version_info[:2])"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    result = subprocess.run(
        [
            str(WRAPPER),
            "sh",
            "-c",
            'test -d "$UV_CACHE_DIR" && test -w "$UV_CACHE_DIR" && '
            "uv run python -c 'import sys; print(sys.version_info[:2])'",
        ],
        env=_bwrap_env(),
        capture_output=True,
        text=True,
        timeout=120,
    )

    assert result.returncode == 0, result.stderr
    assert result.stdout == expected


@needs_bwrap
def test_report_drop_zone_outside_checkout_is_writable_inside_fence(tmp_path):
    reports = tmp_path / "reports"
    reports.mkdir()
    result = subprocess.run(
        [
            str(WRAPPER),
            str(REPO / ".venv/bin/python"),
            str(REPO / "scripts/pytest_with_report.py"),
            "-q",
            "tests/test_pytest_with_report.py::test_unset_environment_preserves_pytest_arguments_byte_for_byte",
        ],
        env=_bwrap_env(BH_TEST_REPORT_DIR=str(reports)),
        capture_output=True,
        text=True,
        timeout=120,
    )

    assert result.returncode == 0, result.stderr
    report = test_report.ingest(reports, result.returncode)
    assert report is not None
    assert report["tests"] == 1


# ---- the boundary itself (fenced runs only) --------------------------------------------------


@inside_fence
def test_the_checkout_itself_is_still_writable():
    """The fence must not be so tight the suite cannot run: pytest writes .pytest_cache and uv
    writes .venv inside the checkout. Pinning this stops a future tightening from being 'fixed'
    by loosening .git back to read-write."""
    probe = REPO / ".bh-fence-writable-probe"
    try:
        probe.write_text("ordinary in-checkout write")
        assert probe.read_text() == "ordinary in-checkout write"
    finally:
        probe.unlink(missing_ok=True)


@inside_fence
def test_the_operators_home_state_is_not_resolvable():
    """`bd` resolves configuration by walking UP from cwd and from BEADS_* env, which is why the
    same code passed outside GIT_WORKSPACE and failed inside a live hive. A tmpfs HOME takes
    ~/.beads and ~/.gitconfig out of that walk entirely — the mechanism, not a symptom.

    Asserts on the DEVICE, which is what makes this load-bearing without being order-dependent.
    Two weaker versions were tried and both were wrong: "these paths are absent" fails on test
    ORDER (an ordinary run provisions hives under the tmpfs HOME), and "HOME is a tmpfs" passes
    even when the operator's real ~/.beads is bound straight back in — a review demonstrated
    exactly that. A bind from the host necessarily lands on a DIFFERENT device than the tmpfs, so
    "every path bd's walk consults is on HOME's own device" catches the re-bind and does not care
    what the run created."""
    home = Path(stateful_fixtures.AMBIENT_HOME)  # the fence's HOME, not the per-test redirect
    mounts = Path("/proc/mounts").read_text().splitlines()
    home_mount = [m.split() for m in mounts if len(m.split()) > 2 and m.split()[1] == str(home)]

    assert home_mount, f"{home} is not its own mount — HOME is the host's, not a fenced tmpfs"
    assert home_mount[-1][2] == "tmpfs", f"{home} is a {home_mount[-1][2]}, expected tmpfs"

    home_dev = home.stat().st_dev
    for name in (".beads", ".gitconfig", ".beadhive", ".config", ".local/share/beadhive"):
        candidate = home / name
        if candidate.exists():
            assert candidate.stat().st_dev == home_dev, (
                f"~/{name} is on device {candidate.stat().st_dev}, not HOME's tmpfs "
                f"({home_dev}) — the operator's real state is bound back into the fence and is "
                f"in bd's config-resolution walk again"
            )


@inside_fence
def test_external_network_is_unreachable_but_loopback_still_works():
    """Egress off by default; loopback UP, because the integration tests start REAL dolt
    sql-servers and talk to them over 127.0.0.1. A fence that broke those would just be turned
    off."""
    external = socket.socket()
    external.settimeout(5)
    with pytest.raises(OSError):
        external.connect(("1.1.1.1", 443))

    server = socket.socket()
    server.bind(("127.0.0.1", 0))
    server.listen(1)
    client = socket.socket()
    client.settimeout(5)
    client.connect(("127.0.0.1", server.getsockname()[1]))  # must not raise
    client.close()
    server.close()


@inside_fence
def test_the_checkout_is_still_a_usable_git_repository():
    """The fence must not break git in the checkout it fences (bh-gsg8x).

    In a LINKED WORKTREE — which is where every bead is developed — `.git` is a FILE holding a
    `gitdir:` pointer at the main clone, OUTSIDE $REPO. Binding that file bound the pointer and
    not its target, and the tmpfs $HOME hid the target, so inside the fence git answered
    `fatal: not a git repository: (null)`. One integration test failed there and nowhere else
    (test_migrated_furnished_hive_does_not_untrack_the_moved_aside_store) and was quarantined for
    a release as an unexplained fence incompatibility.

    The bind is READ-ONLY, so this is not a loosening:
    `test_the_fence_blocks_the_bh_njdxk_incident_in_a_live_clone` still proves the config of the
    clone under test cannot be rewritten."""
    res = subprocess.run(
        ["git", "-C", str(REPO), "rev-parse", "--show-toplevel"],
        capture_output=True,
        text=True,
    )

    assert res.returncode == 0, (
        f"git is broken inside the fence: {(res.stderr or '').strip()} — a linked worktree's "
        "gitdir has to be bound read-only too, see BwrapRunner.plan in scripts/isolation.py"
    )
    assert Path((res.stdout or "").strip()).resolve() == REPO


# ---- the fence stays wired (every run) -------------------------------------------------------


def test_the_wrapper_exists_and_is_executable():
    for script in (WRAPPER, FRONT_DOOR):
        assert script.is_file(), f"{script} is missing — the gate's fence has no implementation"
        assert os.access(script, os.X_OK), f"{script} is not executable"


def test_uv_managed_interpreter_is_visible_inside_fence():
    """An outer `uv sync` may select a uv-managed interpreter for .venv; its directory must be
    re-bound read-only after the tmpfs HOME so the .venv symlink still resolves inside."""
    managed = "/home/u/.local/share/uv/python"
    args = _gate_plan(["true"], {managed}, [])

    assert managed in _pairs(args, "--ro-bind")
    assert args.index(managed) > args.index("/home/u"), "re-bound before the tmpfs HOME hid it"


@pytest.mark.parametrize("fence", ["0", pytest.param("1", marks=needs_bwrap)])
def test_the_wrapper_never_passes_the_callers_fail_fast_opt_in_to_a_run(fence):
    """A seat that opts its own gate into fail-fast (bh-c23lc) must not change how selective
    runs started inside the suite behave, fenced or not; other variables still pass through."""
    result = subprocess.run(
        [str(WRAPPER), "env"],
        env=_bwrap_env(
            "none" if fence == "0" else "bwrap",
            BH_VALIDATION_FAIL_FAST="1",
            BH_TEST_SENTINEL="kept",
        ),
        capture_output=True,
        text=True,
        timeout=120,
    )

    assert result.returncode == 0, result.stderr
    names = {line.partition("=")[0] for line in result.stdout.splitlines()}
    assert "BH_TEST_SENTINEL" in names
    assert "BH_VALIDATION_FAIL_FAST" not in names


def _recipe(name: str) -> str:
    """The body of justfile recipe *name*, up to the next blank line."""
    justfile = (REPO / "justfile").read_text()
    target = justfile.split(f"\n{name}:", 1)
    assert len(target) == 2, f"the `{name}` recipe is gone — re-wire the fence"
    return target[1].split("\n\n", 1)[0]


# The isolation front door every fenced recipe line calls (bh-auo4z1). The hermetic.sh shim runs
# the same call; recipes name the port directly so the profile they run under is visible here.
FENCE_CALL = "./scripts/isolate --profile gate -- "


@pytest.mark.parametrize(
    "recipe",
    [
        "test set=FAST",
        "stateful-native",
        "root-composition-native",
        "root-workspace-check",
        "test-integration-land",
        "packages-check",
        "beads-client-check",
        "bd-cli-check",
        "hq-storage-check",
        "demo-local-loop",
        "demo-live-ingress",
    ],
)
def test_every_gate_phase_runs_through_the_fence(recipe):
    """EVERY phase, asserted against the justfile rather than trusted (bh-yndxi).

    This used to check `test-integration-land` alone, and that was the hole: `check-all` runs
    three test phases and exactly ONE went through the wrapper. The other two — 4,824 of 4,873
    tests — were unfenced, including bh-njdxk's own named culprit
    (tests/test_guard_primary.py:280), which carries no `integration` marker and so was never
    collected by the one fenced recipe. The fence was strong where applied and simply was not
    applied to the phase it was built for.

    Parametrized so a NEW phase added to `check-all` unfenced fails here by name rather than
    silently inheriting the old single-recipe assertion. bh-njdxk's whole lesson is that an
    isolation property nothing enforces decays without anyone noticing.

    Since bh-auo4z1 every line of the phase that runs tests, a demo, or a package sync or build
    must go through the isolation front door itself, not only the recipe somewhere: a recipe with
    one fenced line and one unfenced pytest line was the same hole, one level down."""
    body = _recipe(recipe)
    phase_lines = [
        line.strip()
        for line in body.splitlines()
        if any(
            work in line
            for work in ("pytest_with_report.py", "scripts/demo_", "uv sync --locked", "uv build ")
        )
    ]
    assert phase_lines, f"`{recipe}` runs no tests, demo or package step any more — re-wire it"
    unfenced = [line for line in phase_lines if FENCE_CALL not in line]
    assert not unfenced, (
        f"`{recipe}` runs these lines outside `scripts/isolate --profile gate` — that phase is "
        f"unfenced again (bh-njdxk, bh-yndxi): {unfenced}"
    )
    assert "scripts/hermetic.sh" not in body, (
        f"`{recipe}` calls the hermetic.sh shim; recipes call the front door directly (bh-auo4z1)"
    )


def test_the_demo_is_back_on_the_check_all_line():
    """bh-ik08j dropped `demo-local-loop` from `check-all` because its `~/.beadhive` tripwire
    fired on ambient writes. Fencing the demo gives it a private tmpfs HOME, which removes the
    shared object instead of weakening the assertion — so the phase comes back.

    Pinned because `check-all` losing a phase is the exact shape bh-dfz2 and bh-4kq1b were filed
    about, and it happened again anyway."""
    justfile = (REPO / "justfile").read_text()
    alias = next(ln for ln in justfile.splitlines() if ln.startswith("check-all:"))
    assert alias.strip() == "check-all: check-all-native"
    # check-all-native is generated from the attest-* recipes; the demos are the `demos` key's
    # leaves, so assert them against the leaf set that generated gate actually reaches.
    line = " ".join(native_gate_leaves(justfile))

    assert "demo-local-loop" in line, (
        "`demo-local-loop` is off the check-all line again — that is the ONLY end-to-end proof "
        "that a molecule reaches its terminal state, which is the product claim (bh-ik08j)"
    )
    assert "demo-live-ingress" in line, "the L1-L4 live-ingress proof is off check-all"


# ---- THE incident, reproduced end to end against a live-clone-shaped checkout -----------------


@needs_bwrap
def test_the_fence_blocks_the_bh_njdxk_incident_in_a_live_clone(tmp_path):
    """The single most important test here, and the one whose absence let a broken fence ship.

    bh-njdxk's damage was `git config core.bare true` + `git remote set-url origin <tmpdir>`
    against the clone the suite was RUNNING IN. At push time (scripts/main-push-gate.sh ->
    just check-all) that clone IS the checkout under test, so the fence has to hold when $REPO is
    a live clone — and the first version did not: it bound $REPO read-write and an adversarial
    review landed every mutation of the incident inside the fence.

    That escaped review because the author tested from a LINKED WORKTREE, where .git is a pointer
    file into a path the tmpfs hides, so git answers "fatal: not a git repository". That reads
    like a refusal and is not one — the protection was an accident of layout that evaporates in
    the main clone.

    So this test does not use this checkout at all. It builds a repo shaped like the operator's
    live clone (real origin, core.bare=false, a .beads store), runs the wrapper with THAT as the
    checkout under test, and asserts the mutations are refused with EROFS and the host bytes are
    unchanged. It runs unfenced, spawning its own fence, so it is exercised on every ordinary
    `just test` rather than only when someone remembers to run the suite fenced."""
    clone = tmp_path / "liveclone"
    clone.mkdir()
    install_fence(clone)
    (clone / ".beads").mkdir()
    (clone / ".beads" / "metadata.json").write_text("{}")
    (clone / "seed.txt").write_text("hi\n")

    # The caller's git redirects (a hook's GIT_DIR) and opt-outs never reach this test: its git
    # and the fenced incident both run in the clone under tmp_path, so even a fence that silently
    # degraded could only mutate that clone, never the repository pytest runs in.
    env = _bwrap_env()

    def git(*argv, cwd=clone):
        return subprocess.run(
            ["git", *argv], cwd=cwd, env=env, capture_output=True, text=True, timeout=60
        )

    git("init", "-q", ".")
    git("config", "user.email", "fence@test.invalid")
    git("config", "user.name", "fence")
    git("remote", "add", "origin", "git@github.com:beadhive/beadhive.git")
    git("add", "-A")
    git("commit", "-qm", "chore: seed")

    config_before = (clone / ".git" / "config").read_bytes()

    # Asserts the PROPERTY (all of .git is read-only), not just the two commands from the report.
    # A review mutated the wrapper to ro-bind only `.git/config`: both incident commands still
    # failed, so a command-shaped test passed — while `.git/hooks/pre-push` stayed plantable,
    # which is arbitrary code execution in the operator's clone at their next push and strictly
    # WORSE than the original incident. Hooks, HEAD and refs are probed for that reason.
    incident = (
        "git config core.bare true; echo rc-config=$?; "
        "git remote set-url origin /tmp/evil; echo rc-remote=$?; "
        "echo tampered > .beads/metadata.json; echo rc-beads=$?; "
        "mkdir -p .git/hooks; printf '#!/bin/sh\\nexit 1\\n' > .git/hooks/pre-push; "
        "echo rc-hook=$?; "
        "echo 'ref: refs/heads/evil' > .git/HEAD; echo rc-head=$?; "
        "echo deadbeef > .git/refs/heads/evil; echo rc-ref=$?; "
        "echo ok > in-checkout-write; echo rc-checkout=$?"
    )
    result = subprocess.run(
        [str(clone / "scripts" / WRAPPER.name), "bash", "-c", incident],
        cwd=clone,
        env=env,
        capture_output=True,
        text=True,
        timeout=180,
    )

    combined = result.stdout + result.stderr
    assert "rc-config=0" not in combined, f"`git config core.bare true` SUCCEEDED:\n{combined}"
    assert "rc-remote=0" not in combined, f"`git remote set-url` SUCCEEDED:\n{combined}"
    assert "rc-beads=0" not in combined, f"the .beads store was writable:\n{combined}"
    assert "rc-hook=0" not in combined, (
        f"a pre-push HOOK could be planted in the operator's clone — arbitrary code at their "
        f"next push, worse than the incident this fence is for:\n{combined}"
    )
    assert "rc-head=0" not in combined, f".git/HEAD was rewritable:\n{combined}"
    assert "rc-ref=0" not in combined, f".git/refs was writable:\n{combined}"
    assert "read-only file system" in combined.lower(), (
        f"the mutations failed for a reason OTHER than the fence — that is the linked-worktree "
        f"false comfort this test exists to rule out:\n{combined}"
    )
    assert "rc-checkout=0" in combined, (
        f"an ordinary write inside the checkout was refused; the fence is too tight for the "
        f"suite to run:\n{combined}"
    )

    assert (clone / ".git" / "config").read_bytes() == config_before, ".git/config was modified"
    assert not (clone / ".git" / "hooks" / "pre-push").exists(), "a hook was planted on the host"
    assert (clone / ".git" / "HEAD").read_text().strip().endswith(("master", "main"))
    assert git("config", "--get", "core.bare").stdout.strip() == "false"
    assert git("remote", "get-url", "origin").stdout.strip().endswith("beadhive/beadhive.git")
    assert (clone / ".beads" / "metadata.json").read_text() == "{}"


def _sentinel_processes(token: str) -> list[int]:
    encoded = token.encode()
    found = []
    for process in Path("/proc").iterdir():
        if not process.name.isdigit():
            continue
        try:
            command = (process / "cmdline").read_bytes()
        except (FileNotFoundError, PermissionError, ProcessLookupError):
            continue
        if encoded in command:
            found.append(int(process.name))
    return found


def _kill_fenced_run(proc: subprocess.Popen, token: str) -> None:
    """Failure-path cleanup: SIGKILL the wrapper and every descendant carrying *token* by pid,
    so a run that never became ready cannot leak its `sleep 300` child."""
    for pid in _sentinel_processes(token):
        try:
            os.kill(pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
    proc.kill()
    proc.wait(timeout=5)


@needs_bwrap
@pytest.mark.parametrize("cancel_signal", [signal.SIGINT, signal.SIGTERM, signal.SIGHUP])
def test_an_interrupted_run_never_exits_zero(tmp_path, cancel_signal):
    """A fenced gate killed part-way must not report success. With only an EXIT trap, bash
    exiting on SIGINT took its status from the trap's last command and the wrapper exited 0 —
    SIGTERM and SIGHUP were already correct, which is what made it easy to miss. The sentinel
    and its child ignore all three cooperative signals, so only complete process-group cleanup
    plus the bounded hard fallback can make this finish promptly without a descendant leak."""
    private_tmp = tmp_path / "signal-probe"
    private_tmp.mkdir()
    token = f"bh-hermetic-sentinel-{os.getpid()}-{time.monotonic_ns()}"
    sentinel = (
        "import os,signal,subprocess,sys,time\n"
        "for value in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):\n"
        " signal.signal(value, signal.SIG_IGN)\n"
        "child = subprocess.Popen([\n"
        " 'bash', '-c', 'trap \\\"\\\" INT TERM HUP; exec -a \\\"$1\\\" sleep 300',\n"
        " 'bash', sys.argv[1] + '-descendant',\n"
        "])\n"
        "open(os.path.join(os.environ['TMPDIR'], 'sentinel-ready'), 'w').close()\n"
        "while True: time.sleep(300)\n"
    )
    proc = subprocess.Popen(
        [str(WRAPPER), "python3", "-c", sentinel, token],
        env=_bwrap_env(TMPDIR=str(private_tmp)),
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    ready_deadline = time.monotonic() + 5
    while time.monotonic() < ready_deadline:
        if list(private_tmp.glob("bh-hermetic-*/sentinel-ready")):
            break
        time.sleep(0.05)
    else:
        _kill_fenced_run(proc, token)
        pytest.fail("the long-running fenced sentinel did not become ready")

    started = time.monotonic()
    proc.send_signal(cancel_signal)
    rc = proc.wait(timeout=10)
    elapsed = time.monotonic() - started

    assert rc != 0, "an interrupted fenced run exited 0 — a gate can now go green on a SIGINT"
    assert elapsed < 8, f"signal {cancel_signal.name} took {elapsed:.2f}s to terminate the fence"
    assert sorted(private_tmp.glob("bh-hermetic-*")) == [], "the signal path skipped cleanup"
    assert _sentinel_processes(token) == [], "a fenced child or descendant survived cancellation"


def test_the_nested_fence_env_never_follows_the_outer_adapter(monkeypatch):
    """B1: a nested wrapper run pins the adapter by name, whatever the outer run selected, and
    every WRAPPER invocation in this module takes its env from the helper."""
    monkeypatch.setenv("BH_ISOLATION", "none")
    monkeypatch.setenv("BH_HERMETIC", "0")
    env = _bwrap_env()
    assert env["BH_ISOLATION"] == "bwrap" and "BH_HERMETIC" not in env
    pinned = _bwrap_env("none", BH_TEST_SENTINEL="x")
    assert pinned["BH_ISOLATION"] == "none" and "BH_HERMETIC" not in pinned
    assert pinned["BH_TEST_SENTINEL"] == "x"

    violations = _unfenced_wrapper_runs(Path(__file__).read_text())
    assert violations == [], f"wrapper runs not built from _bwrap_env(): {violations}"
    assert _wrapper_run_count(Path(__file__).read_text()) >= 5, (
        "the nested wrapper call sites moved; re-point this check"
    )


def _scopes(tree: ast.AST):
    """Yield (scope, calls-in-scope): each function body, and the module's own statements."""
    functions = [n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef | ast.AsyncFunctionDef)]
    for scope in [tree, *functions]:
        calls, stack = [], list(ast.iter_child_nodes(scope))
        while stack:
            node = stack.pop()
            if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
                continue
            if isinstance(node, ast.Call):
                calls.append(node)
            stack.extend(ast.iter_child_nodes(node))
        yield scope, calls


def _assigned(scope: ast.AST, name: str) -> list[ast.expr]:
    """Every value bound to ``name`` in this scope (its own statements, not nested functions)."""
    values, stack = [], list(ast.iter_child_nodes(scope))
    while stack:
        node = stack.pop()
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            continue
        if isinstance(node, ast.Assign) and any(
            isinstance(t, ast.Name) and t.id == name for t in node.targets
        ):
            values.append(node.value)
        elif isinstance(node, ast.AnnAssign | ast.AugAssign) and (
            isinstance(node.target, ast.Name) and node.target.id == name and node.value
        ):
            values.append(node.value)
        stack.extend(ast.iter_child_nodes(node))
    return values


def _is_helper_call(node: ast.expr) -> bool:
    return (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "_bwrap_env"
    )


def _wrapper_runs(source: str):
    """Yield (call, scope) for every ``subprocess.*`` call that runs the WRAPPER: it names it
    directly, or its first argument is a local bound to an expression that does."""
    for scope, calls in _scopes(ast.parse(source)):
        for call in calls:
            if not (
                isinstance(call.func, ast.Attribute)
                and isinstance(call.func.value, ast.Name)
                and call.func.value.id == "subprocess"
            ):
                continue
            first = call.args[0] if call.args else None
            names_it = "WRAPPER" in ast.unparse(call) or (
                isinstance(first, ast.Name)
                and any("WRAPPER" in ast.unparse(v) for v in _assigned(scope, first.id))
            )
            if names_it:
                yield call, scope


def _wrapper_run_count(source: str) -> int:
    return sum(1 for _ in _wrapper_runs(source))


def _unfenced_wrapper_runs(source: str) -> list[int]:
    """Lines of wrapper runs whose env is not built by ``_bwrap_env``: no env=, an env that is
    not the helper call, or a Name whose every assignment in the scope is not the helper."""
    bad = []
    for call, scope in _wrapper_runs(source):
        env_kw = next((k for k in call.keywords if k.arg == "env"), None)
        if env_kw is None:
            bad.append(call.lineno)
        elif isinstance(env_kw.value, ast.Name):
            values = _assigned(scope, env_kw.value.id)
            if not values or not all(_is_helper_call(v) for v in values):
                bad.append(call.lineno)
        elif not _is_helper_call(env_kw.value):
            bad.append(call.lineno)
    return bad


@pytest.mark.parametrize(
    "source",
    [
        "def t():\n    env = dict(os.environ)\n    subprocess.run([str(WRAPPER), 'x'], env=env)\n",
        "def t():\n    subprocess.check_output([str(WRAPPER), 'x'], env=os.environ.copy())\n",
        "def t():\n    subprocess.check_call([str(WRAPPER), 'x'])\n",
        "def t():\n    cmd = [str(WRAPPER), 'x']\n    subprocess.call(cmd, env=dict(os.environ))\n",
        "def t():\n    cmd = [str(WRAPPER), 'x']\n    subprocess.run(cmd)\n",
        "def t():\n    env = _bwrap_env()\n    env = dict(os.environ)\n"
        "    subprocess.Popen([str(WRAPPER)], env=env)\n",
        "def t():\n    subprocess.run([str(WRAPPER)], env={**_bwrap_env()})\n",
    ],
    ids=[
        "env-from-dict",
        "check_output",
        "check_call-no-env",
        "var-argv",
        "var-argv-no-env",
        "reassigned-env",
        "wrapped-helper",
    ],
)
def test_the_fence_env_guard_catches_each_bypass_shape(source):
    assert _unfenced_wrapper_runs(source), f"the guard let this through:\n{source}"


@pytest.mark.parametrize(
    "source",
    [
        "def t():\n    subprocess.run([str(WRAPPER)], env=_bwrap_env(A='1'))\n",
        "def t():\n    env = _bwrap_env()\n    subprocess.Popen([str(WRAPPER)], env=env)\n",
        "def t():\n    cmd = [str(WRAPPER)]\n    subprocess.check_output(cmd, env=_bwrap_env())\n",
        "def t():\n    subprocess.run(['git', 'init'], env=dict(os.environ))\n",
    ],
    ids=["inline-helper", "helper-name", "var-argv-helper", "not-the-wrapper"],
)
def test_the_fence_env_guard_passes_the_helper_form(source):
    assert _unfenced_wrapper_runs(source) == []


def test_the_nested_wrapper_fence_arm_is_skipped_without_bwrap():
    """SF: the fence='1' arm pins BH_ISOLATION=bwrap, so it carries the bwrap skip mark; the '0'
    arm (pinned to none) runs everywhere."""
    marks = {
        param.values: [m.name for m in param.marks]
        for m in test_the_wrapper_never_passes_the_callers_fail_fast_opt_in_to_a_run.pytestmark
        if m.name == "parametrize"
        for param in m.args[1]
        if hasattr(param, "marks")
    }
    assert marks == {("1",): ["skipif"]}
    assert needs_bwrap.name == "skipif"
