"""The pre-push fence hook + its CLI decision (bh-ytbb.12).

Two things under test:

  * `prepush.install_for_hive` — the OPT-IN shim (bh-smcj) lands in both possible locations
    (`.git/hooks/` and any existing bd-embedded transport bare repo's `hooks/`),
    non-destructively (a foreign hook is never clobbered) and idempotently. It is no longer
    furnished by onboard: bh does not install hook files as a side effect
    (docs/design/hooks-as-functionality-adr.md). It is explicitly legacy/diagnostic because
    shipped bd suppresses transport hooks. Managed reserve-before-bd plus exact postflight
    verification is the current boundary; it has a non-atomic CAS→push window, and raw OS-level
    bd bypasses it.
  * `prepush.check_fence` — the decision the shim's `bh hive hook pre-push` shells out to:
    reuses `guard.primary_state`'s cached-lease read (bh-ytbb.9), so it agrees with
    `guard_primary` about who is primary, entirely from local state (no HQ round trip).

The HQ/lease fixtures mirror `test_guard_primary.py`'s: a scratch HQ clone under `tmp_path`
with `BH_HQ` pointed at it — the operator's real HQ is never read or written.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest
from typer.testing import CliRunner

from beadhive import gitref, host, host_fence, host_lease, prepush, registry
from beadhive.cli import app

PREFIX = "tt"
THIS_HOST = "11111111-1111-4111-8111-111111111111"
OTHER_HOST = "22222222-2222-4222-8222-222222222222"
T0 = 1_800_000_000.0

runner = CliRunner()


def _git(args, cwd):
    return subprocess.run(["git", *args], cwd=str(cwd), capture_output=True, text=True, check=False)


def _init_repo(path):
    path.mkdir(parents=True, exist_ok=True)
    _git(["init", "-q"], path)
    _git(["config", "user.email", "t@example.invalid"], path)
    _git(["config", "user.name", "t"], path)
    return path


# ---- install_for_hive: hook-script placement ---------------------------------------------


@pytest.fixture
def hive_dir(tmp_path):
    return _init_repo(tmp_path / "hive")


def test_installs_into_main_checkout_git_hooks(hive_dir):
    statuses = prepush.install_for_hive(hive_dir, "zz")
    hook = hive_dir / ".git" / "hooks" / "pre-push"
    assert hook.exists()
    assert any("installed" in s for s in statuses)


def test_installed_hook_is_executable(hive_dir):
    prepush.install_for_hive(hive_dir, "zz")
    hook = hive_dir / ".git" / "hooks" / "pre-push"
    assert hook.stat().st_mode & 0o111


def test_the_shim_delegates_and_carries_no_logic_of_its_own(hive_dir):
    """bh-smcj's whole point: the shim must hold NO copy of the fence's rules. A second
    implementation of the refs/dolt/data filter is free to drift, and a drifted copy fails
    silently in both directions (fence every ordinary push, or never fence at all)."""
    prepush.install_for_hive(hive_dir, "zz")
    content = (hive_dir / ".git" / "hooks" / "pre-push").read_text()
    # Comments may NAME the ref (they explain what the verb does); code must not ACT on it.
    code = [ln for ln in content.splitlines() if ln.strip() and not ln.lstrip().startswith("#")]

    assert any("hive hook pre-push" in ln for ln in code)  # delegates to the verb
    assert not any(host_fence.DATA_REF in ln for ln in code)  # filter lives in the verb
    assert not any("read" in ln or "case" in ln for ln in code)  # no stdin parsing either
    assert len(code) <= 3  # shebang + exec, give or take — a shim, not an implementation


def test_the_shim_bakes_a_hive_ID_not_a_path(hive_dir, monkeypatch):
    """A hook cannot discover its hive from cwd (in the transport repo, cwd is a bare repo
    under .beads/), so something must be baked in. An ID survives the hive being moved or
    re-cloned; the absolute path this used to embed did not."""
    monkeypatch.chdir(hive_dir)
    prepush.install_for_hive(Path("."), "zz")
    content = (hive_dir / ".git" / "hooks" / "pre-push").read_text()

    assert "'zz'" in content
    assert str(hive_dir) not in content  # no absolute path to go stale


def test_no_transport_repo_yet_only_installs_the_one_location(hive_dir):
    """A freshly-inited hive has no bd-embedded transport repo yet (bd creates it lazily on
    the first `bd dolt push`) — see prepush.py's module docstring for why that gap is
    harmless. Only the main-checkout hook is installed."""
    statuses = prepush.install_for_hive(hive_dir, "zz")
    assert len(statuses) == 1


def test_also_installs_into_an_existing_transport_bare_repo(hive_dir):
    """Mirrors the second-host bootstrap case: the transport repo already exists (a real
    `bd bootstrap`/`bd dolt push` would have created it) by the time `bh hive init` runs."""
    transport = (
        hive_dir
        / ".beads"
        / "embeddeddolt"
        / "zz"
        / ".dolt"
        / "git-remote-cache"
        / "deadbeef"
        / "repo.git"
    )
    _git(["init", "-q", "--bare", str(transport)], hive_dir)

    statuses = prepush.install_for_hive(hive_dir, "zz")

    assert len(statuses) == 2
    hook = transport / "hooks" / "pre-push"
    assert hook.exists()
    assert "hive hook pre-push" in hook.read_text()


def test_installs_into_the_server_modes_transport_repo_outside_the_hive(
    hive_dir, tmp_path, monkeypatch
):
    """Under bd's shared server the transport repo is not under the hive at all — and hooking
    only the hive checkout is a fence that never fires (bh-ukit.2 measured this)."""
    server = tmp_path / "shared-server"
    monkeypatch.setenv("BEADS_SHARED_SERVER_DIR", str(server))
    (hive_dir / ".beads").mkdir(exist_ok=True)
    (hive_dir / ".beads" / "metadata.json").write_text(
        '{"dolt_mode": "server", "dolt_database": "zz"}'
    )
    transport = server / "dolt" / "zz" / ".dolt" / "git-remote-cache" / "abc" / "repo.git"
    _git(["init", "-q", "--bare", str(transport)], hive_dir)

    statuses = prepush.install_for_hive(hive_dir, "zz")

    assert len(statuses) == 2
    assert (transport / "hooks" / "pre-push").exists()


def test_an_unreachable_transport_is_reported_not_silently_skipped(hive_dir, tmp_path, monkeypatch):
    """(c)-remote: the transport repo is on the server's own machine, so no hook can be
    installed. Saying nothing would read exactly like "installed fine" — the silent-disarm
    failure bh-areg.6 exists to end."""
    monkeypatch.setenv("BEADS_SHARED_SERVER_DIR", str(tmp_path / "shared-server"))
    monkeypatch.setenv("BEADS_DOLT_SERVER_HOST", "dolt.example.invalid")
    (hive_dir / ".beads").mkdir(exist_ok=True)
    (hive_dir / ".beads" / "metadata.json").write_text('{"dolt_mode": "server"}')

    statuses = prepush.install_for_hive(hive_dir, "zz")

    assert any("no hook installed" in s and "dolt.example.invalid" in s for s in statuses)


def test_reinstall_is_idempotent(hive_dir):
    first = prepush.install_for_hive(hive_dir, "zz")
    second = prepush.install_for_hive(hive_dir, "zz")
    assert any("installed" in s for s in first)
    assert any("unchanged" in s for s in second)


def test_reinstall_refreshes_stale_marked_content(hive_dir):
    hook = hive_dir / ".git" / "hooks" / "pre-push"
    hook.parent.mkdir(parents=True, exist_ok=True)
    hook.write_text(f"#!/bin/sh\n{prepush._MARKER}\necho OUTDATED_CONTENT_MARKER\n")
    hook.chmod(0o755)

    statuses = prepush.install_for_hive(hive_dir, "zz")

    assert any("refreshed" in s for s in statuses)
    assert "OUTDATED_CONTENT_MARKER" not in hook.read_text()


def test_a_foreign_hook_is_never_clobbered(hive_dir):
    """A safety mechanism must not destroy a repo's own pre-existing tooling."""
    hook = hive_dir / ".git" / "hooks" / "pre-push"
    hook.parent.mkdir(parents=True, exist_ok=True)
    hook.write_text("#!/bin/sh\necho my own custom hook\n")
    hook.chmod(0o755)

    statuses = prepush.install_for_hive(hive_dir, "zz")

    assert any("skipped" in s for s in statuses)
    assert hook.read_text() == "#!/bin/sh\necho my own custom hook\n"


