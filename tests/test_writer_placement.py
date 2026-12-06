"""Writer placements across incarnations (bh-7e01c): a new-incarnation join and a frame
retirement each say which hive writer placements stay on the old incarnation, and name the
adopt that carries each one over.

Fakes only: the HQ plane is an in-memory object (authority records + one lease per hive); no
HQ, hive or network is touched.
"""

from __future__ import annotations

import json

import pytest
from typer.testing import CliRunner

from beadhive import host_cli, hq_open_admission, registry, writer_placement
from beadhive.host_lease_contracts import HostLease

OLD = "d6cc5f81-0000-4000-8000-000000000001"
NEW = "5866f44d-0000-4000-8000-000000000002"
OTHER = "77777777-0000-4000-8000-000000000003"
FRAME = "xeno-mac"


def _lease(holder, epoch):
    return HostLease(
        host_id=holder,
        label="mac",
        epoch=epoch,
        adopted_at="2026-11-20T00:00:00Z",
        expires_at="2026-11-20T00:30:00Z",
    )


def _record(holder, state):
    return {"authority": {"holder_identity": holder}, "state": state}


class Plane:
    """An HQ plane: authority records, one placement per hive, and a lifecycle verb."""

    def __init__(self, *, frames, leases, unreadable=()):
        self.state = {"frames": frames}
        self.leases = leases
        self.unreadable = set(unreadable)
        self.error_text = "HQ unreachable"
        self.calls: list[str] = []

    # authority reads
    def _operator_read(self):
        return "head-1", self.state, {}

    def eligibility_authority_status(self):
        return {"revision": "head-1", "state": self.state, "authority_ready": True}

    # placement reads
    def read_hive_lease_record(self, prefix, **_kw):
        self.calls.append(f"read:{prefix}")
        if prefix in self.unreadable:
            raise ValueError(self.error_text)
        lease = self.leases.get(prefix)
        return ("rev-" + prefix if lease else ""), lease

    # the reviewed lifecycle verb
    def lifecycle(self, verb, frame, action="plan", **kw):
        self.calls.append(f"lifecycle:{verb}:{action}")
        return {"frame_id": frame, "host_id": kw.get("expected_host_id") or OLD, "state": "active"}


def _frames(old_state="retired", new_state="active"):
    entry = {"active": None, "candidate": None, "retired": [], "epoch_floor": 2}
    if old_state == "retired":
        entry["retired"].append(_record(OLD, "retired"))
    else:
        entry["active"] = _record(OLD, old_state)
    if new_state:
        if entry["active"] is None:
            entry["active"] = _record(NEW, new_state)
        else:
            entry["candidate"] = _record(NEW, new_state)
    return {
        FRAME: entry,
        "other-frame": {**entry, "active": _record(OTHER, "active"), "retired": []},
    }


@pytest.fixture
def hives(monkeypatch, tmp_path):
    targets = [("hl", tmp_path / "hl"), ("bh", tmp_path / "bh"), ("aa", tmp_path / "aa")]
    monkeypatch.setattr(registry, "all_hive_targets", lambda _cfg: targets)
    return targets


def test_held_by_finds_only_the_named_incarnations_placements(hives):
    plane = Plane(
        frames=_frames(),
        leases={"hl": _lease(OLD, 3), "bh": _lease(OTHER, 9), "aa": None},
        unreadable=(),
    )
    found, unreadable = writer_placement.held_by({OLD}, plane=plane, targets=hives)
    assert found == [writer_placement.HeldPlacement("hl", OLD, 3)]
    assert unreadable == []


def test_held_by_reports_an_unreadable_hive_instead_of_skipping_it(hives):
    plane = Plane(frames=_frames(), leases={"hl": _lease(OLD, 3)}, unreadable=("bh",))
    found, unreadable = writer_placement.held_by({OLD}, plane=plane, targets=hives)
    assert [h.prefix for h in found] == ["hl"]
    assert unreadable == [("bh", writer_placement.failure_detail(ValueError()))]
    assert unreadable[0][1].startswith("ValueError ")


