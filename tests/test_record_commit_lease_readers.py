"""Lease readers outside ``gitref`` that tell an unsigned legacy record from a signed frame
lease (beadhive#171). A legacy record is a blob (bh before #171) or a parentless commit holding
only ``gitref.RECORD_FILE``; anything else at the ref is a frame carrier or invalid.

Real git in a scratch repo; no network, no operator HQ.
"""

from __future__ import annotations

import json
import subprocess

import pytest

from beadhive import gitref, hq_frame_lease
from beadhive import hq_authority_guard as guard

LEASE = {"host_id": "a", "epoch": 3, "adopted_at": "2026-11-29T00:00:00Z"}


def _run(args, cwd, data=None):
    return subprocess.run(
        ["git", *args], cwd=str(cwd), input=data, capture_output=True, text=True, check=True
    ).stdout.strip()


@pytest.fixture
def repo(tmp_path):
    path = tmp_path / "hq"
    path.mkdir()
    _run(["init", "-q"], path)
    _run(["config", "user.email", "t@example.invalid"], path)
    _run(["config", "user.name", "t"], path)
    return path


def _legacy_blob(repo):
    return _run(["hash-object", "-w", "--stdin"], repo, gitref.encode(LEASE))


def _odd_record(repo, *, parent=None, extra=False):
    blob = _run(["hash-object", "-w", "--stdin"], repo, gitref.encode(LEASE))
    entries = f"100644 blob {blob}\t{gitref.RECORD_FILE}\n"
    if extra:
        entries += f"100644 blob {blob}\textra.json\n"
    tree = _run(["mktree"], repo, entries)
    return _run(["commit-tree", tree, "-m", "r", *(["-p", parent] if parent else [])], repo)


# ---- server-side authority guard ----------------------------------------------------------


def test_contract_guard_reads_a_legacy_blob_incumbent(repo, monkeypatch):
    monkeypatch.chdir(repo)
    assert guard.previous_lease(_legacy_blob(repo)) == {"lease": LEASE, "authority": None}


def test_contract_guard_reads_a_record_commit_incumbent_as_unsigned_legacy(repo, monkeypatch):
    monkeypatch.chdir(repo)
    sha = gitref.write_object(LEASE, cwd=repo)
    assert guard.previous_lease(sha) == {"lease": LEASE, "authority": None}


@pytest.mark.parametrize("shape", ["parent", "extra-entry"])
def test_contract_guard_refuses_a_record_commit_with_a_parent_or_extra_entry(
    repo, monkeypatch, shape
):
    monkeypatch.chdir(repo)
    base = gitref.write_object({"x": 1}, cwd=repo)
    odd = _odd_record(
        repo, parent=base if shape == "parent" else None, extra=shape == "extra-entry"
    )
    with pytest.raises(ValueError):
        guard.previous_lease(odd)


def test_guard_shares_the_record_file_name_with_gitref():
    assert guard.LEGACY_RECORD_FILE == gitref.RECORD_FILE


# ---- client-side frame lease reader -------------------------------------------------------


class _Error(RuntimeError):
    pass


class _Plane:
    def __init__(self, hq_dir, remote):
        self.hq_dir = hq_dir
        self._remote_path = remote

    def _read(self):
        return "rev-1", {}, {"client": {"server_root": self._remote_path}}

    def _remote(self, policy):
        return self._remote_path


def _git(directory, *args, data=None):
    result = subprocess.run(
        ["git", *args], cwd=str(directory), input=data, capture_output=True, text=True
    )
    if result.returncode:
        raise _Error(result.stderr.strip())
    return result.stdout.strip()


@pytest.fixture
def plane(tmp_path, repo):
    remote = tmp_path / "remote.git"
    _run(["init", "--bare", "-q", str(remote)], tmp_path)
    _run(["remote", "add", "origin", str(remote)], repo)
    return _Plane(repo, str(remote))


def _publish(plane, sha):
    _run(["push", "-q", "origin", f"{sha}:refs/bh/lease/tt"], plane.hq_dir)


def _read(plane, **kwargs):
    return hq_frame_lease.read(
        plane,
        "tt",
        git=_git,
        error=_Error,
        decode=lambda record: record,
        lease_ref=lambda prefix: f"refs/bh/lease/{prefix}",
        json_decode=json.loads,
        **kwargs,
    )


def test_contract_frame_reader_decodes_a_record_commit_incumbent(plane):
    sha = gitref.write_object(LEASE, cwd=plane.hq_dir)
    _publish(plane, sha)
    assert _read(plane) == (sha, LEASE)


def test_contract_frame_reader_still_decodes_a_legacy_blob_incumbent(plane):
    sha = _legacy_blob(plane.hq_dir)
    _publish(plane, sha)
    assert _read(plane) == (sha, LEASE)


def test_contract_frame_reader_never_trusts_a_record_commit_as_holder_authorization(plane):
    sha = gitref.write_object(LEASE, cwd=plane.hq_dir)
    _publish(plane, sha)
    assert _read(plane, holder_identity="frame-a") == (sha, None)


def test_contract_frame_reader_refuses_a_record_commit_with_a_parent(plane):
    base = gitref.write_object({"x": 1}, cwd=plane.hq_dir)
    odd = _odd_record(plane.hq_dir, parent=base)
    _publish(plane, odd)
    with pytest.raises(_Error):
        _read(plane)


def _exec_mode_record(repo):
    blob = _run(["hash-object", "-w", "--stdin"], repo, gitref.encode(LEASE))
    tree = _run(["mktree"], repo, f"100755 blob {blob}\t{gitref.RECORD_FILE}\n")
    return _run(["commit-tree", tree, "-m", "r"], repo)


def test_contract_guard_refuses_a_record_commit_whose_entry_is_not_a_regular_file(
    repo, monkeypatch
):
    monkeypatch.chdir(repo)
    with pytest.raises(ValueError):
        guard.previous_lease(_exec_mode_record(repo))


def test_contract_frame_reader_refuses_a_record_commit_whose_entry_is_not_a_regular_file(plane):
    odd = _exec_mode_record(plane.hq_dir)
    _publish(plane, odd)
    with pytest.raises(_Error):
        _read(plane)


def test_contract_gitref_treats_a_non_regular_record_entry_as_not_a_record(repo):
    odd = _exec_mode_record(repo)
    gitref.set_local("refs/bh/lease/tt", odd, cwd=repo)
    assert gitref.read_local("refs/bh/lease/tt", cwd=repo) == (odd, None)


def test_is_record_tree_accepts_only_one_regular_file():
    sha = "a" * 40
    assert guard.is_record_tree(f"100644 blob {sha}\trecord.json", "record.json")
    assert not guard.is_record_tree(f"100755 blob {sha}\trecord.json", "record.json")
    assert not guard.is_record_tree(f"040000 tree {sha}\trecord.json", "record.json")
    assert not guard.is_record_tree(
        f"100644 blob {sha}\trecord.json\n100644 blob {sha}\tx", "record.json"
    )
    assert not guard.is_record_tree("", "record.json")