def test_onboard_no_longer_installs_the_hook_at_all():
    """The bh-smcj invariant, inverting what this test used to assert. Onboarding must not
    install hook files as a side effect (docs/design/hooks-as-functionality-adr.md): it fights
    whatever dispatcher the repo actually uses and loses SILENTLY (`_write_hook` leaves a
    foreign pre-push alone and reports "skipped (custom hook present)", which nobody reads).
    The legacy hook is only a diagnostic fast-fail; shipped bd suppresses it. Managed
    reserve-before-bd plus exact postflight verification is the current boundary, with a
    documented non-atomic CAS-to-push window and raw-bd bypass. `bh hive hook install` is the
    opt-in."""
    from beadhive import onboard

    ctx = onboard.Ctx(hive="github/o/r", target="/x", furnish=False)
    assert not [s for s in onboard.build_steps(ctx) if "prepush" in s.id]


# ---- check_fence: the decision --------------------------------------------------------


@pytest.fixture
def hq(tmp_path, monkeypatch):
    path = tmp_path / "hq"
    path.mkdir()
    _git(["init", "-q"], path)
    _git(["config", "user.email", "t@example.invalid"], path)
    _git(["config", "user.name", "t"], path)
    monkeypatch.setenv("BH_HQ", str(path))
    return path