def test_a_tombstone_is_not_a_placement(hives):
    tomb = HostLease(host_id="", label="", epoch=3, adopted_at="x", expires_at="x")
    plane = Plane(frames=_frames(), leases={"hl": tomb})
    assert writer_placement.held_by({OLD, ""}, plane=plane, targets=hives) == ([], [])


def test_prior_incarnations_are_the_same_frames_other_holders_only():
    prior = writer_placement.prior_incarnations({"frames": _frames()}, NEW)
    assert set(prior) == {OLD}
    assert prior[OLD].state == "retired" and prior[OLD].frame_id == FRAME
    # A holder with no record yet has no frame: nothing is guessed.
    assert writer_placement.prior_incarnations({"frames": _frames(new_state="")}, NEW) == {}


@pytest.mark.parametrize(
    "state,expect",
    [
        ("retired", "a retired holder's placement is taken by a plain, unforced adopt"),
        ("quarantined", "a quarantined holder's placement is taken by a plain, unforced adopt"),
        ("active", "if it is gone, retire it (`bh host frame-retire plan xeno-mac`"),
        ("unknown", "no HQ authority record names"),
    ],
)
def test_the_recovery_matches_the_holders_state(state, expect):
    status = writer_placement.IncarnationStatus(host_id=OLD, state=state, frame_id=FRAME)
    text = writer_placement.recovery("hl", status, new_holder=NEW)
    assert expect in text
    assert f"`bh host lease adopt hl` on {NEW}" in text


# ---- the new-incarnation join (bh-7e01c) ---------------------------------------------------


def test_a_new_incarnation_join_names_the_old_incarnations_placements(monkeypatch, hives):
    monkeypatch.setattr(hq_open_admission, "open_admission_guard", lambda desired: desired)
    plane = Plane(frames=_frames(), leases={"hl": _lease(OLD, 3), "bh": _lease(OTHER, 9)})
    result = hq_open_admission.join(plane, NEW, "ssh-ed25519 AAAA", hive_targets=hives)
    assert result["admitted"] is True  # the join itself is unchanged
    [row] = result["writer_placements"]
    assert (row["hive"], row["holder"], row["epoch"], row["holder_state"]) == (
        "hl",
        OLD,
        3,
        "retired",
    )
    assert f"run `bh host lease adopt hl` on {NEW}" in row["recovery"]
    [line] = hq_open_admission.placement_lines(result)
    assert line.startswith(f"writer placement for hl still names prior incarnation {OLD}")


def test_a_join_with_no_prior_placements_is_unchanged(monkeypatch, hives):
    monkeypatch.setattr(hq_open_admission, "open_admission_guard", lambda desired: desired)
    plane = Plane(frames=_frames(), leases={"hl": _lease(NEW, 4)})
    result = hq_open_admission.join(plane, NEW, "ssh-ed25519 AAAA", hive_targets=hives)
    assert "writer_placements" not in result
    assert hq_open_admission.placement_lines(result) == []


def test_an_unreadable_authority_never_fails_the_join(monkeypatch, hives):
    monkeypatch.setattr(hq_open_admission, "open_admission_guard", lambda desired: desired)
    plane = Plane(frames=_frames(), leases={"hl": _lease(OLD, 3)})
    real = hq_open_admission.operator_state
    calls = []

    def flaky(p):
        calls.append(1)
        if len(calls) > 1:  # the join's own read works; the placement report's read fails
            raise ValueError("authority moved")
        return real(p)

    monkeypatch.setattr(hq_open_admission, "operator_state", flaky)
    result = hq_open_admission.join(plane, NEW, "ssh-ed25519 AAAA", hive_targets=hives)
    assert result == {"host_id": NEW, "admitted": True, "changed": False}


# ---- retiring an incarnation that still holds a placement (bh-7e01c) -----------------------