@pytest.fixture
def this_host(monkeypatch):
    monkeypatch.setattr(host, "host_id", lambda: THIS_HOST)
    return THIS_HOST


@pytest.fixture
def registered(monkeypatch):
    """`registry.entry_for_dir` resolves ANY directory to one fixed hive entry — mirrors
    test_guard_primary.py's `hive` fixture; `check_fence` always passes an explicit
    `hive_dir=`, so `hive_dir_for` (the cwd-based resolver) is never consulted."""
    entry = {"provider": "github", "org": "o", "repo": "r", "prefix": PREFIX}
    monkeypatch.setattr(registry, "entry_for_dir", lambda _cfg, _dir: entry)
    return entry


def _record_lease(hq_dir, lease):
    sha = gitref.write_object(lease.to_record(), cwd=hq_dir)
    gitref.set_local(host_lease.lease_ref(PREFIX), sha, cwd=hq_dir)


def _lease(host_id, *, epoch=1, ttl=600.0, label="deskmac", adopted_at=None):
    return host_lease.HostLease(
        host_id=host_id,
        label=label,
        epoch=epoch,
        adopted_at=adopted_at if adopted_at is not None else host_lease.now_stamp(T0),
        expires_at=host_lease.now_stamp(T0 + ttl),
    )


def test_allows_when_multi_host_never_adopted(tmp_path, this_host, registered):
    ok, detail = prepush.check_fence(tmp_path / "hive", cfg={})
    assert ok is True
    assert detail == ""


def test_allows_when_no_hq_clone_on_this_host(tmp_path, this_host, registered, monkeypatch):
    monkeypatch.setenv("BH_HQ", str(tmp_path / "absent-hq"))
    ok, _detail = prepush.check_fence(tmp_path / "hive", cfg={})
    assert ok is True


def test_allows_when_this_host_holds_the_lease(hq, this_host, registered, monkeypatch, tmp_path):
    monkeypatch.setattr(host_lease.time, "time", lambda: T0 + 1)
    _record_lease(hq, _lease(THIS_HOST))
    ok, detail = prepush.check_fence(tmp_path / "hive", cfg={})
    assert ok is True
    assert detail == ""


def test_refuses_when_a_foreign_host_holds_the_lease(
    hq, this_host, registered, monkeypatch, tmp_path
):
    monkeypatch.setattr(host_lease.time, "time", lambda: T0 + 1)
    _record_lease(hq, _lease(OTHER_HOST))
    ok, detail = prepush.check_fence(tmp_path / "hive", cfg={})
    assert ok is False
    assert prepush.PREPUSH_FENCE_REFUSAL_MARKER in detail
    assert PREFIX in detail
    assert OTHER_HOST in detail


def test_allows_when_this_hosts_lease_is_past_its_expiry_hint(
    hq, this_host, registered, monkeypatch, tmp_path
):
    """Mirrors guard_primary: expiry is advisory and never gates a write (bh-12hev)."""
    monkeypatch.setattr(host_lease.time, "time", lambda: T0 + 9999)
    _record_lease(hq, _lease(THIS_HOST, ttl=600.0))
    ok, _detail = prepush.check_fence(tmp_path / "hive", cfg={})
    assert ok is True


def test_refusal_names_no_verify_and_the_managed_boundary(
    hq, this_host, registered, monkeypatch, tmp_path
):
    """The refusal must not grant false authority to a hook current bd suppresses."""
    monkeypatch.setattr(host_lease.time, "time", lambda: T0 + 1)
    _record_lease(hq, _lease(OTHER_HOST))
    _ok, detail = prepush.check_fence(tmp_path / "hive", cfg={})
    assert "--no-verify" in detail
    assert host_fence.EPOCH_REF in detail
    assert "remote CAS" in detail
    assert "Raw bd" in detail
    assert "bh hive sync remotes --push" in detail


def test_refuses_on_a_released_tombstone(hq, this_host, registered, monkeypatch, tmp_path):
    monkeypatch.setattr(host_lease.time, "time", lambda: T0 + 1)
    _record_lease(hq, host_lease.HostLease("", "", 3, "t", host_lease.now_stamp(T0)))
    ok, detail = prepush.check_fence(tmp_path / "hive", cfg={})
    assert ok is False
    assert "nobody currently holds it" in detail


def test_check_fence_never_calls_hive_dir_for_cwd_resolution(tmp_path, this_host, monkeypatch):
    """`check_fence` always passes `hive_dir=` explicitly (the hook bakes it in at install
    time) — the cwd-based `hive_dir_for` resolver must never be consulted."""
    entry = {"provider": "github", "org": "o", "repo": "r", "prefix": PREFIX}

    def _boom(*_a, **_k):
        raise AssertionError("hive_dir_for must not be called when hive_dir= is passed")

    monkeypatch.setattr(registry, "hive_dir_for", _boom)
    monkeypatch.setattr(registry, "entry_for_dir", lambda _cfg, _dir: entry)
    ok, _detail = prepush.check_fence(tmp_path / "hive", cfg={})
    assert ok is True  # never adopted -> allow; the point is _boom never fired


# ---- the CLI wrapper -------------------------------------------------------------------


def test_cli_exits_zero_on_allow(monkeypatch, tmp_path):
    monkeypatch.setattr(prepush, "check_fence", lambda _hive_dir, **_k: (True, ""))
    result = runner.invoke(app, ["hive", "check-push-fence", "--hive-dir", str(tmp_path)])
    assert result.exit_code == 0


def test_cli_exits_nonzero_and_prints_detail_on_refuse(monkeypatch, tmp_path):
    monkeypatch.setattr(
        prepush, "check_fence", lambda _hive_dir, **_k: (False, "computed refusal detail")
    )
    result = runner.invoke(app, ["hive", "check-push-fence", "--hive-dir", str(tmp_path)])
    assert result.exit_code == 1
    assert "computed refusal detail" in result.output


def test_cli_command_is_hidden():
    """A hook-invoked internal verb, not an operator-facing one — mirrors `hive context`."""
    from beadhive.cli import hive_app

    cmd = next(c for c in hive_app.registered_commands if c.name == "check-push-fence")
    assert cmd.hidden is True


def test_the_fence_verb_lets_a_validate_ref_through_without_consulting_the_lease(monkeypatch):
    """bh-ggzzgt.4: only refs/dolt/data is fenced; a refs/heads/validate/* push never reaches
    check_fence (so it cannot be refused by a not-primary host)."""

    def boom(*_a, **_k):
        raise AssertionError("check_fence must not run for a validate ref")

    monkeypatch.setattr(prepush, "check_fence", boom)
    line = f"{'a' * 40} {'a' * 40} refs/heads/validate/bh-x1-0123456789ab {'0' * 40}\n"
    result = runner.invoke(app, ["hive", "hook", "pre-push", "somehive"], input=line)
    assert result.exit_code == 0


def test_the_fence_verb_still_checks_a_dolt_data_push(monkeypatch):
    monkeypatch.setattr(prepush, "check_fence", lambda _d, **_k: (False, "refused"))
    monkeypatch.setattr("beadhive.registry.hive_dir_for", lambda _c, _h: Path("/nonexistent"))
    line = f"refs/dolt/data {'a' * 40} refs/dolt/data {'0' * 40}\n"
    result = runner.invoke(app, ["hive", "hook", "pre-push", "somehive"], input=line)
    assert result.exit_code == 1