def _retire(monkeypatch, plane, *args):
    from beadhive import hq_operator_settings

    monkeypatch.setattr(hq_operator_settings, "select_plane", lambda *_a, **_k: plane)
    return CliRunner().invoke(host_cli.app, ["frame-retire", *args])


def test_frame_retire_plan_warns_and_reports_the_placements_it_leaves(monkeypatch, hives):
    plane = Plane(frames=_frames(old_state="active", new_state=""), leases={"hl": _lease(OLD, 3)})
    result = _retire(monkeypatch, plane, "plan", FRAME)
    assert result.exit_code == 0, result.output
    payload = json.loads(result.stdout)
    assert [row["hive"] for row in payload["writer_placements"]] == ["hl"]
    assert f"incarnation {OLD} still holds 1 hive writer placement(s)" in result.stderr
    assert "run `bh host lease adopt hl`" in result.stderr


def test_frame_retire_apply_warns_before_it_writes(monkeypatch, hives):
    plane = Plane(frames=_frames(old_state="active", new_state=""), leases={"hl": _lease(OLD, 3)})
    result = _retire(monkeypatch, plane, "apply", FRAME, "--expected-host-id", OLD, "--confirm")
    assert result.exit_code == 0, result.output
    assert plane.calls == ["read:hl", "read:bh", "read:aa", "lifecycle:retire:apply"]
    assert "retiring it (apply) does not move them" in result.stderr


def test_frame_retire_of_an_incarnation_holding_nothing_is_quiet(monkeypatch, hives):
    plane = Plane(frames=_frames(), leases={"hl": _lease(NEW, 4)})
    result = _retire(monkeypatch, plane, "plan", FRAME)
    assert result.exit_code == 0, result.output
    assert "writer_placements" not in json.loads(result.stdout)
    assert "writer placement" not in result.stderr


def test_a_placement_read_failure_never_blocks_the_retirement(monkeypatch, hives):
    plane = Plane(frames=_frames(), leases={}, unreadable=("hl", "bh", "aa"))
    result = _retire(monkeypatch, plane, "plan", FRAME)
    assert result.exit_code == 0, result.output
    assert "could not read hl's writer placement" in result.stderr


SECRET_URL = "https://operator:ghp_s3cr3tT0ken@github.com/acme/hq.git"


def test_a_placement_read_failure_never_prints_the_remote_url_it_carries(monkeypatch, hives):
    # A git error names the remote it failed against, credentials and all; the warning names
    # the failure's class only (review of bh-7e01c).
    plane = Plane(frames=_frames(), leases={}, unreadable=("hl",))
    plane.error_text = f"fatal: unable to access '{SECRET_URL}': Could not resolve host"
    result = _retire(monkeypatch, plane, "plan", FRAME)
    assert result.exit_code == 0, result.output
    assert "could not read hl's writer placement" in result.stderr
    assert "ValueError" in result.stderr
    assert "ghp_s3cr3tT0ken" not in result.output and "operator:" not in result.output


def test_a_failed_placement_check_never_prints_the_remote_url_it_carries(monkeypatch, hives):
    def broken(_cfg):
        raise RuntimeError(f"git ls-remote {SECRET_URL} failed")

    monkeypatch.setattr(registry, "all_hive_targets", broken)
    plane = Plane(frames=_frames(), leases={})
    result = _retire(monkeypatch, plane, "plan", FRAME)
    assert result.exit_code == 0, result.output
    assert f"could not check {OLD}'s hive writer placements: RuntimeError" in result.stderr
    assert "ghp_s3cr3tT0ken" not in result.output


def test_a_join_without_hive_targets_reports_nothing(monkeypatch, hives):
    monkeypatch.setattr(hq_open_admission, "open_admission_guard", lambda desired: desired)
    plane = Plane(frames=_frames(), leases={"hl": _lease(OLD, 3)})
    result = hq_open_admission.join(plane, NEW, "ssh-ed25519 AAAA")
    assert "writer_placements" not in result and plane.calls == []


def test_placement_lines_tolerate_a_result_that_is_not_a_dict():
    assert hq_open_admission.placement_lines(None) == []
